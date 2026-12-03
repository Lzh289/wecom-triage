"""命令行入口：python -m wecom_triage <命令>

    init        生成 triage.json（不读数据）
    sessions    列出企业微信会话（用于填写白名单）
    collect     只采集，不打分
    digest      采集 + 打分 + 打印未读概览
    handle      把某个会话标记为本机已忽略
    serve       启动网页面板
    panel       一键启动：应用窗口 + 关窗即退出（等同 start.bat）

注意：企业微信本地库是加密的，读取前必须先解密（见 README「企业微信怎么用」）。
"""
import argparse
import json
import logging
import os
import sys

from . import config as cfgmod
from .collector import Collector
from .digest import render_text, summarize
from .pipeline import build_sessions
from .source import SourceError, open_source
from .store import Store

DEFAULT_CONFIG = "triage.json"
DEFAULT_DB = "wecom_triage.db"

log = logging.getLogger("wecom_triage")


def _setup_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, str(level).upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def _console_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass


def _is_our_config(obj) -> bool:
    """判断这个 JSON 是不是本程序的配置（防止误把别的文件当配置）。"""
    return isinstance(obj, dict) and ("onboarding" in obj or "labels" in obj)


def _load_cfg(path: str) -> dict:
    if not os.path.exists(path):
        cfg = cfgmod.normalize({})
        cfgmod.save(cfg, path)
        print(f"已自动生成默认配置：{path}")
        print("（可以在网页面板的「设置」里改，不用手动编辑文件）")
        return cfg
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception as e:
        raise SystemExit(f"[配置错误] {path} 读取失败：{e}")
    if not _is_our_config(raw):
        raise SystemExit(
            f"[配置错误] {path} 存在，但不是本程序的配置（缺少 onboarding/labels 字段）。\n"
            "  换一个路径： --config triage.json"
        )
    try:
        return cfgmod.normalize(raw)
    except cfgmod.ConfigError as e:
        raise SystemExit(f"[配置错误] {e}")


def _open_store(path: str) -> Store:
    return Store(path)


# ---------------- 命令 ----------------
def cmd_init(args) -> int:
    path = args.config
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                existing = json.load(f)
        except Exception:
            existing = None
        if _is_our_config(existing):
            if not args.force:
                print(f"{path} 已存在，未覆盖（加 --force 可重建）。")
                return 0
        else:
            print(f"[拒绝] {path} 存在但不是本程序的配置。如确认覆盖请加 --force。")
            return 1

    cfgmod.save(cfgmod.normalize({}), path)
    print(f"已生成 {path}")
    print()
    print("下一步：")
    print("  1. 确认企业微信数据库已解密（见 README）")
    print("  2. python -m wecom_triage sessions --db-dir <解密后的目录>")
    print("  3. python -m wecom_triage digest   --db-dir <解密后的目录>")
    return 0


def cmd_sessions(args) -> int:
    source = open_source(db_dir=args.db_dir)
    try:
        source.connect()
        info = source.self_info()
        rows = source.sessions(limit=args.limit)
    except SourceError as e:
        print(f"[无法读取企业微信数据] {e}")
        return 1

    print(f"当前账号：{info.get('nickname') or '(未知)'}  (id={info.get('username') or '?'})")
    print(f"共 {len(rows)} 个会话：\n")
    for i, s in enumerate(rows, 1):
        tag = "[群]" if s["is_group"] else "    "
        unread = f"{s['unread']:>3} 未读" if s["unread"] else "       "
        print(f"  {i:>3}. {tag} {s['name']:<26} {unread}  {s['username']}")
    print("\n把想要的会话名填进 triage.json 的 scope.contacts / scope.groups")
    print("（默认 \"*\" 表示全部），再到 assignments 里给它们指定标签。")
    return 0


def cmd_doctor(args) -> int:
    """体检：配置 / 数据源 / 本地缓存，直接给出下一步。"""
    from .doctor import run as run_doctor
    result = run_doctor(db_dir=args.db_dir, db_path=args.db,
                        config_path=args.config)
    return 0 if result["ok"] else 1


def cmd_collect(args) -> int:
    cfg = _load_cfg(args.config)
    store = _open_store(args.db)
    source = open_source(db_dir=args.db_dir or os.environ.get("WECOM_DB_DIR")
                         or store.get_meta("source_db_dir"))
    try:
        stats = Collector(source, store, cfg).sync(
            session_limit=args.session_limit,
            per_session=args.per_session,
            force=args.force,
        )
    except SourceError as e:
        store.close()
        print(f"[无法读取企业微信数据] {e}")
        return 1

    print("采集完成：")
    for k, v in stats.items():
        if k == "跳过类型":
            if v:
                print(f"  {k}: " + "、".join(f"{t}×{n}" for t, n in v.items()))
        else:
            print(f"  {k}: {v}")
    print(f"  库统计: {store.stats()}")
    store.close()
    return 0


