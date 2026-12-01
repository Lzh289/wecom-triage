"""未读概览的渲染层。

产品结构的两个决定：
- 排序单位是「会话」，不是「消息」——用户真正的决策是「先打开哪个聊天」。
- 私聊和群聊分成两块呈现：私聊关心「我欠了谁回复」，群聊关心「哪几条值得打扰我」。
"""
import time

TIER_LABELS = {
    "P0": "需要立刻回",
    "P1": "今天该回",
    "P2": "有空再看",
    "P3": "可以忽略",
}

TIER_MARKS = {"P0": "🔴", "P1": "🟡", "P2": "🟢", "P3": "⚪"}


def _age_text(minutes: float) -> str:
    if minutes < 1:
        return "刚刚"
    if minutes < 60:
        return f"{int(minutes)} 分钟前"
    if minutes < 60 * 24:
        return f"{int(minutes // 60)} 小时前"
    return f"{int(minutes // 1440)} 天前"


def _reason_line(score, limit: int = 3) -> str:
    """挑出影响最大的几个因子，拼成一行理由。

    乘数（如「已回过 ×0.5」）必须始终出现，否则用户看到的分项加起来对不上总分；
    内部封顶修正项（kind="cap"）则不进这一行，避免抢占头条。
    """
    if score is None:
        return ""
    sigs = [s for s in score.signals if s.kind != "cap"]
    sigs.sort(key=lambda s: (s.kind != "multiplier", -abs(s.delta)))
    parts = []
    for s in sigs:
        if s.kind == "multiplier":
            parts.append(f"{s.name}({s.note})" if s.note else s.name)
        elif s.delta != 0:
            parts.append(f"{s.name}{'+' if s.delta > 0 else ''}{s.delta:g}")
    return " · ".join(parts[:limit])


def render_text(sessions, now: float = None, show_empty: bool = True) -> str:
    """把会话列表渲染成纯文本概览（CLI / 调试 / 以后转 HTML 都用它）。"""
    now = now if now is not None else time.time()
    if not sessions:
        return "没有需要关注的消息。"

    groups = {"私聊": [], "群聊": []}
    for s in sessions:
        groups["群聊" if s.is_group else "私聊"].append(s)

    lines = []
    for title, key in (("私聊 · 谁在等我", "私聊"), ("群聊 · 值得看的少数几条", "群聊")):
        items = groups[key]
        if not items and not show_empty:
            continue
        lines.append(f"\n=== {title}（{len(items)} 个会话）===")
        if not items:
            lines.append("  （无）")
            continue
        for s in items:
            age = _age_text(max(0.0, (now - s.last_time) / 60.0))
            mark = TIER_MARKS.get(s.tier, "•")
            lines.append(
                f"  {mark} [{s.tier} {TIER_LABELS.get(s.tier, '')}] "
                f"{s.name} · {s.unread} 条未读 · {age} · {s.score:.0f} 分"
            )
            if s.preview:
                lines.append(f'     "{s.preview}"')
            reason = _reason_line(s.top_message)
            if reason:
                lines.append(f"     理由：{reason}")
    return "\n".join(lines)


def summarize(sessions) -> dict:
    """给前端/通知用的计数字典。"""
    counts = {"P0": 0, "P1": 0, "P2": 0, "P3": 0}
    for s in sessions:
        if s.tier in counts:
            counts[s.tier] += 1
    counts["总未读"] = sum(s.unread for s in sessions)
    return counts
