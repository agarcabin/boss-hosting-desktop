"""beta.12 regression: BOSS conversation rows expose name + job title as leaf Groups.

The real client renders each conversation row as ``ListItem(50007)`` containing
an unread-badge Group, a header Group whose candidate-name and applied-job-title
children are *leaf Groups* (no children), and a preview Group. The beta.11 parser
only treated ``Text`` nodes as positioned header labels, so it mistook the unread
number for the candidate and then collected both the name Group and the title
Group as ``semantic_titles`` (title_conflict -> missing_job_title -> manual).

All fixtures are synthetic: masked/fictional candidate names and fictional job
titles only, never real candidate data.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from adapters import boss_electron as be
import anomaly_monitor as am
import electron_auto_reply as ear

from test_beta5_coworker_display_reply_force import (
    _FakePlatformForReply,
    _MockUiaNode as Node,
    _MockWalker as Walker,
    _make_test_provider,
)
from test_beta11_auto_reply_identity import _IdentityReplyBoss, diagnostics_from


def text_node(label: str, *, x: int, y: int, width: int = 80, height: int = 18) -> Node:
    return Node(be.CT_TEXT, name=label, bounds={"x": x, "y": y, "width": width, "height": height})


def leaf_group(label: str, *, x: int, y: int, width: int = 80, height: int = 38) -> Node:
    """A named Group with NO children: the real shape of BOSS name/title labels."""
    return Node(be.CT_GROUP, name=label, bounds={"x": x, "y": y, "width": width, "height": height})


def conversation_row(
    y: int,
    name: str,
    title: str,
    *,
    preview: str = "请问还招人吗？",
    clock: str = "昨天",
    unread: str = "2",
    extra_titles: tuple[str, ...] = (),
) -> Node:
    """Synthetic BOSS row matching the UIA structure measured on the real client."""
    header_children: list[Node] = [
        text_node(clock, x=1000, y=y, width=40),
        leaf_group(name, x=255, y=y, width=78),
        leaf_group(title, x=343, y=y, width=340),
    ]
    for index, extra in enumerate(extra_titles):
        header_children.append(
            leaf_group(extra, x=343 + 360 * (index + 1), y=y, width=160)
        )
    badge = Node(
        be.CT_GROUP,
        bounds={"x": 208, "y": y + 10, "width": 18, "height": 18},
        children=[text_node(unread, x=208, y=y + 10, width=14, height=14)],
    )
    header = Node(
        be.CT_GROUP,
        bounds={"x": 208, "y": y, "width": 832, "height": 38},
        children=header_children,
    )
    preview_group = Node(
        be.CT_GROUP,
        bounds={"x": 208, "y": y + 40, "width": 700, "height": 20},
        children=[text_node(preview, x=255, y=y + 40, width=500)],
    )
    return Node(
        be.CT_LIST_ITEM,
        bounds={"x": 208, "y": y, "width": 832, "height": 70},
        children=[badge, header, preview_group],
    )


def build_doc(rows: list[Node]) -> tuple[Node, Walker]:
    walker = Walker()
    doc = walker.link(
        Node(
            be.CT_DOCUMENT,
            bounds={"x": 0, "y": 0, "width": 1084, "height": 867},
            children=[Node(be.CT_LIST, bounds={"x": 0, "y": 0, "width": 1084, "height": 867}, children=rows)],
        )
    )
    return doc, walker


def extract(rows: list[Node], **kwargs) -> list[dict]:
    doc, walker = build_doc(rows)
    return be.extract_chat_conversations(doc, walker=walker, **kwargs)


class StructuredChatHeaderTests(unittest.TestCase):
    def test_leaf_group_name_and_known_title_with_plus_and_digits(self):
        title = "年底结清+短期工+白班计时6K"
        rows = extract([conversation_row(349, "陈**", title)], known_job_titles=(title,))
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["candidate_name"], "陈**")
        self.assertEqual(row["job_title"], title)
        self.assertEqual(row["preview"], "请问还招人吗？")
        self.assertEqual(row["date"], "昨天")
        self.assertEqual(row["unread_count"], 2)
        self.assertTrue(row["is_unread"])
        self.assertFalse(row["title_conflict"])
        self.assertEqual(row["chat_diagnostics"]["title_source"], "known_job_title")
        self.assertEqual(row["chat_diagnostics"]["title_candidates"], [title])
        self.assertEqual(row["chat_diagnostics"]["text_source"], "positioned_header")
        self.assertEqual(row["identity_source"], "composite")

    def test_unknown_title_falls_back_to_group_right_of_name(self):
        title = "年底结清+短期工+白班计时6K"
        rows = extract([conversation_row(349, "陈**", title)])
        self.assertEqual(rows[0]["job_title"], title)
        self.assertFalse(rows[0]["title_conflict"])
        self.assertEqual(rows[0]["chat_diagnostics"]["title_source"], "row_header_group")
        self.assertEqual(rows[0]["chat_diagnostics"]["title_candidates"], [title])

    def test_unread_badge_name_is_never_a_title_candidate(self):
        rows = extract([conversation_row(349, "陈**", "装配检验员")])
        row = rows[0]
        self.assertEqual(row["candidate_name"], "陈**")
        self.assertEqual(row["job_title"], "装配检验员")
        self.assertNotIn("陈**", row["chat_diagnostics"]["title_candidates"])
        self.assertNotIn("2", row["chat_diagnostics"]["title_candidates"])
        self.assertFalse(row["title_conflict"])

    def test_same_masked_name_rows_keep_distinct_identities_and_titles(self):
        rows = extract([
            conversation_row(349, "陈**", "装配检验员"),
            conversation_row(430, "陈**", "装配检验员"),
        ])
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["job_title"] for r in rows}, {"装配检验员"})
        self.assertFalse(any(r["title_conflict"] for r in rows))
        self.assertEqual(len({r["conversation_id"] for r in rows}), 2)
        self.assertEqual([r["identity_slot"] for r in rows], [1, 2])
        self.assertEqual({r["identity_source"] for r in rows}, {"composite_position"})
        self.assertFalse(any(r.get("identity_ambiguous") for r in rows))

    def test_three_header_groups_keep_real_conflict_and_log_both_titles(self):
        applied, source = "装配检验员", "设备维护岗"
        rows = extract([
            conversation_row(349, "王**", applied, extra_titles=(source,)),
        ])
        row = rows[0]
        self.assertEqual(row["job_title"], "")
        self.assertTrue(row["title_conflict"])
        self.assertEqual(row["chat_diagnostics"]["title_source"], "row_header_group_conflict")
        self.assertEqual(row["chat_diagnostics"]["title_candidates"], [applied, source])
        self.assertFalse(row.get("identity_ambiguous"))
        self.assertTrue(row["conversation_id"])

    def test_known_title_disambiguates_applied_job_among_two_groups(self):
        applied, source = "装配检验员", "设备维护岗"
        rows = extract(
            [conversation_row(349, "王**", applied, extra_titles=(source,))],
            known_job_titles=(applied,),
        )
        self.assertEqual(rows[0]["job_title"], applied)
        self.assertFalse(rows[0]["title_conflict"])
        self.assertEqual(rows[0]["chat_diagnostics"]["title_source"], "known_job_title")

    def test_legacy_timestamp_first_text_rows_are_unchanged(self):
        row = Node(
            be.CT_LIST_ITEM,
            bounds={"x": 60, "y": 100, "width": 300, "height": 60},
            children=[
                text_node("21:06", x=316, y=100),
                text_node("陈**", x=140, y=100),
                text_node("装配检验员", x=140, y=130),
                Node(be.CT_TEXT, class_name="unread-dot"),
            ],
        )
        rows = extract([row])
        self.assertEqual(rows[0]["candidate_name"], "陈**")
        self.assertEqual(rows[0]["job_title"], "装配检验员")
        self.assertEqual(rows[0]["chat_diagnostics"]["title_source"], "positioned_second_line")


class StructuredRowAutoReplyTests(unittest.TestCase):
    def _controller(self, boss: _IdentityReplyBoss, tmp: str, logs: list[str]):
        root = Path(tmp)
        platform = _FakePlatformForReply()
        controller = ear.ElectronAutoReplyController(
            boss_adapter=boss,
            anomaly_monitor=am.AnomalyMonitor(boss_adapter=boss),
            platform_client=platform,
            config_provider=_make_test_provider(root),
            reply_db_path=root / "reply.sqlite3",
            reply_prefs_root=root,
            on_log=lambda _lvl, msg: logs.append(msg),
            sleep_fn=lambda _s: None,
        )
        return controller, platform

    def test_structured_rows_reply_instead_of_manual_handoff(self):
        doc, walker = build_doc([
            conversation_row(349, "陈**", "装配检验员"),
            conversation_row(430, "陈**", "装配检验员"),
        ])
        rows = be.extract_chat_conversations(doc, walker=walker, known_job_titles=("装配检验员",))
        self.assertEqual([r["job_title"] for r in rows], ["装配检验员", "装配检验员"])
        with tempfile.TemporaryDirectory() as tmp:
            boss = _IdentityReplyBoss(rows)
            logs: list[str] = []
            controller, platform = self._controller(boss, tmp, logs)
            result = controller.process_unread_round(trigger="test_poll")
            self.assertEqual(result["replied_count"], 2, result)
            self.assertEqual(len(boss.sent_batches), 2)
            self.assertEqual({q["job_id"] for q in platform.kb_queries}, {223})
            row_logs = [d for d in diagnostics_from(logs) if d["stage"] == "conversation_row"]
            self.assertEqual(len(row_logs), 2)
            self.assertTrue(all(d["ok"] and d["title_state"] == "present" for d in row_logs))
            self.assertFalse(any(d["title_conflict"] for d in row_logs))
            self.assertNotIn("missing_job_title", json.dumps(diagnostics_from(logs)))


if __name__ == "__main__":
    unittest.main()
