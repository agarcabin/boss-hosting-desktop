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
import base64
from collections import Counter, deque
import contextlib
from datetime import datetime, timedelta, timezone
import inspect
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import stat
import sys
import tempfile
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

from adapters.boss_electron import (  # noqa: E402
    BossElectronAdapter,
    MONTHLY_METRIC_COLUMNS,
    NativeLoginRequired,
    is_closed_job_title,
    match_recommend_job_title as BossElectronAdapter_match_job,
    merge_boss_published_jobs,
    yesterday_china_iso,
)
import anomaly_monitor as anomaly_mod  # noqa: E402
from boss_taskbar import HostingTaskbar  # noqa: E402
import config_provider  # noqa: E402
import electron_auto_reply  # noqa: E402
import electron_greeting_loop  # noqa: E402
import error_reporter as error_reporter_mod  # noqa: E402
import followup_reply  # noqa: E402
import hosting_schedule  # noqa: E402
from hosting_sidecar import protocol  # noqa: E402
import ledger  # noqa: E402
import manual_reminders  # noqa: E402
from greeting_quotas import GreetingQuotas, account_key  # noqa: E402
from operation_counts import OperationCounts
from current_performance import CurrentPerformancePublisher
from keep_awake import KeepAwake, IdleLockGuard
from candidate_names import candidate_name_reader, full_name
from chat_archive import chat_archive_keys
import llm_client  # noqa: E402
import platform_client as platform_mod  # noqa: E402
import record_linking  # noqa: E402
import secrets_dpapi  # noqa: E402
import state_paths  # noqa: E402
import updater as updater_mod  # noqa: E402

APP_VERSION = updater_mod.APP_VERSION

PUSH_EVENT_METHODS = frozenset({
    "event.operation_session",
    "event.run_state",
    "event.reply_queue",
    "event.reply_layout",
    "event.followup_progress",
    "event.boss_process_exited",
    "event.boss_render_relaunch",
    "event.boss_workbench_ready",
    "event.boss_window",
    "event.log",
    "event.health_alert",
    "event.update_status",
    "event.self_check_progress",
    "event.boss_jobs_fetch_state",
})

# Slow UIA / display / network RPC methods executed on worker threads inside
# `serve_connection` so lightweight RPCs (`schedule.config.save/get`,
# `run.greeting_records`, `reply.records.list`, `records.account`,
# `system.health`, `reminders.clear_manual`, `run.status`) are NEVER starved
# or timed out by head-of-line blocking on the single Named Pipe connection.
HOSTING_TRANSITIONS = frozenset({
    "run.start", "run.force_start_from_current_resume", "run.pause", "run.resume",
    "reply.start", "reply.resume", "followup.start",
})

ASYNC_RPC_METHODS = frozenset(
    {
        "run.switch_display",
        "run.pause",
        "run.resume",
        "display.install_virtual_display",
        "display.verify_switch",
        "system.self_check",
        "boss.fetch_published_jobs",
        "boss.fetch_daily_performance",
        "boss.sync_yesterday_performance",
        "run.start",
        "run.force_start_from_current_resume",
        "reply.force_current_dialog",
        "followup.start",
        "followup.stop",
        "updater.check",
        "updater.download",
        "updater.apply",
        "system.find_boss",
        "system.wake_boss",
        "boss.recall_to_primary",
    }
)

_DEFAULT_BOSS_JOBS_FETCH_DURATION_MS = 4500
_MAX_BOSS_JOBS_FETCH_TIMING_SAMPLES = 20


def _load_version() -> dict[str, Any]:
    info = updater_mod.load_installed_version_info()
    return {
        "name": str(info.get("name", "boss-hosting-desktop")),
        "version": str(info.get("version", APP_VERSION)),
        "channel": str(info.get("channel", "stable")),
        "epoch": int(info.get("epoch", 2)),
        "updated_at": str(info.get("updated_at", "")),
    }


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
        loop_factory: Callable[..., Any] | None = None,
        auto_run_loop: bool = False,
        loop_stop_timeout_seconds: float = 5.0,
        max_log_entries: int = 500,
        platform_client: platform_mod.PlatformClient | None = None,
        vdd_installer_fn: Callable[[], dict[str, Any]] | None = None,
        vdd_closer_fn: Callable[[], dict[str, Any]] | None = None,
        updater: updater_mod.DesktopUpdater | None = None,
        error_reporter: error_reporter_mod.ErrorReporter | None = None,
        retry_flush_interval_seconds: float = 60.0,
    ) -> None:
        if not protocol.is_valid_bearer_token(bearer_token):
            raise ValueError("bearer_token_must_be_64_hex_chars")
        self._bearer_token = bearer_token.lower()
        self.provider = provider or config_provider.LocalDesktopConfigProvider()
        self._use_job_worker = os.name == "nt" and boss_adapter is None
        self.boss = boss_adapter or BossElectronAdapter()
        self._smart_manual_primary = False
        self._render_startup_pending = self._use_job_worker and bool(auto_run_loop)
        self._render_startup_status = ""
        self._render_restarting = threading.Event()
        self._smart_restore_after = 0.
        if boss_adapter is None:
            self.boss.backend.smart_background_enabled = self._smart_background_enabled
            self.boss.restore_minimized_for_hosting = self._restore_smart_window
        self.platform_client = platform_client or platform_mod.PlatformClient()
        from hosting_notices import HostingNotices
        self._hosting_notices = HostingNotices(self.platform_client, self._open_ledger, self.log)
        self.db_path = Path(db_path) if db_path is not None else state_paths.ledger_db_path()
        self.greeting_quotas = GreetingQuotas(self.db_path.with_name("greeting-quotas.sqlite3"))
        self.greeting_quotas.recover_unsent_reservations()
        self.operation_counts = OperationCounts(
            self.db_path.with_name("operation-counts.sqlite3"),
            getattr(self.platform_client, "operation_person_stamp", lambda: ("", 0)),
            getattr(self.boss, "read_operation_session", lambda: None),
        )
        self.reply_db_path = Path(reply_db_path) if reply_db_path is not None else state_paths.reply_db_path()
        self.reply_prefs_root = Path(reply_prefs_root) if reply_prefs_root is not None else None
        self._llm_factory = llm_factory
        self._rag_tester = rag_tester
        self._display_switcher = display_switcher
        self._boss_recaller = boss_recaller
        self._loop_factory = loop_factory
        self._auto_run_loop = bool(auto_run_loop)
        self._loop_stop_timeout_seconds = max(0.2, float(loop_stop_timeout_seconds))

        self._lock = threading.RLock()
        self._record_identity_probe = threading.Lock()
        self._record_identity_probe_state_lock = threading.Lock()
        self._record_identity_pending: tuple[threading.Event, float] | None = None
        self._record_identity_timeout_seconds = 3.0
        self._boss_ui_lock = threading.RLock()
        self._performance_sync_lock = threading.Lock()
        self._boss_history_lock = threading.Lock()
        self._boss_history_backoff: dict[str, Any] = {
            "person": None,
            "until": 0.0,
            "streak": 0,
            "last_sig": None,
        }
        self._logs: deque[dict[str, Any]] = deque(maxlen=max(50, int(max_log_entries)))
        self._log_seq = 0
        self._connections: set[protocol.RpcConnection] = set()
        self._desktop_connections: set[protocol.RpcConnection] = set()
        if isinstance(self.boss, BossElectronAdapter):
            self.boss.on_operation_session_change = self._clear_performance_snapshot
        self._active_run_id: str | None = None
        self._active_job_id: str | None = None
        self._active_job_title: str | None = None
        self._active_wordbook_info: dict[str, Any] | None = None
        self._active_job_owner = ""
        self._active_wordbook_owner = ""
        self._active_loop: Any | None = None
        self._loop_thread: threading.Thread | None = None
        self._loop_run_id: str | None = None
        self._loop_starting = False
        self._hosting_transition = threading.RLock()
        self._termination_lock = threading.Lock()
        self._terminating = threading.Event()
        self._stop_epoch = 0
        self._termination_error = False
        self._schedule_display_prepared = False
        self._stopping_run_ids: set[str] = set()
        self._active_step: str | None = None
        self._active_loop_stats: dict[str, int] | None = None
        self._active_loop_config: electron_greeting_loop.LoopConfig | None = None
        self._started_at = time.time()
        self._session_run_ids: set[str] = set()
        self._reply_only_hosting_active: bool = False
        self._self_check_in_progress = 0
        self._check_overlay_active = False
        self._self_check_state: dict[str, Any] = {
            "running": False,
            "ok": None,
            "checked_at": "",
            "items": [],
            "cached_open_jobs": [],
        }
        self._health_alerts: list[dict[str, Any]] = []
        self._display_side = "primary"
        self._display_revision = time.monotonic_ns() // 1000
        self._display_generation = 0
        self._taskbar = HostingTaskbar(self._taskbar_snapshot, self.log)
        self._taskbar_preparing = False
        self._secondary_requested = False
        self._display_recovering = False
        self._display_restore_ready = None
        self._vdd_installer_fn = vdd_installer_fn
        self._vdd_closer_fn = vdd_closer_fn
        self._exit_cleaned_up = False
        self._published_jobs: list[dict[str, Any]] = []
        self._published_jobs_meta: dict[str, Any] = {}
        self._published_jobs_date: str | None = None
        self._fetch_jobs_timings_path: Path = (
            Path(db_path).resolve().parent / "boss_jobs_fetch_timings.json"
            if db_path is not None
            else state_paths.boss_jobs_fetch_timings_path()
        )
        self._fetch_jobs_durations_ms: list[int] = self._load_timings(self._fetch_jobs_timings_path)
        self._self_check_timings_path = self._fetch_jobs_timings_path.with_name("boss_self_check_timings.json")
        self._self_check_durations_ms = self._load_timings(self._self_check_timings_path)[-5:]
        self._performance_request_seq = 0
        self._performance_sync_origin = None
        self._last_performance = None
        self._performance_sync_state: dict[str, Any] = {}
        self.current_performance = CurrentPerformancePublisher(
            self.platform_client, self.operation_counts.observe, self._clear_performance_snapshot,
        )
        self._presence_stop = threading.Event()
        self._hosting_monitor = None
        self._last_notice_problem = ""
        if isinstance(self.platform_client, platform_mod.PlatformClient):
            self.platform_client.notice_log = self._notice_log
        self._presence_wake = threading.Event()
        self._presence_thread: threading.Thread | None = None
        self._secondary_switch_verified: bool = False
        self._secondary_switch_verified_sig: str = ""
        self._secondary_switch_verified_at: float | None = None
        self._secondary_switch_last_error: str = ""
        self._custom_updater_injected: bool = updater is not None
        self._retry_flush_interval_seconds: float = max(0.05, float(retry_flush_interval_seconds))
        self._retry_flush_stop = threading.Event()
        self._retry_flush_thread: threading.Thread | None = None
        self._followup_sched_interval_seconds: float = 10.0
        self._followup_sched_stop = threading.Event()
        self._followup_sched_thread: threading.Thread | None = None
        self._hosting_sched_interval_seconds: float = 12.0
        self._hosting_sched_stop = threading.Event()
        self._hosting_sched_wake = threading.Event()
        self._hosting_sched_thread: threading.Thread | None = None
        self._hosting_sched_lock = threading.Lock()
        self._rpc_async_sem = threading.BoundedSemaphore(8)
        self._schedule_managed_run: bool = False
        self._schedule_managed_mode: str | None = None
        self._schedule_window: tuple[str, ...] = ()
        self._schedule_job_keys: tuple[str, ...] = ()
        self._schedule_notice = ""
        self._schedule_refresh_after = 0.0
        self._schedule_stop_wait: tuple[tuple, float] | None = None
        self._schedule_failure_key = ""
        self._schedule_report_at = {}
        self._schedule_failure_logged = 0.0
        self._active_loop_review_cleared_baseline: tuple[str, int] | None = None
        self._last_pushed_reply_sig: tuple[int, int] | None = None
        self._last_pushed_followup_sig: tuple[int, int, int] | None = None
        self.schedule_store = hosting_schedule.HostingScheduleStore(
            self.db_path.with_name("hosting_schedule.json")
        )
        self.reminder_store = manual_reminders.ManualReminderStore(
            self.db_path.with_name("manual_reminders_state.json")
        )
        self._bg_perf_stop = threading.Event()
        power_options = self.provider.get_settings().get("settings") or {}
        self._keep_awake = bool(power_options.get("keep_awake", True))
        self._prevent_lock = bool(power_options.get("prevent_lock", False))
        self._skip_report_at: dict[str, float] = {}
        self._skip_recent: dict[str, list[float]] = {}
        self._skip_alert_at: dict[str, float] = {}
        self._bg_update_thread: threading.Thread | None = None
        self._bg_flush_thread: threading.Thread | None = None
        self._resume_cache_cleanup_day: str | None = None

        ver_info = _load_version()
        self.app_version = str(ver_info["version"])
        self.log("info", "sidecar", f"desktop_started app_version={self.app_version}")
        self.updater: updater_mod.DesktopUpdater = updater or updater_mod.DesktopUpdater(
            platform_base_url_getter=lambda: self.platform_client.base_url,
            platform_token_getter=lambda: self.platform_client.access_token,
            current_version=str(ver_info["version"]),
            current_channel=str(ver_info["channel"]),
        )
        self.error_reporter: error_reporter_mod.ErrorReporter = error_reporter or error_reporter_mod.ErrorReporter(
            # Bind the offline spool to the ledger, including explicitly isolated
            # sessions. Never inherit the interactive user's queue for a test DB.
            queue_path=self.db_path.with_name("error_reports_queue.json"),
            sender=self.platform_client.submit_error_report,
            is_online_ready=lambda: self.platform_client.is_authenticated and not self.platform_client.offline_mode,
            recent_logs_getter=self._snapshot_logs,
            app_version=str(ver_info["version"]),
            release_channel=str(ver_info["channel"]),
        )

        if error_reporter is None and isinstance(self.platform_client, platform_mod.PlatformClient):
            self.error_reporter.owner_getter = self.platform_client.candidate_name_scope

        if anomaly_monitor is not None:
            self.anomaly_monitor = anomaly_monitor
            if self.anomaly_monitor._on_alert is None:
                self.anomaly_monitor._on_alert = self.emit_health_alert
            if self.anomaly_monitor._on_freeze is None:
                self.anomaly_monitor._on_freeze = self._on_anomaly_freeze
            if self.anomaly_monitor._on_clear is None:
                self.anomaly_monitor._on_clear = self._on_anomaly_cleared
            if self.anomaly_monitor._get_active_run_id is None:
                self.anomaly_monitor._get_active_run_id = lambda: self._active_run_id
            if getattr(self.anomaly_monitor, "_is_hosting_active", None) is None:
                self.anomaly_monitor._is_hosting_active = self.is_hosting_active
            if getattr(self.anomaly_monitor, "_is_window_lost_check_enabled", None) is None:
                self.anomaly_monitor._is_window_lost_check_enabled = self.is_window_lost_check_enabled
            if self.anomaly_monitor.db_path is None:
                self.anomaly_monitor.db_path = self.db_path
        else:
            self.anomaly_monitor = anomaly_mod.AnomalyMonitor(
                boss_adapter=self.boss,
                interval_seconds=monitor_interval_seconds,
                db_path=self.db_path,
                get_active_run_id=lambda: self._active_run_id,
                is_hosting_active=self.is_hosting_active,
                is_window_lost_check_enabled=self.is_window_lost_check_enabled,
                on_alert=self.emit_health_alert,
                on_freeze=self._on_anomaly_freeze,
                on_clear=self._on_anomaly_cleared,
            )

        if isinstance(self.anomaly_monitor, anomaly_mod.AnomalyMonitor):
            self.anomaly_monitor.foreground_check = self._foreground_inspecting

        self.auto_reply_controller = electron_auto_reply.ElectronAutoReplyController(
            operation_counts=self.operation_counts,
            boss_adapter=self.boss,
            anomaly_monitor=self.anomaly_monitor,
            platform_client=self.platform_client,
            config_provider=self.provider,
            reply_db_path=self.reply_db_path,
            reply_prefs_root=self.reply_prefs_root,
            ui_lock=self._boss_ui_lock,
                on_log=lambda lvl, msg: self.log(
                    lvl,
                    "auto_reply",
                    msg if str(msg).startswith("[auto_reply]") else f"[auto_reply] {msg}",
                ),
                on_event=self._on_reply_subsystem_event,
                on_health_alert=self.emit_health_alert,
            )
        self._reply_layout_lock = threading.Lock()
        self._reply_layout_requests: dict[int, tuple[threading.Event, dict]] = {}
        self.auto_reply_controller.prepare_chat_layout = self._prepare_chat_layout
        self.auto_reply_controller.hosting_stop_event = self._terminating
        self.auto_reply_controller.boss_job_title_is_ambiguous = self._boss_job_title_is_ambiguous
        self.auto_reply_controller.boss_job_recruiting_status = self._boss_job_recruiting_status
        self.auto_reply_controller.mapping_owner_matches = self._reply_owner_matches

        self.followup_controller = followup_reply.FollowUpController(
            boss_adapter=self.boss,
            anomaly_monitor=self.anomaly_monitor,
            platform_client=self.platform_client,
            config_provider=self.provider,
            auto_reply_controller=self.auto_reply_controller,
            ui_lock=self._boss_ui_lock,
            state_path=self.db_path.with_name("followup_state.json"),
            on_log=lambda lvl, msg: self.log(
                lvl,
                "followup",
                msg if str(msg).startswith("[followup]") else f"[followup] {msg}",
            ),
            on_event=self._on_reply_subsystem_event,
            on_health_alert=self.emit_health_alert,
            is_busy_fn=lambda: self._terminating.is_set() or self.has_active_loop() or self.is_self_check_running(),
        )
        self.followup_controller.hosting_stop_event = self._terminating

        self._methods: dict[str, Callable[[dict[str, Any]], Any]] = {
            "system.health": self._rpc_system_health,
            "system.find_boss": self._rpc_system_find_boss,
            "system.wake_boss": self._rpc_system_wake_boss,
            "system.self_check": self._rpc_system_self_check,
            "system.self_check_status": self._rpc_system_self_check_status,
            "platform.xiaoba": self._rpc_xiaoba,
            "system.recall_boss": self._rpc_system_recall_boss,
            "system.prepare_exit": self._rpc_system_prepare_exit,
            "boss.fetch_published_jobs": self._rpc_boss_fetch_published_jobs,
            "boss.cached_published_jobs": self._rpc_boss_cached_published_jobs,
            "boss.sync_yesterday_performance": self._rpc_boss_sync_yesterday_performance,
            "boss.fetch_daily_performance": self._rpc_boss_sync_yesterday_performance,
            "boss.performance_sync_status": self._rpc_boss_performance_sync_status,
            "display.install_virtual_display": self._rpc_display_install_virtual_display,
            "display.verify_switch": self._rpc_display_verify_switch,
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
            "run.recent_outcome_names": self._rpc_run_recent_outcome_names,
            "run.greeting_quota": self._rpc_greeting_quota,
            "run.set_greeting_quota": self._rpc_set_greeting_quota,
            "run.resolve_greeting_receipt": self._rpc_resolve_greeting_receipt,
            "run.pending_receipts": self._rpc_run_pending_receipts,
            "run.resolve_pending_receipt": self._rpc_run_resolve_pending_receipt,
            "run.start": self._rpc_run_start,
            "run.force_start_from_current_resume": self._rpc_run_force_start_from_current_resume,
            "run.pause": self._rpc_run_pause,
            "run.resume": self._rpc_run_resume,
            "run.stop": self._rpc_run_stop,
            "run.switch_display": self._rpc_run_switch_display,
            "records.account": self._rpc_records_account,
            "statistics.operations": lambda _params: self.operation_counts.current(),
            "run.greeting_records": self._rpc_run_greeting_records,
            "run.resume_image": self._rpc_run_resume_image,
            "reply.status": self._rpc_reply_status,
            "reply.layout_ready": self._rpc_reply_layout_ready,
            "reply.start": self._rpc_reply_start,
            "reply.pause": self._rpc_reply_pause,
            "reply.resume": self._rpc_reply_resume,
            "reply.stop": self._rpc_reply_stop,
            "reply.force_current_dialog": self._rpc_reply_force_current_dialog,
            "reply.mappings.get": self._rpc_reply_mappings_get,
            "reply.mappings.save": self._rpc_reply_mappings_save,
            "reply.takeovers.list": self._rpc_reply_takeovers_list,
            "reply.records.list": self._rpc_reply_records_list,
            "reply.conversation.detail": self._rpc_reply_conversation_detail,
            "followup.config.get": self._rpc_followup_config_get,
            "followup.config.save": self._rpc_followup_config_save,
            "followup.start": self._rpc_followup_start,
            "followup.stop": self._rpc_followup_stop,
            "followup.status": self._rpc_followup_status,
            "schedule.config.get": self._rpc_schedule_config_get,
            "schedule.config.save": self._rpc_schedule_config_save,
            "reminders.clear_manual": self._rpc_reminders_clear_manual,
            "logs.recent": self._rpc_logs_recent,
            "logs.copy_text": self._rpc_logs_copy_text,
            "logs.export": self._rpc_logs_export,
            "diagnostics.export": self._rpc_diagnostics_export,
            "platform.status": self._rpc_platform_status,
            "platform.login": self._rpc_platform_login,
            "platform.login_prefs.save": self._rpc_platform_login_prefs_save,
            "platform.register": self._rpc_platform_register,
            "platform.logout": self._rpc_platform_logout,
            "platform.runtime_ai": self._rpc_platform_runtime_ai,
            "platform.selector_catalog": self._rpc_platform_selector_catalog,
            "platform.daily_mappings": self._rpc_platform_daily_mappings,
            "platform.confirm_mapping": self._rpc_platform_confirm_mapping,
            "platform.job_configs.get": self._rpc_platform_job_configs_get,
            "platform.job_configs.save": self._rpc_platform_job_configs_save,
            "platform.sync_wordbooks": self._rpc_platform_sync_wordbooks,
            "platform.effective_wordbook": self._rpc_platform_effective_wordbook,
            "platform.retry_queue.flush": self._rpc_platform_retry_queue_flush,
            "updater.status": self._rpc_updater_status,
            "updater.check": self._rpc_updater_check,
            "updater.download": self._rpc_updater_download,
            "updater.apply": self._rpc_updater_apply,
            "error_report.submit": self._rpc_error_report_submit,
            "error_report.status": self._rpc_error_report_status,
            "error_report.flush": self._rpc_error_report_flush,
        }
        if auto_start_monitor:
            self.start_anomaly_monitor()

    def start_anomaly_monitor(self) -> None:
        self.anomaly_monitor.start()
        self.start_retry_flush_worker()
        with self._lock:
            if self._presence_thread is None or not self._presence_thread.is_alive():
                self._presence_stop.clear()
                self._presence_thread = threading.Thread(target=self._maintain_presence, daemon=True,
                                                         name="performance-presence")
                self._presence_thread.start()
                self._hosting_monitor = threading.Thread(target=self._watch_hosting,
                                                         name="hosting-power", daemon=True)
                self._hosting_monitor.start()
                if self._use_job_worker:
                    self._exit_with_boss = bool((self.provider.get_settings().get("settings") or {}).get("exit_with_boss", True))
                    threading.Thread(target=self._watch_boss_exit, daemon=True, name="boss-exit").start()

    def _notice_log(self, reason):
        if reason == "session_invalid":
            self.log("warning", "platform", "session_invalid 登录已失效，停止托管并等待重新登录")
            try:
                self._stop_for_account_change()
            except Exception as exc:
                self.log("warning", "platform", f"session_stop_pending {type(exc).__name__}")
            return
        message = {
            "queued": "通知已入队，等待小八领取", "retry_queued": "暂时无法上报，已加入重试队列",
            "login_required": "云端登录已失效，请重新登录。未过期的提醒将在同账号登录后重试",
            "session_renewed": "已恢复同账号登录", "unbound": "请在成员与信息映射中绑定企微单聊",
            "no_contact": "未识别到有效联系方式", "disabled": "已关闭提醒或消息早于启用时间",
            "stale": "联系方式提醒已过期", "duplicate": "已跳过重复提醒",
        }.get(reason, "通知上报未成功")
        level = "info" if reason in ("queued", "duplicate", "disabled", "session_renewed") else "warning"
        self.log(level, "xiaoba", f"{reason} {message}")

    def _hosting_snapshot(self):
        phase, mode = self._current_hosting_runtime_state()
        plan = self.schedule_store.evaluate(self._schedule_account_key())
        armed = bool(plan.get("armed"))
        engaged = armed or phase in ("running", "paused") or self._loop_starting
        upcoming = plan.get("next_greet") or plan.get("next_slot") or {}
        if engaged and self._has_blocking_anomaly_for_schedule():
            state = "alert"
        elif phase == "paused":
            state = "paused"
        elif phase == "running":
            state = mode or "greeting_only"
        elif self._loop_starting:
            state = "starting"
        elif armed and plan.get("active"):
            state = "retrying" if self._schedule_notice else "starting"
        else:
            state = "waiting" if armed else "idle"
        start = upcoming.get("start_time") if state in ("waiting", "reply_only") else None
        return engaged, {"state": state, "next_start": start,
                         "tomorrow": bool(start and upcoming.get("is_tomorrow"))}

    def _watch_hosting(self):
        # Windows execution state is thread-local. Keep network waits off this thread.
        wake = KeepAwake()
        lock_guard = IdleLockGuard()
        last, due, sender = None, 0.0, None
        retry = threading.Event()
        def send(owner, body):
            if self._send_hosting_presence(owner, body) is False:
                retry.set()
        try:
            while not self._presence_stop.is_set():
                try:
                    owner = self.platform_client.candidate_name_scope()
                    engaged, body = self._hosting_snapshot()
                    try:
                        wake.set_running(engaged and getattr(self, "_keep_awake", True))
                    except OSError:
                        if not getattr(self, "_power_error", False):
                            self.log("warning", "hosting", "防息屏请求失败")
                        self._power_error = True
                    # Unlike power requests, idle protection ends immediately on pause/wait.
                    try:
                        lock_guard.tick(engaged and getattr(self, "_prevent_lock", False)
                                        and body["state"] in ("combined", "greeting_only", "reply_only"))
                    except OSError:
                        if not getattr(self, "_lock_guard_error", False):
                            self.log("warning", "hosting", "防自动锁屏不可用，请检查系统策略或桌面状态")
                        self._lock_guard_error = True
                    now = time.monotonic()
                    if retry.is_set():
                        retry.clear()
                        due = min(due, now + 4)
                    if (owner and (last != (owner, body) or now >= due)
                            and not (sender and sender.is_alive())):
                        sender = threading.Thread(target=send, args=(owner, body),
                                                  name="hosting-heartbeat", daemon=True)
                        sender.start()
                        last, due = (owner, body), now + 20
                except Exception as exc:
                    if not getattr(self, "_watch_error", False):
                        self.log("warning", "hosting", "status_check_failed " + type(exc).__name__)
                    self._watch_error = True
                self._presence_stop.wait(1)
        finally:
            with contextlib.suppress(OSError):
                wake.close()

    def _send_hosting_presence(self, owner, body):
        try:
            self.platform_client.hosting_request("POST", "/telemetry/hosting", body=body,
                                                 candidate_owner=owner)
            self._last_notice_problem = ""
        except Exception as exc:
            reason = "login_required" if getattr(exc, "status_code", 0) == 401 else "hosting_status_unavailable"
            if reason != self._last_notice_problem:
                if reason == "login_required":
                    self._notice_log(reason)
                else:
                    self.log("warning", "hosting", reason)
                self._last_notice_problem = reason
            # The watcher re-snapshots the current owner/state before any retry.
            if getattr(exc, "status_code", None) not in (401, 403) and (
                    getattr(exc, "retryable", False) or getattr(exc, "code", "") == "network_error"
                    or isinstance(exc, (TimeoutError, ConnectionError))):
                return False
        return None

    def _maintain_presence(self):
        while not self._presence_stop.is_set():
            try:
                # Foreground sync independently checks ownership at every commit.
                # Keep the lease heartbeat on schedule without racing UIA every two seconds.
                live = self.current_performance
                if not self.is_self_check_running() or live.lease is None or live.clock() >= live.next_heartbeat:
                    live.maintain()
            except Exception:
                self.log("warning", "platform", "performance_presence_unavailable")
            self._presence_wake.wait(2)
            self._presence_wake.clear()
        self.current_performance.disconnect()

    def _prune_resume_cache_once_today(self) -> None:
        day = datetime.now().date().isoformat()
        with self._lock:
            if self._resume_cache_cleanup_day == day:
                return
            self._resume_cache_cleanup_day = day
        state_paths.prune_resume_capture_cache()

    def stop_anomaly_monitor(self) -> None:
        self.anomaly_monitor.stop()
        self.stop_retry_flush_worker()

    def start_retry_flush_worker(self) -> None:
        with self._lock:
            if self._retry_flush_thread is None or not self._retry_flush_thread.is_alive():
                self._retry_flush_stop.clear()
                self._retry_flush_thread = threading.Thread(
                    target=self._retry_flush_loop,
                    name="platform-retry-flush-worker",
                    daemon=True,
                )
                self._retry_flush_thread.start()
            if self._followup_sched_thread is None or not self._followup_sched_thread.is_alive():
                self._followup_sched_stop.clear()
                self._followup_sched_thread = threading.Thread(
                    target=self._followup_scheduler_loop,
                    name="followup-daily-scheduler",
                    daemon=True,
                )
                self._followup_sched_thread.start()
            if self._hosting_sched_thread is None or not self._hosting_sched_thread.is_alive():
                self._hosting_sched_stop.clear()
                self._hosting_sched_thread = threading.Thread(
                    target=self._hosting_scheduler_loop,
                    name="hosting-schedule-poller",
                    daemon=True,
                )
                self._hosting_sched_thread.start()

    def _followup_scheduler_loop(self) -> None:
        while not self._followup_sched_stop.wait(self._followup_sched_interval_seconds):
            with contextlib.suppress(Exception):
                self.followup_controller.check_scheduled_trigger()

    def _hosting_scheduler_loop(self) -> None:
        delay = self._hosting_sched_interval_seconds
        failures = 0
        while not self._hosting_sched_stop.is_set():
            woke = self._hosting_sched_wake.wait(delay)
            if self._hosting_sched_stop.is_set():
                break
            if woke:
                self._hosting_sched_wake.clear()
            try:
                result = self.check_hosting_schedule_tick()
            except Exception as exc:
                result = self._schedule_failure("tick_failed", exc, {})
            # Re-evaluate the entire plan on each retry. Never replay a previous
            # start or block stop/config-change signals with a sleep.
            transient = (result.get("action") in ("start_failed", "switch_failed")
                         and result.get("reason") == "platform_unavailable")
            failures = min(5, failures + 1) if transient else 0
            delay = self._hosting_sched_interval_seconds
            if failures:
                delay = min(delay, 2 ** (failures - 1))

    def stop_retry_flush_worker(self, timeout_seconds: float = 1.0) -> None:
        self._presence_stop.set()
        self._presence_wake.set()
        if self._hosting_monitor and self._hosting_monitor is not threading.current_thread():
            self._hosting_monitor.join(timeout=timeout_seconds)
        self._retry_flush_stop.set()
        self._followup_sched_stop.set()
        self._hosting_sched_stop.set()
        self._hosting_sched_wake.set()
        self._bg_perf_stop.set()
        with self._lock:
            thread = self._retry_flush_thread
            self._retry_flush_thread = None
            sched_thread = self._followup_sched_thread
            self._followup_sched_thread = None
            hosting_sched_thread = self._hosting_sched_thread
            self._hosting_sched_thread = None
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=max(0.1, float(timeout_seconds)))
        if sched_thread is not None and sched_thread.is_alive() and sched_thread is not threading.current_thread():
            sched_thread.join(timeout=max(0.1, float(timeout_seconds)))
        if (
            hosting_sched_thread is not None
            and hosting_sched_thread.is_alive()
            and hosting_sched_thread is not threading.current_thread()
        ):
            hosting_sched_thread.join(timeout=max(0.1, float(timeout_seconds)))

    def _flush_platform_retry_queue_safe(
        self,
        *,
        trigger: str,
        max_items: int = 20,
        ignore_backoff: bool = False,
    ) -> dict[str, Any] | None:
        if (
            not self.platform_client.is_authenticated
            or self.platform_client.offline_mode
            or self.platform_client.is_guest
        ):
            return None
        try:
            flushed = (
                self.platform_client.flush_retry_queue(
                    max_items=max_items,
                    ignore_backoff=ignore_backoff,
                )
                if self.platform_client.pending_queue_size > 0
                else {"succeeded": 0, "requeued": 0, "dropped": 0, "remaining": 0}
            )
            if int(flushed.get("succeeded") or 0) > 0 or int(flushed.get("dropped") or 0) > 0:
                self.log(
                    "info",
                    "platform",
                    (
                        f"retry_queue_flushed trigger={trigger} "
                        f"succeeded={flushed.get('succeeded', 0)} "
                        f"requeued={flushed.get('requeued', 0)} "
                        f"dropped={flushed.get('dropped', 0)} "
                        f"remaining={flushed.get('remaining', 0)}"
                    ),
                )
            with contextlib.suppress(Exception):
                history_flush = self.flush_boss_history_cache(ignore_backoff=ignore_backoff)
                if history_flush.get("attempted"):
                    flushed["boss_history"] = history_flush
            return flushed
        except Exception as exc:
            err_diag = (
                platform_mod.format_platform_error_diag(exc)
                if isinstance(exc, platform_mod.PlatformClientError)
                else f"err={type(exc).__name__}"
            )
            self.log("warning", "platform", f"retry_queue_flush_failed trigger={trigger} {err_diag}")
            return None

    def _retry_flush_loop(self) -> None:
        while not self._retry_flush_stop.wait(self._retry_flush_interval_seconds):
            flush_chat = getattr(self.platform_client, "flush_chat_archive", None)
            if flush_chat is not None:
                try:
                    flush_chat()
                except Exception:
                    self.log("warning", "platform", "chat_archive_flush_failed")
            self._flush_platform_retry_queue_safe(trigger="periodic", max_items=20, ignore_backoff=False)
            flush_telemetry = getattr(self.platform_client, "flush_run_telemetry", None)
            if flush_telemetry is not None:
                try:
                    flush_telemetry(on_rejected=lambda summary: self.log("warning", "platform", summary))
                except Exception as exc:
                    self.log("warning", "platform",
                             f"run_telemetry_flush_failed {platform_mod.telemetry_error_summary(exc)}")
            if (
                self.platform_client.is_authenticated
                and not self.platform_client.offline_mode
                and self.error_reporter.pending_count > 0
            ):
                try:
                    self.error_reporter.flush_queue(max_items=10)
                except Exception:
                    pass

    @property
    def _should_run_loop(self) -> bool:
        return self._auto_run_loop or (self._loop_factory is not None)

    def has_active_loop(self) -> bool:
        with self._lock:
            return bool(self._loop_starting or (self._loop_thread is not None and self._loop_thread.is_alive()))

    def _foreground_inspecting(self) -> bool:
        if not self.is_self_check_running() or self.has_active_loop() or self._active_run_id:
            return False
        if self._boss_ui_lock.acquire(blocking=False):
            self._boss_ui_lock.release()
            return False
        # Another thread is already reading the workbench. Keep the watchdog's
        # independent route, window and popup checks without rebinding its UIA tree.
        win = getattr(self.boss, "bound_window", None)
        if not win or self.anomaly_monitor.active_alert is not None:
            return False
        try:
            docs = self.boss.discover_documents(win.hwnd, timeout_s=0.1)
            if not docs or self.boss.detect_boss_app_error_window():
                return False
            if any(w.is_visible and w.hwnd != win.hwnd and w.width > 0 and w.height > 0
                   and anomaly_mod.HUMAN_VERIFICATION_TEXT_RE.search(w.title or "")
                   for w in self.boss.backend.list_top_windows({win.pid})):
                return False
            # Inspect the visible business frame as well as routes: a verification
            # dialog may be rendered inline without changing the URL.
            collector = self.anomaly_monitor.collector
            walker = self.boss._resolve_walker()
            with anomaly_mod.be.uia_observation(self.boss):
                for d in docs:
                    if d.is_offscreen or d.element is None or d.url.startswith("file:"):
                        continue
                    if any(anomaly_mod.HUMAN_VERIFICATION_TEXT_RE.search(text)
                           for text in collector._sample_element_texts(d.element, walker)):
                        return False
            return all(not (anomaly_mod.HUMAN_VERIFICATION_URL_RE.search(d.url or "")
                            or anomaly_mod.LOGIN_EXPIRED_URL_RE.search(d.url or "")
                            or anomaly_mod.HUMAN_VERIFICATION_TEXT_RE.search(d.name or ""))
                       for d in docs)
        except Exception:
            return False

    def is_self_check_running(self) -> bool:
        with self._lock:
            return bool(
                getattr(self, "_self_check_in_progress", 0) > 0
                or (getattr(self, "_self_check_state", None) or {}).get("running", False)
            )

    def is_idle_for_background_boss_ui(self) -> bool:
        if self.has_active_loop() or self.is_self_check_running() or self._active_run_id:
            return False
        if self.followup_controller is not None and self.followup_controller.is_running():
            return False
        if self.auto_reply_controller.status(combined_active=False).get("standalone_state") == "paused":
            return False
        return not self.is_hosting_active()

    def _is_yesterday_performance_synced_today(self) -> bool:
        today_iso = platform_mod._china_today_iso()
        yesterday = (datetime.fromisoformat(today_iso).date() - timedelta(days=1)).isoformat()
        origin = self.operation_counts.observe()
        with self._lock:
            last = self._last_performance
            cached = dict(last[1]) if last and last[0] == origin else {}
        return bool(
            cached.get("stat_date") == yesterday
            and cached.get("synced_on_date") == today_iso
            and cached.get("uploaded")
            and cached.get("dashboard_uploaded")
        )

    def _run_background_yesterday_performance_once(
        self,
        *,
        force: bool = False,
        delay_seconds: float = 0.0,
    ) -> dict[str, Any]:
        if delay_seconds > 0 and self._bg_perf_stop.wait(max(0.0, float(delay_seconds))):
            return {"ok": False, "skipped": True, "code": "shutdown"}
        if self._bg_perf_stop.is_set():
            return {"ok": False, "skipped": True, "code": "shutdown"}
        if not self.is_idle_for_background_boss_ui():
            return {
                "ok": False,
                "skipped": True,
                "code": "busy_deferred",
                "message": "自检或托管运行中，已跳过本次后台昨日业绩采集",
            }
        if not callable(getattr(self.boss, "collect_daily_performance", None)):
            return {
                "ok": False,
                "skipped": True,
                "code": "performance_collector_unavailable",
            }
        if not force and self._is_yesterday_performance_synced_today():
            return {"ok": True, "skipped": True, "skipped_cached": True, "code": "already_synced"}
        try:
            return self._sync_yesterday_performance(
                force=force,
                allow_navigation=True,
                require_idle=True,
                backfill_monthly=True,
                non_blocking_ui_lock=True,
            )
        except Exception as exc:
            self.log("warn", "boss_electron", f"bg_yesterday_performance_failed err={type(exc).__name__}")
            return {"ok": False, "code": "bg_performance_error", "error": type(exc).__name__}

    def schedule_background_yesterday_performance_sync(
        self,
        *,
        delay_seconds: float | None = None,
        force: bool = False,
    ) -> bool:
        # Compatibility entry point. Presence heartbeats must never navigate BOSS.
        return False

    def _bg_perf_interrupted(self):
        return (self._bg_perf_stop.is_set() or self._has_blocking_anomaly_for_schedule()
                or not self.is_idle_for_background_boss_ui())

    def _daily_check_key(self):
        try:
            person = self.platform_client.operation_person_stamp()
            if not person[0]:
                return None
            with self._boss_ui_lock:
                account = self._read_record_identity(wait_for_probe=True, daily_check=True)
            if not isinstance(account, str) or not account.strip():
                self.log("info", "self_check", "daily_cache_skip=unverified_workbench")
                return None
            if self.platform_client.operation_person_stamp() != person:
                return None
            return (platform_mod._china_today_iso(), person[0], account.strip())
        except Exception as exc:
            self.log("warn", "self_check", f"daily_cache_probe={type(exc).__name__}")
            return None

    def _daily_check_file(self, key):
        # Rotate one encrypted file per platform user for ephemeral workbenches.
        # The full scope inside the protected payload must still match on read.
        scope = (key[1], "workbench:") if key[2].startswith("workbench:") else key[1:]
        ident = hashlib.sha256(json.dumps(scope).encode()).hexdigest()
        return self._self_check_timings_path.with_name(f"daily-check-{ident}.bin")

    def _daily_check_read(self, key):
        if not key:
            return {}
        try:
            data = json.loads(secrets_dpapi.dpapi_unprotect(self._daily_check_file(key).read_bytes()))
            if data.get("key") == list(key) and isinstance(data.get("steps"), dict):
                return data["steps"]
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, AttributeError, RuntimeError) as exc:
            self.log("warn", "self_check", f"daily_cache_read={type(exc).__name__}")
        return {}

    def _daily_check_save(self, key, step, value):
        if not key or key[0] != platform_mod._china_today_iso():
            return
        try:
            with self._lock:
                steps = self._daily_check_read(key)
                steps[step] = value
                blob = json.dumps({"key": key, "steps": steps}, ensure_ascii=False).encode()
                secrets_dpapi._atomic_write_bytes(self._daily_check_file(key), secrets_dpapi.dpapi_protect(blob))
        except Exception as exc:
            self.log("warn", "self_check", f"daily_cache_write={type(exc).__name__}")

    def _restore_daily_jobs(self, cached):
        jobs = cached.get("jobs")
        if not isinstance(jobs, dict) or not jobs.get("ok") or not isinstance(jobs.get("jobs"), list):
            return None
        meta = {k: v for k, v in jobs.items() if k != "jobs"}
        with self._lock:
            self._published_jobs = list(jobs["jobs"])
            self._published_jobs_meta = {**meta, "daily_cached": True}
            self._published_jobs_date = platform_mod._china_today_iso()
        return {**jobs, "daily_cached": True}

    def _sync_self_check_history(self):
        """Only a foreground self-check may automatically navigate to the data page."""
        client = self.platform_client
        if (not self.is_self_check_running() or not client.is_authenticated or client.offline_mode
                or client.is_guest or self.has_active_loop() or self.is_hosting_active()
                or self._active_run_id or self._bg_perf_stop.is_set()
                or self.auto_reply_controller.status(combined_active=False).get("standalone_state") == "paused"):
            return {"ok": False, "skipped": True, "code": "unavailable"}
        request = self._begin_performance_request()
        if not request[1] or not request[1].person[0]:
            return self._performance_unavailable()
        return self._sync_yesterday_performance(
            force=True, request=request, allow_navigation=True, backfill_monthly=True,
            non_blocking_ui_lock=True,
        )

    def _schedule_background_update_check(
        self,
        *,
        check_beta_updates: bool,
        auto_download: bool = True,
    ) -> bool:
        with self._lock:
            if self._bg_update_thread is not None and self._bg_update_thread.is_alive():
                return False

            def _worker() -> None:
                try:
                    self._run_update_check(
                        check_beta_updates=check_beta_updates,
                        auto_download=auto_download,
                    )
                except Exception as exc:
                    self.log("warn", "updater", f"bg_update_check_failed err={type(exc).__name__}")

            thread = threading.Thread(
                target=_worker,
                name="bg-update-check",
                daemon=True,
            )
            self._bg_update_thread = thread
            thread.start()
        return True

    def _schedule_background_queue_flush(self, *, trigger: str = "self_check") -> bool:
        can_flush_platform = bool(
            self.platform_client.is_authenticated
            and not self.platform_client.offline_mode
            and not self.platform_client.is_guest
        )
        has_err_reports = self.error_reporter.pending_count > 0
        if not can_flush_platform and not has_err_reports:
            return False
        with self._lock:
            if self._bg_flush_thread is not None and self._bg_flush_thread.is_alive():
                return False

            def _worker() -> None:
                if can_flush_platform:
                    self._flush_platform_retry_queue_safe(
                        trigger=trigger,
                        max_items=20,
                        ignore_backoff=True,
                    )
                if self.error_reporter.pending_count > 0:
                    with contextlib.suppress(Exception):
                        self.error_reporter.flush_queue(max_items=10)

            thread = threading.Thread(
                target=_worker,
                name="bg-queue-flush",
                daemon=True,
            )
            self._bg_flush_thread = thread
            thread.start()
        return True

    @staticmethod
    def _boss_ui_hosting_busy() -> dict[str, Any]:
        return {
            "ok": False,
            "code": "hosting_run_active",
            "message": "托管运行中，请先暂停后再执行自检或拉取岗位",
        }

    def prepare_exit_cleanup(self, *, timeout_seconds: float | None = None) -> dict[str, Any]:
        """Execute strict exit cleanup sequence BEFORE Sidecar terminates:
        1) Stop active greeting loop & background anomaly monitor.
        2) Move BOSS window back onto primary monitor if on secondary or offscreen.
        3) Close/disable virtual secondary display ONLY (never touches physical monitors).
        """
        with self._lock:
            if self._exit_cleaned_up:
                return {
                    "ok": True,
                    "already_cleaned": True,
                    "boss_returned_to_primary": False,
                    "virtual_display_closed": False,
                }
            self._exit_cleaned_up = True
            run_id = self._loop_run_id or self._active_run_id
            loop = self._active_loop
            thread = self._loop_thread

        self._taskbar.close()
        # Step 1: Stop active reply controller, greeting loop, and anomaly monitor with tight join budgets
        # so moving BOSS back to primary & closing virtual display always have ample time before RPC timeout.
        join_budget = min(1.8, max(0.3, float(timeout_seconds))) if timeout_seconds is not None else 1.8
        reply_join_s = min(0.6, max(0.15, join_budget * 0.35))
        loop_join_s = min(1.1, max(0.2, join_budget * 0.65))
        with contextlib.suppress(Exception):
            self.auto_reply_controller.stop_standalone(join_timeout=reply_join_s)
        with contextlib.suppress(Exception):
            if getattr(self, "followup_controller", None) is not None:
                self.followup_controller.stop(join_timeout=reply_join_s)
        if run_id and (loop is not None or (thread is not None and thread.is_alive())):
            try:
                self._stop_active_loop(
                    str(run_id),
                    reason="sidecar_shutdown",
                    timeout_seconds=loop_join_s,
                )
            except Exception:
                if loop is not None and hasattr(loop, "request_stop"):
                    try:
                        loop.request_stop()
                    except Exception:
                        pass
                if thread is not None and thread.is_alive() and thread is not threading.current_thread():
                    thread.join(timeout=loop_join_s)
        self.anomaly_monitor.stop()
        self.stop_retry_flush_worker(timeout_seconds=0.3)

        # Step 2: Ensure BOSS window is CONFIRMED back on primary monitor BEFORE turning off virtual display
        boss_returned = False
        needs_primary = False
        boss_move_detail: dict[str, Any] = {}
        try:
            boss_state = self.boss.detect_state(ax_timeout_s=0.15)
            win = boss_state.get("window")
            boss_state_name = str(boss_state.get("state") or "")
            if isinstance(win, dict) and win.get("hwnd"):
                if win.get("is_on_primary_monitor") is False or self._display_side == "secondary":
                    needs_primary = True
            elif self._display_side == "secondary" and boss_state_name != "not_running":
                needs_primary = True

            if needs_primary:
                if hasattr(self.boss, "switch_display"):
                    with contextlib.suppress(Exception):
                        boss_move_detail = dict(self.boss.switch_display(target="primary") or {})
                        boss_returned = bool(boss_move_detail.get("ok"))
                if not boss_returned:
                    if self._boss_recaller is not None:
                        boss_move_detail = dict(self._boss_recaller() or {})
                    else:
                        boss_move_detail = dict(self.boss.recall_to_primary() or {})
                    boss_returned = bool(boss_move_detail.get("ok"))
                if boss_returned:
                    # Re-verify live window coordinates confirm BOSS is no longer on secondary monitor
                    with contextlib.suppress(Exception):
                        verify_state = self.boss.detect_state(ax_timeout_s=0.15)
                        v_win = verify_state.get("window")
                        if isinstance(v_win, dict) and v_win.get("hwnd") and v_win.get("is_on_primary_monitor") is False:
                            boss_returned = False
                            boss_move_detail["verify_failed"] = "window_still_on_secondary_monitor"
                if boss_returned:
                    self._display_side = "primary"
                    self._display_revision = time.monotonic_ns() // 1000
        except Exception as exc:
            needs_primary = True
            boss_returned = False
            boss_move_detail = {"ok": False, "error": str(exc)}

        # Hard safety gate: NEVER close virtual secondary display if BOSS failed to return to primary!
        if needs_primary and not boss_returned:
            with self._lock:
                self._exit_cleaned_up = False
            vdd_skipped = {
                "ok": False,
                "action": "aborted_boss_still_on_secondary",
                "reason": "boss_return_to_primary_unconfirmed",
                "virtual_display_closed": False,
                "physical_monitors_untouched": True,
            }
            self.log(
                "warning",
                "display",
                f"prepare_exit_aborted_vdd_close reason=boss_return_to_primary_unconfirmed detail={boss_move_detail}",
            )
            return {
                "ok": False,
                "reason": "boss_return_to_primary_unconfirmed",
                "already_cleaned": False,
                "needs_primary": True,
                "boss_returned_to_primary": False,
                "boss_move": boss_move_detail,
                "virtual_display": vdd_skipped,
                "virtual_display_closed": False,
                "physical_monitors_untouched": True,
            }

        # Step 3: Close ONLY the virtual secondary display (safe no-op if not active; never touches physical)
        vdd_close_res: dict[str, Any] = {
            "ok": True,
            "action": "noop",
            "virtual_display_closed": False,
            "physical_monitors_untouched": True,
        }
        try:
            if self._vdd_closer_fn is not None:
                vdd_close_res = dict(self._vdd_closer_fn())
            else:
                import virtual_display as vdd_mod
                vdd_close_res = dict(vdd_mod.close_virtual_display_only())
        except Exception as exc:
            vdd_close_res = {
                "ok": False,
                "action": "error",
                "virtual_display_closed": False,
                "physical_monitors_untouched": True,
                "error": str(exc),
            }

        return {
            "ok": bool(vdd_close_res.get("ok", True)),
            "already_cleaned": False,
            "needs_primary": needs_primary,
            "boss_returned_to_primary": boss_returned,
            "boss_move": boss_move_detail,
            "virtual_display": vdd_close_res,
            "virtual_display_closed": bool(vdd_close_res.get("virtual_display_closed")),
            "physical_monitors_untouched": bool(vdd_close_res.get("physical_monitors_untouched", True)),
        }

    def shutdown(self, *, timeout_seconds: float | None = None) -> None:
        """Stop any running greeting loop cleanly, return BOSS to primary, and close virtual display."""
        self.prepare_exit_cleanup(timeout_seconds=timeout_seconds)

    def _on_anomaly_cleared(self, payload: dict[str, Any]) -> None:
        enriched = dict(payload or {})
        codes: list[str] = []
        raw_single = str(enriched.get("cleared_code") or enriched.get("code") or "").strip()
        if raw_single:
            codes.append(raw_single)
        for item in enriched.get("cleared_codes") or []:
            s = str(item or "").strip()
            if s and s not in codes:
                codes.append(s)
        if not codes:
            return
        enriched["cleared"] = True
        enriched["cleared_code"] = codes[0]
        enriched["cleared_codes"] = codes
        self.emit_event("event.health_alert", enriched)
        self.log(
            "info",
            "anomaly_monitor",
            f"anomaly_cleared code={','.join(codes)}",
        )

    def _on_anomaly_freeze(self, alert: dict[str, Any], run_id: str | None) -> None:
        self._taskbar.release()
        self._notice_fault(alert, run_id)
        if getattr(self, "followup_controller", None) is not None and self.followup_controller.is_running():
            with contextlib.suppress(Exception):
                self.followup_controller.stop(join_timeout=0.05)
        if not run_id:
            return
        with self._lock:
            loop = self._active_loop if self._loop_run_id == str(run_id) else None
            code_str = str(alert.get("code") or "")
            if code_str:
                self._active_step = self._phase_label("paused", code_str)
        if loop is not None and hasattr(loop, "request_pause"):
            try:
                if isinstance(loop, electron_greeting_loop.ElectronGreetingLoop):
                    loop.request_pause(code_str or "anomaly_active")
                else:
                    loop.request_pause()
            except Exception:
                pass
        try:
            with contextlib.closing(self._open_ledger()) as db:
                summary = self._run_summary(db, str(run_id))
            self.emit_event("event.run_state", summary)
        except Exception:
            pass
        code_val = str(alert.get("code") or "")
        detail = ""
        if code_val == "capture_black_frame":
            reason = str(alert.get("matched_signal") or "").partition(":")[0]
            if reason not in {"blank_or_flat_frame", "capture_error", "invalid_crop_bounds", "crop_outside_window_bounds",
                              "ambiguous_dpi_crop_bounds", "boss_window_not_bound"}:
                reason = "other"
            detail = f" capture_reason={reason} on_secondary={alert.get('boss_on_secondary_display')}"
        self.log("warning", "anomaly_monitor", f"run_frozen code={code_val} run_id={run_id}{detail}")
        if code_val == "human_verification_required" or str(alert.get("severity") or "") == "critical":
            # BOSS's own crash dialog is reported under the existing boss_ui_error
            # category so the platform schema stays unchanged; the structured code
            # (boss_app_error) is still carried in context_json.
            self._safe_auto_report(
                trigger_stage="auto_greet",
                error_type="captcha_freeze" if code_val == "human_verification_required" else "boss_ui_error",
                severity="critical",
                title=str(alert.get("title") or f"托管冻结告警：{code_val}"),
                message=str(alert.get("detail") or alert.get("message") or ""),
                context_json={"code": code_val, "run_id": str(run_id)},
            )

    def _snapshot_logs(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._logs)

    def _safe_auto_report(
        self,
        *,
        trigger_stage: str,
        error_type: str,
        severity: str,
        title: str,
        message: str = "",
        stack_trace: str = "",
        context_json: dict[str, Any] | None = None,
        include_recent_logs: bool = True,
    ) -> None:
        try:
            self.error_reporter.submit_report(
                include_recent_logs=include_recent_logs,
                title=title,
                trigger_stage=trigger_stage,
                error_type=error_type,
                severity=severity,
                message=message,
                stack_trace=stack_trace,
                context_json=context_json,
                manual=False,
            )
        except Exception:
            pass

    # ------------------------------------------------------------------ Logging & Push Events

    @staticmethod
    def _ui_log_level(level: str) -> str:
        norm = str(level or "info").strip().lower()
        if norm in ("warn", "warning"):
            return "warn"
        if norm in ("error", "critical", "fatal"):
            return "error"
        return "info"

    def _to_desktop_log_entry(self, entry: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": str(entry.get("id") or ""),
            "timestamp": str(entry.get("timestamp") or ""),
            "level": self._ui_log_level(str(entry.get("level") or "info")),
            "stage": str(entry.get("stage") or entry.get("component") or "sidecar"),
            "message": str(entry.get("message") or ""),
        }

    def log(self, level: str, component: str, message: str, **meta: Any) -> dict[str, Any]:
        now = time.time()
        lvl = str(level).lower()
        comp = str(component)
        redacted_msg = llm_client.redact_pii(str(message))
        with self._lock:
            self._log_seq += 1
            entry_id = f"log-{self._log_seq}"
            entry = {
                "id": entry_id,
                "at": now,
                "timestamp": time.strftime("%H:%M:%S", time.localtime(now)),
                "level": lvl,
                "component": comp,
                "stage": comp,
                "message": redacted_msg,
                "meta": llm_client.redact_payload(meta) if meta else {},
            }
            self._logs.append(entry)
        self.emit_event("event.log", entry)
        if comp in ("auto_reply", "electron_greeting_loop") and " skip_issue=" in redacted_msg:
            issue = redacted_msg.rsplit(" skip_issue=", 1)[1]
            if issue == "conversation_open_failed" and " open_detail=" in redacted_msg:
                detail = redacted_msg.split(" open_detail=", 1)[1].split(" ", 1)[0]
                self._report_skipped_item(comp, issue, detail)
            else:
                self._report_skipped_item(comp, issue)
        return entry

    def _report_skipped_item(self, component, code, detail=""):
        labels = {
            "message_recalled": "消息已撤回", "human_draft_present": "保留人工草稿",
            "conversation_mismatch": "会话发生变化", "conversation_identity_incomplete": "会话身份不完整",
            "conversation_open_failed": "打开会话失败", "missing_job_title": "会话缺少职位",
            "missing_job_identity": "对话未能确认职位", "job_not_mapped": "岗位未映射",
            "reply_receipt_unconfirmed": "回复回执未确认，已锁定防重",
            "reply_input_failed": "回复输入或提交失败",
            "reply_retry_exhausted": "回复重试达到上限",
            "reply_generation_failed": "生成回复失败",
            "reply_policy_blocked": "回复内容未通过核验",
            "resume_identity": "简历身份未确认", "coworker_incomplete": "同事沟通记录不完整",
            "resume_unreadable": "简历读取不完整", "decision_uncertain": "筛选复核结果不确定",
            "greet_button_missing": "招呼按钮不可用", "resume_open_failed": "打开简历失败",
        }
        if code not in labels:
            return
        details = {
            "resume_overlay_blocked": "简历浮层仍在遮挡",
            "conversation_row_not_clickable": "未找到可点击的会话行",
            "conversation_switch_timeout": "会话切换超时",
            "conversation_not_opened": "对话未载入", "no_open_chat_dialog": "未出现对话内容",
            "chat_document_missing": "聊天页未就绪", "foreground_input_deferred": "前台操作冲突",
            "conversation_identity_incomplete": "会话身份不完整",
            "conversation_account_mismatch": "账号不一致", "conversation_id_mismatch": "会话标识不一致",
            "conversation_mismatch": "会话未匹配", "conversation_selection_mismatch": "选中行不一致",
        }
        extra = {}
        if code == "conversation_open_failed" and detail in details:
            labels[code] += "（" + details[detail] + "）"
            extra["open_detail"] = detail
        now = time.monotonic()
        with self._lock:
            recent = [t for t in self._skip_recent.get(code, ()) if now - t < 1800]
            self._skip_recent[code] = (recent + [now])[-3:]
            repeated = (code not in ("message_recalled", "human_draft_present") and len(recent) >= 2
                        and now - self._skip_alert_at.get(code, -1800.) >= 1800)
            if repeated:
                self._skip_alert_at[code] = now
            elif now - self._skip_report_at.get(code, -600.0) < 600:
                return
            self._skip_report_at[code] = now
        threading.Thread(target=self._safe_auto_report, kwargs={
            "trigger_stage": "auto_reply" if component == "auto_reply" else "auto_greet",
            "error_type": "boss_ui_error", "severity": "warning",
            "title": ("托管重复异常 · " if repeated else "托管已跳过单条任务 · ") + labels[code],
            "include_recent_logs": False,
            "message": ("30 分钟内至少 3 次，已跳过异常项" if repeated else "仅跳过当前项，继续处理其他任务"),
            "context_json": {"code": code, "repeat_window": "3in30" if repeated else "single", **extra},
        }, name="hosting-skip-report", daemon=True).start()

    def emit_event(self, method: str, params: dict[str, Any]) -> int:
        """Broadcast an asynchronous JSON-RPC 2.0 notification to authenticated clients."""
        if method not in PUSH_EVENT_METHODS:
            raise ValueError(f"unknown_push_event:{method}")
        with self._lock:
            targets = list(self._connections)
            desktop_conns = set(self._desktop_connections)
        if not targets:
            return 0
        default_frame = protocol.encode_message(protocol.make_notification(method, params))
        desktop_frame: bytes | None = default_frame
        if method == "event.boss_window" and ("mode" not in params or "attached" not in params):
            # Rust dock_manager owns BossWindowEvent; partial sidecar payloads would clobber dock state.
            desktop_frame = None
        elif method == "event.log":
            desktop_frame = protocol.encode_message(
                protocol.make_notification(method, self._to_desktop_log_entry(params))
            )
        delivered = 0
        dead: list[protocol.RpcConnection] = []
        for conn in targets:
            if method == "event.boss_render_relaunch" and conn not in desktop_conns:
                continue
            frame = desktop_frame if conn in desktop_conns else default_frame
            if frame is None:
                continue
            try:
                conn.write_line(frame)
                delivered += 1
            except Exception:
                dead.append(conn)
        if dead:
            with self._lock:
                for conn in dead:
                    self._connections.discard(conn)
                    self._desktop_connections.discard(conn)
        return delivered

    def is_window_lost_check_enabled(self) -> bool:
        """Return whether BOSS window-lost detection/alerts/pauses are enabled (defaults to True)."""
        try:
            raw = self.provider.get_settings() or {}
            st = raw.get("settings") or {}
            return bool(st.get("boss_window_lost_check_enabled", True))
        except Exception:
            return True

    def is_hosting_active(self) -> bool:
        """Return True only while a greeting run or active hosting loop is genuinely running."""
        with self._lock:
            run_id = self._active_run_id
            loop_thread = self._loop_thread
            loop_alive = bool(loop_thread is not None and loop_thread.is_alive())
        if getattr(self, "auto_reply_controller", None) is not None:
            with contextlib.suppress(Exception):
                if self.auto_reply_controller.status().get("standalone_state") == "running":
                    return True
        if getattr(self, "followup_controller", None) is not None:
            with contextlib.suppress(Exception):
                if self.followup_controller.is_running():
                    return True
        if not run_id:
            return False
        if loop_alive:
            try:
                with contextlib.closing(self._open_ledger()) as db:
                    return ledger.control_state(db, str(run_id)) == "running"
            except Exception:
                return True
        try:
            with contextlib.closing(self._open_ledger()) as db:
                return ledger.control_state(db, str(run_id)) == "running"
        except Exception:
            return False

    def _notice_fault(self, alert, run_id):
        event = {anomaly_mod.AnomalyCode.LOGIN_EXPIRED.value: "login_error",
                 anomaly_mod.AnomalyCode.HUMAN_VERIFICATION_REQUIRED.value: "verification"}
        code = alert.get("code")
        self._personal_notice(event.get(code, "runtime_error"), run_id, reason=code if code in {
            "window_lost", "boss_app_error", "rate_limited", "capture_black_frame", "loop_runtime_error",
        } else "")

    def emit_health_alert(self, alert: dict[str, Any]) -> None:
        if alert.get("requires_manual_resume") or alert.get("severity") in ("critical", "error"):
            self._notice_fault(alert, alert.get("run_id"))
        payload = dict(alert or {})
        code = str(payload.get("code") or "")
        if code == anomaly_mod.AnomalyCode.LOGIN_EXPIRED.value:
            invalidate = getattr(self.boss, "invalidate_operation_session", None)
            if invalidate:
                invalidate()
        if (
            code == anomaly_mod.AnomalyCode.WINDOW_LOST.value
            and not self.is_hosting_active()
            and not bool(payload.get("send_toast"))
        ):
            # Never pop desktop Toast or beep for idle WINDOW_LOST; preserve send_toast=True when
            # AnomalyMonitor detected WINDOW_LOST during an active run right before freezing it.
            payload["send_toast"] = False
            payload["play_sound"] = False
            payload["severity"] = "info"
        with self._lock:
            self._health_alerts.append(payload)
            if len(self._health_alerts) > 50:
                self._health_alerts = self._health_alerts[-50:]
        self.emit_event("event.health_alert", payload)

    # ------------------------------------------------------------------ Connection Loop & Auth Gate

    def _execute_and_write_rpc(
        self,
        conn: protocol.RpcConnection,
        req_id: Any,
        method: str,
        params: dict[str, Any],
        *,
        desktop_wire: bool,
    ) -> None:
        try:
            result = self._dispatch_for_client(method, params, desktop_wire=desktop_wire)
            if req_id is not None:
                conn.write_line(protocol.encode_message(protocol.make_response(req_id, result)))
        except protocol.ProtocolError as exc:
            with contextlib.suppress(OSError, BrokenPipeError):
                conn.write_line(
                    protocol.encode_message(protocol.make_error(req_id, exc.code, exc.message, exc.data))
                )
        except FileNotFoundError as exc:
            with contextlib.suppress(OSError, BrokenPipeError):
                conn.write_line(
                    protocol.encode_message(protocol.make_error(req_id, protocol.NOT_FOUND, str(exc)))
                )
        except platform_mod.PlatformClientError as exc:
            err_code = protocol.AUTH_REQUIRED if exc.status_code == 401 else protocol.INTERNAL_ERROR
            with contextlib.suppress(OSError, BrokenPipeError):
                conn.write_line(
                    protocol.encode_message(
                        protocol.make_error(req_id, err_code, str(exc), exc.to_dict())
                    )
                )
        except ValueError as exc:
            with contextlib.suppress(OSError, BrokenPipeError):
                conn.write_line(
                    protocol.encode_message(protocol.make_error(req_id, protocol.INVALID_PARAMS, str(exc)))
                )
        except Exception as exc:
            self._safe_auto_report(
                trigger_stage=error_reporter_mod.infer_stage_from_rpc_method(
                    method if isinstance(method, str) else ""
                ),
                error_type="rpc_error",
                severity="error",
                title=f"RPC 执行异常（{method}）：{type(exc).__name__}",
                message=str(exc),
                context_json={"rpc_method": str(method or "")},
            )
            with contextlib.suppress(OSError, BrokenPipeError):
                conn.write_line(
                    protocol.encode_message(protocol.make_error(req_id, protocol.INTERNAL_ERROR, str(exc)))
                )

    def serve_connection(self, conn: protocol.RpcConnection) -> None:
        """Serve one NDJSON JSON-RPC 2.0 connection with strict first-frame auth.hello.

        Slow UIA / display / network RPCs (``ASYNC_RPC_METHODS``) run in background
        worker threads so lightweight RPCs (schedule save, record queries, health,
        reminders) are never starved on the single Named Pipe connection.
        """
        authenticated = False
        desktop_wire = False
        async_sem = getattr(self, "_rpc_async_sem", None) or threading.BoundedSemaphore(8)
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
                        client_name = str(params.get("client") or "").strip().lower()
                        requested_proto = str(params.get("protocol") or "").strip()
                        desktop_wire = client_name == "boss-hosting-desktop"
                        with self._lock:
                            self._connections.add(conn)
                            if desktop_wire:
                                self._desktop_connections.add(conn)
                        conn.write_line(
                            protocol.encode_message(
                                protocol.make_response(
                                    req_id,
                                    {
                                        "authenticated": True,
                                        "protocol_version": "2.0" if requested_proto == "2.0" else "1.0",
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

                    # Capture when read, before waiting for an async worker slot.
                    if method in HOSTING_TRANSITIONS:
                        params = {**params, "_stop_epoch": self._stop_epoch if not self._terminating.is_set() else -1}
                    if method in ASYNC_RPC_METHODS or method in HOSTING_TRANSITIONS:
                        def _run_async(
                            _req_id: Any = req_id,
                            _method: str = method,
                            _params: dict[str, Any] = params,
                            _desktop_wire: bool = desktop_wire,
                        ) -> None:
                            async_sem.acquire()
                            try:
                                self._execute_and_write_rpc(
                                    conn,
                                    _req_id,
                                    _method,
                                    _params,
                                    desktop_wire=_desktop_wire,
                                )
                            finally:
                                async_sem.release()

                        threading.Thread(
                            target=_run_async,
                            name=f"rpc-async-{method}",
                            daemon=True,
                        ).start()
                        continue

                    self._execute_and_write_rpc(conn, req_id, method, params, desktop_wire=desktop_wire)
                except protocol.ProtocolError as exc:
                    conn.write_line(
                        protocol.encode_message(protocol.make_error(req_id, exc.code, exc.message, exc.data))
                    )
                    if not authenticated:
                        break
                except Exception as exc:
                    conn.write_line(
                        protocol.encode_message(protocol.make_error(req_id, protocol.INTERNAL_ERROR, str(exc)))
                    )
        finally:
            with self._lock:
                self._connections.discard(conn)
                self._desktop_connections.discard(conn)
            conn.close()

    def dispatch(self, method: str, params: dict[str, Any] | None = None) -> Any:
        return self._dispatch_for_client(method, params, desktop_wire=False)

    def _dispatch_for_client(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        desktop_wire: bool = False,
    ) -> Any:
        handler = self._methods.get(method)
        if handler is None:
            raise protocol.ProtocolError(protocol.METHOD_NOT_FOUND, f"method_not_found:{method}")
        try:
            if method in HOSTING_TRANSITIONS:
                args = dict(params or {})
                epoch = args.pop("_stop_epoch", self._stop_epoch)
                with self._hosting_transition:
                    if epoch != self._stop_epoch or self._terminating.is_set():
                        raise protocol.ProtocolError(protocol.CONFLICT, "run_stopping")
                    raw = handler(args)
            else:
                raw = handler(params or {})
        except (sqlite3.Error, OSError):
            if method == "run.greeting_records":
                raise protocol.ProtocolError(protocol.INTERNAL_ERROR, "greeting_records_read_failed") from None
            if method == "reply.records.list":
                raise protocol.ProtocolError(protocol.INTERNAL_ERROR, "reply_records_read_failed") from None
            if method == "reply.conversation.detail":
                raise protocol.ProtocolError(protocol.INTERNAL_ERROR, "reply_conversation_read_failed") from None
            raise
        if not desktop_wire:
            return raw
        return self._adapt_result_for_desktop(method, raw)

    def _adapt_result_for_desktop(self, method: str, result: Any) -> Any:
        """Shape RPC payloads to match compiled React `apps/desktop/src/types/ipc.ts` contracts."""
        if method == "jobs.list" and isinstance(result, dict):
            return [self._to_desktop_job_summary(j) for j in (result.get("jobs") or [])]
        if method in ("jobs.get", "jobs.update_switches") and isinstance(result, dict):
            adapted = dict(result)
            adapted["switches"] = self._extract_ui_switches(result.get("switches") or {})
            return adapted
        if method in ("reply.mappings.get", "reply.mappings.save") and isinstance(result, dict):
            return self._flatten_reply_mappings(result)
        if method == "reply.takeovers.list" and isinstance(result, dict):
            return self._flatten_takeovers(result)
        if method == "logs.recent" and isinstance(result, dict):
            return [self._to_desktop_log_entry(e) for e in (result.get("items") or [])]
        return result

    # ------------------------------------------------------------------ RPC: system.*

    @staticmethod
    def _boss_state_summary(state: str) -> str:
        mapping = {
            "workbench_ready": "BOSS 客户端已就绪（工作台已登录）",
            "login_page": "BOSS 客户端处于登录页，请扫码登录",
            "tray_hidden": "BOSS 客户端隐藏在系统托盘中",
            "not_running": "未检测到运行中的 BOSS 官方客户端",
        }
        return mapping.get(state, f"BOSS 客户端状态：{state}")

    def _personal_notice(self, event, run=None, **details):
        with contextlib.suppress(Exception):
            if run:
                with self._lock:
                    if run == self._active_run_id:
                        details["stats"] = dict(self._active_loop_stats or {})
                        loop = self._active_loop if self._loop_run_id == run else None
                    else:
                        loop = None
                if loop:
                    with contextlib.suppress(Exception):
                        details["active"] = loop.active_seconds()
            self._hosting_notices.notify(event, run, **details)

    def _schedule_progress_notice(self):
        with self._lock:
            run, loop = self._active_run_id, self._active_loop
            if not run or self._loop_run_id != run or not loop or run in self._stopping_run_ids:
                return
            stats = dict(self._active_loop_stats or {})
        remaining = loop.config.target - stats.get("sent", 0)
        if remaining > 0:
            self._hosting_notices.progress(run, active=loop.active_seconds(),
                                           eta=loop.greeting_eta(remaining), stats=stats)

    def _rpc_xiaoba(self, params):
        pc = self.platform_client
        owner = pc.candidate_name_scope()
        if not owner or str((pc.user or {}).get("id")) != str(params.get("user_id")):
            raise ValueError("xiaoba_account_changed")
        enabled = params.get("enabled")
        if enabled is not None and type(enabled) is not bool:
            raise ValueError("xiaoba_invalid_setting")
        try:
            kind = params.get("kind", "exchange")
            if kind not in ("exchange", "schedule", "anomaly"):
                raise ValueError("xiaoba_invalid_setting")
            write_exchange = enabled is not None and kind == "exchange"
            data = pc.hosting_request(
                "PATCH" if write_exchange else "GET", "/xiaoba/me",
                body={"enabled": enabled} if write_exchange else None,
                candidate_owner=owner, timeout_seconds=6,
            )
            if owner != pc.candidate_name_scope():
                raise ValueError("xiaoba_account_changed")
            return {**data, **self._hosting_notices.preferences(owner, kind, enabled)}
        except platform_mod.PlatformClientError as exc:
            if exc.status_code == 401:
                raise ValueError("xiaoba_login_required") from None
            raise

    def _rpc_system_health(self, _params: dict[str, Any]) -> dict[str, Any]:
        boss_state = self.boss.detect_state(ax_timeout_s=0.1)
        state_name = str(boss_state.get("state") or "not_running")
        engine_info = _load_version()
        main_procs = int(boss_state.get("main_process_count") or 0)
        boss_running = main_procs > 0 or state_name != "not_running"
        boss_visible = bool(boss_state.get("window")) and state_name in ("workbench_ready", "login_page")
        boss_logged_in = state_name == "workbench_ready"
        pending_receipts = self._pending_receipts_for_current_account()
        return {
            "ok": True,
            "pid": os.getpid(),
            "uptime_seconds": round(time.time() - self._started_at, 2),
            "engine": engine_info,
            "app_version": engine_info["version"],
            "release_channel": engine_info["channel"],
            "sidecar_version": engine_info["version"],
            "error_reports_pending": self.error_reporter.pending_count,
            "state_dir": str(state_paths.state_dir()),
            "boss_state": state_name,
            "boss_window": boss_state.get("window"),
            "boss_running": boss_running,
            "boss_visible": boss_visible,
            "boss_logged_in": boss_logged_in,
            "uia_ready": os.name == "nt",
            "dpapi_ready": os.name == "nt",
            "summary": self._boss_state_summary(state_name),
            "active_run_id": self._active_run_id,
            "active_alert": self.anomaly_monitor.active_alert_dict(),
            "recent_alerts": list(self._health_alerts[-5:]),
            "pending_receipts": pending_receipts,
            "pending_receipt_count": len(pending_receipts),
        }

    def _rpc_system_find_boss(self, params):
        path = self.boss.resolve_exe_path()
        return {"found": bool(path and path.is_file()), "path": str(path or "")}

    def _watch_boss_exit(self):
        from boss_install import EXIT_CONFIRM_SECONDS, ExitWatch, EXE, same_session, wait_for_processes
        watch = ExitWatch()
        delay = 0.0
        while not self._presence_stop.wait(delay):
            delay = 0.25  # fallback for a failed process query or inaccessible handle
            try:
                if not self._exit_with_boss or self._render_restarting.is_set():
                    watch.poll(None, False, time.monotonic())
                    delay = 0.75
                    continue
                pids = {p.pid for p in self.boss.backend.list_boss_processes(strict=True)
                        if p.exe.lower() == EXE and same_session(p.pid)}
                if watch.poll(bool(pids), self._exit_with_boss and not self._render_restarting.is_set(), time.monotonic()):
                    if self.emit_event("event.boss_process_exited", {}):
                        return
                elif pids:
                    if wait_for_processes(pids):
                        delay = 0.0  # rescan immediately, including any new BOSS instance
                else:
                    delay = EXIT_CONFIRM_SECONDS if watch.seen else 0.75
            except Exception:
                # Failed enumeration is not evidence of a process exit.
                watch.poll(None, self._exit_with_boss, time.monotonic())

    def _rpc_system_wake_boss(self, params: dict[str, Any]) -> dict[str, Any]:
        timeout_s = float(params.get("timeout_seconds", 5.0))
        with self._boss_ui_lock:
            result = dict(self.boss.wake_from_tray(timeout_s=timeout_s))
        state_name = str(result.get("state") or "not_running")
        result.setdefault("ok", bool(result.get("woke") or state_name in ("workbench_ready", "login_page")))
        result.setdefault("message", self._boss_state_summary(state_name))
        self.emit_event(
            "event.boss_window",
            {
                "state": state_name,
                "window": result.get("window"),
                "launched": result.get("launched"),
                "reused_existing": result.get("reused_existing"),
            },
        )
        self.log(
            "info",
            "boss_electron",
            f"wake_boss state={state_name} launched={result.get('launched')} "
            f"reused_existing={result.get('reused_existing')}",
        )
        return result

    def _finalize_primary_display_return(self, *, hwnd_hint: int = 0) -> dict[str, Any]:
        """Switch only the BOSS window. Virtual display teardown belongs to prepare_exit."""
        recalled: dict[str, Any] = {}
        acquired = self._boss_ui_lock.acquire(timeout=2.0)
        try:
            target_hwnd = int(
                hwnd_hint
                or getattr(getattr(self.boss, "bound_window", None), "hwnd", 0)
                or 0
            )
            backend = getattr(self.boss, "backend", None)
            sync_fn = getattr(backend, "sync_chromium_window_frame", None)
            if target_hwnd and callable(sync_fn):
                recalled["frame_sync"] = sync_fn(target_hwnd)
            if target_hwnd and os.name == "nt" and hasattr(backend, "recall_window_to_primary"):
                import focus_guard

                recalled["brought_to_foreground"] = bool(
                    focus_guard.restore_foreground(target_hwnd, timeout_seconds=0.3)
                )
        except Exception as exc:
            self.log("warn", "boss_electron", f"primary_return_sync_warn={type(exc).__name__}:{exc}")
        finally:
            if acquired:
                self._boss_ui_lock.release()
        return {"virtual_display_closed": False, **recalled}

    def _rpc_system_recall_boss(self, _params: dict[str, Any]) -> dict[str, Any]:
        """Recall BOSS window from secondary/virtual/offscreen display back to primary and refresh window_lost."""
        self._taskbar.release()
        self._smart_manual_primary = True
        with self._lock:
            self._display_generation += 1
            self._secondary_requested = False
        if self._boss_recaller is not None:
            result = dict(self._boss_recaller())
        else:
            acquired = self._boss_ui_lock.acquire(timeout=2.0)
            try:
                result = dict(self.boss.recall_to_primary())
            finally:
                if acquired:
                    self._boss_ui_lock.release()
            if result.get("ok"):
                post = self._finalize_primary_display_return(hwnd_hint=int(result.get("hwnd") or 0))
                result["virtual_display_closed"] = False
                if "brought_to_foreground" in post:
                    result["brought_to_foreground"] = bool(
                        result.get("brought_to_foreground") or post["brought_to_foreground"]
                    )
        cleared_window_lost = False
        if result.get("ok"):
            self._taskbar.refresh()
            self._display_side = "primary"
            self._display_revision = time.monotonic_ns() // 1000
            self.anomaly_monitor.update_boss_display_side(False)
            current_alert = self.anomaly_monitor.active_alert
            if current_alert is not None and current_alert.code == anomaly_mod.AnomalyCode.WINDOW_LOST:
                resolved = self.anomaly_monitor.clear_if_resolved(
                    run_id=self._active_run_id,
                    check_screenshot=False,
                )
                cleared_window_lost = bool(resolved.get("resolved") and resolved.get("cleared_code") == "window_lost")
        result["active_alert"] = self.anomaly_monitor.active_alert_dict()
        result["cleared_window_lost"] = cleared_window_lost
        self.emit_event("event.boss_window", {"recall": result, "display": self._display_side})
        self.log("info", "boss_electron", f"recall_boss ok={result.get('ok')} display={result.get('display')}")
        return result

    def _rpc_system_prepare_exit(self, params: dict[str, Any]) -> dict[str, Any]:
        timeout = params.get("timeout_seconds")
        return self.prepare_exit_cleanup(
            timeout_seconds=float(timeout) if timeout is not None else 2.5
        )

    @staticmethod
    def _monitors_signature(monitors: list[dict[str, Any]]) -> str:
        parts = []
        for idx, mon in enumerate(monitors):
            dev = str(mon.get("device") or f"M{idx}")
            rect = mon.get("work_rect") or mon.get("rect") or []
            parts.append(f"{dev}:{int(bool(mon.get('is_primary')))}:{rect}")
        return "|".join(sorted(parts))

    @staticmethod
    def _vdd_driver_status_safe() -> dict[str, Any]:
        try:
            import virtual_display as vdd_mod
            status = dict(vdd_mod.driver_status())
            status["virtual_active"] = bool(vdd_mod.is_virtual_active())
            return status
        except Exception:
            return {"installed": False, "virtual_active": False}

    def _run_verify_secondary_switch(self, *, settle_seconds: float = 0.08) -> dict[str, Any]:
        verify_fn = getattr(self.boss, "verify_secondary_display_switch", None)
        if callable(verify_fn):
            res = dict(verify_fn(settle_seconds=settle_seconds))
        else:
            # Compatible fallback for lightweight mock adapters implementing list_display_monitors + switch_display
            monitors = list(self.boss.list_display_monitors()) if hasattr(self.boss, "list_display_monitors") else []
            secondary = [m for m in monitors if not bool(m.get("is_primary"))]
            if len(monitors) < 2 or not secondary:
                res = {
                    "ok": False,
                    "verified": False,
                    "code": "no_secondary_display",
                    "message": "当前仅检测到 1 块主显示器，请先安装/启用虚拟副屏",
                    "monitor_count": len(monitors),
                    "secondary_display_available": False,
                }
            elif hasattr(self.boss, "switch_display"):
                started_sec = bool(getattr(self.boss, "is_on_secondary_display", lambda: False)())
                to_sec = dict(self.boss.switch_display(target="secondary"))
                if not to_sec.get("ok") or not to_sec.get("on_secondary_display"):
                    res = {
                        "ok": False,
                        "verified": False,
                        "code": str(to_sec.get("code") or "secondary_move_failed"),
                        "message": str(to_sec.get("message") or "BOSS 窗口未能成功切换至副屏"),
                        "monitor_count": len(monitors),
                        "secondary_display_available": True,
                    }
                else:
                    if not started_sec:
                        to_pri = dict(self.boss.switch_display(target="primary"))
                        if not to_pri.get("ok") or to_pri.get("on_secondary_display"):
                            res = {
                                "ok": False,
                                "verified": False,
                                "code": str(to_pri.get("code") or "primary_return_failed"),
                                "message": str(to_pri.get("message") or "切回主屏验证未通过"),
                                "monitor_count": len(monitors),
                                "secondary_display_available": True,
                            }
                        else:
                            res = {
                                "ok": True,
                                "verified": True,
                                "code": "verified",
                                "monitor_count": len(monitors),
                                "secondary_display_available": True,
                                "returned_to_primary": True,
                                "message": "副屏可切换性验证通过（已确认 BOSS 窗口可正常移入副屏并切回主屏）",
                            }
                    else:
                        res = {
                            "ok": True,
                            "verified": True,
                            "code": "verified",
                            "monitor_count": len(monitors),
                            "secondary_display_available": True,
                            "returned_to_primary": False,
                            "message": "副屏可切换性验证通过",
                        }
            else:
                res = {
                    "ok": False,
                    "verified": False,
                    "code": "switch_display_unsupported",
                    "message": "当前环境不支持副屏切换验证",
                    "monitor_count": len(monitors),
                    "secondary_display_available": len(monitors) >= 2 and len(secondary) > 0,
                }

        monitors_now = list(self.boss.list_display_monitors()) if hasattr(self.boss, "list_display_monitors") else []
        sig = self._monitors_signature(monitors_now)
        with self._lock:
            if res.get("ok") and res.get("verified"):
                self._secondary_switch_verified = True
                self._secondary_switch_verified_sig = sig
                self._secondary_switch_verified_at = time.time()
                self._secondary_switch_last_error = ""
            else:
                self._secondary_switch_verified = False
                self._secondary_switch_verified_sig = ""
                self._secondary_switch_last_error = str(res.get("message") or res.get("code") or "verification_failed")
        return res

    @staticmethod
    def _published_job_titles(job: dict[str, Any]) -> set[str]:
        return {job["title"], *(job.get("title_aliases") or ())}

    def _boss_job_title_is_ambiguous(self, title: str) -> bool:
        with self._lock:
            return sum(title in self._published_job_titles(job) for job in self._published_jobs) > 1

    def _boss_job_recruiting_status(self, title: str) -> bool | None:
        with self._lock:
            if self._published_jobs_date != platform_mod._china_today_iso():
                return None
            matches = [job for job in self._published_jobs if title in self._published_job_titles(job)]
        if len(matches) == 1:
            return matches[0].get("status") == "active"
        return None

    def _reply_owner_matches(self, owner: str) -> bool:
        with self._lock:
            label = str(self._published_jobs_meta.get("account_label") or "").strip()
        return self._job_owner_matches(label, owner)

    def _job_owner_matches(self, label: str, owner: str) -> bool:
        # A missing BOSS display name is represented by a legacy placeholder.
        # Compare both sides using the same platform identity as metrics sync.
        return (not owner or not label or
                self._effective_boss_account_label(label) == self._effective_boss_account_label(owner))

    def _sync_mapped_job_metrics_batch(
        self,
        published_jobs: list[dict[str, Any]],
        *,
        account_label: str = "",
    ) -> dict[str, Any] | None:
        """Push latest BOSS live job status & counts for already-mapped jobs via ``POST /api/v1/mappings/batch``."""
        if (
            not published_jobs
            or not self.platform_client.is_authenticated
            or self.platform_client.offline_mode
            or self.platform_client.is_guest
        ):
            return None
        daily_list = self.platform_client.daily_mappings_list()
        if not daily_list:
            return None
        by_title = {
            str(m.get("boss_published_title") or "").strip(): m
            for m in daily_list
            if isinstance(m, dict) and str(m.get("boss_published_title") or "").strip()
        }
        batch_items: list[dict[str, Any]] = []
        title_counts = Counter(
            title for job in published_jobs for title in self._published_job_titles(job)
        )
        for job in published_jobs:
            title = str(job.get("title") or "").strip()
            if title_counts[title] > 1:
                continue
            matched_titles = [t for t in self._published_job_titles(job) if t in by_title and title_counts[t] == 1]
            saved_title = title if title in matched_titles else (matched_titles[0] if len(matched_titles) == 1 else "")
            mapped = by_title.get(saved_title)
            if not mapped or mapped.get("job_id") is None:
                continue
            if not self._job_owner_matches(account_label, str(mapped.get("boss_account_label") or "").strip()):
                continue
            if mapped.get("boss_job_id") and str(mapped["boss_job_id"]) != str(job.get("boss_job_id") or ""):
                continue
            batch_items.append(
                {
                    "boss_account_label": str(account_label or mapped.get("boss_account_label") or "当前BOSS账号"),
                    "boss_published_title": saved_title,
                    "company_id": mapped.get("company_id"),
                    "job_id": mapped.get("job_id"),
                    "wordbook_id": mapped.get("wordbook_id"),
                    "reply_enabled": bool(mapped.get("reply_enabled", True)),
                    "boss_job_status": str(job.get("status_label") or job.get("status") or ""),
                    "boss_city": str(job.get("city") or ""),
                    "boss_salary": str(job.get("salary") or ""),
                    "viewed_me_count": int(job.get("viewed_me_count") or 0),
                    "chatted_count": int(job.get("chatted_count") or 0),
                    "interested_count": int(job.get("interested_count") or 0),
                }
            )
        if not batch_items:
            return None
        try:
            return self.platform_client.sync_daily_mappings_batch(
                batch_items,
                boss_account_label=account_label or "当前BOSS账号",
            )
        except Exception as exc:
            self.log("warning", "platform", f"sync_mapped_job_metrics_batch_failed err={type(exc).__name__}: {exc}")
            return None

    def _enrich_performance_records_with_mappings(
        self,
        records: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        daily_list = self.platform_client.daily_mappings_list()
        by_title = {
            str(m.get("boss_published_title") or "").strip(): m
            for m in daily_list
            if isinstance(m, dict) and str(m.get("boss_published_title") or "").strip()
        }
        enriched: list[dict[str, Any]] = []
        for rec in records or []:
            item = dict(rec)
            if item.get("scope_type") == "per_job":
                title = str(item.get("boss_job_title") or "").strip()
                mapped = by_title.get(title)
                if mapped:
                    if item.get("unified_company_id") is None and mapped.get("company_id") is not None:
                        item["unified_company_id"] = int(mapped["company_id"])
                    if item.get("unified_job_id") is None and mapped.get("job_id") is not None:
                        item["unified_job_id"] = int(mapped["job_id"])
            enriched.append(item)
        return enriched

    def _begin_performance_request(self):
        self.current_performance.expire_lease()
        interruptions = self.current_performance.interruption_count
        with self._lock:
            self._performance_request_seq += 1
            sequence = self._performance_request_seq
        return sequence, self.operation_counts.observe(), interruptions

    def _sync_yesterday_performance(
        self,
        *,
        force: bool = False,
        stat_date: str | None = None,
        collect_per_job: bool = True,
        allow_navigation: bool = True,
        request=None,
        require_idle: bool = False,
        backfill_monthly: bool = False,
        non_blocking_ui_lock: bool = False,
    ) -> dict[str, Any]:
        if require_idle:
            if not self.is_idle_for_background_boss_ui():
                return {**self._performance_unavailable(), **self._boss_ui_hosting_busy()}
            if self.is_self_check_running():
                return {
                    **self._performance_unavailable(),
                    "code": "self_check_active",
                    "message": "一键自检进行中，已延后昨日业绩采集",
                }
        sequence, origin, interruptions = request if request is not None else self._begin_performance_request()

        def current():
            return (origin is not None and origin == self.operation_counts.observe()
                    and sequence == self._performance_request_seq
                    and interruptions == self.current_performance.interruption_count)

        with self._performance_sync_lock:
            if not current():
                return self._performance_unavailable()
            return self._collect_and_sync_performance(
                force=force, stat_date=stat_date, collect_per_job=collect_per_job, allow_navigation=allow_navigation,
                origin=origin, current=current, require_idle=require_idle, backfill_monthly=backfill_monthly,
                non_blocking_ui_lock=non_blocking_ui_lock,
            )

    def _clear_performance_snapshot(self):
        with self._lock:
            self._performance_sync_state = {}
            self._performance_sync_origin = None
            self._last_performance = None
        self._presence_wake.set()
        self.emit_event("event.operation_session", {})

    @staticmethod
    def _performance_unavailable():
        return {"ok": False, "synced": False, "uploaded": False, "stat_date": yesterday_china_iso(),
                "code": "performance_session_unavailable", "message": "当前会话昨日业绩未采集",
                "all_jobs_metrics": dict.fromkeys(platform_mod._PERFORMANCE_COUNTS)}

    def _collect_and_sync_performance(
        self, *, force: bool, stat_date: str | None, collect_per_job: bool, allow_navigation: bool,
        origin, current, require_idle: bool = False, backfill_monthly: bool = False,
        non_blocking_ui_lock: bool = False,
    ) -> dict[str, Any]:
        requested_date = str(stat_date or "").strip()
        today_iso = platform_mod._china_today_iso()
        yesterday = (datetime.fromisoformat(today_iso).date() - timedelta(days=1)).isoformat()
        target_date = requested_date or yesterday
        try:
            valid_date = datetime.strptime(target_date, "%Y-%m-%d").date().isoformat() == target_date
        except ValueError:
            valid_date = False
        if not valid_date or target_date > yesterday:
            return {
                "ok": False, "synced": False, "uploaded": False, "stat_date": target_date,
                "code": "performance_invalid_stat_date", "message": "回查日期必须为昨天或更早的日期",
            }
        self.current_performance.expire_lease()
        with self._lock:
            last = self._last_performance
            cached = dict(last[1]) if last and last[0] == origin else {}
        if (
            not force
            and cached.get("stat_date") == target_date
            and cached.get("synced_on_date") == today_iso
            and bool(cached.get("uploaded"))
            and (target_date != yesterday or cached.get("dashboard_uploaded"))
            and current()
        ):
            return {
                **cached,
                "ok": True,
                "synced": True,
                "skipped_cached": True,
                "message": f"昨日业绩({target_date})已同步",
            }

        collect_fn = getattr(self.boss, "collect_daily_performance", None)
        if not callable(collect_fn):
            return {
                "ok": False,
                "synced": False,
                "uploaded": False,
                "skipped_cached": False,
                "stat_date": target_date,
                "code": "performance_collector_unavailable",
                "message": f"当前适配器未支持昨日业绩({target_date})自动采集",
            }

        collected: dict[str, Any] = {}
        intent = self.current_performance.start_snapshot(origin) if target_date == yesterday else None
        if target_date == yesterday and intent is None and self.current_performance.awaiting_activation(origin):
            return self._performance_unavailable()

        def collection_current():
            return current() and (intent is None or self.current_performance.accepts(intent))
        captured_date: str | None = None
        day_changed = False
        verified = False
        monthly = {}
        monthly_yesterday = {}
        history_days = 0
        history_complete = False
        month_started = time.monotonic()
        monthly_ms = 0
        monthly_fn = getattr(self.boss, "collect_monthly_performance", None)
        in_check = backfill_monthly and not require_idle
        deadline = time.monotonic() + 60

        def report_job(index, total):
            self._update_self_check_step(
                "monthly_data", status="running",
                detail=f"正在核对月报，岗位 {index}/{total}…",
            )
            self._overlay_progress("self_check", f"月报 {index}/{total}",
                                   fraction=0.63 + 0.29 * (index - 1) / total,
                                   remaining_ms=max(1800, (total - index + 1) * 2300))

        def cancel_read(*, check_budget=True):
            if require_idle:
                return self._bg_perf_interrupted()
            return in_check and (self._bg_perf_stop.is_set() or (check_budget and time.monotonic() >= deadline)
                                 or self.anomaly_monitor.active_alert is not None
                                 or self.has_active_loop() or self.is_hosting_active()
                                 or not self.is_self_check_running()
                                 or self.platform_client.operation_person_stamp() != origin.person)

        for attempt in range(2):
            if attempt:
                # A verification failure or a midnight rollover changes what "yesterday" means:
                # recalculate the Beijing date and collect once more before reporting a failure.
                today_iso = platform_mod._china_today_iso()
                yesterday = (datetime.fromisoformat(today_iso).date() - timedelta(days=1)).isoformat()
                target_date = requested_date or yesterday
            acquired_ui = self._boss_ui_lock.acquire(blocking=not non_blocking_ui_lock)
            if not acquired_ui:
                return {
                    **self._performance_unavailable(),
                    "code": "boss_ui_busy",
                    "message": "BOSS 页面正忙，已跳过本次后台昨日业绩采集",
                }
            try:
                if require_idle:
                    if not self.is_idle_for_background_boss_ui():
                        return {**self._performance_unavailable(), **self._boss_ui_hosting_busy()}
                    if self.is_self_check_running():
                        return {
                            **self._performance_unavailable(),
                            "code": "self_check_active",
                            "message": "一键自检进行中，已延后昨日业绩采集",
                        }
                if not collection_current() or cancel_read():
                    return self._performance_unavailable()
                if (attempt == 0 and backfill_monthly and allow_navigation
                        and target_date == yesterday and callable(monthly_fn)):
                    with self._lock:
                        jobs = list(self._published_jobs) if self._published_jobs_date == today_iso else []
                        meta = dict(self._published_jobs_meta)
                    try:
                        has_job_list = collect_per_job and "job_management" in meta.get("sources", [])
                        kwargs_monthly: dict[str, Any] = {
                            "today": today_iso,
                            "allow_navigation": allow_navigation,
                            "job_account": (meta.get("boss_account_id") or "", meta.get("observed_account_label") or ""),
                        }
                        if getattr(monthly_fn, "__func__", None) is BossElectronAdapter.collect_monthly_performance:
                            kwargs_monthly["cancel"] = cancel_read
                            if in_check:
                                kwargs_monthly["progress"] = report_job
                                kwargs_monthly["jobs_deadline"] = deadline - 10
                        if collect_per_job and not has_job_list:
                            kwargs_monthly["discover_jobs"] = True
                        try:
                            month_started = time.monotonic()
                            monthly = monthly_fn(jobs if has_job_list else [], **kwargs_monthly)
                            monthly_ms = round(1000 * (time.monotonic() - month_started))
                        except TypeError as exc:
                            if "discover_jobs" not in kwargs_monthly or "discover_jobs" not in str(exc):
                                raise
                            kwargs_monthly.pop("discover_jobs", None)
                            monthly = monthly_fn(jobs if has_job_list else [], **kwargs_monthly)
                    except Exception as exc:
                        self.log("warn", "boss_electron", f"boss_monthly_collect_failed type={type(exc).__name__}")
                # A slow final read may cross the UI time budget. Keep already
                # verified scopes, but stop all navigation on deadline or interruption.
                if cancel_read(check_budget=not bool(monthly)):
                    return {"ok": False, "skipped": True, "code": "busy_deferred"}
                from_monthly = self._monthly_legacy_snapshot(monthly, target_date)
            finally:
                self._boss_ui_lock.release()
            if cancel_read(check_budget=not bool(monthly)) or not collection_current():
                return self._performance_unavailable()
            # Persist verified monthly data before the separate daily fallback can time out.
            if monthly and platform_mod._china_today_iso() == today_iso:
                monthly_yesterday = next(
                    ({key: row[key] for key in MONTHLY_METRIC_COLUMNS.values()}
                     for scope in monthly.get("scopes", []) if not scope.get("boss_job_title")
                     for row in scope["items"] if row["stat_date"] == target_date),
                    {},
                )
                history_days = len({row["stat_date"] for scope in monthly.get("scopes", [])
                                    if not scope.get("boss_job_title") for row in scope["items"]
                                    if today_iso[:7] == row["stat_date"][:7] and row["stat_date"] < today_iso})
                if in_check:
                    self._overlay_progress("self_check", "同步月报", fraction=0.93, remaining_ms=2500)
                history_complete = self._save_monthly_backfill(monthly, origin.person, today_iso)
                monthly = {}
            collected = from_monthly
            if not collected:
                if cancel_read() and in_check and history_days and not cancel_read(check_budget=False) and collection_current():
                    return {"ok": history_complete, "uploaded": history_complete, "code": "monthly_only",
                            "history_days": history_days, "history_complete": history_complete}
                if not self._boss_ui_lock.acquire(blocking=not non_blocking_ui_lock):
                    return {**self._performance_unavailable(), "code": "boss_ui_busy"}
                try:
                    if cancel_read() or not collection_current() or (require_idle and self.is_self_check_running()):
                        return self._performance_unavailable()
                    collected = dict(collect_fn(
                        stat_date=target_date,
                        collect_per_job=collect_per_job,
                        allow_navigation=allow_navigation,
                        **({"cancel": cancel_read} if (require_idle or in_check) and
                           getattr(collect_fn, "__func__", None) is BossElectronAdapter.collect_daily_performance else {}),
                    ))
                finally:
                    self._boss_ui_lock.release()
            if cancel_read(check_budget=not bool(collected)):
                return {"ok": False, "skipped": True, "code": "busy_deferred"}
            if not collection_current():
                return self._performance_unavailable()
            captured_date = collected.get("captured_stat_date")
            day_changed = platform_mod._china_today_iso() != today_iso
            verified = (
                not day_changed
                and collected.get("date_selected") is True
                and captured_date == target_date
            )
            if verified:
                break
            code = str(collected.get("code") or "")
            retryable = (
                day_changed
                or collected.get("date_selected") is True
                or code.startswith("performance_")
            )
            if attempt == 0 and retryable:
                self.log(
                    "warning",
                    "boss_electron",
                    f"performance_collect_retry date={target_date} reason={code or 'date_unverified'}",
                )
                continue
            break
        account_label = self._effective_boss_account_label(str(collected.get("boss_account_label") or ""))
        records = list(collected.get("records") or []) if verified and collected.get("ok") else []
        collected_ok = bool(records)
        complete = collected_ok and any(
            item.get("scope_type") == "all_jobs" and item.get("collection_status", "success") == "success"
            for item in records
        )
        failure_code = (("performance_day_changed" if day_changed else "performance_date_unverified")
                        if collected.get("ok") and not verified else collected.get("code") or "collect_failed")
        if not collected_ok:
            captured_date = None
            records = [{
                "scope_type": "all_jobs", "collection_status": "failed",
                "metric_status": collected.get("metric_status") or {},
            }]
        records = self._enrich_performance_records_with_mappings(records)
        if not collection_current():
            return self._performance_unavailable()

        uploaded = False
        queued = False
        upload_error = ""
        scope_results: list[dict[str, Any]] = []
        legacy_skipped = 0
        if (
            self.platform_client.is_authenticated
            and not self.platform_client.offline_mode
            and not self.platform_client.is_guest
        ):
            try:
                ingest_res = self.platform_client.ingest_daily_performance(
                    stat_date=target_date,
                    boss_account_label=account_label,
                    records=records,
                    captured_stat_date=captured_date,
                    boss_account_id=collected.get("boss_account_id"),
                    expected_person=origin.person,
                    enqueue_on_failure=True,
                )
                uploaded = bool(ingest_res.get("ok"))
                scope_results = list(ingest_res.get("results") or [])
                legacy_skipped = int(ingest_res.get("legacy_skipped_records") or 0)
                queued = bool(ingest_res.get("queued"))
                if not uploaded:
                    upload_error = str(ingest_res.get("error") or ingest_res.get("code") or "")
            except Exception as exc:
                upload_error = str(exc)
                self.log("warning", "platform", f"performance_daily_ingest_failed err={type(exc).__name__}")

        if not current():
            return self._performance_unavailable()
        totals = [row for row in records if row.get("scope_type") == "all_jobs"]
        observed = totals[0] if len(totals) == 1 and verified and collected_ok else {}
        coverage = observed.get("metric_status") or {}
        metrics = {}
        for key in platform_mod._PERFORMANCE_COUNTS:
            value = observed.get(key)
            valid = (type(value) is int and value >= 0 and coverage.get(key, "observed") == "observed"
                     and observed.get("collection_status") != "failed")
            metrics[key] = value if valid else None
        is_yesterday = target_date == yesterday
        dashboard_result = (self.current_performance.publish_result(intent, target_date, metrics)
                            if is_yesterday else "unavailable")
        state_record: dict[str, Any] = {
            "ok": collected_ok and bool(uploaded or not self.platform_client.is_authenticated
                                        or self.platform_client.offline_mode),
            "synced": bool(uploaded and complete),
            "uploaded": bool(uploaded and complete),
            "report_uploaded": uploaded,
            "collection_results": scope_results,
            "legacy_skipped_records": legacy_skipped,
            "captured_stat_date": captured_date,
            "metric_status": collected.get("metric_status") or {},
            "code": "ok" if complete else failure_code,
            "queued": bool(queued),
            "skipped_cached": False,
            "stat_date": target_date,
            "synced_on_date": today_iso,
            "synced_at": time.strftime("%H:%M:%S"),
            "boss_account_label": account_label,
            "records_count": sum(item.get("collection_status") != "failed" for item in records),
            "per_job_count": int(collected.get("per_job_count") or 0),
            "all_jobs_metrics": metrics,
            "monthly_yesterday_metrics": monthly_yesterday,
            "monthly_ms": monthly_ms,
            "history_days": history_days,
            "history_complete": history_complete,
            "dashboard_uploaded": dashboard_result == "applied",
            "dashboard_result": dashboard_result,
            "owner": origin.person[0],
            "skipped_jobs": list(collected.get("skipped_jobs") or []),
            "upload_error": upload_error,
            "message": (
                f"昨日业绩({target_date})已同步"
                if uploaded and complete
                else (
                    f"昨日业绩({target_date})已采集，待网络恢复补传"
                    if queued
                    else (
                        f"昨日业绩({target_date})采集成功（上报失败：{upload_error}）"
                        if upload_error
                        else f"昨日业绩({target_date})已采集（未登录云端）"
                    )
                )
            ),
        }
        if not collected_ok:
            state_record["message"] = f"昨日业绩({target_date})采集未完成"
        with self.current_performance.lock:
            if not collection_current():
                return self._performance_unavailable()
            with self._lock:
                self._last_performance = origin, dict(state_record)
                local_only = intent is None and self.current_performance.lease is None
                if is_yesterday and (dashboard_result == "applied" or local_only):
                    self._performance_sync_origin = origin
                    self._performance_sync_state = dict(state_record)
        self.log(
            "info" if uploaded else "warn",
            "boss_electron",
            f"sync_yesterday_performance date={target_date} records={len(records)} uploaded={uploaded} queued={queued}",
        )
        return state_record

    def _effective_boss_account_label(self, observed_label: str = "") -> str:
        """Return a stable non-empty BOSS session label, falling back to the logged-in platform user."""
        clean = str(observed_label or "").strip()
        if clean and clean != "当前BOSS账号":
            return clean
        user = getattr(getattr(self, "platform_client", None), "user", None)
        if isinstance(user, dict):
            for key in ("display_name", "employee_name", "full_name", "username"):
                val = str(user.get(key) or "").strip()
                if val:
                    return val[:64]
            uid = user.get("id")
            if isinstance(uid, int) and not isinstance(uid, bool):
                return f"platform:{uid}"
            if isinstance(uid, str) and uid.strip():
                return f"platform:{uid.strip()}"[:64]
        return "当前BOSS账号"

    def _rpc_boss_performance_sync_status(self, _params: dict[str, Any]) -> dict[str, Any]:
        origin = self.operation_counts.observe()
        self.current_performance.expire_lease()
        with self._lock:
            cached = dict(self._performance_sync_state) if self._performance_sync_origin == origin else {}
            if origin is not None and cached.get("stat_date") == yesterday_china_iso():
                result = {key: cached[key] for key in ("ok", "owner", "stat_date", "all_jobs_metrics",
                                                        "dashboard_uploaded", "synced_at")}
                result["uploaded"] = bool(cached.get("uploaded"))
                result["synced"] = result["dashboard_uploaded"]
                if result["synced"]:
                    result["message"] = "当前会话昨日业绩已同步至人员看板"
                elif result["uploaded"]:
                    result["message"] = f"昨日业绩({result['stat_date']})已同步云端"
                elif any(v is not None for v in (result.get("all_jobs_metrics") or {}).values()):
                    result["message"] = f"昨日业绩({result['stat_date']})已采集"
                else:
                    result["message"] = "人员看板尚未同步"
                return result
        return self._performance_unavailable()

    def _rpc_boss_sync_yesterday_performance(self, params: dict[str, Any]) -> dict[str, Any]:
        return self._sync_yesterday_performance(
            force=bool(params.get("force", True)),
            stat_date=str(params.get("stat_date") or "").strip() or None,
            collect_per_job=bool(params.get("collect_per_job", True)),
            allow_navigation=bool(params.get("allow_navigation", True)),
            require_idle=True,
            backfill_monthly=bool(params.get("backfill_monthly", True)),
        )

    @staticmethod
    def _monthly_legacy_snapshot(monthly, target_date):
        records = []
        for scope in monthly.get("scopes", []):
            row = next((row for row in scope["items"] if row["stat_date"] == target_date), {})
            if not row:
                continue
            normalized = dict(row)
            if (
                "exchanged_contact" not in normalized
                and type(normalized.get("exchanged_phone")) is int
                and type(normalized.get("exchanged_wechat")) is int
                and normalized["exchanged_phone"] >= 0
                and normalized["exchanged_wechat"] >= 0
            ):
                normalized["exchanged_contact"] = normalized["exchanged_phone"] + normalized["exchanged_wechat"]
            metrics = {key: normalized[key] for key in platform_mod._PERFORMANCE_COUNTS if key in normalized}
            if len(metrics) != len(platform_mod._PERFORMANCE_COUNTS):
                continue
            title = scope.get("boss_job_title")
            record = {"scope_type": "per_job" if title else "all_jobs", **metrics}
            if title:
                record["boss_job_title"] = title
            if scope.get("boss_job_id"):
                record["boss_job_id"] = scope["boss_job_id"]
            records.append(record)
        if not any(record["scope_type"] == "all_jobs" for record in records):
            return {}
        return {"ok": True, "date_selected": True, "captured_stat_date": target_date,
                "boss_account_label": monthly.get("boss_account_label"),
                "boss_account_id": monthly.get("boss_account_id"), "records": records,
                "per_job_count": sum(record["scope_type"] == "per_job" for record in records)}

    @staticmethod
    def _format_boss_history_upload_diag(upload: dict[str, Any]) -> str:
        parts = [f"code={upload.get('code')}"]
        if upload.get("status_code") is not None:
            parts.append(f"status={upload.get('status_code')}")
        detail = str(upload.get("detail") or "").strip()
        if detail:
            parts.append(f"detail={detail}")
        return " ".join(parts)

    def _save_boss_history(self, kind, body, person, period):
        if not body["items"] or person != self.platform_client.operation_person_stamp():
            return
        label = self._effective_boss_account_label(str(body.get("boss_account_label") or ""))
        body = platform_mod.PlatformClient._normalize_boss_history_body(
            kind, {**body, "boss_account_label": label},
        )
        if not body.get("items"):
            return
        account = body.get("boss_account_id") or label
        identity = (person[0], kind, bool(body.get("boss_account_id")), account, period,
                    body.get("boss_job_id") or body.get("boss_job_title") or "")
        key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        path = state_paths.state_dir() / "boss_history" / f"{key}.json"
        pending_path = path.with_suffix(".pending.json")
        with self._boss_history_lock:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                items = {}
                try:
                    previous = json.loads(path.read_text(encoding="utf-8"))
                    items = {self._boss_history_item_key(kind, row): row for row in previous["items"]}
                except (OSError, ValueError, KeyError, TypeError):
                    pass
                items.update((self._boss_history_item_key(kind, row), row) for row in body["items"])
                merged_body = {**body, "items": list(items.values())}
                temp = path.with_suffix(".tmp")
                temp.write_text(json.dumps(merged_body, ensure_ascii=False), encoding="utf-8")
                temp.replace(path)
            except OSError as exc:
                self.log("warn", "boss_electron", f"boss_history_cache_failed type={type(exc).__name__}")
                return
            # A previous offline batch may contain dates no longer visible today.
            payload = merged_body if kind == "monthly" and pending_path.exists() else body
            upload = self.platform_client.ingest_boss_history(kind, payload, expected_person=person)
            if upload.get("ok"):
                with contextlib.suppress(OSError):
                    pending_path.unlink(missing_ok=True)
            else:
                with contextlib.suppress(OSError):
                    pending_meta = {
                        "kind": kind,
                        "owner": person[0],
                        "code": upload.get("code"),
                        "status_code": upload.get("status_code"),
                        "detail": upload.get("detail") or "",
                    }
                    ptemp = pending_path.with_suffix(".tmp")
                    ptemp.write_text(json.dumps(pending_meta, ensure_ascii=False), encoding="utf-8")
                    ptemp.replace(pending_path)
        if not upload.get("ok"):
            self.log(
                "warn",
                "platform",
                f"boss_history_{kind} cached {self._format_boss_history_upload_diag(upload)}",
            )
        return bool(upload.get("ok"))

    def _get_boss_history_backoff(self) -> dict[str, Any]:
        state = getattr(self, "_boss_history_backoff", None)
        if not isinstance(state, dict):
            state = {"person": None, "until": 0.0, "streak": 0, "last_sig": None}
            self._boss_history_backoff = state
        return state

    def flush_boss_history_cache(
        self,
        *,
        max_files: int = 20,
        ignore_backoff: bool = False,
        monotonic_fn: Callable[[], float] | None = None,
    ) -> dict[str, Any]:
        """Replay pending cached real BOSS history batches for the current authenticated owner."""
        person = self.platform_client.operation_person_stamp()
        if (
            not person[0]
            or not self.platform_client.is_authenticated
            or self.platform_client.offline_mode
            or self.platform_client.is_guest
        ):
            return {"attempted": 0, "uploaded": 0, "failed": 0}
        history_dir = state_paths.state_dir() / "boss_history"
        if not history_dir.is_dir():
            return {"attempted": 0, "uploaded": 0, "failed": 0}
        now_mono = float((monotonic_fn or time.monotonic)())
        attempted = 0
        uploaded = 0
        failed = 0
        last_status: int | None = None
        last_detail = ""
        backoff_delay_s = 0.0
        suppress_warn = False
        with self._boss_history_lock:
            backoff = self._get_boss_history_backoff()
            if backoff.get("person") != person:
                backoff["person"] = person
                backoff["until"] = 0.0
                backoff["streak"] = 0
                backoff["last_sig"] = None
            until = float(backoff.get("until") or 0.0)
            if not ignore_backoff and until > now_mono:
                return {
                    "attempted": 0,
                    "uploaded": 0,
                    "failed": 0,
                    "deferred_backoff": True,
                    "backoff_remaining_s": round(until - now_mono, 1),
                }
            pending_files = sorted(history_dir.glob("*.pending.json"))[: max(1, int(max_files))]
            for pending_path in pending_files:
                try:
                    meta = json.loads(pending_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if not isinstance(meta, dict) or meta.get("owner") != person[0]:
                    continue
                kind = str(meta.get("kind") or "")
                if kind not in ("open-jobs", "monthly"):
                    continue
                data_path = pending_path.with_name(pending_path.name.removesuffix(".pending.json") + ".json")
                if not data_path.is_file():
                    with contextlib.suppress(OSError):
                        pending_path.unlink(missing_ok=True)
                    continue
                try:
                    cached_body = json.loads(data_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if not isinstance(cached_body, dict) or not cached_body.get("items"):
                    continue
                attempted += 1
                upload = self.platform_client.ingest_boss_history(kind, cached_body, expected_person=person)
                if upload.get("ok"):
                    uploaded += 1
                    with contextlib.suppress(OSError):
                        pending_path.unlink(missing_ok=True)
                else:
                    failed += 1
                    last_status = upload.get("status_code")
                    last_detail = str(upload.get("detail") or "")
                    with contextlib.suppress(OSError):
                        meta.update({
                            "code": upload.get("code"),
                            "status_code": last_status,
                            "detail": last_detail,
                        })
                        ptemp = pending_path.with_suffix(".tmp")
                        ptemp.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
                        ptemp.replace(pending_path)
                    # Stop immediately on deterministic server/auth rejection to avoid hammering.
                    if last_status in (401, 403, 404, 405) or upload.get("code") in (
                        "local_only", "endpoint_unavailable", "performance_owner_changed",
                    ):
                        break
            if uploaded > 0:
                backoff["until"] = 0.0
                backoff["streak"] = 0
                backoff["last_sig"] = None
            elif failed > 0 and last_status == 403:
                sig = (last_status, last_detail)
                prev_sig = backoff.get("last_sig")
                streak = int(backoff.get("streak") or 0) + 1
                backoff_delay_s = min(3600.0, 120.0 * (2 ** (streak - 1)))
                backoff["streak"] = streak
                backoff["until"] = now_mono + backoff_delay_s
                backoff["last_sig"] = sig
                suppress_warn = (not ignore_backoff) and (streak >= 2) and (prev_sig == sig)
            elif failed > 0:
                backoff["until"] = 0.0
                backoff["streak"] = 0
                backoff["last_sig"] = None
        if uploaded > 0:
            self.log("info", "platform", f"boss_history_cache_flushed uploaded={uploaded} failed={failed}")
        elif failed > 0 and not suppress_warn:
            status_part = f" status={last_status}" if last_status is not None else ""
            detail_part = f" detail={last_detail}" if last_detail else ""
            backoff_part = f" backoff_s={int(backoff_delay_s)}" if backoff_delay_s > 0 else ""
            self.log(
                "warn",
                "platform",
                f"boss_history_cache_flush_failed failed={failed}{status_part}{detail_part}{backoff_part}",
            )
        return {
            "attempted": attempted,
            "uploaded": uploaded,
            "failed": failed,
            "last_status_code": last_status,
            "last_detail": last_detail,
            "backoff_seconds": int(backoff_delay_s),
            "warn_suppressed": suppress_warn,
        }

    @staticmethod
    def _boss_history_item_key(kind, row):
        if kind == "monthly":
            return row["stat_date"]
        return bool(row.get("boss_job_id")), row.get("boss_job_id") or row["boss_job_title"]

    def _save_monthly_backfill(self, monthly, person, today):
        if monthly.get("skipped_count"):
            self.log("warn", "boss_electron", f"boss_monthly_jobs_skipped count={monthly['skipped_count']}")
        label = self._effective_boss_account_label(str(monthly.get("boss_account_label") or ""))
        account = monthly.get("boss_account_id")
        saved = True
        days = set()
        yesterday = (datetime.fromisoformat(today).date() - timedelta(days=1)).isoformat()
        for scope in monthly.get("scopes", []):
            body: dict[str, Any] = {"boss_account_label": label}
            if account:
                body["boss_account_id"] = account
            if scope.get("boss_job_id"):
                body["boss_job_id"] = scope["boss_job_id"]
            if scope.get("boss_job_title"):
                body["boss_job_title"] = scope["boss_job_title"]
            body["items"] = [
                {key: row[key] for key in ("stat_date", *MONTHLY_METRIC_COLUMNS.values())}
                for row in scope["items"]
                if isinstance(row.get("stat_date"), str) and row["stat_date"] < today
                and re.fullmatch(r"\d{4}-\d{2}-\d{2}", row["stat_date"])
            ]
            if not body["items"]:
                continue
            if not scope.get("boss_job_title"):
                days.update(row["stat_date"] for row in body["items"])
            if not self._save_boss_history("monthly", body, person, today[:7]):
                saved = False
        self.log("info", "performance", f"月报有效日期数={len(days)} scopes={len(monthly.get('scopes', []))} uploaded={saved and bool(days)}")
        expected = {f"{today[:8]}{day:02d}" for day in range(1, int(today[-2:]))}
        return saved and yesterday in days and expected.issubset(days) and not monthly.get("skipped_count")

    def _load_timings(self, path: Path) -> list[int]:
        try:
            if not path.is_file():
                return []
            raw = json.loads(path.read_text(encoding="utf-8"))
            samples = raw.get("samples_ms") if isinstance(raw, dict) else raw
            if not isinstance(samples, list):
                return []
            cleaned = [int(v) for v in samples if isinstance(v, (int, float)) and 0 < int(v) <= 360000]
            return cleaned[-_MAX_BOSS_JOBS_FETCH_TIMING_SAMPLES:]
        except Exception:
            return []

    def _save_timings(self, path: Path, samples: list[int]) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "samples_ms": samples[-_MAX_BOSS_JOBS_FETCH_TIMING_SAMPLES:],
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, path)
        except Exception:
            pass

    def _compute_fetch_jobs_timing_stats(self, samples: list[int]) -> dict[str, Any]:
        if not samples:
            return {
                "sample_count": 0,
                "avg_ms": _DEFAULT_BOSS_JOBS_FETCH_DURATION_MS,
                "median_ms": _DEFAULT_BOSS_JOBS_FETCH_DURATION_MS,
                "p90_ms": int(round(_DEFAULT_BOSS_JOBS_FETCH_DURATION_MS * 1.25)),
                "last_ms": None,
                "recommended_duration_ms": _DEFAULT_BOSS_JOBS_FETCH_DURATION_MS,
                "recent_samples_ms": [],
                "source": "default_baseline",
            }
        ordered = sorted(samples)
        n = len(ordered)
        avg_ms = int(round(sum(ordered) / n))
        mid = n // 2
        median_ms = ordered[mid] if n % 2 == 1 else int(round((ordered[mid - 1] + ordered[mid]) / 2.0))
        p90_idx = min(n - 1, max(0, int(round(0.9 * (n - 1)))))
        p90_ms = ordered[p90_idx]
        # Keep aggregate stats for diagnostics, but predict from the last five successes.
        recent = samples[-5:]
        middle = sorted(recent)
        center = (middle[len(recent) // 2] + middle[(len(recent) - 1) // 2]) / 2
        weighted = sum(i * min(center * 1.8, max(center * 0.5, ms))
                       for i, ms in enumerate(recent, 1))
        recommended_ms = max(1200, min(300000, round(weighted / sum(range(1, len(recent) + 1)))))
        return {
            "sample_count": n,
            "avg_ms": avg_ms,
            "median_ms": median_ms,
            "p90_ms": p90_ms,
            "last_ms": samples[-1],
            "recommended_duration_ms": recommended_ms,
            "recent_samples_ms": list(samples[-10:]),
            "source": "recent_weighted",
        }

    def _self_check_timing_stats(self) -> dict[str, Any]:
        # Only use job fetches to bootstrap machines with no completed full check.
        with self._lock:
            checks = self._self_check_durations_ms[-5:]
            samples = checks or self._fetch_jobs_durations_ms[-3:]
        stats = self._compute_fetch_jobs_timing_stats(samples)
        estimate = stats["recommended_duration_ms"]
        if not checks:
            estimate += 5000
        stats["source"] = "recent_self_checks" if checks else "fetch_plus_preflight"
        stats["recommended_duration_ms"] = max(1200, min(300000, round(estimate)))
        return stats

    def _record_self_check_timing(self, duration_ms: int) -> None:
        if 0 < duration_ms <= 360000:
            with self._lock:
                samples = (self._self_check_durations_ms + [duration_ms])[-5:]
                self._self_check_durations_ms = samples
            self._save_timings(self._self_check_timings_path, samples)

    def _fetch_jobs_timing_stats(self) -> dict[str, Any]:
        with self._lock:
            samples = list(getattr(self, "_fetch_jobs_durations_ms", []) or [])
        return self._compute_fetch_jobs_timing_stats(samples)

    def _record_fetch_jobs_timing(self, duration_ms: int, *, ok: bool) -> dict[str, Any]:
        with self._lock:
            samples = list(getattr(self, "_fetch_jobs_durations_ms", []) or [])
            if ok and duration_ms > 0:
                samples.append(min(240000, int(duration_ms)))
                samples = samples[-_MAX_BOSS_JOBS_FETCH_TIMING_SAMPLES:]
                self._fetch_jobs_durations_ms = samples
                to_save = list(samples)
            else:
                to_save = None
        if to_save is not None:
            self._save_timings(self._fetch_jobs_timings_path, to_save)
        return self._compute_fetch_jobs_timing_stats(samples)

    def _resolve_boss_window_rect(self, window_hint: Any = None) -> dict[str, Any] | None:
        win = window_hint
        if win is None:
            win = getattr(self.boss, "bound_window", None)
        if win is None:
            return None
        if isinstance(win, dict):
            hwnd = win.get("hwnd")
            rect = win.get("rect")
            if isinstance(rect, (list, tuple)) and len(rect) == 4:
                left, top, right, bottom = (int(v) for v in rect)
                x, y = left, top
                w, h = max(0, right - left), max(0, bottom - top)
            else:
                x = int(win.get("x") or win.get("left") or 0)
                y = int(win.get("y") or win.get("top") or 0)
                w = int(win.get("width") or 0)
                h = int(win.get("height") or 0)
                rect = [x, y, x + w, y + h]
            if w <= 0 and h <= 0 and not hwnd:
                return None
            return {
                "hwnd": int(hwnd) if isinstance(hwnd, int) else None,
                "x": x,
                "y": y,
                "width": w,
                "height": h,
                "rect": [int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])],
            }
        hwnd_attr = getattr(win, "hwnd", None)
        x = int(getattr(win, "left", getattr(win, "x", 0)) or 0)
        y = int(getattr(win, "top", getattr(win, "y", 0)) or 0)
        w = int(getattr(win, "width", 0) or 0)
        h = int(getattr(win, "height", 0) or 0)
        if w <= 0 and h <= 0 and not hwnd_attr:
            return None
        return {
            "hwnd": int(hwnd_attr) if isinstance(hwnd_attr, int) else None,
            "x": x,
            "y": y,
            "width": w,
            "height": h,
            "rect": [x, y, x + w, y + h],
        }

    def _overlay_progress(self, source: str, label: str, *, fraction: float = 0.0,
                          remaining_ms: int | None = None) -> None:
        # Jobs are one check. Subdivide it into preparation, read, verification and save.
        if source == "self_check":
            with self._lock:
                if not self._check_overlay_active:
                    return
                items = self._self_check_state.get("items") or []
                passed = sum(item.get("status") == "passed" for item in items)
                # Keep the checklist literal, but weight the overlay by time. Reading
                # and verifying jobs usually takes longer than all earlier checks.
                if items and items[-1].get("id") == "boss_published_jobs":
                    if getattr(self, "_check_expects_history", False) and (
                        label in {"准备读取", "读取岗位", "核对岗位", "重新读取", "同步岗位"}
                        or label.startswith("重试")
                    ):
                        fraction *= 0.6
                        if remaining_ms is not None:
                            remaining_ms += 12000
                    share = self._check_preflight_share
                    before_jobs = max(1, len(items) - 1)
                    fraction = (share * passed / before_jobs if passed < before_jobs
                                else share + (1.0 - share) * fraction)
                else:
                    fraction = (passed + fraction) / max(1, len(items))
        event = {"phase": "progress", "source": source, "active": True,
                 "stage_label": label, "progress": min(0.99, fraction)}
        if remaining_ms is not None:
            event["remaining_ms"] = remaining_ms
        self.emit_event("event.boss_jobs_fetch_state", event)

    def _rpc_boss_fetch_published_jobs(self, params: dict[str, Any]) -> dict[str, Any]:
        if self.has_active_loop():
            return {**self._boss_ui_hosting_busy(), "jobs": [], "total_count": 0}
        allow_nav = bool(params.get("allow_navigation", True))
        include_closed = bool(params.get("include_closed", False))
        fetch_date = platform_mod._china_today_iso()
        trigger_source = str(params.get("_trigger_source") or "manual")
        overlay_owned_by_caller = bool(params.get("_overlay_owned_by_caller", False))
        boss_window_start = self._resolve_boss_window_rect(params.get("_boss_window_hint"))
        baseline_before = self._fetch_jobs_timing_stats()
        t_fetch = time.monotonic()
        if not overlay_owned_by_caller:
            self.emit_event(
                "event.boss_jobs_fetch_state",
                {
                    "phase": "started",
                    "active": True,
                    "source": trigger_source,
                    "step_id": "boss_published_jobs",
                    "boss_window": boss_window_start,
                    "timing_baseline": baseline_before,
                },
            )
        estimate = baseline_before["recommended_duration_ms"]
        snapshot_seen = False

        def on_snapshot(valid: bool, elapsed_ms: int) -> None:
            nonlocal snapshot_seen
            snapshot_seen |= valid
            # An independent confirmation usually takes another read plus the settle delay.
            # Blend observed speed with history. Incomplete reads still need two good reads.
            remaining = (estimate // 2 + elapsed_ms) // 2 + 600 if baseline_before["sample_count"] else elapsed_ms + 600
            self._overlay_progress(trigger_source, "核对岗位" if valid else "重新读取",
                                   fraction=0.5 if snapshot_seen else 0.08,
                                   remaining_ms=max(1200, remaining * (1 if valid else 2)))

        def on_retry(n: int) -> None:
            self.log("warn", "boss_electron", f"岗位读取超时，重试 {n}/3")
            self._overlay_progress(trigger_source, f"重试 {n}/3", fraction=0.5 if snapshot_seen else 0.08,
                                   remaining_ms=estimate // 2 if snapshot_seen else estimate)

        self._overlay_progress(trigger_source, "准备读取",
                               remaining_ms=estimate if baseline_before["sample_count"] else 15000)
        result: dict[str, Any] = {
            "ok": False,
            "code": "fetch_failed",
            "jobs": [],
            "total_count": 0,
        }
        try:
            fetch_fn = getattr(self.boss, "fetch_published_jobs", None)
            if callable(fetch_fn):
                with self._boss_ui_lock:
                    if self.has_active_loop():
                        result = {**self._boss_ui_hosting_busy(), "jobs": [], "total_count": 0}
                        return result
                    # Self-check is commonly launched immediately after the desktop connects,
                    # while BOSS is still dismissing its startup selector/transition layer.  Give
                    # the Chromium UI a short settle window so selector items cannot be read as
                    # Job Management cards.  Manual fetches already happen after this settle.
                    if trigger_source == "self_check":
                        time.sleep(0.6)
                    person = self.platform_client.operation_person_stamp()
                    before_fetch = self._daily_check_key() if allow_nav and not include_closed else None
                    from job_paging import fetch_with_retries, isolated_fetch
                    use_worker = self._use_job_worker and getattr(fetch_fn, "__func__", None) is BossElectronAdapter.fetch_published_jobs
                    attempt = 0

                    def fetch_once():
                        nonlocal attempt
                        attempt += 1
                        prefix = f"{trigger_source} attempt={attempt}/4"
                        started = time.monotonic()
                        self.log("info", "boss_jobs", f"{prefix} begin worker={use_worker} limit_s=60")
                        options = dict(allow_navigation=allow_nav, include_closed=include_closed)
                        if attempt == 4 and allow_nav and not include_closed and (
                            getattr(fetch_fn, "__func__", None) is BossElectronAdapter.fetch_published_jobs
                        ):
                            options.update(visual_fallback=True)
                            self.log("info", "boss_jobs", f"{prefix} visual_ocr")
                            self._overlay_progress(trigger_source, "重试 3/3 · 视觉 OCR 读取岗位", fraction=0.5)
                        if not use_worker:
                            return fetch_fn(**options)
                        try:
                            return isolated_fetch(**options, on_trace=lambda line: self.log(
                                "info", "boss_jobs", f"{prefix} {line}"))
                        except (TimeoutError, subprocess.TimeoutExpired):
                            self.log("warn", "boss_jobs", f"{prefix} worker_timeout elapsed_ms={int((time.monotonic()-started)*1000)}")
                            raise

                    self._overlay_progress(trigger_source, "读取岗位", fraction=0.08)
                    result = fetch_with_retries(
                        fetch_once,
                        confirm=True,
                        on_retry=on_retry,
                        on_snapshot=on_snapshot,
                    )
            else:
                result = {
                    "ok": True,
                    "code": "ok",
                    "message": "当前模拟适配器未提供已发布岗位列表",
                    "action_hint": "",
                    "source": "mock",
                    "account_label": "当前BOSS账号",
                    "jobs": [],
                    "total_count": 0,
                    "active_count": 0,
                    "closed_count": 0,
                    "fetched_at": time.strftime("%H:%M:%S"),
                }
            if result.get("ok"):
                self._overlay_progress(trigger_source, "同步岗位", fraction=0.9,
                                       remaining_ms=max(1200, min(5000, estimate // 10)))
            if isinstance(result.get("jobs"), list):
                raw_jobs = list(result.get("jobs") or [])
                unique_jobs = merge_boss_published_jobs([j for j in raw_jobs if isinstance(j, dict)], [])
                filtered_jobs = [
                    j for j in unique_jobs
                    if not is_closed_job_title(
                        str(j.get("raw_title") or j.get("title") or "")
                    )
                    and (str(j.get("status") or "active").strip().lower() == "active")
                    and str(j.get("status_label") or "开放中").strip()
                    not in ("待开放", "已关闭", "已下线", "审核未通过", "审核失败", "审核中", "已暂停")
                ]
                result["jobs"] = unique_jobs if include_closed else filtered_jobs
                result["total_count"] = len(result["jobs"])
                result["active_count"] = len(filtered_jobs)
                result["closed_count"] = max(
                    int(result.get("closed_count") or 0) if not include_closed else 0,
                    len(unique_jobs) - len(filtered_jobs),
                )
                if result.get("ok") and result.get("code") == "ok" and result["jobs"]:
                    result["message"] = f"已拉取 {len(result['jobs'])} 个 BOSS 已发布岗位"
                    if (result.get("paging") or {}).get("method") == "visual_ocr":
                        result["message"] += "（视觉 OCR 已核对）"
                    if (result.get("paging") or {}).get("complete") is False:
                        result["message"] += "（岗位列表可能未读完，请稍后再拉取一次）"
            published_jobs = list(result.get("jobs") or [])
            with self._lock:
                self._published_jobs = published_jobs
                self._published_jobs_meta = {k: v for k, v in result.items() if k != "jobs"}
                self._published_jobs_date = platform_mod._china_today_iso() if result.get("ok") else None
            if (result.get("ok") and not include_closed and result.get("source") != "mock"
                    and (result.get("paging") or {}).get("complete") is not False
                    and (published_jobs or result.get("source") == "job_management")):
                key = self._daily_check_key()
                if (key and key == before_fetch and key[0] == fetch_date and person == self.platform_client.operation_person_stamp()
                        and str(result.get("boss_account_id") or key[2]) == key[2]):
                    fields = ("ok", "code", "source", "account_label", "observed_account_label",
                              "boss_account_id", "jobs", "total_count", "active_count", "fetched_at")
                    self._daily_check_save(key, "jobs", {k: result[k] for k in fields if k in result})
            if result.get("ok") and published_jobs:
                if "job_management" in result.get("sources", []):
                    items = self._open_job_history_items(filtered_jobs)
                    label = self._effective_boss_account_label(str(result.get("observed_account_label") or ""))
                    account = result.get("boss_account_id")
                    for start in range(0, len(items), 100):
                        body = {"boss_account_label": label,
                                "items": items[start:start + 100]}
                        if account:
                            body["boss_account_id"] = account
                        self._save_boss_history("open-jobs", body, person, "")
                batch_res = self._sync_mapped_job_metrics_batch(
                    published_jobs,
                    account_label=self._effective_boss_account_label(str(result.get("account_label") or "")),
                )
                if batch_res is not None:
                    result["mappings_metrics_synced"] = int(batch_res.get("count") or 0)
            duration_ms = max(0, int(round((time.monotonic() - t_fetch) * 1000)))
            result["duration_ms"] = duration_ms
            record_ms = duration_ms if (result.get("source") != "mock" and duration_ms > 0) else 0
            timing_after = self._record_fetch_jobs_timing(record_ms, ok=bool(result.get("ok")))
            result["timing_baseline"] = timing_after
            self.log(
                "info" if result.get("ok") else "warn",
                "boss_electron",
                f"fetch_published_jobs ok={result.get('ok')} count={result.get('total_count', 0)} source={result.get('source', '')} duration_ms={duration_ms} "
                f"code={result.get('code', '')} same_page_confirmed={bool(result.get('management_confirmed'))}",
            )
            if not result.get("ok") and str(result.get("code") or "") not in (
                "boss_not_running",
                "boss_login_required",
                "not_logged_in",
                "tray_hidden",
            ):
                self._safe_auto_report(
                    trigger_stage="boss_fetch_jobs",
                    error_type="boss_ui_error",
                    severity="warning",
                    title=f"BOSS 已发布岗位拉取失败：{result.get('code') or 'unknown'}",
                    message=str(result.get("message") or ""),
                    context_json={"code": result.get("code"), "source": result.get("source")},
                )
            return result
        finally:
            final_duration_ms = max(0, int(round((time.monotonic() - t_fetch) * 1000)))
            boss_window_end = self._resolve_boss_window_rect(params.get("_boss_window_hint")) or boss_window_start
            if not overlay_owned_by_caller:
                self.emit_event(
                    "event.boss_jobs_fetch_state",
                    {
                        "phase": "finished",
                        "active": False,
                        "source": trigger_source,
                        "step_id": "boss_published_jobs",
                        "ok": bool(result.get("ok")),
                        "count": int(result.get("total_count") or 0),
                        "duration_ms": final_duration_ms,
                        "boss_window": boss_window_end,
                        "timing_baseline": self._fetch_jobs_timing_stats(),
                    },
                )

    @staticmethod
    def _open_job_history_items(jobs):
        keys = ("viewed_me_count", "chatted_count", "interested_count")
        title_counts = {}
        for job in jobs:
            title = job.get("title")
            title_counts[title] = title_counts.get(title, 0) + 1
        items = []
        for job in jobs:
            title = job.get("title")
            job_id = job.get("boss_job_id")
            if (not title or job.get("source") != "job_management"
                    or (not job_id and title_counts[title] != 1)
                    or not job.get("metrics_complete")
                    or not all(type(job.get(key)) is int and 0 <= job[key] <= 2147483647 for key in keys)):
                continue
            item = {"boss_job_title": title, "company_name": job.get("company") or "",
                    "city": job.get("city") or "", "salary": job.get("salary") or "", "status": "open",
                    **{key: job[key] for key in keys}}
            if job_id:
                item["boss_job_id"] = job_id
            items.append(item)
        return items

    def _rpc_display_install_virtual_display(self, params: dict[str, Any]) -> dict[str, Any]:
        """Install the Parsec VDD driver without activating a virtual monitor."""
        if self._vdd_installer_fn is not None:
            install_res = dict(self._vdd_installer_fn())
        else:
            import virtual_display as vdd_mod
            try:
                install_res = vdd_mod.install_virtual_display_driver()
            except vdd_mod.VirtualDisplayError as exc:
                code = str(exc)
                install_res = {
                    "ok": False,
                    "code": code.split(":", 1)[0],
                    "message": vdd_mod.describe_error(code),
                    "virtual_display_active": False,
                }
            except Exception as exc:
                install_res = {
                    "ok": False,
                    "code": "virtual_display_install_error",
                    "message": f"安装虚拟副屏驱动失败：{exc}",
                    "virtual_display_active": False,
                }

        monitors = list(self.boss.list_display_monitors()) if hasattr(self.boss, "list_display_monitors") else []
        secondary_monitors = [m for m in monitors if not bool(m.get("is_primary"))]
        secondary_ready = bool(install_res.get("ok") and len(monitors) >= 2 and len(secondary_monitors) > 0)
        install_res["monitors"] = monitors
        install_res["monitor_count"] = len(monitors)
        install_res["secondary_display_available"] = len(monitors) >= 2 and len(secondary_monitors) > 0
        install_res["secondary_display_ready"] = secondary_ready
        install_res["secondary_switch_verified"] = secondary_ready
        install_res["window_moved"] = False

        self.log(
            "info" if install_res.get("ok") else "warn",
            "virtual_display",
            f"install_virtual_display ok={install_res.get('ok')} monitors={install_res.get('monitor_count')} ready={secondary_ready}",
        )
        if not install_res.get("ok"):
            self._safe_auto_report(
                trigger_stage="display_switch",
                error_type="display_error",
                severity="warning",
                title=f"虚拟副屏安装或启用失败：{install_res.get('code') or 'install_failed'}",
                message=str(install_res.get("message") or ""),
                context_json={"code": install_res.get("code"), "monitor_count": install_res.get("monitor_count")},
            )
        return install_res

    def _rpc_display_verify_switch(self, params: dict[str, Any]) -> dict[str, Any]:
        settle = float(params.get("settle_seconds", 0.08))
        res = self._run_verify_secondary_switch(settle_seconds=settle)
        self.log(
            "info" if res.get("verified") else "warn",
            "virtual_display",
            f"verify_switch verified={res.get('verified')} code={res.get('code', '')}",
        )
        if not res.get("verified"):
            self._safe_auto_report(
                trigger_stage="display_switch",
                error_type="display_error",
                severity="warning",
                title=f"副屏切换验证失败：{res.get('code') or 'verify_failed'}",
                message=str(res.get("message") or ""),
                context_json={"code": res.get("code"), "monitor_count": res.get("monitor_count")},
            )
        return res

    def _build_self_check_items(self, report: dict[str, Any]) -> list[dict[str, Any]]:
        state_name = str(report.get("state") or "not_running")
        doc_count = int(report.get("document_count") or 0)
        items: list[dict[str, Any]] = [
            {
                "key": "bootstrap_self_check",
                "label": "启动自检程序",
                "status": "pass",
                "detail": "自检程序已就绪",
            },
            {
                "key": "boss_proc",
                "label": "BOSS 客户端状态",
                "status": "pass" if state_name != "not_running" else "fail",
                "detail": (
                    f"BOSS 客户端已启动（{self._boss_state_summary(state_name)}）"
                    if state_name != "not_running"
                    else "未检测到运行中的客户端，请点击「打开boss」"
                ),
                **({"action": "wake_boss"} if state_name == "not_running" else {}),
            },
            {
                "key": "boss_login",
                "label": "BOSS 账号登录状态",
                "status": "pass" if state_name == "workbench_ready" else ("warn" if state_name in ("login_page", "tray_hidden") else "fail"),
                "detail": "BOSS 账号已登录" if state_name == "workbench_ready" else self._boss_state_summary(state_name),
            },
            {
                "key": "uia3",
                "label": "页面内容读取",
                "status": "pass" if doc_count > 0 else "warn",
                "detail": (
                    "页面内容读取正常"
                    if doc_count > 0
                    else "暂未读取到工作台页面（进入推荐或消息页后自动就绪）"
                ),
            },
        ]
        shot = report.get("screenshot_check")
        if isinstance(shot, dict):
            items.append(
                {
                    "key": "screenshot",
                    "label": "简历画面读取",
                    "status": "pass" if shot.get("ok") else "warn",
                    "detail": "简历画面读取正常" if shot.get("ok") else "简历画面读取异常，请确认 BOSS 窗口未被遮挡或最小化",
                }
            )
        active_alert = report.get("active_alert")
        if isinstance(active_alert, dict):
            items.append(
                {
                    "key": "anomaly",
                    "label": "页面状态检查",
                    "status": "fail",
                    "detail": str(active_alert.get("title") or active_alert.get("code") or "存在未解除异常"),
                }
            )
        monitors = report.get("monitors")
        if not isinstance(monitors, list):
            try:
                monitors = list(self.boss.list_display_monitors())
            except Exception:
                monitors = []
        secondary_monitors = [m for m in monitors if not bool(m.get("is_primary"))]
        physical_secondary = self._physical_secondary_monitors(monitors)
        vdd_alignment = report.get("virtual_display_alignment") if isinstance(report.get("virtual_display_alignment"), dict) else {}
        align_status = str(vdd_alignment.get("status") or "")
        display_action = ""
        if len(monitors) >= 2 and secondary_monitors:
            sec = (physical_secondary or secondary_monitors)[0]
            sec_w = int(sec.get("width") or 0)
            sec_h = int(sec.get("height") or 0)
            res_part = f"分辨率 {sec_w}x{sec_h}" if sec_w > 0 and sec_h > 0 else "已就绪"
            display_status = "pass"
            if physical_secondary:
                display_detail = (
                    f"副屏环境正常（{len(monitors)} 块显示器，{res_part}，实体副屏不干涉），可随时切副屏"
                )
            elif align_status in ("virtual_display_aligned", "virtual_display_already_aligned"):
                first_t = (vdd_alignment.get("virtual_targets") or [{}])[0]
                dpi_txt = f" @ {first_t.get('dpi_percent')}%" if first_t.get("dpi_percent") else ""
                aligned_w = int(first_t.get("width") or sec_w)
                aligned_h = int(first_t.get("height") or sec_h)
                aligned_res = f"{aligned_w}x{aligned_h}{dpi_txt}" if aligned_w > 0 and aligned_h > 0 else res_part
                display_detail = (
                    f"副屏环境正常（虚拟副屏已对齐主屏 {aligned_res}），可随时切副屏"
                )
            elif align_status == "virtual_display_align_fallback":
                display_detail = (
                    f"副屏环境正常（虚拟副屏已就绪 {res_part}），可随时切副屏"
                )
            else:
                display_detail = (
                    f"副屏环境正常（{len(monitors)} 块显示器，{res_part}），可随时切副屏"
                )
        elif report.get("vdd_driver_installed"):
            display_status = "pass"
            display_detail = "副屏环境正常，切换副屏时将自动启用虚拟副屏"
        else:
            display_status = "warn"
            display_detail = "虚拟副屏未安装（可选），安装后即可切换至副屏后台运行"
            display_action = "install_virtual_display"
        disp_item: dict[str, Any] = {
            "key": "secondary_display",
            "label": "副屏环境检查",
            "status": display_status,
            "detail": display_detail,
        }
        if display_action:
            disp_item["action"] = display_action
        items.append(disp_item)
        cfg_view = self._format_config_response(
            self.provider.get_settings(),
            platform_client=self.platform_client,
        )
        cloud_ai_ready = self.platform_client.can_use_cloud_ai()
        cloud_rag_ready = self.platform_client.can_use_cloud_rag()
        ai_ok = bool(cfg_view["configured"] or cloud_ai_ready or cloud_rag_ready)
        if cloud_ai_ready and cloud_rag_ready:
            config_detail = "云端服务已就绪"
        elif cloud_ai_ready:
            config_detail = "智能分析服务已就绪"
        elif cloud_rag_ready:
            config_detail = (
                "云端知识库与智能分析已就绪"
                if cfg_view["llm"]["api_key_set"]
                else "云端知识库已就绪（智能分析待开通）"
            )
        elif cfg_view["configured"]:
            config_detail = "本机服务配置已就绪"
        else:
            config_detail = "尚未登录云端账号或完成服务配置，请登录后重试"
        items.append(
            {
                "key": "config",
                "label": "云端服务状态",
                "status": "pass" if ai_ok else "warn",
                "detail": config_detail,
            }
        )
        cloud_meta = report.get("cloud_jobs_meta")
        if isinstance(cloud_meta, dict) and cloud_meta:
            items.append(
                {
                    "key": "cloud_jobs",
                    "label": "同步云端岗位",
                    "status": "pass" if cloud_meta.get("ok", True) else "fail",
                    "detail": str(cloud_meta.get("detail") or "云端岗位检查完成"),
                }
            )
        # BOSS published jobs item (strictly last)
        pub_meta = report.get("published_jobs_meta")
        pub_jobs = report.get("published_jobs")
        if isinstance(pub_meta, dict) and pub_meta:
            pub_count = len(pub_jobs) if isinstance(pub_jobs, list) else int(pub_meta.get("total_count") or 0)
            if pub_meta.get("ok") and pub_count > 0:
                pub_status = "pass"
                pub_detail = f"BOSS 在招岗位已读取（{pub_count} 个）"
                pub_action = ""
            elif state_name != "workbench_ready":
                pub_status = "warn"
                pub_detail = str(pub_meta.get("message") or "BOSS 登录后将自动读取在招岗位")
                pub_action = str(pub_meta.get("action_hint") or "")
            else:
                pub_status = "warn"
                pub_detail = str(pub_meta.get("message") or "暂未读取到在招岗位，请进入「职位管理」后点击重试")
                pub_action = "fetch_published_jobs"
            item_pub: dict[str, Any] = {
                "key": "boss_published_jobs",
                "label": "读取 BOSS 在招岗位",
                "status": pub_status,
                "detail": pub_detail,
            }
            if pub_action:
                item_pub["action"] = pub_action
            items.append(item_pub)
        return items

    def _self_check_hosting_busy(self) -> dict[str, Any]:
        result = self._boss_ui_hosting_busy()
        return {
            **result, "healthy": False, "checked_at": time.strftime("%H:%M:%S"),
            "items": [{"key": result["code"], "label": "环境自检", "status": "warn", "detail": result["message"]}],
        }

    def _cached_open_jobs_list(self) -> list[dict[str, Any]]:
        """Return currently cached open/published BOSS jobs from the latest self-check or job fetch."""
        with self._lock:
            raw_jobs = [dict(j) for j in getattr(self, "_published_jobs", []) if isinstance(j, dict)]
        out: list[dict[str, Any]] = []
        for j in raw_jobs:
            status = str(j.get("status") or "active").strip().lower()
            if status in ("closed", "offline", "inactive"):
                continue
            title = str(j.get("title") or j.get("boss_published_title") or "").strip()
            if not title:
                continue
            boss_job_id = str(j.get("boss_job_id") or "").strip() or None
            key = str(j.get("key") or (f"boss-id:{boss_job_id}" if boss_job_id else f"title:{title}")).strip()
            out.append(
                {
                    **j,
                    "key": key,
                    "boss_job_key": key,
                    "boss_job_id": boss_job_id,
                    "title": title,
                    "boss_published_title": title,
                    "city": str(j.get("city") or ""),
                    "salary": str(j.get("salary") or ""),
                    "status": status or "active",
                    "status_label": str(j.get("status_label") or "开放中"),
                }
            )
        return out

    def _rpc_boss_cached_published_jobs(self, _params: dict[str, Any]) -> dict[str, Any]:
        open_jobs = self._cached_open_jobs_list()
        with self._lock:
            meta = dict(getattr(self, "_published_jobs_meta", {}) or {})
            fetched_date = getattr(self, "_published_jobs_date", None)
        return {
            "ok": True,
            "jobs": open_jobs,
            "cached_open_jobs": open_jobs,
            "total_count": len(open_jobs),
            "fetched_date": fetched_date,
            "account_label": str(meta.get("account_label") or "当前BOSS账号"),
            "meta": meta,
        }

    def _rpc_system_self_check_status(self, _params: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            state = dict(getattr(self, "_self_check_state", {}) or {})
            items = [dict(it) for it in (state.get("items") or []) if isinstance(it, dict)]
        open_jobs = self._cached_open_jobs_list()
        return {
            "ok": state.get("ok"),
            "running": bool(state.get("running", False)),
            "checked_at": str(state.get("checked_at") or ""),
            "active_step_id": state.get("active_step_id"),
            "suggested_step_animation_ms": 500,
            "items": items,
            "cached_open_jobs": open_jobs,
            "published_jobs": open_jobs,
            "boss_window": state.get("boss_window") or self._resolve_boss_window_rect(),
            "boss_jobs_fetch_timing": self._fetch_jobs_timing_stats(),
        }

    def _init_self_check_progress(
        self,
        *,
        include_screenshot: bool,
        fetch_jobs_flag: bool,
        allow_navigation: bool,
        sync_history: bool = True,
    ) -> list[dict[str, Any]]:
        steps: list[dict[str, Any]] = [
            {"id": "bootstrap_self_check", "key": "bootstrap_self_check", "title": "启动自检程序", "label": "启动自检程序", "status": "pending", "detail": "等待检查", "will_navigate": False, "duration_ms": None},
            {"id": "boss_proc", "key": "boss_proc", "title": "BOSS 客户端状态", "label": "BOSS 客户端状态", "status": "pending", "detail": "等待检查", "will_navigate": False, "duration_ms": None},
            {"id": "boss_login", "key": "boss_login", "title": "BOSS 账号登录状态", "label": "BOSS 账号登录状态", "status": "pending", "detail": "等待检查", "will_navigate": False, "duration_ms": None},
            {"id": "uia3", "key": "uia3", "title": "页面内容读取", "label": "页面内容读取", "status": "pending", "detail": "等待检查", "will_navigate": False, "duration_ms": None},
        ]
        if include_screenshot:
            steps.append({"id": "screenshot", "key": "screenshot", "title": "简历画面读取", "label": "简历画面读取", "status": "pending", "detail": "等待检查", "will_navigate": False, "duration_ms": None})
        steps.append({"id": "anomaly", "key": "anomaly", "title": "页面状态检查", "label": "页面状态检查", "status": "pending", "detail": "等待检查", "will_navigate": False, "duration_ms": None})
        steps.append({"id": "secondary_display", "key": "secondary_display", "title": "副屏环境检查", "label": "副屏环境检查", "status": "pending", "detail": "等待检查", "will_navigate": False, "duration_ms": None})
        steps.append({"id": "config", "key": "config", "title": "云端服务状态", "label": "云端服务状态", "status": "pending", "detail": "等待检查", "will_navigate": False, "duration_ms": None})
        steps.append({"id": "cloud_jobs", "key": "cloud_jobs", "title": "同步云端岗位", "label": "同步云端岗位", "status": "pending", "detail": "等待检查", "will_navigate": False, "duration_ms": None})
        if fetch_jobs_flag:
            steps.append({"id": "boss_published_jobs", "key": "boss_published_jobs", "title": "读取 BOSS 在招岗位", "label": "读取 BOSS 在招岗位", "status": "pending", "detail": "等待检查", "will_navigate": bool(allow_navigation), "duration_ms": None})
        if fetch_jobs_flag and sync_history and allow_navigation:
            steps.append({"id": "monthly_data", "key": "monthly_data", "title": "当月数据", "label": "当月数据",
                          "status": "pending", "detail": "等待检查", "will_navigate": True, "duration_ms": None})
        with self._lock:
            self._self_check_state = {
                "running": True,
                "ok": None,
                "checked_at": "",
                "active_step_id": None,
                "items": [dict(s) for s in steps],
                "cached_open_jobs": self._cached_open_jobs_list(),
                "boss_window": self._resolve_boss_window_rect(),
            }
        self.emit_event("event.self_check_progress", self._rpc_system_self_check_status({}))
        return steps

    def _update_self_check_step(
        self,
        step_id: str,
        *,
        status: str,
        detail: str,
        duration_ms: int | None = None,
        running_overall: bool = True,
        overall_ok: bool | None = None,
        boss_window: dict[str, Any] | None = None,
    ) -> None:
        with self._lock:
            state = getattr(self, "_self_check_state", None)
            if not isinstance(state, dict):
                return
            for item in state.get("items") or []:
                if isinstance(item, dict) and item.get("id") == step_id:
                    item["status"] = status
                    item["detail"] = detail
                    if duration_ms is not None:
                        item["duration_ms"] = max(0, int(duration_ms))
                    break
            state["running"] = running_overall
            state["active_step_id"] = step_id if status == "running" else (None if not running_overall else state.get("active_step_id"))
            if boss_window is not None:
                state["boss_window"] = boss_window
            if overall_ok is not None:
                state["ok"] = overall_ok
            if not running_overall:
                state["checked_at"] = time.strftime("%H:%M:%S")
            state["cached_open_jobs"] = self._cached_open_jobs_list()
        self.emit_event("event.self_check_progress", self._rpc_system_self_check_status({}))
        if status == "running" and self._check_overlay_active:
            self._overlay_progress("self_check", {
                "boss_login": "检查登录", "uia3": "读取页面", "screenshot": "读取简历",
                "anomaly": "检查页面", "secondary_display": "检查副屏", "config": "检查服务",
                "cloud_jobs": "同步云端", "boss_published_jobs": "读取岗位",
            }.get(step_id, "检查客户端"))

    def _can_restart_for_rendering(self):
        return (self._smart_background_enabled() and len(self._desktop_connections) == 1
                and not self._exit_cleaned_up and not self._presence_stop.is_set()
                and not self._terminating.is_set() and not self._active_run_id
                and not self._reply_only_hosting_active and not self.has_active_loop()
                and not self.auto_reply_controller.is_standalone_active_or_stopping()
                and not self.followup_controller.is_running()
                and not self._has_blocking_anomaly_for_schedule())

    def _startup_render_check(self):
        import boss_startup
        self._render_startup_pending = False
        if not self._smart_background_enabled():
            return False
        def inform(detail):
            self._update_self_check_step("boss_proc", status="running", detail=detail)
        def relaunch(path):
            return self.emit_event("event.boss_render_relaunch", {"path": str(path)})
        self._render_restarting.set()
        try:
            with self._boss_ui_lock:
                if not self._can_restart_for_rendering():
                    return False
                def allowed():
                    return (self._can_restart_for_rendering() and
                            not self.anomaly_monitor.inspect_once(preflight=True).anomaly_detected)
                inform("正在检查 BOSS 后台渲染参数…")
                result = boss_startup.ensure_rendering(self.boss, allowed, inform, self._presence_stop, relaunch)
                self._render_startup_status = result
                self.log("info", "self_check", f"render_launch={result}")
                if result == "launched":
                    inform("正在等待 BOSS 重新启动并核验后台渲染…")
                    return True
        except Exception as exc:
            self._render_startup_status = "unknown"
            self.log("warn", "self_check", f"render_probe={type(exc).__name__}")
        finally:
            if self._render_startup_status != "launched":
                self._render_restarting.clear()
        return False

    def _wait_startup_workbench(self) -> bool:
        """Wait for the business page, not just Electron's outer shell. Never hold UIA while sleeping."""
        start = time.monotonic()
        deadline = start + 60.0
        previous = None
        notified = set()
        last_detail = ""
        woke = False
        seen_process = False
        while time.monotonic() < deadline and not self._presence_stop.is_set():
            if self.has_active_loop():
                return False
            try:
                with self._boss_ui_lock:
                    info = self.boss.detect_state(ax_timeout_s=0.45)
                    if (info.get("state") == "tray_hidden" and not woke
                            and info.get("window_unavailable_reason") == "hidden"
                            and time.monotonic() - start >= 2):
                        woke = True
                        self.boss.wake_from_tray(timeout_s=5.0)
            except Exception:
                # The login HWND may vanish during enumeration.
                info = {}
            state = info.get("state")
            window = info.get("window") or {}
            if state and state != "not_running":
                seen_process = True
            if state == "not_running" and not seen_process and time.monotonic() - start >= 4:
                return False
            key = (window.get("pid"), window.get("hwnd"))
            layers = info.get("document_layers") or {}
            module = info.get("active_module") or "unknown"
            visible = any(not doc.get("is_offscreen") for doc in info.get("documents") or [])
            frames = [layers.get("layer1_client_host"), layers.get("layer2_recommend_frame"),
                      *(layers.get("other_frames") or [])]
            content = any(frame and not frame.get("is_offscreen") for frame in frames)
            if getattr(self, "_render_startup_pending", False) and (
                    (state == "workbench_ready" and all(key) and visible and content)
                    or (state == "tray_hidden" and info.get("window_unavailable_reason") == "minimized")):
                if self._startup_render_check():
                    previous = None
                    start = time.monotonic()
                    deadline = start + 60
                    last_detail = ""
                    woke = False
                    self._presence_stop.wait(.3)
                    continue
            if (state == "workbench_ready" and all(key) and not window.get("is_iconic")
                    and visible and content):
                if getattr(self, "_render_startup_status", "") == "launched":
                    import boss_startup
                    self._render_startup_status = "unverified"
                    with self._boss_ui_lock, contextlib.suppress(Exception):
                        if boss_startup._inspect(self.boss)[0] == "ready":
                            self._render_startup_status = "restarted"
                    self.log("info", "self_check", f"render_verify={self._render_startup_status}")
                    self._render_restarting.clear()
                if key not in notified:
                    self.emit_event("event.boss_workbench_ready", {"pid": key[0], "hwnd": key[1]})
                    notified.add(key)
                # Require the same window and bounds after Electron/Win32 finish resizing.
                current = (key, window.get("rect"), module)
                if previous == current:
                    return True
                previous = current
                detail = "正在等待 BOSS 工作台画面稳定…"
            else:
                previous = None
                detail = "等待 BOSS 登录，登录后将自动继续…" if state == "login_page" else "正在等待 BOSS 工作台加载…"
            if detail != last_detail:
                self._update_self_check_step("boss_proc", status="running", detail=detail)
                last_detail = detail
            self._presence_stop.wait(min(1.0 if previous else 0.5, max(0, deadline - time.monotonic())))
        return False

    def _rpc_system_self_check(self, params: dict[str, Any]) -> dict[str, Any]:
        if self.has_active_loop():
            return self._self_check_hosting_busy()
        include_screenshot = bool(params.get("include_screenshot", True))
        fetch_jobs_flag = bool(params.get("fetch_jobs", True))
        allow_nav = bool(params.get("allow_job_navigation", True))
        sync_perf_flag = bool(params.get("sync_performance", True))
        if "check_updates" in params:
            should_check_updates = bool(params["check_updates"])
        elif self._custom_updater_injected:
            should_check_updates = True
        elif "unittest" in sys.modules or os.environ.get("BOSS_HOSTING_SKIP_NETWORK_UPDATE_CHECK") == "1":
            should_check_updates = False
        else:
            should_check_updates = True

        startup = bool(params.get("startup"))
        check_baseline = self._self_check_timing_stats()
        jobs_baseline = self._fetch_jobs_timing_stats()
        preflight_share = (
            min(0.44, max(0.22, 1 - jobs_baseline["recommended_duration_ms"] /
                           max(1, check_baseline["recommended_duration_ms"])))
            if jobs_baseline["sample_count"] else 0.32
        )
        with self._lock:
            if self._self_check_in_progress:
                raise RuntimeError("自检正在进行中，请等待本次检查完成")
            self._self_check_in_progress += 1
            self._check_preflight_share = preflight_share
            self._check_expects_history = sync_perf_flag and allow_nav
        overlay_started = False
        self_check_boss_window: dict[str, Any] | None = None
        self_check_ok = False
        t_sc_total = time.monotonic()
        try:
            self._init_self_check_progress(
                include_screenshot=include_screenshot,
                fetch_jobs_flag=fetch_jobs_flag,
                allow_navigation=allow_nav,
                sync_history=sync_perf_flag,
            )
            self_check_boss_window = self._resolve_boss_window_rect(None)
            self._update_self_check_step(
                "bootstrap_self_check",
                status="running",
                detail="正在启动自检程序...",
                boss_window=self_check_boss_window,
            )
            self._update_self_check_step(
                "bootstrap_self_check",
                status="passed",
                detail="托管内核已连接，JSON-RPC 2.0 握手成功",
                duration_ms=0,
                boss_window=self_check_boss_window,
            )
            self._update_self_check_step(
                "boss_proc",
                status="running",
                detail="正在检测 BOSS 客户端状态...",
                boss_window=self_check_boss_window,
            )
            # Keep the QR/login surface clear. The overlay clock excludes time spent signing in.
            try:
                ready = not startup or self._wait_startup_workbench()
            finally:
                if startup:
                    self._render_startup_pending = False
                    self._render_restarting.clear()
            if self.has_active_loop():
                return self._self_check_hosting_busy()
            t_sc_total = time.monotonic()
            t0 = t_sc_total
            if ready:
                self_check_boss_window = self._resolve_boss_window_rect(None)
                self.emit_event(
                    "event.boss_jobs_fetch_state",
                    {
                        "phase": "started",
                        "active": True,
                        "source": "self_check",
                        "step_id": "boss_proc",
                        "boss_window": self_check_boss_window,
                        "timing_baseline": check_baseline,
                    },
                )
                overlay_started = True
                self._check_overlay_active = True
                self._overlay_progress("self_check", "检查客户端")
            with self._boss_ui_lock:
                if self.has_active_loop():
                    return self._self_check_hosting_busy()
                report = dict(self.boss.self_check(include_screenshot=include_screenshot))
                # Only a manual check should restore a window the user minimized.
                if not startup and str(report.get("state") or "") == "tray_hidden":
                    with contextlib.suppress(Exception):
                        self.boss.wake_from_tray(timeout_s=5.0)
                        report = dict(self.boss.self_check(include_screenshot=include_screenshot))
                dt_base_ms = int((time.monotonic() - t0) * 1000)
                boss_win_rect = self._resolve_boss_window_rect(report.get("window"))
                if overlay_started and boss_win_rect is not None:
                    self_check_boss_window = boss_win_rect
                    self.emit_event(
                        "event.boss_jobs_fetch_state",
                        {
                            "phase": "update_target",
                            "active": True,
                            "preserve_progress": True,
                            "source": "self_check",
                            "step_id": "boss_proc",
                            "boss_window": boss_win_rect,
                            "timing_baseline": check_baseline,
                        },
                    )
                state_name_now = str(report.get("state") or "not_running")
                doc_count_now = int(report.get("document_count") or 0)
                window_pid = (report.get("window") or {}).get("pid")
                process_detail = "已检测到 BOSS Electron 客户端进程"
                if isinstance(window_pid, int) and window_pid > 0:
                    process_detail = f"已识别 Electron 主窗口，进程 PID {window_pid}"
                if startup and self._render_startup_status:
                    render = self._render_startup_status
                    if render in ("ready", "restarted"):
                        process_detail += " · " + ("已重启并启用后台渲染" if render == "restarted" else "后台渲染参数已就绪")
                    elif render != "absent":
                        process_detail += " · 未确认后台渲染，请保持 BOSS 可见或退出后从托管平台打开"
                self._update_self_check_step(
                    "boss_proc",
                    status="passed" if state_name_now != "not_running" else "failed",
                    detail=(
                        process_detail
                        if state_name_now != "not_running"
                        else "未检测到运行中的客户端，请点击「打开boss」"
                    ),
                    duration_ms=dt_base_ms,
                    boss_window=boss_win_rect,
                )
                self._update_self_check_step("boss_login", status="running", detail="正在检查 BOSS 账号登录状态...", boss_window=boss_win_rect)
                self._update_self_check_step(
                    "boss_login",
                    status="passed" if state_name_now == "workbench_ready" else "failed",
                    detail="BOSS 账号已登录" if state_name_now == "workbench_ready" else self._boss_state_summary(state_name_now),
                    duration_ms=dt_base_ms,
                    boss_window=boss_win_rect,
                )
                self._update_self_check_step("uia3", status="running", detail="正在检查页面内容读取...", boss_window=boss_win_rect)
                self._update_self_check_step(
                    "uia3",
                    status="passed" if doc_count_now > 0 else "failed",
                    detail=f"UIA3 已解析 {doc_count_now} 个工作台文档节点" if doc_count_now > 0 else "UIA3 未读到文档节点，请等待工作台加载后重试。",
                    duration_ms=dt_base_ms,
                    boss_window=boss_win_rect,
                )
                if include_screenshot:
                    self._update_self_check_step("screenshot", status="running", detail="正在检查简历画面读取...", boss_window=boss_win_rect)
                    shot_now = report.get("screenshot_check") or {}
                    capture = "PrintWindow" if str(shot_now.get("backend") or "").startswith("PrintWindow") else "窗口截图"
                    frame_detail = f"{capture} 已捕获有效帧"
                    width, height = shot_now.get("width"), shot_now.get("height")
                    if all(isinstance(n, int) and n > 0 for n in (width, height)):
                        frame_detail += f"，{width} × {height}"
                    self._update_self_check_step(
                        "screenshot",
                        status="passed" if shot_now.get("ok") else "failed",
                        detail=frame_detail if shot_now.get("ok") else "窗口截图未通过有效帧校验，请恢复 BOSS 窗口后重试。",
                        duration_ms=dt_base_ms,
                        boss_window=boss_win_rect,
                    )
                t_anom = time.monotonic()
                self._update_self_check_step("anomaly", status="running", detail="正在检查页面状态与安全验证...", boss_window=boss_win_rect)
                anomaly_check = self.anomaly_monitor.clear_if_resolved(
                    run_id=self._active_run_id,
                    check_screenshot=False,
                )
            active_alert = anomaly_check.get("active_alert")
            self._update_self_check_step(
                "anomaly",
                status="failed" if active_alert is not None else "passed",
                detail=(
                    str(active_alert.get("title") or active_alert.get("code") or "存在未解除异常")
                    if isinstance(active_alert, dict)
                    else "页面状态正常"
                ),
                duration_ms=int((time.monotonic() - t_anom) * 1000),
                boss_window=boss_win_rect,
            )
            if active_alert is not None:
                report["blocking_issues"] = list(report.get("blocking_issues") or [])
                code_tag = f"anomaly_active:{active_alert['code']}"
                if code_tag not in report["blocking_issues"]:
                    report["blocking_issues"].append(code_tag)
                report["healthy"] = False
            report["active_alert"] = active_alert

            # 1) Monitor topology & virtual display readiness check ONLY (never auto-moves BOSS to secondary)
            t_disp = time.monotonic()
            self._update_self_check_step("secondary_display", status="running", detail="正在检查副屏环境...", boss_window=boss_win_rect)
            monitors = report.get("monitors")
            if not isinstance(monitors, list):
                try:
                    monitors = list(self.boss.list_display_monitors())
                except Exception:
                    monitors = []
                report["monitors"] = monitors
            secondary_monitors = [m for m in monitors if not bool(m.get("is_primary"))]
            secondary_available = len(monitors) >= 2 and len(secondary_monitors) > 0
            vdd_alignment: dict[str, Any] = {}
            if secondary_available and os.name == "nt":
                try:
                    import virtual_display as vdd_mod
                    vdd_alignment = dict(
                        vdd_mod.sync_virtual_display_to_primary(
                            monitors=monitors,
                            logger=self.log,
                        )
                    )
                    if vdd_alignment.get("changed"):
                        try:
                            monitors = list(self.boss.list_display_monitors())
                            report["monitors"] = monitors
                            secondary_monitors = [m for m in monitors if not bool(m.get("is_primary"))]
                            secondary_available = len(monitors) >= 2 and len(secondary_monitors) > 0
                        except Exception:
                            pass
                except Exception as exc:
                    vdd_alignment = {
                        "ok": False,
                        "status": "virtual_display_align_fallback",
                        "changed": False,
                        "physical_monitors_untouched": True,
                        "message": f"虚拟副屏对齐异常已安全降级：{exc}",
                    }
                    self.log("warn", "virtual_display", f"virtual_display_align_fallback error={exc}")
            mon_sig = self._monitors_signature(monitors)
            vdd_status = self._vdd_driver_status_safe()

            if secondary_available:
                with self._lock:
                    self._secondary_switch_verified = True
                    self._secondary_switch_verified_sig = mon_sig
                    self._secondary_switch_verified_at = time.time()
                    self._secondary_switch_last_error = ""
                switch_error = ""
            else:
                with self._lock:
                    self._secondary_switch_verified = False
                    self._secondary_switch_verified_sig = ""
                switch_error = "未检测到副屏"

            report["monitor_count"] = len(monitors)
            report["secondary_display_available"] = secondary_available
            report["secondary_switch_verified"] = secondary_available
            report["secondary_display_ready"] = secondary_available
            report["secondary_switch_error"] = switch_error
            report["vdd_driver_installed"] = bool(vdd_status.get("installed"))
            report["virtual_display_active"] = bool(vdd_status.get("virtual_active"))
            report["virtual_display_alignment"] = vdd_alignment
            report["display_target"] = self._display_side
            report["on_secondary_display"] = self._display_side == "secondary"
            phys_sec_now = self._physical_secondary_monitors(monitors)
            align_st = str(vdd_alignment.get("status") or "")
            if secondary_available:
                if phys_sec_now:
                    sec_step_detail = f"副屏环境正常（已检测到 {len(monitors)} 块屏幕，实体副屏不干涉）"
                elif align_st in ("virtual_display_aligned", "virtual_display_already_aligned"):
                    sec_step_detail = f"副屏环境正常（{vdd_alignment.get('message') or '虚拟副屏已对齐主屏'}）"
                elif align_st == "virtual_display_align_fallback":
                    sec_step_detail = f"副屏环境正常（虚拟副屏已就绪）"
                else:
                    sec_step_detail = f"副屏环境正常（已检测到 {len(monitors)} 块屏幕）"
            elif report["vdd_driver_installed"]:
                sec_step_detail = "副屏环境正常，切换副屏时将自动启用虚拟副屏"
            else:
                sec_step_detail = "暂未安装虚拟副屏（可选，不影响主屏托管）"
            self._update_self_check_step(
                "secondary_display",
                status="passed",
                detail=sec_step_detail,
                duration_ms=int((time.monotonic() - t_disp) * 1000),
                boss_window=boss_win_rect,
            )

            # 2) AI & cloud knowledge base credentials check
            t_cfg = time.monotonic()
            self._update_self_check_step("config", status="running", detail="正在检查云端服务状态...", boss_window=boss_win_rect)
            cfg_view_now = self._format_config_response(self.provider.get_settings(), platform_client=self.platform_client)
            services = []
            if self.platform_client.can_use_cloud_ai():
                profile = getattr(self.platform_client, "ai_profile", None)
                deepseek = isinstance(profile, dict) and str(profile.get("provider")).lower() == "deepseek"
                services.append("DeepSeek 配置" if deepseek else "云端 AI 配置")
            elif cfg_view_now["configured"]:
                services.append("AI 配置")
            if self.platform_client.can_use_cloud_rag():
                services.append("云端知识库授权")
            ai_ok_now = bool(services)
            self._update_self_check_step(
                "config",
                status="passed" if ai_ok_now else "failed",
                detail=("已挂载 Ds API 以及云端 RAG 授权" if services == ["DeepSeek 配置", "云端知识库授权"]
                        else "已加载" + "与".join(services) if ai_ok_now
                        else "未获取到 AI 服务或知识库授权，请检查账号配置。"),
                duration_ms=int((time.monotonic() - t_cfg) * 1000),
                boss_window=boss_win_rect,
            )

            # 3) Second-to-last fixed step: cloud_jobs (同步云端岗位)
            t_cloud = time.monotonic()
            self._update_self_check_step("cloud_jobs", status="running", detail="正在同步云端岗位...", boss_window=boss_win_rect)
            cloud_ok = True
            cloud_company_count = 0
            cloud_job_count = 0
            cloud_detail = ""
            if self.platform_client.offline_mode:
                cloud_detail = "本机离线模式，跳过云端岗位同步"
            elif not self.platform_client.is_authenticated:
                cloud_detail = "未登录云端平台，登录后自动同步云端岗位"
            else:
                try:
                    cat = self.platform_client.get_selector_catalog(active_only=True)
                    cloud_company_count = int(cat.get("company_count") or len(cat.get("items") or []))
                    cloud_job_count = int(cat.get("job_count") or 0)
                    cloud_detail = f"GET /selector/catalog 返回 {cloud_job_count} 个有效岗位"
                except Exception as exc:
                    cloud_ok = False
                    cloud_detail = "云端岗位同步暂未成功，请稍后重试"
            dt_cloud_ms = int((time.monotonic() - t_cloud) * 1000)
            report["cloud_jobs_count"] = cloud_job_count
            report["cloud_jobs_meta"] = {
                "ok": cloud_ok,
                "company_count": cloud_company_count,
                "job_count": cloud_job_count,
                "duration_ms": dt_cloud_ms,
                "detail": cloud_detail,
            }
            self._update_self_check_step(
                "cloud_jobs",
                status="passed" if cloud_ok else "failed",
                detail=cloud_detail,
                duration_ms=dt_cloud_ms,
                boss_window=boss_win_rect,
            )

            # Job discovery and monthly data have separate clocks and success markers.
            if fetch_jobs_flag:
                t_jobs = time.monotonic()
                live_ready = (ready and state_name_now == "workbench_ready" and doc_count_now
                              and not active_alert and not report.get("blocking_issues"))
                daily_key = self._daily_check_key() if live_ready and allow_nav else None
                cached = self._daily_check_read(daily_key)
                if daily_key:
                    scope = "workbench" if daily_key[2].startswith("workbench:") else "account"
                    self.log("info", "self_check", f"daily_cache_scope={scope} jobs={bool(cached.get('jobs'))} "
                             f"monthly={bool(cached.get('monthly'))}")
                self._update_self_check_step(
                    "boss_published_jobs",
                    status="running",
                    detail="正在读取 BOSS 已上架在招岗位...",
                    boss_window=boss_win_rect,
                )
                if startup and (not ready or state_name_now != "workbench_ready" or not doc_count_now or active_alert):
                    report["published_jobs"] = []
                    report["published_jobs_meta"] = {
                        "ok": False, "message": "工作台尚未就绪，请完成 BOSS 登录后点击「一键自检」",
                    }
                elif hasattr(self.boss, "fetch_published_jobs"):
                    fetch_params = {
                        "allow_navigation": allow_nav,
                        "include_closed": False,
                        "_trigger_source": "self_check",
                        "_overlay_owned_by_caller": overlay_started,
                        "_boss_window_hint": report.get("window"),
                    }
                    jobs_res = self._restore_daily_jobs(cached) or self._rpc_boss_fetch_published_jobs(fetch_params)
                    if jobs_res.get("code") == "hosting_run_active":
                        return self._self_check_hosting_busy()
                    report["published_jobs"] = list(jobs_res.get("jobs") or [])
                    report["published_jobs_meta"] = {k: v for k, v in jobs_res.items() if k != "jobs"}
                else:
                    report["published_jobs"] = list(self._published_jobs)
                    report["published_jobs_meta"] = dict(self._published_jobs_meta)
                pub_cnt = len(report.get("published_jobs") or [])
                job_source = (report.get("published_jobs_meta") or {}).get("source")
                pub_detail = (f"职位管理页已读取 {pub_cnt} 个开放岗位" if job_source == "job_management"
                              else f"当前账号已读取 {pub_cnt} 个在招岗位")
                pub_ok = bool((report.get("published_jobs_meta") or {}).get("ok", True)) and (
                    pub_cnt > 0 or str(report.get("state") or "") == "workbench_ready"
                )
                if (report.get("published_jobs_meta") or {}).get("daily_cached"):
                    pub_detail = f"今日已读取 {pub_cnt} 个开放岗位，使用本机缓存"
                self._update_self_check_step(
                    "boss_published_jobs",
                    status="passed" if pub_ok or not hasattr(self.boss, "fetch_published_jobs") else "failed",
                    detail=(
                        pub_detail
                        if pub_ok and (pub_cnt > 0 or job_source == "job_management")
                        else str((report.get("published_jobs_meta") or {}).get("message") or "当前暂未读取到在招岗位")
                    ),
                    duration_ms=int((time.monotonic() - t_jobs) * 1000),
                    boss_window=boss_win_rect,
                )

                if sync_perf_flag and allow_nav:
                    started = time.monotonic()
                    detail = "本次未同步，需登录平台且工作台就绪"
                    if (pub_ok and report.get("state") == "workbench_ready"
                            and not report.get("blocking_issues") and not active_alert
                            and self.platform_client.is_authenticated and not self.platform_client.offline_mode
                            and not self.platform_client.is_guest):
                        self._update_self_check_step("monthly_data", status="running",
                                                     detail="正在同步当月数据…", boss_window=boss_win_rect)
                        if cached.get("monthly") and (
                                report["published_jobs_meta"].get("daily_cached") or self._daily_check_key() == daily_key):
                            perf = {**cached["monthly"], "daily_cached": True}
                            detail = "今日已完成同步，无需重复读取"
                        else:
                            try:
                                self._overlay_progress("self_check", "读取月报", fraction=0.56, remaining_ms=12000)
                                perf = self._sync_self_check_history()
                            except Exception as exc:
                                perf = {"ok": False, "code": type(exc).__name__}
                            first = platform_mod._china_today_iso().endswith("-01")
                            complete = bool(perf.get("uploaded") and (first or perf.get("history_complete")))
                            detail = (("昨日数据已同步" if first else f"月报已同步 {perf.get('history_days', 0)} 天")
                                      if complete else "月报同步未完成，下次自检重试")
                            if complete and daily_key and self._daily_check_key() == daily_key:
                                self._daily_check_save(daily_key, "monthly", {
                                    k: perf[k] for k in ("ok", "uploaded", "history_complete", "history_days") if k in perf
                                })
                        report["performance_sync"] = perf
                    # Optional history never blocks an otherwise healthy workbench.
                    self._update_self_check_step("monthly_data", status="passed", detail=detail,
                                                 duration_ms=int((time.monotonic() - started) * 1000),
                                                 boss_window=boss_win_rect)

            report["checked_at"] = time.strftime("%H:%M:%S")
            report["boss_window"] = boss_win_rect
            report["boss_jobs_fetch_timing"] = self._fetch_jobs_timing_stats()

            open_jobs_cached = self._cached_open_jobs_list()
            report["cached_open_jobs"] = open_jobs_cached
            if "published_jobs" not in report:
                report["published_jobs"] = open_jobs_cached
            legacy_items = self._build_self_check_items(report)
            nav_keys = {"boss_published_jobs"}
            for legacy_it in legacy_items:
                k_str = str(legacy_it.get("key") or "")
                legacy_it.setdefault("id", k_str)
                legacy_it.setdefault("title", str(legacy_it.get("label") or k_str))
                legacy_it.setdefault("will_navigate", bool(allow_nav and k_str in nav_keys))
                legacy_it.setdefault("light_status", "failed" if legacy_it.get("status") == "fail" else "passed")
            report["items"] = legacy_items
            with self._lock:
                self._self_check_state["running"] = False
                self._self_check_state["checked_at"] = report["checked_at"]
                self._self_check_state["cached_open_jobs"] = open_jobs_cached
                progress_items = [dict(it) for it in self._self_check_state.get("items", [])]
                self_check_ok = bool(report.get("healthy")) and all(
                    item.get("status") == "passed" for item in progress_items
                )
                self._self_check_state["ok"] = self_check_ok
            report["ok"] = self_check_ok
            report["check_items"] = progress_items
            self.emit_event("event.self_check_progress", self._rpc_system_self_check_status({}))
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
        finally:
            if overlay_started:
                self._check_overlay_active = False
                duration_ms = max(0, int(round((time.monotonic() - t_sc_total) * 1000)))
                if self_check_ok and include_screenshot and fetch_jobs_flag and allow_nav:
                    self._record_self_check_timing(duration_ms)
                    with contextlib.suppress(Exception):
                        perf = report.get("performance_sync") or {}
                        stats = {
                            "duration_ms": duration_ms,
                            "steps_ms": {step["id"]: step.get("duration_ms") for step in progress_items},
                            "monthly_ms": perf.get("monthly_ms"),
                            "history_days": perf.get("history_days"),
                            "history_complete": perf.get("history_complete"),
                            "daily_uploaded": perf.get("uploaded"),
                            "jobs": len(report.get("published_jobs") or []),
                        }
                        summary = self._self_check_timings_path.with_name("last_check_metrics.json")
                        summary.write_text(json.dumps(stats), encoding="utf-8")
                self.emit_event(
                    "event.boss_jobs_fetch_state",
                    {
                        "phase": "finished",
                        "active": False,
                        "source": "self_check",
                        "step_id": "boss_published_jobs",
                        "ok": self_check_ok,
                        "duration_ms": duration_ms,
                        "boss_window": self_check_boss_window,
                        "timing_baseline": check_baseline,
                    },
                )
            with self._lock:
                self._self_check_in_progress = max(0, self._self_check_in_progress - 1)
                if self._self_check_in_progress == 0 and self._self_check_state.get("running"):
                    self._self_check_state["running"] = False

        # 3) Non-blocking background tasks launched AFTER self-check completes:
        #    (a) GitHub Releases / cloud update check (with anti-v0.1.0 rollback protection)
        if should_check_updates:
            raw_settings = (self.provider.get_settings().get("settings") or {})
            check_beta = bool(params.get("check_beta_updates", raw_settings.get("check_beta_updates", False)))
            auto_download = bool(params.get("auto_download_update", True))
            self._schedule_background_update_check(
                check_beta_updates=check_beta,
                auto_download=auto_download,
            )
            report["update_check_scheduled"] = True

        #    (b) Async offline retry queue & error reports flush
        if self._schedule_background_queue_flush(trigger="self_check"):
            report["queue_flush_scheduled"] = True

        return report

    def _rpc_anomaly_status(self, params: dict[str, Any]) -> dict[str, Any]:
        if bool(params.get("clear_if_resolved", False)):
            self.anomaly_monitor.clear_if_resolved(
                run_id=self._active_run_id,
                check_screenshot=bool(params.get("check_screenshot", False)),
                check_selectors=bool(params.get("check_selectors", False)),
            )
        elif bool(params.get("inspect", False)):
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

    @staticmethod
    def _format_config_response(
        raw: dict[str, Any],
        *,
        platform_client: platform_mod.PlatformClient | None = None,
    ) -> dict[str, Any]:
        """Return unified config payload containing both legacy fields and React `AppConfigResult`."""
        st = dict(raw.get("settings") or {})
        sec = dict(raw.get("secrets") or {})
        preset = str(st.get("llm_preset") or "deepseek").strip().lower()
        if preset not in ("deepseek", "openai", "custom"):
            preset = "custom"
        llm_set = bool(sec.get("llm_api_key_configured"))
        rag_set = bool(sec.get("rag_api_key_configured"))
        cloud_ai_ready = bool(platform_client and platform_client.can_use_cloud_ai())
        cloud_rag_ready = bool(platform_client and platform_client.can_use_cloud_rag())
        result = dict(raw)
        result["configured"] = bool(llm_set or rag_set)
        result["platform_managed_ready"] = bool(cloud_ai_ready or cloud_rag_ready)
        result["llm"] = {
            "provider_preset": preset,
            "base_url": str(st.get("llm_base_url") or ""),
            "model": str(st.get("llm_model") or ""),
            "api_key_masked": str(sec.get("llm_api_key_masked") or ""),
            "api_key_set": llm_set,
            "source": "cloud_platform" if cloud_ai_ready else ("local_dpapi" if llm_set else "unconfigured"),
            "using_platform_default": cloud_ai_ready,
        }
        result["rag"] = {
            "base_url": str(sec.get("rag_base_url_masked") or ""),
            "username": str(sec.get("rag_username_masked") or ""),
            "api_key_masked": str(sec.get("rag_api_key_masked") or ""),
            "api_key_set": rag_set,
            "source": "cloud_platform" if cloud_rag_ready else ("local_dpapi" if rag_set else "unconfigured"),
            "using_platform_default": cloud_rag_ready,
        }
        result["behavior"] = {
            "human_mouse_trajectory": bool(st.get("mouse_trajectory_enabled", False)),
            "user_input_avoidance": bool(st.get("input_avoidance_enabled", True)),
            "exit_with_boss": bool(st.get("exit_with_boss", True)),
            "keep_awake": bool(st.get("keep_awake", True)),
            "prevent_lock": bool(st.get("prevent_lock", False)),
            "background_hosting": bool(st.get("background_hosting", False)),
            "secondary_hosting": bool(st.get("secondary_hosting", False)),
            "smart_background": bool(st.get("smart_background", True)),
            "boss_window_lost_check_enabled": bool(st.get("boss_window_lost_check_enabled", True)),
            "auto_start_tray": bool(st.get("auto_start_tray", False)),
            "check_beta_updates": bool(st.get("check_beta_updates", False)),
        }
        result["followup"] = {
            "date_range": str(st.get("followup_date_range") or followup_reply.DEFAULT_FOLLOWUP_CONFIG["date_range"]),
            "reply_peer_read_unreplied": bool(
                st.get("followup_reply_peer_read_unreplied", followup_reply.DEFAULT_FOLLOWUP_CONFIG["reply_peer_read_unreplied"])
            ),
            "reply_we_unreplied": bool(
                st.get("followup_reply_we_unreplied", followup_reply.DEFAULT_FOLLOWUP_CONFIG["reply_we_unreplied"])
            ),
            "followup_before_greeting": bool(st.get("followup_before_greeting", False)),
            "followup_after_greeting": bool(
                st.get("followup_after_greeting", followup_reply.DEFAULT_FOLLOWUP_CONFIG["followup_after_greeting"])
            ),
            "followup_at_time_enabled": bool(
                st.get("followup_at_time_enabled", followup_reply.DEFAULT_FOLLOWUP_CONFIG["followup_at_time_enabled"])
            ),
            "followup_at_time": str(st.get("followup_at_time") or followup_reply.DEFAULT_FOLLOWUP_CONFIG["followup_at_time"]),
        }
        return result

    def _rpc_config_get(self, _params: dict[str, Any]) -> dict[str, Any]:
        return self._format_config_response(
            self.provider.get_settings(),
            platform_client=self.platform_client,
        )

    def _rpc_config_save(self, params: dict[str, Any]) -> dict[str, Any]:
        has_nested_ui = any(k in params for k in ("llm", "rag", "behavior", "followup"))
        if has_nested_ui:
            current_masked = (self.provider.get_settings().get("secrets") or {})
            settings_patch: dict[str, Any] = dict(params.get("settings") or {})
            secrets_patch: dict[str, Any] = dict(params.get("secrets") or {})

            followup_obj = params.get("followup")
            if isinstance(followup_obj, dict):
                if followup_obj.get("date_range") is not None:
                    settings_patch["followup_date_range"] = followup_obj["date_range"]
                if followup_obj.get("reply_peer_read_unreplied") is not None:
                    settings_patch["followup_reply_peer_read_unreplied"] = bool(followup_obj["reply_peer_read_unreplied"])
                if followup_obj.get("reply_we_unreplied") is not None:
                    settings_patch["followup_reply_we_unreplied"] = bool(followup_obj["reply_we_unreplied"])
                if followup_obj.get("followup_before_greeting") is not None:
                    settings_patch["followup_before_greeting"] = bool(followup_obj["followup_before_greeting"])
                if followup_obj.get("followup_after_greeting") is not None:
                    settings_patch["followup_after_greeting"] = bool(followup_obj["followup_after_greeting"])
                if followup_obj.get("followup_at_time_enabled") is not None:
                    settings_patch["followup_at_time_enabled"] = bool(followup_obj["followup_at_time_enabled"])
                if followup_obj.get("followup_at_time") is not None:
                    settings_patch["followup_at_time"] = followup_obj["followup_at_time"]

            llm_obj = params.get("llm")
            if isinstance(llm_obj, dict):
                if "provider_preset" in llm_obj and llm_obj["provider_preset"] is not None:
                    settings_patch["llm_preset"] = str(llm_obj["provider_preset"]).strip()
                if "base_url" in llm_obj and llm_obj["base_url"] is not None:
                    settings_patch["llm_base_url"] = str(llm_obj["base_url"]).strip()
                if "model" in llm_obj and llm_obj["model"] is not None:
                    settings_patch["llm_model"] = str(llm_obj["model"]).strip()
                raw_llm_key = str(llm_obj.get("api_key") or "").strip()
                if raw_llm_key and "****" not in raw_llm_key:
                    secrets_patch["llm_api_key"] = raw_llm_key

            rag_obj = params.get("rag")
            if isinstance(rag_obj, dict):
                raw_rag_url = str(rag_obj.get("base_url") or "").strip()
                if (
                    raw_rag_url
                    and "***" not in raw_rag_url
                    and raw_rag_url != str(current_masked.get("rag_base_url_masked") or "")
                ):
                    secrets_patch["rag_base_url"] = raw_rag_url
                raw_rag_user = str(rag_obj.get("username") or "").strip()
                if (
                    raw_rag_user
                    and "****" not in raw_rag_user
                    and raw_rag_user != str(current_masked.get("rag_username_masked") or "")
                ):
                    secrets_patch["rag_username"] = raw_rag_user
                raw_rag_key = str(rag_obj.get("api_key") or "").strip()
                if raw_rag_key and "****" not in raw_rag_key:
                    secrets_patch["rag_api_key"] = raw_rag_key

            behavior_obj = params.get("behavior")
            if isinstance(behavior_obj, dict):
                if "human_mouse_trajectory" in behavior_obj:
                    settings_patch["mouse_trajectory_enabled"] = bool(behavior_obj["human_mouse_trajectory"])
                if "user_input_avoidance" in behavior_obj:
                    settings_patch["input_avoidance_enabled"] = bool(behavior_obj["user_input_avoidance"])
                if "smart_background" in behavior_obj:
                    settings_patch["smart_background"] = bool(behavior_obj["smart_background"])
                if "background_hosting" in behavior_obj:
                    settings_patch["background_hosting"] = bool(behavior_obj["background_hosting"])
                    settings_patch["secondary_hosting"] = False
                    if settings_patch["background_hosting"]:
                        settings_patch["smart_background"] = True
                if "secondary_hosting" in behavior_obj:
                    settings_patch["secondary_hosting"] = bool(behavior_obj["secondary_hosting"])
                if "keep_awake" in behavior_obj:
                    settings_patch["keep_awake"] = bool(behavior_obj["keep_awake"])
                if "prevent_lock" in behavior_obj:
                    settings_patch["prevent_lock"] = bool(behavior_obj["prevent_lock"])
                if "exit_with_boss" in behavior_obj:
                    settings_patch["exit_with_boss"] = bool(behavior_obj["exit_with_boss"])
                if "boss_window_lost_check_enabled" in behavior_obj:
                    settings_patch["boss_window_lost_check_enabled"] = bool(behavior_obj["boss_window_lost_check_enabled"])
                if "auto_start_tray" in behavior_obj:
                    settings_patch["auto_start_tray"] = bool(behavior_obj["auto_start_tray"])
                if "check_beta_updates" in behavior_obj:
                    settings_patch["check_beta_updates"] = bool(behavior_obj["check_beta_updates"])
        else:
            settings_patch = params.get("settings")
            secrets_patch = params.get("secrets")
            if settings_patch is None and secrets_patch is None:
                # Allow flat payload convenience
                settings_patch = params
        updated = self.provider.save_settings(settings_patch=settings_patch, secrets_patch=secrets_patch)
        if settings_patch and "keep_awake" in settings_patch:
            self._keep_awake = bool(settings_patch["keep_awake"])
        if settings_patch and "prevent_lock" in settings_patch:
            self._prevent_lock = bool(settings_patch["prevent_lock"])
            self._lock_guard_error = False
        if settings_patch and "exit_with_boss" in settings_patch:
            self._exit_with_boss = settings_patch["exit_with_boss"]
        if not self.is_window_lost_check_enabled():
            clear_fn = getattr(self.anomaly_monitor, "clear_window_lost_alert", None)
            if callable(clear_fn):
                cleared = clear_fn(run_id=self._active_run_id)
                if cleared:
                    self.log("info", "anomaly_monitor", "window_lost_alert_cleared_by_setting")
        self.log("info", "config", "settings_saved")
        return self._format_config_response(updated, platform_client=self.platform_client)

    def _import_rag_json_content(self, json_content: str) -> dict[str, Any]:
        record = json.loads(json_content)
        if not isinstance(record, dict):
            raise ValueError("rag_config_invalid_json_object")
        token = str(
            record.get("rag_api_key") or record.get("token") or record.get("api_key") or ""
        ).strip()
        base_url = str(
            record.get("rag_base_url") or record.get("cloud_url") or record.get("base_url") or ""
        ).strip()
        username = str(
            record.get("rag_username") or record.get("cloud_username") or record.get("username") or ""
        ).strip()
        console_url = str(
            record.get("rag_console_url") or record.get("cloud_console_url") or record.get("console_url") or ""
        ).strip()
        patch: dict[str, str] = {}
        if token:
            if not token.startswith("rag_") or len(token) < 16:
                raise ValueError("invalid_rag_api_key")
            patch["rag_api_key"] = token
        if base_url:
            patch["rag_base_url"] = secrets_dpapi.validate_https_url(base_url)
        if username:
            patch["rag_username"] = username
        if console_url:
            patch["rag_console_url"] = secrets_dpapi.validate_https_url(console_url)
        if not patch:
            raise ValueError("rag_config_contains_no_supported_fields")
        updated = self.provider.save_settings(secrets_patch=patch)
        return {
            "imported_fields": sorted(patch.keys()),
            "source_deleted": False,
            "plaintext_copied": False,
            "secrets": updated.get("secrets") or {},
        }

    def _rpc_config_import_rag_file(self, params: dict[str, Any]) -> dict[str, Any]:
        path = params.get("path") or params.get("file_path")
        json_content = params.get("json_content")
        delete_source = bool(params.get("delete_source", False))
        if path and Path(str(path)).expanduser().is_file():
            result = dict(self.provider.import_rag_file(path, delete_source=delete_source))
        elif isinstance(json_content, str) and json_content.strip():
            result = self._import_rag_json_content(json_content)
        elif path:
            result = dict(self.provider.import_rag_file(path, delete_source=delete_source))
        else:
            raise ValueError("path_required")
        cfg = self._format_config_response(
            self.provider.get_settings(),
            platform_client=self.platform_client,
        )
        result["ok"] = True
        result["message"] = f"已导入 {len(result['imported_fields'])} 项云端知识库凭据并本机加密保存"
        result["config"] = cfg
        self.log("info", "config", "rag_file_imported", fields=result["imported_fields"])
        return result

    def _build_llm_client(self) -> llm_client.LLMClient:
        if self._llm_factory is not None:
            return self._llm_factory(self.provider)
        return llm_client.LLMClient.from_config_provider(
            self.provider,
            on_health_alert=self.emit_health_alert,
            platform_client=self.platform_client,
        )

    def _rpc_config_test_llm(self, _params: dict[str, Any]) -> dict[str, Any]:
        client = self._build_llm_client()
        result = dict(client.test_connection())
        result.setdefault("latency_ms", 0.0)
        if not result.get("message"):
            if result.get("ok"):
                if result.get("engine_source") == "cloud_platform":
                    result["message"] = "智能分析服务连通正常（平台默认配置）"
                else:
                    result["message"] = "智能分析服务连通正常"
            else:
                err = str(result.get("error") or "unknown_error")
                result["message"] = (
                    "请先登录云端平台或在「高级设置」填写访问密钥"
                    if err == "llm_api_key_missing"
                    else f"智能分析服务连通失败：{err}"
                )
        self.log("info" if result.get("ok") else "warning", "llm", f"test_llm ok={result.get('ok')}")
        return result

    @staticmethod
    def _probe_cloud_rag(
        *,
        base_url: str,
        api_key: str,
        username: str,
        engine_source: str,
        success_message: str,
    ) -> dict[str, Any]:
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
                "engine_source": engine_source,
                "latency_ms": round((time.perf_counter() - started) * 1000, 1),
                "message": success_message,
                "health": health,
            }
        except Exception as exc:
            return {
                "ok": False,
                "engine_source": engine_source,
                "error": str(exc),
                "latency_ms": round((time.perf_counter() - started) * 1000, 1),
                "message": f"云端知识库连通失败：{exc}",
            }

    def _rpc_config_test_rag(self, params: dict[str, Any]) -> dict[str, Any]:
        prefer_local = bool((params or {}).get("prefer_local", False))
        secrets_map = self.provider.get_runtime_secrets()

        # When logged into the unified recruiting platform, automatically prioritize
        # platform-delivered default cloud RAG configuration before local DPAPI overrides.
        if not prefer_local and self.platform_client.can_use_cloud_rag():
            platform_rag = self.platform_client.get_runtime_rag_config()
            if (
                platform_rag.get("rag_base_url")
                and platform_rag.get("rag_api_key")
                and platform_rag.get("rag_username")
            ):
                merged = dict(secrets_map)
                merged.update(platform_rag)
                if self._rag_tester is not None:
                    result = dict(self._rag_tester(merged))
                    result.setdefault("latency_ms", 0.0)
                    result.setdefault("engine_source", "cloud_platform")
                    result.setdefault(
                        "message",
                        "云端知识库连通正常（平台默认配置）"
                        if result.get("ok")
                        else f"平台默认云端知识库连通失败：{result.get('error', '未配置')}",
                    )
                    return result
                return self._probe_cloud_rag(
                    base_url=platform_rag["rag_base_url"],
                    api_key=platform_rag["rag_api_key"],
                    username=platform_rag["rag_username"],
                    engine_source="cloud_platform",
                    success_message="云端知识库连通正常（平台默认配置）",
                )

            started = time.perf_counter()
            try:
                health = self.platform_client.health()
                if health.get("ok"):
                    return {
                        "ok": True,
                        "engine_source": "cloud_platform",
                        "latency_ms": float(
                            health.get("latency_ms") or round((time.perf_counter() - started) * 1000, 1)
                        ),
                        "message": "云端 RAG 知识库连通正常（平台默认托管）",
                        "health": health,
                    }
                platform_err = str(health.get("detail") or health.get("status") or "platform_unhealthy")
            except Exception as exc:
                platform_err = str(exc)

            # Fall back to local DPAPI RAG only when local credentials are configured
            if not (
                secrets_map.get("rag_base_url")
                and secrets_map.get("rag_api_key")
                and secrets_map.get("rag_username")
            ):
                return {
                    "ok": False,
                    "engine_source": "cloud_platform",
                    "error": platform_err,
                    "latency_ms": round((time.perf_counter() - started) * 1000, 1),
                    "message": f"平台云端 RAG 连通失败：{platform_err}",
                }

        if self._rag_tester is not None:
            result = dict(self._rag_tester(secrets_map))
            result.setdefault("latency_ms", 0.0)
            result.setdefault("engine_source", "local_dpapi")
            result.setdefault(
                "message",
                "云端 RAG 知识库连通正常" if result.get("ok") else f"云端 RAG 连通失败：{result.get('error', '未配置')}",
            )
            return result
        base_url = secrets_map.get("rag_base_url", "")
        api_key = secrets_map.get("rag_api_key", "")
        username = secrets_map.get("rag_username", "")
        if not base_url or not api_key or not username:
            return {
                "ok": False,
                "engine_source": "none",
                "error": "rag_credentials_incomplete",
                "latency_ms": 0.0,
                "message": "请先登录云端一体化平台，或在「高级设置」中配置云端 RAG 服务地址、账号标识与访问密钥",
                "configured": {
                    "rag_base_url": bool(base_url),
                    "rag_api_key": bool(api_key),
                    "rag_username": bool(username),
                },
            }
        return self._probe_cloud_rag(
            base_url=base_url,
            api_key=api_key,
            username=username,
            engine_source="local_dpapi",
            success_message="云端 RAG 知识库连通正常",
        )

    # ------------------------------------------------------------------ RPC: jobs.*

    @staticmethod
    def _file_updated_at(profile_path: str) -> str:
        try:
            mtime = Path(profile_path).stat().st_mtime
            return time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime))
        except OSError:
            return ""

    @staticmethod
    def _extract_ui_switches(sw: dict[str, Any]) -> dict[str, Any]:
        mode = "triple" if sw.get("greeting_mode") == "triple" or sw.get("triple_greeting") else "single"
        ai_enabled = (
            bool(sw["ai_review_enabled"])
            if "ai_review_enabled" in sw
            else bool(sw.get("overall_review", True) or sw.get("ai_total_review", False))
        )
        colleague_days = int(sw.get("colleague_days", sw.get("coworker_days", 7)) or 0)
        if "rest_interval_minutes" in sw:
            rest_minutes = max(1, int(sw["rest_interval_minutes"] or 1))
        else:
            rest_sec = float(sw.get("rest_seconds", 30) or 30)
            rest_minutes = max(1, int(round(rest_sec / 60.0)))
        return {
            "greeting_mode": mode,
            "ai_review_enabled": ai_enabled,
            "colleague_days": colleague_days,
            "rest_interval_minutes": rest_minutes,
        }

    def _enrich_job_entry(self, item: dict[str, Any], switches: dict[str, Any] | None = None) -> dict[str, Any]:
        entry = dict(item)
        raw_sw = dict(switches if switches is not None else (entry.get("switches") or {}))
        ui_sw = self._extract_ui_switches(raw_sw)
        merged_sw = {**raw_sw, **ui_sw}
        profile_str = str(entry.get("profile") or entry.get("file_path") or "")
        entry["id"] = str(entry.get("project_id") or entry.get("id") or profile_str)
        entry["title"] = str(entry.get("position") or entry.get("title") or entry.get("display_name") or entry["id"])
        entry["company"] = str(entry.get("company") or "")
        entry["file_path"] = profile_str
        entry["updated_at"] = str(entry.get("updated_at") or self._file_updated_at(profile_str))
        entry["switches"] = merged_sw
        if "markdown" in entry and "markdown_preview" not in entry:
            entry["markdown_preview"] = str(entry["markdown"])
        return entry

    def _to_desktop_job_summary(self, item: dict[str, Any]) -> dict[str, Any]:
        enriched = self._enrich_job_entry(item)
        return {
            "id": enriched["id"],
            "company": enriched["company"],
            "title": enriched["title"],
            "file_path": enriched["file_path"],
            "updated_at": enriched["updated_at"],
            "switches": self._extract_ui_switches(enriched["switches"]),
        }

    @staticmethod
    def _normalize_switches_patch(switches: dict[str, Any]) -> dict[str, Any]:
        normalized: dict[str, Any] = {}
        for key, value in switches.items():
            if key == "ai_review_enabled":
                if "overall_review" not in switches:
                    normalized["overall_review"] = bool(value)
            elif key == "colleague_days":
                if "coworker_days" not in switches:
                    normalized["coworker_days"] = int(value)
            elif key == "rest_interval_minutes":
                if "rest_seconds" not in switches:
                    normalized["rest_seconds"] = max(1, int(round(float(value) * 60)))
            else:
                normalized[key] = value
        return normalized

    def _rpc_jobs_list(self, _params: dict[str, Any]) -> dict[str, Any]:
        listing = dict(self.provider.list_jobs())
        switches_by_key: dict[str, dict[str, Any]] = {}
        enriched_companies: list[dict[str, Any]] = []
        for comp in (listing.get("companies") or []):
            positions = []
            for pos in (comp.get("positions") or []):
                enriched = self._enrich_job_entry(pos)
                positions.append(enriched)
                if enriched.get("project_id"):
                    switches_by_key[str(enriched["project_id"])] = enriched["switches"]
                if enriched.get("profile"):
                    switches_by_key[str(enriched["profile"])] = enriched["switches"]
            enriched_companies.append(dict(comp, positions=positions))

        enriched_jobs = []
        for job in (listing.get("jobs") or []):
            sw = switches_by_key.get(str(job.get("project_id") or "")) or switches_by_key.get(str(job.get("profile") or ""))
            enriched_jobs.append(self._enrich_job_entry(job, switches=sw))

        listing["companies"] = enriched_companies
        listing["jobs"] = enriched_jobs
        return listing

    def _rpc_jobs_get(self, params: dict[str, Any]) -> dict[str, Any]:
        ref = params.get("job_id") or params.get("id") or params.get("profile") or params.get("ref")
        if not ref:
            raise ValueError("job_id_or_profile_required")
        return self._enrich_job_entry(self.provider.get_job(str(ref)))

    def _rpc_jobs_update_switches(self, params: dict[str, Any]) -> dict[str, Any]:
        ref = params.get("job_id") or params.get("id") or params.get("profile") or params.get("ref")
        switches = params.get("switches")
        if not ref or not isinstance(switches, dict):
            raise ValueError("job_ref_and_switches_required")
        normalized = self._normalize_switches_patch(switches)
        updated = self._enrich_job_entry(self.provider.update_job_switches(str(ref), normalized))
        self.log("info", "jobs", f"updated_switches job={updated['project_id']}")
        return updated

    # ------------------------------------------------------------------ RPC: run.*

    def _open_ledger(self):
        return ledger.connect(self.db_path)

    @staticmethod
    def _phase_label(control: str, pause_reason: str | None) -> str:
        if control == "running":
            return "托管运行中"
        if control == "paused":
            reason_key = str(pause_reason or "").strip()
            reason_map = {
                "human_verification_required": "人机验证暂停（等待人工完成）",
                "captcha_required": "已暂停 · 需完成人机验证",
                "boss_app_error": "BOSS 异常弹窗暂停（等待人工处理）",
                "recommend_job_mapping_mismatch": "推荐页切岗失败已暂停（请核对 BOSS 推荐页岗位下拉后点击继续）",
                "window_lost": "已暂停 · 窗口失联",
                "login_expired": "已暂停 · 登录失效",
                "rate_limited": "已暂停 · 触发频控上限",
                "greeting_cap_dialog_stuck": "已暂停 · 请手动关闭 BOSS 充值弹窗",
                "capture_black_frame": "已暂停 · 页面画面异常",
                "selector_mismatch": "已暂停 · 页面结构变化",
                "overlay_stuck_same_candidate": "已暂停 · 上一张简历未关闭",
                "foreground_input_deferred": "已暂停 · 前台操作避让",
                "user_input_avoidance": "已暂停 · 键鼠操作避让",
                "manual": "已手动暂停",
                "manual_pause": "已手动暂停",
                "user_pause": "已手动暂停",
                "greeting_receipt_pending": "已暂停 · 打招呼结果待确认",
                "llm_auth_circuit_open": "已暂停 · 智能分析服务异常",
                "resume_rejection_prompt": "已暂停 · 请核对不合适原因弹窗",
            }
            if reason_key in reason_map:
                return reason_map[reason_key]
            if reason_key and any("\u4e00" <= ch <= "\u9fff" for ch in reason_key):
                return reason_key if reason_key.startswith("已暂停") else f"已暂停 · {reason_key}"
            return "已暂停"
        if control == "stopped":
            return "已安全终止"
        if control == "error":
            return "运行异常"
        return "待机中"

    def _format_loop_step(
        self,
        stage: str,
        detail: str,
        control: str,
        pause_reason: str | None,
        *,
        sent: int,
        target: int,
    ) -> str:
        if stage == "before_greeting":
            return "招呼前正在跟进回复"
        if stage == "started":
            return "托管运行中（正在扫描推荐牛人）"
        if stage == "list_judged":
            return f"正在初筛推荐列表候选人（已打招呼 {sent}/{target}）"
        if stage == "list_skipped":
            return f"列表初筛已跳过不匹配候选人（已打招呼 {sent}/{target}）"
        if stage == "resume_opened":
            return f"正在查看候选人简历（已打招呼 {sent}/{target}）"
        if stage == "candidate_processed":
            if detail == "sent":
                return f"已成功打招呼（{sent}/{target}）"
            if detail == "skipped":
                return f"已跳过不匹配候选人（已打招呼 {sent}/{target}）"
            if detail == "review":
                return f"已标记待人工复核（已打招呼 {sent}/{target}）"
            if detail == "unknown":
                return f"打招呼回执待确认（已打招呼 {sent}/{target}）"
            if detail == "dry_run_eligible":
                return f"演练命中合适候选人（已打招呼 {sent}/{target}）"
            return f"托管运行中（已打招呼 {sent}/{target}）"
        if stage == "resting":
            return f"防频控休息中（{detail}）" if detail else "防频控休息中"
        if stage == "paused":
            return self._phase_label("paused", pause_reason or (detail or None))
        if stage == "resumed":
            return "已恢复托管运行"
        if stage == "finished":
            if detail == "job_quotas_finished":
                return "本轮可招呼岗位已处理完毕"
            if detail == "greeting_cap_reached":
                return "BOSS 招呼额度已用完，本轮已停止招呼"
            if detail == "target_reached":
                return f"已完成打招呼目标（{sent}/{target}）"
            if control == "paused":
                return self._phase_label("paused", pause_reason)
            return "已安全终止"
        return self._phase_label(control, pause_reason)

    def _run_summary(
        self,
        db: Any,
        run_id: str,
        *,
        step_override: str | None = None,
        stats_override: dict[str, Any] | None = None,
        state_override: str | None = None,
        pause_reason_override: str | None = None,
        active_alert_override: dict[str, Any] | None = None,
        stage: str | None = None,
        detail: str | None = None,
    ) -> dict[str, Any]:
        row = ledger.run_row(db, run_id)
        control = state_override or ledger.control_state(db, run_id)
        pause_reason = pause_reason_override if pause_reason_override is not None else ledger.pause_reason(db, run_id)
        active_alert = active_alert_override if active_alert_override is not None else self.anomaly_monitor.active_alert_dict()
        ui_phase = control if control in ("running", "paused", "stopping", "error") else "idle"
        _, _, record_owner = self._business_record_access()
        if not record_owner or not db.execute(
            "SELECT 1 FROM greeting_record_owners WHERE run_id = ? AND record_key = '' AND owner = ?",
            (run_id, record_owner),
        ).fetchone():
            return {
                **self._idle_run_status(record_owner=record_owner, include_records=False),
                "run_id": run_id,
                "state": control,
                "phase": ui_phase,
                "pause_reason": pause_reason,
                "active_alert": active_alert,
                "current_step": self._phase_label(control, pause_reason),
                "target": 0,
                "target_count": 0,
                "profile_path": None,
                "started_at": None,
                "active_seconds": 0,
                "stop_reason": None,
                "stage": None,
                "detail": None,
            }
        sent = int(
            db.execute("SELECT count(*) FROM candidates WHERE run_id=? AND status='sent'", (run_id,)).fetchone()[0]
        )
        judged = int(
            db.execute("SELECT count(*) FROM candidate_progress WHERE run_id=?", (run_id,)).fetchone()[0]
        )
        viewed = int(
            db.execute(
                "SELECT count(*) FROM candidate_progress WHERE run_id=? AND electronic_opened_at IS NOT NULL",
                (run_id,),
            ).fetchone()[0]
        )
        skipped = int(
            db.execute("SELECT count(*) FROM candidates WHERE run_id=? AND status='skipped'", (run_id,)).fetchone()[0]
        )
        review_cleared_at = self._greeting_review_cleared_at(record_owner)
        review_rows = db.execute(
            "SELECT updated_at FROM candidates WHERE run_id=? AND status='review'",
            (run_id,),
        ).fetchall()
        review_total = len(review_rows)
        if review_cleared_at > 0.0:
            review = 0
            for (r_upd,) in review_rows:
                dt_r = self._record_timestamp(str(r_upd or ""))
                if dt_r is not None and dt_r.timestamp() > review_cleared_at:
                    review += 1
        else:
            review = review_total
        with self._lock:
            cached_stats = dict(self._active_loop_stats) if (self._active_run_id == run_id and self._active_loop_stats) else None
            cached_step = self._active_step if self._active_run_id == run_id else None
            loop = self._active_loop if self._loop_run_id == run_id else None
            rev_baseline = self._active_loop_review_cleared_baseline
        effective_override = stats_override or cached_stats
        run_started_dt = self._record_timestamp(str(row["started_at"] or ""))
        run_started_ts = run_started_dt.timestamp() if run_started_dt is not None else float(getattr(self, "_started_at", 0.0))
        replied = self._count_sent_replies(
            record_owner=record_owner,
            run_id=run_id,
            since_ts=run_started_ts,
        )
        if isinstance(effective_override, dict):
            sent = max(sent, int(effective_override.get("sent") or effective_override.get("greeted") or 0))
            override_judged = effective_override.get("list_judged")
            if override_judged is None:
                override_judged = effective_override.get("judged")
            if override_judged is not None:
                judged = max(judged, int(override_judged or 0))
            override_viewed = effective_override.get("resume_views")
            if override_viewed is None:
                override_viewed = effective_override.get("electronic_opened")
            if override_viewed is None and "viewed" in effective_override:
                override_viewed = effective_override.get("viewed")
            if override_viewed is not None:
                viewed = max(viewed, int(override_viewed or 0))
            skipped = max(skipped, int(effective_override.get("skipped") or 0))
            raw_ov_rev = int(effective_override.get("review") or effective_override.get("takeover") or 0)
            review_total = max(review_total, raw_ov_rev)
            if rev_baseline is not None and rev_baseline[0] == run_id:
                eff_ov_rev = max(0, raw_ov_rev - int(rev_baseline[1]))
            elif review_cleared_at > 0.0:
                eff_ov_rev = 0
            else:
                eff_ov_rev = raw_ov_rev
            review = max(review, eff_ov_rev)
            replied = max(replied, int(effective_override.get("replied") or 0))
        judged = max(judged, viewed, sent + skipped + review_total)

        target_val = int(row["target"])
        profile_path = row["profile_path"]
        with self._lock:
            is_active = self._active_run_id == run_id
            metadata = self._run_job_metadata(record_owner) if is_active else {}
        active_job_id = metadata.get("active_job_id") or (str(profile_path) if profile_path else None)
        active_job_title = metadata.get("active_job_title") or (Path(str(profile_path)).stem if profile_path else None)
        current_step = step_override or (cached_step if control in ("running", "paused") else None) or self._phase_label(control, pause_reason)
        metrics_by_scope = self._compute_metrics_by_scope(
            db,
            record_owner=record_owner,
            current_run_id=run_id,
            current_run_counts={
                "judged": judged,
                "viewed": viewed,
                "greeted": sent,
                "skipped": skipped,
                "review": review,
                "replied": replied,
            },
        )
        job_configs_view = self._build_job_configs_snapshot()
        pending_receipts = self._pending_receipts_for_current_account()
        payload: dict[str, Any] = {
            "run_id": run_id,
            "state": control,
            "phase": ui_phase,
            "hosting_mode": "combined" if self._is_combined_reply_active() else "greeting",
            "active_job_id": active_job_id,
            "active_job_title": active_job_title,
            "pause_reason": pause_reason,
            "active_alert": active_alert,
            "pending_receipts": pending_receipts,
            "pending_receipt_count": len(pending_receipts),
            "target": target_val,
            "target_count": target_val,
            "completed_count": sent,
            "remaining_count": max(0, target_val - sent),
            "greeting_eta_seconds": (loop.greeting_eta(target_val - sent)
                                     if is_active and isinstance(loop, electron_greeting_loop.ElectronGreetingLoop)
                                     else None),
            "current_step": current_step,
            "display_revision": self._display_revision,
            "on_secondary_display": self._display_side == "secondary",
            "background_hidden": self._taskbar.background,
            "display_target": self._display_side,
            "max_views": int(row["max_views"]) if "max_views" in row.keys() and row["max_views"] is not None else 300,
            "min_score": int(row["min_score"]),
            "profile_path": profile_path,
            "active_wordbook": metadata.get("active_wordbook"),
            "started_at": row["started_at"],
            "active_seconds": loop.active_seconds() if isinstance(loop, electron_greeting_loop.ElectronGreetingLoop) else 0,
            "stop_reason": row["stop_reason"] if "stop_reason" in row.keys() else None,
            "stats": {
                "judged": judged,
                "list_judged": judged,
                "viewed": viewed,
                "resume_views": viewed,
                "electronic_opened": viewed,
                "greeted": sent,
                "replied": replied,
                "takeover": review,
                "sent": sent,
                "skipped": skipped,
                "review": review,
                "review_unread": review,
                "review_total": review_total,
                "exchanged": metrics_by_scope["session"]["exchanged"],
                "contact_exchanged": metrics_by_scope["session"].get("contact_exchanged", 0),
                "pending_takeover": metrics_by_scope["session"]["pending_takeover"],
            },
            "metrics_by_scope": metrics_by_scope,
            "job_configs": job_configs_view["items"],
            "total_greet_target": job_configs_view["total_greet_target"],
            "records_account": record_owner,
            "recent_outcomes": self._query_greeting_records(
                db, run_id=run_id, limit=10, record_owner=record_owner, business_names=True,
            ),
            "recent_hr_records_by_scope": self._build_recent_hr_records_by_scope(
                db,
                record_owner=record_owner,
                current_run_id=run_id,
                limit=10,
            ),
            "display": self._display_side,
        }
        if stage:
            payload["stage"] = stage
        if detail and stage != "auto_reply_interleaved":
            payload["detail"] = detail
        return payload

    def _on_loop_log(self, run_id: str, entry: dict[str, Any]) -> None:
        level = str(entry.get("level") or "info")
        component = str(entry.get("component") or "electron_greeting_loop")
        message = str(entry.get("message") or "")
        meta = dict(entry.get("meta") or {})
        meta.setdefault("run_id", run_id)
        self.log(level, component, message, **meta)

    def _on_loop_health_alert(self, run_id: str, alert: dict[str, Any]) -> None:
        payload = dict(alert or {})
        payload.setdefault("run_id", run_id)
        code = str(payload.get("code") or "")
        if code in (
            anomaly_mod.AnomalyCode.HUMAN_VERIFICATION_REQUIRED.value,
            anomaly_mod.AnomalyCode.BOSS_APP_ERROR.value,
        ):
            # Hard safety invariant: human verification and BOSS's own crash dialog
            # MUST be critical with sound + toast + freeze.
            payload["severity"] = "critical"
            payload["play_sound"] = True
            payload["send_toast"] = True
            payload["requires_manual_resume"] = True
            try:
                with contextlib.closing(self._open_ledger()) as db:
                    if ledger.control_state(db, run_id) == "running":
                        ledger.control(
                            db,
                            argparse.Namespace(run=run_id, action="pause", reason=code),
                            emit=False,
                        )
            except Exception:
                pass
            with self._lock:
                if self._active_run_id == run_id:
                    self._active_step = self._phase_label("paused", code)
        self.emit_health_alert(payload)

    def _on_loop_progress(self, run_id: str, payload: dict[str, Any]) -> None:
        if payload.get("stage") == "started":
            with contextlib.suppress(Exception):
                self._hosting_notices.started(run_id)
        stage = str(payload.get("stage") or "")
        detail = str(payload.get("detail") or "")
        raw_stats = payload.get("stats") if isinstance(payload.get("stats"), dict) else None
        loop_state = str(payload.get("state") or "")
        pause_reason = payload.get("pause_reason")
        active_alert = payload.get("active_alert") if isinstance(payload.get("active_alert"), dict) else None

        if raw_stats is not None:
            raw_judged = raw_stats.get("list_judged")
            if raw_judged is None:
                raw_judged = raw_stats.get("judged")
            if raw_judged is None:
                raw_judged = raw_stats.get("viewed")
            raw_opened = raw_stats.get("resume_views")
            if raw_opened is None:
                raw_opened = raw_stats.get("electronic_opened")
            if raw_opened is None:
                raw_opened = 0
            normalized_stats = {
                "judged": int(raw_judged or 0),
                "list_judged": int(raw_judged or 0),
                "viewed": int(raw_opened or 0),
                "resume_views": int(raw_opened or 0),
                "electronic_opened": int(raw_opened or 0),
                "sent": int(raw_stats.get("sent") or raw_stats.get("greeted") or 0),
                "skipped": int(raw_stats.get("skipped") or 0),
                "review": int(raw_stats.get("review") or raw_stats.get("takeover") or 0),
                "replied": int(raw_stats.get("replied") or 0),
            }
            with self._lock:
                if self._active_run_id == run_id:
                    self._active_loop_stats = normalized_stats
        else:
            normalized_stats = None

        # Let _run_loop_worker / _rpc_run_stop emit the authoritative final event after ledger finalization.
        if stage == "finished":
            return

        try:
            with contextlib.closing(self._open_ledger()) as db:
                row = ledger.run_row(db, run_id)
                control = ledger.control_state(db, run_id)
                effective_control = "paused" if stage == "paused" else (control if control != "stopped" else loop_state or control)
                effective_pause = (
                    str(pause_reason)
                    if pause_reason
                    else (ledger.pause_reason(db, run_id) if effective_control == "paused" else None)
                )
                target_val = int(row["target"])
                sent_val = int(normalized_stats["sent"]) if normalized_stats else 0
                step = self._format_loop_step(
                    stage,
                    detail,
                    effective_control,
                    effective_pause,
                    sent=sent_val,
                    target=target_val,
                )
                with self._lock:
                    if self._active_run_id == run_id:
                        self._active_step = step
                summary = self._run_summary(
                    db,
                    run_id,
                    step_override=step,
                    stats_override=normalized_stats,
                    state_override=effective_control if effective_control in ("running", "paused", "stopped", "error") else None,
                    pause_reason_override=effective_pause,
                    active_alert_override=active_alert,
                    stage=stage or None,
                    detail=detail or None,
                )
            self.emit_event("event.run_state", summary)
        except Exception as exc:
            self.log("warning", "run", f"progress_emit_failed run_id={run_id} error={type(exc).__name__}")

    def _build_greeting_loop(
        self,
        loop_config: electron_greeting_loop.LoopConfig,
        *,
        run_id: str,
    ) -> Any:
        llm = self._build_llm_client()
        factory = self._loop_factory or electron_greeting_loop.ElectronGreetingLoop
        kwargs: dict[str, Any] = {
            "config": loop_config,
            "boss_adapter": self.boss,
            "anomaly_monitor": self.anomaly_monitor,
            "config_provider": self.provider,
            "llm": llm,
            "on_progress": lambda payload: self._on_loop_progress(run_id, payload),
            "on_health_alert": lambda alert: self._on_loop_health_alert(run_id, alert),
            "on_log": lambda entry: self._on_loop_log(run_id, entry),
        }
        if factory is electron_greeting_loop.ElectronGreetingLoop or (
            self.platform_client.is_authenticated and not self.platform_client.offline_mode
        ):
            reporter = platform_mod.PlatformTelemetryReporter(
                self.platform_client,
                candidate_owner=loop_config.platform_record_owner,
                on_error=lambda summary: self.log("warning", "platform", f"telemetry_upload_failed {summary}"),
                on_warning=lambda message: self.log("warning", "platform", message),
            )
            try:
                sig = inspect.signature(factory)
                accepts_reporter = "platform_reporter" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                )
            except (TypeError, ValueError):
                accepts_reporter = factory is electron_greeting_loop.ElectronGreetingLoop
            if accepts_reporter:
                kwargs["platform_reporter"] = reporter
        try:
            sig_ar = inspect.signature(factory)
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig_ar.parameters.values())
            accepts_auto_reply = "auto_reply_handler" in sig_ar.parameters or has_var_kw
            accepts_ui_lock = "ui_lock" in sig_ar.parameters or has_var_kw
        except (TypeError, ValueError):
            accepts_auto_reply = factory is electron_greeting_loop.ElectronGreetingLoop
            accepts_ui_lock = factory is electron_greeting_loop.ElectronGreetingLoop
        if accepts_auto_reply:
            kwargs["auto_reply_handler"] = (
                lambda trig, cancel_check_fn=None: self.auto_reply_controller.process_unread_round(
                    trigger=trig,
                    run_id=run_id,
                    cancel_check_fn=cancel_check_fn,
                )
            )
        if accepts_ui_lock:
            kwargs["ui_lock"] = self._boss_ui_lock
        if factory is electron_greeting_loop.ElectronGreetingLoop:
            kwargs["before_capture"] = self._restore_before_capture
            kwargs["smart_fallback"] = self._smart_fallback
            kwargs["auto_reply_due"] = getattr(self.auto_reply_controller, "recovery_due", None)
        return factory(**kwargs)

    def _before_greeting_followup(self, cancel_check):
        """The greeting worker waits outside the UI lock while follow-up owns the page."""
        if (self._terminating.is_set() or cancel_check() or self.anomaly_monitor.active_alert_dict()
                or self.platform_client.is_guest):
            return "blocked"
        done = threading.Event()
        result = {}
        def finished(status):
            result.update(status)
            done.set()
        self.log("info", "followup", "招呼前进行一轮跟进")
        started = self.followup_controller.start(trigger="before_greeting", on_finished=finished)
        if started.get("already_running"):
            return "busy"
        while not done.wait(.2):
            if self._terminating.is_set() or cancel_check():
                self.followup_controller.signal_stop()
            if not self.followup_controller.is_running() and not done.wait(.5):
                return "error"
        return result.get("state", "error")

    def _start_loop_thread(
        self,
        run_id: str,
        loop_config: electron_greeting_loop.LoopConfig,
        *,
        initial_start: bool = False,
    ) -> threading.Thread:
        loop = self._build_greeting_loop(loop_config, run_id=run_id)
        if (initial_start and not loop_config.dry_run and loop_config.start_mode == "normal"
                and not self.platform_client.is_guest
                and self.followup_controller.get_config().get("followup_before_greeting")):
            loop.before_greeting = self._before_greeting_followup
        thread = threading.Thread(
            target=self._run_loop_worker,
            args=(run_id, loop),
            name=f"greeting-loop-{run_id[:8]}",
            daemon=True,
        )
        with self._boss_ui_lock, self._lock:
            self._check_stop_boundary()
            self._active_loop = loop
            self._loop_thread = thread
            self._loop_run_id = run_id
            self._active_loop_config = loop_config
            if self._terminating.is_set():
                loop.signal_stop()
            if loop_config.auto_reply_enabled:
                self.auto_reply_controller.note_combined_run(run_id)
            thread.start()
        self._taskbar.refresh()
        return thread

    def _start_reply_after_greeting(self, run_id, loop, reason, elapsed_before=0):
        if not getattr(getattr(loop, "config", None), "auto_reply_enabled", False):
            return False
        with self.anomaly_monitor.hosting_transition():
            with self._lock:
                if (self._terminating.is_set() or self._active_run_id or run_id in self._stopping_run_ids
                        or loop._stop_event.is_set() or loop._pause_event.is_set()
                        or self.anomaly_monitor.active_alert_dict()):
                    return False
            status = self.auto_reply_controller.start_standalone(elapsed_before=elapsed_before)
            if status.get("standalone_state") != "running":
                self.log("warning", "run", "本轮招呼结束，自动回复未能启动，请检查托管状态")
                return False
            with self._lock:
                self._reply_only_hosting_active = True
        payload = self._idle_run_status()
        payload["detail"] = reason
        self.emit_event("event.run_state", payload)
        self.log("info", "run", f"本轮招呼结束，已切换为仅自动回复挂机 reason={reason}")
        return True

    def _run_loop_worker(self, run_id: str, loop: Any) -> None:
        current = threading.current_thread()
        try:
            result = loop.run()
            if isinstance(result, electron_greeting_loop.LoopSummary):
                res_dict = result.to_dict()
            elif isinstance(result, dict):
                res_dict = dict(result)
            else:
                res_dict = {}

            with self._lock:
                stopping_externally = self._terminating.is_set() or run_id in self._stopping_run_ids

            loop_state = str(res_dict.get("state") or ("stopped" if stopping_externally else "completed"))
            stop_reason = str(res_dict.get("stop_reason") or ("manual_stop" if stopping_externally else loop_state))
            pause_reason = res_dict.get("pause_reason")
            active_alert = res_dict.get("active_alert") if isinstance(res_dict.get("active_alert"), dict) else None
            stats_dict = res_dict.get("stats") if isinstance(res_dict.get("stats"), dict) else None

            if stats_dict is not None:
                with self._lock:
                    if self._active_run_id == run_id:
                        self._active_loop_stats = {
                            "viewed": int(stats_dict.get("viewed") or stats_dict.get("judged") or 0),
                            "sent": int(stats_dict.get("sent") or stats_dict.get("greeted") or 0),
                            "skipped": int(stats_dict.get("skipped") or 0),
                            "review": int(stats_dict.get("review") or stats_dict.get("takeover") or 0),
                            "replied": int(stats_dict.get("replied") or 0),
                        }

            if loop_state in ("error", "failed") and not stopping_externally:
                self._personal_notice("runtime_error", run_id)
            if loop_state != "paused" and not self._terminating.is_set():
                notice_reason = stop_reason if stop_reason in {
                    "manual_stop", "target_reached", "max_views_reached", "schedule_disabled",
                    "schedule_window_ended", "schedule_mode_switch", "job_quota_reached",
                    "rate_limited", "login_expired", "human_verification_required", "cards_exhausted", "no_recommend_cards",
                } else ""
                self._personal_notice("finished" if loop_state == "completed" else "stopped",
                                      run_id, reason=notice_reason)
            if stopping_externally:
                return

            if loop_state == "paused":
                with contextlib.closing(self._open_ledger()) as db:
                    if ledger.control_state(db, run_id) == "running":
                        ledger.control(
                            db,
                            argparse.Namespace(run=run_id, action="pause", reason=str(pause_reason or stop_reason or "paused")),
                            emit=False,
                        )
                    step = self._phase_label("paused", str(pause_reason or "") or None)
                    with self._lock:
                        if self._active_run_id == run_id:
                            self._active_step = step
                    summary = self._run_summary(
                        db,
                        run_id,
                        step_override=step,
                        stats_override=stats_dict,
                        state_override="paused",
                        pause_reason_override=str(pause_reason) if pause_reason else None,
                        active_alert_override=active_alert,
                        stage="paused",
                        detail=str(pause_reason or stop_reason),
                    )
                self.emit_event("event.run_state", summary)
                self.log("info", "run", f"run_paused_by_loop run_id={run_id} reason={pause_reason or stop_reason}")
                return

            # Completed or stopped autonomously: finalize ledger and broadcast final summary.
            import run_safety

            with contextlib.closing(self._open_ledger()) as db:
                run_safety.request_stop(db, run_id, stop_reason or "completed")
                row = ledger.run_row(db, run_id)
                sent_val = int(
                    (stats_dict.get("sent") if stats_dict else None)
                    or db.execute("SELECT count(*) FROM candidates WHERE run_id=? AND status='sent'", (run_id,)).fetchone()[0]
                )
                step = self._format_loop_step(
                    "finished",
                    stop_reason,
                    "stopped",
                    None,
                    sent=sent_val,
                    target=int(row["target"]),
                )
                summary = self._run_summary(
                    db,
                    run_id,
                    step_override=step,
                    stats_override=stats_dict,
                    state_override="stopped",
                    stage="finished",
                    detail=stop_reason,
                )
            with self._lock:
                if self._active_run_id == run_id:
                    self._active_run_id = None
                    self._active_step = None
                    self._active_loop_stats = None
                    self._active_loop_config = None
            if stop_reason == "greeting_cap_reached" and loop_state == "completed":
                if self._start_reply_after_greeting(run_id, loop, stop_reason, summary.get("active_seconds", 0)):
                    return
                self.emit_event("event.run_state", summary)
                return
            self.emit_event("event.run_state", summary)
            self.log("info", "run", f"run_finished run_id={run_id} state={loop_state} reason={stop_reason}")
            cfg = getattr(loop, "config", None)
            want_standalone_reply = bool(
                loop_state == "completed" and stop_reason in (
                    "job_quotas_finished", "cards_exhausted", "no_recommend_cards", "target_reached"
                ) and cfg is not None and cfg.auto_reply_enabled
            )
            normal_greeting_completed = (
                loop_state == "completed"
                and stop_reason in (
                    "job_quotas_finished",
                    "target_reached",
                    "max_views_reached",
                    "cards_exhausted",
                    "no_recommend_cards",
                )
            )
            is_guest = bool(
                self.platform_client.is_authenticated
                and not self.platform_client.offline_mode
                and self.platform_client.is_guest
            )
            followup_cfg = self.followup_controller.get_config()
            if (
                normal_greeting_completed
                and not self._terminating.is_set()
                and followup_cfg.get("followup_after_greeting")
                and not is_guest
                and self.anomaly_monitor.active_alert_dict() is None
            ):
                def _after_followup_done(res: dict[str, Any]) -> None:
                    if want_standalone_reply and res.get("state") == "completed":
                        if not self.auto_reply_controller.is_standalone_active_or_stopping():
                            self._start_reply_after_greeting(run_id, loop, stop_reason, res.get("active_seconds", 0))

                self.log("info", "followup", f"greeting_completed_trigger_followup run_id={run_id} reason={stop_reason}")
                with contextlib.suppress(Exception):
                    self.followup_controller.start(
                        trigger="after_greeting",
                        on_finished=_after_followup_done,
                        elapsed_before=summary.get("active_seconds", 0),
                    )
            else:
                if want_standalone_reply and not self.auto_reply_controller.is_standalone_active_or_stopping():
                    self._start_reply_after_greeting(run_id, loop, stop_reason, summary.get("active_seconds", 0))
                with contextlib.suppress(Exception):
                    self.followup_controller.on_hosting_idle_boundary()
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"
            self.log("error", "electron_greeting_loop", f"loop_crashed run_id={run_id} error={err_msg}")
            alert_payload = {
                "severity": "error",
                "code": "loop_runtime_error",
                "title": "自动招呼线程异常退出",
                "detail": llm_client.redact_pii(err_msg),
                "requires_manual_resume": True,
                "play_sound": False,
                "send_toast": True,
                "run_id": run_id,
                "detected_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            self.emit_health_alert(alert_payload)
            self._personal_notice("stopped", run_id)
            try:
                import run_safety

                with contextlib.closing(self._open_ledger()) as db:
                    run_safety.request_stop(db, run_id, f"loop_error:{type(exc).__name__}")
                    summary = self._run_summary(
                        db,
                        run_id,
                        step_override="运行异常（已自动保护终止）",
                        state_override="error",
                        active_alert_override=alert_payload,
                        stage="error",
                        detail=type(exc).__name__,
                    )
                with self._lock:
                    if self._active_run_id == run_id:
                        self._active_run_id = None
                        self._active_step = None
                        self._active_loop_stats = None
                        self._active_loop_config = None
                self.emit_event("event.run_state", summary)
            except Exception:
                pass
        finally:
            with self._lock:
                if self._loop_thread is current:
                    if run_id in self._stopping_run_ids and self._active_run_id == run_id:
                        self._active_run_id = self._active_step = None
                        self._active_loop_stats = self._active_loop_config = None
                    self._stopping_run_ids.discard(run_id)
                    self._loop_thread = None
                    self._active_loop = None
                    self._loop_run_id = None
            self._prune_resume_cache_once_today()

    def _check_stop_boundary(self):
        with self._lock:
            if self._terminating.is_set() or self._stopping_run_ids:
                raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "hosting_stop_pending",
                                             {"message": "上一轮托管正在退出，请稍候再启动。"})

    def _check_reply_stopped(self):
        if self.auto_reply_controller.is_standalone_active_or_stopping() or self.followup_controller.is_running():
            raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "hosting_stop_pending",
                                         {"message": "回复或跟进线程仍在退出，请稍候重试。"})

    def _stop_for_account_change(self):
        with self._lock:
            if self._loop_starting:
                raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "hosting_start_pending")
        self._schedule_stop_current_hosting(reason="account_change")
        self._check_reply_stopped()
        if self.has_active_loop():
            raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "hosting_stop_pending")
        with self._lock:
            self._published_jobs, self._published_jobs_meta, self._published_jobs_date = [], {}, None
            self._schedule_managed_mode, self._schedule_managed_run = None, False

    def _stop_active_loop(
        self,
        run_id: str,
        *,
        reason: str = "manual_stop",
        timeout_seconds: float | None = None,
        manual_elapsed: float | None = None,
    ) -> dict[str, Any]:
        import run_safety

        with self._lock:
            timed_out = False
            self._stopping_run_ids.add(run_id)
            loop = self._active_loop if self._loop_run_id == run_id else None
            thread = self._loop_thread if self._loop_run_id == run_id else None

        with contextlib.suppress(Exception):
            elapsed = loop.active_seconds() if loop and hasattr(loop, "active_seconds") else None
            self._hosting_notices.stopping(run_id, reason, active=manual_elapsed if manual_elapsed is not None else elapsed)
        try:
            with contextlib.closing(self._open_ledger()) as db:
                ledger.control(db, argparse.Namespace(run=run_id, action="stop"), emit=False)
                run_safety.request_stop(db, run_id, reason)

            if loop is not None and hasattr(loop, "request_stop"):
                try:
                    loop.request_stop()
                except Exception:
                    pass

            join_timeout = self._loop_stop_timeout_seconds if timeout_seconds is None else max(0.1, float(timeout_seconds))
            if thread is not None and thread.is_alive() and thread is not threading.current_thread():
                # An explicit termination already acknowledged to the desktop
                # drains on a background thread, never on the RPC reader.
                thread.join(timeout=None if reason == "manual_stop" and self._terminating.is_set() else join_timeout)
                if thread.is_alive():
                    self.log(
                        "warning",
                        "run",
                        f"loop_stop_timeout run_id={run_id} timeout_s={join_timeout}",
                    )
                    timed_out = True
                    raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "hosting_stop_pending",
                                                 {"message": "已请求停止，托管线程仍在退出，暂时禁止启动新任务。"})

            with contextlib.closing(self._open_ledger()) as db:
                summary = self._run_summary(
                    db,
                    run_id,
                    step_override="已安全终止",
                    stage="finished",
                    detail=reason,
                )
        finally:
            with self._lock:
                if not timed_out:
                    self._stopping_run_ids.discard(run_id)
                if not timed_out and self._active_run_id == run_id:
                    self._active_run_id = None
                    self._active_step = None
                    self._active_loop_stats = None
                    self._active_loop_config = None

        self.emit_event("event.run_state", summary)
        if not timed_out:
            self._personal_notice("stopped", run_id)
        self.log("info", "run", f"run_stop run_id={run_id}")
        return summary

    def _run_job_metadata(self, record_owner: str) -> dict[str, Any]:
        with self._lock:
            own_job = record_owner and record_owner == self._active_job_owner
            own_wordbook = record_owner and record_owner == self._active_wordbook_owner
            return {
                "active_job_id": self._active_job_id if own_job else None,
                "active_job_title": self._active_job_title if own_job else None,
                "active_wordbook": dict(self._active_wordbook_info) if own_wordbook and self._active_wordbook_info else None,
            }

    def _idle_run_status(
        self, *, record_owner: str | None = None, include_records: bool = True,
    ) -> dict[str, Any]:
        if record_owner is None:
            _, _, record_owner = self._business_record_access()
        metrics_by_scope = self._safe_compute_metrics_by_scope(record_owner=record_owner if include_records else "")
        job_configs_view = self._build_job_configs_snapshot()
        followup_running = False
        followup_ctrl = getattr(self, "followup_controller", None)
        if followup_ctrl is not None:
            with contextlib.suppress(Exception):
                followup_running = bool(followup_ctrl.is_running())
        reply_only_active = bool(getattr(self, "_reply_only_hosting_active", False)) or followup_running
        reply_ctrl = getattr(self, "auto_reply_controller", None)
        reply_st = reply_ctrl.status(combined_active=False) if (reply_only_active and reply_ctrl is not None) else {}
        standalone_state = str(reply_st.get("standalone_state") or "idle") if reply_only_active else "idle"
        if followup_running:
            eff_state = "running"
            eff_phase = "running"
            eff_step = "回复跟进中"
            eff_mode = "reply_only"
            eff_stats = dict(metrics_by_scope["session"])
            eff_stats.update(sent=eff_stats["greeted"], takeover=eff_stats["review"])
            eff_target = 0
        elif reply_only_active and standalone_state in ("running", "paused"):
            eff_state = standalone_state
            eff_phase = standalone_state
            eff_step = "仅自动回复已暂停" if standalone_state == "paused" else "仅自动回复挂机中"
            eff_mode = "reply_only"
            eff_stats = dict(metrics_by_scope["session"])
            eff_stats.update(
                sent=eff_stats["greeted"],
                takeover=eff_stats["review"],
            )
            eff_target = 0
        else:
            if reply_only_active and standalone_state == "idle":
                self._reply_only_hosting_active = False
            eff_state = "idle"
            eff_phase = "idle"
            eff_step = "待机中"
            eff_mode = "idle"
            eff_stats = {
                "judged": 0,
                "viewed": 0,
                "greeted": 0,
                "replied": metrics_by_scope["session"]["replied"],
                "takeover": metrics_by_scope["session"]["review"],
                "sent": 0,
                "skipped": 0,
                "review": metrics_by_scope["session"]["review"],
                "review_unread": metrics_by_scope["session"]["review"],
                "exchanged": metrics_by_scope["session"]["exchanged"],
                "contact_exchanged": metrics_by_scope["session"].get("contact_exchanged", 0),
                "pending_takeover": metrics_by_scope["session"]["pending_takeover"],
            }
            eff_target = job_configs_view["total_greet_target"] or 25
        pending_receipts = self._pending_receipts_for_current_account()
        return {
            "run_id": None,
            "state": eff_state,
            "phase": eff_phase,
            "hosting_mode": eff_mode,
            "active_seconds": followup_ctrl.active_seconds() if followup_running else reply_st.get("active_seconds", 0),
            "reply_processing": bool(followup_running or reply_st.get("active_candidate_label")),
            **self._run_job_metadata(record_owner if include_records else ""),
            "target_count": eff_target,
            "completed_count": 0,
            "remaining_count": job_configs_view["total_greet_target"],
            "current_step": eff_step,
            "display_revision": self._display_revision,
            "on_secondary_display": self._display_side == "secondary",
            "background_hidden": self._taskbar.background,
            "display_target": self._display_side,
            "pause_reason": None,
            "active_alert": self.anomaly_monitor.active_alert_dict() if getattr(self, "anomaly_monitor", None) else None,
            "pending_receipts": pending_receipts,
            "pending_receipt_count": len(pending_receipts),
            "stats": eff_stats,
            "metrics_by_scope": metrics_by_scope,
            "job_configs": job_configs_view["items"],
            "total_greet_target": job_configs_view["total_greet_target"],
            "records_account": record_owner,
            "recent_outcomes": self._safe_recent_greeting_records(limit=10, record_owner=record_owner) if include_records else [],
            "recent_hr_records_by_scope": (
                self._safe_build_recent_hr_records_by_scope(record_owner=record_owner, limit=10)
                if include_records
                else {"session": [], "today": [], "total": []}
            ),
            "display": self._display_side,
        }

    def _on_reply_subsystem_event(self, method: str, params: dict[str, Any]) -> None:
        self.emit_event(method, params)
        should_push = False
        if method == "event.reply_queue" and isinstance(params, dict):
            st = params.get("stats") if isinstance(params.get("stats"), dict) else {}
            sig = (int(st.get("replied") or 0), int(st.get("handoffs") or 0))
            with self._lock:
                prev = self._last_pushed_reply_sig
                self._last_pushed_reply_sig = sig
            if prev is not None and sig != prev:
                should_push = True
            elif prev is None and (sig[0] > 0 or sig[1] > 0):
                should_push = True
        elif method == "event.followup_progress" and isinstance(params, dict):
            st = params.get("stats") if isinstance(params.get("stats"), dict) else {}
            sig_f = (
                int(st.get("replied_we_unreplied") or 0) + int(st.get("replied_peer_read") or 0),
                int(st.get("handoffs") or 0),
                int(st.get("exchange_succeeded") or 0),
            )
            with self._lock:
                prev_f = self._last_pushed_followup_sig
                self._last_pushed_followup_sig = sig_f
            if prev_f is not None and sig_f != prev_f:
                should_push = True
            elif prev_f is None and any(v > 0 for v in sig_f):
                should_push = True
            if getattr(self, "followup_controller", None) is not None and not self.has_active_loop():
                self._broadcast_live_run_state(stage="followup_progress")
        if should_push:
            self._broadcast_live_run_state(stage="reply_updated")

    def _broadcast_live_run_state(self, *, stage: str = "reply_updated") -> None:
        with contextlib.suppress(Exception):
            with self._lock:
                active_run = self._active_run_id
            if active_run:
                with contextlib.closing(self._open_ledger()) as db:
                    snap = self._run_summary(db, str(active_run), stage=stage)
            else:
                snap = self._idle_run_status()
            self.emit_event("event.run_state", snap)

    def _reply_item_matches_owner(self, item: dict[str, Any], record_owner: str) -> bool:
        if record_owner:
            return self._reply_record_matches_account(item, record_owner)
        return not str(item.get("record_owner") or item.get("account_key") or "").strip()

    def _iter_deduped_sent_replies(self, record_owner: str) -> list[tuple[float, str, dict[str, Any]]]:
        rows: list[tuple[float, str, dict[str, Any]]] = []
        try:
            prefs = self._open_reply_preferences()
            seen: set[str] = set()
            for storage_key in ("sent_replies", "reply_records"):
                history = prefs.data.get(storage_key)
                if not isinstance(history, list):
                    continue
                for idx, row in reversed(list(enumerate(history))):
                    if not isinstance(row, dict) or not self._reply_item_matches_owner(row, record_owner):
                        continue
                    record_id = str(row.get("id") or f"{storage_key}-{idx}")
                    if record_id in seen:
                        continue
                    seen.add(record_id)
                    raw_ts = str(row.get("sent_at") or row.get("timestamp") or "")
                    dt = self._record_timestamp(raw_ts)
                    ts_val = dt.timestamp() if dt is not None else 0.0
                    day_str = dt.date().isoformat() if dt is not None else ""
                    rows.append((ts_val, day_str, row))
        except Exception:
            return []
        return rows

    def _count_sent_replies(
        self,
        *,
        record_owner: str,
        run_id: str | None = None,
        since_ts: float | None = None,
        day: str | None = None,
        session_run_ids: set[str] | None = None,
    ) -> int:
        count = 0
        for ts_val, day_str, row in self._iter_deduped_sent_replies(record_owner):
            if day is not None:
                if day_str == day:
                    count += 1
                continue
            row_run = str(row.get("run_id") or "").strip()
            if run_id and row_run == run_id:
                count += 1
            elif session_run_ids and row_run in session_run_ids:
                count += 1
            elif since_ts is not None and ts_val >= (since_ts - 1.0):
                count += 1
            elif run_id is None and since_ts is None and session_run_ids is None:
                count += 1
        return count

    def _dashboard_exchange_rows(self, owner, history, session_runs, today, *, session_contacts=None):
        """One row per owned chat per scope, including chats with no sent reply."""
        scopes = {"session": [], "today": [], "total": []}
        if not owner:
            return scopes
        kinds = ("wechat", "phone", "resume")
        start = float(getattr(self, "_started_at", 0) or 0) - 1
        aliases = {}
        pending = set()
        def keys(row):
            return [str(row[k]) for k in ("conversation_key", "conversation_id", "candidate_uid") if row.get(k)]

        for row in history:
            ids = keys(row)
            if not ids:
                continue
            for key in ids:
                aliases.setdefault(key, ids[0])
            action = row.get("exchange_action") or {}
            if isinstance(action, dict) and action.get("state") in ("exchange_sent", "exchange_clicked"):
                pending.update((key, action.get("kind")) for key in ids)

        stored = []
        path = getattr(self, "reply_db_path", None)
        if path and Path(path).is_file():
            with contextlib.closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro",
                                                   uri=True, timeout=0.1)) as db:
                db.row_factory = sqlite3.Row
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "conversation_exchanges" in tables:
                    timing = "d.chat_key,d.wechat_at,d.phone_at,d.resume_at" if "dashboard_exchanges" in tables else "NULL AS chat_key"
                    join = "LEFT JOIN dashboard_exchanges d USING(record_owner,conv_key)" if "dashboard_exchanges" in tables else ""
                    stored = [dict(r) for r in db.execute(f"""
                        SELECT e.conv_key,e.candidate_uid,e.candidate_name,e.job_title,e.updated_at,
                               e.wechat_exchanged,e.phone_exchanged,e.resume_exchanged,
                               e.exchanged_wechat IS NOT NULL AS has_wechat,
                               e.exchanged_phone IS NOT NULL AS has_phone,
                               e.exchanged_resume IS NOT NULL AS has_resume,{timing}
                        FROM conversation_exchanges e {join} WHERE e.record_owner=?""", (owner,))]
                # Old ledgers also stored native IDs and archive keys as separate rows.
                if "conversation_messages" in tables and any(not r["chat_key"] and not r["candidate_uid"] for r in stored):
                    for native, chat in db.execute("""
                        SELECT DISTINCT conv_id,conversation_key FROM conversation_messages
                        WHERE record_owner=? AND conv_id<>'' AND conversation_key<>''
                          AND conv_id IN (SELECT conv_key FROM conversation_exchanges
                                          WHERE record_owner=? AND candidate_uid='')""", (owner, owner)):
                        aliases.setdefault(native, chat)

        chats = {}
        tracked = set()
        for row in stored:
            if row["chat_key"]:
                aliases[row["conv_key"]] = row["chat_key"]
                tracked.add(row["chat_key"])
                if row["candidate_uid"]:
                    aliases[row["candidate_uid"]] = row["chat_key"]

        def add(key, row, kind, stamp):
            dt = self._record_timestamp(stamp)
            ts = dt.timestamp() if dt else 0
            item = chats.setdefault(key, {"times": {}, "row": row})
            if ts >= max(item["times"].values(), default=0):
                item["row"] = row
            # The same evidence may be copied into later replies and multiple alias rows.
            if kind not in item["times"] or (ts and ts < item["times"][kind]):
                item["times"][kind] = ts

        for row in stored:
            alias, uid = row["conv_key"], row["candidate_uid"]
            key = row["chat_key"] or aliases.get(alias) or aliases.get(uid) or uid or alias
            if row["chat_key"]:
                for kind in kinds:
                    if row[kind + "_at"]:
                        add(key, row, kind, row[kind + "_at"])
            elif key not in tracked:
                for kind in kinds:
                    if row["has_" + kind] or (row[kind + "_exchanged"] and (key, kind) not in pending):
                        add(key, row, kind, row["updated_at"])

        ledger_keys = set(chats) | tracked
        for row in history:
            ids = keys(row)
            if not ids:
                continue
            key = aliases.get(ids[0], ids[0])
            if key in ledger_keys:
                continue
            for kind in kinds:
                if row.get("exchanged_" + kind) or (row.get(kind + "_exchanged") and (key, kind) not in pending):
                    add(key, row, kind, row.get("sent_at") or row.get("timestamp"))

        cn = timezone(timedelta(hours=8))
        for key, item in chats.items():
            row, times = item["row"], item["times"]
            stamp = max(times.values())
            iso = datetime.fromtimestamp(stamp, cn).isoformat() if stamp else ""
            record = {
                "id": "exchange-" + hashlib.sha256(key.encode()).hexdigest(),
                "conversation_key": key, "candidate_uid": row.get("candidate_uid"),
                "candidate_name": row.get("candidate_name"), "candidate_alias": row.get("candidate_alias"),
                "job_title": row.get("job_title"), "sent_at": iso, "timestamp": iso,
                **{kind + "_exchanged": kind in times for kind in kinds},
            }
            scopes["total"].append(record)
            if any(ts and datetime.fromtimestamp(ts, cn).date().isoformat() == today for ts in times.values()):
                scopes["today"].append(record)
            if (stamp and stamp >= start) or (not stamp and row.get("run_id") in session_runs):
                scopes["session"].append(record)
                # A new resume must not turn an older phone/WeChat into a new contact.
                if session_contacts is not None and any(
                    kind in ("wechat", "phone") and (
                        (ts and ts >= start) or (not ts and row.get("run_id") in session_runs)
                    ) for kind, ts in times.items()
                ):
                    session_contacts.add(row.get("candidate_uid") or key)
        return scopes

    def _count_pending_takeovers(self, record_owner: str) -> tuple[int, int, int]:
        """Return ``(session_count, today_count, total_count)`` of unresolved reply takeovers."""
        if not record_owner and not getattr(self, "reply_db_path", None):
            return 0, 0, 0
        try:
            prefs = self._open_reply_preferences()
            raw = self._read_reply_takeovers(record_owner, preferences=prefs.data) if record_owner else {"handoffs": []}
            handoffs = [r for r in (raw.get("handoffs") or []) if isinstance(r, dict)]
        except Exception:
            return 0, 0, 0
        session_start = float(getattr(self, "_started_at", 0.0) or 0.0)
        today_str = self._records_today()
        cn_tz = timezone(timedelta(hours=8))
        sess_c = today_c = 0
        for h in handoffs:
            ts_raw = h.get("updated") or h.get("created")
            try:
                ts_f = float(ts_raw)
            except (TypeError, ValueError):
                ts_f = 0.0
            if ts_f >= (session_start - 1.0):
                sess_c += 1
            if ts_f > 0:
                if datetime.fromtimestamp(ts_f, tz=cn_tz).date().isoformat() == today_str:
                    today_c += 1
        return sess_c, today_c, len(handoffs)

    @staticmethod
    def _empty_scope_metrics() -> dict[str, int]:
        return {
            "viewed": 0,
            "judged": 0,
            "list_judged": 0,
            "resume_views": 0,
            "electronic_opened": 0,
            "greeted": 0,
            "skipped": 0,
            "review": 0,
            "replied": 0,
            "exchanged": 0,
            "pending_takeover": 0,
        }

    def _safe_compute_metrics_by_scope(self, *, record_owner: str) -> dict[str, dict[str, int]]:
        try:
            with contextlib.closing(self._open_ledger()) as db:
                return self._compute_metrics_by_scope(db, record_owner=record_owner)
        except Exception:
            return {
                "session": self._empty_scope_metrics(),
                "today": self._empty_scope_metrics(),
                "total": self._empty_scope_metrics(),
            }

    _LIST_ONLY_SKIP_REASONS = frozenset({
        "already_greeted",
        "already_viewed",
        "list_veto",
        "list_prefilter_miss",
        "list_filter_age",
        "list_filter_salary",
        "list_filter_gender",
        "resume_overlay_not_opened",
        "resume_open_target_unavailable",
        "resume_open_dispatch_failed",
        "resume_overlay_open_timeout",
        "resume_card_reacquire_unverified",
    })

    @classmethod
    def _resume_view_counted(cls, decision, opened, evidence):
        if not int(opened or 0):
            return False
        if decision == "skipped" and isinstance(evidence, str) and evidence.strip().startswith("{"):
            try:
                reason = json.loads(evidence).get("reason_code")
                return str(reason or "").strip() not in cls._LIST_ONLY_SKIP_REASONS
            except ValueError:
                pass
        return True

    def _dashboard_session_filter(self):
        # "本次" spans the whole process lifetime, including runs that already finished.
        runs = set(self._session_run_ids)
        if self._active_run_id:
            runs.add(self._active_run_id)
        start = self._started_at - 1.0

        def matches(run, stamp):
            dt = self._record_timestamp(str(stamp or ""))
            return str(run or "") in runs or (dt is not None and dt.timestamp() >= start)
        return matches

    def _dashboard_greeting_source(self, db, source, metric, scope, cleared):
        # Use the same ownership and NOT EXISTS rules as _compute_metrics_by_scope.
        # A candidate being evaluated counts as judged before their assessment is stored.
        has_progress = db.execute("""
            SELECT COUNT(*) FROM sqlite_master WHERE type='table'
            AND name IN ('assessments', 'candidate_progress')
        """).fetchone()[0] == 2
        if has_progress and metric in ("judged", "viewed"):
            source += """
                UNION ALL
                SELECT cp.run_id, cp.candidate_hash, '', COALESCE(cp.electronic_opened_at, cp.started_at),
                       cp.started_at, NULL, NULL, 'pending', NULL, NULL, NULL, NULL, ri.position,
                       NULL, NULL, cp.ordinal, gro.owner, cp.electronic_opened_at IS NOT NULL
                FROM candidate_progress cp JOIN greeting_record_owners gro
                  ON gro.run_id = cp.run_id AND gro.record_key = ''
                LEFT JOIN run_identity ri ON ri.run_id = cp.run_id
                WHERE NOT EXISTS (SELECT 1 FROM assessments a
                    WHERE a.run_id = cp.run_id AND a.candidate_hash = cp.candidate_hash)
            """
        conditions = []
        if metric == "viewed":
            db.create_function("dashboard_view", 3, self._resume_view_counted)
            conditions.append("dashboard_view(decision, electronic_opened, electronic_evidence)")
        elif metric == "review" and cleared > 0:
            def unread(raw):
                dt = self._record_timestamp(str(raw or ""))
                return dt is not None and dt.timestamp() > cleared
            db.create_function("dashboard_unread", 1, unread)
            conditions.append("dashboard_unread(assessed_at)")
        if scope == "recent":
            db.create_function("dashboard_session", 2, self._dashboard_session_filter())
            conditions.append("dashboard_session(run_id, assessed_at)")
        if conditions:
            return f"SELECT * FROM ({source}) WHERE " + " AND ".join(conditions)
        return source

    def _compute_metrics_by_scope(
        self,
        db: sqlite3.Connection,
        *,
        record_owner: str,
        current_run_id: str | None = None,
        current_run_counts: dict[str, int] | None = None,
    ) -> dict[str, dict[str, int]]:
        today_str = self._records_today()
        session_runs = set(getattr(self, "_session_run_ids", set()) or set())
        if current_run_id:
            session_runs.add(str(current_run_id))
        session_start = float(getattr(self, "_started_at", 0.0) or 0.0)
        tk_sess, tk_today, tk_total = self._count_pending_takeovers(record_owner)
        review_cleared_at = self._greeting_review_cleared_at(record_owner)

        scopes: dict[str, dict[str, int]] = {
            "session": {**self._empty_scope_metrics(), "pending_takeover": tk_sess},
            "today": {**self._empty_scope_metrics(), "pending_takeover": tk_today},
            "total": {**self._empty_scope_metrics(), "pending_takeover": tk_total},
        }
        replies = self._iter_deduped_sent_replies(record_owner)
        scopes["session"]["replied"] = sum(
            str(row.get("run_id") or "").strip() in session_runs or ts >= session_start - 1
            for ts, _, row in replies)
        scopes["today"]["replied"] = sum(day == today_str for _, day, _ in replies)
        scopes["total"]["replied"] = len(replies)
        with contextlib.suppress(sqlite3.Error, OSError, ValueError):
            contacts = set()
            exchanges = self._dashboard_exchange_rows(
                record_owner, [r for _, _, r in replies], session_runs, today_str,
                session_contacts=contacts,
            )
            scopes["session"]["contact_exchanged"] = len(contacts)
            for scope, items in exchanges.items():
                scopes[scope]["exchanged"] = len(items)

        tables = {
            r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        has_owners = "greeting_record_owners" in tables
        db_run_counts = {"judged": 0, "viewed": 0, "greeted": 0, "skipped": 0, "review": 0}
        if "assessments" in tables and (not has_owners or record_owner or current_run_id):
            db.create_function("record_business_date", 1, self._timestamp_to_cn_date)
            source = self._greeting_record_source(db)
            if record_owner and has_owners:
                owner_clause = "WHERE record_owner = ? AND record_owner <> ''"
                owner_args: tuple[Any, ...] = (record_owner,)
            elif current_run_id:
                owner_clause = "WHERE run_id = ?"
                owner_args = (current_run_id,)
            else:
                owner_clause = "WHERE 0"
                owner_args = ()
            for r_run, r_dec, r_at, r_elec_opened, r_ev in db.execute(
                f"SELECT run_id, decision, assessed_at, electronic_opened, electronic_evidence FROM ({source}) {owner_clause}",
                owner_args,
            ):
                dec = str(r_dec or "review")
                bucket = "greeted" if dec == "sent" else ("skipped" if dec == "skipped" else ("review" if dec == "review" else ""))
                day_val = self._timestamp_to_cn_date(str(r_at or ""))
                dt_obj = self._record_timestamp(str(r_at or ""))
                r_run_s = str(r_run or "")
                in_session = (r_run_s in session_runs) or (
                    dt_obj is not None and dt_obj.timestamp() >= (session_start - 1.0)
                )
                is_resume_opened = self._resume_view_counted(dec, r_elec_opened, r_ev)
                rev_counted = bucket == "review" and (
                    review_cleared_at <= 0.0 or (dt_obj is not None and dt_obj.timestamp() > review_cleared_at)
                )
                if current_run_id and r_run_s == str(current_run_id):
                    db_run_counts["judged"] += 1
                    if is_resume_opened:
                        db_run_counts["viewed"] += 1
                    if bucket == "review":
                        if rev_counted:
                            db_run_counts["review"] += 1
                    elif bucket:
                        db_run_counts[bucket] += 1
                for sc_name, matched in (("total", True), ("today", day_val == today_str), ("session", in_session)):
                    if not matched:
                        continue
                    scopes[sc_name]["judged"] += 1
                    if is_resume_opened:
                        scopes[sc_name]["viewed"] += 1
                    if bucket == "review":
                        if rev_counted:
                            scopes[sc_name]["review"] += 1
                    elif bucket:
                        scopes[sc_name][bucket] += 1

            # Include unfinalized in-flight or mid-resume-stopped rows from `candidate_progress`
            # (strictly `NOT EXISTS` in `assessments` so committing an assessment produces zero +2 / -1 bounce).
            if "candidate_progress" in tables:
                if record_owner and has_owners:
                    prog_sql = """
                        SELECT cp.run_id, cp.started_at, cp.electronic_opened_at
                        FROM candidate_progress cp
                        WHERE EXISTS (
                            SELECT 1 FROM greeting_record_owners gro
                            WHERE gro.run_id = cp.run_id AND gro.record_key = '' AND gro.owner = ? AND gro.owner <> ''
                        )
                        AND NOT EXISTS (
                            SELECT 1 FROM assessments a
                            WHERE a.run_id = cp.run_id AND a.candidate_hash = cp.candidate_hash
                        )
                    """
                    prog_args: tuple[Any, ...] = (record_owner,)
                elif current_run_id:
                    prog_sql = """
                        SELECT cp.run_id, cp.started_at, cp.electronic_opened_at
                        FROM candidate_progress cp
                        WHERE cp.run_id = ?
                        AND NOT EXISTS (
                            SELECT 1 FROM assessments a
                            WHERE a.run_id = cp.run_id AND a.candidate_hash = cp.candidate_hash
                        )
                    """
                    prog_args = (current_run_id,)
                else:
                    prog_sql = ""
                    prog_args = ()
                if prog_sql:
                    for cp_run, cp_started, cp_opened in db.execute(prog_sql, prog_args):
                        cp_run_s = str(cp_run or "")
                        ts_ref = str(cp_opened or cp_started or "")
                        day_val = self._timestamp_to_cn_date(ts_ref)
                        if not day_val and current_run_id and cp_run_s == str(current_run_id):
                            day_val = today_str
                        dt_cp = self._record_timestamp(ts_ref)
                        in_session = (cp_run_s in session_runs) or (
                            dt_cp is not None and dt_cp.timestamp() >= (session_start - 1.0)
                        )
                        opened_flag = bool(cp_opened)
                        if current_run_id and cp_run_s == str(current_run_id):
                            db_run_counts["judged"] += 1
                            if opened_flag:
                                db_run_counts["viewed"] += 1
                        for sc_name, matched in (("total", True), ("today", day_val == today_str), ("session", in_session)):
                            if not matched:
                                continue
                            scopes[sc_name]["judged"] += 1
                            if opened_flag:
                                scopes[sc_name]["viewed"] += 1
        elif "candidates" in tables and current_run_id:
            progress_total = 0
            progress_opened = 0
            if "candidate_progress" in tables:
                prog_row = db.execute(
                    "SELECT COUNT(*) AS total_c, COUNT(electronic_opened_at) AS opened_c FROM candidate_progress WHERE run_id=?",
                    (current_run_id,),
                ).fetchone()
                if prog_row is not None:
                    progress_total = int(prog_row[0] or 0)
                    progress_opened = int(prog_row[1] or 0)
            cand_total = 0
            for r_status, r_upd in db.execute(
                "SELECT status, updated_at FROM candidates WHERE run_id=?", (current_run_id,),
            ):
                st_s = str(r_status or "")
                cand_total += 1
                bucket = "greeted" if st_s == "sent" else ("skipped" if st_s == "skipped" else ("review" if st_s == "review" else ""))
                dt_c = self._record_timestamp(str(r_upd or ""))
                rev_c = bucket == "review" and (
                    review_cleared_at <= 0.0 or (dt_c is not None and dt_c.timestamp() > review_cleared_at)
                )
                db_run_counts["judged"] += 1
                if bucket == "review":
                    if rev_c:
                        db_run_counts["review"] += 1
                elif bucket:
                    db_run_counts[bucket] += 1
                for sc_name in ("session", "today", "total"):
                    scopes[sc_name]["judged"] += 1
                    if bucket == "review":
                        if rev_c:
                            scopes[sc_name]["review"] += 1
                    elif bucket:
                        scopes[sc_name][bucket] += 1
            eff_judged = max(db_run_counts["judged"], progress_total)
            eff_viewed = progress_opened if progress_total > 0 else cand_total
            db_run_counts["judged"] = eff_judged
            db_run_counts["viewed"] = eff_viewed
            for sc_name in ("session", "today", "total"):
                scopes[sc_name]["judged"] = eff_judged
                scopes[sc_name]["viewed"] = eff_viewed

        if isinstance(current_run_counts, dict):
            c_view = int(current_run_counts.get("viewed") or 0)
            c_sent = int(current_run_counts.get("greeted") or 0)
            c_skip = int(current_run_counts.get("skipped") or 0)
            c_rev = int(current_run_counts.get("review") or 0)
            c_judged = max(
                int(current_run_counts.get("judged") or 0),
                c_view,
                c_sent + c_skip + c_rev,
            )
            c_rep = int(current_run_counts.get("replied") or 0)
            d_judged = max(0, c_judged - db_run_counts["judged"])
            d_viewed = max(0, c_view - db_run_counts["viewed"])
            d_sent = max(0, c_sent - db_run_counts["greeted"])
            d_skip = max(0, c_skip - db_run_counts["skipped"])
            d_rev = max(0, c_rev - db_run_counts["review"])
            for sc_name in ("session", "today", "total"):
                scopes[sc_name]["judged"] += d_judged
                scopes[sc_name]["viewed"] += d_viewed
                scopes[sc_name]["greeted"] += d_sent
                scopes[sc_name]["skipped"] += d_skip
                scopes[sc_name]["review"] += d_rev
                scopes[sc_name]["replied"] = max(scopes[sc_name]["replied"], c_rep)
        for sc_name in ("session", "today", "total"):
            scopes[sc_name]["judged"] = max(scopes[sc_name]["judged"], scopes[sc_name]["viewed"])
            scopes[sc_name]["list_judged"] = scopes[sc_name]["judged"]
            scopes[sc_name]["resume_views"] = scopes[sc_name]["viewed"]
            scopes[sc_name]["electronic_opened"] = scopes[sc_name]["viewed"]
        return scopes

    def _quota_account(self) -> str:
        client = self.platform_client
        if client.offline_mode:
            return account_key("", None)
        if client.is_authenticated:
            return account_key(client.base_url, client.user)
        raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "quota_account_unavailable")

    def _quota_mapping(self, ref: str, title: str) -> dict[str, Any]:
        active = self.platform_client.active_mapping or {}
        if ref == f"cloud:{active.get('job_id')}" and title == active.get("boss_published_title"):
            return active
        matches = [
            mapping for mapping in self.platform_client.daily_mappings_list()
            if ref == f"cloud:{mapping.get('job_id')}" and title == mapping.get("boss_published_title")
        ]
        if len(matches) != 1 or not title:
            raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "quota_job_mapping_unavailable")
        return matches[0]

    def _quota_job(self, account: str, ref: str, title: str) -> str:
        if not ref.startswith("cloud:"):
            if not self.platform_client.offline_mode:
                raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "quota_job_mapping_unavailable")
            return str(self.provider.get_job(ref)["project_id"])
        mapping = self._quota_mapping(ref, title)
        with self._lock:
            published = [job for job in self._published_jobs if title in self._published_job_titles(job)]
        if len(published) > 1:
            raise protocol.ProtocolError(protocol.CONFLICT, "ambiguous_boss_job_title")
        native_id = published[0].get("boss_job_id") if published else None
        label = str(mapping.get("boss_account_label") or "")
        alias = hashlib.sha256(json.dumps([label, ref, title], ensure_ascii=False).encode()).hexdigest()
        publication = (
            hashlib.sha256(json.dumps([label, str(native_id)], ensure_ascii=False).encode()).hexdigest()
            if native_id else None
        )
        return self.greeting_quotas.job_key(account, alias, publication)

    def _quota_scope_from_params(self, params: dict[str, Any]) -> tuple[str, str]:
        self._assert_not_guest_for_reply()
        account = self._quota_account()
        return account, self._quota_job(
            account, str(params.get("job_id") or ""), str(params.get("boss_published_title") or ""),
        )

    def _rpc_greeting_quota(self, params: dict[str, Any]) -> dict[str, Any]:
        account, job = self._quota_scope_from_params(params)
        return self.greeting_quotas.snapshot(account, job)

    def _rpc_set_greeting_quota(self, params: dict[str, Any]) -> dict[str, Any]:
        account, job = self._quota_scope_from_params(params)
        return self.greeting_quotas.set_target(account, job, params.get("target"))

    def _resolve_pending_receipt_job_titles(self, account: str) -> dict[str, str]:
        """Best-effort read-only mapping from quota job keys to clean HR-facing job titles."""
        titles: dict[str, str] = {}
        try:
            with contextlib.suppress(Exception):
                catalog = self.provider.list_jobs()
                for item in (catalog.get("jobs") or []):
                    pid = str(item.get("project_id") or "").strip()
                    pos = str(item.get("position") or item.get("display_name") or "").strip()
                    if pid and pos:
                        titles[pid] = pos
            alias_to_title: dict[str, str] = {}
            mappings: list[dict[str, Any]] = []
            with contextlib.suppress(Exception):
                mappings.extend(self.platform_client.daily_mappings_list() or [])
            active_map = getattr(self.platform_client, "active_mapping", None)
            if isinstance(active_map, dict):
                mappings.append(active_map)
            with self._lock:
                published_snapshot = list(self._published_jobs)
            for item in mappings:
                if not isinstance(item, dict) or item.get("job_id") is None:
                    continue
                ref = f"cloud:{item.get('job_id')}"
                title = str(item.get("boss_published_title") or item.get("job_title") or "").strip()
                if not title:
                    continue
                label = str(item.get("boss_account_label") or "")
                alias = hashlib.sha256(json.dumps([label, ref, title], ensure_ascii=False).encode()).hexdigest()
                alias_to_title[alias] = title
                titles[alias] = title
                matched_pub = [job for job in published_snapshot if title in self._published_job_titles(job)]
                if len(matched_pub) == 1 and matched_pub[0].get("boss_job_id"):
                    pub_key = hashlib.sha256(
                        json.dumps([label, str(matched_pub[0]["boss_job_id"])], ensure_ascii=False).encode()
                    ).hexdigest()
                    titles[pub_key] = title
            if alias_to_title and self.greeting_quotas.path.exists():
                with contextlib.closing(sqlite3.connect(self.greeting_quotas.path)) as db:
                    for alias_key, job_key in db.execute(
                        "SELECT alias, job FROM job_aliases WHERE account=?",
                        (account,),
                    ).fetchall():
                        if alias_key in alias_to_title and job_key not in titles:
                            titles[str(job_key)] = alias_to_title[str(alias_key)]
        except Exception:
            pass
        return titles

    def _pending_receipts_for_current_account(self) -> list[dict[str, Any]]:
        """Return HR-facing summaries of pending greeting receipts for the active account."""
        quotas_store = getattr(self, "greeting_quotas", None)
        if quotas_store is None:
            return []
        try:
            account = self._quota_account()
        except Exception:
            return []
        try:
            rows = quotas_store.list_pending(account)
        except Exception:
            return []
        if not rows:
            return []
        job_titles = self._resolve_pending_receipt_job_titles(account)
        summaries: list[dict[str, Any]] = []
        for row in rows:
            opened_at = str(row.get("opened_at") or "")
            opened_time = ""
            if opened_at:
                with contextlib.suppress(ValueError):
                    opened_time = datetime.fromisoformat(opened_at).strftime("%H:%M")
            job_title = job_titles.get(str(row.get("job") or "")) or None
            summaries.append(
                {
                    "token": str(row.get("token") or ""),
                    "day": str(row.get("day") or ""),
                    "opened_at": opened_at,
                    "opened_time": opened_time,
                    "job_title": job_title,
                }
            )
        return summaries

    def _clear_pending_receipt_pause_state(self, *, clear_pause_reason: bool = True) -> dict[str, Any]:
        """Clear paused greeting_receipt_pending state when no pending receipts remain and push event.run_state."""
        with self._lock:
            run_id = self._active_run_id
        if run_id:
            with contextlib.closing(self._open_ledger()) as db:
                if clear_pause_reason:
                    with contextlib.suppress(Exception):
                        if (
                            ledger.control_state(db, str(run_id)) == "paused"
                            and ledger.pause_reason(db, str(run_id)) == "greeting_receipt_pending"
                        ):
                            db.execute(
                                "UPDATE run_control SET pause_reason=NULL, updated_at=? WHERE run_id=? AND state='paused' AND pause_reason='greeting_receipt_pending'",
                                (ledger.iso(ledger.now()), str(run_id)),
                            )
                            with self._lock:
                                if self._active_run_id == run_id:
                                    self._active_step = "打招呼结果已确认，可继续托管"
                summary = self._run_summary(db, str(run_id))
            self.emit_event("event.run_state", summary)
            return summary
        summary = self._idle_run_status()
        self.emit_event("event.run_state", summary)
        return summary

    def _rpc_run_pending_receipts(self, _params: dict[str, Any]) -> dict[str, Any]:
        pending = self._pending_receipts_for_current_account()
        return {
            "ok": True,
            "pending_receipts": pending,
            "pending_count": len(pending),
        }

    def _rpc_run_resolve_pending_receipt(self, params: dict[str, Any]) -> dict[str, Any]:
        self._assert_not_guest_for_reply()
        raw_resolution = str(params.get("resolution") or params.get("result") or "").strip().lower()
        if raw_resolution == "sent":
            db_status = "sent"
            norm_resolution = "sent"
        elif raw_resolution in ("not_sent", "not-sent"):
            db_status = "not-sent"
            norm_resolution = "not_sent"
        else:
            raise protocol.ProtocolError(protocol.INVALID_PARAMS, "invalid_pending_receipt_resolution")
        token = str(params.get("token") or params.get("attempt") or "").strip() or None
        if not self._boss_ui_lock.acquire(blocking=False):
            raise protocol.ProtocolError(protocol.CONFLICT, "greeting_attempt_in_progress")
        try:
            account = self._quota_account()
            if not token and len(self.greeting_quotas.list_pending(account)) > 1:
                raise protocol.ProtocolError(protocol.INVALID_PARAMS, "greeting_receipt_token_required")
            resolved = self.greeting_quotas.resolve_pending(account, db_status, token=token)
        finally:
            self._boss_ui_lock.release()
        remaining = self._pending_receipts_for_current_account()
        run_status = self._clear_pending_receipt_pause_state(clear_pause_reason=(len(remaining) == 0))
        self.log(
            "info",
            "run",
            f"pending_receipt_resolved resolution={norm_resolution} resolved_count={resolved['resolved_count']} pending_count={len(remaining)}",
        )
        return {
            "ok": True,
            "resolution": norm_resolution,
            "resolved_tokens": resolved["resolved_tokens"],
            "resolved_count": resolved["resolved_count"],
            "pending_receipts": remaining,
            "pending_count": len(remaining),
            "run_status": run_status,
        }

    def _rpc_resolve_greeting_receipt(self, params: dict[str, Any]) -> dict[str, Any]:
        self._assert_not_guest_for_reply()
        if not self._boss_ui_lock.acquire(blocking=False):
            raise protocol.ProtocolError(protocol.CONFLICT, "greeting_attempt_in_progress")
        try:
            self.greeting_quotas.resolve(
                self._quota_account(), str(params.get("attempt") or ""), str(params.get("result") or ""),
            )
        finally:
            self._boss_ui_lock.release()
        remaining = self._pending_receipts_for_current_account()
        self._clear_pending_receipt_pause_state(clear_pause_reason=(len(remaining) == 0))
        return {"ok": True, "pending_count": len(remaining)}

    def _available_job_actions(self, row):
        client = getattr(self, "platform_client", None)
        if isinstance(client, platform_mod.PlatformClient):
            return client.apply_job_readiness(row)
        return platform_mod.gate_job_actions(dict(row))

    def _selected_hosting_jobs(self, submitted=None):
        """Restrict rotation to this run's rows. History can supply bindings, never membership."""
        with self._lock:
            meta = dict(self._published_jobs_meta or {})
            fresh = self._published_jobs_date in (None, platform_mod._china_today_iso())
            published = list(self._published_jobs) if fresh and meta.get("ok") is not False else []
        label = str(meta.get("account_label") or "").strip()
        expected_id = str(meta.get("boss_account_id") or "").strip()
        if expected_id:
            observed_id = self._native_record_account()
            if observed_id and observed_id != expected_id:
                raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "boss_account_changed",
                                             {"message": "BOSS 账号已切换，请重新拉取岗位后再启动托管。"})
        active = [row for row in published if row.get("status", "active") == "active"]
        if submitted is None:
            # Scheduled starts have no UI payload. Intersect saved selections with
            # the current account's open list, even if the snapshot fell back to history.
            submitted = self._build_job_configs_snapshot()["items"] if active else []
            allow_manual = False
        else:
            allow_manual = True
        selected = []
        excluded = {"invalid": 0, "account": 0, "manual": 0, "unmatched": 0, "ambiguous": 0}
        for row in submitted:
            if not isinstance(row, dict):
                excluded["invalid"] += 1
                continue
            title = str(row.get("boss_published_title") or row.get("title") or "").strip()
            key = str(row.get("boss_job_key") or "").strip()
            native = str(row.get("boss_job_id") or "").strip()
            owner = str(row.get("boss_account_label") or "").strip()
            if not title or not self._job_owner_matches(label, owner):
                excluded["account" if title else "invalid"] += 1
                continue
            if key.startswith("manual:"):
                if not allow_manual or native:
                    excluded["manual"] += 1
                    continue
            else:
                matches = [
                    job for job in active
                    if (not native or native == str(job.get("boss_job_id") or ""))
                    and (title in self._published_job_titles(job)
                         or (allow_manual and key and key == job.get("key")))
                ]
                if len(matches) != 1:
                    excluded["ambiguous" if matches else "unmatched"] += 1
                    continue
            cid = row.get("cloud_job_id") if row.get("cloud_job_id") is not None else row.get("job_id")
            selected.append(self._available_job_actions({
                **row, "boss_published_title": title, "cloud_job_id": cid,
                "auto_reply": row.get("auto_reply", row.get("reply_enabled", False)),
            }))
        if not selected and excluded["account"] and not allow_manual:
            raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "boss_account_changed")
        if len(selected) != len(submitted):
            self.log("info", "run", f"岗位核对：本次保留 {len(selected)} 岗，排除 {len(submitted) - len(selected)} 个失效或不匹配的配置 "
                     f"open_jobs={len(active)} excluded={excluded}")
        return selected

    def _quota_rotation_jobs(self, account, job, boss_title, *, selected=None, scheduled=False):
        ref = str(job["project_id"])
        primary = self._quota_job(account, ref, boss_title)
        cloud = ref.startswith("cloud:")
        mapping = self._quota_mapping(ref, boss_title) if cloud else {"boss_published_title": boss_title}
        jobs = [(primary, Path(job["profile"]), mapping)]
        seen = {primary}
        if cloud:
            if selected is None:
                selected = self._selected_hosting_jobs()
            for row in selected:
                title = row["boss_published_title"]
                cid = row.get("cloud_job_id")
                if (not row.get("auto_greet") or row.get("wordbook_ready") is False
                        or cid is None or title == boss_title):
                    continue
                try:
                    item = self._quota_mapping(f"cloud:{cid}", title)
                except protocol.ProtocolError:
                    continue
                if item.get("boss_account_label") != mapping.get("boss_account_label"):
                    continue
                if not item.get("auto_greet"):
                    continue
                try:
                    key = self._quota_job(account, f"cloud:{item.get('job_id')}", title)
                except protocol.ProtocolError:
                    continue
                if key in seen:
                    continue
                profile = None
                if self.greeting_quotas.snapshot(account, key)["remaining"]:
                    try:
                        profile = self._load_quota_profile(item, scheduled=True) if scheduled else self._load_quota_profile(item)
                    except platform_mod.PlatformClientError as exc:
                        if exc.code not in ("wordbook_not_found", "wordbook_empty"):
                            raise
                        self.log("warning", "run", "轮换岗位词库未就绪，已跳过该岗位的自动招呼")
                        continue
                jobs.append((key, profile, item))
                seen.add(key)
        else:
            catalog = self.provider.list_jobs()
            for item in catalog.get("jobs", []):
                key = str(item["project_id"])
                if key in seen:
                    continue
                title = str(item["position"])
                if sum(entry.get("position") == title for entry in catalog["jobs"]) != 1:
                    continue
                jobs.append((key, Path(item["profile"]), {"boss_published_title": title}))
                seen.add(key)
        return tuple(jobs)

    def _startup_wordbook(self, scheduled, **kwargs):
        if not scheduled:
            return self.platform_client.fetch_effective_wordbook_markdown(**kwargs)
        started = time.monotonic()
        try:
            return self.platform_client.fetch_effective_wordbook_markdown(startup=True, **kwargs)
        finally:
            self.log("info", "schedule", f"wordbook_ms={int(1000 * (time.monotonic() - started))}")

    def _load_quota_profile(self, mapping: dict[str, Any], *, scheduled=False) -> Path:
        wb = self._startup_wordbook(scheduled,
            job_id=mapping["job_id"], wordbook_id=mapping.get("wordbook_id"), ensure_hr_format=True,
        )
        return Path(wb["cache_path"])

    def _rpc_run_recent_outcome_names(self, params: dict[str, Any]) -> dict[str, str]:
        ids = params.get("ids")
        if not isinstance(ids, list):
            return {}
        store, owner, account_key = self._business_record_access()
        if not store or not account_key:
            return {}
        run_id = getattr(self, "_active_run_id", None)
        if params.get("records_account", account_key) != account_key or params.get("run_id", run_id) != run_id:
            return {}
        ambiguous_ids = set()
        with contextlib.closing(self._open_ledger()) as db:
            recent = self._query_greeting_records(db, run_id=run_id, limit=3, record_owner=account_key,
                                                  business_names=True, ambiguous_ids=ambiguous_ids)
        allowed = {item["id"]: item for item in recent if item["id"] not in ambiguous_ids}
        names = {}
        with candidate_name_reader(store, owner, account_key) as reader:
            for key in ids[:3]:
                if not (isinstance(key, str) and key in allowed):
                    continue
                rec_item = allowed[key]
                resolved_name = ""
                has_store_obs = False
                if reader:
                    resolved_name = reader.resolve(
                        key,
                        source_name=rec_item["candidate_name"],
                        alias=rec_item["candidate_alias"],
                    )[0]
                    with contextlib.suppress(Exception):
                        has_store_obs = reader._observation(key) is not None
                if not resolved_name and not has_store_obs:
                    # Preserve exact BOSS display names (full names, 王先生, 张*) when no conflicting store observation exists.
                    raw_cand = str(rec_item.get("candidate_name") or "").strip()
                    if raw_cand and not raw_cand.startswith(("候选人#", "历史记录#", "姓名未", "未知")):
                        resolved_name = raw_cand
                if resolved_name:
                    names[key] = resolved_name
        if run_id != getattr(self, "_active_run_id", None) or not self._record_account_is_current(owner, account_key):
            return {}
        return names

    def _candidate_name_access(self):
        client = self.platform_client
        scope = getattr(client, "candidate_name_scope", None)
        return getattr(client, "candidate_names", None), scope() if scope else ""

    def _observe_native_record_account(self) -> str:
        read = getattr(self.boss, "read_current_native_account_id", None) or self.boss.read_bound_native_account_id
        return str(read() or "").strip()

    def _native_record_account(self) -> str:
        with contextlib.suppress(Exception):
            return self._observe_native_record_account()
        return ""

    def _read_record_identity(self, *, wait_for_probe: bool = False, daily_check: bool = False) -> str:
        # UIA's discovery deadline cannot interrupt a blocked provider call.
        # Keep at most one probe alive and require a new observation for every check.
        unavailable = protocol.ProtocolError(protocol.INTERNAL_ERROR, "records_identity_unavailable")
        deadline = time.monotonic() + self._record_identity_timeout_seconds
        done = threading.Event()
        while True:
            with self._record_identity_probe_state_lock:
                if time.monotonic() >= deadline:
                    raise unavailable
                if self._record_identity_probe.acquire(blocking=False):
                    self._record_identity_pending = (done, deadline)
                    break
                pending = self._record_identity_pending
            if not wait_for_probe or pending is None:
                raise unavailable
            # Wait only for the slot. The pending probe's result belongs to its caller.
            pending_done, pending_deadline = pending
            remaining = min(deadline, pending_deadline) - time.monotonic()
            if not pending_done.wait(remaining):
                raise unavailable
        account = None
        login_required = False

        def finish():
            with self._record_identity_probe_state_lock:
                self._record_identity_pending = None
                self._record_identity_probe.release()
                done.set()

        def read():
            nonlocal account, login_required
            try:
                if daily_check and isinstance(self.boss, BossElectronAdapter):
                    account = self.boss.read_current_native_account_id(daily_check=True)
                else:
                    account = self._observe_native_record_account()
            except NativeLoginRequired:
                login_required = True
            except Exception:
                pass
            finally:
                finish()

        try:
            threading.Thread(target=read, name="records-identity", daemon=True).start()
        except Exception:
            finish()
            raise
        if not done.wait(deadline - time.monotonic()) or time.monotonic() >= deadline:
            raise unavailable
        if login_required:
            raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "records_boss_login_required")
        if account is None:
            raise unavailable
        return account

    @staticmethod
    def _platform_record_owner_key(owner: str) -> str:
        return chat_archive_keys(owner, "", "")[0] if owner else ""

    def _business_record_access(self, *, strict=False, require_native=False):
        store, owner = self._candidate_name_access()
        if (strict or require_native) and not owner:
            raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "records_platform_unavailable")
        if not owner:
            return store, "", ""
        if owner != self._candidate_name_access()[1]:
            if strict or require_native:
                raise protocol.ProtocolError(protocol.CONFLICT, "records_identity_changed")
            return store, "", ""
        return store, owner, self._platform_record_owner_key(owner)

    def _record_account_is_current(self, owner, account_key, *, strict=False):
        return (owner, account_key) == self._business_record_access(strict=strict, require_native=strict)[1:]

    def _rpc_records_account(self, _params):
        return self._business_record_access()[2]

    def _observe_greeting_name(self, owner, run_id, candidate_id, name, account, geek_id):
        store, current_owner = self._candidate_name_access()
        if store and owner and owner == current_owner:
            digest = hashlib.sha256(f"{run_id}\x00{candidate_id}".encode()).hexdigest()
            store.observe(
                owner,
                f"{run_id}:{digest[:12]}",
                name,
                account=account,
                geek_id=geek_id,
                account_key="" if account else self._platform_record_owner_key(owner),
            )

    def _rpc_run_status(self, params: dict[str, Any]) -> dict[str, Any]:
        run_id = params.get("run_id") or self._active_run_id
        if not run_id:
            result = self._idle_run_status()
        else:
            with contextlib.closing(self._open_ledger()) as db:
                result = self._run_summary(db, str(run_id))
        if self._terminating.is_set():
            result.update(phase="stopping", current_step="正在终止托管")
        elif self._termination_error:
            result.update(code="termination_failed")
        if params.get("include_health"):
            loop = getattr(self, "_active_loop", None)
            reply = self.auto_reply_controller
            samples = getattr(loop, "_health_samples", ())
            stage, started = getattr(loop, "_health_stage", ("", 0.))
            if getattr(reply, "_active_candidate_label", None):
                stage, started = reply._health_stage
            attempts, confirmed = reply._health_attempts, reply._health_success
            result["health"] = {
                "average": round(sum(samples) / len(samples) / 1000, 1) if samples else None,
                "rate": round(100 * confirmed / attempts, 1) if attempts else None,
                "pending": reply._health_pending,
                "errors": max(0, attempts - confirmed),
                "stage": stage,
                "seconds": max(0, int(time.monotonic() - started)) if stage else 0,
            }
        return result

    def _is_combined_reply_active(self) -> bool:
        with self._lock:
            cfg = self._active_loop_config
            thread = self._loop_thread
            return bool(cfg is not None and cfg.auto_reply_enabled and thread is not None and thread.is_alive())

    def _default_auto_reply_enabled(self, params: dict[str, Any]) -> bool:
        if "auto_reply_enabled" in params and params["auto_reply_enabled"] is not None:
            return bool(params["auto_reply_enabled"])
        for m_item in self.platform_client.daily_mappings_list():
            if not isinstance(m_item, dict) or m_item.get("job_id") is None:
                continue
            m_title = str(m_item.get("boss_published_title") or m_item.get("job_title") or "").strip()
            if self._boss_job_recruiting_status(m_title) is False:
                continue
            enabled = bool(m_item["auto_reply"]) if "auto_reply" in m_item and m_item.get("auto_reply") is not None else bool(m_item.get("reply_enabled", True))
            if enabled:
                return True
        active_map = self.platform_client.active_mapping or {}
        if active_map and active_map.get("job_id") is not None:
            a_title = str(active_map.get("boss_published_title") or active_map.get("job_title") or "").strip()
            if self._boss_job_recruiting_status(a_title) is not False:
                return bool(active_map.get("auto_reply", active_map.get("reply_enabled", True)))
        return False

    def _rpc_run_force_start_from_current_resume(self, params: dict[str, Any]) -> dict[str, Any]:
        """Continue an existing run in place, or start at the open resume when idle."""
        if params.get("continue_active"):
            self._check_stop_boundary()
            self._assert_not_guest_for_reply()
            with self._lock:
                run = self._active_run_id
                loop = self._active_loop if run and self._loop_run_id == run else None
                cfg = self._active_loop_config
                if params.get("run_id") and params["run_id"] != run:
                    raise protocol.ProtocolError(protocol.CONFLICT, "run_changed")
                if run and run in self._stopping_run_ids:
                    raise protocol.ProtocolError(protocol.CONFLICT, "run_stopping")
            phase, mode = self._current_hosting_runtime_state()
            if phase not in ("running", "paused"):
                raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "no_active_run")
            if not run and mode == "reply_only":
                status = self._rpc_run_resume({}) if phase == "paused" else self._rpc_run_status({})
                return {**status, "detail": "reply_only_continued"}
            if not run or (not loop and not (phase == "paused" and cfg and cfg.run_id == run)):
                raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "no_active_run")
            if cfg and cfg.quota_store is not None and self._quota_account() != cfg.quota_account:
                raise protocol.ProtocolError(protocol.CONFLICT, "quota_account_changed")
            if phase == "paused":
                status = self._rpc_run_resume({"run_id": run, "_skip_current": True})
            else:
                loop.request_skip_current()
                status = self._rpc_run_status({"run_id": run})
            self.log("info", "run", "已请求跳过当前步骤，保留原任务及进度")
            return {**status, "detail": "skip_current_requested"}
        merged = dict(params or {})
        merged["start_mode"] = "force_current_resume"
        merged["clear_anomalies"] = True
        merged.setdefault("replace_paused", True)
        return self._rpc_run_start(merged)

    def _taskbar_snapshot(self):
        # The worker owns the session through the greeting -> follow-up -> reply
        # handoff, even after _active_run_id was cleared. Paused workers still count.
        with self._lock:
            active = self._taskbar_preparing or bool(
                self._loop_run_id and not getattr(self._active_loop_config, "dry_run", False)
            )
        active = (active or self.auto_reply_controller.is_standalone_active_or_stopping()
                  or self.followup_controller.is_running())
        alert = self.anomaly_monitor.active_alert is not None
        return active, alert, getattr(self.boss, "bound_window", None)

    def _prepare_hosting_display(self, *, scheduled: bool) -> None:
        self._check_stop_boundary()
        self._taskbar_preparing = True
        self._taskbar.refresh()
        try:
            self._prepare_display_for_start(scheduled=scheduled)
        finally:
            if not self._loop_starting:
                self._taskbar_preparing = False

    def _smart_background_enabled(self):
        settings = self.provider.get_settings().get("settings") or {}
        return bool(settings.get("smart_background", True) and not settings.get("secondary_hosting"))

    def _smart_run_active(self):
        loop = self._active_loop
        return bool(loop and self._loop_run_id and self._loop_run_id == self._active_run_id
                    and not getattr(self._active_loop_config, "dry_run", True)
                    and not self._exit_cleaned_up and not self._terminating.is_set()
                    and not self._stopping_run_ids and not self.anomaly_monitor.active_alert
                    and not loop._pause_event.is_set() and not loop._stop_event.is_set()
                    and self._smart_background_enabled())

    def _restore_smart_window(self, win):
        if (not self._smart_run_active() or time.monotonic() < self._smart_restore_after
                or (self._smart_manual_primary and not win.is_on_primary_monitor)):
            return False
        self._smart_restore_after = time.monotonic() + 4
        try:
            restored = self.boss.backend.restore_background(win)
        except Exception:
            restored = False
        if not restored:
            return False
        self.log("info", "display", "智能后台已在其他窗口后还原 BOSS，正在重新核验页面")
        return True

    def _smart_fallback(self, win):
        # Called only between candidates, never between a dispatch and its receipt.
        if (not self._smart_run_active() or self._smart_manual_primary
                or not win.is_on_primary_monitor or self._display_side == "secondary"):
            return False
        if not self._same_smart_window(win):
            return False
        result = self._rpc_run_switch_display({"target": "secondary", "source": "smart"}, smart_window=win)
        if result.get("ok") and result.get("on_secondary_display"):
            self.log("info", "display", "智能后台已切至副屏，正在重新核验岗位和筛选")
            return True
        self.log("warn", "display", "副屏暂不可用，请露出部分 BOSS 窗口或从本软件重新启动 BOSS")
        return False

    def _same_smart_window(self, win):
        current = self.boss.bound_window
        return bool(current and current.hwnd == win.hwnd and current.pid == win.pid
                    and current.is_on_primary_monitor and not self._smart_manual_primary
                    and self._smart_run_active())

    def _smart_move(self, win, monitors):
        physical = self._physical_secondary_monitors(monitors)
        target = next(iter(physical), None) or next((m for m in monitors if not m.get("is_primary")), None)
        if not target:
            return {"ok": False, "code": "no_secondary_display"}
        if (not self._same_smart_window(win) or not self.boss.backend.renderer_parked(win.hwnd)
                or not self.boss.backend.move_behind_to_secondary(win, target)):
            return {"ok": False, "code": "smart_display_changed"}
        for _ in range(10):
            time.sleep(.15)
            state = self.boss.detect_state(ax_timeout_s=.25)
            now = self.boss.bound_window
            if not now or now.hwnd != win.hwnd or now.pid != win.pid:
                break
            if (state.get("state") == "workbench_ready" and not now.is_on_primary_monitor
                    and now.monitor_device == target.get("device")):
                return {"ok": True, "display_target": "secondary", "on_secondary_display": True,
                        "hwnd": now.hwnd, "device": now.monitor_device,
                        "message": "智能后台已切换至副屏"}
            if state.get("state") != "workbench_ready":
                break
        return {"ok": False, "code": "smart_display_unconfirmed"}


    def _prepare_display_for_start(self, *, scheduled: bool) -> None:
        self._check_stop_boundary()
        if scheduled and self._schedule_display_prepared:
            return
        self._smart_manual_primary = False
        if scheduled:
            self._schedule_display_prepared = True
        settings = self.provider.get_settings().get("settings") or {}
        if (not settings.get("secondary_hosting", False) or self._display_side == "secondary"
                or self.anomaly_monitor.active_alert_dict()):
            return
        try:
            result = self._rpc_run_switch_display({"target": "secondary", "source": "hosting"})
            if not result.get("ok"):
                self.log("warn", "display", "副屏不可用，本次在当前屏幕继续托管")
        except Exception as exc:
            self.log("warn", "display", f"副屏切换失败，在当前屏幕继续托管 error={type(exc).__name__}")
        self._check_stop_boundary()

    def _start_selected_replies(self, params, reply_count):
        self._check_stop_boundary()
        self._prepare_hosting_display(scheduled=bool(params.get("_from_scheduler")))
        self.auto_reply_controller.start_standalone()
        with self._lock:
            self._reply_only_hosting_active = True
        status_payload = self._idle_run_status()
        status_payload["detail"] = "reply_only_hosting_started"
        self.emit_event("event.run_state", status_payload)
        self.log("info", "run", f"reply_only_hosting_started reply_jobs={reply_count}")
        return status_payload

    def _rpc_run_start(self, params: dict[str, Any]) -> dict[str, Any]:
        self._check_stop_boundary()
        _, name_owner = self._candidate_name_access()
        # Hard gate: guest accounts on the unified platform are strictly view-only and cannot start hosting.
        if (
            self.platform_client.is_authenticated
            and not self.platform_client.offline_mode
            and self.platform_client.is_guest
        ):
            raise protocol.ProtocolError(
                protocol.FAILED_PRECONDITION,
                "guest_role_not_permitted",
                {"message": platform_mod.GUEST_BLOCKED_MESSAGE},
            )

        start_mode = str(params.get("start_mode") or "normal").strip() or "normal"
        if start_mode not in ("normal", "force_current_resume"):
            start_mode = "normal"
        inline_job_configs = params.get("job_configs")
        multi_job_mode = isinstance(inline_job_configs, list) or bool(params.get("multi_job"))
        selected = None
        greet_candidates = []
        reply_candidates = []
        if isinstance(inline_job_configs, list):
            selected = self._selected_hosting_jobs(inline_job_configs)
            if inline_job_configs and not selected:
                raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "boss_job_list_changed",
                                             {"message": "本次勾选的岗位与当前账号不匹配，请重新拉取岗位后再启动。"})
            self._save_job_configs_internal(
                selected,
                boss_account_label=str(params.get("boss_account_label") or "").strip(),
                mapping_date=str(params.get("mapping_date") or "").strip() or None,
            )
        followup_patch_keys = (
            "followup_before_greeting",
            "followup_after_greeting",
            "followup_at_time_enabled",
            "followup_at_time",
            "followup_config",
        )
        if any(k in params and params.get(k) is not None for k in followup_patch_keys):
            self.followup_controller.save_config(
                {k: params[k] for k in followup_patch_keys if k in params and params.get(k) is not None}
            )
        # Per-job daily quotas are opt-in via `daily_quota` or `job_configs` / `multi_job`.
        quota_managed = bool(params.get("daily_quota")) or multi_job_mode
        clear_anomalies = bool(params.get("clear_anomalies", start_mode == "force_current_resume"))
        replace_paused = bool(params.get("replace_paused", start_mode == "force_current_resume"))

        # Step 1 (Read-only safety precheck FIRST): verify no live CAPTCHA / login-expiry exists BEFORE
        # stopping or replacing any existing paused run!
        cleared_anomalies: list[str] = []
        if clear_anomalies:
            clear_res = electron_auto_reply.clear_stale_anomalies_safely(
                self.anomaly_monitor,
                run_id=self._active_run_id,
            )
            if not clear_res.get("ok"):
                alert = clear_res.get("active_alert") or {}
                code = str(alert.get("code") or "anomaly_active")
                self.log("warning", "anomaly_monitor", f"force_start_blocked_by_live_anomaly code={code}")
                raise protocol.ProtocolError(
                    protocol.ANOMALY_ACTIVE,
                    f"anomaly_still_active:{code}",
                    {"active_alert": alert, "reason": "anomaly_still_active"},
                )
            cleared_anomalies = [str(c).strip() for c in (clear_res.get("cleared_codes") or []) if str(c).strip()]
            if cleared_anomalies:
                self.log("info", "anomaly_monitor", f"cleared_stale_anomalies codes={cleared_anomalies}")
                self.emit_event(
                    "event.health_alert",
                    {
                        "cleared": True,
                        "cleared_code": cleared_anomalies[0],
                        "cleared_codes": cleared_anomalies,
                    },
                )

        # Step 2: Resolve job target & verify BOSS Recommend current job alignment BEFORE killing any paused run
        if multi_job_mode and not (params.get("job_id") or params.get("profile")):
            if selected is None:
                selected = self._selected_hosting_jobs()
            if params.get("_from_scheduler"):
                selected = hosting_schedule.restrict_greetings(selected, params.get("_schedule_job_keys"))
            greet_candidates = [
                it for it in selected
                if it.get("auto_greet") and it.get("cloud_job_id") is not None and int(it.get("greet_target") or 0) > 0
            ]
            reply_candidates = [
                it for it in selected
                if it.get("auto_reply") and it.get("cloud_job_id") is not None
            ]
            explicit_auto_reply = (
                bool(params["auto_reply_enabled"])
                if "auto_reply_enabled" in params and params.get("auto_reply_enabled") is not None
                else None
            )
            if not greet_candidates:
                if reply_candidates and explicit_auto_reply is not False:
                    return self._start_selected_replies(params, len(reply_candidates))
                raise protocol.ProtocolError(
                    protocol.FAILED_PRECONDITION,
                    "no_hosting_action_selected",
                    {"message": "请至少为一个已上架岗位勾选「自动回复」，或勾选「自动招呼」并设置大于 0 的招呼目标数量"},
                )
            first_greet = greet_candidates[0]
            params = {
                **params,
                "job_id": f"cloud:{first_greet['cloud_job_id']}",
                "boss_published_title": str(first_greet["boss_published_title"]),
                "auto_reply_enabled": bool(reply_candidates) and explicit_auto_reply is not False,
            }

        ref = params.get("job_id") or params.get("profile")
        if not ref and start_mode == "force_current_resume":
            ref = self._active_job_id
            if not ref and self.platform_client.active_mapping and self.platform_client.active_mapping.get("job_id") is not None:
                ref = f"cloud:{self.platform_client.active_mapping['job_id']}"
            if not ref:
                with contextlib.suppress(Exception):
                    local_jobs = self.provider.list_jobs()
                    if local_jobs:
                        ref = local_jobs[0].get("project_id") or local_jobs[0].get("job_id")
        ref_str = str(ref).strip() if ref else ""
        cloud_ref_job_id: int | None = None
        if ref_str.startswith("cloud:"):
            try:
                cloud_ref_job_id = int(ref_str.split(":", 1)[1].strip())
            except (TypeError, ValueError):
                cloud_ref_job_id = None
        use_cloud_mapping = bool(
            self.platform_client.is_authenticated
            and not self.platform_client.offline_mode
            and (cloud_ref_job_id is not None or self.platform_client.active_mapping)
            and not bool(params.get("force_local", False))
        )
        if not ref_str and not use_cloud_mapping:
            raise ValueError("job_id_or_profile_required")

        boss_published_title = str(params.get("boss_published_title") or "").strip()
        aligned_boss_job: str | None = None
        if use_cloud_mapping and not boss_published_title:
            active_map = self.platform_client.active_mapping or {}
            if active_map and (cloud_ref_job_id is None or active_map.get("job_id") == cloud_ref_job_id):
                boss_published_title = str(active_map.get("boss_published_title") or "").strip()
            if not boss_published_title and cloud_ref_job_id is not None:
                for m_item in self.platform_client.daily_mappings_list():
                    if isinstance(m_item, dict) and m_item.get("job_id") == cloud_ref_job_id:
                        boss_published_title = str(m_item.get("boss_published_title") or "").strip()
                        if boss_published_title:
                            break

        if boss_published_title and self._boss_job_title_is_ambiguous(boss_published_title):
            raise protocol.ProtocolError(protocol.CONFLICT, "ambiguous_boss_job_title")

        if start_mode == "force_current_resume":
            read_rec_job_fn = getattr(self.boss, "read_current_recommend_job_title", None)
            live_boss_job = read_rec_job_fn().strip() if callable(read_rec_job_fn) else ""
            if live_boss_job:
                allow_auto_align = bool(params.get("allow_auto_align_mapping", True))
                if use_cloud_mapping:
                    active_map = self.platform_client.active_mapping or {}
                    expected_title = boss_published_title
                    if self._boss_job_title_is_ambiguous(live_boss_job):
                        raise protocol.ProtocolError(protocol.CONFLICT, "ambiguous_boss_job_title")
                    if not expected_title:
                        if active_map and (cloud_ref_job_id is None or active_map.get("job_id") == cloud_ref_job_id):
                            expected_title = str(active_map.get("job_title") or "").strip()
                    if not expected_title or BossElectronAdapter_match_job(expected_title, live_boss_job) <= 0:
                        matched_map: dict[str, Any] | None = None
                        best_sc = 0
                        if allow_auto_align:
                            all_maps = list(self.platform_client.daily_mappings_list() or [])
                            if active_map and all(
                                m.get("job_id") != active_map.get("job_id") for m in all_maps if isinstance(m, dict)
                            ):
                                all_maps.insert(0, active_map)
                            for m_cand in all_maps:
                                if not isinstance(m_cand, dict) or m_cand.get("job_id") is None:
                                    continue
                                cand_bt = str(m_cand.get("boss_published_title") or m_cand.get("job_title") or "").strip()
                                sc = BossElectronAdapter_match_job(cand_bt, live_boss_job)
                                if sc > best_sc:
                                    best_sc = sc
                                    matched_map = m_cand
                        if matched_map is not None:
                            cloud_ref_job_id = int(matched_map["job_id"])
                            ref = f"cloud:{cloud_ref_job_id}"
                            ref_str = str(ref)
                            boss_published_title = str(
                                matched_map.get("boss_published_title") or matched_map.get("job_title") or live_boss_job
                            ).strip()
                            aligned_boss_job = boss_published_title
                            self.log(
                                "info",
                                "run",
                                f"force_start_auto_aligned_mapping live_boss_job={live_boss_job!r} cloud_job_id={cloud_ref_job_id}",
                            )
                        else:
                            msg = (
                                f"BOSS 推荐页当前选中岗位「{live_boss_job}」与已绑定托管岗位"
                                f"「{expected_title or '当前映射'}」不一致，且未找到匹配的已绑定云端映射；"
                                "请先在映射面板绑定或切换对应岗位后再启动，避免错用词库"
                            )
                            self.log("warning", "run", f"force_start_job_mismatch live={live_boss_job!r} expected={expected_title!r}")
                            raise protocol.ProtocolError(
                                protocol.FAILED_PRECONDITION,
                                "recommend_job_mapping_mismatch",
                                {
                                    "boss_current_job": live_boss_job,
                                    "mapped_job": expected_title,
                                    "message": msg,
                                },
                            )
                else:
                    local_preview = self.provider.get_job(str(ref))
                    expected_local = str(
                        boss_published_title
                        or local_preview.get("position")
                        or local_preview.get("display_name")
                        or ""
                    ).strip()
                    if expected_local and BossElectronAdapter_match_job(expected_local, live_boss_job) <= 0:
                        matched_local: dict[str, Any] | None = None
                        if allow_auto_align and not params.get("profile"):
                            best_local_sc = 0
                            with contextlib.suppress(Exception):
                                for lj in self.provider.list_jobs() or []:
                                    if not isinstance(lj, dict):
                                        continue
                                    lj_title = str(lj.get("position") or lj.get("display_name") or "").strip()
                                    sc = BossElectronAdapter_match_job(lj_title, live_boss_job)
                                    if sc > best_local_sc:
                                        best_local_sc = sc
                                        matched_local = lj
                        if matched_local is not None:
                            ref = matched_local.get("project_id") or matched_local.get("job_id") or ref
                            ref_str = str(ref)
                            boss_published_title = str(
                                matched_local.get("position") or matched_local.get("display_name") or live_boss_job
                            ).strip()
                            aligned_boss_job = boss_published_title
                        else:
                            msg = (
                                f"BOSS 推荐页当前选中岗位「{live_boss_job}」与当前所选岗位「{expected_local}」不一致，"
                                "请先对齐岗位后再从当前简历启动，避免串岗错用词库"
                            )
                            raise protocol.ProtocolError(
                                protocol.FAILED_PRECONDITION,
                                "recommend_job_mapping_mismatch",
                                {
                                    "boss_current_job": live_boss_job,
                                    "mapped_job": expected_local,
                                    "message": msg,
                                },
                            )

        # Step 3: Prechecks passed! Now safely stop any stale paused/frozen run if replace_paused=True
        if replace_paused:
            stale_run_id: str | None = None
            with self._lock:
                cand_run_id = self._active_run_id
            if cand_run_id:
                should_stop_stale = False
                try:
                    with contextlib.closing(self._open_ledger()) as db:
                        st = ledger.control_state(db, str(cand_run_id))
                        if st in ("paused", "login_required", "stopped"):
                            should_stop_stale = True
                except Exception:
                    should_stop_stale = not self.has_active_loop()
                if should_stop_stale:
                    stale_run_id = str(cand_run_id)
            if stale_run_id:
                self.log("info", "run", f"force_start_stopping_paused_run old_run_id={stale_run_id}")
                self._stop_active_loop(stale_run_id, reason="replaced_by_force_current_resume")

        with self._boss_ui_lock, self._lock:
            if self._loop_starting or (self._loop_thread is not None and self._loop_thread.is_alive()):
                raise protocol.ProtocolError(
                    protocol.CONFLICT,
                    "run_already_active",
                    {"active_run_id": self._active_run_id},
                )
            existing_run_id = self._active_run_id
            if existing_run_id and self._should_run_loop:
                try:
                    with contextlib.closing(self._open_ledger()) as db:
                        if ledger.control_state(db, existing_run_id) in ("running", "paused", "login_required"):
                            raise protocol.ProtocolError(
                                protocol.CONFLICT,
                                "run_already_active",
                                {"active_run_id": existing_run_id},
                            )
                except protocol.ProtocolError:
                    raise
                except Exception:
                    pass
            self._loop_starting = True

        try:
            job: dict[str, Any] | None = None
            wordbook_meta: dict[str, Any] | None = None
            if use_cloud_mapping:
                mapping = self.platform_client.active_mapping or {}
                target_cloud_job_id = (
                    cloud_ref_job_id if cloud_ref_job_id is not None else mapping.get("job_id")
                )
                try:
                    # A publication may lose its book between catalog load and start.
                    # Only skip explicit missing/empty books, never authentication or identity errors.
                    for candidate in greet_candidates or [None]:
                        if candidate is not None:
                            target_cloud_job_id = int(candidate["cloud_job_id"])
                            boss_published_title = str(candidate["boss_published_title"])
                        if quota_managed:
                            mapping = self._quota_mapping(f"cloud:{target_cloud_job_id}", boss_published_title)
                        target_wordbook_id = (mapping.get("wordbook_id")
                                              if mapping.get("job_id") == target_cloud_job_id else None)
                        try:
                            wb = self._startup_wordbook(bool(params.get("_from_scheduler")),
                                job_id=target_cloud_job_id, wordbook_id=target_wordbook_id, ensure_hr_format=True)
                            break
                        except platform_mod.PlatformClientError as exc:
                            if candidate is None or exc.code not in ("wordbook_not_found", "wordbook_empty"):
                                raise
                            candidate["auto_greet"] = False
                            self.log("warning", "run", "岗位词库未就绪，已跳过该岗位的自动招呼")
                    else:
                        if reply_candidates and params.get("auto_reply_enabled"):
                            return self._start_selected_replies(params, len(reply_candidates))
                        raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "no_hosting_action_selected",
                                                     {"message": "所选岗位词库未就绪，请更换招呼岗位或开启可用的自动回复"})
                    wordbook_meta = {k: v for k, v in wb.items() if k != "markdown"}
                    job = {
                        "project_id": f"cloud:{wb['job_id']}",
                        "company": wb.get("company_name") or "",
                        "position": (
                            wb.get("job_title")
                            or mapping.get("boss_published_title")
                            or wb.get("title")
                            or f"job_{wb['job_id']}"
                        ),
                        "display_name": wb.get("title") or wb.get("job_title") or f"云端岗位 #{wb['job_id']}",
                        "profile": wb["cache_path"],
                    }
                    self.log(
                        "info",
                        "platform",
                        (
                            f"cloud_wordbook_loaded job_id={wb.get('job_id')} "
                            f"source={wb.get('source')} version={wb.get('version_label') or wb.get('active_version') or '未同步'}"
                        ),
                    )
                except Exception as exc:
                    if ref_str and not ref_str.startswith("cloud:"):
                        self.log(
                            "warning",
                            "platform",
                            f"cloud_wordbook_fetch_failed_fallback_local error={type(exc).__name__}: {exc}",
                        )
                    else:
                        raise
            if job is None:
                job = self.provider.get_job(str(ref))
            quota_account = ""
            quota_jobs = ()
            if quota_managed:
                quota_account = self._quota_account()
                if not use_cloud_mapping:
                    boss_published_title = str(job["position"])
                    catalog = self.provider.list_jobs()
                    if sum(item.get("position") == boss_published_title for item in catalog.get("jobs", [])) != 1:
                        raise protocol.ProtocolError(protocol.CONFLICT, "ambiguous_boss_job_title")
                quota_jobs = self._quota_rotation_jobs(quota_account, job, boss_published_title, selected=selected,
                                                       scheduled=bool(params.get("_from_scheduler")))
                quotas = [self.greeting_quotas.snapshot(quota_account, entry[0]) for entry in quota_jobs]
                target = sum(quota["remaining"] for quota in quotas)
                if not target:
                    if self._default_auto_reply_enabled(params):
                        self._prepare_hosting_display(scheduled=bool(params.get("_from_scheduler")))
                        if not self.auto_reply_controller.is_standalone_active_or_stopping():
                            self.auto_reply_controller.start_standalone()
                        with self._lock:
                            self._reply_only_hosting_active = True
                    return {**self._idle_run_status(), "detail": "job_quotas_finished", "target_count": 0}
                if start_mode == "force_current_resume" and not quotas[0]["remaining"]:
                    raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "job_quota_reached")
            else:
                target = int(params.get("target") or params.get("target_count") or 150)
            if self._should_run_loop and not params.get("dry_run"):
                self._prepare_hosting_display(scheduled=bool(params.get("_from_scheduler")))
            self._check_stop_boundary()
            max_views = int(params.get("max_views") or max(300, target))
            min_score = int(params.get("min_score") or 70)
            dry_run = bool(params.get("dry_run", False))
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
                record_owner = (
                    self._platform_record_owner_key(name_owner)
                    if name_owner and name_owner == self._candidate_name_access()[1]
                    else ""
                )
                if record_owner:
                    db.execute("INSERT INTO greeting_record_owners VALUES (?, '', ?)", (run_id, record_owner))
                with self._lock:
                    self._reply_only_hosting_active = False
                    self._active_loop_review_cleared_baseline = None
                    if not bool(params.get("_from_scheduler")):
                        self._schedule_managed_run = False
                        self._schedule_managed_mode = None
                    self._session_run_ids.add(run_id)
                    self._active_run_id = run_id
                    self._active_job_id = str(job.get("project_id") or ref)
                    self._active_job_title = str(job.get("position") or job.get("display_name") or ref)
                    self._active_wordbook_info = wordbook_meta
                    self._active_job_owner = record_owner
                    self._active_wordbook_owner = record_owner
                    self._active_step = (
                        "强制从当前简历开始打招呼"
                        if start_mode == "force_current_resume"
                        else "托管运行中"
                    )
                    self._active_loop_stats = {"viewed": 0, "sent": 0, "skipped": 0, "review": 0, "replied": 0}
                summary = self._run_summary(db, run_id)
                summary["start_mode"] = start_mode
                if cleared_anomalies:
                    summary["cleared_anomalies"] = cleared_anomalies
                if aligned_boss_job and summary.get("profile_path"):
                    summary["aligned_boss_job"] = aligned_boss_job

            self.emit_event("event.run_state", summary)
            self.log("info", "run", f"run_started app_version={self.app_version} run_id={run_id} start_mode={start_mode}")

            if self._should_run_loop:
                auto_reply_enabled = self._default_auto_reply_enabled(params)
                # Always coordinate exclusive BOSS UI ownership: stop any standalone auto-reply worker
                # BEFORE starting greeting loop, REGARDLESS of whether combined auto_reply_enabled is True or False!
                with contextlib.suppress(Exception):
                    self.auto_reply_controller.stop_standalone(join_timeout=2.0)
                if self.auto_reply_controller.is_standalone_active_or_stopping():
                    raise protocol.ProtocolError(
                        protocol.CONFLICT,
                        "auto_reply_worker_still_stopping",
                        {"message": "独立自动回复线程正在安全退出中，请稍候再启动自动打招呼"},
                    )
                def greeting_record_owner(_account=""):
                    if not name_owner or name_owner != self._candidate_name_access()[1]:
                        return ""
                    return record_owner

                loop_config = electron_greeting_loop.LoopConfig(
                    profile_path=Path(job["profile"]),
                    target=target,
                    max_views=max_views,
                    min_score=min_score,
                    dry_run=dry_run,
                    db_path=self.db_path,
                    run_id=run_id,
                    wait_on_pause=True,
                    boss_job_title=boss_published_title,
                    start_mode=start_mode,
                    auto_reply_enabled=auto_reply_enabled,
                    quota_store=self.greeting_quotas if quota_managed else None,
                    quota_account=quota_account,
                    current_quota_account=self._quota_account if quota_managed else None,
                    quota_jobs=quota_jobs,
                    load_quota_profile=self._load_quota_profile,
                    platform_record_owner=name_owner,
                    operation_counts=self.operation_counts,
                    greeting_record_owner=greeting_record_owner,
                    on_candidate_display_name=(
                        lambda candidate, name, account, geek_id: self._observe_greeting_name(
                            name_owner, run_id, candidate, name, account, geek_id,
                        ) if greeting_record_owner(account) else None
                    ),
                )
                try:
                    with contextlib.suppress(Exception):
                        notice_jobs = [
                            {"title": str(entry[2]["boss_published_title"])[:80],
                             "target": quota["target"], "remaining": quota["remaining"]}
                            for entry, quota in zip(quota_jobs, quotas)
                        ] if quota_managed else [
                            {"title": str(boss_published_title or job.get("position") or "")[:80],
                             "target": target, "remaining": target}
                        ]
                        self._hosting_notices.track(
                            run_id, bool(params.get("_from_scheduler")), dry_run,
                            window=params.get("_notice_window", ""), jobs=notice_jobs,
                            target=target, combined=auto_reply_enabled,
                        )
                    self._start_loop_thread(run_id, loop_config, initial_start=True)
                except Exception:
                    self._personal_notice("stopped", run_id)
                    import run_safety

                    try:
                        with contextlib.closing(self._open_ledger()) as db:
                            run_safety.request_stop(db, run_id, "loop_start_failed")
                    except Exception:
                        pass
                    with self._lock:
                        if self._active_run_id == run_id:
                            self._active_run_id = None
                            self._active_step = None
                            self._active_loop_stats = None
                            self._active_loop_config = None
                    raise

            return summary
        finally:
            with self._lock:
                self._loop_starting = False
                self._taskbar_preparing = False

    def _control_run(self, params: dict[str, Any], action: str) -> dict[str, Any]:
        run_id = params.get("run_id") or self._active_run_id
        followup_running = bool(
            getattr(self, "followup_controller", None) is not None
            and self.followup_controller.is_running()
        )
        if not run_id and (getattr(self, "_reply_only_hosting_active", False) or followup_running):
            if action == "pause":
                self.auto_reply_controller.pause_standalone()
            elif action == "resume":
                self.auto_reply_controller.resume_standalone()
            elif action == "stop":
                with self._lock:
                    self._reply_only_hosting_active = False
                self.auto_reply_controller.stop_standalone()
                if followup_running:
                    self.followup_controller.stop(join_timeout=2.0)
                self._check_reply_stopped()
            summary = self._idle_run_status()
            self.emit_event("event.run_state", summary)
            self.log("info", "run", f"reply_only_hosting_{action}")
            return summary
        if not run_id:
            raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "no_active_run")
        run_id_str = str(run_id)
        if action == "stop":
            return self._stop_active_loop(
                run_id_str,
                reason=str(params.get("reason") or "manual_stop"),
            )

        with self.anomaly_monitor.hosting_transition():
            with contextlib.closing(self._open_ledger()) as db:
                ledger.control(db, argparse.Namespace(run=run_id_str, action=action), emit=False)
                summary = self._run_summary(db, run_id_str)

        with self._lock:
            loop = self._active_loop if self._loop_run_id == run_id_str else None
            thread = self._loop_thread if self._loop_run_id == run_id_str else None
            saved_cfg = self._active_loop_config if (self._active_loop_config and self._active_loop_config.run_id == run_id_str) else None

        if action == "pause":
            with self._lock:
                if self._active_run_id == run_id_str:
                    self._active_step = self._phase_label("paused", summary.get("pause_reason"))
            if loop is not None and hasattr(loop, "request_pause"):
                try:
                    loop.request_pause()
                except Exception:
                    pass
        elif action == "resume":
            with self._lock:
                if self._active_run_id == run_id_str:
                    self._active_step = "已恢复托管运行"
            if loop is not None and thread is not None and thread.is_alive():
                if params.get("_skip_current"):
                    loop.request_skip_current()
                if hasattr(loop, "request_resume"):
                    try:
                        loop.request_resume()
                    except Exception:
                        pass
            elif self._should_run_loop and saved_cfg is not None:
                # Never repeat a forced open-resume entry after explicitly skipping it.
                if params.get("_skip_current"):
                    saved_cfg.start_mode = "normal"
                self._start_loop_thread(run_id_str, saved_cfg)

        if summary.get("started_at") and isinstance(loop, electron_greeting_loop.ElectronGreetingLoop):
            summary["active_seconds"] = loop.active_seconds()
        self.emit_event("event.run_state", summary)
        self.log("info", "run", f"run_{action} run_id={run_id_str}")
        return summary

    def _rpc_run_pause(self, params: dict[str, Any]) -> dict[str, Any]:
        self._taskbar.release()
        if not bool((params or {}).get("_from_scheduler")):
            self._mark_schedule_manual_stop()
        return self._control_run(params, "pause")

    def _rpc_run_resume(self, params: dict[str, Any]) -> dict[str, Any]:
        self._check_stop_boundary()
        run_id = params.get("run_id") or self._active_run_id
        if not run_id and not getattr(self, "_reply_only_hosting_active", False):
            raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "no_active_run")
        gate = self.anomaly_monitor.check_before_resume(
            run_id=str(run_id) if run_id else None,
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
        with self._lock:
            cfg = self._active_loop_config
        if cfg is not None and cfg.quota_store is not None:
            account = self._quota_account()
            if account != cfg.quota_account:
                raise protocol.ProtocolError(protocol.CONFLICT, "quota_account_changed")
        if params.get("_skip_current") and run_id != self._active_run_id:
            raise protocol.ProtocolError(protocol.CONFLICT, "run_changed")
        result = self._control_run(params, "resume")
        acct = self._schedule_account_key()
        if self.schedule_store.get_config(acct)["armed"]:
            self.schedule_store.clear_manual_stop(acct)
            with self._lock:
                self._schedule_managed_run = True
            self._hosting_sched_wake.set()
        return result

    def _terminate_hosting(self, requested_run: str | None, elapsed: float | None) -> None:
        try:
            # Drain any older start/resume and scheduler decision, then disarm
            # without changing saved slots. The urgent cancellation is already set.
            with self._hosting_transition, self._hosting_sched_lock:
                try:
                    acct = self._schedule_account_key()
                    cfg = self.schedule_store.get_config(acct)
                    if cfg.get("armed"):
                        saved, err = self.schedule_store.save_config(
                            acct, enabled=cfg["enabled"], slots=cfg["slots"],
                            reply_scope=cfg["reply_scope"], armed=False,
                        )
                        if err or not saved or saved.get("armed"):
                            raise RuntimeError("disarm_failed")
                        self._schedule_notice = ""
                except Exception as exc:
                    # Persisting a plan must never prevent cancellation.
                    self._termination_error = True
                    self.log("error", "schedule", f"disarm_failed error={type(exc).__name__}")
                self._schedule_managed_run = False
                self._schedule_managed_mode = None
                run = self._active_run_id or requested_run
                if run:
                    self._stop_active_loop(str(run), reason="manual_stop", manual_elapsed=elapsed)
                self._reply_only_hosting_active = False
                if self.auto_reply_controller.is_standalone_active_or_stopping():
                    self.auto_reply_controller.stop_standalone()
                if self.followup_controller.is_running():
                    self.followup_controller.stop()
                while (self.auto_reply_controller.is_standalone_active_or_stopping()
                       or self.followup_controller.is_running()):
                    time.sleep(.1)
                if not self._termination_error:
                    self.log("info", "run", "已终止托管，保留定时时段")
        except Exception as exc:
            self._termination_error = True
            self.log("error", "run", f"termination_failed error={type(exc).__name__}")
        finally:
            self._terminating.clear()
            self._hosting_sched_wake.set()
            self.emit_event("event.run_state", self._rpc_run_status({}))

    def _rpc_run_stop(self, params: dict[str, Any]) -> dict[str, Any]:
        self._taskbar.release()
        if (params or {}).get("end_schedule") is True:
            # Never wait here for a BOSS action, a DB write or a worker join.
            with self._termination_lock:
                if not self._terminating.is_set():
                    self._terminating.set()
                    self._termination_error = False
                    self._stop_epoch += 1
                    run = self._active_run_id
                    loop = self._active_loop
                    elapsed = None
                    if loop is not None:
                        with contextlib.suppress(Exception):
                            elapsed = loop.active_seconds()
                    for controller in (loop, self.auto_reply_controller, self.followup_controller):
                        signal = getattr(controller, "signal_stop", None) or getattr(controller, "request_stop", None)
                        if signal:
                            with contextlib.suppress(Exception):
                                signal()
                    threading.Thread(target=self._terminate_hosting, args=(run, elapsed),
                                     name="hosting-terminate", daemon=True).start()
            return {"phase": "stopping", "current_step": "正在终止托管"}
        if not bool((params or {}).get("_from_scheduler")):
            self._mark_schedule_manual_stop()
        return self._control_run(params, "stop")

    @staticmethod
    def _physical_secondary_monitors(monitors: list[dict[str, Any]]) -> list[dict[str, Any]]:
        secondaries = [monitor for monitor in monitors if not monitor.get("is_primary")]
        if not secondaries or os.name != "nt":
            return secondaries
        import virtual_display as vdd_mod

        return vdd_mod.physical_monitors(secondaries)

    def _switch_to_secondary_display(self, *, smart_window=None) -> dict[str, Any]:
        import virtual_display as vdd_mod

        def _bounded_switch_display(target: str) -> dict[str, Any]:
            acquired = self._boss_ui_lock.acquire(timeout=2.0)
            try:
                if smart_window is not None:
                    if not acquired or not self._same_smart_window(smart_window):
                        return {"ok": False, "code": "smart_display_changed"}
                    return self._smart_move(smart_window, self.boss.list_display_monitors())
                return dict(self.boss.switch_display(target=target))
            finally:
                if acquired:
                    self._boss_ui_lock.release()

        try:
            list_monitors = getattr(self.boss, "list_display_monitors", None)
            monitors = list(list_monitors()) if callable(list_monitors) else []
            first_secondary = next((m for m in monitors if not m.get("is_primary")), None)
            physical = self._physical_secondary_monitors(monitors)
            # Hot-plugging a VDD can recenter the user's pointer. Automatic recovery
            # may use an existing output, never add or reconfigure one.
            if smart_window is not None:
                return _bounded_switch_display("secondary")
            if physical and physical[0] != first_secondary:
                # The adapter otherwise chooses the first secondary, which may be virtual.
                acquired = self._boss_ui_lock.acquire(timeout=2.0)
                try:
                    state = self.boss.detect_state(ax_timeout_s=0.2)
                    hwnd = int((state.get("window") or {}).get("hwnd") or 0)
                    if not hwnd:
                        return {"ok": False, "code": "boss_window_not_found", "message": "请先打开boss 客户端窗口"}
                    result = dict(self.boss.backend.move_window_to_monitor(hwnd, physical[0]))
                    if result.get("ok") and result.get("device") == physical[0].get("device"):
                        self.boss.detect_state(ax_timeout_s=0.2)
                        return {**result, "secondary_display_available": True, "message": "BOSS 已切换至外接副屏"}
                    return {"ok": False, "code": "switch_failed", "message": "BOSS 未能切换至外接副屏"}
                finally:
                    if acquired:
                        self._boss_ui_lock.release()

            # Virtual display alignment & activation do NOT touch BOSS UIA and must never
            # hold `_boss_ui_lock` (preventing contention with active hosting loops).
            if not physical and first_secondary is not None and os.name == "nt":
                with contextlib.suppress(Exception):
                    align_res = vdd_mod.sync_virtual_display_to_primary(
                        monitors=monitors,
                        target_device=str(first_secondary.get("device") or "") or None,
                        logger=self.log,
                    )
                    if isinstance(align_res, dict) and align_res.get("changed"):
                        time.sleep(0.25)

            result = _bounded_switch_display("secondary")
            if physical or result.get("ok") or result.get("code") != "no_secondary_display":
                return result
            if not self._vdd_driver_status_safe().get("installed"):
                return {**result, "message": "未检测到外接副屏，请先在「一键自检」或「设置」中安装虚拟副屏"}

            hwnd = int(getattr(getattr(self.boss, "bound_window", None), "hwnd", 0) or 0)
            try:
                activation = vdd_mod.activate_virtual_display(hwnd=hwnd)
                recovery = (activation or {}).get("recovery")
                if recovery:
                    self.log("warn", "boss_electron", "虚拟副屏已断开，重新创建成功 "
                             f"ping_errors={recovery['ping_errors']} max_ping_gap_ms={recovery['max_ping_gap_ms']}")
            except vdd_mod.VirtualDisplayError as exc:
                code = str(exc)
                return {**result, "code": code.split(":", 1)[0], "message": vdd_mod.describe_error(code)}
            # Let Windows finish settling the newly attached extended monitor rects before moving BOSS
            if callable(list_monitors):
                settle_deadline = time.monotonic() + 2.0
                while time.monotonic() < settle_deadline:
                    fresh_mons = list(list_monitors())
                    if any(not m.get("is_primary") for m in fresh_mons):
                        break
                    time.sleep(0.1)
            moved = _bounded_switch_display("secondary")
            if moved.get("code") == "no_secondary_display":
                code = "virtual_display_monitor_not_detected"
                return {**moved, "code": code, "message": vdd_mod.describe_error(code)}
            return moved
        except Exception as exc:
            self.log("warn", "boss_electron", f"switch_to_secondary_display_error={type(exc).__name__}:{exc}")
            return {
                "ok": False,
                "code": "switch_failed",
                "message": "切换副屏暂未成功，请确认副屏已就绪后重试",
            }

    def _on_virtual_output_lost(self, session):
        with self._lock:
            if (not self._secondary_requested or self._display_side != "secondary"
                    or self._display_recovering or self._exit_cleaned_up):
                return
            generation = self._display_generation
            self._display_recovering = True
        threading.Thread(target=self._recover_virtual_output, args=(session, generation),
                         daemon=True, name="vdd-recovery").start()

    def _finish_display_restore(self, generation, source):
        """Called with the BOSS UI lock by either its current owner or the watchdog."""
        import virtual_display as vdd

        def current():
            return (self._display_restore_ready == generation and generation == self._display_generation
                    and self._secondary_requested and self._display_side == "secondary"
                    and not self._exit_cleaned_up and not self._terminating.is_set())

        if not current() or self.anomaly_monitor.active_alert_dict():
            return "cancelled"
        if self._physical_secondary_monitors(self.boss.list_display_monitors()):
            return "cancelled"
        if not vdd.is_virtual_active():
            return "retry"
        if not current():
            return "cancelled"
        result = self.boss.switch_display(target="secondary")
        if not result.get("ok"):
            return "retry"
        with self._lock:
            if not current():
                return "cancelled"
            self._display_restore_ready = None
        self._taskbar.refresh()
        self.log("info", "boss_electron", f"vdd_recovered target=secondary source={source}")
        self.emit_event("event.boss_window", {"display_switch": result, "display_target": "secondary"})
        return "restored"

    def _restore_before_capture(self, stop_event):
        # A whole candidate holds the UI lock. Hand the move to that same
        # thread before reading fresh bounds, never between a click and its receipt.
        if not self._display_recovering:
            return False
        deadline = time.monotonic() + 8
        generation = self._display_generation
        while (self._display_recovering and self._secondary_requested and not stop_event.is_set()
               and generation == self._display_generation and time.monotonic() < deadline):
            if self._display_restore_ready == generation:
                with self._boss_ui_lock:
                    try:
                        return self._finish_display_restore(generation, "capture") == "restored"
                    except Exception as exc:
                        self.log("warn", "boss_electron", f"vdd_capture_restore_error={type(exc).__name__}")
                        return False
            stop_event.wait(.1)
        return False

    def _recover_virtual_output(self, session, generation):
        import virtual_display as vdd

        def wanted():
            with self._lock:
                return (not self._exit_cleaned_up and self._secondary_requested and self._display_side == "secondary"
                        and generation == self._display_generation)

        try:
            # Display enumeration can briefly report just the primary during a mode change.
            if session.stop.wait(1.0) or not wanted():
                return
            # Restore only our virtual output. Never detach or realign an external monitor.
            for delay in (0, 3, 10):
                if delay:
                    time.sleep(delay)
                if not wanted():
                    return
                try:
                    if not vdd.is_virtual_active():
                        monitors = self.boss.list_display_monitors()
                        if len(monitors) != 1 or not monitors[0].get("is_primary"):
                            return
                        if not wanted():
                            return
                        activation = vdd.activate_virtual_display(hwnd=session.hwnd)
                        if activation.get("state") == "physical":
                            return
                        vdd.observe_desktop_output(self.log, self._on_virtual_output_lost)
                    # The candidate thread can also perform the move at its next capture.
                    self._display_restore_ready = generation
                    self.log("info", "boss_electron", "vdd_output_ready waiting_for_window_move")
                    deadline = time.monotonic() + 90
                    while wanted() and time.monotonic() < deadline:
                        if self._display_restore_ready != generation:
                            return
                        if not self._boss_ui_lock.acquire(timeout=.5):
                            continue
                        try:
                            outcome = self._finish_display_restore(generation, "watchdog")
                            if outcome != "retry":
                                return
                            self._display_restore_ready = None
                            break
                        finally:
                            self._boss_ui_lock.release()
                except Exception as exc:
                    self.log("warn", "boss_electron", f"vdd_recovery_retry error={type(exc).__name__}")
            if wanted():
                self.log("warn", "boss_electron", "vdd_recovery_incomplete 请检查虚拟副屏")
        finally:
            with self._lock:
                self._display_restore_ready = None
                self._display_recovering = False

    def _set_background_button(self, hide):
        # Only the server chooses a window. Ignore caller-supplied HWNDs and PIDs.
        window = None
        if hide:
            if self._terminating.is_set() or self._exit_cleaned_up or self.anomaly_monitor.active_alert:
                return False, "请先处理托管提示，再进入后台运行"
            window = self.boss.bound_window
            if window is None and self._boss_ui_lock.acquire(timeout=.25):
                try:
                    candidates = self.boss.find_main_windows()
                    if len(candidates) == 1 and not self.boss.is_window_offscreen(
                            candidates[0], self.boss.list_display_monitors()):
                        self.boss.detect_state(ax_timeout_s=.4)
                        window = self.boss.bound_window
                finally:
                    self._boss_ui_lock.release()
            if not window or not window.is_visible or window.is_iconic:
                return False, "请先打开并还原 BOSS 主窗口"
        ok = self._taskbar.set_background(window)
        self._display_revision = time.monotonic_ns() // 1000
        if not ok:
            return False, "窗口显示状态未确认，请稍后重试"
        return True, ("BOSS 已转入后台，可从悬浮看板恢复" if hide else "已恢复 BOSS 窗口和任务栏图标")

    def _rpc_run_switch_display(self, params: dict[str, Any], *, smart_window=None) -> dict[str, Any]:
        requested = str(params.get("target") or "").strip().lower()
        if requested in ("background", "show_taskbar"):
            ok, message = self._set_background_button(requested == "background")
            return {**self._rpc_run_status({}), "ok": ok, "message": message}
        if requested == "primary" or (not requested and self._display_side == "secondary"):
            if self._taskbar.background:
                self._taskbar.set_background(None)
            else:
                self._taskbar.release()
        with self._lock:
            self._display_generation += 1
            generation = self._display_generation
            self._secondary_requested = False
        run_id = params.get("run_id") or self._active_run_id
        if self._display_switcher is not None:
            with contextlib.closing(self._open_ledger()) as db:
                result = dict(self._display_switcher(db, str(run_id or "")))
                ok = bool(result.get("ok", True))
                if ok:
                    self._display_side = (
                        "secondary"
                        if (
                            result.get("display") == "副屏"
                            or result.get("display_target") == "secondary"
                            or result.get("on_secondary_display") is True
                        )
                        else "primary"
                    )
                    self._display_revision = time.monotonic_ns() // 1000
                    self.anomaly_monitor.update_boss_display_side(self._display_side == "secondary")
                    self._taskbar.refresh()
                status_snapshot = self._run_summary(db, str(run_id)) if run_id else self._idle_run_status()
            merged = {
                **status_snapshot,
                **result,
                "ok": ok,
                "display_target": self._display_side,
                "display_revision": self._display_revision,
                "on_secondary_display": self._display_side == "secondary",
            }
            self.emit_event("event.boss_window", {"display_switch": result, "display_target": self._display_side})
            return merged

        # Standby & active runs both switch directly via BOSS Electron HWND + Win32 monitor enumeration.
        target_arg = str(params.get("target") or "").strip().lower() or None
        if target_arg == "primary" or (not target_arg and self._display_side == "secondary"):
            self._smart_manual_primary = True
        if target_arg == "secondary":
            result = (self._switch_to_secondary_display() if smart_window is None
                      else self._switch_to_secondary_display(smart_window=smart_window))
        else:
            acquired = self._boss_ui_lock.acquire(timeout=2.0)
            try:
                result = dict(self.boss.switch_display(target=target_arg))
            finally:
                if acquired:
                    self._boss_ui_lock.release()
        # Defensive guard: target=='primary' must never fail with no_secondary_display on single-monitor hosts.
        if target_arg == "primary" and not result.get("ok") and str(result.get("code") or "") == "no_secondary_display":
            recall_fn = getattr(self.boss, "recall_to_primary", None)
            if callable(recall_fn):
                recall_res = dict(recall_fn())
                if recall_res.get("ok"):
                    result = {
                        **recall_res,
                        "ok": True,
                        "display_target": "primary",
                        "display": "主屏",
                        "on_secondary_display": False,
                        "message": "BOSS 已安全回到主屏",
                    }
                else:
                    result = {
                        "ok": True,
                        "state": "primary_guaranteed",
                        "display_target": "primary",
                        "display": "主屏",
                        "on_secondary_display": False,
                        "message": "BOSS 已在主屏（当前为单屏模式）",
                    }
            else:
                result = {
                    "ok": True,
                    "state": "primary_guaranteed",
                    "display_target": "primary",
                    "display": "主屏",
                    "on_secondary_display": False,
                    "message": "BOSS 已在主屏",
                }
        ok = bool(result.get("ok", False))
        if ok:
            self._display_side = (
                "secondary"
                if (
                    result.get("display_target") == "secondary"
                    or result.get("on_secondary_display") is True
                    or result.get("display") == "副屏"
                )
                else "primary"
            )
            self._display_revision = time.monotonic_ns() // 1000
            self.anomaly_monitor.update_boss_display_side(self._display_side == "secondary")
            self._taskbar.refresh()
            if self._display_side == "secondary":
                with self._lock:
                    if self._display_generation == generation:
                        self._secondary_requested = True
                import virtual_display as vdd
                vdd.observe_desktop_output(self.log, self._on_virtual_output_lost)
            if self._display_side == "primary":
                post = self._finalize_primary_display_return(hwnd_hint=int(result.get("hwnd") or 0))
                result["virtual_display_closed"] = False
                if "brought_to_foreground" in post:
                    result["brought_to_foreground"] = bool(
                        result.get("brought_to_foreground") or post["brought_to_foreground"]
                    )

        if run_id:
            with contextlib.closing(self._open_ledger()) as db:
                status_snapshot = self._run_summary(db, str(run_id))
        else:
            status_snapshot = self._idle_run_status()

        if ok and self._display_side == "secondary" and params.get("source") == "sidebar":
            hidden, message = self._set_background_button(True)
            if not hidden:
                result["message"] = "BOSS 已移至副屏。" + message
        merged = {
            **status_snapshot,
            **result,
            "ok": ok,
            "display_target": self._display_side,
            "display_revision": self._display_revision,
            "on_secondary_display": self._display_side == "secondary",
            "background_hidden": self._taskbar.background,
        }
        self.emit_event("event.boss_window", {"display_switch": result, "display_target": self._display_side})
        if ok:
            self.emit_event("event.run_state", merged)
        logged_target = target_arg or self._display_side
        source = params.get("source")
        if source not in ("tray", "hud", "sidebar", "hosting"):
            source = "rpc"
        self.log(
            "info" if ok else "warn",
            "boss_electron",
            f"switch_display ok={ok} target={logged_target} actual={self._display_side} code={result.get('code', '')} source={source}",
        )
        if not ok and str(result.get("code") or "") != "no_secondary_display":
            self._safe_auto_report(
                trigger_stage="display_switch",
                error_type="display_error",
                severity="warning",
                title=f"切屏操作失败：{result.get('code') or 'switch_failed'}",
                message=str(result.get("message") or ""),
                context_json={"target": str(target_arg or ""), "code": result.get("code")},
            )
        return merged

    def _greeting_record_source(self, db: Any) -> str:
        columns = {r[1] for r in db.execute("PRAGMA table_info(assessments)")}
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        has_progress = "candidate_progress" in tables
        assessed_at = "COALESCE(a.assessed_at, a.updated_at)" if "assessed_at" in columns else "a.updated_at"
        resume_img_col = "a.resume_image_path" if "resume_image_path" in columns else "NULL AS resume_image_path"
        elec_fallback = "CASE WHEN COALESCE(a.electronic_enabled, 0) = 1 THEN 1 ELSE 0 END" if "electronic_enabled" in columns else "1"
        if has_progress:
            elec_col = (
                "CASE WHEN cp.run_id IS NOT NULL THEN "
                "CASE WHEN cp.electronic_opened_at IS NOT NULL THEN 1 ELSE 0 END "
                f"ELSE {elec_fallback} END AS electronic_opened"
            )
            progress_join = "LEFT JOIN candidate_progress cp ON cp.run_id = a.run_id AND cp.candidate_hash = a.candidate_hash"
        else:
            elec_col = f"{elec_fallback} AS electronic_opened"
            progress_join = ""
        modern = f"""
            SELECT a.run_id, a.candidate_hash, a.candidate_name,
                   {assessed_at} AS assessed_at, a.updated_at,
                   a.electronic_score, a.overall_score, COALESCE(NULLIF(a.decision, ''), 'review') AS decision,
                   a.pros, a.cons, a.electronic_evidence, {resume_img_col}, ri.position AS run_position,
                   NULL AS audit_id, NULL AS detail, a.rowid AS ordinal, ownership.owner AS record_owner,
                   {elec_col}
            FROM assessments a LEFT JOIN run_identity ri ON ri.run_id = a.run_id
            {progress_join}
            LEFT JOIN greeting_record_owners ownership
                ON ownership.run_id = a.run_id AND ownership.record_key = a.candidate_hash
        """
        exclude_assessed = """
            AND NOT EXISTS (
                SELECT 1 FROM assessments a JOIN greeting_record_owners ao
                ON ao.run_id = a.run_id AND ao.record_key = a.candidate_hash
                WHERE a.run_id = ra.run_id AND ao.owner = ownership.owner
            )
        """ if columns else ""
        legacy = f"""
            SELECT ra.run_id, NULL AS candidate_hash, '' AS candidate_name, ra.at AS assessed_at,
                   ra.at AS updated_at, NULL AS electronic_score, NULL AS overall_score,
                   SUBSTR(ra.event, 11) AS decision, NULL AS pros, NULL AS cons,
                   NULL AS electronic_evidence, NULL AS resume_image_path, ri.position AS run_position, ra.id AS audit_id,
                   ra.detail, ra.id AS ordinal, ownership.owner AS record_owner,
                   CASE WHEN ra.event = 'candidate_sent' THEN 1 ELSE 0 END AS electronic_opened
            FROM run_audit ra LEFT JOIN run_identity ri ON ri.run_id = ra.run_id
            LEFT JOIN greeting_record_owners ownership
                ON ownership.run_id = ra.run_id AND ownership.record_key = 'audit:' || ra.id
            WHERE ra.event IN ('candidate_sent', 'candidate_skipped', 'candidate_review', 'candidate_unknown')
            {exclude_assessed}
        """
        return modern + " UNION ALL " + legacy if columns else legacy

    def _query_greeting_records(
        self, db: Any, *, run_id: str | None = None, decision: str | None = None,
        limit: int = 100, offset: int = 0, day: str | None = None, empty: bool = False,
        source: str | None = None, business_names: bool = False, record_owner: str | None = None,
        ambiguous_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        if record_owner is None:
            record_owner = self._business_record_access()[2]
        if empty or not record_owner:
            return []
        where, args = self._greeting_scope_filter(run_id, day)
        where += " AND record_owner = ?"
        args.append(record_owner)
        if decision and decision != "all":
            where += " AND decision = ?"
            args.append(decision)
        # Old name observations use only the first twelve characters. Check across
        # the owner's entire run even if the other row falls outside this page.
        collision = """EXISTS (SELECT 1 FROM greeting_record_owners AS peer
            WHERE peer.run_id = history.run_id AND peer.owner = history.record_owner
            AND peer.record_key BETWEEN SUBSTR(history.candidate_hash, 1, 12)
                                    AND SUBSTR(history.candidate_hash, 1, 12) || CHAR(1114111)
            AND SUBSTR(peer.record_key, 1, 12) = SUBSTR(history.candidate_hash, 1, 12)
            AND peer.record_key <> history.candidate_hash)""" if ambiguous_ids is not None else "0"
        rows = db.execute(
            f"""SELECT *, {collision} AS id_collision FROM ({source or self._greeting_record_source(db)}) AS history WHERE {where}
                ORDER BY COALESCE(JULIANDAY(assessed_at), 0) DESC, assessed_at DESC,
                         audit_id IS NULL DESC, ordinal DESC LIMIT ? OFFSET ?""",
            (*args, limit, offset),
        )
        records: list[dict[str, Any]] = []
        for r in rows:
            if r["audit_id"] is None:
                ev: dict[str, Any] = {}
                raw_ev = r["electronic_evidence"]
                if isinstance(raw_ev, str) and raw_ev.strip().startswith("{"):
                    try:
                        parsed_ev = json.loads(raw_ev)
                        if isinstance(parsed_ev, dict):
                            ev = parsed_ev
                    except ValueError:
                        pass
                dec = str(r["decision"] or ev.get("decision") or "review")
                if dec == "pending":
                    ev["reason_zh"] = "已打开简历，暂无最终判断" if r["electronic_opened"] else "已读取列表，暂无最终判断"
                reason_code = str(ev.get("reason_code") or "")
                hits = ev.get("hits") if isinstance(ev.get("hits"), list) else (
                    [x.strip() for x in str(r["pros"] or "").split("、") if x.strip()]
                )
                neg_hits = ev.get("negative_hits") if isinstance(ev.get("negative_hits"), list) else []
                score_val = (
                    ev["score"]
                    if "score" in ev
                    else (r["electronic_score"] if r["electronic_score"] is not None else r["overall_score"])
                )
                reason_zh = str(r["cons"] or ev.get("reason_zh") or electron_greeting_loop.format_decision_reason_zh(reason_code, dec))
                if (
                    dec != "sent"
                    and ("符合要求" in reason_zh or "分值达标" in reason_zh)
                    and "试运行" not in reason_zh
                    and "未真实点击" not in reason_zh
                ):
                    reason_zh = electron_greeting_loop.format_decision_reason_zh(
                        reason_code,
                        dec,
                        score_detail={"score": score_val, "hits": hits, "negative_hits": neg_hits},
                    )
                reason_zh = re.sub(r"(\d+(?:\.\d+)?)_days\s*内", r"\1 天内", reason_zh)
                reason_zh = re.sub(r"(\d+(?:\.\d+)?)_days", r"\1 天", reason_zh)
                stored_name = str(r["candidate_name"] or ev.get("candidate_name") or "").strip()
                record_id = f"{r['run_id']}:{r['candidate_hash'][:12]}"
                if ambiguous_ids is not None:
                    candidate = ev.get("candidate_id")
                    if r["id_collision"] or (candidate and hashlib.sha256(
                            f"{r['run_id']}\x00{candidate}".encode()).hexdigest() != r["candidate_hash"]):
                        ambiguous_ids.add(record_id)
                is_placeholder_name = (
                    not stored_name
                    or stored_name == "候选人"
                    or stored_name.startswith(("候选人#", "历史记录#", "姓名未", "未知候选人"))
                )
                if is_placeholder_name:
                    raw_ev_alias = str(ev.get("candidate_alias") or "").strip()
                    if raw_ev_alias and raw_ev_alias != "候选人" and not raw_ev_alias.startswith(("候选人#", "历史记录#", "姓名未", "未知候选人")):
                        stored_name = raw_ev_alias
                        is_placeholder_name = False
                name_state = "missing" if is_placeholder_name else "source_full"
                fallback_alias = f"候选人#{str(r['candidate_hash'])[:6]}"
                exact_display = "" if is_placeholder_name else llm_client.redact_pii(stored_name)
                alias = exact_display or fallback_alias
                records.append(
                    {
                        "id": record_id,
                        "run_id": str(r["run_id"] or ""),
                        "timestamp": str(r["assessed_at"] or r["updated_at"] or ""),
                        "candidate_name": exact_display if business_names else "",
                        "candidate_display_name": exact_display,
                        "candidate_name_state": name_state if business_names else ("source_full" if exact_display else "missing"),
                        "chat_link_state": "unlinked",
                        "candidate_alias": alias,
                        "job_title": str(ev.get("job_title") or r["run_position"] or ""),
                        "decision": dec,
                        "score": score_val,
                        "hits": hits[:12],
                        "negative_hits": neg_hits[:12],
                        "reason_code": reason_code,
                        "reason_zh": llm_client.redact_pii(reason_zh)[:200],
                        "duration_seconds": ev.get("duration_seconds"),
                        "ai_decision": str(ev.get("ai_decision") or ""),
                        "display": str(ev.get("display") or ""),
                        "display_label": str(ev.get("display_label") or ""),
                        "resume_image_path": str(ev.get("resume_image_path") or r["resume_image_path"] or "") or None,
                        "resume_image_url": str(ev.get("resume_image_url") or ev.get("asset_url") or "") or None,
                        "resume_summary": str(ev.get("resume_summary") or ev.get("electronic_text_preview") or "") or None,
                        "resume_highlights": ev.get("resume_highlights") if isinstance(ev.get("resume_highlights"), dict) else None,
                        "candidate_uid": str(ev.get("candidate_uid") or ev.get("candidate_id") or "") or None,
                        "native_candidate_id": str(ev.get("native_candidate_id") or "") or None,
                        "native_geek_id": str(ev.get("native_geek_id") or ev.get("geek_id") or "") or None,
                    }
                )
            else:
                dec = r["decision"]
                raw_reason = str(r["detail"] or "")
                records.append(
                    {
                        "id": f"audit-{r['audit_id']}",
                        "run_id": str(r["run_id"] or ""),
                        "timestamp": str(r["assessed_at"] or ""),
                        "candidate_name": "",
                        "candidate_name_state": "missing",
                        "chat_link_state": "unlinked",
                        "candidate_alias": f"历史记录#{r['audit_id']}",
                        "job_title": str(r["run_position"] or ""),
                        "decision": dec,
                        "score": None,
                        "hits": [],
                        "negative_hits": [],
                        "reason_code": raw_reason,
                        "reason_zh": electron_greeting_loop.format_decision_reason_zh(raw_reason, dec),
                        "duration_seconds": None,
                        "ai_decision": "",
                    }
                )
        return records

    def _safe_recent_greeting_records(self, *, limit: int = 10, record_owner: str = "") -> list[dict[str, Any]]:
        try:
            with contextlib.closing(self._open_ledger()) as db:
                return self._query_greeting_records(db, limit=limit, record_owner=record_owner, business_names=True)
        except Exception:
            return []

    def _safe_build_recent_hr_records_by_scope(
        self, *, record_owner: str = "", limit: int = 10
    ) -> dict[str, list[dict[str, Any]]]:
        try:
            with contextlib.closing(self._open_ledger()) as db:
                return self._build_recent_hr_records_by_scope(
                    db, record_owner=record_owner, current_run_id=self._active_run_id, limit=limit
                )
        except Exception:
            return {"session": [], "today": [], "total": []}

    def _reply_initiation_label(self, row: dict[str, Any], *, record_owner: str) -> str:
        """Classify a reply by who sent the first local conversation message."""
        try:
            db_path = getattr(self.auto_reply_controller, "reply_db_path", None)
            if not db_path or not Path(db_path).exists():
                return "主动招呼"
            clauses: list[str] = []
            args: list[Any] = [record_owner, record_owner]
            conv_id = str(row.get("conversation_id") or "").strip()
            conv_key = str(row.get("conversation_key") or "").strip()
            uid = str(row.get("candidate_uid") or "").strip()
            name = str(row.get("candidate_name") or "").strip()
            job = str(row.get("job_title") or "").strip()
            if conv_id:
                clauses.append("conv_id = ?")
                args.append(conv_id)
            if conv_key:
                clauses.append("conversation_key = ?")
                args.append(conv_key)
            if uid:
                clauses.append("candidate_uid = ?")
                args.append(uid)
            if name:
                if job:
                    clauses.append("(candidate_name = ? AND (job_title = '' OR job_title = ?))")
                    args.extend([name, job])
                else:
                    clauses.append("candidate_name = ?")
                    args.append(name)
            if not clauses:
                return "主动招呼"
            with contextlib.closing(sqlite3.connect(f"file:{Path(db_path)}?mode=ro", uri=True, timeout=1.5)) as rdb:
                rdb.row_factory = sqlite3.Row
                tables = {str(r[0]) for r in rdb.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                if "conversation_messages" not in tables:
                    return "主动招呼"
                where = " OR ".join(clauses)
                first = rdb.execute(
                    "SELECT direction FROM conversation_messages "
                    "WHERE (? = '' OR record_owner = '' OR record_owner = ?) "
                    f"AND ({where}) ORDER BY sequence_no ASC, id ASC LIMIT 1",
                    args,
                ).fetchone()
                if first and str(first[0] or "").strip().lower() == "candidate":
                    return "牛人联系"
        except Exception:
            pass
        return "主动招呼"

    def _build_recent_hr_records_by_scope(
        self,
        db: sqlite3.Connection,
        *,
        record_owner: str,
        current_run_id: str | None = None,
        limit: int = 10,
    ) -> dict[str, list[dict[str, Any]]]:
        """Build unified reverse-chronological 10-item HR feed (greeting + reply/followup/takeover) per scope."""
        empty_scopes: dict[str, list[dict[str, Any]]] = {"session": [], "today": [], "total": []}
        if not record_owner and not current_run_id:
            return empty_scopes

        today_str = self._records_today()
        session_runs = set(getattr(self, "_session_run_ids", set()) or set())
        if current_run_id:
            session_runs.add(str(current_run_id))
        session_start = float(getattr(self, "_started_at", 0.0) or 0.0)
        cn_tz = timezone(timedelta(hours=8))

        def _fmt_time_short(dt_val: datetime | None, raw_s: str = "") -> str:
            if dt_val is not None:
                dt_cn = dt_val.astimezone(cn_tz)
                if dt_cn.date().isoformat() == today_str:
                    return dt_cn.strftime("%H:%M")
                return dt_cn.strftime("%m-%d %H:%M")
            s = str(raw_s or "").strip()
            return s[11:16] if len(s) >= 16 else s[:16]

        name_store, owner_stamp, verified_account = self._business_record_access()
        eff_owner = record_owner or verified_account

        # 1. Greeting records
        greet_items: list[dict[str, Any]] = []
        with contextlib.suppress(Exception):
            greet_items = self._query_greeting_records(
                db,
                limit=max(40, limit * 4),
                record_owner=eff_owner,
                business_names=True,
                run_id=current_run_id if not eff_owner else None,
            )
        if greet_items and eff_owner:
            with contextlib.suppress(Exception):
                with candidate_name_reader(name_store, owner_stamp, eff_owner) as g_reader:
                    if g_reader:
                        for g_item in greet_items:
                            g_name, g_conv = g_reader.resolve(
                                g_item["id"],
                                source_name=g_item.get("candidate_name") or "",
                                alias=g_item.get("candidate_alias") or "",
                            )
                            if g_name:
                                g_item.update(
                                    candidate_name=g_name,
                                    candidate_display_name=g_name,
                                    candidate_alias=g_name,
                                    candidate_name_state="source_full",
                                )
                            if g_conv:
                                g_item["conversation_key"] = g_conv

        # 2. Reply & Follow-up & Pending Takeover records
        ex_status_map: dict[str, Any] = {}
        conv_id_map: dict[tuple[str, str], str] = {}
        prefs_data: dict[str, Any] = {}
        with contextlib.suppress(Exception):
            prefs = self._open_reply_preferences()
            if isinstance(prefs.data, dict):
                prefs_data = prefs.data
                if isinstance(prefs_data.get("conversation_exchange_status"), dict):
                    ex_status_map.update(prefs_data["conversation_exchange_status"])
        if eff_owner and hasattr(self.auto_reply_controller, "load_conversation_exchange_map"):
            with contextlib.suppress(Exception):
                ex_status_map.update(self.auto_reply_controller.load_conversation_exchange_map(record_owner=eff_owner))
        if eff_owner and hasattr(self.auto_reply_controller, "lookup_conversation_id_map"):
            with contextlib.suppress(Exception):
                conv_id_map = self.auto_reply_controller.lookup_conversation_id_map(record_owner=eff_owner)

        raw_replies = self._iter_deduped_sent_replies(eff_owner)
        raw_replies.sort(key=lambda entry: entry[0], reverse=True)
        reply_items: list[tuple[float, str, dict[str, Any], dict[str, Any]]] = []
        for idx, (ts_val, day_str, row) in enumerate(raw_replies[: max(40, limit * 4)]):
            record_id = str(row.get("id") or f"reply-{idx}")
            name = full_name(row.get("candidate_name")) if row.get("source_name_masked") is not True else ""
            src_name = str(row.get("candidate_name") or "").strip()
            if not name and src_name and src_name != "候选人" and not src_name.startswith(("候选人#", "未知")):
                name = src_name
            ex_details = record_linking.resolve_reply_exchange_details(row, exchange_status_map=ex_status_map)
            q_sum_raw = str(row.get("question_summary") or row.get("question") or "")
            raw_reply_src = str(row.get("reply_source") or row.get("source") or "").strip()
            norm_src = record_linking.normalize_reply_source(
                raw_reply_src,
                question_summary=q_sum_raw,
                needs_verification=bool(row.get("needs_verification")),
            )
            src_label = record_linking.format_reply_source_label(norm_src)
            raw_track = str(row.get("knowledge_track") or "公开轨 (external)").replace("自动 RAG", "托管回复")
            row_job = str(row.get("job_title") or row.get("job") or "")
            resolved_conv_id = (
                str(row.get("conversation_id") or "").strip()
                or str(row.get("conversation_key") or "").strip()
                or (conv_id_map.get((name, row_job)) if name else "")
                or (conv_id_map.get((name, "")) if name else "")
                or ""
            )
            sent_obj: dict[str, Any] = {
                "id": record_id,
                "run_id": str(row.get("run_id") or "") or None,
                "timestamp": str(row.get("timestamp") or row.get("sent_at") or ""),
                "sent_at": str(row.get("sent_at") or "") or None,
                "candidate_alias": str(name or row.get("candidate_alias") or row.get("candidate") or "候选人"),
                "candidate_name": name or None,
                "candidate_display_name": name or None,
                "source_name_masked": False if name else None,
                "account_key": str(row.get("account_key") or "") or None,
                "conversation_key": str(row.get("conversation_key") or "") or None,
                "conversation_id": resolved_conv_id or None,
                "candidate_uid": str(row.get("candidate_uid") or "") or None,
                "job_title": row_job,
                "question_summary": llm_client.redact_pii(q_sum_raw)[:160],
                "reply_text": llm_client.redact_pii(str(row.get("reply_text") or row.get("reply") or ""))[:240],
                "reply_source": norm_src,
                "reply_source_label": src_label,
                "knowledge_track": raw_track,
                "wechat_exchanged": bool(ex_details["wechat_exchanged"]),
                "phone_exchanged": bool(ex_details["phone_exchanged"]),
                "resume_exchanged": bool(ex_details["resume_exchanged"]),
                "exchanged_wechat": ex_details.get("exchanged_wechat"),
                "exchanged_phone": ex_details.get("exchanged_phone"),
                "exchanged_resume": ex_details.get("exchanged_resume"),
            }
            sent_obj["conversation_origin_label"] = self._reply_initiation_label(
                {**row, "conversation_id": resolved_conv_id, "job_title": row_job},
                record_owner=eff_owner,
            )
            reply_items.append((ts_val, day_str, row, sent_obj))

        if reply_items and eff_owner:
            with contextlib.suppress(Exception):
                with candidate_name_reader(name_store, owner_stamp, eff_owner) as r_reader:
                    if r_reader:
                        for _, _, _, sent_obj in reply_items:
                            r_name, _ = r_reader.resolve(
                                sent_obj["id"],
                                conversation_key=str(sent_obj.get("conversation_key") or ""),
                                source_name=str(sent_obj.get("candidate_name") or ""),
                                alias=str(sent_obj.get("candidate_alias") or ""),
                                allow_record=not sent_obj.get("candidate_uid"),
                            )
                            if r_name:
                                sent_obj.update(
                                    candidate_name=r_name,
                                    candidate_display_name=r_name,
                                    candidate_alias=r_name,
                                    source_name_masked=False,
                                )

        if greet_items and reply_items:
            with contextlib.suppress(Exception):
                reply_links, _ = record_linking.link_greetings_and_replies(
                    greet_items,
                    [s_obj for _, _, _, s_obj in reply_items],
                    exchange_status_map=ex_status_map,
                )
                for _, _, _, s_obj in reply_items:
                    r_link = reply_links.get(str(s_obj.get("id") or ""))
                    if r_link:
                        s_obj["greeted"] = True
                        s_obj["greeted_at"] = r_link.get("greeted_at")
                        s_obj["greet_job_title"] = r_link.get("greet_job_title")
                        s_obj["greet_score"] = r_link.get("greet_score")
                        s_obj["greet_record"] = r_link.get("greet_record")

        takeovers_flat: list[dict[str, Any]] = []
        if eff_owner:
            with contextlib.suppress(Exception):
                takeovers_raw = self._read_reply_takeovers(eff_owner, preferences=prefs_data)
                with candidate_name_reader(name_store, owner_stamp, eff_owner) as tk_reader:
                    def _tk_name(key: str) -> str | None:
                        if tk_reader is None:
                            return None
                        return tk_reader.resolve(key)[0] or None

                    takeovers_flat = self._flatten_takeovers(takeovers_raw, handoff_name=_tk_name)

        buckets: dict[str, list[tuple[float, int, dict[str, Any]]]] = {
            "session": [],
            "today": [],
            "total": [],
        }
        seq = 0

        for g in greet_items:
            seq += 1
            raw_ts = str(g.get("timestamp") or "")
            dt = self._record_timestamp(raw_ts)
            ts = dt.timestamp() if dt is not None else 0.0
            day_val = self._timestamp_to_cn_date(raw_ts)
            in_session = (str(g.get("run_id") or "") in session_runs) or (
                dt is not None and ts >= (session_start - 1.0)
            )
            in_today = day_val == today_str
            dec = str(g.get("decision") or "skipped")
            if dec == "sent":
                st_lbl, st_tone = "已招呼", "sent"
            elif dec == "review":
                st_lbl, st_tone = "转人工", "review"
            elif dec == "unknown":
                st_lbl, st_tone = "待确认", "review"
            else:
                st_lbl, st_tone = "已跳过", "skipped"
            disp_name = (
                str(g.get("candidate_display_name") or "").strip()
                or str(g.get("candidate_name") or "").strip()
                or str(g.get("candidate_alias") or "").strip()
                or "候选人"
            )
            entry = {
                "id": f"greet:{g.get('id')}",
                "kind": "greeting",
                "type_label": "招呼",
                "status_code": dec,
                "status_label": st_lbl,
                "status_tone": st_tone,
                "candidate_name": disp_name,
                "job_title": str(g.get("job_title") or ""),
                "timestamp": raw_ts,
                "time_label": _fmt_time_short(dt, raw_ts),
                "summary_zh": str(g.get("reason_zh") or "判定已记录"),
                "exchange_badges": [],
                "greeting_record": g,
                "reply_record": None,
                "takeover_item": None,
            }
            buckets["total"].append((ts, -seq, entry))
            if in_today:
                buckets["today"].append((ts, -seq, entry))
            if in_session:
                buckets["session"].append((ts, -seq, entry))

        for ts_val, day_str, raw_row, s_obj in reply_items:
            seq += 1
            dt = self._record_timestamp(str(s_obj.get("sent_at") or s_obj.get("timestamp") or ""))
            row_run = str(raw_row.get("run_id") or "").strip()
            in_session = bool(
                (current_run_id and row_run == str(current_run_id))
                or (session_runs and row_run in session_runs)
                or (ts_val >= (session_start - 1.0))
            )
            in_today = day_str == today_str
            raw_src_l = str(raw_row.get("reply_source") or raw_row.get("source") or "").lower()
            track_s = str(s_obj.get("knowledge_track") or "")
            is_followup = ("followup" in raw_src_l) or ("追问" in track_s) or ("跟进" in track_s)
            ex_badges: list[str] = []
            if s_obj.get("wechat_exchanged"):
                ex_badges.append("已换微信")
            if s_obj.get("phone_exchanged"):
                ex_badges.append("已换电话")
            if s_obj.get("resume_exchanged"):
                ex_badges.append("已换简历")
            st_lbl = "跟进回复" if is_followup else "已回复"
            st_code = "followup_replied" if is_followup else "replied"
            disp_name = (
                str(s_obj.get("candidate_display_name") or "").strip()
                or str(s_obj.get("candidate_name") or "").strip()
                or str(s_obj.get("candidate_alias") or "").strip()
                or "候选人"
            )
            rep_txt = str(s_obj.get("reply_text") or "").strip()
            if ex_badges and not rep_txt:
                summary_zh = "、".join(ex_badges)
            elif ex_badges:
                summary_zh = f"{'·'.join(ex_badges)}｜{rep_txt}"
            else:
                summary_zh = rep_txt or "已自动发送回复"
            entry = {
                "id": f"reply:{s_obj.get('id')}",
                "kind": "reply",
                "type_label": str(s_obj.get("conversation_origin_label") or "主动招呼"),
                "status_code": st_code,
                "status_label": st_lbl,
                "status_tone": "sent",
                "candidate_name": disp_name,
                "job_title": str(s_obj.get("job_title") or ""),
                "timestamp": str(s_obj.get("sent_at") or s_obj.get("timestamp") or ""),
                "time_label": _fmt_time_short(dt, str(s_obj.get("timestamp") or "")),
                "summary_zh": summary_zh[:160],
                "exchange_badges": ex_badges,
                "greeting_record": None,
                "reply_record": s_obj,
                "takeover_item": None,
            }
            buckets["total"].append((ts_val, -seq, entry))
            if in_today:
                buckets["today"].append((ts_val, -seq, entry))
            if in_session:
                buckets["session"].append((ts_val, -seq, entry))

        for tk in takeovers_flat:
            seq += 1
            ts_f = float(tk.get("updated_at_ts") or 0.0)
            dt_tk = datetime.fromtimestamp(ts_f, tz=cn_tz) if ts_f > 0 else self._record_timestamp(str(tk.get("created_at_iso") or ""))
            if ts_f <= 0 and dt_tk is not None:
                ts_f = dt_tk.timestamp()
            in_session = ts_f >= (session_start - 1.0)
            in_today = dt_tk is not None and dt_tk.astimezone(cn_tz).date().isoformat() == today_str
            disp_name = (
                str(tk.get("candidate_display_name") or "").strip()
                or str(tk.get("candidate_name") or "").strip()
                or str(tk.get("candidate_alias") or "").strip()
                or "候选人"
            )
            reason_raw = str(tk.get("reason") or "需人工接管跟进").strip()
            entry = {
                "id": f"takeover:{tk.get('id')}",
                "kind": "reply",
                "type_label": "回复",
                "status_code": "takeover",
                "status_label": "待接管",
                "status_tone": "review",
                "candidate_name": disp_name,
                "job_title": str(tk.get("job_title") or ""),
                "timestamp": str(tk.get("created_at_iso") or tk.get("created_at") or ""),
                "time_label": _fmt_time_short(dt_tk, str(tk.get("created_at") or "")),
                "summary_zh": reason_raw[:160],
                "exchange_badges": [],
                "greeting_record": None,
                "reply_record": None,
                "takeover_item": tk,
            }
            buckets["total"].append((ts_f, -seq, entry))
            if in_today:
                buckets["today"].append((ts_f, -seq, entry))
            if in_session:
                buckets["session"].append((ts_f, -seq, entry))

        out: dict[str, list[dict[str, Any]]] = {}
        for sc_key, entries in buckets.items():
            entries.sort(key=lambda pair: (pair[0], pair[1]), reverse=True)
            out[sc_key] = [pair[2] for pair in entries[: max(1, int(limit))]]
        return out

    @staticmethod
    def _record_timestamp(raw: str) -> datetime | None:
        cn_tz = timezone(timedelta(hours=8))
        try:
            dt = datetime.fromisoformat(str(raw or "").strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=cn_tz)
        return dt.astimezone(cn_tz)

    @staticmethod
    def _timestamp_to_cn_date(raw: str) -> str:
        dt = SidecarServer._record_timestamp(raw)
        return dt.date().isoformat() if dt is not None else ""

    @staticmethod
    def _records_scope(params: dict[str, Any]) -> str:
        scope = str(params.get("scope") or "all").strip().lower()
        return scope if scope in ("all", "recent", "today") else "all"

    @staticmethod
    def _records_today() -> str:
        return datetime.now(timezone(timedelta(hours=8))).date().isoformat()

    @staticmethod
    def _greeting_scope_filter(run_id: str | None, day: str | None) -> tuple[str, list[str]]:
        if run_id:
            return "run_id = ?", [run_id]
        if day:
            return "record_business_date(assessed_at) = ?", [day]
        return "1 = 1", []

    def _rpc_run_resume_image(self, params: dict[str, Any]) -> dict[str, Any]:
        raw_path = str(params.get("path") or "").strip()
        if not raw_path:
            return {"ok": False, "code": "missing_path", "message": "未提供本地简历截图路径"}
        candidate = Path(raw_path)
        ext = candidate.suffix.lower()
        mime_map = {
            ".webp": "image/webp",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
        }
        mime = mime_map.get(ext)
        if not mime:
            return {"ok": False, "code": "path_not_allowed", "message": "仅支持读取 WebP/PNG/JPG 简历截图文件"}
        allowed_roots = [
            state_paths.resume_capture_cache_dir().resolve(),
            (state_paths.state_dir() / "resume-archive").resolve(),
        ]
        try:
            if not candidate.exists():
                return {"ok": False, "code": "not_found", "message": "本地简历截图缓存不存在或已清理"}
            linfo = candidate.lstat()
            if not stat.S_ISREG(linfo.st_mode) or bool(getattr(linfo, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                return {"ok": False, "code": "path_not_allowed", "message": "不允许读取非普通文件或符号链接"}
            resolved = candidate.resolve(strict=True)
            in_allowed = any(
                resolved == root or root in resolved.parents
                for root in allowed_roots
            )
            if not in_allowed:
                return {"ok": False, "code": "path_not_allowed", "message": "仅允许读取本机简历截图缓存目录中的图片文件"}
            max_bytes = 12 * 1024 * 1024
            if linfo.st_size > max_bytes:
                return {"ok": False, "code": "file_too_large", "message": "简历截图文件超过 12MB 上限"}
            data = resolved.read_bytes()
        except OSError as exc:
            return {"ok": False, "code": "read_failed", "message": f"读取本地简历截图失败：{exc}"}
        encoded = base64.b64encode(data).decode("ascii")
        return {
            "ok": True,
            "data_url": f"data:{mime};base64,{encoded}",
            "mime_type": mime,
            "byte_size": len(data),
            "path": str(resolved),
        }

    def _rpc_run_greeting_records(self, params: dict[str, Any]) -> dict[str, Any]:
        requested_run = str(params.get("run_id") or "").strip() or None
        decision = str(params.get("decision") or "all").strip().lower()
        scope = self._records_scope(params)
        limit = max(1, min(300, int(params.get("limit") or 100)))
        offset = max(0, int(params.get("offset") or 0))
        name_store, owner, account_key = self._business_record_access(strict=True, require_native=True)
        requested_account = str(params.get("records_account") or "").strip()
        if requested_account and requested_account != account_key:
            raise protocol.ProtocolError(protocol.CONFLICT, "records_identity_changed")
        counts = {"all": 0, "sent": 0, "skipped": 0, "review": 0, "unknown": 0}
        ambiguous_ids = set()
        review_cleared_at = self._greeting_review_cleared_at(account_key)
        review_reminder_count = 0
        with contextlib.closing(self._open_ledger()) as db:
            db.create_function("record_business_date", 1, self._timestamp_to_cn_date)
            db.execute("BEGIN")
            source = self._greeting_record_source(db)
            metric = params.get("dashboard_metric")
            if metric:
                filters = {"judged": "all", "viewed": "all", "greeted": "sent",
                           "skipped": "skipped", "review": "review"}
                if metric not in filters or requested_run or not requested_account:
                    raise protocol.ProtocolError(protocol.INVALID_PARAMS, "invalid_dashboard_filter")
                decision = filters[metric]
                source = self._dashboard_greeting_source(db, source, metric, scope, review_cleared_at)
            recent_nonempty = db.execute(
                f"""SELECT run_id FROM ({source})
                    WHERE record_owner = ? AND record_owner <> '' AND run_id IS NOT NULL AND run_id <> ''
                    GROUP BY run_id
                    ORDER BY MAX(COALESCE(JULIANDAY(assessed_at), 0)) DESC, MAX(ordinal) DESC
                    LIMIT 1""",
                (account_key,),
            ).fetchone()
            recent = recent_nonempty or db.execute("""SELECT runs.run_id FROM runs
                WHERE EXISTS (SELECT 1 FROM greeting_record_owners ownership
                              WHERE ownership.run_id = runs.run_id AND ownership.owner = ? AND ownership.owner <> '')
                ORDER BY started_at DESC, rowid DESC LIMIT 1""", (account_key,)).fetchone()
            active_run = getattr(self, "_active_run_id", None)
            active_has_records = bool(
                account_key
                and active_run
                and db.execute(
                    f"SELECT 1 FROM ({source}) WHERE run_id = ? AND record_owner = ? AND record_owner <> '' LIMIT 1",
                    (active_run, account_key),
                ).fetchone()
            )
            latest_run_id = active_run if active_has_records else (recent[0] if recent else None)
            run_id = requested_run or (latest_run_id if scope == "recent" and not metric else None)
            day = self._records_today() if scope == "today" and not requested_run else None
            empty = scope == "recent" and not run_id and not metric
            where, args = self._greeting_scope_filter(run_id, day)
            where += " AND record_owner = ? AND record_owner <> ''"
            args.append(account_key)
            total_history = db.execute(
                f"SELECT COUNT(*) FROM ({source}) WHERE record_owner = ? AND record_owner <> ''", (account_key,),
            ).fetchone()[0]
            if not empty:
                for key, count in db.execute(f"SELECT decision, COUNT(*) FROM ({source}) WHERE {where} GROUP BY decision", args):
                    counts["all"] += count
                    if key in counts and key != "all":
                        counts[key] = count
            for (r_at,) in db.execute(
                f"SELECT assessed_at FROM ({source}) WHERE decision = 'review' AND record_owner = ? AND record_owner <> ''",
                (account_key,),
            ):
                if review_cleared_at <= 0.0:
                    review_reminder_count += 1
                else:
                    dt_r = self._record_timestamp(str(r_at or ""))
                    if dt_r is not None and dt_r.timestamp() > review_cleared_at:
                        review_reminder_count += 1
            items = self._query_greeting_records(
                db, run_id=run_id, decision=decision, limit=limit, offset=offset, day=day,
                empty=empty, source=source, business_names=True, record_owner=account_key, ambiguous_ids=ambiguous_ids,
            )
        effective_scope = "run" if requested_run else scope
        with candidate_name_reader(name_store, owner, account_key) as reader:
            if reader:
                for item in items:
                    if item["id"] in ambiguous_ids:
                        continue
                    name, conversation_key = reader.resolve(item["id"], source_name=item["candidate_name"],
                                                            alias=item["candidate_alias"])
                    if name:
                        item.update(candidate_name=name, candidate_display_name=name, candidate_alias=name, candidate_name_state="source_full")
                    if conversation_key:
                        item.update(conversation_key=conversation_key, chat_link_state="linked")
        try:
            prefs = self._open_reply_preferences()
            ex_status_map = dict(prefs.data.get("conversation_exchange_status") or {}) if isinstance(prefs.data.get("conversation_exchange_status"), dict) else {}
            if hasattr(self.auto_reply_controller, "load_conversation_exchange_map"):
                with contextlib.suppress(Exception):
                    ex_status_map.update(self.auto_reply_controller.load_conversation_exchange_map(record_owner=account_key))
            owned_replies: list[dict[str, Any]] = []
            seen_rids: set[str] = set()
            for storage_key in ("sent_replies", "reply_records"):
                hist = prefs.data.get(storage_key)
                if not isinstance(hist, list):
                    continue
                for idx, row in reversed(list(enumerate(hist))):
                    if not isinstance(row, dict) or not self._reply_record_matches_account(row, account_key):
                        continue
                    rid = str(row.get("id") or f"{storage_key}-{idx}")
                    if rid in seen_rids:
                        continue
                    seen_rids.add(rid)
                    owned_replies.append({**row, "id": rid})
            _, greet_links = record_linking.link_greetings_and_replies(
                items,
                owned_replies,
                exchange_status_map=ex_status_map,
            )
            for item in items:
                g_link = greet_links.get(str(item.get("id") or ""))
                if g_link:
                    item["replied"] = True
                    item["reply_count"] = int(g_link.get("reply_count") or 0)
                    item["wechat_exchanged"] = bool(g_link.get("wechat_exchanged"))
                    item["phone_exchanged"] = bool(g_link.get("phone_exchanged"))
                    item["resume_exchanged"] = bool(g_link.get("resume_exchanged"))
                    item["exchanged_wechat"] = g_link.get("exchanged_wechat")
                    item["exchanged_phone"] = g_link.get("exchanged_phone")
                    item["exchanged_resume"] = g_link.get("exchanged_resume")
                    item["chat_link_state"] = "linked"
                    if not item.get("conversation_key") and g_link.get("conversation_key"):
                        item["conversation_key"] = g_link["conversation_key"]
                else:
                    item.setdefault("replied", False)
                    item.setdefault("reply_count", 0)
                    item.setdefault("wechat_exchanged", False)
                    item.setdefault("phone_exchanged", False)
                    item.setdefault("resume_exchanged", False)
                    item.setdefault("exchanged_wechat", None)
                    item.setdefault("exchanged_phone", None)
                    item.setdefault("exchanged_resume", None)
        except Exception:
            for item in items:
                item.setdefault("replied", False)
                item.setdefault("reply_count", 0)
                item.setdefault("wechat_exchanged", False)
                item.setdefault("phone_exchanged", False)
                item.setdefault("resume_exchanged", False)
                item.setdefault("exchanged_wechat", None)
                item.setdefault("exchanged_phone", None)
                item.setdefault("exchanged_resume", None)
        if not self._record_account_is_current(owner, account_key, strict=True):
            raise protocol.ProtocolError(protocol.CONFLICT, "records_identity_changed")
        return {
            "ok": True, "items": items, "counts": {**counts, "review_unread": review_reminder_count}, "filter": decision,
            "scope": scope, "effective_scope": effective_scope,
            "scope_label": {"run": "指定运行", "recent": "本次", "today": "今日", "all": "累计"}[effective_scope],
            "latest_run_id": latest_run_id, "total_history": total_history,
            "review_reminder_count": review_reminder_count,
        }

    @staticmethod
    def _reply_record_matches_account(row, account_key):
        if not account_key:
            return False
        if "record_owner" in row:
            return row.get("record_owner") == account_key
        return row.get("account_key") == account_key

    def _attach_dashboard_cached_resumes(self, rows: list[dict[str, Any]], account: str) -> None:
        """The reply worker keys a cached resume by native UID, falling back to conversation ID."""
        path = getattr(self.auto_reply_controller, "reply_db_path", None)
        if not rows or not account or not path or not Path(path).is_file():
            return
        with contextlib.suppress(sqlite3.Error), contextlib.closing(
            sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=1.0)
        ) as db:
            for item in rows:
                linked = item.get("resume_record") or {}
                if linked.get("resume_image_path") or linked.get("resume_image_url"):
                    continue
                uid = str(item.get("candidate_uid") or item.get("conversation_id")
                          or item.get("conversation_key") or "").removeprefix("chat:").strip()
                if not record_linking.extract_primary_candidate_uids({"candidate_uid": uid}):
                    continue
                cached = db.execute(
                    "SELECT resume_image_url, job_title FROM resume_backfill_cache "
                    "WHERE record_owner = ? AND candidate_uid = ? AND resume_image_url <> '' "
                    "ORDER BY updated_at DESC LIMIT 1", (account, uid),
                ).fetchone()
                if not cached:
                    continue
                source = str(cached[0]).strip()
                remote = source.lower().startswith(("https://", "http://"))
                item["resume_record"] = {
                    "id": item["id"], "run_id": "", "timestamp": item.get("timestamp") or item.get("created_at") or "",
                    "candidate_alias": item.get("candidate_alias") or "候选人",
                    "job_title": cached[1] or item.get("job_title") or "",
                    "decision": "chat_resume", "score": None, "hits": [], "negative_hits": [],
                    "reason_code": "chat_resume_backfill", "reason_zh": "关联自当前会话的电子简历",
                    "duration_seconds": None, "ai_decision": "",
                    "resume_image_path": None if remote else source, "resume_image_url": source if remote else None,
                }

    def _rpc_reply_records_list(self, params: dict[str, Any]) -> dict[str, Any]:
        """Return sent auto-reply records + quiet queue + handoff takeovers for the Reply Records view."""
        limit = max(1, min(200, int(params.get("limit") or 80)))
        scope = self._records_scope(params)
        offset = max(0, int(params.get("offset") or 0))
        today = self._records_today()
        name_store, owner, account_key = self._business_record_access(strict=True, require_native=True)
        requested_account = str(params.get("records_account") or "").strip()
        if requested_account and requested_account != account_key:
            raise protocol.ProtocolError(protocol.CONFLICT, "records_identity_changed")
        metric = params.get("dashboard_metric")
        if metric and (metric not in ("replied", "exchanged", "pending_takeover") or not requested_account):
            raise protocol.ProtocolError(protocol.INVALID_PARAMS, "invalid_dashboard_filter")
        status = self.auto_reply_controller.status(combined_active=self._is_combined_reply_active())
        recent_run_id = getattr(self, "_active_run_id", None) if status.get("combined_active") else status.get("latest_run_id")
        # These fields describe live controller state and are not scoped record data.
        status.pop("active_candidate_label", None)
        status.pop("latest_run_id", None)
        total = 0
        sent_records: list[dict[str, Any]] = []
        # Check every owned reference before deduplication, date filtering or pagination.
        # A reused ID may have its contrary evidence in the other history collection.
        observations = {}
        ambiguous = set()

        def observe(key, *fields):
            previous = observations.setdefault(key, {})
            for field, value in fields:
                if value and previous.setdefault(field, value) != value:
                    ambiguous.add(key)

        try:
            prefs = self._open_reply_preferences()
            ex_status_map = dict(prefs.data.get("conversation_exchange_status") or {}) if isinstance(prefs.data.get("conversation_exchange_status"), dict) else {}
            if hasattr(self.auto_reply_controller, "load_conversation_exchange_map"):
                with contextlib.suppress(Exception):
                    ex_status_map.update(self.auto_reply_controller.load_conversation_exchange_map(record_owner=account_key))
            conv_id_map: dict[tuple[str, str], str] = {}
            if hasattr(self.auto_reply_controller, "lookup_conversation_id_map"):
                with contextlib.suppress(Exception):
                    conv_id_map = self.auto_reply_controller.lookup_conversation_id_map(record_owner=account_key)
            takeovers_data = self._read_reply_takeovers(account_key, preferences=prefs.data)
            all_owned_rows: list[tuple[float, str, dict[str, Any], datetime | None]] = []
            seen = set()
            for storage_key in ("sent_replies", "reply_records"):
                history = prefs.data.get(storage_key)
                if not isinstance(history, list):
                    continue
                for idx, row in reversed(list(enumerate(history))):
                    if not isinstance(row, dict) or not self._reply_record_matches_account(row, account_key):
                        continue
                    record_id = str(row.get("id") or f"{storage_key}-{idx}")
                    chat = str(row.get("conversation_key") or "")
                    uid = ("candidate_uid", str(row.get("candidate_uid") or ""))
                    source = ("name", full_name(row.get("candidate_name"))
                              if row.get("source_name_masked") is not True else "")
                    observe(("record", record_id), ("chat", chat), uid, source)
                    if chat:
                        observe(("chat", chat), uid, source)
                    if record_id in seen:
                        continue
                    seen.add(record_id)
                    dt = self._record_timestamp(row.get("sent_at") or row.get("timestamp") or "")
                    all_owned_rows.append((dt.timestamp() if dt is not None else float("-inf"), record_id, row, dt))
            all_owned_rows.sort(key=lambda entry: entry[0], reverse=True)
            effective_recent_run_id = recent_run_id
            if scope == "recent" and not effective_recent_run_id:
                for _, _, r_row, _ in all_owned_rows:
                    rid_cand = str(r_row.get("run_id") or "").strip()
                    if rid_cand:
                        effective_recent_run_id = rid_cand
                        break
            rows = []
            in_session = self._dashboard_session_filter() if metric and scope == "recent" else None
            for ts_val, record_id, row, dt in all_owned_rows:
                if metric in ("pending_takeover", "exchanged"):
                    break
                if in_session:
                    if not in_session(row.get("run_id"), row.get("sent_at") or row.get("timestamp")):
                        continue
                elif scope == "recent":
                    if effective_recent_run_id:
                        if row.get("run_id") != effective_recent_run_id:
                            continue
                    elif dt is None or dt.date().isoformat() != today:
                        continue
                elif scope == "today" and (dt is None or dt.date().isoformat() != today):
                    continue
                rows.append((ts_val, record_id, row))
            if metric == "exchanged":
                runs = set(self._session_run_ids)
                if self._active_run_id:
                    runs.add(self._active_run_id)
                grouped = self._dashboard_exchange_rows(account_key, [r for _, _, r, _ in all_owned_rows], runs, today)
                selected = grouped[{"recent": "session", "today": "today", "all": "total"}[scope]]
                rows = sorted(((r["sent_at"], r["id"], r) for r in selected), reverse=True)
            elif scope == "recent" and not rows and not effective_recent_run_id and all_owned_rows:
                rows = [(ts_val, record_id, row) for ts_val, record_id, row, _ in all_owned_rows]
            total = len(rows)
            for _, record_id, row in rows[offset:offset + limit]:
                name = full_name(row.get("candidate_name")) if row.get("source_name_masked") is not True else ""
                source_name = str(row.get("candidate_name") or "").strip()
                if not name and source_name and source_name != "候选人" and not source_name.startswith(("候选人#", "未知")):
                    name = source_name
                ex_details = record_linking.resolve_reply_exchange_details(
                    row, exchange_status_map=None if metric == "exchanged" else ex_status_map)
                q_sum_raw = str(row.get("question_summary") or row.get("question") or "")
                norm_src = record_linking.normalize_reply_source(
                    row.get("reply_source") or row.get("source"),
                    question_summary=q_sum_raw,
                    needs_verification=bool(row.get("needs_verification")),
                )
                src_label = record_linking.format_reply_source_label(norm_src)
                raw_track = str(row.get("knowledge_track") or "公开轨 (external)").replace("自动 RAG", "托管回复")
                row_job = str(row.get("job_title") or row.get("job") or "")
                resolved_conv_id = (
                    str(row.get("conversation_id") or "").strip()
                    or str(row.get("conversation_key") or "").strip()
                    or (conv_id_map.get((name, row_job)) if name and not metric else "")
                    or (conv_id_map.get((name, "")) if name and not metric else "")
                    or ""
                )
                sent_records.append(
                    {
                        "id": record_id,
                        "run_id": str(row.get("run_id") or "") or None,
                        "timestamp": str(row.get("timestamp") or row.get("sent_at") or ""),
                        "sent_at": str(row.get("sent_at") or "") or None,
                        "candidate_alias": llm_client.redact_pii(str(name or row.get("candidate_alias") or row.get("candidate") or "候选人")),
                        "candidate_name": name or None,
                        "source_name_masked": False if name else None,
                        "account_key": str(row.get("account_key") or "") or None,
                        "conversation_key": str(row.get("conversation_key") or "") or None,
                        "conversation_id": resolved_conv_id or None,
                        "candidate_uid": str(row.get("candidate_uid") or "") or None,
                        "job_title": row_job,
                        "question_summary": llm_client.redact_pii(q_sum_raw)[:160],
                        "reply_text": llm_client.redact_pii(str(row.get("reply_text") or row.get("reply") or ""))[:240],
                        "reply_source": norm_src,
                        "reply_source_label": src_label,
                        "knowledge_track": raw_track,
                        "wechat_exchanged": bool(ex_details["wechat_exchanged"]),
                        "phone_exchanged": bool(ex_details["phone_exchanged"]),
                        "resume_exchanged": bool(ex_details["resume_exchanged"]),
                        "exchanged_wechat": ex_details.get("exchanged_wechat"),
                        "exchanged_phone": ex_details.get("exchanged_phone"),
                        "exchanged_resume": ex_details.get("exchanged_resume"),
                    }
                )
        except (OSError, ValueError, sqlite3.Error):
            raise protocol.ProtocolError(protocol.INTERNAL_ERROR, "reply_records_read_failed") from None
        with candidate_name_reader(name_store, owner, account_key) as reader:
            if reader:
                for item in sent_records:
                    chat = item["conversation_key"] or ""
                    if ("chat", chat) in ambiguous:
                        continue
                    chat_name = observations.get(("chat", chat), {}).get("name", "")
                    name, _ = reader.resolve(
                        item["id"], conversation_key=chat, source_name=item["candidate_name"] or chat_name,
                        alias=item["candidate_alias"],
                        # Historical name rows contain a geek identity hash, not the
                        # reply's candidate UID. Only the exact chat can bind that UID.
                        allow_record=not item["candidate_uid"] and ("record", item["id"]) not in ambiguous,
                    )
                    if name and (not chat_name or chat_name == name):
                        item.update(candidate_name=name, source_name_masked=False)

            def handoff_name(key):
                evidence_key = ("chat", key.removeprefix("chat:"))
                if reader is None or evidence_key in ambiguous:
                    return None
                inline = observations.get(evidence_key, {}).get("name", "")
                return reader.resolve(key, source_name=inline)[0] or None

            if metric == "pending_takeover":
                # Count only unresolved handoffs, not the separate manual-conversations list.
                handoffs = []
                for row in takeovers_data.get("handoffs") or []:
                    if not isinstance(row, dict):
                        continue
                    try:
                        stamp = float(row.get("updated") or row.get("created") or 0)
                    except (TypeError, ValueError):
                        stamp = 0
                    if scope == "recent" and stamp < self._started_at - 1:
                        continue
                    if scope == "today" and (stamp <= 0 or datetime.fromtimestamp(
                            stamp, tz=timezone(timedelta(hours=8))).date().isoformat() != today):
                        continue
                    handoffs.append((stamp, row))
                handoffs.sort(key=lambda pair: pair[0], reverse=True)
                total = len(handoffs)
                takeovers_data = {"handoffs": [row for _, row in handoffs[offset:offset + limit]]}
            elif metric in ("replied", "exchanged"):
                takeovers_data = {}
            takeovers = self._flatten_takeovers(takeovers_data, handoff_name=handoff_name)
        try:
            collisions: set[str] = set()
            with contextlib.closing(self._open_ledger()) as db:
                greeting_items = self._query_greeting_records(
                    db,
                    limit=600,
                    ambiguous_ids=collisions if metric else None,
                    record_owner=account_key,
                    business_names=True,
                )
            with candidate_name_reader(name_store, owner, account_key) as g_reader:
                if g_reader:
                    for g_item in greeting_items:
                        if g_item["id"] in collisions:
                            continue
                        g_name, g_conv = g_reader.resolve(
                            g_item["id"],
                            source_name=g_item.get("candidate_name") or "",
                            alias=g_item.get("candidate_alias") or "",
                        )
                        if g_name:
                            g_item.update(candidate_name=g_name, candidate_display_name=g_name, candidate_alias=g_name)
                        if g_conv:
                            g_item["conversation_key"] = g_conv
            if metric:
                verified_rows = []
                for item in sent_records + takeovers:
                    chat = str(item.get("conversation_key") or item.get("conversation_id") or "").removeprefix("chat:")
                    if ("chat", chat) in ambiguous or ("record", item["id"]) in ambiguous:
                        continue
                    item["candidate_uid"] = item.get("candidate_uid") or observations.get(("chat", chat), {}).get("candidate_uid")
                    item["resume_record"] = record_linking.dashboard_resume(item, greeting_items)
                    verified_rows.append(item)
                self._attach_dashboard_cached_resumes(verified_rows, account_key)
            reply_links, _ = record_linking.link_greetings_and_replies(
                greeting_items,
                sent_records,
                exchange_status_map=ex_status_map,
            )
            for item in sent_records:
                r_link = reply_links.get(str(item.get("id") or ""))
                if r_link:
                    item["greeted"] = True
                    item["greeted_at"] = r_link.get("greeted_at")
                    item["greet_job_title"] = r_link.get("greet_job_title")
                    item["greet_score"] = r_link.get("greet_score")
                    item["greet_record"] = r_link.get("greet_record")
                else:
                    item.setdefault("greeted", False)
                    item.setdefault("greeted_at", None)
                    item.setdefault("greet_job_title", None)
                    item.setdefault("greet_score", None)
                    item.setdefault("greet_record", None)
        except Exception:
            for item in sent_records:
                item.setdefault("greeted", False)
                item.setdefault("greeted_at", None)
                item.setdefault("greet_job_title", None)
                item.setdefault("greet_score", None)
                item.setdefault("greet_record", None)
        if not self._record_account_is_current(owner, account_key, strict=True):
            raise protocol.ProtocolError(protocol.CONFLICT, "records_identity_changed")
        return {
            "ok": True,
            "sent_records": sent_records,
            "total": total,
            "takeovers": takeovers,
            "quiet_queue": list(takeovers_data.get("quiet_queue") or []),
            "rag_channel": "external",
            "reply_status": status,
        }

    def _rpc_reply_conversation_detail(self, params: dict[str, Any]) -> dict[str, Any]:
        """Return full chronological chat history, exchanged info, and linked resume for a candidate."""
        name_store, owner, account_key = self._business_record_access(strict=True, require_native=True)
        requested_account = str(params.get("records_account") or "").strip()
        if requested_account and requested_account != account_key:
            raise protocol.ProtocolError(protocol.CONFLICT, "records_identity_changed")

        req_conv_id = str(params.get("conversation_id") or "").strip()
        req_conv_key = str(params.get("conversation_key") or "").strip()
        req_uid = str(params.get("candidate_uid") or "").strip()
        req_name = " ".join(str(params.get("candidate_name") or "").split()).strip()
        if req_name in ("姓名未获取", "候选人", "当前候选人", "未知候选人"):
            req_name = ""
        req_job = " ".join(str(params.get("job_title") or "").split()).strip()
        req_record_id = str(params.get("record_id") or "").strip()

        resolved_name = req_name
        resolved_job = req_job
        resolved_conv_id = req_conv_id
        resolved_conv_key = req_conv_key
        resolved_uid = req_uid

        cn_tz = timezone(timedelta(hours=8))

        def _parse_ts_sort(raw_ts: Any, fallback_order: int) -> tuple[float, int]:
            dt = self._record_timestamp(str(raw_ts or "").strip())
            if dt is not None:
                return (dt.timestamp(), fallback_order)
            return (float("inf"), fallback_order)

        def _fmt_display_ts(raw_ts: Any, fallback_text: str = "") -> tuple[str, str | None]:
            s = str(raw_ts or "").strip()
            dt = self._record_timestamp(s)
            if dt is not None:
                dt_cn = dt.astimezone(cn_tz).replace(microsecond=0)
                return dt_cn.strftime("%Y-%m-%d %H:%M:%S"), dt_cn.isoformat()
            if fallback_text:
                return fallback_text, None
            return s, None

        def _norm_msg_text(raw: str) -> str:
            return re.sub(r"\s+", " ", str(raw or "").strip())

        # 1. Inspect reply_preferences (sent_replies / reply_records) to enrich identifiers & collect turns
        prefs_data: dict[str, Any] = {}
        matched_sent_rows: list[dict[str, Any]] = []
        ex_status_map: dict[str, dict[str, Any]] = {}
        try:
            prefs = self._open_reply_preferences()
            prefs_data = prefs.data if isinstance(prefs.data, dict) else {}
            if isinstance(prefs_data.get("conversation_exchange_status"), dict):
                ex_status_map.update(prefs_data["conversation_exchange_status"])
            if hasattr(self.auto_reply_controller, "load_conversation_exchange_map"):
                with contextlib.suppress(Exception):
                    ex_status_map.update(
                        self.auto_reply_controller.load_conversation_exchange_map(record_owner=account_key)
                    )
            all_sent_owned: list[dict[str, Any]] = []
            seen_ids: set[str] = set()
            for storage_key in ("sent_replies", "reply_records"):
                history = prefs_data.get(storage_key)
                if not isinstance(history, list):
                    continue
                for idx, row in enumerate(history):
                    if not isinstance(row, dict) or not self._reply_record_matches_account(row, account_key):
                        continue
                    rid = str(row.get("id") or f"{storage_key}-{idx}")
                    if rid in seen_ids:
                        continue
                    seen_ids.add(rid)
                    all_sent_owned.append({**row, "_rid": rid})

            if req_record_id:
                for row in all_sent_owned:
                    if row["_rid"] == req_record_id:
                        resolved_name = resolved_name or str(row.get("candidate_name") or row.get("candidate_alias") or "").strip()
                        resolved_job = resolved_job or str(row.get("job_title") or row.get("job") or "").strip()
                        resolved_conv_id = resolved_conv_id or str(row.get("conversation_id") or "").strip()
                        resolved_conv_key = resolved_conv_key or str(row.get("conversation_key") or "").strip()
                        resolved_uid = resolved_uid or str(row.get("candidate_uid") or "").strip()
                        break

            if not resolved_conv_id and resolved_name and hasattr(self.auto_reply_controller, "lookup_conversation_id_map"):
                with contextlib.suppress(Exception):
                    cid_map = self.auto_reply_controller.lookup_conversation_id_map(record_owner=account_key)
                    resolved_conv_id = (
                        cid_map.get((resolved_name, resolved_job))
                        or cid_map.get((resolved_name, ""))
                        or ""
                    )

            for row in all_sent_owned:
                r_cid = str(row.get("conversation_id") or "").strip()
                r_ckey = str(row.get("conversation_key") or "").strip()
                r_uid = str(row.get("candidate_uid") or "").strip()
                r_name = " ".join(str(row.get("candidate_name") or row.get("candidate_alias") or "").split()).strip()
                r_job = " ".join(str(row.get("job_title") or row.get("job") or "").split()).strip()
                matched = False
                if req_record_id and row["_rid"] == req_record_id:
                    matched = True
                elif resolved_conv_key and r_ckey and r_ckey == resolved_conv_key:
                    matched = True
                elif resolved_conv_id and r_cid and r_cid == resolved_conv_id:
                    matched = True
                elif resolved_uid and r_uid and r_uid == resolved_uid:
                    matched = True
                elif resolved_name and r_name and r_name == resolved_name:
                    if not resolved_job or not r_job or r_job == resolved_job:
                        matched = True
                if matched:
                    matched_sent_rows.append(row)
                    if not resolved_conv_key and r_ckey:
                        resolved_conv_key = r_ckey
                    if not resolved_conv_id and r_cid:
                        resolved_conv_id = r_cid
                    if not resolved_uid and r_uid:
                        resolved_uid = r_uid
                    if not resolved_name and r_name and r_name != "候选人":
                        resolved_name = r_name
                    if not resolved_job and r_job:
                        resolved_job = r_job
        except (OSError, ValueError, sqlite3.Error):
            pass

        sources_used: list[str] = []
        raw_messages: list[dict[str, Any]] = []
        has_rich_transcript = False
        handoff_info: dict[str, Any] | None = None
        backfill_resume_url: str | None = None
        db_exchange_flags: dict[str, Any] = {}

        # 2. Local reply.sqlite3 (conversation_messages, auto_sent_ledger, handoffs, conversation_exchanges, resume_backfill_cache)
        reply_db_path = getattr(self.auto_reply_controller, "reply_db_path", None)
        if reply_db_path is not None and Path(reply_db_path).exists():
            try:
                with contextlib.closing(
                    sqlite3.connect(f"file:{Path(reply_db_path)}?mode=ro", uri=True, timeout=2.0)
                ) as rdb:
                    rdb.row_factory = sqlite3.Row
                    tables = {
                        r[0]
                        for r in rdb.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                    }
                    if "conversation_messages" in tables:
                        conds: list[str] = []
                        args: list[Any] = [account_key, account_key]
                        if resolved_conv_key:
                            conds.append("conversation_key = ?")
                            args.append(resolved_conv_key)
                        if resolved_conv_id:
                            conds.append("conv_id = ?")
                            args.append(resolved_conv_id)
                        if resolved_uid:
                            conds.append("candidate_uid = ?")
                            args.append(resolved_uid)
                        if resolved_name:
                            if resolved_job:
                                conds.append("(candidate_name = ? AND (job_title = '' OR job_title = ?))")
                                args.extend([resolved_name, resolved_job])
                            else:
                                conds.append("candidate_name = ?")
                                args.append(resolved_name)
                        if conds:
                            q = (
                                "SELECT id, client_message_id, conv_id, conversation_key, candidate_uid, "
                                "candidate_name, job_title, direction, kind, reply_source, content, "
                                "sent_at_text, sent_at, observed_at, sequence_no, created_at "
                                "FROM conversation_messages "
                                "WHERE (? = '' OR record_owner = '' OR record_owner = ?) "
                                f"AND ({' OR '.join(conds)}) "
                                "ORDER BY id ASC"
                            )
                            mrows = rdb.execute(q, args).fetchall()
                            if mrows:
                                sources_used.append("local_messages")
                                for mr in mrows:
                                    cmid = str(mr["client_message_id"] or "")
                                    if not cmid.startswith(("sent-q-", "sent-r-")):
                                        has_rich_transcript = True
                                    raw_messages.append(
                                        {
                                            "id": cmid or f"cm-{mr['id']}",
                                            "direction": str(mr["direction"] or "candidate"),
                                            "kind": str(mr["kind"] or "text"),
                                            "reply_source": str(mr["reply_source"] or ""),
                                            "content": str(mr["content"] or ""),
                                            "sent_at": str(mr["sent_at"] or mr["observed_at"] or mr["created_at"] or ""),
                                            "sent_at_text": str(mr["sent_at_text"] or ""),
                                            "source_sequence": int(mr["sequence_no"] or 0),
                                            "source_kind": "local_messages",
                                        }
                                    )
                                    if not resolved_conv_id and mr["conv_id"]:
                                        resolved_conv_id = str(mr["conv_id"])
                                    if not resolved_conv_key and mr["conversation_key"]:
                                        resolved_conv_key = str(mr["conversation_key"])
                                    if not resolved_name and mr["candidate_name"]:
                                        resolved_name = str(mr["candidate_name"])
                                    if not resolved_job and mr["job_title"]:
                                        resolved_job = str(mr["job_title"])

                    if "auto_sent_ledger" in tables:
                        l_conds: list[str] = []
                        l_args: list[Any] = [account_key, account_key]
                        if resolved_conv_key:
                            l_conds.append("conversation_key = ?")
                            l_args.append(resolved_conv_key)
                        if resolved_conv_id:
                            l_conds.append("conv_id = ?")
                            l_args.append(resolved_conv_id)
                        if resolved_uid:
                            l_conds.append("candidate_uid = ?")
                            l_args.append(resolved_uid)
                        if resolved_name:
                            if resolved_job:
                                l_conds.append("(candidate_name = ? AND (job_title = '' OR job_title = ?))")
                                l_args.extend([resolved_name, resolved_job])
                            else:
                                l_conds.append("candidate_name = ?")
                                l_args.append(resolved_name)
                        if l_conds:
                            lq = (
                                "SELECT id, conv_id, conversation_key, candidate_name, job_title, "
                                "reply_source, entry_kind, raw_text, created_at "
                                "FROM auto_sent_ledger "
                                "WHERE (? = '' OR record_owner = '' OR record_owner = ?) "
                                "AND entry_kind = 'full' "
                                f"AND ({' OR '.join(l_conds)}) "
                                "ORDER BY id ASC"
                            )
                            lrows = rdb.execute(lq, l_args).fetchall()
                            if lrows:
                                sources_used.append("auto_sent_ledger")
                                for lr in lrows:
                                    raw_messages.append(
                                        {
                                            "id": f"ledger-{lr['id']}",
                                            "direction": "recruiter",
                                            "kind": "text",
                                            "reply_source": str(lr["reply_source"] or "auto_rag"),
                                            "content": str(lr["raw_text"] or ""),
                                            "sent_at": str(lr["created_at"] or ""),
                                            "sent_at_text": "",
                                            "source_sequence": 0,
                                            "source_kind": "auto_sent_ledger",
                                        }
                                    )
                                    if not resolved_conv_id and lr["conv_id"]:
                                        resolved_conv_id = str(lr["conv_id"])
                                    if not resolved_conv_key and lr["conversation_key"]:
                                        resolved_conv_key = str(lr["conversation_key"])

                    if "handoffs" in tables:
                        h_conds: list[str] = []
                        h_args: list[Any] = []
                        if resolved_conv_id:
                            h_conds.append("conversation = ?")
                            h_args.append(resolved_conv_id)
                        if resolved_conv_key:
                            h_conds.append("conversation = ? OR conversation = ?")
                            h_args.extend([resolved_conv_key, f"chat:{resolved_conv_key}"])
                        if resolved_name:
                            h_conds.append("candidate_name = ?")
                            h_args.append(resolved_name)
                        if h_conds:
                            has_owners = "handoff_owners" in tables
                            if has_owners:
                                hq = (
                                    "SELECT h.conversation, h.question, h.reason, h.source, h.created, h.updated, h.candidate_name "
                                    "FROM handoffs h LEFT JOIN handoff_owners o ON h.conversation = o.conversation "
                                    f"WHERE (o.owner IS NULL OR o.owner = '' OR o.owner = ?) AND ({' OR '.join(h_conds)}) "
                                    "ORDER BY h.updated ASC"
                                )
                                h_args = [account_key, *h_args]
                            else:
                                hq = (
                                    "SELECT conversation, question, reason, source, created, updated, candidate_name "
                                    f"FROM handoffs WHERE ({' OR '.join(h_conds)}) ORDER BY updated ASC"
                                )
                            hrows = rdb.execute(hq, h_args).fetchall()
                            for hr in hrows:
                                if "handoffs" not in sources_used:
                                    sources_used.append("handoffs")
                                qtxt = llm_client.redact_pii(str(hr["question"] or "")).strip()
                                h_disp, h_iso, _ = self._format_takeover_timestamp(hr["updated"] or hr["created"])
                                if qtxt:
                                    raw_messages.append(
                                        {
                                            "id": f"handoff-{hr['conversation']}-{hr['updated'] or hr['created']}",
                                            "direction": "candidate",
                                            "kind": "text",
                                            "reply_source": "candidate",
                                            "content": qtxt,
                                            "sent_at": h_iso or h_disp,
                                            "sent_at_text": h_disp,
                                            "source_sequence": 0,
                                            "source_kind": "handoffs",
                                        }
                                    )
                                handoff_info = {
                                    "reason": llm_client.redact_pii(str(hr["reason"] or "需人工跟进")),
                                    "updated_at": h_disp,
                                }
                                if not resolved_name and hr["candidate_name"]:
                                    resolved_name = str(hr["candidate_name"]).strip()
                                if not resolved_job and hr["source"]:
                                    resolved_job = str(hr["source"]).strip()

                    if "conversation_exchanges" in tables:
                        e_conds: list[str] = []
                        e_args: list[Any] = [account_key, account_key]
                        for k in (resolved_conv_key, resolved_conv_id, resolved_uid):
                            if k:
                                e_conds.append("conv_key = ?")
                                e_args.append(k)
                        if resolved_name:
                            e_conds.append("candidate_name = ?")
                            e_args.append(resolved_name)
                        if e_conds:
                            erows = rdb.execute(
                                "SELECT wechat_exchanged, phone_exchanged, resume_exchanged, "
                                "exchanged_wechat, exchanged_phone, exchanged_resume "
                                "FROM conversation_exchanges "
                                "WHERE (? = '' OR record_owner = '' OR record_owner = ?) "
                                f"AND ({' OR '.join(e_conds)}) ORDER BY updated_at DESC",
                                e_args,
                            ).fetchall()
                            for er in erows:
                                db_exchange_flags["wechat_exchanged"] = bool(db_exchange_flags.get("wechat_exchanged")) or bool(er["wechat_exchanged"])
                                db_exchange_flags["phone_exchanged"] = bool(db_exchange_flags.get("phone_exchanged")) or bool(er["phone_exchanged"])
                                db_exchange_flags["resume_exchanged"] = bool(db_exchange_flags.get("resume_exchanged")) or bool(er["resume_exchanged"])
                                if not db_exchange_flags.get("exchanged_wechat") and er["exchanged_wechat"]:
                                    db_exchange_flags["exchanged_wechat"] = er["exchanged_wechat"]
                                if not db_exchange_flags.get("exchanged_phone") and er["exchanged_phone"]:
                                    db_exchange_flags["exchanged_phone"] = er["exchanged_phone"]
                                if not db_exchange_flags.get("exchanged_resume") and er["exchanged_resume"]:
                                    db_exchange_flags["exchanged_resume"] = er["exchanged_resume"]

                    if "resume_backfill_cache" in tables and (resolved_uid or resolved_name):
                        rb_conds: list[str] = []
                        rb_args: list[Any] = [account_key, account_key]
                        if resolved_uid:
                            rb_conds.append("candidate_uid = ?")
                            rb_args.append(resolved_uid)
                        if resolved_name:
                            rb_conds.append("candidate_name = ?")
                            rb_args.append(resolved_name)
                        rbr = rdb.execute(
                            "SELECT resume_image_url FROM resume_backfill_cache "
                            "WHERE (? = '' OR record_owner = '' OR record_owner = ?) "
                            f"AND ({' OR '.join(rb_conds)}) AND resume_image_url IS NOT NULL AND resume_image_url <> '' "
                            "ORDER BY updated_at DESC LIMIT 1",
                            rb_args,
                        ).fetchone()
                        if rbr and rbr["resume_image_url"]:
                            backfill_resume_url = str(rbr["resume_image_url"]).strip()
            except sqlite3.Error:
                pass

        # 3. ChatArchive (D06 encrypted bubbles)
        chat_archive = getattr(self.platform_client, "_chat_archive", None)
        archive_scope = (
            self.platform_client.chat_archive_scope()
            if callable(getattr(self.platform_client, "chat_archive_scope", None))
            else ""
        )
        if chat_archive is not None and archive_scope and resolved_conv_key and hasattr(chat_archive, "read_conversation_messages"):
            with contextlib.suppress(Exception):
                arch_msgs = chat_archive.read_conversation_messages(archive_scope, resolved_conv_key)
                if arch_msgs:
                    sources_used.append("chat_archive")
                    has_rich_transcript = True
                    for idx, am in enumerate(arch_msgs):
                        raw_messages.append(
                            {
                                "id": str(am.get("client_message_id") or f"arch-{idx}"),
                                "direction": str(am.get("direction") or "candidate"),
                                "kind": str(am.get("kind") or "text"),
                                "reply_source": str(am.get("reply_source") or ""),
                                "content": str(am.get("content") or ""),
                                "sent_at": str(am.get("sent_at") or am.get("observed_at") or ""),
                                "sent_at_text": str(am.get("sent_at_text") or ""),
                                "source_sequence": int(am.get("source_sequence") or idx),
                                "source_kind": "chat_archive",
                            }
                        )

        # 4. Sent replies turns from reply_preferences
        if matched_sent_rows:
            sources_used.append("sent_replies")
            for idx, sr in enumerate(matched_sent_rows):
                sr_ts = str(sr.get("sent_at") or sr.get("timestamp") or "").strip()
                q_txt = llm_client.redact_pii(str(sr.get("question_summary") or sr.get("question") or "")).strip()
                r_txt = llm_client.redact_pii(str(sr.get("reply_text") or sr.get("reply") or "")).strip()
                norm_src = record_linking.normalize_reply_source(
                    sr.get("reply_source") or sr.get("source"),
                    question_summary=q_txt,
                    needs_verification=bool(sr.get("needs_verification")),
                )
                if q_txt and not q_txt.startswith("["):
                    raw_messages.append(
                        {
                            "id": f"pref-q-{sr['_rid']}-{idx}",
                            "direction": "candidate",
                            "kind": "text",
                            "reply_source": "candidate",
                            "content": q_txt,
                            "sent_at": sr_ts,
                            "sent_at_text": str(sr.get("timestamp") or ""),
                            "source_sequence": idx * 2,
                            "source_kind": "sent_replies",
                        }
                    )
                if r_txt:
                    raw_messages.append(
                        {
                            "id": f"pref-r-{sr['_rid']}-{idx}",
                            "direction": "recruiter",
                            "kind": "text",
                            "reply_source": norm_src,
                            "content": r_txt,
                            "sent_at": sr_ts,
                            "sent_at_text": str(sr.get("timestamp") or ""),
                            "source_sequence": idx * 2 + 1,
                            "source_kind": "sent_replies",
                        }
                    )

        # 5. Optional read-only cloud chat history fallback when local archive is incomplete
        cloud_synced = False
        cloud_resume_url: str | None = None
        cloud_exchange: dict[str, Any] = {}
        fetch_cloud = getattr(self.platform_client, "fetch_candidate_chat_history", None)
        if (
            not has_rich_transcript
            and callable(fetch_cloud)
            and bool(getattr(self.platform_client, "is_authenticated", False))
            and not bool(getattr(self.platform_client, "offline_mode", False))
            and not bool(getattr(self.platform_client, "is_guest", False))
            and (resolved_uid or resolved_conv_key or resolved_name)
        ):
            with contextlib.suppress(Exception):
                c_res = fetch_cloud(
                    candidate_uid=resolved_uid,
                    candidate_name=resolved_name,
                    conversation_key=resolved_conv_key,
                    job_title=resolved_job,
                    timeout_seconds=4.0,
                    candidate_owner=owner,
                )
                if isinstance(c_res, dict) and c_res.get("ok"):
                    cloud_synced = True
                    cloud_resume_url = str(c_res.get("resume_image_url") or "").strip() or None
                    for k in (
                        "wechat_exchanged", "phone_exchanged", "resume_exchanged",
                        "exchanged_wechat", "exchanged_phone", "exchanged_resume",
                    ):
                        if c_res.get(k) is not None:
                            cloud_exchange[k] = c_res.get(k)
                    c_msgs = c_res.get("messages") or []
                    if c_msgs:
                        sources_used.append("cloud")
                        for idx, cm in enumerate(c_msgs):
                            raw_messages.append(
                                {
                                    "id": str(cm.get("client_message_id") or f"cloud-{idx}"),
                                    "direction": str(cm.get("direction") or "candidate"),
                                    "kind": str(cm.get("kind") or "text"),
                                    "reply_source": str(cm.get("reply_source") or ""),
                                    "content": str(cm.get("content") or ""),
                                    "sent_at": str(cm.get("sent_at") or cm.get("observed_at") or ""),
                                    "sent_at_text": str(cm.get("sent_at_text") or ""),
                                    "source_sequence": idx,
                                    "source_kind": "cloud",
                                }
                            )

        # 6. Sort chronologically and deduplicate messages
        indexed = list(enumerate(raw_messages))
        indexed.sort(
            key=lambda pair: (
                *_parse_ts_sort(pair[1].get("sent_at") or pair[1].get("sent_at_text"), pair[0]),
                int(pair[1].get("source_sequence") or 0),
                0 if pair[1].get("direction") == "candidate" else 1,
            )
        )
        deduped_messages: list[dict[str, Any]] = []
        seen_msg_ids: set[str] = set()
        seen_content_keys: set[tuple[str, str, str]] = set()
        for _, m in indexed:
            content = llm_client.redact_pii(str(m.get("content") or "")).strip()
            if not content:
                continue
            direction = str(m.get("direction") or "candidate").strip().lower()
            if direction not in ("candidate", "recruiter", "system"):
                direction = "candidate"
            mid = str(m.get("id") or "")
            if mid and mid in seen_msg_ids:
                continue
            disp_ts, iso_ts = _fmt_display_ts(m.get("sent_at"), str(m.get("sent_at_text") or ""))
            norm_txt = _norm_msg_text(content)
            minute_bucket = disp_ts[:16] if len(disp_ts) >= 16 else ""
            content_key = (direction, norm_txt, minute_bucket)
            if content_key in seen_content_keys:
                continue
            if deduped_messages:
                prev = deduped_messages[-1]
                if prev["direction"] == direction and _norm_msg_text(prev["content"]) == norm_txt:
                    if not minute_bucket or not prev["timestamp"] or prev["timestamp"][:16] == minute_bucket:
                        continue
            if mid:
                seen_msg_ids.add(mid)
            seen_content_keys.add(content_key)

            raw_src = str(m.get("reply_source") or "").strip().lower()
            if direction == "candidate":
                r_src = "candidate"
                r_lbl = "候选人"
            elif direction == "system":
                r_src = "system"
                r_lbl = "系统消息"
            else:
                norm_src = record_linking.normalize_reply_source(raw_src)
                r_src = "manual" if norm_src == "manual" else "hosting"
                r_lbl = "人工回复" if r_src == "manual" else "托管回复"

            deduped_messages.append(
                {
                    "id": mid or f"msg-{len(deduped_messages)}",
                    "direction": direction,
                    "kind": str(m.get("kind") or "text"),
                    "content": content,
                    "reply_source": r_src,
                    "reply_source_label": r_lbl,
                    "timestamp": disp_ts,
                    "sent_at": iso_ts or (str(m.get("sent_at") or "") or None),
                    "source_kind": str(m.get("source_kind") or "local"),
                }
            )

        # 7. Resolve merged exchanged info
        merged_ex_seed: dict[str, Any] = {
            **db_exchange_flags,
            **cloud_exchange,
            "conversation_key": resolved_conv_key or None,
            "conversation_id": resolved_conv_id or None,
            "candidate_uid": resolved_uid or None,
        }
        for sr in matched_sent_rows:
            for bk in ("wechat_exchanged", "phone_exchanged", "resume_exchanged"):
                if sr.get(bk):
                    merged_ex_seed[bk] = True
            for sk in ("exchanged_wechat", "exchanged_phone", "exchanged_resume"):
                if not merged_ex_seed.get(sk) and sr.get(sk):
                    merged_ex_seed[sk] = sr.get(sk)
        ex_details = record_linking.resolve_reply_exchange_details(
            merged_ex_seed,
            exchange_status_map=ex_status_map,
        )

        # 8. Locate associated electronic resume record
        resume_record: dict[str, Any] | None = None
        resume_record_id: str | None = None
        has_resume_image = False
        try:
            with contextlib.closing(self._open_ledger()) as db:
                greeting_items = self._query_greeting_records(
                    db,
                    limit=600,
                    record_owner=account_key,
                    business_names=True,
                )
            with candidate_name_reader(name_store, owner, account_key) as g_reader:
                if g_reader:
                    for g_item in greeting_items:
                        g_name, g_conv = g_reader.resolve(
                            g_item["id"],
                            source_name=g_item.get("candidate_name") or "",
                            alias=g_item.get("candidate_alias") or "",
                        )
                        if g_name:
                            g_item.update(candidate_name=g_name, candidate_display_name=g_name, candidate_alias=g_name)
                        if g_conv:
                            g_item["conversation_key"] = g_conv
            best_greet: dict[str, Any] | None = None
            best_rank = -1
            for g_item in greeting_items:
                rank = -1
                g_ckey = str(g_item.get("conversation_key") or "").strip()
                g_name = " ".join(
                    str(g_item.get("candidate_display_name") or g_item.get("candidate_name") or g_item.get("candidate_alias") or "").split()
                ).strip()
                g_job = " ".join(str(g_item.get("job_title") or "").split()).strip()
                if resolved_conv_key and g_ckey and g_ckey == resolved_conv_key:
                    rank = 10
                elif resolved_name and g_name and g_name == resolved_name:
                    rank = 6 if (resolved_job and g_job == resolved_job) else 4
                if rank >= 0:
                    if g_item.get("resume_image_path") or g_item.get("resume_image_url"):
                        rank += 2
                    if rank > best_rank:
                        best_rank = rank
                        best_greet = g_item
            if best_greet is not None:
                resume_record = dict(best_greet)
                if not resume_record.get("resume_image_url") and (backfill_resume_url or cloud_resume_url):
                    resume_record["resume_image_url"] = backfill_resume_url or cloud_resume_url
                resume_record_id = str(resume_record.get("id") or "") or None
                has_resume_image = bool(resume_record.get("resume_image_path") or resume_record.get("resume_image_url"))
            elif backfill_resume_url or cloud_resume_url:
                fallback_url = backfill_resume_url or cloud_resume_url
                resume_record_id = f"resume-{resolved_conv_id or resolved_conv_key or resolved_name or 'candidate'}"
                has_resume_image = True
                resume_record = {
                    "id": resume_record_id,
                    "run_id": "",
                    "timestamp": deduped_messages[-1]["timestamp"] if deduped_messages else "",
                    "candidate_display_name": resolved_name or "候选人",
                    "candidate_name": resolved_name or "候选人",
                    "candidate_name_state": "source_full" if resolved_name else "missing",
                    "candidate_alias": resolved_name or "候选人",
                    "job_title": resolved_job,
                    "decision": "sent",
                    "score": None,
                    "hits": [],
                    "negative_hits": [],
                    "reason_code": "chat_resume_backfill",
                    "reason_zh": "关联自聊天记录的电子简历截图",
                    "duration_seconds": None,
                    "ai_decision": "",
                    "resume_image_path": None,
                    "resume_image_url": fallback_url,
                    "resume_summary": None,
                    "resume_highlights": None,
                }
        except Exception:
            pass

        if not self._record_account_is_current(owner, account_key, strict=True):
            raise protocol.ProtocolError(protocol.CONFLICT, "records_identity_changed")

        return {
            "ok": True,
            "candidate_name": resolved_name or "候选人",
            "job_title": resolved_job,
            "conversation_id": resolved_conv_id or None,
            "conversation_key": resolved_conv_key or None,
            "candidate_uid": resolved_uid or None,
            "wechat_exchanged": bool(ex_details.get("wechat_exchanged")),
            "phone_exchanged": bool(ex_details.get("phone_exchanged")),
            "resume_exchanged": bool(ex_details.get("resume_exchanged")),
            "exchanged_wechat": ex_details.get("exchanged_wechat"),
            "exchanged_phone": ex_details.get("exchanged_phone"),
            "exchanged_resume": ex_details.get("exchanged_resume"),
            "messages": deduped_messages,
            "total_messages": len(deduped_messages),
            "handoff": handoff_info,
            "resume_record_id": resume_record_id,
            "has_resume_image": has_resume_image,
            "resume_record": resume_record,
            "sources_used": sources_used,
            "cloud_synced": cloud_synced,
        }

    # ------------------------------------------------------------------ RPC: reply.*

    def _assert_not_guest_for_reply(self) -> None:
        if (
            self.platform_client.is_authenticated
            and not self.platform_client.offline_mode
            and self.platform_client.is_guest
        ):
            raise protocol.ProtocolError(
                protocol.FAILED_PRECONDITION,
                "guest_role_not_permitted",
                {"message": platform_mod.GUEST_BLOCKED_MESSAGE},
            )

    def _rpc_reply_status(self, _params: dict[str, Any]) -> dict[str, Any]:
        return self.auto_reply_controller.status(combined_active=self._is_combined_reply_active())

    def _rpc_reply_start(self, _params: dict[str, Any]) -> dict[str, Any]:
        self._check_stop_boundary()
        self._assert_not_guest_for_reply()
        if self._is_combined_reply_active():
            st = self.auto_reply_controller.status(combined_active=True)
            st["message"] = "当前自动打招呼托管正在联动执行自动回复"
            return st
        if self.has_active_loop():
            raise protocol.ProtocolError(
                protocol.CONFLICT,
                "greeting_run_active_ui_busy",
                {
                    "active_run_id": self._active_run_id,
                    "message": "当前正在运行自动打招呼托管，为防止双线程争抢 BOSS 窗口，请先停止打招呼或启用联动自动回复",
                },
            )
        return self.auto_reply_controller.start_standalone()

    def _rpc_reply_pause(self, _params: dict[str, Any]) -> dict[str, Any]:
        if getattr(self, "_reply_only_hosting_active", False):
            self._mark_schedule_manual_stop()
        return self.auto_reply_controller.pause_standalone()

    def _rpc_reply_resume(self, params: dict[str, Any]) -> dict[str, Any]:
        self._assert_not_guest_for_reply()
        if self._is_combined_reply_active():
            st = self.auto_reply_controller.status(combined_active=True)
            st["message"] = "当前自动打招呼托管正在联动执行自动回复"
            return st
        if self.has_active_loop():
            raise protocol.ProtocolError(
                protocol.CONFLICT,
                "greeting_run_active_ui_busy",
                {
                    "active_run_id": self._active_run_id,
                    "message": "当前正在运行自动打招呼托管，为防止双线程争抢 BOSS 窗口，请先停止打招呼或启用联动自动回复",
                },
            )
        gate = self.anomaly_monitor.check_before_resume(
            run_id=self._active_run_id,
            check_screenshot=bool(params.get("check_screenshot", False)),
            check_selectors=bool(params.get("check_selectors", False)),
        )
        if not gate["can_resume"]:
            alert = gate["alert"]
            raise protocol.ProtocolError(
                protocol.ANOMALY_ACTIVE,
                f"anomaly_still_active:{alert['code']}",
                {"active_alert": alert, "reason": "anomaly_still_active"},
            )
        return self.auto_reply_controller.resume_standalone()

    def _rpc_reply_stop(self, _params: dict[str, Any]) -> dict[str, Any]:
        if getattr(self, "_reply_only_hosting_active", False):
            self._mark_schedule_manual_stop()
            with self._lock:
                self._reply_only_hosting_active = False
        return self.auto_reply_controller.stop_standalone()

    # ------------------------------------------------------------------ Multi-Slot Hosting Schedule & Manual Reminders

    def _schedule_account_key(self) -> str:
        client = self.platform_client
        if getattr(client, "offline_mode", False):
            return "offline"
        if getattr(client, "is_authenticated", False):
            user = getattr(client, "user", None)
            uid = ""
            if isinstance(user, dict):
                uid = str(user.get("id") or user.get("username") or "").strip()
            base = str(getattr(client, "base_url", "") or "").strip().rstrip("/")
            if base or uid:
                return f"{base}|{uid}"
        return hosting_schedule.DEFAULT_ACCOUNT_KEY

    def _reminder_account_key(self, record_owner: str | None = None) -> str:
        text = str(record_owner or "").strip()
        if text:
            return text
        with contextlib.suppress(Exception):
            _, _, acc = self._business_record_access()
            if acc:
                return str(acc).strip()
        return self._schedule_account_key()

    def _greeting_review_cleared_at(self, record_owner: str | None = None) -> float:
        store = getattr(self, "reminder_store", None)
        if store is None:
            return 0.0
        vals = []
        if record_owner:
            vals.append(float(store.get_watermarks(record_owner).get("greeting_review_cleared_at") or 0.0))
        sched_key = self._schedule_account_key()
        if sched_key and sched_key != record_owner:
            vals.append(float(store.get_watermarks(sched_key).get("greeting_review_cleared_at") or 0.0))
        return max(vals) if vals else 0.0

    def _reply_takeover_cleared_at(self, record_owner: str | None = None) -> float:
        store = getattr(self, "reminder_store", None)
        if store is None:
            return 0.0
        vals = []
        if record_owner:
            vals.append(float(store.get_watermarks(record_owner).get("reply_takeover_cleared_at") or 0.0))
        sched_key = self._schedule_account_key()
        if sched_key and sched_key != record_owner:
            vals.append(float(store.get_watermarks(sched_key).get("reply_takeover_cleared_at") or 0.0))
        return max(vals) if vals else 0.0

    def _has_blocking_anomaly_for_schedule(self) -> bool:
        mon = getattr(self, "anomaly_monitor", None)
        if mon is None:
            return False
        alert = mon.active_alert_dict()
        if not isinstance(alert, dict):
            return False
        code = str(alert.get("code") or "").strip().lower()
        if code == "window_lost" and not self.is_window_lost_check_enabled():
            return False
        if bool(alert.get("requires_manual_resume")):
            return True
        sev = str(alert.get("severity") or "").strip().lower()
        if sev in ("critical", "error"):
            return True
        if code in (
            "human_verification_required",
            "login_expired",
            "window_lost",
            "boss_app_error",
            "rate_limited",
            "capture_black_frame",
        ):
            return True
        return False

    def _current_hosting_runtime_state(self) -> tuple[str, str | None]:
        """Return ``(phase, mode)`` where phase in ``idle|running|paused`` and mode in ``combined|greeting_only|reply_only|None``."""
        with self._lock:
            run_id = self._active_run_id
            cfg = self._active_loop_config
            thread = self._loop_thread
            reply_only_active = bool(getattr(self, "_reply_only_hosting_active", False))
        followup_running = bool(
            getattr(self, "followup_controller", None) is not None
            and self.followup_controller.is_running()
        )
        if run_id:
            phase = "running" if (thread is not None and thread.is_alive()) else "idle"
            with contextlib.suppress(Exception):
                with contextlib.closing(self._open_ledger()) as db:
                    row = db.execute("SELECT state FROM run_control WHERE run_id=?", (run_id,)).fetchone()
                    if row and row[0]:
                        st = str(row[0]).strip().lower()
                        if st in ("running", "paused"):
                            phase = st
                        elif st in ("stopped", "completed", "error"):
                            phase = "idle"
            if phase in ("running", "paused"):
                auto_rep = bool(cfg.auto_reply_enabled) if cfg is not None else False
                return phase, ("combined" if auto_rep else "greeting_only")
        reply_st = self.auto_reply_controller.status(combined_active=False)
        standalone = str(reply_st.get("standalone_state") or "idle").strip().lower()
        if followup_running:
            return "running", "reply_only"
        if (reply_only_active or standalone in ("running", "paused")) and standalone in ("running", "paused"):
            return standalone, "reply_only"
        return "idle", None

    def _mark_schedule_manual_stop(self, *, now: datetime | None = None) -> None:
        acct = self._schedule_account_key()
        with self._lock:
            self._schedule_managed_run = False
            self._schedule_managed_mode = None
        with contextlib.suppress(Exception):
            marked = self.schedule_store.mark_manual_stop(acct, now=now)
            if marked:
                self.log("info", "schedule", "已记录当前定时时段手动停止，本时段内不再自动重启")

    def _schedule_can_operate_account(self) -> bool:
        client = self.platform_client
        if getattr(client, "offline_mode", False):
            return True
        if not getattr(client, "is_authenticated", False):
            return False
        if getattr(client, "is_guest", False):
            return False
        return True

    def _schedule_stop_current_hosting(self, *, reason: str) -> None:
        with self._lock:
            run_id = self._active_run_id
            reply_only_active = bool(getattr(self, "_reply_only_hosting_active", False))
        followup_running = bool(
            getattr(self, "followup_controller", None) is not None
            and self.followup_controller.is_running()
        )
        if run_id:
            self._stop_active_loop(str(run_id), reason=reason)
        if reply_only_active or followup_running or self.auto_reply_controller.is_standalone_active_or_stopping():
            with self._lock:
                self._reply_only_hosting_active = False
            self.auto_reply_controller.stop_standalone(join_timeout=2.0)
            if followup_running:
                self.followup_controller.stop(join_timeout=2.0)
            self._check_reply_stopped()
            summary = self._idle_run_status()
            self.emit_event("event.run_state", summary)

    def _schedule_start_mode(self, mode: str, *, window_label: str, mode_label: str, job_keys=()) -> bool:
        self._check_stop_boundary()
        if not getattr(self.platform_client, "offline_mode", False):
            verify = getattr(self.platform_client, "verify_schedule_session", None)
            if callable(verify):
                account = self._schedule_account_key()
                started = time.monotonic()
                try:
                    verify()
                finally:
                    self.log("info", "schedule", f"session_ms={int(1000 * (time.monotonic() - started))}")
                self._check_stop_boundary()
                if account != self._schedule_account_key() or not self._schedule_can_operate_account():
                    raise protocol.ProtocolError(protocol.AUTH_REQUIRED, "login_required")
        if mode == "reply_only":
            if not getattr(self.platform_client, "offline_mode", False):
                # Never start an unattended worker just because a time was
                # saved. Require an explicitly enabled mapping for replies.
                if not any(row.get("auto_reply") and row.get("cloud_job_id") is not None
                           for row in self._selected_hosting_jobs()):
                    raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "no_reply_mapping")
            self._prepare_hosting_display(scheduled=True)
            self.auto_reply_controller.start_standalone()
            with self._lock:
                self._reply_only_hosting_active = True
                self._schedule_managed_run = True
                self._schedule_managed_mode = "reply_only"
            status_payload = self._idle_run_status()
            status_payload["detail"] = "schedule_reply_only_started"
            self.emit_event("event.run_state", status_payload)
            self.log("info", "schedule", f"定时运行已自动启动：{window_label}（{mode_label}）")
            return True

        want_reply = mode == "combined"
        start_params: dict[str, Any] = {
            "multi_job": True,
            "auto_reply_enabled": want_reply,
            "_from_scheduler": True,
        }
        if getattr(self.platform_client, "offline_mode", False):
            catalog = self.provider.list_jobs()
            local_jobs = list((catalog or {}).get("jobs") or []) if isinstance(catalog, dict) else list(catalog or [])
            if local_jobs:
                first_job = local_jobs[0]
                start_params = {
                    "job_id": str(first_job.get("project_id") or first_job.get("id") or ""),
                    "auto_reply_enabled": want_reply,
                    "_from_scheduler": True,
                }
        if job_keys:
            if getattr(self.platform_client, "offline_mode", False):
                raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "boss_job_list_changed")
            start_params["_schedule_job_keys"] = list(job_keys)
        start_params["_notice_window"] = window_label
        self._rpc_run_start(start_params)
        with self._lock:
            self._schedule_managed_run = True
            self._schedule_managed_mode = mode
        self.log("info", "schedule", f"定时运行已自动启动：{window_label}（{mode_label}）")
        return True

    def _schedule_failure(self, action: str, exc: Exception, status: dict[str, Any], *,
                          previous_wait: tuple[tuple, float] | None = None) -> dict[str, Any]:
        if self._terminating.is_set():
            return {"ok": True, "action": "manual_stop", "status": status}
        # ProtocolError.data and arbitrary exception strings may contain personal data.
        # Expose only known machine codes and locally authored remediation text.
        reasons = {
            "no_hosting_action_selected": "请检查在招岗位映射、招呼目标和自动回复开关",
            "no_reply_mapping": "请为当前在招岗位绑定云端岗位并启用自动回复",
            "boss_account_changed": "BOSS 账号已切换，请重新拉取岗位",
            "boss_job_list_changed": "在招岗位已变化，请重新拉取并确认映射",
            "ambiguous_boss_job_title": "存在同名岗位，请确认映射",
            "recommend_job_mapping_mismatch": "推荐页切岗未成功，请检查当前岗位",
            "greeting_receipt_pending": "招呼回执未确认，已跳过该候选人",
            "job_quota_reached": "当前岗位已达到招呼目标",
            "run_already_active": "已有托管任务正在运行",
            "auto_reply_worker_still_stopping": "正在等待上一个回复任务停止",
            "hosting_stop_pending": "正在等待上一轮托管停止",
            "hosting_stop_timeout": "上一轮托管超过 2 分钟仍未退出，请检查桌面端任务状态",
            "guest_role_not_permitted": "当前账号没有托管权限",
            "anomaly_still_active": "请处理异常后恢复托管",
            "schedule_jobs_empty": "未读到在招岗位，请检查职位管理，稍后自动重试",
            "schedule_fetch_failed": "岗位核对未通过，稍后自动重试",
            "platform_unavailable": "平台连接暂时不可用，正在自动重试",
            "platform_busy": "平台请求受限，请稍后重试",
            "platform_forbidden": "平台拒绝访问，请核对账号权限",
            "platform_login": "平台登录已失效，请重新登录",
            "platform_changed": "平台账号已变化，请重新确认托管配置",
            "platform_wordbook": "云端词库不可用，请核对岗位映射和词库内容",
            "platform_error": "平台请求未成功，请检查平台状态",
        }
        rpc = isinstance(exc, protocol.ProtocolError)
        key = exc.message.partition(":")[0] if rpc else ""
        reason = key if key in reasons else type(exc).__name__
        code = exc.code if rpc else "-"
        if isinstance(exc, platform_mod.PlatformClientError):
            http = exc.status_code
            if type(http) is int and 100 <= http <= 599:
                code = http
            if http == 401 or exc.code in ("invalid_session", "session_expired", "authentication_required"):
                reason = "platform_login"
            elif http == 403:
                reason = "platform_forbidden"
            elif http == 429:
                reason = "platform_busy"
            elif exc.code in ("session_changed", "operation_person_changed"):
                reason = "platform_changed"
            elif exc.code in ("wordbook_empty", "wordbook_not_found", "wordbook_job_mismatch", "job_not_found"):
                reason = "platform_wordbook"
            elif exc.code == "network_error" or http in (408, 500, 502, 503, 504):
                reason = "platform_unavailable"
            else:
                reason = "platform_error"
        if (rpc and exc.code in (protocol.FAILED_PRECONDITION, protocol.CONFLICT)
                and key in ("hosting_stop_pending", "auto_reply_worker_still_stopping")):
            # A switch can become an idle start on the next tick. Keep one timer
            # for consecutive waits within the same account, slot and target mode.
            scope = (self._schedule_account_key(), tuple(status.get("active_instances", ())), status.get("mode"))
            now = time.monotonic()
            since = previous_wait[1] if previous_wait and previous_wait[0] == scope else now
            self._schedule_stop_wait = (scope, since)
            if now - since < 120:
                self._schedule_notice = reasons[key]
                status.update(notice=self._schedule_notice, summary_text=self._schedule_notice)
                return {"ok": True, "action": "stop_pending", "reason": key, "status": status}
            reason = "hosting_stop_timeout"
        notice = reasons.get(reason, "请检查登录状态及岗位映射")
        if rpc and exc.code in (protocol.AUTH_REQUIRED, protocol.AUTH_FAILED):
            notice = "平台登录已失效，请重新登录"
        self._personal_notice("schedule_error", window=status.get("window_label") or "",
                              reason="session_expired" if notice == "平台登录已失效，请重新登录"
                              else (reason if reason in reasons else action))
        self._schedule_notice = notice
        status.update(notice=notice, summary_text=notice)
        stage = {"start_failed": "自动启动", "switch_failed": "切换模式",
                 "refresh_jobs": "核对岗位", "tick_failed": "调度检查"}[action]
        line = (f"定时运行{stage}未就绪：{notice} reason={reason} "
                f"code={code} mode={status.get('mode') or '-'} "
                f"window={status.get('window_label') or '-'} "
                f"jobs_date={self._published_jobs_date or '-'} open_jobs={len(self._cached_open_jobs_list())}")
        now = time.monotonic()
        if line != self._schedule_failure_key or now - self._schedule_failure_logged >= 120:
            self.log("warning", "schedule", line)
            self._schedule_failure_key = line
            self._schedule_failure_logged = now
            # Only allowlisted fields; never include exception details, account or job titles.
            safe_reason = reason if reason in reasons else "schedule_error"
            mode = status.get("mode")
            mode = mode if mode in ("combined", "reply_only", "greeting_only") else "unknown"
            report_key = (action, safe_reason, mode)
            if now - self._schedule_report_at.get(report_key, -1800.) >= 1800:
                self._schedule_report_at[report_key] = now
                threading.Thread(target=self._safe_auto_report, kwargs={
                    "trigger_stage": "startup", "error_type": "boss_ui_error", "severity": "warning",
                    "title": f"定时运行{stage}未就绪 · {safe_reason}", "message": reasons.get(safe_reason, "定时运行异常"),
                    "context_json": {"mode": mode, "code": safe_reason, "open_jobs": len(self._cached_open_jobs_list())},
                    "include_recent_logs": False,
                }, name="schedule-failure-report", daemon=True).start()
        return {"ok": False, "action": action, "reason": reason, "status": status}

    def _schedule_prepare_jobs(self, status: dict[str, Any]) -> dict[str, Any] | None:
        today = platform_mod._china_today_iso()
        with self._lock:
            date = self._published_jobs_date
            valid = date == today and self._published_jobs_meta.get("ok") is not False
        if self.is_self_check_running():
            self._schedule_notice = "正在等待自检完成"
            return {"ok": True, "action": "self_check_pending", "status": status}
        if valid and self._cached_open_jobs_list():
            self._schedule_refresh_after = 0
            return None
        if time.monotonic() < self._schedule_refresh_after:
            return {"ok": False, "action": "refresh_pending", "status": status}
        self._schedule_notice = "正在核对今日岗位"
        self.log("info", "schedule", f"核对在招岗位 jobs_date={date or '-'} today={today} mode={status['mode']}")
        try:
            jobs = self._rpc_boss_fetch_published_jobs({"_trigger_source": "schedule"})
            if not jobs.get("ok"):
                raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "schedule_fetch_failed")
            count = len(self._cached_open_jobs_list())
            if not count or self._published_jobs_date != platform_mod._china_today_iso():
                raise protocol.ProtocolError(protocol.FAILED_PRECONDITION, "schedule_jobs_empty")
        except Exception as exc:
            self._schedule_refresh_after = time.monotonic() + 90
            return self._schedule_failure("refresh_jobs", exc, status)
        self._schedule_refresh_after = 0
        self._schedule_notice = ""
        self.log("info", "schedule", f"岗位核对完成 open_jobs={count}，重新检查当前时段")
        # Fetch may span a window boundary. Never start using the previous tick.
        self._hosting_sched_wake.set()
        return {"ok": True, "action": "refresh_jobs", "status": status}

    def check_hosting_schedule_tick(self, *, now: datetime | None = None) -> dict[str, Any]:
        """Evaluate multi-slot hosting schedule and apply safe start/mode-switch/stop transitions."""
        if self._terminating.is_set() or self._termination_error:
            return {"ok": True, "action": "manual_stop"}
        if not self._hosting_sched_lock.acquire(blocking=False):
            return {"ok": True, "action": "busy_skipped"}
        try:
            previous_wait, self._schedule_stop_wait = self._schedule_stop_wait, None
            if previous_wait:
                self._schedule_notice = ""
            acct = self._schedule_account_key()
            can_operate = self._schedule_can_operate_account()
            blocked = self._has_blocking_anomaly_for_schedule()
            phase, current_mode = self._current_hosting_runtime_state()
            with self._lock:
                managed_running = bool(self._schedule_managed_run)

            eval_state = self.schedule_store.evaluate(
                acct,
                now=now,
                managed_running=managed_running,
                actual_running=(phase == "running"),
                blocked_by_anomaly=blocked,
            )

            if not eval_state["enabled"]:
                if managed_running:
                    self._schedule_stop_current_hosting(reason="schedule_disabled")
                    with self._lock:
                        self._schedule_managed_run = False
                        self._schedule_managed_mode = None
                self._schedule_notice = ""
                return {"ok": True, "action": "disabled", "status": eval_state}
            if not can_operate:
                return {"ok": True, "action": "not_authenticated", "status": eval_state}

            # Case 1: Active unaborted slot window
            if eval_state["active"]:
                if blocked:
                    return {"ok": True, "action": "blocked_by_anomaly", "status": eval_state}
                desired_mode = str(eval_state.get("mode") or "")
                window_label = str(eval_state.get("window_label") or "")
                mode_label = str(eval_state.get("mode_label") or "")
                if not desired_mode:
                    return {"ok": True, "action": "noop", "status": eval_state}
                if phase == "paused":
                    # Never fight a manually paused or anomaly-paused run
                    return {"ok": True, "action": "respect_paused", "status": eval_state}
                if (managed_running and phase == "running"
                        and current_mode in ("combined", "greeting_only")
                        and desired_mode in ("combined", "greeting_only")):
                    with contextlib.suppress(Exception):
                        self._schedule_progress_notice()
                window = tuple(eval_state["active_instances"])
                job_keys = tuple(eval_state.get("job_keys") or ())
                scope_changed = managed_running and self._schedule_job_keys != job_keys

                def plan_changed():
                    if acct != self._schedule_account_key():
                        return True
                    latest = self.schedule_store.evaluate(acct, now=now)
                    return latest["mode"] != desired_mode or tuple(latest.get("job_keys") or ()) != job_keys
                # The greeting loop hands off to replies when its target is met.
                # Do not restart the same batch at every scheduler tick.
                if (current_mode == "reply_only" and desired_mode == "combined" and managed_running
                        and not scope_changed and self._schedule_managed_mode == desired_mode and self._schedule_window == window):
                    return {"ok": True, "action": "already_running", "status": eval_state}

                # A cold start or failed self-check leaves no fetch date. Do
                # not treat that as a verified empty list or reuse old mappings.
                if (not getattr(self.platform_client, "offline_mode", False)
                        and desired_mode != current_mode and current_mode in (None, "reply_only")):
                    refresh = self._schedule_prepare_jobs(eval_state)
                    if refresh is not None:
                        return refresh
                # Job inspection may have taken seconds. Ignore a superseded plan.
                if plan_changed():
                    return {"ok": True, "action": "schedule_changed", "status": eval_state}
                self._schedule_notice = ""
                if phase == "idle":
                    try:
                        self._schedule_start_mode(desired_mode, window_label=window_label, mode_label=mode_label, **({"job_keys": job_keys} if job_keys else {}))
                        self._schedule_job_keys = job_keys
                        self._schedule_window = window
                        return {"ok": True, "action": "started", "mode": desired_mode, "status": eval_state}
                    except Exception as exc:
                        return self._schedule_failure("start_failed", exc, eval_state, previous_wait=previous_wait)
                if phase == "running" and (current_mode != desired_mode or scope_changed):
                    # Smooth mode transition
                    old_label = hosting_schedule.format_mode_label(
                        current_mode in ("combined", "greeting_only"),
                        current_mode in ("combined", "reply_only"),
                    )
                    if not scope_changed and current_mode in ("combined", "greeting_only") and desired_mode in ("combined", "greeting_only"):
                        want_reply = desired_mode == "combined"
                        with self._lock:
                            if self._active_loop_config is not None:
                                self._active_loop_config.auto_reply_enabled = want_reply
                            if self._active_loop is not None and getattr(self._active_loop, "config", None) is not None:
                                self._active_loop.config.auto_reply_enabled = want_reply
                            self._schedule_managed_mode = desired_mode
                            run_id = self._active_run_id
                        if run_id:
                            with contextlib.closing(self._open_ledger()) as db:
                                summary = self._run_summary(db, str(run_id))
                            self.emit_event("event.run_state", summary)
                        self._schedule_window = window
                        self.log("info", "schedule", f"定时运行已平滑切换模式：{old_label} → {mode_label}")
                        return {"ok": True, "action": "switched_mode", "mode": desired_mode, "status": eval_state}
                    try:
                        self._schedule_stop_current_hosting(reason="schedule_mode_switch")
                        if plan_changed():
                            self._hosting_sched_wake.set()
                            return {"ok": True, "action": "schedule_changed", "status": eval_state}
                        self._schedule_start_mode(desired_mode, window_label=window_label, mode_label=mode_label, **({"job_keys": job_keys} if job_keys else {}))
                        self._schedule_job_keys = job_keys
                        self._schedule_window = window
                        self.log("info", "schedule", f"定时运行已平滑切换模式：{old_label} → {mode_label}")
                        return {"ok": True, "action": "switched_mode", "mode": desired_mode, "status": eval_state}
                    except Exception as exc:
                        return self._schedule_failure("switch_failed", exc, eval_state, previous_wait=previous_wait)
                return {"ok": True, "action": "already_running", "mode": current_mode, "status": eval_state}

            self._schedule_notice = ""
            # Case 2: Outside all active windows (or manually stopped)
            if not eval_state["in_window"] and managed_running:
                if phase in ("running", "paused"):
                    self._schedule_stop_current_hosting(reason="schedule_window_ended")
                    self.log("info", "schedule", "当前已离开定时运行时段，已自动安全停止托管")
                    action = "stopped_window_ended"
                else:
                    action = "cleared_managed_flag"
                with self._lock:
                    self._schedule_managed_run = False
                    self._schedule_managed_mode = None
                return {"ok": True, "action": action, "status": eval_state}

            return {"ok": True, "action": "idle", "status": eval_state}
        except protocol.ProtocolError as exc:
            # Leaving a slot or disabling the schedule can also wait for the old worker.
            if exc.message.partition(":")[0] not in ("hosting_stop_pending", "auto_reply_worker_still_stopping"):
                raise
            return self._schedule_failure("tick_failed", exc, {}, previous_wait=previous_wait)
        finally:
            self._hosting_sched_lock.release()

    def _schedule_status_payload(self, *, now: datetime | None = None) -> dict[str, Any]:
        acct = self._schedule_account_key()
        cfg = self.schedule_store.get_config(acct)
        phase, _ = self._current_hosting_runtime_state()
        with self._lock:
            managed = bool(self._schedule_managed_run)
        status = self.schedule_store.evaluate(
            acct,
            now=now,
            managed_running=managed,
            actual_running=(phase == "running"),
            blocked_by_anomaly=self._has_blocking_anomaly_for_schedule(),
        )
        if status["active"] and self._schedule_notice and not status["blocked_by_anomaly"]:
            status["notice"] = self._schedule_notice
            status["summary_text"] = self._schedule_notice
        return {
            "ok": True,
            "enabled": cfg["enabled"],
            "reply_scope": cfg["reply_scope"],
            "slots": cfg["slots"],
            "updated_at": cfg.get("updated_at"),
            "status": status,
        }

    def _rpc_schedule_config_get(self, _params: dict[str, Any]) -> dict[str, Any]:
        return self._schedule_status_payload()

    def _rpc_schedule_config_save(self, params: dict[str, Any]) -> dict[str, Any]:
        self._assert_not_guest_for_reply()
        p = params if isinstance(params, dict) else {}
        acct = self._schedule_account_key()
        current = self.schedule_store.get_config(acct)
        enabled = bool(p["enabled"]) if "enabled" in p and p.get("enabled") is not None else bool(current["enabled"])
        slots = p["slots"] if "slots" in p else current["slots"]
        saved, err = self.schedule_store.save_config(
            acct, enabled=enabled, slots=slots, reply_scope=p.get("reply_scope", current["reply_scope"]),
            armed=p.get("start_now") is True and not self._terminating.is_set(),
        )
        if err is not None or saved is None:
            raise protocol.ProtocolError(
                protocol.INVALID_PARAMS,
                "invalid_schedule_config",
                {"message": err or "定时运行配置无效"},
            )
        if saved["armed"]:
            self._termination_error = False
            self._schedule_display_prepared = False
            self._schedule_refresh_after = 0
        self._schedule_notice = ""
        # Only the background scheduler starts/stops workers. Saving the
        # schedule must never wait on BOSS UI automation.
        self._hosting_sched_wake.set()
        return self._schedule_status_payload()

    def _clear_reply_handoffs_in_db(self, account_key: str, *, cleared_at_ts: float) -> int:
        """Mark active reply handoffs as cleared without deleting any chat archive or reply history."""
        if not self.reply_db_path.is_file():
            return 0
        verified_chats: set[str] = set()
        uncertain_chats: set[str] = set()
        if account_key:
            preferences: dict[str, Any] = {}
            with contextlib.suppress(Exception):
                preferences = self._open_reply_preferences().data
            for storage_key in ("sent_replies", "reply_records"):
                history = preferences.get(storage_key)
                if not isinstance(history, list):
                    continue
                for row in history:
                    if isinstance(row, dict) and isinstance(chat := row.get("conversation_key"), str) and chat.strip():
                        target = verified_chats if self._reply_record_matches_account(row, account_key) else uncertain_chats
                        target.add("chat:" + chat)
            verified_chats.difference_update(uncertain_chats)

        updated_count = 0
        with contextlib.closing(sqlite3.connect(str(self.reply_db_path), timeout=3)) as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}
            if "handoffs" not in tables:
                return 0
            cols = {row[1] for row in db.execute("PRAGMA table_info(handoffs)").fetchall()}
            if "cleared_at" not in cols:
                db.execute("ALTER TABLE handoffs ADD COLUMN cleared_at REAL")
            has_owners = "handoff_owners" in tables
            if account_key and has_owners:
                cur = db.execute(
                    """UPDATE handoffs
                       SET cleared_at = ?
                       WHERE (cleared_at IS NULL OR updated > cleared_at)
                         AND (
                             conversation IN (SELECT conversation FROM handoff_owners WHERE owner = ?)
                             OR (
                                 conversation NOT IN (SELECT conversation FROM handoff_owners)
                                 AND conversation IN (SELECT value FROM json_each(?))
                             )
                         )""",
                    (cleared_at_ts, account_key, json.dumps(sorted(verified_chats))),
                )
            elif account_key:
                cur = db.execute(
                    """UPDATE handoffs
                       SET cleared_at = ?
                       WHERE (cleared_at IS NULL OR updated > cleared_at)
                         AND conversation IN (SELECT value FROM json_each(?))""",
                    (cleared_at_ts, json.dumps(sorted(verified_chats))),
                )
            else:
                cur = db.execute(
                    "UPDATE handoffs SET cleared_at = ? WHERE (cleared_at IS NULL OR updated > cleared_at)",
                    (cleared_at_ts,),
                )
            updated_count = int(cur.rowcount or 0)
            db.commit()
        return updated_count

    def _rpc_reminders_clear_manual(self, params: dict[str, Any]) -> dict[str, Any]:
        """Persistently clear manual-review and/or reply-takeover reminders without deleting history."""
        self._assert_not_guest_for_reply()
        p = params if isinstance(params, dict) else {}
        scope = str(p.get("scope") or "all").strip().lower()
        if scope not in ("all", "greeting", "reply"):
            raise protocol.ProtocolError(
                protocol.INVALID_PARAMS,
                "invalid_reminder_scope",
                {"message": "不支持的提醒清空范围"},
            )
        explicit_account = str(p.get("records_account") or "").strip()
        _, _, biz_account = self._business_record_access()
        record_owner = explicit_account or biz_account or ""
        sched_acct = self._schedule_account_key()
        now_ts = time.time()

        # Persist watermarks on both record_owner (if known) and platform schedule account key so
        # reminders stay cleared even if native BOSS window identity reconnects later.
        watermarks: dict[str, Any] = {}
        if record_owner:
            watermarks = self.reminder_store.record_clear(record_owner, scope=scope, cleared_at_ts=now_ts)
        if sched_acct and sched_acct != record_owner:
            wm2 = self.reminder_store.record_clear(sched_acct, scope=scope, cleared_at_ts=now_ts)
            if not watermarks:
                watermarks = wm2

        cleared_reply_count = 0
        if scope in ("all", "reply"):
            with contextlib.suppress(Exception):
                cleared_reply_count = self._clear_reply_handoffs_in_db(record_owner, cleared_at_ts=now_ts)

        if scope in ("all", "greeting"):
            with self._lock:
                if self._active_run_id and isinstance(self._active_loop_stats, dict):
                    raw_rev = int(
                        self._active_loop_stats.get("review") or self._active_loop_stats.get("takeover") or 0
                    )
                    self._active_loop_review_cleared_baseline = (str(self._active_run_id), raw_rev)

        run_status = self._rpc_run_status({})
        self.emit_event("event.run_state", run_status)
        scope_zh = {"all": "全部转人工", "greeting": "招呼转人工", "reply": "回复待接管"}[scope]
        self.log("info", "reminders", f"已清空{scope_zh}提醒")
        total_metrics = (run_status.get("metrics_by_scope") or {}).get("total") or {}
        return {
            "ok": True,
            "scope": scope,
            "cleared_at": now_ts,
            "cleared_reply_count": cleared_reply_count,
            "watermarks": watermarks,
            "remaining_greeting_reminders": int(
                total_metrics.get("review", (run_status.get("stats") or {}).get("review") or 0)
            ),
            "remaining_reply_takeovers": int(
                total_metrics.get("pending_takeover", (run_status.get("stats") or {}).get("pending_takeover") or 0)
            ),
            "run_status": run_status,
        }

    # ------------------------------------------------------------------ Follow-Up Reply IPC (Tasks 3 & 4)

    def _format_followup_config_response(self, cfg: dict[str, Any]) -> dict[str, Any]:
        return {
            "ok": True,
            "config": dict(cfg),
            **cfg,
        }

    def _rpc_followup_config_get(self, _params: dict[str, Any]) -> dict[str, Any]:
        return self._format_followup_config_response(self.followup_controller.get_config())

    def _rpc_followup_config_save(self, params: dict[str, Any]) -> dict[str, Any]:
        self._assert_not_guest_for_reply()
        updated = self.followup_controller.save_config(params or {})
        return self._format_followup_config_response(updated)

    def _rpc_followup_status(self, _params: dict[str, Any]) -> dict[str, Any]:
        return self.followup_controller.status()

    def _rpc_followup_start(self, params: dict[str, Any]) -> dict[str, Any]:
        self._check_stop_boundary()
        self._assert_not_guest_for_reply()
        if self.has_active_loop():
            raise protocol.ProtocolError(
                protocol.CONFLICT,
                "greeting_run_active_ui_busy",
                {
                    "active_run_id": self._active_run_id,
                    "message": "当前正在运行自动打招呼托管，请等待招呼完成或先暂停后再手动启动跟进回复",
                },
            )
        latched = self.anomaly_monitor.active_alert_dict()
        if latched is not None and latched.get("requires_manual_resume"):
            raise protocol.ProtocolError(
                protocol.ANOMALY_ACTIVE,
                f"anomaly_still_active:{latched.get('code')}",
                {"active_alert": latched, "reason": "anomaly_still_active"},
            )
        p = params if isinstance(params, dict) else {}
        overrides = {
            k: p[k]
            for k in ("date_range", "reply_peer_read_unreplied", "reply_we_unreplied")
            if k in p and p[k] is not None
        }
        trigger = str(p.get("trigger") or "manual").strip() or "manual"
        result = self.followup_controller.start(overrides=overrides or None, trigger=trigger)
        with self._lock:
            self._reply_only_hosting_active = True
        self.emit_event("event.run_state", self._idle_run_status())
        return result

    def _rpc_followup_stop(self, params: dict[str, Any]) -> dict[str, Any]:
        join_timeout = 2.0
        if isinstance(params, dict) and params.get("join_timeout") is not None:
            join_timeout = max(0.05, min(10.0, float(params["join_timeout"])))
        result = self.followup_controller.stop(join_timeout=join_timeout)
        with self._lock:
            self._reply_only_hosting_active = False
        self.emit_event("event.run_state", self._idle_run_status())
        return result

    def _rpc_reply_layout_ready(self, params):
        with self._reply_layout_lock:
            request = self._reply_layout_requests.get(params.get("ticket"))
            if not request:
                return {"ok": False}
            ready, result = request
            result["collapsed"] = params.get("collapsed") is True
            ready.set()
        return {"ok": True}

    def _prepare_chat_layout(self):
        # Rust owns both the actual drawer HWND and the docking state. Do not
        # infer overlap from screen resolution, or dispatch a click while resizing.
        if not self._desktop_connections or self._terminating.is_set():
            return False
        ticket = time.monotonic_ns()
        ready, result = threading.Event(), {}
        with self._reply_layout_lock:
            self._reply_layout_requests[ticket] = (ready, result)
        try:
            if not self.emit_event("event.reply_layout", {"ticket": ticket}):
                return False
            deadline = time.monotonic() + 1.5
            while not ready.wait(.05):
                if self._terminating.is_set():
                    return False
                if time.monotonic() >= deadline:
                    self.log("warn", "auto_reply", "reply_layout=timeout")
                    return False
            if result.get("collapsed"):
                self.log("info", "auto_reply", "reply_layout=collapsed 已收起侧栏，为聊天区留出空间")
                return True
            return False
        finally:
            with self._reply_layout_lock:
                self._reply_layout_requests.pop(ticket, None)

    def _rpc_reply_force_current_dialog(self, params: dict[str, Any]) -> dict[str, Any]:
        self._check_stop_boundary()
        self._assert_not_guest_for_reply()
        preview_only = bool(params.get("preview_only", False))
        res = self.auto_reply_controller.force_reply_current_dialog(
            preview_only=preview_only,
            active_run_id=self._active_run_id,
        )
        cleared_list = [str(c).strip() for c in (res.get("cleared_anomalies") or []) if str(c).strip()]
        if cleared_list and not res.get("active_alert"):
            self.emit_event(
                "event.health_alert",
                {
                    "cleared": True,
                    "cleared_code": cleared_list[0],
                    "cleared_codes": cleared_list,
                },
            )
        if not preview_only and str(res.get("action") or "") in ("replied", "manual"):
            self._broadcast_live_run_state(stage="reply_updated")
        return res

    def _open_reply_preferences(self):
        import preferences

        return preferences.Preferences(root=self.reply_prefs_root)

    @staticmethod
    def _flatten_reply_mappings(raw: dict[str, Any]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        if isinstance(raw.get("records"), list):
            account_name = str(raw.get("account") or "default")
            records_iter = [(account_name, raw["records"])]
        else:
            accounts = raw.get("accounts") or {}
            records_iter = [
                (str(acc), list((entry or {}).get("records") or []))
                for acc, entry in accounts.items()
                if isinstance(entry, dict)
            ]
        for acc, rec_list in records_iter:
            for rec in rec_list:
                if not isinstance(rec, dict):
                    continue
                rows.append(
                    {
                        "boss_job_name": str(rec.get("boss_title") or rec.get("boss_key") or ""),
                        "config_job_id": str(rec.get("greeting_position") or ""),
                        "reply_enabled": bool(rec.get("enabled", False)),
                        "pending_count": int(rec.get("pending_count", 0) or 0),
                        "account": acc,
                        "boss_key": str(rec.get("boss_key") or ""),
                    }
                )
        return rows

    @staticmethod
    def _format_takeover_timestamp(raw_val: Any) -> tuple[str, str | None, float | None]:
        """Format takeover timestamp as ``(display_cn, iso_cn, epoch_ts)``."""
        if raw_val is None or raw_val == "":
            return "", None, None
        cn_tz = timezone(timedelta(hours=8))
        s = str(raw_val).strip()
        try:
            ts_f = float(s)
            if ts_f > 946684800:  # >= 2000-01-01
                dt = datetime.fromtimestamp(ts_f, tz=cn_tz).replace(microsecond=0)
                return dt.strftime("%Y-%m-%d %H:%M:%S"), dt.isoformat(), ts_f
        except (TypeError, ValueError, OSError):
            pass
        dt_parsed = SidecarServer._record_timestamp(s)
        if dt_parsed is not None:
            dt_clean = dt_parsed.replace(microsecond=0)
            return dt_clean.strftime("%Y-%m-%d %H:%M:%S"), dt_clean.isoformat(), dt_clean.timestamp()
        return s, None, None

    def _flatten_takeovers(self, raw: dict[str, Any], *, handoff_name=None) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        seen_conv: set[str] = set()
        for idx, row in enumerate(raw.get("handoffs") or []):
            if not isinstance(row, dict):
                continue
            conv = str(row.get("conversation") or "")
            seen_conv.add(conv)
            stored_cand = str(row.get("candidate_name") or "").strip()
            resolved_cand = stored_cand or (handoff_name(conv) if handoff_name else None) or (
                "" if conv.startswith(("chat:", "handoff-")) else conv
            )
            clean_cand = llm_client.redact_pii(str(resolved_cand or "")).strip()
            display_time, iso_time, epoch_ts = self._format_takeover_timestamp(row.get("updated") or row.get("created"))
            items.append(
                {
                    "id": f"handoff-{idx}-{conv or idx}",
                    "conversation_id": conv or None,
                    "candidate_alias": clean_cand or "候选人",
                    "candidate_name": clean_cand or None,
                    "job_title": str(row.get("source") or "待确认岗位"),
                    "reason": llm_client.redact_pii(str(row.get("reason") or row.get("question") or "需人工介入")),
                    "created_at": display_time,
                    "created_at_iso": iso_time,
                    "updated_at_ts": epoch_ts,
                }
            )
        for idx, row in enumerate(raw.get("manual_conversations") or []):
            if not isinstance(row, dict):
                continue
            cid = str(row.get("id") or "")
            if cid and cid in seen_conv:
                continue
            display_time, iso_time, epoch_ts = self._format_takeover_timestamp(row.get("updated") or row.get("created"))
            clean_cid = llm_client.redact_pii(cid or "候选人")
            items.append(
                {
                    "id": f"manual-{cid or idx}",
                    "conversation_id": cid or None,
                    "candidate_alias": clean_cid,
                    "candidate_name": None if clean_cid == "候选人" else clean_cid,
                    "job_title": str(row.get("job") or "未知岗位"),
                    "reason": llm_client.redact_pii(str(row.get("reason") or "已转人工回复")),
                    "created_at": display_time,
                    "created_at_iso": iso_time,
                    "updated_at_ts": epoch_ts,
                }
            )
        return items

    def _rpc_reply_mappings_get(self, params: dict[str, Any]) -> dict[str, Any]:
        """Deprecated legacy reply mapping endpoint (retained empty-safe for backward compatibility)."""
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
                "deprecated": True,
            }
        return {
            "accounts": accounts,
            "path": str(prefs.path),
            "deprecated": True,
        }

    def _rpc_reply_mappings_save(self, params: dict[str, Any]) -> dict[str, Any]:
        prefs = self._open_reply_preferences()
        mappings = params.get("mappings")
        if isinstance(mappings, list) and "records" not in params:
            accounts = prefs.data.get("accounts") or {}
            default_account = str(params.get("account") or next(iter(accounts.keys()), "default")).strip() or "default"
            saved_count = 0
            for row in mappings:
                if not isinstance(row, dict):
                    continue
                boss_title = str(row.get("boss_job_name") or "").strip()
                if not boss_title:
                    continue
                acc = str(row.get("account") or default_account).strip() or default_account
                boss_key = str(row.get("boss_key") or f"title:{boss_title}").strip()
                existing = prefs.get(acc, {"key": boss_key, "title": boss_title})
                prefs.update(
                    acc,
                    {"key": boss_key, "title": boss_title},
                    cloud_company=str(existing.get("cloud_company") or ""),
                    cloud_position=str(existing.get("cloud_position") or ""),
                    enabled=bool(row.get("reply_enabled", False)),
                    confirmed=True,
                    boss_company=str(existing.get("boss_company") or ""),
                    auto_filled=bool(existing.get("auto_filled", False)),
                    greeting_position=str(row.get("config_job_id") or ""),
                )
                saved_count += 1
            result = self._rpc_reply_mappings_get({})
            result["saved_count"] = saved_count
            self.emit_event(
                "event.reply_queue",
                {
                    "event": "mappings_updated",
                    "account": default_account,
                    "count": saved_count,
                    "pending_count": 0,
                    "silence_remaining_sec": 0,
                    "silence_total_sec": 30,
                    "active_candidate_label": None,
                },
            )
            return result

        account = str(params.get("account") or "").strip()
        records = params.get("records")
        if not account or not isinstance(records, list):
            raise ValueError("account_and_records_required")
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
        self.emit_event(
            "event.reply_queue",
            {
                "event": "mappings_updated",
                "account": account,
                "count": saved_count,
                "pending_count": 0,
                "silence_remaining_sec": 0,
                "silence_total_sec": 30,
                "active_candidate_label": None,
            },
        )
        return result

    def _rpc_reply_takeovers_list(self, params: dict[str, Any]) -> dict[str, Any]:
        _, owner, account_key = self._business_record_access()
        expected_account = params.get("records_account", account_key)
        result = self._read_reply_takeovers(account_key if expected_account == account_key else "")
        if not self._record_account_is_current(owner, account_key):
            result["handoffs"] = []
        return result

    def _read_reply_takeovers(self, account_key: str, *, preferences: dict[str, Any] | None = None) -> dict[str, Any]:
        # A legacy chat is attributable only if every history reference proves
        # the same owner. An unowned or contradictory reference vetoes inference.
        verified_chats = set()
        uncertain_chats = set()
        if account_key:
            if preferences is None:
                preferences = {}
                with contextlib.suppress(Exception):
                    preferences = self._open_reply_preferences().data
            for storage_key in ("sent_replies", "reply_records"):
                history = preferences.get(storage_key)
                if not isinstance(history, list):
                    continue
                for row in history:
                    if isinstance(row, dict) and isinstance(chat := row.get("conversation_key"), str) and chat.strip():
                        target = verified_chats if self._reply_record_matches_account(row, account_key) else uncertain_chats
                        target.add("chat:" + chat)
            verified_chats.difference_update(uncertain_chats)

        try:
            self.reply_db_path.stat()
        except FileNotFoundError:
            return {"control": "stopped", "counts": {}, "manual_conversations": [], "handoffs": []}

        # The reply worker initializes and migrates its store. A records query
        # only needs a committed snapshot, including while a writer is active.
        database = self.reply_db_path.absolute().as_uri() + "?mode=ro"
        with contextlib.closing(sqlite3.connect(database, uri=True, timeout=2)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            tables = {
                row[0]
                for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
            }
            if "handoffs" in tables:
                has_owners = "handoff_owners" in tables
                handoff_cols = {row[1] for row in db.execute("PRAGMA table_info(handoffs)").fetchall()}
                cand_col = ", h.candidate_name" if "candidate_name" in handoff_cols else ""
                cleared_filter = (
                    " AND (h.cleared_at IS NULL OR h.updated > h.cleared_at)"
                    if "cleared_at" in handoff_cols
                    else ""
                )
                reply_cleared_watermark = self._reply_takeover_cleared_at(account_key)
                # Legacy stores without an owners table still require a verified chat.
                owners = "handoff_owners" if has_owners else "(SELECT NULL AS conversation, NULL AS owner WHERE 0)"
                raw_rows = [
                    dict(r)
                    for r in db.execute(
                        f"""SELECT h.conversation, h.question, h.reason, h.source, h.created, h.updated{cand_col}
                           FROM handoffs h LEFT JOIN {owners} o USING (conversation)
                           WHERE ? <> '' AND (o.owner = ? OR (
                               o.conversation IS NULL AND h.conversation IN (SELECT value FROM json_each(?))
                           )){cleared_filter}
                           ORDER BY h.updated DESC LIMIT 100""",
                        (account_key, account_key, json.dumps(sorted(verified_chats))),
                    )
                ]
                if reply_cleared_watermark > 0.0:
                    handoff_rows = [
                        r for r in raw_rows
                        if float(r.get("updated") or r.get("created") or 0.0) > reply_cleared_watermark
                    ]
                else:
                    handoff_rows = raw_rows
            else:
                handoff_rows = []
            control = (
                db.execute("SELECT value FROM settings WHERE key = 'control'").fetchone()
                if "settings" in tables
                else None
            )
        return {
            "control": control[0] if control else None,
            "counts": {},
            "manual_conversations": [],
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

    def _rpc_logs_copy_text(self, params: dict[str, Any]) -> dict[str, Any]:
        """Return strictly sanitized full running logs formatted as ``[时间] [模块] 内容`` for clipboard copy."""
        limit = max(1, min(int(params.get("limit") or 500), 1000))
        with self._lock:
            items = list(self._logs)
        text, count = error_reporter_mod.format_sanitized_log_lines(items, max_entries=limit)
        return {
            "ok": True,
            "text": f"# Boss Hosting Desktop v{self.app_version}\n{text}",
            "count": count,
            "sanitized": True,
        }

    def _default_log_export_dir(self, *, prefer_desktop: bool = True) -> Path:
        if prefer_desktop:
            desktop = Path.home() / "Desktop"
            if desktop.is_dir():
                try:
                    probe = desktop / f".boss-log-probe-{os.getpid()}.tmp"
                    probe.write_text("", encoding="utf-8")
                    probe.unlink(missing_ok=True)
                    return desktop
                except OSError:
                    pass
        logs_dir = state_paths.logs_dir()
        logs_dir.mkdir(parents=True, exist_ok=True)
        return logs_dir

    def _rpc_logs_export(self, params: dict[str, Any]) -> dict[str, Any]:
        """Export strictly sanitized running logs as a UTF-8 ``.log`` file (Desktop preferred, fallback logs dir)."""
        limit = max(1, min(int(params.get("limit") or 500), 1000))
        prefer_desktop = bool(params.get("prefer_desktop", True))
        dest_raw = params.get("output_path")
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
        if dest_raw:
            dest = Path(str(dest_raw)).expanduser().resolve()
        else:
            dest = self._default_log_export_dir(prefer_desktop=prefer_desktop) / f"boss-hosting-log-{stamp}.log"
        dest.parent.mkdir(parents=True, exist_ok=True)

        with self._lock:
            items = list(self._logs)
        body, count = error_reporter_mod.format_sanitized_log_lines(items, max_entries=limit)
        ver_info = _load_version()
        header = (
            f"# Boss Hosting Desktop 运行日志（已严格脱敏）\n"
            f"# 版本: v{ver_info['version']} ({ver_info['channel']}) | 导出时间: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime())} | 共 {count} 条\n"
        )
        content = header + (body + "\n" if body else "# 暂无运行日志\n")

        fd, tmp_name = tempfile.mkstemp(prefix=".bosslog-", suffix=".tmp", dir=dest.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, dest)
        finally:
            if os.path.exists(tmp_name):
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass

        self.log("info", "logs", f"exported_log file={dest.name} lines={count}")
        return {
            "ok": True,
            "path": str(dest),
            "output_path": str(dest),
            "filename": dest.name,
            "line_count": count,
            "bytes": len(content.encode("utf-8")),
            "sanitized": True,
        }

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
        secrets_summary = settings_sanitized.get("secrets") or {}
        redacted_items = sum(
            1
            for k, v in secrets_summary.items()
            if k.endswith("_configured") and bool(v)
        )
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
        return {
            "ok": True,
            "path": str(dest),
            "output_path": str(dest),
            "sanitized": True,
            "redacted_items": redacted_items,
        }

    # ------------------------------------------------------------------ RPC: platform.*

    def _rpc_platform_status(self, params: dict[str, Any]) -> dict[str, Any]:
        if "set_offline_mode" in params:
            offline = bool(params["set_offline_mode"])
            with self.current_performance.lock:
                if offline:
                    self.current_performance.disconnect()
                self.platform_client.set_offline_mode(offline)
        raw_base = str(params.get("base_url") or "").strip()
        if raw_base:
            rebind = bool(params.get("rebind", False))
            if not self.platform_client.is_authenticated:
                self.platform_client.set_base_url(raw_base)
            elif rebind:
                normalized = platform_mod.normalize_base_url(raw_base)
                if normalized != self.platform_client.base_url:
                    self._stop_for_account_change()
                    with self.current_performance.changing_person():
                        self.platform_client.logout(revoke_remote=False)
                        self.platform_client.set_base_url(normalized)
        refresh_error = ""
        if bool(params.get("refresh", False)) and self.platform_client.is_authenticated and not self.platform_client.offline_mode:
            try:
                status = self.platform_client.me()
                status["refreshed"] = True
                return status
            except platform_mod.PlatformClientError as exc:
                refresh_error = str(exc)
        status = self.platform_client.status()
        if refresh_error:
            status["refresh_error"] = refresh_error
        return status

    def _rpc_platform_login(self, params: dict[str, Any]) -> dict[str, Any]:
        self._stop_for_account_change()
        username = str(params.get("username") or "").strip()
        password = str(params.get("password") or "")
        base_url = str(params.get("base_url") or "").strip() or None
        remember_password = (
            bool(params["remember_password"]) if "remember_password" in params else None
        )
        auto_launch_boss = (
            bool(params["auto_launch_boss"]) if "auto_launch_boss" in params else None
        )
        use_saved_password = bool(params.get("use_saved_password", False))
        with self.current_performance.changing_person():
            result = self.platform_client.login(
                username,
                password,
                base_url=base_url,
                remember_password=remember_password,
                auto_launch_boss=auto_launch_boss,
                use_saved_password=use_saved_password,
            )
        user_info = result.get("user") or {}
        self.log(
            "info",
            "platform",
            f"platform_login role={user_info.get('role', '')} cloud_ai={result.get('cloud_ai_ready')}",
        )
        if result.get("authenticated"):
            flushed = self._flush_platform_retry_queue_safe(
                trigger="login",
                max_items=20,
                ignore_backoff=True,
            )
            if flushed is not None:
                result["retry_queue_flushed"] = flushed
                result["pending_queue_size"] = self.platform_client.pending_queue_size
            if self.error_reporter.pending_count > 0:
                try:
                    self.error_reporter.flush_queue(max_items=10)
                except Exception:
                    pass
        return result

    def _rpc_platform_login_prefs_save(self, params: dict[str, Any]) -> dict[str, Any]:
        prefs = self.platform_client.update_login_prefs(
            username=params.get("username"),
            remember_password=bool(params["remember_password"]) if "remember_password" in params else None,
            auto_launch_boss=bool(params["auto_launch_boss"]) if "auto_launch_boss" in params else None,
            clear_saved_password=bool(params.get("clear_saved_password", False)),
        )
        return {"ok": True, "login_prefs": prefs}

    def _rpc_platform_register(self, params: dict[str, Any]) -> dict[str, Any]:
        self._stop_for_account_change()
        username = str(params.get("username") or "").strip()
        password = str(params.get("password") or "")
        display_name = str(params.get("display_name") or "").strip()
        employee_name = str(params.get("employee_name") or "").strip()
        full_name = str(params.get("full_name") or "").strip()
        base_url = str(params.get("base_url") or "").strip() or None
        remember_password = (
            bool(params["remember_password"]) if "remember_password" in params else None
        )
        auto_launch_boss = (
            bool(params["auto_launch_boss"]) if "auto_launch_boss" in params else None
        )
        reserved = {
            "username",
            "password",
            "display_name",
            "employee_name",
            "full_name",
            "base_url",
            "client_type",
            "remember_password",
            "auto_login",
            "auto_launch_boss",
        }
        extra = {k: v for k, v in params.items() if k not in reserved and v is not None}
        with self.current_performance.changing_person():
            result = self.platform_client.register(
                username,
                password,
                display_name,
                employee_name=employee_name,
                full_name=full_name,
                base_url=base_url,
                remember_password=remember_password,
                auto_launch_boss=auto_launch_boss,
                **extra,
            )
        user_info = result.get("user") or {}
        self.log(
            "info",
            "platform",
            f"platform_register username={user_info.get('username', '')} role={user_info.get('role', '')} cloud_ai={result.get('cloud_ai_ready')}",
        )
        if result.get("authenticated"):
            flushed = self._flush_platform_retry_queue_safe(
                trigger="register",
                max_items=20,
                ignore_backoff=True,
            )
            if flushed is not None:
                result["retry_queue_flushed"] = flushed
                result["pending_queue_size"] = self.platform_client.pending_queue_size
        return result

    def _rpc_platform_logout(self, params: dict[str, Any]) -> dict[str, Any]:
        self._stop_for_account_change()
        revoke_remote = bool(params.get("revoke_remote", True))
        clear_saved = bool(params.get("clear_saved_password", False))
        with self.current_performance.changing_person():
            result = self.platform_client.logout(
                revoke_remote=revoke_remote, clear_saved_password=clear_saved,
            )
        self.log("info", "platform", "platform_logout completed")
        return result

    def _rpc_platform_runtime_ai(self, params: dict[str, Any]) -> dict[str, Any]:
        refresh = bool(params.get("refresh", True))
        if refresh and self.platform_client.is_authenticated and not self.platform_client.offline_mode:
            ai_profile = self.platform_client.get_runtime_ai_config()
        else:
            ai_profile = self.platform_client.ai_profile or {
                "configured": False,
                "provider": "deepseek",
                "model": "deepseek-flash",
                "base_url": "",
                "key_masked": "",
                "masked_key": "",
                "source": "none",
            }
        return {
            "ok": True,
            "cloud_ai_ready": self.platform_client.can_use_cloud_ai(),
            "ai_profile": ai_profile,
            **ai_profile,
        }

    def _rpc_platform_selector_catalog(self, params: dict[str, Any]) -> dict[str, Any]:
        active_only = bool(params.get("active_only", True))
        if params.get("include_paused") is True:
            return self.platform_client.get_selector_catalog(active_only=True, include_paused=True)
        return self.platform_client.get_selector_catalog(active_only=active_only)

    def _build_job_configs_snapshot(self) -> dict[str, Any]:
        """Merge cached open BOSS jobs, daily cloud mappings, and live GreetingQuotas remaining counts."""
        client = getattr(self, "platform_client", None)
        open_jobs = self._cached_open_jobs_list()
        daily_list = list(client.daily_mappings_list() or []) if client is not None and hasattr(client, "daily_mappings_list") else []
        by_title: dict[str, dict[str, Any]] = {}
        for m in daily_list:
            if isinstance(m, dict):
                t = str(m.get("boss_published_title") or "").strip()
                if t:
                    by_title[t] = dict(m)
        active_map = dict(getattr(client, "active_mapping", None) or {}) if client is not None else {}
        if active_map.get("boss_published_title") and active_map["boss_published_title"] not in by_title:
            by_title[str(active_map["boss_published_title"]).strip()] = active_map

        quota_acc = ""
        if getattr(self, "greeting_quotas", None) is not None and client is not None:
            with contextlib.suppress(Exception):
                quota_acc = self._quota_account()

        source_rows: list[dict[str, Any]] = []
        seen_titles: set[str] = set()
        for oj in open_jobs:
            t = oj["boss_published_title"]
            seen_titles.add(t)
            source_rows.append({"open_job": oj, "mapping": by_title.get(t, {})})
        if not open_jobs:
            for t, m in by_title.items():
                if t not in seen_titles:
                    source_rows.append({"open_job": None, "mapping": m})

        saved_order = (
            list(client.job_sort_order() or [])
            if client is not None and hasattr(client, "job_sort_order")
            else []
        )
        if saved_order or any(isinstance((row.get("mapping") or {}).get("sort_order"), int) for row in source_rows):
            order_map = {k: idx for idx, k in enumerate(saved_order)}
            indexed_rows = list(enumerate(source_rows))

            def _source_row_rank(pair: tuple[int, dict[str, Any]]) -> tuple[int, int]:
                orig_i, entry_row = pair
                oj_r = entry_row.get("open_job") or {}
                m_r = entry_row.get("mapping") or {}
                t_r = str(oj_r.get("boss_published_title") or m_r.get("boss_published_title") or "").strip()
                bid_r = oj_r.get("boss_job_id") or m_r.get("boss_job_id")
                bkey_r = str(
                    oj_r.get("boss_job_key")
                    or m_r.get("boss_job_key")
                    or (f"boss-id:{bid_r}" if bid_r else f"title:{t_r}")
                ).strip()
                if bkey_r and bkey_r in order_map:
                    return (order_map[bkey_r], orig_i)
                if t_r and f"title:{t_r}" in order_map:
                    return (order_map[f"title:{t_r}"], orig_i)
                if t_r and t_r in order_map:
                    return (order_map[t_r], orig_i)
                raw_so = m_r.get("sort_order")
                if isinstance(raw_so, int) and not isinstance(raw_so, bool):
                    return (100_000 + raw_so, orig_i)
                # Newly fetched BOSS jobs not yet in saved sort order append at the bottom!
                return (10_000_000 + orig_i, orig_i)

            indexed_rows.sort(key=_source_row_rank)
            source_rows = [pair[1] for pair in indexed_rows]

        items_out: list[dict[str, Any]] = []
        total_greet_target = 0
        auto_greet_count = 0
        auto_reply_count = 0
        with self._lock:
            default_label = str((getattr(self, "_published_jobs_meta", {}) or {}).get("account_label") or "当前BOSS账号")

        for entry in source_rows:
            oj = entry["open_job"] or {}
            m = self._available_job_actions(entry["mapping"] or {})
            title = str(oj.get("boss_published_title") or m.get("boss_published_title") or "").strip()
            if not title:
                continue
            boss_job_id = oj.get("boss_job_id") or m.get("boss_job_id")
            boss_key = str(
                oj.get("boss_job_key")
                or m.get("boss_job_key")
                or (f"boss-id:{boss_job_id}" if boss_job_id else f"title:{title}")
            )
            raw_cloud_id = m.get("cloud_job_id") if m.get("cloud_job_id") is not None else m.get("job_id")
            cloud_job_id = int(raw_cloud_id) if raw_cloud_id is not None else None
            cloud_job_name = str(m.get("cloud_job_name") or m.get("job_title") or m.get("mapped_job_title") or "")
            company_id = int(m["company_id"]) if m.get("company_id") is not None else None
            wordbook_id = int(m["wordbook_id"]) if m.get("wordbook_id") is not None else None
            bound = cloud_job_id is not None
            auto_reply = bool(m["auto_reply"]) if "auto_reply" in m and m.get("auto_reply") is not None else (
                bool(m.get("reply_enabled", True)) if bound else False
            )
            if not bound:
                auto_reply = False

            quota_snap = {"target": 0, "completed": 0, "remaining": 0}
            if bound and quota_acc and getattr(self, "greeting_quotas", None) is not None:
                with contextlib.suppress(Exception):
                    q_key = self._quota_job(quota_acc, f"cloud:{cloud_job_id}", title)
                    quota_snap = self.greeting_quotas.snapshot(quota_acc, q_key)

            if "auto_greet" in m and m.get("auto_greet") is not None:
                auto_greet = bool(m["auto_greet"]) and bound
            else:
                auto_greet = bool(bound and quota_snap["remaining"] > 0)

            greet_remaining = int(quota_snap["remaining"]) if auto_greet else 0
            if auto_greet and "greet_target" in m and quota_snap["target"] == 0 and int(m.get("greet_target") or 0) > 0:
                greet_remaining = max(0, int(m.get("greet_target") or 0))
            if auto_greet:
                auto_greet_count += 1
                total_greet_target += greet_remaining
            if auto_reply:
                auto_reply_count += 1

            items_out.append(
                {
                    "boss_job_key": boss_key,
                    "boss_job_id": boss_job_id,
                    "boss_published_title": title,
                    "boss_account_label": str(m.get("boss_account_label") or default_label),
                    "boss_city": str(oj.get("city") or m.get("boss_city") or ""),
                    "boss_salary": str(oj.get("salary") or m.get("boss_salary") or ""),
                    "boss_job_status": str(oj.get("status_label") or m.get("boss_job_status") or "开放中"),
                    "company_id": company_id,
                    "company_name": str(m.get("company_name") or m.get("mapped_company_name") or ""),
                    "wordbook_ready": m.get("wordbook_ready"),
                    "rag_ready": m.get("rag_ready"),
                    "cloud_job_id": cloud_job_id,
                    "job_id": cloud_job_id,
                    "cloud_job_name": cloud_job_name,
                    "job_title": cloud_job_name,
                    "wordbook_id": wordbook_id,
                    "auto_reply": auto_reply,
                    "reply_enabled": auto_reply,
                    "auto_greet": auto_greet,
                    "greet_target": greet_remaining,
                    "greet_initial_target": int(quota_snap["target"]),
                    "greet_completed": int(quota_snap["completed"]),
                    "sort_order": len(items_out),
                }
            )
        f_cfg = self.followup_controller.get_config() if getattr(self, "followup_controller", None) is not None else dict(followup_reply.DEFAULT_FOLLOWUP_CONFIG)
        return {
            "ok": True,
            "items": items_out,
            "total_greet_target": total_greet_target,
            "auto_greet_job_count": auto_greet_count,
            "auto_reply_job_count": auto_reply_count,
            "followup_before_greeting": bool(f_cfg.get("followup_before_greeting", False)),
            "followup_after_greeting": bool(f_cfg["followup_after_greeting"]),
            "followup_at_time_enabled": bool(f_cfg["followup_at_time_enabled"]),
            "followup_at_time": str(f_cfg["followup_at_time"]),
            "followup_config": f_cfg,
        }

    def _save_job_configs_internal(
        self,
        raw_items: list[Any],
        *,
        boss_account_label: str = "",
        mapping_date: str | None = None,
    ) -> dict[str, Any]:
        self._assert_not_guest_for_reply()
        with self._lock:
            default_label = (
                boss_account_label
                or str((getattr(self, "_published_jobs_meta", {}) or {}).get("account_label") or "")
                or "当前BOSS账号"
            )
            cached_by_title = {
                t: dict(j)
                for j in self._published_jobs
                for t in self._published_job_titles(j)
            }
        validated: list[dict[str, Any]] = []
        cloud_sync_batch: list[dict[str, Any]] = []
        first_active_title: str | None = None

        for raw in raw_items:
            if not isinstance(raw, dict):
                continue
            title = str(raw.get("boss_published_title") or raw.get("title") or "").strip()
            if not title:
                raise ValueError("boss_published_title_required")
            raw = self._available_job_actions(raw)
            raw_target = raw.get("greet_target", 0)
            if isinstance(raw_target, bool) or not isinstance(raw_target, int) or not (0 <= raw_target <= 500):
                raise ValueError("invalid_greet_target")
            auto_reply = bool(raw.get("auto_reply", raw.get("reply_enabled", False)))
            auto_greet = bool(raw.get("auto_greet", False))
            raw_cid = raw.get("cloud_job_id") if raw.get("cloud_job_id") is not None else raw.get("job_id")
            cloud_job_id = int(raw_cid) if raw_cid not in (None, "") else None
            if (auto_reply or auto_greet) and cloud_job_id is None:
                raise protocol.ProtocolError(
                    protocol.FAILED_PRECONDITION,
                    "cloud_job_binding_required",
                    {"boss_published_title": title, "message": f"岗位「{title}」已勾选托管功能，请先选择绑定的云端岗位"},
                )
            if (auto_reply or auto_greet) and self._boss_job_title_is_ambiguous(title):
                raise protocol.ProtocolError(protocol.CONFLICT, "ambiguous_boss_job_title")
            effective_greet_target = raw_target if auto_greet else 0
            cached_j = cached_by_title.get(title, {})
            label = str(raw.get("boss_account_label") or default_label).strip() or default_label
            comp_raw = raw.get("company_id")
            wb_raw = raw.get("wordbook_id")
            cfg_entry: dict[str, Any] = {
                "boss_job_key": str(
                    raw.get("boss_job_key")
                    or (f"boss-id:{cached_j['boss_job_id']}" if cached_j.get("boss_job_id") else f"title:{title}")
                ),
                "boss_job_id": cached_j.get("boss_job_id") or raw.get("boss_job_id"),
                "boss_account_label": label,
                "boss_published_title": title,
                "company_id": int(comp_raw) if comp_raw not in (None, "") else None,
                "company_name": str(raw.get("company_name") or raw.get("mapped_company_name") or ""),
                "wordbook_ready": raw.get("wordbook_ready"),
                "rag_ready": raw.get("rag_ready"),
                "job_id": cloud_job_id,
                "cloud_job_id": cloud_job_id,
                "cloud_job_name": str(raw.get("cloud_job_name") or raw.get("job_title") or ""),
                "job_title": str(raw.get("cloud_job_name") or raw.get("job_title") or ""),
                "wordbook_id": int(wb_raw) if wb_raw not in (None, "") else None,
                "auto_reply": auto_reply,
                "reply_enabled": auto_reply,
                "auto_greet": auto_greet,
                "greet_target": effective_greet_target,
                "boss_city": str(raw.get("boss_city") or cached_j.get("city") or ""),
                "boss_salary": str(raw.get("boss_salary") or cached_j.get("salary") or ""),
                "boss_job_status": str(raw.get("boss_job_status") or cached_j.get("status_label") or "开放中"),
            }
            for m_k in ("viewed_me_count", "chatted_count", "interested_count"):
                if cached_j.get(m_k) is not None:
                    cfg_entry[m_k] = max(0, int(cached_j[m_k] or 0))
            validated.append(cfg_entry)
            if cloud_job_id is not None:
                cloud_sync_batch.append(cfg_entry)
                if first_active_title is None and (auto_greet or auto_reply):
                    first_active_title = title
                elif auto_greet and first_active_title is not None:
                    prev_first = next((x for x in validated if x["boss_published_title"] == first_active_title), None)
                    if prev_first and not prev_first.get("auto_greet"):
                        first_active_title = title

        if hasattr(self.platform_client, "save_local_job_configs"):
            self.platform_client.save_local_job_configs(validated, active_title=first_active_title)

        if cloud_sync_batch and self.platform_client.is_authenticated and not self.platform_client.offline_mode:
            if hasattr(self.platform_client, "sync_daily_mappings_batch"):
                with contextlib.suppress(Exception):
                    self.platform_client.sync_daily_mappings_batch(
                        cloud_sync_batch,
                        boss_account_label=default_label,
                        mapping_date=mapping_date,
                        enqueue_on_failure=True,
                    )
                if hasattr(self.platform_client, "save_local_job_configs"):
                    self.platform_client.save_local_job_configs(validated, active_title=first_active_title)

        # Update GreetingQuotas so each job's remaining quota equals its configured greet_target
        quota_acc = ""
        with contextlib.suppress(Exception):
            quota_acc = self._quota_account()
        if quota_acc:
            for cfg_entry in validated:
                cid = cfg_entry.get("cloud_job_id")
                if cid is None or not cfg_entry["auto_greet"]:
                    continue
                q_key = self._quota_job(quota_acc, f"cloud:{cid}", cfg_entry["boss_published_title"])
                cur_snap = self.greeting_quotas.snapshot(quota_acc, q_key)
                desired_remaining = int(cfg_entry["greet_target"]) if cfg_entry["auto_greet"] else 0
                new_goal = min(500, int(cur_snap["completed"]) + desired_remaining)
                self.greeting_quotas.set_target(quota_acc, q_key, new_goal)

        return self._build_job_configs_snapshot()

    def _rpc_platform_job_configs_get(self, _params: dict[str, Any]) -> dict[str, Any]:
        return self._build_job_configs_snapshot()

    def _rpc_platform_job_configs_save(self, params: dict[str, Any]) -> dict[str, Any]:
        if "delete_card_key" in params:
            self._assert_not_guest_for_reply()
            key = str(params["delete_card_key"] or "").strip()
            label = str(params.get("boss_account_label") or "")
            if not key or self.is_hosting_active() or self.has_active_loop() or self.is_self_check_running():
                raise ValueError("请先结束托管或自检，再删除岗位卡片")
            daily = self._daily_check_key()
            with self._lock:
                meta = self._published_jobs_meta
                if label != str(meta.get("account_label") or ""):
                    raise ValueError("账号已变更，请刷新岗位")
                def is_target(job):
                    return (job.get("boss_job_key") or job.get("key")) == key
                matches = [job for job in self._cached_open_jobs_list() if is_target(job)]
                if len(matches) != 1 and not key.startswith("manual:"):
                    raise ValueError("岗位已变更，请刷新后重试")
                title = matches[0]["title"] if matches else ""
                self.platform_client.remove_local_job_card(key, title, label)
                if matches:
                    self._published_jobs = [job for job in self._cached_open_jobs_list() if not is_target(job)]
                    meta.update(total_count=len(self._published_jobs), active_count=len(self._published_jobs))
                    cached = self._daily_check_read(daily).get("jobs")
                    if cached and any(is_target(j) for j in cached["jobs"]):
                        cached["jobs"] = [j for j in cached["jobs"] if not is_target(j)]
                        cached.update(total_count=len(cached["jobs"]), active_count=len(cached["jobs"]))
                        self._daily_check_save(daily, "jobs", cached)
            return self._build_job_configs_snapshot()

        items = params.get("items") if isinstance(params.get("items"), list) else params.get("job_configs")
        order_only = bool(params.get("order_only", False))
        order_keys = params.get("order_keys") if isinstance(params.get("order_keys"), list) else None
        followup_patch_keys = (
            "followup_before_greeting",
            "followup_after_greeting",
            "followup_at_time_enabled",
            "followup_at_time",
            "followup_config",
        )
        has_followup_patch = any(k in params and params.get(k) is not None for k in followup_patch_keys)
        if order_only:
            self._assert_not_guest_for_reply()
            extracted_keys: list[str] = []
            if order_keys:
                extracted_keys.extend(str(k).strip() for k in order_keys if str(k).strip())
            if isinstance(items, list):
                for raw in items:
                    if not isinstance(raw, dict):
                        continue
                    t = str(raw.get("boss_published_title") or raw.get("title") or "").strip()
                    bk = str(raw.get("boss_job_key") or (f"title:{t}" if t else "")).strip()
                    if bk:
                        extracted_keys.append(bk)
                    if t:
                        extracted_keys.append(f"title:{t}")
            if extracted_keys and hasattr(self.platform_client, "save_job_sort_order"):
                self.platform_client.save_job_sort_order(extracted_keys)
            if isinstance(items, list):
                safe_items = [
                    it
                    for it in items
                    if isinstance(it, dict)
                    and (
                        (it.get("cloud_job_id") not in (None, "") or it.get("job_id") not in (None, ""))
                        or (not it.get("auto_reply") and not it.get("auto_greet"))
                    )
                ]
                if safe_items and len(safe_items) == len(items):
                    with contextlib.suppress(Exception):
                        return self._save_job_configs_internal(
                            items,
                            boss_account_label=str(params.get("boss_account_label") or "").strip(),
                            mapping_date=str(params.get("mapping_date") or "").strip() or None,
                        )
            return self._build_job_configs_snapshot()
        if not isinstance(items, list):
            if has_followup_patch:
                self._assert_not_guest_for_reply()
                self.followup_controller.save_config(
                    {k: params[k] for k in followup_patch_keys if k in params and params.get(k) is not None}
                )
                return self._build_job_configs_snapshot()
            raise ValueError("job_configs_list_required")
        if has_followup_patch:
            self._assert_not_guest_for_reply()
            self.followup_controller.save_config(
                {k: params[k] for k in followup_patch_keys if k in params and params.get(k) is not None}
            )
        return self._save_job_configs_internal(
            items,
            boss_account_label=str(params.get("boss_account_label") or "").strip(),
            mapping_date=str(params.get("mapping_date") or "").strip() or None,
        )

    def _rpc_platform_daily_mappings(self, params: dict[str, Any]) -> dict[str, Any]:
        mapping_date = str(params.get("mapping_date") or "").strip() or None
        res = dict(self.platform_client.get_daily_mappings(mapping_date=mapping_date))
        cfg_snap = self._build_job_configs_snapshot()
        res["job_configs"] = cfg_snap["items"]
        res["total_greet_target"] = cfg_snap["total_greet_target"]
        return res

    def _rpc_platform_confirm_mapping(self, params: dict[str, Any]) -> dict[str, Any]:
        _, _, record_owner = self._business_record_access()
        boss_account_label = str(params.get("boss_account_label") or "").strip() or "当前BOSS账号"
        boss_published_title = str(params.get("boss_published_title") or "").strip()
        raw_company_id = params.get("company_id")
        raw_job_id = params.get("job_id")
        raw_wordbook_id = params.get("wordbook_id")
        if raw_job_id is None:
            raise ValueError("job_id_required")
        if self._boss_job_title_is_ambiguous(boss_published_title):
            raise protocol.ProtocolError(protocol.CONFLICT, "ambiguous_boss_job_title")

        # Auto-enrich with live BOSS job metrics cached from the latest fetch when not explicitly provided
        cached_job: dict[str, Any] = {}
        with self._lock:
            for j in self._published_jobs:
                if boss_published_title in self._published_job_titles(j):
                    cached_job = dict(j)
                    break

        def _opt_str(key: str, fallback_key: str) -> str | None:
            raw = params.get(key)
            if raw is not None and str(raw).strip():
                return str(raw).strip()
            fb = cached_job.get(fallback_key)
            return str(fb).strip() if fb is not None and str(fb).strip() else None

        def _opt_int(key: str) -> int | None:
            raw = params.get(key)
            if raw is not None:
                return max(0, int(raw))
            if cached_job and (cached_job.get("metrics_available") or cached_job.get(key) is not None):
                return max(0, int(cached_job.get(key) or 0))
            return None

        result = self.platform_client.confirm_daily_mapping(
            boss_account_label=boss_account_label,
            boss_published_title=boss_published_title,
            company_id=int(raw_company_id) if raw_company_id is not None else None,
            job_id=int(raw_job_id),
            wordbook_id=int(raw_wordbook_id) if raw_wordbook_id is not None else None,
            reply_enabled=bool(params.get("reply_enabled", True)),
            mapping_date=str(params.get("mapping_date") or "").strip() or None,
            boss_job_status=_opt_str("boss_job_status", "status_label"),
            boss_city=_opt_str("boss_city", "city"),
            boss_salary=_opt_str("boss_salary", "salary"),
            viewed_me_count=_opt_int("viewed_me_count"),
            chatted_count=_opt_int("chatted_count"),
            interested_count=_opt_int("interested_count"),
        )
        self.log(
            "info",
            "platform",
            f"confirm_daily_mapping title={boss_published_title} job_id={result.get('job_id')} company_id={result.get('company_id')}",
        )
        # Immediately fetch effective cloud wordbook (HR-compatible) and hot-reload runtime state!
        hot_reloaded = False
        wb_summary: dict[str, Any] | None = None
        wb_cache_path = ""
        try:
            wb = self.platform_client.fetch_effective_wordbook_markdown(
                job_id=result.get("job_id"),
                wordbook_id=result.get("wordbook_id"),
                ensure_hr_format=True,
            )
            wb_cache_path = str(wb.get("cache_path") or "")
            wb_summary = {k: v for k, v in wb.items() if k != "markdown"}
            with self._lock:
                self._active_wordbook_info = wb_summary
                self._active_job_owner = record_owner
                self._active_wordbook_owner = record_owner
                self._active_job_id = f"cloud:{result.get('job_id')}"
                self._active_job_title = str(
                    wb_summary.get("job_title")
                    or boss_published_title
                    or wb_summary.get("title")
                    or f"cloud:{result.get('job_id')}"
                )
            result = {**result, "effective_wordbook": wb_summary}
        except Exception:
            pass

        # Safe live hot-swap into an active (running or paused) ElectronGreetingLoop without restarting!
        with self._lock:
            active_loop = self._active_loop
            active_run_id = self._active_run_id
            active_cfg = self._active_loop_config
        if (active_loop is not None and wb_cache_path and hasattr(active_loop, "hot_swap_profile")
                and not (active_cfg and active_cfg.quota_store is not None)):
            try:
                active_loop.hot_swap_profile(
                    Path(wb_cache_path),
                    job_title=str((wb_summary or {}).get("job_title") or boss_published_title),
                    mapping=result,
                    wordbook_meta=wb_summary,
                )
                if active_cfg is not None:
                    active_cfg.profile_path = Path(wb_cache_path)
                hot_reloaded = True
            except Exception as exc:
                self.log("warning", "platform", f"mapping_hot_swap_failed error={type(exc).__name__}: {exc}")

        if active_run_id:
            try:
                with contextlib.closing(self._open_ledger()) as db:
                    summary = self._run_summary(db, active_run_id)
                self.emit_event("event.run_state", summary)
            except Exception:
                pass

        return {
            **result,
            "hot_reloaded": hot_reloaded,
            "daily_mappings": self.platform_client.daily_mappings_list(),
            "job_configs": self._build_job_configs_snapshot()["items"],
        }

    def _rpc_platform_sync_wordbooks(self, params: dict[str, Any]) -> dict[str, Any]:
        raw_company_id = params.get("company_id")
        raw_job_id = params.get("job_id")
        result = self.platform_client.sync_wordbooks(
            company_id=int(raw_company_id) if raw_company_id is not None else None,
            job_id=int(raw_job_id) if raw_job_id is not None else None,
        )
        self.log(
            "info",
            "platform",
            (
                f"sync_wordbooks count={result.get('count', 0)} "
                f"version_changed={result.get('version_changed', False)} "
                f"has_personal_override={result.get('has_personal_override', False)}"
            ),
        )
        return result

    def _rpc_platform_effective_wordbook(self, params: dict[str, Any]) -> dict[str, Any]:
        _, _, record_owner = self._business_record_access()
        raw_job_id = params.get("job_id")
        raw_wb_id = params.get("wordbook_id")
        wb = self.platform_client.fetch_effective_wordbook_markdown(
            job_id=int(raw_job_id) if raw_job_id is not None else None,
            wordbook_id=int(raw_wb_id) if raw_wb_id is not None else None,
            ensure_hr_format=bool(params.get("ensure_hr_format", False)),
        )
        wb_summary = {k: v for k, v in wb.items() if k != "markdown"}
        with self._lock:
            self._active_wordbook_info = wb_summary
            self._active_wordbook_owner = record_owner
        if wb_summary.get("version_changed") or wb_summary.get("has_newer_team_version"):
            self.log(
                "info",
                "platform",
                (
                    f"wordbook_version_update wordbook_id={wb_summary.get('wordbook_id')} "
                    f"version={wb_summary.get('version_label') or wb_summary.get('active_version') or '未同步'} "
                    f"version_changed={wb_summary.get('version_changed')} "
                    f"has_personal_override={wb_summary.get('has_personal_override')}"
                ),
            )
        if bool(params.get("include_markdown", False)):
            return wb
        return {"ok": True, **wb_summary}

    def _rpc_platform_retry_queue_flush(self, params: dict[str, Any]) -> dict[str, Any]:
        max_items = params.get("max_items")
        ignore_backoff = bool(params.get("ignore_backoff", True))
        flushed = self.platform_client.flush_retry_queue(
            max_items=int(max_items) if max_items is not None else None,
            ignore_backoff=ignore_backoff,
        )
        history_flush = self.flush_boss_history_cache(ignore_backoff=ignore_backoff)
        return {"ok": True, **flushed, "boss_history": history_flush}

    # ------------------------------------------------------------------ RPC: updater.*

    def _run_update_check(
        self,
        *,
        check_beta_updates: bool,
        auto_download: bool = False,
    ) -> dict[str, Any]:
        info = self.updater.check_for_updates(check_beta_updates=check_beta_updates)
        self.emit_event("event.update_status", info)
        self.log(
            "info" if info.get("ok") else "warn",
            "updater",
            f"check_updates channel={info.get('requested_channel')} has_update={info.get('has_update')} latest={info.get('latest_version')} ignored_legacy={info.get('ignored_legacy_version', '')}",
        )
        if not info.get("ok"):
            self._safe_auto_report(
                trigger_stage="auto_update",
                error_type="update_error",
                severity="warning",
                title="自动更新检测失败",
                message=str(info.get("error") or info.get("message") or ""),
                context_json={"requested_channel": info.get("requested_channel")},
            )
            return info

        if auto_download and info.get("has_update"):
            try:
                prepared = self.updater.download_and_prepare_update(
                    info,
                    on_progress=lambda prog: self.emit_event("event.update_status", {**info, "progress": prog, "status": prog.get("stage", "downloading")}),
                )
                merged = {**info, **prepared}
                self.emit_event("event.update_status", merged)
                self.log("info", "updater", f"update_prepared version={prepared.get('version')} mode={prepared.get('install_mode')}")
                return merged
            except updater_mod.UpdateError as exc:
                err_info = {
                    **info,
                    "ok": False,
                    "status": "error",
                    "error_code": exc.code,
                    "error": str(exc),
                    "message": str(exc),
                }
                self.emit_event("event.update_status", err_info)
                self.log("error", "updater", f"update_download_failed code={exc.code} err={exc}")
                self._safe_auto_report(
                    trigger_stage="auto_update",
                    error_type="update_error",
                    severity="error",
                    title=f"自动更新下载/校验失败：{exc.code}",
                    message=str(exc),
                    context_json={"target_version": info.get("latest_version"), "code": exc.code},
                )
                return err_info
        return info

    def _rpc_updater_status(self, _params: dict[str, Any]) -> dict[str, Any]:
        raw_settings = (self.provider.get_settings().get("settings") or {})
        st = self.updater.status()
        st["check_beta_updates"] = bool(raw_settings.get("check_beta_updates", False))
        return st

    def _rpc_updater_check(self, params: dict[str, Any]) -> dict[str, Any]:
        raw_settings = (self.provider.get_settings().get("settings") or {})
        check_beta = bool(params.get("check_beta_updates", raw_settings.get("check_beta_updates", False)))
        auto_download = bool(params.get("auto_download", False))
        return self._run_update_check(check_beta_updates=check_beta, auto_download=auto_download)

    def _rpc_updater_download(self, params: dict[str, Any]) -> dict[str, Any]:
        update_info = params.get("update_info") if isinstance(params.get("update_info"), dict) else None
        try:
            prepared = self.updater.download_and_prepare_update(
                update_info,
                **({"use_alternate": True} if params.get("use_alternate") is True else {}),
                on_progress=lambda prog: self.emit_event("event.update_status", {"status": prog.get("stage", "downloading"), "progress": prog}),
            )
            self.emit_event("event.update_status", prepared)
            self.log("info", "updater", f"downloaded_update version={prepared.get('version')} mode={prepared.get('install_mode')} route={prepared.get('download_route','unknown')}")
            return prepared
        except updater_mod.UpdateError as exc:
            self.log("error", "updater", f"download_update_failed code={exc.code} err={exc}")
            self._safe_auto_report(
                trigger_stage="auto_update",
                error_type="update_error",
                severity="error",
                title=f"更新包下载或校验失败：{exc.code}",
                message=str(exc),
                context_json={"code": exc.code},
            )
            return {
                "ok": False,
                "status": "error",
                "error_code": exc.code,
                "error": str(exc),
                "message": str(exc),
            }

    def _rpc_updater_apply(self, params: dict[str, Any]) -> dict[str, Any]:
        launch = bool(params.get("launch", True))
        try:
            res = self.updater.apply_prepared_update(launch=launch)
            self.log("info", "updater", f"apply_update version={res.get('version')} mode={res.get('install_mode')} launched={res.get('launched')}")
            return res
        except updater_mod.UpdateError as exc:
            self.log("error", "updater", f"apply_update_failed code={exc.code} err={exc}")
            self._safe_auto_report(
                trigger_stage="auto_update",
                error_type="update_error",
                severity="error",
                title=f"应用更新失败：{exc.code}",
                message=str(exc),
                context_json={"code": exc.code},
            )
            return {
                "ok": False,
                "launched": False,
                "restart_required": False,
                "error_code": exc.code,
                "error": str(exc),
                "message": str(exc),
            }

    # ------------------------------------------------------------------ RPC: error_report.*

    def _rpc_error_report_submit(self, params: dict[str, Any]) -> dict[str, Any]:
        title = str(params.get("title") or "").strip()
        if not title:
            raise ValueError("error_report_title_required")
        res = self.error_reporter.submit_report(
            title=title,
            trigger_stage=str(params.get("trigger_stage") or "manual_feedback"),
            error_type=str(params.get("error_type") or "manual_report"),
            severity=str(params.get("severity") or "error"),
            message=str(params.get("message") or ""),
            stack_trace=str(params.get("stack_trace") or ""),
            sanitized_logs=params.get("sanitized_logs") if isinstance(params.get("sanitized_logs"), str) else None,
            context_json=params.get("context_json") if isinstance(params.get("context_json"), dict) else None,
            manual=bool(params.get("manual", True)),
            include_recent_logs=bool(params.get("include_recent_logs", True)),
        )
        self.log(
            "info",
            "error_reporter",
            f"submit_report uploaded={res.get('uploaded')} queued={res.get('queued')} pending={res.get('pending_count')}",
        )
        return res

    def _rpc_error_report_status(self, _params: dict[str, Any]) -> dict[str, Any]:
        return self.error_reporter.status()

    def _rpc_error_report_flush(self, params: dict[str, Any]) -> dict[str, Any]:
        max_items = params.get("max_items")
        res = self.error_reporter.flush_queue(max_items=int(max_items) if max_items is not None else None)
        self.log("info", "error_reporter", f"flush_queue succeeded={res.get('succeeded')} remaining={res.get('remaining')}")
        return res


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


def run_named_pipe_client(pipe_name: str, server: SidecarServer, *, timeout_sec: float = 10.0) -> None:
    """Connect as a Windows Named Pipe client to the Rust host pipe and serve until EOF."""
    conn = protocol.connect_named_pipe_client(pipe_name, timeout_sec=timeout_sec)
    server.serve_connection(conn)


def _start_parent_process_watchdog(parent_pid: int, on_parent_exit: Callable[[], None]) -> threading.Thread | None:
    """Watch the parent Rust host PID and terminate this Sidecar immediately if parent exits.

    Acts as an ironclad second safety net alongside Windows Job Object (KILL_ON_JOB_CLOSE)
    to make orphan Python Sidecar processes impossible.
    """
    if parent_pid <= 0 or parent_pid == os.getpid():
        return None

    def _watch() -> None:
        if os.name == "nt":
            try:
                import ctypes

                SYNCHRONIZE = 0x00100000
                WAIT_OBJECT_0 = 0x00000000
                INFINITE = 0xFFFFFFFF
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                handle = kernel32.OpenProcess(SYNCHRONIZE, False, int(parent_pid))
                if not handle:
                    # Parent is already gone (or inaccessible because it exited)
                    on_parent_exit()
                    return
                try:
                    res = kernel32.WaitForSingleObject(handle, INFINITE)
                    if res == WAIT_OBJECT_0:
                        on_parent_exit()
                finally:
                    kernel32.CloseHandle(handle)
                return
            except Exception:
                pass
        # Portable fallback polling os.kill(pid, 0)
        while True:
            time.sleep(1.0)
            try:
                os.kill(parent_pid, 0)
            except OSError:
                on_parent_exit()
                return

    t = threading.Thread(target=_watch, name=f"parent-pid-watchdog-{parent_pid}", daemon=True)
    t.start()
    return t


def main(*, server_factory: Callable[..., SidecarServer] = SidecarServer) -> None:
    parser = argparse.ArgumentParser(description="Boss Hosting Desktop Python Sidecar Server")
    parser.add_argument("--pipe", required=True, help=r"Named pipe path (\\.\pipe\BossHostingDesktop_<pid>_<nonce>)")
    parser.add_argument(
        "--mode",
        choices=("client", "server"),
        default="client",
        help="Named pipe transport role: 'client' (default, connects to Rust host) or 'server' (legacy listener)",
    )
    parser.add_argument(
        "--connect-timeout",
        type=float,
        default=10.0,
        help="Seconds to wait when connecting to the host Named Pipe in client mode",
    )
    parser.add_argument(
        "--parent-pid",
        type=int,
        default=0,
        help="Parent Rust host PID; Sidecar self-terminates immediately if parent exits",
    )
    args = parser.parse_args()
    token = protocol.read_bearer_token_from_stdin()
    server = server_factory(bearer_token=token, auto_start_monitor=False, auto_run_loop=True)
    server._prune_resume_cache_once_today()

    def _on_parent_gone() -> None:
        try:
            server.stop_anomaly_monitor()
            server.shutdown(timeout_seconds=1.0)
        except Exception:
            pass
        os._exit(0)

    if int(args.parent_pid or 0) > 0:
        import focus_guard

        focus_guard.register_companion_pid(int(args.parent_pid))
        _start_parent_process_watchdog(int(args.parent_pid), _on_parent_gone)

    _orig_excepthook = sys.excepthook

    def _uncaught_excepthook(exc_type, exc_value, exc_tb):
        try:
            if isinstance(exc_value, BaseException):
                server.error_reporter.capture_exception(
                    exc_value,
                    trigger_stage="startup",
                    error_type="crash",
                    severity="critical",
                )
        except Exception:
            pass
        _orig_excepthook(exc_type, exc_value, exc_tb)

    sys.excepthook = _uncaught_excepthook

    if hasattr(threading, "excepthook"):
        _orig_thread_hook = threading.excepthook

        def _uncaught_thread_hook(args):
            try:
                if isinstance(args.exc_value, BaseException):
                    server.error_reporter.capture_exception(
                        args.exc_value,
                        trigger_stage="startup",
                        error_type="crash",
                        severity="critical",
                        context_json={"thread": getattr(args.thread, "name", "")},
                    )
            except Exception:
                pass
            _orig_thread_hook(args)

        threading.excepthook = _uncaught_thread_hook

    def _start_rapidocr_resident() -> None:
        try:
            import resume_ocr

            def _on_ocr_ready(status: dict[str, Any]) -> None:
                if status.get("ready"):
                    server.log(
                        "info",
                        "resume_ocr",
                        f"rapidocr_resident_ready backend={status.get('backend')}",
                    )
                else:
                    server.log(
                        "warning",
                        "resume_ocr",
                        f"rapidocr_resident_unavailable fallback=winrt_on_demand reason={status.get('error')}",
                    )

            resume_ocr.warmup_rapidocr_async(on_ready=_on_ocr_ready)
        except Exception as exc:
            server.log("warning", "resume_ocr", f"rapidocr_warmup_launch_failed:{type(exc).__name__}")

    stop_session_monitor = threading.Event()
    monitor = getattr(getattr(server, "platform_client", None), "session_monitor", None)
    fallback_cache = getattr(getattr(server, "platform_client", None), "fallback_cache", None)
    if fallback_cache is not None:
        threading.Thread(target=fallback_cache.monitor, args=(stop_session_monitor,),
                         name="reply-fallback-sync", daemon=True).start()
    if monitor:
        threading.Thread(target=monitor, args=(stop_session_monitor,),
                         name="platform-session", daemon=True).start()
    try:
        if isinstance(server, SidecarServer):
            server._taskbar.start()
        if args.mode == "server":
            server.start_anomaly_monitor()
            _start_rapidocr_resident()
            serve_named_pipe(args.pipe, server)
        else:
            conn = protocol.connect_named_pipe_client(args.pipe, timeout_sec=args.connect_timeout)
            server.start_anomaly_monitor()
            _start_rapidocr_resident()
            server.serve_connection(conn)
    finally:
        stop_session_monitor.set()
        server.shutdown()


if __name__ == "__main__":
    main()
