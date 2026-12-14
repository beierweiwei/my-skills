#!/usr/bin/env python3
"""crew-lint.py 用例：python3 scripts/tests/test_crew_lint.py

覆盖四类检查：行数预算、规则编号引用（含区间端点/中间号）、裸指针、跨文档重复句；
以及全绿低输出与 SKILL frontmatter 版本解析。全部在临时目录构造最小技能树。
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "crew-lint.py"
REPO_ROOT = Path(__file__).resolve().parent.parent.parent

# T133：写权 lint 专属单测直接调用检查函数（只跑该规则，不触发无关检查）。
_spec = importlib.util.spec_from_file_location("crew_lint_unit", SCRIPT)
lint = importlib.util.module_from_spec(_spec)
sys.modules["crew_lint_unit"] = lint
_spec.loader.exec_module(lint)

BUDGET_CASES = (
    ("templates/AGENTS-编排节.md", 151, 150),
    ("templates/agents/qoder/helm.md", 81, 80),
    ("templates/agents/qoder/builder.md", 51, 50),
    ("templates/agents/opencode/helm.md", 81, 80),
    ("templates/agents/opencode/firstmate.md", 81, 80),
    ("templates/agents/opencode/builder.md", 51, 50),
)
ROLE_FILES = (
    "templates/agents/qoder/helm.md",
    "templates/agents/qoder/firstmate.md",
    "templates/agents/qoder/builder.md",
    "templates/agents/qoder/planner.md",
    "templates/agents/qoder/reviewer.md",
    "templates/agents/qoder/runner.md",
    "templates/agents/qoder/scout.md",
    "templates/agents/opencode/helm.md",
    "templates/agents/opencode/firstmate.md",
    "templates/agents/opencode/builder.md",
    "templates/agents/opencode/planner.md",
    "templates/agents/opencode/reviewer.md",
    "templates/agents/opencode/runner.md",
    "templates/agents/opencode/scout.md",
)
SHARED_FILES = (
    "templates/agents/_shared/helm.body.md",
    "templates/agents/_shared/firstmate.body.md",
    "templates/agents/_shared/builder.body.md",
    "templates/agents/_shared/planner.body.md",
    "templates/agents/_shared/reviewer.body.md",
    "templates/agents/_shared/runner.body.md",
    "templates/agents/_shared/scout.body.md",
)


def index_text() -> str:
    """S1 索引页夹具：覆盖全部编号，正文在（可缺省的）目标文档。"""
    rows = [
        ("§0 入口与角色继承", "orchestration-core.md"),
        ("§0 角色→模型选择", "dispatch.md"),
        ("D1–D2、D8–D10", "dispatch.md"),
        ("D3–D6", "receipts.md"),
        ("D7", "review.md"),
        ("R1–R6", "receipts.md"),
        ("W1–W3、W5", "orchestration-core.md"),
        ("W4", "receipts.md"),
        ("WT1–WT5", "parallel-worktree.md"),
        ("O1–O3", "receipts.md"),
        ("F1–F3", "dispatch.md"),
        ("F4", "receipts.md"),
        ("F5", "review.md"),
        ("F6", "receipts.md"),
        ("F7–F9", "dispatch.md"),
        ("F10", "reporting.md"),
        ("F11–F12", "orchestration-core.md"),
        ("F13–F17", "review.md"),
        ("P1–P3", "receipts.md"),
        ("G1–G7", "orchestration-core.md"),
        ("S1–S4、S4.1–S4.2、S4.4–S4.8", "dispatch.md"),
        ("S4.3", "receipts.md"),
        ("X1–X2", "orchestration-core.md"),
        ("A1–A5", "crew-acceptance.md"),
        ("VR1–VR6", "verification-redlines.md"),
    ]
    lines = ["# 规则索引", "", "| 编号 | 唯一正文 | 主题 |", "|---|---|---|"]
    lines += [f"| {ident} | `{doc}` | 夹具 |" for ident, doc in rows]
    return "\n".join(lines) + "\n"


def receipts_text() -> str:
    fields = (
        "`receipt_id` `from` `runtime` `task` `ts` `status` `commit` "
        "`changed_files[]` `evidence[]` `work_slot` `findings[]` `summary` "
        "`missing[]` `task_refs` `completion` `remaining[]` `kind` "
        "`decisions_needed[]` `phase` `to` `handoff_read_bytes` `gate`"
    )
    return "# 回执\n\n" + fields + "\n"


def acceptance_text() -> str:
    return ("\n".join(f"## A{i} 规则{i}\n" for i in range(1, 6))
            + "\n- **A5.6 验收模板**（夹具）。\n")


class CrewLintTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "skill"
        self.root.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    # ---- helpers ---------------------------------------------------------

    def portable_agents(self, rules: str = "D1–D6", accept: str = "A1–A5") -> str:
        return (
            "# AGENTS\n\n"
            "技能根见 `.planning/orchestration.json` 的 `skillRoot`。\n"
            f"规则见 `references/crew-rules.md`（{rules}）与 "
            f"`references/crew-acceptance.md`（{accept}）。\n"
        )

    def write(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def make_skill(self) -> None:
        self.write("references/crew-rules.md", index_text())
        self.write("references/crew-acceptance.md", acceptance_text())
        self.write("references/receipts.md", receipts_text())
        self.write(
            "scripts/crew-msg.py",
            "RECEIPT_FIELDS = (\"receipt_id\", \"from\", \"runtime\", "
            "\"task\", \"ts\", \"status\", \"commit\", "
            "\"changed_files\", \"evidence\", \"work_slot\", "
            "\"findings\", \"summary\", \"missing\")\n",
        )
        self.write("templates/AGENTS-编排节.md", self.portable_agents())
        for rel in ROLE_FILES:
            self.write(rel, "# 角色\n\n规则：{{crew_rules}}（D1–D6）。\n")
        for rel in SHARED_FILES:
            self.write(rel, "## 引用\n\n规则：{{crew_rules}}（D1–D6）。\n")
        # 汇报分流夹具：共享正文承接分流；运行时面覆盖 include 与独立正文两种渲染路径。
        split = (
            "## 引用\n\n规则：{{crew_rules}}（D1–D6）。\n\n"
            "## 回复格式\n"
            "- 分流：进度/汇报/日报/到哪一步/整体进度等进度问询 → 按 `reporting.md` "
            "对应节（触发时三块 / 日报 / 整体进度）；日常对话 → 日常三句；"
            "Captain 问是否完成 → 三块结论句（reporting.md），A5.6 仅主动呈报用；"
            "完成或可验收 → A5/A5.6。A5.6 仅用于验收/阶段呈报，不得用于进度答问。\n"
            "- 时间口径：时间取 `date` 实际值（FB-070），禁估算、禁时区混用。\n"
        )
        for role in ("helm", "firstmate"):
            self.write(f"templates/agents/_shared/{role}.body.md", split)
            for runtime in ("claude", "qoder"):
                self.write(
                    f"templates/agents/{runtime}/{role}.md",
                    "# 角色\n\n"
                    f"{{{{include:templates/agents/_shared/{role}.body.md}}}}\n\n"
                    "## 运行时补充\n",
                )
        self.write(
            "templates/agents/opencode/helm.md",
            "# 角色\n\n{{include:templates/agents/_shared/helm.body.md}}\n\n"
            "## 运行时补充\n",
        )
        self.write(
            "templates/agents/opencode/firstmate.md",
            "# 角色\n\n## 回复格式\n"
            "- 分流：进度/汇报/日报/到哪一步/整体进度等进度问询 → 按 `reporting.md` "
            "对应节（触发时三块 / 日报 / 整体进度）；日常对话 → 日常三句；"
            "Captain 问是否完成 → 三块结论句（reporting.md），A5.6 仅主动呈报用；"
            "完成或可验收 → A5/A5.6。A5.6 仅用于验收/阶段呈报，不得用于进度答问。\n"
            "- 时间口径：时间取 `date` 实际值（FB-070），禁估算、禁时区混用。\n",
        )
        self.write(
            "templates/_templates/ticket.md",
            "# 工单\n\n## 目标\n目标。\n## 验收断言\n- 断言。\n"
            "## 边界规则\nD3–D6。\n## 回执要求\nR1–R4。\n",
        )
        self.write(
            "SKILL.md",
            "---\nname: fixture\ndescription: fixture\nversion: 9.9.9\n---\n\n# fixture\n",
        )

    def lint(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(self.root), *args],
            capture_output=True,
            text=True,
        )

    # ---- 全绿 / 版本 -----------------------------------------------------

    def test_fixture_clean(self):
        self.make_skill()
        proc = self.lint()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("ok", proc.stdout)

    def test_repo_clean_and_low_output(self):
        proc = subprocess.run(
            [sys.executable, str(SCRIPT)], cwd=REPO_ROOT, capture_output=True, text=True
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, proc.stdout)
        self.assertIn("crew-lint: ok", lines[0])

    def test_version_flag_parses_frontmatter(self):
        self.make_skill()
        fixture = self.lint("--version")
        self.assertEqual(fixture.returncode, 0)
        self.assertEqual(fixture.stdout.strip(), "9.9.9")

        repo = subprocess.run(
            [sys.executable, str(SCRIPT), "--version"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(repo.returncode, 0, repo.stderr)
        self.assertEqual(repo.stdout.strip(), "2.2.106")

    # ---- 行数预算 --------------------------------------------------------

    def test_budget_violations(self):
        for rel, size, limit in BUDGET_CASES:
            with self.subTest(rel=rel):
                self._tmp.cleanup()
                self._tmp = tempfile.TemporaryDirectory()
                self.root = Path(self._tmp.name) / "skill"
                self.root.mkdir()
                self.make_skill()
                self.write(rel, "\n".join(f"填充 {i}" for i in range(size)) + "\n")
                proc = self.lint()
                self.assertEqual(proc.returncode, 1)
                self.assertIn(rel, proc.stdout)
                self.assertIn("budget", proc.stdout)
                self.assertIn(f"> {limit}", proc.stdout)

    # ---- 规则编号引用 ----------------------------------------------------

    def test_rule_reference_missing_endpoint(self):
        self.make_skill()
        self.write("templates/AGENTS-编排节.md", self.portable_agents(rules="D1–D11"))
        proc = self.lint()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("D11 not indexed/defined", proc.stdout)

    def test_rule_reference_missing_interior(self):
        self.make_skill()
        self.write("references/crew-rules.md",
                   index_text().replace("| D3–D6 |", "| D3、D5–D6 |"))
        self.write("templates/AGENTS-编排节.md", self.portable_agents())
        proc = self.lint()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("D4 not indexed/defined", proc.stdout)

    def test_acceptance_reference_missing(self):
        self.make_skill()
        self.write("templates/AGENTS-编排节.md", self.portable_agents(accept="A1–A6"))
        proc = self.lint()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("A6 not indexed/defined", proc.stdout)

    # ---- 索引与字段一致性（S3 新增） ------------------------------------

    def test_index_body_definition_rejected(self):
        self.make_skill()
        self.write("references/crew-rules.md",
                   index_text() + "- **D1 正文**：说明。\n")
        proc = self.lint()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("索引页含编号正文定义", proc.stdout)

    def test_index_missing_id_rejected(self):
        self.make_skill()
        self.write("references/crew-rules.md",
                   index_text().replace("| VR1–VR6 | `verification-redlines.md` | 夹具 |\n", ""))
        proc = self.lint()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("索引缺号", proc.stdout)
        self.assertIn("VR1", proc.stdout)

    def test_index_extra_id_rejected(self):
        self.make_skill()
        self.write("references/crew-rules.md",
                   index_text() + "| D11 | `dispatch.md` | 野号 |\n")
        proc = self.lint()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("索引野号", proc.stdout)
        self.assertIn("D11", proc.stdout)

    def test_worker_dispatch_pointer_rejected(self):
        self.make_skill()
        self.write("templates/agents/qoder/builder.md",
                   "# 角色\n\n见 `references/dispatch.md`。\n")
        proc = self.lint()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("role-pointer", proc.stdout)
        self.assertIn("templates/agents/qoder/builder.md", proc.stdout)

    def test_receipt_field_mismatch_rejected(self):
        self.make_skill()
        self.write("references/receipts.md",
                   receipts_text().replace("`gate`", ""))
        proc = self.lint()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("receipt-fields", proc.stdout)
        self.assertIn("gate", proc.stdout)

    # ---- 指针写法 --------------------------------------------------------

    def test_bare_pointer_rejected(self):
        self.make_skill()
        self.write("templates/agents/qoder/builder.md", "# 角色\n\n规则见 references/crew-rules.md。\n")
        proc = self.lint()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("pointer", proc.stdout)
        self.assertIn("templates/agents/qoder/builder.md", proc.stdout)

    def test_agents_template_relative_pointer_allowed(self):
        self.make_skill()
        self.write(
            "templates/AGENTS-编排节.md",
            self.portable_agents()
            + "- 剧本库：`templates/playbooks/README.md`。\n",
        )
        proc = self.lint()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_agents_template_absolute_token_rejected(self):
        for token in ("{{skill_root}}", "{{crew_rules}}", "{{crew_acceptance}}"):
            with self.subTest(token=token):
                self.make_skill()
                self.write(
                    "templates/AGENTS-编排节.md",
                    self.portable_agents() + f"- 规则：`{token}`。\n",
                )
                proc = self.lint()
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn("pointer", proc.stdout)
                self.assertIn(token, proc.stdout)

    def test_agents_template_missing_anchor_rejected(self):
        self.make_skill()
        self.write("templates/AGENTS-编排节.md", "# AGENTS\n\n规则见 `references/crew-rules.md`。\n")
        proc = self.lint()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("missing skill root anchor", proc.stdout)

    # ---- 重复句 ----------------------------------------------------------

    def test_duplicate_sentence_across_documents(self):
        self.make_skill()
        sentence = "跨文档重复句子检查需要至少三十个字符才能被脚本报出来用于验证。"
        self.write(
            "templates/AGENTS-编排节.md",
            "# AGENTS\n\n技能根见 `.planning/orchestration.json` 的 `skillRoot`。\n"
            f"{sentence}\n",
        )
        self.write("templates/_templates/ticket.md", f"# 工单\n\n{sentence}\n")
        proc = self.lint()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("duplicate", proc.stdout)
        self.assertIn("templates/AGENTS-编排节.md", proc.stdout)
        self.assertIn("templates/_templates/ticket.md", proc.stdout)

    def test_verification_redlines_included_in_duplicate_scan(self):
        # S-2：verification-redlines.md 纳入 EXTRA_DOCS 后，与既有正文的重复句必须报出
        self.make_skill()
        sentence = "验证红线重复句检查需要至少三十个字符才能被脚本报出来用于验证。"
        self.write("references/verification-redlines.md", f"# VR\n\n{sentence}\n")
        self.write("templates/_templates/ticket.md", f"# 工单\n\n{sentence}\n")
        proc = self.lint()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("duplicate", proc.stdout)
        self.assertIn("references/verification-redlines.md", proc.stdout)

    def test_verification_delivery_other_name_not_scanned(self):
        # 防副本按精确文件名：CASE 式不同名文件（verification-and-delivery.md）不误报
        self.make_skill()
        sentence = "不同名项目扩展文件不应参与技能内置文档的跨文档重复句扫描验证。"
        self.write("references/verification-and-delivery.md", f"# CASE\n\n{sentence}\n")
        self.write("templates/_templates/ticket.md", f"# 工单\n\n{sentence}\n")
        proc = self.lint()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    # ---- 汇报分流（T113） ------------------------------------------------

    def test_reporting_split_missing_rejected(self):
        self.make_skill()
        self.write("templates/agents/_shared/helm.body.md",
                   "## 引用\n\n规则：{{crew_rules}}（D1–D6）。\n")
        proc = self.lint()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("reporting-split", proc.stdout)
        self.assertIn("templates/agents/_shared/helm.body.md", proc.stdout)
        self.assertIn("三块", proc.stdout)

    def test_reporting_split_standalone_face_rejected(self):
        self.make_skill()
        self.write("templates/agents/opencode/firstmate.md",
                   "# 角色\n\n## 回复格式\n- 结论：可用。\n")
        proc = self.lint()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("reporting-split", proc.stdout)
        self.assertIn("templates/agents/opencode/firstmate.md", proc.stdout)

    def test_reporting_split_missing_reverse_boundary(self):
        self.make_skill()
        self.write(
            "templates/agents/_shared/helm.body.md",
            "## 回复格式\n"
            "- 分流：进度/汇报/日报/到哪一步/整体进度按 `reporting.md` 对应节"
            "（触发时三块 / 日报 / 整体进度）；日常三句；完成或可验收 A5/A5.6。\n",
        )
        proc = self.lint()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("reporting-split", proc.stdout)
        self.assertIn("汇报分流缺失：A5.6 反向边界", proc.stdout)

    def test_reporting_split_missing_completion_ask_boundary(self):
        """T125：Captain 问「是否完成」必须走三块结论句，不得混同 A5.6 主动呈报。"""
        self.make_skill()
        self.write(
            "templates/agents/_shared/helm.body.md",
            "## 回复格式\n"
            "- 分流：进度/汇报/日报/到哪一步/整体进度等进度问询 → 按 `reporting.md` "
            "对应节（触发时三块 / 日报 / 整体进度）；日常对话 → 日常三句；"
            "完成或可验收 → A5/A5.6。A5.6 仅用于验收/阶段呈报，不得用于进度答问。\n",
        )
        proc = self.lint()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("reporting-split", proc.stdout)
        self.assertIn("汇报分流缺失：完成询问边界", proc.stdout)

    def test_reporting_split_missing_date_rule(self):
        """T91：进度/日报时间必须取 `date` 实际值，模板删句即 lint fail。"""
        self.make_skill()
        self.write(
            "templates/agents/_shared/helm.body.md",
            "## 回复格式\n"
            "- 分流：进度/汇报/日报/到哪一步/整体进度等进度问询 → 按 `reporting.md` "
            "对应节（触发时三块 / 日报 / 整体进度）；日常对话 → 日常三句；"
            "Captain 问是否完成 → 三块结论句（reporting.md），A5.6 仅主动呈报用；"
            "完成或可验收 → A5/A5.6。A5.6 仅用于验收/阶段呈报，不得用于进度答问。\n",
        )
        proc = self.lint()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("reporting-split", proc.stdout)
        self.assertIn("汇报分流缺失：时间取 date 口径", proc.stdout)

    def test_reporting_split_present_clean(self):
        self.make_skill()
        proc = self.lint()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn("reporting-split", proc.stdout)

    # ---- 流程问题 bug 化（T131） ----------------------------------------

    def test_triage_rule_missing_rejected(self):
        self.make_skill()
        self.write("references/orchestration-core.md",
                   "## 反馈分诊\n\n- 流程问题只记录不修复。\n")
        proc = self.lint()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("triage-rule", proc.stdout)
        self.assertIn("下次注意", proc.stdout)

    def test_firstmate_crew_bug_without_helm_escalation_rejected(self):
        """写权 lint 专属负向：副舵出现 crew-bug.py 却未写「交总舵」→ triage-rule。"""
        self.write(
            "references/orchestration-core.md",
            "## 反馈分诊\n\n反馈分诊；下次注意；举一反三；同源合并；自身判断错误。\n"
            "在跑口径见 `crew-workers.py --active`。\n")
        self.write("references/receipts.md",
                   "# 回执\n\n下次注意 举一反三 同源合并 自身判断错误\n")
        rel = "templates/agents/qoder/firstmate.md"
        body = ("# 副舵\n\n- 下次注意。\n- 举一反三。\n"
                "- 在跑口径见 `crew-workers.py --active`。\n"
                "- 流程问题 crew-bug.py 立项。\n")
        self.write(rel, body)
        message = "副舵流程问题须「交总舵 crew-bug.py 立项」，不得直写 portfolio"

        def triage_messages() -> str:
            issues: list[tuple[str, int, str, str]] = []
            lint.check_triage_rule_weave(self.root, issues)
            return "\n".join(msg for _rel, _line, kind, msg in issues
                             if kind == "triage-rule")

        self.assertIn(message, triage_messages())
        # 绿态：补「交总舵」后写权告警消失（其余 triage 规则仍满足）。
        self.write(rel, body.replace("crew-bug.py 立项", "交总舵 crew-bug.py 立项"))
        self.assertNotIn(message, triage_messages())

    # ---- 共享正文运行时词（R3） -----------------------------------------

    def test_shared_body_runtime_word_rejected(self):
        self.make_skill()
        self.write("templates/agents/_shared/builder.body.md",
                   "## 引用\n\n由 qoder 执行。\n")
        proc = self.lint()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("运行时专属词", proc.stdout)
        self.assertIn("builder.body.md:qoder", proc.stdout)
        # 复原后必须恢复全绿（红/绿两态）。
        self.make_skill()
        proc = self.lint()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_shared_body_whitelist_exception_allowed(self):
        self.make_skill()
        self.write("templates/agents/_shared/runner.body.md",
                   "## 引用\n\n- backend=claude 只走 crew-claude.py。\n")
        proc = self.lint()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_role_pair_duplicate_ignored(self):
        self.make_skill()
        sentence = "角色文件之间共用同构骨架允许重复不参与跨文档重复句比较。"
        self.write("templates/agents/qoder/builder.md", f"# 角色\n\n{sentence}\n")
        self.write("templates/agents/qoder/planner.md", f"# 角色\n\n{sentence}\n")
        proc = self.lint()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_duplicate_exclusions_headings_tables_and_code(self):
        self.make_skill()
        long_heading = "# 相同标题相同标题相同标题相同标题相同标题相同标题"
        table = "|---|---|"
        code_line = "这是代码块内的长句子不会参与跨文档重复检查因为围栏内容被跳过。"
        anchors = "技能根见 `.planning/orchestration.json` 的 `skillRoot`。\n"
        for rel in ("templates/AGENTS-编排节.md", "templates/_templates/ticket.md"):
            head = anchors if rel == "templates/AGENTS-编排节.md" else ""
            self.write(rel, f"{long_heading}\n{head}{table}\n```\n{code_line}\n```\n")
        proc = self.lint()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    # ---- purity ----------------------------------------------------------

    def test_purity_clean_fixture(self):
        self.make_skill()
        proc = self.lint("--purity")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("purity ok", proc.stdout)

    def test_purity_absolute_path_rejected(self):
        self.make_skill()
        self.write("templates/project/topology.md", "# 拓扑\ndata: /home/alice/project/data\n")
        proc = self.lint("--purity")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("absolute path", proc.stdout)
        self.assertIn("templates/project/topology.md", proc.stdout)

    def test_purity_windows_drive_rejected(self):
        self.make_skill()
        self.write("references/extra.md", "# 示例\nC:\\Users\\alice\\project\\data\n")
        proc = self.lint("--purity")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("absolute path", proc.stdout)

    def test_purity_denylist_terms(self):
        self.make_skill()
        self.write("purity.denylist", "# 维护者本地词表\nAcmeCorp\n")
        self.write("templates/project/topology.md", "# 拓扑\n项目：acmecorp 内部系统\n")
        proc = self.lint("--purity")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("forbidden term", proc.stdout)

    def test_purity_skips_tests_and_pycache(self):
        self.make_skill()
        self.write("scripts/tests/test_dummy.py", "HOME = '/home/alice/project'\n")
        self.write("scripts/__pycache__/x.py", "HOME = '/home/alice/project'\n")
        proc = self.lint("--purity")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_help_mentions_purity(self):
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("--purity", proc.stdout)

    # ---- 缺规则正文 ------------------------------------------------------

    def test_missing_rule_source(self):
        self.make_skill()
        (self.root / "references" / "crew-rules.md").unlink()
        proc = self.lint()
        self.assertEqual(proc.returncode, 3)
        self.assertIn("missing rule source", proc.stderr)


if __name__ == "__main__":
    unittest.main()
