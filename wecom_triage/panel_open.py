"""从桌面挂件打开面板页面。

挂件只是个小窗口，用户自然会想「点一下看看详情」。这里负责三件事：
1. 找到正在运行的面板端口（面板启动时会把端口写进本地库 meta）
2. 端口对不上就扫一遍常用端口
3. 都没有就把面板拉起来，等它监听后再打开浏览器

面板统一用 ``--no-browser`` 启动，浏览器由这里打开，避免弹出两个窗口。
"""
import logging
import os
import subprocess
import sys
import time
import urllib.request
import webbrowser

log = logging.getLogger(__name__)

PACKAGE = "wecom_triage"
# 面板窗口的标题（index.html / setup.html 的 <title>）
PANEL_TITLES = ("企业微信未读概览", "设置 · 企业微信未读概览")
PORT_RANGE = range(8765, 8806)
PROBE_PATH = "/api/state"
PROBE_TIMEOUT = 0.4


def _focus_hwnd(hwnd) -> bool:
    """把窗口恢复并切到前台（Windows）。"""
    if sys.platform != "win32":
        return False
    import ctypes

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    try:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)          # SW_RESTORE
        foreground = user32.GetForegroundWindow()
        fg_thread = user32.GetWindowThreadProcessId(foreground, None)
        cur_thread = kernel32.GetCurrentThreadId()
        attached = False
        if fg_thread and fg_thread != cur_thread:
            attached = bool(user32.AttachThreadInput(cur_thread, fg_thread, True))
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        if attached:
            user32.AttachThreadInput(cur_thread, fg_thread, False)
        return True
    except Exception as e:      # 权限/系统策略等异常都不该让挂件崩
        log.debug("聚焦窗口失败：%s", e)
        return False


def _windows_matching(pid=None, titles=()) -> list:
    """枚举顶层窗口，返回匹配 pid 或标题的句柄列表（Windows）。"""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    found = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        text = buf.value.strip()
        if not text:
            return True
        # 只按标题精确匹配：PID 可能被系统复用，标题才是面板自己的
        if titles and text in titles:
            found.append(hwnd)
        return True

    try:
        user32.EnumWindows(proc(callback), 0)
    except Exception as e:
        log.debug("枚举窗口失败：%s", e)
    return found


def focus_panel_window(store=None, titles=None) -> bool:
    """如果面板窗口已经开着，把它切到前台并返回 True。"""
    titles = tuple(titles or PANEL_TITLES)
    pid = None
    if store is not None:
        try:
            raw = store.get_meta("panel_browser_pid")
            pid = int(raw) if raw else None
        except Exception:
            pid = None
    for hwnd in _windows_matching(pid=pid, titles=titles):
        if _focus_hwnd(hwnd):
            log.info("已切回面板窗口")
            return True
    return False


def probe(port: int, timeout: float = PROBE_TIMEOUT) -> bool:
    """这个端口上跑的是不是我们的面板。"""
    url = f"http://127.0.0.1:{int(port)}{PROBE_PATH}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return int(getattr(resp, "status", 0) or 0) == 200
    except Exception:
        return False


def find_port(store=None) -> int:
    """返回面板端口，找不到返回 0。"""
    if store is not None:
        try:
            raw = store.get_meta("panel_port")
            if raw and probe(int(raw)):
                return int(raw)
        except Exception:
            pass
    for port in PORT_RANGE:
        if probe(port):
            return port
    return 0


def _panel_command(store, config_path: str, source_kwargs: dict) -> list:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cmd = [sys.executable, "-m", f"{PACKAGE}.panel", "--no-browser"]
    if store is not None and getattr(store, "path", ""):
        cmd += ["--db", os.path.abspath(store.path)]
    if config_path:
        cmd += ["--config", os.path.abspath(config_path)]
    db_dir = (source_kwargs or {}).get("db_dir")
    if db_dir:
        cmd += ["--db-dir", str(db_dir)]
    return cmd


def _spawn(cmd: list) -> None:
    """后台启动面板，关掉挂件也不会把它一起带走。"""
    kwargs = {"cwd": os.path.dirname(os.path.dirname(os.path.abspath(__file__)))}
    if sys.platform == "win32":
        kwargs["creationflags"] = (subprocess.CREATE_NEW_PROCESS_GROUP
                                   | getattr(subprocess, "DETACHED_PROCESS", 0))
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs)


def open_panel(store=None, config_path: str = None, source_kwargs: dict = None,
               start: bool = True, wait: float = 15.0) -> bool:
    """打开面板页面；没有在跑就启动一个。返回是否成功。"""
    port = find_port(store)
    if not port and start:
        try:
            _spawn(_panel_command(store, config_path, source_kwargs))
        except OSError as e:
            log.warning("启动面板失败：%s", e)
            return False
        deadline = time.time() + wait
        while time.time() < deadline and not port:
            time.sleep(0.3)
            port = find_port(store)
    if not port:
        log.warning("找不到也起不来面板，没法打开页面")
        return False
    url = f"http://127.0.0.1:{port}/"
    # 面板窗口已经开着就切回去，不要新开页面
    if focus_panel_window(store):
        return True
    try:
        webbrowser.open(url)
    except Exception as e:
        log.warning("打开浏览器失败：%s", e)
        return False
    log.info("已在浏览器打开面板：%s", url)
    return True
