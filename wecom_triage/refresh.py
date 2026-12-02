"""数据快照刷新：企业微信在运行时，新消息还在 WAL 日志里，必须先退出再解密。

背景（实测）：
    企业微信运行中         session.db 停在 17:10，session.db-wal 1.1MB（17:52）
    退出企业微信后         session.db 更新到 18:10，WAL 消失（已合并进主库）

所以「直接解密」读到的永远是上次退出时的数据；只有让企微正常退出，
SQLite 才会把 WAL 合并回主库，这时解密才是新鲜的。

本模块负责这条流程：
    1. 找到解密工具目录和企微数据目录
    2. 检测 WAL 是否还有未合并的数据
    3. 必要时优雅关闭企微（taskkill 不带 /F，等同点关闭），等它退出
    4. 跑解密工具
    5. 把企微重新拉起来
"""
import logging
import os
import subprocess
import sys
import time

log = logging.getLogger(__name__)

WECOM_PROCESS = "WXWork.exe"
TOOL_SCRIPT = "decrypt_wxwork_db.py"
SNAPSHOT_NAME = "wxwork_decrypted"
DEFAULT_LIVE_ROOT = os.path.join("~", "Documents", "WXWork")


# ---------------------------------------------------------------- 发现
def find_tool_dir() -> str:
    """解密工具目录：环境变量优先，其次项目下的 tools/wecom-decrypt。"""
    candidates = []
    env = os.environ.get("WECOM_TOOL_DIR")
    if env:
        candidates.append(os.path.expanduser(env))
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates.append(os.path.join(here, "tools", "wecom-decrypt"))
    for path in candidates:
        if path and os.path.isfile(os.path.join(path, TOOL_SCRIPT)):
            return path
    return ""


def find_live_data_dirs(root: str = None) -> list:
    """企业微信本机的原始数据目录（<corpid>/Data）。"""
    root = os.path.expanduser(root or DEFAULT_LIVE_ROOT)
    out = []
    if not os.path.isdir(root):
        return out
    for name in sorted(os.listdir(root)):
        data = os.path.join(root, name, "Data")
        if os.path.isfile(os.path.join(data, "session.db")):
            out.append(data)
    return out


def wal_pending(data_dir: str):
    """返回 (是否还有未合并的 WAL, 最新写入时间, 主库时间)。

    有 -wal 文件且比同名 .db 新，说明企微还没把改动合并回主库。
    """
    newest_wal = 0.0
    newest_db = 0.0
    try:
        for name in os.listdir(data_dir):
            path = os.path.join(data_dir, name)
            if name.endswith("-wal"):
                newest_wal = max(newest_wal, os.path.getmtime(path))
            elif name.endswith(".db"):
                newest_db = max(newest_db, os.path.getmtime(path))
    except OSError:
        return False, 0.0, 0.0
    return newest_wal > newest_db + 1, newest_wal, newest_db


def find_wecom():
    """返回 (pid, exe路径) 或 (None, "")。

    走 PowerShell 取进程路径：tasklist 不给路径，wmic 在新系统上可能被移除。
    """
    if sys.platform != "win32":
        return None, ""
    ps = ("$p = Get-Process -Name WXWork -ErrorAction SilentlyContinue | "
          "Select-Object -First 1; if ($p) { \"$($p.Id)|$($p.Path)\" }")
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, timeout=20,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None, ""
    if not out or "|" not in out:
        return None, ""
    pid_text, _, exe = out.partition("|")
    try:
        return int(pid_text.strip()), exe.strip()
    except ValueError:
        return None, ""


