"""Offline unit tests for engine/hosting_sidecar/protocol.py and server.py."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import unittest
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine"
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))

from adapters import boss_electron as be  # noqa: E402
import anomaly_monitor as am  # noqa: E402
import config_provider  # noqa: E402
from hosting_sidecar import protocol  # noqa: E402
from hosting_sidecar.server import SidecarServer  # noqa: E402
import llm_client  # noqa: E402
import secrets_dpapi  # noqa: E402

TEMPLATE = (ENGINE / "templates" / "HR-JOB-TEMPLATE.md").read_text(encoding="utf-8")


class _StubBossAdapter(be.BossElectronAdapter):
    def __init__(self) -> None:
        self.woke_calls = 0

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


class SidecarProtocolAndRpcTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.configs = self.root / "Desktop" / "自动招呼" / "02 招呼配置"
        self.configs.mkdir(parents=True)
        self.state = self.root / "state"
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

    def _connect_pair(self):
        srv_conn, cli_conn = protocol.make_in_memory_pair()
        t = threading.Thread(target=self.server.serve_connection, args=(srv_conn,), daemon=True)
        t.start()
        self.addCleanup(cli_conn.close)
        return cli_conn, t

    def test_pipe_name_sddl_and_stdin_token_helpers(self):
        pipe = protocol.build_pipe_name(pid=4321, nonce="abc123def456")
        self.assertEqual(pipe, r"\\.\pipe\BossHostingDesktop_4321_abc123def456")
        self.assertEqual(protocol.validate_pipe_name(pipe), pipe)
        with self.assertRaises(ValueError):
            protocol.validate_pipe_name(r"\\.\pipe\OtherPipe")

        tok = protocol.generate_bearer_token()
        self.assertEqual(protocol.read_bearer_token_from_stdin(io.StringIO(tok + "\n")), tok)
        with self.assertRaises(ValueError):
            protocol.read_bearer_token_from_stdin(io.StringIO("too-short\n"))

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


if __name__ == "__main__":
    unittest.main()
