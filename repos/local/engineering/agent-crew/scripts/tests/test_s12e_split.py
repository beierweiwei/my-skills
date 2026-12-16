#!/usr/bin/env python3
"""S12e：pane-audit / crew-msg / crew-reaper 超长函数拆分后的结构护栏。

只守一件事：三个脚本内不存在 >80 行的函数（含嵌套函数）。
行为不变由 golden 对比与既有用例共同保证。
"""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parent.parent
TARGETS = ("pane-audit.py", "crew-msg.py", "crew-reaper.py")
# T269/T271：pane-audit/crew-reaper→reaper 包、crew-msg→receipts 包；包内模块同受 80 行约束。
_PKG_TARGETS = (
    sorted((_SCRIPTS.parent / "crew_cli" / "reaper").rglob("*.py"))
    + sorted((_SCRIPTS.parent / "crew_cli" / "receipts").rglob("*.py"))
)
MAX_LINES = 80


def long_functions(path_or_name) -> list[tuple[str, int]]:
    path = (Path(path_or_name) if isinstance(path_or_name, Path)
            else _SCRIPTS / path_or_name)
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        (node.name, node.end_lineno - node.lineno + 1)
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.end_lineno - node.lineno + 1 > MAX_LINES
    ]


class FunctionLengthTest(unittest.TestCase):
    def test_no_function_exceeds_80_lines(self):
        for filename in TARGETS:
            with self.subTest(filename=filename):
                offenders = long_functions(filename)
                self.assertEqual(
                    [], offenders,
                    f"{filename} 存在 >{MAX_LINES} 行函数：{offenders}",
                )

    def test_package_no_function_exceeds_80_lines(self):
        for path in _PKG_TARGETS:
            with self.subTest(module=str(path.relative_to(_SCRIPTS.parent))):
                offenders = long_functions(path)
                self.assertEqual([], offenders,
                                 f"{path.name} 存在 >{MAX_LINES} 行函数：{offenders}")


if __name__ == "__main__":
    unittest.main()
