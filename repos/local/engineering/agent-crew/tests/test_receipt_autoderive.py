#!/usr/bin/env python3
"""回执自动派生 + 合规门（receipt-autoderive）用例。"""

from __future__ import annotations

import importlib.util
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

_spec = _support.spec_from_file_location(
    "crew_msg_autoderive", SCRIPTS / "crew-msg.py")
cm = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = cm
_spec.loader.exec_module(cm)

T0 = 1_700_000_000.0


def iso(offset: float = 0) -> str:
    return datetime.fromtimestamp(T0 + offset, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True,
                       capture_output=True)
        self.crew = self.root / ".git" / "crew"
        (self.crew / "inbox").mkdir(parents=True)
        (self.root / ".planning").mkdir(parents=True)
        (self.root / "unit" / "tests").mkdir(parents=True)
        (self.root / "unit" / "tests" / "x.py").write_text("", encoding="utf-8")
        (self.crew / "protocol-start.json").write_text(
            json.dumps({"protocolStart": iso(0)}), encoding="utf-8")
        self.set_gate("off")

    def tearDown(self):
        self._tmp.cleanup()

    def set_gate(self, mode: str) -> None:
        (self.root / ".planning" / "orchestration.json").write_text(
            json.dumps({"projectId": "p", "receiptGate": {"mode": mode}}),
            encoding="utf-8")

    def add_receipt(self, rid: str, **fields) -> dict:
        if "from_" in fields:
            fields["from"] = fields.pop("from_")
        data = {"receipt_id": rid, "ts": iso(10), "summary": "s"}
        data.update(fields)
        (self.crew / "inbox" / f"{rid}.json").write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return data

    def add_events(self, events: list[dict]) -> None:
        path = self.crew / "events.jsonl"
        path.write_text(
            "".join(json.dumps(event, ensure_ascii=False) + "\n"
                    for event in events),
            encoding="utf-8")

    def cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [*_support.script_argv(SCRIPTS / "crew-msg.py"), *args],
            check=False, capture_output=True, text=True, cwd=self.root)

    def write(self, *extra: str) -> subprocess.CompletedProcess:
        return self.cli(
            "write", "--crew-dir", str(self.crew), "--from",
            "crew-builder-x", "--runtime", "claude", "--task", "T300",
            "--status", "done", "--summary", "s", "--no-push", *extra)

    def read_receipt(self, rid: str) -> dict:
        return json.loads((self.crew / "inbox" / f"{rid}.json").read_text(
            encoding="utf-8"))


