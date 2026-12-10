"""Boss Hosting Desktop JSON-RPC 2.0 Sidecar Server.

Provides the complete RPC surface agreed with the Tauri 2 Rust/React host:
- Auth: ``auth.hello`` (mandatory first frame, Bearer token via stdin, disconnect on failure)
- System: ``system.health``, ``system.wake_boss``, ``system.self_check``,
  ``system.recall_boss``
- Anomaly: ``anomaly.status``, ``anomaly.acknowledge``
- Config: ``config.get``, ``config.save``, ``config.import_rag_file``,
  ``config.test_llm``, ``config.test_rag``
- Jobs: ``jobs.list``, ``jobs.get``, ``jobs.update_switches``
- Run: ``run.status``, ``run.start``, ``run.pause``, ``run.resume``, ``run.stop``,
  ``run.switch_display``
- Reply: ``reply.mappings.get``, ``reply.mappings.save``, ``reply.takeovers.list``
- Diagnostics: ``logs.recent``, ``diagnostics.export``
- Async Push Events: ``event.run_state``, ``event.reply_queue``, ``event.boss_window``,
  ``event.log``, ``event.health_alert``
"""
from __future__ import annotations

import argparse
from collections import deque
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any, Callable
from zipfile import ZIP_DEFLATED, ZipFile

_ENGINE_ROOT = str(Path(__file__).resolve().parents[1])
if _ENGINE_ROOT not in sys.path:
    sys.path.insert(0, _ENGINE_ROOT)

_REPLY_BACKEND = str(Path(__file__).resolve().parents[1] / "combined_reply" / "backend" / "scripts")
if _REPLY_BACKEND not in sys.path:
    sys.path.insert(0, _REPLY_BACKEND)

from adapters.boss_electron import BossElectronAdapter  # noqa: E402
import anomaly_monitor as anomaly_mod  # noqa: E402
import config_provider  # noqa: E402
from hosting_sidecar import protocol  # noqa: E402
import ledger  # noqa: E402
import llm_client  # noqa: E402
import state_paths  # noqa: E402

PUSH_EVENT_METHODS = frozenset({
    "event.run_state",
    "event.reply_queue",
    "event.boss_window",
    "event.log",
    "event.health_alert",
})


def _load_version() -> dict[str, str]:
    version_file = state_paths.engine_root() / "version.json"
    if version_file.is_file():
        try:
            data = json.loads(version_file.read_text(encoding="utf-8-sig"))
            return {
                "name": str(data.get("name", "boss-hosting-desktop")),
                "version": str(data.get("version", "0.1.0")),
                "updated_at": str(data.get("updated_at", "")),
            }
        except (OSError, ValueError):
            pass
    return {"name": "boss-hosting-desktop", "version": "0.1.0", "updated_at": ""}


