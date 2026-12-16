#!/usr/bin/env python3
"""T83/T97：`crew-bug.py add` 一键 FB→T（feedback + Backlog 原子追加）+ 老化提醒。

正例：自动 ID、显式 ID、dry-run；
反例：重复 FB ID / 重复目标 ID / 缺字段 / 非法优先级 / 缺表段——rc=2 且零写入；
老化：`backlog_doc.stale_feedback` 与 guard 日志 warn。
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
BUG = SCRIPTS / "crew-bug.py"

sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(SCRIPTS))
from test_crew_guard import EMPTY_PORTFOLIO, EMPTY_STREAM, GuardTestBase  # noqa: E402

from crew_cli.docmodel import backlog_doc as backlog_doc  # noqa: E402


def _load_bug():
    spec = _support.spec_from_file_location("crew_bug_t83", BUG)
    module = importlib.util.module_from_spec(spec)
    sys.modules["crew_bug_t83"] = module
    spec.loader.exec_module(module)
    return module


bug = _load_bug()

FEEDBACK = """# 编排体系自学习反馈

## 流程反馈（复盘信箱）

| ID | 场景/问题 | 影响 | 建议（文件+条目） | 预判去向 | 上报者 | 日期 | 状态 | 去向 |
|---|---|---|---|---|---|---|---|---|
| FB-001 | 已存在的问题 | 影响A | 建议A | T1 | helm | 2026-11-29 | 已转 T1 | T1 |

## 历史叙事（只读）
"""

BACKLOG = """# Task Plan: 总览

## Backlog

| # | 目标 | P | 依赖 | 阻塞 |
|---|---|---|---|---|
| T1 | 已有任务 | P1 | - | - |

## 最近完成
"""


class CrewBugTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "repo"
        (self.root / ".planning/portfolio").mkdir(parents=True)
        (self.root / ".planning/orchestration.json").write_text(json.dumps({
            "projectName": "probe", "portfolioDir": ".planning/portfolio",
            "backlog": {"agentPrefix": "T"},
        }), encoding="utf-8")
        self.feedback = self.root / ".planning/portfolio/feedback.md"
        self.backlog = self.root / ".planning/portfolio/task_plan.md"
        self.feedback.write_text(FEEDBACK, encoding="utf-8")
        self.backlog.write_text(BACKLOG, encoding="utf-8")

    def run_bug(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [*_support.script_argv(BUG), "add", "--root", str(self.root), *args],
            capture_output=True, text=True)

    def texts(self) -> tuple[str, str]:
        return (self.feedback.read_text(encoding="utf-8"),
                self.backlog.read_text(encoding="utf-8"))


class CrewBugAddTest(CrewBugTestBase):
    def test_auto_ids_append_both_tables(self):
        proc = self.run_bug("--title", "新问题", "--evidence", "影响B",
                            "--priority", "P2")
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertIn("FB-002 → T2", proc.stdout)
        feedback, backlog = self.texts()
        self.assertIn("| FB-002 | 新问题 | 影响B |", feedback)
        self.assertIn("| T2 | 新问题（FB-002） | P2 |", backlog)
        self.assertIn("| 已转 T2 | T2 |", feedback)

    def test_explicit_ids_and_dry_run(self):
        before = self.texts()
        dry = self.run_bug("--title", "预演", "--evidence", "影响C",
                           "--priority", "P1", "--target", "T9",
                           "--feedback-id", "FB-009", "--dry-run")
        self.assertEqual(0, dry.returncode, dry.stderr)
        self.assertIn("FB-009 → T9", dry.stdout)
        self.assertEqual(before, self.texts())  # dry-run 零写入

        proc = self.run_bug("--title", "预演", "--evidence", "影响C",
                            "--priority", "P1", "--target", "T9",
                            "--feedback-id", "FB-009")
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertIn("FB-009", self.feedback.read_text(encoding="utf-8"))
        self.assertIn("| T9 |", self.backlog.read_text(encoding="utf-8"))

    def test_duplicate_feedback_id_rejected(self):
        before = self.texts()
        proc = self.run_bug("--title", "重复", "--evidence", "影响",
                            "--priority", "P1", "--feedback-id", "FB-001")
        self.assertEqual(2, proc.returncode)
        self.assertIn("feedback ID 重复", proc.stderr)
        self.assertEqual(before, self.texts())

    def test_duplicate_target_rejected(self):
        before = self.texts()
        proc = self.run_bug("--title", "重复", "--evidence", "影响",
                            "--priority", "P1", "--target", "T1")
        self.assertEqual(2, proc.returncode)
        self.assertIn("目标 ID 重复", proc.stderr)
        self.assertEqual(before, self.texts())

    def test_missing_field_rejected(self):
        before = self.texts()
        proc = self.run_bug("--title", "", "--evidence", "影响",
                            "--priority", "P1")
        self.assertEqual(2, proc.returncode)
        self.assertIn("缺必填字段：--title", proc.stderr)
        self.assertEqual(before, self.texts())

    def test_invalid_priority_rejected(self):
        proc = self.run_bug("--title", "x", "--evidence", "y", "--priority", "P9")
        self.assertEqual(2, proc.returncode)
        self.assertIn("P0–P3", proc.stderr)

    def test_missing_section_rejected_without_write(self):
        self.feedback.write_text("# 无表\n", encoding="utf-8")
        proc = self.run_bug("--title", "x", "--evidence", "y", "--priority", "P1")
        self.assertEqual(2, proc.returncode)
        self.assertIn("流程反馈", proc.stderr)
        self.assertEqual("# 无表\n", self.feedback.read_text(encoding="utf-8"))


REAL_LAYOUT = """# 编排体系自学习反馈