class DeriveTest(Base):
    def test_matrix_and_explicit_priority(self):
        receipt = {
            "task": "T300-foo", "from": "crew-reviewer-a", "status": "done",
            "evidence": ["review-commit:abcdef1"],
        }
        derived = protocol.derive_receipt_fields(receipt)
        self.assertEqual(derived["task_id"], "T300")
        self.assertEqual(receipt["task"], "T300-foo")  # 原 task 保留为 alias
        self.assertEqual(receipt["kind"], "review")
        self.assertEqual(receipt["evidence_type"], "review")
        self.assertEqual(receipt["completion"], "complete")
        explicit = dict(receipt, kind="work", evidence_type="unit",
                        completion="partial", remaining=["x"])
        protocol.derive_receipt_fields(explicit)
        self.assertEqual(explicit["kind"], "work")
        self.assertEqual(explicit["evidence_type"], "unit")
        self.assertEqual(explicit["completion"], "partial")

    def test_evidence_prefix_matrix(self):
        cases = {
            "unit/tests/x.py": "unit",
            "integration/run.log": "integration",
            "gate:crew-lint": "gate",
            "python3 scripts/doctor.py": "gate",
            "real-run:manual": "real-run",
            "dry-run:plan": "dry-run",
            "review-commit:abcdef1": "review",
            "shot.png": "screenshot",
            "mystery log": "",
        }
        for item, expected in cases.items():
            self.assertEqual(protocol.derive_evidence_type({"evidence": [item]}),
                             expected, item)

    def test_kind_from_role_and_completion(self):
        self.assertEqual(
            protocol.derive_kind({"from": "crew-reviewer-1"}), "review")
        self.assertEqual(
            protocol.derive_kind({"from": "crew-scout-1"}), "scout")
        self.assertEqual(
            protocol.derive_kind({"from": "crew-planner-1"}), "design")
        self.assertEqual(
            protocol.derive_kind({"from": "crew-runner-1"}), "ops")
        self.assertEqual(protocol.derive_kind({"from": "crew-builder-1"}),
                         "work")
        self.assertEqual(
            protocol.derive_completion({"status": "done"}), "complete")
        self.assertEqual(
            protocol.derive_completion({"status": "done", "remaining": ["x"]}),
            "partial")
        self.assertEqual(
            protocol.derive_completion({"status": "blocked"}), "none")

    def test_task_id_from_ticket_path(self):
        self.assertEqual(
            protocol.derive_task_id(
                "", ticket=".planning/_dispatch/T233-m3.md"), "T233")
        self.assertEqual(
            protocol.derive_task_id(
                "", ticket=".planning/_dispatch/receipt-autoderive.md"),
            "flow:_dispatch/receipt-autoderive")
        self.assertEqual(protocol.derive_task_id("T7"), "T7")
        self.assertEqual(protocol.derive_task_id("flow:w2/x"), "flow:w2/x")

    def test_write_autoderives_fields(self):
        proc = self.write("--evidence", "unit/tests/x.py",
                          "--receipt-id", "r-auto")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        receipt = self.read_receipt("r-auto")
        self.assertEqual(receipt["task_id"], "T300")
        self.assertEqual(receipt["task"], "T300")
        self.assertEqual(receipt["kind"], "work")
        self.assertEqual(receipt["evidence_type"], "unit")
        self.assertEqual(receipt["completion"], "complete")

    def test_enforce_rejects_missing_evidence(self):
        self.set_gate("enforce")
        proc = self.write("--receipt-id", "r-reject")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("done 缺 evidence", proc.stderr)
        self.assertFalse((self.crew / "inbox" / "r-reject.json").exists())

    def test_legacy_explicit_rejected(self):
        receipt = {
            "receipt_id": "r", "from": "crew-builder-x", "task": "T1",
            "status": "done", "summary": "s",
            "evidence": ["unit/tests/x.py"], "evidence_type": "legacy",
        }
        with self.assertRaises(cm.CrewMsgError):
            cm._apply_task_protocol(receipt, self.crew, self.root)

    def test_default_mode_is_enforce(self):
        """无 receiptGate 配置 → 默认 enforce，不合规回执拒写。"""
        (self.root / ".planning" / "orchestration.json").write_text(
            json.dumps({"projectId": "p"}), encoding="utf-8")
        proc = self.write("--receipt-id", "r-default-enforce")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("done 缺 evidence", proc.stderr)
        self.assertFalse(
            (self.crew / "inbox" / "r-default-enforce.json").exists())

    def test_enforce_rejects_blocked_missing_reason(self):
        self.set_gate("enforce")
        receipt = {"receipt_id": "r-blocked", "from": "crew-builder-x",
                   "runtime": "claude", "task": "T300", "status": "blocked",
                   "summary": "s", "ts": iso(10)}
        with self.assertRaises(cm.CrewMsgError) as ctx:
            cm._apply_task_protocol(receipt, self.crew, self.root)
        self.assertIn("blocked 缺 reason", str(ctx.exception))

    def test_enforce_accepts_autoderived_valid_receipt(self):
        self.set_gate("enforce")
        proc = self.write("--evidence", "unit/tests/x.py",
                          "--receipt-id", "r-valid")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual("T300", self.read_receipt("r-valid")["task_id"])

    def test_legacy_duplicate_retry_short_circuits_before_gate(self):
        """P1-1/P2-3：legacy 存量同 id 重发走真实幂等路径，不被 enforce 回溯拒收。"""
        self.set_gate("enforce")
        legacy = {"receipt_id": "r-old", "ts": iso(-10), "from": "builder",
                  "status": "done", "summary": "old"}
        path = self.crew / "inbox" / "r-old.json"
        path.write_text(json.dumps(legacy), encoding="utf-8")
        before = path.read_bytes()
        proc = self.write("--json", "--receipt-id", "r-old")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["duplicate"])
        self.assertEqual(before, path.read_bytes(), "存量回执不得被改写")

    def test_captain_contract_passes_and_hint_is_status_aware(self):
        """P1-2：captain + summary 是权威契约；修复提示按 status 输出。"""
        self.set_gate("enforce")
        proc = self.cli(
            "write", "--crew-dir", str(self.crew), "--from", "builder-x",
            "--runtime", "claude", "--task", "T300", "--status", "captain",
            "--summary", "待 Captain：范围变更", "--no-push",
            "--receipt-id", "r-cap")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue((self.crew / "inbox" / "r-cap.json").exists())
        self.assertIn("--reason need:decision",
                      cm._receipt_fix_hint(["blocked 缺 reason"], "captain"))
        self.assertIn("--missing",
                      cm._receipt_fix_hint(["blocked 缺 reason"], "blocked"))


