#!/usr/bin/env python3
"""T233 S3/M2 第二片：stall-reinject 引擎接管（矩阵/门控/回滚/单次注入）。"""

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
    spec = importlib.util.spec_from_file_location(
        name, SCRIPTS / (filename or f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


stall = _load("crew_wake_stall")
T0 = 1_700_000_000.0


def make_root(tmp: str, mode: str = "on", channels=("stall",)) -> Path:
    root = Path(tmp)
    (root / ".planning").mkdir(parents=True, exist_ok=True)
    (root / ".planning" / "orchestration.json").write_text(json.dumps({
        "wakeEngine": {"mode": mode, "channels": list(channels)}}),
        encoding="utf-8")
    return root


class FakeGuard:
    def __init__(self, root: Path):
        self.root = root
        self.crew_dir = root / ".crew"
        self.crew_dir.mkdir(parents=True, exist_ok=True)
        self.prompts: list[str] = []
        self.notifications: list[tuple] = []
        self.logs: list[str] = []
        self.agent_log: list[tuple] = []

    def prompt(self, name, message):
        self.prompts.append((name, message))
        return True

    def _audit_agent_log(self, action, name, **fields):
        self.agent_log.append((action, name, fields))

    def _write_notification(self, message, *, receipt_required=False):
        self.notifications.append((message, receipt_required))
        return "written", "id"

    def _notify_logged(self, *_args):
        return True

    def log(self, message):
        self.logs.append(message)


def entry(**overrides):
    base = {"since": T0 - 200, "last_at": T0 - 200, "retries": 0,
            "escalated": False, "detected": True, "skipReason": ""}
    base.update(overrides)
    return base


class StallEngineTest(unittest.TestCase):
    def test_working_injects_exactly_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            fake = FakeGuard(root)
            item = entry()
            result = stall.process(
                fake, name="w1", agent={"name": "w1", "agent_status": "working"},
                entry=item, fingerprint="fp", defer_reason=None, now=T0)
            self.assertEqual(result["action"], "inject")
            self.assertEqual(len(fake.prompts), 1)
            self.assertEqual(item["retries"], 1)
            audit = (fake.crew_dir / "wake-decisions.jsonl").read_text("utf-8")
            self.assertIn("stall:w1|fp|", audit)

    def test_blocked_goes_inbox_without_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(make_root(tmp))
            result = stall.process(
                fake, name="w1", agent={"name": "w1", "agent_status": "blocked"},
                entry=entry(), fingerprint="fp", defer_reason=None, now=T0)
            self.assertEqual(result["action"], "inbox")
            self.assertEqual(fake.prompts, [])
            self.assertTrue(fake.notifications)

    def test_approval_goes_inbox_without_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(make_root(tmp))
            result = stall.process(
                fake, name="w1", agent={"name": "w1", "agent_status": "working"},
                entry=entry(), fingerprint="fp",
                defer_reason="目标有未闭合审批", now=T0)
            self.assertEqual(result["action"], "inbox")
            self.assertEqual(fake.prompts, [])
            self.assertTrue(fake.notifications)
            self.assertTrue(fake.notifications[0][1])  # approval -> receipt_required
            self.assertTrue(fake.notifications[0][1])  # approval -> receipt_required

    def test_trusted_content_waits_without_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(make_root(tmp))
            result = stall.process(
                fake, name="w1", agent={"name": "w1", "agent_status": "working"},
                entry=entry(), fingerprint="fp",
                defer_reason="目标输入区有可信草稿", now=T0)
            self.assertEqual(result["action"], "wait-retry")
            self.assertEqual(fake.prompts, [])

    def test_unknown_after_clear_waits_short_backoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(make_root(tmp))
            result = stall.process(
                fake, name="w1", agent={"name": "w1", "agent_status": "working"},
                entry=entry(), fingerprint="fp",
                defer_reason="输入区不可信（本轮清空复核未通过）", now=T0)
            self.assertEqual(result["action"], "wait-retry")
            self.assertEqual(fake.prompts, [])

    def test_owns_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            self.assertTrue(stall.owns(root))
            (root / ".planning" / "orchestration.json").write_text(
                json.dumps({"wakeEngine": {"mode": "on", "channels": []}}),
                encoding="utf-8")
            self.assertFalse(stall.owns(root))

    def test_event_key_format(self):
        self.assertEqual(stall._event_id("w1", "fp", T0),
                         f"stall:w1|fp|{int(T0)}")


class StallGatingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            "crew_guard_t233_stall", SCRIPTS / "crew-guard.py")
        cls.guard = importlib.util.module_from_spec(spec)
        sys.modules["crew_guard_t233_stall"] = cls.guard
        spec.loader.exec_module(cls.guard)
        cls.Guard = cls.guard.Guard

    def test_owned_short_circuits_old_prompt(self):
        fake = mock.Mock()
        fake._stall_owned.return_value = True
        fake._unconsumed_defer_reason.return_value = None
        item = entry()
        self.Guard._advance_stalled_worker(
            fake, {"name": "w1", "agent_status": "done"}, "w1", item,
            "fp", T0)
        fake._stall_engine_step.assert_called_once()
        fake.prompt.assert_not_called()

    def test_rollback_restores_old_prompt(self):
        fake = mock.Mock()
        fake._stall_owned.return_value = False
        fake._unconsumed_defer_reason.return_value = None
        fake.prompt.return_value = True
        item = entry()
        self.Guard._advance_stalled_worker(
            fake, {"name": "w1", "agent_status": "done"}, "w1", item,
            "fp", T0)
        fake.prompt.assert_called_once()
        fake._stall_engine_step.assert_not_called()
        self.assertEqual(item["retries"], 1)

    def test_escalated_skips_further_engine(self):
        fake = mock.Mock()
        item = entry(escalated=True)
        self.Guard._advance_stalled_worker(
            fake, {"name": "w1", "agent_status": "done"}, "w1", item,
            "fp", T0)
        fake._stall_engine_step.assert_not_called()
        fake.prompt.assert_not_called()

    def test_rollback_boundary_escalates_after_retries(self):
        fake = mock.Mock()
        fake._stall_owned.return_value = False
        fake._unconsumed_defer_reason.return_value = None
        fake.prompt.return_value = True
        item = entry(retries=1)
        self.Guard._advance_stalled_worker(
            fake, {"name": "w1", "agent_status": "done"}, "w1", item,
            "fp", T0)
        self.assertEqual(item["retries"], 2)
        self.Guard._advance_stalled_worker(
            fake, {"name": "w1", "agent_status": "done"}, "w1", item,
            "fp", T0 + 200)
        fake.prompt.assert_called_once()  # 达上限不再重投
        fake.notify.assert_called_once()
        self.assertTrue(item["escalated"])

    def test_stall_engine_exception_audits_and_alerts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            fake = mock.Mock()
            fake.root = root
            fake.crew_dir = root / ".crew"
            fake.crew_dir.mkdir(parents=True, exist_ok=True)
            fake._stall_error_streak = 0
            fake._stall_circuit_until = 0
            fake._stall_engine_step = self.Guard._stall_engine_step.__get__(
                fake)
            with mock.patch.object(stall, "process",
                                   side_effect=RuntimeError("boom")):
                self.Guard._stall_engine_step(
                    fake, {"name": "w1", "agent_status": "done"}, "w1",
                    entry(), "fp", None, T0)
            fake._write_notification.assert_called()
            self.assertTrue(fake._write_notification.call_args.kwargs[
                "receipt_required"])
            audit = (fake.crew_dir / "wake-decisions.jsonl").read_text("utf-8")
            self.assertIn("wake-engine-error", audit)

    def test_stall_circuit_falls_back_and_recovers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            fake = mock.Mock()
            fake.root = root
            fake.crew_dir = root / ".crew"
            fake.crew_dir.mkdir(parents=True, exist_ok=True)
            fake._stall_error_streak = 0
            fake._stall_circuit_until = 0
            fake._stall_engine_step = self.Guard._stall_engine_step.__get__(
                fake)
            with mock.patch.object(stall, "process",
                                   side_effect=RuntimeError("boom")):
                for _ in range(3):
                    self.Guard._stall_engine_step(
                        fake, {"name": "w1", "agent_status": "done"}, "w1",
                        entry(), "fp", None, T0)
            self.assertFalse(self.Guard._stall_owned(fake))
            fake._stall_circuit_until = 0
            self.assertTrue(self.Guard._stall_owned(fake))


if __name__ == "__main__":
    unittest.main()
