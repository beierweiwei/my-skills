#!/usr/bin/env python3
"""S12d：init.py / doctor.py 不留 >80 行函数（结构护栏，不锁实现细节）。"""

from __future__ import annotations

import ast
import pathlib
import unittest

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent
LIMIT = 80
TARGETS = ("init.py", "doctor.py")


class FunctionLengthTest(unittest.TestCase):
    def test_no_function_over_limit(self) -> None:
        offenders: list[str] = []
        for name in TARGETS:
            tree = ast.parse((SCRIPTS / name).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    lines = node.end_lineno - node.lineno + 1
                    if lines > LIMIT:
                        offenders.append(f"{name}:{node.name}={lines}")
        self.assertEqual(offenders, [], "超长函数：" + ", ".join(offenders))


if __name__ == "__main__":
    unittest.main()
