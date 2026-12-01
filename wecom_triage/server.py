"""内置 HTTP 服务：给前端提供接口和静态文件。

只用标准库（http.server），不引入 Flask/FastAPI ——
这个项目想保持「clone 下来 pip install 一次就能跑」，不该为了一个本地面板
增加 Web 框架依赖。

安全：只绑定 127.0.0.1，不监听 0.0.0.0。消息内容属于隐私，
绝不能因为「本地面板」而暴露到局域网。
"""
import json
import logging
import os
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import config as cfgmod
from .collector import Collector
from .pipeline import snapshot
from .source import SourceError, open_source

log = logging.getLogger(__name__)

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}


class AppState:
    """服务端共享状态：一份配置 + 一个存储 + 一个（懒连接的）数据源。"""

    def __init__(self, store, config_path: str, source_kwargs: dict = None):
        self.store = store
        self.config_path = config_path
        self.cfg = cfgmod.load(config_path)
        self.source = None
        self.source_kwargs = dict(source_kwargs or {})
        self._lock = threading.Lock()
        # 前端点「退出程序」时置位，启动器据此收尾。
        # 这是兜底：万一浏览器关窗后进程没退（Edge 偶尔会这样），用户仍有办法彻底关掉。
        self.quit_event = threading.Event()
        # 采集放后台：全量采集实测要 1 分多钟，不能让人对着空窗口干等。
        self.collecting = False
        self.collect_stats = None
        self.collect_error = ""

    # ---------------- 后台采集 ----------------
    def start_background_collect(self) -> None:
        # 必须在调用线程里就占位：如果放到工作线程里才置位，
        # 短时间内连点两次「重新采集」会同时起两个采集线程（实测踩到过）。
        with self._lock:
            if self.collecting:
                return
            self.collecting = True
        self.collect_error = ""
        threading.Thread(target=self._collect_worker, daemon=True).start()

    def _collect_worker(self) -> None:
        try:
            stats = self.collector().sync()
            self.collect_stats = stats
            log.info("采集完成：新增 %s 条", stats.get("新增消息"))
        except SourceError as e:
            self.collect_error = str(e)
            log.warning("采集失败：%s", e)
        except Exception as e:                       # 任何意外都不该让服务挂掉
            self.collect_error = f"{type(e).__name__}: {e}"
            log.exception("采集异常")
        finally:
            self.collecting = False

    def collector(self) -> Collector:
        if self.source is None:
            self.source = open_source(**self.source_kwargs)
        return Collector(self.source, self.store, self.cfg)

    def state_payload(self) -> dict:
        data = snapshot(self.store, self.cfg)
        data["config"] = self.cfg
        data["stats"] = self.store.stats()
        data["collecting"] = self.collecting
        data["collect_stats"] = self.collect_stats
        data["collect_error"] = self.collect_error
        # 设置页要给人分配标签，所以需要「全部已知会话」，而不只是有未读的那些
        data["known_sessions"] = [
            {"username": s["username"], "name": s["name"], "is_group": bool(s["is_group"]),
             "tags": self.store.tags_of(s["username"])}
            for s in self.store.sessions()
        ]
        return data


