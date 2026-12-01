"""采集层 / 存储层 / 管线 的测试。

用假 Source 代替真实微信，所以这些测试不需要微信在运行、不需要解密数据库。
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from wecom_triage import config as cfgmod
from wecom_triage.collector import Collector, is_mentioned, strip_group_prefix
from wecom_triage.pipeline import build_sessions
from wecom_triage.store import Store

SELF = {"username": "wxid_me", "nickname": "我"}


class FakeSource:
    """最小可用的只读数据源替身。"""

    def __init__(self, sessions=None, messages=None, self_info=None):
        self._sessions = sessions or []
        self._messages = messages or {}
        self._self_info = self_info or SELF
        self.message_calls = []

    def self_info(self):
        return self._self_info

    def sessions(self, limit=200):
        return list(self._sessions)[:limit]

    def messages(self, username, limit=200):
        self.message_calls.append(username)
        return list(self._messages.get(username, []))[:limit]


def row(local_id, content, t=1000.0, sender="wxid_a", sender_id=2, msg_type="文本", seq=None):
    return {
        "local_id": local_id,
        "content": content,
        "create_time": t,
        "sender_username": sender,
        "sender_id": sender_id,
        "type": msg_type,
        "sort_seq": seq if seq is not None else int(t),
    }


def session(username="wxid_a", name="张三", is_group=False, unread=1, last_time=1000.0):
    return {"username": username, "name": name, "is_group": is_group,
            "unread": unread, "last_time": last_time}


class TestHelpers(unittest.TestCase):
    def test_strip_group_prefix_wxid(self):
        self.assertEqual(strip_group_prefix("wxid_a:\n你好", "wxid_a"), "你好")

    def test_strip_group_prefix_keeps_normal_multiline(self):
        text = "第一行\n第二行"
        self.assertEqual(strip_group_prefix(text, "wxid_a"), text)

    def test_strip_group_prefix_matches_sender(self):
        self.assertEqual(strip_group_prefix("张三:\n在吗", "张三"), "在吗")

    def test_mention_by_nickname(self):
        self.assertTrue(is_mentioned("@我 看下这个", "我"))

    def test_broadcast_is_not_mention(self):
        """@所有人 / @别人 都不是 @我 —— 这是实测踩过的坑。"""
        self.assertFalse(is_mentioned("@所有人 开会", "我"))
        self.assertFalse(is_mentioned("@老王 今天衣服还不错", "阿明"))
        self.assertFalse(is_mentioned("@小李", "阿明"))

    def test_empty_nickname_is_conservative(self):
        self.assertFalse(is_mentioned("@我 在吗", ""))

    def test_no_mention(self):
        self.assertFalse(is_mentioned("今天天气不错", "我"))


class StoreCase(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.store = Store(os.path.join(self._dir.name, "t.db"))

    def tearDown(self):
        self.store.close()
        self._dir.cleanup()


class TestStore(StoreCase):
    def test_upsert_is_idempotent(self):
        self.store.upsert_session("wxid_a", "张三", False, 1, 1000.0)
        rows = [{"username": "wxid_a", "local_id": 1, "content": "你好",
                 "create_time": 1000.0, "msg_type": "文本"}]
        self.store.upsert_messages(rows)
        self.store.upsert_messages(rows)
        self.assertEqual(self.store.stats()["消息总数"], 1)

    def test_upsert_preserves_handled_state(self):
        self.store.upsert_session("wxid_a", "张三", False, 1, 1000.0)
        rows = [{"username": "wxid_a", "local_id": 1, "content": "你好",
                 "create_time": 1000.0, "msg_type": "文本"}]
        self.store.upsert_messages(rows)
        self.store.mark_handled("wxid_a")
        self.assertEqual(self.store.unhandled(), [])
        # 再次采集同一批消息，不应该把已处理状态冲掉
        self.store.upsert_messages(rows)
        self.assertEqual(self.store.unhandled(), [])

    def test_unhandled_excludes_self(self):
        self.store.upsert_session("wxid_a", "张三", False, 2, 1000.0)
        self.store.upsert_messages([
            {"username": "wxid_a", "local_id": 1, "content": "我发的",
             "create_time": 1000.0, "is_self": True},
            {"username": "wxid_a", "local_id": 2, "content": "他发的",
             "create_time": 1001.0, "is_self": False},
        ])
        pending = self.store.unhandled()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["content"], "他发的")

    def test_last_self_time(self):
        self.store.upsert_session("wxid_a", "张三", False, 1, 1000.0)
        self.store.upsert_messages([
            {"username": "wxid_a", "local_id": 1, "create_time": 1000.0, "is_self": True},
        ])
        self.assertEqual(self.store.last_self_time("wxid_a"), 1000.0)

    def test_resolve_by_name(self):
        self.store.upsert_session("wxid_a", "张三", False, 1, 1000.0)
        self.assertEqual(self.store.resolve("张三"), "wxid_a")
        self.assertEqual(self.store.resolve("wxid_a"), "wxid_a")

    def test_meta_roundtrip(self):
        self.store.set_meta("k", "v")
        self.assertEqual(self.store.get_meta("k"), "v")
        self.assertIsNone(self.store.get_meta("nope"))


class TestCollector(StoreCase):
    def _collector(self, source, cfg=None):
        return Collector(source, self.store, cfgmod.normalize(cfg or {}))

    def test_normalize_marks_self(self):
        c = self._collector(FakeSource())
        c.self_username = "wxid_me"
        item = c.normalize(row(1, "我发的", sender="wxid_me", sender_id=1), session())
        self.assertTrue(item["is_self"])

    def test_normalize_skips_non_text(self):
        c = self._collector(FakeSource())
        item = c.normalize(row(1, "[语音]", msg_type="语音"), session())
        self.assertFalse(item["_is_text"])

    def test_normalize_strips_group_prefix(self):
        c = self._collector(FakeSource())
        sess = session(username="123@chatroom", name="项目组", is_group=True)
        item = c.normalize(row(1, "wxid_a:\n你好", sender="wxid_a"), sess)
        self.assertEqual(item["content"], "你好")

    def test_normalize_detects_mention_in_group(self):
        c = self._collector(FakeSource())
        c.self_nickname = "我"
        sess = session(username="123@chatroom", name="项目组", is_group=True)
        item = c.normalize(row(1, "@我 看下这个", sender="wxid_a"), sess)
        self.assertTrue(item["mentioned"])

    def test_sync_stores_messages(self):
        src = FakeSource(
            sessions=[session()],
            messages={"wxid_a": [row(1, "你好"), row(2, "在吗")]},
        )
        c = self._collector(src)
        stats = c.sync()
        self.assertEqual(stats["新增消息"], 2)
        self.assertEqual(len(self.store.unhandled()), 2)

    def test_sync_skips_unchanged_sessions(self):
        src = FakeSource(sessions=[session(last_time=1000.0)],
                         messages={"wxid_a": [row(1, "你好")]})
        c = self._collector(src)
        c.sync()
        self.assertEqual(len(src.message_calls), 1)
        c.sync()                                     # last_time 没变
        self.assertEqual(len(src.message_calls), 1, "未变化的会话不应重复拉取")

    def test_sync_force_refetches(self):
        src = FakeSource(sessions=[session(last_time=1000.0)],
                         messages={"wxid_a": [row(1, "你好")]})
        c = self._collector(src)
        c.sync()
        c.sync(force=True)
        self.assertEqual(len(src.message_calls), 2)

    def test_sync_counts_skipped_types(self):
        src = FakeSource(sessions=[session()],
                         messages={"wxid_a": [row(1, "[语音]", msg_type="语音"),
                                               row(2, "[图片]", msg_type="图片"),
                                               row(3, "你好")]})
        stats = self._collector(src).sync()
        self.assertEqual(stats["非文本跳过"], 2)
        self.assertEqual(stats["跳过类型"]["语音"], 1)
        self.assertEqual(stats["空正文"], 0)
        self.assertEqual(len(self.store.unhandled()), 3)

    def test_empty_text_is_counted_separately_from_non_text(self):
        """类型是文本但正文为空的消息，不能混进「非文本」计数里。

        否则会打印出「另有 N 条非文本消息（…文本×1…）」这种自相矛盾的提示。
        """
        src = FakeSource(sessions=[session()],
                         messages={"wxid_a": [row(1, "", msg_type="文本"),
                                               row(2, "   ", msg_type="文本"),
                                               row(3, "[语音]", msg_type="语音"),
                                               row(4, "你好")]})
        stats = self._collector(src).sync()
        self.assertEqual(stats["空正文"], 2, "空正文应单独计数")
        self.assertEqual(stats["非文本跳过"], 1, "非文本只算类型不是文本的")
        self.assertEqual(stats["跳过类型"]["文本"], 2)
        self.assertEqual(stats["跳过类型"]["语音"], 1)
        # 占位消息仍要入库，未读窗口才不会错位
        self.assertEqual(len(self.store.unhandled()), 4)

    def test_scope_excludes(self):
        src = FakeSource(sessions=[session(name="广告群", is_group=True)],
                         messages={"wxid_a": [row(1, "你好")]})
        c = self._collector(src, {"scope": {"exclude": ["广告群"]}})
        stats = c.sync()
        self.assertEqual(stats["会话扫描"], 0)

    def test_scope_whitelist(self):
        src = FakeSource(
            sessions=[session(username="wxid_a", name="张三"),
                      session(username="wxid_b", name="李四")],
            messages={"wxid_a": [row(1, "你好")], "wxid_b": [row(1, "你好")]},
        )
        c = self._collector(src, {"scope": {"contacts": ["张三"]}})
        stats = c.sync()
        self.assertEqual(stats["会话扫描"], 1)
        self.assertEqual([s["name"] for s in self.store.sessions()], ["张三"])


class TestOfficialAccounts(unittest.TestCase):
    def test_gh_prefix_is_official(self):
        from wecom_triage.collector import is_official_account
        self.assertTrue(is_official_account("gh_fb1a26536045"))
        self.assertTrue(is_official_account("brandsessionholder"))
        self.assertFalse(is_official_account("wxid_abc123"))
        self.assertFalse(is_official_account("49639317578@chatroom"))

    def test_official_accounts_excluded_by_default(self):
        src = FakeSource(
            sessions=[session(username="gh_fb1a26536045", name="某服务号"),
                      session(username="wxid_a", name="张三")],
            messages={"gh_fb1a26536045": [row(1, "推广")], "wxid_a": [row(1, "你好")]},
        )
        with tempfile.TemporaryDirectory() as d:
            store = Store(os.path.join(d, "t.db"))
            try:
                stats = Collector(src, store, cfgmod.normalize({})).sync()
                self.assertEqual(stats["会话扫描"], 1, "公众号默认不应被采集")
                self.assertEqual([s["name"] for s in store.sessions()], ["张三"])
            finally:
                store.close()

    def test_official_accounts_can_be_included(self):
        src = FakeSource(
            sessions=[session(username="gh_x", name="某服务号")],
            messages={"gh_x": [row(1, "推广")]},
        )
        cfg = cfgmod.normalize({"scope": {"exclude_official_accounts": False}})
        with tempfile.TemporaryDirectory() as d:
            store = Store(os.path.join(d, "t.db"))
            try:
                self.assertEqual(Collector(src, store, cfg).sync()["会话扫描"], 1)
            finally:
                store.close()


class TestUnreadTransparency(StoreCase):
    def test_hidden_unread_is_reported(self):
        """微信有未读但进不了列表的，必须如实统计出来，否则用户会以为程序坏了。"""
        base = 1_700_000_000.0
        self.store.upsert_session("gh_x", "某服务号", False, 100, base)   # 读不到正文
        self.store.upsert_session("wxid_a", "张三", False, 3, base)
        self.store.upsert_messages([
            {"username": "wxid_a", "local_id": i, "content": f"消息{i}",
             "create_time": base + i} for i in range(1, 4)
        ])
        from wecom_triage.pipeline import snapshot
        data = snapshot(self.store, cfgmod.normalize({}), now=base + 60)
        self.assertEqual(data["summary"]["总未读"], 3)
        self.assertEqual(data["summary"]["未显示的未读"], 100)


class TestPipeline(StoreCase):
    def _seed(self, messages, name="王总", username="wxid_boss", is_group=False):
        self.store.upsert_session(username, name, is_group, len(messages), 1000.0)
        self.store.upsert_messages(messages)

    def _cfg(self, **over):
        base = {"assignments": {"王总": "老板"}, "sensitivity": "balanced"}
        base.update(over)
        return cfgmod.normalize(base)

    def test_builds_sessions_from_store(self):
        self._seed([{"username": "wxid_boss", "local_id": 1, "content": "急！合同今天能发我吗？",
                     "create_time": 1000.0, "msg_type": "文本"}])
        sessions = build_sessions(self.store, self._cfg(), now=1060.0)
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0].name, "王总")
        self.assertEqual(sessions[0].username, "wxid_boss")
        self.assertEqual(sessions[0].tier, "P0")

    def test_zero_unread_hides_session(self):
        """微信里读完了（unread=0），面板上就不该再出现。"""
        self._seed([{"username": "wxid_boss", "local_id": 1, "content": "你好",
                     "create_time": 1000.0}])
        self.store.upsert_session("wxid_boss", "王总", False, 0, 1000.0)   # 已读完
        self.assertEqual(build_sessions(self.store, self._cfg(), now=1060.0), [])

    def test_unread_window_uses_wechat_count(self):
        """未读 = 微信 unread 计数切的最后 N 条，而不是「采集到的全部历史」。"""
        self.store.upsert_session("wxid_boss", "王总", False, 3, 1000.0)
        self.store.upsert_messages([
            {"username": "wxid_boss", "local_id": i, "content": f"历史{i}",
             "create_time": 1000.0 + i} for i in range(1, 11)
        ])
        sessions = build_sessions(self.store, self._cfg(), now=1060.0)
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0].unread, 3, "只应展示最后 3 条未读，而不是全部 10 条")

    def test_ignored_session_hidden_until_new_message(self):
        # 用真实量级的时间戳：ignore_session 记录的是 time.time()，
        # 虚构的 1000 秒会让比较失去意义。
        base = 1_700_000_000.0
        self.store.upsert_session("wxid_boss", "王总", False, 1, base)
        self.store.upsert_messages([
            {"username": "wxid_boss", "local_id": 1, "content": "你好", "create_time": base},
        ])
        self.store.ignore_session("wxid_boss", ts=base)
        self.assertEqual(build_sessions(self.store, self._cfg(), now=base + 60), [],
                         "忽略后应隐藏")
        # 来了更新的消息 → 重新出现
        self.store.upsert_messages([
            {"username": "wxid_boss", "local_id": 2, "content": "在吗",
             "create_time": base + 3600},
        ])
        self.store.upsert_session("wxid_boss", "王总", False, 1, base + 3600)
        self.assertEqual(len(build_sessions(self.store, self._cfg(), now=base + 3700)), 1,
                         "有新消息后应重新出现")

    def test_already_replied_is_detected(self):
        """对方说完、我已经回过了 → 这条应当被标记为「已回过」而降级。"""
        self._seed([
            {"username": "wxid_boss", "local_id": 1, "content": "帮我看下", "create_time": 1000.0},
            {"username": "wxid_boss", "local_id": 2, "content": "好的", "create_time": 1010.0,
             "is_self": True},
        ])
        sessions = build_sessions(self.store, self._cfg(), now=1060.0)
        signals = sessions[0].top_message.signals
        self.assertTrue(any("我已回过" in s.name for s in signals))

    def test_message_after_my_reply_is_not_already_replied(self):
        """我回完对方又追问 → 这条没被回答过，不应打折。"""
        self._seed([
            {"username": "wxid_boss", "local_id": 1, "content": "帮我看下", "create_time": 1000.0},
            {"username": "wxid_boss", "local_id": 2, "content": "好的", "create_time": 1010.0,
             "is_self": True},
            {"username": "wxid_boss", "local_id": 3, "content": "那就这样", "create_time": 1020.0},
        ])
        sessions = build_sessions(self.store, self._cfg(), now=1060.0)
        signals = sessions[0].top_message.signals
        self.assertFalse(any("我已回过" in s.name for s in signals))

    def test_streak_accumulates(self):
        self._seed([
            {"username": "wxid_boss", "local_id": i, "content": "在吗",
             "create_time": 1000.0 + i} for i in range(1, 5)
        ])
        sessions = build_sessions(self.store, self._cfg(), now=1060.0)
        self.assertTrue(any("连续" in s.name for s in sessions[0].top_message.signals))

    def test_mention_only_filters_group_noise(self):
        self.store.upsert_session("123@chatroom", "项目组", True, 2, 1000.0)
        self.store.upsert_messages([
            {"username": "123@chatroom", "local_id": 1, "content": "今天天气不错",
             "create_time": 1000.0, "is_group": True},
            {"username": "123@chatroom", "local_id": 2, "content": "@我 看下这个",
             "create_time": 1001.0, "mentioned": True},
        ])
        cfg = self._cfg(group_defaults={"mention_only": True})
        sessions = build_sessions(self.store, cfg, now=1060.0)
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0].unread, 1, "开启 mention_only 后普通发言不应进概览")

    def test_mention_only_off_keeps_noise(self):
        self.store.upsert_session("123@chatroom", "项目组", True, 1, 1000.0)
        self.store.upsert_messages([
            {"username": "123@chatroom", "local_id": 1, "content": "今天天气不错",
             "create_time": 1000.0},
        ])
        cfg = self._cfg(group_defaults={"mention_only": False})
        sessions = build_sessions(self.store, cfg, now=1060.0)
        self.assertEqual(len(sessions), 1, "默认应保留群普通发言，只是排后面")
        self.assertEqual(sessions[0].tier, "P3")


class FakeSourceWithUnread(FakeSource):
    """带「精确未读清单」能力的替身，对应真实的 SessionUnreadListTable。"""

    def __init__(self, *args, unread=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._unread = unread if unread is not None else {}

    def unread_map(self):
        return self._unread


class TestExactUnread(StoreCase):
    def _collector(self, source, cfg=None):
        return Collector(source, self.store, cfgmod.normalize(cfg or {}))

    def test_collector_stores_unread_index(self):
        src = FakeSourceWithUnread(
            sessions=[session(unread=2)],
            messages={"wxid_a": [row(i, f"m{i}") for i in range(1, 6)]},
            unread={"wxid_a": {4, 5}},
        )
        stats = self._collector(src).sync()
        self.assertEqual(stats["未读清单"], 2)
        self.assertEqual(self.store.get_meta("unread_index_ok"), "1")
        self.assertEqual(self.store.unread_ids("wxid_a"), {4, 5})

    def test_empty_index_is_valid_not_failure(self):
        """全读完了也是有效结果，不能因为「空」就退回推断模式。"""
        src = FakeSourceWithUnread(sessions=[session()], messages={"wxid_a": [row(1, "hi")]},
                                   unread={})
        self._collector(src).sync()
        self.assertEqual(self.store.get_meta("unread_index_ok"), "1")

    def test_source_without_support_flags_fallback(self):
        src = FakeSource(sessions=[session()], messages={"wxid_a": [row(1, "hi")]})
        self._collector(src).sync()
        self.assertEqual(self.store.get_meta("unread_index_ok"), "0")

    def test_pipeline_prefers_exact_unread(self):
        """清单能覆盖全部未读数时才采信它。"""
        self.store.upsert_session("wxid_a", "张三", False, 2, 1000.0)
        self.store.upsert_messages([
            {"username": "wxid_a", "local_id": i, "content": f"m{i}",
             "create_time": 1000.0 + i} for i in range(1, 6)
        ])
        self.store.replace_unread({"wxid_a": {4, 5}})
        self.store.set_meta("unread_index_ok", "1")
        sessions = build_sessions(self.store, cfgmod.normalize({}), now=1200.0)
        self.assertEqual(sessions[0].unread, 2)
        self.assertEqual(sessions[0].preview, "m5")

    def test_incomplete_index_falls_back_to_count(self):
        """清单不完整时退回推断，保证条数和微信显示一致。"""
        self.store.upsert_session("wxid_a", "张三", False, 5, 1000.0)
        self.store.upsert_messages([
            {"username": "wxid_a", "local_id": i, "content": f"m{i}",
             "create_time": 1000.0 + i} for i in range(1, 6)
        ])
        self.store.replace_unread({"wxid_a": {4}})       # 只有 1 条，但微信说 5 条
        self.store.set_meta("unread_index_ok", "1")
        sessions = build_sessions(self.store, cfgmod.normalize({}), now=1200.0)
        self.assertEqual(sessions[0].unread, 5)

    def test_pipeline_falls_back_without_index(self):
        self.store.upsert_session("wxid_a", "张三", False, 3, 1000.0)
        self.store.upsert_messages([
            {"username": "wxid_a", "local_id": i, "content": f"m{i}",
             "create_time": 1000.0 + i} for i in range(1, 6)
        ])
        self.store.set_meta("unread_index_ok", "0")
        sessions = build_sessions(self.store, cfgmod.normalize({}), now=1200.0)
        self.assertEqual(sessions[0].unread, 3)

    def test_zero_unread_and_empty_index_hides_session(self):
        self.store.upsert_session("wxid_a", "张三", False, 0, 1000.0)
        self.store.upsert_messages([
            {"username": "wxid_a", "local_id": 1, "content": "m", "create_time": 1000.0}
        ])
        self.store.set_meta("unread_index_ok", "1")
        self.store.replace_unread({})
        self.assertEqual(build_sessions(self.store, cfgmod.normalize({}), now=1200.0), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
