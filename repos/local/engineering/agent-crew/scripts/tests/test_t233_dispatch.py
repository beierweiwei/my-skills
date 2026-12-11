#!/usr/bin/env python3
"""T233 S3/M2 第五片：dispatch notify 引擎接管（矩阵/幂等/回滚/异常）。"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))


def _load(name: str, filename: str | None = None):
    spec = importlib.util.spec_from_file_location(
        name, SCRIPTS / (filename or f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cw = _load("crew_wake")
dispatch_mod = _load("dispatch_t233", "dispatch.py")


def make_root(tmp: str, channels=("dispatch-notify",)) -> Path:
    root = Path(tmp) / "proj"
    root.mkdir(parents=True)
    (root / ".planning").mkdir()
    (root / ".planning" / "orchestration.json").write_text(json.dumps({
        "wakeEngine": {"mode": "on", "channels": list(channels)}}),
        encoding="utf-8")
    return root


class NotifyEngineTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = make_root(self._tmp.name)
        self.prompts: list[str] = []
        self.notifications: list[str] = []
        self.approvals: list[dict] = []
        self.focus = (False, "", False)
        for patcher in (
                mock.patch.object(dispatch_mod, "pane_focus_state",
                                  side_effect=lambda *a, **k: self.focus),
                mock.patch.object(dispatch_mod, "project_identity",
                                  return_value="proj"),
                mock.patch.object(dispatch_mod, "sender_agent_name",
                                  return_value="sender"),
                mock.patch.object(dispatch_mod, "_audit_prompt_box",
                                  return_value=None),
                mock.patch.object(dispatch_mod, "run_herdr",
                                  side_effect=self._fake_herdr),
                mock.patch.object(dispatch_mod, "herdr_notify",
                                  side_effect=self._fake_notify),
                mock.patch.object(dispatch_mod, "pending_approval_for",
                                  side_effect=lambda *a, **k: list(
                                      self.approvals))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _fake_herdr(self, argv):
        if argv[:3] == ["herdr", "agent", "prompt"]:
            self.prompts.append(argv[3])
        return ""

    def _fake_notify(self, title, body):
        self.notifications.append(body)
        return True

    def deliver(self, message="hello", *, status="idle", focused=False,
                present=False, verdict=None, force=False,
                verdicts=None, channels=None):
        if channels is not None:
            (self.root / ".planning" / "orchestration.json").write_text(
                json.dumps({"wakeEngine": {"mode": "on",
                                           "channels": list(channels)}}),
                encoding="utf-8")
        self.focus = (focused, "", present)
        focused_empty = mock.patch.object(
            dispatch_mod.crew_prompt_box, "focused_empty_enabled",
            return_value=True)
        inject = mock.patch.object(
            dispatch_mod.crew_prompt_box, "focused_empty_inject",
            side_effect=verdicts if verdicts is not None
            else (lambda *a: verdict))
        with focused_empty, inject:
            return dispatch_mod._notify_deliver(
                "t1", {"agent_status": status, "pane_id": "p1"}, [],
                message, "", root=self.root, force_inject=force,
                receipt_required=True, trace={})

    def audit(self) -> list[dict]:
        path = self.root / ".crew" / "wake-decisions.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_empty_injects_once_and_repeat_is_deduped(self):
        with mock.patch.object(
                dispatch_mod, "_notify_prompt_box_inject") as old_inject:
            first = self.deliver()
        old_inject.assert_not_called()  # 旧注入判定不执行
        self.assertEqual(first[0], "herdr")
        self.assertEqual(len(self.prompts), 1)
        audit = [row for row in self.audit() if row.get("engine_owned")]
        self.assertTrue(audit)
        notif_id = dispatch_mod.notification_id_for(
            "proj:sender", "t1", "hello", True)
        self.assertEqual(audit[-1]["event_id"], f"notify:{notif_id}")
        second = self.deliver()
        self.assertEqual(second[0], "dedup")
        self.assertEqual(len(self.prompts), 1)

    def test_new_notification_id_is_not_deduped(self):
        self.deliver("hello")
        self.deliver("another")
        self.assertEqual(len(self.prompts), 2)

    def test_busy_goes_inbox_without_prompt(self):
        result = self.deliver(status="working")
        self.assertEqual(result[0], "inbox_fallback")
        self.assertEqual(result[1], "working")
        self.assertEqual(self.prompts, [])
        self.assertTrue(self.notifications)

    def test_approval_goes_inbox_without_prompt(self):
        self.approvals = [{"call_id": "c1", "tool": "bash"}]
        result = self.deliver()
        self.assertEqual(result[0], "inbox_fallback")
        self.assertEqual(result[1], "approval")
        self.assertEqual(self.prompts, [])

    def test_content_waits_without_prompt(self):
        result = self.deliver(focused=True, present=True,
                              verdict={"verdict": "content",
                                       "reason": "draft"})
        self.assertEqual(result[0], "inbox_fallback")
        self.assertEqual(result[1], "content")
        self.assertEqual(self.prompts, [])

    def test_unknown_rechecks_then_injects(self):
        result = self.deliver(
            focused=True, present=True,
            verdicts=[{"verdict": "unknown", "reason": "degraded"},
                      {"verdict": "empty", "reason": "ok"}])
        self.assertEqual(result[0], "herdr")
        self.assertEqual(len(self.prompts), 1)

    def test_force_reaches_inject_after_threshold(self):
        message = "force"
        notif_id = dispatch_mod.notification_id_for(
            "proj:sender", "t1", message, True)
        key = cw.state_key("t1", f"notify:{notif_id}")
        (self.root / ".crew").mkdir(parents=True, exist_ok=True)
        store = cw.WakeStore(self.root / ".crew" / "wake-state.json")
        store.upsert_item(key, cw.WakeItem(
            target="t1", event_id=f"notify:{notif_id}", scope="notify",
            phase="retry", created_at=time.time() - 4000,
            first_blocked_at=time.time() - 3700,
            first_failure_at=time.time() - 3700, attempts=1))
        result = self.deliver(message, focused=True, present=True,
                              verdict={"verdict": "content",
                                       "reason": "draft"})
        self.assertEqual(result[0], "herdr")
        self.assertEqual(len(self.prompts), 1)
        self.assertTrue(any(row.get("decision") == "force-inject"
                            for row in self.audit()))

    def test_explicit_force_injects_without_verdict(self):
        result = self.deliver(focused=True, present=True, force=True,
                              verdict={"verdict": "content",
                                       "reason": "draft"})
        self.assertEqual(result[0], "herdr")
        self.assertEqual(len(self.prompts), 1)

    def test_rollback_uses_legacy_path(self):
        with mock.patch.object(
                sys.modules["crew_wake_dispatch"], "process") as proc:
            result = self.deliver(channels=())
        proc.assert_not_called()
        self.assertEqual(result[0], "herdr")
        self.assertEqual(len(self.prompts), 1)

    def test_backoff_window_waits_without_prompt(self):
        message = "backoff"
        notif_id = dispatch_mod.notification_id_for(
            "proj:sender", "t1", message, True)
        key = cw.state_key("t1", f"notify:{notif_id}")
        (self.root / ".crew").mkdir(parents=True, exist_ok=True)
        store = cw.WakeStore(self.root / ".crew" / "wake-state.json")
        store.upsert_item(key, cw.WakeItem(
            target="t1", event_id=f"notify:{notif_id}", scope="notify",
            phase="retry", created_at=time.time() - 100,
            first_blocked_at=time.time() - 100,
            next_attempt_at=time.time() + 300, attempts=1))
        result = self.deliver(message)
        self.assertEqual(result[0], "inbox_fallback")
        self.assertEqual(self.prompts, [])

    def test_injected_then_exception_does_not_double_inject(self):
        with mock.patch.object(
                dispatch_mod, "_notify_settle",
                side_effect=RuntimeError("settle broke")):
            result = self.deliver()
        self.assertEqual(result[0], "herdr")
        self.assertEqual(len(self.prompts), 1)

    def test_engine_exception_audits_and_falls_back(self):
        with mock.patch.object(
                sys.modules["crew_wake_dispatch"], "process",
                side_effect=RuntimeError("boom")):
            result = self.deliver()
        self.assertEqual(result[0], "herdr")
        self.assertEqual(len(self.prompts), 1)  # 回退旧路径，不静默丢通知
        self.assertTrue(self.notifications)  # 异常告警
        self.assertTrue(any(row.get("kind") == "wake-engine-error"
                            for row in self.audit()))


if __name__ == "__main__":
    unittest.main()