class SidecarServer:
    """Stateful NDJSON JSON-RPC 2.0 Sidecar service."""

    def __init__(
        self,
        *,
        bearer_token: str,
        provider: config_provider.ConfigProvider | None = None,
        boss_adapter: BossElectronAdapter | None = None,
        db_path: Path | str | None = None,
        reply_db_path: Path | str | None = None,
        reply_prefs_root: Path | str | None = None,
        llm_factory: Callable[[config_provider.ConfigProvider], llm_client.LLMClient] | None = None,
        rag_tester: Callable[[dict[str, str]], dict[str, Any]] | None = None,
        display_switcher: Callable[[Any, str], dict[str, Any]] | None = None,
        boss_recaller: Callable[[], dict[str, Any]] | None = None,
        anomaly_monitor: anomaly_mod.AnomalyMonitor | None = None,
        monitor_interval_seconds: float = anomaly_mod.DEFAULT_POLL_INTERVAL_SECONDS,
        auto_start_monitor: bool = False,
        max_log_entries: int = 500,
    ) -> None:
        if not protocol.is_valid_bearer_token(bearer_token):
            raise ValueError("bearer_token_must_be_64_hex_chars")
        self._bearer_token = bearer_token.lower()
        self.provider = provider or config_provider.LocalDesktopConfigProvider()
        self.boss = boss_adapter or BossElectronAdapter()
        self.db_path = Path(db_path) if db_path is not None else state_paths.ledger_db_path()
        self.reply_db_path = Path(reply_db_path) if reply_db_path is not None else state_paths.reply_db_path()
        self.reply_prefs_root = Path(reply_prefs_root) if reply_prefs_root is not None else None
        self._llm_factory = llm_factory
        self._rag_tester = rag_tester
        self._display_switcher = display_switcher
        self._boss_recaller = boss_recaller

        self._lock = threading.RLock()
        self._logs: deque[dict[str, Any]] = deque(maxlen=max(50, int(max_log_entries)))
        self._connections: set[protocol.RpcConnection] = set()
        self._active_run_id: str | None = None
        self._started_at = time.time()
        self._health_alerts: list[dict[str, Any]] = []
        self._display_side = "primary"

        if anomaly_monitor is not None:
            self.anomaly_monitor = anomaly_monitor
            if self.anomaly_monitor._on_alert is None:
                self.anomaly_monitor._on_alert = self.emit_health_alert
            if self.anomaly_monitor._on_freeze is None:
                self.anomaly_monitor._on_freeze = self._on_anomaly_freeze
            if self.anomaly_monitor._get_active_run_id is None:
                self.anomaly_monitor._get_active_run_id = lambda: self._active_run_id
            if self.anomaly_monitor.db_path is None:
                self.anomaly_monitor.db_path = self.db_path
        else:
            self.anomaly_monitor = anomaly_mod.AnomalyMonitor(
                boss_adapter=self.boss,
                interval_seconds=monitor_interval_seconds,
                db_path=self.db_path,
                get_active_run_id=lambda: self._active_run_id,
                on_alert=self.emit_health_alert,
                on_freeze=self._on_anomaly_freeze,
            )

        self._methods: dict[str, Callable[[dict[str, Any]], Any]] = {
            "system.health": self._rpc_system_health,
            "system.wake_boss": self._rpc_system_wake_boss,
            "system.self_check": self._rpc_system_self_check,
            "system.recall_boss": self._rpc_system_recall_boss,
            "anomaly.status": self._rpc_anomaly_status,
            "anomaly.acknowledge": self._rpc_anomaly_acknowledge,
            "config.get": self._rpc_config_get,
            "config.save": self._rpc_config_save,
            "config.import_rag_file": self._rpc_config_import_rag_file,
            "config.test_llm": self._rpc_config_test_llm,
            "config.test_rag": self._rpc_config_test_rag,
            "jobs.list": self._rpc_jobs_list,
            "jobs.get": self._rpc_jobs_get,
            "jobs.update_switches": self._rpc_jobs_update_switches,
            "run.status": self._rpc_run_status,
            "run.start": self._rpc_run_start,
            "run.pause": self._rpc_run_pause,
            "run.resume": self._rpc_run_resume,
            "run.stop": self._rpc_run_stop,
            "run.switch_display": self._rpc_run_switch_display,
            "reply.mappings.get": self._rpc_reply_mappings_get,
            "reply.mappings.save": self._rpc_reply_mappings_save,
            "reply.takeovers.list": self._rpc_reply_takeovers_list,
            "logs.recent": self._rpc_logs_recent,
            "diagnostics.export": self._rpc_diagnostics_export,
        }
        if auto_start_monitor:
            self.start_anomaly_monitor()

    def start_anomaly_monitor(self) -> None:
        self.anomaly_monitor.start()

    def stop_anomaly_monitor(self) -> None:
        self.anomaly_monitor.stop()

    def _on_anomaly_freeze(self, alert: dict[str, Any], run_id: str | None) -> None:
        if not run_id:
            return
        try:
            with contextlib.closing(self._open_ledger()) as db:
                summary = self._run_summary(db, str(run_id))
            self.emit_event("event.run_state", summary)
        except Exception:
            pass
        self.log("warning", "anomaly_monitor", f"run_frozen code={alert.get('code')} run_id={run_id}")

    # ------------------------------------------------------------------ Logging & Push Events

    def log(self, level: str, component: str, message: str, **meta: Any) -> dict[str, Any]:
        entry = {
            "at": time.time(),
            "level": str(level).lower(),
            "component": str(component),
            "message": llm_client.redact_pii(str(message)),
            "meta": llm_client.redact_payload(meta) if meta else {},
        }
        with self._lock:
            self._logs.append(entry)
        self.emit_event("event.log", entry)
        return entry

    def emit_event(self, method: str, params: dict[str, Any]) -> int:
        """Broadcast an asynchronous JSON-RPC 2.0 notification to authenticated clients."""
        if method not in PUSH_EVENT_METHODS:
            raise ValueError(f"unknown_push_event:{method}")
        frame = protocol.encode_message(protocol.make_notification(method, params))
        delivered = 0
        dead: list[protocol.RpcConnection] = []
        with self._lock:
            targets = list(self._connections)
        for conn in targets:
            try:
                conn.write_line(frame)
                delivered += 1
            except Exception:
                dead.append(conn)
        if dead:
            with self._lock:
                for conn in dead:
                    self._connections.discard(conn)
        return delivered

    def emit_health_alert(self, alert: dict[str, Any]) -> None:
        with self._lock:
            self._health_alerts.append(alert)
            if len(self._health_alerts) > 50:
                self._health_alerts = self._health_alerts[-50:]
        self.emit_event("event.health_alert", alert)

    # ------------------------------------------------------------------ Connection Loop & Auth Gate

    def serve_connection(self, conn: protocol.RpcConnection) -> None:
        """Serve one NDJSON JSON-RPC 2.0 connection with strict first-frame auth.hello."""
        authenticated = False
        try:
            while True:
                raw = conn.read_line()
                if raw is None:
                    break
                if not raw.strip():
                    continue
                req_id: Any = None
                try:
                    msg = protocol.decode_message(raw)
                    req_id = msg.get("id")
                    method = msg.get("method")
                    params = msg.get("params") or {}
                    if not isinstance(method, str) or not method:
                        raise protocol.ProtocolError(protocol.INVALID_REQUEST, "method_required")
                    if not isinstance(params, dict):
                        raise protocol.ProtocolError(protocol.INVALID_PARAMS, "params_must_be_object")

                    if not authenticated:
                        if method != "auth.hello":
                            conn.write_line(
                                protocol.encode_message(
                                    protocol.make_error(
                                        req_id,
                                        protocol.AUTH_REQUIRED,
                                        "first_frame_must_be_auth_hello",
                                    )
                                )
                            )
                            break
                        token = params.get("token") or params.get("bearer_token")
                        if not protocol.verify_bearer_token(self._bearer_token, token):
                            conn.write_line(
                                protocol.encode_message(
                                    protocol.make_error(
                                        req_id,
                                        protocol.AUTH_FAILED,
                                        "invalid_bearer_token",
                                    )
                                )
                            )
                            break
                        authenticated = True
                        with self._lock:
                            self._connections.add(conn)
                        conn.write_line(
                            protocol.encode_message(
                                protocol.make_response(
                                    req_id,
                                    {
                                        "authenticated": True,
                                        "protocol_version": "1.0",
                                        "engine": _load_version(),
                                        "pid": os.getpid(),
                                    },
                                )
                            )
                        )
                        continue

                    if method == "auth.hello":
                        conn.write_line(
                            protocol.encode_message(
                                protocol.make_response(req_id, {"authenticated": True, "already_authenticated": True})
                            )
                        )
                        continue

                    result = self.dispatch(method, params)
                    if req_id is not None:
                        conn.write_line(protocol.encode_message(protocol.make_response(req_id, result)))
                except protocol.ProtocolError as exc:
                    conn.write_line(
                        protocol.encode_message(protocol.make_error(req_id, exc.code, exc.message, exc.data))
                    )
                    if not authenticated:
                        break
                except FileNotFoundError as exc:
                    conn.write_line(
                        protocol.encode_message(protocol.make_error(req_id, protocol.NOT_FOUND, str(exc)))
                    )
                except ValueError as exc:
                    conn.write_line(
                        protocol.encode_message(protocol.make_error(req_id, protocol.INVALID_PARAMS, str(exc)))
                    )
                except Exception as exc:
                    conn.write_line(
                        protocol.encode_message(protocol.make_error(req_id, protocol.INTERNAL_ERROR, str(exc)))
                    )
        finally:
            with self._lock:
                self._connections.discard(conn)
            conn.close()

    def dispatch(self, method: str, params: dict[str, Any] | None = None) -> Any:
        handler = self._methods.get(method)
        if handler is None:
            raise protocol.ProtocolError(protocol.METHOD_NOT_FOUND, f"method_not_found:{method}")
        return handler(params or {})

    # ------------------------------------------------------------------ RPC: system.*

    def _rpc_system_health(self, _params: dict[str, Any]) -> dict[str, Any]:
        boss_state = self.boss.detect_state(ax_timeout_s=0.1)
        return {
            "ok": True,
            "pid": os.getpid(),
            "uptime_seconds": round(time.time() - self._started_at, 2),
            "engine": _load_version(),
            "state_dir": str(state_paths.state_dir()),
            "boss_state": boss_state["state"],
            "boss_window": boss_state.get("window"),
            "active_run_id": self._active_run_id,
            "active_alert": self.anomaly_monitor.active_alert_dict(),
            "recent_alerts": list(self._health_alerts[-5:]),
        }

    def _rpc_system_wake_boss(self, params: dict[str, Any]) -> dict[str, Any]:
        timeout_s = float(params.get("timeout_seconds", 5.0))
        result = self.boss.wake_from_tray(timeout_s=timeout_s)
        self.emit_event("event.boss_window", {"state": result["state"], "window": result.get("window")})
        self.log("info", "boss_electron", f"wake_boss state={result['state']}")
        return result

    def _rpc_system_recall_boss(self, _params: dict[str, Any]) -> dict[str, Any]:
        """Recall BOSS window from secondary/virtual display back to primary display and bring forward."""
        if self._boss_recaller is not None:
            result = dict(self._boss_recaller())
        else:
            result = self.boss.recall_to_primary()
        if result.get("ok"):
            self._display_side = "primary"
            self.anomaly_monitor.update_boss_display_side(False)
        self.emit_event("event.boss_window", {"recall": result, "display": self._display_side})
        self.log("info", "boss_electron", f"recall_boss ok={result.get('ok')} display={result.get('display')}")
        return result

    def _rpc_system_self_check(self, params: dict[str, Any]) -> dict[str, Any]:
        include_screenshot = bool(params.get("include_screenshot", True))
        report = self.boss.self_check(include_screenshot=include_screenshot)
        anomaly_check = self.anomaly_monitor.clear_if_resolved(
            run_id=self._active_run_id,
            check_screenshot=False,
        )
        active_alert = anomaly_check.get("active_alert")
        if active_alert is not None:
            report["blocking_issues"] = list(report.get("blocking_issues") or [])
            code_tag = f"anomaly_active:{active_alert['code']}"
            if code_tag not in report["blocking_issues"]:
                report["blocking_issues"].append(code_tag)
            report["healthy"] = False
        report["active_alert"] = active_alert
        self.emit_event("event.boss_window", {"state": report["state"], "window": report.get("window")})
        if report["blocking_issues"] and active_alert is None:
            self.emit_health_alert(
                {
                    "code": "boss_self_check_blocked",
                    "severity": "warning",
                    "issues": report["blocking_issues"],
                    "at": time.time(),
                }
            )
        return report

    def _rpc_anomaly_status(self, params: dict[str, Any]) -> dict[str, Any]:
        if bool(params.get("inspect", False)):
            self.anomaly_monitor.inspect_once(
                check_screenshot=bool(params.get("check_screenshot", False)),
                check_selectors=bool(params.get("check_selectors", False)),
                run_id=self._active_run_id,
            )
        return self.anomaly_monitor.status()

    def _rpc_anomaly_acknowledge(self, params: dict[str, Any]) -> dict[str, Any]:
        code = params.get("code")
        res = self.anomaly_monitor.acknowledge(code=str(code) if code else None)
        self.log("info", "anomaly_monitor", f"anomaly_acknowledged ok={res.get('acknowledged')}")
        return res

    # ------------------------------------------------------------------ RPC: config.*

    def _rpc_config_get(self, _params: dict[str, Any]) -> dict[str, Any]:
        return self.provider.get_settings()

    def _rpc_config_save(self, params: dict[str, Any]) -> dict[str, Any]:
        settings_patch = params.get("settings")
        secrets_patch = params.get("secrets")
        if settings_patch is None and secrets_patch is None:
            # Allow flat payload convenience
            settings_patch = params
        updated = self.provider.save_settings(settings_patch=settings_patch, secrets_patch=secrets_patch)
        self.log("info", "config", "settings_saved")
        return updated

    def _rpc_config_import_rag_file(self, params: dict[str, Any]) -> dict[str, Any]:
        path = params.get("path")
        if not path:
            raise ValueError("path_required")
        delete_source = bool(params.get("delete_source", False))
        result = self.provider.import_rag_file(path, delete_source=delete_source)
        self.log("info", "config", "rag_file_imported", fields=result["imported_fields"])
        return result

    def _build_llm_client(self) -> llm_client.LLMClient:
        if self._llm_factory is not None:
            return self._llm_factory(self.provider)
        return llm_client.LLMClient.from_config_provider(
            self.provider,
            on_health_alert=self.emit_health_alert,
        )

    def _rpc_config_test_llm(self, _params: dict[str, Any]) -> dict[str, Any]:
        client = self._build_llm_client()
        result = client.test_connection()
        self.log("info" if result.get("ok") else "warning", "llm", f"test_llm ok={result.get('ok')}")
        return result

    def _rpc_config_test_rag(self, _params: dict[str, Any]) -> dict[str, Any]:
        secrets_map = self.provider.get_runtime_secrets()
        if self._rag_tester is not None:
            return self._rag_tester(secrets_map)
        base_url = secrets_map.get("rag_base_url", "")
        api_key = secrets_map.get("rag_api_key", "")
        username = secrets_map.get("rag_username", "")
        if not base_url or not api_key or not username:
            return {
                "ok": False,
                "error": "rag_credentials_incomplete",
                "configured": {
                    "rag_base_url": bool(base_url),
                    "rag_api_key": bool(api_key),
                    "rag_username": bool(username),
                },
            }
        import cloud

        started = time.perf_counter()
        try:
            cfg = {"cloud_url": base_url, "cloud_username": username}
            old_key = os.environ.get("BOSS_KB_API_KEY")
            os.environ["BOSS_KB_API_KEY"] = api_key
            try:
                cli = cloud.Cloud(cfg)
                health = cli.health()
            finally:
                if old_key is None:
                    os.environ.pop("BOSS_KB_API_KEY", None)
                else:
                    os.environ["BOSS_KB_API_KEY"] = old_key
            return {
                "ok": True,
                "latency_ms": round((time.perf_counter() - started) * 1000, 1),
                "health": health,
            }
        except Exception as exc:
            return {
                "ok": False,
                "error": str(exc),
                "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            }

    # ------------------------------------------------------------------ RPC: jobs.*

    def _rpc_jobs_list(self, _params: dict[str, Any]) -> dict[str, Any]:
        return self.provider.list_jobs()

    def _rpc_jobs_get(self, params: dict[str, Any]) -> dict[str, Any]:
        ref = params.get("job_id") or params.get("profile") or params.get("ref")
        if not ref:
            raise ValueError("job_id_or_profile_required")
        return self.provider.get_job(str(ref))

    def _rpc_jobs_update_switches(self, params: dict[str, Any]) -> dict[str, Any]:
        ref = params.get("job_id") or params.get("profile") or params.get("ref")
        switches = params.get("switches")
        if not ref or not isinstance(switches, dict):
            raise ValueError("job_ref_and_switches_required")
        updated = self.provider.update_job_switches(str(ref), switches)
        self.log("info", "jobs", f"updated_switches job={updated['project_id']}")
        return updated

    # ------------------------------------------------------------------ RPC: run.*

    def _open_ledger(self):
        return ledger.connect(self.db_path)

    def _run_summary(self, db: Any, run_id: str) -> dict[str, Any]:
        row = ledger.run_row(db, run_id)
        control = ledger.control_state(db, run_id)
        sent = db.execute(
            "SELECT count(*) FROM candidates WHERE run_id=? AND status='sent'", (run_id,)
        ).fetchone()[0]
        viewed = db.execute(
            "SELECT count(*) FROM candidate_progress WHERE run_id=?", (run_id,)
        ).fetchone()[0]
        skipped = db.execute(
            "SELECT count(*) FROM candidates WHERE run_id=? AND status='skipped'", (run_id,)
        ).fetchone()[0]
        review = db.execute(
            "SELECT count(*) FROM candidates WHERE run_id=? AND status='review'", (run_id,)
        ).fetchone()[0]
        return {
            "run_id": run_id,
            "state": control,
            "pause_reason": ledger.pause_reason(db, run_id),
            "active_alert": self.anomaly_monitor.active_alert_dict(),
            "target": int(row["target"]),
            "max_views": int(row["max_views"]) if "max_views" in row.keys() and row["max_views"] is not None else 300,
            "min_score": int(row["min_score"]),
            "profile_path": row["profile_path"],
            "started_at": row["started_at"],
            "stop_reason": row["stop_reason"] if "stop_reason" in row.keys() else None,
            "stats": {
                "viewed": int(viewed),
                "sent": int(sent),
                "skipped": int(skipped),
                "review": int(review),
            },
            "display": self._display_side,
        }

    def _rpc_run_status(self, params: dict[str, Any]) -> dict[str, Any]:
        run_id = params.get("run_id") or self._active_run_id
        if not run_id:
            return {
                "run_id": None,
                "state": "idle",
                "pause_reason": None,
                "active_alert": self.anomaly_monitor.active_alert_dict(),
                "stats": {"viewed": 0, "sent": 0, "skipped": 0, "review": 0},
                "display": self._display_side,
            }
        with contextlib.closing(self._open_ledger()) as db:
            return self._run_summary(db, str(run_id))

    def _rpc_run_start(self, params: dict[str, Any]) -> dict[str, Any]:
        ref = params.get("job_id") or params.get("profile")
        if not ref:
            raise ValueError("job_id_or_profile_required")
        job = self.provider.get_job(str(ref))
        target = int(params.get("target") or 150)
        max_views = int(params.get("max_views") or max(300, target))
        min_score = int(params.get("min_score") or 70)
        with contextlib.closing(self._open_ledger()) as db:
            out = io.StringIO()
            prev_root = ledger.PROFILE_ROOT
            if hasattr(self.provider, "configs_root"):
                ledger.PROFILE_ROOT = self.provider.configs_root
            try:
                with contextlib.redirect_stdout(out):
                    ledger.start(
                        db,
                        argparse.Namespace(
                            profile=Path(job["profile"]),
                            target=target,
                            max_views=max_views,
                            short_view_wait=bool(params.get("short_view_wait", True)),
                            min_score=min_score,
                        ),
                    )
            finally:
                ledger.PROFILE_ROOT = prev_root
            created = json.loads(out.getvalue())
            if created.get("state") != "started":
                raise protocol.ProtocolError(
                    protocol.CONFLICT,
                    str(created.get("reason") or created.get("state") or "run_start_blocked"),
                    created,
                )
            run_id = created["run_id"]
            self._active_run_id = run_id
            summary = self._run_summary(db, run_id)
        self.emit_event("event.run_state", summary)
        self.log("info", "run", f"run_started run_id={run_id}")
        return summary

    def _control_run(self, params: dict[str, Any], action: str) -> dict[str, Any]:
        run_id = params.get("run_id") or self._active_run_id
        if not run_id:
            raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "no_active_run")
        with contextlib.closing(self._open_ledger()) as db:
            ledger.control(db, argparse.Namespace(run=str(run_id), action=action), emit=False)
            if action == "stop":
                import run_safety

                run_safety.request_stop(db, str(run_id), str(params.get("reason") or "manual_stop"))
            summary = self._run_summary(db, str(run_id))
        if action == "stop" and self._active_run_id == str(run_id):
            self._active_run_id = None
        self.emit_event("event.run_state", summary)
        self.log("info", "run", f"run_{action} run_id={run_id}")
        return summary

    def _rpc_run_pause(self, params: dict[str, Any]) -> dict[str, Any]:
        return self._control_run(params, "pause")

    def _rpc_run_resume(self, params: dict[str, Any]) -> dict[str, Any]:
        run_id = params.get("run_id") or self._active_run_id
        if not run_id:
            raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "no_active_run")
        gate = self.anomaly_monitor.check_before_resume(
            run_id=str(run_id),
            check_screenshot=bool(params.get("check_screenshot", False)),
            check_selectors=bool(params.get("check_selectors", False)),
        )
        if not gate["can_resume"]:
            alert = gate["alert"]
            self.log("warning", "anomaly_monitor", f"resume_rejected code={alert['code']} run_id={run_id}")
            raise protocol.ProtocolError(
                protocol.ANOMALY_ACTIVE,
                f"anomaly_still_active:{alert['code']}",
                {"active_alert": alert, "reason": "anomaly_still_active"},
            )
        return self._control_run(params, "resume")

    def _rpc_run_stop(self, params: dict[str, Any]) -> dict[str, Any]:
        return self._control_run(params, "stop")

    def _rpc_run_switch_display(self, params: dict[str, Any]) -> dict[str, Any]:
        run_id = params.get("run_id") or self._active_run_id
        if self._display_switcher is not None:
            with contextlib.closing(self._open_ledger()) as db:
                result = self._display_switcher(db, str(run_id or ""))
            self._display_side = "secondary" if result.get("display") == "副屏" else "primary"
            self.emit_event("event.boss_window", {"display_switch": result})
            return result
        if not run_id:
            raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "no_active_run")
        import display_switch

        with contextlib.closing(self._open_ledger()) as db:
            result = display_switch.toggle(db, str(run_id))
        self._display_side = "secondary" if result.get("display") == "副屏" else "primary"
        self.emit_event("event.boss_window", {"display_switch": result})
        return result

    # ------------------------------------------------------------------ RPC: reply.*

    def _open_reply_preferences(self):
        import preferences

        return preferences.Preferences(root=self.reply_prefs_root)

    def _rpc_reply_mappings_get(self, params: dict[str, Any]) -> dict[str, Any]:
        prefs = self._open_reply_preferences()
        account = str(params.get("account") or "").strip()
        accounts = prefs.data.get("accounts") or {}
        if account:
            entry = accounts.get(account) or {"records": []}
            return {
                "account": account,
                "records": list(entry.get("records") or []),
                "company_aliases": dict(entry.get("company_aliases") or {}),
                "path": str(prefs.path),
            }
        return {
            "accounts": accounts,
            "path": str(prefs.path),
        }

    def _rpc_reply_mappings_save(self, params: dict[str, Any]) -> dict[str, Any]:
        account = str(params.get("account") or "").strip()
        records = params.get("records")
        if not account or not isinstance(records, list):
            raise ValueError("account_and_records_required")
        prefs = self._open_reply_preferences()
        saved_count = 0
        for rec in records:
            if not isinstance(rec, dict) or not rec.get("boss_key") or not rec.get("boss_title"):
                raise ValueError("mapping_record_requires_boss_key_and_boss_title")
            prefs.update(
                account,
                {"key": rec["boss_key"], "title": rec["boss_title"]},
                cloud_company=str(rec.get("cloud_company") or ""),
                cloud_position=str(rec.get("cloud_position") or ""),
                enabled=bool(rec.get("enabled", False)),
                confirmed=bool(rec.get("confirmed", True)),
                boss_company=str(rec.get("boss_company") or ""),
                auto_filled=bool(rec.get("auto_filled", False)),
                greeting_position=str(rec.get("greeting_position") or ""),
            )
            saved_count += 1
        aliases = params.get("company_aliases")
        if isinstance(aliases, dict):
            for boss_comp, cloud_comp in aliases.items():
                prefs.set_company_alias(account, boss_comp, cloud_comp)
        result = self._rpc_reply_mappings_get({"account": account})
        result["saved_count"] = saved_count
        self.emit_event("event.reply_queue", {"event": "mappings_updated", "account": account, "count": saved_count})
        return result

    def _rpc_reply_takeovers_list(self, params: dict[str, Any]) -> dict[str, Any]:
        import engine as reply_engine

        account = params.get("account")
        store = reply_engine.Store(self.reply_db_path, account=account)
        status = store.status()
        with store.db() as db:
            manual_rows = [
                dict(r)
                for r in db.execute(
                    "SELECT id, job, reason, rounds FROM conversations WHERE manual=1 ORDER BY rowid DESC LIMIT 100"
                ).fetchall()
            ]
            handoff_rows = [
                dict(r)
                for r in db.execute(
                    "SELECT conversation, question, reason, source, created, updated FROM handoffs ORDER BY updated DESC LIMIT 100"
                ).fetchall()
            ]
        return {
            "control": status["control"],
            "counts": status["counts"],
            "manual_conversations": manual_rows,
            "handoffs": handoff_rows,
        }

    # ------------------------------------------------------------------ RPC: logs.* & diagnostics.*

    def _rpc_logs_recent(self, params: dict[str, Any]) -> dict[str, Any]:
        limit = max(1, min(int(params.get("limit") or 100), 500))
        level_filter = str(params.get("level") or "").strip().lower()
        with self._lock:
            items = list(self._logs)
        if level_filter:
            items = [e for e in items if e.get("level") == level_filter]
        return {"items": items[-limit:], "total": len(items)}

    def _rpc_diagnostics_export(self, params: dict[str, Any]) -> dict[str, Any]:
        """Export a strictly sanitized diagnostics ZIP (zero secrets, zero .dpapi/.sqlite3, zero PII)."""
        dest_raw = params.get("output_path")
        if dest_raw:
            dest = Path(str(dest_raw)).expanduser().resolve()
        else:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            dest = state_paths.logs_dir() / f"diagnostics-{stamp}.zip"
        dest.parent.mkdir(parents=True, exist_ok=True)

        settings_sanitized = self.provider.get_settings()
        self_check = self.boss.self_check(include_screenshot=False)
        logs = self._rpc_logs_recent({"limit": 200})["items"]
        run_status = self._rpc_run_status({})
        manifest = {
            "exported_at": time.time(),
            "engine": _load_version(),
            "sanitized": True,
            "excluded": ["secrets.dpapi", "*.sqlite3", "plaintext_api_keys", "candidate_pii"],
        }

        with ZipFile(dest, "w", ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            zf.writestr("settings_masked.json", json.dumps(settings_sanitized, ensure_ascii=False, indent=2))
            zf.writestr("boss_self_check.json", json.dumps(self_check, ensure_ascii=False, indent=2))
            zf.writestr("run_status.json", json.dumps(run_status, ensure_ascii=False, indent=2))
            zf.writestr("recent_logs.json", json.dumps(logs, ensure_ascii=False, indent=2))
            zf.writestr("health_alerts.json", json.dumps(self._health_alerts, ensure_ascii=False, indent=2))

        self.log("info", "diagnostics", f"exported path={dest.name}")
        return {"ok": True, "path": str(dest), "sanitized": True}


def serve_named_pipe(pipe_name: str, server: SidecarServer, *, stop_event: threading.Event | None = None) -> None:
    """Run the Windows Named Pipe accept loop with current-user SID DACL."""
    validated = protocol.validate_pipe_name(pipe_name)
    while not (stop_event and stop_event.is_set()):
        handle = protocol.create_secured_named_pipe(validated)
        try:
            conn = protocol.accept_named_pipe(handle)
        except Exception:
            try:
                import ctypes
                ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(handle)
            except Exception:
                pass
            if stop_event and stop_event.is_set():
                break
            raise
        t = threading.Thread(target=server.serve_connection, args=(conn,), daemon=True)
        t.start()


def main() -> None:
    parser = argparse.ArgumentParser(description="Boss Hosting Desktop Python Sidecar Server")
    parser.add_argument("--pipe", required=True, help=r"Named pipe path (\\.\pipe\BossHostingDesktop_<pid>_<nonce>)")
    args = parser.parse_args()
    token = protocol.read_bearer_token_from_stdin()
    server = SidecarServer(bearer_token=token, auto_start_monitor=True)
    try:
        serve_named_pipe(args.pipe, server)
    finally:
        server.stop_anomaly_monitor()


if __name__ == "__main__":
    main()
