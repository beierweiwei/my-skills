#!/usr/bin/env python3
"""T233 S3/M2 第六片：crew-msg 回执推送引擎接管（矩阵/跨通道/回滚/异常）。"""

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


cm = _load("crew_msg_t233", "crew-msg.py")
cw = _load("crew_wake")
TARGET = "worker1"


def make_root(tmp: str, channels=("crew-msg",)) -> Path:
    root = Path(tmp) / "proj"
    root.mkdir(parents=True)
    (root / ".planning").mkdir()
    (root / ".planning" / "orchestration.json").write_text(json.dumps({
        "wakeEngine": {"mode": "on", "channels": list(channels)}}),
        encoding="utf-8")
    (root / ".crew" / "inbox").mkdir(parents=True)
    return root


def make_receipt(receipt_id="r-1", status="done") -> dict:
    return cm.build_receipt(
        from_="builder-1", runtime="qoder", task="T-1", status=status,
        summary="切片完成", commit="abc123", changed_files=[],
        evidence=[], work_slot="builder·T-1", findings=[], missing=[],
        receipt_id=receipt_id, ts="2026-12-11T00:00:00Z")


class CrewMsgEngineTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = make_root(self._tmp.name)
        self.crew = self.root / ".crew"
        self.prompts: list[tuple[str, str]] = []
        self.verdicts: list[dict] = []
        self.focus = (False, "", True, "idle")
        self.approval = (False, "")
        for patcher in (
                mock.patch.object(cm, "pane_focus_state",
                                  side_effect=lambda *a, **k: self.focus),
                mock.patch.object(cm, "pending_approval_block",
                                  side_effect=lambda *a, **k: self.approval),
                mock.patch.object(cm, "_prompt_box_applies",
                                  return_value=True),
                mock.patch.object(cm, "herdr_prompt",
                                  side_effect=self._fake_prompt),
                mock.patch.object(cm.crew_prompt_box, "audit",
                                  return_value=None),
                mock.patch.object(cm.crew_prompt_box, "focused_empty_inject",
                                  side_effect=self._fake_verdict),
                mock.patch.object(cm.crew_prompt_box, "drift_warning",
                                  return_value=None)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _fake_prompt(self, name, message, timeout=10.0):
        self.prompts.append((name, message))
        return True, ""

    def _fake_verdict(self, *_args, **_kwargs):
        return self.verdicts.pop(0) if self.verdicts else {
            "verdict": "empty", "reason": "ok"}

    def deliver(self, *, status="idle", focused=False,
                verdicts=None, receipt_id="r-1", receipt_status="done",
                channels=None):
        if channels is not None:
            (self.root / ".planning" / "orchestration.json").write_text(
                json.dumps({"wakeEngine": {"mode": "on",
                                           "channels": list(channels)}}),
                encoding="utf-8")
        self.focus = (focused, "", True, status)
        self.verdicts = list(verdicts or [])
        return cm.deliver_qoder(
            make_receipt(receipt_id, receipt_status), to=TARGET, via="auto",
            crew_dir=self.crew, timeout=1.0)

    def audit(self) -> list[dict]:
        path = self.crew / "wake-decisions.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_empty_injects_once_and_old_guard_skipped(self):
        with mock.patch.object(cm, "_guard_injection") as old:
            result = self.deliver(focused=True)
        old.assert_not_called()
        self.assertEqual(result["delivery"], "herdr")
        self.assertEqual(len(self.prompts), 1)
        audit = [row for row in self.audit() if row.get("engine_owned")]
        self.assertTrue(audit)
        self.assertEqual(audit[-1]["event_id"], "receipt:r-1")
        # 同一回执再次投递：幂等跳过，不再注入。
        again = self.deliver(focused=True)
        self.assertEqual(again["delivery"], "herdr")
        self.assertEqual(len(self.prompts), 1)

    def test_busy_goes_inbox_without_prompt(self):
        result = self.deliver(status="working")
        self.assertEqual(result["delivery"], "inbox_fallback")
        self.assertEqual(self.prompts, [])

    def test_approval_goes_inbox_without_prompt(self):
        self.approval = (True, "目标未闭合审批")
        result = self.deliver(focused=True)
        self.assertEqual(result["delivery"], "inbox_fallback")
        self.assertIn("审批", result["note"])
        self.assertEqual(self.prompts, [])

    def test_content_waits_without_prompt(self):
        result = self.deliver(
            focused=True, verdicts=[{"verdict": "content",
                                     "reason": "draft"}])
        self.assertEqual(result["delivery"], "inbox_fallback")
        self.assertEqual(self.prompts, [])

    def test_unknown_rechecks_then_injects(self):
        result = self.deliver(
            focused=True,
            verdicts=[{"verdict": "unknown", "reason": "degraded"},
                      {"verdict": "empty", "reason": "ok"}])
        self.assertEqual(result["delivery"], "herdr")
        self.assertEqual(len(self.prompts), 1)

    def test_force_reaches_inject_after_threshold(self):
        key = cw.state_key(TARGET, "receipt:r-1")
        store = cw.WakeStore(self.crew / "wake-state.json")
        store.upsert_item(key, cw.WakeItem(
            target=TARGET, event_id="receipt:r-1", scope="receipt",
            phase="retry", created_at=time.time() - 4000,
            first_blocked_at=time.time() - 3700,
            first_failure_at=time.time() - 3700, attempts=1))
        result = self.deliver(
            focused=True, verdicts=[{"verdict": "content",
                                     "reason": "draft"}])
        self.assertEqual(result["delivery"], "herdr")
        self.assertTrue(any(row.get("decision") == "force-inject"
                            for row in self.audit()))

    def test_backoff_window_waits_without_prompt(self):
        key = cw.state_key(TARGET, "receipt:r-1")
        store = cw.WakeStore(self.crew / "wake-state.json")
        store.upsert_item(key, cw.WakeItem(
            target=TARGET, event_id="receipt:r-1", scope="receipt",
            phase="retry", created_at=time.time() - 100,
            first_blocked_at=time.time() - 100,
            next_attempt_at=time.time() + 300, attempts=1))
        result = self.deliver(focused=True)
        self.assertEqual(result["delivery"], "inbox_fallback")
        self.assertEqual(self.prompts, [])

    def test_cross_channel_receipt_delivered_is_wait_for_unconsumed(self):
        self.deliver(focused=True)
        key = cw.state_key(TARGET, "receipt:r-1")
        store = cw.WakeStore(self.crew / "wake-state.json")
        view = store.pending_view(key)
        self.assertEqual(view.phase, "resolved")
        decision = cw.decide_wake(
            TARGET, "unconsumed-receipt", channel="unconsumed",
            event_id="receipt:r-1", pending=view,
            verdict={"verdict": "empty"}, now=time.time())
        self.assertEqual(decision.action, "wait-retry")

    def test_receipt_and_notify_keys_are_isolated(self):
        self.assertNotEqual(cw.state_key(TARGET, "receipt:r-1"),
                            cw.state_key(TARGET, "notify:r-1"))

    def test_rollback_uses_legacy_path(self):
        with mock.patch.object(
                sys.modules["crew_wake_crewmsg"], "process") as proc:
            result = self.deliver(focused=True, channels=())
        proc.assert_not_called()
        self.assertEqual(result["delivery"], "herdr")
        self.assertEqual(len(self.prompts), 1)

    def test_store_rebuild_from_inbox_marks_delivered(self):
        import crew_wake_crewmsg
        (self.crew / "inbox" / "r-1.json").write_text(json.dumps({
            "receipt_id": "r-1", "to": TARGET, "delivery": "herdr"}))
        (self.crew / "inbox" / "r-2.json").write_text(json.dumps({
            "receipt_id": "r-2", "to": TARGET}))
        state = crew_wake_crewmsg._rebuild(self.crew)
        self.assertEqual(state["items"][cw.state_key(TARGET, "receipt:r-1")][
            "phase"], "resolved")
        self.assertEqual(state["items"][cw.state_key(TARGET, "receipt:r-2")][
            "phase"], "pending")

    def test_engine_exception_audits_and_falls_back(self):
        with mock.patch.object(
                sys.modules["crew_wake_crewmsg"], "process",
                side_effect=RuntimeError("boom")):
            result = self.deliver(focused=True)
        self.assertEqual(result["delivery"], "herdr")
        self.assertEqual(len(self.prompts), 1)
        self.assertTrue(any(row.get("kind") == "wake-engine-error"
                            for row in self.audit()))

    def test_injected_then_exception_does_not_double_inject(self):
        with mock.patch.object(
                cm, "_engine_settle",
                side_effect=RuntimeError("settle broke")):
            result = self.deliver(focused=True)
        self.assertEqual(result["delivery"], "herdr")
        self.assertEqual(result["ok"], True)
        self.assertEqual(len(self.prompts), 1)


if __name__ == "__main__":
    unittest.main()
