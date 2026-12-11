#!/usr/bin/env python3
"""T233 S3/M2 第四片：content-fallback 引擎接管（矩阵/存根/回滚）。"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))


def _load(name: str, filename: str | None = None):
    spec = importlib.util.spec_from_file_location(
        name, SCRIPTS / (filename or f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


content = _load("crew_wake_content")
cw = _load("crew_wake")
T0 = 1_700_000_000.0
CFG = {"focusedContentFallback": True,
       "focusedContentFallbackAgents": ("qoder",)}


def make_root(tmp: str, mode: str = "on", channels=("content-fallback",)) -> Path:
    root = Path(tmp)
    (root / ".planning").mkdir(parents=True, exist_ok=True)
    (root / ".planning" / "orchestration.json").write_text(json.dumps({
        "wakeEngine": {"mode": mode, "channels": list(channels)}}),
        encoding="utf-8")
    return root


class FakeGuard:
    def __init__(self, root: Path, verdicts, *, cleared=True,
                 pending=True, receipts=("receipt|r-1",), approval=False):
        self.root = root
        self.crew_dir = root / ".crew"
        self.crew_dir.mkdir(parents=True, exist_ok=True)
        self.helm = "helm"
        self.focused_empty_inject = True
        self.verdicts = list(verdicts)
        self.cleared = cleared
        self.pending = pending
        self.receipts = set(receipts)
        self.approval = approval
        self.injections: list[str] = []
        self.wake_files: list[str] = []
        self.notifications: list[tuple] = []
        self.streak: dict = {}
        self.logs: list[str] = []

    def _find_agent(self, _agents, name):
        return {"name": name, "agent": "qoder", "agent_status": "idle"}

    def _agent_pane(self, _agent):
        return "pane-1"

    def _content_wake_pending(self, *_args):
        return self.pending, "message-body", self.receipts

    def _helm_has_pending_ask(self, *_args):
        return self.approval

    def _content_sample(self):
        return self.verdicts.pop(0) if self.verdicts else {"verdict": "empty"}

    def _clear_input_attempts(self, _pane):
        return self.cleared, {}

    def _load_content_streak(self):
        return dict(self.streak)

    def _save_content_streak(self, state):
        self.streak = dict(state or {})

    def _content_reset(self, _reason):
        self.streak = {}

    def _wake(self, message, _agents, _now):
        self.injections.append(message)
        return "prompt"

    def _write_wake_file(self, message):
        self.wake_files.append(message)

    def _write_notification(self, message, *, receipt_required=False):
        self.notifications.append((message, receipt_required))
        return "written", "id"

    def _notify_logged(self, *_args):
        return True

    def log(self, message):
        self.logs.append(message)


class ContentEngineTest(unittest.TestCase):
    def test_empty_injects_once_and_writes_receipt_stub(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            fake = FakeGuard(root, [{"verdict": "empty"}])
            result = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0, guard_cfg=CFG)
            self.assertEqual(result["action"], "inject")
            self.assertEqual(result["injected"], 1)
            self.assertEqual(len(fake.injections), 1)
            item = cw.WakeStore(root / ".crew" / "wake-state.json").get_item(
                cw.state_key("helm", "receipt:r-1"))
            self.assertEqual(item.phase, "resolved")
            self.assertEqual(item.delivered_outcome, "episode")

    def test_content_waits_without_inject(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(make_root(tmp), [{"verdict": "content"}])
            result = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0, guard_cfg=CFG)
            self.assertEqual(result["action"], "wait-retry")
            self.assertEqual(result["injected"], 0)
            self.assertEqual(fake.injections, [])
            self.assertEqual(fake.streak["last_verdict"], "content")

    def test_unknown_clears_then_injects(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(
                make_root(tmp),
                [{"verdict": "unknown"}, {"verdict": "empty"}], cleared=True)
            result = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0, guard_cfg=CFG)
            self.assertEqual(result["action"], "inject")
            self.assertEqual(len(fake.injections), 1)

    def test_unknown_clear_failure_waits(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(
                make_root(tmp), [{"verdict": "degraded"}], cleared=False)
            result = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0, guard_cfg=CFG)
            self.assertEqual(result["action"], "wait-retry")
            self.assertEqual(fake.injections, [])

    def test_approval_goes_inbox_without_inject(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(make_root(tmp), [{"verdict": "empty"}],
                             approval=True)
            result = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0, guard_cfg=CFG)
            self.assertEqual(result["action"], "inbox")
            self.assertEqual(fake.injections, [])
            self.assertTrue(fake.notifications)
            self.assertTrue(fake.notifications[0][1])

    def test_same_receipt_after_episode_is_wait(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            fake = FakeGuard(root, [{"verdict": "empty"}])
            content.process(fake, ctx={}, agents=[], reason="r",
                            ctx_alerts=[], now=T0, guard_cfg=CFG)
            store = cw.WakeStore(root / ".crew" / "wake-state.json")
            view = store.pending_view(cw.state_key("helm", "receipt:r-1"))
            decision = cw.decide_wake(
                "helm", "unconsumed-receipt", channel="unconsumed",
                event_id="receipt:r-1", pending=view,
                verdict={"verdict": "empty"}, now=T0 + 1)
            self.assertEqual(decision.action, "wait-retry")

    def test_no_pending_is_not_handled(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(make_root(tmp), [{"verdict": "empty"}],
                             pending=False)
            result = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0, guard_cfg=CFG)
            self.assertFalse(result["handled"])

    def test_owns_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            self.assertTrue(content.owns(root))
            (root / ".planning" / "orchestration.json").write_text(
                json.dumps({"wakeEngine": {"mode": "on", "channels": []}}))
            self.assertFalse(content.owns(root))

    def test_event_id_is_episode_key(self):
        key = content._episode_id({"receipt|r-1"}, "r")
        self.assertTrue(key.startswith("episode:"))


if __name__ == "__main__":
    unittest.main()