def cmd_digest(args) -> int:
    cfg = _load_cfg(args.config)
    store = _open_store(args.db)
    source = open_source(db_dir=args.db_dir or os.environ.get("WECOM_DB_DIR")
                         or store.get_meta("source_db_dir"))
    try:
        if not args.no_collect:
            try:
                stats = Collector(source, store, cfg).sync(
                    session_limit=args.session_limit,
                    per_session=args.per_session,
                )
                skipped = stats["非文本跳过"] + stats.get("空正文", 0)
                if skipped:
                    detail = "、".join(f"{t}×{n}" for t, n in stats["跳过类型"].items())
                    print(f"[提示] 另有 {skipped} 条消息没有可显示的正文（{detail}）")
                    if stats.get("空正文"):
                        print(f"       其中 {stats['空正文']} 条是正文为空的文本消息，已保留占位。")
            except SourceError as e:
                print(f"[采集失败，改用已有数据] {e}")

        rows = build_sessions(store, cfg)
        print(render_text(rows))
        print("\n" + "-" * 60)
        s = summarize(rows)
        print(f"P0 {s['P0']} · P1 {s['P1']} · P2 {s['P2']} · P3 {s['P3']} "
              f"· 未处理 {s['总未读']} 条")
    finally:
        store.close()
    return 0


def cmd_handle(args) -> int:
    store = _open_store(args.db)
    try:
        username = store.resolve(args.session)
        store.ignore_session(username)
        print(f"已在本机忽略该会话当前未读（会话：{args.session}）")
        print("注意：企业微信里仍然算未读；有新消息时会重新出现。")
    finally:
        store.close()
    return 0


def cmd_serve(args) -> int:
    _load_cfg(args.config)
    store = _open_store(args.db)
    try:
        from .server import serve
        serve(store, args.config, port=args.port,
              open_browser=not args.no_browser,
              background_collect=not args.no_collect,
              source_kwargs={"db_dir": args.db_dir})
    finally:
        store.close()
    return 0


def cmd_refresh(args) -> int:
    """退出企业微信 -> 重新解密 -> 重启企业微信。

    企业微信运行时，新消息只写在 WAL 日志里；不先让它正常退出，
    解密出来的永远是上次退出时的旧数据。
    """
    from .refresh import refresh
    return refresh(quiet=args.quiet, restart=not args.no_restart)


def cmd_widget(args) -> int:
    """桌面火花挂件：未读越多，火花填得越满，满了开始燃烧。"""
    _load_cfg(args.config)
    store = _open_store(args.db)
    try:
        return _make_widget(store, args).run()
    finally:
        store.close()


def _make_widget(store, args):
    """渲染器选择：auto 优先 PyQt6（能画渐变光晕），没装就退回 Tk。"""
    choice = getattr(args, "renderer", "auto")
    asset = getattr(args, "asset", None) or os.environ.get("FLAME_ASSET")
    common = dict(capacity=args.capacity, interval=args.interval, size=args.size,
                  asset_path=asset,
                  source_kwargs={"db_dir": args.db_dir},
                  auto_collect=not args.no_collect,
                  title="未读火花 · 企业微信")
    if choice in ("auto", "qt"):
        try:
            from .widget_qt import QtFlameWidget
            return QtFlameWidget(store, args.config, **common)
        except ImportError:
            if choice == "qt":
                raise SystemExit("未安装 PyQt6。安装：pip install PyQt6")
            print("[提示] 没装 PyQt6，退回 Tk 渲染（没有渐变光晕）。")
            print("       想要更好看：pip install PyQt6")
    from .widget import FlameWidget
    return FlameWidget(store, args.config, **common)


def cmd_panel(args) -> int:
    from .panel import main as panel_main

    argv = ["--config", args.config, "--db", args.db, "--port", str(args.port)]
    if args.no_browser:
        argv.append("--no-browser")
    if args.no_collect:
        argv.append("--no-collect")
    if args.db_dir:
        argv += ["--db-dir", args.db_dir]
    return panel_main(argv) or 0


