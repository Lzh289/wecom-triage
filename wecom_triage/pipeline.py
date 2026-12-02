"""把存储里的原始消息喂给打分引擎，产出可直接渲染的会话列表。

这一层是纯函数式的：输入 store + 配置，输出 SessionScore 列表。
没有网络、没有模型、没有副作用，所以可以随时重算——
这正是「用户改完表单立刻看到排序变化」的实现基础。

关于「未读」的定义（这里踩过一个大坑）：
    微信本地库只有会话级的 ``session.unread_count``，**没有逐条的已读标记**。
    所以「未读」只能这样推断：取该会话**最后 N 条**对方发来的消息，N = unread_count。
    早期版本错误地用了「程序没标记处理过的消息」，结果把回填的几个月历史
    全算成未读，5000 多条全是假的。未读必须跟着微信走。
"""
import time

from .scorer import MessageInput, Scorer, SYSTEM_MESSAGE_TYPES
from .collector import TEXT_TYPES, in_scope


def resolve_label(cfg: dict, store, name: str, username: str):
    """决定会话用哪个标签：手写分配 > 微信联系人标签 > None（走默认）。

    `tag_mapping` 可以把微信的标签名折叠成我们自己的标签，
    例如 {"初中同学": "同学", "高中同学": "同学"}；
    没写映射时，若同名标签已存在就直接用。
    """
    assignments = cfg.get("assignments") or {}
    if username and username in assignments:
        return assignments[username]
    if name in assignments:
        return assignments[name]

    labels = cfg.get("labels") or {}
    mapping = cfg.get("tag_mapping") or {}
    for tag in store.tags_of(username):
        if tag in mapping and mapping[tag] in labels:
            return mapping[tag]
        if tag in labels:
            return tag
    return None


def _placeholder_input(window: list, is_group: bool) -> MessageInput:
    """把「全是非文本的未读窗口」折叠成一条可展示的占位消息。"""
    counts = {}
    for message in window:
        msg_type = message.get("msg_type") or "其它"
        counts[msg_type] = counts.get(msg_type, 0) + 1
    if len(counts) == 1:
        detail = next(iter(counts))
    else:
        detail = "、".join(f"{name} {count} 条" for name, count in
                           sorted(counts.items(), key=lambda kv: -kv[1]))
    last = window[-1]
    return MessageInput(
        content=f"[{len(window)} 条未读：{detail}]",
        sender="",
        msg_type="占位",
        create_time=float(last.get("create_time") or 0),
        is_group=is_group,
        is_self=False,
        already_replied=False,
        streak=len(window),
        mentioned_me=bool(last.get("mentioned")),
    )


def build_sessions(store, cfg: dict, now: float = None) -> list:
    """返回按优先级排好序的 SessionScore 列表。"""
    now = float(now if now is not None else time.time())
    scorer = Scorer(cfg)
    group_cfg = cfg.get("group_defaults") or {}
    mention_only = bool(group_cfg.get("mention_only"))
    # 是否拿到了微信的精确未读清单（SessionUnreadListTable）。
    # 拿到就按 local_id 精确匹配，拿不到才退回「最后 N 条」的推断。
    exact_unread = store.get_meta("unread_index_ok") == "1"

    sessions = []
    for row in store.sessions():
        if not in_scope(row, cfg):
            continue
        username = row["username"]
        is_group = bool(row["is_group"])

        unread_n = int(row.get("unread") or 0)

        if unread_n <= 0:
            continue

        # 2) 未读窗口
        window = None
        if exact_unread:
            exact_window = store.incoming(username, limit=unread_n, exact=True)
            # 实测发现清单并不总是完整：微信说「遇金易」有 1 条未读，清单里 0 条；
            # 「12355青年之声」说 10 条，清单只有 3 条。
            # 所以只在清单能覆盖全部未读数时才采信它，否则退回推断——
            # 宁可回到近似，也不能让条数和微信对不上。
            if unread_n and len(exact_window) >= unread_n:
                window = exact_window
        if window is None:
            if unread_n <= 0:
                continue          # 微信显示已读完
            window = store.incoming(username, limit=unread_n)
        if not window:
            continue

        # 3) 本机手动忽略：忽略点之后没有新消息就继续隐藏
        ignored_at = float(row.get("ignored_at") or 0)
        if ignored_at and max(float(m.get("create_time") or 0) for m in window) <= ignored_at:
            continue

        # 4) 群聊「只保留 @我」模式（源库尚未解析引用关系）
        if is_group and mention_only:
            window = [m for m in window if m.get("mentioned")]
            if not window:
                continue

        last_self = store.last_self_key(username)
        inputs = []
        for index, m in enumerate(window, start=1):
            msg_type = m.get("msg_type") or "文本"
            if msg_type in SYSTEM_MESSAGE_TYPES:
                continue          # 系统消息不算「有人找你」
            content = (m.get("content") or "").strip()
            if msg_type not in TEXT_TYPES:
                # 读不到正文的类型也要算数：用类型标签占位，
                # 参与未读计数和类型权重打分。
                content = f"[{msg_type or '其它'}]"
            elif not content:
                continue
            create_time = float(m.get("create_time") or 0)
            inputs.append(MessageInput(
                content=content,
                sender=m.get("sender") or "",
                msg_type=m.get("msg_type") or "文本",
                create_time=create_time,
                is_group=is_group,
                is_self=bool(m.get("is_self")),
                already_replied=last_self > (create_time, m.get("sort_seq") or 0,
                                             m.get("local_id") or 0),
                streak=index,                 # 未读窗口里第几条，越堆越急
                mentioned_me=bool(m.get("mentioned")),
            ))

        shown_unread = len(inputs)
        placeholder = False
        if not inputs and window:
            # 未读全是图片/文件/语音等读不到正文的消息：不能让会话消失，
            # 否则用户看到微信有红点、程序却什么都没有。
            inputs = [_placeholder_input(window, is_group)]
            placeholder = True

        session = scorer.score_session(
            name=row["name"], messages=inputs, is_group=is_group, now=now,
            username=username,
            label=resolve_label(cfg, store, row["name"], username),
            unread=shown_unread if not placeholder else unread_n,
        )
        if session is None:
            continue
        session.username = username
        sessions.append(session)

    return scorer.rank_sessions(sessions)


def snapshot(store, cfg: dict, now: float = None) -> dict:
    """给前端/HTTP 用的完整快照（JSON 就绪）。"""
    from .digest import summarize

    now = float(now if now is not None else time.time())
    sessions = build_sessions(store, cfg, now=now)
    summary = summarize(sessions)

    # 诚实统计：微信里还有未读，但没进列表的那部分（公众号、读不到正文、本机已忽略）。
    # 不显示出来，用户会以为「微信有 747 条未读，你这只显示 25 条，是不是坏了」。
    shown = {s.username: s.unread for s in sessions}
    hidden = 0
    source_unread = 0
    for row in store.sessions():
        unread = int(row.get("unread") or 0)
        source_unread += max(0, unread)
        hidden += max(0, unread - shown.get(row["username"], 0))
    summary["未显示的未读"] = hidden
    summary["源库未读"] = source_unread

    return {
        "sessions": [s.to_dict() for s in sessions],
        "summary": summary,
        "generated_at": now,
    }