## 流程反馈（复盘信箱）

| ID | 场景/问题 | 影响 | 建议（文件+条目） | 预判去向 | 上报者 | 日期 | 状态 | 去向 |
|---|---|---|---|---|---|---|---|---|

## 历史叙事（只读）

## F-001 一条旧叙事

正文。

| FB-063 | 旧行在 section 外 | 影响 | 建议 | 待定 | a | 2020-01-01 | 待复盘 |  |
| FB-080 | 已转行 | 影响 | 建议 | T104 | a | 2026-11-29 | 已转 T104 | T104 |
"""


class RealLayoutParseTest(CrewBugTestBase):
    """P1-2：真实台账把 FB 行追加在 `## 历史叙事` 之后，解析不得返回 0 行。"""

    def test_rows_outside_section_are_parsed_and_stale(self):
        rows = backlog_doc.parse_feedback_text(REAL_LAYOUT)
        self.assertEqual(["FB-063", "FB-080"], [row.id for row in rows])
        self.assertEqual(["FB-063"],
                         [row.id for row in backlog_doc.stale_feedback(rows)])

    def test_duplicate_tail_id_rejected_by_cli(self):
        self.feedback.write_text(REAL_LAYOUT, encoding="utf-8")
        proc = self.run_bug("--title", "重复", "--evidence", "影响",
                            "--priority", "P1", "--feedback-id", "FB-080")
        self.assertEqual(2, proc.returncode)
        self.assertIn("feedback ID 重复", proc.stderr)
        self.assertEqual(REAL_LAYOUT, self.feedback.read_text(encoding="utf-8"))


class WriteAllRollbackTest(CrewBugTestBase):
    """P2-1：第二写失败回滚第一写；回滚再失败必须显式报半写。"""

    def plan(self) -> dict:
        args = argparse.Namespace(
            title="回滚", evidence="影响", priority="P1", target=None,
            reporter="tester", suggestion=None, feedback_id=None,
            root=str(self.root), dry_run=False)
        return bug.build(args, self.root)

    def test_second_write_failure_rolls_back_first(self):
        plan = self.plan()
        calls: list[Path] = []

        def fake(path, text, **kwargs):
            calls.append(Path(path))
            if len(calls) == 2:
                raise OSError("backlog boom")
            Path(path).write_text(text, encoding="utf-8")

        with mock.patch.object(bug.crew_util, "atomic_write_text",
                               side_effect=fake):
            with self.assertRaises(OSError):
                bug.write_all(plan)
        self.assertEqual(3, len(calls))
        self.assertEqual(plan["feedback_text"],
                         self.feedback.read_text(encoding="utf-8"))
        self.assertEqual(plan["backlog_text"],
                         self.backlog.read_text(encoding="utf-8"))

    def test_rollback_failure_reports_half_write(self):
        plan = self.plan()
        calls: list[Path] = []

        def fake(path, text, **kwargs):
            calls.append(Path(path))
            if len(calls) >= 2:
                raise OSError("写失败" if len(calls) == 2 else "rollback boom")
            Path(path).write_text(text, encoding="utf-8")

        with mock.patch.object(bug.crew_util, "atomic_write_text",
                               side_effect=fake):
            with self.assertRaises(bug.BugError) as ctx:
                bug.write_all(plan)
        message = str(ctx.exception)
        self.assertIn("半写", message)
        self.assertIn("回滚错误", message)


class FeedbackAgingTest(unittest.TestCase):
    def test_stale_feedback_selection(self):
        rows = backlog_doc.parse_feedback_text(
            "## 流程反馈（复盘信箱）\n\n"
            "| ID | 场景/问题 | 影响 | 建议（文件+条目） | 预判去向 | 上报者 | 日期 | 状态 | 去向 |\n"
            "|---|---|---|---|---|---|---|---|---|\n"
            "| FB-001 | 老 | x | y | 待定 | a | 2020-01-01 | 待复盘 |  |\n"
            "| FB-002 | 新 | x | y | 待定 | a | 2099-01-01 | 待复盘 |  |\n"
            "| FB-003 | 已转 | x | y | T9 | a | 2020-01-01 | 已转 T9 | T9 |\n")
        stale = backlog_doc.stale_feedback(rows, days=7)
        self.assertEqual(["FB-001"], [row.id for row in stale])


class GuardFeedbackAgingLogTest(GuardTestBase):
    def test_stale_feedback_logs_warn_once(self):
        self.write_fixture(stream=EMPTY_STREAM, portfolio=EMPTY_PORTFOLIO)
        feedback = self.root / ".planning/portfolio/feedback.md"
        feedback.write_text(
            "## 流程反馈（复盘信箱）\n\n"
            "| ID | 场景/问题 | 影响 | 建议（文件+条目） | 预判去向 | 上报者 | 日期 | 状态 | 去向 |\n"
            "|---|---|---|---|---|---|---|---|---|\n"
            "| FB-100 | 老 | x | y | 待定 | a | 2020-01-01 | 待复盘 |  |\n",
            encoding="utf-8")
        guard = self.make_guard()
        guard.run_once()
        guard.run_once()
        hits = [line for line in self.logs if "反馈老化：FB-100" in line]
        self.assertEqual(1, len(hits))


if __name__ == "__main__":
    unittest.main(verbosity=2)