# ---------------- 入口 ----------------
def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default=argparse.SUPPRESS)
    common.add_argument("--db", default=argparse.SUPPRESS)
    common.add_argument("--db-dir", default=argparse.SUPPRESS)
    common.add_argument("--verbose", action="store_true", default=argparse.SUPPRESS)

    p = argparse.ArgumentParser(
        prog="wecom_triage", description="企业微信未读消息识别与优先级概览（只读、本地）"
    )
    p.add_argument("--config", default=DEFAULT_CONFIG, help="配置文件路径")
    p.add_argument("--db", default=DEFAULT_DB, help="本地缓存数据库路径")
    p.add_argument("--db-dir", default=None,
                   help="解密后的企业微信 Data 目录（一般自动探测）")
    p.add_argument("--verbose", action="store_true", help="打印调试日志")
    sub = p.add_subparsers(dest="command")

    sp = sub.add_parser("init", parents=[common], help="生成默认配置文件")
    sp.add_argument("--force", action="store_true", help="覆盖已存在的配置")
    sp.set_defaults(func=cmd_init)

    sp = sub.add_parser("sessions", parents=[common], help="列出企业微信会话")
    sp.add_argument("--limit", type=int, default=500)
    sp.set_defaults(func=cmd_sessions)

    sp = sub.add_parser("collect", parents=[common], help="只采集，不打分")
    sp.add_argument("--session-limit", type=int, default=500)
    sp.add_argument("--per-session", type=int, default=300)
    sp.add_argument("--force", action="store_true", help="忽略增量检查，全量拉取")
    sp.set_defaults(func=cmd_collect)

    sp = sub.add_parser("digest", parents=[common], help="采集并打印未读概览")
    sp.add_argument("--session-limit", type=int, default=500)
    sp.add_argument("--per-session", type=int, default=300)
    sp.add_argument("--no-collect", action="store_true", help="只用已有数据打分")
    sp.set_defaults(func=cmd_digest)

    sp = sub.add_parser("handle", parents=[common], help="在本机忽略某个会话的当前未读")
    sp.add_argument("session", help="会话显示名")
    sp.set_defaults(func=cmd_handle)

    sp = sub.add_parser("serve", parents=[common], help="启动网页面板")
    sp.add_argument("--port", type=int, default=8765)
    sp.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    sp.add_argument("--no-collect", action="store_true", help="启动时不采集")
    sp.set_defaults(func=cmd_serve)

    sp = sub.add_parser("panel", parents=[common],
                        help="一键启动：应用窗口 + 关窗即退出（等同 start.bat）")
    sp.add_argument("--port", type=int, default=8765)
    sp.add_argument("--no-browser", action="store_true", help="不打开浏览器窗口")
    sp.add_argument("--no-collect", action="store_true", help="启动时不采集")
    sp.set_defaults(func=cmd_panel)
    sp = sub.add_parser("widget", parents=[common],
                        help="桌面火花挂件：未读越多填得越满，满了就燃烧")
    sp.add_argument("--capacity", type=int, default=50, help="多少条未读填满（默认 50）")
    sp.add_argument("--interval", type=float, default=60.0, help="自动刷新间隔秒（默认 60）")
    sp.add_argument("--size", type=int, default=170, help="挂件大小像素（默认 170）")
    sp.add_argument("--no-collect", action="store_true", help="只读缓存，不主动采集")
    sp.add_argument("--asset", default=None,
                    help="自定义火花素材（透明背景 PNG），默认用包内 assets/spark.png")
    sp.add_argument("--renderer", default="auto", choices=["auto", "qt", "tk"],
                    help="渲染器：auto 优先 PyQt6（渐变光晕），没装就退回 Tk")
    sp.set_defaults(func=cmd_widget)

    sp = sub.add_parser("refresh", parents=[common],
                        help="刷新数据快照（退出企微 -> 解密 -> 重启企微）")
    sp.add_argument("--quiet", action="store_true", help="少打印")
    sp.add_argument("--no-restart", action="store_true", help="刷新后不重新打开企微")
    sp.set_defaults(func=cmd_refresh)

    sp = sub.add_parser("doctor", parents=[common],
                        help="体检：检查配置/数据源/缓存，告诉你怎么修")
    sp.set_defaults(func=cmd_doctor)

    return p


def main(argv=None) -> int:
    _console_utf8()
    parser = build_parser()
    args = parser.parse_args(argv)
    _setup_logging("DEBUG" if args.verbose else "INFO")

    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    return args.func(args) or 0


if __name__ == "__main__":
    sys.exit(main())
