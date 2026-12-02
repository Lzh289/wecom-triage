"""Review regressions: synthetic sources, temporary configs and real loopback HTTP."""
import copy
import http.client
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from wecom_triage import config as cfgmod
from wecom_triage.collector import Collector
from wecom_triage.pipeline import build_sessions, snapshot
from wecom_triage.scorer import MessageInput, Scorer
from wecom_triage.server import AppState, create_server, serve
from wecom_triage.source import SourceError, WeComSource, resolve_db_dir
from wecom_triage.store import Store
from test_collector import FakeSource, row, session
from test_wecom_source import build_fake_wecom


class MessageRegressions(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.cfg = cfgmod.normalize({})

    def collect(self, rows, unread=1, **kwargs):
        source = FakeSource([session(unread=unread, **kwargs)], {"wxid_a": rows})
        collector = Collector(source, self.store, self.cfg)
        collector.sync()
        return collector, source

    def test_media_occupies_unread_window_and_has_placeholder(self):
        self.collect([row(1, "old read text", t=100), row(2, "", t=200, msg_type="图片")])
        data = snapshot(self.store, self.cfg, now=200)
        self.assertEqual(data["summary"]["总未读"], 1)
        self.assertIn("图片", data["sessions"][0]["preview"])
        self.assertNotIn("old read", data["sessions"][0]["preview"])
        self.assertEqual(len(self.store.messages_of("wxid_a")), 2)

    def test_failed_and_empty_fetch_retry_same_session_timestamp(self):
        source = FakeSource([session(last_time=200)], {})
        collector = Collector(source, self.store, self.cfg)
        with patch.object(source, "messages", side_effect=SourceError("retry")):
            with self.assertRaises(SourceError):
                collector.sync()
        self.assertIsNone(self.store.collection_checkpoint("wxid_a")[0])
        collector.sync()
        self.assertIsNone(self.store.collection_checkpoint("wxid_a")[0])
        source._messages["wxid_a"] = [row(1, "recovered", t=200)]
        collector.sync()
        self.assertEqual(self.store.collection_checkpoint("wxid_a"), (200, 1))
        self.assertEqual(self.store.incoming("wxid_a")[0]["content"], "recovered")

    def test_partial_fetch_is_counted_and_retried(self):
        collector, source = self.collect([row(1, "one")], unread=20)
        summary = snapshot(self.store, self.cfg)["summary"]
        self.assertEqual(summary["总未读"], 1)
        self.assertEqual(summary["未显示的未读"], 19)
        self.assertEqual(summary["源库未读"], 20)
        collector.sync()
        self.assertEqual(len(source.message_calls), 2)

    def test_same_timestamp_uses_sequence_for_preview_details_and_reply(self):
        self.collect([row(20, "new", seq=2), row(99, "old", seq=1),
                      row(1, "reply", seq=3, sender="wxid_me", sender_id=1)])
        result = build_sessions(self.store, self.cfg, now=1000)[0]
        self.assertEqual(result.preview, "new")
        self.assertTrue(any(s.kind == "multiplier" for s in result.top_message.signals))
        self.assertEqual([m["local_id"] for m in self.store.messages_of("wxid_a")], [99, 20, 1])

    def test_zero_source_unread_overrides_stale_exact_index(self):
        self.collect([row(1, "read")], unread=0)
        self.store.replace_unread({"wxid_a": [1]})
        self.store.set_meta("unread_index_ok", 1)
        self.assertEqual(build_sessions(self.store, self.cfg), [])

    def test_large_unread_with_own_messages_is_not_truncated_at_300(self):
        rows = [row(i, "incoming", t=i) for i in range(1, 401)]
        rows += [row(i, "own", t=i, sender="wxid_me", sender_id=1) for i in range(401, 801)]
        rows.sort(key=lambda m: m["create_time"], reverse=True)
        _, source = self.collect(rows, unread=400)
        self.assertGreater(len(source.message_calls), 1)
        self.assertEqual(build_sessions(self.store, self.cfg)[0].unread, 400)

    def test_backfill_keeps_old_unread_but_limits_old_read_history(self):
        self.cfg["scope"]["backfill_days"] = 1
        self.collect([row(1, "old read", t=1), row(2, "old unread", t=2)],
                     last_time=10 * 86400)
        self.assertEqual([r["local_id"] for r in self.store.incoming("wxid_a")], [2])

    def test_scope_changes_hide_cached_session_immediately(self):
        collector, source = self.collect([row(1, "hello")])
        self.cfg["scope"]["exclude"] = ["wxid_a"]
        self.assertEqual(build_sessions(self.store, self.cfg), [])
        source._sessions[0]["unread"] = 0
        collector.sync()
        self.assertEqual(snapshot(self.store, self.cfg)["summary"]["未显示的未读"], 0)

    def test_full_scan_hides_deleted_session_but_limited_scan_does_not(self):
        collector, source = self.collect([row(1, "hello")])
        source._sessions = [session(username="other")]
        collector.sync(session_limit=1)
        self.assertIn("wxid_a", [s["username"] for s in self.store.sessions()])
        collector.sync(session_limit=10)
        self.assertNotIn("wxid_a", [s["username"] for s in self.store.sessions()])

    def test_upsert_corrects_metadata_without_clearing_handled(self):
        self.collect([row(1, "old", t=100)])
        self.store.mark_handled("wxid_a")
        self.store.upsert_messages([{"username": "wxid_a", "local_id": 1,
                                    "create_time": 200, "sort_seq": 8, "is_self": True}])
        message = self.store.messages_of("wxid_a")[0]
        self.assertEqual(message["create_time"], 200)
        self.assertEqual(message["sort_seq"], 8)
        self.assertEqual(message["is_self"], 1)
        self.assertIsNotNone(message["handled_at"])

    def test_weighted_explanation_and_lower_clamp(self):
        cfg = cfgmod.normalize({"weights": {"content": 2, "context": 0},
                                "quiet_hours": {"enabled": False}})
        scorer = Scorer(cfg)
        score = scorer.score(MessageInput(content="急", create_time=1000), now=1000)
        # 「急」只有 1 个字：关键词 +40，字数分段 -3，内容权重 ×2，
        # 再加上默认身份锚点，合计 77（旧版没有字数信号，是 83）
        self.assertEqual(score.total, 77)
        self.assertAlmostEqual(sum(s.delta for s in score.signals), score.total)
        score = scorer.score(MessageInput(content="收到 好的 哈哈", create_time=1000), now=1000)
        self.assertEqual(score.total, 0)
        self.assertAlmostEqual(sum(s.delta for s in score.signals), 0)

    def test_legacy_cache_migration_refetches_media(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "old.db")
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE sessions (username TEXT PRIMARY KEY, name TEXT, "
                         "is_group INTEGER, unread INTEGER, last_time REAL, updated_at REAL)")
            conn.execute("INSERT INTO sessions VALUES ('wxid_a', 'a', 0, 1, 200, 200)")
            conn.commit()
            conn.close()
            store = Store(path)
            try:
                self.assertIsNone(store.collection_checkpoint("wxid_a")[0])
                source = FakeSource([session(last_time=200)],
                                    {"wxid_a": [row(2, "", t=200, msg_type="图片")]})
                Collector(source, store, self.cfg).sync()
                self.assertEqual(store.incoming("wxid_a")[0]["msg_type"], "图片")
            finally:
                store.close()


class ConfigRegressions(unittest.TestCase):
    def test_full_replacement_does_not_resurrect_labels_or_mute(self):
        cfg = cfgmod.normalize({"labels": {"老板": {"muted": True}},
                                "assignments": {"a": "老板"}})
        edited = copy.deepcopy(cfg)
        del edited["labels"]["家人"]
        edited["assignments"] = {}
        edited["labels"]["老板"].pop("muted")
        result = cfgmod.build_update(cfg, {"config": edited, "mode": "replace"})
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "config.json")
            cfgmod.save(result, path)
            loaded = cfgmod.load(path)
        self.assertNotIn("家人", loaded["labels"])
        self.assertFalse(loaded["labels"]["老板"].get("muted"))
        self.assertEqual(loaded["assignments"], {})

    def test_patch_keeps_unrelated_fields_and_switches_preset(self):
        cfg = cfgmod.normalize({"assignments": {"a": "老板"}})
        result = cfgmod.build_update(cfg, {"config": {"sensitivity": "strict"}})
        self.assertEqual(result["assignments"], cfg["assignments"])
        self.assertEqual(result["tiers"], cfgmod.SENSITIVITY_PRESETS["strict"])

    def test_invalid_nested_values_are_config_errors(self):
        invalid = [{"weights": []}, {"weights": {"content": float("nan")}},
                   {"labels": {"custom": {"base": "bad"}}},
                   {"labels": {"custom": {"sla_minutes": 0}}},
                   {"keywords": {"boost": ["bad"]}}, {"assignments": []},
                   {"assignments": {"x": "missing"}}, {"scope": {"contacts": "*"}},
                   {"sensitivity": ["strict"]}, {"quiet_hours": {"from": "25:00"}},
                   {"signals": {"already_replied_factor": 9}}, {"group_defaults": {"sla_minutes": 0}}]
        for raw in invalid:
            with self.subTest(raw=raw), self.assertRaises(cfgmod.ConfigError):
                cfgmod.normalize(raw)

    def test_atomic_save_uses_distinct_temporary_files(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "config.json")
            real_replace = os.replace
            seen = []
            barrier = threading.Barrier(2)
            errors = []

            def replace(src, dst):
                if src not in seen:
                    seen.append(src)
                    barrier.wait(timeout=5)
                real_replace(src, dst)

            def write():
                try:
                    cfgmod.save(cfgmod.normalize({}), path)
                except Exception as exc:
                    errors.append(exc)

            with patch("wecom_triage.config.os.replace", side_effect=replace):
                workers = [threading.Thread(target=write) for _ in range(2)]
                for worker in workers:
                    worker.start()
                for worker in workers:
                    worker.join(10)
            self.assertEqual(errors, [])
            self.assertEqual(len(set(seen)), 2)
            self.assertEqual(cfgmod.load(path)["version"], 2)
            self.assertEqual(os.listdir(directory), ["config.json"])


