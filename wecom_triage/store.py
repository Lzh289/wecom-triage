"""SQLite 持久化：会话、消息、程序侧已处理状态。

为什么需要自己存一份：
- 微信本地库没有「逐条已读」字段，`session.db` 只有一个 `unread_count` 计数。
- 手机端读过的消息，PC 端不一定同步。
- 所以「哪些消息我还没处理」只能由本程序自己维护 —— 这就是 handled_at。

表结构刻意保持扁平，方便以后换成任何存储后端。
"""
import os
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    username   TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    is_group   INTEGER NOT NULL DEFAULT 0,
    unread     INTEGER NOT NULL DEFAULT 0,
    last_time  REAL NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT 0,
    ignored_at REAL
);

CREATE TABLE IF NOT EXISTS messages (
    username    TEXT NOT NULL,
    local_id    INTEGER NOT NULL,
    sender      TEXT,
    msg_type    TEXT,
    content     TEXT,
    create_time REAL NOT NULL DEFAULT 0,
    sort_seq    INTEGER NOT NULL DEFAULT 0,
    is_self     INTEGER NOT NULL DEFAULT 0,
    mentioned   INTEGER NOT NULL DEFAULT 0,
    handled_at  REAL,
    PRIMARY KEY (username, local_id)
);

CREATE INDEX IF NOT EXISTS idx_messages_time ON messages (username, create_time);
CREATE INDEX IF NOT EXISTS idx_messages_unhandled ON messages (handled_at, is_self);

CREATE TABLE IF NOT EXISTS unread (
    username TEXT NOT NULL,
    local_id INTEGER NOT NULL,
    PRIMARY KEY (username, local_id)
);

CREATE TABLE IF NOT EXISTS contact_tags (
    username TEXT NOT NULL,
    tag      TEXT NOT NULL,
    PRIMARY KEY (username, tag)
);

