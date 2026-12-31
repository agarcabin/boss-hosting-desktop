"""Read-only UIA fixtures for a 175% main display and a 1280x720 100% secondary."""
from dataclasses import replace
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

from adapters import boss_electron as be


def node(x, y, width, height, *, kind=be.CT_DOCUMENT, pid=777):
    return NS(CurrentControlType=kind, CurrentProcessId=pid, CurrentIsOffscreen=True,
              CurrentBoundingRectangle=NS(left=x, top=y, right=x + width, bottom=y + height))


class DpiRecommendationDocuments(unittest.TestCase):
    def setUp(self):
        self.win = NS(hwnd=42, pid=777, is_visible=True, is_iconic=False, is_on_primary_monitor=False,
                      monitor_work=(2560, 0, 3840, 672), rect=(2548, -12, 3472, 684), dpi=96)
        self.docs = [
            be.DocumentInfo((1,), "file:///fixture/index.html#/main/webview", 42,
                            is_offscreen=True, element=node(2560, 0, 901, 674)),
            be.DocumentInfo((2,), "https://www.zhipin.com/web/client/recommend", 42,
                            is_offscreen=True, element=node(1464, 32, 900, 642)),
            be.DocumentInfo((3,), "https://www.zhipin.com/web/frame/recommend", 42,
                            is_offscreen=True, element=node(1533, 32, 1024, 642)),
        ]
        self.header = dict(found=True, current_job_title="合成岗位甲",
                           job_selector=node(1923, 50, 423, 37, kind=be.CT_GROUP))
        self.boss = be.BossElectronAdapter(backend=NS())
        self.boss._extract_live_recommend_header = Mock(return_value=self.header)

    def assert_unchanged(self, docs, *, win=None, dpi=168):
        original = [replace(doc) for doc in docs]
        result = self.boss._dpi_recommend_documents(win or self.win, docs, dpi)
        self.assertEqual(result, original)
        self.assertEqual(docs, original)

    def test_720p_mixed_dpi_returns_visible_copies_without_mutating_provider(self):
        original = [replace(doc) for doc in self.docs]
        result = self.boss._dpi_recommend_documents(self.win, self.docs, 168)
        self.assertEqual(result, [replace(doc, is_offscreen=False) for doc in original])
        self.assertEqual(self.docs, original)
        self.assertTrue(all(doc.element.CurrentIsOffscreen for doc in result))
        self.assertEqual(self.boss.classify_documents(result), "workbench_ready")
        self.assertEqual(be.classify_document_layers(result).active_module, "recommend")
        self.boss._extract_live_recommend_header.assert_called_once_with(self.docs[2])

    def test_incomplete_or_unrelated_layers_never_count_as_a_recommendation_page(self):
        shell, host, frame = self.docs
        for docs in ([], [host, frame], [shell, frame], [shell, host],
                     [shell, replace(host, url="https://www.zhipin.com/web/client/chat"), frame],
                     [shell, host, replace(frame, url="https://www.zhipin.com/web/frame/c-resume")],
                     [shell, host, replace(frame, url="about:blank")]):
            with self.subTest(urls=[doc.url for doc in docs]):
                self.assert_unchanged(docs)

    def test_login_or_verification_cannot_be_overridden_by_hidden_recommendation(self):
        for url in ("file:///fixture/index.html#/login", "https://www.zhipin.com/web/user/passport",
                    "https://www.zhipin.com/web/user/safe/verify"):
            for hidden in (False, True):
                with self.subTest(url=url, hidden=hidden):
                    extra = replace(self.docs[0], url=url, runtime_id=(4,), is_offscreen=hidden)
                    self.assert_unchanged(self.docs + [extra])
                    self.assert_unchanged([extra, *self.docs[1:]])

    def test_foreign_process_or_source_handle_rejected(self):
        for index, doc in enumerate(self.docs):
            with self.subTest(layer=index):
                foreign = self.docs.copy()
                foreign[index] = replace(doc, source_hwnd=55)
                self.assert_unchanged(foreign)
                foreign[index] = replace(doc, element=NS(**{**vars(doc.element), "CurrentProcessId": 778}))
                self.assert_unchanged(foreign)

    def test_mixed_visibility_and_ambiguous_document_identity_never_override_provider(self):
        shell, host, frame = self.docs
        for changes in (dict(is_offscreen=False), dict(runtime_id=shell.runtime_id),
                        dict(runtime_id=()), dict(element=None),
                        dict(element=node(1533, 32, 1024, 642, kind=be.CT_GROUP))):
            with self.subTest(changes=changes):
                self.assert_unchanged([shell, host, replace(frame, **changes)])
        self.boss._extract_live_recommend_header.assert_not_called()

    def test_misaligned_shell_host_or_frame_is_not_repaired(self):
        for i, element in enumerate((node(50, 0, 901, 674), node(250, 32, 900, 642), node(80, 32, 1024, 642))):
            with self.subTest(layer=i):
                docs = self.docs.copy()
                docs[i] = replace(docs[i], element=element)
                self.assert_unchanged(docs)

    def test_missing_title_or_misplaced_selector_is_not_evidence(self):
        for changes in (dict(current_job_title="  "), dict(job_selector=None),
                        dict(job_selector=node(1923, 50, 423, 37, kind=be.CT_TEXT)),
                        dict(job_selector=node(1923, 480, 423, 37, kind=be.CT_GROUP)),
                        dict(job_selector=node(1923, 50, 423, 37, kind=be.CT_GROUP, pid=778))):
            with self.subTest(changes=changes):
                self.boss._extract_live_recommend_header.return_value = {**self.header, **changes}
                self.assert_unchanged(self.docs)
        self.boss._extract_live_recommend_header.side_effect = RuntimeError("stale UIA provider")
        self.assert_unchanged(self.docs)

    def test_recovery_requires_visible_mixed_dpi_secondary(self):
        for changes in (dict(is_visible=False), dict(is_iconic=True), dict(is_on_primary_monitor=True),
                        dict(rect=(2548, -12, 3472, 430)), dict(rect=(2750, -12, 3674, 684))):
            with self.subTest(changes=changes):
                self.assert_unchanged(self.docs, win=NS(**{**vars(self.win), **changes}))
        self.assert_unchanged(self.docs, dpi=96)
        self.assert_unchanged(self.docs, dpi=0)
