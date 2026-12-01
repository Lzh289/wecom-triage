"""离线演示：不连微信、不联网，用假数据展示打分与概览。

跑法：
    .venv\\Scripts\\python.exe examples\\demo.py
"""
import os
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from wecom_triage import config as cfgmod
from wecom_triage.digest import render_text, summarize
from wecom_triage.scorer import MessageInput, Scorer

NOW = datetime(2026, 1, 1, 14, 0).timestamp()
MIN = 60.0


def inbox():
    """一批典型消息：刻意混入群聊噪音、营销关键词、已回复会话。"""
    return [
        # (会话名, 是否群, 标签, [消息])
        ("王总", False, "老板", [
            MessageInput("急！合同今天能发我吗？", create_time=NOW - 22 * MIN),
        ]),
        ("老妈", False, "家人", [
            MessageInput("晚上回来吃饭不", create_time=NOW - 95 * MIN),
        ]),
        ("李四（客户）", False, "客户", [
            MessageInput("[文件]", create_time=NOW - 40 * MIN, msg_type="文件/链接/卡片"),
            MessageInput("方案改好了，你看下", create_time=NOW - 39 * MIN, streak=2),
        ]),
        ("张三", False, "同事", [
            MessageInput("哈哈", create_time=NOW - 8 * MIN),
        ]),
        ("陈五", False, "朋友", [
            MessageInput("上次那个事我处理好了", create_time=NOW - 180 * MIN, already_replied=True),
        ]),
        ("项目组", True, None, [
            MessageInput("今天下午对一下进度", create_time=NOW - 12 * MIN, is_group=True),
            MessageInput("这个接口什么时候能好？", create_time=NOW - 10 * MIN,
                         is_group=True, mentioned_me=True, streak=2),
        ]),
        ("老同学群", True, None, [
            MessageInput("今天天气不错啊", create_time=NOW - 6 * MIN, is_group=True),
            MessageInput("哈哈哈哈哈", create_time=NOW - 5 * MIN, is_group=True),
        ]),
        ("某购物群", True, "静音群", [
            MessageInput("急！马上！今天截止！限时抢购！", create_time=NOW - 3 * MIN, is_group=True),
        ]),
    ]


def build_cfg():
    return cfgmod.normalize({
        "assignments": {
            "王总": "老板",
            "老妈": "家人",
            "李四（客户）": "客户",
            "张三": "同事",
            "陈五": "朋友",
            "某购物群": "静音群",
        },
        "labels": {
            "静音群": {"base": 90, "sla_minutes": 60, "muted": True},
        },
    })


def score_all(scorer, data, now):
    sessions = []
    for name, is_group, _label, msgs in data:
        s = scorer.score_session(name, msgs, is_group=is_group, now=now)
        if s:
            sessions.append(s)
    return scorer.rank_sessions(sessions)


def main():
    data = inbox()

    cfg = build_cfg()
    scorer = Scorer(cfg)
    sessions = score_all(scorer, data, NOW)

    print("=" * 68)
    print("未读概览（默认配置）")
    print("=" * 68)
    print(render_text(sessions, now=NOW))
    print("\n计数：", summarize(sessions))

    # ---------------- 演示：改配置 → 立即重算 → 对比 ----------------
    print("\n" + "=" * 68)
    print("演示：把「张三」从同事提为家人，并把敏感度调到 strict")
    print("=" * 68)

    cfg2 = cfgmod.normalize({**cfg, "assignments": {**cfg["assignments"], "张三": "家人"},
                             "sensitivity": "strict"})
    sessions2 = score_all(Scorer(cfg2), data, NOW)

    before = {s.name: s for s in sessions}
    print(f"{'会话':<14}{'改动前':<16}{'改动后':<16}")
    print("-" * 60)
    for s in sessions2:
        old = before.get(s.name)
        old_text = f"{old.tier} {old.score:.0f}" if old else "-"
        arrow = ""
        if old and old.tier != s.tier:
            arrow = "  ← 变化"
        print(f"{s.name:<14}{old_text:<16}{s.tier + ' ' + format(s.score, '.0f'):<16}{arrow}")

    print("\n注意两点：")
    print("  1. 「某购物群」即使塞满「急/马上/今天/截止」，也被封顶 + 静音压住了——")
    print("     关键词累加如果不封顶，营销消息会冲到最高分。")
    print("  2. 「陈五」已经回过，总分乘以 0.5，直接掉出前列。")

    # ---------------- 单条理由链 ----------------
    print("\n" + "=" * 68)
    print("单条消息的完整理由链（这就是前端要展示的东西）")
    print("=" * 68)
    top = sessions[0]
    print(f"{top.name}  ·  {top.preview}")
    print(top.top_message.explain())


if __name__ == "__main__":
    main()
