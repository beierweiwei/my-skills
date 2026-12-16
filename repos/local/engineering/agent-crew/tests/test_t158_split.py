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

import _support  # noqa: E402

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
    spec = _support.spec_from_file_location(
        "worktree_watch_t158", SCRIPTS / "worktree-watch.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["worktree_watch_t158"] = module
    spec.loader.exec_module(module)
    return module


SKILL_ROOT = Path(__file__).resolve().parent.parent


def imports_of(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    parts = path.relative_to(SKILL_ROOT).with_suffix("").parts[:-1]
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = parts[: len(parts) - (node.level - 1)]
                module = ".".join((*base, *((node.module,) if node.module else ())))
            else:
                module = node.module or ""
            for alias in node.names:
                names.add(f"{module}.{alias.name}" if module else alias.name)
    return names


class SplitBoundaryTest(unittest.TestCase):
    def test_modules_load_standalone(self):
        for name in ("crew_cli.core.worktree_common",
                     "crew_cli.reaper.worktree.herdr",
                     "crew_cli.reaper.worktree.status",
                     "crew_cli.reaper.worktree.cleanup"):
            with self.subTest(module=name):
                self.assertIsNotNone(importlib.import_module(name))

    def test_dependency_direction(self):
        cases = {
            "crew_cli/core/worktree_common.py": ("crew_cli.reaper",),
            "crew_cli/reaper/worktree/herdr.py": (
                "crew_cli.reaper.worktree.status",
                "crew_cli.reaper.worktree.cleanup",
                "crew_cli.reaper.worktree.cli"),
            "crew_cli/reaper/worktree/status.py": (
                "crew_cli.reaper.worktree.cleanup",
                "crew_cli.reaper.worktree.cli"),
        }
        for rel, forbidden in cases.items():
            with self.subTest(module=rel):
                names = imports_of(SKILL_ROOT / rel)
                found = {name for name in names
                         if any(name == prefix or name.startswith(prefix + ".")
                                for prefix in forbidden)}
                self.assertEqual(set(), found)

    def test_cli_reexports_sidecar_symbols(self):
        cli = load_cli()
        for name in REEXPORTS:
            with self.subTest(symbol=name):
                self.assertTrue(hasattr(cli, name), f"CLI 缺少兼容导出 {name}")

    def test_file_lengths(self):
        files = {
            "crew_cli/reaper/worktree/cli.py": 200,
            "crew_cli/core/worktree_common.py": 1000,
            "crew_cli/reaper/worktree/herdr.py": 1000,
            "crew_cli/reaper/worktree/status.py": 1000,
            "crew_cli/reaper/worktree/cleanup.py": 1000,
        }
        for rel, limit in files.items():
            with self.subTest(module=rel):
                lines = len((SKILL_ROOT / rel).read_text(encoding="utf-8").splitlines())
                self.assertLessEqual(lines, limit, f"{rel} 行数 {lines} > {limit}")


if __name__ == "__main__":
    unittest.main()
