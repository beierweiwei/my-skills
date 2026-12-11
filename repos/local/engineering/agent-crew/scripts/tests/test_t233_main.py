#!/usr/bin/env python3
"""T233 S3/M2 最后一片：主 wake 引擎接管（episode/矩阵/supersede/回滚）。"""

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


main = _load("crew_wake_main")
cw = _load("crew_wake")
content = _load("crew_wake_content")
guard_mod = _load("crew_guard_t233_main", "crew-guard.py")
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
    CAPACITY_HARD_ESCALATE_MINUTES = 60

    def __init__(self, root: Path, receipts=(), *, status="idle",
                 verdicts=None, approval=False, cleared=True,
                 wake_ok=True):
        self.root = root
        self.crew_dir = root / ".crew"
        self.crew_dir.mkdir(parents=True, exist_ok=True)
        self.helm = HELM
        self.receipts = list(receipts)
        self.status = status
        self.verdicts = list(verdicts or [{"verdict": "empty"}])
        self.approval = approval
        self.cleared = cleared
        self.wake_ok = wake_ok
        self.wake_input_verdict = None
        self.unconsumed_woken: dict = {}
        self.wake_defer_logged: dict = {}
        self.prompts: list[tuple[str, dict | None]] = []
        self.legacy_wakes: list[str] = []
        self.wake_files: list[str] = []
        self.notifications: list[tuple] = []
        self.audits: list[tuple] = []
        self.persisted = 0
        self.logs: list[str] = []
        self.last_wake_at = None
        self.last_pending_wake_at = None
        self.blocked_last_wake: dict = {}
        self.approval_last_wake: dict = {}
        self.woken_completion: dict = {}
        self._digest_consume_seqs: dict = {}
        self.digest_finished_seqs: dict = {}
        self.seq_dropped: list = []
        self.round_wake_owner = None
        self.capacity_wake_signature = None
        self.capacity_first_hard_at = None
        self.capacity_escalated_signature = ""
        self.interval = 120
        self.idle_quiet_rounds = 0
        self.idle_state: dict = {}
        self.retro_marked = 0
        self.idle_state_writes: list = []

    # --- engine 依赖 ---
    def _dispatch_registry(self):
        return {}

    def _unread_inbox_receipts(self):
        return list(self.receipts)

    def _helm_target_receipts(self, unread, _registry):
        items = [r for r in unread if r.get("to") == self.helm]
        return items, {f"receipt|{r['receipt_id']}" for r in items}

    def _helm_wake_due(self, receipts, _now, _limit):
        due = []
        for item in receipts:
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

    def _prompt_wake(self, message, verdict=None):
        self.prompts.append((message, verdict))
        return self.wake_ok

    def _write_wake_file(self, message):
        self.wake_files.append(message)

    def _write_notification(self, message, *, receipt_required=False):
        self.notifications.append((message, receipt_required))
        return "written", "id"

    def _notify_logged(self, *_args):
        return True

    def _audit_agent_log(self, action, *_args, **kwargs):
        self.audits.append((action, kwargs))

    def _persist_unconsumed(self):
        self.persisted += 1

    def _defer_log_allowed(self, _key, _now):
        return True

    def log(self, message):
        self.logs.append(message)

    # --- _wake_or_skip 依赖 ---
    def _select_wake_message(self, *_args):
        return "guard 叫醒：测试"

    def _wake(self, message, _agents, _now):
        self.legacy_wakes.append(message)
        return "prompt"

    def _wake_delivered(self, outcome):
        return outcome == "prompt"

    def _finish_pending_edges(self, *_args):
        pass

    def _drop_pending_keys(self, *_args):
        pass

    def _fresh_edge_keys(self, _ctx):
        return set()

    def _capacity_persist(self, _value):
        pass

    def _idle_change_message(self, _pending):
        return "idle-change-message"

    def _retro_due(self, _running, _handoff):
        return "周复盘到期：feedback 待复盘 1 条"

    def _mark_retro_wake(self):
        self.retro_marked += 1

    def _freshness_note(self):
        return ""

    def _read_idle_state(self):
        return dict(self.idle_state) if self.idle_state else None

    def _write_idle_state(self, buckets, pending_notify, *,
                          idle_quiet_epoch="keep"):
        if idle_quiet_epoch == "keep":
            idle_quiet_epoch = self.idle_state.get("idleQuietEpoch")
        self.idle_state = {"buckets": buckets,
                           "pendingNotify": pending_notify,
                           "idleQuietEpoch": idle_quiet_epoch}
        self.idle_state_writes.append(dict(self.idle_state))

    _idle_change_wake = guard_mod.Guard._idle_change_wake
    _idle_quiet_epoch = guard_mod.Guard._idle_quiet_epoch
    _active_engine_wake = guard_mod.Guard._active_engine_wake
    _main_engine_step = guard_mod.Guard._main_engine_step
    _main_engine_error = guard_mod.Guard._main_engine_error


