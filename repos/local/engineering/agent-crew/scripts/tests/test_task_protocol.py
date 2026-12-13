#!/usr/bin/env python3
"""W2 任务协议用例：状态机/守卫对账/回执校验/回填（ADR-001 r3 §1-§3）。"""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timezone
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
import crew_protocol as protocol  # noqa: E402

_spec = importlib.util.spec_from_file_location("crew_msg_w2", SCRIPTS / "crew-msg.py")
cm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cm)

T0 = 1_700_000_000.0


def iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def task_event(seq, ident, frm, to, ts, rev, *, source="cli", actor="helm",
               owner="", evidence="", key=None):
    event = {
        "seq": seq, "ts": iso(ts), "kind": "task", "id": ident, "action": to,
        "from": frm, "to": to, "rev": rev, "actor": actor, "source": source,
        "evidence": evidence, "key": key or f"{'task'}:{ident}:{to}:{rev}",
    }
    if owner:
        event["owner"] = owner
    return event


def done_receipt(receipt_id, task, *, ts=T0 + 10, **extra):
    payload = {
        "receipt_id": receipt_id, "task": task, "status": "done",
        "ts": iso(ts), "changed_files": ["a.py"], "evidence": ["unit: x"],
        "work_slot": "builder-1",
    }
    payload.update(extra)
    return payload


class TempGit(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True,
                       capture_output=True)
        self.crew = self.root / ".git" / "crew"
        self.crew.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self._tmp.cleanup()

    def cli(self, *args, check=True):
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "crew-state.py"),
             "--root", str(self.root), *args],
            capture_output=True, text=True)
        if check and proc.returncode != 0:
            self.fail(f"exit {proc.returncode}: {proc.stderr or proc.stdout}")
        return proc


class ReconcileTest(TempGit):
    def run_reconcile(self, events, now, *, signals=None, state=None,
                      receipts=None, notify=False):
        return protocol.reconcile(
            events, receipts or [], now=now, lease_seconds=600,
            signals=signals or {}, guard_state=state or {}, notify=notify)

    def test_dispatched_running_stalled_done_no_accept(self):
        events = [task_event(1, "T1", "ready", "dispatched", T0, 1,
                             actor="builder-1", owner="builder-1")]
        first = self.run_reconcile(events, T0 + 60,
                                   signals={"T1": [T0 + 60]})
        self.assertEqual([e["to"] for e in first["events"]], ["running"])
        self.assertEqual(first["events"][0]["source"], "guard")
        events += first["events"]
        second = self.run_reconcile(events, T0 + 3000,
                                    signals={"T1": [T0 + 60]})
        self.assertEqual([e["to"] for e in second["events"]], ["stalled"])
        events += second["events"]
        again = self.run_reconcile(events, T0 + 3001,
                                   signals={"T1": [T0 + 60]},
                                   state=second["state"])
        self.assertEqual(again["events"], [])
        done = done_receipt("r1", "T1")
        replay = self.run_reconcile(events, T0 + 3002, receipts=[done],
                                    state=second["state"])
        self.assertEqual([e["to"] for e in replay["events"]], ["done_claimed"])
        self.assertEqual(replay["events"][0]["source"], "guard")
        self.assertEqual(replay["events"][0]["evidence"], "r1")
        self.assertNotIn("accepted", [e["to"] for e in replay["events"]])
        events += replay["events"]
        final = self.run_reconcile(events, T0 + 3003, receipts=[done],
                                   state=replay["state"])
        self.assertEqual(final["events"], [])

    def test_no_signal_uses_two_ttl(self):
        events = [task_event(1, "T2", "ready", "dispatched", T0, 1,
                             actor="builder-1", owner="builder-1")]
        before = self.run_reconcile(events, T0 + 600)
        self.assertEqual(before["events"], [])
        after = self.run_reconcile(events, T0 + 1201)
        self.assertEqual([e["to"] for e in after["events"]], ["stalled"])

    def test_blocked_pauses_lease(self):
        events = [task_event(1, "T3", "ready", "dispatched", T0, 1,
                             owner="builder-1"),
                  task_event(2, "T3", "dispatched", "running", T0 + 1, 2,
                             owner="builder-1"),
                  task_event(3, "T3", "running", "blocked", T0 + 2, 3,
                             owner="builder-1")]
        out = self.run_reconcile(events, T0 + 10_000)
        self.assertEqual(out["events"], [])

    def test_notify_only_reports_never_accepted(self):
        events = [task_event(1, "T4", "ready", "dispatched", T0, 1,
                             owner="builder-1"),
                  task_event(2, "T4", "dispatched", "running", T0 + 1, 2,
                             owner="builder-1", evidence="heartbeat"),
                  task_event(3, "T4", "running", "stalled", T0 + 1000, 3,
                             owner="builder-1")]
        out = self.run_reconcile(events, T0 + 1000 + 3600, notify=True,
                                 state={"T4": {"stalled_at": iso(T0 + 1000),
                                               "wakes": 0, "escalated": False}})
        self.assertTrue(out["notify"])
        self.assertNotIn("accepted", [e["to"] for e in out["events"]])


