"""CLI 层测试：子命令齐全、配置文件归属判断、缺失时自动生成。

这些是 v1.0 发布前最容易回归的点——比如 README 里写了 `panel` 子命令，
但解析器里忘了注册，用户照着文档敲就会失败。
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from wecom_triage.__main__ import _is_our_config, _load_cfg, build_parser

# README / 文档里承诺存在的子命令
DOCUMENTED_COMMANDS = {"init", "sessions", "collect", "digest", "handle", "serve", "panel", "widget", "refresh", "doctor"}


class TestParser(unittest.TestCase):
    def _subcommands(self):
        parser = build_parser()
        for action in parser._actions:
            if action.__class__.__name__ == "_SubParsersAction":
                return set(action.choices)
        return set()

    def test_all_documented_commands_exist(self):
        self.assertEqual(self._subcommands(), DOCUMENTED_COMMANDS)

    def test_default_config_is_triage_json(self):
        args = build_parser().parse_args(["digest"])
        self.assertEqual(args.config, "triage.json",
                         "默认配置名必须和旧项目的 config.json 区分开")

    def test_global_options_before_and_after_subcommand(self):
        """两种写法都要能用：--config x digest 和 digest --config x。"""
        p = build_parser()
        a = p.parse_args(["--config", "a.json", "digest"])
        b = p.parse_args(["digest", "--config", "b.json"])
        self.assertEqual(a.config, "a.json")
        self.assertEqual(b.config, "b.json")

    def test_subcommand_does_not_reset_global_default(self):
        args = build_parser().parse_args(["--db", "custom.db", "digest"])
        self.assertEqual(args.db, "custom.db")


class TestConfigOwnership(unittest.TestCase):
    def test_recognises_own_config(self):
        self.assertTrue(_is_our_config({"onboarding": {}}))
        self.assertTrue(_is_our_config({"labels": {}}))

    def test_rejects_legacy_autoreply_config(self):
        """旧的自动回复项目配置结构完全不同，不能当自己的配置加载。"""
        legacy = {"wechat": {}, "auto_reply": {"contacts": []}, "logging": {}}
        self.assertFalse(_is_our_config(legacy))

    def test_rejects_non_dict(self):
        self.assertFalse(_is_our_config(None))
        self.assertFalse(_is_our_config([]))


class TestLoadConfig(unittest.TestCase):
    def test_creates_default_when_missing(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "triage.json")
            cfg = _load_cfg(path)
            self.assertIn("labels", cfg)
            self.assertTrue(os.path.exists(path), "缺失时应自动生成配置文件")

    def test_refuses_legacy_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"wechat": {}, "auto_reply": {}}, f)
            with self.assertRaises(SystemExit) as ctx:
                _load_cfg(path)
            self.assertIn("不是本程序的配置", str(ctx.exception))

    def test_broken_json_is_reported(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "triage.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write("{ 坏掉的 json")
            with self.assertRaises(SystemExit):
                _load_cfg(path)


if __name__ == "__main__":
    unittest.main(verbosity=2)
