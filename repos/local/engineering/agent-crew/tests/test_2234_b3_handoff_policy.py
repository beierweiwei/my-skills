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

ROOT = Path(__file__).resolve().parent.parent
SHARED = "templates/agents/_shared/helm.body.md"
RUNTIME_HELM = (
    "templates/agents/_shared/helm.body.md",
    "templates/agents/_shared/helm.body.md",
    "templates/agents/_shared/helm.body.md",
)
START = ROOT / "crew_cli" / "admin" / "start_helm.py"

POLICY_KEYWORDS = (
    "快照",
    "portfolio",
    "pending_receipts",
    "handoff_read_bytes",
    "degraded",
    "首报前 ≤2 命令",
)


class HandoffPolicySingleSourceTest(unittest.TestCase):
    def test_runtime_templates_do_not_restate_policy(self):
        # T319：无独立 runtime 模板；策略只在共享正文出现，runtime 目录不得存在。
        for runtime in ("qoder", "claude", "opencode"):
            self.assertFalse((ROOT / "templates/agents" / runtime).exists())
        hits = [
            path.relative_to(ROOT).as_posix()
            for path in (ROOT / "templates/agents").rglob("*.md")
            if "首报读取范围" in path.read_text(encoding="utf-8")
            or "读取量预算" in path.read_text(encoding="utf-8")
        ]
        self.assertEqual(["templates/agents/_shared/helm.body.md"], hits)

    def test_shared_body_has_single_policy_block(self):
        text = template_loader.read_template(SHARED)
        self.assertEqual(1, text.count("首报读取范围（硬，S1 起）"))
        self.assertEqual(1, text.count("读取量预算："))

    def test_start_helm_matches_shared_policy(self):
        shared = template_loader.read_template(SHARED)
        start = START.read_text(encoding="utf-8")
        for keyword in POLICY_KEYWORDS:
            with self.subTest(keyword=keyword):
                self.assertIn(keyword, shared)
                self.assertIn(keyword, start)


if __name__ == "__main__":
    unittest.main(verbosity=2)
