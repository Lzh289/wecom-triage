"""把企业微信 WAL 日志里的最新改动合并进解密后的数据库。

为什么需要：企业微信运行期间，新消息只追加到 ``session.db-wal``，
主库文件在它退出并 checkpoint 之前不会更新。解密工具只读主库，
所以「在线时解密」永远落后一截——实测差了 1 小时的未读。

做法（不碰企业微信，也不停它）：
1. 解密工具先解出主库（明文 SQLite）
2. 读出 .db-wal：32 字节头 + 若干帧（24 字节帧头 + 4096 字节页）
3. 每帧的页数据用同一个 key、按帧里的页号解密
4. 按 SQLite 的 WAL 规则只应用「最后一个提交帧」之前的内容，直接覆盖到明文库上

这样即使企业微信正在运行，也能拿到它已经提交的最新数据。
"""
import logging
import os
import struct
import sys

log = logging.getLogger(__name__)

PAGE_SZ = 4096
WAL_MAGIC = (0x377F0682, 0x377F0683)
WAL_HEADER_SZ = 32
FRAME_HEADER_SZ = 24


def load_keys(tool_dir: str) -> dict:
    """读解密工具的 wxwork_keys.json：{文件名: {"enc_key": hex, ...}}。"""
    import json

    path = os.path.join(tool_dir, "wxwork_keys.json")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return {}
    keys = {}
    for name, item in (raw or {}).items():
        key = (item or {}).get("enc_key") if isinstance(item, dict) else None
        if isinstance(key, str) and len(key) == 32:
            keys[name] = bytes.fromhex(key)
    return keys


def _load_crypto(tool_dir: str):
    """从解密工具目录导入它的页解密实现。"""
    if tool_dir not in sys.path:
        sys.path.insert(0, tool_dir)
    import wxwork_crypto  # noqa: E402  （外部工具模块）

    return wxwork_crypto


def read_frames(wal_path: str) -> tuple:
    """解析 WAL，返回 (页大小, salt, [(页号, 数据库页数, 页数据), ...])。

    只保留最后一个提交帧（db_size != 0）之前的帧——和 SQLite 自己的可见性一致。
    """
    try:
        f = open(wal_path, "rb")
    except OSError:
        return 0, None, []
    with f:
        head = f.read(WAL_HEADER_SZ)
        if len(head) < WAL_HEADER_SZ:
            return 0, None, []
        magic = struct.unpack(">I", head[0:4])[0]
        if magic not in WAL_MAGIC:
            return 0, None, []
        page_size = struct.unpack(">I", head[8:12])[0]
        salt = head[16:24]
        if page_size <= 0 or page_size > 65536:
            return 0, None, []
        frames = []
        while True:
            header = f.read(FRAME_HEADER_SZ)
            if len(header) < FRAME_HEADER_SZ:
                break
            page_no, db_size = struct.unpack(">II", header[0:8])
            frame_salt = header[8:16]
            if frame_salt != salt:          # 旧一代 WAL，后面的都不要了
                break
            data = f.read(page_size)
            if len(data) < page_size:
                break
            frames.append((page_no, db_size, data))
    # 截断到最后一次提交
    last_commit = -1
    for index, (_no, db_size, _data) in enumerate(frames):
        if db_size:
            last_commit = index
    if last_commit < 0:
        return page_size, salt, []
    return page_size, salt, frames[: last_commit + 1]


def merge_into(db_path: str, wal_path: str, raw_key: bytes, tool_dir: str) -> int:
    """把 WAL 里已提交的页合并进明文库，返回应用的帧数。"""
    page_size, _salt, frames = read_frames(wal_path)
    if not frames or page_size != PAGE_SZ:
        return 0
    crypto = _load_crypto(tool_dir)

    with open(db_path, "rb") as f:
        db = bytearray(f.read())

    applied = 0
    final_pages = None
    for page_no, db_size, data in frames:
        try:
            plain = crypto.decrypt_wxsqlite3_aes128_page(raw_key, data, page_no)
        except Exception:
            log.warning("WAL 第 %d 页解密失败，停止合并", page_no)
            break
        offset = (page_no - 1) * PAGE_SZ
        if len(db) < offset + PAGE_SZ:
            db.extend(b"\x00" * (offset + PAGE_SZ - len(db)))
        db[offset: offset + PAGE_SZ] = plain
        applied += 1
        if db_size:
            final_pages = db_size

    if final_pages:
        target = final_pages * PAGE_SZ
        if len(db) > target:
            del db[target:]
        elif len(db) < target:
            db.extend(b"\x00" * (target - len(db)))

    if applied:
        with open(db_path, "wb") as f:
            f.write(db)
    return applied


def merge_all(tool_dir: str, live_data_dirs: list) -> dict:
    """对解密目录里的每个库，尝试合并对应的 .db-wal。"""
    snapshot_dir = os.path.join(tool_dir, "wxwork_decrypted")
    keys = load_keys(tool_dir)
    if not keys:
        return {"合并帧数": 0, "合并库数": 0, "跳过": "没有密钥文件"}

    stats = {"合并帧数": 0, "合并库数": 0}
    for name, key in keys.items():
        db_path = os.path.join(snapshot_dir, name)
        if not os.path.isfile(db_path):
            continue
        wal_path = ""
        for live in live_data_dirs:
            candidate = os.path.join(live, name + "-wal")
            if os.path.isfile(candidate):
                wal_path = candidate
                break
        if not wal_path:
            continue
        try:
            applied = merge_into(db_path, wal_path, key, tool_dir)
        except OSError as e:
            log.warning("合并 %s 的 WAL 失败：%s", name, e)
            continue
        if applied:
            stats["合并帧数"] += applied
            stats["合并库数"] += 1
    return stats
