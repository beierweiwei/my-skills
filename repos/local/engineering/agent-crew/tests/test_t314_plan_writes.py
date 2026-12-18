#!/usr/bin/env python3
"""T314：plan/backlog/feedback 统一写命令（5 组）成功、校验、边界与原子写。"""

from __future__ import annotations

import importlib.util
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

spec = _support.spec_from_file_location("crew_ops_t314",
                                        SCRIPTS / "crew-ops.py")
ops = importlib.util.module_from_spec(spec)
sys.modules["crew_ops_t314"] = ops
spec.loader.exec_module(ops)

from crew_cli.ops import ops_ext as crew_ops_ext  # noqa: E402
from crew_cli.ops import plan_write as crew_plan_write  # noqa: E402

PLAN = """# Demo Plan

## Goal
goal line

## Next Step

- old step

## Phases

### Phase 1: build
- owner: builder
- [ ] item one
- **Status:** pending

### Phase 2: verify
- owner: reviewer
- [ ] item two
- **Status:** pending

## Decisions Made

| Decision | Rationale |
|----------|-----------|
| old decision | old rationale |

## Errors Encountered

| Error | Resolution |
|-------|------------|
| old err | old res |

## Done
done body
"""

EMPTY_ERRORS = PLAN.replace(
    "| old err | old res |\n", "")

PORTFOLIO = """# Task Plan: 总览

## Goal
portfolio goal

## Backlog

| # | 目标 | P | 依赖 | 阻塞 |
|---|---|---|---|---|
| T1 | existing task | P1 | - | - |

## 最近完成
none
"""

FEEDBACK = """# 编排体系自学习反馈

## 流程反馈（复盘信箱）

| ID | 场景/问题 | 影响 | 建议（文件+条目） | 预判去向 | 上报者 | 日期 | 状态 | 去向 |
|---|---|---|---|---|---|---|---|---|
| FB-001 | 场景A | 影响A | 建议A | 改规则 R5 | helm | 2026-12-01 | 待复盘 | - |

## Bug 工单（历史，只读）

| ID | 场景/问题 | 状态 |
|---|---|---|
| FB-002 | 冻结行 | 待复盘 |
"""


