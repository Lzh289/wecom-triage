"""火花挂件的纯逻辑测试（不需要 Tk 窗口）。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from wecom_triage.flame import (
    BOTTOM, FLAME_OUTLINE, SMOOTH_OUTLINE, TOP,
    burn_color, clip_below, fill_color, fill_ratio, level_for,
    scale_points, smooth_closed, state_of, wobble,
)


class TestFillRatio(unittest.TestCase):
    def test_zero_unread_is_empty(self):
        self.assertEqual(fill_ratio(0), 0.0)
        self.assertEqual(fill_ratio(-3), 0.0)

    def test_capacity_fills_completely(self):
        self.assertEqual(fill_ratio(50, capacity=50), 1.0)

    def test_never_exceeds_one(self):
        self.assertEqual(fill_ratio(5000, capacity=50), 1.0)

    def test_early_messages_are_visible(self):
        """刚开始来一两条也要看得出变化，不能一直贴在 0。"""
        one = fill_ratio(1, capacity=100)
        ten = fill_ratio(10, capacity=100)
        self.assertGreater(one, 0.05)
        self.assertGreater(ten, one)
        # 平方根曲线：10% 的未读应该填到 30% 以上
        self.assertGreater(ten, 0.3)

    def test_rejects_bad_capacity(self):
        with self.assertRaises(ValueError):
            fill_ratio(1, capacity=0)


class TestLevel(unittest.TestCase):
    def test_bottom_when_empty(self):
        self.assertAlmostEqual(level_for(0.0), BOTTOM)

    def test_top_when_full(self):
        self.assertAlmostEqual(level_for(1.0), TOP)

    def test_monotonic(self):
        levels = [level_for(r) for r in (0.0, 0.25, 0.5, 0.75, 1.0)]
        self.assertEqual(levels, sorted(levels, reverse=True), "比例越大裁剪线越高")


def _polygon_area(points) -> float:
    if len(points) < 3:
        return 0.0
    total = 0.0
    for i in range(len(points)):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % len(points)]
        total += x1 * y2 - x2 * y1
    return abs(total) / 2.0


class TestClip(unittest.TestCase):
    def test_full_ratio_keeps_everything(self):
        clipped = clip_below(FLAME_OUTLINE, level_for(1.0))
        self.assertEqual(len(clipped), len(FLAME_OUTLINE))

    def test_empty_ratio_leaves_nothing_to_draw(self):
        """比例 0 时裁剪线正好在底边，剩下的点退化成一条线，面积为 0。"""
        clipped = clip_below(FLAME_OUTLINE, level_for(0.0))
        self.assertLess(_polygon_area(clipped), 1e-9, "空状态下不应该有可见的填充面")

    def test_partial_fill_keeps_only_lower_part(self):
        level = level_for(0.5)
        clipped = clip_below(FLAME_OUTLINE, level)
        self.assertGreater(len(clipped), 3)
        for _x, y in clipped:
            self.assertGreaterEqual(y, level - 1e-9, "裁剪后不应有高于液面的点")

    def test_area_grows_with_ratio(self):
        def area(points):
            if len(points) < 3:
                return 0.0
            total = 0.0
            for i in range(len(points)):
                x1, y1 = points[i]
                x2, y2 = points[(i + 1) % len(points)]
                total += x1 * y2 - x2 * y1
            return abs(total) / 2.0

        areas = [area(clip_below(FLAME_OUTLINE, level_for(r))) for r in (0.2, 0.5, 0.8)]
        self.assertLess(areas[0], areas[1])
        self.assertLess(areas[1], areas[2])

    def test_clip_is_stable_on_smooth_outline(self):
        level = level_for(0.4)
        clipped = clip_below(SMOOTH_OUTLINE, level)
        self.assertTrue(all(y >= level - 1e-9 for _x, y in clipped))


class TestGeometry(unittest.TestCase):
    def test_smooth_has_subdivisions(self):
        smooth = smooth_closed(FLAME_OUTLINE, per_segment=4)
        self.assertEqual(len(smooth), len(FLAME_OUTLINE) * 4)

    def test_smooth_stays_within_bounds(self):
        xs = [x for x, _ in SMOOTH_OUTLINE]
        ys = [y for _, y in SMOOTH_OUTLINE]
        # Catmull–Rom 会有轻微过冲，允许一点余量
        self.assertGreater(min(xs), -0.1)
        self.assertLess(max(xs), 1.1)
        self.assertGreater(min(ys), -0.1)
        self.assertLess(max(ys), 1.1)

    def test_scale_maps_into_canvas(self):
        pts = scale_points(SMOOTH_OUTLINE, 200, 240, pad=10)
        xs = [x for x, _ in pts]
        ys = [y for _, y in pts]
        self.assertGreaterEqual(min(xs), 9.9)
        self.assertLessEqual(max(xs), 190.1)
        self.assertGreaterEqual(min(ys), 9.9)
        self.assertLessEqual(max(ys), 230.1)

    def test_wobble_is_subtle(self):
        moved = wobble(SMOOTH_OUTLINE, phase=0.3)
        for (x0, y0), (x1, y1) in zip(SMOOTH_OUTLINE, moved):
            self.assertLess(abs(x1 - x0), 0.05)
            self.assertLess(abs(y1 - y0), 0.05)


class TestStateAndColor(unittest.TestCase):
    def test_states(self):
        self.assertEqual(state_of(0, capacity=50), "empty")
        self.assertEqual(state_of(1, capacity=50), "filling")
        self.assertEqual(state_of(49, capacity=50), "filling")
        self.assertEqual(state_of(50, capacity=50), "burning")
        self.assertEqual(state_of(999, capacity=50), "burning")

    def test_colors_are_valid_hex(self):
        for ratio in (0.0, 0.3, 1.0):
            color = fill_color(ratio)
            self.assertRegex(color, r"^#[0-9a-f]{6}$")
        for phase in (0.0, 0.25, 0.5, 0.75):
            self.assertRegex(burn_color(phase), r"^#[0-9a-f]{6}$")

    def test_fill_color_deepens(self):
        light = fill_color(0.1)
        deep = fill_color(1.0)
        self.assertNotEqual(light, deep)


if __name__ == "__main__":
    unittest.main(verbosity=2)
