"""企业微信数据源测试。

用一份结构仿真的明文库跑通整条链路——不需要真的企业微信、不需要解密。
真实的加密/解密交给现成工具（见 wecom_source 模块文档）。
"""
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from wecom_triage import config as cfgmod
from wecom_triage.collector import Collector
from wecom_triage.pipeline import build_sessions
from wecom_triage.source import open_source
from wecom_triage.store import Store
from wecom_triage.source import (
    SourceError, WeComSource, decode_content, describe_os_error, find_data_dirs,
    is_plaintext_sqlite, listdir_retry, resolve_db_dir,
)


# ---------------------------------------------------------------- protobuf 编码
def _varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _field(field_no, payload: bytes):
    return _varint((field_no << 3) | 2) + _varint(len(payload)) + payload


def wrap_text(text: str) -> bytes:
    """按实测结构造 content：f1 -> f2 -> f1 = 文本。"""
    inner = _field(1, _varint(0)) + _field(2, _field(1, text.encode("utf-8")))
    return _field(1, inner)


class TestDecodeContent(unittest.TestCase):
    def test_text_message(self):
        self.assertEqual(decode_content(wrap_text("在吗")), "在吗")

    def test_rich_text_strips_html(self):
        blob = wrap_text('你好 <a href="https://x">链接</a>')
        self.assertEqual(decode_content(blob, content_type=2), "你好 链接")

    def test_empty_and_garbage(self):
        self.assertEqual(decode_content(b""), "")
        self.assertEqual(decode_content(b"\xff\xff\xff"), "")

    def test_truncated_payload_is_safe(self):
        """真实数据里有不完整的 payload，不能因此抛异常。"""
        blob = _field(1, b"\x0a\xff")          # 声称很长但没数据
        self.assertEqual(decode_content(blob), "")


class TestDiscovery(unittest.TestCase):
    def test_finds_data_dir(self):
        with tempfile.TemporaryDirectory() as d:
            data = os.path.join(d, "1688850000999999", "Data")
            os.makedirs(data)
            sqlite3.connect(os.path.join(data, "session.db")).close()
            self.assertEqual(find_data_dirs(d), [data])

    def test_accepts_flat_decrypted_dir(self):
        """解密工具的扁平输出（session.db 直接在根下）也要认。"""
        with tempfile.TemporaryDirectory() as d:
            sqlite3.connect(os.path.join(d, "session.db")).close()
            self.assertEqual(find_data_dirs(d), [d])

    def test_resolve_returns_parent(self):
        with tempfile.TemporaryDirectory() as d:
            data = os.path.join(d, "corp", "Data")
            os.makedirs(data)
            sqlite3.connect(os.path.join(data, "session.db")).close()
            self.assertEqual(resolve_db_dir(d), d)

    def test_plaintext_check(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "a.db")
            conn = sqlite3.connect(p)
            conn.execute("CREATE TABLE t (x)")
            conn.commit()
            conn.close()
            self.assertTrue(is_plaintext_sqlite(p))
            with open(os.path.join(d, "enc.db"), "wb") as f:
                f.write(b"\x2e\x64\x33" + b"\x00" * 20)
            self.assertFalse(is_plaintext_sqlite(os.path.join(d, "enc.db")))


