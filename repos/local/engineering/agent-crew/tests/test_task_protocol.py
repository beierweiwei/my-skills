#!/usr/bin/env python3
"""统一任务域模型测试（2.2.98）：五状态/权限/依赖终态/环路/排序/迁移/证据。"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
import _support  # noqa: E402

protocol = _support.compat_module("crew_protocol.py")

T0 = 1_700_000_000.0


def iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def task_event(seq, ident, frm, to, ts, rev, *, source="cli", actor="helm-1",
               owner="", evidence="", depends_on=None, reason="", verdict="",
               type_="", key=None):
    event = {
        "seq": seq, "ts": iso(ts), "kind": "task", "id": ident, "action": to,
        "from": frm, "to": to, "rev": rev, "actor": actor, "source": source,
        "evidence": evidence, "key": key or f"task:{ident}:{to}:{rev}",
    }
    if owner:
        event["owner"] = owner
    if depends_on is not None:
        event["depends_on"] = depends_on
    if reason:
        event["reason"] = reason
    if verdict:
        event["verdict"] = verdict
    if type_:
        event["type"] = type_
    return event


class TempGit(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True,
                       capture_output=True)
        self.crew = self.root / ".crew" / "runtime"
        self.crew.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self._tmp.cleanup()

    def cli(self, *args, check=True):
        proc = subprocess.run(
            [*_support.script_argv(SCRIPTS / "crew-state.py"),
             "--root", str(self.root), *args],
            capture_output=True, text=True)
        if check and proc.returncode != 0:
            self.fail(f"exit {proc.returncode}: {proc.stderr or proc.stdout}")
        return proc

    def transition(self, ident, to, rev, *, actor="helm-1", check=True, **opts):
        args = ["transition", "task", ident, to, "--revision", str(rev),
                "--actor", actor]
        for name, value in opts.items():
            flag = "--" + name.rstrip("_").replace("_", "-")
            if value is True:
                args.append(flag)
            elif value not in (None, "", []):
                if isinstance(value, list):
                    for item in value:
                        args.extend([flag, str(item)])
                else:
                    args.extend([flag, str(value)])
        return self.cli(*args, check=check)


class PermissionTest(TempGit):
    def setUp(self):
        super().setUp()
        self.transition("T1", "ready", 1, actor="helm-1", owner="builder-1",
                        title="impl")
        self.transition("T1", "running", 2, actor="builder-1",
                        owner="builder-1", slot="builder-1")

    def test_owner_only_done_and_guard_forbidden(self):
        # 非 owner 不得 done
        denied = self.transition("T1", "done", 3, actor="other-1",
                                 evidence="cmd:ok", check=False)
        self.assertNotEqual(denied.returncode, 0)
        # guard 永不写 done
        guard = self.transition("T1", "done", 3, actor="builder-1",
                                evidence="cmd:ok", source="guard", check=False)
        self.assertNotEqual(guard.returncode, 0)
        # owner 带证据可以 done
        ok = self.transition("T1", "done", 3, actor="builder-1",
                             evidence="cmd:ok")
        self.assertIn("running -> done", ok.stdout)

    def test_done_requires_evidence(self):
        out = self.transition("T1", "done", 3, actor="builder-1", check=False)
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("evidence", out.stderr)

    def test_helm_proxy_done_needs_receipt(self):
        out = self.transition("T1", "done", 3, actor="helm-1",
                              source="helm", check=False)
        self.assertNotEqual(out.returncode, 0)
        ok = self.transition("T1", "done", 3, actor="helm-1", source="helm",
                             evidence="receipt-1")
        self.assertIn("running -> done", ok.stdout)

    def test_verification_owner_differs(self):
        self.transition("V1", "ready", 1, actor="helm-1", owner="builder-1",
                        type_="verification", depends_on=["T1"])
        self.transition("V1", "running", 2, actor="builder-1",
                        owner="builder-1", slot="builder-1")
        same = self.transition("V1", "done", 3, actor="builder-1",
                               evidence="report:r.md", verdict="PASS",
                               check=False)
        self.assertNotEqual(same.returncode, 0)
        ok = self.transition("V1", "done", 3, actor="reviewer-1",
                             evidence="report:r.md", verdict="PASS")
        self.assertIn("running -> done", ok.stdout)


class DependencyTest(TempGit):
    def test_pending_blocks_without_wake(self):
        events = [
            task_event(1, "T1", "", "ready", T0, 1, owner="a"),
            task_event(2, "T2", "", "ready", T0, 1, owner="b",
                       depends_on=["T1"]),
        ]
        out = protocol.reconcile(events, [], now=T0 + 10, lease_seconds=600,
                                 notify=True)
        to = [e for e in out["events"] if e["id"] == "T2"]
        self.assertEqual(to[0]["to"], "blocked")
        self.assertEqual(to[0]["reason"], "dependency:T1")
        self.assertEqual(out["notify"], [])

    def test_cancelled_dependency_wakes(self):
        events = [
            task_event(1, "T1", "", "ready", T0, 1, owner="a"),
            task_event(2, "T2", "", "ready", T0, 1, owner="b",
                       depends_on=["T1"]),
            task_event(3, "T1", "ready", "cancelled", T0 + 1, 2),
        ]
        out = protocol.reconcile(events, [], now=T0 + 10, lease_seconds=600,
                                 notify=True)
        blocked = [e for e in out["events"] if e["id"] == "T2"]
        self.assertEqual(blocked[0]["to"], "blocked")
        self.assertEqual(blocked[0]["reason"], "need:dependency-failed")
        self.assertTrue(any(n["target"] == "helm" for n in out["notify"]))

    def test_failed_verdict_wakes(self):
        events = [
            task_event(1, "V1", "", "ready", T0, 1, owner="r", type_="verification"),
            task_event(2, "V1", "ready", "running", T0 + 1, 2, actor="r", owner="r"),
            task_event(3, "V1", "running", "done", T0 + 2, 3, actor="r",
                       evidence="report:r.md", verdict="FAIL"),
            task_event(4, "T2", "", "ready", T0 + 3, 1, owner="b",
                       depends_on=["V1"]),
        ]
        out = protocol.reconcile(events, [], now=T0 + 10, lease_seconds=600,
                                 notify=True)
        blocked = [e for e in out["events"] if e["id"] == "T2"]
        self.assertEqual(blocked[0]["reason"], "need:dependency-failed")
        self.assertTrue(out["notify"])

    def test_satisfied_returns_ready(self):
        events = [
            task_event(1, "T1", "", "ready", T0, 1, owner="a"),
            task_event(2, "T2", "", "ready", T0, 1, owner="b",
                       depends_on=["T1"]),
            task_event(3, "T2", "ready", "blocked", T0 + 2, 2, source="system",
                       reason="dependency:T1", evidence="dependency:T1"),
            task_event(4, "T1", "ready", "running", T0 + 3, 2, actor="a"),
            task_event(5, "T1", "running", "done", T0 + 4, 3, actor="a",
                       evidence="cmd:ok"),
        ]
        out = protocol.reconcile(events, [], now=T0 + 10, lease_seconds=600)
        ready = [e for e in out["events"] if e["id"] == "T2"]
        self.assertEqual(ready[0]["to"], "ready")

    def test_guard_never_writes_done(self):
        events = [
            task_event(1, "T1", "", "ready", T0, 1, owner="a"),
            task_event(2, "T1", "ready", "running", T0 + 1, 2, actor="a"),
        ]
        out = protocol.reconcile(events, [{"receipt_id": "r1", "task": "T1",
                                           "status": "done", "ts": iso(T0 + 2),
                                           "evidence": ["cmd:ok"], "work_slot": "a"}],
                                 now=T0 + 3, lease_seconds=600)
        self.assertNotIn("done", [e["to"] for e in out["events"]])

    def test_lease_timeout_marks_stalled(self):
        events = [
            task_event(1, "T1", "", "ready", T0, 1, owner="a"),
            task_event(2, "T1", "ready", "running", T0 + 1, 2, actor="a"),
        ]
        out = protocol.reconcile(events, [], now=T0 + 5000, lease_seconds=600)
        blocked = [e for e in out["events"] if e["id"] == "T1"]
        self.assertEqual(blocked[0]["to"], "blocked")
        self.assertEqual(blocked[0]["reason"], "need:stalled")


class CycleTest(TempGit):
    def test_cycle_rejected_on_create_and_change(self):
        self.transition("T1", "ready", 1, depends_on=["T2"])
        denied = self.transition("T2", "ready", 1, depends_on=["T1"],
                                 check=False)
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn("cycle", denied.stderr.lower())

    def test_task_cannot_depend_on_self(self):
        denied = self.transition("T3", "ready", 1, depends_on=["T3"],
                                 check=False)
        self.assertNotEqual(denied.returncode, 0)


class OrderTest(TempGit):
    def test_ready_order_by_priority(self):
        tasks = {
            "T1": {"state": "ready", "priority": 3, "created": iso(T0)},
            "T2": {"state": "ready", "priority": 1, "created": iso(T0 + 1)},
            "T3": {"state": "ready", "priority": 5, "created": iso(T0)},
            "T4": {"state": "done", "priority": 0, "created": iso(T0)},
        }
        self.assertEqual(protocol.ready_order(tasks), ["T2", "T1", "T3"])

    def test_priority_levels_mapping(self):
        levels = ["P0", "P1", "P2"]
        self.assertLess(protocol.priority_value("P0", levels),
                        protocol.priority_value("P2", levels))


class MigrateTest(TempGit):
    def test_dry_run_covers_legacy_states(self):
        legacy = [
            task_event(1, "T1", "", "backlog", T0, 1),
            task_event(2, "T1", "backlog", "ready", T0 + 1, 2),
            task_event(3, "T1", "ready", "dispatched", T0 + 2, 3),
            task_event(4, "T1", "dispatched", "running", T0 + 3, 4),
            task_event(5, "T1", "running", "done_claimed", T0 + 4, 5,
                       evidence="r1"),
            task_event(6, "T1", "done_claimed", "accepted", T0 + 5, 6),
            task_event(7, "T1", "accepted", "archived", T0 + 6, 7),
        ]
        for event in legacy:
            protocol.append_event(self.crew, event)
        out = self.cli("migrate", "--json")
        payload = json.loads(out.stdout)
        self.assertEqual(payload["legacy_states"]["backlog"], 1)
        self.assertEqual(payload["legacy_states"]["dispatched"], 1)
        self.assertEqual(payload["legacy_states"]["archived"], 1)
        self.assertEqual(payload["mapping"]["backlog"], "ready")
        self.assertEqual(payload["mapping"]["done_claimed"], "done")
        self.assertEqual(payload["state_counts"]["done"], 1)
        self.assertIn("ok", self.cli("validate").stdout)


class EvidenceTest(TempGit):
    def test_scheme_validation(self):
        self.assertEqual(protocol.evidence_issue("cmd:pytest -q"), "")
        self.assertEqual(protocol.evidence_issue("unknown:x"), "")
        missing = protocol.evidence_issue("file:nope.md", self.root)
        self.assertIn("不存在", missing)
        self.assertEqual(protocol.evidence_issue("commit:abc123"), "")

    def test_compliance_rules(self):
        base = {"receipt_id": "r1", "task": "T1", "task_id": "T1",
                "from": "builder-1"}
        done = dict(base, status="done", evidence=[])
        self.assertIn("done 缺 evidence",
                      " ".join(protocol.compliance_issues(done)))
        blocked = dict(base, status="blocked", evidence=[])
        self.assertIn("reason", " ".join(protocol.compliance_issues(blocked)))
        ok = dict(base, status="done", evidence=["cmd:ok"], completion="complete")
        self.assertEqual(protocol.compliance_issues(ok), [])
        captain = dict(base, status="captain", evidence=[])
        self.assertEqual(protocol.compliance_issues(captain), [],
                         "captain + summary 是权威契约，缺省自动派生 need:decision")
        blocked_missing = dict(base, status="blocked", evidence=[])
        self.assertIn("reason",
                      " ".join(protocol.compliance_issues(blocked_missing)))


class DeriveTest(TempGit):
    def test_legacy_states_map_to_five(self):
        events = [
            task_event(1, "T1", "", "backlog", T0, 1),
            task_event(2, "T1", "backlog", "ready", T0 + 1, 2),
            task_event(3, "T1", "ready", "dispatched", T0 + 2, 3),
            task_event(4, "T1", "dispatched", "running", T0 + 3, 4),
            task_event(5, "T1", "running", "stalled", T0 + 4, 5),
        ]
        state = protocol.derive_state(events)["tasks"]["T1"]
        self.assertEqual(state["state"], "blocked")
        self.assertEqual(state["reason"], "need:stalled")

    def test_rejected_maps_blocked(self):
        events = [
            task_event(1, "T1", "", "ready", T0, 1),
            task_event(2, "T1", "ready", "running", T0 + 1, 2, actor="a"),
            task_event(3, "T1", "running", "done_claimed", T0 + 2, 3,
                       evidence="r1"),
            task_event(4, "T1", "done_claimed", "rejected", T0 + 3, 4),
        ]
        state = protocol.derive_state(events)["tasks"]["T1"]
        self.assertEqual(state["state"], "blocked")
        self.assertEqual(state["reason"], "need:rejected")


class ShadowReportTest(TempGit):
    def test_done_receipt_uses_five_state(self):
        events = [
            task_event(1, "T1", "", "ready", T0, 1),
            task_event(2, "T1", "ready", "running", T0 + 1, 2, actor="a"),
            task_event(3, "T1", "running", "done", T0 + 2, 3, evidence="r1"),
        ]
        receipts = [{"task": "T1", "ts": iso(T0 + 2), "status": "done"}]
        report = protocol.shadow_report(events, receipts)
        self.assertEqual(report["agree"], 1)
        self.assertEqual(report["disagreements"], [])
        self.assertNotIn("done_claimed", json.dumps(report))


if __name__ == "__main__":
    unittest.main()
