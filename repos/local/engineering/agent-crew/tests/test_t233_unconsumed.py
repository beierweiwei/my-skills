#!/usr/bin/env python3
"""T233 S3/M2 第七片：unconsumed 引擎接管（批量/剔除/跨通道/回滚/异常）。"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))


def _load(name: str, filename: str | None = None):
    spec = _support.spec_from_file_location(
        name, SCRIPTS / (filename or f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


un = _load("crew_wake_unconsumed")
cw = _load("crew_wake")
guard_mod = _load("crew_guard_t233_un", "crew-guard.py")
T0 = 1_700_000_000.0
HELM = "helm"


def make_root(tmp: str) -> Path:
    root = Path(tmp)
    (root / ".planning").mkdir(parents=True, exist_ok=True)
    (root / ".planning" / "orchestration.json").write_text(json.dumps({
        "helm": {"agentName": "helm"}}), encoding="utf-8")
    return root


def receipt(rid: str, status="done") -> dict:
    return {"receipt_id": rid, "to": HELM, "status": status,
            "kind": "receipt"}


class FakeGuard:
    def __init__(self, root: Path, receipts, *, status="idle",
                 verdicts=None, approval=False, cleared=True,
                 wake_outcome="prompt"):
        self.root = root
        self.crew_dir = root / ".crew" / "runtime"
        self.crew_dir.mkdir(parents=True, exist_ok=True)
        self.helm = HELM
        self.receipts = list(receipts)
        self.status = status
        self.verdicts = list(verdicts or [{"verdict": "empty"}])
        self.approval = approval
        self.cleared = cleared
        self.wake_outcome = wake_outcome
        self.wake_input_verdict = None
        self.wakes: list[str] = []
        self.wake_files: list[str] = []
        self.notifications: list[tuple] = []
        self.audits: list[tuple] = []
        self.defers: list[tuple] = []
        self.persisted = 0
        self.unconsumed_woken: dict = {}
        self.logs: list[str] = []
        self.delivered_legacy = 0
        self.defer_allowed = True

    # --- engine 依赖 ---
    def _helm_wake_due(self, _receipts, _now, _limit):
        due = []
        for item in self.receipts:
            key = f"receipt|{item['receipt_id']}"
            if self.unconsumed_woken.get(key, {}).get("done"):
                continue
            due.append((key, item, 60.0))
        return due

    def _helm_wake_settings(self):
        return 300.0

    def _find_agent(self, _agents, name):
        return {"name": name, "agent": "qoder", "agent_status": self.status}

    def _helm_has_pending_ask(self, _agent, _now):
        return self.approval

    def _input_verdict(self, _name):
        return self.verdicts.pop(0) if self.verdicts else {"verdict": "empty"}

    def _agent_pane(self, _agent):
        return "pane-1"

    def _clear_input_attempts(self, _pane):
        return self.cleared, {}

    def _wake(self, message, _agents, _now):
        self.wakes.append(message)
        return self.wake_outcome

    def _helm_wake_message(self, receipts, include_ids=None):
        return f"wake {len(receipts)}"

    def _write_wake_file(self, message):
        self.wake_files.append(message)

    def _write_notification(self, message, *, receipt_required=False):
        self.notifications.append((message, receipt_required))
        return "written", "id"

    def _notify_logged(self, *_args):
        return True

    def _audit_agent_log(self, action, *_args, **kwargs):
        self.audits.append((action, kwargs))

    def _log_wake_defer(self, *args):
        self.defers.append(args)

    def _persist_unconsumed(self):
        self.persisted += 1

    def log(self, message):
        self.logs.append(message)

    # --- wiring 依赖 ---
    def _dispatch_registry(self):
        return {}

    def _helm_target_receipts(self, unread, _registry):
        items = [r for r in unread if r.get("to") == self.helm]
        return items, {f"receipt|{r['receipt_id']}" for r in items}

    def _clear_stale_helm_wakes(self, _keys):
        pass

    def _sync_helm_wake_file(self, _receipts):
        pass

    def _defer_log_allowed(self, _key, _now):
        return self.defer_allowed


class UnconsumedEngineTest(unittest.TestCase):
    def _guard(self, tmp, receipts, **kwargs) -> FakeGuard:
        return FakeGuard(make_root(tmp), receipts, **kwargs)

    def run_engine(self, fake):
        return un.process(
            fake, helm_receipts=fake.receipts, agents=[],
            now=time.time(), state={"injected": False})

    def audit(self, fake) -> list[dict]:
        path = fake.crew_dir / "wake-decisions.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_batch_injects_once_and_marks_all_done(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(tmp, [receipt("r-1"), receipt("r-2"),
                                     receipt("r-3")])
            result = self.run_engine(fake)
            self.assertEqual(result["injected"], 1)
            self.assertEqual(len(fake.wakes), 1)
            self.assertEqual(fake.round_wake_owner["channel"], "unconsumed")
            self.assertIsNotNone(fake.last_wake_at)
            self.assertTrue(all(
                fake.unconsumed_woken[f"receipt|r-{i}"]["done"]
                for i in (1, 2, 3)))
            self.assertEqual(fake.persisted, 1)
            store = cw.WakeStore(fake.crew_dir / "wake-state.json")
            for i in (1, 2, 3):
                item = store.get_item(cw.state_key(HELM, f"receipt:r-{i}"))
                self.assertEqual(item.phase, "resolved")
            self.assertEqual(len([row for row in self.audit(fake)
                                  if row.get("engine_owned")]), 3)

    def test_owner_blocks_main_wake_same_round(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(tmp, [receipt("r-1")])
            self.run_engine(fake)
            from crew_cli.guard import wake_main as crew_wake_main
            outcome = crew_wake_main.process(
                fake, ctx={}, agents=[], message="m", reason="r",
                now=time.time(), state={})
            self.assertEqual(outcome, "wake-file")
            self.assertEqual(len(fake.wakes), 1)  # 主 wake 未再注入

    def test_second_round_does_not_reinject(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(tmp, [receipt("r-1")])
            self.run_engine(fake)
            second = self.run_engine(fake)
            self.assertEqual(second["injected"], 0)
            self.assertEqual(len(fake.wakes), 1)

    def test_delivered_stub_excluded_from_collection(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(tmp, [receipt("r-1"), receipt("r-2")])
            store = cw.WakeStore(fake.crew_dir / "wake-state.json")
            store.upsert_item(
                cw.state_key(HELM, "receipt:r-1"),
                cw.WakeItem(target=HELM, event_id="receipt:r-1",
                            scope="receipt", phase="resolved",
                            delivered_at=T0, delivered_outcome="crew-msg"))
            result = self.run_engine(fake)
            self.assertEqual(result["injected"], 1)
            self.assertEqual(len(fake.wakes), 1)
            self.assertTrue(any(row[0] == "wake-receipt-skip"
                                for row in fake.audits))
            self.assertNotIn("receipt|r-1", fake.unconsumed_woken)
            self.assertTrue(fake.unconsumed_woken["receipt|r-2"]["done"])

    def test_content_waits_without_inject(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(
                tmp, [receipt("r-1")],
                verdicts=[{"verdict": "content", "reason": "draft"}])
            before = time.time()
            result = self.run_engine(fake)
            after = time.time()
            self.assertEqual(result["injected"], 0)
            self.assertEqual(fake.wakes, [])
            self.assertTrue(fake.unconsumed_woken["receipt|r-1"]["pending"])
            store = cw.WakeStore(fake.crew_dir / "wake-state.json")
            item = store.get_item(cw.state_key(HELM, "receipt:r-1"))
            # T209/2.2.94：content 是安全门不是失败——不累计 attempts，
            # next_attempt_at 显式写 now（落盘 phase 被 settle 覆写为 retry）。
            self.assertEqual(item.phase, "retry")
            self.assertEqual(item.attempts, 0)
            self.assertGreaterEqual(item.next_attempt_at, before)
            self.assertLessEqual(item.next_attempt_at, after)
            rows = [row for row in self.audit(fake)
                    if row.get("engine_owned")]
            self.assertEqual(rows[-1]["reason_code"], "verdict-content")

    def test_content_then_empty_injects_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(
                tmp, [receipt("r-1")],
                verdicts=[{"verdict": "content", "reason": "draft"},
                          {"verdict": "empty", "reason": "ok"}])
            self.assertEqual(self.run_engine(fake)["injected"], 0)
            self.assertEqual(self.run_engine(fake)["injected"], 1)
            self.assertEqual(len(fake.wakes), 1)
            self.assertEqual(self.run_engine(fake)["injected"], 0)

    def test_content_three_rounds_never_escalates(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(
                tmp, [receipt("r-1")],
                verdicts=[{"verdict": "content", "reason": "draft"}] * 3)
            for _ in range(3):
                result = self.run_engine(fake)
                self.assertEqual(result["injected"], 0)
                self.assertEqual(fake.wakes, [])
            store = cw.WakeStore(fake.crew_dir / "wake-state.json")
            item = store.get_item(cw.state_key(HELM, "receipt:r-1"))
            self.assertEqual(item.attempts, 0)
            self.assertEqual(item.phase, "retry")
            self.assertFalse(any(row.get("decision") == "escalate"
                                 for row in self.audit(fake)))

    def test_busy_goes_inbox_without_inject(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(tmp, [receipt("r-1")], status="working")
            result = self.run_engine(fake)
            self.assertEqual(result["action"], "inbox")
            self.assertEqual(fake.wakes, [])
            self.assertTrue(fake.wake_files)
            self.assertTrue(fake.notifications)

    def test_approval_goes_inbox_with_ack(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(tmp, [receipt("r-1")], approval=True)
            result = self.run_engine(fake)
            self.assertEqual(result["action"], "inbox")
            self.assertEqual(fake.wakes, [])
            self.assertTrue(fake.notifications[0][1])

    def test_unknown_rechecks_then_injects(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(
                tmp, [receipt("r-1")],
                verdicts=[{"verdict": "unknown", "reason": "degraded"},
                          {"verdict": "empty", "reason": "ok"}])
            result = self.run_engine(fake)
            self.assertEqual(result["injected"], 1)
            self.assertEqual(len(fake.wakes), 1)

    def test_force_reaches_inject(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(
                tmp, [receipt("r-1")],
                verdicts=[{"verdict": "content", "reason": "draft"}])
            store = cw.WakeStore(fake.crew_dir / "wake-state.json")
            store.upsert_item(cw.state_key(HELM, "receipt:r-1"), cw.WakeItem(
                target=HELM, event_id="receipt:r-1", scope="receipt",
                phase="retry", created_at=time.time() - 4000,
                first_blocked_at=time.time() - 3700,
                first_failure_at=time.time() - 3700, attempts=1))
            result = self.run_engine(fake)
            self.assertEqual(result["injected"], 1)
            self.assertTrue(any(row.get("decision") == "force-inject"
                                for row in self.audit(fake)))

    def test_wiring_engine_owned_skips_legacy_delivery(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(tmp, [receipt("r-1")])
            fake.status = "working"
            with mock.patch.object(un, "process", return_value={
                    "handled": True, "injected": 0}) as proc:
                keys = guard_mod.Guard._wake_helm_unconsumed(
                    fake, [], fake.receipts, time.time())
            proc.assert_called_once()
            self.assertEqual(fake.delivered_legacy, 0)
            self.assertEqual(keys, {"receipt|r-1"})

    def test_wiring_exception_no_legacy_delivery_and_alert(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(tmp, [receipt("r-1")])
            with mock.patch.object(un, "process",
                                   side_effect=RuntimeError("boom")):
                guard_mod.Guard._wake_helm_unconsumed(
                    fake, [], fake.receipts, time.time())
            self.assertEqual(fake.delivered_legacy, 0)   # 不回退旧路径
            self.assertEqual(len(fake.notifications), 1)  # 告警 1
            self.assertTrue(fake.notifications[0][1])

    def test_wiring_injected_exception_does_not_fall_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(tmp, [receipt("r-1")])

            def boom(*_args, **kwargs):
                kwargs["state"]["injected"] = True
                raise RuntimeError("after inject")

            with mock.patch.object(un, "process", side_effect=boom):
                guard_mod.Guard._wake_helm_unconsumed(
                    fake, [], fake.receipts, time.time())
            self.assertEqual(fake.delivered_legacy, 0)

    def test_inbox_notification_obeys_defer_throttle(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(tmp, [receipt("r-1")], status="working")
            fake.defer_allowed = False
            result = self.run_engine(fake)
            self.assertEqual(result["action"], "inbox")
            self.assertEqual(fake.wake_files, [])
            self.assertEqual(fake.notifications, [])

    def test_strictest_batch_action_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(
                tmp, [receipt("r-1"), receipt("r-2")],
                verdicts=[{"verdict": "unknown", "rechecked": True,
                           "clear_ok": False}])
            store = cw.WakeStore(fake.crew_dir / "wake-state.json")
            store.upsert_item(cw.state_key(HELM, "receipt:r-1"), cw.WakeItem(
                target=HELM, event_id="receipt:r-1", scope="receipt",
                phase="retry", attempts=3, first_failure_at=T0))
            result = self.run_engine(fake)
            self.assertEqual(result["action"], "escalate")
            self.assertEqual(fake.wakes, [])

    def test_rebuild_from_inbox_marks_delivered(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(tmp, [])
            (fake.crew_dir / "inbox").mkdir(exist_ok=True)
            (fake.crew_dir / "inbox" / "r-1.json").write_text(json.dumps({
                "receipt_id": "r-1", "to": HELM, "delivery": "herdr"}))
            (fake.crew_dir / "inbox" / "r-2.json").write_text(json.dumps({
                "receipt_id": "r-2", "to": HELM}))
            state = un._rebuild(fake.crew_dir)
            self.assertEqual(state["items"][cw.state_key(
                HELM, "receipt:r-1")]["phase"], "resolved")
            self.assertEqual(state["items"][cw.state_key(
                HELM, "receipt:r-2")]["phase"], "pending")

    def test_key_includes_target(self):
        self.assertNotEqual(cw.state_key("helm", "receipt:r-1"),
                            cw.state_key("other", "receipt:r-1"))


if __name__ == "__main__":
    unittest.main()
