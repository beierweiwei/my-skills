#!/usr/bin/env python3
"""T176 B 段：台账机械化。

B1 plan-status --write：Phase 全部 todo 勾选且非终态 → 回填 complete；
有条目未勾选/⏸ 或已 complete → 不动；portfolio 不改；Next Step 全为终态措辞
但阶段未完成 → 只 stderr 提醒，不改人工文本。
B2 crew-msg write --ticket：从工单生成回执骨架（task 补齐、
summary 占位、不臆造结论）。
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))


def _load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


ps = _load("plan_status_t176", "plan-status.py")
crew_msg_module = _load("crew_msg_t176", "crew-msg.py")


def run_main(module, argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = module.main(argv)
    return code, out.getvalue(), err.getvalue()


FLOW = """# Flow A

## Next Step
{next_step}

## Phases

### Phase 1: 完成项
- [x] a
- [x] b
- **Status:** pending

### Phase 2: 进行中
- [x] c
- [ ] d
- **Status:** in_progress
"""

PORTFOLIO = """# Portfolio

## Backlog

| # | 目标 | P | 依赖 | 阻塞 |
|---|---|---|---|---|

## Phases

### Phase 1: 流
- [x] 完成
- **Status:** pending
"""


class PlanBackfillTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="t176-ledger-"))
        planning = self.tmp / ".planning"
        (planning / "flow").mkdir(parents=True)
        (planning / "portfolio").mkdir()
        (planning / "orchestration.json").write_text(
            json.dumps({"board": {"path": "docs/进度追踪.md"}}), encoding="utf-8")
        (planning / "portfolio" / "task_plan.md").write_text(
            PORTFOLIO, encoding="utf-8")
        self.flow = planning / "flow" / "task_plan.md"
        self.flow.write_text(FLOW.format(next_step="- 继续 Phase 2"),
                             encoding="utf-8")

    def test_backfills_completed_phase_only(self):
        code, _out, _err = run_main(ps, ["--root", str(self.tmp), "--write"])
        self.assertEqual(0, code)
        text = self.flow.read_text(encoding="utf-8")
        phase1 = text.split("### Phase 1", 1)[1].split("### Phase 2", 1)[0]
        phase2 = text.split("### Phase 2", 1)[1]
        self.assertIn("**Status:** complete", phase1)
        self.assertIn("**Status:** in_progress", phase2)
        portfolio = (self.tmp / ".planning" / "portfolio" /
                     "task_plan.md").read_text(encoding="utf-8")
        self.assertIn("**Status:** pending", portfolio)  # portfolio 不回填

    def test_next_step_terminal_warning_without_edit(self):
        self.flow.write_text(FLOW.format(next_step="- ✅ 已完成 Phase 2"),
                             encoding="utf-8")
        code, _out, err = run_main(ps, ["--root", str(self.tmp), "--write"])
        self.assertEqual(0, code)
        self.assertIn("Next Step", err)
        # 人工文本不被覆盖
        self.assertIn("- ✅ 已完成 Phase 2", self.flow.read_text(encoding="utf-8"))

    def test_no_backfill_when_todo_open(self):
        self.flow.write_text(
            "# Flow A\n\n## Phases\n\n### Phase 1: 待办\n- [x] a\n- [ ] b\n"
            "- **Status:** pending\n", encoding="utf-8")
        run_main(ps, ["--root", str(self.tmp), "--write"])
        self.assertIn("**Status:** pending",
                      self.flow.read_text(encoding="utf-8"))


class TicketSkeletonTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="t176-ticket-"))
        self.crew = self.tmp / ".git" / "crew"
        self.crew.mkdir(parents=True, exist_ok=True)
        self.ticket = self.tmp / "ticket.json"
        self.ticket.write_text(json.dumps({
            "task": "T-9", "files": ["scripts/a.py", "scripts/b.py"],
        }), encoding="utf-8")

    def _write(self, *extra):
        argv = ["write", "--from", "builder-1", "--runtime", "claude",
                "--status", "done", "--ticket", str(self.ticket),
                "--ref", "backlog:T-9", "--completion", "complete",
                "--evidence", "commit:abc1234", "--crew-dir", str(self.crew),
                *extra]
        return run_main(crew_msg_module, argv)

    def _receipt(self) -> dict:
        files = sorted((self.crew / "inbox").glob("*.json"))
        return json.loads(files[-1].read_text(encoding="utf-8"))

    def test_ticket_fills_task_only(self):
        # T242：--ticket 只补 task；回执不再写 changed_files。
        code, _out, err = self._write()
        self.assertEqual(0, code, err)
        receipt = self._receipt()
        self.assertEqual("T-9", receipt["task"])
        self.assertNotIn("changed_files", receipt)
        self.assertEqual("<待填写>", receipt["summary"])
        self.assertEqual("done", receipt["status"])

    def test_cli_worktree_branch_written(self):
        # T242：提交定位只写 commit + 可选 worktree/branch。
        code, _out, err = self._write("--commit", "abc1234",
                                      "--worktree", "/tmp/wt", "--branch", "main")
        self.assertEqual(0, code, err)
        receipt = self._receipt()
        self.assertEqual("abc1234", receipt["commit"])
        self.assertEqual("/tmp/wt", receipt["worktree"])
        self.assertEqual("main", receipt["branch"])
        self.assertNotIn("changed_files", receipt)

    def test_missing_ticket_rc1(self):
        code, _out, err = run_main(crew_msg_module, [
            "write", "--from", "b", "--runtime", "claude", "--status", "done",
            "--ticket", str(self.tmp / "nope.json"), "--crew-dir", str(self.crew)])
        self.assertEqual(1, code)
        self.assertIn("工单不存在", err)


if __name__ == "__main__":
    unittest.main(verbosity=2)
