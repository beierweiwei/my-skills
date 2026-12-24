#!/usr/bin/env python3
"""T340：回执「范围外发现/待分诊」结构化字段 + 摘要高亮 + 合规提醒 + 规则断言。"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

_TESTS = Path(__file__).resolve().parent
if str(_TESTS) not in sys.path:
    sys.path.insert(0, str(_TESTS))

from test_2221_stuck_detect import GuardHarness  # noqa: E402

from crew_cli.core import triage as crew_triage  # noqa: E402
from crew_cli.receipts import msg as cm  # noqa: E402

SKILL = Path(__file__).resolve().parent.parent


def _capture(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = cm.main(argv)
        except SystemExit as exc:
            rc = int(exc.code or 0)
    return rc, out.getvalue(), err.getvalue()


def make_receipt(**overrides) -> dict:
    fields = dict(
        from_="builder-t340", runtime="claude", task="T340", status="done",
        summary="切片完成", commit="abc123", evidence=["cmd:test"],
        work_slot="builder·T340", findings=[], receipt_id="r-1",
        ts="2026-12-23T00:00:00Z", completion="complete", kind="work",
        change_type="feature", evidence_type="unit", evidence_level="单点",
    )
    fields.update(overrides)
    return cm.build_receipt(**fields)


class TriageDetectTest(unittest.TestCase):
    def test_structured_and_natural_detection(self):
        receipt = {
            "out_of_scope": ["poller.py 缺 field_confidence"],
            "needs_triage": ["batch_year 待补"],
            "findings": ["范围外发现（只报不修）：poller.py 白名单未含，需后续补"],
            "remaining": ["待后续切片"],
        }
        result = crew_triage.receipt_triage(receipt)
        self.assertEqual(1, len(result["out_of_scope"]))
        self.assertEqual(1, len(result["needs_triage"]))
        self.assertEqual(2, len(result["natural"]))
        self.assertEqual(4, result["count"])
        self.assertIn("待分诊发现 4 条", crew_triage.triage_hint(result["count"]))

    def test_negated_phrases_not_counted(self):
        for text in ("无范围外发现", "没有待分诊项", "不存在只报不修问题"):
            with self.subTest(text=text):
                result = crew_triage.receipt_triage({"findings": [text]})
                self.assertEqual(0, result["count"], text)

    def test_structured_dedupes_natural_text(self):
        line = "范围外发现（只报不修）：poller.py 白名单未含 field_confidence"
        result = crew_triage.receipt_triage({
            "out_of_scope": [line], "findings": [line]})
        self.assertEqual(1, result["count"])
        self.assertEqual([], result["natural"])


class WriteFieldsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "repo"
        self.crew = self.root / ".crew" / "runtime"
        self.crew.mkdir(parents=True)

    def _write(self, rid: str, *extra: str) -> tuple[int, str, str]:
        return _capture([
            "write", "--crew-dir", str(self.crew), "--json",
            "--from", "builder-t340", "--runtime", "claude", "--task", "T340",
            "--status", "done", "--summary", "完成", "--evidence", "cmd:test",
            "--kind", "ops", "--completion", "complete",
            "--change-type", "config-ops", "--evidence-type", "regression",
            "--evidence-level", "单点", "--receipt-id", rid, "--no-push", *extra,
        ])

    def test_cli_writes_repeatable_structured_fields(self):
        rc, out, err = self._write(
            "r-340-a", "--out-of-scope", "范围外A", "--out-of-scope", "范围外B",
            "--needs-triage", "待分诊C")
        self.assertEqual(0, rc, err)
        data = json.loads(
            (self.crew / "inbox" / "r-340-a.json").read_text(encoding="utf-8"))
        self.assertEqual(["范围外A", "范围外B"], data["out_of_scope"])
        self.assertEqual(["待分诊C"], data["needs_triage"])

    def test_absent_fields_not_written(self):
        rc, _out, err = self._write("r-340-b")
        self.assertEqual(0, rc, err)
        data = json.loads(
            (self.crew / "inbox" / "r-340-b.json").read_text(encoding="utf-8"))
        self.assertNotIn("out_of_scope", data)
        self.assertNotIn("needs_triage", data)

    def test_blank_value_rejected_without_writing(self):
        rc, _out, err = self._write("r-340-c", "--out-of-scope", "   ")
        self.assertEqual(1, rc)
        self.assertIn("out-of-scope", err)
        self.assertFalse((self.crew / "inbox" / "r-340-c.json").exists())

    def test_over_4096_bytes_rejected_without_writing(self):
        rc, _out, err = self._write(
            "r-340-d", "--out-of-scope", "x" * 5000)
        self.assertEqual(1, rc)
        self.assertIn("4096", err)
        self.assertFalse((self.crew / "inbox" / "r-340-d.json").exists())

    def test_old_receipt_without_fields_still_readable(self):
        legacy = {"receipt_id": "r-legacy", "from": "builder-old",
                  "runtime": "claude", "task": "T1", "status": "done",
                  "commit": "", "evidence": ["cmd:x"], "work_slot": "",
                  "findings": [], "summary": "旧回执", "ts": "2026-12-01T00:00:00Z"}
        inbox = self.crew / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        (inbox / "r-legacy.json").write_text(
            json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(legacy, cm.read_receipt(self.crew, "r-legacy"))
        rc, out, err = _capture([
            "digest", "--crew-dir", str(self.crew), "--no-ack", "--json"])
        self.assertEqual(0, rc, err)
        payload = json.loads(out)
        self.assertEqual(1, payload["count"])
        self.assertNotIn("triage_count", payload["receipts"][0])


class DigestReadHighlightTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.crew = Path(self._tmp.name) / ".crew" / "runtime"
        self.crew.mkdir(parents=True)
        self.receipts = {
            "r-structured": make_receipt(
                receipt_id="r-structured", task="T340",
                out_of_scope=["poller.py 缺 field_confidence"],
                needs_triage=["batch_year 待补"],
                findings=[], ts="2026-12-23T00:00:01Z"),
            "r-natural": make_receipt(
                receipt_id="r-natural", task="T341",
                findings=["范围外发现（只报不修）：poller.py 白名单未含 field_confidence"],
                remaining=["待后续切片"], ts="2026-12-23T00:00:02Z"),
            "r-clean": make_receipt(
                receipt_id="r-clean", task="T342",
                findings=["无范围外发现"], ts="2026-12-23T00:00:03Z"),
        }
        for receipt in self.receipts.values():
            cm.write_receipt(self.crew, receipt, push=False)

    def test_digest_json_and_human_highlight(self):
        rc, out, err = _capture([
            "digest", "--crew-dir", str(self.crew), "--no-ack", "--json"])
        self.assertEqual(0, rc, err)
        payload = json.loads(out)
        self.assertEqual(2, payload["triage_receipts"])
        self.assertEqual(4, payload["triage_findings"])
        rows = {row["receipt_id"]: row for row in payload["receipts"]}
        self.assertEqual(2, rows["r-structured"]["triage_count"])
        self.assertIn("待分诊发现 2 条", rows["r-structured"]["triage_hint"])
        self.assertIn("待分诊发现 2 条", rows["r-natural"]["triage_hint"])
        self.assertNotIn("triage_count", rows["r-clean"])
        rc, human, err = _capture([
            "digest", "--crew-dir", str(self.crew), "--no-ack"])
        self.assertEqual(0, rc, err)
        self.assertIn("待分诊", human)
        self.assertIn("本回执含待分诊发现", human)
        self.assertLessEqual(len(human.encode("utf-8")), 2048)

    def test_ls_json_and_read_json_highlight(self):
        rc, out, err = _capture([
            "ls", "--crew-dir", str(self.crew), "--all", "--json"])
        self.assertEqual(0, rc, err)
        rows = {row["receipt_id"]: row for row in json.loads(out)["receipts"]}
        self.assertEqual(2, rows["r-structured"]["triage_count"])
        rc, out, err = _capture([
            "read", "--crew-dir", str(self.crew), "r-natural"])
        self.assertEqual(0, rc, err)
        data = json.loads(out)
        self.assertIn("待分诊发现 2 条", data["triage_hint"])
        self.assertEqual(2, data["triage_count"])
        rc, out, err = _capture([
            "read", "--crew-dir", str(self.crew), "r-structured"])
        self.assertEqual(0, rc, err)
        data = json.loads(out)
        self.assertEqual(["poller.py 缺 field_confidence"], data["out_of_scope"])
        self.assertEqual(["batch_year 待补"], data["needs_triage"])

    def test_digest_budget_with_many_triage_receipts(self):
        for index in range(20):
            cm.write_receipt(self.crew, make_receipt(
                receipt_id=f"r-many-{index}", task=f"T{350 + index}",
                summary="长摘要" + "细" * 80,
                out_of_scope=["范围外发现项"], ts="2026-12-23T00:01:00Z"),
                push=False)
        rc, human, err = _capture([
            "digest", "--crew-dir", str(self.crew), "--no-ack"])
        self.assertEqual(0, rc, err)
        self.assertLessEqual(len(human.encode("utf-8")), 2048)


class ComplianceTriageTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "repo"
        self.crew = self.root / ".crew" / "runtime"
        self.crew.mkdir(parents=True)
        self.planning = self.root / ".planning" / "portfolio"
        self.planning.mkdir(parents=True)
        (self.planning / "task_plan.md").write_text(
            "# 组合 plan\n\n## Goal\n夹具\n", encoding="utf-8")
        cm.write_receipt(self.crew, make_receipt(
            receipt_id="r-triage", task="T340", ts="2026-12-23T01:00:00Z",
            out_of_scope=["poller.py 需后续补 field_confidence"]),
            push=False)

    def _compliance(self, *extra: str):
        return _capture([
            "compliance", "--crew-dir", str(self.crew), "--last", "20",
            "--json", *extra])

    def test_unhandled_triage_warned_but_not_blocking(self):
        rc, out, err = self._compliance()
        self.assertEqual(0, rc, err)
        payload = json.loads(out)
        self.assertEqual(1, payload["triage"]["receipts"])
        self.assertEqual(1, payload["triage"]["findings"])
        self.assertEqual(["r-triage"],
                         [row["receipt_id"] for row in payload["triage"]["unhandled"]])
        rc, human, err = _capture([
            "compliance", "--crew-dir", str(self.crew), "--last", "20"])
        self.assertEqual(0, rc, err)
        self.assertIn("待分诊提醒", human)
        self.assertIn("未承接 1 条", human)
        # --gate 只看字段合规率，待分诊提醒不阻断
        rc, out, err = self._compliance("--gate")
        self.assertEqual(0, rc, err)

    def test_followup_same_task_marks_handled(self):
        cm.write_receipt(self.crew, make_receipt(
            receipt_id="r-follow", task="T340", ts="2026-12-23T01:10:00Z",
            summary="已派修 poller.py"), push=False)
        rc, out, err = self._compliance()
        self.assertEqual(0, rc, err)
        triage = json.loads(out)["triage"]
        self.assertEqual([], triage["unhandled"])
        self.assertIn("后续回执 r-follow", triage["rows"][0]["evidence"][0])

    def test_new_receipt_reference_marks_handled(self):
        cm.write_receipt(self.crew, make_receipt(
            receipt_id="r-ref", task="T341", ts="2026-12-23T01:10:00Z",
            summary="承接 T340 范围外发现：已派 T341"),
            push=False)
        rc, out, err = self._compliance()
        self.assertEqual(0, rc, err)
        self.assertEqual([], json.loads(out)["triage"]["unhandled"])

    def test_plan_record_marks_handled(self):
        (self.planning / "task_plan.md").write_text(
            "# 组合 plan\n\n## Decisions Made\n- T340 范围外发现已立 T341\n",
            encoding="utf-8")
        rc, out, err = self._compliance()
        self.assertEqual(0, rc, err)
        triage = json.loads(out)["triage"]
        self.assertEqual([], triage["unhandled"])
        self.assertIn("plan 记录", triage["rows"][0]["evidence"][0])


class WakeDigestTriageTest(GuardHarness):
    def test_guard_wake_digest_marks_triage_within_budget(self):
        guard = self.make_guard()
        guard.wake_mode = "interrupt"
        receipt = {"receipt_id": "r-1", "from": "builder-a", "to": "helm-1",
                   "runtime": "claude", "task": "T-1", "status": "done",
                   "summary": "完成", "evidence": [],
                   "findings": ["范围外发现（只报不修）：x"], "ts": "1700000000"}
        message = guard._helm_wake_message([receipt])
        self.assertLessEqual(len(message.encode("utf-8")), 2048)
        self.assertIn("待分诊1条", message)
        self.assertIn("回执摘要", message)


class DocsRulesTest(unittest.TestCase):
    def test_rule_docs_and_templates_expose_triage_fields(self):
        core = (SKILL / "references/orchestration-core.md").read_text(encoding="utf-8")
        self.assertIn("发现分诊（收口硬项）", core)
        self.assertIn("当轮逐条分诊", core)
        self.assertIn("out_of_scope[]", core)
        receipts = (SKILL / "references/receipts.md").read_text(encoding="utf-8")
        for needle in ("out_of_scope[]", "needs_triage[]", "--out-of-scope",
                       "--needs-triage", "发现分诊（收口硬项）"):
            self.assertIn(needle, receipts)
        helm = (SKILL / "templates/agents/_shared/helm.body.md").read_text(
            encoding="utf-8")
        for needle in ("待分诊", "当轮", "不得静置到 Captain 发现", "out_of_scope"):
            self.assertIn(needle, helm)
        firstmate = (SKILL / "templates/agents/_shared/firstmate.body.md").read_text(
            encoding="utf-8")
        self.assertIn("待分诊", firstmate)
        self.assertIn("当轮分诊", firstmate)
        for role in ("builder", "runner"):
            text = (SKILL / f"templates/agents/_shared/{role}.body.md").read_text(
                encoding="utf-8")
            with self.subTest(role=role):
                self.assertIn("--out-of-scope", text)
                self.assertIn("--needs-triage", text)
        ticket = (SKILL / "templates/_templates/ticket.md").read_text(encoding="utf-8")
        self.assertIn("--out-of-scope", ticket)
        self.assertIn("--needs-triage", ticket)
        preflight = (SKILL / "templates/playbooks/dispatch-preflight.md").read_text(
            encoding="utf-8")
        self.assertIn("--out-of-scope", preflight)
        self.assertIn("--needs-triage", preflight)

    def test_write_help_exposes_flags(self):
        parser = cm.build_parser()
        sub = next(action for action in parser._actions
                   if getattr(action, "choices", None) and "write" in action.choices)
        help_text = sub.choices["write"].format_help()
        self.assertIn("--out-of-scope", help_text)
        self.assertIn("--needs-triage", help_text)
        self.assertIn("out_of_scope[]", help_text)
        self.assertIn("needs_triage[]", help_text)


if __name__ == "__main__":
    unittest.main()
