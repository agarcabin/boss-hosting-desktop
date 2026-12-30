"""Regression tests for exchanged contact cards and ordinary chat bubbles. Synthetic UIA only."""
from types import SimpleNamespace
import unittest

from adapters import boss_electron as be
from electron_auto_reply import WECHAT_EXCHANGED_ACK_POOL, has_unacknowledged_wechat_exchange


def node(kind, x, y, w, h, text="", classes="", children=()):
    for left, right in zip(children, children[1:]):
        left.next_node = right
    return SimpleNamespace(
        CurrentControlType=kind, CurrentName=text, CurrentClassName=classes,
        CurrentAutomationId="", CurrentIsOffscreen=False,
        CurrentBoundingRectangle=SimpleNamespace(left=x, top=y, right=x + w, bottom=y + h),
        children=children, next_node=None,
    )


class Walker:
    def GetFirstChildElement(self, element):
        return element.children[0] if element.children else None

    def GetNextSiblingElement(self, element):
        return element.next_node


def synthetic_dialog(receipt, css="item-myself"):
    children = [
        node(be.CT_GROUP, 445, 340, 230, 50, "交换微信成功", "message-item item-friend exchange-card"),
        node(be.CT_GROUP, 717, 405, 250, 35, receipt, "message-item " + css),
    ]
    doc = node(be.CT_DOCUMENT, 0, 0, 1000, 1000, children=[
        node(be.CT_TEXT, 440, 45, 80, 25, "甲示例"),
        node(be.CT_TEXT, 440, 90, 80, 25, "31岁"),
        node(be.CT_TEXT, 440, 142, 80, 25, "工作经历"),
        node(be.CT_TEXT, 680, 142, 80, 25, "沟通职位："),
        node(be.CT_TEXT, 780, 142, 80, 25, "装配普工"),
        node(be.CT_LIST, 420, 200, 570, 540, classes="chat-message-list", children=children),
        node(be.CT_EDIT, 440, 810, 500, 100, classes="boss-chat-editor-input"),
        node(be.CT_BUTTON, 905, 920, 75, 32, "发送"),
    ])
    return be.extract_current_chat_dialog(doc, walker=Walker())


class ContactCardTests(unittest.TestCase):
    def test_every_recruiter_ack_remains_visible_for_receipt(self):
        self.assertGreaterEqual(len(WECHAT_EXCHANGED_ACK_POOL), 6)
        for index, text in enumerate(WECHAT_EXCHANGED_ACK_POOL):
            with self.subTest(index=index):
                self.assertEqual(be.classify_exchange_card_text(text), (False, "", ""))
                dialog = synthetic_dialog(text)
                self.assertTrue(dialog["ok"])
                self.assertEqual([(m["role"], m["text"]) for m in dialog["messages"]], [("recruiter", text)])
                for bucket in ("archive_messages", "all_messages"):
                    self.assertEqual([m["kind"] for m in dialog[bucket]], ["contact_exchange", "text"])
                self.assertFalse(has_unacknowledged_wechat_exchange(dialog))

    def test_contact_words_in_ordinary_chat(self):
        for text in ("收到您的微信号啦，请通过一下", "你的微信号怎么加不上？", "我的手机号码换过了",
                     "我的手机号没变", "可以用我的微信号联系吗？", "哪个班次？", "能交换微信吗？"):
            with self.subTest(text=text):
                self.assertEqual(be.classify_exchange_card_text(text), (False, "", ""))

    def test_system_results_not_in_dialog_even_without_css(self):
        for text, kind in (
            ("[交换微信] wx_test\n甲示例的微信号：wx_test\n复制微信号", "wechat"),
            ("甲示例的微信号:wx_test", "wechat"), ("甲示例的微信号", "wechat"),
            ("甲示例的微信号\nwx_test", "wechat"), ("甲示例的微信号 wx_test", "wechat"),
            ("甲示例的微信号wx_test", "wechat"), ("复制微信号", "wechat"),
            ("甲示例的手机号码：***", "phone"), ("甲示例的手机号 1**********", "phone"),
            ("甲示例的手机号已隐藏", "phone"), ("交换微信成功", "wechat"),
            ("对方已发送一份附件简历", "resume"),
        ):
            with self.subTest(text=text):
                self.assertEqual(be.classify_exchange_card_text(text), (True, kind + "_exchange", "exchanged"))
                dialog = synthetic_dialog(text, "item-friend")
                self.assertEqual(dialog["messages"], [])
                self.assertEqual(dialog["all_messages"][-1]["kind"], "contact_exchange")

    def test_structural_card_wins_even_if_its_label_looks_like_an_ack(self):
        text = WECHAT_EXCHANGED_ACK_POOL[0]
        for cls in ("exchange-card", "exchange-contact-card", "contact-exchange-card",
                    "item-system", "message-card-wrap"):
            with self.subTest(cls=cls):
                self.assertTrue(be.classify_exchange_card_text(text, {cls})[0])
                dialog = synthetic_dialog(text, "item-friend " + cls)
                self.assertEqual(dialog["messages"], [])
                self.assertEqual(dialog["all_messages"][-1]["kind"], "contact_exchange")
        self.assertEqual(be.classify_exchange_card_text("", {"exchange-card"}), (True, "contact_exchange", "card"))

    def test_pending_requests_do_not_turn_into_results(self):
        for text, kind, state in (
            ("我想要和您交换微信，您是否同意\n拒绝\n同意", "wechat", "request"),
            ("对方申请交换手机号\n同意\n拒绝", "phone", "request"),
            ("我请求交换微信", "wechat", "sent"),
            ("交换电话已发送", "phone", "sent"),
            ("对方申请交换简历", "resume", "sent"),
        ):
            with self.subTest(text=text):
                self.assertEqual(be.classify_exchange_card_text(text), (True, kind + "_exchange", state))
                dialog = synthetic_dialog(text, "item-friend")
                self.assertEqual(dialog["messages"], [])
                self.assertEqual(dialog["all_messages"][-1]["exchange_state"], state)


if __name__ == "__main__":
    unittest.main()
