"""Native BOSS Electron auto-reply controller (standalone hosting + greeting-interleaved + force-current dialog).

Deeply aligns Boss Hosting Desktop with the proven closed-loop logic of ``boss-auto-reply`` and ``boss-recruiting``:
1. Standalone Reply Hosting Mode (``ReplyTab``): high-frequency polling of BOSS「消息」unread badges &
   unread conversation rows -> enter conversation -> extract dialogue context -> anti-duplicate turn
   fingerprint -> query Unified Platform public-track knowledge base (``POST /api/v1/knowledge/query``,
   ``channel="external"``, ``include_internal=False``) -> send verified reply segments (or send safe
   verification fallback phrase + report ``/api/v1/unanswered-questions`` + archive ``/api/v1/chats/ingest``).
2. Combined Greeting + Auto-Reply Mode (``ElectronGreetingLoop``): interleaved at safe candidate boundaries
   whenever unread badge > 0, every N candidates, or during rest intervals, automatically returning to
   the「推荐」page afterward.
3. Force Current Dialog Reply (``reply.force_current_dialog``): clears stale non-CAPTCHA anomalies,
   does NOT switch conversations and does NOT require an unread red badge, reads the currently open
   BOSS chat dialog directly, queries cloud knowledge base, and sends (or previews) the reply while
   preserving the ironclad CAPTCHA freeze redline.
"""
from __future__ import annotations

import contextlib
from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import re
import sys
import threading
import time
from typing import Any, Callable
import uuid

