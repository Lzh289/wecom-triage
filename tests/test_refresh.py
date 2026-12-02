"""快照刷新流程的测试（不碰真实企业微信）。"""
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from wecom_triage import refresh as R


def _touch(path, when=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("x")
    if when is not None:
        os.utime(path, (when, when))


class TestWalPending(unittest.TestCase):
    def test_no_wal_is_not_pending(self):
        with tempfile.TemporaryDirectory() as d:
            _touch(os.path.join(d, "session.db"))
            pending, wal_time, db_time = R.wal_pending(d)
            self.assertFalse(pending)
            self.assertEqual(wal_time, 0.0)

    def test_wal_newer_than_db_is_pending(self):
        """企微运行时新消息只在 WAL 里——这就是采集不到的根因。"""
        with tempfile.TemporaryDirectory() as d:
            now = time.time()
            _touch(os.path.join(d, "session.db"), now - 3600)
            _touch(os.path.join(d, "session.db-wal"), now)
            pending, wal_time, db_time = R.wal_pending(d)
            self.assertTrue(pending)
            self.assertGreater(wal_time, db_time)

    def test_wal_older_than_db_is_not_pending(self):
        with tempfile.TemporaryDirectory() as d:
            now = time.time()
            _touch(os.path.join(d, "session.db"), now)
            _touch(os.path.join(d, "session.db-wal"), now - 600)
            self.assertFalse(R.wal_pending(d)[0])

    def test_empty_dir(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(R.wal_pending(d)[0])


class TestDiscovery(unittest.TestCase):
    def test_find_tool_dir_from_env(self):
        with tempfile.TemporaryDirectory() as d:
            _touch(os.path.join(d, "decrypt_wxwork_db.py"))
            with patch.dict(os.environ, {"WECOM_TOOL_DIR": d}):
                self.assertEqual(R.find_tool_dir(), d)

    def test_find_tool_dir_missing(self):
        with patch.dict(os.environ, {"WECOM_TOOL_DIR": r"D:\no\such\dir"}):
            self.assertEqual(R.find_tool_dir(), "")

    def test_find_live_data_dirs(self):
        with tempfile.TemporaryDirectory() as d:
            data = os.path.join(d, "1688857833626157", "Data")
            os.makedirs(data)
            _touch(os.path.join(data, "session.db"))
            self.assertEqual(R.find_live_data_dirs(d), [data])

    def test_find_live_data_dirs_empty(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(R.find_live_data_dirs(d), [])


class TestSnapshotLag(unittest.TestCase):
    def test_lag_uses_wal_time(self):
        """快照比 WAL 旧多少——只看主库会误判成「新鲜」。"""
        with tempfile.TemporaryDirectory() as tool:
            with tempfile.TemporaryDirectory() as live:
                now = time.time()
                snap = os.path.join(tool, R.SNAPSHOT_NAME, "session.db")
                _touch(snap, now - 3600)
                data = os.path.join(live, "corp", "Data")
                os.makedirs(data)
                _touch(os.path.join(data, "session.db"), now - 7200)
                _touch(os.path.join(data, "session.db-wal"), now)
                with patch.object(R, "find_live_data_dirs", return_value=[data]):
                    lag = R.snapshot_lag(tool)
                self.assertIsNotNone(lag)
                self.assertGreater(lag, 3000)

    def test_no_snapshot_returns_none(self):
        with tempfile.TemporaryDirectory() as tool:
            self.assertIsNone(R.snapshot_lag(tool))


class TestRefreshGuards(unittest.TestCase):
    def test_missing_tool_returns_error(self):
        with patch.object(R, "find_tool_dir", return_value=""):
            self.assertEqual(R.refresh(quiet=True), 1)

    def test_missing_data_dir_returns_error(self):
        with tempfile.TemporaryDirectory() as d:
            _touch(os.path.join(d, "decrypt_wxwork_db.py"))
            with patch.object(R, "find_tool_dir", return_value=d):
                with patch.object(R, "find_live_data_dirs", return_value=[]):
                    self.assertEqual(R.refresh(quiet=True), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
