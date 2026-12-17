#!/usr/bin/env python3
"""2.2.22 T50：汇报术语面向用户（首句业务术语）断言（先红后绿）。

覆盖工单 T50 验收断言 1–5：
① A5.4 含六要素：首句规则（UI/业务术语）、禁止清单、技术明细/证据段、
   正例、反例、自检；
② 7 角色 × 双栈 = 14 份模板的汇报/回执动作行含首句业务术语口径
   （「首句」+「业务术语」，或 S3 精简表述「结论（现在能不能用…」）与
   技术明细延后（「技术明细」/「技术细节」+「另段」），且模板指向 A5.4
   （并入现有行，不新增行；S1–S3 后 worker 用「技术细节」，helm 把 A5.4
   指针放在「回复格式」段）；
③ 模板行数/字节预算不破（crew-lint BUDGETS；role budget 测试在发布门复跑）；
④ 模板不复制 A5.4 全文，只写动作/指针；
⑤ crew-lint（含 purity）全绿。

grep 断言只落在 references/ 与 templates/ 生产目录。
"""

from __future__ import annotations

import os
import subprocess
import unittest
from pathlib import Path

import _support  # noqa: E402
import template_loader

REPO_ROOT = Path(__file__).resolve().parent.parent
ACCEPTANCE = "references/crew-acceptance.md"
RUNTIMES = ("qoder", "opencode")
ROLES = ("helm", "firstmate", "reviewer", "runner", "builder", "planner", "scout")
ROLE_FILES = tuple(f"templates/agents/{runtime}/{role}.md" for runtime in RUNTIMES for role in ROLES)
TECH_DETAIL_TERMS = ("技术明细", "技术细节")
CONCLUSION_PHRASE = "结论（现在能不能用"


def read(rel: str) -> str:
    return template_loader.read_template(rel, REPO_ROOT)


def a54_block() -> str:
    acceptance = read(ACCEPTANCE)
    start = acceptance.find("- **A5.4 ")
    if start < 0:
        raise AssertionError("crew-acceptance 缺少 A5.4")
    rest = acceptance[start:]
    end = rest.find("- **A5.5 ")
    if end < 0:
        raise AssertionError("A5.4 缺少终点 A5.5")
    return rest[:end]


class A54TermsTest(unittest.TestCase):
    """断言 1：A5.4 六要素齐全。"""

    def test_first_sentence_rule_and_ui_terms(self):
        block = a54_block()
        for phrase in (
            "首句",
            "现在能不能用、到哪一步",
            "UI/业务术语",
            "页面名",
            "按钮名",
            "状态名",
            "流程节点",
            "业务对象名",
        ):
            self.assertIn(phrase, block, f"A5.4 缺首句规则要素：{phrase}")

    def test_ban_list(self):
        block = a54_block()
        for phrase in (
            "禁止清单",
            "类/函数/脚本名",
            "commit hash",
            "日志",
            "表名",
            "接口路径",
            "内部编号",
            "T*/B-*/D-*",
            "角色黑话",
            "worker/adversary/guard/helm",
        ):
            self.assertIn(phrase, block, f"A5.4 禁止清单缺少：{phrase}")

    def test_technical_detail_and_evidence_section(self):
        block = a54_block()
        for phrase in ("技术明细", "证据", "可选", "省略", "一个入口或路径"):
            self.assertIn(phrase, block, f"A5.4 技术明细段缺少：{phrase}")

    def test_positive_and_negative_examples(self):
        block = a54_block()
        self.assertIn("正例", block, "A5.4 缺少正例")
        self.assertIn("反例", block, "A5.4 缺少反例")
        positive = block.split("正例", 1)[1].split("反例", 1)[0]
        self.assertRegex(positive, r"[\u4e00-\u9fff]{4,}", "正例需为业务语言句子")
        negative = block.split("反例", 1)[1]
        self.assertRegex(negative, r"[\u4e00-\u9fff]{4,}", "反例需为业务语言句子")

    def test_self_check_points_to_a57(self):
        block = a54_block()
        self.assertIn("自检", block, "A5.4 缺少自检")
        self.assertIn("A5.7", block, "A5.4 自检应指向 A5.7")


class RoleTemplateTermsTest(unittest.TestCase):
    """断言 2/4：14 模板汇报/回执行动作行含三词且只写动作/指针。"""

    def test_all_role_files_present(self):
        for rel in ROLE_FILES:
            self.assertTrue((REPO_ROOT / rel).is_file(), f"缺少模板：{rel}")

    def has_conclusion_first(self, line: str) -> bool:
        """首句业务术语口径：完整表述或精简结论句二选一。"""
        return ("首句" in line and "业务术语" in line) or CONCLUSION_PHRASE in line

    def has_technical_defer(self, line: str) -> bool:
        return "另段" in line and any(term in line for term in TECH_DETAIL_TERMS)

    def test_report_action_line_has_terms(self):
        for rel in ROLE_FILES:
            text = read(rel)
            lines = [
                line for line in text.splitlines()
                if self.has_conclusion_first(line)
                and self.has_technical_defer(line)
            ]
            with self.subTest(rel=rel):
                self.assertTrue(
                    lines,
                    f"{rel} 缺少同时含首句业务术语口径与{'/'.join(TECH_DETAIL_TERMS)}另段的汇报/回执行",
                )
                self.assertIn("A5.4", text, f"{rel} 汇报口径未指向 A5.4")

    def test_templates_do_not_copy_a54_body(self):
        for rel in ROLE_FILES:
            text = read(rel)
            with self.subTest(rel=rel):
                for phrase in ("禁止清单", "页面名", "按钮名", "角色黑话", "技术明细/证据段"):
                    self.assertNotIn(phrase, text, f"{rel} 复制了 A5.4 正文：{phrase}")


class LintGreenTest(unittest.TestCase):
    """断言 3/5：lint（含 BUDGETS 与 purity）全绿。"""

    def run_lint(self, *extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [*_support.script_argv('scripts/crew-lint.py'), *extra],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            check=False,
        )

    def test_crew_lint_green(self):
        proc = self.run_lint()
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("crew-lint: ok", proc.stdout)

    def test_crew_lint_purity_green(self):
        proc = self.run_lint("--purity")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("purity ok", proc.stdout)


if __name__ == "__main__":
    unittest.main()
