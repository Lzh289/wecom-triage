"""规则打分引擎（确定性、可解释、零网络）。

核心约定：
- `score()` 是纯函数：同样的输入永远得到同样的输出，方便单测，也方便
  「用户改完表单立即重算并对比」这个特性。
- 每个影响分数的因子都必须产出一条 `Signal`（带了人类可读的理由），
  因为重要性既然由用户定义，用户就必须能看懂排序为什么是这样。
- 全程不调用任何模型，不联网。消息内容不出本机。

分数构成（加性）：

    total = 身份分 × identity_scale
          + 内容分 × weights.content
          + 上下文分 × weights.context
          + 紧迫分 × weights.urgency
    再 clamp 到 0-100，最后按用户定义的阈值切成 P0/P1/P2/P3。

身份分只是「锚点」而不是全部，否则「老板发个表情包」也会是 P0。
"""
from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional

# 不参与打分的消息：自己的消息、系统消息
SKIP_TIERS = ("skip",)

# 系统消息类型（微信 local_type=10000）
SYSTEM_MESSAGE_TYPES = ("系统消息",)
# 能读到正文的类型
TEXT_MESSAGE_TYPES = ("文本", "富文本")

_QUESTION_MARKS = ("？", "?")
_QUESTION_TAILS = ("吗", "呢", "么")
_QUESTION_WORDS = (
    "怎么", "为什么", "为啥", "啥时候", "几点", "多少", "哪里", "哪个",
    "能不能", "可不可以", "是不是", "有没有", "行不行", "要不要", "在不在",
    "可以吗", "方便吗",
)


@dataclass
class MessageInput:
    """一条待打分的消息，只保留打分需要的字段。"""

    content: str = ""
    sender: str = ""
    msg_type: str = "文本"
    create_time: float = 0.0          # unix 时间戳（秒）
    is_group: bool = False
    is_self: bool = False
    already_replied: bool = False     # 这个会话里我已经回过
    streak: int = 1                   # 该会话连续未回的消息条数
    mentioned_me: bool = False        # 群里 @ 我
    reply_to_me: bool = False         # 回复/引用我


@dataclass
class Signal:
    """一个影响分数的因子。

    kind 用于前端分层展示：
      - "delta"      ：普通加减分
      - "multiplier" ：乘数（如「已回过 ×0.5」），即使 delta 为 0 也必须展示，
                       否则用户看到的分项加起来对不上总分
      - "cap"        ：内部封顶修正项，只在完整理由链里出现，不抢头条
    """

    name: str
    delta: float
    note: str = ""
    kind: str = "delta"

    def __str__(self) -> str:
        sign = "+" if self.delta >= 0 and self.kind != "multiplier" else ""
        return f"{self.name} {sign}{self.delta:g}" + (f"  {self.note}" if self.note else "")

    def to_dict(self) -> dict:
        return {"name": self.name, "delta": self.delta, "note": self.note, "kind": self.kind}


@dataclass
class MessageScore:
    total: float
    tier: str
    signals: List[Signal] = field(default_factory=list)

    @property
    def is_skip(self) -> bool:
        return self.tier in SKIP_TIERS

    def explain(self) -> str:
        """人类可读的理由链，直接给前端渲染。"""
        if self.is_skip:
            reason = self.signals[0].note if self.signals else "不参与打分"
            return f"[跳过] {reason}"
        lines = [f"{self.total:.0f} 分 · {self.tier}"]
        lines += [f"  ├ {s}" for s in self.signals]
        return "\n".join(lines)

    def to_dict(self) -> dict:
        return {
            "total": self.total,
            "tier": self.tier,
            "signals": [s.to_dict() for s in self.signals],
        }


