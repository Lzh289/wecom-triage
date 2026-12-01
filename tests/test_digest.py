"""概览渲染层测试。

重点守住两件事：
1. 私聊和群聊必须分开呈现（产品结构的核心决定）。
2. 一行理由里，乘数要出现、内部封顶修正项不要抢头条。
"""
import os
import sys
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from wecom_triage import config as cfgmod
from wecom_triage.digest import _reason_line, render_text, summarize
from wecom_triage.scorer import MessageInput, Scorer

NOW = datetime(2026, 1, 1, 12, 0).timestamp()


def scorer():
    return Scorer(cfgmod.normalize({
        "assignments": {"王总": "老板", "老妈": "家人", "购物群": "静音群"},
        "labels": {"静音群": {"base": 90, "sla_minutes": 60, "muted": True}},
    }))


class TestReasonLine(unittest.TestCase):
    def test_multiplier_is_visible(self):
        s = scorer()
        m = MessageInput(content="上次那个事处理好了", create_time=NOW, already_replied=True)
        score = s.score(m, now=NOW, name="王总")
        reason = _reason_line(score)
        self.assertIn("我已回过该会话", reason)
        self.assertIn("×0.5", reason)

    def test_cap_adjustment_hidden(self):
        s = scorer()
        m = MessageInput(content="急！马上！今天！截止！合同！付款！", create_time=NOW)
        score = s.score(m, now=NOW, name="购物群")
        self.assertTrue(any(x.kind == "cap" for x in score.signals))
        self.assertNotIn("封顶", _reason_line(score))

    def test_empty_score(self):
        self.assertEqual(_reason_line(None), "")


class TestRender(unittest.TestCase):
    def _sessions(self):
        s = scorer()
        data = [
            ("王总", False, [MessageInput(content="急！合同今天能发我吗？", create_time=NOW)]),
            ("某个群", True, [MessageInput(content="哈哈", create_time=NOW, is_group=True)]),
        ]
        out = []
        for name, is_group, msgs in data:
            sess = s.score_session(name, msgs, is_group=is_group, now=NOW)
            if sess:
                out.append(sess)
        return s.rank_sessions(out)

    def test_splits_private_and_group(self):
        text = render_text(self._sessions(), now=NOW)
        self.assertIn("私聊", text)
        self.assertIn("群聊", text)
        # 私聊块必须出现在群聊块之前
        self.assertLess(text.index("私聊 · "), text.index("群聊 · "))

    def test_empty(self):
        self.assertIn("没有需要关注", render_text([], now=NOW))

    def test_summarize_counts(self):
        summary = summarize(self._sessions())
        self.assertEqual(summary["P0"], 1)
        self.assertEqual(summary["总未读"], 2)

    def test_group_ordinary_message_still_listed(self):
        """群普通发言要有权重、要出现在列表里，只是排后面。"""
        text = render_text(self._sessions(), now=NOW)
        self.assertIn("某个群", text)

    def test_preview_shows_latest_not_highest(self):
        """预览取最新一条：概览要回答「最新说了什么」，不是「哪条分最高」。"""
        s = scorer()
        msgs = [
            MessageInput(content="[文件]", create_time=NOW - 60,
                         msg_type="文件/链接/卡片"),
            MessageInput(content="方案改好了，你看下", create_time=NOW - 30),
        ]
        sess = s.score_session("李四", msgs, is_group=False, now=NOW)
        self.assertEqual(sess.preview, "方案改好了，你看下")


if __name__ == "__main__":
    unittest.main(verbosity=2)
