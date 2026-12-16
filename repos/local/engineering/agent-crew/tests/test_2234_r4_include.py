#!/usr/bin/env python3
"""R4：include 展开单一实现（dispatch / crew-lint 共用）。

覆盖：
① 唯一实现：dispatch 与 crew-lint 的 `expand_includes` 就是 `template_include` 同一函数；
② 失败语义：缺失 / 绝对路径 / 越界（`../`）/ 循环 / 嵌套过深均抛 IncludeError；
③ 顺序保真：golden 断言 include 原位展开，章节顺序不变（不只比行集）。
"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

from crew_cli.core import template_include as template_include  # noqa: E402


def load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


dispatch = load("dispatch_r4", "dispatch.py")
lint = load("crew_lint_r4", "crew-lint.py")


class SharedImplementationTest(unittest.TestCase):
    def test_dispatch_and_lint_share_one_implementation(self):
        self.assertIs(dispatch.expand_includes, template_include.expand_includes)
        self.assertIs(lint.expand_includes, template_include.expand_includes)
        self.assertTrue(issubclass(template_include.IncludeError, ValueError))


class IncludeFailureTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def write(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_missing(self):
        with self.assertRaisesRegex(template_include.IncludeError, "不存在"):
            template_include.expand_includes("{{include:nope.md}}", self.root)

    def test_absolute_path(self):
        with self.assertRaisesRegex(template_include.IncludeError, "绝对路径"):
            template_include.expand_includes("{{include:/etc/passwd}}", self.root)

    def test_escape_parent(self):
        self.write("outside.md", "越界内容\n")
        with self.assertRaisesRegex(template_include.IncludeError, "越出技能根"):
            template_include.expand_includes("{{include:../outside.md}}", self.root)

    def test_cycle(self):
        self.write("a.md", "A\n{{include:b.md}}\n")
        self.write("b.md", "B\n{{include:a.md}}\n")
        with self.assertRaisesRegex(template_include.IncludeError, "循环引用"):
            template_include.expand_includes("{{include:a.md}}", self.root)

    def test_depth_limit(self):
        for index in range(8):
            body = f"层 {index}\n"
            if index < 7:
                body += f"{{{{include:f{index + 1}.md}}}}\n"
            self.write(f"f{index}.md", body)
        with self.assertRaisesRegex(template_include.IncludeError, "嵌套过深"):
            template_include.expand_includes("{{include:f0.md}}", self.root)


class IncludeOrderTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_inline_expansion_preserves_section_order(self):
        (self.root / "_shared").mkdir()
        (self.root / "_shared" / "b.md").write_text(
            "## 二\n内容二\n\n## 三\n内容三\n", encoding="utf-8")
        text = "# 标题\n\n## 一\n内容一\n\n{{include:_shared/b.md}}\n\n## 四\n内容四\n"
        expected = (
            "# 标题\n\n## 一\n内容一\n\n"
            "## 二\n内容二\n\n## 三\n内容三\n\n"
            "## 四\n内容四\n"
        )
        self.assertEqual(
            expected, template_include.expand_includes(text, self.root))


if __name__ == "__main__":
    unittest.main(verbosity=2)
