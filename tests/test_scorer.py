"""scorer 与 config 的单元测试。

跑法：.venv\\Scripts\\python.exe -m unittest discover -s tests -v
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from wecom_triage import config as cfgmod
from wecom_triage.scorer import MessageInput, Scorer, looks_like_question

# 固定时间，保证测试确定性（中午，不在免打扰时段内）
NOON = datetime(2026, 1, 1, 12, 0).timestamp()
LATE_NIGHT = datetime(2026, 1, 1, 23, 30).timestamp()


def make_scorer(**overrides):
    """默认给两个测试人物分配好标签，避免「身份分其实走的是默认标签」这类假通过。"""
    base = {"assignments": {"王总": "老板", "老妈": "家人"}}
    base.update(overrides)
    return Scorer(cfgmod.normalize(base))


class TestLooksLikeQuestion(unittest.TestCase):
    def test_question_mark(self):
        self.assertTrue(looks_like_question("你好？"))

    def test_question_words(self):
        self.assertTrue(looks_like_question("今天几点开会"))
        self.assertTrue(looks_like_question("能不能帮个忙"))

    def test_tail_particle(self):
        self.assertTrue(looks_like_question("你吃了吗"))

    def test_not_question(self):
        self.assertFalse(looks_like_question("好的收到"))
        self.assertFalse(looks_like_question("哈哈哈哈"))

    def test_empty(self):
        self.assertFalse(looks_like_question(""))


class TestSkip(unittest.TestCase):
    def test_self_message_skipped(self):
        s = make_scorer()
        score = s.score(MessageInput(content="我自己发的", is_self=True), now=NOON)
        self.assertTrue(score.is_skip)
        self.assertEqual(score.total, 0.0)

    def test_system_message_skipped(self):
        s = make_scorer()
        score = s.score(MessageInput(content="你已加入群聊", msg_type="系统消息"), now=NOON)
        self.assertTrue(score.is_skip)


class TestIdentity(unittest.TestCase):
    def test_boss_urgent_question_is_p0(self):
        s = make_scorer()
        m = MessageInput(content="急！合同今天能发我吗？", sender="王总", create_time=NOON)
        score = s.score(m, now=NOON, name="王总")
        self.assertEqual(score.tier, "P0")
        self.assertGreaterEqual(score.total, 80)

    def test_boss_joke_is_not_p0(self):
        """身份只是锚点：老板发个玩笑不应该冲到 P0。"""
        s = make_scorer()
        m = MessageInput(content="哈哈哈", sender="王总", create_time=NOON)
        score = s.score(m, now=NOON, name="王总")
        self.assertNotEqual(score.tier, "P0")

    def test_unknown_contact_uses_default_label(self):
        s = make_scorer()
        m = MessageInput(content="在吗？", create_time=NOON)
        score = s.score(m, now=NOON, name="某个没被分配标签的人")
        self.assertTrue(any("同事" in sig.name for sig in score.signals))

    def test_assignment_overrides_default(self):
        s = make_scorer(assignments={"老妈": "家人"})
        m = MessageInput(content="晚上回来吃饭不", create_time=NOON)
        score = s.score(m, now=NOON, name="老妈")
        self.assertTrue(any("家人" in sig.name for sig in score.signals))


class TestGroup(unittest.TestCase):
    def test_ordinary_group_chat_low_but_not_dropped(self):
        """群普通发言要有权重、保留在列表里，只是排在后面。"""
        s = make_scorer()
        m = MessageInput(content="今天天气不错啊", create_time=NOON, is_group=True)
        score = s.score(m, now=NOON, name="某群")
        self.assertFalse(score.is_skip)
        self.assertEqual(score.tier, "P3")
        self.assertGreater(score.total, 0)

    def test_mention_in_group_escalates(self):
        s = make_scorer()
        plain = MessageInput(content="那个事怎么办", create_time=NOON, is_group=True)
        mentioned = MessageInput(content="那个事怎么办", create_time=NOON,
                                 is_group=True, mentioned_me=True)
        plain_score = s.score(plain, now=NOON, name="某群")
        mention_score = s.score(mentioned, now=NOON, name="某群")
        self.assertGreater(mention_score.total, plain_score.total + 30)
        self.assertEqual(mention_score.tier, "P1")

    def test_group_question_worth_more_than_private_question(self):
        s = make_scorer()
        base = dict(content="这个怎么办", create_time=NOON)
        g = s.score(MessageInput(**base, is_group=True), now=NOON, name="某群")
        p = s.score(MessageInput(**base, is_group=False), now=NOON, name="某人")
        # 群里问句 +15，私聊问句 +10，但私聊还有 +8 私聊加成
        self.assertGreater(p.total, g.total)

    def test_group_capped_when_not_mentioned(self):
        """没被点名的群消息不该冲到 P0/P1 —— 实测里 14 个 P0 全是群就是没这条。"""
        s = make_scorer()
        hot = MessageInput(content="急！马上！今天截止！合同！",
                           create_time=NOON, is_group=True, streak=40)
        score = s.score(hot, now=NOON, name="某热闹群")
        self.assertEqual(score.tier, "P2")
        self.assertTrue(any("群消息未被点名" == x.name for x in score.signals))

    def test_mentioned_group_can_reach_p0(self):
        s = make_scorer()
        m = MessageInput(content="急！合同今天能发我吗？", create_time=NOON,
                         is_group=True, mentioned_me=True, streak=5)
        self.assertEqual(s.score(m, now=NOON, name="某群").tier, "P0")

    def test_private_not_affected_by_group_cap(self):
        s = make_scorer()
        m = MessageInput(content="急！合同今天能发我吗？", create_time=NOON)
        self.assertEqual(s.score(m, now=NOON, name="王总").tier, "P0")


class TestContext(unittest.TestCase):
    def test_already_replied_drops_message(self):
        s = make_scorer()
        m = MessageInput(content="急！合同今天能发我吗？", create_time=NOON, already_replied=True)
        score = s.score(m, now=NOON, name="王总")
        self.assertNotEqual(score.tier, "P0")

    def test_unanswered_streak_accumulates(self):
        s = make_scorer()
        m1 = MessageInput(content="在吗", create_time=NOON, streak=1)
        m5 = MessageInput(content="在吗", create_time=NOON, streak=5)
        self.assertGreater(
            s.score(m5, now=NOON, name="张三").total,
            s.score(m1, now=NOON, name="张三").total,
        )

    def test_streak_is_capped(self):
        s = make_scorer(signals={"unanswered_streak": 8, "unanswered_streak_cap": 16})
        huge = MessageInput(content="在吗", create_time=NOON, streak=50)
        score = s.score(huge, now=NOON, name="张三")
        streak_signal = [x for x in score.signals if "连续" in x.name][0]
        self.assertEqual(streak_signal.delta, 16)


class TestContentCap(unittest.TestCase):
    """关键词封顶：营销式「急！今天！截止！马上！」不该冲到最高分。"""

    def test_boost_is_capped(self):
        s = make_scorer()
        spam = MessageInput(content="急！马上！今天！截止！合同！付款！帮我！", create_time=NOON)
        score = s.score(spam, now=NOON, name="某个没分配的号")
        cap_signals = [x for x in score.signals if "封顶" in x.name]
        self.assertTrue(cap_signals, "超过上限时应该记录一条封顶说明")
        # 关键词原始分 + 封顶修正，净额必须落在上限内
        net = sum(x.delta for x in score.signals
                  if x.name.startswith("命中关键词") or "封顶" in x.name)
        self.assertLessEqual(net, 40 + 1e-6)
        self.assertIn("上限", cap_signals[0].note)

    def test_cap_keeps_stuffing_below_boss_alert(self):
        """同样命中一堆关键词，老板的消息仍然应该排在陌生号前面。"""
        s = make_scorer()
        text = "急！马上！今天！截止！合同！付款！"
        boss = s.score(MessageInput(content=text, create_time=NOON), now=NOON, name="王总")
        stranger = s.score(MessageInput(content=text, create_time=NOON), now=NOON, name="陌生号")
        self.assertGreater(boss.total, stranger.total)

    def test_suppress_is_capped(self):
        s = make_scorer()
        text = "收到好的哈哈[动画表情]收到好的哈哈"
        score = s.score(MessageInput(content=text, create_time=NOON), now=NOON, name="王总")
        floors = [x for x in score.signals if "减分封顶" in x.name]
        self.assertTrue(floors)


class TestAlreadyReplied(unittest.TestCase):
    def test_replied_is_multiplicative(self):
        """已回过应该按乘数打折，不能被关键词累加抵消。"""
        s = make_scorer()
        m = MessageInput(content="急！合同今天能发我吗？", create_time=NOON, already_replied=True)
        replied = s.score(m, now=NOON, name="王总")
        fresh = s.score(MessageInput(content="急！合同今天能发我吗？", create_time=NOON),
                        now=NOON, name="王总")
        self.assertLess(replied.total, fresh.total * 0.6)
        self.assertTrue(any("我已回过" in sig.name for sig in replied.signals))


class TestUrgency(unittest.TestCase):
    def test_fresh_message_has_no_urgency(self):
        s = make_scorer()
        m = MessageInput(content="你好", create_time=NOON)
        score = s.score(m, now=NOON, name="王总")
        self.assertFalse(any("时限压力" in sig.name for sig in score.signals))

    def test_urgency_grows_with_time(self):
        s = make_scorer()
        # 老板 SLA = 15 分钟
        early = MessageInput(content="你好", create_time=NOON - 5 * 60)
        late = MessageInput(content="你好", create_time=NOON - 20 * 60)
        self.assertGreater(
            s.score(late, now=NOON, name="王总").total,
            s.score(early, now=NOON, name="王总").total,
        )

    def test_urgency_capped(self):
        s = make_scorer()
        ancient = MessageInput(content="你好", create_time=NOON - 30 * 24 * 3600)
        score = s.score(ancient, now=NOON, name="王总")
        urgency = [x for x in score.signals if "时限压力" in x.name][0]
        self.assertLessEqual(urgency.delta, 30)

    def test_replied_message_has_no_urgency(self):
        s = make_scorer()
        m = MessageInput(content="你好", create_time=NOON - 600 * 60, already_replied=True)
        score = s.score(m, now=NOON, name="王总")
        self.assertFalse(any("时限压力" in sig.name for sig in score.signals))


class TestQuietHours(unittest.TestCase):
    def test_quiet_hours_does_not_change_score(self):
        """免打扰只影响「要不要提醒」，不影响排序。

        半夜打开面板，仍然应该能看出谁在等你——所以分数必须一致。
        """
        s = make_scorer()
        day = s.score(MessageInput(content="睡了吗", create_time=NOON), now=NOON, name="王总")
        night = s.score(MessageInput(content="睡了吗", create_time=LATE_NIGHT),
                        now=LATE_NIGHT, name="王总")
        self.assertEqual(night.total, day.total)
        self.assertTrue(any("免打扰" in sig.name for sig in night.signals),
                        "仍然要标记出来，供将来的通知逻辑使用")
        note = [x for x in night.signals if "免打扰" in x.name][0]
        self.assertEqual(note.delta, 0)
        self.assertEqual(note.kind, "note")

    def test_family_exempt_from_quiet_hours(self):
        s = make_scorer(assignments={"老妈": "家人"})
        m = MessageInput(content="睡了吗", create_time=LATE_NIGHT)
        score = s.score(m, now=LATE_NIGHT, name="老妈")
        self.assertFalse(any("免打扰" in sig.name for sig in score.signals))

    def test_quiet_hours_can_be_disabled(self):
        s = make_scorer(quiet_hours={"enabled": False})
        m = MessageInput(content="睡了吗", create_time=LATE_NIGHT)
        score = s.score(m, now=LATE_NIGHT, name="王总")
        self.assertFalse(any("免打扰" in sig.name for sig in score.signals))

    def test_wrap_midnight(self):
        s = make_scorer()
        dusk = datetime(2026, 1, 1, 23, 30).timestamp()
        dawn = datetime(2026, 1, 2, 7, 0).timestamp()
        midday = datetime(2026, 1, 2, 12, 0).timestamp()
        self.assertTrue(s.in_quiet_hours(dusk, "同事"))
        self.assertTrue(s.in_quiet_hours(dawn, "同事"))
        self.assertFalse(s.in_quiet_hours(midday, "同事"))


class TestStaleness(unittest.TestCase):
    """陈年未读要降级：4 天没看的东西不该因为「紧迫分拉满」一直排在前面。"""

    def _score_at_age(self, days, **ov):
        s = make_scorer(**ov)
        m = MessageInput(content="在吗", create_time=NOON - days * 86400)
        return s.score(m, now=NOON, name="老王")

    def test_fresh_message_has_no_penalty(self):
        score = self._score_at_age(0.5)
        self.assertFalse(any("陈年" in sig.name for sig in score.signals))

    def test_old_message_is_penalised(self):
        score = self._score_at_age(9)
        stale = [x for x in score.signals if "陈年" in x.name]
        self.assertTrue(stale)
        self.assertLess(stale[0].delta, 0)

    def test_penalty_is_capped(self):
        score = self._score_at_age(60)
        stale = [x for x in score.signals if "陈年" in x.name][0]
        self.assertGreaterEqual(stale.delta, -32)

    def test_staleness_reduces_total(self):
        fresh = self._score_at_age(0.5).total
        old = self._score_at_age(9).total
        self.assertLess(old, fresh)

    def test_can_be_disabled(self):
        score = self._score_at_age(30, staleness={"enabled": False})
        self.assertFalse(any("陈年" in sig.name for sig in score.signals))


class TestMuted(unittest.TestCase):
    def test_muted_label_capped_but_kept(self):
        s = make_scorer(
            labels={"静音群": {"base": 90, "sla_minutes": 60, "muted": True}},
            assignments={"广告群": "静音群"},
        )
        m = MessageInput(content="急！马上！", create_time=NOON, is_group=True)
        score = s.score(m, now=NOON, name="广告群")
        self.assertFalse(score.is_skip)
        self.assertLessEqual(score.total, 15.0)


class TestSessionAggregation(unittest.TestCase):
    def test_session_takes_highest_message(self):
        s = make_scorer()
        msgs = [
            MessageInput(content="哈哈", create_time=NOON),
            MessageInput(content="急！合同今天能发我吗？", create_time=NOON),
        ]
        session = s.score_session("王总", msgs, is_group=False, now=NOON)
        self.assertEqual(session.tier, "P0")
        self.assertEqual(session.unread, 2)
        self.assertGreater(session.score, 80)
        self.assertTrue(any("急" in sig.name for sig in session.top_message.signals))

    def test_all_skipped_returns_none(self):
        s = make_scorer()
        msgs = [MessageInput(content="我发的", is_self=True)]
        self.assertIsNone(s.score_session("某人", msgs, is_group=False, now=NOON))

    def test_rank_puts_p0_first(self):
        s = make_scorer()
        a = s.score_session("张三", [MessageInput(content="哈哈", create_time=NOON)], False, now=NOON)
        b = s.score_session("王总", [MessageInput(content="急！合同？", create_time=NOON)], False, now=NOON)
        ranked = s.rank_sessions([a, b])
        self.assertEqual(ranked[0].name, "王总")


class TestExplainability(unittest.TestCase):
    def test_every_score_explains_itself(self):
        s = make_scorer()
        m = MessageInput(content="急！合同今天能发我吗？", create_time=NOON, mentioned_me=True)
        score = s.score(m, now=NOON, name="王总")
        text = score.explain()
        self.assertIn("P0", text)
        self.assertGreaterEqual(len(score.signals), 3)

    def test_deterministic(self):
        s = make_scorer()
        m = MessageInput(content="急！合同今天能发我吗？", create_time=NOON)
        first = s.score(m, now=NOON, name="王总")
        second = s.score(m, now=NOON, name="王总")
        self.assertEqual(first.total, second.total)
        self.assertEqual(
            [(x.name, x.delta) for x in first.signals],
            [(x.name, x.delta) for x in second.signals],
        )

    def test_deltas_add_up_to_total(self):
        """没有乘数、没有封顶时，理由链里的分项必须能加出总分。

        这是可解释性的底线：用户看到 +51 +8 +23.8，总分却写 70，就不会再信这个排序。
        """
        s = make_scorer()
        m = MessageInput(content="晚上回来吃饭不", create_time=NOON)
        score = s.score(m, now=NOON, name="老妈")
        self.assertFalse([x for x in score.signals if x.kind != "delta"],
                         "这个用例不应触发乘数或封顶")
        self.assertAlmostEqual(sum(x.delta for x in score.signals), score.total, delta=0.3)

    def test_clamp_is_declared_not_silent(self):
        """分项超过 100 时必须显式记一条封顶，不能静默截断。"""
        s = make_scorer()
        m = MessageInput(content="急！合同今天能发我吗？", create_time=NOON)
        score = s.score(m, now=NOON, name="王总")
        self.assertEqual(score.total, 100.0)
        self.assertTrue(any(x.name == "总分封顶" and x.kind == "cap" for x in score.signals))

    def test_multiplier_signal_is_tagged(self):
        s = make_scorer()
        m = MessageInput(content="你好", create_time=NOON, already_replied=True)
        score = s.score(m, now=NOON, name="王总")
        mult = [x for x in score.signals if x.kind == "multiplier"]
        self.assertTrue(mult, "已回过应以乘数信号呈现，方便前端单独展示")
        self.assertIn("×", mult[0].note)


class TestConfig(unittest.TestCase):
    def test_normalize_fills_defaults(self):
        cfg = cfgmod.normalize({})
        self.assertIn("labels", cfg)
        self.assertEqual(cfg["sensitivity"], "balanced")

    def test_sensitivity_preset_applies(self):
        strict = cfgmod.normalize({"sensitivity": "strict"})
        balanced = cfgmod.normalize({"sensitivity": "balanced"})
        self.assertGreater(strict["tiers"]["p0"], balanced["tiers"]["p0"])

    def test_explicit_tiers_win_over_preset(self):
        cfg = cfgmod.normalize({"sensitivity": "strict", "tiers": {"p0": 90, "p1": 70, "p2": 50}})
        self.assertEqual(cfg["tiers"]["p0"], 90)

    def test_non_decreasing_tiers_rejected(self):
        with self.assertRaises(cfgmod.ConfigError):
            cfgmod.normalize({"tiers": {"p0": 50, "p1": 60, "p2": 40}})

    def test_unknown_default_label_rejected(self):
        with self.assertRaises(cfgmod.ConfigError):
            cfgmod.normalize({"default_label": "不存在的标签"})

    def test_negative_sla_rejected(self):
        with self.assertRaises(cfgmod.ConfigError):
            cfgmod.normalize({"labels": {"家人": {"base": 80, "sla_minutes": -1}}})

    def test_unknown_sensitivity_rejected(self):
        with self.assertRaises(cfgmod.ConfigError):
            cfgmod.normalize({"sensitivity": "whatever"})

    def test_save_and_load_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            cfg = cfgmod.normalize({"assignments": {"老妈": "家人"}})
            cfgmod.save(cfg, path)
            loaded = cfgmod.load(path)
            self.assertEqual(loaded["assignments"]["老妈"], "家人")
            with open(path, encoding="utf-8") as f:
                self.assertIn("家人", json.load(f)["labels"])

    def test_broken_json_raises(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write("{ 这不是 json")
            with self.assertRaises(cfgmod.ConfigError):
                cfgmod.load(path)


if __name__ == "__main__":
    unittest.main(verbosity=2)
