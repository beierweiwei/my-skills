#!/usr/bin/env python3
"""S11b：plan-status 入口收薄 + 看板/摘要模块拆分结构断言。"""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPTS = REPO_ROOT / "scripts"
PLAN = REPO_ROOT / "crew_cli" / "plan"

SPLIT_NAMES = {
    "status.py": ("main", "build_parser", "_add_maint_args",
                  "_add_view_args", "_add_maint_extra_args", "render",
                  "handover", "digest", "brief"),
    "digest.py": ("handover", "digest", "brief", "_digest_brief_handover",
                  "_digest_receipts_guard", "_digest_captain",
                  "_digest_promises", "_digest_decisions", "_digest_emit"),
    "board.py": ("render", "_render_header", "_render_overview",
                 "_render_tail"),
}


def line_counts(filename: str) -> dict[str, int]:
    tree = ast.parse((PLAN / filename).read_text(encoding="utf-8"))
    return {node.name: node.end_lineno - node.lineno + 1
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)}


class PlanSplitTest(unittest.TestCase):
    def test_functions_within_budget(self):
        for filename, names in SPLIT_NAMES.items():
            counts = line_counts(filename)
            for name in names:
                with self.subTest(file=filename, function=name):
                    self.assertIn(name, counts)
                    self.assertLessEqual(counts[name], 80,
                                         f"{filename}:{name} {counts[name]} 行 >80")

    def test_modules_and_manifest(self):
        for name in ("board.py", "digest.py"):
            self.assertTrue((PLAN / name).is_file())
        self.assertTrue((SCRIPTS / "plan_board.py").is_file())
        self.assertTrue((SCRIPTS / "plan_digest.py").is_file())
        text = (SCRIPTS.parent / "crew_cli" / "admin" / "init" / "common.py").read_text(encoding="utf-8")
        for name in ("plan_board.py", "plan_digest.py"):
            self.assertIn(f'"{name}"', text)

    def test_render_reexport_kept(self):
        # 既有测试/调用方使用 plan_status.render(plans,cfg)（迁入 crew_cli.plan.status）
        source = (PLAN / "status.py").read_text(encoding="utf-8")
        self.assertIn("def render(plans, cfg, archive=None):", source)
        self.assertIn("plan_board.bind", source)
        self.assertIn("plan_digest.bind", source)
        wrapper = (SCRIPTS / "plan-status.py").read_text(encoding="utf-8")
        self.assertIn("crew_cli", wrapper)


if __name__ == "__main__":
    unittest.main()
