"""体检：配置、数据源、本地缓存逐项检查，直接给出可照做的下一步。

存在的意义：用户（尤其是 macOS 用户）拿到的是别人电脑上的报错，
看不到「为什么失败」。这个命令把判断过程摊开，并给出具体命令。
"""
import os
import sqlite3
import sys
import time

SQLITE_HEADER = b"SQLite format 3\x00"
MAC_DEFAULT_ROOT = "~/Documents/WXWork"
TOOLS_HINT = (
    "  · 用 wechat-decrypt 的 find_wxwork_keys.py + decrypt_wxwork_db.py\n"
    "    导出 wxwork_decrypted 目录\n"
    "  · 设好 WECOM_TOOL_DIR 后，start.bat 会自动解密并合并 WAL"
)


def is_plaintext_sqlite(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(16) == SQLITE_HEADER
    except OSError:
        return False


def find_db_storage(path: str) -> str:
    """在给定路径里找 db_storage 目录：本身 / 子目录 / 账号目录都能认。"""
    if not path:
        return ""
    path = os.path.expanduser(path)
    if not os.path.isdir(path):
        return ""
    if os.path.basename(path.rstrip("/\\")) == "db_storage":
        return path
    direct = os.path.join(path, "db_storage")
    if os.path.isdir(direct):
        return direct
    try:
        for name in sorted(os.listdir(path)):
            nested = os.path.join(path, name, "db_storage")
            if os.path.isdir(nested):
                return nested
    except OSError:
        return ""
    return ""


def walk_databases(base: str) -> list:
    out = []
    for dirpath, dirs, names in os.walk(base):
        dirs[:] = [d for d in dirs if d != "migrate"]
        for name in names:
            if name.endswith(".db") and not name.endswith(("-wal", "-shm")):
                out.append(os.path.join(dirpath, name))
        if len(out) > 400:          # 防御：不要在一棵大树上卡死
            break
    return out


def inspect_data_dir(path: str) -> dict:
    """检查一个数据目录：找到几个库、哪些是明文、哪些还是密文。"""
    result = {"path": os.path.expanduser(path) if path else "",
              "db_storage": "", "databases": [], "plaintext": [],
              "encrypted": [], "error": ""}
    if not path:
        return result
    storage = find_db_storage(path)
    if not storage:
        result["error"] = "这个目录里没有 db_storage（也不像账号目录）"
        return result
    result["db_storage"] = storage
    dbs = walk_databases(storage)
    result["databases"] = dbs
    for db_path in dbs:
        if is_plaintext_sqlite(db_path):
            result["plaintext"].append(db_path)
        else:
            result["encrypted"].append(db_path)
    return result


def check_store(db_path: str) -> dict:
    """本地缓存现状。"""
    info = {"path": db_path, "exists": False, "sessions": 0, "messages": 0,
            "unread": 0, "last_sync": 0.0, "error": ""}
    if not db_path or not os.path.exists(db_path):
        return info
    info["exists"] = True
    try:
        conn = sqlite3.connect(f"file:{os.path.abspath(db_path)}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            info["sessions"] = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
            info["messages"] = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
            info["unread"] = conn.execute(
                "SELECT COALESCE(SUM(unread), 0) FROM sessions").fetchone()[0]
            row = conn.execute("SELECT v FROM meta WHERE k='last_sync'").fetchone()
            if row:
                info["last_sync"] = float(row["v"])
        finally:
            conn.close()
    except sqlite3.Error as e:
        info["error"] = str(e)
    return info


def _section(title: str):
    print()
    print(f"── {title} " + "─" * max(0, 46 - len(title)))


def _hint(lines):
    for line in lines:
        print(f"   {line}")


def run(db_dir: str = None, db_path: str = None, config_path: str = None,
        verbose: bool = True) -> dict:
    """执行体检，返回结构化的检查结果（便于测试）。"""
    problems = []
    warnings = []
    next_steps = []

    # ---------------- 配置 ----------------
    config_info = {"path": config_path, "exists": False, "error": "", "labels": {}}
    try:
        from . import config as cfgmod
        if config_path:
            config_info["exists"] = os.path.exists(config_path)
            cfg = cfgmod.load(config_path) if config_info["exists"] else cfgmod.normalize({})
            config_info["labels"] = cfg.get("labels") or {}
    except Exception as e:      # 配置坏了也要继续体检
        config_info["error"] = str(e)

    # ---------------- 数据源 ----------------
    data = inspect_data_dir(db_dir) if db_dir else {
        "path": "", "db_storage": "", "databases": [], "plaintext": [],
        "encrypted": [], "error": ""}

    source_ok = False
    source_note = ""
    if data["plaintext"]:
        source_ok = True
        source_note = f"明文 SQLite：{len(data['plaintext'])} 个"
    elif data["encrypted"]:
        source_note = f"全部还是密文：{len(data['encrypted'])} 个"
        problems.append("数据目录里的数据库是加密的（不是 SQLite 明文）")
    elif db_dir:
        problems.append(f"数据目录不可用：{data['error'] or '没有找到 .db 文件'}")
    else:
        problems.append("没有指定 --db-dir，也没能自动找到已解密的数据目录")

    # Windows 上还能走 wechatauto 直接读，不要求 --db-dir
    auto_source = ""
    if not data["plaintext"] and sys.platform == "win32":
        try:
            from .source import open_source
            source = open_source()
            source.connect()
            auto_source = "已连接本机企业微信数据源"
            source_ok = True
            source_note = auto_source
        except Exception as e:
            auto_source = f"自动连接企业微信数据源失败：{e}"

    if data["encrypted"] and source_ok and auto_source:
        warnings.append(
            f"--db-dir 指向的 {len(data['encrypted'])} 个库仍是密文，"
            "已忽略；Windows 上会直接读本机微信")

    # ---------------- 本地缓存 ----------------
    store = check_store(db_path)

    if verbose:
        _section("配置")
        if not config_info["path"]:
            print("   未指定 --config，使用默认路径")
        elif config_info["error"]:
            print(f"   [异常] {config_info['error']}")
            problems.append(f"配置文件读取失败：{config_info['error']}")
        elif not config_info["exists"]:
            print(f"   [缺失] {config_info['path']} 不存在（可以用 init 生成）")
            next_steps.append("python -m wecom_triage init")
        else:
            labels = config_info["labels"]
            print(f"   已加载 {config_info['path']}（标签 {len(labels)} 个）")
            if not labels:
                next_steps.append("打开面板 →「设置」，给联系人/群分配标签")

        _section("数据源")
        if data["db_storage"]:
            print(f"   目录：{data['db_storage']}")
            print(f"   数据库：{len(data['databases'])} 个"
                  f"（明文 {len(data['plaintext'])} / 密文 {len(data['encrypted'])}）")
            for db_file in data["encrypted"][:3]:
                print(f"     [密文] {os.path.basename(db_file)}")
            for db_file in data["plaintext"][:3]:
                print(f"     [明文] {os.path.basename(db_file)}")
        elif db_dir:
            print(f"   目录：{data['path']}")
            print(f"   [问题] {data['error'] or '没有 .db 文件'}")
        else:
            print("   没有指定 --db-dir")
        if auto_source:
            print(f"   {auto_source}")

        _section("本地缓存")
        if not store["exists"]:
            print(f"   {store['path']} 还不存在（首次运行 collect 会创建）")
        elif store["error"]:
            print(f"   [异常] {store['error']}")
        else:
            print(f"   {store['path']}")
            print(f"   会话 {store['sessions']} 个 · 消息 {store['messages']} 条"
                  f" · 未读合计 {store['unread']}")
            if store["last_sync"]:
                ago = time.time() - store["last_sync"]
                print(f"   上次采集：{int(ago // 60)} 分钟前")
                if ago > 86400:
                    next_steps.append("python -m wecom_triage collect   # 数据太旧，重新采集")

    # ---------------- 结论 ----------------
    if problems and not source_ok:
        next_steps.insert(0, "python -m wecom_triage doctor --db-dir <解密后的目录>")
    if verbose:
        _section("结论")
        for warning in warnings:
            print(f"   [注意] {warning}")
        if source_ok:
            print(f"   数据源可用：{source_note}")
            print("   可以直接运行：python -m wecom_triage digest")
        else:
            print("   [需要处理] " + "；".join(problems))
            if data["encrypted"]:
                print()
                print("   这些库是微信的加密 SQLCipher 文件，本程序只读、不解密。")
                print("   需要先解出明文 db_storage（建议用现成工具）：")
                print(TOOLS_HINT)
                print()
                print("   解密后重新运行（把路径换成解密出来的目录）：")
                print("     python -m wecom_triage doctor "
                      "--db-dir <解密后的 db_storage 或账号目录>")
                print("     python -m wecom_triage panel --db-dir <同一个目录>")
            if not db_dir:
                print()
                print("   企业微信默认位置（Windows）：")
                print(f"     {MAC_DEFAULT_ROOT}")
                print("   用解密工具导出的目录，通过 --db-dir 或 WECOM_TOOL_DIR 指定。")
        if next_steps:
            print()
            print("   建议的下一步：")
            for step in dict.fromkeys(next_steps):
                print(f"     {step}")

    return {"ok": source_ok, "problems": problems, "warnings": warnings,
            "next_steps": list(dict.fromkeys(next_steps)),
            "config": config_info, "data": data, "store": store}
