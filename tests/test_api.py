"""前端接口层的测试：序列化、配置合并、快照结构。

不启动真实 HTTP 服务，只测纯函数——HTTP 那一层只是薄胶水。
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from wecom_triage import config as cfgmod
from wecom_triage.pipeline import build_sessions, snapshot
from wecom_triage.scorer import MessageInput, Scorer
from wecom_triage.store import Store

NOW = datetime(2026, 1, 1, 12, 0).timestamp()


class TestMerge(unittest.TestCase):
    def test_merge_keeps_unrelated_keys(self):
        base = {"assignments": {"王总": "老板"}, "quiet_hours": {"enabled": True}}
        out = cfgmod.merge(base, {"quiet_hours": {"enabled": False}})
        self.assertEqual(out["assignments"], {"王总": "老板"})
        self.assertFalse(out["quiet_hours"]["enabled"])

    def test_merge_does_not_mutate_base(self):
        base = {"quiet_hours": {"enabled": True}}
        cfgmod.merge(base, {"quiet_hours": {"enabled": False}})
        self.assertTrue(base["quiet_hours"]["enabled"])

    def test_partial_preview_keeps_saved_assignments(self):
        """回归测试：只提交一个开关的局部预览，不能丢掉已保存的标签分配。

        曾经 /api/preview 用默认配置做底，导致 王总→老板 这类分配全部失效，
        李四（客户）会被当成「同事」打分。
        """
        saved = cfgmod.normalize({
            "assignments": {"李四（客户）": "客户"},
            "quiet_hours": {"enabled": True},
        })
        merged = cfgmod.merge(saved, {"quiet_hours": {"enabled": False}})
        cfg = cfgmod.normalize(merged)
        self.assertEqual(cfg["assignments"]["李四（客户）"], "客户")

        scorer = Scorer(cfg)
        score = scorer.score(
            MessageInput(content="方案改好了", create_time=NOW),
            now=NOW, name="李四（客户）",
        )
        self.assertTrue(any("客户" in s.name for s in score.signals))


class TestSerialization(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.store = Store(os.path.join(self._dir.name, "t.db"))

    def tearDown(self):
        self.store.close()
        self._dir.cleanup()

    def _seed(self):
        self.store.upsert_session("wxid_boss", "王总", False, 1, NOW)
        self.store.upsert_messages([
            {"username": "wxid_boss", "local_id": 1, "content": "急！合同今天能发我吗？",
             "create_time": NOW, "msg_type": "文本"},
        ])

    def test_snapshot_is_json_serializable(self):
        self._seed()
        cfg = cfgmod.normalize({"assignments": {"王总": "老板"}})
        data = snapshot(self.store, cfg, now=NOW)
        text = json.dumps(data, ensure_ascii=False)      # 不能抛异常
        self.assertIn("sessions", data)
        self.assertIn("summary", data)
        self.assertIn("王总", text)

    def test_session_dict_shape(self):
        self._seed()
        cfg = cfgmod.normalize({"assignments": {"王总": "老板"}})
        data = snapshot(self.store, cfg, now=NOW)
        s = data["sessions"][0]
        for key in ("username", "name", "is_group", "score", "tier", "unread",
                    "preview", "last_time", "signals"):
            self.assertIn(key, s)
        self.assertEqual(s["username"], "wxid_boss")
        self.assertEqual(s["tier"], "P0")

    def test_signal_kind_survives_serialization(self):
        """乘数信号必须带 kind，否则前端无法把它和其它加减分区分渲染。"""
        self.store.upsert_session("wxid_boss", "王总", False, 1, NOW)
        self.store.upsert_messages([
            {"username": "wxid_boss", "local_id": 1, "content": "你看下",
             "create_time": NOW, "msg_type": "文本"},
            {"username": "wxid_boss", "local_id": 2, "content": "好的",
             "create_time": NOW + 10, "is_self": True},
        ])
        cfg = cfgmod.normalize({"assignments": {"王总": "老板"}})
        data = snapshot(self.store, cfg, now=NOW + 60)
        kinds = {s["kind"] for s in data["sessions"][0]["signals"]}
        self.assertIn("multiplier", kinds)

    def test_summary_counts(self):
        self._seed()
        cfg = cfgmod.normalize({"assignments": {"王总": "老板"}})
        summary = snapshot(self.store, cfg, now=NOW)["summary"]
        self.assertEqual(summary["P0"], 1)
        self.assertEqual(summary["总未读"], 1)

    def test_empty_store(self):
        cfg = cfgmod.normalize({})
        data = snapshot(self.store, cfg, now=NOW)
        self.assertEqual(data["sessions"], [])
        self.assertEqual(data["summary"]["总未读"], 0)


class TestStaticAssets(unittest.TestCase):
    def test_web_files_exist(self):
        from wecom_triage.server import WEB_DIR
        for name in ("index.html", "setup.html", "style.css", "common.js"):
            self.assertTrue(os.path.isfile(os.path.join(WEB_DIR, name)), f"缺少 {name}")

    def test_html_references_served_assets(self):
        from wecom_triage.server import WEB_DIR
        for page in ("index.html", "setup.html"):
            with open(os.path.join(WEB_DIR, page), encoding="utf-8") as f:
                html = f.read()
            self.assertIn("/style.css", html)
            self.assertIn("/common.js", html)

    def test_first_run_gate_exists(self):
        """首次使用必须先设置权重：首页要能把人送去引导页。"""
        from wecom_triage.server import WEB_DIR
        with open(os.path.join(WEB_DIR, "index.html"), encoding="utf-8") as f:
            index = f.read()
        self.assertIn("/setup?first=1", index)
        self.assertIn("onboarding", index)

    def test_setup_flips_onboarding_flag(self):
        """引导页保存时必须把 onboarding.completed 置为 true，否则会一直循环。"""
        from wecom_triage.server import WEB_DIR
        with open(os.path.join(WEB_DIR, "setup.html"), encoding="utf-8") as f:
            setup = f.read()
        self.assertIn("onboarding", setup)
        self.assertIn("completed: true", setup)

    def test_light_theme(self):
        """界面是浅色的：背景亮、正文深。"""
        from wecom_triage.server import WEB_DIR
        with open(os.path.join(WEB_DIR, "style.css"), encoding="utf-8") as f:
            css = f.read()
        self.assertIn("--bg:", css)

        def _luma(hex_color):
            h = hex_color.lstrip("#")
            r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
            return 0.299 * r + 0.587 * g + 0.114 * b

        import re
        bg = re.search(r"--bg:\s*(#[0-9a-fA-F]{6})", css).group(1)
        text = re.search(r"--text:\s*(#[0-9a-fA-F]{6})", css).group(1)
        self.assertGreater(_luma(bg), 200, "背景应该是浅色")
        self.assertLess(_luma(text), 80, "正文应该是深色")


if __name__ == "__main__":
    unittest.main(verbosity=2)
