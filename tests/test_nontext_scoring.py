"""非文本消息的计数与打分 + 文本按字数给分。

实测背景：
- 「计网实验小组群」5 条未读全是文件/链接/卡片；
- 「遇金易」1 条未读是动画表情；
它们都要算数，但不能和「老板让你交材料」同分。
"""
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from wecom_triage import config as cfgmod
from wecom_triage.pipeline import build_sessions, snapshot
from wecom_triage.scorer import MessageInput, Scorer
from wecom_triage.store import Store


def _cfg(**overrides):
    base = {"quiet_hours": {"enabled": False}}
    base.update(overrides)
    return cfgmod.normalize(base)


def _add_session(store, username, name, unread, last_time):
    store.upsert_session(username, name, username.endswith("@chatroom"), unread, last_time)


def _add_message(store, username, local_id, msg_type, content, create_time):
    store.upsert_messages([{
        "username": username,
        "local_id": local_id,
        "msg_type": msg_type,
        "content": content,
        "create_time": create_time,
    }])


class TestNonTextUnread(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(os.path.join(self.tmp.name, "t.db"))
        self.addCleanup(self.store.close)
        self.now = time.time()

    def test_all_non_text_session_still_listed(self):
        username = "44633368778@chatroom"
        _add_session(self.store, username, "计网实验小组群", 5, self.now)
        for i in range(5):
            _add_message(self.store, username, 270 + i, "文件/链接/卡片",
                         "<msg><appmsg /></msg>", self.now - 10 + i)

        sessions = build_sessions(self.store, _cfg(), now=self.now)
        self.assertEqual(len(sessions), 1, "全是文件也要进概览")
        session = sessions[0]
        self.assertEqual(session.unread, 5, "文件也要算未读数")
        self.assertEqual(session.preview, "[文件/链接/卡片]", "预览用类型标签，不显示原始 XML")
        self.assertGreater(session.score, 0)

    def test_mixed_window_counts_everything(self):
        """文本 + 图片都算数，预览显示最新一条。"""
        username = "wxid_msg"
        _add_session(self.store, username, "张三", 5, self.now)
        _add_message(self.store, username, 1, "文本", "在吗", self.now - 50)
        _add_message(self.store, username, 2, "文本", "尽快回我", self.now - 40)
        for i in range(3):
            _add_message(self.store, username, 10 + i, "图片", "", self.now - 20 + i)

        data = snapshot(self.store, _cfg(), now=self.now)
        self.assertEqual(len(data["sessions"]), 1)
        self.assertEqual(data["sessions"][0]["unread"], 5, "图片也算未读")
        self.assertEqual(data["sessions"][0]["preview"], "[图片]")
        self.assertEqual(data["summary"]["未显示的未读"], 0, "都能展示了，不该再有隐藏未读")

    def test_text_sessions_unchanged(self):
        username = "wxid_text"
        _add_session(self.store, username, "李四", 2, self.now)
        _add_message(self.store, username, 1, "文本", "第一条", self.now - 10)
        _add_message(self.store, username, 2, "文本", "第二条", self.now - 5)

        sessions = build_sessions(self.store, _cfg(), now=self.now)
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0].unread, 2)
        self.assertEqual(sessions[0].preview, "第二条")

    def test_ignored_session_stays_hidden(self):
        username = "44633368778@chatroom"
        _add_session(self.store, username, "计网实验小组群", 5, self.now)
        for i in range(5):
            _add_message(self.store, username, 270 + i, "文件/链接/卡片", "", self.now - 10 + i)
        self.store.ignore_session(username, ts=self.now)
        self.assertEqual(build_sessions(self.store, _cfg(), now=self.now), [])

    def test_system_messages_not_counted_as_unread(self):
        username = "wxid_sys"
        _add_session(self.store, username, "王五", 2, self.now)
        _add_message(self.store, username, 1, "系统消息", "「王五」撤回了一条消息", self.now - 10)
        _add_message(self.store, username, 2, "文本", "在吗", self.now - 5)
        sessions = build_sessions(self.store, _cfg(), now=self.now)
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0].unread, 1, "系统消息不该算成「有人找你」")


class TestTypeWeighting(unittest.TestCase):
    def setUp(self):
        self.scorer = Scorer(_cfg())

    def _score(self, msg_type, content, group=True):
        return self.scorer.score(MessageInput(
            content=content, msg_type=msg_type, is_group=group,
            create_time=time.time(), streak=1,
        ), now=time.time()).total

    def test_file_scores_higher_than_sticker(self):
        file_score = self._score("文件/链接/卡片", "[文件/链接/卡片]")
        sticker_score = self._score("动画表情", "[动画表情]")
        self.assertGreater(file_score, sticker_score, "文件要比表情重要")
        self.assertGreater(sticker_score, 0, "表情也要算数，不是 0 分")

    def test_image_weighs_more_than_sticker(self):
        """单张图片可能是截图/照片，值得看；动画表情只是刷存在感。"""
        file_score = self._score("文件/链接/卡片", "[文件/链接/卡片]")
        image_score = self._score("图片", "[图片]")
        sticker_score = self._score("动画表情", "[动画表情]")
        self.assertGreater(file_score, image_score, "文件仍应高于图片")
        self.assertGreater(image_score, sticker_score, "图片应高于动画表情")

    def test_text_with_emoji_is_still_text(self):
        """文本里带 emoji 不算表情消息：按文本类型、按字数给分。"""
        emoji_text = self._score("文本", "😀 明天见")
        sticker_only = self._score("动画表情", "[动画表情]")
        self.assertGreater(emoji_text, sticker_only, "带 emoji 的文本要比动画表情重要")

    def test_unknown_type_gets_small_bonus(self):
        self.assertGreater(self._score("50", "[50]"), self._score("动画表情", "[动画表情]"))


class TestTextLength(unittest.TestCase):
    def setUp(self):
        self.scorer = Scorer(_cfg())

    def _score(self, text):
        return self.scorer.score(MessageInput(
            content=text, msg_type="文本", is_group=True,
            create_time=time.time(), streak=1,
        ), now=time.time()).total

    def test_longer_text_scores_higher(self):
        short = self._score("好")
        medium = self._score("明天下午三点开会，记得带材料")
        long_text = self._score("明天下午三点在三楼会议室开会，请带上这学期的项目材料、"
                                "上学期的问题清单，以及你负责部分的进度说明，"
                                "会后我们统一整理成文档发给老师。")
        self.assertLess(short, medium, "短句应该比正常句子低")
        self.assertLess(medium, long_text, "长文本应该更高")

    def test_very_short_gets_penalty(self):
        signals = self.scorer.score(MessageInput(
            content="嗯", msg_type="文本", is_group=True,
            create_time=time.time(),
        ), now=time.time()).signals
        self.assertTrue(any("字" in s.name and s.delta < 0 for s in signals),
                        "「嗯」这种极短消息应该有负分信号")

    def test_reason_chain_mentions_length(self):
        score = self.scorer.score(MessageInput(
            content="明天下午三点在三楼会议室开会，记得带上材料", msg_type="文本",
            is_group=True, create_time=time.time(),
        ), now=time.time())
        self.assertTrue(any("字" in s.name for s in score.signals), "理由链要说明按字数给分")


if __name__ == "__main__":
    unittest.main(verbosity=2)