CREATE TABLE IF NOT EXISTS meta (
    k TEXT PRIMARY KEY,
    v TEXT
);
"""


class Store:
    def __init__(self, path: str = "wecom_triage.db"):
        self.path = path
        directory = os.path.dirname(os.path.abspath(path))
        if directory:
            os.makedirs(directory, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False, timeout=10.0)  # 挂件/面板可能同时写，等锁而不是直接报 database is locked
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(SCHEMA)
        self._migrate()
        self._conn.commit()

    def _migrate(self) -> None:
        """给旧库补上后来新增的列，避免升级时要求用户删库重建。"""
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(sessions)")}
        if "ignored_at" not in cols:
            self._conn.execute("ALTER TABLE sessions ADD COLUMN ignored_at REAL")
        for name, declaration in (("collected_time", "REAL"),
                                  ("collected_unread", "INTEGER"),
                                  ("active", "INTEGER NOT NULL DEFAULT 1")):
            if name not in cols:
                self._conn.execute(f"ALTER TABLE sessions ADD COLUMN {name} {declaration}")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_window "
                           "ON messages(username, is_self, create_time, sort_seq, local_id)")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---------------- 会话 ----------------
    def upsert_session(self, username: str, name: str, is_group: bool,
                       unread: int, last_time: float) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO sessions (username, name, is_group, unread, last_time, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(username) DO UPDATE SET
                    name=excluded.name,
                    is_group=excluded.is_group,
                    unread=excluded.unread,
                    last_time=excluded.last_time,
                    updated_at=excluded.updated_at,
                    active=1
                """,
                (username, name, int(bool(is_group)), int(unread or 0), float(last_time or 0), now),
            )
            self._conn.commit()

    def session_last_time(self, username: str) -> float:
        with self._lock:
            row = self._conn.execute(
                "SELECT last_time FROM sessions WHERE username=?", (username,)
            ).fetchone()
        return float(row["last_time"]) if row else 0.0

    def collection_checkpoint(self, username: str):
        with self._lock:
            row = self._conn.execute(
                "SELECT collected_time, collected_unread FROM sessions WHERE username=?",
                (username,),
            ).fetchone()
        return tuple(row) if row else (None, None)

    def finish_session_scan(self, usernames: list) -> None:
        """仅在完整扫描后标记已从源库消失的会话，截断扫描不能据此删除会话。"""
        seen = set(usernames)
        with self._lock, self._conn:
            rows = self._conn.execute("SELECT username FROM sessions").fetchall()
            self._conn.executemany("UPDATE sessions SET active=? WHERE username=?",
                                   [(int(r[0] in seen), r[0]) for r in rows])

    def sessions(self) -> list:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM sessions WHERE active=1 ORDER BY last_time DESC, username"
            ).fetchall()
        return [dict(r) for r in rows]

    def resolve(self, name_or_username: str) -> str:
        """把会话显示名解析成 username；已是 username 则原样返回。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT username FROM sessions WHERE username=? OR name=? LIMIT 1",
                (name_or_username, name_or_username),
            ).fetchone()
        return row["username"] if row else name_or_username

    # ---------------- 消息 ----------------
    def upsert_messages(self, rows: list, checkpoint=None) -> int:
        """批量更新元数据并原子推进成功检查点，不覆盖 handled_at；返回实际新增数。"""
        if not rows and checkpoint is None:
            return 0
        payload = [
            (
                r["username"], int(r["local_id"]), r.get("sender") or "",
                r.get("msg_type") or "", r.get("content") or "",
                float(r.get("create_time") or 0), int(r.get("sort_seq") or 0),
                int(bool(r.get("is_self"))), int(bool(r.get("mentioned"))),
            )
            for r in rows
        ]
        with self._lock, self._conn:
            usernames = list({r["username"] for r in rows})
            count_sql = "SELECT COUNT(*) FROM messages WHERE username IN (" + ",".join("?" for _ in usernames) + ")"
            before = self._conn.execute(count_sql, usernames).fetchone()[0]
            self._conn.executemany(
                """
                INSERT INTO messages
                    (username, local_id, sender, msg_type, content, create_time,
                     sort_seq, is_self, mentioned)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(username, local_id) DO UPDATE SET
                    content=excluded.content,
                    msg_type=excluded.msg_type,
                    mentioned=excluded.mentioned,
                    sender=excluded.sender,
                    create_time=excluded.create_time,
                    sort_seq=excluded.sort_seq,
                    is_self=excluded.is_self
                """,
                payload,
            )
            if checkpoint is not None:
                username, last_time, unread = checkpoint
                self._conn.execute(
                    "UPDATE sessions SET collected_time=?, collected_unread=? WHERE username=?",
                    (last_time, unread, username),
                )
            return self._conn.execute(count_sql, usernames).fetchone()[0] - before

    def unhandled(self, username: str = None) -> list:
        """未处理的消息（不含自己发的），按时间正序。"""
        sql = ("SELECT * FROM messages WHERE is_self=0 AND handled_at IS NULL")
        args = []
        if username:
            sql += " AND username=?"
            args.append(username)
        sql += " ORDER BY create_time ASC, sort_seq ASC, local_id ASC"
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows]

    def incoming(self, username: str = None, limit: int = None, exact: bool = False) -> list:
        """对方发来的全部消息（不含自己），按时间正序，**不做任何「已读/已处理」过滤**。

        为什么需要它：判定「未读」要用微信自己的 unread 计数去切最后 N 条，
        如果先按 handled_at 过滤，切片窗口就会错位。
        """
        sql = "SELECT * FROM messages WHERE is_self=0 AND COALESCE(msg_type, '') != '系统消息'"
        args = []
        if username:
            sql += " AND username=?"
            args.append(username)
        if exact:
            sql += (" AND EXISTS (SELECT 1 FROM unread u WHERE u.username=messages.username"
                    " AND u.local_id=messages.local_id)")
        sql += " ORDER BY create_time DESC, sort_seq DESC, local_id DESC"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [dict(r) for r in reversed(rows)]

    def messages_of(self, username: str, limit: int = 50) -> list:
        """某个会话最近的原始消息（含自己发的），新的在后。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM messages WHERE username=? "
                "ORDER BY create_time DESC, sort_seq DESC, local_id DESC LIMIT ?",
                (username, limit),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    # ---------------- 未读清单（精确模式） ----------------
    def replace_unread(self, mapping: dict) -> int:
        """整体替换未读清单。每次采集后重建，保证和微信一致。"""
        with self._lock:
            self._conn.execute("DELETE FROM unread")
            rows = [(u, int(lid)) for u, ids in (mapping or {}).items() for lid in ids]
            if rows:
                self._conn.executemany(
                    "INSERT OR IGNORE INTO unread (username, local_id) VALUES (?, ?)", rows
                )
            self._conn.commit()
            return len(rows)

    def unread_ids(self, username: str) -> set:
        with self._lock:
            rows = self._conn.execute(
                "SELECT local_id FROM unread WHERE username=?", (username,)
            ).fetchall()
        return {int(r["local_id"]) for r in rows}

    # ---------------- 微信联系人标签 ----------------
    def replace_contact_tags(self, mapping: dict) -> int:
        with self._lock:
            self._conn.execute("DELETE FROM contact_tags")
            rows = [(u, t) for u, tags in (mapping or {}).items() for t in tags]
            if rows:
                self._conn.executemany(
                    "INSERT OR IGNORE INTO contact_tags (username, tag) VALUES (?, ?)", rows
                )
            self._conn.commit()
            return len(rows)

    def tags_of(self, username: str) -> list:
        """按写入顺序返回标签。

        顺序很重要：微信里「舅舅」的标签是 "1,4"（舅舅 + 非同学），
        乱序取第一个会把家人分到「非同学」这种泛标签上。
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT tag FROM contact_tags WHERE username=? ORDER BY rowid", (username,)
            ).fetchall()
        return [r["tag"] for r in rows]

    def ignore_session(self, username: str, ts: float = None) -> None:
        """在本机忽略该会话当前的未读（微信里仍算未读）。

        之后再来的新消息时间戳更晚，会自动重新出现。
        ts 可显式指定忽略时间点（便于测试与补录）。
        """
        with self._lock:
            self._conn.execute(
                "UPDATE sessions SET ignored_at=? WHERE username=?",
                (float(ts if ts is not None else time.time()), username),
            )
            self._conn.commit()

    def last_self_time(self, username: str) -> float:
        """该会话里我自己最后一次发言的时间——用于判断「我已经回过」。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT MAX(create_time) AS t FROM messages WHERE username=? AND is_self=1",
                (username,),
            ).fetchone()
        return float(row["t"]) if row and row["t"] else 0.0

    def last_self_key(self, username: str) -> tuple:
        with self._lock:
            row = self._conn.execute(
                "SELECT create_time, sort_seq, local_id FROM messages "
                "WHERE username=? AND is_self=1 "
                "ORDER BY create_time DESC, sort_seq DESC, local_id DESC LIMIT 1",
                (username,),
            ).fetchone()
        return tuple(row) if row else (0, 0, 0)

    def mark_handled(self, username: str, local_ids: list = None) -> int:
        """标记为已处理。不传 local_ids 则把该会话所有未处理消息都标记掉。"""
        now = time.time()
        with self._lock:
            if local_ids:
                marks = ",".join("?" * len(local_ids))
                cur = self._conn.execute(
                    f"UPDATE messages SET handled_at=? WHERE username=? AND local_id IN ({marks})",
                    (now, username, *local_ids),
                )
            else:
                cur = self._conn.execute(
                    "UPDATE messages SET handled_at=? WHERE username=? AND handled_at IS NULL",
                    (now, username),
                )
            self._conn.commit()
            return cur.rowcount

    # ---------------- 元数据 ----------------
    def set_meta(self, key: str, value) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO meta (k, v) VALUES (?, ?) "
                "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                (key, str(value)),
            )
            self._conn.commit()

    def get_meta(self, key: str, default=None):
        with self._lock:
            row = self._conn.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
        return row["v"] if row else default

    # ---------------- 统计 ----------------
    def stats(self) -> dict:
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) AS c FROM messages").fetchone()["c"]
            unhandled = self._conn.execute(
                "SELECT COUNT(*) AS c FROM messages WHERE is_self=0 AND handled_at IS NULL"
            ).fetchone()["c"]
            sessions = self._conn.execute("SELECT COUNT(*) AS c FROM sessions").fetchone()["c"]
        return {"消息总数": total, "未处理": unhandled, "会话数": sessions}
