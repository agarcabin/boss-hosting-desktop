"""Comprehensive unit tests for DPAPI login prefs/auto-login, BOSS published jobs parsing,
real-time cloud mapping hot-swap, and virtual display install + switchability verification.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import contextlib
import os
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
ENGINE_ROOT = REPO_ROOT / "engine"
for p in (str(ENGINE_ROOT), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from adapters import boss_electron as be
import config_provider
import electron_greeting_loop as egl
from hosting_sidecar import protocol
from hosting_sidecar.server import SidecarServer
import platform_client as pc
import secrets_dpapi
import virtual_display


class _MemoryXorCipher(secrets_dpapi.SecretCipher):
    """Deterministic reversible test cipher ensuring plaintext never appears on disk."""

    def protect(self, data: bytes, *, description: str = "") -> bytes:
        return bytes((b ^ 0x5A) for b in data)

    def unprotect(self, data: bytes) -> bytes:
        return bytes((b ^ 0x5A) for b in data)


class _StubPlatformHandler(BaseHTTPRequestHandler):
    state: dict = {}

    def log_message(self, format: str, *args) -> None:
        return

    def _send(self, code: int, payload: dict) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/v1/auth/me":
            if self.headers.get("Authorization") != "Bearer tok-live-001":
                self._send(401, {"detail": "invalid_session"})
                return
            self._send(
                200,
                {
                    "user": {
                        "id": 9,
                        "username": "recruiter_a",
                        "display_name": "测试招聘专员",
                        "role": "recruiter",
                        "team_name": "一组",
                    },
                    "ai_profile": {
                        "configured": True,
                        "provider": "deepseek",
                        "model": "deepseek-chat",
                        "key_masked": "ds****test",
                    },
                },
            )
            return
        if path == "/api/v1/mappings/daily":
            self._send(200, {"items": list(self.state.get("mappings", {}).values())})
            return
        if path.startswith("/api/v1/wordbooks/effective") or path.startswith("/api/v1/wordbooks/"):
            wb_id = 301
            if path.startswith("/api/v1/wordbooks/"):
                tail = path.rsplit("/", 1)[-1]
                if tail.isdigit():
                    wb_id = int(tail)
            job_id = 202 if wb_id == 302 else 201
            title = "SMT 质检员" if job_id == 202 else "数控车床操作工"
            md = (
                f"# {title}\n\n"
                "## 一、列表卡片\n\n### 1. 初筛词库\n质检、数控\n\n### 2. 否决词库\n实习\n\n"
                "## 二、电子简历\n\n### 1. 初筛词库\nA组：产线\n\n### 2. 减分词库\n频繁跳槽\n\n"
                "### 3. 误判复诊\n关\n\n## 三、其他配置\n"
                "- 单简历查看时间不低于：8 秒\n"
                "- 连续招呼五次后额外休息：30 秒\n"
                "- 同事几天以上可打招呼（填 0 为不判断同事）：7 天\n"
                "- 三句招呼（关闭为单句）：关\n"
                "- 减分至合格线后AI整体复盘：关\n"
                "- 过及格线就进行AI整体复盘：关\n"
                "- 偏好地点筛选：关\n"
            )
            if path == "/api/v1/wordbooks/effective":
                self._send(
                    200,
                    {
                        "items": [
                            {
                                "wordbook_id": wb_id,
                                "job_id": job_id,
                                "title": f"{title}词库",
                                "company_name": "示例制造科技",
                                "job_title": title,
                                "published_version": 3,
                                "effective_source": "team_published",
                                "rendered_markdown": md,
                            }
                        ]
                    },
                )
            else:
                self._send(
                    200,
                    {
                        "id": wb_id,
                        "job_id": job_id,
                        "title": f"{title}词库",
                        "company_name": "示例制造科技",
                        "job_title": title,
                        "published_version": 3,
                        "effective_source": "team_published",
                        "rendered_markdown": md,
                    },
                )
            return
        self._send(404, {"detail": "not_found"})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        path = self.path.split("?", 1)[0]
        if path == "/api/v1/auth/login":
            self.state["login_calls"] = self.state.get("login_calls", 0) + 1
            if body.get("username") == "recruiter_a" and body.get("password") == "SecretPass123!":
                self._send(
                    200,
                    {
                        "access_token": "tok-live-001",
                        "user": {
                            "id": 9,
                            "username": "recruiter_a",
                            "display_name": "测试招聘专员",
                            "role": "recruiter",
                            "team_name": "一组",
                        },
                        "ai_profile": {
                            "configured": True,
                            "provider": "deepseek",
                            "model": "deepseek-chat",
                            "key_masked": "ds****test",
                        },
                    },
                )
            else:
                self._send(401, {"detail": "invalid_credentials"})
            return
        if path == "/api/v1/auth/logout":
            self._send(200, {"ok": True})
            return
        if path == "/api/v1/mappings/daily":
            title = str(body.get("boss_published_title") or "")
            rec = {
                "id": len(self.state.setdefault("mappings", {})) + 1,
                "mapping_date": "2026-12-11",
                "boss_account_label": body.get("boss_account_label", "测试BOSS账号"),
                "boss_published_title": title,
                "company_id": body.get("company_id", 101),
                "job_id": body.get("job_id", 201),
                "wordbook_id": body.get("wordbook_id"),
                "reply_enabled": body.get("reply_enabled", True),
            }
            self.state["mappings"][title] = rec
            self._send(200, rec)
            return
        self._send(404, {"detail": "not_found"})


class _FakeUiaNode:
    def __init__(
        self,
        *,
        ct: int,
        name: str = "",
        cls: str = "",
        aid: str = "",
        offscreen: bool = False,
        children: list[_FakeUiaNode] | None = None,
    ) -> None:
        self.CurrentControlType = ct
        self.CurrentName = name
        self.CurrentClassName = cls
        self.CurrentAutomationId = aid
        self.CurrentIsOffscreen = offscreen
        self.children = list(children or [])


class _FakeWalker:
    def __init__(self, root: _FakeUiaNode) -> None:
        self._parent: dict[int, _FakeUiaNode] = {}
        self._next: dict[int, _FakeUiaNode] = {}
        self._first: dict[int, _FakeUiaNode] = {}
        self._index(root)

    def _index(self, node: _FakeUiaNode) -> None:
        if node.children:
            self._first[id(node)] = node.children[0]
            for idx, ch in enumerate(node.children):
                self._parent[id(ch)] = node
                if idx + 1 < len(node.children):
                    self._next[id(ch)] = node.children[idx + 1]
                self._index(ch)

    def GetFirstChildElement(self, node):
        return self._first.get(id(node))

    def GetNextSiblingElement(self, node):
        return self._next.get(id(node))

    def GetParentElement(self, node):
        return self._parent.get(id(node))


def _rpc_call(client_conn, method: str, params: dict | None = None, req_id: int = 1):
    client_conn.write_line(protocol.encode_message(protocol.make_request(method, params, req_id=req_id)))
    notifications = []
    while True:
        raw = client_conn.read_line()
        assert raw is not None, f"connection closed waiting for {method}"
        msg = protocol.decode_message(raw)
        if "id" in msg and msg["id"] == req_id:
            return msg, notifications
        notifications.append(msg)


def _shutdown_http_server(httpd: ThreadingHTTPServer, timeout_s: float = 5.0) -> None:
    """Bound the test-server shutdown so a stuck handler can never hang the whole suite."""
    worker = threading.Thread(target=httpd.shutdown, daemon=True)
    worker.start()
    worker.join(timeout_s)
    if worker.is_alive():
        with contextlib.suppress(Exception):
            httpd.server_close()


class LoginPrefsAndDpapiAutoLoginTests(unittest.TestCase):
    def setUp(self) -> None:
        _StubPlatformHandler.state = {"login_calls": 0, "mappings": {}}
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _StubPlatformHandler)
        self.port = self.httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.server_thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.server_thread.start()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(_shutdown_http_server, self.httpd)

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI required")
    def test_windows_dpapi_round_trip_preserves_password_whitespace(self):
        import uuid
        session = Path(self.temp.name) / "credentials.dpapi"
        password = f" {uuid.uuid4().hex} "
        store = secrets_dpapi.SecretsStore(session)
        store.update({"platform_saved_password": password})
        self.assertNotIn(password.encode(), session.read_bytes())
        self.assertEqual(secrets_dpapi.SecretsStore(session).get("platform_saved_password"), password)

    def test_manual_login_after_restart_honors_remembered_credentials(self):
        session = Path(self.temp.name) / "session.dpapi"
        cipher = _MemoryXorCipher()
        first = pc.PlatformClient(self.base_url, session_path=session, cipher=cipher)
        first.login("recruiter_a", "SecretPass123!", remember_password=True, auto_login=False)
        second = pc.PlatformClient(session_path=session, cipher=cipher)
        self.assertFalse(second.is_authenticated)
        self.assertFalse(second.auto_login()["auto_logged_in"])
        with self.assertRaises(ValueError):
            second.login("recruiter_a", "", base_url="https://example.invalid", use_saved_password=True)
        self.assertTrue(second.login("recruiter_a", "", use_saved_password=True)["authenticated"])
        second.update_login_prefs(remember_password=False)
        third = pc.PlatformClient(session_path=session, cipher=cipher)
        self.assertFalse(third.login_prefs()["has_saved_password"])
        self.assertFalse(third.is_authenticated)

    def test_dpapi_remember_password_auto_login_and_logout_pause(self) -> None:
        session_file = Path(self.temp.name) / "platform_session.dpapi"
        cipher = _MemoryXorCipher()

        client1 = pc.PlatformClient(self.base_url, session_path=session_file, cipher=cipher)
        # All 3 checkboxes default to True
        prefs0 = client1.status()["login_prefs"]
        self.assertTrue(prefs0["remember_password"])
        self.assertTrue(prefs0["auto_login"])
        self.assertTrue(prefs0["auto_launch_boss"])
        self.assertFalse(prefs0["has_saved_password"])

        # Login with all 3 enabled -> encrypted on disk, zero plaintext leak!
        res = client1.login(
            "recruiter_a",
            "SecretPass123!",
            remember_password=True,
            auto_login=True,
            auto_launch_boss=True,
        )
        self.assertTrue(res["authenticated"])
        self.assertTrue(res["login_prefs"]["has_saved_password"])
        self.assertEqual(res["login_prefs"]["saved_username"], "recruiter_a")
        self.assertNotIn("SecretPass123!", json.dumps(res, ensure_ascii=False))
        raw_disk = session_file.read_bytes()
        self.assertNotIn(b"SecretPass123!", raw_disk)

        # Logout pauses auto-login in-memory (no infinite loop) while keeping saved DPAPI password!
        logged_out = client1.logout(revoke_remote=True)
        self.assertFalse(logged_out["authenticated"])
        self.assertTrue(logged_out["login_prefs"]["auto_login_paused"])
        self.assertTrue(logged_out["login_prefs"]["has_saved_password"])
        self.assertEqual(logged_out["login_prefs"]["saved_username"], "recruiter_a")

        auto_after_logout = client1.auto_login()
        self.assertFalse(auto_after_logout["auto_logged_in"])
        self.assertEqual(auto_after_logout["reason"], "paused_after_logout")

        # User can click Login directly using saved DPAPI password without retyping plaintext
        relogin = client1.login("recruiter_a", "", use_saved_password=True)
        self.assertTrue(relogin["authenticated"])
        self.assertFalse(relogin["login_prefs"]["auto_login_paused"])

        # Simulate cold restart after logout: token cleared, fresh PlatformClient auto-logins silently!
        client1.logout(revoke_remote=False)
        client2 = pc.PlatformClient(self.base_url, session_path=session_file, cipher=cipher)
        self.assertFalse(client2.is_authenticated)
        self.assertFalse(client2.status()["login_prefs"]["auto_login_paused"])
        auto_cold = client2.auto_login()
        self.assertTrue(auto_cold["ok"])
        self.assertTrue(auto_cold["auto_logged_in"])
        self.assertTrue(auto_cold["authenticated"])

        # Turning off remember_password clears saved password and disables auto_login
        updated = client2.update_login_prefs(remember_password=False)
        self.assertFalse(updated["remember_password"])
        self.assertFalse(updated["auto_login"])
        self.assertFalse(updated["has_saved_password"])


class BossPublishedJobsParsingTests(unittest.TestCase):
    def test_recover_title_and_parse_cards_and_dropdown(self) -> None:
        # Duplicated + ellipsized accessible name recovery
        recovered = be.recover_boss_job_title("数控车床操作工数控车…", [])
        self.assertEqual(recovered, "数控车床操作工")
        self.assertEqual(be.recover_boss_job_title("SMT 质检员", []), "SMT 质检员")

        # Job Management card parsing (with collective '集' marker)
        card = be.parse_boss_published_job_card(
            ["数控车床操作工", "集", "示例制造科技", "苏州", "7-9K", "1-3年", "开放中", "编辑"]
        )
        self.assertIsNotNone(card)
        assert card is not None
        self.assertEqual(card["title"], "数控车床操作工")
        self.assertEqual(card["company"], "示例制造科技")
        self.assertEqual(card["city"], "苏州")
        self.assertEqual(card["salary"], "7-9K")
        self.assertTrue(card["is_collective"])
        self.assertEqual(card["status"], "active")

        closed = be.parse_boss_published_job_card(["产线装配工", "示例电子", "昆山", "已关闭"])
        self.assertIsNotNone(closed)
        assert closed is not None
        self.assertEqual(closed["status"], "inactive")

        # Recommend dropdown option parsing & filtering ignored entries
        self.assertIsNone(be.parse_boss_job_dropdown_option("全部职位"))
        opt = be.parse_boss_job_dropdown_option("SMT质检员 无锡 6-8K")
        self.assertIsNotNone(opt)
        assert opt is not None
        self.assertEqual(opt["title"], "SMT质检员")
        self.assertEqual(opt["city"], "无锡")
        self.assertEqual(opt["salary"], "6-8K")
        self.assertEqual(opt["status"], "active")

    def test_extract_published_jobs_from_mock_job_management_tree(self) -> None:
        doc = _FakeUiaNode(
            ct=be.CT_DOCUMENT,
            children=[
                _FakeUiaNode(
                    ct=be.CT_LIST_ITEM,
                    cls="job-item-container",
                    children=[
                        _FakeUiaNode(ct=be.CT_TEXT, name="数控车床操作工"),
                        _FakeUiaNode(ct=be.CT_TEXT, name="示例智造"),
                        _FakeUiaNode(ct=be.CT_TEXT, name="苏州"),
                        _FakeUiaNode(ct=be.CT_TEXT, name="7-9K"),
                        _FakeUiaNode(ct=be.CT_TEXT, name="开放中"),
                    ],
                ),
                _FakeUiaNode(
                    ct=be.CT_LIST_ITEM,
                    cls="job-item-container",
                    children=[
                        _FakeUiaNode(ct=be.CT_TEXT, name="SMT 质检员"),
                        _FakeUiaNode(ct=be.CT_TEXT, name="测试秋水"),
                        _FakeUiaNode(ct=be.CT_TEXT, name="无锡"),
                        _FakeUiaNode(ct=be.CT_TEXT, name="6-8K"),
                        _FakeUiaNode(ct=be.CT_TEXT, name="开放中"),
                    ],
                ),
            ],
        )
        walker = _FakeWalker(doc)
        jobs = be.extract_published_jobs_from_document(
            doc,
            walker=walker,
            doc_url="https://www.zhipin.com/web/client/job/list",
        )
        self.assertEqual([j["title"] for j in jobs], ["数控车床操作工", "SMT 质检员"])
        self.assertEqual(jobs[0]["city"], "苏州")
        self.assertEqual(jobs[1]["salary"], "6-8K")


class LiveMappingHotSwapAndVddSelfCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        _StubPlatformHandler.state = {"login_calls": 0, "mappings": {}}
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _StubPlatformHandler)
        self.base_url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.server_thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.server_thread.start()
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.configs = self.root / "Desktop" / "自动招呼" / "02 招呼配置"
        self.configs.mkdir(parents=True)
        self.state_dir = self.root / "state"
        self.state_dir.mkdir(parents=True)
        self.token = protocol.generate_bearer_token()
        self.provider = config_provider.LocalDesktopConfigProvider(
            configs_root=self.configs,
            secrets_store=secrets_dpapi.SecretsStore(
                self.state_dir / "secrets.dpapi",
                cipher=_MemoryXorCipher(),
            ),
        )
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(_shutdown_http_server, self.httpd)

    def test_vdd_install_and_mandatory_switch_verification_in_self_check(self) -> None:
        primary_mon = {
            "index": 0,
            "is_primary": True,
            "device": r"\\.\DISPLAY1",
            "rect": [0, 0, 1920, 1080],
            "work_rect": [0, 0, 1920, 1040],
            "width": 1920,
            "height": 1080,
        }
        virtual_sec_mon = {
            "index": 1,
            "is_primary": False,
            "device": r"\\.\DISPLAY2",
            "rect": [1920, 0, 3840, 1080],
            "work_rect": [1920, 0, 3840, 1040],
            "width": 1920,
            "height": 1080,
        }

        class _VddTestBoss(be.BossElectronAdapter):
            def __init__(self) -> None:
                self.monitors = [primary_mon]
                self.fail_secondary_move = False
                self.bound_window = be.WindowInfo(
                    hwnd=0x4100A,
                    pid=5150,
                    class_name="Chrome_WidgetWin_0",
                    title="BOSS直聘",
                    is_visible=True,
                    width=1400,
                    height=900,
                    is_on_primary_monitor=True,
                    monitor_device=r"\\.\DISPLAY1",
                )
                self.backend = None

            def detect_state(self, *, ax_timeout_s: float = 0.2):
                return {
                    "state": "workbench_ready",
                    "main_process_count": 1,
                    "daemon_process_count": 1,
                    "window": self.bound_window.to_dict(),
                    "documents": [{"url": "https://www.zhipin.com/web/client/job/list"}],
                    "rebound": False,
                }

            def list_display_monitors(self):
                return [dict(m) for m in self.monitors]

            def switch_display(self, *, target=None, hwnd=None):
                if target == "secondary" and self.fail_secondary_move:
                    return {
                        "ok": False,
                        "code": "window_move_blocked",
                        "message": "模拟副屏移动受阻",
                        "on_secondary_display": False,
                        "display_target": "primary",
                    }
                return super().switch_display(target=target, hwnd=hwnd)

            def fetch_published_jobs(self, *, allow_navigation: bool = True, include_closed: bool = False, wait_seconds: float = 2.5):
                return {
                    "ok": True,
                    "code": "ok",
                    "message": "已拉取 2 个 BOSS 已发布岗位",
                    "source": "job_management",
                    "account_label": "测试专员A",
                    "jobs": [
                        {
                            "key": "boss:数控车床操作工",
                            "title": "数控车床操作工",
                            "city": "苏州",
                            "salary": "7-9K",
                            "status": "active",
                            "status_label": "开放中",
                            "summary": "苏州 · 7-9K · 开放中",
                        },
                        {
                            "key": "boss:SMT 质检员",
                            "title": "SMT 质检员",
                            "city": "无锡",
                            "salary": "6-8K",
                            "status": "active",
                            "status_label": "开放中",
                            "summary": "无锡 · 6-8K · 开放中",
                        },
                    ],
                    "total_count": 2,
                    "active_count": 2,
                    "closed_count": 0,
                    "fetched_at": "12:00:00",
                }

            def self_check(self, *, include_screenshot: bool = True):
                return {
                    "healthy": True,
                    "state": "workbench_ready",
                    "main_process_count": 1,
                    "daemon_process_count": 1,
                    "window": self.bound_window.to_dict(),
                    "monitors": self.list_display_monitors(),
                    "monitor_count": len(self.monitors),
                    "secondary_display_available": len(self.monitors) >= 2,
                    "document_count": 1,
                    "documents": [{"url": "https://www.zhipin.com/web/client/job/list"}],
                    "msaa_proxy_detected": False,
                    "screenshot_check": {"ok": True, "reason": "ok", "stats": {}} if include_screenshot else None,
                    "warnings": [],
                    "blocking_issues": [],
                }

        boss = _VddTestBoss()

        def fake_vdd_install() -> dict:
            boss.monitors = [primary_mon, virtual_sec_mon]
            return {
                "ok": True,
                "state": "started",
                "device": r"\\.\DISPLAY2",
                "mode": "persistent",
                "driver_installed": True,
                "driver_installed_now": True,
                "virtual_display_active": True,
                "message": "已安装 Parsec VDD 驱动并启用虚拟副屏",
            }

        pclient = pc.PlatformClient(
            self.base_url,
            session_path=self.state_dir / "platform.dpapi",
            cipher=_MemoryXorCipher(),
        )
        pclient.login("recruiter_a", "SecretPass123!")

        srv = SidecarServer(
            bearer_token=self.token,
            provider=self.provider,
            boss_adapter=boss,
            db_path=self.state_dir / "ledger.sqlite3",
            reply_db_path=self.state_dir / "reply.sqlite3",
            reply_prefs_root=self.root / "Desktop" / "自动招呼" / "04 回复配置",
            platform_client=pclient,
            vdd_installer_fn=fake_vdd_install,
        )
        s_conn, c_conn = protocol.make_in_memory_pair()
        t = threading.Thread(target=srv.serve_connection, args=(s_conn,), daemon=True)
        t.start()
        self.addCleanup(c_conn.close)

        _rpc_call(c_conn, "auth.hello", {"token": self.token, "client": "boss-hosting-desktop", "protocol": "2.0"}, req_id=1)

        # 1) Single display -> self_check fails secondary_display AND auto-fetches BOSS published jobs!
        sc1, _ = _rpc_call(c_conn, "system.self_check", {"include_screenshot": False}, req_id=2)
        res1 = sc1["result"]
        self.assertEqual(len(res1["published_jobs"]), 2)
        pub_item = next(i for i in res1["items"] if i["key"] == "boss_published_jobs")
        self.assertEqual(pub_item["status"], "pass")
        disp_item1 = next(i for i in res1["items"] if i["key"] == "secondary_display")
        self.assertEqual(disp_item1["status"], "fail")
        self.assertEqual(disp_item1["action"], "install_virtual_display")
        self.assertFalse(res1["secondary_switch_verified"])

        # 2) Install virtual display -> activates 2nd screen and checks readiness ONLY (never auto-moves BOSS!)
        inst, _ = _rpc_call(c_conn, "display.install_virtual_display", {"verify_after": True, "settle_seconds": 0.0}, req_id=3)
        self.assertTrue(inst["result"]["ok"])
        self.assertEqual(inst["result"]["monitor_count"], 2)
        self.assertTrue(inst["result"]["secondary_display_ready"])
        self.assertFalse(inst["result"]["window_moved"])
        # Window must remain on primary (never auto-moved to secondary)!
        self.assertFalse(boss.is_on_secondary_display())

        # 3) Re-run self_check -> secondary_display item is GREEN PASS without moving BOSS window!
        sc2, _ = _rpc_call(c_conn, "system.self_check", {"include_screenshot": False}, req_id=4)
        disp_item2 = next(i for i in sc2["result"]["items"] if i["key"] == "secondary_display")
        self.assertEqual(disp_item2["status"], "pass")
        self.assertTrue(sc2["result"]["secondary_display_ready"])
        self.assertFalse(boss.is_on_secondary_display())

        # 4) Even if switch_display would fail, self_check only checks monitor readiness and never triggers auto-switch!
        boss.fail_secondary_move = True
        srv._secondary_switch_verified = False
        srv._secondary_switch_verified_sig = ""
        sc_ready, _ = _rpc_call(c_conn, "system.self_check", {"include_screenshot": False, "settle_seconds": 0.0}, req_id=5)
        disp_ready = next(i for i in sc_ready["result"]["items"] if i["key"] == "secondary_display")
        self.assertEqual(disp_ready["status"], "pass")
        self.assertTrue(sc_ready["result"]["secondary_display_ready"])
        self.assertFalse(boss.is_on_secondary_display())

        # 5) Live mapping hot-swap while an active ElectronGreetingLoop is running!
        prof1 = self.configs / "job1.md"
        prof1.write_text(
            "# 数控车床操作工\n\n## 一、列表卡片\n\n### 1. 初筛词库\n数控\n\n### 2. 否决词库\n实习\n\n"
            "## 二、电子简历\n\n### 1. 初筛词库\nA组：车床\n\n### 2. 减分词库\n无\n\n### 3. 误判复诊\n关\n\n"
            "## 三、其他配置\n"
            "- 单简历查看时间不低于：8 秒\n"
            "- 连续招呼五次后额外休息：30 秒\n"
            "- 同事几天以上可打招呼（填 0 为不判断同事）：7 天\n"
            "- 三句招呼（关闭为单句）：关\n"
            "- 减分至合格线后AI整体复盘：关\n"
            "- 过及格线就进行AI整体复盘：关\n"
            "- 偏好地点筛选：关\n",
            encoding="utf-8",
        )
        active_loop = egl.ElectronGreetingLoop(
            egl.LoopConfig(profile_path=prof1, target=10, db_path=self.state_dir / "ledger.sqlite3"),
            boss_adapter=boss,
            config_provider=self.provider,
        )
        srv._active_loop = active_loop
        srv._active_loop_config = active_loop.config

        with patch("state_paths.cloud_wordbooks_dir", return_value=self.state_dir / "cloud_wordbooks"):
            mp, _ = _rpc_call(
                c_conn,
                "platform.confirm_mapping",
                {
                    "boss_account_label": "测试专员A",
                    "boss_published_title": "SMT 质检员",
                    "company_id": 101,
                    "job_id": 202,
                    "wordbook_id": 302,
                    "reply_enabled": True,
                },
                req_id=6,
            )
        mp_res = mp["result"]
        self.assertTrue(mp_res["hot_reloaded"])
        self.assertEqual(mp_res["job_id"], 202)
        self.assertEqual(active_loop.position, "SMT 质检员")
        self.assertEqual(active_loop._active_mapping_context["job_id"], 202)
        self.assertTrue(any(m["boss_published_title"] == "SMT 质检员" for m in mp_res["daily_mappings"]))

        # 6) Virtual display error descriptions are user-friendly Chinese messages
        self.assertIn("UAC", virtual_display.describe_error("virtual_display_driver_install_cancelled"))
        self.assertIn("SHA-256", virtual_display.describe_error("virtual_display_driver_checksum_mismatch"))

        c_conn.close()
        t.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
