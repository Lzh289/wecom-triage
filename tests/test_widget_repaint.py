"""挂件重绘逻辑的测试：未读变化必须触发 update()。

之前的 bug：Qt 版只在「燃烧」状态调用 window.update()，
未读从 0 变成 2（非燃烧）时画面永不刷新，挂件看着一直不亮。
"""
import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from PyQt6.QtWidgets import QApplication
    HAS_QT = True
except ImportError:
    HAS_QT = False


@unittest.skipUnless(HAS_QT, "需要可选依赖 PyQt6（pip install PyQt6）")
class TestWidgetRepaint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import tempfile

        from wecom_triage.store import Store

        cls.app = QApplication.instance() or QApplication([])
        cls.tmp = tempfile.TemporaryDirectory()
        cls.store = Store(os.path.join(cls.tmp.name, "t.db"))
        cls.cfg = os.path.join(cls.tmp.name, "cfg.json")
        import json

        with open(cls.cfg, "w", encoding="utf-8") as f:
            json.dump({"onboarding": {"completed": True}}, f)

    @classmethod
    def tearDownClass(cls):
        cls.store.close()
        cls.tmp.cleanup()

    def _widget(self):
        from wecom_triage.widget_qt import QtFlameWidget
        return QtFlameWidget(self.store, self.cfg, capacity=50,
                             interval=3600, size=120, auto_collect=False)

    def test_repaints_when_unread_changes(self):
        w = self._widget()
        calls = {"n": 0}
        w.window.update = lambda *a, **k: calls.__setitem__("n", calls["n"] + 1)

        w._unread = 0
        w._tick()                       # 第一次：状态从未绘制 -> 绘制
        self.assertEqual(calls["n"], 1)

        w._tick()                       # 没变化、非燃烧 -> 不再重绘
        self.assertEqual(calls["n"], 1, "状态没变就不该反复重绘")

        w._unread = 2                   # 关键场景：未读从 0 变 2
        w._tick()
        self.assertEqual(calls["n"], 2, "未读变化必须触发重绘，否则挂件一直不亮")

    def test_burning_keeps_animating(self):
        w = self._widget()
        calls = {"n": 0}
        w.window.update = lambda *a, **k: calls.__setitem__("n", calls["n"] + 1)
        w._unread = 50                  # 达到容量 -> burning
        w._tick()
        first = calls["n"]
        for _ in range(3):
            w._tick()
        self.assertGreater(calls["n"], first, "燃烧时要持续刷新才能有动画")


if __name__ == "__main__":
    unittest.main(verbosity=2)
