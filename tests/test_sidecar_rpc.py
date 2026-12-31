"""Offline unit tests for engine/hosting_sidecar/protocol.py and server.py."""
from __future__ import annotations

import contextlib
from concurrent.futures import Future
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine"
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))

from adapters import boss_electron as be  # noqa: E402
import anomaly_monitor as am  # noqa: E402
import config_provider  # noqa: E402
import electron_greeting_loop as egl  # noqa: E402
from hosting_sidecar import protocol  # noqa: E402
from hosting_sidecar.server import SidecarServer  # noqa: E402
import ledger  # noqa: E402
import llm_client  # noqa: E402
import platform_client  # noqa: E402
import secrets_dpapi  # noqa: E402

TEMPLATE = (ENGINE / "templates" / "HR-JOB-TEMPLATE.md").read_text(encoding="utf-8")


class _StubBossAdapter(be.BossElectronAdapter):
    def __init__(self) -> None:
        self.woke_calls = 0

    def fetch_published_jobs(self, **kwargs):
        return {"ok": True, "jobs": [{"title": "仓管", "status": "开放中"}], "source": "job_management"}

    def read_current_native_account_id(self):
        return "fixture-native"

    def detect_state(self, *, ax_timeout_s: float = 0.2):
        return {
            "state": "workbench_ready",
            "main_process_count": 2,
            "daemon_process_count": 1,
            "window": {"hwnd": 0x3102A, "class_name": "Chrome_WidgetWin_0", "width": 1600, "height": 900},
            "documents": [{"url": "https://www.zhipin.com/web/chat/recommend"}],
            "rebound": False,
        }

    def wake_from_tray(self, *, timeout_s: float = 5.0, poll_interval_s: float = 0.2):
        self.woke_calls += 1
        return dict(self.detect_state(), woke=True, elapsed_ms=120.0)

    def self_check(self, *, include_screenshot: bool = True):
        return {
            "healthy": True,
            "state": "workbench_ready",
            "main_process_count": 2,
            "daemon_process_count": 1,
            "window": {"hwnd": 0x3102A},
            "document_count": 1,
            "documents": [{"url": "https://www.zhipin.com/web/chat/recommend"}],
            "msaa_proxy_detected": False,
            "selector_schema": "gate0.5-placeholder/v1",
            "selectors_verified_post_login": False,
            "screenshot_check": {"ok": True, "reason": "ok", "stats": {}} if include_screenshot else None,
            "warnings": [],
            "blocking_issues": [],
        }


def _rpc_call(client_conn, method: str, params: dict | None = None, req_id: int = 1) -> tuple[dict, list[dict]]:
    client_conn.write_line(protocol.encode_message(protocol.make_request(method, params, req_id=req_id)))
    notifications = []
    while True:
        raw = client_conn.read_line()
        assert raw is not None, f"connection closed while waiting for response to {method}"
        msg = protocol.decode_message(raw)
        if "id" in msg and msg["id"] == req_id:
            return msg, notifications
        notifications.append(msg)


def _start_pipe_operation(operation):
    # Synchronous Win32 pipe calls can outlive the caller's test deadline.
    future = Future()

    def run():
        try:
            future.set_result(operation())
        except Exception as exc:
            future.set_exception(exc)

    threading.Thread(target=run, daemon=True).start()
    return future


def _await_pipe_operation(future, stage, timeout=10):
    try:
        return future.result(timeout=timeout)
    except TimeoutError:
        raise AssertionError(f"named pipe timed out during {stage}") from None


class SidecarProtocolAndRpcTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.configs = self.root / "Desktop" / "自动招呼" / "02 招呼配置"
        self.configs.mkdir(parents=True)
        self.state = self.root / "state"
        self._prev_state_dir = os.environ.get("BOSS_HOSTING_DESKTOP_STATE_DIR")
        os.environ["BOSS_HOSTING_DESKTOP_STATE_DIR"] = str(self.state)
        self.addCleanup(self._restore_state_dir_env)
        self.token = protocol.generate_bearer_token()

        job_dir = self.configs / "01 示例企业"
        job_dir.mkdir(parents=True)
        job_path = job_dir / "仓管.md"
        job_path.write_text(
            TEMPLATE.replace("{{岗位名称}}", "仓管").replace("### 1. 初筛词库\n", "### 1. 初筛词库\n\n仓管\n", 1),
            encoding="utf-8",
        )
        self.job_path = job_path

        self.secrets = secrets_dpapi.SecretsStore(
            self.state / "secrets.dpapi",
            cipher=secrets_dpapi.InMemoryMockCipher(),
        )
        self.provider = config_provider.LocalDesktopConfigProvider(
            configs_root=self.configs,
            settings_file=self.state / "settings.json",
            secrets_store=self.secrets,
        )

        def fake_llm_factory(prov):
            cfg = llm_client.LLMConfig(api_key=prov.get_runtime_secrets().get("llm_api_key", ""))
            return llm_client.LLMClient(
                cfg,
                http_transport=lambda u, h, b, t: {"choices": [{"message": {"content": '{"ok": true}'}}]},
            )

        self.server = SidecarServer(
            bearer_token=self.token,
            provider=self.provider,
            boss_adapter=_StubBossAdapter(),
            db_path=self.state / "ledger.sqlite3",
            reply_db_path=self.state / "reply.sqlite3",
            reply_prefs_root=self.root / "Desktop" / "自动招呼" / "04 回复配置",
            llm_factory=fake_llm_factory,
            rag_tester=lambda sec: {"ok": bool(sec.get("rag_api_key")), "latency_ms": 12.5},
            display_switcher=lambda db, run_id: {"state": "moved", "display": "副屏", "device": r"\\.\DISPLAY2"},
        )
        self.server.platform_client.candidate_name_scope = lambda: "fixture-platform"

    def _restore_state_dir_env(self):
        if self._prev_state_dir is None:
            os.environ.pop("BOSS_HOSTING_DESKTOP_STATE_DIR", None)
        else:
            os.environ["BOSS_HOSTING_DESKTOP_STATE_DIR"] = self._prev_state_dir

    def _connect_pair(self):
        srv_conn, cli_conn = protocol.make_in_memory_pair()
        t = threading.Thread(target=self.server.serve_connection, args=(srv_conn,), daemon=True)
        t.start()
        self.addCleanup(cli_conn.close)
        return cli_conn, t

    def test_daily_quota_rpc_preserves_target_and_zero_does_not_stop_reply(self):
        self.server.platform_client.set_offline_mode(True)
        job_id = self.provider.list_jobs()["jobs"][0]["project_id"]
        calls = []
        reply = self.server.auto_reply_controller
        reply.is_standalone_active_or_stopping = lambda: bool(calls)
        reply.start_standalone = lambda: calls.append("start")
        reply.stop_standalone = lambda **_kwargs: calls.append("stop")
        cli, _ = self._connect_pair()
        _rpc_call(cli, "auth.hello", {"token": self.token}, req_id=1)
        scope = {"job_id": job_id}
        params = {**scope, "target_count": 150, "daily_quota": True, "auto_reply_enabled": True}

        first, _ = _rpc_call(cli, "run.start", params, req_id=40)
        self.assertEqual(first["result"]["phase"], "idle")
        self.assertEqual(first["result"]["target_count"], 0)
        self.assertEqual(calls, ["start"])
        response, _ = _rpc_call(cli, "run.set_greeting_quota", {**scope, "target": 35}, req_id=41)
        self.assertEqual(response["result"]["target"], 35)
        invalid, _ = _rpc_call(cli, "run.set_greeting_quota", {**scope, "target": 2.5}, req_id=42)
        self.assertIn("error", invalid)
        for index in range(10):
            attempt, _ = self.server.greeting_quotas.reserve("local", job_id, f"fixture-{index}")
            self.server.greeting_quotas.resolve("local", attempt, "sent")
        snapshot, _ = _rpc_call(cli, "run.greeting_quota", scope, req_id=43)
        self.assertEqual(snapshot["result"]["remaining"], 25)
        self.assertEqual(snapshot["result"]["completed"], 10)
        self.assertEqual(snapshot["result"]["target"], 35)
        _rpc_call(cli, "run.set_greeting_quota", {**scope, "target": 0}, req_id=44)
        second, _ = _rpc_call(cli, "run.start", params, req_id=45)
        self.assertEqual(second["result"]["target_count"], 0)
        self.assertEqual(calls, ["start"])

    def test_pipe_name_sddl_and_stdin_token_helpers(self):
        pipe = protocol.build_pipe_name(pid=4321, nonce="abc123def456")
        self.assertEqual(pipe, r"\\.\pipe\BossHostingDesktop_4321_abc123def456")
        self.assertEqual(protocol.validate_pipe_name(pipe), pipe)
        with self.assertRaises(ValueError):
            protocol.validate_pipe_name(r"\\.\pipe\OtherPipe")

        tok = protocol.generate_bearer_token()
        self.assertEqual(protocol.read_bearer_token_from_stdin(io.StringIO(tok + "\n")), tok)
        rust_bootstrap = json.dumps({"token": tok, "pipe": pipe}) + "\n"
        self.assertEqual(protocol.read_bearer_token_from_stdin(io.StringIO(rust_bootstrap)), tok)
        with self.assertRaises(ValueError):
            protocol.read_bearer_token_from_stdin(io.StringIO("too-short\n"))
        with self.assertRaises(ValueError):
            protocol.read_bearer_token_from_stdin(io.StringIO('{"token": "bad"}\n'))
        with self.assertRaises(ValueError):
            protocol.read_bearer_token_from_stdin(io.StringIO("{not-json\n"))

        if os.name == "nt":
            sddl = protocol.build_current_user_sddl()
            self.assertTrue(sddl.startswith("D:(A;;GA;;;S-1-5-"))
            self.assertTrue(sddl.endswith(")"))

    def test_first_frame_auth_enforced_and_disconnects_on_failure(self):
        cli1, t1 = self._connect_pair()
        resp1, _ = _rpc_call(cli1, "system.health", {}, req_id=1)
        self.assertEqual(resp1["error"]["code"], protocol.AUTH_REQUIRED)
        t1.join(timeout=2)
        self.assertFalse(t1.is_alive())

        cli2, t2 = self._connect_pair()
        resp2, _ = _rpc_call(cli2, "auth.hello", {"token": "0" * 64}, req_id=1)
        self.assertEqual(resp2["error"]["code"], protocol.AUTH_FAILED)
        t2.join(timeout=2)
        self.assertFalse(t2.is_alive())

    def test_full_rpc_surface_and_push_events(self):
        cli, t = self._connect_pair()
        all_events: list[dict] = []

        res, ev = _rpc_call(cli, "auth.hello", {"token": self.token}, req_id=1)
        self.assertTrue(res["result"]["authenticated"])

        res, ev = _rpc_call(cli, "system.health", {}, req_id=2)
        self.assertTrue(res["result"]["ok"])
        self.assertEqual(res["result"]["boss_state"], "workbench_ready")

        res, ev = _rpc_call(cli, "system.wake_boss", {}, req_id=3)
        all_events.extend(ev)
        self.assertTrue(res["result"]["woke"])

        res, ev = _rpc_call(cli, "system.self_check", {"include_screenshot": True}, req_id=4)
        all_events.extend(ev)
        self.assertTrue(res["result"]["healthy"])

        fake_sk = "sk" + "-sidecar-rpc-test-1234567890abcd"
        fake_rag = "rag" + "_sidecar_rpc_test_1234567890efgh"
        res, ev = _rpc_call(
            cli,
            "config.save",
            {
                "settings": {"llm_model": "deepseek-chat"},
                "secrets": {"llm_api_key": fake_sk},
            },
            req_id=5,
        )
        all_events.extend(ev)
        self.assertEqual(res["result"]["secrets"]["llm_api_key_masked"], "sk-****abcd")

        res, _ = _rpc_call(cli, "config.get", {}, req_id=6)
        self.assertNotIn(fake_sk, json.dumps(res))

        rag_file = self.root / "rag_import.json"
        rag_file.write_text(
            json.dumps({"token": fake_rag, "base_url": "https://kb.example.test/rag", "username": "hr1"}),
            encoding="utf-8",
        )
        res, ev = _rpc_call(
            cli,
            "config.import_rag_file",
            {"path": str(rag_file), "delete_source": True},
            req_id=7,
        )
        all_events.extend(ev)
        self.assertTrue(res["result"]["source_deleted"])
        self.assertFalse(rag_file.exists())

        res, ev = _rpc_call(cli, "config.test_llm", {}, req_id=8)
        all_events.extend(ev)
        self.assertTrue(res["result"]["ok"])

        res, _ = _rpc_call(cli, "config.test_rag", {}, req_id=9)
        self.assertTrue(res["result"]["ok"])

        res, _ = _rpc_call(cli, "jobs.list", {}, req_id=10)
        self.assertEqual(res["result"]["job_count"], 1)
        job_id = res["result"]["jobs"][0]["project_id"]

        res, _ = _rpc_call(cli, "jobs.get", {"job_id": job_id}, req_id=11)
        self.assertEqual(res["result"]["position"], "仓管")

        res, ev = _rpc_call(
            cli,
            "jobs.update_switches",
            {"job_id": job_id, "switches": {"greeting_mode": "triple", "coworker_days": 10}},
            req_id=12,
        )
        all_events.extend(ev)
        self.assertEqual(res["result"]["switches"]["greeting_mode"], "triple")
        self.assertEqual(res["result"]["switches"]["coworker_days"], 10)

        res, _ = _rpc_call(cli, "run.status", {}, req_id=13)
        self.assertEqual(res["result"]["state"], "idle")

        res, ev = _rpc_call(cli, "run.start", {"job_id": job_id, "target": 20}, req_id=14)
        all_events.extend(ev)
        self.assertEqual(res["result"]["state"], "running")
        run_id = res["result"]["run_id"]

        res, ev = _rpc_call(cli, "run.pause", {"run_id": run_id}, req_id=15)
        all_events.extend(ev)
        self.assertEqual(res["result"]["state"], "paused")

        res, ev = _rpc_call(cli, "run.resume", {"run_id": run_id}, req_id=16)
        all_events.extend(ev)
        self.assertEqual(res["result"]["state"], "running")

        res, ev = _rpc_call(cli, "run.switch_display", {"run_id": run_id}, req_id=17)
        all_events.extend(ev)
        self.assertEqual(res["result"]["display"], "副屏")

        res, ev = _rpc_call(cli, "run.stop", {"run_id": run_id}, req_id=18)
        all_events.extend(ev)
        self.assertEqual(res["result"]["state"], "stopped")

        res, ev = _rpc_call(
            cli,
            "reply.mappings.save",
            {
                "account": "hr_account_1",
                "records": [
                    {
                        "boss_key": "platform:12345",
                        "boss_title": "仓管",
                        "cloud_company": "01 示例企业",
                        "cloud_position": "仓管",
                        "enabled": True,
                    }
                ],
            },
            req_id=19,
        )
        all_events.extend(ev)
        self.assertEqual(res["result"]["saved_count"], 1)

        res, _ = _rpc_call(cli, "reply.mappings.get", {"account": "hr_account_1"}, req_id=20)
        self.assertEqual(len(res["result"]["records"]), 1)

        res, _ = _rpc_call(cli, "reply.takeovers.list", {}, req_id=21)
        self.assertEqual(res["result"]["manual_conversations"], [])

        self.server.emit_health_alert({"code": "test_alert", "severity": "warning"})
        res, ev = _rpc_call(cli, "logs.recent", {"limit": 50}, req_id=22)
        all_events.extend(ev)
        self.assertGreaterEqual(len(res["result"]["items"]), 1)

        diag_zip = self.root / "diag.zip"
        res, ev = _rpc_call(cli, "diagnostics.export", {"output_path": str(diag_zip)}, req_id=23)
        all_events.extend(ev)
        self.assertTrue(res["result"]["ok"])
        self.assertTrue(diag_zip.is_file())
        with ZipFile(diag_zip) as zf:
            names = set(zf.namelist())
            self.assertIn("settings_masked.json", names)
            self.assertFalse(any(n.endswith((".dpapi", ".sqlite3")) for n in names))
            combined_content = "\n".join(zf.read(n).decode("utf-8", errors="replace") for n in names)
            self.assertNotIn(fake_sk, combined_content)
            self.assertNotIn(fake_rag, combined_content)

        event_methods = {e["method"] for e in all_events}
        self.assertTrue(
            {"event.run_state", "event.reply_queue", "event.boss_window", "event.log", "event.health_alert"}
            <= event_methods,
            f"missing events: {event_methods}",
        )

        cli.close()
        t.join(timeout=2)

    def test_loopback_socket_transport_end_to_end(self):
        srv_sock, cli_sock = socket.socketpair()
        srv_conn = protocol.SocketConnection(srv_sock)
        cli_conn = protocol.SocketConnection(cli_sock)
        self.addCleanup(cli_conn.close)
        t = threading.Thread(target=self.server.serve_connection, args=(srv_conn,), daemon=True)
        t.start()

        res, _ = _rpc_call(cli_conn, "auth.hello", {"token": self.token}, req_id=1)
        self.assertTrue(res["result"]["authenticated"])
        res, _ = _rpc_call(cli_conn, "system.health", {}, req_id=2)
        self.assertTrue(res["result"]["ok"])
        cli_conn.close()
        t.join(timeout=2)

    def test_anomaly_freeze_recall_acknowledge_and_resume_gate_rpc(self):
        snapshot_holder = {
            "snapshot": am.BossSignalSnapshot(
                boss_state="workbench_ready",
                document_urls=["https://www.zhipin.com/web/client/recommend"],
                webview_texts=["推荐牛人"],
                boss_on_secondary_display=True,
            )
        }

        class _ToggleCollector:
            def collect(self, *, check_screenshot: bool = False, check_selectors: bool = False):
                return snapshot_holder["snapshot"]

        recalled_calls = []

        def fake_recall():
            recalled_calls.append(True)
            snapshot_holder["snapshot"].boss_on_secondary_display = False
            return {
                "ok": True,
                "recalled": True,
                "was_on_secondary_display": True,
                "moved_to_primary": True,
                "display": "主屏",
                "brought_to_foreground": True,
            }

        monitor = am.AnomalyMonitor(collector=_ToggleCollector())
        server = SidecarServer(
            bearer_token=self.token,
            provider=self.provider,
            boss_adapter=_StubBossAdapter(),
            db_path=self.state / "ledger_anomaly.sqlite3",
            reply_db_path=self.state / "reply_anomaly.sqlite3",
            reply_prefs_root=self.root / "Desktop" / "自动招呼" / "04 回复配置",
            boss_recaller=fake_recall,
            anomaly_monitor=monitor,
        )
        srv_conn, cli = protocol.make_in_memory_pair()
        t = threading.Thread(target=server.serve_connection, args=(srv_conn,), daemon=True)
        t.start()
        self.addCleanup(cli.close)

        res, _ = _rpc_call(cli, "auth.hello", {"token": self.token}, req_id=1)
        self.assertTrue(res["result"]["authenticated"])

        res, _ = _rpc_call(cli, "jobs.list", {}, req_id=2)
        job_id = res["result"]["jobs"][0]["project_id"]

        res, _ = _rpc_call(cli, "run.start", {"job_id": job_id, "target": 10}, req_id=3)
        run_id = res["result"]["run_id"]
        self.assertEqual(res["result"]["state"], "running")
        self.assertIsNone(res["result"]["active_alert"])

        # Simulate human verification popping up while BOSS is on secondary display
        snapshot_holder["snapshot"] = am.BossSignalSnapshot(
            boss_state="workbench_ready",
            popup_windows=[{"title": "安全验证", "is_visible": True, "texts": ["请拖动滑块完成人机验证"]}],
            boss_on_secondary_display=True,
        )
        inspect_res = server.anomaly_monitor.inspect_once()
        self.assertTrue(inspect_res.anomaly_detected)
        self.assertTrue(inspect_res.frozen)

        # run.status exposes paused + pause_reason + active_alert, and event.health_alert was pushed
        res, ev = _rpc_call(cli, "run.status", {"run_id": run_id}, req_id=4)
        self.assertEqual(res["result"]["state"], "paused")
        self.assertEqual(res["result"]["pause_reason"], "human_verification_required")
        self.assertEqual(res["result"]["active_alert"]["code"], "human_verification_required")
        self.assertTrue(res["result"]["active_alert"]["boss_on_secondary_display"])
        health_alerts = [e for e in ev if e.get("method") == "event.health_alert"]
        self.assertEqual(len(health_alerts), 1)
        self.assertEqual(health_alerts[0]["params"]["severity"], "critical")
        self.assertTrue(health_alerts[0]["params"]["play_sound"])
        self.assertTrue(health_alerts[0]["params"]["send_toast"])

        # system.recall_boss recalls BOSS from secondary display to primary foreground
        res, ev = _rpc_call(cli, "system.recall_boss", {}, req_id=5)
        self.assertTrue(res["result"]["ok"])
        self.assertTrue(res["result"]["was_on_secondary_display"])
        self.assertEqual(res["result"]["display"], "主屏")
        self.assertEqual(len(recalled_calls), 1)

        # anomaly.acknowledge marks alert acknowledged without unpausing
        res, _ = _rpc_call(cli, "anomaly.acknowledge", {"code": "human_verification_required"}, req_id=6)
        self.assertTrue(res["result"]["acknowledged"])
        self.assertFalse(res["result"]["active_alert"]["boss_on_secondary_display"])

        # Blind run.resume while human verification is STILL on screen -> REJECTED + reminder alert!
        res, ev = _rpc_call(cli, "run.resume", {"run_id": run_id}, req_id=7)
        self.assertIn("error", res)
        self.assertEqual(res["error"]["code"], protocol.ANOMALY_ACTIVE)
        self.assertEqual(res["error"]["data"]["active_alert"]["code"], "human_verification_required")
        reminders = [e for e in ev if e.get("method") == "event.health_alert"]
        self.assertEqual(len(reminders), 1)
        self.assertTrue(reminders[0]["params"]["reminder"])

        # User finishes verification manually -> screen clears
        snapshot_holder["snapshot"] = am.BossSignalSnapshot(
            boss_state="workbench_ready",
            document_urls=["https://www.zhipin.com/web/client/recommend"],
            webview_texts=["推荐牛人", "打招呼"],
            boss_on_secondary_display=False,
        )

        # run.resume now passes anomaly re-check gate, clears active_alert, and resumes run!
        res, ev = _rpc_call(cli, "run.resume", {"run_id": run_id}, req_id=8)
        self.assertEqual(res["result"]["state"], "running")
        self.assertIsNone(res["result"]["active_alert"])
        self.assertIsNone(res["result"]["pause_reason"])

        cli.close()
        t.join(timeout=2)

    def test_desktop_wire_ipc_contract_alignment(self):
        """Verify all React `apps/desktop/src/types/ipc.ts` contracts when client='boss-hosting-desktop'."""
        cli, t = self._connect_pair()
        all_events: list[dict] = []

        # Rust sidecar.rs exact auth.hello frame
        res, _ = _rpc_call(
            cli,
            "auth.hello",
            {"token": self.token, "client": "boss-hosting-desktop", "protocol": "2.0"},
            req_id=1,
        )
        self.assertTrue(res["result"]["authenticated"])
        self.assertEqual(res["result"]["protocol_version"], "2.0")

        # system.health
        res, _ = _rpc_call(cli, "system.health", {}, req_id=2)
        h = res["result"]
        self.assertTrue(h["ok"])
        self.assertIn("sidecar_version", h)
        self.assertTrue(h["boss_running"])
        self.assertTrue(h["boss_visible"])
        self.assertTrue(h["boss_logged_in"])
        self.assertIsInstance(h["summary"], str)

        # Simulate an available cloud service without altering local config.get.
        with patch.object(self.server.platform_client, "can_use_cloud_ai", return_value=True):
            res, ev = _rpc_call(cli, "system.self_check", {}, req_id=3)
        all_events.extend(ev)
        sc = res["result"]
        self.assertTrue(sc["ok"])
        self.assertIsInstance(sc["checked_at"], str)
        self.assertIsInstance(sc["items"], list)
        self.assertGreaterEqual(len(sc["items"]), 3)
        for item in sc["items"]:
            self.assertIn(item["status"], ("pass", "warn", "fail"))
            self.assertIn("key", item)
            self.assertIn("label", item)
            self.assertIn("detail", item)

        # config.get initial -> configured=False with nested llm/rag/behavior
        res, _ = _rpc_call(cli, "config.get", {}, req_id=4)
        cfg0 = res["result"]
        self.assertFalse(cfg0["configured"])
        self.assertEqual(cfg0["llm"]["provider_preset"], "deepseek")
        self.assertFalse(cfg0["llm"]["api_key_set"])
        self.assertFalse(cfg0["rag"]["api_key_set"])
        self.assertIn("human_mouse_trajectory", cfg0["behavior"])

        # config.save with nested React AppConfigSavePayload -> routes secrets to DPAPI only
        fake_sk = "sk" + "-desktop-ui-test-9876543210abcd"
        fake_rag = "rag" + "_desktop_ui_test_9876543210efgh"
        res, ev = _rpc_call(
            cli,
            "config.save",
            {
                "llm": {
                    "provider_preset": "deepseek",
                    "base_url": "https://api.deepseek.com/v1",
                    "model": "deepseek-chat",
                    "api_key": fake_sk,
                },
                "rag": {
                    "base_url": "https://kb.example.test/rag",
                    "username": "hr_demo",
                    "api_key": fake_rag,
                },
                "behavior": {
                    "human_mouse_trajectory": True,
                    "user_input_avoidance": True,
                    "auto_start_tray": True,
                },
            },
            req_id=5,
        )
        all_events.extend(ev)
        cfg1 = res["result"]
        self.assertTrue(cfg1["configured"])
        self.assertTrue(cfg1["llm"]["api_key_set"])
        self.assertEqual(cfg1["llm"]["api_key_masked"], "sk-****abcd")
        self.assertTrue(cfg1["rag"]["api_key_set"])
        self.assertTrue(cfg1["behavior"]["human_mouse_trajectory"])
        self.assertTrue(cfg1["behavior"]["auto_start_tray"])
        self.assertNotIn(fake_sk, json.dumps(cfg1))
        self.assertNotIn(fake_rag, json.dumps(cfg1))
        raw_settings = (self.state / "settings.json").read_text(encoding="utf-8")
        self.assertNotIn(fake_sk, raw_settings)
        self.assertNotIn(fake_rag, raw_settings)

        # Saving again with masked RAG url/username echoed back from SettingsTab must not fail or overwrite
        res, _ = _rpc_call(
            cli,
            "config.save",
            {
                "llm": {"provider_preset": "deepseek", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat"},
                "rag": {"base_url": cfg1["rag"]["base_url"], "username": cfg1["rag"]["username"]},
                "behavior": {"human_mouse_trajectory": False, "user_input_avoidance": True, "auto_start_tray": False},
            },
            req_id=6,
        )
        self.assertTrue(res["result"]["rag"]["api_key_set"])
        self.assertEqual(self.provider.get_runtime_secrets()["rag_base_url"], "https://kb.example.test/rag/")
        self.assertEqual(self.provider.get_runtime_secrets()["rag_username"], "hr_demo")

        # config.import_rag_file with browser file_path + json_content
        res, _ = _rpc_call(
            cli,
            "config.import_rag_file",
            {
                "file_path": "rag-config.json",
                "json_content": json.dumps({"token": fake_rag, "base_url": "https://kb.example.test/v2", "username": "hr2"}),
            },
            req_id=7,
        )
        self.assertTrue(res["result"]["ok"])
        self.assertIn("message", res["result"])
        self.assertTrue(res["result"]["config"]["rag"]["api_key_set"])

        # config.test_llm & config.test_rag include message & latency_ms
        res, _ = _rpc_call(cli, "config.test_llm", {}, req_id=8)
        self.assertTrue(res["result"]["ok"])
        self.assertIn("message", res["result"])
        self.assertIn("latency_ms", res["result"])

        res, _ = _rpc_call(cli, "config.test_rag", {}, req_id=9)
        self.assertTrue(res["result"]["ok"])
        self.assertIn("message", res["result"])
        self.assertIn("latency_ms", res["result"])

        # jobs.list returns JobSummary[] array directly
        res, _ = _rpc_call(cli, "jobs.list", {}, req_id=10)
        jobs_list = res["result"]
        self.assertIsInstance(jobs_list, list)
        self.assertEqual(len(jobs_list), 1)
        job0 = jobs_list[0]
        self.assertEqual(job0["title"], "仓管")
        self.assertEqual(set(job0["switches"].keys()), {"greeting_mode", "ai_review_enabled", "colleague_days", "rest_interval_minutes"})

        # jobs.get accepts {id} and returns JobDetail with markdown_preview
        res, _ = _rpc_call(cli, "jobs.get", {"id": job0["id"]}, req_id=11)
        self.assertEqual(res["result"]["id"], job0["id"])
        self.assertIn("markdown_preview", res["result"])
        self.assertIn("仓管", res["result"]["markdown_preview"])

        # jobs.update_switches accepts {id, switches} with frontend keys
        res, _ = _rpc_call(
            cli,
            "jobs.update_switches",
            {
                "id": job0["id"],
                "switches": {
                    "greeting_mode": "triple",
                    "ai_review_enabled": False,
                    "colleague_days": 12,
                    "rest_interval_minutes": 2,
                },
            },
            req_id=12,
        )
        self.assertEqual(res["result"]["switches"]["greeting_mode"], "triple")
        self.assertFalse(res["result"]["switches"]["ai_review_enabled"])
        self.assertEqual(res["result"]["switches"]["colleague_days"], 12)
        self.assertEqual(res["result"]["switches"]["rest_interval_minutes"], 2)

        # run.* contracts
        res, _ = _rpc_call(cli, "run.status", {}, req_id=13)
        self.assertEqual(res["result"]["phase"], "idle")
        self.assertIn("greeted", res["result"]["stats"])

        res, _ = _rpc_call(cli, "run.start", {"job_id": job0["id"], "target_count": 15}, req_id=14)
        self.assertEqual(res["result"]["phase"], "running")
        self.assertEqual(res["result"]["target_count"], 15)
        self.assertEqual(res["result"]["active_job_title"], "仓管")

        res, _ = _rpc_call(cli, "run.switch_display", {}, req_id=15)
        self.assertTrue(res["result"]["on_secondary_display"])
        self.assertIn("stats", res["result"])
        self.assertIn("greeted", res["result"]["stats"])

        res, _ = _rpc_call(cli, "run.stop", {}, req_id=16)
        self.assertEqual(res["result"]["phase"], "idle")

        # reply.mappings.save & reply.mappings.get return ReplyMappingRow[] array
        res, _ = _rpc_call(
            cli,
            "reply.mappings.save",
            {
                "mappings": [
                    {
                        "boss_job_name": "仓管",
                        "config_job_id": job0["id"],
                        "reply_enabled": True,
                        "pending_count": 0,
                    }
                ]
            },
            req_id=17,
        )
        self.assertIsInstance(res["result"], list)
        self.assertEqual(len(res["result"]), 1)
        self.assertEqual(res["result"][0]["boss_job_name"], "仓管")
        self.assertTrue(res["result"][0]["reply_enabled"])

        res, _ = _rpc_call(cli, "reply.mappings.get", {}, req_id=18)
        self.assertIsInstance(res["result"], list)
        self.assertEqual(len(res["result"]), 1)

        # reply.takeovers.list returns TakeoverItem[] array
        res, _ = _rpc_call(cli, "reply.takeovers.list", {}, req_id=19)
        self.assertIsInstance(res["result"], list)

        # logs.recent returns LogEntry[] array
        res, _ = _rpc_call(cli, "logs.recent", {"limit": 30}, req_id=20)
        self.assertIsInstance(res["result"], list)
        self.assertGreaterEqual(len(res["result"]), 1)
        for entry in res["result"]:
            self.assertIn("id", entry)
            self.assertIn("timestamp", entry)
            self.assertIn(entry["level"], ("info", "warn", "error"))
            self.assertIn("stage", entry)

        # diagnostics.export returns output_path and redacted_items
        diag_zip = self.root / "desktop_diag.zip"
        res, _ = _rpc_call(cli, "diagnostics.export", {"output_path": str(diag_zip)}, req_id=21)
        self.assertTrue(res["result"]["ok"])
        self.assertEqual(Path(res["result"]["output_path"]).resolve(), diag_zip.resolve())
        self.assertGreaterEqual(res["result"]["redacted_items"], 1)

        # Partial event.boss_window must NOT be forwarded to desktop wire (would clobber Rust dock state)
        boss_window_events = [e for e in all_events if e.get("method") == "event.boss_window"]
        self.assertEqual(boss_window_events, [])

        cli.close()
        t.join(timeout=2)

    @contextlib.contextmanager
    def _isolated_named_pipe(self, probe="ready"):
        import _winapi

        token = protocol.generate_bearer_token()
        pipe_name = protocol.build_pipe_name(pid=os.getpid())
        env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ}
        env.update(
            BOSS_HOSTING_DESKTOP_STATE_DIR=str(self.state),
            BOSS_HOSTING_REPLY_STATE_DIR=str(self.root / "reply"),
            BOSS_DESKTOP_DIR=str(self.root / "Desktop"),
            APPDATA=str(self.root),
            LOCALAPPDATA=str(self.root),
            TEMP=str(self.root),
            TMP=str(self.root),
            PIPE_TEST_PROBE=probe,
        )
        fixture = Path(__file__).with_name("fixtures") / "sidecar_pipe_peer.py"
        # Launch the interpreter directly so killing it also closes the peer handle.
        proc = subprocess.Popen(
            [sys._base_executable, "-I", "-X", "utf8", str(fixture), "--pipe", pipe_name],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
        )
        handle = None
        accept = None
        conn = None

        try:
            handle = protocol.create_secured_named_pipe(pipe_name)
            accept = _start_pipe_operation(lambda: protocol.accept_named_pipe(handle))
            # The host sends the Rust bootstrap payload through stdin followed by EOF.
            with proc.stdin:
                proc.stdin.write((json.dumps({"token": token, "pipe": pipe_name}) + "\n").encode("utf-8"))
            conn = _await_pipe_operation(accept, "accept")

            def call(method, params=None, *, req_id, timeout=10):
                request = _start_pipe_operation(lambda: _rpc_call(conn, method, params, req_id))
                return _await_pipe_operation(request, method, timeout)

            res, _ = call(
                "auth.hello",
                {"token": token, "client": "boss-hosting-desktop", "protocol": "2.0"},
                req_id=1,
            )
            self.assertNotIn("error", res)
            self.assertTrue(res["result"]["authenticated"])
            self.assertEqual(res["result"]["protocol_version"], "2.0")
            yield call
            _await_pipe_operation(_start_pipe_operation(conn.close), "close")
            self.assertEqual(proc.wait(timeout=8), 0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            if conn is None and accept is not None:
                if not accept.done():
                    # Release a pending synchronous accept if the peer never connected.
                    with contextlib.suppress(OSError, TimeoutError):
                        protocol.connect_named_pipe_client(pipe_name, timeout_sec=0.2).close()
                with contextlib.suppress(OSError, TimeoutError):
                    conn = accept.result(timeout=2)
            if conn is not None:
                _await_pipe_operation(_start_pipe_operation(conn.close), "cleanup", timeout=3)
            elif handle is not None:
                _winapi.CloseHandle(handle)
            if proc.stdin is not None:
                proc.stdin.close()

    @unittest.skipUnless(os.name == "nt", "Windows Named Pipe end-to-end handshake test requires Windows")
    def test_windows_real_named_pipe_rust_host_handshake_subprocess(self):
        """Real Windows Named Pipe integration test simulating Rust `sidecar.rs` host <-> Python subprocess."""
        with self._isolated_named_pipe() as call:
            res, _ = call("system.health", req_id=2)
            self.assertNotIn("error", res)
            self.assertTrue(res["result"]["ok"])
            self.assertIn("sidecar_version", res["result"])
            self.assertEqual(res["result"]["boss_state"], "not_running")

            # 3. config.get & config.save (real Windows DPAPI inside subprocess)
            res, _ = call("config.get", req_id=3)
            self.assertNotIn("error", res)
            self.assertIn("configured", res["result"])
            self.assertIn("llm", res["result"])
            self.assertIn("rag", res["result"])
            self.assertIn("behavior", res["result"])

            fake_dpapi_sk = "sk" + "-win-pipe-dpapi-test-1234567890efab"
            res, _ = call(
                "config.save",
                {
                    "llm": {
                        "provider_preset": "deepseek",
                        "base_url": "https://api.deepseek.com/v1",
                        "model": "deepseek-chat",
                        "api_key": fake_dpapi_sk,
                    }
                },
                req_id=4,
            )
            self.assertNotIn("error", res)
            self.assertTrue(res["result"]["configured"])
            self.assertTrue(res["result"]["llm"]["api_key_set"])
            self.assertEqual(res["result"]["llm"]["api_key_masked"], "sk-****efab")
            self.assertNotIn(fake_dpapi_sk, json.dumps(res))

            # 4. jobs.list (reads our isolated Desktop/自动招呼/02 招呼配置/01 示例企业/仓管.md)
            res, _ = call("jobs.list", req_id=5)
            self.assertNotIn("error", res)
            self.assertIsInstance(res["result"], list)
            self.assertEqual(len(res["result"]), 1)
            self.assertEqual(res["result"][0]["title"], "仓管")

            # 5. run.status
            res, _ = call("run.status", req_id=6)
            self.assertNotIn("error", res)
            self.assertEqual(res["result"]["phase"], "idle")
            self.assertEqual(res["result"]["state"], "idle")
            self.assertIn("greeted", res["result"]["stats"])

    @unittest.skipUnless(os.name == "nt", "Windows Named Pipe deadline test requires Windows")
    def test_windows_real_named_pipe_blocked_health_fails_at_the_request_deadline(self):
        with self.assertRaisesRegex(AssertionError, r"named pipe timed out during system\.health"):
            with self._isolated_named_pipe(probe="health") as call:
                call("system.health", req_id=2, timeout=2)
        self.assertTrue((self.state / "health-probe-entered").exists())

    @unittest.skipUnless(os.name == "nt", "Windows Named Pipe record test requires Windows")
    def test_windows_real_named_pipe_without_platform_identity_denies_both_record_pages(self):
        with self._isolated_named_pipe() as call:
            for request_id, method in enumerate(("run.greeting_records", "reply.records.list"), start=2):
                with self.subTest(method=method):
                    res, _ = call(method, {"scope": "all", "offset": 0, "limit": 1}, req_id=request_id)
                    self.assertEqual(res, {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "error": {"code": -32020, "message": "records_platform_unavailable"},
                    })
            res, _ = call("system.health", req_id=4)
            self.assertTrue(res["result"]["ok"])
            self.assertEqual(res["result"]["boss_state"], "not_running")

    @unittest.skipUnless(os.name == "nt", "Windows Named Pipe record test requires Windows")
    def test_windows_real_named_pipe_blocked_identity_returns_rpc_error_and_keeps_serving(self):
        with self._isolated_named_pipe(probe="records") as call:
            for request_id, method in enumerate(("run.greeting_records", "reply.records.list"), start=2):
                res, _ = call(method, req_id=request_id)
                self.assertTrue(res["result"]["ok"])
            self.assertFalse((self.state / "record-probe-entered").exists())
            res, _ = call("system.health", req_id=4)
            self.assertEqual(res["result"]["boss_state"], "not_running")

    def test_run_start_background_loop_progress_pause_resume_stop_and_conflict(self):
        """Full Sidecar <-> background loop lifecycle with mock loop_factory (zero real clicks)."""
        captured_kwargs: dict[str, object] = {}
        loop_started = threading.Event()
        step1_done = threading.Event()
        paused_seen = threading.Event()
        resumed_seen = threading.Event()
        step3_done = threading.Event()
        loop_exited = threading.Event()
        pause_calls = []
        resume_calls = []
        stop_calls = []

        class _ControlledMockLoop:
            def __init__(self, **kwargs):
                captured_kwargs.update(kwargs)
                self.cfg = kwargs["config"]
                self.on_progress = kwargs["on_progress"]
                self.on_health_alert = kwargs["on_health_alert"]
                self.on_log = kwargs["on_log"]
                self._pause = threading.Event()
                self._stop = threading.Event()
                self._wake = threading.Event()

            def request_pause(self):
                pause_calls.append(True)
                self._pause.set()
                self._wake.set()

            def request_resume(self):
                resume_calls.append(True)
                self._pause.clear()
                self._wake.set()

            def request_stop(self):
                stop_calls.append(True)
                self._stop.set()
                self._wake.set()

            def run(self):
                loop_started.set()
                summary = egl.LoopSummary(
                    run_id=str(self.cfg.run_id or ""),
                    position="仓管",
                    state="running",
                    stop_reason="",
                    target=int(self.cfg.target),
                    dry_run=bool(self.cfg.dry_run),
                )
                self.on_log({"level": "info", "component": "electron_greeting_loop", "message": "mock_loop_started"})
                self.on_progress(dict(summary.to_dict(), stage="started", detail=""))

                # Candidate 1 sent, Candidate 2 skipped
                summary.viewed = 2
                summary.sent = 1
                summary.skipped = 1
                self.on_progress(dict(summary.to_dict(), stage="candidate_processed", detail="sent"))
                step1_done.set()

                # Wait until paused or stopped
                while not self._stop.is_set() and not self._pause.is_set():
                    self._wake.wait(timeout=0.05)
                    self._wake.clear()

                if self._pause.is_set() and not self._stop.is_set():
                    summary.state = "paused"
                    summary.pause_reason = "manual_pause"
                    self.on_progress(dict(summary.to_dict(), stage="paused", detail="manual_pause"))
                    paused_seen.set()
                    while self._pause.is_set() and not self._stop.is_set():
                        self._wake.wait(timeout=0.05)
                        self._wake.clear()

                if not self._stop.is_set():
                    summary.state = "running"
                    summary.pause_reason = None
                    self.on_progress(dict(summary.to_dict(), stage="resumed", detail="resumed"))
                    resumed_seen.set()

                    # Candidate 3 sent after resume
                    summary.viewed = 3
                    summary.sent = 2
                    self.on_progress(dict(summary.to_dict(), stage="candidate_processed", detail="sent"))
                    step3_done.set()

                # Hold until stop requested
                while not self._stop.is_set():
                    self._wake.wait(timeout=0.05)
                    self._wake.clear()

                summary.state = "stopped"
                summary.stop_reason = "manual_stop"
                self.on_progress(dict(summary.to_dict(), stage="finished", detail="manual_stop"))
                loop_exited.set()
                return summary

        server = SidecarServer(
            bearer_token=self.token,
            provider=self.provider,
            boss_adapter=_StubBossAdapter(),
            db_path=self.state / "ledger_loop_lifecycle.sqlite3",
            reply_db_path=self.state / "reply_loop_lifecycle.sqlite3",
            reply_prefs_root=self.root / "Desktop" / "自动招呼" / "04 回复配置",
            llm_factory=lambda prov: llm_client.LLMClient(
                llm_client.LLMConfig(api_key=""),
                http_transport=lambda u, h, b, t: {"choices": [{"message": {"content": '{"ok": true}'}}]},
            ),
            loop_factory=lambda **kw: _ControlledMockLoop(**kw),
            loop_stop_timeout_seconds=3.0,
        )
        server.platform_client.candidate_name_scope = lambda: "fixture-platform"
        srv_conn, cli = protocol.make_in_memory_pair()
        t = threading.Thread(target=server.serve_connection, args=(srv_conn,), daemon=True)
        t.start()
        self.addCleanup(cli.close)
        self.addCleanup(server.shutdown)

        all_events: list[dict] = []
        res, _ = _rpc_call(
            cli,
            "auth.hello",
            {"token": self.token, "client": "boss-hosting-desktop", "protocol": "2.0"},
            req_id=1,
        )
        self.assertTrue(res["result"]["authenticated"])

        res, _ = _rpc_call(cli, "jobs.list", {}, req_id=2)
        job_id = res["result"][0]["id"]

        res, ev = _rpc_call(cli, "run.start", {"job_id": job_id, "target": 10}, req_id=3)
        all_events.extend(ev)
        self.assertEqual(res["result"]["state"], "running")
        self.assertEqual(res["result"]["target"], 10)
        run_id = res["result"]["run_id"]

        self.assertTrue(loop_started.wait(timeout=3.0), "background loop did not start")
        self.assertTrue(step1_done.wait(timeout=3.0), "background loop did not emit candidate 1 progress")

        # Verify all expected bindings passed to loop_factory
        cfg = captured_kwargs["config"]
        assert isinstance(cfg, egl.LoopConfig)
        self.assertEqual(cfg.run_id, run_id)
        self.assertEqual(cfg.target, 10)
        self.assertEqual(cfg.db_path, server.db_path)
        self.assertTrue(cfg.wait_on_pause)
        self.assertIs(captured_kwargs["boss_adapter"], server.boss)
        self.assertIs(captured_kwargs["anomaly_monitor"], server.anomaly_monitor)
        self.assertIs(captured_kwargs["config_provider"], server.provider)
        self.assertIsInstance(captured_kwargs["llm"], llm_client.LLMClient)

        # Single active run guard: duplicate run.start must be rejected with CONFLICT
        dup_res, ev = _rpc_call(cli, "run.start", {"job_id": job_id, "target": 10}, req_id=4)
        all_events.extend(ev)
        self.assertIn("error", dup_res)
        self.assertEqual(dup_res["error"]["code"], protocol.CONFLICT)

        # Pause -> loop suspends
        res, ev = _rpc_call(cli, "run.pause", {"run_id": run_id}, req_id=5)
        all_events.extend(ev)
        self.assertEqual(res["result"]["state"], "paused")
        self.assertTrue(paused_seen.wait(timeout=3.0), "loop did not suspend on run.pause")
        self.assertEqual(res["result"]["pause_reason"], "manual_pause")
        self.assertTrue(res["result"]["hosting_interruption"]["manual"])
        self.assertGreaterEqual(len(pause_calls), 1)

        # Resume -> loop wakes up and processes candidate 3
        res, ev = _rpc_call(cli, "run.resume", {"run_id": run_id}, req_id=6)
        all_events.extend(ev)
        self.assertEqual(res["result"]["state"], "running")
        self.assertTrue(resumed_seen.wait(timeout=3.0), "loop did not wake on run.resume")
        self.assertIsNone(res["result"]["hosting_interruption"])
        self.assertTrue(step3_done.wait(timeout=3.0), "loop did not advance after resume")
        self.assertGreaterEqual(len(resume_calls), 1)

        # Stop -> signals stop, joins cleanly, returns stopped summary
        res, ev = _rpc_call(cli, "run.stop", {"run_id": run_id}, req_id=7)
        all_events.extend(ev)
        self.assertEqual(res["result"]["state"], "stopped")
        self.assertEqual(res["result"]["phase"], "idle")
        self.assertTrue(loop_exited.is_set(), "run.stop returned before loop exited")
        stopped = res["result"]["hosting_interruption"]
        self.assertTrue(stopped["manual"])
        self.assertEqual(stopped["kind"], "stopped")
        self.assertFalse(server.has_active_loop())
        self.assertGreaterEqual(len(stop_calls), 1)

        # Drain any remaining queued notifications via one final run.status call
        res, ev = _rpc_call(cli, "run.status", {}, req_id=8)
        all_events.extend(ev)
        self.assertEqual(res["result"]["phase"], "idle")
        self.assertEqual(res["result"]["hosting_interruption"], stopped)

        run_state_events = [e["params"] for e in all_events if e.get("method") == "event.run_state"]
        log_events = [e["params"] for e in all_events if e.get("method") == "event.log"]
        self.assertTrue(any(p.get("completed_count", 0) >= 2 for p in run_state_events), run_state_events)
        self.assertTrue(any(p.get("stage") == "paused" for p in run_state_events), run_state_events)
        self.assertTrue(any(p.get("stage") == "resumed" for p in run_state_events), run_state_events)
        self.assertTrue(any("mock_loop_started" in str(p.get("message", "")) for p in log_events), log_events)

        cli.close()
        t.join(timeout=2)

    def test_run_background_loop_human_verification_freezes_and_blocks_resume_until_cleared(self):
        """Real ElectronGreetingLoop + AnomalyMonitor inside Sidecar: CAPTCHA freezes immediately with zero clicks."""
        snapshot_holder = {
            "snapshot": am.BossSignalSnapshot(
                boss_state="workbench_ready",
                popup_windows=[{"title": "安全验证", "is_visible": True, "texts": ["请完成滑动拼图验证"]}],
                boss_on_secondary_display=False,
            )
        }

        class _ToggleCollector:
            def collect(self, *, check_screenshot: bool = False, check_selectors: bool = False):
                return snapshot_holder["snapshot"]

        dispatched_clicks: list[object] = []
        extract_calls = threading.Event()

        class _SafeMockBoss(_StubBossAdapter):
            def extract_recommend_cards(self):
                extract_calls.set()
                return []

            def dispatch_action(self, element):
                dispatched_clicks.append(element)
                return {"ok": True}

        monitor = am.AnomalyMonitor(collector=_ToggleCollector())
        loop_paused = threading.Event()

        def _real_loop_factory(**kwargs):
            cfg = kwargs["config"]
            cfg.pause_poll_interval_s = 0.02
            cfg.min_view_seconds_override = 0.0
            orig_on_progress = kwargs["on_progress"]

            def _wrapped_progress(payload):
                if payload.get("stage") == "paused":
                    loop_paused.set()
                orig_on_progress(payload)

            kwargs["on_progress"] = _wrapped_progress
            return egl.ElectronGreetingLoop(
                **kwargs,
                composition_visible_fn=lambda: False,
                foreground_window_fn=lambda: 0,
                ocr_fn=lambda b, w, h: {"ok": True, "text": ""},
            )

        server = SidecarServer(
            bearer_token=self.token,
            provider=self.provider,
            boss_adapter=_SafeMockBoss(),
            db_path=self.state / "ledger_loop_captcha.sqlite3",
            reply_db_path=self.state / "reply_loop_captcha.sqlite3",
            reply_prefs_root=self.root / "Desktop" / "自动招呼" / "04 回复配置",
            anomaly_monitor=monitor,
            loop_factory=_real_loop_factory,
            loop_stop_timeout_seconds=3.0,
        )
        srv_conn, cli = protocol.make_in_memory_pair()
        t = threading.Thread(target=server.serve_connection, args=(srv_conn,), daemon=True)
        t.start()
        self.addCleanup(cli.close)
        self.addCleanup(server.shutdown)

        all_events: list[dict] = []
        res, _ = _rpc_call(cli, "auth.hello", {"token": self.token}, req_id=1)
        self.assertTrue(res["result"]["authenticated"])

        res, _ = _rpc_call(cli, "jobs.list", {}, req_id=2)
        job_id = res["result"]["jobs"][0]["project_id"]

        res, ev = _rpc_call(cli, "run.start", {"job_id": job_id, "target": 10}, req_id=3)
        all_events.extend(ev)
        run_id = res["result"]["run_id"]

        # Real ElectronGreetingLoop hits _pre_action_gate -> human verification -> freezes & suspends
        self.assertTrue(loop_paused.wait(timeout=4.0), "ElectronGreetingLoop did not freeze on human verification")
        self.assertEqual(dispatched_clicks, [], "MUST perform zero clicks when human verification is active")
        self.assertFalse(extract_calls.is_set(), "MUST NOT scan cards while human verification is active")

        # Verify event.health_alert with critical + play_sound + send_toast and paused ledger state
        res, ev = _rpc_call(cli, "run.status", {"run_id": run_id}, req_id=4)
        all_events.extend(ev)
        self.assertEqual(res["result"]["state"], "paused")
        self.assertEqual(res["result"]["pause_reason"], "human_verification_required")
        self.assertEqual(res["result"]["active_alert"]["code"], "human_verification_required")
        self.assertFalse(res["result"]["hosting_interruption"]["manual"])
        self.assertIn("人机验证", res["result"]["hosting_interruption"]["reason"])

        hv_alerts = [
            e["params"]
            for e in all_events
            if e.get("method") == "event.health_alert"
            and e["params"].get("code") == "human_verification_required"
        ]
        self.assertEqual(len(hv_alerts), 1, f"expected exactly 1 deduped human_verification alert, got {hv_alerts}")
        self.assertEqual(hv_alerts[0]["severity"], "critical")
        self.assertTrue(hv_alerts[0]["play_sound"])
        self.assertTrue(hv_alerts[0]["send_toast"])

        # Attempting run.resume while CAPTCHA is still present MUST be rejected
        res, ev = _rpc_call(cli, "run.resume", {"run_id": run_id}, req_id=5)
        all_events.extend(ev)
        self.assertIn("error", res)
        self.assertEqual(res["error"]["code"], protocol.ANOMALY_ACTIVE)
        self.assertEqual(dispatched_clicks, [])

        # Human clears verification manually -> run.resume passes gate & loop completes cleanly (no cards)
        snapshot_holder["snapshot"] = am.BossSignalSnapshot(
            boss_state="workbench_ready",
            document_urls=["https://www.zhipin.com/web/client/recommend"],
            webview_texts=["推荐牛人"],
            boss_on_secondary_display=False,
        )
        res, ev = _rpc_call(cli, "run.resume", {"run_id": run_id}, req_id=6)
        all_events.extend(ev)
        self.assertEqual(res["result"]["state"], "running")
        self.assertIsNone(res["result"]["active_alert"])

        self.assertTrue(extract_calls.wait(timeout=3.0), "resumed loop did not resume scanning cards")
        # Wait briefly for loop to finish naturally on empty cards
        deadline = time.monotonic() + 3.0
        while server.has_active_loop() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(server.has_active_loop())

        with contextlib.closing(ledger.connect(server.db_path)) as db:
            self.assertEqual(ledger.control_state(db, run_id), "stopped")
            self.assertEqual(ledger.run_row(db, run_id)["stop_reason"], "no_recommend_cards")

        cli.close()
        t.join(timeout=2)

    def test_run_background_loop_natural_target_completion_clears_active_run(self):
        """When loop reaches target naturally, ledger finalizes, event.run_state fires, and next run can start."""
        done_ev = threading.Event()

        class _FastCompleteLoop:
            def __init__(self, **kwargs):
                self.cfg = kwargs["config"]
                self.on_progress = kwargs["on_progress"]

            def request_pause(self):
                pass

            def request_resume(self):
                pass

            def request_stop(self):
                pass

            def run(self):
                summary = egl.LoopSummary(
                    run_id=str(self.cfg.run_id or ""),
                    position="仓管",
                    state="completed",
                    stop_reason="target_reached",
                    target=int(self.cfg.target),
                    dry_run=False,
                    viewed=2,
                    sent=2,
                )
                self.on_progress(dict(summary.to_dict(), stage="candidate_processed", detail="sent"))
                done_ev.set()
                return summary

        server = SidecarServer(
            bearer_token=self.token,
            provider=self.provider,
            boss_adapter=_StubBossAdapter(),
            db_path=self.state / "ledger_loop_complete.sqlite3",
            reply_db_path=self.state / "reply_loop_complete.sqlite3",
            reply_prefs_root=self.root / "Desktop" / "自动招呼" / "04 回复配置",
            loop_factory=lambda **kw: _FastCompleteLoop(**kw),
        )
        server.platform_client.candidate_name_scope = lambda: "fixture-platform"
        # Isolate greeting completion from the independent post-greeting worker.
        server.followup_controller.start = Mock(return_value={})
        srv_conn, cli = protocol.make_in_memory_pair()
        t = threading.Thread(target=server.serve_connection, args=(srv_conn,), daemon=True)
        t.start()
        self.addCleanup(cli.close)
        self.addCleanup(server.shutdown)

        all_events: list[dict] = []
        res, _ = _rpc_call(cli, "auth.hello", {"token": self.token}, req_id=1)
        self.assertTrue(res["result"]["authenticated"])
        res, _ = _rpc_call(cli, "jobs.list", {}, req_id=2)
        job_id = res["result"]["jobs"][0]["project_id"]

        res, ev = _rpc_call(cli, "run.start", {"job_id": job_id, "target": 2}, req_id=3)
        all_events.extend(ev)
        run_id = res["result"]["run_id"]
        self.assertTrue(done_ev.wait(timeout=3.0))

        deadline = time.monotonic() + 3.0
        while server.has_active_loop() and time.monotonic() < deadline:
            time.sleep(0.02)
        # Wait briefly for worker finalization after loop.run() returned
        while server._active_run_id is not None and time.monotonic() < deadline:
            time.sleep(0.02)

        res, ev = _rpc_call(cli, "run.status", {}, req_id=4)
        all_events.extend(ev)
        self.assertEqual(res["result"]["state"], "idle")

        with contextlib.closing(ledger.connect(server.db_path)) as db:
            self.assertEqual(ledger.control_state(db, run_id), "stopped")
            self.assertEqual(ledger.run_row(db, run_id)["stop_reason"], "target_reached")

        finished_events = [
            e["params"]
            for e in all_events
            if e.get("method") == "event.run_state" and e["params"].get("stage") == "finished"
        ]
        self.assertGreaterEqual(len(finished_events), 1)
        self.assertEqual(finished_events[-1]["completed_count"], 2)
        self.assertEqual(finished_events[-1]["stop_reason"], "target_reached")

        cli.close()
        t.join(timeout=2)

    def test_hosting_blocks_self_check_and_fetch_before_boss_access(self):
        self.server._loop_starting = True
        with patch.object(self.server.boss, "self_check") as self_check, patch.object(
            self.server.boss, "fetch_published_jobs",
        ) as fetch:
            for method in ("system.self_check", "boss.fetch_published_jobs"):
                result = self.server.dispatch(method, {"sync_performance": True})
                self.assertFalse(result["ok"])
                self.assertEqual(result["code"], "hosting_run_active")
                self.assertIn("请先暂停", result["message"])
            self_check.assert_not_called()
            fetch.assert_not_called()

    def test_idle_self_check_serializes_boss_access_with_fetch(self):
        from concurrent.futures import ThreadPoolExecutor

        checking = threading.Event()
        release_check = threading.Event()
        fetch_attempted = threading.Event()
        fetching = threading.Event()
        original_check = self.server.boss.self_check

        def check(**kwargs):
            checking.set()
            if not release_check.wait(5):
                raise TimeoutError("fixture self-check release")
            return original_check(**kwargs)

        def fetch(**kwargs):
            fetching.set()
            return {"ok": True, "jobs": []}

        def fetch_request():
            fetch_attempted.set()
            return self.server.dispatch("boss.fetch_published_jobs")

        with patch.object(self.server.boss, "self_check", side_effect=check), patch.object(
            self.server.boss, "fetch_published_jobs", side_effect=fetch,
        ), patch.object(self.server.anomaly_monitor, "clear_if_resolved", return_value={}), patch.object(
            self.server, "_vdd_driver_status_safe", return_value={},
        ), patch.object(self.server.platform_client, "can_use_cloud_ai", return_value=True), ThreadPoolExecutor(max_workers=2) as pool:
            check_result = pool.submit(self.server.dispatch, "system.self_check", {
                "fetch_jobs": False, "sync_performance": False, "check_updates": False,
            })
            try:
                self.assertTrue(checking.wait(5))
                fetch_result = pool.submit(fetch_request)
                self.assertTrue(fetch_attempted.wait(5))
                self.assertFalse(fetching.wait(0.1))
            finally:
                release_check.set()
            self.assertTrue(check_result.result(timeout=5)["ok"])
            self.assertTrue(fetch_result.result(timeout=5)["ok"])

    def test_periodic_telemetry_failure_logs_only_safe_status(self):
        exc = platform_client.PlatformClientError(
            "synthetic sensitive response content", status_code=422, code="synthetic sensitive error code",
        )
        with patch.object(self.server._retry_flush_stop, "wait", side_effect=[False, True]), patch.object(
            self.server.platform_client, "flush_run_telemetry", side_effect=exc,
        ), patch.object(self.server, "_flush_platform_retry_queue_safe"), patch.object(
            self.server, "log", new_callable=Mock,
        ) as log:
            self.server._retry_flush_loop()
        log.assert_any_call("warning", "platform", "run_telemetry_flush_failed status_code=422 error_code=http_422")
        self.assertNotIn("synthetic sensitive", str(log.call_args_list))

    def test_self_check_secondary_display_and_standby_switch_display(self):
        """Verify secondary_display self-check item and standby (idle) run.switch_display without no_active_run."""

        class _MonitorAwareBoss(_StubBossAdapter):
            def __init__(self, monitors: list[dict[str, object]]) -> None:
                super().__init__()
                self.monitors = monitors
                self.bound_window = be.WindowInfo(
                    hwnd=0x3102A,
                    pid=4242,
                    class_name="Chrome_WidgetWin_0",
                    title="BOSS直聘",
                    is_visible=True,
                    width=2358,
                    height=1491,
                    is_on_primary_monitor=True,
                    monitor_device=r"\\.\DISPLAY1",
                )
                self.backend = None

            def list_display_monitors(self) -> list[dict[str, object]]:
                return [dict(m) for m in self.monitors]

        primary_mon = {
            "index": 0,
            "is_primary": True,
            "device": r"\\.\DISPLAY1",
            "rect": [0, 0, 2560, 1600],
            "work_rect": [0, 0, 2560, 1520],
            "width": 2560,
            "height": 1600,
        }
        secondary_mon = {
            "index": 1,
            "is_primary": False,
            "device": r"\\.\DISPLAY2",
            "rect": [2560, 0, 4480, 1080],
            "work_rect": [2560, 0, 4480, 1040],
            "width": 1920,
            "height": 1080,
        }

        # Case 1: Single display -> self_check warns, standby switch_display returns friendly no_secondary_display
        boss_single = _MonitorAwareBoss([primary_mon])
        srv_single = SidecarServer(
            bearer_token=self.token,
            provider=self.provider,
            boss_adapter=boss_single,
            db_path=self.state / "ledger_disp_single.sqlite3",
            reply_db_path=self.state / "reply_disp_single.sqlite3",
            reply_prefs_root=self.root / "Desktop" / "自动招呼" / "04 回复配置",
        )
        s1, c1 = protocol.make_in_memory_pair()
        t1 = threading.Thread(target=srv_single.serve_connection, args=(s1,), daemon=True)
        t1.start()
        self.addCleanup(c1.close)

        _rpc_call(c1, "auth.hello", {"token": self.token, "client": "boss-hosting-desktop", "protocol": "2.0"}, req_id=1)
        with patch.object(srv_single, "_vdd_driver_status_safe", return_value={"installed": False}):
            sc1, _ = _rpc_call(c1, "system.self_check", {"include_screenshot": False}, req_id=2)
        self.assertFalse(sc1["result"]["secondary_display_available"])
        self.assertEqual(sc1["result"]["monitor_count"], 1)
        disp_item1 = next(i for i in sc1["result"]["items"] if i["key"] == "secondary_display")
        self.assertEqual(disp_item1["status"], "warn")
        self.assertEqual(disp_item1.get("action"), "install_virtual_display")
        self.assertIn("未安装（可选）", disp_item1["detail"])

        # Standby run.switch_display (no active run!) MUST NOT raise no_active_run
        sw1, _ = _rpc_call(c1, "run.switch_display", {}, req_id=3)
        self.assertNotIn("error", sw1)
        self.assertFalse(sw1["result"]["ok"])
        self.assertEqual(sw1["result"]["code"], "no_secondary_display")
        self.assertIn("1 块主显示器", sw1["result"]["message"])
        self.assertFalse(sw1["result"]["on_secondary_display"])
        self.assertEqual(sw1["result"]["display_target"], "primary")
        with patch.object(srv_single, "_vdd_driver_status_safe", return_value={"installed": False}), \
             patch("virtual_display.activate_virtual_display") as activate:
            explicit, _ = _rpc_call(c1, "run.switch_display", {"target": "secondary"}, req_id=4)
        self.assertIn("安装虚拟副屏", explicit["result"]["message"])
        activate.assert_not_called()
        c1.close()
        t1.join(timeout=2)

        # Case 2: Dual displays -> self_check passes with resolution, standby switch_display toggles cleanly
        boss_dual = _MonitorAwareBoss([primary_mon, secondary_mon])
        srv_dual = SidecarServer(
            bearer_token=self.token,
            provider=self.provider,
            boss_adapter=boss_dual,
            db_path=self.state / "ledger_disp_dual.sqlite3",
            reply_db_path=self.state / "reply_disp_dual.sqlite3",
            reply_prefs_root=self.root / "Desktop" / "自动招呼" / "04 回复配置",
        )
        s2, c2 = protocol.make_in_memory_pair()
        t2 = threading.Thread(target=srv_dual.serve_connection, args=(s2,), daemon=True)
        t2.start()
        self.addCleanup(c2.close)

        _rpc_call(c2, "auth.hello", {"token": self.token, "client": "boss-hosting-desktop", "protocol": "2.0"}, req_id=1)
        sc2, _ = _rpc_call(c2, "system.self_check", {"include_screenshot": False}, req_id=2)
        self.assertTrue(sc2["result"]["secondary_display_available"])
        self.assertEqual(sc2["result"]["monitor_count"], 2)
        disp_item2 = next(i for i in sc2["result"]["items"] if i["key"] == "secondary_display")
        self.assertEqual(disp_item2["status"], "pass")
        self.assertIn("2 块显示器", disp_item2["detail"])
        self.assertIn("1920x1080", disp_item2["detail"])

        # Standby toggle to secondary
        sw_sec, _ = _rpc_call(c2, "run.switch_display", {}, req_id=3)
        self.assertNotIn("error", sw_sec)
        self.assertTrue(sw_sec["result"]["ok"])
        self.assertTrue(sw_sec["result"]["on_secondary_display"])
        self.assertEqual(sw_sec["result"]["display_target"], "secondary")
        self.assertEqual(sw_sec["result"]["phase"], "idle")

        # Verify run.status reflects display_target='secondary'
        st_sec, _ = _rpc_call(c2, "run.status", {}, req_id=4)
        self.assertTrue(st_sec["result"]["on_secondary_display"])
        self.assertEqual(st_sec["result"]["display_target"], "secondary")

        # Standby toggle back to primary
        sw_pri, _ = _rpc_call(c2, "run.switch_display", {}, req_id=5)
        self.assertNotIn("error", sw_pri)
        self.assertTrue(sw_pri["result"]["ok"])
        self.assertFalse(sw_pri["result"]["on_secondary_display"])
        self.assertEqual(sw_pri["result"]["display_target"], "primary")
        c2.close()
        t2.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
