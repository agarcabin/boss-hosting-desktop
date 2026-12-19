"""0.3.1-beta.22 regression tests:
1) Follow-up left-hand chat conversation list automatic pagination:
   - Reset to top before starting (ScrollPattern + WM_MOUSEWHEEL fallback)
   - Strictly left-pane viewport targeting (never scrolls right-hand message transcript)
   - Background WM_MOUSEWHEEL fallback when BOSS Electron hides ScrollPattern
   - ScrollPattern reaching 100% still scans newly revealed bottom page
   - Cross-page overlap deduplication
   - Pinned old conversation exclusion (does not trigger premature date cutoff)
   - Consecutive non-pinned rows strictly older than range start stop early
     (supports today / yesterday / recent_3d / recent_7d / custom YYYY-MM-DD..YYYY-MM-DD)
   - Unchanged page / bottom detection after retry & boosted scroll
   - Max scroll pages cap & mid-run cancel / anomaly freeze / window_lost toggle respect
   - HR-friendly Chinese progress messages (zero English technical jargon)
2) [送达] delivered-unread zero-click skip + secondary in-dialog delivered guard:
   - List-stage zero-click skip for [送达], 【送达】, ［送达］, and standalone status node 送达
   - Anti-false-positive on candidate message text containing "送达"
   - Secondary in-dialog guard when list preview was truncated but opened bubble is still 送达
   - [已读] follow-up and beta.21 polite farewell closing skip zero regression
3) Full-repo version alignment for 0.3.1-beta.22 / app.manifest 0.3.1.22.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import threading
import unittest

from adapters import boss_electron as be
import anomaly_monitor as am
import config_provider as cfg_mod
import electron_auto_reply as ear
import followup_reply as fr
from secrets_dpapi import InMemoryMockCipher, SecretsStore
from test_beta11_auto_reply_identity import Node, Walker
from test_reply_followup_engine import _FakePlatform, _FakeScrollPattern, _make_dialog
import updater

CN_TZ = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[1]


def _make_provider(tmp: Path) -> cfg_mod.LocalDesktopConfigProvider:
    return cfg_mod.LocalDesktopConfigProvider(
        configs_root=tmp / "configs",
        settings_file=tmp / "settings.json",
        secrets_store=SecretsStore(path=tmp / "secrets.dpapi", cipher=InMemoryMockCipher()),
    )


def _row(
    cid: str,
    name: str,
    date_s: str,
    preview: str,
    *,
    job: str = "装配普工",
    state: str | None = None,
    is_pinned: bool = False,
    is_unread: bool = False,
    unread_count: int = 0,
    bounds: dict[str, int] | None = None,
) -> dict:
    item = {
        "conversation_id": cid,
        "native_conversation_id": cid,
        "candidate_name": name,
        "job_title": job,
        "date": date_s,
        "preview": preview,
        "is_pinned": is_pinned,
        "is_unread": is_unread,
        "unread_count": unread_count,
        "is_selected": False,
        "bounds": bounds or {"x": 80, "y": 180, "width": 260, "height": 68},
    }
    if state is not None:
        item["followup_state"] = state
    return item


class _MultiPageFollowUpBoss:
    """Rich fake BossElectronAdapter for testing multi-page scrolling, overlap, stuck bottom, and cancel."""

    def __init__(
        self,
        pages: list[list[dict]],
        dialogs: dict[str, dict],
        *,
        start_page: int = 0,
        stuck_at_end: bool = False,
        fail_scroll_once: bool = False,
    ) -> None:
        self.pages = pages
        self.dialogs = dialogs
        self.page_index = start_page
        self.stuck_at_end = stuck_at_end
        self.fail_scroll_once = fail_scroll_once
        self.reset_top_calls = 0
        self.scroll_calls: list[dict] = []
        self.opened_conv_ids: list[str] = []
        self.sent_batches: list[tuple[str, list[str]]] = []
        self.exchange_calls: list[tuple[str, str]] = []
        self.current_conv_id: str | None = None
        self.security_alert_active = False
        self.window_lost_active = False
        self.on_scan_hook = None
        self.on_open_hook = None
        self.bound_window = None
        self.bound_layers = None

    def detect_state(self, **_kw) -> dict:
        if self.security_alert_active:
            return {
                "state": "security_verification",
                "security_hits": ["安全验证"],
                "documents": [{"url": "https://www.zhipin.com/web/user/safe/verify", "name": "安全验证"}],
                "window": {"hwnd": 1},
            }
        if self.window_lost_active:
            return {"state": "window_not_found", "documents": [], "window": None}
        return {"state": "workbench_ready", "active_module": "chat", "documents": [], "window": {"hwnd": 1}}

    def detect_boss_app_error_window(self):
        return None

    def read_bound_native_account_id(self) -> str:
        return "acc-001"

    def read_unread_chat_badge(self, **_kw) -> int:
        return 0

    def ensure_chat_page(self, **_kw) -> dict:
        return {"ok": True, "navigated": False, "previous_module": "chat", "active_module": "chat"}

    def reset_chat_conversation_list_top(self, **_kw) -> bool:
        self.reset_top_calls += 1
        self.page_index = 0
        return True

    def scroll_chat_conversation_list(self, *, direction: str = "down", boost: bool = False, **kw) -> dict:
        self.scroll_calls.append({"direction": direction, "boost": boost, "page_before": self.page_index})
        if self.fail_scroll_once and not boost:
            self.fail_scroll_once = False
            return {"ok": True, "moved": False, "at_end": False, "reason": "no_change"}
        if direction == "down":
            if self.page_index + 1 < len(self.pages):
                self.page_index += 1
                # Simulate reaching the last page (e.g. 100%): still moved=True so caller MUST scan last page!
                return {"ok": True, "moved": True, "at_end": False, "reached_bottom": self.page_index == len(self.pages) - 1}
            if self.stuck_at_end:
                # Simulates WM_MOUSEWHEEL on a virtual list at bottom where OS cannot know bottom beforehand
                return {"ok": True, "moved": True, "at_end": False, "method": "wm_mousewheel"}
        return {"ok": True, "moved": False, "at_end": True}

    def scan_chat_conversations(self, **_kw) -> list[dict]:
        if self.on_scan_hook:
            self.on_scan_hook(self.page_index)
        return [dict(r) for r in self.pages[self.page_index]]

    def open_chat_conversation(self, item: dict, **_kw) -> dict:
        cid = str(item.get("conversation_id") or "")
        self.current_conv_id = cid
        self.opened_conv_ids.append(cid)
        if self.on_open_hook:
            self.on_open_hook(cid)
        dlg = self.dialogs.get(cid)
        if not dlg:
            return {"ok": False, "reason": "conversation_not_opened"}
        return dict(dlg)

    def read_current_chat_dialog(self, **_kw) -> dict:
        if self.current_conv_id and self.current_conv_id in self.dialogs:
            return dict(self.dialogs[self.current_conv_id])
        return {"ok": False, "reason": "no_open_chat_dialog"}

    def read_full_chat_dialog(self, **_kw) -> dict:
        return self.read_current_chat_dialog(**_kw)

    def send_chat_reply_segments(self, segments: list[str], **kwargs) -> dict:
        cid = self.current_conv_id or str(kwargs.get("expected_conversation_id") or "")
        self.sent_batches.append((cid, list(segments)))
        return {"ok": True, "reason": "sent", "sent_texts": list(segments), "text": " ".join(segments)}

    def request_chat_exchange(self, kind: str, **kwargs) -> dict:
        cid = self.current_conv_id or str(kwargs.get("expected_conversation_id") or "")
        self.exchange_calls.append((cid, kind))
        return {"ok": True, "state": "exchange_sent", "kind": kind, "reason": "exchange_confirmed"}


def _build_controller(
    tmp: Path,
    boss,
    now: datetime,
    *,
    max_scroll_pages: int = 30,
    window_lost_check_enabled: bool = True,
):
    platform = _FakePlatform()
    provider = _make_provider(tmp)
    provider.save_settings(settings_patch={"boss_window_lost_check_enabled": window_lost_check_enabled})
    monitor = am.AnomalyMonitor(
        boss_adapter=boss,
        db_path=tmp / "ledger.sqlite3",
        is_window_lost_check_enabled=lambda: bool(
            (provider.get_settings().get("settings") or {}).get("boss_window_lost_check_enabled", True)
        ),
    )
    auto_reply = ear.ElectronAutoReplyController(
        boss_adapter=boss,
        anomaly_monitor=monitor,
        platform_client=platform,
        config_provider=provider,
        reply_db_path=tmp / "reply.sqlite3",
        reply_prefs_root=tmp,
        sleep_fn=lambda _s: None,
    )
    logs: list[tuple[str, str]] = []
    events: list[tuple[str, dict]] = []
    ctrl = fr.FollowUpController(
        boss_adapter=boss,
        anomaly_monitor=monitor,
        platform_client=platform,
        config_provider=provider,
        auto_reply_controller=auto_reply,
        state_path=tmp / "followup_state.json",
        on_log=lambda lvl, msg: logs.append((lvl, msg)),
        on_event=lambda ev, payload: events.append((ev, payload)),
        clock_fn=lambda: now,
        sleep_fn=lambda _s: None,
        max_scroll_pages=max_scroll_pages,
    )
    return ctrl, platform, logs, events


class Beta22LeftListScrollingTests(unittest.TestCase):
    def test_adapter_wheel_fallback_strictly_targets_left_list_viewport_and_resets_top(self):
        """When BOSS Electron exposes no ScrollPattern, scroll & reset_top use WM_MOUSEWHEEL strictly in left pane."""
        walker = Walker()
        right_list = Node(
            be.CT_LIST,
            class_name="chat-message-list",
            bounds={"x": 760, "y": 140, "width": 700, "height": 600},
        )
        right_pat = _FakeScrollPattern(50.0, True)
        right_list.GetCurrentPattern = lambda pid, _p=right_pat: _p if pid == be.PAT_SCROLL else None
        doc = walker.link(
            Node(
                be.CT_DOCUMENT,
                bounds={"x": 100, "y": 50, "width": 1400, "height": 900},
                children=[
                    # Left list container WITHOUT ScrollPattern (real BOSS Electron behavior)
                    Node(
                        be.CT_LIST,
                        class_name="user-list geek-list",
                        bounds={"x": 160, "y": 140, "width": 320, "height": 760},
                    ),
                    # Right message transcript pane WITH ScrollPattern (must NEVER be chosen!)
                    right_list,
                ],
            )
        )
        wheel_calls: list[dict] = []

        class _FakeBackend:
            def scroll_render_point_wheel(self, hwnd, x, y, *, delta=-120, notches=5, notch_pause_s=0.02):
                wheel_calls.append({"hwnd": hwnd, "x": x, "y": y, "delta": delta, "notches": notches})
                return {"ok": True, "posted": notches, "render_hwnd": hwnd, "phys_point": [x, y]}

        adapter = be.BossElectronAdapter(backend=_FakeBackend(), sleep_fn=lambda _s: None)
        adapter.bound_window = be.WindowInfo(
            hwnd=9999, pid=1234, title="BOSS直聘", class_name="Chrome_WidgetWin_1",
            is_visible=True, width=1400, height=900,
        )
        adapter._resolve_walker = lambda _w=None: walker  # type: ignore[method-assign]
        adapter._find_chat_document = lambda: doc  # type: ignore[method-assign]

        # Must NOT pick the right-hand transcript scroller!
        self.assertIsNone(adapter._find_chat_conversation_list_scroller())

        # Scrolling down must fall back to WM_MOUSEWHEEL strictly inside the left conversation list (x < 100 + 1400*0.42 = 688)
        rows = [
            _row("c1", "甲一", "10:10", "你好", bounds={"x": 170, "y": 160, "width": 290, "height": 72}),
            _row("c2", "乙二", "10:05", "在吗", bounds={"x": 170, "y": 232, "width": 290, "height": 72}),
            _row("c3", "丙三", "10:00", "看下", bounds={"x": 170, "y": 304, "width": 290, "height": 72}),
            _row("c4", "丁四", "09:55", "好滴", bounds={"x": 170, "y": 376, "width": 290, "height": 72}),
            _row("c5", "戊五", "09:50", "收到", bounds={"x": 170, "y": 448, "width": 290, "height": 72}),
            _row("c6", "己六", "09:45", "谢谢", bounds={"x": 170, "y": 520, "width": 290, "height": 72}),
        ]
        res_down = adapter.scroll_chat_conversation_list(direction="down", rows=rows)
        self.assertTrue(res_down["ok"])
        self.assertTrue(res_down["moved"])
        self.assertFalse(res_down["at_end"])
        self.assertEqual(res_down["method"], "wm_mousewheel")
        self.assertEqual(len(wheel_calls), 1)
        self.assertLess(wheel_calls[0]["x"], 100 + int(1400 * 0.42))
        self.assertGreaterEqual(wheel_calls[0]["x"], 160)
        self.assertEqual(wheel_calls[0]["delta"], -120)
        self.assertGreaterEqual(wheel_calls[0]["notches"], 3)

        # Boosted scroll sends more notches
        res_boost = adapter.scroll_chat_conversation_list(direction="down", rows=rows, boost=True)
        self.assertTrue(res_boost["moved"])
        self.assertGreater(wheel_calls[1]["notches"], wheel_calls[0]["notches"])

        # reset_chat_conversation_list_top scrolls UP via WM_MOUSEWHEEL until top stabilizes
        wheel_calls.clear()
        top_scans = [
            [_row("c5", "戊五", "09:50", "收到")],
            [_row("c1", "甲一", "10:10", "你好")],
            [_row("c1", "甲一", "10:10", "你好")],
            [_row("c1", "甲一", "10:10", "你好")],
        ]
        scan_idx = {"i": 0}

        def _fake_scan(**_kw):
            idx = min(scan_idx["i"], len(top_scans) - 1)
            scan_idx["i"] += 1
            return top_scans[idx]

        adapter.scan_chat_conversations = _fake_scan  # type: ignore[method-assign]
        self.assertTrue(adapter.reset_chat_conversation_list_top())
        self.assertGreaterEqual(len(wheel_calls), 2)
        self.assertTrue(all(c["delta"] == 120 for c in wheel_calls))
        self.assertTrue(all(c["x"] < 100 + int(1400 * 0.42) for c in wheel_calls))

    def test_scroll_pattern_reaching_100_percent_does_not_skip_last_page(self):
        """When UIA ScrollPattern moves from 85% -> 100%, moved=True and at_end=False so bottom page is scanned."""
        pat = _FakeScrollPattern(initial_percent=85.0, scrollable=True)
        walker = Walker()
        left_list = Node(
            be.CT_LIST,
            class_name="geek-list",
            bounds={"x": 40, "y": 100, "width": 300, "height": 680},
        )
        left_list.GetCurrentPattern = lambda pid, _p=pat: _p if pid == be.PAT_SCROLL else None
        doc = walker.link(
            Node(
                be.CT_DOCUMENT,
                bounds={"x": 0, "y": 0, "width": 1200, "height": 800},
                children=[left_list],
            )
        )
        adapter = be.BossElectronAdapter(backend=object(), sleep_fn=lambda _s: None)
        adapter._resolve_walker = lambda _w=None: walker  # type: ignore[method-assign]
        adapter._find_chat_document = lambda: doc  # type: ignore[method-assign]

        # First call: 85% -> 100%, moved=True, at_end=False (caller scans final page!)
        r1 = adapter.scroll_chat_conversation_list(direction="down", step_percent=20.0)
        self.assertTrue(r1["moved"])
        self.assertFalse(r1["at_end"])
        self.assertTrue(r1["reached_bottom"])
        self.assertAlmostEqual(pat.CurrentVerticalScrollPercent, 100.0)

        # Second call: already at 100% -> moved=False, at_end=True
        r2 = adapter.scroll_chat_conversation_list(direction="down", step_percent=20.0)
        self.assertFalse(r2["moved"])
        self.assertTrue(r2["at_end"])

    def test_multipage_overlap_dedup_reset_top_pinned_exclusion_and_date_boundary(self):
        """Full multi-page traversal: resets to top, dedups overlap, ignores pinned old rows, stops on 2 old rows."""
        with tempfile.TemporaryDirectory() as tmp:
            now = datetime(2026, 12, 20, 15, 0, 0, tzinfo=CN_TZ)
            r_pin = _row("boss-conv-pin", "置顶旧客", "11月01日", "[已读] 很早", is_pinned=True)
            r1 = _row("boss-conv-1", "甲一", "14:50", "包住吗")
            r2 = _row("boss-conv-2", "乙二", "14:40", "[已读] 薪资6000")
            r3 = _row("boss-conv-3", "丙三", "14:30", "[送达] 您好考虑吗")
            r4 = _row("boss-conv-4", "丁四", "14:20", "白班几点上班")
            r_old1 = _row("boss-conv-old1", "旧一", "昨天", "昨天问过")
            r_old2 = _row("boss-conv-old2", "旧二", "前天", "前天问过")
            r_page4 = _row("boss-conv-never", "绝不扫到", "12月10日", "更早")

            # Page 2 overlaps r2, Page 3 has 2 consecutive non-pinned older rows -> must stop before Page 4!
            pages = [
                [r_pin, r1, r2],
                [r2, r3, r4],
                [r4, r_old1, r_old2],
                [r_page4],
            ]
            dialogs = {
                "boss-conv-1": _make_dialog("boss-conv-1", "甲一", "装配普工", [{"id": "m1", "role": "candidate", "text": "包住吗", "kind": "text"}]),
                "boss-conv-2": _make_dialog(
                    "boss-conv-2", "乙二", "装配普工",
                    [
                        {"id": "m2a", "role": "candidate", "text": "工资多少", "kind": "text"},
                        {"id": "m2b", "role": "recruiter", "text": "薪资6000", "kind": "text", "delivery_status": "read"},
                    ],
                ),
                "boss-conv-4": _make_dialog("boss-conv-4", "丁四", "装配普工", [{"id": "m4", "role": "candidate", "text": "白班几点上班", "kind": "text"}]),
            }
            boss = _MultiPageFollowUpBoss(pages, dialogs, start_page=2)
            ctrl, _plat, logs, events = _build_controller(Path(tmp), boss, now)

            res = ctrl.run_once(trigger="manual")
            self.assertTrue(res["ok"])
            self.assertEqual(boss.reset_top_calls, 1)
            # Overlap r2 & r4 opened ONLY ONCE; pinned & [送达] & old rows NEVER opened!
            self.assertEqual(boss.opened_conv_ids, ["boss-conv-1", "boss-conv-2", "boss-conv-4"])
            self.assertEqual(res["stats"]["pages_scanned"], 3)
            self.assertEqual(res["stats"]["in_range"], 4)  # r1, r2, r3([送达]), r4
            self.assertEqual(res["stats"]["replied_we_unreplied"], 2)  # r1, r4
            self.assertEqual(res["stats"]["replied_peer_read"], 1)  # r2
            self.assertEqual(res["stats"]["skipped_sent_unread"], 1)  # r3
            self.assertNotIn("boss-conv-never", boss.opened_conv_ids)
            self.assertTrue(any("已到达设定日期范围之前" in m for _, m in logs))
            # Verify HR-friendly progress messages contain zero English enum codes
            progress_msgs = [p.get("message", "") for _, p in events]
            self.assertTrue(any("第 1 页" in m for m in progress_msgs))
            self.assertTrue(any("第 2 页" in m for m in progress_msgs))
            for msg in progress_msgs:
                self.assertNotIn("peer_read_unreplied", msg)
                self.assertNotIn("sent_unread", msg)
                self.assertNotIn("we_unreplied", msg)
                self.assertNotIn("date_range=", msg)

    def test_bottom_stuck_detection_boosted_retry_and_max_pages_guard(self):
        """When WM_MOUSEWHEEL keeps returning moved=True at bottom, unchanged signature stops cleanly."""
        with tempfile.TemporaryDirectory() as tmp:
            now = datetime(2026, 12, 20, 15, 0, 0, tzinfo=CN_TZ)
            pages = [
                [_row("boss-conv-a", "甲底", "14:50", "[送达] 您好")],
                [_row("boss-conv-b", "乙底", "14:40", "[送达] 您好")],
            ]
            boss = _MultiPageFollowUpBoss(pages, {}, stuck_at_end=True, fail_scroll_once=True)
            ctrl, _plat, logs, _events = _build_controller(Path(tmp), boss, now, max_scroll_pages=10)

            res = ctrl.run_once(trigger="manual")
            self.assertTrue(res["ok"])
            self.assertEqual(res["stats"]["skipped_sent_unread"], 2)
            # Scroll retried with boost=True when transient fail_scroll_once occurred and when stuck at bottom
            self.assertTrue(any(c["boost"] for c in boss.scroll_calls))
            self.assertTrue(any("已翻页至列表底部" in m for _, m in logs))

        # Max scroll pages cap prevents infinite loop even when every page yields fresh items
        with tempfile.TemporaryDirectory() as tmp2:
            now = datetime(2026, 12, 20, 15, 0, 0, tzinfo=CN_TZ)
            pages = [[_row(f"boss-conv-p{i}", f"人{i}", "14:00", "[送达] 你好")] for i in range(8)]
            boss = _MultiPageFollowUpBoss(pages, {})
            ctrl, _plat, logs, _events = _build_controller(Path(tmp2), boss, now, max_scroll_pages=3)
            res = ctrl.run_once(trigger="manual")
            self.assertTrue(res["ok"])
            self.assertEqual(res["stats"]["pages_scanned"], 3)
            self.assertEqual(res["stats"]["scanned"], 3)
            self.assertTrue(any("最大翻页上限" in m for _, m in logs))

    def test_date_range_yesterday_recent7d_and_custom_do_not_stop_on_newer_rows(self):
        """For yesterday/custom range, newer rows (today) are skipped without triggering early cutoff."""
        now = datetime(2026, 12, 20, 15, 0, 0, tzinfo=CN_TZ)
        # Check is_chat_list_date_in_range semantics directly
        in_y_today, info_y_today = be.is_chat_list_date_in_range("14:30", "yesterday", observed_at=now)
        self.assertFalse(in_y_today)
        self.assertFalse(info_y_today["before_range_start"])
        self.assertTrue(info_y_today["after_range_end"])

        in_y_yest, info_y_yest = be.is_chat_list_date_in_range("昨天", "yesterday", observed_at=now)
        self.assertTrue(in_y_yest)
        self.assertFalse(info_y_yest["before_range_start"])

        in_y_old, info_y_old = be.is_chat_list_date_in_range("前天", "yesterday", observed_at=now)
        self.assertFalse(in_y_old)
        self.assertTrue(info_y_old["before_range_start"])

        self.assertTrue(be.is_chat_list_date_in_range("12月14日", "recent_7d", observed_at=now)[0])
        self.assertFalse(be.is_chat_list_date_in_range("12月12日", "recent_7d", observed_at=now)[0])
        self.assertTrue(be.is_chat_list_date_in_range("12月16日", "2026-12-15..2026-12-18", observed_at=now)[0])
        self.assertTrue(be.is_chat_list_date_in_range("12月14日", "2026-12-15..2026-12-18", observed_at=now)[1]["before_range_start"])

        # Traverse past 4 "today" rows on page 1 to reach "yesterday" row on page 2!
        with tempfile.TemporaryDirectory() as tmp:
            pages = [
                [
                    _row("c-t1", "今1", "14:50", "今天1"),
                    _row("c-t2", "今2", "14:40", "今天2"),
                    _row("c-t3", "今3", "14:30", "今天3"),
                    _row("c-t4", "今4", "14:20", "今天4"),
                ],
                [
                    _row("c-y1", "昨1", "昨天", "昨天的问题"),
                    _row("c-o1", "前1", "前天", "前天"),
                    _row("c-o2", "更早", "12月15日", "更早"),
                ],
                [_row("c-never", "不应扫", "12月10日", "更早")],
            ]
            dialogs = {
                "c-y1": _make_dialog("c-y1", "昨1", "装配普工", [{"id": "my1", "role": "candidate", "text": "昨天的问题", "kind": "text"}]),
            }
            boss = _MultiPageFollowUpBoss(pages, dialogs)
            ctrl, _plat, _logs, _events = _build_controller(Path(tmp), boss, now)
            res = ctrl.run_once(config_override={"date_range": "yesterday"})
            self.assertTrue(res["ok"])
            self.assertEqual(boss.opened_conv_ids, ["c-y1"])
            self.assertEqual(res["stats"]["replied_we_unreplied"], 1)

    def test_mid_run_stop_between_pages_and_window_lost_toggle_respected(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = datetime(2026, 12, 20, 15, 0, 0, tzinfo=CN_TZ)
            pages = [
                [_row("c-1", "甲停", "14:50", "[送达] 你好")],
                [_row("c-2", "乙停", "14:40", "[送达] 你好")],
            ]
            boss = _MultiPageFollowUpBoss(pages, {})
            cancel_ev = threading.Event()
            boss.on_scan_hook = lambda p: cancel_ev.set() if p == 0 else None
            ctrl, _plat, _logs, _events = _build_controller(Path(tmp), boss, now)
            res = ctrl.run_once(cancel_event=cancel_ev)
            self.assertEqual(res["state"], "stopped")
            self.assertEqual(len(boss.scroll_calls), 0)

        # When boss_window_lost_check_enabled=False, window_lost does NOT freeze follow-up
        with tempfile.TemporaryDirectory() as tmp2:
            now = datetime(2026, 12, 20, 15, 0, 0, tzinfo=CN_TZ)
            boss = _MultiPageFollowUpBoss([[_row("c-wl", "甲窗", "14:50", "[送达] 你好")]], {})
            boss.window_lost_active = True
            ctrl, _plat, _logs, _events = _build_controller(
                Path(tmp2), boss, now, window_lost_check_enabled=False,
            )
            res = ctrl.run_once()
            self.assertEqual(res["state"], "completed")
            self.assertEqual(res["stats"]["skipped_sent_unread"], 1)


class Beta22SkipDeliveredTests(unittest.TestCase):
    def test_list_stage_delivered_recognition_and_anti_false_positive(self):
        # Bracketed prefixes & standalone status tokens -> sent_unread
        for tokens in (
            ["甲一", "装配普工", "17:30", "[送达]", "我们随时联系"],
            ["甲二", "装配普工", "17:30", "【送达】我们随时联系"],
            ["甲三", "装配普工", "17:30", "［送达］岗位还在招"],
            ["甲四", "装配普工", "17:30", "[已送达] 您好"],
            ["甲五", "装配普工", "17:30", "送达", "请问有考虑吗"],
            ["甲六", "装配普工", "17:30", "已送达", "请问有考虑吗"],
        ):
            parsed = be.parse_chat_contact_row_texts(tokens)
            self.assertIsNotNone(parsed, f"Expected parse success for {tokens}")
            self.assertEqual(parsed["followup_state"], "sent_unread", f"Expected sent_unread for {tokens}")
            self.assertEqual(parsed["delivery_prefix"], "[送达]")

        # Candidate messages containing the characters "送达" MUST NOT be misclassified as sent_unread!
        for candidate_msg in (
            "快递什么时候能送达",
            "送达地址在哪里？",
            "体检报告明天送达吗",
            "我这边显示已送达了",
        ):
            parsed = be.parse_chat_contact_row_texts(["乙候", "装配普工", "17:20", candidate_msg])
            self.assertIsNotNone(parsed)
            self.assertEqual(
                parsed["followup_state"],
                "we_unreplied",
                f"Candidate message containing 送达 must NOT be skipped as sent_unread: {candidate_msg}",
            )

        # Standalone UIA status node with status class inside extract_chat_conversations
        walker = Walker()
        doc = walker.link(
            Node(
                be.CT_DOCUMENT,
                bounds={"x": 0, "y": 0, "width": 1200, "height": 800},
                children=[
                    Node(
                        be.CT_LIST_ITEM,
                        class_name="geek-item-wrap",
                        automation_id="conversation_id=convDeliveredNode1",
                        bounds={"x": 20, "y": 100, "width": 280, "height": 72},
                        children=[
                            Node(be.CT_TEXT, name="张示例", bounds={"x": 30, "y": 108, "width": 50, "height": 18}),
                            Node(be.CT_TEXT, name="装配普工", bounds={"x": 90, "y": 108, "width": 60, "height": 18}),
                            Node(be.CT_TEXT, name="17:25", bounds={"x": 240, "y": 108, "width": 40, "height": 18}),
                            Node(be.CT_TEXT, class_name="msg-status", name="送达", bounds={"x": 30, "y": 138, "width": 32, "height": 16}),
                            Node(be.CT_TEXT, name="您好方便看下吗", bounds={"x": 66, "y": 138, "width": 120, "height": 16}),
                        ],
                    ),
                    Node(
                        be.CT_LIST_ITEM,
                        class_name="geek-item-wrap",
                        automation_id="conversation_id=convCandidateBody1",
                        bounds={"x": 20, "y": 180, "width": 280, "height": 72},
                        children=[
                            Node(be.CT_TEXT, name="李示例", bounds={"x": 30, "y": 188, "width": 50, "height": 18}),
                            Node(be.CT_TEXT, name="装配普工", bounds={"x": 90, "y": 188, "width": 60, "height": 18}),
                            Node(be.CT_TEXT, name="17:20", bounds={"x": 240, "y": 188, "width": 40, "height": 18}),
                            Node(be.CT_TEXT, name="送达地址发我一下", bounds={"x": 30, "y": 218, "width": 150, "height": 16}),
                        ],
                    ),
                ],
            )
        )
        rows = be.extract_chat_conversations(doc, walker=walker)
        by_name = {r["candidate_name"]: r for r in rows}
        self.assertEqual(by_name["张示例"]["followup_state"], "sent_unread")
        self.assertEqual(by_name["李示例"]["followup_state"], "we_unreplied")

    def test_secondary_in_dialog_delivered_guard_skips_with_zero_send_and_zero_exchange(self):
        """If list preview was truncated and opened dialog reveals last recruiter bubble is 送达, skip with zero send!"""
        # 1) Verify extract_current_chat_dialog records bubble delivery_status="delivered" & last_recruiter_delivery_status
        walker = Walker()
        doc = walker.link(
            Node(
                be.CT_DOCUMENT,
                bounds={"x": 0, "y": 0, "width": 1200, "height": 800},
                children=[
                    Node(be.CT_GROUP, class_name="ui-dropmenu-label", automation_id="bossAccountId=acc-beta22"),
                    Node(be.CT_TEXT, name="王截断", class_name="name-box", bounds={"x": 440, "y": 35, "width": 100, "height": 26}),
                    Node(be.CT_TEXT, name="装配普工", class_name="position-name", bounds={"x": 440, "y": 68, "width": 120, "height": 22}),
                    Node(
                        be.CT_LIST,
                        class_name="chat-message-list",
                        bounds={"x": 420, "y": 110, "width": 740, "height": 480},
                        children=[
                            Node(
                                be.CT_GROUP,
                                class_name="message-item item-friend",
                                bounds={"x": 440, "y": 130, "width": 260, "height": 44},
                                children=[
                                    Node(be.CT_TEXT, name="你好请问还招吗", bounds={"x": 460, "y": 140, "width": 180, "height": 22}),
                                ],
                            ),
                            Node(
                                be.CT_GROUP,
                                class_name="message-item item-myself",
                                bounds={"x": 760, "y": 200, "width": 360, "height": 44},
                                children=[
                                    Node(be.CT_TEXT, name="送达", bounds={"x": 770, "y": 210, "width": 32, "height": 18}),
                                    Node(be.CT_TEXT, name="还在招的，白班包吃住", bounds={"x": 810, "y": 210, "width": 240, "height": 22}),
                                ],
                            ),
                        ],
                    ),
                    Node(
                        be.CT_EDIT,
                        class_name="boss-chat-editor-input",
                        bounds={"x": 440, "y": 640, "width": 640, "height": 80},
                    ),
                ],
            )
        )
        extracted = be.extract_current_chat_dialog(doc, walker=walker)
        self.assertTrue(extracted["ok"])
        self.assertEqual(extracted["last_recruiter_delivery_status"], "delivered")
        self.assertEqual(extracted["messages"][-1]["delivery_status"], "delivered")
        self.assertTrue(fr.is_dialog_last_recruiter_message_delivered(extracted))

        # 2) End-to-end FollowUpController run: row mis-appears as peer_read_unreplied due to truncated preview,
        #    but opened dialog shows our last bubble is still "delivered" -> skipped with zero reply & zero exchange!
        with tempfile.TemporaryDirectory() as tmp:
            now = datetime(2026, 12, 20, 15, 0, 0, tzinfo=CN_TZ)
            rows = [
                _row("boss-conv-trunc", "王截断", "14:55", "[已读] ...", state="peer_read_unreplied"),
                _row("boss-conv-read-ok", "赵已读", "14:45", "[已读] 白班包吃住", state="peer_read_unreplied"),
                _row("boss-conv-farewell", "孙告别", "14:40", "[已读] 打扰您了", state="peer_read_unreplied"),
            ]
            dlg_trunc = _make_dialog(
                "boss-conv-trunc",
                "王截断",
                "装配普工",
                [
                    {"id": "t1", "role": "candidate", "text": "还招人吗", "kind": "text"},
                    {"id": "t2", "role": "recruiter", "text": "还在招的，白班包吃住", "kind": "text", "delivery_status": "delivered"},
                ],
            )
            dlg_trunc["last_recruiter_delivery_status"] = "delivered"

            dlg_read_ok = _make_dialog(
                "boss-conv-read-ok",
                "赵已读",
                "装配普工",
                [
                    {"id": "ok1", "role": "candidate", "text": "薪资怎么算", "kind": "text"},
                    {"id": "ok2", "role": "recruiter", "text": "白班包吃住，月薪6000", "kind": "text", "delivery_status": "read"},
                ],
            )
            dlg_read_ok["last_recruiter_delivery_status"] = "read"

            dlg_farewell = _make_dialog(
                "boss-conv-farewell",
                "孙告别",
                "装配普工",
                [
                    {"id": "fw1", "role": "candidate", "text": "我今年48岁了", "kind": "text"},
                    {"id": "fw2", "role": "recruiter", "text": "好的不好意思", "kind": "text", "delivery_status": "read"},
                    {"id": "fw3", "role": "recruiter", "text": "打扰您了", "kind": "text", "delivery_status": "read"},
                ],
            )
            dlg_farewell["last_recruiter_delivery_status"] = "read"

            boss = _MultiPageFollowUpBoss([rows], {
                "boss-conv-trunc": dlg_trunc,
                "boss-conv-read-ok": dlg_read_ok,
                "boss-conv-farewell": dlg_farewell,
            })
            ctrl, _plat, logs, _events = _build_controller(Path(tmp), boss, now)
            res = ctrl.run_once(trigger="manual")
            self.assertTrue(res["ok"])
            self.assertEqual(res["stats"]["replied_peer_read"], 1)
            self.assertEqual(res["stats"]["skipped_sent_unread"], 1)
            self.assertEqual(res["stats"]["skipped"], 2)  # 1 delivered secondary guard + 1 beta.21 farewell skip
            sent_cids = [cid for cid, _ in boss.sent_batches]
            self.assertEqual(sent_cids, ["boss-conv-read-ok"])
            exchange_cids = [cid for cid, _ in boss.exchange_calls]
            self.assertEqual(exchange_cids, ["boss-conv-read-ok"])
            self.assertTrue(any("对话内最新消息仍为送达" in m for _, m in logs))
            self.assertTrue(any("跳过跟进：已礼貌结束沟通" in m for _, m in logs))


class Beta22VersionAlignmentTests(unittest.TestCase):
    def test_beta_version_alignment(self):
        expected = "0.3.1-beta.22"
        expected_manifest = "0.3.1.22"
        self.assertEqual(updater.APP_VERSION, expected)
        ver_json = json.loads((ROOT / "engine" / "version.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(ver_json["version"], expected)
        self.assertEqual(ver_json["channel"], "beta")
        self.assertEqual(ver_json["epoch"], 2)

        pkg_json = json.loads((ROOT / "apps" / "desktop" / "package.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(pkg_json["version"], expected)
        npm_lock = json.loads((ROOT / "apps" / "desktop" / "package-lock.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(npm_lock["version"], expected)
        self.assertEqual(npm_lock["packages"][""]["version"], expected)

        tauri_json = json.loads((ROOT / "apps" / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(tauri_json["version"], expected)
        cargo_toml = (ROOT / "apps" / "desktop" / "src-tauri" / "Cargo.toml").read_text(encoding="utf-8-sig")
        self.assertIn(f'version = "{expected}"', cargo_toml)
        cargo_lock = (ROOT / "apps" / "desktop" / "src-tauri" / "Cargo.lock").read_text(encoding="utf-8-sig")
        self.assertIn(f'name = "boss-hosting-desktop"\nversion = "{expected}"', cargo_lock)
        app_manifest = (ROOT / "apps" / "desktop" / "src-tauri" / "app.manifest").read_text(encoding="utf-8-sig")
        self.assertIn(f'version="{expected_manifest}"', app_manifest)


if __name__ == "__main__":
    unittest.main()
