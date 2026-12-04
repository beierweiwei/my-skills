#!/usr/bin/env python3
"""T171：回执改动类型/证据类型/证据层级字段与 warn→enforce 闸门。"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
SKILL_ROOT = TESTS_DIR.parent.parent
SCRIPTS = SKILL_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import receipt_gate  # noqa: E402
from crew_identity import Identity, IdentityResult  # noqa: E402

spec = importlib.util.spec_from_file_location("crew_msg_t171", SCRIPTS / "crew-msg.py")
cm = importlib.util.module_from_spec(spec)
sys.modules["crew_msg_t171"] = cm
spec.loader.exec_module(cm)

BACKLOG = """# portfolio plan

## Backlog

| # | 目标 | P | 依赖 | 阻塞 |
|---|------|------|------|------|
| T1 | 开放条目 | P1 | - | todo |
"""


class ReceiptFieldBuildTest(unittest.TestCase):
    def test_build_receipt_keeps_work_fields(self):
        receipt = cm.build_receipt(
            from_="crew-builder", runtime="claude", task="t", status="done",
            summary="s", kind="work", change_type="bugfix",
            evidence_type="repro", evidence_level="单点")
        self.assertEqual(receipt["change_type"], "bugfix")
        self.assertEqual(receipt["evidence_type"], "repro")
        self.assertEqual(receipt["evidence_level"], "单点")

    def test_build_receipt_omits_empty_fields(self):
        receipt = cm.build_receipt(
            from_="crew-builder", runtime="claude", task="t", status="done",
            summary="s")
        for field in ("change_type", "evidence_type", "evidence_level"):
            self.assertNotIn(field, receipt)

    def test_cli_accepts_new_flags(self):
        args = cm.build_parser().parse_args([
            "write", "--from", "crew-builder", "--runtime", "claude",
            "--task", "t", "--status", "done", "--summary", "s",
            "--kind", "work", "--change-type", "feature",
            "--evidence-type", "unit", "--evidence-level", "单点",
        ])
        self.assertEqual(args.change_type, "feature")
        self.assertEqual(args.evidence_type, "unit")
        self.assertEqual(args.evidence_level, "单点")


class WorkFieldsGateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".planning/portfolio").mkdir(parents=True)
        (self.root / ".planning/orchestration.json").write_text(json.dumps({
            "projectId": "fixture",
            "receiptGate": {"mode": "warn", "templateVersion": "2.2.69",
                            "warnStartedAt": "2026-12-04",
                            "warnUntil": "2099-12-31",
                            "workFields": {"mode": "warn"}},
        }), encoding="utf-8")
        (self.root / ".planning/portfolio/task_plan.md").write_text(
            BACKLOG, encoding="utf-8")
        (self.root / "evidence-ok.md").write_text("# 证据\n", encoding="utf-8")
        self.crew_dir = self.root / ".crew"
        (self.crew_dir / "inbox").mkdir(parents=True)
        self.config = receipt_gate.load_gate_config(self.root)
        self._identity = mock.patch.object(
            receipt_gate.crew_identity, "resolve_identity",
            return_value=IdentityResult(
                ok=True, reason="ok",
                identity=Identity(agent="crew-builder-gate", role="builder",
                                  pane="P1", runtime="claude")))
        self._identity.start()
        self.addCleanup(self._identity.stop)

    def receipt(self, **overrides) -> dict:
        base = {
            "receipt_id": "RID-T171", "from": "crew-builder-gate",
            "runtime": "claude", "task": "demo-task", "status": "done",
            "commit": "", "changed_files": [], "evidence": ["report:evidence-ok.md"],
            "work_slot": "w", "findings": [], "summary": "s",
            "ts": "2026-12-04T00:00:00Z", "kind": "work",
            "completion": "complete",
            "task_refs": receipt_gate.parse_refs(["backlog:T1"]),
        }
        base.update(overrides)
        return base

    def evaluate(self, receipt: dict, config: dict | None = None):
        return receipt_gate.evaluate_receipt(
            receipt, root=self.root, config=config or self.config,
            crew_dir=self.crew_dir, environ={})

    def test_warn_missing_fields_records_only(self):
        out = self.evaluate(self.receipt())
        self.assertNotEqual(out.result, "reject")
        self.assertTrue(any("kind=work" in reason for reason in out.reasons))
        self.assertIn("work-fields:missing", " ".join(out.checks))

    def test_warn_valid_fields_pass(self):
        out = self.evaluate(self.receipt(
            change_type="bugfix", evidence_type="repro",
            evidence_level="单点"))
        self.assertNotEqual(out.result, "reject")
        self.assertIn("work-fields:ok", " ".join(out.checks))

    def test_warn_invalid_enum_records(self):
        out = self.evaluate(self.receipt(
            change_type="unknown", evidence_type="repro",
            evidence_level="单点"))
        self.assertNotEqual(out.result, "reject")
        self.assertTrue(any("change_type" in reason for reason in out.reasons))

    def test_enforce_missing_fields_rejected(self):
        config = dict(self.config, workFieldsMode="enforce")
        out = self.evaluate(self.receipt(), config=config)
        self.assertEqual(out.result, "reject")
        self.assertTrue(any("kind=work" in reason for reason in out.reasons))

    def test_non_work_kind_skips_fields(self):
        out = self.evaluate(self.receipt(kind="investigation"))
        self.assertNotIn("work-fields", " ".join(out.checks))

    def test_legacy_without_kind_skips_fields(self):
        receipt = self.receipt()
        receipt.pop("kind")
        out = self.evaluate(receipt)
        self.assertNotIn("work-fields", " ".join(out.checks))


if __name__ == "__main__":
    unittest.main()
