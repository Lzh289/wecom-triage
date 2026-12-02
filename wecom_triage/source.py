"""企业微信（WeCom / WXWork）数据源。

和微信的区别（实测 2026-12，企微 5.x Windows）：

| | 个人微信 4.x | 企业微信 5.x |
|---|---|---|
| 加密 | SQLCipher 4（每库独立 key + PBKDF2） | **wxSQLite3 AES-128-CBC**（每库一个 16 字节 key，无 HMAC/PBKDF2） |
| 数据位置 | `xwechat_files/<wxid>/db_storage` | `Documents\\WXWork\\<corpid>\\Data` |
| 消息正文 | 明文或 zstd 压缩 | **protobuf 包装**（`content.f1.f2.f1` 才是文本） |

解密同样交给现成工具（wechat-decrypt 的 `find_wxwork_keys.py` + `decrypt_wxwork_db.py`），
本项目只读解密后的库——理由和 macOS 那边一样：手写加密算法出错时产出的是坏数据，
比报错危险得多。

表结构（解密后实测）：

- `session.db :: conversation_table`       会话列表（id 形如 `S:对端_自己`、`R:群号`）
- `session.db :: unread_conversation_table` 每个会话的未读数
- `message.db :: message_table`            所有消息（`content` 是 protobuf）
- `user.db  :: user_table`                 成员（id 是数字，用来解析单聊会话名）
"""
import logging
import os
import re
import sqlite3
import time
from pathlib import Path


class SourceError(RuntimeError):
    """读取企业微信数据失败（找不到库 / 还没解密 / 结构不符）。"""


log = logging.getLogger(__name__)

SQLITE_HEADER = b"SQLite format 3\x00"
DEFAULT_ROOTS = ["~/Documents/WXWork"]

# content_type -> 我们的消息类型
_TYPES = {0: "文本", 2: "富文本", 13: "其他", 14: "其他", 15: "其他"}
_HTML_TAG = re.compile(r"<[^>]+>")

# 只有这两种前缀是真正的聊天：
#   S:<对端>_<自己>  单聊
#   R:<群号>         群聊
# 其余（MAIL / APPROVAL / Y: 待办 / M: 会议 / T: / E: / O: 应用）都是功能标签页，
# 当成聊天会让「私聊加成」把它们排上来，反而干扰排序。
_CHAT_PREFIXES = ("S:", "R:")


# ---------------------------------------------------------------- protobuf
def _read_varint(buf, i):
    shift = 0
    value = 0
    while i < len(buf):
        byte = buf[i]
        i += 1
        value |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return value, i
        shift += 7
    raise ValueError("varint 截断")


def _fields(buf):
    out = []
    i = 0
    while i < len(buf):
        try:
            key, i = _read_varint(buf, i)
            field_no, wire = key >> 3, key & 7
            if wire == 0:
                value, i = _read_varint(buf, i)
                out.append((field_no, 0, value))
            elif wire == 2:
                length, i = _read_varint(buf, i)
                out.append((field_no, 2, bytes(buf[i:i + length])))
                i += length
            elif wire == 5:
                i += 4
            elif wire == 1:
                i += 8
            else:
                break
        except (ValueError, IndexError):
            break          # 真实数据里有不完整的 payload，解析到哪算哪
    return out


def _dig(buf, path):
    cur = buf
    for field_no in path:
        nxt = None
        for no, wire, value in _fields(cur):
            if no == field_no and wire == 2:
                nxt = value
                break
        if nxt is None:
            return None
        cur = nxt
    return cur


def decode_content(blob, content_type: int = 0) -> str:
    """从企微的消息 content 里取出可读文本。

    实测结构：``content -> f1 -> f2 -> f1`` 是正文。
    富文本（content_type=2）里带 HTML 标签，这里顺手去掉。
    """
    if not blob:
        return ""
    raw = bytes(blob)
    text = None
    for path in ((1, 2, 1), (1, 2), (1, 1)):
        got = _dig(raw, path)
        if got:
            try:
                candidate = got.decode("utf-8")
            except UnicodeDecodeError:
                continue
            printable = sum(1 for ch in candidate if ch.isprintable() or ch in "\n\t")
            if candidate and printable / len(candidate) > 0.8:
                text = candidate
                break
    if text is None:
        return ""
    if content_type == 2:
        text = _HTML_TAG.sub("", text)
    return text.strip()


