#!/usr/bin/env python3
"""T192 返工 P2-1：派单读取预算判重（自定义预算不再追加默认块）。

运行：python3 -m unittest discover -s scripts/tests -p 'test_t192_read_budget.py'
"""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parent.parent


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


dispatch = _load_module("dispatch_t192", _SCRIPTS / "dispatch.py")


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
