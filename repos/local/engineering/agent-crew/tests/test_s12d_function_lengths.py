#!/usr/bin/env python3
"""S12d：init.py / doctor.py 不留 >80 行函数（结构护栏，不锁实现细节）。"""

from __future__ import annotations

import ast
import pathlib
import unittest

SKILL_ROOT = pathlib.Path(__file__).resolve().parent.parent
LIMIT = 80
TARGETS = ("crew_cli/admin/init", "crew_cli/admin/doctor")


class FunctionLengthTest(unittest.TestCase):
    def test_no_function_over_limit(self) -> None:
        offenders: list[str] = []
        for rel in TARGETS:
            for path in sorted((SKILL_ROOT / rel).rglob("*.py")):
                tree = ast.parse(path.read_text(encoding="utf-8"))
                for node in ast.walk(tree):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        lines = node.end_lineno - node.lineno + 1
                        if lines > LIMIT:
                            offenders.append(f"{path.name}:{node.name}={lines}")
        self.assertEqual(offenders, [], "超长函数：" + ", ".join(offenders))


if __name__ == "__main__":
    unittest.main()
