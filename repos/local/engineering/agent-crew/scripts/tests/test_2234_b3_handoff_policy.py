#!/usr/bin/env python3
"""B3：交接读取策略单一真源。

覆盖：
① qoder/claude/opencode helm 模板不再各自复述「交接读取范围/读取量预算」；
② `_shared/helm.body.md` 恰含一份读取口径；
③ 共享正文与 `start-helm.sh` HANDOFF 的关键口径不漂移（关键词/句式断言，
   不做脆弱整段比对）。
"""

from __future__ import annotations

import unittest
from pathlib import Path

import template_loader

ROOT = Path(__file__).resolve().parent.parent.parent
SHARED = "templates/agents/_shared/helm.body.md"
RUNTIME_HELM = (
    "templates/agents/qoder/helm.md",
    "templates/agents/claude/helm.md",
    "templates/agents/opencode/helm.md",
)
START = ROOT / "scripts" / "start-helm.sh"

POLICY_KEYWORDS = (
    "只读白名单",
    "活跃流 plan 的 Next Step",
    "feedback 待复盘条目（grep）",
    "guard.handoff",
    ">20KB 禁 Read",
    "不读整看板",
    "交接必读 ≤32KB",
)


class HandoffPolicySingleSourceTest(unittest.TestCase):
    def test_runtime_templates_do_not_restate_policy(self):
        for rel in RUNTIME_HELM:
            text = (ROOT / rel).read_text(encoding="utf-8")
            with self.subTest(rel=rel):
                self.assertNotIn("交接读取范围（硬）", text)
                self.assertNotIn("读取量预算（硬）", text)

    def test_shared_body_has_single_policy_block(self):
        text = template_loader.read_template(SHARED)
        self.assertEqual(1, text.count("交接读取范围（硬）"))
        self.assertEqual(1, text.count("读取量预算（硬）"))

    def test_start_helm_matches_shared_policy(self):
        shared = template_loader.read_template(SHARED)
        start = START.read_text(encoding="utf-8")
        for keyword in POLICY_KEYWORDS:
            with self.subTest(keyword=keyword):
                self.assertIn(keyword, shared)
                self.assertIn(keyword, start)


if __name__ == "__main__":
    unittest.main(verbosity=2)
