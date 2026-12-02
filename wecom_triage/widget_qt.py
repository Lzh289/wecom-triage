"""桌面火花挂件（Qt 渲染版）。

和 ``widget.py`` 的 Tk 版相比，这版能做出参考图那种效果：
多层渐变火焰（绯红外焰 → 暖橙中层 → 白黄核心）、柔光晕、飞溅火星。

为什么单独一版：Tkinter 的画布**没有 alpha 混合**，只能纯色填充，
所以做不出柔边和光晕；Qt 的 QPainter 有完整的抗锯齿 + 径向渐变。

依赖是可选的：装了 PyQt6 就用这版，没装自动退回 Tk 版。
    pip install PyQt6
"""
import logging
import math
import threading
import tkinter as tk   # 只为拿屏幕尺寸做默认位置，失败也无所谓

from . import config as cfgmod
from .collector import Collector
from .flame import fill_ratio, state_of
from .source import SourceError, open_source

log = logging.getLogger(__name__)

# ---------------------------------------------------------------- 配色
OUTER_TOP = "#d92d20"      # 外焰顶部：绯红
OUTER_BOTTOM = "#ff7a18"   # 外焰底部：橙
MID_TOP = "#ff8a1f"        # 中层：暖橙
MID_BOTTOM = "#ffc93c"     # 中层底部：金黄
CORE_TOP = "#fff4b8"       # 核心：白黄
CORE_BOTTOM = "#fffdf0"    # 核心底部：近白
GLOW = "#ff9a3d"           # 光晕
OUTLINE = "#8d97a8"        # 空状态轮廓

# 外轮廓（归一化，y 向下）：高尖顶 + 两侧火舌 + 圆底
OUTLINE_POINTS = [
    (0.500, 0.020),   # 尖端
    (0.560, 0.140),
    (0.600, 0.280),
    (0.580, 0.380),   # 右内凹
    (0.665, 0.300),   # 右火舌尖
    (0.780, 0.440),
    (0.820, 0.580),
    (0.780, 0.720),
    (0.680, 0.840),
    (0.600, 0.900),
    (0.500, 0.930),   # 底部中点
    (0.400, 0.900),
    (0.320, 0.840),
    (0.220, 0.720),
    (0.180, 0.580),
    (0.220, 0.440),
    (0.335, 0.300),   # 左火舌尖
    (0.420, 0.380),   # 左内凹
    (0.400, 0.280),
    (0.440, 0.140),
]


