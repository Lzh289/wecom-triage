"""端到端演示：假数据源 → 采集 → SQLite → 打分 → 概览。

全程不连微信、不联网、不调模型，用来验证整条链路是通的。

跑法：
    .venv\\Scripts\\python.exe examples\\demo_pipeline.py
"""
import os
import sys
import tempfile
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from wecom_triage import config as cfgmod
from wecom_triage.collector import Collector
from wecom_triage.digest import render_text, summarize
from wecom_triage.pipeline import build_sessions
from wecom_triage.store import Store

NOW = datetime(2026, 1, 1, 14, 0).timestamp()
MIN = 60.0
SELF = {"username": "wxid_me", "nickname": "我"}


class FakeSource:
    """模仿数据源的只读接口。"""

    def __init__(self, sessions, messages):
        self._sessions = sessions
        self._messages = messages
        self.calls = []

    def self_info(self):
        return SELF

    def sessions(self, limit=200):
        return self._sessions

    def messages(self, username, limit=200):
        self.calls.append((username,))
        return self._messages.get(username, [])


def msg(local_id, content, t, sender="wxid_x", sender_id=2, msg_type="文本"):
    return {"local_id": local_id, "content": content, "create_time": t,
            "sender_username": sender, "sender_id": sender_id,
            "type": msg_type, "sort_seq": int(t)}


def build_data():
    sessions = [
        {"username": "wxid_boss", "name": "王总", "is_group": False,
         "unread": 1, "last_time": NOW - 22 * MIN},
        {"username": "wxid_mom", "name": "老妈", "is_group": False,
         "unread": 1, "last_time": NOW - 95 * MIN},
        {"username": "wxid_kid", "name": "张三", "is_group": False,
         "unread": 1, "last_time": NOW - 8 * MIN},
        {"username": "49639317578@chatroom", "name": "项目组", "is_group": True,
         "unread": 3, "last_time": NOW - 10 * MIN},
        {"username": "spam@chatroom", "name": "某购物群", "is_group": True,
         "unread": 1, "last_time": NOW - 3 * MIN},
    ]
    messages = {
        "wxid_boss": [
            msg(1, "急！合同今天能发我吗？", NOW - 22 * MIN, "wxid_boss"),
        ],
        "wxid_mom": [
            msg(1, "晚上回来吃饭不", NOW - 95 * MIN, "wxid_mom"),
        ],
        "wxid_kid": [
            msg(1, "哈哈", NOW - 8 * MIN, "wxid_kid"),
        ],
        "49639317578@chatroom": [
            msg(1, "今天下午对一下进度", NOW - 12 * MIN, "wxid_zhang"),
            msg(2, "wxid_li:\n这个接口什么时候能好？", NOW - 10 * MIN, "wxid_li"),
            msg(3, "收到", NOW - 9 * MIN, "wxid_wang"),
            # 我自己回过一句：会让「已回过」生效
            msg(4, "我看下", NOW - 8 * MIN, "wxid_me", sender_id=1),
        ],
        "spam@chatroom": [
            msg(1, "急！马上！今天截止！限时抢购！", NOW - 3 * MIN, "spam_bot"),
        ],
    }
    return sessions, messages


def main():
    sessions, messages = build_data()
    cfg = cfgmod.normalize({
        "assignments": {"王总": "老板", "老妈": "家人", "张三": "同事", "某购物群": "静音群"},
        "labels": {"静音群": {"base": 90, "sla_minutes": 60, "muted": True}},
    })

    with tempfile.TemporaryDirectory() as tmp:
        store = Store(os.path.join(tmp, "triage.db"))
        try:
            _run(store, FakeSource(sessions, messages), cfg)
        finally:
            store.close()          # Windows 上不关会导致临时目录清理失败


def _run(store, source, cfg):
    print("=" * 66)
    print("第 1 轮采集")
    print("=" * 66)
    stats = Collector(source, store, cfg).sync()
    for k, v in stats.items():
        if k == "跳过类型":
            if v:
                print(f"  {k}: " + "、".join(f"{t}×{n}" for t, n in v.items()))
        else:
            print(f"  {k}: {v}")
    print(f"  库统计: {store.stats()}")

    print("\n" + "=" * 66)
    print("未读概览（私聊 / 群聊分栏）")
    print("=" * 66)
    ranked = build_sessions(store, cfg, now=NOW)
    print(render_text(ranked, now=NOW))
    summary = summarize(ranked)
    print(f"\nP0 {summary['P0']} · P1 {summary['P1']} · P2 {summary['P2']} "
          f"· P3 {summary['P3']} · 未处理 {summary['总未读']} 条")

    print("\n" + "=" * 66)
    print("第 2 轮采集（增量：没有新消息的会话不该再拉库）")
    print("=" * 66)
    source.calls.clear()
    stats2 = Collector(source, store, cfg).sync()
    print(f"  实际拉取的会话数: {len(source.calls)}  （期望 0）")
    print(f"  新增消息: {stats2['新增消息']}")

    print("\n" + "=" * 66)
    print("标记「王总」已处理后再看")
    print("=" * 66)
    store.mark_handled(store.resolve("王总"))
    remaining = build_sessions(store, cfg, now=NOW)
    print(f"  剩余会话: {[s.name for s in remaining]}")


if __name__ == "__main__":
    main()
