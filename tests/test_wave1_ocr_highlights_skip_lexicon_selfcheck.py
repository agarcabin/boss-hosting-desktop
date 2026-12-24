"""Targeted tests for Wave 1: RapidOCR highlights + COS WebP, 0-score skip invariants, real lexicon version, self-check order & timing."""
from __future__ import annotations

import contextlib
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import adapters.boss_electron as be  # noqa: E402
import config_provider  # noqa: E402
import electron_greeting_loop as egl  # noqa: E402
import error_reporter  # noqa: E402
from hosting_sidecar.server import SidecarServer  # noqa: E402
import hr_job  # noqa: E402
import ledger  # noqa: E402
import platform_client  # noqa: E402
import resume_acquisition  # noqa: E402
import resume_ocr  # noqa: E402
import run_admission  # noqa: E402
import secrets_dpapi  # noqa: E402


def _synthetic_bgra(width: int = 1000, height: int = 600) -> bytes:
    return b"\x28\x48\x68\xff" * (width * height)


def _sample_hr_rules(tmp_path: Path, *, grouped: bool = False) -> dict:
    md_path = tmp_path / "job_rule.md"
    if grouped:
        resume_pos = "- A：装配、普工\n- B：质检、品控\n- 匹配方式：A+B"
    else:
        resume_pos = "装配、普工、操作工"
    md_path.write_text(
        "\n".join([
            "# 测试装配工",
            "## 一、列表卡片",
            "### 1. 初筛词库",
            "装配、普工、操作工",
            "### 2. 否决词库",
            "经理、行政",
            "## 二、电子简历",
            "### 1. 初筛词库",
            resume_pos,
            "### 2. 减分词库",
            "餐饮、销售",
            "### 3. 误判复诊",
            "关",
            "## 三、其他配置",
            "- 单简历查看时间（为期望平均值）：5 秒",
            "- 查看十人后休息：1 秒",
            "- 同事几天以上可打招呼：4 天",
            "- 三句招呼（关闭为单句）：关",
            "- AI优缺点判断：关",
            "- 减分至合格线后AI整体复盘：关",
            "- 过及格线就进行AI整体复盘：关",
            "- 偏好地点筛选：关",
            "- 求职意愿筛选：关",
            "- 无牛人分析器处理：符合",
            "- 沟通Boss门槛：0%",
            "- 沟通Boss未知处理：符合",
        ]),
        encoding="utf-8",
    )
    return hr_job.snapshot(md_path)


