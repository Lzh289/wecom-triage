"""采集器：把微信本地库的增量消息落到自己的 SQLite 里。

设计要点：
1. 只读：不发送、不抢焦点、不驱动 UI。
2. 增量：只有 `last_time` 变过的会话才去拉消息，避免每轮全量扫库。
3. 可测：`source` 是鸭子类型的，测试里传假对象即可，不需要真的微信。
4. 非文本也保留元数据和占位，先确定未读窗口，再评分。
"""
import logging
import time

log = logging.getLogger(__name__)

# 非文本也保存元数据，用于正确确定未读窗口；目前不识别其正文。
# 企业微信的 content_type=2 是「富文本」，正文我们已经从 protobuf 里解析出来了，
# 所以也算文本（去完 HTML 标签后就是普通文字）。
TEXT_TYPES = ("文本", "富文本")

# 微信内部占位会话，不是真实对话
_INTERNAL_SESSIONS = {"brandsessionholder"}


def is_official_account(username: str) -> bool:
    """公众号 / 服务号 / 微信内部占位会话。

    实测：它们的 unread 会正常累加，但消息库里读不到正文，
    而且也不该算「谁在等我」。默认不采集。
    """
    if not username:
        return False
    return username.startswith("gh_") or username in _INTERNAL_SESSIONS


def in_scope(session: dict, cfg: dict) -> bool:
    scope = cfg.get("scope") or {}
    name, username = session.get("name") or "", session.get("username") or ""
    exclude = scope.get("exclude") or []
    if name in exclude or username in exclude:
        return False
    if scope.get("exclude_official_accounts", True) and is_official_account(username):
        return False
    allowed = scope.get("groups" if session.get("is_group") else "contacts") or []
    return "*" in allowed or name in allowed or username in allowed


def strip_group_prefix(text: str, sender: str = "") -> str:
    """群消息正文常带「wxid_xxx:\\n真正内容」前缀，去掉它。

    保守策略：只有前缀确实像发送者标识时才剥，避免误伤正常的多行消息。
    """
    if not text or "\n" not in text:
        return text
    head, _, rest = text.partition("\n")
    head = head.strip()
    if not head:
        return rest
    key = head.rstrip(":：")          # 「张三:」「张三：」都要能认出来
    looks_like_sender = (
        key.startswith("wxid_")
        or key.endswith("@chatroom")
        or (sender and key == sender)
    )
    return rest if looks_like_sender else text


def is_mentioned(content: str, self_nickname: str) -> bool:
    """群里是否 @ 我。文本层面只能做启发式判断。

    ⚠️ 曾经这里还有一条 `content.startswith("@")` 的兜底，实测是**错的**：
    群里大量消息以「@所有人」「@老王」「@小李」开头，那是 @别人，
    结果 4400 条消息里上百条被误判成 @我，全部 +40 分冲上 P0。
    现在只认「@ + 自己的昵称」，宁可漏判也不能误判。

    真实 @ 信息在 packed_info_data 里（protobuf），库没解析，属于后续增强项。
    """
    if not content or not self_nickname:
        return False
    return ("@" + self_nickname) in content


