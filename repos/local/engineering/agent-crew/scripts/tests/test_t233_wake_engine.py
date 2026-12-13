#!/usr/bin/env python3
"""T233 M0：统一唤醒决策引擎纯函数与状态仓（不接线）。

覆盖设计 `.planning/t233-unified-wake/design.md` §7.3 共用断言 1–13：
1 force 可达；2 force 正文含全部边沿；3 去重不抑制新事件；4 attempts/clear 升级；
5 审批恒 X+ack；6 lease/CAS；7 损坏恢复；8 T232 三次失败升级与 60m force；
9 raamgate 复核/退避；10 跨重启；11 ack_stale 可见；12 所有权与通道矩阵；
13 superseded 收口。另验：import 无副作用、agent_status=done 非硬门、receipt-done。
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location(
    "crew_wake_t233", SCRIPTS / "crew_wake.py")
cw = importlib.util.module_from_spec(_SPEC)
sys.modules["crew_wake_t233"] = cw
_SPEC.loader.exec_module(cw)

T0 = 1_700_000_000.0


def decide(**overrides):
    base = {
        "target": "helm", "reason": "test", "channel": "guard-main",
        "event_id": "ev-1", "verdict": {"state": "empty"}, "now": T0,
    }
    base.update(overrides)
    return cw.decide_wake(**base)


class Assertion1To5Test(unittest.TestCase):
    def test_assert1_force_reachable_for_blocked_verdicts(self):
        for state in ("content", "unknown", "degraded"):
            pending = cw.PendingView(first_blocked_at=T0 - 7200,
                                     first_failure_at=T0 - 7200)
            decision = decide(pending=pending, verdict={"state": state})
            self.assertEqual(decision.action, "force-inject", state)
            self.assertTrue(decision.force)
            self.assertTrue(decision.audit["age_s"] >= 7200)
            if decision.next_at is not None:
                self.assertLessEqual(decision.next_at, T0)

    def test_assert2_force_carries_every_due_edge(self):
        edges = (cw.EdgeRef("edge:w1|3", "w1 完成 #3"),
                 cw.EdgeRef("edge:w2|1", "w2 完成 #1"))
        pending = cw.PendingView(first_blocked_at=T0 - 7200, edges=edges)
        decision = decide(pending=pending, verdict={"state": "unknown"})
        self.assertEqual(decision.action, "force-inject")
        self.assertTrue(decision.include_edges)
        self.assertEqual({ref.key for ref in decision.edge_refs},
                         {"edge:w1|3", "edge:w2|1"})
        self.assertEqual({ref.summary for ref in decision.edge_refs},
                         {"w1 完成 #3", "w2 完成 #1"})

    def test_assert3_resolved_old_event_does_not_suppress_new(self):
        old = cw.PendingView(phase="resolved", delivered_at=T0 - 10)
        self.assertEqual(decide(pending=old).action, "wait-retry")
        self.assertEqual(decide(pending=None, event_id="ev-new").action, "inject")

    def test_assert4_escalates_on_attempts_and_clear_failures(self):
        pending = cw.PendingView(attempts=2, first_failure_at=T0 - 100,
                                 first_blocked_at=T0 - 100)
        decision = decide(pending=pending, verdict={"state": "content"})
        self.assertEqual(decision.action, "escalate")
        self.assertTrue(decision.ack_required)
        self.assertTrue(decision.notify_captain)
        self.assertIsNotNone(decision.next_at)  # 保留并按 force 窗口重试
        self.assertEqual(decision.item_patch["attempts"], 3)
        self.assertEqual(decision.item_patch["phase"], "escalated")
        self.assertEqual(decision.audit["attempts"], 3)

        pending = cw.PendingView(clear_failures=1, first_failure_at=T0 - 10,
                                 first_blocked_at=T0 - 10)
        decision = decide(pending=pending,
                          verdict={"state": "unknown", "rechecked": True})
        self.assertEqual(decision.action, "escalate")
        self.assertTrue(decision.ack_required)

    def test_assert5_approval_always_inbox_with_ack_and_never_force(self):
        pending = cw.PendingView(first_blocked_at=T0 - 7200)
        decision = decide(pending=pending, approval_open=True,
                          verdict={"state": "empty"})
        self.assertEqual(decision.action, "inbox")
        self.assertTrue(decision.ack_required)
        self.assertFalse(decision.force)
        self.assertEqual(decision.reason_code, "approval-open")


class Assertion6To10Test(unittest.TestCase):
    def _store(self, tmp: str, *, clock=lambda: T0, **kwargs):
        return cw.WakeStore(Path(tmp) / "wake-state.json", clock=clock, **kwargs)

    def test_assert6_single_lease_and_epoch_cas(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = self._store(tmp)
            second = cw.WakeStore(Path(tmp) / "wake-state.json",
                                  clock=lambda: T0 + 200)
            key = cw.state_key("helm", "ev-lease")
            lease_a = first.acquire(key, "a", target="helm",
                                    event_id="ev-lease", now=T0)
            self.assertIsNotNone(lease_a)
            self.assertIsNone(second.acquire(key, "b", target="helm",
                                             event_id="ev-lease", now=T0 + 1))

            lease_b = second.acquire(key, "b", target="helm",
                                     event_id="ev-lease", now=T0 + 200)
            self.assertIsNotNone(lease_b)
            self.assertEqual(lease_b.epoch, lease_a.epoch + 1)
            self.assertFalse(first.settle(key, lease_a, "delivered",
                                          now=T0 + 201))
            self.assertTrue(second.settle(key, lease_b, "delivered",
                                          now=T0 + 202))
            audit = (Path(tmp) / "wake-decisions.jsonl").read_text("utf-8")
            self.assertIn("wake-lease-lost", audit)

    def test_assert7_corruption_recovers_from_bak_or_rebuild(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wake-state.json"
            store = cw.WakeStore(path, clock=lambda: T0)
            key = cw.state_key("helm", "ev-crash")
            store.upsert_item(key, cw.WakeItem(target="helm", event_id="ev-crash",
                                               phase="retry", attempts=2))
            store.save(store.load())  # 生成 .bak

            path.write_text("{", encoding="utf-8")
            recovery_store = cw.WakeStore(path, clock=lambda: T0 + 5)
            recovered = recovery_store.load()
            self.assertIn(key, recovered["items"])
            self.assertEqual(recovery_store.recovery["source"], "bak")

            path.write_text("{", encoding="utf-8")
            path.with_name(path.name + ".bak").write_text("{", encoding="utf-8")
            rebuilt_key = cw.state_key("helm", "ev-rebuilt")
            rebuilt = {"version": 2, "items": {rebuilt_key: cw.WakeItem(
                target="helm", event_id="ev-rebuilt", phase="pending").to_dict()},
                "meta": {}}
            store3 = cw.WakeStore(path, clock=lambda: T0 + 10,
                                  rebuild=lambda: rebuilt)
            state = store3.load()
            self.assertIn(rebuilt_key, state["items"])
            self.assertEqual(store3.recovery["source"], "rebuild")
            self.assertTrue(list(Path(tmp).glob("wake-state.corrupt.*.json")))

    def test_assert8_t232_three_failures_escalate_and_force_resolves(self):
        edges = (cw.EdgeRef("edge:w1|3", "w1 完成 #3"),)
        pending = cw.PendingView(attempts=2, first_failure_at=T0 - 100,
                                 first_blocked_at=T0 - 100, edges=edges)
        decision = decide(channel="edge", pending=pending,
                          verdict={"state": "content"})
        self.assertEqual(decision.action, "escalate")
        self.assertTrue(decision.ack_required)
        self.assertTrue(decision.include_edges)
        self.assertEqual([ref.key for ref in decision.edge_refs],
                         ["edge:w1|3"])

        with tempfile.TemporaryDirectory() as tmp:
            store = cw.WakeStore(Path(tmp) / "wake-state.json",
                                 clock=lambda: T0)
            key = cw.state_key("helm", "ev-t232")
            store.upsert_item(key, cw.WakeItem(
                target="helm", event_id="ev-t232", phase="retry", attempts=2,
                first_failure_at=T0 - 3600, first_blocked_at=T0 - 3600))
            forced = decide(channel="edge",
                            pending=store.pending_view(key))
            self.assertEqual(forced.action, "force-inject")
            lease = store.acquire(key, "guard", target="helm",
                                  event_id="ev-t232", now=T0)
            self.assertTrue(store.settle(key, lease, "delivered",
                                         channel="edge", now=T0 + 1))
            self.assertEqual(store.get_item(key).phase, "resolved")

    def test_assert9_raamgate_recheck_then_inject_or_short_backoff(self):
        pending = cw.PendingView(first_blocked_at=T0 - 10)
        recheck = decide(pending=pending, verdict={"state": "unknown"},
                         web_client=True)
        self.assertEqual(recheck.action, "recheck-clear")

        failed = decide(pending=pending, web_client=True,
                        verdict={"state": "unknown", "rechecked": True})
        self.assertEqual(failed.action, "wait-retry")
        delta = failed.next_at - T0
        self.assertGreaterEqual(delta, 300)
        self.assertLessEqual(delta, 600)
        self.assertFalse(failed.notify_captain)
        self.assertFalse(failed.ack_required)

        self.assertEqual(decide(pending=pending, web_client=True,
                                verdict={"state": "empty"}).action, "inject")
        self.assertEqual(decide(pending=pending, web_client=True,
                                verdict={"state": "content"}).action,
                         "recheck-clear")

    def test_assert10_cross_restart_state_and_expired_lease_takeover(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wake-state.json"
            key = cw.state_key("helm", "ev-restart")
            item = cw.WakeItem(
                target="helm", event_id="ev-restart", phase="retry",
                attempts=3, clear_failures=1,
                first_failure_at=T0 - 500, first_blocked_at=T0 - 900,
                next_attempt_at=T0 + 60, covered_seq=7,
                lease={"owner": "old", "expires_at": T0 + 120, "epoch": 3})
            cw.WakeStore(path, clock=lambda: T0).upsert_item(key, item)

            store = cw.WakeStore(path, clock=lambda: T0 + 121)
            restored = store.get_item(key)
            self.assertEqual(restored.attempts, 3)
            self.assertEqual(restored.clear_failures, 1)
            self.assertEqual(restored.first_failure_at, T0 - 500)
            self.assertEqual(restored.first_blocked_at, T0 - 900)
            self.assertEqual(restored.next_attempt_at, T0 + 60)
            self.assertEqual(restored.covered_seq, 7)

            lease = store.acquire(key, "new", target="helm",
                                  event_id="ev-restart", now=T0 + 121)
            self.assertIsNotNone(lease)
            self.assertEqual(lease.epoch, 4)
            self.assertEqual(store.get_item(key).lease["owner"], "new")


class Assertion11To13AndMatrixTest(unittest.TestCase):
    def test_assert11_ack_stale_visible_and_exits(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wake-state.json"
            store = cw.WakeStore(path, clock=lambda: T0)
            key = cw.state_key("helm", "ev-ack")
            store.upsert_item(key, cw.WakeItem(
                target="helm", event_id="ev-ack", phase="escalated",
                ack_required=True, escalated_at=T0, notified_at=T0))

            self.assertIn(key, [row["key"] for row in store.pending_acks()])
            self.assertIsNone(store.ack_reminder(key, now=T0 + 1799))
            self.assertEqual(store.ack_reminder(key, now=T0 + 1800), "resend")
            self.assertEqual(store.ack_reminder(key, now=T0 + 3600), "resend")
            self.assertEqual(store.ack_reminder(key, now=T0 + 5400),
                             "ack_stale")
            self.assertEqual(store.get_item(key).phase, "ack_stale")
            self.assertIn(key, [row["key"] for row in store.pending_acks()])

            view = store.pending_view(key)
            self.assertEqual(decide(pending=view).action, "inject")
            self.assertTrue(store.acknowledge(key, "captain", now=T0 + 5401))
            self.assertEqual(store.get_item(key).phase, "acknowledged")

    def test_assert12_ownership_and_transport_policies(self):
        self.assertEqual(cw.policy_for("stall-reinject").busy_inject, "allow")
        self.assertEqual(cw.policy_for("night-guard").done_inject, "allow")
        for channel in ("opencode-queue", "notification", "sendmessage"):
            self.assertFalse(cw.policy_for(channel).inject_allowed)
            decision = decide(channel=channel)
            self.assertEqual(decision.action, "inbox")
            self.assertFalse(decision.force)

        working = decide(channel="stall-reinject", agent_status="working")
        self.assertEqual(working.action, "inject")
        blocked = decide(channel="stall-reinject", agent_status="blocked")
        self.assertEqual(blocked.action, "inbox")

    def test_assert13_supersede_stops_old_and_inherits_timers_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wake-state.json"
            store = cw.WakeStore(path, clock=lambda: T0)
            old_key = cw.state_key("helm", "ep-old")
            new_key = cw.state_key("helm", "ep-new")
            store.upsert_item(old_key, cw.WakeItem(
                target="helm", event_id="ep-old", scope="episode",
                phase="escalated", attempts=3, clear_failures=1,
                first_failure_at=T0 - 500, first_blocked_at=T0 - 700,
                ack_required=True, ack_at=T0 - 100, notified_at=T0 - 200,
                escalated_at=T0 - 300))
            store.upsert_item(cw.state_key("helm", "ep-ack"), cw.WakeItem(
                target="helm", event_id="ep-ack", scope="episode",
                phase="acknowledged", attempts=1, first_failure_at=T0 - 900,
                first_blocked_at=T0 - 1000, ack_required=True,
                ack_at=T0 - 50))

            inherited = store.supersede("helm", new_key, new_event_id="ep-new",
                                        now=T0)
            self.assertEqual(inherited["first_failure_at"], T0 - 900)
            self.assertEqual(inherited["first_blocked_at"], T0 - 1000)
            self.assertEqual(inherited["inherited_attempts"], 3)

            old = store.get_item(old_key)
            self.assertEqual(old.phase, "superseded")
            self.assertEqual(old.superseded_by, new_key)
            self.assertEqual(old.ack_at, T0 - 100)  # ack 审计保留
            new = store.get_item(new_key)
            self.assertEqual(new.phase, "pending")
            self.assertEqual(new.attempts, 0)
            self.assertEqual(new.first_failure_at, T0 - 900)
            self.assertEqual(new.first_blocked_at, T0 - 1000)
            self.assertEqual(new.inherited_attempts, 3)
            self.assertFalse(new.ack_required)
            self.assertEqual(new.notified_at, 0)

            self.assertEqual(decide(pending=cw.PendingView.from_item(old)).action,
                             "wait-retry")
            self.assertEqual(decide(pending=cw.PendingView.from_item(new)).action,
                             "inject")

    def test_import_has_no_side_effects(self):
        code = (
            "import importlib.util, os, sys, threading;"
            f"spec=importlib.util.spec_from_file_location('probe', {str(SCRIPTS / 'crew_wake.py')!r});"
            "mod=importlib.util.module_from_spec(spec);"
            "sys.modules['probe']=mod;spec.loader.exec_module(mod);"
            "assert threading.active_count()==1, threading.active_count();"
            "assert os.listdir('.')==[], os.listdir('.')"
        )
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([sys.executable, "-I", "-c", code], cwd=tmp,
                           check=True, capture_output=True, text=True)

    def test_done_status_and_receipt_done_semantics(self):
        self.assertEqual(decide(agent_status="done").action, "inject")
        cfg = cw.WakeConfig(helm_targets=("helm",))
        non_helm = decide(target="worker", receipt_status="done", cfg=cfg)
        self.assertEqual(non_helm.action, "inbox")
        self.assertFalse(non_helm.ack_required)
        helm = decide(target="helm", receipt_status="done", cfg=cfg)
        self.assertEqual(helm.action, "inject")

    def test_busy_age_escalates_without_force(self):
        pending = cw.PendingView(first_blocked_at=T0 - 3600,
                                 first_failure_at=T0 - 3600)
        decision = decide(agent_status="working", pending=pending)
        self.assertEqual(decision.action, "escalate")
        self.assertTrue(decision.ack_required)
        self.assertFalse(decision.force)


class M0ReworkTest(unittest.TestCase):
    """评审 P1-1/P2-2/P2-1 返工用例。"""

    def test_p1_verdict_key_empty_real_shape_injects(self):
        self.assertEqual(decide(verdict={"verdict": "empty"}).action, "inject")

    def test_p1_verdict_key_content_real_shape_waits(self):
        self.assertEqual(decide(verdict={"verdict": "content"}).action,
                         "wait-retry")

    def test_p1_verdict_key_degraded_real_shape_rechecks(self):
        self.assertEqual(decide(verdict={"verdict": "degraded"}).action,
                         "recheck-clear")

    def test_p1_verdict_key_unknown_rechecked_short_backoff(self):
        failed = decide(verdict={"verdict": "unknown", "rechecked": True})
        self.assertEqual(failed.action, "wait-retry")
        self.assertGreaterEqual(failed.next_at - T0, 300)
        self.assertLessEqual(failed.next_at - T0, 600)

    def test_p1_legacy_state_key_still_compatible(self):
        self.assertEqual(decide(verdict={"state": "content"}).action,
                         "wait-retry")

    def test_p2_2_blocked_and_captain_inbox_require_ack(self):
        blocked = decide(agent_status="working", receipt_status="blocked")
        self.assertEqual(blocked.action, "inbox")
        self.assertTrue(blocked.ack_required)
        self.assertTrue(blocked.item_patch["ack_required"])
        captain = decide(agent_status="working", receipt_status="captain")
        self.assertEqual(captain.action, "inbox")
        self.assertTrue(captain.ack_required)

        # done 回执为通知型 inbox，不强制 ack（§3.2 done 语义）。
        done = decide(target="worker", receipt_status="done",
                      cfg=cw.WakeConfig(helm_targets=("helm",)))
        self.assertEqual(done.action, "inbox")
        self.assertFalse(done.ack_required)

    def test_p2_1_acked_retry_suppresses_repeat_notification(self):
        pending = cw.PendingView(
            phase="acknowledged", attempts=2, ack_at=T0 - 100,
            ack_required=True, first_failure_at=T0 - 100,
            first_blocked_at=T0 - 100)
        decision = decide(pending=pending, verdict={"verdict": "content"})
        self.assertEqual(decision.action, "wait-retry")
        self.assertEqual(decision.reason_code, "ack-wait-delivery")
        self.assertFalse(decision.notify_captain)
        self.assertTrue(decision.ack_required)
        self.assertEqual(decision.item_patch["phase"], "acknowledged")
        self.assertIsNotNone(decision.next_at)


class UnconsumedContentRetryTest(unittest.TestCase):
    """2.2.94/T209：unconsumed content defer 下一轮重试、不累计、不升级。"""

    def test_content_retries_next_round_without_attempts(self):
        pending = cw.PendingView(attempts=2, first_blocked_at=T0 - 60)
        decision = decide(channel="unconsumed", pending=pending,
                          verdict={"verdict": "content"})
        self.assertEqual(decision.action, "wait-retry")
        self.assertEqual(decision.reason_code, "verdict-content")
        self.assertEqual(decision.next_at, T0)
        self.assertFalse(decision.notify_captain)
        self.assertNotIn("attempts", decision.item_patch)
        self.assertEqual(decision.item_patch["phase"], "deferred")

    def test_three_rounds_stay_wait_and_keep_attempts(self):
        pending = cw.PendingView(attempts=2, first_blocked_at=T0 - 60)
        for _ in range(3):
            decision = decide(channel="unconsumed", pending=pending,
                              verdict={"verdict": "content"})
            self.assertEqual(decision.action, "wait-retry")
            self.assertNotIn("attempts", decision.item_patch)

    def test_force_boundary_still_applies(self):
        at_limit = decide(channel="unconsumed",
                          pending=cw.PendingView(first_blocked_at=T0 - 3600),
                          verdict={"verdict": "content"})
        self.assertEqual(at_limit.action, "force-inject")
        before = decide(channel="unconsumed",
                        pending=cw.PendingView(first_blocked_at=T0 - 3599),
                        verdict={"verdict": "content"})
        self.assertEqual(before.action, "wait-retry")

    def test_guard_main_content_keeps_backoff(self):
        decision = decide(channel="guard-main", pending=cw.PendingView(),
                          verdict={"verdict": "content"})
        self.assertEqual(decision.action, "wait-retry")
        self.assertGreaterEqual(decision.next_at - T0, 60)


if __name__ == "__main__":
    unittest.main()
