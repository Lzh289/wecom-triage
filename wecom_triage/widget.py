"""桌面火花挂件：一个无边框、置顶、背景透明的 Tk 小窗口。

状态：
- 没有未读 → 只有火焰轮廓，中间是透明的
- 有未读   → 从底部往上填，越满颜色越深
- 填满后   → 轮廓抖动 + 上升的火星 + 颜色呼吸（燃烧）

数据来自本项目的采集管线：后台线程定期采集并算一个未读总数，
UI 线程只负责画，所以采集慢或失败都不会卡住窗口。

跨进程说明：挂件和面板可以同时开，两边都写同一个缓存库。
SQLite 已开 WAL 并设了 busy timeout，短暂并发是安全的。
"""
import logging
import os
import queue
import sys
import threading
import time
import tkinter as tk

from . import config as cfgmod
from .collector import Collector
from .flame import (
    BOTTOM, EMPTY_COLOR, FLAME_OUTLINE, SMOOTH_OUTLINE, TOP,
    burn_color, clip_below, fill_color, fill_ratio, level_for,
    scale_points, smooth_closed, state_of, wobble,
)
from .source import SourceError, open_source
from .store import Store

log = logging.getLogger(__name__)

TRANSPARENT_KEY = "#010203"      # 这个颜色会被做成全透明（Windows 的 -transparentcolor）
FALLBACK_BG = "#20242c"          # 不支持透明键的平台退化成深色背景
TICK_MS = 60                     # 燃烧动画帧间隔
POLL_MS = 800                    # UI 读取数据线程结果