class HTTPRegressions(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = Path(self.directory.name) / "config.json"
        cfgmod.save(cfgmod.normalize({"assignments": {"a": "老板"}}), str(self.path))
        self.store = Store(":memory:")
        self.app = AppState(self.store, str(self.path))
        self.httpd = create_server(self.app, 0)
        self.thread = threading.Thread(target=self.httpd.serve_forever)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)
        self.app.close()
        self.store.close()
        self.directory.cleanup()

    def request(self, path, body=None, headers=None, raw=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        mutation = body is not None or raw is not None
        hdr = {"Content-Type": "application/json", "X-Triage-Token": self.app.csrf_token}
        hdr.update(headers or {})
        try:
            connection.request("POST" if mutation else "GET", path,
                               body=raw if raw is not None else json.dumps(body) if mutation else None,
                               headers=hdr)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def test_malformed_requests_never_overwrite_saved_config(self):
        before = self.path.read_bytes()
        for payload in ("{", "[]", "null", "{}", '{"config":null}',
                        '{"config":{"weights":{"content":"oops"}}}'):
            with self.subTest(payload=payload):
                status, _ = self.request("/api/config", raw=payload)
                self.assertEqual(status, 400)
                self.assertEqual(self.path.read_bytes(), before)

    def test_foreign_origins_hosts_tokens_and_non_json_are_rejected(self):
        for headers, expected in (({"Host": "foreign.example"}, 403),
                                  ({"Origin": "https://foreign.example"}, 403),
                                  ({"Sec-Fetch-Site": "cross-site"}, 403),
                                  ({"X-Triage-Token": ""}, 403),
                                  ({"X-Triage-Token": "é"}, 403),
                                  ({"Content-Type": "text/plain"}, 400),
                                  ({"Content-Length": "1048577"}, 400)):
            with self.subTest(headers=headers):
                self.assertEqual(self.request("/api/quit", {}, headers=headers)[0], expected)
                self.assertFalse(self.app.quit_event.is_set())
        self.assertEqual(self.request("/api/state", headers={"Host": "evil.test"})[0], 403)
        self.assertEqual(self.request("/api/bootstrap")[1]["token"], self.app.csrf_token)

    def test_preview_and_save_have_identical_replacement_semantics(self):
        self.store.upsert_session("a", "A", False, 1, 1000)
        self.store.upsert_messages([{"username": "a", "local_id": 1, "content": "hi", "create_time": 1000}])
        edited = copy.deepcopy(self.app.cfg)
        edited["assignments"] = {}
        edited["staleness"]["enabled"] = False
        body = {"config": edited, "mode": "replace"}
        status, preview = self.request("/api/preview", body)
        self.assertEqual(status, 200)
        self.assertEqual(self.app.cfg["assignments"], {"a": "老板"})
        status, saved = self.request("/api/config", body)
        self.assertEqual(status, 200)
        self.assertEqual(saved["config"]["assignments"], {})
        self.assertEqual(preview["sessions"], saved["sessions"])

    def test_partial_preview_keeps_saved_assignments_over_http(self):
        self.assertEqual(self.request("/api/preview", {"config": {"quiet_hours": {"enabled": False}}})[0], 200)
        self.assertEqual(self.app.cfg["assignments"], {"a": "老板"})

    def test_hot_reload_keeps_last_good_configuration(self):
        self.path.write_text('{"sensitivity":"strict"}', encoding="utf-8")
        data = self.request("/api/state")[1]
        self.assertEqual(data["config"]["tiers"]["p0"], 88)
        self.path.write_text("{broken", encoding="utf-8")
        data = self.request("/api/state")[1]
        self.assertEqual(data["config"]["tiers"]["p0"], 88)
        self.assertTrue(data["config_error"])
        self.path.write_text('{"sensitivity":"loose"}', encoding="utf-8")
        data = self.request("/api/state")[1]
        self.assertEqual(data["config"]["tiers"]["p0"], 70)
        self.assertEqual(data["config_error"], "")

    def test_quit_stops_real_http_server(self):
        self.assertEqual(self.request("/api/quit", {})[0], 200)
        self.thread.join(3)
        self.assertFalse(self.thread.is_alive())

    def test_close_waits_for_collect_worker(self):
        entered = threading.Event()
        finished = threading.Event()

        class BlockingCollector:
            def sync(inner, stop_event=None):
                entered.set()
                stop_event.wait(5)
                self.store.set_meta("worker_finished", 1)
                finished.set()
                return {}

        with patch.object(self.app, "collector", return_value=BlockingCollector()):
            self.app.start_background_collect()
            self.assertTrue(entered.wait(3))
            self.app.close()
        self.assertTrue(finished.is_set())
        self.assertFalse(self.app._worker.is_alive())

    def test_serve_entrypoint_returns_after_quit(self):
        ready = threading.Event()
        holder = {}
        failures = []

        def factory(app, port):
            httpd = create_server(app, port)
            holder.update(app=app, server=httpd)
            ready.set()
            return httpd

        def run():
            try:
                serve(self.store, str(self.path), port=0, open_browser=False)
            except Exception as exc:
                failures.append(exc)

        with patch("wecom_triage.server.create_server", side_effect=factory):
            worker = threading.Thread(target=run)
            worker.start()
            self.assertTrue(ready.wait(3))
            connection = http.client.HTTPConnection("127.0.0.1", holder["server"].server_port, timeout=5)
            try:
                connection.request("POST", "/api/quit", body="{}", headers={
                    "Content-Type": "application/json", "X-Triage-Token": holder["app"].csrf_token})
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                response.read()
                worker.join(3)
                self.assertFalse(worker.is_alive())
            finally:
                connection.close()
                holder["server"].shutdown()
                worker.join(3)
        self.assertEqual(failures, [])


class SourceRegressions(unittest.TestCase):
    def test_remember_source_and_environment_discovery(self):
        with tempfile.TemporaryDirectory() as directory:
            data = build_fake_wecom(directory)
            store = Store(":memory:")
            try:
                source = WeComSource(db_dir=data)
                Collector(source, store, cfgmod.normalize({})).sync()
                self.assertEqual(store.get_meta("source_db_dir"), data)
                self.assertGreater(float(store.get_meta("source_snapshot_at")), 0)
                with patch.dict(os.environ, {"WECOM_DB_DIR": data}):
                    self.assertEqual(resolve_db_dir(), data)
                with patch.dict(os.environ, {"WECOM_DB_DIR": ""}):
                    app = AppState(store, os.path.join(directory, "absent.json"))
                    self.assertEqual(app.collector().source._db_dir, data)
                    app.close()
            finally:
                store.close()

    def test_scan_limit_applies_to_chat_sessions(self):
        with tempfile.TemporaryDirectory() as directory:
            data = build_fake_wecom(directory)
            self.assertEqual(len(WeComSource(db_dir=data).sessions(limit=2)), 2)


if __name__ == "__main__":
    unittest.main()
