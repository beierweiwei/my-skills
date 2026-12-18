#!/usr/bin/env python3
"""T175：派单时机与合批策略的文本断言。

只做结构断言（策略关键词、preflight 勾选、ticket 批次字段与行数预算），
不判断派单者实际行为（无法机械判定）。项目层副本在独立分发布局下跳过。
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


BATCH_KEYWORDS = (
    "派单时机与合批", "立即派", "先 D7 后派", "默认攒批",
    "同源", "同文件同模块", "同窗口非 P0",
    "不合批", "关键决策", "依赖顺序", "跨客户仓", "P0", "改动冲突",
    "10 分钟", "batch:<日期>-<主题>", "一个 worktree",
    "含新功能/模块或流程规则正文改动→一份设计",
    "纯小改批次不强制设计", "只写增量边界",
    "一个工单", "一次评审", "一次合并点全量", "一次发布",
    "非安全/非阻断 P1 攒批", "可随时叫停",
)


class BatchDispatchRulesTest(unittest.TestCase):
    def test_dispatch_d10_has_batch_subrule(self):
        d10 = section_after(read("references/orchestration-core.md"), "**D10")
        self.assertIn("派单时机与合批", d10)
        for keyword in BATCH_KEYWORDS:
            self.assertIn(keyword, d10, f"D10 缺关键词：{keyword}")

    def test_batch_design_is_conditional(self):
        """T179：设计按批次内容定，不再无条件「一个 worktree + 一份设计」。"""
        d10 = section_after(read("references/orchestration-core.md"), "**D10")
        self.assertNotIn("一个 worktree + 一份设计", d10)
        self.assertIn("纯小改批次不强制设计", d10)

    def test_ticket_has_batch_field_and_slim_budget(self):
        text = read("templates/_templates/ticket.md")
        self.assertIn("批次", text)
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

    def test_skill_preflight_has_batch_check(self):
        phase2 = section_after(
            read("templates/playbooks/dispatch-preflight.md"), "### Phase 2")
        self.assertIn("同源/同文件问题合批", phase2)
        self.assertIn("批次标识", phase2)

    def test_project_preflight_copy_if_present(self):
        path = PROJECT_ROOT / ".planning/playbooks/dispatch-preflight.md"
        if not path.is_file():
            self.skipTest("独立分发布局：项目层副本不在技能源测试范围")
        phase2 = section_after(path.read_text(encoding="utf-8"), "### Phase 2")
        self.assertIn("同源/同文件问题合批", phase2)
        self.assertIn("批次标识", phase2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