class FlameWidget:
    """把未读数量画成一朵逐渐被填满的火花。"""

    def __init__(self, store: Store, config_path: str,
                 capacity: int = 50,
                 interval: float = 60.0,
                 size: int = 170,
                 source_kwargs: dict = None,
                 auto_collect: bool = True,
                 asset_path: str = None,             # 素材图是 Qt 版的能力，Tk 版忽略
                 title: str = "未读火花"):
        if capacity <= 0:
            raise ValueError("capacity 必须大于 0")
        self.store = store
        self.config_path = config_path
        self.capacity = int(capacity)
        self.interval = max(5.0, float(interval))
        self.size = int(max(80, size))
        self.height = int(self.size * 1.18)
        self.source_kwargs = dict(source_kwargs or {})
        self.auto_collect = auto_collect

        self._unread = 0
        self._error = ""
        self._phase = 0.0
        self._show_count = False
        self._stop = threading.Event()
        self._refresh_now = threading.Event()
        self._thread = None
        self._last_draw_state = None

        self.root = tk.Tk()
        self._init_window()
        self._build_canvas()
        self._bind_events()

    # ---------------- 窗口 ----------------
    def _init_window(self):
        root = self.root
        root.title(title)
        root.overrideredirect(True)          # 去掉标题栏和边框
        root.attributes("-topmost", True)    # 始终置顶
        self._transparent = self._apply_transparency()
        bg = TRANSPARENT_KEY if self._transparent else FALLBACK_BG
        root.configure(bg=bg)
        self.canvas_bg = bg

        x, y = self._load_position()
        root.geometry(f"{self.size}x{self.height}+{x}+{y}")

    def _apply_transparency(self) -> bool:
        """Windows 用透明色键做真正的镂空；其它平台退化为半透明窗口。"""
        try:
            self.root.attributes("-transparentcolor", TRANSPARENT_KEY)
            return True
        except tk.TclError:
            try:
                self.root.attributes("-alpha", 0.92)
            except tk.TclError:
                pass
            return False

    def _load_position(self):
        try:
            saved = self.store.get_meta("widget_pos")
            if saved:
                x, y = (int(v) for v in saved.split(","))
                return x, y
        except Exception:
            pass
        screen_w = self.root.winfo_screenwidth()
        return max(0, screen_w - self.size - 40), 80

    def _save_position(self):
        try:
            if hasattr(self.store, "set_meta"):
                x, y = self.root.winfo_x(), self.root.winfo_y()
                self.store.set_meta("widget_pos", f"{x},{y}")
        except Exception:
            log.debug("保存挂件位置失败", exc_info=True)

    def _build_canvas(self):
        self.canvas = tk.Canvas(
            self.root, width=self.size, height=self.height,
            bg=self.canvas_bg, highlightthickness=0, bd=0,
        )
        self.canvas.pack(fill="both", expand=True)

    def _bind_events(self):
        self.canvas.bind("<Button-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<Button-3>", self._on_menu)
        self.canvas.bind("<Double-Button-1>", self._toggle_count)
        self.root.bind("<Escape>", lambda _e: self.stop())

    # ---------------- 拖拽 ----------------
    def _on_press(self, event):
        self._drag = (event.x_root - self.root.winfo_x(),
                      event.y_root - self.root.winfo_y())
        self._moved = False

    def _on_drag(self, event):
        dx, dy = self._drag
        self.root.geometry(f"+{event.x_root - dx}+{event.y_root - dy}")
        self._moved = True

    def _on_release(self, _event):
        if getattr(self, "_moved", False):
            self._save_position()
            return
        # 单击 = 打开面板；双击会取消这个延时，改成切换数字
        self._after_id = self.root.after(250, self._open_panel)

    def _open_panel(self):
        self._after_id = None
        from .panel_open import open_panel
        try:
            open_panel(self.store, self.config_path, self.source_kwargs)
        except Exception as e:
            log.warning("打开面板失败：%s", e)

    def _toggle_count(self, _event=None):
        pending = getattr(self, "_after_id", None)
        if pending:
            try:
                self.root.after_cancel(pending)
            except Exception:
                pass
            self._after_id = None
        self._show_count = not self._show_count
        self._redraw(force=True)

    # ---------------- 菜单 ----------------
    def _on_menu(self, event):
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label=f"未读 {self._unread} 条", state="disabled")
        menu.add_separator()
        menu.add_command(label="打开面板", command=self._open_panel)
        menu.add_command(label="立即刷新", command=self._trigger_refresh)
        menu.add_command(label="显示数字" if not self._show_count else "隐藏数字",
                         command=self._toggle_count)
        menu.add_separator()
        menu.add_command(label="退出", command=self.stop)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _trigger_refresh(self):
        self._refresh_now.set()

    # ---------------- 数据 ----------------
    def _worker(self):
        """后台线程：采集 + 算未读总数。失败不抛，只记录错误文本。"""
        while not self._stop.is_set():
            try:
                cfg = cfgmod.load(self.config_path)
                source = open_source(**self.source_kwargs)
                if self.auto_collect:
                    Collector(source, self.store, cfg).sync()
                self._unread = self._count_unread(cfg)
                self._error = ""
            except SourceError as e:
                self._error = str(e)
                log.warning("挂件采集失败：%s", e)
            except Exception as e:                       # 挂件绝不能因此退出
                self._error = f"{type(e).__name__}: {e}"
                log.warning("挂件刷新异常", exc_info=True)
            self._refresh_now.wait(timeout=self.interval)
            self._refresh_now.clear()

    def _count_unread(self, cfg) -> int:
        """取「源库未读」总数——和微信里红点数量口径一致。"""
        from .pipeline import snapshot
        data = snapshot(self.store, cfg)
        summary = data.get("summary") or {}
        for key in ("源库未读", "微信未读", "总未读"):
            if key in summary:
                return max(0, int(summary[key] or 0))
        return 0

    # ---------------- 绘制 ----------------
    def _redraw(self, force: bool = False):
        unread = self._unread
        ratio = fill_ratio(unread, self.capacity)
        state = state_of(unread, self.capacity)
        key = (round(ratio, 4), state, self._show_count, round(self._phase, 3) if state == "burning" else 0)
        if not force and key == self._last_draw_state:
            return
        self._last_draw_state = key

        canvas = self.canvas
        canvas.delete("all")
        pad = self.size * 0.08

        # 燃烧时让轮廓轻微抖动，其余状态保持干净。
        # 注意抖动要作用在「控制点」上再平滑一次：直接抖动密采样点会变成锯齿噪声。
        if state == "burning":
            base = smooth_closed(wobble(FLAME_OUTLINE, self._phase, amplitude=0.02), per_segment=10)
        else:
            base = SMOOTH_OUTLINE
        outline_px = scale_points(base, self.size, self.height, pad=pad)

        # 1) 填充（从底部涨上来）
        if ratio > 0:
            level = level_for(ratio)
            filled = clip_below(base, level)
            if len(filled) >= 3:
                color = burn_color(self._phase) if state == "burning" else fill_color(ratio)
                canvas.create_polygon(
                    [coord for point in scale_points(filled, self.size, self.height, pad=pad)
                     for coord in point],
                    fill=color, outline="",
                )

        # 2) 轮廓画在填充之上，保证边界清晰
        canvas.create_polygon(
            [coord for point in outline_px for coord in point],
            fill="", outline=EMPTY_COLOR, width=2,
        )

        # 3) 燃烧：上升的火星
        if state == "burning":
            self._draw_sparks(ratio)

        # 4) 可选数字
        if self._show_count:
            canvas.create_text(
                self.size / 2, self.height * 0.52,
                text=str(unread), fill="#ffffff" if ratio > 0.45 else EMPTY_COLOR,
                font=("Segoe UI", int(self.size * 0.16), "bold"),
            )

    def _draw_sparks(self, ratio: float):
        """几颗随机上升的小点，制造「在烧」的感觉（确定性伪随机，避免闪烁跳变）。"""
        import math
        for i in range(7):
            seed = i * 1.7 + self._phase * 2.0
            cycle = seed % 1.0                      # 0→1 的上升循环
            x = self.size / 2 + math.sin(seed * 3.1) * self.size * 0.22
            y = self.height * (0.80 - cycle * 0.62)
            radius = max(1.2, self.size * 0.022 * (1.0 - cycle * 0.7))
            color = burn_color((self._phase + i * 0.18) % 1.0)
            self.canvas.create_oval(x - radius, y - radius, x + radius, y + radius,
                                    fill=color, outline="")

    # ---------------- 主循环 ----------------
    def _tick(self):
        if self._stop.is_set():
            return
        if state_of(self._unread, self.capacity) == "burning":
            self._phase = (self._phase + TICK_MS / 1400.0) % 1.0
            self._redraw()
        self.root.after(TICK_MS, self._tick)

    def _poll_data(self):
        if self._stop.is_set():
            return
        self._redraw()
        self.root.after(POLL_MS, self._poll_data)

    def run(self) -> int:
        log.info("火花挂件已启动（容量 %d 条填满）", self.capacity)
        self._thread = threading.Thread(target=self._worker, name="flame-worker", daemon=True)
        self._thread.start()
        self.root.after(0, self._poll_data)
        self.root.after(0, self._tick)
        try:
            self.root.mainloop()
        finally:
            self._stop.set()
            self._refresh_now.set()
            if self._thread:
                self._thread.join(timeout=3)
            try:
                self.root.destroy()
            except tk.TclError:
                pass
        return 0

    def stop(self):
        self._stop.set()
        self._refresh_now.set()
        try:
            self.root.quit()
        except tk.TclError:
            pass