class ComplianceTest(Base):
    def add_samples(self, total: int, compliant: int) -> None:
        for index in range(total):
            evidence = ["unit/tests/x.py"] if index < compliant else []
            self.add_receipt(
                f"r{index:02d}", ts=iso(10 + index), from_="crew-builder-x",
                task=f"T{index}", status="done", evidence=evidence,
                completion="complete")

    def compliance(self, *extra: str) -> subprocess.CompletedProcess:
        return self.cli("compliance", "--crew-dir", str(self.crew),
                        "--last", "20", *extra)

    def test_gate_threshold_95(self):
        self.add_samples(20, 19)
        proc = self.compliance("--gate", "--json")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertAlmostEqual(payload["rate"], 0.95)
        self.assertTrue(payload["gate"]["ok"])

    def test_gate_below_threshold_and_hint(self):
        self.add_samples(20, 18)
        proc = self.compliance("--gate")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("修复示例", proc.stdout)
        self.assertIn("done 缺 evidence", proc.stdout)
        self.assertIn("未达标", proc.stdout)

    def test_metrics(self):
        self.add_receipt("r-ok", ts=iso(10), from_="crew-builder-x",
                         task="T8", status="done",
                         evidence=["unit/tests/x.py"], completion="complete")
        self.add_events([
            {"seq": 1, "ts": iso(1), "kind": "task", "id": "T8",
             "action": "running", "from": "ready", "to": "running",
             "key": "task:T8:1", "rev": 1, "evidence": ""},
            {"seq": 2, "ts": iso(2), "kind": "task", "id": "T8",
             "action": "done", "from": "running", "to": "done",
             "key": "task:T8:2", "rev": 2, "evidence": "cmd:ok"},
            {"seq": 3, "ts": iso(3), "kind": "task", "id": "T8",
             "action": "done", "from": "running", "to": "done",
             "key": "task:T8:3", "rev": 3, "evidence": "cmd:ok"},
            {"seq": 4, "ts": iso(4), "kind": "task", "id": "T9",
             "action": "done", "from": "", "to": "done",
             "key": "task:T9:4", "rev": 1, "actor": "guard",
             "source": "guard", "evidence": "cmd:x"},
            {"seq": 5, "ts": iso(5), "kind": "task", "id": "T10",
             "action": "done", "from": "running", "to": "done",
             "key": "task:T10:5", "rev": 1, "evidence": ""},
        ])
        proc = self.compliance("--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        metrics = json.loads(proc.stdout)["metrics"]
        self.assertIn("T8", metrics["duplicateDone"])
        self.assertEqual(metrics["guardDone"], ["T9"])
        self.assertEqual(metrics["doneWithoutEvidence"], ["T10"])


if __name__ == "__main__":
    unittest.main()