@dataclass
class SessionScore:
    """会话级排序结果——用户真正的决策单位是「先打开哪个聊天」。"""

    name: str
    is_group: bool
    score: float
    tier: str
    unread: int = 0
    top_message: Optional[MessageScore] = None
    counts: dict = field(default_factory=dict)
    preview: str = ""          # 最新一条消息的正文预览
    last_time: float = 0.0     # 该会话最新一条消息的时间
    username: str = ""         # 微信内部标识（wxid / xxx@chatroom）

    @property
    def rank_key(self):
        """排序键：级别优先，其次分数，其次未读条数。"""
        tier_rank = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}.get(self.tier, 4)
        return (tier_rank, -self.score, -self.unread)

    def to_dict(self) -> dict:
        return {
            "username": self.username,
            "name": self.name,
            "is_group": self.is_group,
            "score": self.score,
            "tier": self.tier,
            "unread": self.unread,
            "preview": self.preview,
            "last_time": self.last_time,
            "counts": dict(self.counts),
            "signals": [s.to_dict() for s in (self.top_message.signals if self.top_message else [])],
        }


def looks_like_question(text: str) -> bool:
    """判断是否在提问。宁可漏判也不要误判：误判会让闲聊被抬高。"""
    if not text:
        return False
    t = text.strip()
    if any(m in t for m in _QUESTION_MARKS):
        return True
    if any(w in t for w in _QUESTION_WORDS):
        return True
    # 句末语气词：只有结尾一个字符才认，避免「吧/啊」误伤
    return len(t) >= 2 and t[-1] in _QUESTION_TAILS and t[-2] not in _QUESTION_MARKS