_ENGINE_ROOT = Path(__file__).resolve().parent
_REPLY_SCRIPTS = _ENGINE_ROOT / "combined_reply" / "backend" / "scripts"
for _p in (str(_ENGINE_ROOT), str(_REPLY_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from adapters import boss_electron as be  # noqa: E402
import anomaly_monitor as anomaly_mod  # noqa: E402
import config_provider as cfg_mod  # noqa: E402
import focus_guard  # noqa: E402
import llm_client  # noqa: E402
import state_paths  # noqa: E402

CN_TZ = timezone(timedelta(hours=8))

# Stale non-CAPTCHA anomaly codes safe to auto-clear on explicit operator force-start
STALE_CLEARABLE_ANOMALY_CODES: frozenset[str] = frozenset(
    {
        anomaly_mod.AnomalyCode.WINDOW_LOST.value,
        anomaly_mod.AnomalyCode.CAPTURE_BLACK_FRAME.value,
        anomaly_mod.AnomalyCode.SELECTOR_MISMATCH.value,
    }
)


def mask_candidate_alias(raw_name: str) -> str:
    """Return a PII-safe masked candidate alias (e.g. ``张*``, ``李先生``) for UI logs and records."""
    s = llm_client.redact_pii(str(raw_name or "").strip())
    if not s:
        return "候选人"
    if re.fullmatch(r"[\u4e00-\u9fa5](?:先生|女士|同学|师傅)", s) or re.fullmatch(r"[\u4e00-\u9fa5]\*+", s):
        return s
    if re.fullmatch(r"[\u4e00-\u9fa5]{2,4}", s):
        return f"{s[0]}{'*' * (len(s) - 1)}"
    return s[:12]


def extract_latest_candidate_question(messages: list[dict[str, Any]], *, allow_fallback: bool = False) -> str:
    """Extract the trailing candidate burst question text from ordered dialog messages."""
    dialogue = [m for m in (messages or []) if m.get("role") in ("candidate", "recruiter") and str(m.get("text") or "").strip()]
    if not dialogue:
        return "请结合岗位信息礼貌跟进候选人" if allow_fallback else ""
    if dialogue[-1]["role"] == "candidate":
        idx = len(dialogue) - 1
        while idx > 0 and dialogue[idx - 1]["role"] == "candidate":
            idx -= 1
        return "\n".join(str(m["text"]).strip() for m in dialogue[idx:] if str(m.get("text") or "").strip())[:1500]
    if not allow_fallback:
        return ""
    for idx in range(len(dialogue) - 1, -1, -1):
        if dialogue[idx]["role"] == "candidate":
            start = idx
            while start > 0 and dialogue[start - 1]["role"] == "candidate":
                start -= 1
            return "\n".join(
                str(m["text"]).strip() for m in dialogue[start : idx + 1] if str(m.get("text") or "").strip()
            )[:1500]
    return "请结合岗位信息礼貌跟进这位候选人"


def compute_turn_fingerprint(conversation_id: str, messages: list[dict[str, Any]]) -> str:
    """Deterministic fingerprint for a candidate's latest message turn to prevent duplicate replies."""
    dialogue = [m for m in (messages or []) if m.get("role") in ("candidate", "recruiter")]
    tail = [{"role": m.get("role", ""), "text": " ".join(str(m.get("text") or "").split())} for m in dialogue[-4:]]
    raw = f"{conversation_id}\x1f{len(dialogue)}\x1f" + "\x1e".join(f"{t['role']}:{t['text']}" for t in tail)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def clear_stale_anomalies_safely(
    anomaly_monitor: anomaly_mod.AnomalyMonitor,
    *,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Clear stale non-CAPTCHA latches while strictly enforcing live CAPTCHA / login-expiry freeze."""
    latched = anomaly_monitor.active_alert_dict()
    cleared_codes: list[str] = []
    if latched is not None:
        code = str(latched.get("code") or "")
        if code in STALE_CLEARABLE_ANOMALY_CODES:
            anomaly_monitor.acknowledge(code=code)
            cleared_codes.append(code)

    # Re-inspect live BOSS state (read-only) — NEVER bypass human_verification_required or login_expired!
    res = anomaly_monitor.clear_if_resolved(
        run_id=run_id,
        check_screenshot=False,
        check_selectors=False,
    )
    active_after = res.get("active_alert")
    if active_after is None:
        insp = anomaly_monitor.inspect_once(
            check_screenshot=False,
            check_selectors=False,
            run_id=run_id,
        )
        if insp.anomaly_detected and insp.alert is not None:
            active_after = insp.alert.to_dict()

    blocked = active_after is not None and str(active_after.get("code") or "") not in STALE_CLEARABLE_ANOMALY_CODES
    if active_after is not None and str(active_after.get("code") or "") == anomaly_mod.AnomalyCode.WINDOW_LOST.value:
        # Window is still genuinely missing right now
        blocked = True
    return {
        "ok": not blocked,
        "cleared_codes": cleared_codes,
        "active_alert": active_after,
    }


class ElectronAutoReplyController:
    """Unified auto-reply runtime for standalone ReplyTab hosting, combined greeting loop, and force-current dialog."""

    def __init__(
        self,
        *,
        boss_adapter: be.BossElectronAdapter,
        anomaly_monitor: anomaly_mod.AnomalyMonitor,
        platform_client: Any,
        config_provider: cfg_mod.ConfigProvider,
        reply_db_path: Path | None = None,
        reply_prefs_root: Path | None = None,
        ui_lock: threading.RLock | None = None,
        on_log: Callable[[str, str], None] | None = None,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
        on_health_alert: Callable[[dict[str, Any]], None] | None = None,
        poll_interval_s: float = 4.0,
        cloud_factory: Callable[[dict[str, Any], Any], Any] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        monotonic_fn: Callable[[], float] = time.monotonic,
        clock_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.boss = boss_adapter
        self.anomaly_monitor = anomaly_monitor
        self.platform_client = platform_client
        self.provider = config_provider
        self.reply_db_path = Path(reply_db_path) if reply_db_path is not None else state_paths.reply_db_path()
        self.reply_prefs_root = Path(reply_prefs_root) if reply_prefs_root is not None else None
        self.ui_lock = ui_lock or threading.RLock()
        self._on_log = on_log
        self._on_event = on_event
        self._on_health_alert = on_health_alert
        self.poll_interval_s = max(0.2, float(poll_interval_s))
        self._cloud_factory = cloud_factory
        self._sleep = sleep_fn
        self._monotonic = monotonic_fn
        self._clock = clock_fn or (lambda: datetime.now(timezone.utc))

        self._state_lock = threading.RLock()
        self._standalone_state: str = "idle"  # "idle" | "running" | "paused"
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: threading.Thread | None = None

        self._replied_fingerprints: set[str] = set()
        self._stats: dict[str, int] = {
            "scanned_rounds": 0,
            "unread_detected": 0,
            "replied": 0,
            "fallback_replied": 0,
            "handoffs": 0,
            "skipped": 0,
        }
        self._last_scan_at: str = ""
        self._last_activity: str = "自动回复待机中"
        self._active_candidate_label: str | None = None
        self._load_persisted_fingerprints()

    # ------------------------------------------------------------------ Persistence & Logging

    def _open_preferences(self):
        import preferences

        return preferences.Preferences(root=self.reply_prefs_root)

    def _open_store(self):
        import engine as reply_engine

        return reply_engine.Store(self.reply_db_path)

    def _load_persisted_fingerprints(self) -> None:
        try:
            prefs = self._open_preferences()
            rows = prefs.data.get("sent_replies") or []
            if isinstance(rows, list):
                for r in rows[-300:]:
                    if isinstance(r, dict) and r.get("turn_fingerprint"):
                        self._replied_fingerprints.add(str(r["turn_fingerprint"]))
        except Exception:
            pass

    def _log(self, level: str, message: str) -> None:
        clean = llm_client.redact_pii(str(message or ""))
        with self._state_lock:
            self._last_activity = clean[:180]
        if self._on_log is not None:
            try:
                self._on_log(level, clean)
            except Exception:
                pass

    def _emit_queue_event(self, *, pending_count: int = 0, candidate_label: str | None = None) -> None:
        with self._state_lock:
            self._active_candidate_label = candidate_label
            st = self._standalone_state
            stats_copy = dict(self._stats)
            last_act = self._last_activity
        if self._on_event is not None:
            try:
                self._on_event(
                    "event.reply_queue",
                    {
                        "pending_count": max(0, int(pending_count)),
                        "silence_remaining_sec": 0,
                        "silence_total_sec": 4,
                        "active_candidate_label": candidate_label,
                        "state": st,
                        "stats": stats_copy,
                        "last_activity": last_act,
                    },
                )
            except Exception:
                pass

    # ------------------------------------------------------------------ Safety Gate

    def _safety_check(self) -> dict[str, Any] | None:
        """Return blocking alert dict if an anomaly (e.g. CAPTCHA) is active; None when safe to proceed."""
        insp = self.anomaly_monitor.inspect_once(check_screenshot=False, check_selectors=False)
        if insp.anomaly_detected and insp.alert is not None:
            alert_dict = insp.alert.to_dict()
            if self._on_health_alert is not None and not (insp.emitted or insp.deduplicated):
                with contextlib.suppress(Exception):
                    self._on_health_alert(alert_dict)
            return alert_dict
        latched = self.anomaly_monitor.active_alert_dict()
        if latched is not None and latched.get("requires_manual_resume"):
            return latched
        if focus_guard.ENABLED:
            deadline = self._monotonic() + 5.0
            while bool(focus_guard.composition_visible()) and self._monotonic() < deadline:
                self._sleep(0.1)
        return None

    # ------------------------------------------------------------------ Mapping & Cloud RAG

    def _resolve_job_mapping(
        self,
        dialog_job_title: str,
        *,
        allow_active_fallback: bool = False,
    ) -> dict[str, Any]:
        """Map BOSS conversation job title -> Unified Platform ``(company_id, job_id, reply_enabled)``."""
        clean_title = " ".join(str(dialog_job_title or "").split()).strip()
        daily_list: list[dict[str, Any]] = []
        active_map: dict[str, Any] = {}
        if self.platform_client is not None:
            with contextlib.suppress(Exception):
                daily_list = list(self.platform_client.daily_mappings_list() or [])
            with contextlib.suppress(Exception):
                active_map = dict(self.platform_client.active_mapping or {})

        # Check local Preferences overrides as well
        local_disabled: set[str] = set()
        local_lookup: list[dict[str, Any]] = []
        try:
            prefs = self._open_preferences()
            for _acc, entry in (prefs.data.get("accounts") or {}).items():
                if not isinstance(entry, dict):
                    continue
                for rec in entry.get("records") or []:
                    if not isinstance(rec, dict):
                        continue
                    bt = str(rec.get("boss_title") or "").strip()
                    if bt:
                        local_lookup.append(rec)
                        if rec.get("enabled") is False:
                            local_disabled.add(bt)
        except Exception:
            pass

        candidates = list(daily_list)
        if active_map and all(m.get("job_id") != active_map.get("job_id") for m in candidates if isinstance(m, dict)):
            candidates.insert(0, active_map)

        best_map: dict[str, Any] | None = None
        best_score = 0
        if clean_title:
            for m in candidates:
                if not isinstance(m, dict):
                    continue
                m_title = str(m.get("boss_published_title") or m.get("job_title") or "").strip()
                if not m_title:
                    continue
                score = be.match_recommend_job_title(m_title, clean_title)
                if score > best_score:
                    best_score = score
                    best_map = m

        if best_map is None and (allow_active_fallback or not clean_title):
            if active_map and active_map.get("job_id") is not None:
                best_map = active_map
            elif candidates:
                best_map = next((m for m in candidates if isinstance(m, dict) and m.get("job_id") is not None), None)

        if best_map is not None:
            m_title = str(best_map.get("boss_published_title") or best_map.get("job_title") or clean_title or "当前绑定岗位")
            reply_enabled = bool(best_map.get("reply_enabled", True))
            if m_title in local_disabled and not allow_active_fallback:
                reply_enabled = False
            return {
                "mapped": True,
                "reply_enabled": True if allow_active_fallback else reply_enabled,
                "company_id": best_map.get("company_id"),
                "job_id": best_map.get("job_id"),
                "job_title": clean_title or m_title,
                "mapped_boss_title": m_title,
            }

        # Check local preferences fallback
        if clean_title and local_lookup:
            for rec in local_lookup:
                bt = str(rec.get("boss_title") or "").strip()
                if bt and be.match_recommend_job_title(bt, clean_title) > 0:
                    gp = str(rec.get("greeting_position") or "")
                    jid = int(gp.split(":", 1)[1]) if gp.startswith("cloud:") and gp.split(":", 1)[1].isdigit() else None
                    cid_raw = str(rec.get("cloud_company") or "")
                    cid = int(cid_raw) if cid_raw.isdigit() else None
                    return {
                        "mapped": True,
                        "reply_enabled": True if allow_active_fallback else bool(rec.get("enabled", True)),
                        "company_id": cid,
                        "job_id": jid,
                        "job_title": clean_title,
                        "mapped_boss_title": bt,
                    }

        if allow_active_fallback:
            return {
                "mapped": bool(self.platform_client and self.platform_client.can_use_cloud_rag()),
                "reply_enabled": True,
                "company_id": active_map.get("company_id") if active_map else None,
                "job_id": active_map.get("job_id") if active_map else None,
                "job_title": clean_title or "当前对话岗位",
                "mapped_boss_title": clean_title or "当前对话岗位",
            }

        return {
            "mapped": False,
            "reply_enabled": False,
            "company_id": None,
            "job_id": None,
            "job_title": clean_title,
            "mapped_boss_title": "",
        }

    def _build_cloud_engine(self) -> tuple[Any, Callable[[], None]]:
        """Instantiate ``combined_reply`` ``Cloud`` wired to ``PlatformClient`` (or local DPAPI RAG fallback)."""
        import cloud as cloud_mod

        raw_cfg = self.provider.get_settings()
        if hasattr(self.provider, "get_runtime_secrets"):
            sec_plain = self.provider.get_runtime_secrets()
        elif hasattr(self.provider, "get_decrypted_secrets"):
            sec_plain = self.provider.get_decrypted_secrets()
        else:
            sec_plain = {}
        rag_url = str((sec_plain or {}).get("rag_base_url") or "").strip()
        rag_user = str((sec_plain or {}).get("rag_username") or "").strip()
        rag_key = str((sec_plain or {}).get("rag_api_key") or "").strip()

        old_env_key = os.environ.get("BOSS_KB_API_KEY")
        if rag_key:
            os.environ["BOSS_KB_API_KEY"] = rag_key

        def _cleanup() -> None:
            if rag_key:
                if old_env_key is None:
                    os.environ.pop("BOSS_KB_API_KEY", None)
                else:
                    os.environ["BOSS_KB_API_KEY"] = old_env_key

        cfg = {
            "cloud_url": rag_url,
            "cloud_username": rag_user,
            "reply_identity": str(((raw_cfg.get("settings") or {}).get("reply_identity")) or "hr-sim"),
        }
        if self._cloud_factory is not None:
            return self._cloud_factory(cfg, self.platform_client), _cleanup
        return cloud_mod.Cloud(cfg, platform_client=self.platform_client), _cleanup

    def _persist_sent_reply(
        self,
        *,
        candidate_alias: str,
        job_title: str,
        question_summary: str,
        reply_text: str,
        needs_verification: bool,
        turn_fingerprint: str,
    ) -> None:
        now_cn = self._clock().astimezone(CN_TZ).strftime("%Y-%m-%d %H:%M:%S")
        track_label = "公开轨 · 保底待核实" if needs_verification else "公开轨 (external)"
        try:
            prefs = self._open_preferences()
            sent_list = prefs.data.setdefault("sent_replies", [])
            if not isinstance(sent_list, list):
                sent_list = []
                prefs.data["sent_replies"] = sent_list
            sent_list.append(
                {
                    "id": f"reply-{uuid.uuid4().hex[:12]}",
                    "timestamp": now_cn,
                    "candidate_alias": llm_client.redact_pii(candidate_alias),
                    "job_title": str(job_title or ""),
                    "question_summary": llm_client.redact_pii(question_summary)[:160],
                    "reply_text": llm_client.redact_pii(reply_text)[:260],
                    "knowledge_track": track_label,
                    "needs_verification": bool(needs_verification),
                    "turn_fingerprint": turn_fingerprint,
                }
            )
            if len(sent_list) > 500:
                del sent_list[:-500]
            prefs.flush()
        except Exception:
            pass

    def _persist_handoff(
        self,
        *,
        conversation_id: str,
        candidate_alias: str,
        job_title: str,
        question_summary: str,
        reason: str,
    ) -> None:
        now_ts = time.time()
        try:
            store = self._open_store()
            with store.db() as db:
                db.execute(
                    """INSERT INTO handoffs(conversation, question, reason, source, request, created, updated)
                       VALUES (?, ?, ?, ?, '', ?, ?)
                       ON CONFLICT(conversation) DO UPDATE SET
                           question = excluded.question,
                           reason = excluded.reason,
                           source = excluded.source,
                           updated = excluded.updated""",
                    (
                        llm_client.redact_pii(candidate_alias or conversation_id),
                        llm_client.redact_pii(question_summary)[:240],
                        llm_client.redact_pii(reason)[:240],
                        str(job_title or "待确认岗位"),
                        now_ts,
                        now_ts,
                    ),
                )
        except Exception:
            pass

    # ------------------------------------------------------------------ Core Dialog Execution

    def _execute_dialog_reply(
        self,
        dialog: dict[str, Any],
        mapping_info: dict[str, Any],
        *,
        force: bool = False,
        preview_only: bool = False,
    ) -> dict[str, Any]:
        candidate_name = str(dialog.get("candidate_name") or "当前候选人").strip()
        alias = mask_candidate_alias(candidate_name)
        job_title = str(dialog.get("job_title") or mapping_info.get("job_title") or "当前岗位").strip()
        conv_id = str(dialog.get("conversation_id") or be._make_chat_conversation_id(candidate_name, job_title))
        messages = list(dialog.get("messages") or [])
        draft = str(dialog.get("draft") or "").strip()

        if dialog.get("closed"):
            msg = f"会话已关闭（{alias}），无法发送回复"
            self._log("warning", msg)
            return {"ok": False, "action": "skipped", "reason": "conversation_closed", "message": msg}

        if draft and not preview_only:
            msg = f"检测到聊天输入框内已有人工草稿（{alias}），为避免误发已保留草稿"
            self._log("warning", msg)
            return {"ok": False, "action": "manual", "reason": "human_draft_present", "message": msg}

        question = extract_latest_candidate_question(messages, allow_fallback=force)
        if not question and not force:
            return {
                "ok": False,
                "action": "skipped",
                "reason": "latest_message_not_candidate",
                "message": f"会话 {alias} 最新消息不是候选人提问，无需重复回复",
            }

        turn_fp = compute_turn_fingerprint(conv_id, messages)
        if not force and turn_fp in self._replied_fingerprints:
            return {
                "ok": False,
                "action": "skipped",
                "reason": "already_replied_turn",
                "message": f"会话 {alias} 当前轮次已回复过，防重跳过",
            }

        # Ensure messages is non-empty for Cloud.generate even when force=True on an empty/new dialog
        effective_messages = (
            messages
            if messages
            else [{"id": "synthetic-force-0", "role": "candidate", "text": question or "您好，我想了解这个岗位", "kind": "text"}]
        )
        snapshot = {
            "conversation_id": conv_id,
            "candidate_name": candidate_name,
            "candidate_uid": conv_id,
            "candidate_gender": str(dialog.get("candidate_gender") or ""),
            "job_id": str(mapping_info.get("job_id") or "global"),
            "job_title": job_title,
            "platform_job_id": mapping_info.get("job_id"),
            "platform_company_id": mapping_info.get("company_id"),
            "job_recruiting_active": True,
            "messages": effective_messages,
            "draft": "" if preview_only else draft,
        }
        request = {
            "conversation_id": conv_id,
            "snapshot": snapshot,
            "force_reply": bool(force),
            "platform_job_id": mapping_info.get("job_id"),
            "platform_company_id": mapping_info.get("company_id"),
        }

        self._emit_queue_event(pending_count=1, candidate_label=f"{alias} · {job_title}")
        self._log("info", f"正在为 {alias}（{job_title}）检索云端公开轨知识库生成回复...")

        cloud_cli, cleanup = self._build_cloud_engine()
        try:
            gen_result = dict(cloud_cli.generate(request) or {})
            # In explicit force-current-dialog mode, never silently skip courtesy/greeting openers ("您好")
            if force and gen_result.get("action") == "skip" and hasattr(cloud_cli, "_generate_via_platform_knowledge"):
                if cloud_cli.use_platform_knowledge():
                    gen_result = dict(cloud_cli._generate_via_platform_knowledge(request) or {})
        except Exception as exc:
            err_msg = f"云端知识库生成回复失败（{alias}）：{llm_client.redact_pii(str(exc))[:120]}"
            self._log("error", err_msg)
            return {"ok": False, "action": "error", "reason": f"cloud_generate_failed:{exc}", "message": err_msg}
        finally:
            if hasattr(cloud_cli, "flush_platform_hooks"):
                with contextlib.suppress(Exception):
                    cloud_cli.flush_platform_hooks(timeout=1.5)
            cleanup()

        action = str(gen_result.get("action") or "manual")
        if action == "skip":
            skip_reason = str(gen_result.get("reason") or "skipped_by_policy")
            with self._state_lock:
                self._stats["skipped"] += 1
            self._replied_fingerprints.add(turn_fp)
            self._log("info", f"会话 {alias} 无需自动追发（{skip_reason}）")
            return {"ok": True, "action": "skipped", "reason": skip_reason, "candidate_alias": alias, "job_title": job_title}

        if action != "reply":
            handoff_reason = str(gen_result.get("text") or gen_result.get("reason") or "需人工确认后回复")
            with self._state_lock:
                self._stats["handoffs"] += 1
            if not preview_only:
                self._replied_fingerprints.add(turn_fp)
                self._persist_handoff(
                    conversation_id=conv_id,
                    candidate_alias=alias,
                    job_title=job_title,
                    question_summary=question,
                    reason=handoff_reason,
                )
            self._log("warning", f"已转人工接管 {alias}（{job_title}）：{handoff_reason}")
            return {
                "ok": False,
                "action": "manual",
                "reason": "manual_handoff",
                "candidate_alias": alias,
                "job_title": job_title,
                "question_summary": llm_client.redact_pii(question)[:160],
                "reply_text": "",
                "message": f"已转人工处理（{alias}）：{handoff_reason}",
            }

        raw_segments = gen_result.get("segments")
        if isinstance(raw_segments, list) and raw_segments:
            segments = [str(s).strip() for s in raw_segments if str(s).strip()]
        else:
            txt = str(gen_result.get("text") or "").strip()
            segments = [txt] if txt else []
        if not segments:
            return {
                "ok": False,
                "action": "error",
                "reason": "empty_reply_segments",
                "message": f"知识库未返回可发送的回复文本（{alias}）",
            }

        full_reply_text = " ".join(segments)
        needs_verification = bool(gen_result.get("needs_verification", False))

        if preview_only:
            self._log("info", f"[预览] 当前对话框 {alias}（{job_title}）拟回复：{full_reply_text}")
            return {
                "ok": True,
                "preview_only": True,
                "action": "preview",
                "candidate_alias": alias,
                "job_title": job_title,
                "question_summary": llm_client.redact_pii(question)[:160],
                "reply_text": llm_client.redact_pii(full_reply_text),
                "segments": [llm_client.redact_pii(s) for s in segments],
                "needs_verification": needs_verification,
                "message": f"已生成预览回复（{alias}）：{llm_client.redact_pii(full_reply_text)[:120]}",
            }

        alert = self._safety_check()
        if alert is not None:
            msg = f"发送前检测到异常/人机验证（{alert.get('code')}），已立即安全冻结"
            self._log("warning", msg)
            return {
                "ok": False,
                "action": "frozen",
                "reason": f"anomaly:{alert.get('code')}",
                "active_alert": alert,
                "message": msg,
            }

        send_res = self.boss.send_chat_reply_segments(segments, expected_candidate_name=candidate_name)
        if not send_res.get("ok"):
            err_reason = str(send_res.get("reason") or "send_failed")
            msg = f"发送回复未确认成功（{alias}）：{err_reason}"
            self._log("warning", msg)
            return {
                "ok": False,
                "action": "error",
                "reason": err_reason,
                "candidate_alias": alias,
                "job_title": job_title,
                "reply_text": llm_client.redact_pii(full_reply_text),
                "message": msg,
            }

        self._replied_fingerprints.add(turn_fp)
        with self._state_lock:
            self._stats["replied"] += 1
            if needs_verification:
                self._stats["fallback_replied"] += 1
        self._persist_sent_reply(
            candidate_alias=alias,
            job_title=job_title,
            question_summary=question,
            reply_text=full_reply_text,
            needs_verification=needs_verification,
            turn_fingerprint=turn_fp,
        )
        self._emit_queue_event(pending_count=0, candidate_label=None)

        if needs_verification:
            log_msg = f"知识库待核实，已向 {alias}（{job_title}）发送保底话术并上报未答问题单：{full_reply_text[:90]}"
        else:
            log_msg = f"已自动回复 {alias}（{job_title}）：{full_reply_text[:90]}"
        self._log("info", log_msg)

        return {
            "ok": True,
            "preview_only": False,
            "action": "replied",
            "candidate_alias": alias,
            "job_title": job_title,
            "question_summary": llm_client.redact_pii(question)[:160],
            "reply_text": llm_client.redact_pii(full_reply_text),
            "segments": [llm_client.redact_pii(s) for s in segments],
            "needs_verification": needs_verification,
            "message": llm_client.redact_pii(log_msg),
        }

    # ------------------------------------------------------------------ Public Operations

    def process_unread_round(
        self,
        *,
        trigger: str = "poll",
        max_conversations: int = 6,
    ) -> dict[str, Any]:
        """Scan BOSS「消息」unread conversations and reply to all eligible threads in one round."""
        with self.ui_lock:
            alert = self._safety_check()
            if alert is not None:
                return {
                    "ok": False,
                    "reason": f"anomaly:{alert.get('code')}",
                    "active_alert": alert,
                    "replied_count": 0,
                    "navigated_chat": False,
                }

            badge_count = 0
            with contextlib.suppress(Exception):
                badge_count = max(0, int(self.boss.read_unread_chat_badge(refresh_state=True) or 0))

            nav_res = self.boss.ensure_chat_page()
            if not nav_res.get("ok"):
                if trigger != "standalone_poll":
                    self._log("warning", f"自动回复切换「消息」页未就绪：{nav_res.get('reason')}")
                return {
                    "ok": False,
                    "reason": str(nav_res.get("reason") or "chat_page_unavailable"),
                    "replied_count": 0,
                    "navigated_chat": bool(nav_res.get("navigated")),
                }

            navigated_chat = bool(nav_res.get("navigated")) or nav_res.get("previous_module") != "chat"
            conversations = self.boss.scan_chat_conversations(recover_unread_tab=(badge_count > 0))
            unread_items = [c for c in conversations if c.get("is_unread")]

            with self._state_lock:
                self._stats["scanned_rounds"] += 1
                self._stats["unread_detected"] += len(unread_items)
                self._last_scan_at = self._clock().astimezone(CN_TZ).strftime("%H:%M:%S")
                rounds = self._stats["scanned_rounds"]

            if unread_items or badge_count > 0 or trigger != "standalone_poll" or rounds == 1 or rounds % 15 == 0:
                self._log(
                    "info",
                    f"扫描消息列表（{trigger}）：未读红点={badge_count}，可见会话={len(conversations)}，待处理未读={len(unread_items)}",
                )

            # Also inspect currently open selected dialog if a candidate just replied inside the active thread
            targets: list[dict[str, Any]] = list(unread_items)
            selected_item = next((c for c in conversations if c.get("is_selected") and not c.get("is_unread")), None)
            if selected_item is not None and not targets:
                cur_dlg = self.boss.read_current_chat_dialog()
                if cur_dlg.get("ok") and not cur_dlg.get("closed") and not str(cur_dlg.get("draft") or "").strip():
                    msgs = cur_dlg.get("messages") or []
                    if msgs and msgs[-1].get("role") == "candidate":
                        fp = compute_turn_fingerprint(str(cur_dlg.get("conversation_id") or ""), msgs)
                        if fp not in self._replied_fingerprints:
                            targets.append(selected_item)

            replied_count = 0
            outcomes: list[dict[str, Any]] = []
            for idx, item in enumerate(targets[: max(1, int(max_conversations))]):
                alert = self._safety_check()
                if alert is not None:
                    break
                cand_name = str(item.get("candidate_name") or "候选人")
                alias = mask_candidate_alias(cand_name)
                row_job = str(item.get("job_title") or "")
                mapping_info = self._resolve_job_mapping(row_job, allow_active_fallback=False)
                if not mapping_info.get("reply_enabled"):
                    self._log("info", f"跳过未启用自动回复的岗位会话：{alias}（{row_job or '未映射岗位'}）")
                    continue

                self._emit_queue_event(pending_count=max(1, len(targets) - idx), candidate_label=f"{alias} · {row_job}")
                self._log("info", f"进入未读候选人会话：{alias}（{row_job or mapping_info.get('job_title')}）")
                dialog = self.boss.open_chat_conversation(item)
                if not dialog.get("ok"):
                    self._log("warning", f"未能打开会话 {alias}：{dialog.get('reason')}")
                    continue

                # Re-resolve mapping if dialog header revealed full job title
                dlg_job = str(dialog.get("job_title") or row_job)
                if dlg_job and dlg_job != row_job:
                    refreshed_map = self._resolve_job_mapping(dlg_job, allow_active_fallback=False)
                    if refreshed_map.get("mapped"):
                        mapping_info = refreshed_map
                    if not mapping_info.get("reply_enabled"):
                        continue

                res = self._execute_dialog_reply(dialog, mapping_info, force=False, preview_only=False)
                outcomes.append(res)
                if res.get("ok") and res.get("action") == "replied":
                    replied_count += 1

            self._emit_queue_event(pending_count=0, candidate_label=None)
            return {
                "ok": True,
                "badge_count": badge_count,
                "scanned_count": len(conversations),
                "unread_count": len(unread_items),
                "replied_count": replied_count,
                "navigated_chat": navigated_chat,
                "outcomes": outcomes,
            }

    def force_reply_current_dialog(
        self,
        *,
        preview_only: bool = False,
        active_run_id: str | None = None,
    ) -> dict[str, Any]:
        """Force-generate and send (or preview) a reply directly in the currently open BOSS chat dialog."""
        with self.ui_lock:
            clear_res = clear_stale_anomalies_safely(self.anomaly_monitor, run_id=active_run_id)
            if clear_res["cleared_codes"]:
                self._log("info", f"已自动清理残留异常状态：{', '.join(clear_res['cleared_codes'])}")
            if not clear_res["ok"]:
                alert = clear_res["active_alert"] or {}
                code = str(alert.get("code") or "anomaly_active")
                msg = f"检测到未解除的真实异常/人机验证（{alert.get('title') or code}），已按安全红线保持冻结"
                self._log("warning", msg)
                return {
                    "ok": False,
                    "action": "frozen",
                    "reason": f"anomaly_active:{code}",
                    "active_alert": alert,
                    "cleared_anomalies": clear_res["cleared_codes"],
                    "message": msg,
                }

            state_info = self.boss.detect_state(ax_timeout_s=0.4)
            if state_info.get("state") != "workbench_ready":
                msg = f"BOSS 客户端当前未就绪（{state_info.get('state')}），请先登录并打开聊天对话框"
                self._log("warning", msg)
                return {
                    "ok": False,
                    "action": "error",
                    "reason": f"boss_not_ready:{state_info.get('state')}",
                    "cleared_anomalies": clear_res["cleared_codes"],
                    "message": msg,
                }

            dialog = self.boss.read_current_chat_dialog()
            if not dialog.get("ok"):
                msg = str(
                    dialog.get("message")
                    or "未读取到当前打开的 BOSS 聊天对话框，请先在 BOSS「消息」页点开目标候选人对话"
                )
                self._log("warning", msg)
                return {
                    "ok": False,
                    "action": "error",
                    "reason": str(dialog.get("reason") or "no_open_chat_dialog"),
                    "cleared_anomalies": clear_res["cleared_codes"],
                    "message": msg,
                }

            mapping_info = self._resolve_job_mapping(
                str(dialog.get("job_title") or ""),
                allow_active_fallback=True,
            )
            res = self._execute_dialog_reply(
                dialog,
                mapping_info,
                force=True,
                preview_only=preview_only,
            )
            res["cleared_anomalies"] = clear_res["cleared_codes"]
            return res

    # ------------------------------------------------------------------ Standalone Background Hosting

    def status(self, *, combined_active: bool = False) -> dict[str, Any]:
        with self._state_lock:
            st = self._standalone_state
            effective_state = "combined" if (combined_active and st == "idle") else st
            return {
                "ok": True,
                "state": effective_state,
                "standalone_state": st,
                "combined_active": bool(combined_active),
                "poll_interval_sec": self.poll_interval_s,
                "last_scan_at": self._last_scan_at,
                "last_activity": self._last_activity,
                "active_candidate_label": self._active_candidate_label,
                "stats": dict(self._stats),
            }

    def start_standalone(self) -> dict[str, Any]:
        with self._state_lock:
            if self._standalone_state == "running" and self._thread is not None and self._thread.is_alive():
                return self.status()
            if self._standalone_state == "paused" and self._thread is not None and self._thread.is_alive():
                self._pause_event.clear()
                self._standalone_state = "running"
                self._wake_event.set()
                self._log("info", "已恢复独立自动回复托管监听")
                return self.status()

            self._stop_event.clear()
            self._pause_event.clear()
            self._wake_event.clear()
            self._standalone_state = "running"
            t = threading.Thread(target=self._standalone_worker, name="electron-auto-reply-loop", daemon=True)
            self._thread = t
            t.start()
        self._log("info", "已启动独立自动回复托管：高频监听 BOSS「消息」未读红点与候选人新消息")
        self._emit_queue_event(pending_count=0, candidate_label=None)
        return self.status()

    def pause_standalone(self) -> dict[str, Any]:
        with self._state_lock:
            if self._standalone_state == "running":
                self._pause_event.set()
                self._standalone_state = "paused"
                self._wake_event.set()
                self._log("info", "独立自动回复托管已暂停")
        self._emit_queue_event(pending_count=0, candidate_label=None)
        return self.status()

    def resume_standalone(self) -> dict[str, Any]:
        return self.start_standalone()

    def stop_standalone(self, *, join_timeout: float = 2.0) -> dict[str, Any]:
        t: threading.Thread | None = None
        with self._state_lock:
            was_active = self._standalone_state != "idle"
            self._stop_event.set()
            self._pause_event.clear()
            self._wake_event.set()
            self._standalone_state = "idle"
            t = self._thread
            self._thread = None
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=max(0.1, float(join_timeout)))
        if was_active:
            self._log("info", "独立自动回复托管已终止")
        self._emit_queue_event(pending_count=0, candidate_label=None)
        return self.status()

    def _standalone_worker(self) -> None:
        while not self._stop_event.is_set():
            if self._pause_event.is_set():
                self._wake_event.wait(timeout=0.4)
                self._wake_event.clear()
                continue
            try:
                res = self.process_unread_round(trigger="standalone_poll")
                if str(res.get("reason") or "").startswith("anomaly:"):
                    with self._state_lock:
                        self._pause_event.set()
                        self._standalone_state = "paused"
                    self._log("warning", f"自动回复检测到异常冻结，已自动暂停：{res.get('reason')}")
                    self._emit_queue_event(pending_count=0, candidate_label=None)
            except Exception as exc:
                self._log("warning", f"自动回复轮询异常：{type(exc).__name__}: {exc}")
            self._wake_event.wait(timeout=self.poll_interval_s)
            self._wake_event.clear()
