"""一键启动器：起服务 + 打开面板窗口，关窗口即全部退出。

设计要点：
1. **用「应用窗口」模式打开浏览器**（Edge/Chrome 的 ``--app=``），
   并且带独立的 ``--user-data-dir``。这样它是**只为这个面板存在**的独立
   浏览器进程：既不会污染你日常的浏览器窗口，关闭时我们也能精确感知并回收，
   而不会误杀你自己开着的浏览器。
2. **关掉窗口 → 服务立刻关**，不留后台残留进程。
3. 端口被占时自动往后找可用端口，不会因为 8765 被占就启动失败。
"""
import os
import logging
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

from . import config as cfgmod
from .collector import Collector
from .server import AppState, create_server
from .source import SourceError
from .store import Store

DEFAULT_CONFIG = "triage.json"
DEFAULT_DB = "wecom_triage.db"

# 常见浏览器位置（按优先级）。用 Edge 是因为 Windows 10/11 自带。
_BROWSER_CANDIDATES = [
    r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
    r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
    r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
    r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
    r"%LocalAppData%\Google\Chrome\Application\chrome.exe",
]


def find_browser() -> str:
    for pattern in _BROWSER_CANDIDATES:
        path = os.path.expandvars(pattern)
        if os.path.isfile(path):
            return path
    return ""


def free_port(start: int = 8765, tries: int = 40) -> int:
    for port in range(start, start + tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise SystemExit(f"从 {start} 开始连续 {tries} 个端口都被占用，请先关掉占用程序。")


def _unused_collect_once(store, cfg) -> None:
    """（保留说明）早期在开窗之前同步采集，导致启动要等一分多钟。

    现在改为 AppState.start_background_collect()：先开窗，后台慢慢采。
    """


def main(argv=None) -> int:
    import argparse
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass

    parser = argparse.ArgumentParser(prog="wecom_triage.panel", description="一键启动面板")
    parser.add_argument("--config", default=DEFAULT_CONFIG)
    parser.add_argument("--db", default=DEFAULT_DB)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true", help="不打开浏览器窗口")
    parser.add_argument("--no-collect", action="store_true", help="启动时不采集")
    parser.add_argument("--db-dir", default=None,
                        help="企业微信数据库目录（解密后的目录）")
    args = parser.parse_args(argv)

    # ---------------- 配置 ----------------
    if not os.path.exists(args.config):
        cfgmod.save(cfgmod.normalize({}), args.config)
        print(f"已生成默认配置：{args.config}")
    try:
        cfg = cfgmod.load(args.config)
    except cfgmod.ConfigError as e:
        print(f"[配置错误] {e}")
        return 1

    store = Store(args.db)
    httpd = None
    browser = None
    profile_dir = None
    app = None
    try:
        # ---------------- 先起服务，窗口立刻能开 ----------------
        # 全量采集实测要 1 分多钟，绝不能让人对着空窗口等：
        # 先服务、先开窗，采集丢到后台线程，页面自己轮询刷新。
        port = free_port(args.port)
        app = AppState(store, args.config,
                       {"db_dir": args.db_dir})
        httpd = create_server(app, port)
        url = f"http://127.0.0.1:{port}/"
        # 记下端口，挂件「点一下打开面板」会用它
        try:
            store.set_meta("panel_port", str(port))
        except Exception:
            pass
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        print(f"面板已启动：{url}")
        print("（关掉面板窗口就会自动退出；本窗口也可以直接关掉）")

        if not args.no_collect:
            print("正在后台采集企业微信数据，页面会自动刷新…")
            app.start_background_collect()

        # ---------------- 打开窗口 ----------------
        exe = "" if args.no_browser else find_browser()
        if exe:
            profile_dir = tempfile.mkdtemp(prefix="wtriage-browser-")
            browser = subprocess.Popen(
                [exe,
                 f"--app={url}",
                 f"--user-data-dir={profile_dir}",
                 "--no-first-run",
                 "--no-default-browser-check",
                 "--disable-extensions"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            print(f"浏览器窗口已打开（进程 {browser.pid}）。关闭它即结束本程序。")
            # 两种退出信号：窗口被关闭，或页面里点了「退出程序」
            while True:
                if browser.poll() is not None:
                    print("\n面板窗口已关闭，正在退出…")
                    break
                if app.quit_event.wait(0.5):
                    print("\n收到退出指令，正在退出…")
                    break
        else:
            # 找不到 Edge/Chrome 时退回默认浏览器；此时只能靠关窗口/按钮退出
            if not args.no_browser:
                import webbrowser
                webbrowser.open(url)
                print("没找到 Edge/Chrome，已用默认浏览器打开。")
            print("点页面右上角「退出程序」，或关闭本窗口来结束。")
            try:
                while not app.quit_event.wait(0.5):
                    pass
                print("\n收到退出指令，正在退出…")
            except KeyboardInterrupt:
                print("\n正在退出…")
    finally:
        # ---------------- 清理：确保不留后台进程 ----------------
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass
        if browser is not None and browser.poll() is None:
            try:
                browser.terminate()
                browser.wait(timeout=5)
            except Exception:
                try:
                    browser.kill()
                except Exception:
                    pass
        if app is not None:
            app.close()
        store.close()
        if profile_dir:
            target = os.path.realpath(profile_dir)
            if (os.path.dirname(target) == os.path.realpath(tempfile.gettempdir())
                    and os.path.basename(target).startswith("wtriage-browser-")):
                shutil.rmtree(target, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
