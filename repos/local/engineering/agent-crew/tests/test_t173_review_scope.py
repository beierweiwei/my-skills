#!/usr/bin/env python3
"""T173：复评/复审派单「不跑全量」固定句与自检项的文本断言。

只做结构断言（固定句/自检项存在、无条件「复评跑全量」清零），不判断评审员
实际跑了什么（无法机械判定）。项目层副本在独立分发布局下跳过。
"""

from __future__ import annotations

import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
PROJECT_ROOT = SKILL_ROOT.parents[4]


def read(rel: str) -> str:
    return (SKILL_ROOT / rel).read_text(encoding="utf-8")


def section_after(text: str, heading: str) -> str:
    start = text.find(heading)
    if start < 0:
        return ""
    following = text.find("\n## ", start + len(heading))
    return text[start:following if following >= 0 else len(text)]


class ReviewScopeDocsTest(unittest.TestCase):
    def test_review_stage_wording_has_review_scope(self):
        text = read("references/review.md")
        self.assertIn("复评/复审", text)
        self.assertIn("不跑全量", text)

    def test_ticket_template_has_review_scope_and_budget(self):
        text = read("templates/_templates/ticket.md")
        for keyword in ("复评", "定向检查", "不跑全量"):
            self.assertIn(keyword, text)
        lines = text.splitlines()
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

    def test_firstmate_dispatch_has_review_bullet(self):
        text = read("templates/skills/firstmate-dispatch/SKILL.md")
        section = section_after(text, "## 2. 拆任务")
        self.assertIn("复核/复评类", section)
        for keyword in ("定向检查范围", "复跑全量 gate", "timebox", "分析类",
                        "review.md"):
            self.assertIn(keyword, section)

    def test_dispatch_d10_has_review_scope_pointer(self):
        text = read("references/orchestration-core.md")
        d10 = section_after(text, "**D10")
        self.assertIn("复核/复评类", d10)
        self.assertIn("复跑全量 gate", d10)
        self.assertIn("timebox", d10)
        self.assertIn("review.md", d10)

    def test_skill_preflight_has_review_checklist(self):
        text = read("templates/playbooks/dispatch-preflight.md")
        phase2 = section_after(text, "### Phase 2")
        self.assertIn("复核/复评类", phase2)
        self.assertIn("复跑全量 gate", phase2)
        self.assertIn("所有执行类工单", phase2)
        self.assertIn("timebox", phase2)

    def test_dispatch_wiring_all_exec_tickets(self):
        """P1 接线：helm/firstmate 动作清单要求所有执行类工单派前跑 --ticket。"""
        for rel in ("templates/agents/_shared/helm.body.md",
                    "templates/agents/_shared/firstmate.body.md"):
            text = read(rel)
            self.assertIn("所有执行类工单", text, rel)
            self.assertIn("crew preflight --ticket", text, rel)
            self.assertIn("rc≠0 不派", text, rel)

    def test_parallel_worktree_scope_all_exec(self):
        text = read("references/parallel-worktree.md")
        self.assertIn("所有执行类工单", text)
        self.assertIn("rc≠0 不派", text)

    def test_dispatch_d10_wiring(self):
        d10 = section_after(read("references/orchestration-core.md"), "**D10")
        self.assertIn("所有执行类工单", d10)
        self.assertIn("crew preflight --ticket", d10)

    def test_preflight_checklist_wiring(self):
        phase2 = section_after(
            read("templates/playbooks/dispatch-preflight.md"), "### Phase 2")
        self.assertIn("所有执行类工单", phase2)
        self.assertIn("rc≠0 不派", phase2)

    def test_no_unconditional_full_suite_in_review(self):
        """反断言：不得出现无条件「复评/复核阶段跑全量」表述。"""
        for rel in ("references/review.md", "references/orchestration-core.md",
                    "templates/_templates/ticket.md",
                    "templates/skills/firstmate-dispatch/SKILL.md",
                    "templates/playbooks/dispatch-preflight.md"):
            text = read(rel)
            for bad in ("复评必须跑全量", "复核阶段跑全量", "复审必须跑全量"):
                self.assertNotIn(bad, text, f"{rel} 含无条件表述：{bad}")

    def test_project_preflight_copy_if_present(self):
        path = PROJECT_ROOT / ".planning/playbooks/dispatch-preflight.md"
        if not path.is_file():
            self.skipTest("独立分发布局：项目层副本不在技能源测试范围")
        text = path.read_text(encoding="utf-8")
        phase2 = section_after(text, "### Phase 2")
        self.assertIn("复核/复评类", phase2)
        self.assertIn("复跑全量 gate", phase2)
        self.assertIn("所有执行类工单", phase2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
