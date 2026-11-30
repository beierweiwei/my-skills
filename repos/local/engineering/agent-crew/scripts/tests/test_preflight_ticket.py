#!/usr/bin/env python3
"""S3：crew-preflight.py --ticket 校验工单 `## 并行依赖分析`。

核心反例四类（多切片缺节、判定拼写错、上限 5、冲突点字段缺失）必须 rc≠0；
round-3 增补：空冲突点后接下一行 bullet、多切片无「并行」关键词也必须 rc≠0。
正例：parallel（冲突点写「无」）/ serial / interface-first rc=0；单切片工单可省略该节（不适用跳过）。
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
PREFLIGHT = SCRIPTS / "crew-preflight.py"

BASE = """# 工单：示例
## 目标
演示并行依赖分析校验。
## 边界
只改示例文件。
## 验收断言
preflight 通过或拒绝。
"""

MULTI = BASE + "## 切片\n- A 与 B 两片并行\n"
SINGLE = BASE.replace("演示并行依赖分析校验。", "演示普通工单校验。")
SHAPE_MULTI = SINGLE + "## 切片\n- A：读 a 写 b\n- B：读 c 写 d\n"
SHAPE_SINGLE = SINGLE + "## 切片\n- A：读 a 写 b\n"

VALID = """## 并行依赖分析
- 切片与输入输出：A：读 a.py 写 b.py；B：读 c.py 写 d.py
- 依赖：无
- 判定：{verdict}；并行上限：{limit}
- 冲突点：{conflict}
- 依据：不同文件、不同仓、无共享安装根
"""

EMPTY_CONFLICT = VALID.format(
    verdict="parallel", limit="2/4", conflict="x").replace(
        "- 冲突点：x\n", "- 冲突点：\n")


def _load():
    spec = importlib.util.spec_from_file_location("crew_preflight_ticket", PREFLIGHT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pf = _load()


class ValidateSectionTest(unittest.TestCase):
    def test_four_counterexamples_rejected(self):
        missing_conflict = VALID.format(
            verdict="parallel", limit="2/4", conflict="x").replace(
                "- 冲突点：x\n", "")
        cases = {
            "多切片缺节": MULTI,
            "判定拼写错": BASE + VALID.format(
                verdict="paralel", limit="2/4", conflict="a.py"),
            "上限 5": BASE + VALID.format(
                verdict="parallel", limit="5/4", conflict="a.py"),
            "冲突点字段缺失": BASE + missing_conflict,
            "空冲突点+下一行 bullet": BASE + EMPTY_CONFLICT,
            "多切片无关键词": SHAPE_MULTI,
        }
        for name, text in cases.items():
            with self.subTest(case=name):
                errors, _values = pf.validate_parallel_section(text)
                self.assertTrue(errors, f"{name} 应报错")

    def test_three_verdicts_accepted(self):
        cases = {
            "parallel": ("parallel", "2/4", "无"),
            "serial": ("serial", "1/4", "无"),
            "interface-first": ("interface-first", "2/4", "无"),
        }
        for name, (verdict, limit, conflict) in cases.items():
            with self.subTest(verdict=name):
                errors, values = pf.validate_parallel_section(
                    BASE + VALID.format(verdict=verdict, limit=limit,
                                        conflict=conflict))
                self.assertEqual([], errors)
                self.assertEqual(verdict, values["判定"])

    def test_empty_conflict_with_next_bullet_rejected(self):
        errors, values = pf.validate_parallel_section(BASE + EMPTY_CONFLICT)
        self.assertTrue(any("冲突点" in item for item in errors), errors)
        self.assertEqual("", values.get("冲突点"))

    def test_multi_slice_without_keyword_rejected(self):
        errors, _values = pf.validate_parallel_section(SHAPE_MULTI)
        self.assertTrue(any("缺少固定节" in item for item in errors), errors)

    def test_single_slice_structure_skipped(self):
        errors, values = pf.validate_parallel_section(SHAPE_SINGLE)
        self.assertEqual([], errors)
        self.assertIs(False, values.get("applicable"))

    def test_placeholder_conflict_rejected(self):
        text = BASE + VALID.format(verdict="parallel", limit="2/4",
                                   conflict="<无｜具体文件/安装根>")
        errors, _values = pf.validate_parallel_section(text)
        self.assertTrue(any("冲突点" in item for item in errors), errors)

    def test_unfilled_placeholder_conflict_rejected(self):
        """T103：TBD/TODO/待填/xxx 不是合法冲突点。"""
        for placeholder in ("TBD", "todo", "待填", "xxx", "XXX"):
            with self.subTest(placeholder=placeholder):
                text = BASE + VALID.format(
                    verdict="parallel", limit="2/4", conflict=placeholder)
                errors, _values = pf.validate_parallel_section(text)
                self.assertTrue(any("冲突点" in item for item in errors), errors)

    def test_real_conflict_values_accepted(self):
        """T103 正例：写「无」或具体文件仍合法。"""
        for conflict in ("无", "scripts/a.py"):
            with self.subTest(conflict=conflict):
                text = BASE + VALID.format(
                    verdict="serial", limit="1/4", conflict=conflict)
                errors, _values = pf.validate_parallel_section(text)
                self.assertEqual([], errors)

    def test_single_slice_with_path_not_mistaken_for_multi(self):
        """T106：单切片条目带路径（含 /）不得被当成多切片。"""
        cases = {
            "切片节单条": SINGLE + "## 切片\n- 切片A：改 scripts/a.py\n",
            "正文单条": SINGLE + "- 切片A：改 scripts/a.py\n",
        }
        for name, text in cases.items():
            with self.subTest(case=name):
                errors, values = pf.validate_parallel_section(text)
                self.assertEqual([], errors)
                self.assertIs(False, values.get("applicable"))

    def test_two_slice_items_with_paths_still_require_section(self):
        """T106 反例：两条切片条目（各带路径）仍判多切片。"""
        text = SINGLE + "## 切片\n- 切片A：改 scripts/a.py\n- 切片B：改 scripts/b.py\n"
        errors, _values = pf.validate_parallel_section(text)
        self.assertTrue(any("缺少固定节" in item for item in errors), errors)

    def test_single_slice_without_section_skipped(self):
        errors, values = pf.validate_parallel_section(SINGLE)
        self.assertEqual([], errors)
        self.assertIs(False, values.get("applicable"))

    def test_missing_field_rejected(self):
        text = BASE + VALID.format(verdict="serial", limit="1/4", conflict="无")
        text = text.replace("- 依据：不同文件、不同仓、无共享安装根\n", "")
        errors, _values = pf.validate_parallel_section(text)
        self.assertTrue(any("依据" in item for item in errors), errors)


class CliExitCodeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "repo"
        self.root.mkdir()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()

    def run_ticket(self, text: str) -> subprocess.CompletedProcess:
        ticket = self.tmp / "ticket.md"
        ticket.write_text(text, encoding="utf-8")
        env = {"PATH": str(self.bin), "HOME": str(self.tmp)}
        return subprocess.run(
            [sys.executable, str(PREFLIGHT), "--root", str(self.root),
             "--json", "--ticket", str(ticket)],
            capture_output=True, text=True, env=env, cwd=str(self.tmp))

    def test_counterexample_cli_nonzero(self):
        missing_conflict = VALID.format(
            verdict="parallel", limit="2/4", conflict="x").replace(
                "- 冲突点：x\n", "")
        cases = {
            "多切片缺节": MULTI,
            "判定拼写错": BASE + VALID.format(
                verdict="paralel", limit="2/4", conflict="a.py"),
            "上限 5": BASE + VALID.format(
                verdict="parallel", limit="5/4", conflict="a.py"),
            "冲突点字段缺失": BASE + missing_conflict,
            "空冲突点+下一行 bullet": BASE + EMPTY_CONFLICT,
            "多切片无关键词": SHAPE_MULTI,
            "占位符冲突点": BASE + VALID.format(
                verdict="parallel", limit="2/4", conflict="TBD"),
        }
        for name, text in cases.items():
            with self.subTest(case=name):
                proc = self.run_ticket(text)
                self.assertNotEqual(0, proc.returncode,
                                    proc.stdout + proc.stderr)
                data = json.loads(proc.stdout)
                parallel = next(item for item in data["checks"]
                                if item["id"] == "parallel")
                self.assertFalse(parallel["ok"], name)

    def test_valid_cli_zero(self):
        cases = {
            "parallel": ("parallel", "2/4", "无"),
            "serial": ("serial", "1/4", "无"),
            "interface-first": ("interface-first", "2/4", "无"),
        }
        for name, (verdict, limit, conflict) in cases.items():
            with self.subTest(verdict=name):
                proc = self.run_ticket(
                    BASE + VALID.format(verdict=verdict, limit=limit,
                                        conflict=conflict))
                self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
                data = json.loads(proc.stdout)
                parallel = next(item for item in data["checks"]
                                if item["id"] == "parallel")
                self.assertTrue(parallel["ok"], parallel)

    def test_single_slice_cli_zero(self):
        proc = self.run_ticket(SINGLE + "## 切片\n- 切片A：改 scripts/a.py\n")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        parallel = next(item for item in data["checks"]
                        if item["id"] == "parallel")
        self.assertTrue(parallel["ok"], parallel)
        self.assertIn("不适用", parallel["value"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
