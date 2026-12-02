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
PORT_RANGE = range(8765, 8806)
PROBE_PATH = "/api/state"
PROBE_TIMEOUT = 0.4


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
    try:
        webbrowser.open(url)
    except Exception as e:
        log.warning("打开浏览器失败：%s", e)
        return False
    log.info("已在浏览器打开面板：%s", url)
    return True
