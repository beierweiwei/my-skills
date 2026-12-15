"""T266 P1：crew_cli.docmodel（plan_doc/backlog_doc）纯文档模型单测。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from crew_cli.docmodel import backlog_doc, plan_doc  # noqa: E402


class PlanDocTest(unittest.TestCase):
    def test_parse_phases_and_warnings(self) -> None:
        lines = [
            "### Phase 1: 基线",
            "",
            "**Status:** in_progress",
            "### Phase 2: 收口",
            "**Status:** complete（2026-12-16）",
            "### Phase 3: 坏值",
            "**Status:** wip",
        ]
        phases, warnings = plan_doc.parse_phases(lines)
        self.assertEqual(phases, [("基线", "in_progress"), ("收口", "complete"),
                                  ("坏值", "pending")])
        self.assertEqual(len(warnings), 1)
        self.assertEqual(plan_doc.normalize_status("In Progress"), "in_progress")

    def test_parse_tables_skips_header_and_separator(self) -> None:
        lines = ["| 流 | 阶段 |", "|---|---|", "| p | 基线 |", "| q | 收口 |"]
        tables = plan_doc.parse_tables(lines)
        self.assertEqual(tables, [["p", "基线"], ["q", "收口"]])

    def test_handoff_and_promise_helpers(self) -> None:
        parsed = plan_doc.parse_handoff_text("phase=2\nflow=t266\n")
        self.assertEqual(parsed["phase"], "2")
        self.assertEqual(parsed["flow"], "t266")
        self.assertTrue(plan_doc.promise_row_done(["T1", "目标", "已完成"]))
        self.assertTrue(plan_doc.promise_row_paused(["T1", "目标", "⏸ 待 Captain"]))
        self.assertFalse(plan_doc.promise_row_done(["T1", "目标", "进行中"]))
        self.assertEqual(plan_doc.todo_body("- [ ] 待办"), "待办")
        self.assertEqual(plan_doc.clip("abcdef", 4), "abc…")
        self.assertEqual(
            plan_doc.match_stream_prefix("t266", ["t266/task_plan.md", "other/task_plan.md"]),
            "t266")


class BacklogDocTest(unittest.TestCase):
    def test_classify_status(self) -> None:
        cases = {
            "✅ 已完成": "done",
            "✅ 已并入 T1": "archived(duplicate)",
            "🗄 已归档": "archived",
            "🟡 进行中": "paused(queued)",
            "⏸ 待排期": "paused(scheduled)",
            "⛔ 阻塞": "blocked",
        }
        for cell, expected in cases.items():
            self.assertEqual(backlog_doc.classify_status(cell), expected, cell)
        self.assertEqual(
            backlog_doc.classify_status("⏸ 待 Captain", requires_captain=True),
            "paused(captain)")
        self.assertEqual(backlog_doc.bucket_of("paused(queued)"), "paused-queue")

    def test_parse_backlog_and_feedback(self) -> None:
        text = (
            "# Task Plan\n\n## Backlog\n\n"
            "| ID | 目标 | 状态 |\n|---|---|---|\n"
            "| T1 | 目标一 | ✅ 已完成 |\n"
            "| T2 | 目标二 | ⏸ 待排期 |\n"
        )
        doc = backlog_doc.parse_backlog_text(text)
        self.assertEqual([item.id for item in doc.items], ["T1", "T2"])
        self.assertEqual(doc.items[0].status, "done")
        fb = (
            "| ID | A | B | C | D | E | 时间 | 状态 |\n|---|---|---|---|---|---|---|---|\n"
            "| FB-1 | a | b | c | d | e | 2026-12-16 | 待复盘 |\n"
        )
        rows = backlog_doc.parse_feedback_text(fb)
        self.assertEqual(len(rows), 1)

    def test_meta_roundtrip_and_update_meta_cas(self) -> None:
        meta = {"T1": {"status": "doing", "owner": "crew-builder"}}
        text = backlog_doc.render_meta(meta)
        self.assertEqual(backlog_doc.parse_meta_text(text), meta)
        baseline = (
            "# Task Plan\n\n## Backlog\n\n"
            "| ID | 目标 | 状态 |\n|---|---|---|\n"
            "| T1 | 目标一 | ⏸ 待排期 |\n\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "task_plan.md"
            path.write_text(baseline, encoding="utf-8")
            digest = backlog_doc.sha256_text(baseline)
            new_digest = backlog_doc.update_meta(
                path, {"T1": {"status": "done"}}, expected_sha256=digest,
                backup_dir=Path(tmp) / ".backup")
            self.assertNotEqual(new_digest, digest)
            meta_read = backlog_doc.read_meta(path)
            self.assertEqual(meta_read["items"]["T1"]["status"], "done")
            self.assertTrue(any((Path(tmp) / ".backup").iterdir()))
            with self.assertRaises(backlog_doc.BacklogCASError):
                backlog_doc.update_meta(
                    path, {"T1": {"status": "doing"}}, expected_sha256="bad",
                    backup_dir=Path(tmp) / ".backup")


if __name__ == "__main__":
    unittest.main()