class Scorer:
    """按配置给消息和会话打分。"""

    def __init__(self, cfg: dict):
        self.cfg = cfg

    # ---------------- 配置读取 ----------------
    def _label_of(self, name: str, username: str = "") -> str:
        """决定这个会话用哪个标签。

        优先按 username（wxid）匹配——昵称会改，wxid 不会；
        其次按显示名（方便手写配置）；都没有就用默认标签。
        """
        assignments = self.cfg.get("assignments") or {}
        if username and username in assignments:
            return assignments[username]
        if name in assignments:
            return assignments[name]
        return self.cfg.get("default_label", "同事")

    def _label_spec(self, label: str) -> dict:
        return (self.cfg.get("labels") or {}).get(label) or {}

    def _sla_minutes(self, label_spec: dict, is_group: bool) -> float:
        if is_group:
            return float((self.cfg.get("group_defaults") or {}).get("sla_minutes", 240))
        return float(label_spec.get("sla_minutes", 240))

    # ---------------- 各维度 ----------------
    def _content_signals(self, msg: MessageInput) -> List[Signal]:
        signals = []
        text = msg.content or ""
        keywords = self.cfg.get("keywords") or {}
        # 关键词只对真正读到正文的消息生效：图片/文件/表情的 content 是
        # 我们生成的类型标签，拿它匹配关键词会误伤（例如「[动画表情]」）。
        if msg.msg_type in TEXT_MESSAGE_TYPES:
            for item in keywords.get("boost") or []:
                word = item.get("w")
                if word and word in text:
                    signals.append(Signal(f"命中关键词「{word}」", float(item.get("d", 0))))
            for item in keywords.get("suppress") or []:
                word = item.get("w")
                if word and word in text:
                    signals.append(Signal(f"命中过滤词「{word}」", float(item.get("d", 0))))
            if text.strip():
                delta = self._length_delta(text)
                if delta:
                    signals.append(Signal(f"正文 {len(text.strip())} 字", delta))
        bonus_map = self.cfg.get("msg_type_bonus") or {}
        bonus = float(bonus_map.get(msg.msg_type, 0))
        if not bonus and msg.msg_type not in TEXT_MESSAGE_TYPES:
            # 没见过的类型（企业微信升级后新增的）也要算数
            bonus = float(bonus_map.get("其它") or bonus_map.get("其他") or 0)
        if bonus:
            signals.append(Signal(f"消息类型：{msg.msg_type}", bonus))
        return signals

    def _length_delta(self, text: str) -> float:
        """按字数取分段分数：短句轻、长段落重。"""
        bands = (self.cfg.get("text_length") or {}).get("bands") or []
        length = len((text or "").strip())
        for band in bands:
            try:
                limit, delta = int(band[0]), float(band[1])
            except (TypeError, ValueError, IndexError):
                continue
            if length <= limit:
                return delta
        return 0.0

    def _capped_content(self, signals: List[Signal]):
        """对内容分做上下限封顶，并把「被截掉的部分」如实记进理由链。

        不封顶的话，一条塞满「急/今天/截止/马上」的营销消息会直接冲到 100 分，
        比老板的正常消息还靠前——这是关键词模型最典型的翻车方式。
        """
        kcfg = self.cfg.get("keywords") or {}
        max_boost = float(kcfg.get("max_boost", 40))
        max_suppress = float(kcfg.get("max_suppress", -40))

        boost = sum(s.delta for s in signals if s.delta > 0)
        suppress = sum(s.delta for s in signals if s.delta < 0)

        out = list(signals)
        if boost > max_boost:
            out.append(Signal("内容加分封顶", round(max_boost - boost, 1),
                              f"原始累加 {boost:g}，上限 {max_boost:g}", kind="cap"))
            boost = max_boost
        if suppress < max_suppress:
            out.append(Signal("内容减分封顶", round(max_suppress - suppress, 1),
                              f"原始累加 {suppress:g}，下限 {max_suppress:g}", kind="cap"))
            suppress = max_suppress
        return out, boost + suppress

    def _context_signals(self, msg: MessageInput, label: str, in_quiet: bool) -> List[Signal]:
        s = self.cfg.get("signals") or {}
        g = self.cfg.get("group_defaults") or {}
        signals = []

        if msg.mentioned_me:
            signals.append(Signal("群里 @我", float(g.get("mention_me", 40))))
        if msg.reply_to_me:
            signals.append(Signal("回复/引用我", float(g.get("reply_to_me", 30))))

        is_q = looks_like_question(msg.content)
        if is_q:
            delta = float(g.get("question", 15)) if msg.is_group else float(s.get("question", 10))
            signals.append(Signal("是个问句（在等我回答）", delta))

        if not msg.is_group:
            signals.append(Signal("私聊", float(s.get("private_bonus", 8))))

        streak = max(0, int(msg.streak or 1) - 1)
        if streak:
            step = float(s.get("unanswered_streak", 8))
            cap = float(s.get("unanswered_streak_cap", 24))
            signals.append(
                Signal(f"连续 {streak + 1} 条未回", min(streak * step, cap))
            )

        if in_quiet:
            # 只做标记，不扣分：免打扰决定「要不要提醒」，不决定「谁更该先回」。
            signals.append(Signal("处于免打扰时段", 0,
                                  "只影响提醒，不影响排序", kind="note"))

        return signals

    def _urgency_signal(self, msg: MessageInput, sla_minutes: float, now: float) -> float:
        if msg.already_replied or sla_minutes <= 0:
            return 0.0
        ucfg = self.cfg.get("urgency") or {}
        start_at = float(ucfg.get("start_at", 0.5))
        cap = float(ucfg.get("max", 30))
        half = cap / 2.0

        elapsed_min = (now - float(msg.create_time)) / 60.0
        progress = elapsed_min / sla_minutes
        if progress <= start_at:
            return 0.0
        if progress < 1.0:
            return half * (progress - start_at) / max(1e-9, 1.0 - start_at)
        return min(cap, half + (progress - 1.0) * half)

    def _staleness_penalty(self, msg: MessageInput, now: float) -> float:
        """陈年未读要降级。

        否则「4 天前的群消息」会因为紧迫分被拉满而一直排在前面——
        可 4 天都没看，本来就不该算急事。晾得越久扣得越多，但有上限。
        """
        cfg = self.cfg.get("staleness") or {}
        if not cfg.get("enabled", True):
            return 0.0
        days = float(cfg.get("days", 3))
        age_days = (now - float(msg.create_time)) / 86400.0
        if age_days <= days:
            return 0.0
        per_day = float(cfg.get("penalty_per_day", 8))
        cap = float(cfg.get("max_penalty", 32))
        return min(cap, (age_days - days) * per_day)

    # ---------------- 免打扰 ----------------
    @staticmethod
    def _parse_hhmm(text: str, default: int) -> int:
        try:
            hh, mm = str(text).split(":")
            return (int(hh) % 24) * 60 + int(mm) % 60
        except (ValueError, AttributeError):
            return default

    def in_quiet_hours(self, now: float, label: str) -> bool:
        q = self.cfg.get("quiet_hours") or {}
        if not q.get("enabled"):
            return False
        if label in (q.get("except_labels") or []):
            return False
        start = self._parse_hhmm(q.get("from", "22:30"), 22 * 60 + 30)
        end = self._parse_hhmm(q.get("to", "08:00"), 8 * 60)
        dt = datetime.fromtimestamp(now)
        cur = dt.hour * 60 + dt.minute
        if start == end:
            return False
        if start < end:
            return start <= cur < end
        return cur >= start or cur < end          # 跨午夜

    # ---------------- 主入口 ----------------
    def score(self, msg: MessageInput, now: Optional[float] = None, name: str = "",
              username: str = "", label: str = None) -> MessageScore:
        if msg.is_self:
            return MessageScore(0.0, "skip", [Signal("自己的消息", 0, "自己发的，不参与打分")])
        if msg.msg_type in SYSTEM_MESSAGE_TYPES:
            return MessageScore(0.0, "skip", [Signal("系统消息", 0, "系统消息，不参与打分")])

        import time as _time
        now = float(now if now is not None else _time.time())

        label = label or self._label_of(name, username)
        spec = self._label_spec(label)
        weights = self.cfg.get("weights") or {}
        identity_scale = float(weights.get("identity_scale", 0.6))

        # 身份锚点
        if msg.is_group:
            base = float((self.cfg.get("group_defaults") or {}).get("base", 25))
            identity_note = f"群聊普通发言 base={base:g}"
        else:
            base = float(spec.get("base", 50))
            identity_note = f"{label} 标签 base={base:g}"
        identity = base * identity_scale

        quiet = self.in_quiet_hours(now, label)
        content_signals = self._content_signals(msg)
        context_signals = self._context_signals(msg, label, quiet)

        content_signals, content_sum = self._capped_content(content_signals)
        context_sum = sum(s.delta for s in context_signals)
        content_part = content_sum * float(weights.get("content", 1.0))
        context_part = context_sum * float(weights.get("context", 1.0))
        for group, weight in ((content_signals, float(weights.get("content", 1.0))),
                              (context_signals, float(weights.get("context", 1.0)))):
            for signal in group:
                signal.delta *= weight
                if weight != 1:
                    signal.note = (signal.note + f" · 权重 ×{weight:g}").strip(" ·")

        sla = self._sla_minutes(spec, msg.is_group)
        urgency = self._urgency_signal(msg, sla, now) * float(weights.get("urgency", 1.0))
        stale = self._staleness_penalty(msg, now)

        signals = [Signal(identity_note, round(identity, 1))]
        signals += content_signals
        signals += context_signals
        if urgency:
            elapsed_min = max(0.0, (now - float(msg.create_time)) / 60.0)
            overdue = " · 已逾期" if elapsed_min > sla else ""
            signals.append(
                Signal("回复时限压力", round(urgency, 1),
                       f"已过 {int(elapsed_min)} 分钟 / 时限 {int(sla)}{overdue}")
            )
        if stale:
            age_days = (now - float(msg.create_time)) / 86400.0
            signals.append(
                Signal("陈年未读降级", -round(stale, 1), f"已过去 {age_days:.0f} 天没人看")
            )

        raw = identity + content_part + context_part + urgency - stale

        # 「已回过」按乘数处理：减分会被关键词累加淹没，乘数不会。
        if msg.already_replied:
            factor = float((self.cfg.get("signals") or {}).get("already_replied_factor", 0.5))
            raw *= factor
            signals.append(Signal("我已回过该会话", 0, f"总分 ×{factor:g}", kind="multiplier"))

        # 诚实记账：分项加起来超过 100 时说明被截断了，不能假装总分等于分项和
        if raw > 100.0:
            signals.append(Signal("总分封顶", round(100.0 - raw, 1),
                                  f"原始 {raw:.0f}，上限 100", kind="cap"))
        elif raw < 0:
            signals.append(Signal("总分下限", round(-raw, 1), "最低为 0", kind="cap"))

        total = max(0.0, min(100.0, raw))

        # 群消息没被点名：压到 P1 阈值以下（也就是最高 P2）。
        # 实测教训：不加这条，一个热闹的群里「关键词 + 连续未回」的加成
        # 能把所有私聊都压下去，14 个 P0 里全是群。
        g = self.cfg.get("group_defaults") or {}
        if (msg.is_group and not msg.mentioned_me and not msg.reply_to_me
                and g.get("cap_without_mention", True)):
            ceiling = float((self.cfg.get("tiers") or {}).get("p1", 60)) - 0.1
            if total > ceiling:
                signals.append(Signal("群消息未被点名", round(ceiling - total, 1),
                                      "群聊默认不打扰，最高只列到 P2", kind="cap"))
                total = ceiling

        # 静音标签：仍然列出（不丢信息），但压到最低
        if spec.get("muted"):
            if total > 15.0:
                signals.append(Signal("静音标签压顶", round(15.0 - total, 1),
                                      f"原始 {total:.0f}，静音上限 15", kind="cap"))
            total = min(total, 15.0)
            signals.append(Signal("该标签被设为静音", 0, "压到最低但仍保留在列表中", kind="multiplier"))

        return MessageScore(round(total, 1), self._tier(total), signals)

    def _tier(self, total: float) -> str:
        tiers = self.cfg.get("tiers") or {}
        if total >= float(tiers.get("p0", 80)):
            return "P0"
        if total >= float(tiers.get("p1", 60)):
            return "P1"
        if total >= float(tiers.get("p2", 40)):
            return "P2"
        return "P3"

    # ---------------- 会话级 ----------------
    def score_session(self, name: str, messages: List[MessageInput],
                      is_group: bool, now: Optional[float] = None,
                      username: str = "", label: str = None,
                      unread: int = None) -> Optional[SessionScore]:
        """把一堆消息聚合成一个会话分数，用最高分那条作为会话代表。

        ``unread`` 是源库里的真实未读数。窗口里可能有读不到正文的消息
        （图片/文件/卡片）被过滤掉，所以不能简单用条数代替它。
        """
        scored = [(m, self.score(m, now=now, name=name, username=username, label=label))
                  for m in messages]
        scored = [(m, s) for m, s in scored if not s.is_skip]
        if not scored:
            return None
        top_msg, top_score = max(scored, key=lambda pair: pair[1].total)
        # 排序用最高分那条，但预览用最新一条：概览要回答的是
        # 「这个会话最新说了什么」，而不是「哪条分数最高」。
        latest_msg, _ = max(reversed(scored), key=lambda pair: float(pair[0].create_time or 0))
        counts = {}
        for _, s in scored:
            counts[s.tier] = counts.get(s.tier, 0) + 1
        return SessionScore(
            name=name,
            is_group=is_group,
            score=top_score.total,
            tier=top_score.tier,
            unread=int(unread) if unread is not None else len(scored),
            top_message=top_score,
            counts=counts,
            preview=(latest_msg.content or f"[{latest_msg.msg_type}，暂未识别正文]").replace("\n", " ")[:60],
            last_time=max(float(m.create_time or 0) for m, _ in scored),
        )

    def rank_sessions(self, sessions: List[SessionScore]) -> List[SessionScore]:
        """按「级别 → 分数 → 未读条数」排序，P0 永远在最前。"""
        return sorted(sessions, key=lambda s: s.rank_key)
