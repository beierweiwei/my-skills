#!/usr/bin/env python3
"""S12f：全仓 scripts/*.py 不留 >80 行函数（结构护栏，不锁实现细节）。

行为不变由 golden 对比（--help / dry-run / 拒绝路径）与既有用例共同保证。
"""

from __future__ import annotations

import ast
import pathlib
import unittest

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent
LIMIT = 80


class FunctionLengthTest(unittest.TestCase):
    def test_no_function_over_limit(self) -> None:
        offenders: list[str] = []
        for path in sorted(SCRIPTS.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    lines = node.end_lineno - node.lineno + 1
                    if lines > LIMIT:
                        offenders.append(f"{path.name}:{node.name}={lines}")
        self.assertEqual(offenders, [], "超长函数：" + ", ".join(offenders))


if __name__ == "__main__":
    unittest.main()
