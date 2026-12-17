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
    def test_f12_has_batch_authorization_and_train(self):
        f12 = section_after(read("references/orchestration-core.md"), "- **F12")
        for keyword in ("批次预授权", "发布 train", "批次开工时一次性问清",
                        "满 3 项或每日一次", "不可逆动作", "逐次留痕"):
            self.assertIn(keyword, f12, f"F12 缺关键词：{keyword}")

    def test_release_section_has_train(self):
        core = read("references/orchestration-core.md")
        release = next(
            (line for line in core.splitlines() if line.startswith("- **发布**")), "")
        self.assertIn("发布 train", release)
        self.assertIn("满 3 项或每日一次", release)
        self.assertIn("逐次留痕", release)


class BriefSlimTest(unittest.TestCase):
    def test_d1_has_brief_budget(self):
        d1 = section_after(read("references/dispatch.md"), "- **D1")
        for keyword in ("brief 精简", "执行类 brief ≤15 行/1KB", "调查类 ≤25 行",
                        "r2/r3", "本轮增量", "不重抄五段", "只给指针"):
            self.assertIn(keyword, d1, f"D1 缺关键词：{keyword}")

    def test_d10_has_brief_budget(self):
        d10 = section_after(read("references/dispatch.md"), "- **D10")
        for keyword in ("读取预算", "orchestration-core.md「worker 启动期读取预算」（F11）",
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
        for keyword in ("复评/复审只做定向检查，不跑全量",
                        "`orchestration-core.md`「阶段唯一重点」"):
            self.assertIn(keyword, review, f"review 缺关键词：{keyword}")
        for keyword in ("**合并点**：目标分支全量测试与静态检查只在这一步跑一次",
                        "后续阶段不得重复执行"):
            self.assertIn(keyword, core, f"orchestration-core 缺关键词：{keyword}")
        self.assertIn("tools/premerge_check.py --base <目标分支>", parallel)

    def test_alignment_with_t174_premerge(self):
        # 与 T174 静态门口径一致：premerge_check 为合并前静态门，全量只在合并点跑一次。
        parallel = read("references/parallel-worktree.md")
        self.assertIn("tools/premerge_check.py --base <目标分支>", parallel)
        core = read("references/orchestration-core.md")
        self.assertIn("全量测试与静态检查只在这一步跑一次", core)
        self.assertIn("后续阶段不得重复执行", core)


class BatchReportTest(unittest.TestCase):
    def test_a5_batch_summary_once(self):
        a5 = section_after(read("references/crew-acceptance.md"), "## A5")
        for keyword in ("同批汇总一次", "批次收口时发一条「批次完成」汇总",
                        "每项一行", "单项回执按 R2 摘要即可"):
            self.assertIn(keyword, a5, f"A5 缺关键词：{keyword}")

    def test_alignment_with_t175_batch(self):
        # 批次口径与 T175 一致：plan 记 batch:<日期>-<主题>。
        self.assertIn("batch:<日期>-<主题>", read("references/dispatch.md"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
