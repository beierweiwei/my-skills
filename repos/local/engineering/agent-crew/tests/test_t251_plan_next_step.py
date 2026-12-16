#!/usr/bin/env python3
"""T251：crew-ops plan next-step 写命令（追加/移除/整体设置 + 校验/原子写/回读）。"""

from __future__ import annotations

import importlib.util
import io
import subprocess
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

spec = _support.spec_from_file_location("crew_ops_t251",
                                              SCRIPTS / "crew-ops.py")
ops = importlib.util.module_from_spec(spec)
sys.modules["crew_ops_t251"] = ops
spec.loader.exec_module(ops)

from crew_cli.ops import ops_ext as crew_ops_ext  # noqa: E402

BASE = """# Demo Plan

## Goal
goal line

## Next Step

- old one
- old two

## Phases

### Phase 1: demo
- owner: test-owner
- [ ] item
**Status:** pending

## Done
done body
"""


def run_ops(root: Path, *argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = ops.main(["--root", str(root), *argv])
    return code, out.getvalue(), err.getvalue()


def run_brief(root: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [*_support.script_argv(SCRIPTS / "plan-status.py"),
         "--root", str(root), "--brief"],
        capture_output=True, text=True, check=False)


def make_flow(root: Path, name: str = "demo", *,
              filename: str = "task_plan.md", body: str = BASE) -> Path:
    folder = root / ".planning" / name
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / filename
    path.write_text(body, encoding="utf-8")
    return path


def next_step_entries(text: str) -> list[str]:
    lines = text.splitlines()
    start = lines.index("## Next Step")
    end = next((i for i in range(start + 1, len(lines))
                if lines[i].startswith("## ")), len(lines))
    return [line for line in lines[start + 1:end] if line.strip()]


class PlanNextStepWriteTest(unittest.TestCase):
    def test_append_preserves_sections_and_readback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = make_flow(root)
            code, out, err = run_ops(root, "plan", "next-step", "--flow", "demo",
                                     "--append", "new task")
            self.assertEqual(0, code, err)
            self.assertIn("- new task", out)
            text = path.read_text(encoding="utf-8")
            self.assertEqual(["- old one", "- old two", "- new task"],
                             next_step_entries(text))
            self.assertIn("## Goal\ngoal line", text)
            self.assertIn("## Phases\n\n### Phase 1: demo", text)
            self.assertIn("## Done\ndone body", text)
            self.assertTrue(text.endswith("\n"))
            code_s, out_s, _ = run_ops(root, "plan", "show", "--flow", "demo",
                                       "--section", "Next Step", "--full")
            self.assertEqual(0, code_s)
            self.assertIn("- new task", out_s)
            brief = run_brief(root)
            self.assertEqual(0, brief.returncode, brief.stderr)
            self.assertIn("old one", brief.stdout)

    def test_remove_by_substring_and_last_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = make_flow(root)
            code, out, err = run_ops(root, "plan", "next-step", "--flow", "demo",
                                     "--remove", "old one")
            self.assertEqual(0, code, err)
            self.assertNotIn("old one", out)
            self.assertEqual(["- old two"], next_step_entries(
                path.read_text(encoding="utf-8")))
            code, out, err = run_ops(root, "plan", "next-step", "--flow", "demo",
                                     "--remove", "- old two")
            self.assertEqual(0, code, err)
            self.assertIn("（空）", out)
            text = path.read_text(encoding="utf-8")
            self.assertEqual([], next_step_entries(text))
            self.assertIn("## Done\ndone body", text)
            code, _, err = run_ops(root, "plan", "next-step", "--flow", "demo",
                                   "--append", "after empty")
            self.assertEqual(0, code, err)
            self.assertEqual(["- after empty"],
                             next_step_entries(path.read_text(encoding="utf-8")))

    def test_set_replaces_entries_and_brief_readback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = make_flow(root)
            code, out, err = run_ops(root, "plan", "next-step", "--flow", "demo",
                                     "--set", "s1", "--set", "s2")
            self.assertEqual(0, code, err)
            self.assertIn("- s1", out)
            self.assertIn("- s2", out)
            text = path.read_text(encoding="utf-8")
            self.assertEqual(["- s1", "- s2"], next_step_entries(text))
            self.assertNotIn("old one", text)
            self.assertIn("## Done\ndone body", text)
            code_s, out_s, _ = run_ops(root, "plan", "show", "--flow", "demo",
                                       "--section", "Next Step", "--full")
            self.assertEqual(0, code_s)
            self.assertIn("- s1", out_s)
            brief = run_brief(root)
            self.assertEqual(0, brief.returncode, brief.stderr)
            self.assertIn("s1", brief.stdout)

    def test_plan_md_fallback_and_portfolio_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            portfolio = make_flow(root, "portfolio")
            legacy = make_flow(root, "legacy", filename="plan.md")
            code, _, err = run_ops(root, "plan", "next-step", "--flow",
                                   "portfolio", "--append", "p item")
            self.assertEqual(0, code, err)
            self.assertIn("- p item", next_step_entries(
                portfolio.read_text(encoding="utf-8")))
            code, _, err = run_ops(root, "plan", "next-step", "--flow", "legacy",
                                   "--append", "l item")
            self.assertEqual(0, code, err)
            self.assertIn("- l item", next_step_entries(
                legacy.read_text(encoding="utf-8")))

    def test_validation_errors_do_not_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = make_flow(root)
            original = path.read_text(encoding="utf-8")
            bad_entries = ("", "a\nb", "done ✅", "- [x] task", "x" * 201)
            for entry in bad_entries:
                code, _, err = run_ops(root, "plan", "next-step", "--flow",
                                       "demo", "--append", entry)
                self.assertEqual(1, code, repr(entry))
                self.assertTrue(err.strip(), repr(entry))
                self.assertEqual(original, path.read_text(encoding="utf-8"))
            code, _, err = run_ops(root, "plan", "next-step", "--flow", "demo",
                                   "--remove", "absent")
            self.assertEqual(1, code)
            self.assertIn("未找到", err)
            self.assertEqual(original, path.read_text(encoding="utf-8"))
            code, _, err = run_ops(root, "plan", "next-step", "--flow", "demo",
                                   "--remove", "old")
            self.assertEqual(1, code)
            self.assertIn("匹配到 2 条", err)
            self.assertEqual(original, path.read_text(encoding="utf-8"))
            eleven = [f"e{i}" for i in range(11)]
            argv = ["plan", "next-step", "--flow", "demo"]
            for item in eleven:
                argv.extend(["--set", item])
            code, _, err = run_ops(root, *argv)
            self.assertEqual(1, code)
            self.assertIn("上限 10 条", err)
            self.assertEqual(original, path.read_text(encoding="utf-8"))

    def test_append_over_limit_rejected_but_remove_cleans(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            body = "# Plan\n\n## Next Step\n\n" + "\n".join(
                f"- s{i}" for i in range(12)) + "\n\n## Done\nx\n"
            path = make_flow(root, body=body)
            original = path.read_text(encoding="utf-8")
            code, _, err = run_ops(root, "plan", "next-step", "--flow", "demo",
                                   "--append", "overflow")
            self.assertEqual(1, code)
            self.assertIn("上限 10 条", err)
            self.assertEqual(original, path.read_text(encoding="utf-8"))
            code, _, err = run_ops(root, "plan", "next-step", "--flow", "demo",
                                   "--remove", "s0")
            self.assertEqual(0, code, err)
            self.assertIn("提醒", err)
            self.assertEqual(11, len(next_step_entries(
                path.read_text(encoding="utf-8"))))

    def test_missing_flow_section_and_file_messages_have_next_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_flow(root)
            code, _, err = run_ops(root, "plan", "next-step", "--flow", "nope",
                                   "--append", "x")
            self.assertEqual(1, code)
            self.assertIn("下一步", err)
            self.assertIn("demo", err)
            code, _, err = run_ops(root, "plan", "next-step", "--flow", "../x",
                                   "--append", "x")
            self.assertEqual(1, code)
            self.assertIn("非法 flow", err)
            no_section = make_flow(root, "nosection",
                                   body="# Plan\n\n## Goal\ng\n")
            code, _, err = run_ops(root, "plan", "next-step", "--flow",
                                   "nosection", "--append", "x")
            self.assertEqual(1, code)
            self.assertIn("下一步", err)
            self.assertIn("Next Step", err)
            self.assertEqual("# Plan\n\n## Goal\ng\n",
                             no_section.read_text(encoding="utf-8"))

    def test_atomic_write_and_failure_keep_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = make_flow(root)
            original = path.read_text(encoding="utf-8")
            target = crew_ops_ext.crew_util.atomic_write_text
            with mock.patch.object(crew_ops_ext.crew_util, "atomic_write_text",
                                   wraps=target) as mocked:
                code, _, err = run_ops(root, "plan", "next-step", "--flow",
                                       "demo", "--append", "atomic")
            self.assertEqual(0, code, err)
            self.assertEqual(1, mocked.call_count)
            self.assertFalse(list(path.parent.glob("*.tmp")))
            with mock.patch.object(crew_ops_ext.crew_util, "atomic_write_text",
                                   side_effect=OSError("disk full")):
                code, _, err = run_ops(root, "plan", "next-step", "--flow",
                                       "demo", "--append", "fail")
            self.assertEqual(1, code)
            self.assertIn("写入失败", err)
            self.assertNotIn("fail", path.read_text(encoding="utf-8"))
            self.assertIn("atomic", path.read_text(encoding="utf-8"))
            self.assertTrue(original != path.read_text(encoding="utf-8"))

    def test_lint_stays_green_after_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_flow(root)
            code, _, err = run_ops(root, "plan", "next-step", "--flow", "demo",
                                   "--set", "only step")
            self.assertEqual(0, code, err)
            proc = subprocess.run(
                [*_support.script_argv(SCRIPTS / "plan-status.py"),
                 "--root", str(root), "--lint"],
                capture_output=True, text=True, check=False)
            self.assertEqual(0, proc.returncode, proc.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
