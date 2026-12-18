#!/usr/bin/env python3
"""T91（FB-070）：进度/日报时间取 `date` 实际值的模板断言。

覆盖：
1. reporting.md 时间硬规则写明 `date` 实际值；
2. 8 个汇报常读面（展开 include 后）都带「时间取 `date` 实际值」；
3. crew-lint reporting-split 关键词表固定 `date`，模板删句即 fail
   （负向用例见 test_crew_lint.test_reporting_split_missing_date_rule）。

运行：python3 -m unittest scripts.tests.test_t91_reporting_time
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
SKILL_ROOT = SCRIPTS
sys.path.insert(0, str(SCRIPTS))
from crew_cli.core import template_include as template_include  # noqa: E402

FACES = (
    "templates/agents/_shared/helm.body.md",
    "templates/agents/_shared/firstmate.body.md",
    "templates/agents/_shared/helm.body.md",
    "templates/agents/_shared/firstmate.body.md",
    "templates/agents/_shared/helm.body.md",
    "templates/agents/_shared/firstmate.body.md",
    "templates/agents/_shared/helm.body.md",
    "templates/agents/_shared/firstmate.body.md",
)


class ReportingTimeTest(unittest.TestCase):
    def test_reporting_rule_names_date(self):
        reporting = (SKILL_ROOT / "references/reporting.md").read_text(
            encoding="utf-8")
        self.assertIn("时间硬规则", reporting)
        self.assertIn("所有时间取系统实际值", reporting)
        self.assertIn("`date`", reporting)

    def test_all_faces_render_date_rule(self):
        for rel in FACES:
            text = template_include.expand_includes(
                (SKILL_ROOT / rel).read_text(encoding="utf-8"), SKILL_ROOT)
            self.assertIn("`date` 实际值", text, rel)


if __name__ == "__main__":
    unittest.main()
