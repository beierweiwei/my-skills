#!/usr/bin/env python3
"""T158：worktree-watch.py 拆分后的 import 边界冒烟。

只守三件事：模块可独立加载、依赖方向不变、CLI 继续导出 dispatch/测试依赖的
sidecar 符号；行为断言由 test_t157_wtcleanup / test_worktree_watch /
test_t110_sidecar_prune / test_2234_j_worktree_create 承载。
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

REEXPORTS = (
    "branch_name",
    "cross_repo_error",
    "load_sidecar",
    "parse_worktrees",
    "prune_sidecar_entries",
    "repo_key_of",
    "save_sidecar",
    "sidecar_entries",
    "sidecar_path",
)


def load_cli():
    spec = importlib.util.spec_from_file_location(
        "worktree_watch_t158", SCRIPTS / "worktree-watch.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["worktree_watch_t158"] = module
    spec.loader.exec_module(module)
    return module


def imports_of(filename: str) -> set[str]:
    tree = ast.parse((SCRIPTS / filename).read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


class SplitBoundaryTest(unittest.TestCase):
    def test_modules_load_standalone(self):
        for name in ("worktree_common", "worktree_herdr",
                     "worktree_status", "worktree_cleanup"):
            with self.subTest(module=name):
                self.assertIsNotNone(importlib.import_module(name))

    def test_dependency_direction(self):
        cases = {
            "worktree_common.py": {"worktree_herdr", "worktree_status",
                                   "worktree_cleanup", "worktree-watch"},
            "worktree_herdr.py": {"worktree_status", "worktree_cleanup",
                                  "worktree-watch"},
            "worktree_status.py": {"worktree_cleanup", "worktree-watch"},
        }
        for filename, forbidden in cases.items():
            with self.subTest(module=filename):
                found = imports_of(filename) & forbidden
                self.assertEqual(set(), found)

    def test_cli_reexports_sidecar_symbols(self):
        cli = load_cli()
        for name in REEXPORTS:
            with self.subTest(symbol=name):
                self.assertTrue(hasattr(cli, name), f"CLI 缺少兼容导出 {name}")

    def test_file_lengths(self):
        files = {
            "worktree-watch.py": 200,
            "worktree_common.py": 1000,
            "worktree_herdr.py": 1000,
            "worktree_status.py": 1000,
            "worktree_cleanup.py": 1000,
        }
        for filename, limit in files.items():
            with self.subTest(module=filename):
                lines = len((SCRIPTS / filename).read_text(encoding="utf-8").splitlines())
                self.assertLessEqual(lines, limit, f"{filename} 行数 {lines} > {limit}")


if __name__ == "__main__":
    unittest.main()