class ValidateTest(TempGit):
    def append(self, event):
        self.assertTrue(protocol.append_event(self.crew, event))

    def test_heartbeat_valid_and_invalid(self):
        self.append({"ts": iso(T0), "kind": "heartbeat", "id": "T1",
                     "action": "heartbeat", "from": "", "to": "",
                     "key": "heartbeat:T1:1", "rev": 1, "actor": "builder-1",
                     "source": "guard", "evidence": ""})
        ok = self.cli("validate")
        self.assertIn("ok:", ok.stdout)
        bad = dict(ts=iso(T0), kind="heartbeat", id="T1", action="heartbeat",
                   **{"from": "running", "to": "running"},
                   key="heartbeat:T1:bad", rev=2, actor="x", source="guard",
                   evidence="")
        with open(self.crew / "events.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(bad) + "\n")
        self.assertEqual(self.cli("validate", check=False).returncode, 3)

    def test_duplicate_done_same_cycle_and_rejected_rework(self):
        self.append(task_event(1, "T1", "backlog", "ready", T0, 1,
                               actor="helm"))
        self.append(task_event(2, "T1", "ready", "dispatched", T0, 2,
                               actor="builder-1", owner="builder-1"))
        self.append(task_event(3, "T1", "dispatched", "running", T0, 3,
                               actor="builder-1", owner="builder-1"))
        self.append(task_event(4, "T1", "running", "done_claimed", T0, 4,
                               actor="builder-1", owner="builder-1",
                               evidence="r1"))
        self.append(task_event(5, "T1", "done_claimed", "done_claimed", T0 + 1,
                               5, actor="builder-1", owner="builder-1",
                               evidence="r1"))
        self.assertEqual(self.cli("validate", check=False).returncode, 3)
        # 返工周期：rejected -> running 后允许同一 receipt 再次 done_claimed。
        self.append(task_event(6, "T1", "done_claimed", "rejected", T0 + 2, 6,
                               actor="helm", owner="builder-1", evidence="fail"))
        self.append(task_event(7, "T1", "rejected", "running", T0 + 3, 7,
                               actor="builder-1", owner="builder-1"))
        self.append(task_event(8, "T1", "running", "done_claimed", T0 + 4, 8,
                               actor="builder-1", owner="builder-1",
                               evidence="r1"))
        # 第一周期的重复仍在，清洗后再验证返工放行。
        events = protocol.read_events(self.crew)
        events = [ev for ev in events if ev["key"] != "task:T1:done_claimed:5"]
        for index, ev in enumerate(events, 1):
            ev["seq"] = index
        protocol.crew_util.atomic_write_text(
            self.crew / "events.jsonl",
            "".join(json.dumps(ev, ensure_ascii=False) + "\n" for ev in events))
        self.assertIn("ok:", self.cli("validate").stdout)

    def test_guard_replay_missing_audit(self):
        self.append(task_event(1, "T1", "backlog", "ready", T0, 1, actor="helm"))
        self.append(task_event(2, "T1", "ready", "dispatched", T0, 2,
                               actor="builder-1", owner="builder-1"))
        self.append(task_event(3, "T1", "dispatched", "running", T0, 3,
                               actor="builder-1", owner="builder-1"))
        self.append(task_event(4, "T1", "running", "done_claimed", T0, 4,
                               actor="", owner="builder-1", source="guard",
                               evidence="r1"))
        self.assertEqual(self.cli("validate", check=False).returncode, 3)


class BackfillTest(TempGit):
    def add_receipt(self, payload):
        folder = self.crew / "inbox"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{payload['receipt_id']}.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def test_dry_run_and_apply_idempotent(self):
        self.add_receipt(done_receipt("r1", "T1"))
        self.add_receipt(done_receipt("r2", "T1-r2"))
        self.add_receipt(done_receipt(
            "r3", "release-9-case", kind="ops", changed_files=[],
            evidence=["real-run: cmd"]))
        self.add_receipt(done_receipt(
            "r4", "临时任务", kind="review", changed_files=[],
            evidence=["review: 报告"]))
        self.add_receipt(done_receipt(
            "r5", "T2", kind="work", changed_files=[], evidence=["note"]))
        self.add_receipt(done_receipt(
            "r6", "", changed_files=[], evidence=["x"]))
        dry = json.loads(self.cli("backfill", "--dry-run", "--json").stdout)
        self.assertEqual(dry["done_receipts"], 5)
        self.assertEqual(dry["unclassified"], 1)
        self.assertEqual(dry["would_backfill"], 3)
        self.assertEqual(dry["classified"]["done_fail"], 1)
        self.assertFalse((self.crew / "events.jsonl").exists())
        applied = json.loads(self.cli("backfill", "--apply", "--json").stdout)
        self.assertEqual(applied["appended"], 3)
        again = json.loads(self.cli("backfill", "--apply", "--json").stdout)
        self.assertEqual(again["appended"], 0)
        events = protocol.read_events(self.crew)
        self.assertEqual({ev["source"] for ev in events}, {"backfill"})
        self.assertEqual({ev["to"] for ev in events}, {"done_claimed"})
        aliases = protocol.load_aliases(self.crew)
        self.assertEqual(aliases.get("T1"), "r2")
        self.assertTrue((self.crew / "protocol-start.json").is_file())


class MessageProtocolTest(TempGit):
    def test_warn_in_both_modes_and_review_phase(self):
        (self.root / ".planning").mkdir()
        config = self.root / ".planning" / "orchestration.json"
        config.write_text(json.dumps({"taskProtocol": "off"}), encoding="utf-8")
        receipt = {"task": "T9", "status": "done", "kind": "work",
                   "changed_files": [], "evidence": ["note"], "ts": iso(T0)}
        err = io.StringIO()
        with redirect_stderr(err):
            cm._apply_task_protocol(receipt, self.crew, self.root)
        self.assertIn("warning:", err.getvalue())
        config.write_text(json.dumps({"taskProtocol": "on"}), encoding="utf-8")
        err_on = io.StringIO()
        with redirect_stderr(err_on):
            cm._apply_task_protocol(dict(receipt), self.crew, self.root)
        self.assertIn("warning:", err_on.getvalue())
        self.assertNotIn("CrewMsgError", err_on.getvalue())
        # review phase 推导：已有 1 条 review done -> R2
        folder = self.crew / "inbox"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "old.json").write_text(json.dumps({
            "receipt_id": "old", "task": "T8", "status": "done",
            "kind": "review", "evidence": ["review: x"], "phase": "R1",
            "ts": iso(T0)}), encoding="utf-8")
        config.write_text(json.dumps({"taskProtocol": "off"}), encoding="utf-8")
        review = {"task": "T8", "status": "done", "kind": "review",
                  "evidence": ["review: x"], "ts": iso(T0 + 1)}
        with redirect_stderr(io.StringIO()):
            cm._apply_task_protocol(review, self.crew, self.root)
        self.assertEqual(review["phase"], "R2")

    def test_mode_defaults_on_and_lease_clamped(self):
        (self.root / ".planning").mkdir()
        config = self.root / ".planning" / "orchestration.json"
        config.write_text("{}", encoding="utf-8")
        self.assertEqual(protocol.protocol_mode(self.root), "on")
        config.write_text(json.dumps({"taskLeaseMinutes": 999}), encoding="utf-8")
        self.assertEqual(protocol.lease_minutes(self.root), 60)