# ---------------------------------------------------------------- 目录
def listdir_retry(path: str, attempts: int = 5) -> list:
    """os.listdir 的 EINTR 重试。

    CPython 不会自动重试 readdir()——PEP 475 只覆盖 read/write/select 等，
    目录流被信号打断后无法安全恢复，于是直接抛 InterruptedError。
    「这次没读完」是瞬时状态，重试即可；权限、不存在之类的重试也没用，
    所以只吞 InterruptedError。
    """
    for i in range(attempts):
        try:
            return os.listdir(path)
        except InterruptedError:
            if i == attempts - 1:
                raise
            log.debug("os.listdir 被信号打断，第 %d 次重试：%s", i + 1, path)
            time.sleep(0.05 * (i + 1))
    return []


def describe_os_error(exc: OSError, path: str = "") -> str:
    """把底层 OSError 翻成用户能照做的说明。"""
    where = path or getattr(exc, "filename", "") or "数据目录"
    if isinstance(exc, InterruptedError):
        return (
            "读取数据目录时被系统打断（重试多次仍失败）。\n"
            "常见原因：杀毒软件实时扫描、网络盘断开、系统正在休眠。\n"
            "请稍后点「重新采集」再试；若持续失败，换成本地固定磁盘上的目录。\n"
            f"路径：{where}"
        )
    if isinstance(exc, PermissionError):
        return (
            "没有权限读取数据目录。\n"
            "检查该目录的访问权限，或把解密结果复制到一个你有权限的目录后重新指定 --db-dir。\n"
            f"路径：{where}"
        )
    return f"读取数据目录失败：{exc}\n路径：{where}"


def find_data_dirs(root: str) -> list:
    """返回所有「含 session.db 的数据目录」。

    兼容三种形态：
      - 原版：``<root>/<corpid>/Data/session.db``
      - 直接指到 Data：``<root>/session.db``
      - 解密工具的扁平输出：``<root>/session.db``（同名不同层级，一样认）
    """
    if not root:
        return []
    root = os.path.expanduser(root)
    if not os.path.isdir(root):
        return []
    if os.path.isfile(os.path.join(root, "session.db")):
        return [root]
    out = []
    for name in sorted(listdir_retry(root)):
        path = os.path.join(root, name)
        if not os.path.isdir(path):
            continue
        if os.path.isfile(os.path.join(path, "session.db")):
            out.append(path)
        elif os.path.isfile(os.path.join(path, "Data", "session.db")):
            out.append(os.path.join(path, "Data"))
    return out


def resolve_db_dir(db_dir: str = None) -> str:
    db_dir = db_dir or os.environ.get("WECOM_DB_DIR")
    # 解密工具目录只从环境变量或当前目录推断，不内置任何作者本机路径。
    tool_dir = os.environ.get("WECOM_TOOL_DIR", "")
    candidates = [os.path.expanduser(db_dir)] if db_dir else [
        *([os.path.join(os.path.expanduser(tool_dir), "wxwork_decrypted")] if tool_dir else []),
        os.path.join(os.getcwd(), "wxwork_decrypted"),
        os.path.join(os.getcwd(), "tools", "wxwork_decrypted"),
        *[os.path.expanduser(p) for p in DEFAULT_ROOTS],
    ]
    for root in candidates:
        if find_data_dirs(root):
            return root
    return os.path.expanduser(db_dir) if db_dir else ""


