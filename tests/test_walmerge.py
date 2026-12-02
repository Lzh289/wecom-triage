"""WAL 合并的测试：解析帧、只取已提交部分、按页号解密后覆盖。"""
import json
import os
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from wecom_triage import walmerge as W

PAGE = W.PAGE_SZ


def build_wal(frames, salt=b"12345678", page_size=PAGE):
    """frames: [(页号, 提交时的页数, 页数据)]"""
    head = struct.pack(">IIII", W.WAL_MAGIC[1], 3007000, page_size, 1) + salt
    head += b"\x00" * 8                                    # 校验和占位
    body = b""
    for page_no, db_size, data in frames:
        body += struct.pack(">II", page_no, db_size) + salt + b"\x00" * 8
        body += data
    return head + body


class TestReadFrames(unittest.TestCase):
    def test_parses_frames(self):
        with tempfile.TemporaryDirectory() as d:
            wal = os.path.join(d, "a.db-wal")
            with open(wal, "wb") as f:
                f.write(build_wal([(1, 0, b"a" * PAGE), (2, 5, b"b" * PAGE)]))
            page_size, salt, frames = W.read_frames(wal)
            self.assertEqual(page_size, PAGE)
            self.assertEqual(salt, b"12345678")
            self.assertEqual([f[0] for f in frames], [1, 2])

    def test_stops_at_last_commit(self):
        """提交帧之后还有半截写入时，只取到提交帧为止。"""
        with tempfile.TemporaryDirectory() as d:
            wal = os.path.join(d, "a.db-wal")
            with open(wal, "wb") as f:
                f.write(build_wal([(1, 0, b"a" * PAGE),
                                   (2, 7, b"b" * PAGE),
                                   (3, 0, b"c" * PAGE)]))   # 未提交
            _size, _salt, frames = W.read_frames(wal)
            self.assertEqual([f[0] for f in frames], [1, 2], "未提交的帧不该进结果")

    def test_rejects_foreign_salt(self):
        with tempfile.TemporaryDirectory() as d:
            wal = os.path.join(d, "a.db-wal")
            head = build_wal([])
            frame = (struct.pack(">II", 1, 0) + b"OLDSALTs" + b"\x00" * 8
                     + b"x" * PAGE)
            with open(wal, "wb") as f:
                f.write(head + frame)
            _size, _salt, frames = W.read_frames(wal)
            self.assertEqual(frames, [], "salt 不匹配的帧要丢掉")

    def test_bad_magic(self):
        with tempfile.TemporaryDirectory() as d:
            wal = os.path.join(d, "a.db-wal")
            with open(wal, "wb") as f:
                f.write(b"\x00" * 64)
            self.assertEqual(W.read_frames(wal)[2], [])

    def test_missing_or_empty(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(W.read_frames(os.path.join(d, "nope"))[2], [])
            empty = os.path.join(d, "empty-wal")
            open(empty, "wb").close()
            self.assertEqual(W.read_frames(empty)[2], [])


class TestLoadKeys(unittest.TestCase):
    def test_reads_keys(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "wxwork_keys.json"), "w", encoding="utf-8") as f:
                json.dump({"session.db": {"enc_key": "00112233445566778899aabbccddeeff"}}, f)
            keys = W.load_keys(d)
            self.assertIn("session.db", keys)
            self.assertEqual(len(keys["session.db"]), 16)

    def test_ignores_bad_entries(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "wxwork_keys.json"), "w", encoding="utf-8") as f:
                json.dump({"a.db": {"enc_key": "short"}, "b.db": "nope"}, f)
            self.assertEqual(W.load_keys(d), {})

    def test_missing_file(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(W.load_keys(d), {})


class FakeCrypto:
    """假装解密：把页数据反转，方便断言真的走了「解密后写入」。"""

    @staticmethod
    def decrypt_wxsqlite3_aes128_page(raw_key, page_data, page_no):
        return bytes(reversed(page_data))


class TestMerge(unittest.TestCase):
    def _merge(self, frames, db_pages=3):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = tmp.name
        db_path = os.path.join(d, "session.db")
        with open(db_path, "wb") as f:
            f.write(b"\x00" * (PAGE * db_pages))
        wal_path = os.path.join(d, "session.db-wal")
        with open(wal_path, "wb") as f:
            f.write(build_wal(frames))
        with patch.object(W, "_load_crypto", return_value=FakeCrypto):
            applied = W.merge_into(db_path, wal_path, b"k" * 16, d)
        with open(db_path, "rb") as f:
            return applied, f.read()

    def test_overwrites_page_by_number(self):
        data = bytes([7]) * PAGE
        applied, db = self._merge([(2, 3, data)])
        self.assertEqual(applied, 1)
        page2 = db[PAGE:2 * PAGE]
        self.assertTrue(page2.startswith(b"\x07"), "第 2 页应被 WAL 内容覆盖")
        self.assertEqual(db[:PAGE], b"\x00" * PAGE, "第 1 页不该被动")

    def test_truncates_to_committed_size(self):
        _applied, db = self._merge([(1, 2, bytes([1]) * PAGE)], db_pages=5)
        self.assertEqual(len(db), PAGE * 2, "提交的页数是 2，文件应被截断")

    def test_grows_file_when_needed(self):
        _applied, db = self._merge([(6, 6, bytes([9]) * PAGE)], db_pages=2)
        self.assertEqual(len(db), PAGE * 6)
        self.assertTrue(db[5 * PAGE:6 * PAGE].startswith(b"\x09"))

    def test_no_frames_applies_nothing(self):
        applied, db = self._merge([])
        self.assertEqual(applied, 0)
        self.assertEqual(len(db), PAGE * 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
