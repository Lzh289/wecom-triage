"""挂件单击打开面板：端口探测、复用已有面板、找不到就拉起。"""
import http.server
import os
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from wecom_triage import panel_open
from wecom_triage.store import Store


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/api/state":
            body = b'{"summary":{}}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *args):
        pass


def _serve():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class TestProbe(unittest.TestCase):
    def setUp(self):
        self.server = _serve()
        self.port = self.server.server_address[1]
        self.addCleanup(self.server.shutdown)

    def test_probe_true_for_panel(self):
        self.assertTrue(panel_open.probe(self.port))

    def test_probe_false_for_closed_port(self):
        self.assertFalse(panel_open.probe(1))


class TestFindPort(unittest.TestCase):
    def setUp(self):
        self.server = _serve()
        self.port = self.server.server_address[1]
        self.addCleanup(self.server.shutdown)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(os.path.join(self.tmp.name, "t.db"))
        self.addCleanup(self.store.close)

    def test_uses_meta_port(self):
        self.store.set_meta("panel_port", str(self.port))
        self.assertEqual(panel_open.find_port(self.store), self.port)

    def test_ignores_stale_meta_port(self):
        self.store.set_meta("panel_port", "1")       # 已失效
        with patch.object(panel_open, "PORT_RANGE", range(self.port, self.port + 1)):
            self.assertEqual(panel_open.find_port(self.store), self.port)

    def test_returns_zero_when_nothing_runs(self):
        with patch.object(panel_open, "PORT_RANGE", range(1, 2)):
            self.assertEqual(panel_open.find_port(self.store), 0)


class TestOpenPanel(unittest.TestCase):
    def setUp(self):
        self.server = _serve()
        self.port = self.server.server_address[1]
        self.addCleanup(self.server.shutdown)

    def test_focuses_existing_window_instead_of_opening_new_page(self):
        """面板窗口已经开着：切回它，不再新开页面。"""
        opened = []
        with patch.object(panel_open, "find_port", return_value=self.port), \
                patch.object(panel_open, "focus_panel_window", return_value=True), \
                patch.object(panel_open.webbrowser, "open", side_effect=opened.append):
            ok = panel_open.open_panel()
        self.assertTrue(ok)
        self.assertEqual(opened, [], "已有窗口时不该再调 webbrowser.open")

    def test_opens_page_when_no_window(self):
        opened = []
        with patch.object(panel_open, "find_port", return_value=self.port), \
                patch.object(panel_open, "focus_panel_window", return_value=False), \
                patch.object(panel_open.webbrowser, "open", side_effect=opened.append):
            ok = panel_open.open_panel()
        self.assertTrue(ok)
        self.assertEqual(opened, [f"http://127.0.0.1:{self.port}/"])

    def test_returns_false_without_panel(self):
        with patch.object(panel_open, "find_port", return_value=0):
            self.assertFalse(panel_open.open_panel(start=False))

    def test_spawns_panel_when_missing(self):
        started = []

        def fake_find(store=None):
            return self.port if started else 0

        with patch.object(panel_open, "find_port", side_effect=fake_find), \
                patch.object(panel_open, "_spawn", side_effect=lambda cmd: started.append(cmd)), \
                patch.object(panel_open, "focus_panel_window", return_value=False), \
                patch.object(panel_open.webbrowser, "open") as opener:
            ok = panel_open.open_panel(wait=2.0)
        self.assertTrue(ok, "没有面板时应该先把它拉起来")
        self.assertEqual(len(started), 1)
        self.assertIn("--no-browser", started[0], "浏览器由挂件打开，避免两个窗口")
        opener.assert_called_once()

    def test_panel_command_includes_paths(self):
        with tempfile.TemporaryDirectory() as d:
            store = Store(os.path.join(d, "t.db"))
            try:
                cmd = panel_open._panel_command(store, os.path.join(d, "cfg.json"),
                                                {"db_dir": r"D:\snap"})
            finally:
                store.close()
        joined = " ".join(cmd)
        self.assertIn("wecom_triage.panel", joined)
        self.assertIn("--db", cmd)
        self.assertIn("--config", cmd)
        self.assertIn("--db-dir", cmd)
        self.assertIn("--no-browser", cmd)


class TestWidgetClickWiring(unittest.TestCase):
    def test_qt_widget_schedules_open(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PyQt6.QtWidgets import QApplication
        except ImportError:
            self.skipTest("需要可选依赖 PyQt6")
        from wecom_triage.widget_qt import QtFlameWidget

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as d:
            store = Store(os.path.join(d, "t.db"))
            try:
                w = QtFlameWidget(store, os.path.join(d, "cfg.json"),
                                  capacity=10, interval=3600, size=80,
                                  auto_collect=False)
                calls = []
                w._open_panel = lambda: calls.append(1)
                w._schedule_open()
                app.processEvents()
                self.assertTrue(hasattr(w, "_click_timer"))
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