class TestResumeHighlightsAndCosUpload(unittest.TestCase):
    def tearDown(self) -> None:
        resume_ocr.reset_rapidocr_engine_cache()

    def test_rapidocr_returns_boxes_and_builds_narrowed_normalized_highlights(self) -> None:
        def fake_engine(_bgr):
            return [
                ([[20, 40], [110, 40], [110, 62], [20, 62]], "个人优势", 0.99),
                ([[200, 100], [800, 100], [800, 140], [200, 140]], "有三年电子厂装配与普工产线经验，无餐饮兼职", 0.98),
                ([[200, 200], [600, 200], [600, 240], [200, 240]], "曾做过销售岗位半年", 0.95),
            ]

        ocr_res = resume_ocr.run_rapidocr_on_bgra(_synthetic_bgra(1000, 1000), 1000, 1000, engine=fake_engine)
        self.assertTrue(ocr_res["ok"])
        self.assertEqual(ocr_res["image_width"], 1000)
        self.assertEqual(ocr_res["image_height"], 1000)
        # Left TOC label should be stripped from boxes as well as lines
        self.assertEqual(len(ocr_res["boxes"]), 2)

        score_detail = {
            "score": 42,
            "score_before_experience": 62,
            "negative_penalty": 20,
            "hits": [{"word": "装配"}, {"word": "普工"}],
            "negative_hits": [{"word": "餐饮"}, {"word": "销售"}],
        }
        hl = resume_ocr.build_resume_highlights(
            ocr_boxes=ocr_res["boxes"],
            image_width=1000,
            image_height=1000,
            score_detail=score_detail,
        )
        self.assertIsNotNone(hl)
        self.assertEqual(hl["version"], 1)
        self.assertEqual(hl["image_width"], 1000)
        self.assertEqual(hl["image_height"], 1000)

        by_kw = {it["keyword"]: it for it in hl["items"]}
        self.assertEqual(set(by_kw.keys()), {"装配", "普工", "餐饮", "销售"})
        self.assertEqual(by_kw["装配"]["kind"], "positive")
        self.assertEqual(by_kw["装配"]["score_delta"], 60)
        self.assertEqual(by_kw["装配"]["label"], "+60")
        self.assertEqual(by_kw["普工"]["kind"], "positive")
        self.assertEqual(by_kw["普工"]["score_delta"], 2)
        self.assertEqual(by_kw["普工"]["label"], "+2")
        self.assertEqual(by_kw["餐饮"]["kind"], "negative")
        self.assertEqual(by_kw["餐饮"]["score_delta"], -10)
        self.assertEqual(by_kw["餐饮"]["label"], "-10")
        self.assertEqual(by_kw["销售"]["kind"], "negative")
        self.assertEqual(by_kw["销售"]["score_delta"], -10)

        # Narrowed keyword box must be strictly narrower than the full 0.600-wide OCR line,
        # and keywords later in the line must have strictly larger x coordinates.
        self.assertLess(by_kw["装配"]["w"], 0.2)
        self.assertLess(by_kw["装配"]["x"], by_kw["普工"]["x"])
        self.assertLess(by_kw["普工"]["x"], by_kw["餐饮"]["x"])
        for it in hl["items"]:
            self.assertGreaterEqual(it["x"], 0.0)
            self.assertGreaterEqual(it["y"], 0.0)
            self.assertGreater(it["w"], 0.0)
            self.assertGreater(it["h"], 0.0)
            self.assertLessEqual(it["x"] + it["w"], 1.0001)
            self.assertLessEqual(it["y"] + it["h"], 1.0001)

    def test_upload_resume_asset_carries_talent_archive_and_highlights(self) -> None:
        captured: list[dict] = []
        client = platform_client.PlatformClient("https://platform.example.invalid/platform", in_memory=True)
        client._access_token = "tok_synth"
        client._user = {"id": 9, "username": "demo", "role": "recruiter"}

        def fake_multipart(path, *, fields, file_field, filename, content_type, file_bytes, candidate_owner=None):
            captured.append({
                "path": path,
                "fields": dict(fields),
                "filename": filename,
                "content_type": content_type,
                "size": len(file_bytes),
            })
            return {"asset_id": 77}

        client._request_multipart = fake_multipart  # type: ignore[method-assign]
        hl = {
            "version": 1,
            "image_width": 32,
            "image_height": 32,
            "items": [
                {
                    "keyword": "装配",
                    "kind": "positive",
                    "score_delta": 60,
                    "label": "+60",
                    "source_text": "装配经验",
                    "x": 0.1,
                    "y": 0.2,
                    "w": 0.2,
                    "h": 0.05,
                }
            ],
        }
        res = client.upload_resume_asset(
            "cand-001",
            (_synthetic_bgra(32, 32), 32, 32),
            candidate_record_id=12,
            resume_highlights=hl,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(len(captured), 1)
        fields = captured[0]["fields"]
        self.assertEqual(fields["asset_purpose"], "talent_archive")
        self.assertEqual(fields["retention_days"], "0")
        self.assertEqual(json.loads(fields["resume_highlights"]), hl)
        self.assertEqual(captured[0]["content_type"], "image/webp")
        self.assertEqual(captured[0]["filename"], "resume.webp")

    def test_local_cache_and_ipc_greeting_records_expose_resume_image_and_highlights(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            "os.environ", {"BOSS_HOSTING_DESKTOP_STATE_DIR": tmp, "BOSS_HOSTING_REPLY_STATE_DIR": tmp}
        ):
            root = Path(tmp)
            db_path = root / "ledger.sqlite3"
            rules = _sample_hr_rules(root)
            provider = config_provider.LocalDesktopConfigProvider(
                configs_root=root / "configs",
                settings_file=root / "settings.json",
                secrets_store=secrets_dpapi.SecretsStore(root / "secrets.dpapi", in_memory=True),
            )
            plat = platform_client.PlatformClient(in_memory=True)
            plat._user = {"id": 42, "username": "demo_hr", "role": "recruiter"}
            plat._access_token = "tok_demo"
            plat._base_url = "https://platform.example.invalid/platform"
            server = SidecarServer(
                bearer_token="a" * 64,
                provider=provider,
                platform_client=plat,
                db_path=db_path,
                reply_db_path=root / "reply.sqlite3",
                auto_start_monitor=False,
            )
            server.boss.read_bound_native_account_id = lambda: "boss-acc-1"
            server.boss.read_current_native_account_id = lambda: "boss-acc-1"
            owner = server._business_record_access()[2]

            # Record one candidate with cached WebP + highlights through ElectronGreetingLoop helpers
            loop = egl.ElectronGreetingLoop.__new__(egl.ElectronGreetingLoop)
            loop.db_path = db_path
            loop._run_id = "run-hl-1"
            loop.namespace = "ns-hl"
            loop.rules = rules
            loop.boss = server.boss
            loop.boss_job_title = "测试装配工"
            loop.position = "测试装配工"
            loop._config_lock = __import__("threading").RLock()
            loop._clock = lambda: __import__("datetime").datetime(2026, 12, 18, 17, 35, 0)
            loop._emit_log = Mock()
            loop._verified_outcome_identity = None
            loop.config = egl.LoopConfig(
                profile_path=str(root / "job_rule.md"),
                greeting_record_owner=lambda _acc: owner,
            )
            loop._read_display_name_account = lambda: "boss-acc-1"
            loop._current_display_info = lambda: ("primary", "主屏")
            with contextlib.closing(ledger.connect(db_path)) as db:
                db.execute(
                    "INSERT INTO runs(run_id, started_at, deadline_at, target, profile_path, profile_hash, min_score, candidate_namespace, evaluation_mode, rule_snapshot, admission_build_id) VALUES (?, ?, '', 10, '', '', 60, 'ns-hl', 'resume', '{}', ?)",
                    ("run-hl-1", "2026-12-18T09:35:00+00:00", run_admission.BUILD_ID),
                )
                db.commit()

            frame = (_synthetic_bgra(64, 48), 64, 48)
            img_path = loop._cache_resume_capture_image("cand-hl-1", frame)
            self.assertTrue(Path(img_path).is_file())
            self.assertTrue(img_path.endswith(".webp"))
            hl = {
                "version": 1,
                "image_width": 64,
                "image_height": 48,
                "items": [{
                    "keyword": "装配",
                    "kind": "positive",
                    "score_delta": 60,
                    "label": "+60",
                    "source_text": "装配普工",
                    "x": 0.1,
                    "y": 0.2,
                    "w": 0.15,
                    "h": 0.08,
                }],
            }
            loop._ledger_record_candidate(
                "cand-hl-1",
                status="sent",
                electronic_opened=True,
                reason="hr_job|button_flipped_to:继续沟通",
                score_detail={"score": 60, "hits": [{"word": "装配"}], "negative_hits": []},
                duration_seconds=8.5,
                resume_image_path=img_path,
                resume_highlights=hl,
            )

            res = server._rpc_run_greeting_records({"scope": "all"})
            self.assertTrue(res["ok"])
            self.assertEqual(len(res["items"]), 1)
            item = res["items"][0]
            self.assertEqual(item["resume_image_path"], img_path)
            self.assertEqual(item["resume_highlights"], hl)
            filtered = hr_job.evaluate_card_list_filters(["期望 10-12K"], {
                "expected_salary_min": 5, "expected_salary_max": 8,
            })
            loop._ledger_record_candidate(
                "cand-filter", status="skipped", reason=filtered["reason"],
                filter_detail=filtered["detail_zh"], duration_seconds=0.0,
            )
            records = server._rpc_run_greeting_records({"scope": "all"})["items"]
            self.assertIn(filtered["detail_zh"], [r["reason_zh"] for r in records])
            server.stop_retry_flush_worker()


class TestZeroScoreSkipRootCauseAndInvariants(unittest.TestCase):
    def test_zero_positive_hit_electronic_resume_never_produces_eligible_reason(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rules = _sample_hr_rules(Path(tmp), grouped=False)
            # Electronic resume with 0 positive keyword hits (exact Zou scenario)
            res = hr_job.assessment(
                rules,
                {"keyword_text": "示例候选人 32岁 初中 曾在纺织厂做包装搬运工作三年", "read_complete": True},
            )
            self.assertFalse(res["eligible"])
            self.assertEqual(res["score"], 0)
            self.assertEqual(res["hits"], [])
            self.assertEqual(res["trigger"], "hr_job_positive_miss")

            loop = egl.ElectronGreetingLoop.__new__(egl.ElectronGreetingLoop)
            loop.rules = rules
            loop._monotonic = lambda: 10.0
            loop._clock = lambda: __import__("datetime").datetime(2026, 12, 18, 17, 32, 26)
            decision, reason, detail = loop._score_and_ai_review(
                card_text="示例候选人 32岁 普工",
                ocr_text="示例候选人 32岁 初中 曾在纺织厂做包装搬运工作三年",
                summary=egl.LoopSummary(
                    run_id="run-zou-test",
                    position="测试装配工",
                    state="running",
                    stop_reason="",
                    target=10,
                    dry_run=False,
                ),
            )
            self.assertEqual(decision, "skipped")
            self.assertEqual(reason, "hr_job_positive_miss")
            self.assertEqual(detail["score"], 0)

            reason_with_cw = f"{reason}|coworker_pass=同事上次沟通于 2026-12-02 12:20（16 天前，超过 4 天放行）"
            zh = egl.format_decision_reason_zh(reason_with_cw, "skipped", score_detail=detail)
            self.assertNotIn("符合要求", zh)
            self.assertNotIn("分值达标", zh)
            self.assertIn("未命中正向词库", zh)
            self.assertIn("超过 4 天放行", zh)

    def test_grouped_incomplete_preserves_nonzero_score_and_explains_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rules = _sample_hr_rules(Path(tmp), grouped=True)
            # Hits group A (装配) -> score 60, but misses group B (质检/品控) -> positive_eligible=False
            res = hr_job.assessment(
                rules,
                {"keyword_text": "示例候选人 28岁 有装配经验三年", "read_complete": True},
            )
            self.assertFalse(res["eligible"])
            self.assertEqual(res["score"], 60)
            self.assertEqual(res["trigger"], "hr_job_group_incomplete")
            zh = egl.format_decision_reason_zh(res["trigger"], "skipped", score_detail=res)
            self.assertNotIn("符合要求", zh)
            self.assertNotIn("分值达标", zh)
            self.assertIn("分组", zh)

    def test_non_sent_status_invariant_blocks_contradictory_legacy_hr_job_reason(self) -> None:
        legacy_reason = "hr_job|coworker_pass=同事上次沟通于 2026-12-02 12:20（16 天前，超过 4 天放行）"
        for bad_status in ("skipped", "review", "unknown", "not-sent", "failed"):
            zh = egl.format_decision_reason_zh(legacy_reason, bad_status, score_detail={"score": 0, "hits": []})
            self.assertNotIn("符合要求", zh, f"status={bad_status} produced contradictory text: {zh}")
            self.assertNotIn("分值达标", zh, f"status={bad_status} produced contradictory text: {zh}")

        # Sent status with positive confirmation keeps positive message
        sent_zh = egl.format_decision_reason_zh("hr_job|button_flipped_to:继续沟通", "sent")
        self.assertIn("已确认打招呼成功", sent_zh)

    def test_greeting_records_repairs_legacy_contradictory_skipped_row_on_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            "os.environ", {"BOSS_HOSTING_DESKTOP_STATE_DIR": tmp, "BOSS_HOSTING_REPLY_STATE_DIR": tmp}
        ):
            root = Path(tmp)
            db_path = root / "ledger.sqlite3"
            plat = platform_client.PlatformClient(in_memory=True)
            plat._user = {"id": 42, "username": "demo_hr", "role": "recruiter"}
            plat._access_token = "tok_demo"
            plat._base_url = "https://platform.example.invalid/platform"
            server = SidecarServer(
                bearer_token="b" * 64,
                platform_client=plat,
                db_path=db_path,
                reply_db_path=root / "reply.sqlite3",
                auto_start_monitor=False,
            )
            server.boss.read_bound_native_account_id = lambda: "boss-acc-1"
            server.boss.read_current_native_account_id = lambda: "boss-acc-1"
            owner = server._business_record_access()[2]
            digest = hashlib.sha256(b"run-old\x00cand-old").hexdigest()
            with contextlib.closing(ledger.connect(db_path)) as db:
                db.execute(
                    "INSERT INTO runs(run_id, started_at, deadline_at, target, profile_path, profile_hash, min_score, candidate_namespace, evaluation_mode, rule_snapshot, admission_build_id) VALUES (?, ?, '', 10, '', '', 60, 'ns', 'resume', '{}', ?)",
                    ("run-old", "2026-12-18T09:30:00+00:00", run_admission.BUILD_ID),
                )
                db.execute(
                    """CREATE TABLE IF NOT EXISTS assessments (
                        run_id TEXT NOT NULL, candidate_hash TEXT NOT NULL, candidate_name TEXT NOT NULL,
                        started_at TEXT NOT NULL, ended_at TEXT NOT NULL, electronic_score INTEGER,
                        electronic_evidence TEXT, overall_score INTEGER NOT NULL DEFAULT 0,
                        hard_requirements TEXT NOT NULL DEFAULT '', decision TEXT NOT NULL,
                        pros TEXT NOT NULL DEFAULT '', cons TEXT NOT NULL DEFAULT '',
                        electronic_enabled INTEGER NOT NULL DEFAULT 1, send_status TEXT NOT NULL,
                        updated_at TEXT NOT NULL, assessed_at TEXT, PRIMARY KEY(run_id, candidate_hash)
                    )"""
                )
                ev = json.dumps({
                    "candidate_id": "cand-old",
                    "candidate_name": "测试候选人",
                    "decision": "skipped",
                    "score": 0,
                    "hits": [],
                    "negative_hits": [],
                    "reason_code": "hr_job|coworker_pass=同事上次沟通于 2026-12-02 12:20（16 天前，超过 4 天放行）",
                    "reason_zh": "命中电子简历正向词库且分值达标，符合要求（同事上次沟通于 2026-12-02 12:20（16 天前，超过 4 天放行））",
                }, ensure_ascii=False)
                db.execute(
                    "INSERT INTO assessments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)",
                    (
                        "run-old", digest, "测试候选人", "2026-12-18T09:32:26+00:00", "2026-12-18T09:32:26+00:00",
                        0, ev, 0, "hr_job|coworker_pass=...", "skipped", "",
                        "命中电子简历正向词库且分值达标，符合要求（同事上次沟通于 2026-12-02 12:20（16 天前，超过 4 天放行））",
                        "skipped", "2026-12-18T09:32:26+00:00", "2026-12-18T09:32:26+00:00",
                    ),
                )
                db.execute("INSERT INTO greeting_record_owners VALUES (?, ?, ?)", ("run-old", digest, owner))
                db.commit()

            res = server._rpc_run_greeting_records({"scope": "all"})
            self.assertEqual(len(res["items"]), 1)
            row = res["items"][0]
            self.assertEqual(row["decision"], "skipped")
            self.assertEqual(row["score"], 0)
            self.assertNotIn("符合要求", row["reason_zh"])
            self.assertNotIn("分值达标", row["reason_zh"])
            self.assertIn("未命中正向词库", row["reason_zh"])
            server.stop_retry_flush_worker()


class TestRealCloudLexiconVersion(unittest.TestCase):
    def test_extract_wordbook_version_prefers_real_cloud_label_over_numeric_v2(self) -> None:
        pub, label = platform_client._extract_wordbook_version_meta({
            "published_version": 2,
            "version_label": "v1.1@示例",
        })
        self.assertEqual(pub, 2)
        self.assertEqual(label, "v1.1")

        _, label_active = platform_client._extract_wordbook_version_meta({
            "published_version": 2,
            "active_version": "1.0",
        })
        self.assertEqual(label_active, "v1.0")

        # Missing version fields return empty string instead of fabricating v2
        _, label_empty = platform_client._extract_wordbook_version_meta({})
        self.assertEqual(label_empty, "")

    def test_fetch_effective_wordbook_display_label_uses_real_version_label(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            client = platform_client.PlatformClient("https://platform.example.invalid/platform", in_memory=True)
            client._access_token = "tok_demo"
            client._user = {"id": 1, "username": "demo", "role": "recruiter"}
            client._request_json = Mock(return_value={
                "items": [{
                    "wordbook_id": 84,
                    "job_id": 266,
                    "title": "数控工词库",
                    "company_name": "示例制造",
                    "job_title": "数控工",
                    "effective_source": "team_published",
                    "published_version": 2,
                    "version_label": "v1.1@示例",
                    "published_markdown": (
                        "# 数控工\n## 一、列表卡片\n### 1. 初筛词库\n普工\n### 2. 否决词库\n经理\n"
                        "## 二、电子简历\n### 1. 初筛词库\n普工\n### 2. 减分词库\n餐饮\n"
                        "## 三、其他配置\n- 单简历查看时间（为期望平均值）：10 秒\n- 查看十人后休息：5 秒\n"
                        "- 同事几天以上可打招呼：4 天\n- 三句招呼（关闭为单句）：关\n- AI优缺点判断：关\n"
                    ),
                }],
            })
            wb = client.fetch_effective_wordbook_markdown(job_id=266, cache_dir=root / "wb")
            self.assertEqual(wb["version_label"], "v1.1")
            self.assertEqual(wb["active_version"], "v1.1")
            self.assertIn("v1.1", wb["display_label"])
            self.assertNotIn("v2", wb["display_label"])


class TestSelfCheckOrderAndFetchTimingBaseline(unittest.TestCase):
    def test_self_check_order_events_boss_window_and_persisted_moving_average(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "ledger.sqlite3"
            provider = config_provider.LocalDesktopConfigProvider(
                configs_root=root / "configs",
                settings_file=root / "settings.json",
                secrets_store=secrets_dpapi.SecretsStore(root / "secrets.dpapi", in_memory=True),
            )
            plat = platform_client.PlatformClient(in_memory=True)
            plat._user = {"id": 101, "username": "recruiter_demo", "role": "recruiter"}
            plat._access_token = "tok_synthetic"
            plat._base_url = "https://platform.example.invalid/platform"
            plat._ai_profile = {"configured": True, "provider": "deepseek", "model": "deepseek-chat"}
            plat.get_selector_catalog = Mock(return_value={"items": [], "company_count": 3, "job_count": 12})

            server = SidecarServer(
                bearer_token="d" * 64,
                provider=provider,
                platform_client=plat,
                db_path=db_path,
                reply_db_path=root / "reply.sqlite3",
                error_reporter=error_reporter.ErrorReporter(queue_path=root / "err.json"),
                auto_start_monitor=False,
            )
            server.boss.self_check = Mock(return_value={
                "state": "workbench_ready",
                "healthy": True,
                "main_process_count": 1,
                "document_count": 2,
                "blocking_issues": [],
                "screenshot_check": {"ok": True},
                "monitors": [{"index": 0, "is_primary": True, "width": 1920, "height": 1080}],
                "window": {"hwnd": 0x12345, "x": 100, "y": 50, "width": 1400, "height": 900},
            })
            server.anomaly_monitor.clear_if_resolved = Mock(return_value={"active_alert": None})
            server.boss.fetch_published_jobs = Mock(return_value={
                "ok": True,
                "code": "ok",
                # Exclude the synthetic fetch from the manual-fetch samples asserted below.
                "source": "mock",
                "sources": ["job_management"],
                "account_label": "测试账号",
                "jobs": [{
                    "boss_job_id": "bj-99",
                    "title": "装配普工",
                    "raw_title": "装配普工",
                    "status": "active",
                    "status_label": "开放中",
                }],
            })

            events: list[tuple[str, dict]] = []
            orig_emit = server.emit_event

            def _cap(method, params):
                events.append((method, json.loads(json.dumps(params, ensure_ascii=False))))
                return orig_emit(method, params)

            with patch.object(server, "emit_event", side_effect=_cap):
                report = server._rpc_system_self_check({
                    "include_screenshot": True,
                    "fetch_jobs": True,
                    "sync_performance": False,
                    "check_updates": False,
                })

            expected_order = [
                "bootstrap_self_check",
                "boss_proc",
                "boss_login",
                "uia3",
                "screenshot",
                "anomaly",
                "secondary_display",
                "config",
                "cloud_jobs",
                "boss_published_jobs",
            ]
            self.assertEqual([it["id"] for it in report["check_items"]], expected_order)
            self.assertEqual(
                [it["key"] for it in report["items"]],
                [k for k in expected_order if k != "anomaly"],
            )
            self.assertEqual(report["cloud_jobs_count"], 12)
            self.assertEqual(report["boss_window"]["hwnd"], 0x12345)
            self.assertEqual(report["boss_window"]["rect"], [100, 50, 1500, 950])

            progress_events = [p for m, p in events if m == "event.self_check_progress"]
            self.assertGreaterEqual(len(progress_events), 10)
            self.assertEqual(progress_events[0]["suggested_step_animation_ms"], 500)
            self.assertTrue(all(it["status"] == "pending" for it in progress_events[0]["items"]))

            fetch_events = [p for m, p in events if m == "event.boss_jobs_fetch_state"]
            self.assertEqual(fetch_events[0]["phase"], "started")
            self.assertEqual(fetch_events[-1]["phase"], "finished")
            self.assertTrue(fetch_events[0]["active"])
            self.assertFalse(fetch_events[-1]["active"])
            self.assertTrue(any((e.get("boss_window") or {}).get("hwnd") == 0x12345 for e in fetch_events))
            self.assertIn("recommended_duration_ms", fetch_events[0]["timing_baseline"])
            steps = [e for e in fetch_events if e["phase"] == "progress"]
            self.assertTrue(0 < steps[0]["progress"] <= 0.05)
            self.assertEqual([e["progress"] for e in steps], sorted(e["progress"] for e in steps))
            self.assertTrue(all(0 <= e["progress"] < 1 for e in steps))
            self.assertTrue(all(e["progress"] < 0.5 for e in steps if e["stage_label"] == "读取岗位"))
            self.assertGreaterEqual(steps[-1]["progress"], 0.9)
            self.assertTrue(report["ok"], report["check_items"])
            self.assertEqual(server._self_check_durations_ms, [fetch_events[-1]["duration_ms"]])

            # A failed startup check must not animate to success or skew future estimates.
            events.clear()
            server.boss.fetch_published_jobs.return_value = {"ok": False, "jobs": [], "source": "mock"}
            def ready():
                self.assertFalse(any(m == "event.boss_jobs_fetch_state" for m, _ in events))
                return True
            with patch.object(server, "emit_event", side_effect=_cap), \
                    patch.object(server, "_wait_startup_workbench", side_effect=ready) as wait:
                failed = server._rpc_system_self_check({"startup": True, "check_updates": False})
            wait.assert_called_once()
            self.assertFalse(failed["ok"])
            self.assertFalse(server._rpc_system_self_check_status({})["ok"])
            self.assertFalse([p for m, p in events if m == "event.boss_jobs_fetch_state"][-1]["ok"])
            self.assertEqual(server._self_check_durations_ms, [fetch_events[-1]["duration_ms"]])

            # Verify moving-average timing persistence across restarts
            stats1 = server._record_fetch_jobs_timing(3200, ok=True)
            stats2 = server._record_fetch_jobs_timing(4800, ok=True)
            stats3 = server._record_fetch_jobs_timing(4000, ok=True)
            self.assertEqual(stats1["sample_count"], 1)
            self.assertEqual(stats2["sample_count"], 2)
            self.assertEqual(stats3["sample_count"], 3)
            self.assertEqual(stats3["avg_ms"], 4000)
            self.assertEqual(stats3["median_ms"], 4000)
            self.assertEqual(stats3["recommended_duration_ms"], 4133)

            server2 = SidecarServer(
                bearer_token="e" * 64,
                provider=provider,
                platform_client=plat,
                db_path=db_path,
                reply_db_path=root / "reply.sqlite3",
                auto_start_monitor=False,
            )
            reloaded = server2._fetch_jobs_timing_stats()
            self.assertEqual(server2._self_check_durations_ms, [fetch_events[-1]["duration_ms"]])
            self.assertEqual(reloaded["sample_count"], 3)
            self.assertEqual(reloaded["avg_ms"], 4000)
            server.stop_retry_flush_worker()
            server2.stop_retry_flush_worker()


if __name__ == "__main__":
    unittest.main()
