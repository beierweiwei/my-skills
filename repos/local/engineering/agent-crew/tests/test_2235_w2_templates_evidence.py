#!/usr/bin/env python3
"""2.2.35 / Backlog 闸门 W2：模板与文档（先于闸门）+ 证据格式落地。

覆盖（设计 v0.7 §10 W2 / 证据格式根因报告 §8 最小修法）：
A. 三栈角色模板（builder/firstmate/helm）含回执新字段示例
   `--ref/--completion/--kind`、accept/decision 说明与证据模板指针；
   三栈共享段一致（qoder/claude parity 无 issue）。
B. 工单模板 / 派单预检 / 发布剧本 / crew-rules R2 有证据模板指针与
   guard+parser 同版本检查；ticket 仍 ≤15 行。
C. 证据模板存在且含 6 个头部键。
D. doctor `evidence.format`：缺头 → warn，合格 → pass（非阻断）。
E. doctor `receipt.gate`：未配置 skip；配置正确 pass；缺解析器 fail；
   模板未含字段 warn；配置字段非法 fail。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

TESTS_DIR = Path(__file__).resolve().parent
SKILL_ROOT = TESTS_DIR.parent
SCRIPTS = SKILL_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS_DIR))


def load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


from crew_cli.core import template_include as template_include  # noqa: E402

doctor = load("doctor_w2", "doctor.py")
lint = load("crew_lint_w2", "crew-lint.py")

ROLES = ("builder", "firstmate", "helm")
STACKS = ("claude", "qoder", "opencode")
RECEIPT_FIELDS = ("receipts.md",)


def read(rel: str) -> str:
    return (SKILL_ROOT / rel).read_text(encoding="utf-8")


class TemplateFieldsTest(unittest.TestCase):

    def test_all_stacks_roles_carry_receipt_fields(self):
        # S1/S2 瘦身：回执字段正文只在 receipts R2，角色只留指针。
        for stack in STACKS:
            for role in ROLES:
                with self.subTest(stack=stack, role=role):
                    text = template_include.expand_includes(
                        read(f"templates/agents/_shared/{role}.body.md"), SKILL_ROOT)
                    for field in RECEIPT_FIELDS:
                        self.assertIn(field, text, f"{stack}/{role} 缺 {field}")
        self.assertIn("## R2 回执字段", read("references/receipts.md"))

    def test_helm_firstmate_carry_gate_flags(self):
        for stack in STACKS:
            for role in ("firstmate", "helm"):
                with self.subTest(stack=stack, role=role):
                    text = template_include.expand_includes(
                        read(f"templates/agents/_shared/{role}.body.md"), SKILL_ROOT)
                    self.assertIn("references/receipts.md", text,
                                  f"{stack}/{role} 缺回执字段指针")

    def test_builder_points_to_gate_fields(self):
        for stack in STACKS:
            text = template_include.expand_includes(
                read(f"templates/agents/_shared/builder.body.md"), SKILL_ROOT)
            self.assertIn("闸门字段 ref/completion/kind", text, stack)

    def test_role_parity_clean(self):
        issues: list = []
        lint.check_role_parity(SKILL_ROOT, issues)
        parity = [item for item in issues if item[2] == "role-parity"]
        self.assertEqual(parity, [], parity)

    def test_worker_does_not_call_accept(self):
        for stack in STACKS:
            text = template_include.expand_includes(
                read(f"templates/agents/_shared/builder.body.md"), SKILL_ROOT)
            self.assertNotIn("crew-backlog.py accept", text, stack)


class DocPointersTest(unittest.TestCase):

    def test_ticket_has_evidence_pointer_and_budget(self):
        # S1 瘦身：工单只留证据落点一行；证据模板正文在 receipts F6。
        text = read("templates/_templates/ticket.md")
        self.assertIn("证据落点", text)
        self.assertIn("references/receipts.md", text)
        self.assertLessEqual(len(text.splitlines()), 19)
        self.assertIn("templates/evidence-template.md",
                      read("references/receipts.md"))

    def test_preflight_has_evidence_requirement(self):
        text = read("templates/playbooks/dispatch-preflight.md")
        self.assertIn("evidence-template.md", text)
        self.assertIn("可复跑写「命令 → 结果」", text)

    def test_release_has_guard_parser_check(self):
        text = read("templates/playbooks/release.md")
        self.assertIn("guard+parser 同版本", text)
        self.assertIn("receipt.gate", text)

    def test_receipts_f6_and_gate_interface(self):
        text = read("references/receipts.md")
        self.assertIn("evidence-template.md", text)
        self.assertIn("EVIDENCE_FORMAT_MARK",
                      read("crew_cli/receipts/gate/model.py"))

    def test_evidence_template_six_keys(self):
        text = read("templates/evidence-template.md")
        for key in ("任务", "解决的问题", "改了什么", "验证方式",
                    "差异/风险", "未竟项", "附录"):
            self.assertIn(key, text)


class EvidenceFormatCheckTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".planning" / "task" / "evidence").mkdir(parents=True)

    def doctor_obj(self) -> doctor.Doctor:
        return doctor.Doctor(self.root, "dev", False)

    def write_evidence(self, name: str, body: str) -> None:
        (self.root / ".planning" / "task" / "evidence" / name).write_text(
            body, encoding="utf-8")

    def test_missing_header_warns(self):
        self.write_evidence("raw.txt", "id | old | new\nT1 | a | b\n")
        item = self.doctor_obj().check_evidence_format()
        self.assertEqual(item.status, "warn")
        self.assertIn("raw.txt", item.detail)

    def test_header_ok_passes(self):
        self.write_evidence("ok.md", "\n".join([
            "# 证据：示例",
            "- 任务/目标：验证 X",
            "- 改了什么（文件 → 行为变化）：a.py → 新增校验",
            "- 验证方式（命令 → 结果）：`pytest` → OK",
            "- 差异/风险：无",
            "",
            "## 附录：原始输出",
            "raw",
        ]))
        item = self.doctor_obj().check_evidence_format()
        self.assertEqual(item.status, "pass")

    def test_long_header_before_appendix_passes(self):
        lines = ["# 证据：长头部"]
        lines += [f"  - 填充行 {index}" for index in range(25)]
        lines += ["- 任务/目标：X", "- 改了什么：a.py", "- 验证方式：cmd",
                  "- 差异/风险：无", "", "## 附录：原始输出", "raw"]
        self.write_evidence("long.md", "\n".join(lines))
        self.assertEqual(self.doctor_obj().check_evidence_format().status, "pass")

    def test_keys_only_in_appendix_warn(self):
        self.write_evidence("late.md", "\n".join([
            "# 证据", "", "## 附录：原始输出",
            "- 任务/目标：X", "- 改了什么：a.py", "- 验证方式：cmd",
            "- 差异/风险：无"]))
        self.assertEqual(self.doctor_obj().check_evidence_format().status, "warn")

    def test_no_evidence_passes(self):
        item = self.doctor_obj().check_evidence_format()
        self.assertEqual(item.status, "pass")

    def test_check_registered(self):
        self.assertIn("evidence.format", doctor.CHECKS)
        self.assertIn("receipt.gate", doctor.CHECKS)


class ReceiptGateCheckTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".planning").mkdir()
        (self.root / "docs/crew").mkdir(parents=True)
        (self.root / "scripts").mkdir()

    def write_config(self, gate: dict | None, skill_root: str | None = None):
        config = {"skillRoot": skill_root or str(SKILL_ROOT)}
        if gate is not None:
            config["receiptGate"] = gate
        (self.root / ".planning/orchestration.json").write_text(
            json.dumps(config, ensure_ascii=False), encoding="utf-8")

    def write_manifest(self, paths: list[str]) -> None:
        (self.root / "docs/crew/manifest.json").write_text(json.dumps({
            "entries": [{"kind": "file", "path": path} for path in paths],
        }), encoding="utf-8")

    def write_pair(self) -> None:
        (self.root / "scripts/crew-guard.py").write_text(
            "import backlog_doc\n", encoding="utf-8")
        (self.root / "scripts/backlog_doc.py").write_text(
            "# parser\n", encoding="utf-8")

    def gate(self) -> dict:
        return {"mode": "warn", "templateVersion": "2.2.35",
                "warnStartedAt": "2026-11-29"}

    def test_unconfigured_skips(self):
        self.write_config(None)
        self.assertEqual(doctor.Doctor(self.root, "dev", False)
                         .check_receipt_gate().status, "skip")

    def test_configured_ok_passes(self):
        # 瘦身后字段正文在 references/receipts.md（R2 字段表用字段名而非 CLI 旗标）。
        skill = self.root / "skill"
        (skill / "references").mkdir(parents=True)
        (skill / "references/receipts.md").write_text(
            "| 任务引用 | `task_refs` |\n| 完成度 | `completion` |\n| 类型 | `kind` |\n",
            encoding="utf-8")
        self.write_config(self.gate(), skill_root=str(skill))
        self.write_pair()
        self.write_manifest(["scripts/crew-guard.py", "scripts/backlog_doc.py"])
        item = doctor.Doctor(self.root, "dev", False).check_receipt_gate()
        self.assertEqual(item.status, "pass", item.detail)

    def test_legacy_template_markers_pass(self):
        skill = self.root / "legacy-skill"
        (skill / "templates/agents").mkdir(parents=True)
        (skill / "templates/agents/builder.md").write_text(
            "--ref --completion --kind\n", encoding="utf-8")
        self.write_config(self.gate(), skill_root=str(skill))
        self.write_pair()
        self.write_manifest(["scripts/crew-guard.py", "scripts/backlog_doc.py"])
        item = doctor.Doctor(self.root, "dev", False).check_receipt_gate()
        self.assertEqual(item.status, "pass", item.detail)

    def test_missing_parser_fails(self):
        self.write_config(self.gate())
        (self.root / "scripts/crew-guard.py").write_text(
            "import backlog_doc\n", encoding="utf-8")
        self.write_manifest(["scripts/crew-guard.py"])
        item = doctor.Doctor(self.root, "dev", False).check_receipt_gate()
        self.assertEqual(item.status, "fail")
        self.assertIn("backlog_doc", item.detail)

    def test_template_without_fields_warns(self):
        empty_skill = self.root / "empty-skill"
        (empty_skill / "templates/agents").mkdir(parents=True)
        self.write_config(self.gate(), skill_root=str(empty_skill))
        item = doctor.Doctor(self.root, "dev", False).check_receipt_gate()
        self.assertEqual(item.status, "warn")
        self.assertIn("references/receipts.md", item.detail)
        self.assertIn("task_refs", item.detail)

    def test_invalid_fields_fail(self):
        self.write_config({"mode": "on", "templateVersion": "2.2",
                           "warnStartedAt": "2026/11/29"})
        item = doctor.Doctor(self.root, "dev", False).check_receipt_gate()
        self.assertEqual(item.status, "fail")


if __name__ == "__main__":
    unittest.main()
