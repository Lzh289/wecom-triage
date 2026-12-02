"""非文本未读不能凭空消失。

实测案例：微信「计网实验小组群」有 5 条未读，全是文件/链接/卡片，
过滤掉非文本后窗口为空，会话直接不显示了 —— 用户以为程序漏了消息。
"""
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from wecom_triage import config as cfgmod
from wecom_triage.pipeline import build_sessions, snapshot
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
        self.assertEqual(len(sessions), 1, "5 条非文本未读不能让会话消失")
        session = sessions[0]
        self.assertEqual(session.unread, 5, "未读数要等于源库的红点数")
        self.assertIn("5 条未读", session.preview)
        self.assertIn("文件/链接/卡片", session.preview)

    def test_mixed_window_keeps_text_and_counts_the_rest(self):
        """有文本时只展示文本，剩下读不到正文的进「未显示的未读」。"""
        username = "wxid_msg"
        _add_session(self.store, username, "张三", 5, self.now)
        _add_message(self.store, username, 1, "文本", "在吗", self.now - 50)
        _add_message(self.store, username, 2, "文本", "尽快回我", self.now - 40)
        for i in range(3):
            _add_message(self.store, username, 10 + i, "图片", "[图片]", self.now - 20 + i)

        data = snapshot(self.store, _cfg(), now=self.now)
        sessions = data["sessions"]
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]["unread"], 2, "只统计能读到正文的未读")
        self.assertEqual(sessions[0]["preview"], "尽快回我")
        self.assertEqual(data["summary"]["未显示的未读"], 3, "剩下的 3 条图片要诚实计数")

    def test_text_sessions_unchanged(self):
        username = "wxid_text"
        _add_session(self.store, username, "李四", 2, self.now)
        _add_message(self.store, username, 1, "文本", "第一条", self.now - 10)
        _add_message(self.store, username, 2, "文本", "第二条", self.now - 5)

        sessions = build_sessions(self.store, _cfg(), now=self.now)
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0].unread, 2)
        self.assertEqual(sessions[0].preview, "第二条")

    def test_ignored_non_text_session_stays_hidden(self):
        username = "44633368778@chatroom"
        _add_session(self.store, username, "计网实验小组群", 5, self.now)
        for i in range(5):
            _add_message(self.store, username, 270 + i, "文件/链接/卡片", "", self.now - 10 + i)
        self.store.ignore_session(username, ts=self.now)
        self.assertEqual(build_sessions(self.store, _cfg(), now=self.now), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