def _make_handler(app: AppState):
    class Handler(BaseHTTPRequestHandler):
        server_version = "wecom-triage/0.1"

        # ---------------- 工具 ----------------
        def _send(self, code: int, body: bytes, content_type: str):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionAbortedError):
                pass

        def _json(self, code: int, obj):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if not length:
                return {}
            try:
                return json.loads(self.rfile.read(length).decode("utf-8")) or {}
            except (ValueError, UnicodeDecodeError):
                return {}

        def _static(self, path: str):
            rel = path.lstrip("/") or "index.html"
            if rel in ("setup", "setup/"):
                rel = "setup.html"
            full = os.path.abspath(os.path.join(WEB_DIR, rel))
            # 防目录穿越
            if not full.startswith(os.path.abspath(WEB_DIR) + os.sep) and full != os.path.abspath(WEB_DIR):
                return self._json(403, {"error": "forbidden"})
            if not os.path.isfile(full):
                return self._json(404, {"error": "not found", "path": rel})
            ctype = CONTENT_TYPES.get(os.path.splitext(full)[1].lower(),
                                      "application/octet-stream")
            with open(full, "rb") as f:
                self._send(200, f.read(), ctype)

        # ---------------- 路由 ----------------
        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/api/state":
                return self._json(200, app.state_payload())
            if path == "/api/config":
                return self._json(200, app.cfg)
            if path == "/api/conversation":
                return self._conversation(urlparse(self.path).query)
            return self._static(path)

        def _conversation(self, query: str):
            """某个会话的完整消息，供前端阅读用。

            ⚠️ 这里**只读本地缓存**，不碰企业微信的任何数据。
            所以在面板里读消息，企业微信那边仍然是未读——这正是它的用途。
            """
            params = parse_qs(query)
            username = (params.get("username") or [""])[0]
            if not username:
                return self._json(400, {"error": "缺少 username"})
            try:
                limit = int((params.get("limit") or ["80"])[0])
            except ValueError:
                limit = 80
            limit = max(1, min(limit, 500))

            row = next((s for s in app.store.sessions()
                        if s["username"] == username), None)
            if row is None:
                return self._json(404, {"error": "会话不存在"})

            rows = app.store.messages_of(username, limit=limit)
            messages = [
                {
                    "local_id": m.get("local_id"),
                    "content": m.get("content") or "",
                    "sender": m.get("sender") or "",
                    "msg_type": m.get("msg_type") or "文本",
                    "create_time": float(m.get("create_time") or 0),
                    "is_self": bool(m.get("is_self")),
                    "handled": m.get("handled_at") is not None,
                }
                for m in rows
            ]
            return self._json(200, {
                "username": username,
                "name": row["name"],
                "is_group": bool(row["is_group"]),
                "unread": int(row.get("unread") or 0),
                "messages": messages,
            })

        def do_POST(self):
            path = urlparse(self.path).path
            body = self._read_json()

            if path == "/api/preview":
                # 只算不存。必须合并到「当前已保存的配置」上，
                # 而不是从默认值开始 —— 否则只提交一个开关的局部预览
                # 会把已保存的标签分配全部丢掉。
                try:
                    merged = cfgmod.merge(app.cfg, body.get("config") or {})
                    cfg = cfgmod.normalize(merged)
                except cfgmod.ConfigError as e:
                    return self._json(400, {"error": str(e)})
                data = snapshot(app.store, cfg)
                return self._json(200, data)

            if path == "/api/config":
                try:
                    cfg = cfgmod.normalize(body.get("config") or {})
                except cfgmod.ConfigError as e:
                    return self._json(400, {"error": str(e)})
                cfgmod.save(cfg, app.config_path)
                app.cfg = cfg
                log.info("配置已保存：%s", app.config_path)
                data = app.state_payload()
                return self._json(200, data)

            if path == "/api/collect":
                # 采集很慢（全量约 1 分钟），放后台跑，立刻返回，前端轮询状态。
                app.start_background_collect()
                data = app.state_payload()
                return self._json(200, data)

            if path == "/api/handle":
                username = body.get("username") or ""
                if not username:
                    return self._json(400, {"error": "缺少 username"})
                # 只是「在本机忽略这次未读」，微信那边依然算未读；
                # 之后再来新消息会自动重新出现。
                app.store.ignore_session(app.store.resolve(username))
                data = app.state_payload()
                data["handled"] = 1
                return self._json(200, data)

            if path == "/api/quit":
                app.quit_event.set()
                return self._json(200, {"ok": True, "message": "正在退出"})

            return self._json(404, {"error": "unknown endpoint"})

        def log_message(self, fmt, *args):
            log.debug("%s - %s", self.address_string(), fmt % args)

    return Handler


def create_server(app: AppState, port: int) -> ThreadingHTTPServer:
    """建一个只监听本机的 HTTP 服务（不启动）。"""
    return ThreadingHTTPServer(("127.0.0.1", port), _make_handler(app))


def serve(store, config_path: str, port: int = 8765, open_browser: bool = True,
          background_collect: bool = False, source_kwargs: dict = None):
    """启动面板。阻塞运行，Ctrl+C 退出。"""
    app = AppState(store, config_path, source_kwargs)
    httpd = create_server(app, port)
    url = f"http://127.0.0.1:{port}/"
    print(f"面板已启动：{url}")
    print("（只监听本机 127.0.0.1，不对外网开放；Ctrl+C 退出）")
    if background_collect:
        app.start_background_collect()          # 先开窗口，采集在后台跑
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n正在关闭...")
    finally:
        httpd.server_close()