def _catmull_rom(points, per_segment=12):
    """闭合 Catmull–Rom 采样，把 20 个控制点变成 240 个点的平滑轮廓。"""
    if len(points) < 3:
        return list(points)
    out = []
    count = len(points)
    for i in range(count):
        p0 = points[(i - 1) % count]
        p1 = points[i]
        p2 = points[(i + 1) % count]
        p3 = points[(i + 2) % count]
        for step in range(per_segment):
            t = step / float(per_segment)
            t2, t3 = t * t, t * t * t
            x = 0.5 * (2 * p1[0] + (-p0[0] + p2[0]) * t
                       + (2 * p0[0] - 5 * p1[0] + 4 * p2[0] - p3[0]) * t2
                       + (-p0[0] + 3 * p1[0] - 3 * p2[0] + p3[0]) * t3)
            y = 0.5 * (2 * p1[1] + (-p0[1] + p2[1]) * t
                       + (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * t2
                       + (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * t3)
            out.append((x, y))
    return out


class FlamePainter:
    """矢量版：内置多层渐变火焰（没有素材图时的兜底）。"""

    def __init__(self, width: int, height: int):
        from PyQt6.QtCore import QPointF
        from PyQt6.QtGui import QPainterPath, QPolygonF

        self.width = width
        self.height = height
        base = _catmull_rom(OUTLINE_POINTS, per_segment=12)

        def to_path(points):
            path = QPainterPath()
            path.addPolygon(QPolygonF([QPointF(x * width, y * height) for x, y in points]))
            path.closeSubpath()
            return path

        self.outer = to_path(base)
        self.mid = to_path(self._shrink(base, 0.80))
        self.core = to_path(self._shrink(base, 0.52))

    @staticmethod
    def _shrink(points, factor, anchor=(0.5, 0.93)):
        ax, ay = anchor
        return [(ax + (x - ax) * factor, ay + (y - ay) * factor) for x, y in points]

    # ---------------- 绘制 ----------------
    def paint(self, painter, ratio: float, phase: float, state: str,
              unread: int, show_count: bool):
        from PyQt6.QtCore import QPointF, QRectF
        from PyQt6.QtGui import QColor, QPen, QRadialGradient, QLinearGradient

        painter.setRenderHint(painter.RenderHint.Antialiasing, True)

        if state == "empty":
            self._paint_outline(painter)
        else:
            self._paint_glow(painter, ratio, phase, state)
            painter.save()
            # 「填满」从底部往上涨：低于液面的部分才画
            if ratio < 1.0:
                level = self.height * (1.0 - 0.93 * ratio)
                painter.setClipRect(QRectF(0, level, self.width, self.height - level))
            wobble = 0.0
            if state == "burning":                     # 燃烧时轻微呼吸缩放
                wobble = 1.0 + 0.012 * math.sin(phase * 2 * math.pi)
                painter.translate(self.width / 2, self.height)
                painter.scale(wobble, wobble)
                painter.translate(-self.width / 2, -self.height)
            painter.setOpacity(0.50 + 0.50 * ratio)
            self._paint_layers(painter)
            painter.setOpacity(1.0)
            painter.restore()

        if state == "burning":
            self._paint_sparks(painter, phase)

        if show_count:
            self._paint_count(painter, unread, ratio)

    def _paint_outline(self, painter):
        from PyQt6.QtCore import Qt
        from PyQt6.QtGui import QColor, QPen
        pen = QPen(QColor(OUTLINE), 2.0)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(QColor(0, 0, 0, 0))
        painter.drawPath(self.outer)


    def _paint_glow(self, painter, ratio, phase, state):
        from PyQt6.QtCore import QPointF
        from PyQt6.QtGui import QColor, QRadialGradient

        center = QPointF(self.width * 0.5, self.height * 0.62)
        radius = self.width * (0.52 + 0.06 * ratio)
        grad = QRadialGradient(center, radius)
        strength = 0.55 if state == "burning" else 0.30 + 0.35 * ratio
        if state == "burning":
            strength += 0.12 * math.sin(phase * 2 * math.pi)
        base = QColor(GLOW)
        base.setAlpha(int(max(0.0, min(1.0, strength)) * 110))
        grad.setColorAt(0.0, base)
        mid = QColor(GLOW)
        mid.setAlpha(int(base.alpha() * 0.35))
        grad.setColorAt(0.55, mid)
        end = QColor(GLOW)
        end.setAlpha(0)
        grad.setColorAt(1.0, end)
        painter.setPen(QColor(0, 0, 0, 0))
        painter.setBrush(grad)
        painter.drawEllipse(center, radius, radius)

    def _paint_layers(self, painter):
        from PyQt6.QtCore import QPointF
        from PyQt6.QtGui import QColor, QLinearGradient

        def vertical_gradient(top_color, bottom_color):
            grad = QLinearGradient(QPointF(0, 0), QPointF(0, self.height))
            grad.setColorAt(0.0, QColor(top_color))
            grad.setColorAt(1.0, QColor(bottom_color))
            return grad

        painter.setPen(QColor(0, 0, 0, 0))
        painter.setBrush(vertical_gradient(OUTER_TOP, OUTER_BOTTOM))
        painter.drawPath(self.outer)
        painter.setBrush(vertical_gradient(MID_TOP, MID_BOTTOM))
        painter.drawPath(self.mid)
        painter.setBrush(vertical_gradient(CORE_TOP, CORE_BOTTOM))
        painter.drawPath(self.core)

    def _paint_sparks(self, painter, phase):
        """火星：确定性伪随机，向上飘散并逐渐变小、变淡。"""
        from PyQt6.QtCore import QPointF, QRectF
        from PyQt6.QtGui import QColor, QPainterPath, QPen

        painter.setPen(QColor(0, 0, 0, 0))
        for i in range(9):
            seed = i * 1.7 + phase * 1.6
            cycle = seed % 1.0
            x = self.width * (0.5 + math.sin(seed * 3.3) * 0.30)
            y = self.height * (0.86 - cycle * 0.72)
            alpha = int(200 * (1.0 - cycle) ** 1.5)
            if alpha <= 6:
                continue
            size = self.width * (0.012 + 0.016 * (1.0 - cycle))
            color = QColor(255, int(150 + 90 * (1 - cycle)), 60, alpha)
            painter.setBrush(color)
            painter.drawEllipse(QPointF(x, y), size, size)

        # 几颗四角星，像参考图里的高光
        for i in range(3):
            seed = i * 2.3 + phase
            cycle = seed % 1.0
            cx = self.width * (0.5 + math.sin(seed * 2.1) * 0.28)
            cy = self.height * (0.55 - cycle * 0.42)
            alpha = int(170 * (1.0 - cycle))
            if alpha <= 10:
                continue
            r = self.width * 0.035
            star = QPainterPath()
            star.moveTo(cx, cy - r)
            star.quadTo(cx + r * 0.16, cy - r * 0.16, cx + r, cy)
            star.quadTo(cx + r * 0.16, cy + r * 0.16, cx, cy + r)
            star.quadTo(cx - r * 0.16, cy + r * 0.16, cx - r, cy)
            star.quadTo(cx - r * 0.16, cy - r * 0.16, cx, cy - r)
            painter.setBrush(QColor(255, 245, 210, alpha))
            painter.drawPath(star)

    def _paint_count(self, painter, unread, ratio):
        from PyQt6.QtCore import QPointF, Qt
        from PyQt6.QtGui import QColor, QFont

        font = QFont("Segoe UI", max(9, int(self.width * 0.11)))
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor("#ffffff") if ratio > 0.5 else QColor(OUTLINE))
        painter.drawText(
            QRectF(0, self.height * 0.42, self.width, self.height * 0.22),
            Qt.AlignmentFlag.AlignCenter, str(unread),
        )


# ---------------------------------------------------------------- 素材图
DEFAULT_ASSET_RELATIVE = ("assets", "spark.png")


def default_asset_path():
    """包内自带素材的位置（没有就返回 None）。"""
    import os

    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(here, *DEFAULT_ASSET_RELATIVE)
    return path if os.path.isfile(path) else None


def load_asset(path):
    """读取素材图；必须带 alpha 通道，否则返回 None（说明是白底图）。"""
    from PyQt6.QtGui import QImage

    if not path:
        return None
    img = QImage(path)
    if img.isNull() or not img.hasAlphaChannel():
        log.warning("素材图不可用（需要透明背景 PNG）：%s", path)
        return None
    # 全不透明也说明没抠图
    sample_transparent = False
    for y in range(0, img.height(), max(1, img.height() // 40)):
        for x in range(0, img.width(), max(1, img.width() // 40)):
            if img.pixelColor(x, y).alpha() < 16:
                sample_transparent = True
                break
        if sample_transparent:
            break
    if not sample_transparent:
        log.warning("素材图看起来没有透明区域，请用透明背景 PNG：%s", path)
        return None
    return img


class AssetFlamePainter:
    """用一张透明 PNG 当火焰素材。

    - 轮廓：从 alpha 边缘提取，画成灰色细线（未读为 0 时显示）
    - 填充：按未读比例把素材裁到液面以下
    - 燃烧：素材 + 光晕 + 上升火星
    """

    def __init__(self, width: int, height: int, image):
        from PyQt6.QtCore import Qt
        from PyQt6.QtGui import QColor, QImage, QPixmap

        self.width, self.height = width, height
        scaled = image.scaled(
            width, height,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.image = scaled.convertToFormat(QImage.Format.Format_ARGB32)
        self.pixmap = QPixmap.fromImage(self.image)
        self.offset_x = (width - self.image.width()) // 2
        self.offset_y = (height - self.image.height()) // 2
        self.outline = self._build_outline()

    def _build_outline(self):
        """只描「最大的那块火焰」的外轮廓。

        素材图里还有飞溅的火星和柔光，直接按 alpha 边界描边会得到一堆噪点；
        所以先按 alpha 阈值取实心区域，做连通块分析只留最大的一块，
        再取它的边界。一次性计算，之后每帧直接用。
        """
        from PyQt6.QtGui import QColor, QImage

        src = self.image
        w, h = src.width(), src.height()
        threshold = 200

        # 1) 二值化
        solid = [[False] * w for _ in range(h)]
        for y in range(h):
            for x in range(w):
                if src.pixelColor(x, y).alpha() >= threshold:
                    solid[y][x] = True

        # 2) 4 连通找最大块
        seen = [[False] * w for _ in range(h)]
        best = []
        for y0 in range(h):
            for x0 in range(w):
                if not solid[y0][x0] or seen[y0][x0]:
                    continue
                stack = [(x0, y0)]
                seen[y0][x0] = True
                comp = []
                while stack:
                    x, y = stack.pop()
                    comp.append((x, y))
                    for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                        if 0 <= nx < w and 0 <= ny < h and solid[ny][nx] and not seen[ny][nx]:
                            seen[ny][nx] = True
                            stack.append((nx, ny))
                if len(comp) > len(best):
                    best = comp

        mask = [[False] * w for _ in range(h)]
        for x, y in best:
            mask[y][x] = True

        # 3) 取边界（含 1px 抗锯齿）
        outline = QImage(w, h, QImage.Format.Format_ARGB32)
        outline.fill(QColor(0, 0, 0, 0))
        edge = QColor(OUTLINE)
        edge.setAlpha(230)
        soft = QColor(OUTLINE)
        soft.setAlpha(90)

        def inside(x, y):
            return 0 <= x < w and 0 <= y < h and mask[y][x]

        for y in range(h):
            for x in range(w):
                if not mask[y][x]:
                    continue
                if (not inside(x - 1, y) or not inside(x + 1, y)
                        or not inside(x, y - 1) or not inside(x, y + 1)):
                    outline.setPixelColor(x, y, edge)
                elif (not inside(x - 1, y - 1) or not inside(x + 1, y - 1)
                        or not inside(x - 1, y + 1) or not inside(x + 1, y + 1)):
                    outline.setPixelColor(x, y, soft)
        return outline

    def paint(self, painter, ratio: float, phase: float, state: str,
              unread: int, show_count: bool):
        from PyQt6.QtCore import QPointF, QRectF, Qt
        from PyQt6.QtGui import QColor, QPainter, QRadialGradient

        painter.setRenderHint(painter.RenderHint.Antialiasing, True)

        if state == "empty":
            painter.drawImage(self.offset_x, self.offset_y, self.outline)
        else:
            # 光晕一开始就有，强度随未读比例增强
            self._paint_glow(painter, ratio, phase, state)
            painter.save()
            if state == "burning":
                breathe = 1.0 + 0.012 * math.sin(phase * 2 * math.pi)
                painter.translate(self.width / 2, self.height)
                painter.scale(breathe, breathe)
                painter.translate(-self.width / 2, -self.height)

            # 0) 先铺一层很淡的整朵火焰：少量未读时也能看出「有东西」
            painter.setOpacity(0.16 + 0.14 * ratio)
            painter.drawPixmap(self.offset_x, self.offset_y, self.pixmap)

            # 1) 本体：亮度随未读从暗到亮（未满时顶部柔边淡出）
            painter.setOpacity(0.45 + 0.55 * ratio)
            self._paint_body(painter, ratio)

            # 2) 加色提亮：再叠一次自身，越满高光越亮、核心越白
            if ratio > 0.12:
                painter.setCompositionMode(
                    QPainter.CompositionMode.CompositionMode_Plus)
                painter.setOpacity(min(1.0, (ratio ** 1.6) * 1.1))
                self._paint_body(painter, ratio)

            painter.setCompositionMode(
                QPainter.CompositionMode.CompositionMode_SourceOver)
            painter.restore()
            painter.setOpacity(1.0)

        if state == "burning":
            self._paint_sparks(painter, phase)

        if show_count:
            self._paint_count(painter, unread, ratio)

    def _paint_body(self, painter, ratio):
        """画素材本体；未填满时顶部用 alpha 渐变淡出，避免一条硬切边。"""
        from PyQt6.QtCore import QPointF
        from PyQt6.QtGui import QColor, QImage, QLinearGradient, QPainter

        if ratio >= 0.999:
            painter.drawPixmap(self.offset_x, self.offset_y, self.pixmap)
            return

        # 液面位置 + 一段渐隐带
        level = self.height * (1.0 - 0.93 * ratio)
        fade = max(6.0, self.height * 0.12)

        body = QImage(self.width, self.height, QImage.Format.Format_ARGB32)
        body.fill(QColor(0, 0, 0, 0))
        inner = QPainter(body)
        inner.drawPixmap(self.offset_x, self.offset_y, self.pixmap)

        grad = QLinearGradient(QPointF(0, level - fade), QPointF(0, level + fade))
        grad.setColorAt(0.0, QColor(0, 0, 0, 0))
        grad.setColorAt(1.0, QColor(0, 0, 0, 255))
        inner.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        inner.fillRect(0, 0, self.width, self.height, grad)
        inner.end()

        painter.drawImage(0, 0, body)

    def _paint_glow(self, painter, ratio, phase, state):
        from PyQt6.QtCore import QPointF
        from PyQt6.QtGui import QColor, QRadialGradient

        center = QPointF(self.width * 0.5, self.height * 0.62)
        radius = self.width * (0.40 + 0.20 * ratio)
        grad = QRadialGradient(center, radius)
        strength = 0.12 + 0.55 * ratio
        if state == "burning":
            strength += 0.15 * math.sin(phase * 2 * math.pi)
        base = QColor(GLOW)
        base.setAlpha(int(strength * 120))
        grad.setColorAt(0.0, base)
        mid = QColor(GLOW)
        mid.setAlpha(int(base.alpha() * 0.3))
        grad.setColorAt(0.55, mid)
        end = QColor(GLOW)
        end.setAlpha(0)
        grad.setColorAt(1.0, end)
        painter.setPen(QColor(0, 0, 0, 0))
        painter.setBrush(grad)
        painter.drawEllipse(center, radius, radius)

    def _paint_sparks(self, painter, phase):
        from PyQt6.QtCore import QPointF
        from PyQt6.QtGui import QColor

        painter.setPen(QColor(0, 0, 0, 0))
        for i in range(8):
            seed = i * 1.7 + phase * 1.6
            cycle = seed % 1.0
            x = self.width * (0.5 + math.sin(seed * 3.3) * 0.30)
            y = self.height * (0.82 - cycle * 0.62)
            alpha = int(190 * (1.0 - cycle) ** 1.5)
            if alpha <= 6:
                continue
            size = self.width * (0.010 + 0.012 * (1.0 - cycle))
            painter.setBrush(QColor(255, int(160 + 80 * (1 - cycle)), 70, alpha))
            painter.drawEllipse(QPointF(x, y), size, size)

    def _paint_count(self, painter, unread, ratio):
        from PyQt6.QtCore import QRectF, Qt
        from PyQt6.QtGui import QColor, QFont

        font = QFont("Segoe UI", max(9, int(self.width * 0.11)))
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor("#ffffff") if ratio > 0.5 else QColor(OUTLINE))
        painter.drawText(
            QRectF(0, self.height * 0.42, self.width, self.height * 0.22),
            Qt.AlignmentFlag.AlignCenter, str(unread),
        )


def make_painter(width: int, height: int, asset_path=None):
    """有素材就画素材，没有就退回内置矢量火焰。"""
    path = asset_path or default_asset_path()
    image = load_asset(path)
    if image is not None:
        log.info("火花挂件使用素材图：%s", path)
        return AssetFlamePainter(width, height, image)
    if path:
        log.warning("素材图加载失败，改用内置矢量火焰：%s", path)
    return FlamePainter(width, height)



class QtFlameWidget:
    """PyQt6 版挂件窗口：无边框、背景透明、置顶。"""

    def __init__(self, store, config_path: str, capacity: int = 50,
                 interval: float = 60.0, size: int = 170,
                 source_kwargs: dict = None, auto_collect: bool = True,
                 asset_path: str = None, title: str = "未读火花"):
        from PyQt6.QtWidgets import QApplication, QWidget

        self.store = store
        self.config_path = config_path
        self.capacity = int(capacity)
        self.interval = max(5.0, float(interval))
        self.size = int(max(80, size))
        self.height = int(self.size * 1.18)
        self.source_kwargs = dict(source_kwargs or {})
        self.auto_collect = auto_collect
        self._unread = 0
        self._phase = 0.0
        self._show_count = False
        self._stop = threading.Event()
        self._refresh_now = threading.Event()
        self._thread = None
        self._drag = None
        self._moved = False
        self._last_painted = None      # (未读, 状态, 是否显示数字)，用于判断要不要重绘

        self.title = title
        self.app = QApplication.instance() or QApplication([])
        self.window = self._build_window(QWidget)
        self.painter = make_painter(self.size, self.height, asset_path)

    def _build_window(self, QWidget):
        from PyQt6.QtCore import Qt, QTimer

        win = QWidget()
        win.setWindowTitle(self.title)
        win.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        win.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        win.resize(self.size, self.height)
        win.move(*self._load_position())

        win.paintEvent = self._paint
        win.mousePressEvent = self._mouse_press
        win.mouseMoveEvent = self._mouse_move
        win.mouseReleaseEvent = self._mouse_release
        win.mouseDoubleClickEvent = self._toggle_count
        win.contextMenuEvent = self._context_menu

        self._timer = QTimer(win)
        self._timer.timeout.connect(self._tick)
        self._timer.start(40)              # 25fps
        return win

    # ---------------- 位置 ----------------
    def _load_position(self):
        try:
            saved = self.store.get_meta("widget_pos")
            if saved:
                x, y = (int(v) for v in saved.split(","))
                return x, y
        except Exception:
            pass
        try:
            screen_w = self.app.primaryScreen().geometry().width()
        except Exception:
            screen_w = 1920
        return max(0, screen_w - self.size - 40), 80

    def _save_position(self):
        try:
            if hasattr(self.store, "set_meta"):
                self.store.set_meta("widget_pos", f"{self.window.x()},{self.window.y()}")
        except Exception:
            log.debug("保存挂件位置失败", exc_info=True)

    # ---------------- 交互 ----------------
    def _mouse_press(self, event):
        from PyQt6.QtCore import Qt
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag = event.globalPosition().toPoint() - self.window.pos()
            self._moved = False

    def _mouse_move(self, event):
        from PyQt6.QtCore import Qt
        if self._drag is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.window.move(event.globalPosition().toPoint() - self._drag)
            self._moved = True

    def _mouse_release(self, event):
        if self._moved:
            self._save_position()
            self._drag = None
            return
        self._drag = None
        from PyQt6.QtCore import Qt
        if event.button() == Qt.MouseButton.LeftButton:
            # 单击 = 打开面板；双击会在 250ms 内到达并取消它，改成切换数字
            self._schedule_open()

    def _schedule_open(self):
        from PyQt6.QtCore import QTimer
        if getattr(self, "_click_timer", None) is None:
            self._click_timer = QTimer(self.window)
            self._click_timer.setSingleShot(True)
            self._click_timer.timeout.connect(self._open_panel)
        self._click_timer.start(250)

    def _open_panel(self):
        from .panel_open import open_panel
        try:
            open_panel(self.store, self.config_path, self.source_kwargs)
        except Exception as e:
            log.warning("打开面板失败：%s", e)

    def _toggle_count(self, _event=None):
        if getattr(self, "_click_timer", None) is not None:
            self._click_timer.stop()        # 双击不该同时打开面板
        self._show_count = not self._show_count
        self.window.update()

    def _context_menu(self, event):
        from PyQt6.QtWidgets import QMenu

        menu = QMenu(self.window)
        menu.addAction(f"未读 {self._unread} 条").setEnabled(False)
        menu.addSeparator()
        menu.addAction("打开面板", self._open_panel)
        menu.addAction("立即刷新", self._trigger_refresh)
        menu.addAction("隐藏数字" if self._show_count else "显示数字", self._toggle_count)
        menu.addSeparator()
        menu.addAction("退出", self.stop)
        menu.exec(event.globalPos())

    def _trigger_refresh(self):
        self._refresh_now.set()

    # ---------------- 数据 ----------------
    def _worker(self):
        while not self._stop.is_set():
            try:
                cfg = cfgmod.load(self.config_path)
                source = open_source(**self.source_kwargs)
                if self.auto_collect:
                    Collector(source, self.store, cfg).sync()
                self._unread = self._count_unread(cfg)
            except SourceError as e:
                log.warning("挂件采集失败：%s", e)
            except Exception:
                log.warning("挂件刷新异常", exc_info=True)
            self._refresh_now.wait(timeout=self.interval)
            self._refresh_now.clear()

    def _count_unread(self, cfg) -> int:
        from .pipeline import snapshot
        summary = (snapshot(self.store, cfg) or {}).get("summary") or {}
        for key in ("源库未读", "微信未读", "总未读"):
            if key in summary:
                return max(0, int(summary[key] or 0))
        return 0

    # ---------------- 绘制 ----------------
    def _paint(self, _event):
        from PyQt6.QtGui import QPainter

        painter = QPainter(self.window)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        state = state_of(self._unread, self.capacity)
        ratio = fill_ratio(self._unread, self.capacity)
        self.painter.paint(painter, ratio, self._phase, state,
                           self._unread, self._show_count)
        painter.end()

    def _tick(self):
        """每 40ms 跑一次：状态变了要重绘，燃烧时还要推进动画。

        之前只在「燃烧」时调用 update()，导致未读从 0 变成 2（非燃烧状态）
        时画面永远停在上一次绘制的样子——挂件看着一直不亮。
        """
        state = state_of(self._unread, self.capacity)
        key = (self._unread, state, self._show_count)
        if key != self._last_painted:
            self._last_painted = key
            self.window.update()
        elif state == "burning":
            self._phase = (self._phase + 40 / 1400.0) % 1.0
            self.window.update()

    # ---------------- 生命周期 ----------------
    def run(self) -> int:
        log.info("火花挂件已启动（PyQt6 渲染，容量 %d 条填满）", self.capacity)
        self._thread = threading.Thread(target=self._worker, name="flame-worker", daemon=True)
        self._thread.start()
        self.window.show()
        try:
            self.app.exec()
        finally:
            self._stop.set()
            self._refresh_now.set()
            if self._thread:
                self._thread.join(timeout=3)
        return 0

    def stop(self):
        self._stop.set()
        self._refresh_now.set()
        self.app.quit()
