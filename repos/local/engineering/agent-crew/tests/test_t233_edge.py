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

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent


def _load(name: str, filename: str | None = None):
    target = SCRIPTS / (filename or f"{name}.py")
    spec = _support.spec_from_file_location(name, target)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cw = _load("crew_wake")
edge = _load("crew_wake_edge")
T0 = 1_700_000_000.0
CFG = {"pendingHeartbeatMinutes": 15, "wakeCooldownMinutes": 10}


def make_root(tmp: str) -> Path:
    root = Path(tmp)
    (root / ".planning").mkdir(parents=True, exist_ok=True)
    (root / ".planning" / "orchestration.json").write_text(json.dumps({
        "helm": {"agentName": "helm"}}), encoding="utf-8")
    return root


class FakeGuard:
    def __init__(self, root: Path):
        self.root = root
        self.crew_dir = root / ".crew" / "runtime"
        self.crew_dir.mkdir(parents=True, exist_ok=True)
        self.helm = "helm"
        self.wake_input_verdict = None
        self.logs: list[str] = []
        self.injections: list[str] = []
        self.woken_completion: dict = {}
        self.wake_files: list[str] = []
        self.notifications: list[tuple] = []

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


def _store(fake) -> "cw.WakeStore":
    return cw.WakeStore(fake.crew_dir / "wake-state.json")


def _seed(fake, worker="w1", seq=1, *, attempts=0, queued=T0, next_at=0,
          phase="pending", notify_count=0) -> None:
    key = cw.state_key("helm", f"edge:{worker}|{seq}")
    _store(fake).upsert_item(key, cw.WakeItem(
        target="helm", event_id=f"edge:{worker}|{seq}", scope="edge",
        phase=phase, created_at=queued, first_blocked_at=queued,
        first_failure_at=queued, attempts=attempts,
        next_attempt_at=next_at, notify_count=notify_count))


def _item(fake, worker="w1", seq=1):
    return _store(fake).get_item(
        cw.state_key("helm", f"edge:{worker}|{seq}"))


class EdgeEngineTest(unittest.TestCase):
    def _guard(self, tmp: str):
        root = make_root(tmp)
        return root, FakeGuard(root)

    def test_single_injection_and_projection_drop(self):
        with tempfile.TemporaryDirectory() as tmp:
            _root, fake = self._guard(tmp)
            result = edge.process(fake, {"finished_seqs": {"w1": 1}},
                                  T0, [], CFG)
            self.assertEqual(result["injected"], 1)
            self.assertEqual(len(fake.injections), 1)
            self.assertIn("w1#1", fake.injections[0])
            self.assertEqual(_item(fake).phase, "resolved")
            self.assertTrue(any("wake-state resolved" in line
                                for line in fake.logs))

    def test_two_edges_batch_one_injection(self):
        with tempfile.TemporaryDirectory() as tmp:
            _root, fake = self._guard(tmp)
            edge.process(fake, {"finished_seqs": {"w1": 1, "w2": 2}},
                         T0, [], CFG)
            self.assertEqual(len(fake.injections), 1)
            self.assertIn("w1#1", fake.injections[0])
            self.assertIn("w2#2", fake.injections[0])
            self.assertEqual(_item(fake, "w1").phase, "resolved")
            self.assertEqual(_item(fake, "w2", 2).phase, "resolved")

    def test_assert8_third_failure_escalates_and_retains_edge(self):
        with tempfile.TemporaryDirectory() as tmp:
            _root, fake = self._guard(tmp)
            fake.wake_input_verdict = {"verdict": "content"}
            _seed(fake, attempts=2, queued=T0 - 100)
            result = edge.process(fake, {}, T0, [], CFG)
            self.assertEqual(result["escalated"], 1)
            self.assertTrue(fake.notifications)
            self.assertTrue(fake.notifications[0][1])
            self.assertTrue(fake.wake_files)
            self.assertIn("w1#1", fake.wake_files[0])
            kept = _item(fake)
            self.assertEqual(kept.attempts, 3)
            self.assertEqual(kept.phase, "escalated")
            self.assertTrue(any("wake-state escalated" in line
                                for line in fake.logs))
            self.assertEqual(fake.injections, [])

    def test_retry_projects_attempts_and_next_at(self):
        with tempfile.TemporaryDirectory() as tmp:
            _root, fake = self._guard(tmp)
            fake.wake_input_verdict = {"verdict": "content"}
            _seed(fake, queued=T0 - 10)
            edge.process(fake, {}, T0, [], CFG)
            kept = _item(fake)
            self.assertEqual(kept.attempts, 1)
            self.assertGreater(kept.next_attempt_at, T0)

    def test_escalation_notification_rate_limited(self):
        with tempfile.TemporaryDirectory() as tmp:
            _root, fake = self._guard(tmp)
            fake.wake_input_verdict = {"verdict": "content"}
            _seed(fake, attempts=2, queued=T0 - 100)
            edge.process(fake, {}, T0, [], CFG)
            self.assertEqual(len(fake.notifications), 1)
            self.assertEqual(len(fake.wake_files), 1)
            self.assertEqual(_item(fake).notify_count, 1)

            def set_next(value=0):
                _store(fake).apply_patch(cw.state_key("helm", "edge:w1|1"),
                                         {"next_attempt_at": value})

            set_next()
            edge.process(fake, {}, T0 + 60, [], CFG)
            self.assertEqual(len(fake.notifications), 1)
            set_next()
            edge.process(fake, {}, T0 + 1800, [], CFG)
            self.assertEqual(len(fake.notifications), 2)
            set_next()
            edge.process(fake, {}, T0 + 3600, [], CFG)
            self.assertEqual(len(fake.notifications), 2)
            self.assertEqual(len(fake.wake_files), 2)

    def test_two_edges_both_resolved(self):
        with tempfile.TemporaryDirectory() as tmp:
            _root, fake = self._guard(tmp)
            edge.process(fake, {"finished_seqs": {"w1": 1, "w2": 2}},
                         T0, [], CFG)
            self.assertEqual(_item(fake, "w1").phase, "resolved")
            self.assertEqual(_item(fake, "w2", 2).phase, "resolved")

    def test_store_failure_logs_and_continues(self):
        with tempfile.TemporaryDirectory() as tmp:
            _root, fake = self._guard(tmp)
            with mock.patch.object(cw.WakeStore, "apply_patches",
                                   side_effect=OSError("disk")):
                edge.process(fake, {"finished_seqs": {"w1": 1}},
                             T0, [], CFG)
            self.assertTrue(any("wake-store-error" in line
                                for line in fake.logs))
            audit = (fake.crew_dir / "wake-decisions.jsonl").read_text("utf-8")
            self.assertIn("wake-store-error", audit)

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


class EdgeGatingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = _support.spec_from_file_location(
            "crew_guard_t233_edge", SCRIPTS / "crew-guard.py")
        cls.guard = importlib.util.module_from_spec(spec)
        sys.modules["crew_guard_t233_edge"] = cls.guard
        spec.loader.exec_module(cls.guard)
        cls.Guard = cls.guard.Guard

    def test_engine_exception_audits_notifies(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            fake = mock.Mock()
            fake.root = root
            fake.crew_dir = root / ".crew"
            fake.crew_dir.mkdir(parents=True, exist_ok=True)
            fake._edge_engine_error = self.Guard._edge_engine_error.__get__(fake)
            with mock.patch.object(edge, "process",
                                   side_effect=RuntimeError("boom")):
                self.Guard._edge_engine_step(
                    fake, {"edge_facts": {"finished_seqs": {"w1": 1}}},
                    {"pendingHeartbeatMinutes": 15}, [], T0)
            fake._write_notification.assert_called()
            self.assertTrue(fake._write_notification.call_args.kwargs[
                "receipt_required"])
            audit = (fake.crew_dir / "wake-decisions.jsonl").read_text("utf-8")
            self.assertIn("wake-engine-error", audit)

    def test_build_reason_has_no_edge_text_when_owned(self):
        fake = mock.Mock()
        fake._scan_worker_ctx.return_value = []
        ctx = {"blocked": [], "stuck": [], "fast_wake": False,
               "finished": {"w1"}, "pending_idle": False, "pending": [],
               "workers": [], "approval_due": []}
        reason, alerts = self.Guard._build_reason(fake, ctx, T0)
        self.assertEqual(reason, "")
        self.assertEqual(alerts, [])


class EdgeShadowFactsTest(unittest.TestCase):
    def test_web_client_none_marked_unavailable(self):
        decision = cw.decide_wake("helm", "x", channel="edge", event_id="e",
                                  verdict={"verdict": "empty"},
                                  web_client=None, now=T0)
        self.assertIsNone(decision.audit["web_client"])
        self.assertTrue(decision.audit["web_client_unavailable"])


if __name__ == "__main__":
    unittest.main()
