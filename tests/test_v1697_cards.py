"""Offline UIA card snapshots. No UI automation backend or platform client."""
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from adapters import boss_electron as be
from electron_greeting_loop import ElectronGreetingLoop, _card_visit_key


def node(kind, title="", *, aid="", hidden=False, children=()):
    return NS(CurrentControlType=kind, CurrentName=title, CurrentAutomationId=aid,
              CurrentIsOffscreen=hidden, raw_children=children,
              CachedControlType=kind, CachedAutomationId=aid, CachedIsOffscreen=hidden,
              GetCachedPropertyValue=lambda _: "")


def group(i, *, hidden=False, native=True):
    return node(be.CT_GROUP, aid=f"geekId={10000+i}" if native else "", hidden=hidden, children=[
        node(be.CT_IMAGE), node(be.CT_BUTTON, "打招呼"), node(be.CT_TEXT, f"示例{i}"),
        node(be.CT_TEXT, "21岁")])


class Index:
    def recommend_row_index(self, root):
        return self.index


class CardTests(TestCase):
    def setUp(self):
        self.metrics = self.enterContext(patch("uia_metrics.record"))
        self.backend = Index()
        self.adapter = be.BossElectronAdapter(backend=self.backend)
        self.adapter.read_bound_native_account_id = Mock(return_value="example")
        self.loop = ElectronGreetingLoop.__new__(ElectronGreetingLoop)
        self.loop.boss = self.adapter
        self.loop.config = NS(quota_store=None)
        self.prepare(14, 140)

    def prepare(self, visible, total, native=True):
        self.groups = [group(i, hidden=i >= visible, native=native) for i in range(total)]
        self.rows = [node(be.CT_LIST_ITEM, children=self.groups[i:i+2]) for i in range(0, total, 2)]
        self.backend.index = [(row, [(not g.CurrentIsOffscreen,
                                      be._unique_geek_id([g.CurrentAutomationId])) for g in row.raw_children])
                              for row in self.rows]
        self.listing = node(be.CT_LIST, children=self.rows)
        self.root = node(be.CT_DOCUMENT, children=[node(be.CT_GROUP, aid="recommend-list", children=[self.listing])])
        self.adapter.bound_layers = NS(recommend_frame=self.root)

    def test_only_visible_cards_deep_read_with_or_without_ids(self):
        for native in (True, False):
            self.prepare(13, 140, native)
            with patch.object(be, "iter_raw_descendants", wraps=be.iter_raw_descendants) as walk:
                cards = self.loop._scan_greeting_batch(set())
                self.assertIsInstance(cards, be.VisibleRecommendCards)
                self.assertEqual((len(cards), walk.call_count), (13, 13))
            fields = self.metrics.call_args.kwargs
            self.assertEqual((fields["mounted"], fields["visible"], fields["scanned"]), (140, 13, 13))
            self.assertEqual([(c.row_index, c.card_index) for c in cards], [(i//2, i%2) for i in range(13)])
            self.assertEqual([c.to_summary() for c in cards], [c.to_summary() for c in self.loop._scan_greeting_cards()[:13]])

    def test_seen_visible_cards_do_not_end_or_skip_loaded_tail(self):
        visible = self.loop._scan_greeting_batch(set())
        cards = self.loop._scan_greeting_batch({_card_visit_key(c) for c in visible})
        self.assertEqual(len(cards), 140)
        self.assertTrue(cards[-1].is_offscreen)
        self.assertEqual(cards[-1].native_geek_id, "10139")
        self.prepare(0, 12)
        self.assertEqual(len(self.loop._scan_greeting_batch(set())), 12)

    def test_pending_receipts_require_complete_list(self):
        store = self.loop.config.quota_store = Mock()
        store.pending_candidates.return_value = ({"receipt"}, 0)
        self.loop._quota_context = lambda: (store, "example", "job")
        self.assertEqual(len(self.loop._scan_greeting_batch(set())), 140)

    def test_native_unique_single_group_relocation_even_when_scrolled(self):
        target = self.loop._scan_greeting_cards()[-1]
        with patch.object(be, "iter_raw_descendants", wraps=be.iter_raw_descendants) as walk:
            cards = self.loop._scan_greeting_cards(relocate=target)
            self.assertEqual(walk.call_count, 1)
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0].native_geek_id, target.native_geek_id)
        self.assertTrue(cards[0].is_offscreen)
        self.assertEqual(cards[0].card_index, 1)

    def test_duplicate_or_unknown_identity_falls_back(self):
        target = self.loop._scan_greeting_cards()[0]
        self.groups[-1].CurrentAutomationId = self.groups[0].CurrentAutomationId
        self.backend.index[-1][1][-1] = (False, target.native_geek_id)
        result = self.loop._scan_greeting_cards(relocate=target)
        self.assertEqual(sum(c.native_geek_id == target.native_geek_id for c in result), 2)
        self.assertEqual(self.metrics.call_args.kwargs["fallback"], 1)
        self.backend.index[-1][1][-1] = (False, "")
        self.assertEqual(len(self.loop._scan_greeting_cards(relocate=target)), 140)

    def test_remount_and_unavailable_index_use_full_scan(self):
        target = self.loop._scan_greeting_cards()[0]
        self.groups[0].CurrentAutomationId = "geekId=another"
        result = self.loop._scan_greeting_cards(relocate=target)
        self.assertEqual(len(result), 140)
        self.assertFalse(any(c.native_geek_id == target.native_geek_id for c in result))
        self.backend.recommend_row_index = Mock(side_effect=RuntimeError("unsupported"))
        self.assertEqual(len(self.loop._scan_greeting_batch(set())), 140)
        self.assertEqual(self.metrics.call_args.kwargs["fallback"], 1)

    def test_account_change_discards_read(self):
        self.adapter.read_bound_native_account_id.side_effect = ["example", "new"]
        self.assertEqual(self.loop._scan_greeting_batch(set()), [])

    def test_text_key_requires_global_unique_token_and_all_original_facts(self):
        self.prepare(14, 140, native=False)
        self.groups[0].raw_children[2].CurrentName = "测试甲"
        target = self.loop._scan_greeting_batch(set())[0]
        self.backend.unique_recommend_text = Mock(return_value=True)
        with patch.object(be, "iter_raw_descendants", wraps=be.iter_raw_descendants) as walk:
            got = self.loop._scan_greeting_cards(relocate=target)
            self.assertEqual(len(got), 1)
            self.assertEqual(walk.call_count, 1)
        self.backend.unique_recommend_text.assert_called_once_with(self.root, "测试甲")
        self.groups[0].raw_children[3].CurrentName = "不同条件"
        self.assertEqual(len(self.loop._scan_greeting_cards(relocate=target)), 140)
        self.groups[0].raw_children[3].CurrentName = "21岁"
        self.groups[-1].raw_children[2].CurrentName = "测试甲"
        self.backend.unique_recommend_text.return_value = False
        got = self.loop._scan_greeting_cards(relocate=target)
        self.assertEqual(sum(_card_visit_key(c) == _card_visit_key(target) for c in got), 2)

    def test_real_uniqueness_probe_requires_one_matching_text(self):
        backend = be.Win32BossBackend()
        backend._get_uia = Mock()
        root = Mock()
        for n, text, expected in ((0, "", False), (1, "其他", False), (1, "测试甲", True), (2, "测试甲", False)):
            root.FindAllBuildCache.return_value = NS(Length=n, GetElement=lambda i: NS(CachedName=text))
            self.assertEqual(backend.unique_recommend_text(root, "测试甲"), expected)

    def test_real_index_requests_row_children_only(self):
        backend = be.Win32BossBackend()
        backend._get_uia = Mock()
        root = Mock()
        listing = root.FindFirst.return_value.FindFirst.return_value
        self.prepare(1, 2)
        for row in self.rows:
            row.GetCachedChildren = lambda: NS(Length=2, GetElement=self.groups.__getitem__)
        listing.FindAllBuildCache.return_value = NS(Length=1, GetElement=self.rows.__getitem__)
        self.assertEqual(backend.recommend_row_index(root), self.backend.index)
        request = listing.FindAllBuildCache.call_args.args[2]
        self.assertEqual(request.TreeScope, 3)
        self.assertEqual(listing.FindAllBuildCache.call_args.args[0], 2)