def close_wecom(timeout: float = 40.0) -> bool:
    """优雅关闭企业微信：taskkill 不带 /F，等同用户点关闭。

    企微的最小化到托盘行为会让 CloseMainWindow 失效，但 taskkill 发的是
    结束信号，实测 7 秒内能正常退出并把 WAL 合并回主库。
    """
    if sys.platform != "win32":
        return False
    try:
        subprocess.run(["taskkill", "/IM", WECOM_PROCESS],
                       capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return False
    deadline = time.time() + timeout
    while time.time() < deadline:
        if find_wecom()[0] is None:
            return True
        time.sleep(1.0)
    return find_wecom()[0] is None


def restart_wecom(exe: str) -> bool:
    if not exe or not os.path.isfile(exe):
        return False
    try:
        subprocess.Popen([exe], close_fds=True)
        return True
    except OSError:
        return False


def snapshot_lag(tool_dir: str):
    """快照比「原始库 + WAL」落后多少秒。"""
    snapshot = os.path.join(tool_dir, SNAPSHOT_NAME, "session.db")
    if not os.path.exists(snapshot):
        return None
    snap_time = os.path.getmtime(snapshot)
    newest = 0.0
    for data in find_live_data_dirs():
        _, wal_time, db_time = wal_pending(data)
        newest = max(newest, wal_time, db_time)
    if newest <= 0:
        return None
    return max(0.0, newest - snap_time)


# ---------------------------------------------------------------- 主流程
def refresh(quiet: bool = False, restart: bool = True, wait_seconds: float = 0.0) -> int:
    """刷新一次快照：解密主库 + 合并 WAL 里已提交的最新改动。

    不需要关闭企业微信：它的新消息在 WAL 里，我们自己解出来合并进去。
    （早期版本试过自动关闭企微，但它会拦截结束信号、还可能自动重启，不可靠。）
    """
    tool = find_tool_dir()
    if not tool:
        print("[错误] 没找到解密工具。")
        print("       请设置环境变量 WECOM_TOOL_DIR 指向解密工具目录：")
        print("       setx WECOM_TOOL_DIR D:\\path\\to\\wechat-decrypt")
        return 1

    data_dirs = find_live_data_dirs()
    if not data_dirs:
        print("[错误] 没找到企业微信数据目录（~/Documents/WXWork/<corpid>/Data）。")
        return 1

    if not quiet:
        print(f"[1/2] 解密主库：{tool}")
    result = subprocess.run(
        [sys.executable, TOOL_SCRIPT], cwd=tool,
        capture_output=True, text=True, timeout=600,
    )
    tail = [line for line in (result.stdout or "").splitlines() if line.strip()][-2:]
    if result.returncode != 0:
        print("[错误] 解密失败：")
        for line in tail:
            print("       " + line)
        for line in (result.stderr or "").splitlines()[-3:]:
            print("       " + line)
        return 1
    if not quiet:
        for line in tail:
            print("       " + line)

    # 关键一步：企微运行中，最新消息只在 WAL 里，合并进来
    if not quiet:
        print("[2/2] 合并企业微信日志（WAL）里的最新改动…")
    try:
        from .walmerge import merge_all
        stats = merge_all(tool, data_dirs)
        if not quiet:
            if stats.get("合并库数"):
                print(f"       已合并 {stats['合并库数']} 个库、{stats['合并帧数']} 个数据页。")
            else:
                print("       没有待合并的改动（企微已经把日志合并进主库了）。")
    except Exception as e:                      # 合并失败不该让整个刷新失败
        log.warning("WAL 合并失败：%s", e, exc_info=True)
        if not quiet:
            print(f"       [提示] 日志合并失败：{e}")

    if was_running_after := find_wecom()[0] is not None:
        log.debug("企业微信仍在运行（PID %s）", was_running_after)

    lag = snapshot_lag(tool)
    if lag is not None and lag > 300 and not quiet:
        print(f"[提示] 快照仍比原库落后约 {int(lag // 60)} 分钟。"
              "若刚有新消息，请再运行一次。")
    return 0


def main(argv=None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="wecom_triage refresh",
                                     description="退出企微 → 解密 → 重启企微")
    parser.add_argument("--quiet", action="store_true", help="少打印")
    parser.add_argument("--no-restart", action="store_true", help="刷新后不重新打开企微")
    args = parser.parse_args(argv)
    return refresh(quiet=args.quiet, restart=not args.no_restart)


if __name__ == "__main__":
    sys.exit(main())
