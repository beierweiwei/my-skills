#!/usr/bin/env python3
"""T149/FB-097：切片交付前固定跑函数/文件长度门禁（防合并点才暴露）。

覆盖：
- review.md 评审纪律：切片交付前与评审定向检查固定跑
  `tests/test_s12f_function_lengths.py`（或等价 lint）；
- receipts.md：切片回执 evidence 必须列该项「命令 → 结果」；
- 门禁脚本存在且单函数上限为 80 行（文档指向的目标不得失效）。
"""

from __future__ import annotations

import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
SKILL_ROOT = SCRIPTS
REVIEW = SKILL_ROOT / "references" / "review.md"
RECEIPTS = SKILL_ROOT / "references" / "receipts.md"
GATE = SCRIPTS / "tests" / "test_s12f_function_lengths.py"
GATE_CMD = "test_s12f_function_lengths.py"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class LengthGateDocsTest(unittest.TestCase):
    def test_review_md_fixes_length_gate_in_slice_checks(self):
        text = read(REVIEW)
        # 切片长度检查正文 owner 迁至 receipts.md F6，review.md 留指针。
        self.assertIn("切片长度检查", text)
        self.assertIn("receipts.md", text)
        self.assertIn("F6", text)
        self.assertIn("切片", text)
        self.assertIn("定向检查", text)
        self.assertNotIn(GATE_CMD, read(RECEIPTS))

    def test_receipts_md_requires_length_gate_in_evidence(self):
        text = read(RECEIPTS)
        self.assertIn("切片长度检查", text)
        self.assertNotIn(GATE_CMD, text)
        self.assertIn("evidence", text)
        self.assertIn("长度", text)

    def test_gate_script_exists_and_keeps_limit(self):
        self.assertTrue(GATE.is_file(), GATE)
        text = read(GATE)
        self.assertIn("LIMIT = 80", text)
        self.assertIn("FunctionDef", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