def run_ctx(**overrides):
    ctx = {"blocked": [], "stuck": [], "approval_due": [], "pending_idle": False,
           "fast_wake": True, "due_edges": [], "display_due_edges": [],
           "finished_seqs": {}, "finished": set(), "pending": [],
           "workers": [], "blocked_since": {}, "edge_facts": None}
    ctx.update(overrides)
    return ctx


class MainEngineTest(unittest.TestCase):
    def _guard(self, tmp, receipts=(), **kwargs) -> FakeGuard:
        return FakeGuard(make_root(tmp), receipts, **kwargs)

    def run_engine(self, fake, message="guard 叫醒：测试", ctx=None,
                   reason="测试"):
        state = {"injected": False}
        outcome = main.process(
            fake, ctx=ctx or run_ctx(), agents=[], message=message,
            reason=reason, now=time.time(), state=state)
        return outcome, state

    def audit(self, fake) -> list[dict]:
        path = fake.crew_dir / "wake-decisions.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_empty_injects_once_and_writes_episode(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(tmp, [receipt("r-1")])
            outcome, state = self.run_engine(fake)
            self.assertEqual(outcome, "prompt")
            self.assertTrue(state["injected"])
            self.assertEqual(len(fake.prompts), 1)
            store = cw.WakeStore(fake.crew_dir / "wake-state.json")
            self.assertEqual(store.get_item(
                cw.state_key(HELM, "receipt:r-1")).phase, "resolved")
            self.assertTrue(fake.unconsumed_woken["receipt|r-1"]["done"])
            audit = [row for row in self.audit(fake) if row.get("engine_owned")]
            self.assertEqual(audit[-1]["channel"], "guard-main")
            self.assertTrue(audit[-1]["event_id"].startswith("episode:"))

    def test_owner_blocks_main_episode(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(tmp, [])
            fake.round_wake_owner = {"event_id": "capacity:x"}
            outcome, _state = self.run_engine(fake)
            self.assertEqual(outcome, "wake-file")
            self.assertEqual(fake.prompts, [])

    def test_same_episode_not_reinjected(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(tmp, [])
            self.run_engine(fake)
            self.run_engine(fake)
            self.assertEqual(len(fake.prompts), 1)

    def test_new_reason_is_new_episode(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(tmp, [])
            self.run_engine(fake, message="m1", reason="r1")
            self.run_engine(fake, message="m2", reason="r2")
            self.assertEqual(len(fake.prompts), 2)

    def test_content_waits_without_inject(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(
                tmp, [], verdicts=[{"verdict": "content", "reason": "draft"}])
            outcome, state = self.run_engine(fake)
            self.assertEqual(outcome, "wake-file")
            self.assertFalse(state["injected"])
            self.assertEqual(fake.prompts, [])
            self.assertTrue(fake.wake_files)

    def test_busy_goes_inbox_without_inject(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(tmp, [], status="working")
            outcome, _state = self.run_engine(fake)
            self.assertEqual(outcome, "wake-file")
            self.assertEqual(fake.prompts, [])
            self.assertTrue(fake.notifications)

    def test_approval_goes_inbox_with_ack(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(tmp, [], approval=True)
            self.run_engine(fake)
            self.assertEqual(fake.prompts, [])
            self.assertTrue(fake.notifications[0][1])

    def test_unknown_rechecks_then_injects(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(
                tmp, [], verdicts=[{"verdict": "unknown", "reason": "degraded"},
                                   {"verdict": "empty", "reason": "ok"}])
            outcome, _state = self.run_engine(fake)
            self.assertEqual(outcome, "prompt")
            self.assertEqual(len(fake.prompts), 1)

    def test_force_after_threshold_injects_with_edge_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(
                tmp, [], verdicts=[{"verdict": "content", "reason": "draft"}])
            store = cw.WakeStore(fake.crew_dir / "wake-state.json")
            # 先跑一轮确定 episode 键，再把它改成 60m+ 前阻塞。
            self.run_engine(fake, message="m")
            key = next(k for k, raw in store.load()["items"].items()
                       if raw.get("scope") == "episode")
            store.apply_patch(key, {
                "phase": "retry", "attempts": 1,
                "first_blocked_at": time.time() - 3700,
                "first_failure_at": time.time() - 3700,
                "next_attempt_at": 0}, now=time.time())
            fake.verdicts = [{"verdict": "content", "reason": "draft"}]
            fake.prompts.clear()
            message = "guard 叫醒：补发完成待核收（1 条）：worker1#7"
            outcome, _state = self.run_engine(fake, message=message)
            self.assertEqual(outcome, "prompt")
            self.assertEqual(fake.prompts[0][0], message)
            self.assertTrue(any(row.get("decision") == "force-inject"
                                for row in self.audit(fake)))

    def test_escalate_at_attempts_max(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(
                tmp, [], verdicts=[{"verdict": "content", "reason": "draft"}])
            store = cw.WakeStore(fake.crew_dir / "wake-state.json")
            self.run_engine(fake, message="m")
            key = next(k for k, raw in store.load()["items"].items()
                       if raw.get("scope") == "episode")
            store.apply_patch(key, {"phase": "retry", "attempts": 3},
                              now=time.time())
            fake.verdicts = [{"verdict": "content", "reason": "draft"}]
            fake.prompts.clear()
            self.run_engine(fake, message="m")
            self.assertEqual(fake.prompts, [])
            self.assertTrue(fake.notifications)

    def test_supersede_old_episode_inherits_first_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(tmp, [])
            store = cw.WakeStore(fake.crew_dir / "wake-state.json")
            old_key = cw.state_key(HELM, "episode:old")
            store.upsert_item(old_key, cw.WakeItem(
                target=HELM, event_id="episode:old", scope="episode",
                phase="retry", attempts=2,
                first_failure_at=T0 - 1000, first_blocked_at=T0 - 1000))
            self.run_engine(fake, message="m")
            self.assertEqual(store.get_item(old_key).phase, "superseded")
            new_key = next(k for k, raw in store.load()["items"].items()
                           if raw.get("scope") == "episode"
                           and raw.get("phase") != "superseded")
            new_item = store.get_item(new_key)
            self.assertEqual(new_item.first_failure_at, T0 - 1000)
            self.assertEqual(new_item.attempts, 0)

    def test_delivered_receipt_stub_excluded(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(tmp, [receipt("r-1")])
            store = cw.WakeStore(fake.crew_dir / "wake-state.json")
            store.upsert_item(cw.state_key(HELM, "receipt:r-1"), cw.WakeItem(
                target=HELM, event_id="receipt:r-1", scope="receipt",
                phase="resolved", delivered_at=T0,
                delivered_outcome="crew-msg"))
            self.run_engine(fake, message="m")
            self.assertTrue(any(row[0] == "wake-receipt-skip"
                                for row in fake.audits))
            self.assertNotIn("receipt|r-1", fake.unconsumed_woken)

    def test_episode_key_formula_matches_content(self):
        expected = content._episode_id(
            {"receipt|r-1"}, "m", {"edge:w|7"}, {"blocked:x"},
            {"approval:helm"})
        self.assertTrue(expected.startswith("episode:"))
        self.assertEqual(
            expected,
            content._episode_id(
                {"receipt|r-1"}, "m", {"edge:w|7"}, {"blocked:x"},
                {"approval:helm"}))

    def test_wiring_engine_owned_skips_legacy_wake(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(tmp, [])
            result = {"woke": False}
            with mock.patch.object(main, "process", return_value="prompt") as proc:
                guard_mod.Guard._wake_or_skip(
                    fake, result, run_ctx(), "测试", [], {
                        "wakeCooldownMinutes": 10,
                        "blockedRepeatMinutes": 30,
                        "pendingHeartbeatMinutes": 10,
                        "wakeDigestMinutes": 0},
                    [], time.time())
            proc.assert_called_once()
            self.assertEqual(fake.legacy_wakes, [])

    def test_engine_exception_no_inject_no_legacy_and_alert(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(tmp, [])
            fake.round_wake_owner = None
            with mock.patch.object(main, "process",
                                   side_effect=RuntimeError("boom")):
                guard_mod.Guard._wake_or_skip(
                    fake, {"woke": False}, run_ctx(), "测试", [], {
                        "wakeCooldownMinutes": 10,
                        "blockedRepeatMinutes": 30,
                        "pendingHeartbeatMinutes": 10,
                        "wakeDigestMinutes": 0},
                    [], time.time())
            self.assertEqual(fake.prompts, [])             # 注入 0
            self.assertEqual(fake.legacy_wakes, [])        # 不回退旧 `_wake`
            self.assertEqual(len(fake.notifications), 1)   # 告警 1
            self.assertTrue(fake.notifications[0][1])      # receipt_required
            self.assertIsNone(fake.round_wake_owner)       # 无 owner 双注入窗口

    def test_active_engine_exception_no_inject_and_alert(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(tmp, [])
            with mock.patch.object(main, "process_active",
                                   side_effect=RuntimeError("boom")):
                result = guard_mod.Guard._active_engine_wake(
                    fake, event_id="idle-quiet:1", reason="idle-quiet",
                    message="m", agents=[], now=time.time())
            self.assertEqual(result["injected"], 0)
            self.assertEqual(fake.prompts, [])
            self.assertEqual(fake.legacy_wakes, [])
            self.assertEqual(len(fake.notifications), 1)
            self.assertTrue(fake.notifications[0][1])


    def test_wiring_injected_exception_does_not_fall_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._guard(tmp, [])

            def boom(*_args, **kwargs):
                kwargs["state"]["injected"] = True
                raise RuntimeError("after inject")

            with mock.patch.object(main, "process", side_effect=boom):
                guard_mod.Guard._wake_or_skip(
                    fake, {"woke": False}, run_ctx(), "测试", [], {
                        "wakeCooldownMinutes": 10,
                        "blockedRepeatMinutes": 30,
                        "pendingHeartbeatMinutes": 10,
                        "wakeDigestMinutes": 0},
                    [], time.time())
            self.assertEqual(fake.legacy_wakes, [])


class ActiveWakeTest(unittest.TestCase):
    def _fake(self, tmp) -> FakeGuard:
        return FakeGuard(make_root(tmp))

    def _run(self, fake, event_id="capacity:hard:['a']",
             reason="capacity-overlimit"):
        return main.process_active(
            fake, event_id=event_id, reason=reason, message="m", agents=[],
            now=time.time(), state={})

    def test_inject_writes_owner_and_resolves(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._fake(tmp)
            result = self._run(fake)
            self.assertEqual(result["injected"], 1)
            self.assertEqual(result["outcome"], "prompt")
            self.assertEqual(fake.round_wake_owner["event_id"],
                             "capacity:hard:['a']")
            store = cw.WakeStore(fake.crew_dir / "wake-state.json")
            self.assertEqual(store.get_item(
                cw.state_key(HELM, "capacity:hard:['a']")).phase,
                "resolved")

    def test_same_event_replay_waits(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._fake(tmp)
            self._run(fake)
            second = self._run(fake)
            self.assertEqual(second["injected"], 0)
            self.assertEqual(len(fake.prompts), 1)

    def test_owner_blocks_other_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._fake(tmp)
            fake.round_wake_owner = {"event_id": "other"}
            result = self._run(fake)
            self.assertEqual(result["injected"], 0)
            self.assertEqual(fake.prompts, [])

    def test_approval_inbox_does_not_write_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._fake(tmp)
            fake.approval = True
            result = self._run(fake)
            self.assertEqual(result["action"], "inbox")
            self.assertIsNone(fake.round_wake_owner)
            self.assertEqual(fake.prompts, [])
            self.assertTrue(fake.notifications)

    def test_busy_inbox_does_not_write_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._fake(tmp)
            fake.status = "working"
            result = self._run(fake)
            self.assertEqual(result["action"], "inbox")
            self.assertIsNone(fake.round_wake_owner)
            self.assertEqual(fake.prompts, [])

    def test_same_reason_new_event_supersedes_old(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._fake(tmp)
            store = cw.WakeStore(fake.crew_dir / "wake-state.json")
            old_key = cw.state_key(HELM, "capacity:old")
            store.upsert_item(old_key, cw.WakeItem(
                target=HELM, event_id="capacity:old", scope="active",
                phase="retry", last_reason="capacity-overlimit"))
            self._run(fake)
            self.assertEqual(store.get_item(old_key).phase, "superseded")
            items = store.load()["items"].values()
            self.assertTrue(any(item.get("superseded_by")
                                == cw.state_key(
                                    HELM, "capacity:hard:['a']")
                                for item in items))

    def test_wiring_capacity_uses_engine(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._fake(tmp)
            with mock.patch.object(
                    main, "process_active",
                    return_value={"outcome": "prompt", "injected": 1}
            ) as proc:
                guard_mod.Guard._capacity_escalate(
                    fake, time.time(), [], {"names": ["a", "b"]},
                    {"hard": 1}, 2)
            proc.assert_called_once()
            self.assertTrue(proc.call_args.kwargs["event_id"].startswith(
                "capacity:hard:"))
            self.assertEqual(fake.legacy_wakes, [])

    def test_wiring_idle_change_uses_engine(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._fake(tmp)
            pending = {"changes": {"paused": ["x"]}, "epoch": 123}
            with mock.patch.object(
                    main, "process_active",
                    return_value={"outcome": "prompt", "injected": 1}) as proc:
                message = guard_mod.Guard._idle_change_wake(
                    fake, [], time.time(), 0, pending)
            self.assertEqual(message, "idle-change-message")
            proc.assert_called_once()
            self.assertEqual(proc.call_args.kwargs["event_id"],
                             "idle-change:123")
            self.assertEqual(fake.legacy_wakes, [])

    def test_wiring_idle_change_epoch_persisted(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._fake(tmp)
            pending = {"changes": {"paused": ["x"]}}
            ctx = run_ctx(idle_wake_cfg=0, idle_quiet=True,
                          pending_notify=pending, buckets={"paused": ["x"]})
            with mock.patch.object(
                    main, "process_active",
                    return_value={"outcome": "prompt", "injected": 1}):
                guard_mod.Guard._idle_change_gate(
                    fake, {"woke": False}, ctx, [],
                    {"wakeCooldownMinutes": 10}, time.time())
            self.assertIn("epoch", pending)
            self.assertTrue(any(
                (write.get("pendingNotify") or {}).get("epoch")
                == pending["epoch"] for write in fake.idle_state_writes))

    def test_wiring_retro_uses_engine(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._fake(tmp)
            result = {"woke": False, "handoff": {"action": "none"}}
            with mock.patch.object(
                    main, "process_active",
                    return_value={"outcome": "prompt", "injected": 1}) as proc:
                guard_mod.Guard._retro_gate(
                    fake, result, run_ctx(running=[]), [], time.time())
            proc.assert_called_once()
            self.assertTrue(proc.call_args.kwargs["event_id"].startswith(
                "retro:"))
            self.assertEqual(fake.legacy_wakes, [])
            self.assertEqual(fake.retro_marked, 1)

    def test_wiring_idle_quiet_uses_engine(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._fake(tmp)
            fake.idle_quiet_rounds = 1
            ctx = run_ctx(idle_wake_cfg=1, pending=[], paused=[],
                          buckets={})
            with mock.patch.object(
                    main, "process_active",
                    return_value={"outcome": "prompt", "injected": 1}) as proc:
                guard_mod.Guard._idle_fallback_gate(
                    fake, {"woke": False}, ctx, [],
                    {"wakeCooldownMinutes": 10}, time.time())
            proc.assert_called_once()
            self.assertTrue(proc.call_args.kwargs["event_id"].startswith(
                "idle-quiet:"))
            self.assertEqual(fake.legacy_wakes, [])
            self.assertEqual(fake.idle_quiet_rounds, 0)


if __name__ == "__main__":
    unittest.main()
