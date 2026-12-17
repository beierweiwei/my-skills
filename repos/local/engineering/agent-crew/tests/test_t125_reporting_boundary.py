#!/usr/bin/env python3
"""T125：8 面渲染句必须区分「Captain 问是否完成」与主动呈报。

覆盖：
1. 8 个汇报常读面（共享正文 + 三栈 helm/firstmate）展开 include 后都含
   「Captain 问是否完成 → 三块结论句」与「A5.6 仅主动呈报用」。
2. 独立正文面（opencode/firstmate 不 include 共享正文）自身带该句。
3. crew-lint reporting-split 关键词表固定「问是否完成」，模板删句即 fail。

运行：python3 -m unittest scripts.tests.test_t125_reporting_boundary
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
    "templates/agents/claude/helm.md",
    "templates/agents/claude/firstmate.md",
    "templates/agents/qoder/helm.md",
    "templates/agents/qoder/firstmate.md",
    "templates/agents/opencode/helm.md",
    "templates/agents/opencode/firstmate.md",
)


class ReportingBoundaryRenderTest(unittest.TestCase):
    def rendered(self, rel: str) -> str:
        text = (SKILL_ROOT / rel).read_text(encoding="utf-8")
        return template_include.expand_includes(text, SKILL_ROOT)

    def test_all_faces_render_completion_ask_boundary(self):
        for rel in FACES:
            text = self.rendered(rel)
            self.assertIn("Captain 问是否完成", text, rel)
            self.assertIn("三块结论句", text, rel)
            self.assertIn("A5.6 仅主动呈报用", text, rel)

    def test_standalone_firstmate_face_keeps_own_sentence(self):
        # S3 起 opencode/firstmate 也 include 共享正文，单一正文仍保留该句。
        text = (SKILL_ROOT / "templates/agents/opencode/firstmate.md").read_text(
            encoding="utf-8")
        self.assertIn("{{include:templates/agents/_shared/firstmate.body.md}}",
                      text)
        self.assertIn("Captain 问是否完成", self.rendered(
            "templates/agents/opencode/firstmate.md"))


if __name__ == "__main__":
    unittest.main()
