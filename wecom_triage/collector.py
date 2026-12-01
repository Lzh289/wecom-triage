"""采集器：把微信本地库的增量消息落到自己的 SQLite 里。

设计要点：
1. 只读：不发送、不抢焦点、不驱动 UI。
2. 增量：只有 `last_time` 变过的会话才去拉消息，避免每轮全量扫库。
3. 可测：`source` 是鸭子类型的，测试里传假对象即可，不需要真的微信。
4. 诚实计数：非文本消息（语音/图片/表情）现在读不了，但要**统计数量**，
   这样前端才能说「另有 3 条语音暂未识别」，而不是假装它们不存在。
"""
import logging
import time

log = logging.getLogger(__name__)

# 目前只处理文本类消息。语音/图片/表情等属于高级功能，先记录数量不落地。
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
        scope = self.cfg.get("scope") or {}
        name = session.get("name") or ""
        username = session.get("username") or ""
        exclude = scope.get("exclude") or []
        if name in exclude or username in exclude:
            return False
        if scope.get("exclude_official_accounts", True) and is_official_account(username):
            return False
        allowed = scope.get("groups") if session.get("is_group") else scope.get("contacts")
        allowed = allowed or []
        if "*" in allowed:
            return True
        return name in allowed or username in allowed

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
             force: bool = False) -> dict:
        stats = {
            "会话扫描": 0, "会话更新": 0, "新增消息": 0,
            "非文本跳过": 0, "自己发送": 0, "跳过类型": {},
            "未读清单": 0, "联系人标签": 0,
        }

        info = self.source.self_info()
        self.self_username = info.get("username") or ""
        self.self_nickname = info.get("nickname") or ""
        self.store.set_meta("self_username", self.self_username)
        self.store.set_meta("self_nickname", self.self_nickname)

        sessions = self.source.sessions(limit=session_limit)
        for session in sessions:
            if not self.in_scope(session):
                continue
            stats["会话扫描"] += 1
            username = session["username"]

            # 必须先读旧的 last_time，再写新的：顺序反了会导致每轮都被
            # 判定为「无变化」而永远拉不到消息（这个 bug 被单测抓到过）。
            known = self.store.session_last_time(username)

            self.store.upsert_session(
                username=username,
                name=session.get("name") or username,
                is_group=bool(session.get("is_group")),
                unread=int(session.get("unread") or 0),
                last_time=float(session.get("last_time") or 0),
            )

            if not force and known and float(session.get("last_time") or 0) <= known:
                continue          # 这个会话没有新动静，跳过拉取

            rows = self.source.messages(username, limit=per_session)
            if not rows:
                continue

            batch, skipped_here = [], 0
            for row in rows:
                item = self.normalize(row, session)
                if item["is_self"]:
                    stats["自己发送"] += 1
                    batch.append(item)        # 自己发的要存，用于判断「我已回过」
                    continue
                if not item["_is_text"]:
                    stats["非文本跳过"] += 1
                    skipped_here += 1
                    t = item["msg_type"]
                    stats["跳过类型"][t] = stats["跳过类型"].get(t, 0) + 1
                    continue
                batch.append(item)

            changed = self.store.upsert_messages(batch)
            stats["新增消息"] += changed
            if changed or skipped_here:
                stats["会话更新"] += 1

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
        return stats
