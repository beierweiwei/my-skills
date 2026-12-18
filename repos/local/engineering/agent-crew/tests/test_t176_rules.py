#!/usr/bin/env python3
"""T176 效率机制批：规则项（C 段）文本断言。

只做结构断言：批次预授权/发布 train、brief 精简、工位复用与容量、合并点全量分工、
同批汇总一次，以及与 T174（premerge）/T175（合批）口径一致。
不判断编排者实际行为（无法机械判定）。
"""

from __future__ import annotations

import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent


def read(rel: str) -> str:
    return (SKILL_ROOT / rel).read_text(encoding="utf-8")


def section_after(text: str, heading: str) -> str:
    start = text.find(heading)
    if start < 0:
        return ""
    following = text.find("\n## ", start + len(heading))
    return text[start:following if following >= 0 else len(text)]


class BatchAuthorizationTest(unittest.TestCase):
    def test_f12_removed_with_section(self):
        core = read("references/orchestration-core.md")
        self.assertNotIn("**F12 ", core)

    def test_autonomy_and_batch_authorization_minimal_retained(self):
        core = read("references/orchestration-core.md")
        for keyword in (
                "never-block-on-the-human", "只有不可逆、超授权或需偏好判断",
                "非总舵角色禁用交互式选择框", "blocked 回执是唯一上报通道",
                "批次预授权 + 发布 train", "批次开工时一次性确认授权口径",
                "满 3 项或每日一次", "逐次留痕"):
            self.assertIn(keyword, core, f"自主推进缺关键词：{keyword}")

    def test_stage_focus_section_removed(self):
        core = read("references/orchestration-core.md")
        self.assertNotIn("阶段唯一重点", core)
        self.assertNotIn("- **发布**", core)


class BriefSlimTest(unittest.TestCase):
    def test_d1_has_brief_budget(self):
        d1 = section_after(read("references/orchestration-core.md"), "- **D1")
        for keyword in ("brief 精简", "执行类 brief ≤15 行/1KB", "调查类 ≤25 行",
                        "r2/r3", "本轮增量", "不重抄五段", "只给指针"):
            self.assertIn(keyword, d1, f"D1 缺关键词：{keyword}")

    def test_d10_has_brief_budget(self):
        d10 = section_after(read("references/orchestration-core.md"), "- **D10")
        for keyword in ("读取预算", "receipts.md「worker 启动期读取预算」",
                        "preflight 对执行/复核工单缺项 warn",
                        "成本上限", "停手条件"):
            self.assertIn(keyword, d10, f"D10 缺关键词：{keyword}")


class WorkstationReuseTest(unittest.TestCase):
    def test_w1_has_batch_reuse_and_capacity(self):
        w1 = section_after(read("references/orchestration-core.md"), "- **W1")
        for keyword in ("同批复用", "小修每问题工位总数 ≤4",
                        "评审独立性保留", "W4 保留窗见"):
            self.assertIn(keyword, w1, f"W1 缺关键词：{keyword}")


class MergePointDivisionTest(unittest.TestCase):
    def test_review_has_builder_helm_division(self):
        review = read("references/review.md")
        core = read("references/orchestration-core.md")
        parallel = read("references/parallel-worktree.md")
        self.assertIn("复评/复审只做定向检查，不跑全量", review)
        self.assertNotIn("阶段唯一重点", core)
        self.assertIn("tools/premerge_check.py --base <目标分支>", parallel)

    def test_alignment_with_t174_premerge(self):
        parallel = read("references/parallel-worktree.md")
        self.assertIn("tools/premerge_check.py --base <目标分支>", parallel)
        core = read("references/orchestration-core.md")
        self.assertNotIn("阶段唯一重点", core)


class BatchReportTest(unittest.TestCase):
    def test_a5_batch_summary_once(self):
        a5 = section_after(read("references/reporting.md"), "## A5")
        for keyword in ("同批汇总一次", "批次收口时发一条「批次完成」汇总",
                        "每项一行", "单项回执按 R2 摘要即可"):
            self.assertIn(keyword, a5, f"A5 缺关键词：{keyword}")

    def test_alignment_with_t175_batch(self):
        # 批次口径与 T175 一致：plan 记 batch:<日期>-<主题>。
        self.assertIn("batch:<日期>-<主题>", read("references/orchestration-core.md"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