def build_fake_wecom(root):
    """造一份「已解密」的企业微信 Data 目录。"""
    data = os.path.join(root, "1688850000999999", "Data")
    os.makedirs(data)

    s = sqlite3.connect(os.path.join(data, "session.db"))
    s.execute("CREATE TABLE conversation_table ("
              "con_numeric_id INTEGER PRIMARY KEY, id TEXT, name TEXT,"
              "last_message_time REAL)")
    s.execute("CREATE TABLE unread_conversation_table ("
              "conversation_id TEXT, begin_cursor INT, current_cursor INT, unread_count INT)")
    s.execute("INSERT INTO conversation_table VALUES (1, 'S:1688850000000001_1688850000999999', '', 2000)")
    s.execute("INSERT INTO conversation_table VALUES (2, 'R:12345678901234', '项目组', 3000)")
    s.execute("INSERT INTO conversation_table VALUES (3, 'MAIL', '企业邮箱', 4000)")
    s.execute("INSERT INTO unread_conversation_table VALUES ('S:1688850000000001_1688850000999999', 0, 0, 2)")
    s.execute("INSERT INTO unread_conversation_table VALUES ('R:12345678901234', 0, 0, 1)")
    s.commit()
    s.close()

    u = sqlite3.connect(os.path.join(data, "user.db"))
    u.execute("CREATE TABLE user_table (id INTEGER, name TEXT, real_name TEXT)")
    u.execute("INSERT INTO user_table VALUES (1688850000000001, '张三', '')")
    u.execute("INSERT INTO user_table VALUES (1688850000999999, '我自己', '')")
    u.commit()
    u.close()

    m = sqlite3.connect(os.path.join(data, "message.db"))
    m.execute("CREATE TABLE message_table (message_id INTEGER, sequence INT, sender_id INT,"
              " conversation_id TEXT, content_type INT, send_time REAL, content BLOB)")
    rows = [
        (101, 1000, 1688850000000001, "S:1688850000000001_1688850000999999", 0, 1900,
         wrap_text("急！合同今天能发我吗？")),
        (102, 1001, 1688850000999999, "S:1688850000000001_1688850000999999", 0, 1950,
         wrap_text("好的我看看")),
        (103, 2000, 1688850000000002, "R:12345678901234", 0, 2900,
         wrap_text("@我 这个接口什么时候能好？")),
        (104, 2001, 1688850000000002, "R:12345678901234", 1002, 2950, b"\x08\x01"),
    ]
    m.executemany("INSERT INTO message_table VALUES (?,?,?,?,?,?,?)", rows)
    m.commit()
    m.close()
    return data


