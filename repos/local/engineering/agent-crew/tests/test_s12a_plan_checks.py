#!/usr/bin/env python3
"""S12a：plan-status 剩余 5 个超长函数拆分的结构 + 行为断言。

结构：拆分后入口与实现函数均 ≤80 行；plan_checks.py 已登记 SCRIPT_MANIFEST。
行为：plan_checks 的 lint/hygiene 扫描规则与拆分前一致（输出顺序/文案由 golden
对照守护，这里覆盖代表规则）；共享原语 clip/todo_body 与 _shrink_to 纯函数。
"""

from __future__ import annotations

import ast
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"
PLAN = REPO_ROOT / "crew_cli" / "plan"
sys.path.insert(0, str(SCRIPTS))

from crew_cli.docmodel import plan_doc as plan_doc  # noqa: E402
from crew_cli.plan import checks as plan_checks  # noqa: E402


def line_counts(filename: str) -> dict[str, int]:
    tree = ast.parse((PLAN / filename).read_text(encoding="utf-8"))
    return {node.name: node.end_lineno - node.lineno + 1
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)}


def load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class SplitBudgetTest(unittest.TestCase):
    def test_target_functions_within_budget(self):
        targets = {
            "promises.py": ("derive_promises",),
            "handover.py": ("_handover_budget",),
            "rotate.py": ("_task_plan_rotate_plan",),
            "lint.py": ("_lint_file", "_hygiene_file"),
            "checks.py": ("lint_file", "hygiene_file",
                          "_lint_scan", "_hygiene_scan"),
        }
        for filename, names in targets.items():
            counts = line_counts(filename)
            for name in names:
                with self.subTest(file=filename, function=name):
                    self.assertIn(name, counts)
                    self.assertLessEqual(counts[name], 80,
                                         f"{filename}:{name} {counts[name]} 行 >80")

    def test_plan_checks_registered_in_manifest(self):
        self.assertTrue((PLAN / "checks.py").is_file())
        text = (REPO_ROOT / "crew_cli" / "admin" / "init" / "common.py").read_text(encoding="utf-8")
        self.assertIn('"plan_checks.py"', text)


class LintFileBehaviorTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_valid_playbook_has_no_issues(self):
        write(self.root / "good.md", "# 剧本\n\n## Phases\n\n"
              "### Phase 1: 第一步\n- [ ] 动作\n- owner: builder\n"
              "**Status:** pending\n")
        self.assertEqual([], plan_checks.lint_file(self.root / "good.md", self.root,
                                                   playbook=True))

    def test_playbook_structure_rules(self):
        write(self.root / "bad.md", "# 剧本\n\n### Phase 1 错误标题\n- 散条目\n"
              "**Status:** done\n")
        rules = {issue.rule for issue in
                 plan_checks.lint_file(self.root / "bad.md", self.root, playbook=True)}
        self.assertIn("Phase 标题", rules)
        self.assertIn("Phases 节", rules)
        self.assertIn("Phase 缺失", rules)

    def test_plan_lint_bare_id_and_format(self):
        write(self.root / "p/task_plan.md", "# plan\n\n## Next Step\n- T12\n\n"
              "## Phases\n\n### Phase 1: 一\n- 散条目\n**Status:** pending\n")
        issues = plan_checks.lint_file(self.root / "p/task_plan.md", self.root)
        self.assertEqual(["裸编号", "Phase 项格式"], [i.rule for i in issues])
        self.assertEqual("p/task_plan.md:4: [裸编号] 编号后必须跟任务描述：T12",
                         issues[0].format())


class HygieneFileBehaviorTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_owner_next_step_and_placeholder_rules(self):
        write(self.root / "p/task_plan.md", "# plan\n\n## Phases\n\n"
              "### Phase 1: 工作\n- [ ] 进行\n**Status:** in_progress\n\n"
              "## Next Step\n- [x] 完成标记\n- 占位\n")
        issues = plan_checks.hygiene_file(self.root / "p/task_plan.md", self.root)
        self.assertEqual(["🟡 无 owner", "NextStep 完成标记", "样板残留"],
                         [i.rule for i in issues])

    def test_completed_phase_with_owner_is_clean(self):
        write(self.root / "p/task_plan.md", "# plan\n\n## Phases\n\n"
              "### Phase 1: 工作\n- [ ] 进行\n- owner: builder\n"
              "**Status:** complete\n")
        self.assertEqual([], plan_checks.hygiene_file(self.root / "p/task_plan.md",
                                                      self.root))


class SharedPrimitiveTest(unittest.TestCase):
    def test_clip_and_todo_body(self):
        self.assertEqual("a b", plan_doc.clip("  a   b  ", 10))
        self.assertEqual("abcd…", plan_doc.clip("abcdef", 5))
        self.assertEqual("做动作", plan_doc.todo_body("- [x] 做动作"))

    def test_shrink_to_records_clipped_once(self):
        ps = load("plan_status_s12a", "plan-status.py")
        clipped: list[str] = []
        self.assertEqual(5, ps._shrink_to(5, 10, "x", clipped))
        self.assertEqual([], clipped)
        self.assertEqual(3, ps._shrink_to(5, 3, "x", clipped))
        self.assertEqual(["x"], clipped)
        ps._shrink_to(5, 3, "x", clipped)
        self.assertEqual(["x"], clipped)  # 已记录不重复
        self.assertEqual(0, ps._shrink_to(5, -2, "y", clipped))
        self.assertEqual(["x", "y"], clipped)


if __name__ == "__main__":
    unittest.main()