def run_ops(root: Path, *argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = ops.main(["--root", str(root), *argv])
    return code, out.getvalue(), err.getvalue()


def make_flow(root: Path, name: str = "demo", body: str = PLAN,
              filename: str = "task_plan.md") -> Path:
    folder = root / ".planning" / name
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / filename
    path.write_text(body, encoding="utf-8")
    return path


class PlanWriteBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.plan = make_flow(self.root)
        self.portfolio = make_flow(self.root, "portfolio", PORTFOLIO)
        feedback = make_flow(self.root, "portfolio", FEEDBACK,
                             filename="feedback.md")
        self.feedback = feedback


class PhaseStatusTest(PlanWriteBase):
    def test_update_by_number_and_name_preserves_rest(self):
        code, out, err = run_ops(self.root, "plan", "phase-status",
                                 "--flow", "demo", "--phase", "1",
                                 "--status", "in_progress")
        self.assertEqual(0, code, err)
        self.assertIn("build: in_progress", out)
        text = self.plan.read_text(encoding="utf-8")
        self.assertIn("### Phase 1: build\n- owner: builder\n- [ ] item one\n"
                      "- **Status:** in_progress\n", text)
        self.assertIn("### Phase 2: verify\n- owner: reviewer\n"
                      "- [ ] item two\n- **Status:** pending\n", text)
        self.assertIn("## Done\ndone body\n", text)
        self.assertIn("| old decision | old rationale |", text)
        code, _, err = run_ops(self.root, "plan", "phase-status",
                               "--flow", "demo", "--phase", "verify",
                               "--status", "complete")
        self.assertEqual(0, code, err)
        self.assertIn("- **Status:** complete\n",
                      self.plan.read_text(encoding="utf-8"))

    def test_invalid_status_or_phase_no_write(self):
        original = self.plan.read_text(encoding="utf-8")
        for status in ("done", "", "pending\ncomplete"):
            code, _, err = run_ops(self.root, "plan", "phase-status",
                                   "--flow", "demo", "--phase", "1",
                                   "--status", status)
            self.assertNotEqual(0, code, repr(status))
            self.assertTrue(err.strip())
            self.assertEqual(original, self.plan.read_text(encoding="utf-8"))
        for phase in ("9", "absent"):
            code, _, err = run_ops(self.root, "plan", "phase-status",
                                   "--flow", "demo", "--phase", phase,
                                   "--status", "complete")
            self.assertNotEqual(0, code, repr(phase))
            self.assertIn("未找到 Phase", err)
            self.assertEqual(original, self.plan.read_text(encoding="utf-8"))

    def test_duplicate_status_and_duplicate_phase_rejected(self):
        dup_status = PLAN.replace(
            "- **Status:** pending\n\n### Phase 2",
            "- **Status:** pending\n- **Status:** pending\n\n### Phase 2")
        p1 = make_flow(self.root, "dupst", dup_status)
        original = p1.read_text(encoding="utf-8")
        code, _, err = run_ops(self.root, "plan", "phase-status",
                               "--flow", "dupst", "--phase", "1",
                               "--status", "complete")
        self.assertNotEqual(0, code)
        self.assertIn("恰好 1 行", err)
        self.assertEqual(original, p1.read_text(encoding="utf-8"))
        dup_phase = PLAN.replace("### Phase 2: verify", "### Phase 1: verify")
        p2 = make_flow(self.root, "dupph", dup_phase)
        original2 = p2.read_text(encoding="utf-8")
        code, _, err = run_ops(self.root, "plan", "phase-status",
                               "--flow", "dupph", "--phase", "1",
                               "--status", "complete")
        self.assertNotEqual(0, code)
        self.assertIn("匹配到 2 个", err)
        self.assertEqual(original2, p2.read_text(encoding="utf-8"))


class DecisionAndErrorTest(PlanWriteBase):
    def test_decision_append_and_delegated_marker(self):
        code, out, err = run_ops(self.root, "plan", "decision", "--flow",
                                 "demo", "--decision", "d1",
                                 "--rationale", "r1")
        self.assertEqual(0, code, err)
        self.assertIn("| d1 | r1 |", out)
        code, _, err = run_ops(self.root, "plan", "decision", "--flow",
                               "demo", "--decision", "d2 | pipe",
                               "--rationale", "r2", "--delegated")
        self.assertEqual(0, code, err)
        text = self.plan.read_text(encoding="utf-8")
        self.assertIn("| d1 | r1 |\n", text)
        self.assertIn("| d2 ／ pipe（代决（可覆盖）） | r2 |\n", text)
        self.assertIn("| old decision | old rationale |", text)
        self.assertIn("## Errors Encountered\n\n| Error | Resolution |\n"
                      "|-------|------------|\n| old err | old res |", text)
        self.assertIn("## Done\ndone body\n", text)

    def test_decision_validation_and_missing_section(self):
        original = self.plan.read_text(encoding="utf-8")
        for argv in (
            ["--decision", "", "--rationale", "r"],
            ["--decision", "line1\nline2", "--rationale", "r"],
            ["--decision", "d", "--rationale", ""],
        ):
            code, _, err = run_ops(self.root, "plan", "decision", "--flow",
                                   "demo", *argv)
            self.assertNotEqual(0, code, argv)
            self.assertEqual(original, self.plan.read_text(encoding="utf-8"))
        no_sec = make_flow(self.root, "nosec", "# Plan\n\n## Goal\ng\n")
        code, _, err = run_ops(self.root, "plan", "decision", "--flow",
                               "nosec", "--decision", "d", "--rationale", "r")
        self.assertNotEqual(0, code)
        self.assertIn("Decisions Made", err)
        self.assertEqual("# Plan\n\n## Goal\ng\n",
                         no_sec.read_text(encoding="utf-8"))

    def test_error_record_and_none(self):
        code, out, err = run_ops(self.root, "plan", "error", "--flow",
                                 "demo", "--error", "e1",
                                 "--resolution", "fixed")
        self.assertEqual(0, code, err)
        text = self.plan.read_text(encoding="utf-8")
        self.assertIn("| old err | old res |\n| e1 | fixed |\n", text)
        self.assertIn("## Decisions Made\n\n| Decision | Rationale |\n"
                      "|----------|-----------|\n| old decision | old rationale |", text)

        empty = make_flow(self.root, "empty", EMPTY_ERRORS)
        code, out, err = run_ops(self.root, "plan", "error", "--flow",
                                 "empty", "--none")
        self.assertEqual(0, code, err)
        self.assertIn("| 无 | - |", out)
        text_e = empty.read_text(encoding="utf-8")
        self.assertIn("|-------|------------|\n| 无 | - |\n", text_e)
        self.assertNotIn("待记录", text_e)
        self.assertIn("## Done\ndone body\n", text_e)

    def test_error_none_with_placeholder_and_rejections(self):
        placeholder = make_flow(
            self.root, "ph",
            PLAN.replace("| old err | old res |", "| 待记录 | 待记录 |"))
        code, _, err = run_ops(self.root, "plan", "error", "--flow", "ph",
                               "--none")
        self.assertEqual(0, code, err)
        text = placeholder.read_text(encoding="utf-8")
        self.assertIn("| 无 | - |\n", text)
        self.assertNotIn("待记录", text)
        self.assertNotIn("| old err | old res |", text)
        # 已有真实错误时 --none 拒绝
        original = self.plan.read_text(encoding="utf-8")
        code, _, err = run_ops(self.root, "plan", "error", "--flow", "demo",
                               "--none")
        self.assertNotEqual(0, code)
        self.assertIn("已有错误记录", err)
        self.assertEqual(original, self.plan.read_text(encoding="utf-8"))
        # 待记录占位/缺字段/混用均拒绝且不写盘
        empty = make_flow(self.root, "empty2", EMPTY_ERRORS)
        orig_e = empty.read_text(encoding="utf-8")
        for argv in (
            ["--error", "待记录", "--resolution", "x"],
            ["--error", "e", "--resolution", "待记录"],
            ["--error", "e"],
            ["--none", "--error", "e"],
        ):
            code, _, _ = run_ops(self.root, "plan", "error", "--flow",
                                 "empty2", *argv)
            self.assertNotEqual(0, code, argv)
            self.assertEqual(orig_e, empty.read_text(encoding="utf-8"))


class BacklogTest(PlanWriteBase):
    def test_defer_auto_id_and_accept(self):
        code, out, err = run_ops(self.root, "backlog", "defer", "--flow",
                                 "portfolio", "--target", "e2e 验证",
                                 "--source", "T300 回执")
        self.assertEqual(0, code, err)
        self.assertIn("T2", out)
        text = self.portfolio.read_text(encoding="utf-8")
        row = "| T2 | [待验] e2e 验证（来源：T300 回执） | P2 | - | - |"
        self.assertIn(row, text)
        self.assertIn("| T1 | existing task | P1 | - | - |", text)
        code, out, err = run_ops(self.root, "backlog", "accept", "--flow",
                                 "portfolio", "--id", "T2",
                                 "--date", "2026-12-17")
        self.assertEqual(0, code, err)
        self.assertIn("已验收（2026-12-17）", out)
        text2 = self.portfolio.read_text(encoding="utf-8")
        self.assertIn(
            "| T2 | [待验] e2e 验证（来源：T300 回执） | P2 | - | "
            "已验收（2026-12-17） |", text2)
        self.assertIn("## 最近完成\nnone\n", text2)
        code, _, err = run_ops(self.root, "backlog", "accept", "--flow",
                               "portfolio", "--id", "T2")
        self.assertNotEqual(0, code)
        self.assertIn("已勾销", err)

    def test_defer_validation_and_missing_section(self):
        original = self.portfolio.read_text(encoding="utf-8")
        for argv in (
            ["--target", "", "--source", "T1"],
            ["--target", "x", "--source", ""],
            ["--target", "x\nx", "--source", "T1"],
            ["--target", "x", "--source", "T1", "--id", "T1"],
            ["--target", "x", "--source", "T1", "--priority", "P9"],
            ["--target", "x", "--source", "T1", "--id", "X9"],
        ):
            code, _, err = run_ops(self.root, "backlog", "defer", "--flow",
                                   "portfolio", *argv)
            self.assertNotEqual(0, code, argv)
            self.assertTrue(err.strip())
            self.assertEqual(original,
                             self.portfolio.read_text(encoding="utf-8"))
        # 非 [待验] 行拒绝勾销
        code, _, err = run_ops(self.root, "backlog", "accept", "--flow",
                               "portfolio", "--id", "T1")
        self.assertNotEqual(0, code)
        self.assertIn("[待验]", err)
        self.assertEqual(original, self.portfolio.read_text(encoding="utf-8"))
        code, _, err = run_ops(self.root, "backlog", "accept", "--flow",
                               "portfolio", "--id", "T9")
        self.assertNotEqual(0, code)
        self.assertIn("未找到 Backlog 行", err)
        no_backlog = make_flow(self.root, "nob", "# Plan\n\n## Goal\ng\n")
        code, _, err = run_ops(self.root, "backlog", "defer", "--flow",
                               "nob", "--target", "t", "--source", "s")
        self.assertNotEqual(0, code)
        self.assertIn("Backlog", err)
        self.assertEqual("# Plan\n\n## Goal\ng\n",
                         no_backlog.read_text(encoding="utf-8"))
        # 非法日期不写盘
        code, _, err = run_ops(self.root, "backlog", "defer", "--flow",
                               "portfolio", "--target", "t", "--source", "s",
                               "--id", "T3")
        self.assertEqual(0, code, err)
        before = self.portfolio.read_text(encoding="utf-8")
        code, _, err = run_ops(self.root, "backlog", "accept", "--flow",
                               "portfolio", "--id", "T3", "--date", "2026-13-40")
        self.assertNotEqual(0, code)
        self.assertEqual(before, self.portfolio.read_text(encoding="utf-8"))


class FeedbackTest(PlanWriteBase):
    def test_update_status_and_target_preserves_other_rows(self):
        code, out, err = run_ops(self.root, "feedback", "update", "--flow",
                                 "portfolio", "--id", "FB-001",
                                 "--status", "已批实施中",
                                 "--target", "已批 → T315")
        self.assertEqual(0, code, err)
        self.assertIn("status=已批实施中", out)
        text = self.feedback.read_text(encoding="utf-8")
        self.assertIn(
            "| FB-001 | 场景A | 影响A | 建议A | 改规则 R5 | helm | 2026-12-01 | "
            "已批实施中 | 已批 → T315 |", text)
        self.assertIn("| FB-002 | 冻结行 | 待复盘 |", text)  # Bug 表未动
        code, _, err = run_ops(self.root, "feedback", "update", "--flow",
                               "portfolio", "--id", "FB-001",
                               "--status", "已闭环",
                               "--target", "已改 references/receipts.md:R5（commit abc1234）")
        self.assertEqual(0, code, err)
        self.assertIn("已闭环 | 已改 references/receipts.md:R5（commit abc1234） |",
                      self.feedback.read_text(encoding="utf-8"))

    def test_invalid_status_target_and_frozen_section(self):
        original = self.feedback.read_text(encoding="utf-8")
        for argv in (
            ["--status", "非法"],
            ["--target", "随便写"],
            ["--target", "已批 →"],
            ["--target", "归档"],
            ["--status", "已闭环"],
            [],
        ):
            code, _, err = run_ops(self.root, "feedback", "update", "--flow",
                                   "portfolio", "--id", "FB-001", *argv)
            self.assertNotEqual(0, code, argv)
            self.assertTrue(err.strip())
            self.assertEqual(original, self.feedback.read_text(encoding="utf-8"))
        # 冻结 Bug 表 ID 不可改
        code, _, err = run_ops(self.root, "feedback", "update", "--flow",
                               "portfolio", "--id", "FB-002",
                               "--status", "已闭环",
                               "--target", "转_correct")
        self.assertNotEqual(0, code)
        self.assertIn("未找到 feedback 行", err)
        self.assertEqual(original, self.feedback.read_text(encoding="utf-8"))
        # 目标 ID 不存在
        code, _, err = run_ops(self.root, "feedback", "update", "--flow",
                               "portfolio", "--id", "FB-999",
                               "--status", "已转出")
        self.assertNotEqual(0, code)
        self.assertEqual(original, self.feedback.read_text(encoding="utf-8"))


CHAIN = """# Chain Plan

## Goal
chain goal

## 业务链

| 节点 | 状态 | 说明 |
|---|---|---|
| 节点A | [ ] | 还没做 |
| 节点B | ⏸ | 待拍板 |

### 节点A todo

- [ ] 做A一
- [x] 做A二
- [ ] ⏸ 等拍板（待 Captain）

### 节点B todo

- [ ] 做B一

## Done
chain body
"""


class ChainAndTodoTest(PlanWriteBase):
    def test_chain_status_update_and_rejections(self):
        path = make_flow(self.root, "chain", CHAIN)
        code, out, err = run_ops(self.root, "plan", "chain-status", "--flow",
                                 "chain", "--node", "节点A", "--status", "[x]")
        self.assertEqual(0, code, err)
        self.assertIn("节点A: [x]", out)
        text = path.read_text(encoding="utf-8")
        self.assertIn("| 节点A | [x] | 还没做 |", text)
        self.assertIn("| 节点B | ⏸ | 待拍板 |", text)
        self.assertIn("## Done\nchain body\n", text)
        code, _, err = run_ops(self.root, "plan", "chain-status", "--flow",
                               "chain", "--node", "节点A",
                               "--status", "captain")
        self.assertEqual(0, code, err)
        self.assertIn("| 节点A | ⏸ | 还没做 |",
                      path.read_text(encoding="utf-8"))
        original = path.read_text(encoding="utf-8")
        for node, status in (("节点X", "[x]"), ("节点A", "bad")):
            code, _, err = run_ops(self.root, "plan", "chain-status", "--flow",
                                   "chain", "--node", node, "--status", status)
            self.assertNotEqual(0, code)
            self.assertEqual(original, path.read_text(encoding="utf-8"))
        dup = make_flow(self.root, "chaindup",
                        CHAIN.replace("| 节点B | ⏸ | 待拍板 |",
                                      "| 节点A | ⏸ | 待拍板 |"))
        original_dup = dup.read_text(encoding="utf-8")
        code, _, err = run_ops(self.root, "plan", "chain-status", "--flow",
                               "chaindup", "--node", "节点A",
                               "--status", "[x]")
        self.assertNotEqual(0, code)
        self.assertIn("出现 2 次", err)
        self.assertEqual(original_dup, dup.read_text(encoding="utf-8"))
        missing = make_flow(self.root, "nochain", "# Plan\n\n## Goal\ng\n")
        code, _, err = run_ops(self.root, "plan", "chain-status", "--flow",
                               "nochain", "--node", "A", "--status", "[x]")
        self.assertNotEqual(0, code)
        self.assertIn("业务链", err)
        self.assertEqual("# Plan\n\n## Goal\ng\n",
                         missing.read_text(encoding="utf-8"))

    def test_todo_check_and_captain_marker(self):
        path = make_flow(self.root, "chain", CHAIN)
        code, out, err = run_ops(self.root, "plan", "todo", "--flow", "chain",
                                 "--node", "节点A", "--item", "做A一",
                                 "--state", "done")
        self.assertEqual(0, code, err)
        self.assertIn("- [x] 做A一", out)
        text = path.read_text(encoding="utf-8")
        self.assertIn("### 节点A todo\n\n- [x] 做A一\n- [x] 做A二\n"
                      "- [ ] ⏸ 等拍板（待 Captain）\n", text)
        self.assertIn("### 节点B todo\n\n- [ ] 做B一\n", text)
        code, _, err = run_ops(self.root, "plan", "todo", "--flow", "chain",
                               "--node", "节点A", "--item", "等拍板",
                               "--state", "captain")
        self.assertEqual(0, code, err)
        self.assertIn("- [ ] ⏸ 等拍板（待 Captain）\n",
                      path.read_text(encoding="utf-8"))
        code, _, err = run_ops(self.root, "plan", "todo", "--flow", "chain",
                               "--node", "节点B", "--item", "做B一",
                               "--state", "captain")
        self.assertEqual(0, code, err)
        text = path.read_text(encoding="utf-8")
        self.assertIn("### 节点B todo\n\n- [ ] ⏸ 做B一（待 Captain）\n",
                      text)
        code, _, err = run_ops(self.root, "plan", "todo", "--flow", "chain",
                               "--node", "节点B", "--item", "做B一",
                               "--state", "todo")
        self.assertEqual(0, code, err)
        text = path.read_text(encoding="utf-8")
        self.assertIn("### 节点B todo\n\n- [ ] 做B一\n", text)
        self.assertIn("| 节点A | [ ] | 还没做 |", text)
        self.assertIn("## Done\nchain body\n", text)

    def test_todo_boundaries_and_rejections(self):
        path = make_flow(self.root, "chain", CHAIN)
        original = path.read_text(encoding="utf-8")
        for argv in (
            ["--item", "不存在", "--state", "done"],
            ["--item", "做A", "--state", "done"],  # 匹配 2 条
            ["--item", "做A一", "--state", "bad"],
            ["--node", "节点Z", "--item", "做A一", "--state", "done"],
        ):
            code, _, err = run_ops(self.root, "plan", "todo", "--flow",
                                   "chain", *argv)
            self.assertNotEqual(0, code, argv)
            self.assertTrue(err.strip())
            self.assertEqual(original, path.read_text(encoding="utf-8"))
        no_chain = make_flow(self.root, "nochain2", "# Plan\n\n## Goal\ng\n")
        code, _, err = run_ops(self.root, "plan", "todo", "--flow", "nochain2",
                               "--item", "x", "--state", "done")
        self.assertNotEqual(0, code)
        self.assertIn("业务链", err)
        self.assertEqual("# Plan\n\n## Goal\ng\n",
                         no_chain.read_text(encoding="utf-8"))


class AtomicWriteTest(unittest.TestCase):
    def test_atomic_write_used_and_failure_keeps_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = make_flow(root)
            original = path.read_text(encoding="utf-8")
            target = crew_ops_ext.crew_util.atomic_write_text
            with mock.patch.object(crew_plan_write.crew_util,
                                   "atomic_write_text",
                                   wraps=target) as mocked:
                code, _, err = run_ops(root, "plan", "decision", "--flow",
                                       "demo", "--decision", "d",
                                       "--rationale", "r")
            self.assertEqual(0, code, err)
            self.assertEqual(1, mocked.call_count)
            self.assertFalse(list(path.parent.glob("*.tmp")))
            with mock.patch.object(crew_plan_write.crew_util,
                                   "atomic_write_text",
                                   side_effect=OSError("disk full")):
                code, _, err = run_ops(root, "plan", "decision", "--flow",
                                       "demo", "--decision", "d2",
                                       "--rationale", "r2")
            self.assertNotEqual(0, code)
            self.assertIn("写入失败", err)
            self.assertNotIn("| d2 |", path.read_text(encoding="utf-8"))
            self.assertIn("| d | r |", path.read_text(encoding="utf-8"))
            self.assertNotEqual(original, path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
