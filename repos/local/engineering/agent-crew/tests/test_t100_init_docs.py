#!/usr/bin/env python3
"""T100：init/AGENTS 文案纠正（FB-078）防回退断言。

`--refresh-block` 只重渲染 AGENTS 受管块，不重生项目角色；组合角色重生走
`init --yes` 或 `upgrade`。本文件只锁文案口径，不改变 init 行为。
"""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path

import _support  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = REPO_ROOT / "templates" / "AGENTS-编排节.md"
INIT = REPO_ROOT / "scripts" / "init.py"


class T100InitDocsTest(unittest.TestCase):
    def test_agents_block_clarifies_refresh_block_scope(self):
        text = TEMPLATE.read_text(encoding="utf-8")
        self.assertIn("`--refresh-block` 只刷独立编排文件", text)
        self.assertIn("角色重生 `init --yes`", text)
        self.assertNotIn("（升级后 `--refresh-block --confirm`）", text)

    def test_init_help_clarifies_refresh_block_scope(self):
        proc = subprocess.run(
            [*_support.script_argv(INIT), "--help"],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(0, proc.returncode, proc.stderr)
        help_text = " ".join(proc.stdout.split())
        self.assertIn("--refresh-block", help_text)
        self.assertIn("不重生角色", help_text)
        self.assertIn("init --yes", help_text)


if __name__ == "__main__":
    unittest.main()
