"""素材图渲染的测试：透明 PNG 才接受，轮廓/填充/燃烧按预期工作。

PyQt6 是可选依赖，没装整体跳过；CI 不受影响。
"""
import os
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from PyQt6.QtCore import QRectF, Qt
    from PyQt6.QtGui import QColor, QImage, QPainter
    from PyQt6.QtWidgets import QApplication
    HAS_QT = True
except ImportError:
    HAS_QT = False


def _app():
    return QApplication.instance() or QApplication([])


def _write_flame_png(path, opaque_background=False):
    """造一张「中间有个实心圆」的素材图。"""
    img = QImage(64, 64, QImage.Format.Format_ARGB32)
    img.fill(QColor("#ffffff") if opaque_background else Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(255, 120, 20, 255))
    p.drawEllipse(QRectF(16, 12, 32, 40))
    p.end()
    img.save(path)


@unittest.skipUnless(HAS_QT, "需要可选依赖 PyQt6（pip install PyQt6）")
class TestAssetLoading(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()
        from wecom_triage import widget_qt
        cls.mod = widget_qt

    def test_accepts_transparent_png(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "ok.png")
            _write_flame_png(path)
            self.assertIsNotNone(self.mod.load_asset(path))

    def test_rejects_opaque_png(self):
        """白底图不能直接用：会把整块白底贴到桌面上。"""
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "bad.png")
            _write_flame_png(path, opaque_background=True)
            self.assertIsNone(self.mod.load_asset(path))

    def test_missing_path_is_none(self):
        self.assertIsNone(self.mod.load_asset(None))
        self.assertIsNone(self.mod.load_asset(r"D:\definitely\not\here.png"))


@unittest.skipUnless(HAS_QT, "需要可选依赖 PyQt6（pip install PyQt6）")
class TestAssetPainter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = _app()
        from wecom_triage import widget_qt
        cls.mod = widget_qt
        cls.tmp = tempfile.TemporaryDirectory()
        cls.asset = os.path.join(cls.tmp.name, "spark.png")
        _write_flame_png(cls.asset)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _render(self, painter, unread, capacity=10):
        from wecom_triage.flame import fill_ratio, state_of
        img = QImage(120, 140, QImage.Format.Format_ARGB32)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        painter.paint(p, fill_ratio(unread, capacity), 0.2,
                      state_of(unread, capacity), unread, False)
        p.end()
        return img

    def _painter(self):
        image = self.mod.load_asset(self.asset)
        return self.mod.AssetFlamePainter(120, 140, image)

    def test_make_painter_prefers_asset(self):
        painter = self.mod.make_painter(120, 140, self.asset)
        self.assertIsInstance(painter, self.mod.AssetFlamePainter)

    def test_falls_back_to_vector_when_asset_missing(self):
        painter = self.mod.make_painter(120, 140, r"D:\no\such.png")
        self.assertIsInstance(painter, self.mod.FlamePainter)

    def test_empty_state_outline_keeps_center_clear(self):
        img = self._render(self._painter(), 0)
        cx, cy = img.width() // 2, int(img.height() * 0.62)
        self.assertEqual((img.pixel(cx, cy) >> 24) & 0xFF, 0,
                         "空状态只该有轮廓，中间必须透出来")
        # 但确实画了轮廓
        opaque = sum(1 for y in range(img.height()) for x in range(img.width())
                     if (img.pixel(x, y) >> 24) & 0xFF)
        self.assertGreater(opaque, 20)

    def test_filled_state_is_solid(self):
        img = self._render(self._painter(), 10)
        cx, cy = img.width() // 2, int(img.height() * 0.62)
        self.assertEqual((img.pixel(cx, cy) >> 24) & 0xFF, 255)

    def test_fill_grows_with_unread(self):
        def opaque_count(unread):
            img = self._render(self._painter(), unread)
            return sum(1 for y in range(img.height()) for x in range(img.width())
                       if (img.pixel(x, y) >> 24) & 0xFF)

        self.assertLess(opaque_count(3), opaque_count(10))

    def test_brightness_grows_with_unread(self):
        """未读越多，火花应该越亮——不只是面积变大。

        注意要按 alpha 加权来量：透明窗口上人眼看到的是「颜色 × 不透明度」，
        只看 RGB 的话，加色混合会把颜色很快拉到饱和，看不出差别。
        """
        def weighted_luminance(unread):
            img = self._render(self._painter(), unread)
            total = 0.0
            count = 0
            for y in range(img.height()):
                for x in range(img.width()):
                    c = img.pixelColor(x, y)
                    alpha = c.alpha() / 255.0
                    if alpha > 0.02:
                        total += (c.red() + c.green() + c.blue()) * alpha
                        count += 1
            self.assertGreater(count, 0)
            return total / count

        low, mid, high = (weighted_luminance(n) for n in (2, 5, 9))
        self.assertLess(low, mid, f"2 条({low:.0f}) 应该比 5 条({mid:.0f}) 暗")
        self.assertLess(mid, high, f"5 条({mid:.0f}) 应该比 9 条({high:.0f}) 暗")
        self.assertGreater(high - low, 30, "亮度差异要看得出来，不能只有几个色阶")

    def test_burning_only_when_full(self):
        from wecom_triage.flame import state_of
        self.assertEqual(state_of(9, 10), "filling")
        self.assertEqual(state_of(10, 10), "burning")
        self.assertEqual(state_of(25, 10), "burning")


if __name__ == "__main__":
    unittest.main(verbosity=2)
