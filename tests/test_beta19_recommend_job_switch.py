"""0.3.1-beta.19 targeted backend unit tests:
1. extract_recommend_header selects the inner clickable job_selector (`act='点击'`, ~830px)
   instead of the outer headerWrap wrapper (`act='点击祖先实体'`, ~1652px) even when Electron
   reports InvokePattern=True on every CT_GROUP.
2. extract_recommend_job_dropdown_options returns [] before the dropdown opens — never
   capturing header warning banners ("请及时更新客户关系...", "去更新") or nested c-resume
   iframe elements ("经历概览", "打招呼", experience rows with "点击祖先实体") — and
   extracts exact CT_LIST_ITEM job options once opened.
3. select_recommend_job snapshots pre-open noise so pre-existing elements can never
   short-circuit open_route, completes two-way switching, and emits full diagnostics
   (`open_route`, `option_route`, `elapsed_s`, `option_labels`) on `target_job_not_in_dropdown`
   (including ElectronGreetingLoop log output).
4. match_recommend_job_title normalizes spacing, fullwidth punctuation, and ellipsis truncation.
5. Version alignment for 0.3.1-beta.19 / app.manifest 0.3.1.19.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = REPO_ROOT / "engine"
for p in (str(ENGINE_DIR), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from adapters import boss_electron as be  # noqa: E402
import electron_greeting_loop as egl  # noqa: E402
import updater  # noqa: E402


class _FakeEl:
    def __init__(
        self,
        *,
        control_type: int,
        name: str = "",
        automation_id: str = "",
        bounds: tuple[int, int, int, int] = (0, 0, 0, 0),
        default_action: str = "",
        children: list["_FakeEl"] | None = None,
        invokable: bool = True,
        offscreen: bool = False,
    ):
        self.CurrentControlType = control_type
        self.CurrentName = name
        self.CurrentAutomationId = automation_id
        self.CurrentIsOffscreen = offscreen
        x, y, w, h = bounds
        self.CurrentBoundingRectangle = SimpleNamespace(left=x, top=y, right=x + w, bottom=y + h)
        self._default_action = default_action
        self._children = list(children or [])
        self._invokable = invokable

    def GetCurrentPattern(self, pattern_id: int):
        if pattern_id == be.PAT_LEGACY and self._default_action:
            return SimpleNamespace(CurrentDefaultAction=self._default_action)
        if pattern_id == be.PAT_INVOKE and self._invokable:
            return SimpleNamespace(Invoke=lambda: None)
        raise RuntimeError("pattern_not_supported")


class _FakeWalker:
    def GetFirstChildElement(self, el):
        kids = getattr(el, "_children", None) or []
        return kids[0] if kids else None

    def GetNextSiblingElement(self, el):
        return getattr(el, "_next_sibling", None)

    def GetParentElement(self, el):
        return getattr(el, "_parent", None)


def _wire_tree(root: _FakeEl) -> _FakeEl:
    for idx, child in enumerate(root._children):
        child._parent = root
        child._next_sibling = root._children[idx + 1] if idx + 1 < len(root._children) else None
        _wire_tree(child)
    return root


def _build_realistic_recommend_tree(
    *,
    current_title: str,
    dropdown_open: bool,
    dropdown_labels: list[str],
    include_banner: bool = True,
    include_c_resume_iframe: bool = True,
    extra_pre_open_noise: _FakeEl | None = None,
) -> tuple[_FakeEl, _FakeEl, _FakeEl]:
    """Build a synthetic tree mirroring the live BOSS Electron recommend UIA hierarchy."""
    sub_tabs = _FakeEl(
        control_type=be.CT_LIST,
        bounds=(2753, 86, 281, 67),
        default_action="点击祖先实体",
        children=[
            _FakeEl(control_type=be.CT_LIST_ITEM, name="推荐", bounds=(2753, 86, 60, 67), default_action="点击"),
            _FakeEl(control_type=be.CT_LIST_ITEM, name="精选牛人", bounds=(2864, 86, 59, 67), default_action="点击"),
            _FakeEl(control_type=be.CT_LIST_ITEM, name="新牛人", bounds=(2974, 86, 60, 67), default_action="点击"),
        ],
    )
    real_selector = _FakeEl(
        control_type=be.CT_GROUP,
        bounds=(3286, 88, 830, 63),
        default_action="点击",
        invokable=True,
        children=[
            _FakeEl(control_type=be.CT_TEXT, name=current_title, bounds=(3308, 105, 757, 29), invokable=True),
            _FakeEl(control_type=be.CT_GROUP, bounds=(4075, 106, 27, 27), default_action="点击", children=[
                _FakeEl(control_type=be.CT_TEXT, name="\ue603", bounds=(4075, 105, 27, 27)),
            ]),
        ],
    )
    mid_selector_wrap = _FakeEl(
        control_type=be.CT_GROUP,
        bounds=(3284, 86, 834, 67),
        default_action="点击祖先实体",
        invokable=True,
        children=[real_selector],
    )
    city_btn = _FakeEl(
        control_type=be.CT_GROUP,
        bounds=(4132, 86, 130, 67),
        default_action="点击",
        children=[_FakeEl(control_type=be.CT_TEXT, name="宁波", bounds=(4156, 105, 52, 29))],
    )
    filter_btn = _FakeEl(
        control_type=be.CT_GROUP,
        bounds=(4275, 86, 130, 67),
        default_action="点击",
        children=[_FakeEl(control_type=be.CT_TEXT, name="筛选", bounds=(4299, 105, 53, 29))],
    )
    outer_header_children: list[_FakeEl] = [sub_tabs, mid_selector_wrap, city_btn, filter_btn]
    if include_banner:
        banner = _FakeEl(
            control_type=be.CT_GROUP,
            bounds=(2753, 180, 1652, 63),
            default_action="点击祖先实体",
            invokable=True,
            children=[
                _FakeEl(
                    control_type=be.CT_TEXT,
                    name="请及时更新客户关系，过期后将下线该客户的所有职位",
                    bounds=(2827, 199, 530, 26),
                ),
                _FakeEl(
                    control_type=be.CT_GROUP,
                    bounds=(4249, 189, 126, 45),
                    default_action="点击",
                    children=[_FakeEl(control_type=be.CT_TEXT, name="去更新", bounds=(4279, 198, 67, 26))],
                ),
            ],
        )
        outer_header_children.insert(0, banner)

    outer_wrapper = _FakeEl(
        control_type=be.CT_GROUP,
        bounds=(2753, 86, 1652, 67),
        default_action="点击祖先实体",
        invokable=True,
        children=outer_header_children,
    )
    header_wrap = _FakeEl(
        control_type=be.CT_GROUP,
        automation_id="headerWrap",
        bounds=(2753, 86, 1652, 67),
        default_action="点击祖先实体",
        children=[outer_wrapper],
    )

    rec_list = _FakeEl(
        control_type=be.CT_GROUP,
        automation_id="recommend-list",
        bounds=(2753, 260, 1652, 1100),
        children=[
            _FakeEl(
                control_type=be.CT_LIST_ITEM,
                bounds=(2760, 270, 800, 120),
                children=[
                    _FakeEl(control_type=be.CT_TEXT, name="合成候选人A", bounds=(2780, 280, 120, 24)),
                    _FakeEl(control_type=be.CT_BUTTON, name="打招呼", bounds=(3400, 280, 90, 32), default_action="按"),
                ],
            )
        ],
    )

    doc_children: list[_FakeEl] = [header_wrap, rec_list]
    if extra_pre_open_noise is not None:
        doc_children.append(extra_pre_open_noise)

    if include_c_resume_iframe:
        c_resume_doc = _FakeEl(
            control_type=be.CT_DOCUMENT,
            name="BOSS直聘",
            bounds=(3880, 150, 560, 1200),
            children=[
                _FakeEl(control_type=be.CT_BUTTON, name="打招呼", bounds=(3887, 236, 525, 75), default_action="按"),
                _FakeEl(control_type=be.CT_TEXT, name="经历概览", bounds=(3887, 399, 525, 42), default_action="点击祖先实体"),
                _FakeEl(
                    control_type=be.CT_LIST,
                    bounds=(3887, 462, 525, 180),
                    default_action="点击祖先实体",
                    children=[
                        _FakeEl(
                            control_type=be.CT_LIST_ITEM,
                            bounds=(3909, 462, 503, 89),
                            default_action="点击祖先实体",
                            children=[_FakeEl(control_type=be.CT_TEXT, name="合成公司经历 2023.06 - 2023.12", bounds=(3909, 462, 503, 41))],
                        )
                    ],
                ),
            ],
        )
        doc_children.append(c_resume_doc)

    if dropdown_open:
        items = []
        for idx, lbl in enumerate(dropdown_labels):
            items.append(
                _FakeEl(
                    control_type=be.CT_LIST_ITEM,
                    bounds=(3306, 247 + idx * 81, 801, 82),
                    default_action="点击",
                    invokable=True,
                    children=[
                        _FakeEl(control_type=be.CT_TEXT, name=lbl, bounds=(3328, 274 + idx * 81, 700, 29)),
                    ],
                )
            )
        dropdown_popover = _FakeEl(
            control_type=be.CT_GROUP,
            bounds=(3286, 155, 830, 320),
            default_action="点击祖先实体",
            children=[
                _FakeEl(control_type=be.CT_LIST, bounds=(3306, 247, 801, 82 * len(items)), default_action="点击祖先实体", children=items),
                _FakeEl(control_type=be.CT_TEXT, name="调整顺序", bounds=(3365, 433, 104, 29)),
            ],
        )
        doc_children.append(dropdown_popover)

    doc = _wire_tree(_FakeEl(control_type=be.CT_DOCUMENT, name="推荐牛人", bounds=(2753, 67, 1652, 1435), children=doc_children))
    return doc, outer_wrapper, real_selector


class Beta19RecommendJobSwitchTests(unittest.TestCase):
    JOB_A_FULL = "24 元/小时+年底结清+装配普工 _ 合成企业A _ 宁波 7000-8000元/月"
    JOB_B_FULL = "望春操作普工+8K+不挑人 _ 合成企业B _ 宁波 7000-8000元/月"

    def test_extract_recommend_header_picks_inner_clickable_selector_over_outer_header_wrapper(self) -> None:
        walker = _FakeWalker()
        doc, outer_wrapper, real_selector = _build_realistic_recommend_tree(
            current_title=self.JOB_A_FULL,
            dropdown_open=False,
            dropdown_labels=[self.JOB_A_FULL, self.JOB_B_FULL],
        )
        hdr = be.extract_recommend_header(doc, walker=walker)
        self.assertTrue(hdr["found"])
        self.assertIs(hdr["job_selector"], real_selector)
        self.assertIsNot(hdr["job_selector"], outer_wrapper)
        self.assertEqual(hdr["current_job_title"], self.JOB_A_FULL)
        self.assertIsNotNone(hdr["filter_button"])
        self.assertEqual([t["name"] for t in hdr["sub_tabs"]], ["推荐", "精选牛人", "新牛人"])

    def test_extract_dropdown_ignores_pre_open_banners_and_nested_c_resume_iframe(self) -> None:
        walker = _FakeWalker()
        doc_closed, _, real_selector = _build_realistic_recommend_tree(
            current_title=self.JOB_A_FULL,
            dropdown_open=False,
            dropdown_labels=[self.JOB_A_FULL, self.JOB_B_FULL],
        )
        opts_closed = be.extract_recommend_job_dropdown_options(doc_closed, job_selector=real_selector, walker=walker)
        self.assertEqual(opts_closed, [], f"Pre-open dropdown must be empty, got: {[o['label'] for o in opts_closed]}")

        doc_open, _, real_selector_open = _build_realistic_recommend_tree(
            current_title=self.JOB_A_FULL,
            dropdown_open=True,
            dropdown_labels=[self.JOB_A_FULL, self.JOB_B_FULL],
        )
        opts_open = be.extract_recommend_job_dropdown_options(doc_open, job_selector=real_selector_open, walker=walker)
        self.assertEqual([o["label"] for o in opts_open], [self.JOB_A_FULL, self.JOB_B_FULL])

    def test_select_recommend_job_pre_open_noise_never_short_circuits_and_switches_two_way(self) -> None:
        walker = _FakeWalker()
        state = {
            "dropdown_open": False,
            "current_title": self.JOB_A_FULL,
            "open_clicks": 0,
            "option_clicks": 0,
        }
        all_jobs = [self.JOB_A_FULL, self.JOB_B_FULL]

        adapter = be.BossElectronAdapter(backend=SimpleNamespace(send_escape_key_to_renderer=lambda *_a, **_kw: True))
        adapter._sleep = lambda _s: None
        clock = [100.0]

        def _mono():
            clock[0] += 0.15
            return clock[0]

        adapter._monotonic = _mono
        adapter._resolve_walker = lambda _w=None: walker
        adapter.bound_window = SimpleNamespace(hwnd=4132604, bounds={"x": 2560, "y": 0, "width": 1895, "height": 1516})

        def _refresh_layers():
            # Inject a synthetic pre-open clickable CT_GROUP below selector that mimics a promo job card
            pre_noise = _FakeEl(
                control_type=be.CT_GROUP,
                bounds=(3300, 185, 600, 42),
                default_action="点击",
                children=[_FakeEl(control_type=be.CT_TEXT, name="热招活动 _ 推广位 5000元/月", bounds=(3310, 192, 300, 24))],
            )
            doc_el, _, _ = _build_realistic_recommend_tree(
                current_title=state["current_title"],
                dropdown_open=state["dropdown_open"],
                dropdown_labels=all_jobs,
                extra_pre_open_noise=pre_noise,
            )
            doc = be.DocumentInfo(
                runtime_id=(1, 2, 3),
                url="https://www.zhipin.com/web/frame/recommend/",
                source_hwnd=4132604,
                name="推荐牛人",
                element=doc_el,
            )
            c_resume = be.DocumentInfo(
                runtime_id=(1, 2, 4),
                url="https://www.zhipin.com/web/frame/c-resume/?source=recommend",
                source_hwnd=4132604,
                name="BOSS直聘",
                element=_wire_tree(_FakeEl(control_type=be.CT_DOCUMENT, name="BOSS直聘")),
            )
            adapter.bound_layers = SimpleNamespace(recommend_frame=doc, client_host=None, resume_frame=None)
            adapter.bound_documents = [doc, c_resume]
            return {"state": "workbench_ready"}

        _refresh_layers()
        adapter.detect_state = lambda **_kw: _refresh_layers()
        adapter.extract_recommend_cards = lambda *_a, **_kw: [SimpleNamespace(texts=["合成候选人", state["current_title"]])]

        def _fake_dispatch(el):
            ct = el.CurrentControlType
            if ct == be.CT_GROUP and el.CurrentBoundingRectangle.right - el.CurrentBoundingRectangle.left == 830:
                state["open_clicks"] += 1
                state["dropdown_open"] = True
                _refresh_layers()
                return {"ok": True}
            if ct == be.CT_LIST_ITEM:
                txts = [c.CurrentName for c in el._children if c.CurrentControlType == be.CT_TEXT]
                if txts:
                    state["option_clicks"] += 1
                    state["current_title"] = txts[0]
                    state["dropdown_open"] = False
                    _refresh_layers()
                return {"ok": True}
            return {"ok": True}

        adapter.dispatch_action = _fake_dispatch

        # Forward switch: Job A -> Job B
        res1 = adapter.select_recommend_job("望春操作普工+8K+不挑人", wait_cards_timeout_s=1.5, poll_interval_s=0.05, max_attempts=1)
        self.assertTrue(res1["ok"], res1)
        self.assertTrue(res1["switched"])
        self.assertEqual(res1["open_route"], "uia")
        self.assertEqual(res1["option_route"], "uia")
        self.assertGreater(res1["elapsed_s"], 0)
        self.assertEqual(res1["options_count"], 2)
        self.assertEqual(res1["cards_count"], 1)
        self.assertIn("望春操作普工+8K+不挑人", res1["current_job_title"])

        # Reverse switch: Job B -> Job A
        res2 = adapter.select_recommend_job("24 元/小时+年底结清+装配普工", wait_cards_timeout_s=1.5, poll_interval_s=0.05, max_attempts=1)
        self.assertTrue(res2["ok"], res2)
        self.assertTrue(res2["switched"])
        self.assertIn("24 元/小时+年底结清+装配普工", res2["current_job_title"])
        self.assertEqual(state["open_clicks"], 2)
        self.assertEqual(state["option_clicks"], 2)

    def test_target_job_not_in_dropdown_emits_full_diagnostics_and_logs_option_labels(self) -> None:
        walker = _FakeWalker()
        state = {"dropdown_open": False, "escape_calls": 0}
        all_jobs = [self.JOB_A_FULL, self.JOB_B_FULL]

        def _send_esc(*_a, **_kw):
            state["escape_calls"] += 1
            state["dropdown_open"] = False
            return True

        adapter = be.BossElectronAdapter(backend=SimpleNamespace(send_escape_key_to_renderer=_send_esc))
        adapter._sleep = lambda _s: None
        clock = [50.0]

        def _mono():
            clock[0] += 0.2
            return clock[0]

        adapter._monotonic = _mono
        adapter._resolve_walker = lambda _w=None: walker
        adapter.bound_window = SimpleNamespace(hwnd=4132604, bounds={"x": 2560, "y": 0, "width": 1895, "height": 1516})

        def _refresh_layers():
            doc_el, _, _ = _build_realistic_recommend_tree(
                current_title=self.JOB_A_FULL,
                dropdown_open=state["dropdown_open"],
                dropdown_labels=all_jobs,
            )
            doc = be.DocumentInfo(
                runtime_id=(1, 2, 3),
                url="https://www.zhipin.com/web/frame/recommend/",
                source_hwnd=4132604,
                name="推荐牛人",
                element=doc_el,
            )
            adapter.bound_layers = SimpleNamespace(recommend_frame=doc, client_host=None, resume_frame=None)
            adapter.bound_documents = [doc]
            return {"state": "workbench_ready"}

        _refresh_layers()
        adapter.detect_state = lambda **_kw: _refresh_layers()

        def _fake_dispatch(el):
            if el.CurrentControlType == be.CT_GROUP:
                state["dropdown_open"] = True
                _refresh_layers()
            return {"ok": True}

        adapter.dispatch_action = _fake_dispatch

        res = adapter.select_recommend_job("不存在的岗位名999", wait_cards_timeout_s=1.0, poll_interval_s=0.05, max_attempts=1)
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "target_job_not_in_dropdown")
        self.assertEqual(res["open_route"], "uia")
        self.assertEqual(res["tried_open_routes"], ["a1:uia"])
        self.assertGreater(res["elapsed_s"], 0)
        self.assertEqual(res["options_count"], 2)
        self.assertEqual(res["option_labels"], all_jobs)
        self.assertEqual(state["escape_calls"], 1)

        # Verify ElectronGreetingLoop emits open_route, elapsed, and option_labels in recommend_job_sync log
        with tempfile.TemporaryDirectory() as td:
            template = (ENGINE_DIR / "templates" / "HR-JOB-TEMPLATE.md").read_text(encoding="utf-8")
            profile = Path(td) / "操作工.md"
            profile.write_text(
                template.replace("{{岗位名称}}", "操作工").replace("### 1. 初筛词库\n", "### 1. 初筛词库\n\n操作工\n", 1),
                encoding="utf-8",
            )
            logs: list[dict] = []
            cfg = egl.LoopConfig(
                profile_path=profile,
                target=1,
                dry_run=True,
                db_path=Path(td) / "ledger.sqlite3",
                boss_job_title="不存在的岗位名999",
                poll_interval_s=0.05,
            )
            loop = egl.ElectronGreetingLoop(
                cfg,
                boss_adapter=adapter,
                on_log=logs.append,
                sleep_fn=lambda _s: None,
                # The synthetic clock must not race a real desktop IME.
                composition_visible_fn=lambda: False,
                monotonic_fn=_mono,
            )
            loop._ensure_recommend_ready({"state": "workbench_ready", "active_module": "recommend", "document_layers": {"layer2_recommend_frame": {"url": "x"}}})
            sync_logs = [entry["message"] for entry in logs if "recommend_job_sync " in str(entry.get("message", ""))]
            self.assertTrue(sync_logs, logs)
            line = sync_logs[-1]
            self.assertIn("open_route=uia", line)
            self.assertIn("option_labels=", line)
            self.assertIn("望春操作普工+8K+不挑人", line)
            self.assertNotIn("elapsed=0s", line)

    def test_match_recommend_job_title_normalizes_punctuation_spacing_and_ellipsis(self) -> None:
        self.assertEqual(
            be.match_recommend_job_title(self.JOB_A_FULL, "24元/小时+年底结清+装配普工"),
            4,
        )
        self.assertEqual(
            be.match_recommend_job_title(self.JOB_B_FULL, "望春操作普工＋8K＋不挑人"),
            4,
        )
        self.assertGreaterEqual(
            be.match_recommend_job_title("望春操作普工+8K+不挑人...", "望春操作普工+8K+不挑人"),
            2,
        )
        self.assertEqual(
            be.match_recommend_job_title(self.JOB_B_FULL, self.JOB_B_FULL),
            4,
        )

    def test_beta_version_alignment(self) -> None:
        expected = "1.6.139"
        expected_manifest = "1.6.139.0"
        self.assertEqual(updater.APP_VERSION, expected)
        pkg = json.loads((REPO_ROOT / "apps/desktop/package.json").read_text(encoding="utf-8"))
        tauri_conf = json.loads((REPO_ROOT / "apps/desktop/src-tauri/tauri.conf.json").read_text(encoding="utf-8"))
        eng_ver = json.loads((REPO_ROOT / "engine/version.json").read_text(encoding="utf-8"))
        cargo_toml = (REPO_ROOT / "apps/desktop/src-tauri/Cargo.toml").read_text(encoding="utf-8")
        app_manifest = (REPO_ROOT / "apps/desktop/src-tauri/app.manifest").read_text(encoding="utf-8")
        self.assertEqual(pkg["version"], expected)
        self.assertEqual(tauri_conf["version"], expected)
        self.assertEqual(eng_ver["version"], expected)
        self.assertIn(f'version = "{expected}"', cargo_toml)
        self.assertIn(f'version="{expected_manifest}"', app_manifest)


if __name__ == "__main__":
    unittest.main()
