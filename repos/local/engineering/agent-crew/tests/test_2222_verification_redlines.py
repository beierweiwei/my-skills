#!/usr/bin/env python3
"""2.2.22 VR：verification-redlines.md 与验收口径接线断言（先红后绿）。

覆盖工单 VR-doc 验收断言 1–8：
① VR 文件存在、VR1–VR6 六块齐全、每块含「映射：」且引用 A/F/X 编号；
② 不含 CASE 特有词（3000 / QQ / req2. / SempClaw / FDE / thread workspace / UI 100%）；
③ 凭据正文唯一在 X2：VR4 不含 X2 原句（0600 / install -m 600 / 平台 env）；
   X2 含句级禁止位置清单；
④ A3.4 三分法措辞与 plan 一致；A3.1–A3.3 文案不变（T53/2.2.33 起为全行/整段快照锁定）；
⑤ A4/A5 只保留 VR 指针行（A4 为项目验收口径映射），A5 模板不动；
⑥ F6 只加指针、G6/R5 无改动、VR 不复述 A3/F6 全文、VR5 末句与 A3.4 一致；
⑦ SKILL.md「读哪里」行含 verification-redlines.md（T55/2.2.33 去行号耦合，结构定位）；
⑧ crew-lint 与 --purity 全绿。

grep 断言只落在生产目录 references/ 与 SKILL.md，不扫 tests/ 反向断言。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

import _support  # noqa: E402
import template_loader

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rule_docs import rule_text  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
VR_FILE = "references/verification-redlines.md"
RULES = "references/crew-rules.md"
ACCEPTANCE = "references/crew-acceptance.md"
SKILL = "SKILL.md"

CASE_TERMS = ("3000", "QQ", "req2.", "SempClaw", "FDE", "thread workspace", "UI 100%")
X2_BANNED_IN_VR4 = ("0600", "install -m 600", "平台 env")
X2_LOCATIONS = "禁止复制进仓库、平台、共享目录、证据与对话"
MAPPING_RE = re.compile(r"^映射：(?P<refs>.+)$", re.MULTILINE)
AFX_REF_RE = re.compile(r"(?<![A-Za-z0-9])(?:A\d+(?:\.\d+)?|F\d+(?:\.\d+)?|X\d+(?:\.\d+)?)(?![A-Za-z0-9])")

# T53（2.2.33）：A3.1–A3.3 全行/整段快照（逐字节锁定；改动任何一词即红）
A31_SNAPSHOT = (
    "- **A3.1 四要素**：声明「已完成 / 可验收」必须同时具备：\n"
    "  1. **目标入口可访问**：交给 Captain 的入口现场可打开或可执行；只有本机旁路能通不算；\n"
    "  2. **版本一致**：入口实际运行的版本与声明交付的版本一致（`SKILL.md` 版本、配置 "
    "`skillVersion` 与 manifest 一致，由 `crew doctor` 的 `install.version`/`skill.source` "
    "复核；预览 = 交付）；预览/快照在提交后刷新并核对指纹，不用旧快照冒充；\n"
    "  3. **抽验与映射齐全**：A1 抽验表、A2 自验结果、A4 验收口径映射齐备，每条能给出当次操作或可复跑命令；\n"
    "  4. **未竟项列出**：未做、未验、待 Captain 的逐条列；没有写「无」。\n"
)
A32_SNAPSHOT = (
    "- **A3.2 呈报包**：四要素 + 抽验表 + doctor 结果；缺一不得声明完成。"
    "人工确认按项目红线与授权执行，不设额外关卡。"
)
A33_SNAPSHOT = (
    "- **A3.3 关键决策证据**：涉主数据/架构口径/验收口径/数据安全/范围变更的关键决策交付，"
    "完成声明须附独立对抗审查报告路径与 PASS（或 P0 清零/阻断清零）记录；"
    "缺失按 `review.md` D7 阻断，不得声明完成。"
)


def read(rel: str) -> str:
    return template_loader.read_template(rel, REPO_ROOT)


def line_with(text: str, prefix: str) -> str:
    line = next((ln for ln in text.splitlines() if ln.startswith(prefix)), None)
    if line is None:
        raise AssertionError(f"缺少行：{prefix}")
    return line


def section(text: str, start: str, end: str | None = "\n## ") -> str:
    begin = text.find(start)
    if begin < 0:
        raise AssertionError(f"缺少章节：{start}")
    rest = text[begin + len(start):]
    if end is None:
        return rest
    tail = rest.find(end)
    if tail < 0:
        raise AssertionError(f"章节「{start}」缺少终点：{end}")
    return rest[:tail]


class VerificationRedlinesDocTest(unittest.TestCase):
    """断言 1–3：VR 文档结构、无项目特有词、凭据正文唯一在 X2。"""

    @classmethod
    def setUpClass(cls):
        path = REPO_ROOT / VR_FILE
        if not path.is_file():
            raise AssertionError(f"缺少文件：{VR_FILE}")
        cls.text = read(VR_FILE)

    def test_vr1_to_vr6_blocks_with_afx_mapping(self):
        for number in range(1, 7):
            heading = f"## VR{number} "
            self.assertIn(heading, self.text, f"缺少 {heading.strip()} 块")
        for number in range(1, 7):
            end = "\n## " if number < 6 else None
            chunk = section(self.text, f"## VR{number} ", end)
            mappings = MAPPING_RE.findall(chunk)
            self.assertEqual(1, len(mappings), f"VR{number} 应恰有一行「映射：」")
            self.assertTrue(
                AFX_REF_RE.search(mappings[0]),
                f"VR{number} 映射缺少 A/F/X 编号：{mappings[0]}",
            )

    def test_no_case_specific_terms(self):
        for term in CASE_TERMS:
            self.assertNotIn(term, self.text, f"VR 正文混入 CASE 特有词：{term}")

    def test_credential_rule_lives_only_in_x2(self):
        vr4 = section(self.text, "## VR4 ", "\n## ")
        self.assertIn("X2", vr4, "VR4 未指向 X2")
        for banned in X2_BANNED_IN_VR4:
            self.assertNotIn(banned, vr4, f"VR4 复制了 X2 原句：{banned}")
        x2 = rule_text("X2")
        self.assertIn(X2_LOCATIONS, x2, "X2 缺少句级禁止位置清单")


class AcceptanceWiringTest(unittest.TestCase):
    """断言 4–5：A3.4 只留指针 + 强度判定、A3.1–A3.3 不变、A4/A5 只加指针。"""

    def test_a34_pointer_only(self):
        acceptance = read(ACCEPTANCE)
        a34 = line_with(acceptance, "- **A3.4 ")
        for phrase in (
            "证据层级与完成判定",
            "verification-redlines.md",
            "VR1 层级 / VR5 用户路径",
            "证据层级（模拟/单点/全量用户路径）",
            "收口/完成/停止",
        ):
            self.assertIn(phrase, a34, f"A3.4 缺少：{phrase}")
        for restatement in ("①面向最终用户的业务功能交付", "②技能/规则/模板",
                            "③调研/评审/发布维护类交付"):
            self.assertNotIn(restatement, a34, f"A3.4 仍逐句复述：{restatement}")

    def test_a31_to_a33_unchanged(self):
        """T53（2.2.33）：A3.1–A3.3 全行/整段快照断言（对齐 A3.3 已有锁定强度）。

        快照=当前生产文本逐字节拷贝；任何一词改动（含局部改写）都会红。
        变异验证：改 A3.1 任一字 → 本测试红；还原 → 绿。
        """
        acceptance = read(ACCEPTANCE)
        begin = acceptance.find("- **A3.1 ")
        end = acceptance.find("- **A3.2 ")
        self.assertGreaterEqual(begin, 0, "缺少 A3.1 条目")
        self.assertGreater(end, begin, "缺少 A3.2 条目")
        self.assertEqual(A31_SNAPSHOT, acceptance[begin:end],
                         "A3.1 文案被改动（全段快照不符）")
        a32 = line_with(acceptance, "- **A3.2 ")
        self.assertEqual(A32_SNAPSHOT, a32, "A3.2 文案被改动（全行快照不符）")
        a33 = line_with(acceptance, "- **A3.3 ")
        self.assertEqual(A33_SNAPSHOT, a33, "A3.3 文案被改动（全行快照不符）")

    def test_no_internal_review_numbering_in_production_references(self):
        offenders = []
        for path in sorted((REPO_ROOT / "references").glob("*.md")):
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if re.search(r"S-[A-Z]?\d", line):
                    offenders.append(f"{path.relative_to(REPO_ROOT)}:{lineno}")
        self.assertEqual([], offenders, f"生产 references 含内部审查编号 S-*：{offenders}")

    def test_a4_a5_pointer_only(self):
        acceptance = read(ACCEPTANCE)
        a4 = section(acceptance, "## A4 ", "## A5 ")
        a5 = acceptance.split("## A5 ", 1)[1]
        for chunk, label in ((a4, "A4"), (a5, "A5")):
            hits = [ln for ln in chunk.splitlines() if "verification-redlines.md" in ln]
            self.assertEqual(1, len(hits), f"{label} 应只有一行 VR 指针")
            self.assertTrue(hits[0].lstrip().startswith("- **A"), "指针行应为编号条目")
        self.assertIn("| 验收项（需求/流程图节点/验收用例） | 项目验收口径（项目自定） |",
                      a4, "A4 项目验收口径映射表被改动")
        self.assertIn("A5.6 模板", acceptance, "A5 模板条目丢失")
        self.assertIn("细节：", a5, "A5 模板内容被改动")
        self.assertIn("一个入口或路径", a5, "A5 证据入口被改动")


class RulesWiringTest(unittest.TestCase):
    """断言 6：F6 指针、G6/R5 无改动、防三角引用、VR5 与 A3.4 一致。"""

    def test_f6_pointer_without_rewriting(self):
        receipts = read("references/receipts.md")
        f6 = rule_text("F6")
        for phrase in ("真实运行证据", "grep/lint/schema 测试为主证据", "smoke feature"):
            self.assertIn(phrase, f6, f"F6 原正文被改动，缺少：{phrase}")
        pointers = [
            ln for ln in receipts.splitlines()
            if "verification-redlines.md" in ln and "VR1" in ln and "VR5" in ln
        ]
        self.assertEqual(1, len(pointers), "F6 缺少唯一的 VR1/VR5 指针行")

    def test_g6_and_r5_untouched(self):
        g6 = rule_text("G6")
        self.assertIn("口头决策落盘", g6)
        self.assertNotIn("verification-redlines.md", g6, "G6 不应新增 VR 指针")
        r5 = rule_text("R5")
        self.assertIn("反馈分诊", r5)
        self.assertNotIn("verification-redlines.md", r5, "R5 不应新增 VR 指针")

    def test_vr_body_does_not_restate_rules(self):
        text = read(VR_FILE)
        for phrase in ("prove-it-works", "pstack 原名", "create-verification-skill"):
            self.assertNotIn(phrase, text, f"VR 正文复述 F6 全文：{phrase}")
        for phrase in ("目标入口可访问", "未竟项列出", "版本一致："):
            self.assertNotIn(phrase, text, f"VR 正文复述 A3.1 四要素：{phrase}")

    def test_vr5_completion_clause_matches_a34(self):
        vr5 = section(read(VR_FILE), "## VR5 ", "\n## ")
        self.assertIn("其他交付类型按 A3.4 分档判定", vr5, "VR5 末句未按 A3.4 分档")


class SkillEntryTest(unittest.TestCase):
    """断言 7（T55/2.2.33 去行号耦合）：「读哪里」行含 VR 指针，不锁行号。"""

    def test_read_where_line_points_to_vr(self):
        lines = read(SKILL).splitlines()
        read_where_lines = [ln for ln in lines if ln.startswith("**读哪里**")]
        self.assertEqual(
            1, len(read_where_lines),
            f"SKILL.md 应恰有一行「**读哪里**」开头，实际 {len(read_where_lines)} 行")
        self.assertIn("verification-redlines.md", read_where_lines[0],
                      "「读哪里」行缺少 VR 指针")


class LintGreenTest(unittest.TestCase):
    """断言 8：crew-lint 与 --purity 全绿。"""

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