def is_plaintext_sqlite(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(16) == SQLITE_HEADER
    except OSError:
        return False


# ---------------------------------------------------------------- 数据源
class WeComSource:
    """企业微信只读数据源：找库 → 校验是否已解密 → 按会话/消息表查询。"""

    def __init__(self, db_dir: str = None, workdir: str = None):
        self._db_dir = db_dir
        self._workdir = workdir
        self._data_dir = ""
        self._self_id = ""
        self._names = {}
        self._connected = False
        self._connecting = False      # 重入保护：connect 里会用到 _con()

    # ---------------- 连接 ----------------
    def connect(self):
        if self._connected or self._connecting:
            return
        self._connecting = True
        try:
            try:
                root = resolve_db_dir(self._db_dir)
                dirs = find_data_dirs(root)
            except OSError as e:
                # 别把裸的 [Errno 4] 甩到界面上，用户看不懂也没法处理。
                raise SourceError(describe_os_error(e)) from e
            if not dirs:
                raise SourceError(
                    "没找到企业微信的数据库目录。\n"
                    "默认位置：~/Documents/WXWork/<corpid>/Data\n"
                    "若已解密到别处，用 --db-dir 指向含 session.db 的 Data 目录。"
                )
            self._data_dir = dirs[0]
            encrypted = [
                n for n in ("session.db", "message.db", "user.db")
                if os.path.exists(self._path(n)) and not is_plaintext_sqlite(self._path(n))
            ]
            if encrypted:
                raise SourceError(
                    "数据库还是加密状态（开头不是 SQLite 头），需要先解密。\n"
                    "企微用的是 wxSQLite3 AES-128，现成工具可以处理：\n"
                    "  1) python find_wxwork_keys.py   （需企业微信保持登录运行）\n"
                    "  2) python decrypt_wxwork_db.py\n"
                    "然后：python -m wecom_triage sessions --db-dir <解密后的目录>\n"
                    f"仍在加密的库：{'、'.join(encrypted)}"
                )
            self._load_names()
            self._self_id = self._detect_self_id()
            self._connected = True
            log.info("企业微信数据源就绪：%s", self._data_dir)
            lag = self._stale_seconds()
            if lag > 60:
                log.warning(
                    "解密数据比企业微信原库落后约 %d 分钟——期间的新消息不会出现。\n"
                    "        重新解密一次即可：python decrypt_wxwork_db.py",
                    lag // 60,
                )
        finally:
            self._connecting = False

    def _stale_seconds(self, roots=None) -> float:
        """解密副本比原库旧多少秒。

        「先解密再读取」意味着读到的是**快照**：你解密之后收到的新消息，
        在重新解密之前是看不到的。这里拿原库的文件时间对比，落后就提醒。
        找不到原库（比如换机器、只拷了解密结果）时返回 0，不误报。
        """
        try:
            mine = max((os.path.getmtime(os.path.join(self._data_dir, n))
                        for n in os.listdir(self._data_dir) if n.endswith(".db")),
                       default=0.0)
            target = os.path.realpath(self._data_dir)
            for root in (roots or DEFAULT_ROOTS):
                for data in find_data_dirs(os.path.expanduser(root)):
                    if os.path.realpath(data) == target:
                        continue
                    # 也要算上 -wal：企微运行时新数据只在日志里，
                    # 只看 .db 会误判「快照是新的」。
                    newest = max((os.path.getmtime(os.path.join(data, n))
                                  for n in os.listdir(data)
                                  if n.endswith(".db") or n.endswith("-wal")),
                                 default=0.0)
                    if newest > mine:
                        return newest - mine
        except OSError:
            pass
        return 0.0

    def _path(self, name: str) -> str:
        return os.path.join(self._data_dir, name)

    def freshness(self) -> dict:
        if not self._data_dir:
            return {"snapshot_at": 0, "lag_seconds": 0}
        try:
            timestamp = min(os.path.getmtime(self._path(name))
                            for name in ("session.db", "message.db"))
        except OSError:
            timestamp = 0
        return {"snapshot_at": timestamp, "lag_seconds": self._stale_seconds()}

    def _con(self, name: str):
        self.connect()
        conn = sqlite3.connect(Path(self._path(name)).resolve().as_uri() + "?mode=ro", uri=True)
        conn.text_factory = lambda b: b.decode("utf-8", "ignore")
        conn.row_factory = sqlite3.Row
        return conn

    def _load_names(self):
        """user_table.id(数字) -> 姓名；单聊会话名要靠它解析。"""
        try:
            conn = self._con("user.db")
        except SourceError:
            return
        try:
            for row in conn.execute("SELECT id, name, real_name FROM user_table"):
                if row["id"] is None:
                    continue
                self._names[int(row["id"])] = row["real_name"] or row["name"] or str(row["id"])
        except sqlite3.Error as e:
            log.warning("读取企业微信成员失败：%s", e)
        finally:
            conn.close()

    @staticmethod
    def _split_id(conv_id: str):
        """`S:对端_自己` -> (对端, 自己)；其他前缀返回 (None, None)。"""
        if not conv_id or not conv_id.startswith("S:"):
            return None, None
        body = conv_id[2:]
        if "_" not in body:
            return None, None
        peer, _, me = body.partition("_")
        return peer, me

    # ---------------- 查询 ----------------
    def self_info(self) -> dict:
        """当前登录成员。单聊会话 id 形如 `S:对端_自己`，从里面就能取出自己。"""
        self.connect()
        nickname = self._names.get(int(self._self_id), "") if self._self_id.isdigit() else ""
        return {"username": self._self_id, "nickname": nickname}

    def _detect_self_id(self) -> str:
        try:
            conn = self._con("session.db")
        except SourceError:
            return ""
        try:
            row = conn.execute(
                "SELECT id FROM conversation_table WHERE id LIKE 'S:%' LIMIT 1"
            ).fetchone()
        finally:
            conn.close()
        return self._split_id(row["id"])[1] if row else ""

    def sessions(self, limit: int = 500) -> list:
        conn = self._con("session.db")
        try:
            unread = {r["conversation_id"]: int(r["unread_count"] or 0)
                      for r in conn.execute(
                          "SELECT conversation_id, unread_count FROM unread_conversation_table")}
            rows = conn.execute(
                "SELECT id, name, last_message_time FROM conversation_table "
                "WHERE id LIKE 'S:%' OR id LIKE 'R:%' "
                "ORDER BY last_message_time DESC, id LIMIT ?", (limit,)
            ).fetchall()
        finally:
            conn.close()

        out = []
        for r in rows:
            conv_id = r["id"] or ""
            if not conv_id or not conv_id.startswith(_CHAT_PREFIXES):
                continue                      # 跳过邮箱/待办/会议等功能标签页
            name = (r["name"] or "").strip()
            peer, _ = self._split_id(conv_id)
            if not name and peer and peer.isdigit():
                name = self._names.get(int(peer), peer)
            if not name:
                name = conv_id
            out.append({
                "username": conv_id,                 # 会话 id 当唯一键
                "name": name,
                "is_group": conv_id.startswith("R:"),
                "unread": unread.get(conv_id, 0),
                "last_time": float(r["last_message_time"] or 0),
            })
        return out

    def messages(self, conversation_id: str, limit: int = 300) -> list:
        conn = self._con("message.db")
        try:
            rows = conn.execute(
                "SELECT message_id, sequence, sender_id, content_type, send_time, content "
                "FROM message_table WHERE conversation_id=? "
                "ORDER BY send_time DESC, sequence DESC, message_id DESC LIMIT ?", (conversation_id, limit)
            ).fetchall()
        finally:
            conn.close()

        self_id = self._self_id
        out = []
        for r in rows:
            ctype = int(r["content_type"] or 0)
            text = decode_content(r["content"], ctype)
            sender_id = str(r["sender_id"] or "")
            mtype = _TYPES.get(ctype, "系统消息" if ctype >= 1000 else "其他")
            out.append({
                "local_id": int(r["message_id"] or 0),
                "type": mtype,
                "sender_id": 1 if (self_id and sender_id == self_id) else 2,
                "sender_username": sender_id,
                "create_time": float(r["send_time"] or 0),
                "content": text,
                "sort_seq": int(r["sequence"] or 0),
            })
        return out

    def unread_map(self) -> dict:
        """企微只给了每个会话的未读数，没有逐条清单；这里返回空，让上层按条数推断。"""
        return {}

    def contact_labels(self) -> dict:
        """企业微信没有「联系人标签」这个概念，返回空。"""
        return {}


# ---------------------------------------------------------------- 工厂
def open_source(db_dir: str = None, workdir: str = None) -> WeComSource:
    """创建企业微信只读数据源。"""
    return WeComSource(db_dir=db_dir, workdir=workdir)
