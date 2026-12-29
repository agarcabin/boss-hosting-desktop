"""Multi-slot scheduled hosting configuration, evaluation, and manual-stop tracking.

Persists per-account schedule configuration atomically under ``hosting_schedule.json``.
Pure stdlib, deterministic with injectable clock for unit tests.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import tempfile
import threading
from typing import Any, Callable
import uuid

CN_TZ = timezone(timedelta(hours=8))
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
DEFAULT_ACCOUNT_KEY = "__default__"


def parse_hhmm(raw: Any) -> tuple[int, str] | None:
    """Parse ``HH:MM`` into ``(minutes_since_midnight, normalized_str)`` or ``None``."""
    text = str(raw or "").strip()
    m = _TIME_RE.match(text)
    if not m:
        return None
    hh = int(m.group(1))
    mm = int(m.group(2))
    return hh * 60 + mm, f"{hh:02d}:{mm:02d}"


def format_mode_label(greet_enabled: bool, reply_enabled: bool) -> str:
    if greet_enabled and reply_enabled:
        return "打招呼 + 回复"
    if greet_enabled:
        return "仅打招呼"
    if reply_enabled:
        return "仅回复"
    return "未勾选"


def resolve_mode_key(greet_enabled: bool, reply_enabled: bool) -> str | None:
    if greet_enabled and reply_enabled:
        return "combined"
    if greet_enabled:
        return "greeting_only"
    if reply_enabled:
        return "reply_only"
    return None


def validate_and_normalize_slots(raw_slots: Any) -> tuple[list[dict[str, Any]], str | None]:
    """Validate and normalize schedule slot list. Returns ``(slots, error_message_zh)``."""
    if raw_slots is None:
        return [], None
    if not isinstance(raw_slots, list):
        return [], "时段列表格式无效"
    if len(raw_slots) > 24:
        return [], "最多支持配置 24 个定时时段"

    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_slots, start=1):
        if not isinstance(item, dict):
            return [], f"第 {idx} 个时段配置格式无效"
        slot_id = str(item.get("id") or "").strip()[:48] or f"slot-{uuid.uuid4().hex[:8]}"
        if slot_id in seen_ids:
            slot_id = f"slot-{uuid.uuid4().hex[:8]}"
        seen_ids.add(slot_id)

        enabled = bool(item.get("enabled", True))
        parsed_start = parse_hhmm(item.get("start_time"))
        parsed_end = parse_hhmm(item.get("end_time"))
        if parsed_start is None or parsed_end is None:
            return [], f"第 {idx} 个时段的时间格式不正确，请使用 24 小时制（如 09:00）"
        start_min, start_str = parsed_start
        end_min, end_str = parsed_end
        if start_min == end_min:
            return [], f"第 {idx} 个时段的开始时间与结束时间不能相同（{start_str}）"

        greet_enabled = bool(item.get("greet_enabled", True))
        reply_enabled = bool(item.get("reply_enabled", True))
        if not greet_enabled and not reply_enabled:
            return [], f"第 {idx} 个时段请至少勾选「打招呼」或「回复」中的一项"

        keys = item.get("job_keys", [])
        if not isinstance(keys, list) or len(keys) > 200 or any(
            not isinstance(k, str) or not k.strip() or len(k) > 512 for k in keys
        ):
            return [], f"第 {idx} 个时段的岗位范围无效"
        normalized.append(
            {
                "id": slot_id,
                **({"job_keys": list(dict.fromkeys(keys))} if keys else {}),
                "enabled": enabled,
                "start_time": start_str,
                "end_time": end_str,
                "greet_enabled": greet_enabled,
                "reply_enabled": reply_enabled,
            }
        )
    return normalized, None


def restrict_greetings(rows, keys):
    """A missing selection must never fall back to greeting every job."""
    if not keys:
        return rows
    selected = set(keys)
    return [{**row, "auto_greet": bool(row.get("auto_greet") and (
        ("id:" + str(row["boss_job_id"]) if row.get("boss_job_id") else row.get("boss_job_key")) in selected
    ))} for row in rows]


def _slot_match_instance(slot: dict[str, Any], now_dt: datetime) -> str | None:
    """Return the instance key if ``slot`` is active at ``now_dt``, else ``None``."""
    if not slot.get("enabled", True):
        return None
    ps = parse_hhmm(slot.get("start_time"))
    pe = parse_hhmm(slot.get("end_time"))
    if ps is None or pe is None:
        return None
    s_min, s_str = ps
    e_min, e_str = pe
    if s_min == e_min:
        return None
    now_min = now_dt.hour * 60 + now_dt.minute
    slot_id = str(slot.get("id") or "")
    if s_min < e_min:
        if s_min <= now_min < e_min:
            return f"{now_dt.date().isoformat()}|{slot_id}|{s_str}-{e_str}"
        return None
    # Overnight slot (e.g. 22:00 - 02:00)
    if now_min >= s_min:
        return f"{now_dt.date().isoformat()}|{slot_id}|{s_str}-{e_str}"
    if now_min < e_min:
        prev_day = (now_dt.date() - timedelta(days=1)).isoformat()
        return f"{prev_day}|{slot_id}|{s_str}-{e_str}"
    return None


def _find_next_slot(slots: list[dict[str, Any]], now_dt: datetime) -> dict[str, Any] | None:
    """Find the nearest upcoming enabled slot after ``now_dt``."""
    now_min = now_dt.hour * 60 + now_dt.minute
    best_delta: int | None = None
    best_info: dict[str, Any] | None = None
    for slot in slots:
        if not slot.get("enabled", True):
            continue
        ps = parse_hhmm(slot.get("start_time"))
        pe = parse_hhmm(slot.get("end_time"))
        if ps is None or pe is None or ps[0] == pe[0]:
            continue
        s_min, s_str = ps
        _, e_str = pe
        is_tomorrow = s_min <= now_min
        delta = (s_min - now_min) if not is_tomorrow else (1440 - now_min + s_min)
        if best_delta is None or delta < best_delta:
            best_delta = delta
            greet_en = bool(slot.get("greet_enabled", True))
            reply_en = bool(slot.get("reply_enabled", True))
            best_info = {
                "id": slot.get("id", ""),
                "start_time": s_str,
                "end_time": e_str,
                "greet_enabled": greet_en,
                "reply_enabled": reply_en,
                "mode": resolve_mode_key(greet_en, reply_en),
                "mode_label": format_mode_label(greet_en, reply_en),
                "is_tomorrow": is_tomorrow,
                "starts_in_minutes": delta,
            }
    return best_info


class HostingScheduleStore:
    """Thread-safe persistent multi-slot schedule store & evaluator."""

    def __init__(
        self,
        path: Path,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.path = Path(path)
        self._clock = clock or (lambda: datetime.now(CN_TZ))
        self._lock = threading.RLock()
        self._manual_aborted: dict[str, set[str]] = {}
        self._data: dict[str, Any] = self._load()

    def _now(self) -> datetime:
        dt = self._clock()
        if dt.tzinfo is None:
            return dt.replace(tzinfo=CN_TZ)
        return dt.astimezone(CN_TZ)

    def _load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"version": 1, "accounts": {}}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("accounts"), dict):
                return raw
        except Exception:
            pass
        return {"version": 1, "accounts": {}}

    def _save_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self._data, ensure_ascii=False, indent=2)
        fd, tmp_name = tempfile.mkstemp(prefix=".sched-", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, self.path)
        finally:
            if os.path.exists(tmp_name):
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass

    @staticmethod
    def _acct(account_key: str | None) -> str:
        text = str(account_key or "").strip()
        return text or DEFAULT_ACCOUNT_KEY

    def get_config(self, account_key: str | None = None) -> dict[str, Any]:
        acct = self._acct(account_key)
        with self._lock:
            entry = self._data.get("accounts", {}).get(acct)
            if not isinstance(entry, dict):
                return {"enabled": False, "armed": False, "reply_scope": "all_day", "slots": [], "updated_at": None}
            slots, err = validate_and_normalize_slots(entry.get("slots"))
            if err:
                slots = []
            return {
                "enabled": bool(entry.get("enabled", False)),
                # Older plans have no proof of an explicit click on Start.
                "armed": bool(entry.get("enabled") and entry.get("armed") is True),
                # Do not extend an already enabled legacy plan beyond its saved hours.
                "reply_scope": entry.get("reply_scope", "slots" if entry.get("enabled") else "all_day"),
                "slots": slots,
                "updated_at": entry.get("updated_at"),
            }

    def save_config(
        self,
        account_key: str | None,
        *,
        enabled: bool,
        slots: Any,
        reply_scope: str | None = None,
        armed: bool = False,
    ) -> tuple[dict[str, Any] | None, str | None]:
        norm_slots, err = validate_and_normalize_slots(slots)
        if err is not None:
            return None, err
        acct = self._acct(account_key)
        now_iso = self._now().replace(microsecond=0).isoformat()
        with self._lock:
            accounts = self._data.setdefault("accounts", {})
            prev = accounts.get(acct) if isinstance(accounts.get(acct), dict) else {}
            armed = bool(enabled and armed and any(slot["enabled"] for slot in norm_slots))
            if reply_scope is None:
                reply_scope = self.get_config(acct)["reply_scope"]
            if reply_scope not in ("all_day", "slots"):
                return None, "回复范围无效，请选择全天回复或时段内回复"
            accounts[acct] = {
                "reply_scope": reply_scope,
                "enabled": bool(enabled),
                "armed": armed,
                "slots": norm_slots,
                "updated_at": now_iso,
            }
            try:
                self._save_locked()
            except Exception:
                accounts[acct] = prev
                raise
            if armed:
                self._manual_aborted.pop(acct, None)
            return (
                {
                    "enabled": bool(enabled),
                    "armed": armed,
                    "reply_scope": reply_scope,
                    "slots": [dict(s) for s in norm_slots],
                    "updated_at": now_iso,
                },
                None,
            )

    def _prune_aborted_locked(self, acct: str, now_dt: datetime) -> set[str]:
        aborted = self._manual_aborted.get(acct)
        if not aborted:
            return set()
        today_str = now_dt.date().isoformat()
        yesterday_str = (now_dt.date() - timedelta(days=1)).isoformat()
        tomorrow_str = (now_dt.date() + timedelta(days=1)).isoformat()
        kept = {k for k in aborted if k.partition("|")[0] in (yesterday_str, today_str, tomorrow_str)}
        self._manual_aborted[acct] = kept
        return set(kept)

    @staticmethod
    def _gap_key(slots: list[dict[str, Any]], now: datetime) -> str:
        # Tie a stop between windows to the next start, even across midnight.
        upcoming = _find_next_slot(slots, now)
        if not upcoming:
            return ""
        day = now.date() + timedelta(days=int(upcoming["is_tomorrow"]))
        return f"{day}|gap|{upcoming['start_time']}"

    def mark_manual_stop(self, account_key: str | None, *, now: datetime | None = None) -> list[str]:
        """Mark all currently active slot instances as manually stopped for today."""
        acct = self._acct(account_key)
        now_dt = now if now is not None else self._now()
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=CN_TZ)
        else:
            now_dt = now_dt.astimezone(CN_TZ)
        with self._lock:
            cfg = self.get_config(acct)
            if not cfg["armed"]:
                return []
            marked: list[str] = []
            aborted = self._manual_aborted.setdefault(acct, set())
            for slot in cfg["slots"]:
                inst = _slot_match_instance(slot, now_dt)
                if inst:
                    aborted.add(inst)
                    marked.append(inst)
            if cfg["reply_scope"] == "all_day":
                gap = self._gap_key(cfg["slots"], now_dt)
                if gap:
                    aborted.add(gap)
                    marked.append(gap)
            self._prune_aborted_locked(acct, now_dt)
            return marked

    def clear_manual_stop(self, account_key: str | None) -> None:
        acct = self._acct(account_key)
        with self._lock:
            self._manual_aborted.pop(acct, None)

    def evaluate(
        self,
        account_key: str | None = None,
        *,
        now: datetime | None = None,
        managed_running: bool = False,
        actual_running: bool = False,
        blocked_by_anomaly: bool = False,
    ) -> dict[str, Any]:
        """Evaluate current schedule state and build a pure-Chinese status summary."""
        acct = self._acct(account_key)
        now_dt = now if now is not None else self._now()
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=CN_TZ)
        else:
            now_dt = now_dt.astimezone(CN_TZ)

        with self._lock:
            cfg = self.get_config(acct)
            aborted = self._prune_aborted_locked(acct, now_dt)

        enabled = cfg["armed"]
        slots: list[dict[str, Any]] = cfg["slots"]
        enabled_slots = [s for s in slots if s.get("enabled", True)]

        active_matches: list[tuple[dict[str, Any], str]] = []
        if enabled:
            for slot in enabled_slots:
                inst = _slot_match_instance(slot, now_dt)
                if inst:
                    active_matches.append((slot, inst))

        active_slots = [s for s, _ in active_matches]
        active_instances = [inst for _, inst in active_matches]
        unaborted_matches = [(s, inst) for s, inst in active_matches if inst not in aborted]

        all_day = enabled and bool(enabled_slots) and cfg["reply_scope"] == "all_day"
        between = all_day and not active_matches
        manual_stopped_current = bool(active_matches and not unaborted_matches) or (
            between and self._gap_key(enabled_slots, now_dt) in aborted
        )
        active = bool(unaborted_matches) or (between and not manual_stopped_current)

        effective_slots = [s for s, _ in unaborted_matches] if unaborted_matches else active_slots
        greet_enabled = any(bool(s.get("greet_enabled")) for s in effective_slots) if effective_slots else False
        reply_enabled = all_day or any(s.get("reply_enabled") for s in effective_slots)
        # Unrestricted slots dominate; otherwise the active ranges contribute a union.
        greeting_slots = [s for s in effective_slots if s.get("greet_enabled")]
        job_keys = sorted({key for s in greeting_slots for key in s["job_keys"]}) if (
            unaborted_matches and greeting_slots and all(s.get("job_keys") for s in greeting_slots)
        ) else []
        mode = resolve_mode_key(greet_enabled, reply_enabled)
        mode_label = format_mode_label(greet_enabled, reply_enabled) if mode else ""
        upcoming = [dict(s, reply_enabled=True) for s in enabled_slots] if all_day else enabled_slots
        next_slot = _find_next_slot(upcoming, now_dt) if enabled else None
        next_greet = _find_next_slot([s for s in upcoming if s["greet_enabled"]], now_dt) if enabled else None

        window_label = "全天回复" if between else ""
        if effective_slots:
            if len(effective_slots) == 1:
                window_label = f"{effective_slots[0]['start_time']}–{effective_slots[0]['end_time']}"
            else:
                ranges = " / ".join(f"{s['start_time']}–{s['end_time']}" for s in effective_slots[:2])
                window_label = f"{ranges} 等 {len(effective_slots)} 个时段" if len(effective_slots) > 2 else ranges

        if cfg["enabled"] and not enabled:
            summary_text = "尚未启动，点击「开始托管」后生效"
        elif not enabled:
            summary_text = "定时运行未开启"
        elif not enabled_slots:
            summary_text = "已开启定时运行，请至少添加一个有效时段"
        elif blocked_by_anomaly and active:
            summary_text = "当前存在待处理异常告警，定时运行已暂停等待恢复"
        elif manual_stopped_current:
            if next_slot:
                day_prefix = "明日 " if next_slot["is_tomorrow"] else ""
                summary_text = (
                    f"本时段已手动停止，下个时段：{day_prefix}{next_slot['start_time']} 开始（{next_slot['mode_label']}）"
                )
            else:
                summary_text = "本时段已手动停止，将在下个时段自动恢复"
        elif between:
            summary_text = "全天回复中" if actual_running else "已开启全天回复"
            if next_greet:
                day_prefix = "明日 " if next_greet["is_tomorrow"] else ""
                summary_text += f" · {day_prefix}{next_greet['start_time']} 开始打招呼"
        elif active_matches:
            if actual_running or managed_running:
                summary_text = f"当前定时运行中：{window_label}（{mode_label}）"
            else:
                summary_text = f"已进入定时时段：{window_label}（{mode_label}），即将自动启动"
        elif next_slot:
            day_prefix = "明日 " if next_slot["is_tomorrow"] else ""
            summary_text = f"等待下个时段：{day_prefix}{next_slot['start_time']} 开始（{next_slot['mode_label']}）"
        else:
            summary_text = "已开启定时运行，当前不在运行时段内"

        return {
            "enabled": enabled,
            "armed": enabled,
            "reply_scope": cfg["reply_scope"],
            "active": active,
            "in_window": bool(active_matches),
            "manual_stopped_current": manual_stopped_current,
            "blocked_by_anomaly": bool(blocked_by_anomaly),
            "managed_running": bool(managed_running),
            "greet_enabled": bool(greet_enabled) if unaborted_matches else False,
            "reply_enabled": bool(reply_enabled) if active else False,
            "mode": mode if active else None,
            "job_keys": job_keys,
            "next_greet": next_greet,
            "mode_label": mode_label,
            "window_label": window_label,
            "active_slots": [dict(s) for s in active_slots],
            "active_instances": list(active_instances),
            "next_slot": next_slot,
            "summary_text": summary_text,
        }
