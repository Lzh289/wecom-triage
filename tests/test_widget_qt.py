"""Qt 渲染版挂件的测试。

PyQt6 是**可选依赖**：没装就整体跳过，CI 上不会因为缺它失败。
装了的话用离屏 QImage 验证绘制逻辑（不弹窗口）。
"""
import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QImage, QPainter
    from PyQt6.QtWidgets import QApplication
    HAS_QT = True
except ImportError:                      # CI / 普通用户默认没有 PyQt6
    HAS_QT = False


def _ensure_app():
    return QApplication.instance() or QApplication([])


@unittest.skipUnless(HAS_QT, "需要可选依赖 PyQt6（pip install PyQt6）")
class TestQtFlamePainter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _ensure_app()
        from wecom_triage.flame import fill_ratio, state_of
        cls.fill_ratio = staticmethod(fill_ratio)
        cls.state_of = staticmethod(state_of)
        from wecom_triage.widget_qt import FlamePainter
        cls.FlamePainter = FlamePainter

    def _render(self, unread, capacity=10, phase=0.2):
        painter = self.FlamePainter(120, 140)
        img = QImage(120, 140, QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        painter.paint(p, self.fill_ratio(unread, capacity), phase,
                      self.state_of(unread, capacity), unread, False)
        p.end()
        return img

    def _alpha_bounds(self, img):
        """返回 (最上/最下 有像素的行, 不透明像素数)。"""
        top, bottom, count = None, None, 0
        for y in range(img.height()):
            row_has = False
            for x in range(img.width()):
                if (img.pixel(x, y) >> 24) & 0xFF:
                    row_has = True
                    count += 1
            if row_has:
                if top is None:
                    top = y
                bottom = y
        return top, bottom, count

    def test_empty_draws_outline_only(self):
        img = self._render(0)
        top, bottom, count = self._alpha_bounds(img)
        self.assertIsNotNone(top, "空状态也要画出轮廓")
        self.assertGreater(count, 50, "轮廓应该有一定像素")
        # 关键：火焰**内部**必须是透明的（只有边缘描边）
        cx, cy = img.width() // 2, int(img.height() * 0.62)
        self.assertEqual((img.pixel(cx, cy) >> 24) & 0xFF, 0,
                         "空状态的中间应该透出来")

    def test_filled_state_is_solid_inside(self):
        img = self._render(10)
        cx, cy = img.width() // 2, int(img.height() * 0.62)
        self.assertEqual((img.pixel(cx, cy) >> 24) & 0xFF, 255,
                         "填满后内部应该是不透明的")

    def test_filling_covers_more_than_empty(self):
        _, _, empty_count = self._alpha_bounds(self._render(0))
        _, _, half_count = self._alpha_bounds(self._render(4))
        _, _, full_count = self._alpha_bounds(self._render(10))
        self.assertGreater(half_count, empty_count)
        self.assertGreater(full_count, half_count, "填得越满，不透明像素越多")

    def test_fill_grows_from_bottom(self):
        img = self._render(4)
        top, bottom, _ = self._alpha_bounds(img)
        self.assertGreater(top, 10, "未填满时顶部应该是空的")
        self.assertGreater(bottom, img.height() * 0.6, "填充集中在下方")

    def test_burning_adds_brighter_core(self):
        img = self._render(30)
        center = img.pixel(img.width() // 2, int(img.height() * 0.72))
        r = (center >> 16) & 0xFF
        g = (center >> 8) & 0xFF
        b = center & 0xFF
        self.assertGreater(r, 180, "核心应该是暖色高亮")
        self.assertGreater(g, 150)

    def test_paths_scale_with_size(self):
        small = self.FlamePainter(80, 94)
        big = self.FlamePainter(240, 283)
        self.assertLess(small.outer.boundingRect().width(),
                        big.outer.boundingRect().width())
        self.assertAlmostEqual(big.outer.boundingRect().width(), 240 * 0.64, delta=20)


if __name__ == "__main__":
    unittest.main(verbosity=2)
