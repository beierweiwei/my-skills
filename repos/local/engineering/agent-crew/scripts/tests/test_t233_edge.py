#!/usr/bin/env python3
"""T233 S3/M2 首片：edge 通道引擎接管（门控、单次注入、双写、回滚）。"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent


def _load(name: str, filename: str | None = None):
    target = SCRIPTS / (filename or f"{name}.py")
    spec = importlib.util.spec_from_file_location(name, target)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cw = _load("crew_wake")
edge = _load("crew_wake_edge")
shadow = _load("crew_wake_shadow")
guard_shadow = _load("crew_wake_shadow_guard")
T0 = 1_700_000_000.0
CFG = {"pendingHeartbeatMinutes": 15, "wakeCooldownMinutes": 10}


def make_root(tmp: str, mode: str = "on", channels=("edge",)) -> Path:
    root = Path(tmp)
    (root / ".planning").mkdir(parents=True, exist_ok=True)
    (root / ".planning" / "orchestration.json").write_text(json.dumps({
        "wakeEngine": {"mode": mode, "channels": list(channels)},
        "helm": {"agentName": "helm"},
    }), encoding="utf-8")
    return root


class FakeGuard:
    def __init__(self, root: Path):
        self.root = root
        self.crew_dir = root / ".crew"
        self.crew_dir.mkdir(parents=True, exist_ok=True)
        self.helm = "helm"
        self.pending_edges: dict = {}
        self.wake_input_verdict = None
        self.logs: list[str] = []
        self.injections: list[str] = []
        self.wake_files: list[str] = []
        self.notifications: list[tuple] = []
        self.persisted = 0

    def _edge_key(self, worker, seq):
        return f"edge:{worker}|{seq}"

    def _persist_pending_edges(self):
        self.persisted += 1

    def _edge_consumed_state(self, _edge):
        return False

    def _wake(self, message, _agents, _now):
        self.injections.append(message)
        return "prompt"

    def _write_wake_file(self, message):
        self.wake_files.append(message)

    def _notify_logged(self, *_args):
        return True

    def _write_notification(self, message, *, receipt_required=False):
        self.notifications.append((message, receipt_required))
        return "written", "notify-test"

    def log(self, message):
        self.logs.append(message)


class EdgeEngineTest(unittest.TestCase):
    def _guard(self, tmp: str):
        root = make_root(tmp)
        return root, FakeGuard(root)

    def test_single_injection_and_projection_drop(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, fake = self._guard(tmp)
            result = edge.process(fake, {"finished_seqs": {"w1": 1}},
                                  T0, [], CFG)
            self.assertEqual(result["injected"], 1)
            self.assertEqual(len(fake.injections), 1)
            self.assertIn("w1#1", fake.injections[0])
            self.assertEqual(fake.pending_edges, {})
            self.assertTrue(any("wake-dualwrite-sync drop" in line
                                for line in fake.logs))
            store = cw.WakeStore(fake.crew_dir / "wake-state.json")
            item = store.get_item(cw.state_key("helm", "edge:w1|1"))
            self.assertEqual(item.phase, "resolved")

    def test_two_edges_batch_one_injection(self):
        with tempfile.TemporaryDirectory() as tmp:
            _root, fake = self._guard(tmp)
            edge.process(fake, {"finished_seqs": {"w1": 1, "w2": 2}},
                         T0, [], CFG)
            self.assertEqual(len(fake.injections), 1)
            self.assertIn("w1#1", fake.injections[0])
            self.assertIn("w2#2", fake.injections[0])
            self.assertEqual(fake.pending_edges, {})

    def test_assert8_third_failure_escalates_and_retains_edge(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, fake = self._guard(tmp)
            fake.wake_input_verdict = {"verdict": "content"}
            fake.pending_edges["edge:w1|1"] = {
                "worker": "w1", "seq": 1, "queuedAt": T0 - 100,
                "nextAt": 0, "attempts": 2}
            result = edge.process(fake, {}, T0, [], CFG)
            self.assertEqual(result["escalated"], 1)
            self.assertTrue(fake.notifications)
            self.assertTrue(fake.notifications[0][1])  # receipt_required
            self.assertTrue(fake.wake_files)
            self.assertIn("w1#1", fake.wake_files[0])  # escalate = wake-file
            kept = fake.pending_edges["edge:w1|1"]
            self.assertEqual(kept["attempts"], 3)  # 边沿保留
            self.assertTrue(any("wake-dualwrite-sync upsert" in line
                                and "escalated" in line for line in fake.logs))
            self.assertEqual(fake.injections, [])

    def test_retry_projects_attempts_and_next_at(self):
        with tempfile.TemporaryDirectory() as tmp:
            _root, fake = self._guard(tmp)
            fake.wake_input_verdict = {"verdict": "content"}
            fake.pending_edges["edge:w1|1"] = {
                "worker": "w1", "seq": 1, "queuedAt": T0 - 10,
                "nextAt": 0, "attempts": 0}
            edge.process(fake, {}, T0, [], CFG)
            kept = fake.pending_edges["edge:w1|1"]
            self.assertEqual(kept["attempts"], 1)
            self.assertGreater(kept["nextAt"], T0)
            self.assertIn("wake-dualwrite-sync upsert", " ".join(fake.logs))

    def test_rollback_config_returns_to_old_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp, channels=())
            self.assertFalse(edge.owns(root))

    def test_escalation_notification_rate_limited(self):
        with tempfile.TemporaryDirectory() as tmp:
            _root, fake = self._guard(tmp)
            fake.wake_input_verdict = {"verdict": "content"}
            fake.pending_edges["edge:w1|1"] = {
                "worker": "w1", "seq": 1, "queuedAt": T0 - 100,
                "nextAt": 0, "attempts": 2}
            edge.process(fake, {}, T0, [], CFG)
            self.assertEqual(len(fake.notifications), 1)
            self.assertEqual(len(fake.wake_files), 1)  # wake-file 与通知同判定
            store = cw.WakeStore(fake.crew_dir / "wake-state.json")
            item = store.get_item(cw.state_key("helm", "edge:w1|1"))
            self.assertEqual(item.notify_count, 1)
            fake.pending_edges["edge:w1|1"]["nextAt"] = 0
            edge.process(fake, {}, T0 + 60, [], CFG)  # 30m 内不重发
            self.assertEqual(len(fake.notifications), 1)
            fake.pending_edges["edge:w1|1"]["nextAt"] = 0
            edge.process(fake, {}, T0 + 1800, [], CFG)  # 第 2 次
            self.assertEqual(len(fake.notifications), 2)
            fake.pending_edges["edge:w1|1"]["nextAt"] = 0
            edge.process(fake, {}, T0 + 3600, [], CFG)  # 上限 2
            self.assertEqual(len(fake.notifications), 2)
            self.assertEqual(len(fake.wake_files), 2)  # 不重写 stale wake-file

    def test_rebuild_from_wake_queue_preserves_attempts(self):
        with tempfile.TemporaryDirectory() as tmp:
            _root, fake = self._guard(tmp)
            (fake.crew_dir / "wake-state.json").write_text("{", encoding="utf-8")
            fake.pending_edges["edge:w1|1"] = {
                "worker": "w1", "seq": 1, "queuedAt": T0 - 100,
                "nextAt": T0 + 999, "attempts": 2}
            edge.process(fake, {}, T0, [], CFG)
            item = cw.WakeStore(fake.crew_dir / "wake-state.json").get_item(
                cw.state_key("helm", "edge:w1|1"))
            self.assertEqual(item.attempts, 2)
            self.assertEqual(item.first_failure_at, T0 - 100)

    def test_two_edges_both_resolved(self):
        with tempfile.TemporaryDirectory() as tmp:
            _root, fake = self._guard(tmp)
            edge.process(fake, {"finished_seqs": {"w1": 1, "w2": 2}},
                         T0, [], CFG)
            store = cw.WakeStore(fake.crew_dir / "wake-state.json")
            for worker, seq in (("w1", 1), ("w2", 2)):
                item = store.get_item(cw.state_key("helm", f"edge:{worker}|{seq}"))
                self.assertEqual(item.phase, "resolved")

    def test_dualwrite_failure_logs_and_still_persists(self):
        with tempfile.TemporaryDirectory() as tmp:
            _root, fake = self._guard(tmp)
            with mock.patch.object(cw.WakeStore, "apply_patches",
                                   side_effect=OSError("disk")):
                edge.process(fake, {"finished_seqs": {"w1": 1}}, T0, [], CFG)
            self.assertEqual(fake.pending_edges, {})  # 内存/旧队列仍推进
            self.assertGreaterEqual(fake.persisted, 1)
            self.assertTrue(any("wake-dualwrite-error" in line
                                for line in fake.logs))
            audit = (fake.crew_dir / "wake-decisions.jsonl").read_text("utf-8")
            self.assertIn("wake-dualwrite-error", audit)

    def test_engine_records_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            _root, fake = self._guard(tmp)
            edge.process(fake, {"finished_seqs": {"w1": 1}}, T0, [], CFG)
            lines = (fake.crew_dir / "wake-decisions.jsonl").read_text(
                "utf-8").splitlines()
            records = [json.loads(line) for line in lines]
            record = next(row for row in records if row.get("engine_owned"))
            self.assertTrue(record["engine_owned"])
            self.assertEqual(record["channel"], "edge")
            self.assertIsNone(record["legacy_action"])


class EdgeGatingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            "crew_guard_t233_edge", SCRIPTS / "crew-guard.py")
        cls.guard = importlib.util.module_from_spec(spec)
        sys.modules["crew_guard_t233_edge"] = cls.guard
        spec.loader.exec_module(cls.guard)
        cls.Guard = cls.guard.Guard

    def test_old_three_entrypoints_short_circuit(self):
        fake = mock.Mock()
        fake._edge_owned.return_value = True
        self.Guard._queue_edges_pre_wake(
            fake, {}, True, {"w"}, {"w": 1}, T0, {"wakeCooldownMinutes": 10})
        fake._queue_pending_edges.assert_not_called()
        self.Guard._finish_pending_edges(
            fake, [("edge:w|1", {"worker": "w", "seq": 1})], "prompt",
            T0, {"pendingHeartbeatMinutes": 15, "wakeCooldownMinutes": 10})
        fake._persist_pending_edges.assert_not_called()
        self.Guard._drop_pending_keys(fake, {"edge:w|1"}, "x")
        fake.pending_edges.get.assert_not_called()

    def test_rollback_old_enqueue_resumes(self):
        fake = mock.Mock()
        fake._edge_owned.return_value = False
        self.Guard._queue_edges_pre_wake(
            fake, {}, True, {"w"}, {"w": 1}, T0, {"wakeCooldownMinutes": 10})
        fake._queue_pending_edges.assert_called_once()

    def test_engine_exception_audits_notifies_and_keeps_edges(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            fake = mock.Mock()
            fake.root = root
            fake.crew_dir = root / ".crew"
            fake.crew_dir.mkdir(parents=True, exist_ok=True)
            fake._edge_error_streak = 0
            fake._edge_circuit_until = 0
            fake._edge_owned_round = None
            fake._edge_engine_error = self.Guard._edge_engine_error.__get__(fake)
            fake._edge_owned = self.Guard._edge_owned.__get__(fake)
            fake._edge_owned_fresh = self.Guard._edge_owned_fresh.__get__(fake)
            fake.pending_edges = {"edge:w1|1": {
                "worker": "w1", "seq": 1, "queuedAt": T0, "nextAt": 0,
                "attempts": 0}}
            with mock.patch.object(edge, "process",
                                   side_effect=RuntimeError("boom")):
                self.Guard._edge_engine_step(
                    fake, {"edge_facts": {"finished_seqs": {"w1": 1}}},
                    {"pendingHeartbeatMinutes": 15}, [], T0)
            fake._write_notification.assert_called()
            self.assertTrue(fake._write_notification.call_args.kwargs[
                "receipt_required"])
            self.assertIn("edge:w1|1", fake.pending_edges)  # 旧状态未损
            audit = (fake.crew_dir / "wake-decisions.jsonl").read_text("utf-8")
            self.assertIn("wake-engine-error", audit)

    def test_circuit_breaker_falls_back_and_recovers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            fake = mock.Mock()
            fake.root = root
            fake.crew_dir = root / ".crew"
            fake.crew_dir.mkdir(parents=True, exist_ok=True)
            fake._edge_error_streak = 0
            fake._edge_circuit_until = 0
            fake._edge_owned_round = None
            fake._edge_engine_error = self.Guard._edge_engine_error.__get__(fake)
            fake._edge_owned = self.Guard._edge_owned.__get__(fake)
            fake._edge_owned_fresh = self.Guard._edge_owned_fresh.__get__(fake)
            fake.pending_edges = {}
            with mock.patch.object(edge, "process",
                                   side_effect=RuntimeError("boom")):
                for _ in range(3):
                    self.Guard._edge_engine_step(
                        fake, {"edge_facts": {}}, {}, [], T0)
            self.assertFalse(self.Guard._edge_owned(fake))  # 熔断回退
            self.assertEqual(fake._edge_error_streak, 0)  # 恢复后重新计数
            audit = (fake.crew_dir / "wake-decisions.jsonl").read_text("utf-8")
            self.assertIn("wake-engine-circuit-open", audit)
            # 熔断期旧三入口恢复，且 process 不再被调用
            with mock.patch.object(edge, "process") as proc:
                self.Guard._edge_engine_step(fake, {"edge_facts": {}}, {}, [], T0)
                proc.assert_not_called()
            fake._queue_pending_edges = mock.Mock()
            self.Guard._queue_edges_pre_wake(
                fake, {}, True, {"w"}, {"w": 1}, T0,
                {"wakeCooldownMinutes": 10})
            fake._queue_pending_edges.assert_called_once()
            fake._edge_circuit_until = 0  # 冷却结束可恢复
            self.assertTrue(self.Guard._edge_owned(fake))
            with mock.patch.object(edge, "process") as proc:
                self.Guard._edge_engine_step(fake, {"edge_facts": {}}, {}, [], T0)
                proc.assert_called_once()

    def test_restore_keeps_notify_limit_across_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            queue = root / ".crew" / "guard.wake_queue.json"
            queue.parent.mkdir(parents=True, exist_ok=True)
            queue.write_text(json.dumps({"version": 1, "edges": {
                "edge:w1|1": {"worker": "w1", "seq": 1, "queuedAt": T0 - 100,
                              "nextAt": 0, "attempts": 2,
                              "notifyCount": 1, "notifiedAt": T0}}}),
                encoding="utf-8")
            fake = mock.Mock()
            fake.pending_edges = {}
            fake.log = mock.Mock()
            fake._wake_queue_path.return_value = queue
            self.Guard._restore_pending_edges(fake)
            restored = fake.pending_edges["edge:w1|1"]
            self.assertEqual(restored["notifyCount"], 1)
            self.assertEqual(restored["notifiedAt"], T0)

    def test_build_reason_has_no_edge_text_when_owned(self):
        fake = mock.Mock()
        fake._scan_worker_ctx.return_value = []
        ctx = {"blocked": [], "stuck": [], "fast_wake": False,
               "finished": {"w1"}, "display_due_edges": [],
               "pending_idle": False, "pending": [], "workers": [],
               "approval_due": []}
        reason, alerts = self.Guard._build_reason(fake, ctx, T0)
        self.assertEqual(reason, "")  # 旧主 wake 无理由 → 不注入
        self.assertNotIn("完成待核收", reason)
        self.assertEqual(alerts, [])


class EdgeShadowFactsTest(unittest.TestCase):
    def test_web_client_none_marked_unavailable(self):
        decision = cw.decide_wake("helm", "x", channel="edge", event_id="e",
                                  verdict={"verdict": "empty"},
                                  web_client=None, now=T0)
        self.assertIsNone(decision.audit["web_client"])
        self.assertTrue(decision.audit["web_client_unavailable"])

    def test_registry_missing_marked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp, mode="shadow")
            record = guard_shadow.main(
                root, root / ".crew", target="helm", reason="ep",
                agent_status="idle", verdict={"verdict": "empty"},
                approval_open=False, registry_missing=True)
            self.assertTrue(record["registry_missing"])
            self.assertIsNone(record["web_client"])
            self.assertTrue(record["web_client_unavailable"])


if __name__ == "__main__":
    unittest.main()
