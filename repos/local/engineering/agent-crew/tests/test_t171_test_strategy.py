#!/usr/bin/env python3
"""T171：TDD 按改动类型分级（VR5 子节）与三栈同步的文本断言。

只做结构断言（场景/证据层级/反凑数/旧无条件 TDD 清零/opencode parity），
不断言源码常量或文案字符串。
"""

from __future__ import annotations

import unittest
from pathlib import Path

import template_loader

SKILL_ROOT = Path(__file__).resolve().parent.parent


def read(rel: str) -> str:
    return (SKILL_ROOT / rel).read_text(encoding="utf-8")


class TestStrategyDocsTest(unittest.TestCase):
    def test_builder_shared_replaced(self):
        text = read("templates/agents/_shared/builder.body.md")
        self.assertNotIn("TDD，一次一个切片", text)
        self.assertNotIn("先与 Captain 确认测试 seam", text)
        self.assertIn("按改动类型", text)
        self.assertIn("验证证据", text)

    def test_opencode_builder_parity(self):
        text = read("templates/agents/_shared/builder.body.md")
        self.assertNotIn("TDD，一次一个切片", text)
        self.assertIn("按改动类型", text)
        self.assertIn("验证证据", text)

    def test_builder_descriptions_drop_unconditional_tdd(self):
        for rel in ("templates/agents/_shared/builder.body.md",
                    "templates/agents/_shared/builder.body.md",
                    "templates/agents/_shared/builder.body.md"):
            head = "\n".join(read(rel).splitlines()[:6])
            self.assertNotIn("遵循 TDD", head, rel)
            self.assertIn("验证", head, rel)

    def test_vr5_scenario_table_and_antipadding(self):
        text = read("references/verification-redlines.md")
        self.assertIn("按改动类型的验证证据", text)
        self.assertIn("反凑数", text)
        self.assertIn("禁止为凑长度/覆盖率写一次性断言", text)
        for keyword in ("feature", "bugfix", "refactor", "removal", "config-ops",
                        "ui", "exploration", "docs-rules", "data-migration",
                        "security"):
            self.assertIn(keyword, text)
        for level in ("模拟", "单点", "全量用户路径"):
            self.assertIn(level, text)
        anti_padding = next(
            line for line in text.splitlines() if "反凑数" in line)
        self.assertIn("F8", anti_padding)
        self.assertNotIn("F14", anti_padding)
        self.assertNotIn("F15", anti_padding)
        self.assertIn("结构性断言", anti_padding)
        self.assertNotIn("## VR7", text)

    def test_rules_surface_synced(self):
        ticket = read("templates/_templates/ticket.md")
        self.assertIn("改动类型", ticket)
        self.assertIn("证据", ticket)
        preflight = read("templates/playbooks/dispatch-preflight.md")
        self.assertIn("改动类型", preflight)
        dispatch = read("references/orchestration-core.md")
        self.assertIn("改动类型", dispatch)
        core = read("references/orchestration-core.md")
        self.assertIn("按改动类型", core)
        review = read("references/review.md")
        self.assertIn("按改动类型核证据", review)
        self.assertIn("凑数", review)

    def test_reviewer_and_runner_parity(self):
        for rel in ("templates/agents/_shared/reviewer.body.md",
                    "templates/agents/_shared/reviewer.body.md",
                    "templates/agents/_shared/reviewer.body.md"):
            text = template_loader.expand_includes(read(rel), SKILL_ROOT)
            self.assertIn("改动类型", text, rel)
        runner = template_loader.expand_includes(
            read("templates/agents/_shared/runner.body.md"), SKILL_ROOT)
        self.assertIn("不接分析/决策类任务", runner)


if __name__ == "__main__":
    unittest.main()
