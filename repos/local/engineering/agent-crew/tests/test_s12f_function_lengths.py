#!/usr/bin/env python3
"""S12f：crew_cli/ 与 tools/ 不留 >80 行函数、>1000 行文件（结构护栏）。

P5 迁移：原扫描 scripts/*.py；实现迁入 crew_cli 后改为扫描包与 tools。
行为不变由 golden 对比（--help / dry-run / 拒绝路径）与既有用例共同保证。
"""

from __future__ import annotations

import ast
import pathlib
import unittest

SKILL_ROOT = pathlib.Path(__file__).resolve().parent.parent
ROOTS = ("crew_cli", "tools")
FUNC_LIMIT = 80
FILE_LIMIT = 1000


def _py_files() -> list[pathlib.Path]:
    files: list[pathlib.Path] = []
    for name in ROOTS:
        base = SKILL_ROOT / name
        if not base.is_dir():
            continue
        files.extend(sorted(
            p for p in base.rglob("*.py")
            if "__pycache__" not in p.parts))
    return files


class FunctionLengthTest(unittest.TestCase):
    def test_no_function_over_limit(self) -> None:
        offenders: list[str] = []
        for path in _py_files():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    lines = node.end_lineno - node.lineno + 1
                    if lines > FUNC_LIMIT:
                        rel = path.relative_to(SKILL_ROOT).as_posix()
                        offenders.append(f"{rel}:{node.name}={lines}")
        self.assertEqual(offenders, [], "超长函数：" + ", ".join(offenders))


class FileLengthTest(unittest.TestCase):
    def test_no_file_over_limit(self) -> None:
        offenders: list[str] = []
        for path in _py_files():
            lines = len(path.read_text(encoding="utf-8").splitlines())
            if lines > FILE_LIMIT:
                rel = path.relative_to(SKILL_ROOT).as_posix()
                offenders.append(f"{rel}={lines}")
        self.assertEqual(offenders, [], "超长文件：" + ", ".join(offenders))


if __name__ == "__main__":
    unittest.main()