class ProtocolInvariantTest(TempGit):
    """三条不变量 + 6 个故障场景（Captain 硬门槛，全过才定版）。"""

    def run_reconcile(self, events, now, *, signals=None, state=None,
                      receipts=None, notify=False):
        return protocol.reconcile(
            events, receipts or [], now=now, lease_seconds=600,
            signals=signals or {}, guard_state=state or {}, notify=notify)

    def dispatched(self, ident, *, owner="builder-1"):
        return [task_event(1, ident, "ready", "dispatched", T0, 1,
                           actor=owner, owner=owner)]

    def test_inv1_no_owner_done_never_claims(self):
        # 不变量1：无 owner 的 done 回执任何路径不得产生 done_claimed
        events = [task_event(1, "T1", "ready", "dispatched", T0, 1)]
        out = self.run_reconcile(events, T0 + 10,
                                 receipts=[done_receipt("r1", "T1", work_slot="")])
        tos = [e["to"] for e in out["events"]]
        self.assertNotIn("done_claimed", tos)
        self.assertNotIn("accepted", tos)
        self.assertNotIn("rejected", tos)

    def test_scene_receipt_without_event(self):
        # 场景2：发回执但不改状态 -> 凭回执重放 done_claimed
        out = self.run_reconcile(self.dispatched("T2"), T0 + 10,
                                 receipts=[done_receipt("r2", "T2")])
        self.assertEqual([e["to"] for e in out["events"]], ["done_claimed"])
        self.assertNotIn("accepted", [e["to"] for e in out["events"]])

    def test_scene_out_of_order_done_before_running(self):
        # 场景5：乱序（done 先于 running）仍凭回执补 done_claimed
        out = self.run_reconcile(self.dispatched("T3"), T0 + 10,
                                 receipts=[done_receipt("r3", "T3")])
        self.assertEqual([e["to"] for e in out["events"]], ["done_claimed"])

    def test_scene_duplicate_done_single_migration(self):
        # 场景4 + 不变量2：同一完成周期只迁移一次
        r = done_receipt("r4", "T4")
        events = self.dispatched("T4")
        first = self.run_reconcile(events, T0 + 10, receipts=[r])
        self.assertEqual([e["to"] for e in first["events"]], ["done_claimed"])
        events += first["events"]
        second = self.run_reconcile(events, T0 + 11, receipts=[r])
        self.assertEqual(second["events"], [])

    def test_scene_dead_worker_stalls_no_accept(self):
        # 场景1/3：完成不发事件 / 心跳断 -> 2×TTL stalled，不写 accepted
        out = self.run_reconcile(self.dispatched("T5"), T0 + 1201)
        self.assertEqual([e["to"] for e in out["events"]], ["stalled"])
        self.assertNotIn("accepted", [e["to"] for e in out["events"]])

    def test_scene_done_without_evidence_no_accept(self):
        # 场景6：pane done 但证据缺失 -> 任何路径不写 accepted
        out = self.run_reconcile(self.dispatched("T6"), T0 + 10,
                                 receipts=[done_receipt("r6", "T6", evidence=[])])
        self.assertNotIn("accepted", [e["to"] for e in out["events"]])

    def test_inv3_replay_rebuild_and_idempotent_append(self):
        # 不变量3：事件可重建；重复事件无副作用
        ev = task_event(1, "T7", "ready", "dispatched", T0, 1, owner="builder-1")
        self.assertTrue(protocol.append_event(self.crew, ev))
        self.assertFalse(protocol.append_event(self.crew, ev))
        events = protocol.read_events(self.crew)
        self.assertEqual(protocol.derive_state(events), protocol.derive_state(events))

if __name__ == "__main__":
    unittest.main()
