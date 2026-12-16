#!/usr/bin/env python3
"""T192 返工 P2-1：派单读取预算判重（自定义预算不再追加默认块）。

运行：python3 -m unittest discover -s tests -p 'test_t192_read_budget.py'
"""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

import _support  # noqa: E402

_SCRIPTS = Path(__file__).resolve().parent.parent


def _load_module(name: str, path: Path):
    spec = _support.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


dispatch = _load_module("dispatch_t192", _SCRIPTS / "dispatch.py")
preflight = _load_module("preflight_t192", _SCRIPTS / "crew-preflight.py")


class ReadBudgetPlaceholderTest(unittest.TestCase):
    """T192 r3：`<=`/`>=` 合法预算不误判，整值尖括号模板才算占位。"""

    def _text(self, budget: str) -> str:
        return ("# 工单\n## 边界\n任务类型：执行；读取预算："
                + budget + "\n## 验收断言\n通过；改动类型：bugfix。\n")

    def test_angle_operators_accepted(self):
        for budget in (
                "<=8 个文件；<=15 次工具调用；ctx>=40%",
                "<=8 个文件；<=15 次工具调用；ctx<=40%"):
            with self.subTest(budget=budget):
                errors, _hints, block = preflight._read_budget_issues(
                    self._text(budget), "执行")
                self.assertEqual([], errors)
                self.assertFalse(block)

    def test_whole_template_placeholder_rejected(self):
        errors, hints, block = preflight._read_budget_issues(
            self._text("<N 个文件；N 次调用；ctx 阈值>"), "执行")
        self.assertTrue(any("读取预算" in item for item in errors), errors)
        self.assertTrue(block)
        self.assertTrue(hints)


class ReadBudgetDedupeTest(unittest.TestCase):
    def test_custom_budget_not_duplicated(self):
        """工单自带 `读取预算：` 时不再追加默认块。"""
        msg = "## 边界\n读取预算：≤8 个文件；≤15 次调用；ctx≤40%\n"
        out = dispatch._with_read_budget(msg, receipt_required=False)
        self.assertEqual(msg, out)
        self.assertNotIn("【读取预算】", out)

    def test_bracket_marker_not_duplicated(self):
        """工单自带 `【读取预算】` 标记时不再追加默认块。"""
        msg = "正文\n【读取预算】禁整读>20KB；...\n"
        out = dispatch._with_read_budget(msg, receipt_required=False)
        self.assertEqual(msg, out)
        self.assertEqual(1, out.count("【读取预算】"))

    def test_default_appended_when_missing(self):
        """无预算时仍追加默认块。"""
        msg = "## 边界\n任务类型：执行\n"
        out = dispatch._with_read_budget(msg, receipt_required=False)
        self.assertEqual(1, out.count("【读取预算】"))
        self.assertIn(dispatch.READ_BUDGET_LINE, out)

    def test_receipt_line_stays_last(self):
        """追加预算后回执行仍保持末行。"""
        msg = "正文\n" + dispatch.RECEIPT_LINE
        out = dispatch._with_read_budget(msg, receipt_required=True)
        self.assertTrue(out.endswith(dispatch.RECEIPT_LINE))
        self.assertIn(dispatch.READ_BUDGET_LINE, out)


if __name__ == "__main__":
    unittest.main()
