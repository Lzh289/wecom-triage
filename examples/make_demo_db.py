"""生成一份演示数据库，用来在没有微信的环境下试用网页面板。

用法：
    .venv\\Scripts\\python.exe examples\\make_demo_db.py demo.db
    .venv\\Scripts\\python.exe -m wecom_triage serve --db demo.db --no-collect

这样别人 clone 下来不需要登录微信也能看到界面长什么样。
"""
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from wecom_triage.collector import Collector
from wecom_triage.store import Store

NOW = datetime.now().timestamp()
MIN = 60.0


class DemoSource:
    def __init__(self, sessions, messages):
        self._sessions = sessions
        self._messages = messages

    def self_info(self):
        return {"username": "wxid_me", "nickname": "我"}

    def sessions(self, limit=200):
        return self._sessions

    def messages(self, username, limit=200):
        return self._messages.get(username, [])


def msg(local_id, content, t, sender="wxid_x", sender_id=2, msg_type="文本", seq=None):
    return {"local_id": local_id, "content": content, "create_time": t,
            "sender_username": sender, "sender_id": sender_id,
            "type": msg_type, "sort_seq": int(t) if seq is None else seq}


def demo_data():
    sessions = [
        {"username": "wxid_boss", "name": "王总", "is_group": False,
         "unread": 2, "last_time": NOW - 22 * MIN},
        {"username": "wxid_mom", "name": "老妈", "is_group": False,
         "unread": 1, "last_time": NOW - 95 * MIN},
        {"username": "wxid_client", "name": "李四（客户）", "is_group": False,
         "unread": 2, "last_time": NOW - 39 * MIN},
        {"username": "wxid_kid", "name": "张三", "is_group": False,
         "unread": 1, "last_time": NOW - 8 * MIN},
        {"username": "49639317578@chatroom", "name": "项目组", "is_group": True,
         "unread": 3, "last_time": NOW - 10 * MIN},
        {"username": "oldbies@chatroom", "name": "老同学群", "is_group": True,
         "unread": 2, "last_time": NOW - 5 * MIN},
        {"username": "spam@chatroom", "name": "某购物群", "is_group": True,
         "unread": 1, "last_time": NOW - 3 * MIN},
        {"username": "wxid_voice", "name": "陈五", "is_group": False,
         "unread": 1, "last_time": NOW - 14 * MIN},
    ]
    messages = {
        "wxid_boss": [
            msg(1, "急！合同今天能发我吗？", NOW - 24 * MIN, "wxid_boss"),
            msg(2, "客户那边在催", NOW - 22 * MIN, "wxid_boss", seq=int(NOW - 22 * MIN)),
        ],
        "wxid_mom": [msg(1, "晚上回来吃饭不", NOW - 95 * MIN, "wxid_mom")],
        "wxid_client": [
            msg(1, "[文件]", NOW - 40 * MIN, "wxid_client", msg_type="文件/链接/卡片"),
            msg(2, "方案改好了，你看下", NOW - 39 * MIN, "wxid_client",
                seq=int(NOW - 39 * MIN)),
        ],
        "wxid_kid": [msg(1, "哈哈", NOW - 8 * MIN, "wxid_kid")],
        "49639317578@chatroom": [
            msg(1, "今天下午对一下进度", NOW - 12 * MIN, "wxid_zhang"),
            msg(2, "wxid_li:\n@我 这个接口什么时候能好？", NOW - 10 * MIN, "wxid_li",
                seq=int(NOW - 10 * MIN)),
            msg(3, "收到", NOW - 9 * MIN, "wxid_wang", seq=int(NOW - 9 * MIN)),
        ],
        "oldbies@chatroom": [
            msg(1, "今天天气不错啊", NOW - 6 * MIN, "wxid_a"),
            msg(2, "哈哈哈哈哈", NOW - 5 * MIN, "wxid_b", seq=int(NOW - 5 * MIN)),
        ],
        "spam@chatroom": [
            msg(1, "急！马上！今天截止！限时抢购！", NOW - 3 * MIN, "spam_bot"),
        ],
        # 语音消息：现在读不到内容，只应被计数、不进入概览
        "wxid_voice": [
            msg(1, "[语音]", NOW - 14 * MIN, "wxid_voice", msg_type="语音"),
        ],
    }
    return sessions, messages


CFG = {
    "assignments": {
        "王总": "老板", "老妈": "家人", "李四（客户）": "客户",
        "张三": "同事", "某购物群": "静音群",
    },
    "labels": {"静音群": {"base": 90, "sla_minutes": 60, "muted": True}},
}


def build(path, cfg):
    store = Store(path)
    try:
        stats = Collector(DemoSource(*demo_data()), store, cfg).sync()
    finally:
        store.close()
    return stats


def main():
    from wecom_triage import config as cfgmod

    path = sys.argv[1] if len(sys.argv) > 1 else "demo.db"
    if os.path.exists(path):
        os.remove(path)
    stats = build(path, cfgmod.normalize(CFG))
    print(f"已生成演示库：{path}")
    for k, v in stats.items():
        if k == "跳过类型":
            if v:
                print("  跳过类型: " + "、".join(f"{t}×{n}" for t, n in v.items()))
        else:
            print(f"  {k}: {v}")
    print("\n接下来：")
    print(f"  python -m wecom_triage serve --db {path} --no-collect")
    print("  然后在设置页里把「王总→老板」「老妈→家人」分配好。")


if __name__ == "__main__":
    main()
