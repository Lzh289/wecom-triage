"""doctor（体检）测试：判断明文/密文、给下一步，不依赖真实微信。"""
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from wecom_triage import doctor
from wecom_triage.store import Store


def _make_encrypted(root, names=("session/session.db",)):
    for rel in names:
        path = os.path.join(root, "db_storage", rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(b"\x9d\x1f\x2a\x3b" * 64)       # 不是 SQLite 头
    return os.path.join(root, "db_storage")


def _make_plain(root, rel="session/session.db"):
    path = os.path.join(root, "db_storage", rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE t (x INTEGER)")
    conn.commit()
    conn.close()
    return os.path.join(root, "db_storage")


class TestFindDbStorage(unittest.TestCase):
    def test_accepts_db_storage_itself(self):
        with tempfile.TemporaryDirectory() as d:
            storage = _make_encrypted(d)
            self.assertEqual(doctor.find_db_storage(storage), storage)

    def test_accepts_account_dir(self):
        with tempfile.TemporaryDirectory() as d:
            storage = _make_encrypted(d)
            self.assertEqual(doctor.find_db_storage(d), storage)

    def test_returns_empty_for_unrelated_dir(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(doctor.find_db_storage(d), "")


class TestInspect(unittest.TestCase):
    def test_encrypted_files_detected(self):
        with tempfile.TemporaryDirectory() as d:
            _make_encrypted(d, ["session/session.db", "message/message_0.db"])
            info = doctor.inspect_data_dir(d)
            self.assertEqual(len(info["databases"]), 2)
            self.assertEqual(len(info["encrypted"]), 2)
            self.assertEqual(info["plaintext"], [])

    def test_plaintext_detected(self):
        with tempfile.TemporaryDirectory() as d:
            _make_plain(d)
            info = doctor.inspect_data_dir(d)
            self.assertEqual(len(info["plaintext"]), 1)
            self.assertEqual(info["encrypted"], [])

    def test_no_db_storage(self):
        with tempfile.TemporaryDirectory() as d:
            info = doctor.inspect_data_dir(d)
            self.assertTrue(info["error"])

    def test_none_path(self):
        self.assertEqual(doctor.inspect_data_dir(None)["databases"], [])


class TestStoreCheck(unittest.TestCase):
    def test_missing_store(self):
        with tempfile.TemporaryDirectory() as d:
            info = doctor.check_store(os.path.join(d, "nope.db"))
            self.assertFalse(info["exists"])

    def test_counts(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "t.db")
            store = Store(path)
            store.upsert_session("wxid_a", "张三", False, 2, 1000)
            store.set_meta("last_sync", "1000")
            store.close()
            info = doctor.check_store(path)
            self.assertTrue(info["exists"])
            self.assertEqual(info["sessions"], 1)
            self.assertEqual(info["unread"], 2)


class TestRun(unittest.TestCase):
    def test_macos_with_encrypted_dir_reports_problem(self):
        with tempfile.TemporaryDirectory() as d:
            storage = _make_encrypted(d)
            with patch.object(sys, "platform", "darwin"):
                result = doctor.run(db_dir=storage, verbose=False)
        self.assertFalse(result["ok"])
        self.assertTrue(any("加密" in p for p in result["problems"]))
        self.assertTrue(result["next_steps"], "要给出下一步")

    def test_macos_with_plaintext_dir_is_ready(self):
        with tempfile.TemporaryDirectory() as d:
            storage = _make_plain(d)
            with patch.object(sys, "platform", "darwin"):
                result = doctor.run(db_dir=storage, verbose=False)
        self.assertTrue(result["ok"], "明文目录应该判定为可用")

    def test_no_dir_reports_problem(self):
        with tempfile.TemporaryDirectory() as d:
            with patch.object(sys, "platform", "darwin"):
                result = doctor.run(db_dir=None, db_path=os.path.join(d, "x.db"),
                                    verbose=False)
        self.assertFalse(result["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
