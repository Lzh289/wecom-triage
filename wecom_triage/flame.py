"""桌面火花挂件的纯逻辑：轮廓几何、填充比例、配色、状态。

这部分不依赖 Tk，方便单测——真正画图在 ``widget.py``。

火焰形状用归一化坐标（0~1，y 向下），尖端在上、底边在 ``y=0.94``。
填充从底部往上涨：按比例把多边形裁到 ``y >= level`` 的区域。
"""

# 归一化轮廓：细长的尖顶 + 两侧火舌卷 + 圆底
FLAME_OUTLINE = [
    (0.515, 0.00),   # 尖端（略偏右，火苗不那么对称）
    (0.575, 0.10),
    (0.615, 0.22),
    (0.600, 0.33),   # 右内凹
    (0.700, 0.26),   # 右火舌尖
    (0.795, 0.39),
    (0.845, 0.55),
    (0.790, 0.72),
    (0.665, 0.86),
    (0.500, 0.95),   # 底部中点
    (0.335, 0.86),
    (0.210, 0.72),
    (0.155, 0.55),
    (0.205, 0.39),
    (0.300, 0.26),   # 左火舌尖
    (0.400, 0.33),   # 左内凹
    (0.385, 0.22),
    (0.455, 0.10),
]

TOP = min(y for _, y in FLAME_OUTLINE)      # 0.00
BOTTOM = max(y for _, y in FLAME_OUTLINE)   # 0.94

EMPTY_COLOR = "#8d97a8"        # 空：灰色轮廓
FILL_LOW = "#ffc857"           # 刚有未读：浅橙
FILL_HIGH = "#ff4d00"          # 快满：深橙红
BURN_A = "#ff4d00"             # 燃烧时在两种颜色之间呼吸
BURN_B = "#ffb703"


def fill_ratio(unread: int, capacity: int = 50) -> float:
    """未读数 → 填充比例（0~1）。

    用平方根曲线：消息从 0 到几条时涨得明显，接近满时变慢，
    这样「刚来一条」也能看见火花亮一点，而不是一直贴着 0。
    """
    if capacity <= 0:
        raise ValueError("capacity 必须大于 0")
    if unread <= 0:
        return 0.0
    ratio = (unread / float(capacity)) ** 0.5
    return min(1.0, ratio)


def level_for(ratio: float) -> float:
    """填充比例 → 裁剪高度（归一化 y）。ratio=0 时在底边，ratio=1 时在顶端。"""
    ratio = max(0.0, min(1.0, ratio))
    return BOTTOM - ratio * (BOTTOM - TOP)


def clip_below(points, level: float) -> list:
    """把多边形裁到 ``y >= level`` 的区域（Sutherland–Hodgman，单条半平面）。

    火焰的多边形在 y 轴上是「上尖下宽」的，用一条水平线切一刀正好得到
    填充区域；直接画这个裁剪后的多边形比逐行扫描干净得多。
    """
    if not points:
        return []
    out = []
    count = len(points)
    for i in range(count):
        cur = points[i]
        nxt = points[(i + 1) % count]
        cur_in = cur[1] >= level
        nxt_in = nxt[1] >= level
        if cur_in:
            out.append(cur)
        if cur_in != nxt_in:                     # 这条边穿过裁剪线，补交点
            dy = nxt[1] - cur[1]
            if dy != 0:
                t = (level - cur[1]) / dy
                out.append((cur[0] + t * (nxt[0] - cur[0]), level))
    return out


def scale_points(points, width: float, height: float, pad: float = 0.0) -> list:
    """归一化坐标 → 画布像素。"""
    inner_w = max(1.0, width - 2 * pad)
    inner_h = max(1.0, height - 2 * pad)
    return [(pad + x * inner_w, pad + y * inner_h) for x, y in points]


def smooth_closed(points, per_segment: int = 8) -> list:
    """把折线密采样成平滑曲线（Catmull–Rom，闭合）。

    为什么要自己密采样：Tk 的 ``smooth=True`` 会把所有边都圆角化，
    包括「填充面那条水平切线」——那样液面会鼓起来。
    先密采样再用直边绘制，两侧圆润、顶部平直。
    """
    if len(points) < 3:
        return list(points)
    count = len(points)
    out = []
    for i in range(count):
        p0 = points[(i - 1) % count]
        p1 = points[i]
        p2 = points[(i + 1) % count]
        p3 = points[(i + 2) % count]
        for step in range(per_segment):
            t = step / float(per_segment)
            t2 = t * t
            t3 = t2 * t
            x = 0.5 * ((2 * p1[0]) + (-p0[0] + p2[0]) * t
                       + (2 * p0[0] - 5 * p1[0] + 4 * p2[0] - p3[0]) * t2
                       + (-p0[0] + 3 * p1[0] - 3 * p2[0] + p3[0]) * t3)
            y = 0.5 * ((2 * p1[1]) + (-p0[1] + p2[1]) * t
                       + (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * t2
                       + (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * t3)
            out.append((x, y))
    return out


SMOOTH_OUTLINE = smooth_closed(FLAME_OUTLINE, per_segment=10)


def _hex_to_rgb(color: str) -> tuple:
    color = color.lstrip("#")
    return tuple(int(color[i:i + 2], 16) for i in (0, 2, 4))


def _rgb_to_hex(rgb) -> str:
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(round(c)))) for c in rgb)


def lerp_color(start: str, end: str, t: float) -> str:
    """两个颜色之间线性插值（t 超出 0~1 会被夹住）。"""
    t = max(0.0, min(1.0, t))
    a, b = _hex_to_rgb(start), _hex_to_rgb(end)
    return _rgb_to_hex(tuple(a[i] + (b[i] - a[i]) * t for i in range(3)))


def fill_color(ratio: float) -> str:
    """按填充比例取颜色：越满越深（浅橙 → 橙红）。"""
    return lerp_color(FILL_LOW, FILL_HIGH, max(0.0, min(1.0, ratio)))


def burn_color(phase: float) -> str:
    """燃烧动画的颜色呼吸，phase 是 0~1 的周期相位。"""
    import math
    wave = 0.5 + 0.5 * math.sin(phase * 2 * math.pi)
    return lerp_color(BURN_A, BURN_B, wave)


def state_of(unread: int, capacity: int = 50) -> str:
    """空 / 填充中 / 满（燃烧）。"""
    if unread <= 0:
        return "empty"
    return "burning" if unread >= capacity else "filling"


def wobble(points, phase: float, amplitude: float = 0.012) -> list:
    """燃烧时让轮廓轻微抖动；空白状态不用，保持形状干净。"""
    import math
    out = []
    for index, (x, y) in enumerate(points):
        dx = math.sin(phase * 2 * math.pi + index * 0.9) * amplitude
        dy = math.cos(phase * 2 * math.pi + index * 1.3) * amplitude * 0.6
        out.append((x + dx, y + dy))
    return out
