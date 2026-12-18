#!/usr/bin/env python3
"""T170 A 档：派单分类 / 固定输入 / 停手条件 / 工单模板字段的文本断言。

只做结构断言（章节/字段/口径存在与旧无条件表述清零），不断言实现细节。
"""

from __future__ import annotations

import unittest
from pathlib import Path

import template_loader

SKILL_ROOT = Path(__file__).resolve().parent.parent
REF = SKILL_ROOT / "references"
TPL = SKILL_ROOT / "templates"


def read(rel: str) -> str:
    return (SKILL_ROOT / rel).read_text(encoding="utf-8")


class DispatchScopeDocsTest(unittest.TestCase):
    def test_d10_present_and_old_d2_wording_gone(self):
        text = read("references/orchestration-core.md")
        self.assertIn("**D10", text)
        for keyword in ("任务类型", "固定输入", "停手条件", "决策", "分析",
                        "执行", "复核", "脱敏", "引用路径"):
            self.assertIn(keyword, text)
        self.assertNotIn("不写文件白名单", text)
        self.assertIn("可改/不可改范围", text)

    def test_firstmate_dispatch_scope_wording(self):
        text = read("templates/skills/firstmate-dispatch/SKILL.md")
        self.assertNotIn("可改文件（精确路径）", text)
        self.assertIn("可改范围", text)
        self.assertNotIn("验收点与测试命令。", text)
        self.assertIn("停手条件", text)

    def test_preflight_checklist(self):
        text = read("templates/playbooks/dispatch-preflight.md")
        for keyword in ("任务类型", "固定输入", "停手条件", "分析类"):
            self.assertIn(keyword, text)

    def test_ticket_fields_and_line_budget(self):
        lines = read("templates/_templates/ticket.md").splitlines()
        total = len(lines)
        while total and not lines[total - 1].strip():
            total -= 1
        parallel_at = next(
            (i for i, line in enumerate(lines)
             if line.strip().startswith("## 并行依赖分析")), total)
        base = len(lines[:parallel_at])
        while base and not lines[base - 1].strip():
            base -= 1
        self.assertLessEqual(base, 15, f"基础正文 {base} 行 > 15")
        self.assertLessEqual(total, 19, f"全文 {total} 行 > 19")
        text = "\n".join(lines)
        for keyword in ("任务类型", "固定输入", "证据类型", "证据层级"):
            self.assertIn(keyword, text)

    def test_rules_index_has_d10(self):
        text = read("references/crew-rules.md")
        self.assertIn("D10", text)

    def test_role_clauses(self):
        runner = read("templates/agents/_shared/runner.body.md")
        self.assertIn("不接分析/决策类任务", runner)
        self.assertIn("缺固定输入", runner)
        opencode_runner = template_loader.expand_includes(
            read("templates/agents/_shared/runner.body.md"), SKILL_ROOT)
        self.assertIn("不接分析/决策类任务", opencode_runner)
        for rel in ("templates/agents/_shared/helm.body.md",
                    "templates/agents/_shared/firstmate.body.md"):
            text = read(rel)
            self.assertIn("任务类型", text)
            self.assertIn("固定输入", text)


if __name__ == "__main__":
    unittest.main()