class Collector:
    def __init__(self, source, store, cfg: dict):
        self.source = source
        self.store = store
        self.cfg = cfg
        self.self_username = ""
        self.self_nickname = ""

    # ---------------- 范围过滤 ----------------
    def in_scope(self, session: dict) -> bool:
        return in_scope(session, self.cfg)

    # ---------------- 单行归一化 ----------------
    def normalize(self, row: dict, session: dict) -> dict:
        content = row.get("content")
        if not isinstance(content, str):
            content = ""
        msg_type = row.get("type") or "文本"
        is_group = bool(session.get("is_group"))

        # 「是不是自己发的」优先按 wxid 判断：能解析出发送者身份时以它为准，
        # 解析不出来才退回「sender_id == 1」这个 Windows 端的编号约定。
        # 为什么不能只用编号：real_sender_id→wxid 的映射各平台/各版本不一定相同，
        # 在 macOS 上用真实数据测过，1 号不一定是自己，硬套会把别人的消息当自己发的。
        sender_username = row.get("sender_username") or ""
        if self.self_username and sender_username:
            is_self = sender_username == self.self_username
        else:
            is_self = row.get("sender_id") == 1
        if is_group and not is_self:
            content = strip_group_prefix(content, sender_username)

        return {
            "username": session["username"],
            "local_id": row.get("local_id"),
            "sender": row.get("sender_username") or "",
            "msg_type": msg_type,
            "content": content,
            "create_time": float(row.get("create_time") or 0),
            "sort_seq": int(row.get("sort_seq") or 0),
            "is_self": is_self,
            "mentioned": bool(is_group and not is_self
                              and is_mentioned(content, self.self_nickname)),
            "_is_text": msg_type in TEXT_TYPES and bool(content.strip()),
        }

    # ---------------- 主流程 ----------------
    def sync(self, session_limit: int = 500, per_session: int = 300,
             force: bool = False, stop_event=None) -> dict:
        stats = {
            "会话扫描": 0, "会话更新": 0, "新增消息": 0,
            "非文本跳过": 0, "空正文": 0, "自己发送": 0, "跳过类型": {},
            "未读清单": 0, "联系人标签": 0,
        }

        info = self.source.self_info()
        self.self_username = info.get("username") or ""
        self.self_nickname = info.get("nickname") or ""
        self.store.set_meta("self_username", self.self_username)
        self.store.set_meta("self_nickname", self.self_nickname)

        sessions = self.source.sessions(limit=session_limit)
        known_sessions = {s["username"] for s in self.store.sessions()}
        cutoff = max((float(s.get("last_time") or 0) for s in sessions),
                     default=time.time()) - self.cfg["scope"]["backfill_days"] * 86400
        for session in sessions:
            if stop_event is not None and stop_event.is_set():
                return stats
            if not self.in_scope(session):
                if session["username"] in known_sessions:
                    self.store.upsert_session(**{key: session[key] for key in
                                                ("username", "name", "is_group", "unread", "last_time")})
                continue
            stats["会话扫描"] += 1
            username = session["username"]

            # 成功采集检查点独立于会话显示时间；失败/空结果不会推进。
            known, known_unread = self.store.collection_checkpoint(username)
            last_time = float(session.get("last_time") or 0)
            unread = max(0, int(session.get("unread") or 0))

            self.store.upsert_session(
                username=username,
                name=session.get("name") or username,
                is_group=bool(session.get("is_group")),
                unread=int(session.get("unread") or 0),
                last_time=float(session.get("last_time") or 0),
            )

            if not force and known is not None and last_time == known and unread <= (known_unread or 0):
                continue          # 这个会话没有新动静，跳过拉取

            # unread 包含非文本；同时可能夹着自己的消息，扩展读取直到覆盖未读。
            limit = max(1, per_session, unread)
            while True:
                rows = self.source.messages(username, limit=limit)
                batch = [self.normalize(row, session) for row in rows]
                if (sum(not item["is_self"] and item["msg_type"] != "系统消息" for item in batch) >= unread
                        or len(rows) < limit):
                    break
                if stop_event is not None and stop_event.is_set():
                    return stats
                limit *= 2
            if not rows:
                continue

            # 回填范围只限制历史上下文，未读窗口无论多旧都保留。
            batch.sort(key=lambda m: (m["create_time"], m["sort_seq"], m["local_id"]), reverse=True)
            kept, incoming_count = [], 0
            for item in batch:
                if not item["is_self"] and item["msg_type"] != "系统消息":
                    incoming_count += 1
                if item["create_time"] >= cutoff or incoming_count <= unread:
                    kept.append(item)
            batch = kept
            for item in batch:
                if item["is_self"]:
                    stats["自己发送"] += 1
                    continue
                if not item["_is_text"]:
                    t = item["msg_type"]
                    # 「类型不是文本」和「类型是文本但正文为空」要分开算：
                    # 后者（解析不出正文的文本消息）混进「非文本」会让人看不懂。
                    if t in TEXT_TYPES:
                        stats["空正文"] += 1
                    else:
                        stats["非文本跳过"] += 1
                    stats["跳过类型"][t] = stats["跳过类型"].get(t, 0) + 1

            # 源快照可能只更新了会话库，消息库还不完整；下轮仍需重试。
            complete = incoming_count >= unread
            checkpoint = (username, last_time, unread) if complete else None
            changed = self.store.upsert_messages(batch, checkpoint=checkpoint)
            stats["新增消息"] += changed
            if batch:
                stats["会话更新"] += 1

        if len(sessions) < session_limit:
            self.store.finish_session_scan([s["username"] for s in sessions])

        # 未读清单：精确模式下每次整体重建，保证和微信当前状态一致。
        # 区分「读不到」和「本来就是空的」——全读完了也是有效结果，不能因此回退。
        loader = getattr(self.source, "unread_map", None)
        mapping = None
        if callable(loader):
            try:
                mapping = loader()
            except Exception as e:
                log.warning("读取未读清单失败：%s", e)
                mapping = None
        if isinstance(mapping, dict):
            stats["未读清单"] = self.store.replace_unread(mapping)
            self.store.set_meta("unread_index_ok", "1")
        else:
            self.store.set_meta("unread_index_ok", "0")

        # 微信联系人标签（我们从 extra_buffer 字段 30 里解出来的）
        label_loader = getattr(self.source, "contact_labels", None)
        tags = None
        if callable(label_loader):
            try:
                tags = label_loader()
            except Exception as e:
                log.warning("读取联系人标签失败：%s", e)
        if isinstance(tags, dict):
            stats["联系人标签"] = self.store.replace_contact_tags(tags)

        self.store.set_meta("last_sync", time.time())
        data_dir = getattr(self.source, "_data_dir", "")
        if data_dir:
            self.store.set_meta("source_db_dir", data_dir)
        freshness = getattr(self.source, "freshness", None)
        if callable(freshness):
            self.store.set_meta("source_snapshot_at", freshness()["snapshot_at"])
        return stats
