#!/usr/bin/env python3
"""T179/T180：审查分级、生效自查与派单红线的文本断言。

只做结构断言（章节/字段/枚举/条件句存在性），不判断角色实际行为。
项目层副本在独立分发布局下跳过。
"""

from __future__ import annotations

import unittest
from pathlib import Path

import template_loader

SKILL_ROOT = Path(__file__).resolve().parent.parent
PROJECT_ROOT = SKILL_ROOT.parents[4]


def read(rel: str) -> str:
    text = (SKILL_ROOT / rel).read_text(encoding="utf-8")
    if rel.startswith("templates/agents/"):
        return template_loader.expand_includes(text, SKILL_ROOT)
    return text


def section_after(text: str, heading: str) -> str:
    start = text.find(heading)
    if start < 0:
        return ""
    following = text.find("\n## ", start + len(heading))
    return text[start:following if following >= 0 else len(text)]


class ReviewGradingTest(unittest.TestCase):
    def test_review_defines_two_axes_and_routing(self):
        text = read("references/review.md")
        for keyword in ("两轴审查与分流", "Standards", "Spec", "只核 diff",
                        "四项设计", "D7 五类仍对抗", "不降低门槛",
                        "docs-rules 细分", "防绕过"):
            self.assertIn(keyword, text, f"review.md 缺关键词：{keyword}")

    def test_reviewer_templates_conditional_spec(self):
        for rel in ("templates/agents/_shared/reviewer.body.md",
                    "templates/agents/opencode/reviewer.md"):
            text = read(rel)
            self.assertIn("非流程小改无文档时只核工单与 diff", text,
                          f"{rel} 缺条件化 Spec 轴")
            self.assertNotIn("Spec（`{{doc_req}}` 含『落地要点』与工单）", text,
                             f"{rel} 仍有无条件 Spec=需求.md 表述")

    def test_vr5_keeps_evidence_threshold(self):
        text = read("references/verification-redlines.md")
        self.assertIn("只核 diff", text)
        self.assertIn("不降低本门槛", text)


class DispatchSelfCheckTest(unittest.TestCase):
    def test_d1_current_state_and_d10_self_check(self):
        text = read("references/dispatch.md")
        d1 = section_after(text, "- **D1")
        for keyword in ("当前状态", "开关或配置是否生效", "回读"):
            self.assertIn(keyword, d1, f"D1 缺关键词：{keyword}")
        d10 = section_after(text, "- **D10")
        for keyword in ("生效自查", "期望回读值", "未生效→blocked", "不开跑"):
            self.assertIn(keyword, d10, f"D10 缺关键词：{keyword}")

    def test_self_check_not_applicable_exit(self):
        """P2-6：不依赖开关/配置的工单写「不适用+理由」，不得被误 blocked。"""
        d10 = section_after(read("references/dispatch.md"), "- **D10")
        for keyword in ("不适用", "理由"):
            self.assertIn(keyword, d10, f"D10 缺出口关键词：{keyword}")
        ticket = read("templates/_templates/ticket.md")
        for keyword in ("不适用", "理由"):
            self.assertIn(keyword, ticket, f"ticket 缺出口关键词：{keyword}")

    def test_ticket_fields_and_budget(self):
        text = read("templates/_templates/ticket.md")
        for keyword in ("当前状态", "生效自查", "回读", "未生效不得开跑"):
            self.assertIn(keyword, text, f"ticket 缺关键词：{keyword}")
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

    def test_runner_and_builder_self_check(self):
        for rel in ("templates/agents/_shared/runner.body.md",
                    "templates/agents/claude/runner.md",
                    "templates/agents/qoder/runner.md",
                    "templates/agents/opencode/runner.md",
                    "templates/agents/_shared/builder.body.md",
                    "templates/agents/opencode/builder.md"):
            text = read(rel)
            self.assertIn("生效自查", text, f"{rel} 缺生效自查")
            self.assertIn("blocked", text, f"{rel} 缺未生效阻塞")

    def test_preflight_playbook_phase2(self):
        phase2 = section_after(
            read("templates/playbooks/dispatch-preflight.md"), "### Phase 2")
        for keyword in ("当前状态", "生效自查", "两轴",
                        "重复/偏离目标/低收益"):
            self.assertIn(keyword, phase2, f"Phase 2 缺关键词：{keyword}")

    def test_project_preflight_copy_if_present(self):
        path = PROJECT_ROOT / ".planning/playbooks/dispatch-preflight.md"
        if not path.is_file():
            self.skipTest("独立分发布局：项目层副本不在技能源测试范围")
        phase2 = section_after(path.read_text(encoding="utf-8"), "### Phase 2")
        for keyword in ("当前状态", "生效自查", "两轴",
                        "重复/偏离目标/低收益"):
            self.assertIn(keyword, phase2, f"项目 Phase 2 缺关键词：{keyword}")


class DispatchRedLineTest(unittest.TestCase):
    def test_r5_dispatch_and_plan_discipline(self):
        self.assertIn("重复/无意义/低收益派单=P0", read("references/receipts.md"))
        # S3：T 编号退场，规则按语义表述保留在 dispatch/plan-discipline。
        dispatch = read("references/dispatch.md")
        self.assertIn("派单前自检是否重复/偏离目标/低收益", dispatch)
        self.assertIn("重复/无意义/低收益派单=P0", dispatch)
        plan = read("references/plan-discipline.md")
        self.assertIn("**派单前红线**", plan)
        self.assertIn("重复/无意义/低收益派单=P0 级 bug", plan)

    def test_helm_firstmate_and_dispatch_skill(self):
        for rel in ("templates/agents/_shared/helm.body.md",
                    "templates/agents/_shared/firstmate.body.md"):
            self.assertIn("重复/偏离目标/低收益", read(rel),
                          f"{rel} 缺派单自检")
        self.assertIn("重复/偏离目标/低收益",
                      read("templates/skills/firstmate-dispatch/SKILL.md"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