class TestWeComSource(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.root = self._dir.name
        self.data = build_fake_wecom(self.root)
        self.src = WeComSource(db_dir=self.root)

    def tearDown(self):
        self._dir.cleanup()

    def test_connect(self):
        self.src.connect()

    def test_self_info(self):
        info = self.src.self_info()
        self.assertEqual(info["username"], "1688850000999999")
        self.assertEqual(info["nickname"], "我自己")

    def test_sessions_skips_system_tabs(self):
        rows = self.src.sessions()
        ids = {r["username"] for r in rows}
        self.assertIn("R:12345678901234", ids)
        self.assertIn("S:1688850000000001_1688850000999999", ids)
        self.assertNotIn("MAIL", ids, "邮箱/待办这类功能标签页不应算作会话")

    def test_session_name_resolved_for_single_chat(self):
        rows = {r["username"]: r for r in self.src.sessions()}
        s = rows["S:1688850000000001_1688850000999999"]
        self.assertEqual(s["name"], "张三", "单聊会话名要能通过 user_table 解析出来")
        self.assertFalse(s["is_group"])
        self.assertEqual(s["unread"], 2)

    def test_group_flag(self):
        rows = {r["username"]: r for r in self.src.sessions()}
        g = rows["R:12345678901234"]
        self.assertTrue(g["is_group"])
        self.assertEqual(g["name"], "项目组")

    def test_messages_decoded(self):
        msgs = self.src.messages("S:1688850000000001_1688850000999999")
        self.assertEqual(len(msgs), 2)
        texts = [m["content"] for m in msgs]
        self.assertIn("急！合同今天能发我吗？", texts)

    def test_own_message_marked(self):
        msgs = self.src.messages("S:1688850000000001_1688850000999999")
        mine = [m for m in msgs if m["content"] == "好的我看看"][0]
        self.assertEqual(mine["sender_id"], 1, "自己发的消息应标记为 1，供上层过滤")

    def test_encrypted_dir_gives_clear_error(self):
        with tempfile.TemporaryDirectory() as d:
            data = os.path.join(d, "corp", "Data")
            os.makedirs(data)
            with open(os.path.join(data, "session.db"), "wb") as f:
                f.write(b"\x2e\x64\x33" + b"\x00" * 4000)
            with self.assertRaises(Exception) as ctx:
                WeComSource(db_dir=d).connect()
            self.assertIn("需要先解密", str(ctx.exception))

    def test_factory_returns_wecom_source(self):
        src = open_source(db_dir=self.root)
        self.assertIsInstance(src, WeComSource)


class TestStaleness(unittest.TestCase):
    """「先解密再读取」读的是快照，过期了要能提醒用户。"""

    def test_detects_stale_snapshot(self):
        with tempfile.TemporaryDirectory() as d:
            live_root = os.path.join(d, "live")
            dec = build_fake_wecom(os.path.join(d, "dec"))
            # 造一个「原库」，mtime 比解密副本新
            live = os.path.join(live_root, "1688850000999999", "Data")
            os.makedirs(live)
            for name in ("session.db", "message.db"):
                with open(os.path.join(live, name), "wb") as f:
                    f.write(b"\x2e\x64\x33" + b"\x00" * 64)
            future = os.path.getmtime(dec) + 600
            for name in ("session.db", "message.db"):
                os.utime(os.path.join(live, name), (future, future))

            src = WeComSource(db_dir=dec)
            src.connect()                       # 先连上，_data_dir 才有值
            lag = src._stale_seconds(roots=[live_root])
            self.assertGreater(lag, 500, "原库更新时应该检测出落后")

    def test_fresh_snapshot_is_not_stale(self):
        with tempfile.TemporaryDirectory() as d:
            dec = build_fake_wecom(os.path.join(d, "dec"))
            src = WeComSource(db_dir=dec)
            src.connect()
            self.assertEqual(src._stale_seconds(roots=[os.path.join(d, "nonexistent")]), 0.0)

    def test_missing_root_does_not_raise(self):
        with tempfile.TemporaryDirectory() as d:
            dec = build_fake_wecom(os.path.join(d, "dec"))
            src = WeComSource(db_dir=dec)
            src.connect()
            self.assertEqual(src._stale_seconds(roots=[]), 0.0)


class TestWeComPipeline(unittest.TestCase):
    def test_end_to_end(self):
        with tempfile.TemporaryDirectory() as d:
            root = os.path.join(d, "wecom")
            build_fake_wecom(root)
            store = Store(os.path.join(d, "t.db"))
            try:
                cfg = cfgmod.normalize({"assignments": {"1688850000000001": "老板"}})
                src = WeComSource(db_dir=root)
                stats = Collector(src, store, cfg).sync()
                self.assertGreater(stats["新增消息"], 0)
                sessions = build_sessions(store, cfg, now=2100.0)
                self.assertEqual(len(sessions), 2)
                names = {s.name for s in sessions}
                self.assertIn("张三", names)
                self.assertIn("项目组", names)
            finally:
                store.close()


class TestInterruptedDirectoryScan(unittest.TestCase):
    """os.listdir 可能被信号打断（EINTR），一次失败不该让整次采集挂掉。"""

    def _flaky(self, failures):
        real = os.listdir
        state = {"n": 0}

        def inner(path):
            state["n"] += 1
            if state["n"] <= failures:
                raise InterruptedError(4, "Interrupted system call", path)
            return real(path)

        return inner, state

    def test_retries_transient_eintr(self):
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, "a"), "w").close()
            flaky, state = self._flaky(2)
            with patch("wecom_triage.source.os.listdir", side_effect=flaky):
                self.assertEqual(listdir_retry(d), ["a"])
            self.assertEqual(state["n"], 3, "前两次失败后第三次应成功")

    def test_gives_up_and_raises(self):
        with tempfile.TemporaryDirectory() as d:
            flaky, state = self._flaky(99)
            with patch("wecom_triage.source.os.listdir", side_effect=flaky):
                with self.assertRaises(InterruptedError):
                    listdir_retry(d, attempts=3)
            self.assertEqual(state["n"], 3)

    def test_find_data_dirs_survives_one_interruption(self):
        with tempfile.TemporaryDirectory() as d:
            data = os.path.join(d, "corp", "Data")
            os.makedirs(data)
            open(os.path.join(data, "session.db"), "w").close()
            flaky, _ = self._flaky(1)
            with patch("wecom_triage.source.os.listdir", side_effect=flaky):
                self.assertEqual(find_data_dirs(d), [data])

    def test_connect_reports_actionable_error(self):
        """重试仍失败时给能照做的说明，而不是裸的 Errno 4。"""
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "corp", "Data"))
            open(os.path.join(d, "corp", "Data", "session.db"), "w").close()
            flaky, _ = self._flaky(99)
            with patch("wecom_triage.source.os.listdir", side_effect=flaky):
                with self.assertRaises(SourceError) as ctx:
                    WeComSource(db_dir=d).connect()
            msg = str(ctx.exception)
            self.assertIn("被系统打断", msg)
            self.assertNotIn("Errno 4", msg)

    def test_permission_error_hint(self):
        msg = describe_os_error(PermissionError(1, "Operation not permitted", "/x"))
        self.assertIn("没有权限", msg)
        self.assertIn("/x", msg)

    def test_only_eintr_is_retried(self):
        with tempfile.TemporaryDirectory() as d:
            def boom(path):
                raise PermissionError(1, "Operation not permitted", path)
            with patch("wecom_triage.source.os.listdir", side_effect=boom):
                with self.assertRaises(PermissionError):
                    listdir_retry(d)


if __name__ == "__main__":
    unittest.main(verbosity=2)
