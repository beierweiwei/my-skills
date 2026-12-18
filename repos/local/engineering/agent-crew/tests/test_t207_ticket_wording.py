#!/usr/bin/env python3
"""T207：派单只写目标+真源指针，禁实现做法；worker 红线优先；preflight 措辞 warn。

先红后绿：模板约束/反例、worker 冲突规则与 preflight 告警/关闭/误伤保护。
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402
import template_loader  # noqa: E402

SKILL_ROOT = Path(__file__).resolve().parent.parent
PREFLIGHT = SKILL_ROOT / "scripts" / "crew-preflight.py"

EXEC_IMPL = """# 工单：鉴权补前提
## 目标
从既有 ic_auth.json 导出到平台期望位置。
## 边界
任务类型：执行；固定输入：路径 /tmp/a.json；成本上限：轮次 ≤3、时长 30 分钟、1 工位；停手：30 分钟；读取预算：≤10 个文件、≤20 次工具调用、开工前 ctx≤40%，达 60% 停手；能改：scripts/a.py
## 验收断言
平台能完成鉴权；改动类型：bugfix。
## 证据落点
无
"""

EXEC_CLEAN = """# 工单：鉴权补前提
## 目标
平台能完成鉴权。
## 边界
任务类型：执行；真源指针：以 references/login.md 为准；固定输入：路径 /tmp/a.json；成本上限：轮次 ≤3、时长 30 分钟、1 工位；停手：30 分钟；读取预算：≤10 个文件、≤20 次工具调用、开工前 ctx≤40%，达 60% 停手；能改：scripts/a.py
## 验收断言
平台能完成鉴权；改动类型：bugfix。
## 证据落点
无
"""

EXEC_ACCEPTANCE_ONLY = """# 工单：鉴权补前提
## 目标
平台能完成鉴权。
## 边界
任务类型：执行；固定输入：路径 /tmp/a.json；成本上限：轮次 ≤3、时长 30 分钟、1 工位；停手：30 分钟；读取预算：≤10 个文件、≤20 次工具调用、开工前 ctx≤40%，达 60% 停手；能改：scripts/a.py
## 验收断言
复现时把开关改为开启、执行以下步骤后平台鉴权通过；改动类型：bugfix。
## 证据落点
无
"""

EXEC_NEGATION = """# 工单：鉴权补前提
## 目标
平台能完成鉴权；禁止写「导出到…」等实现做法。
## 边界
任务类型：执行；固定输入：路径 /tmp/a.json；成本上限：轮次 ≤3、时长 30 分钟、1 工位；停手：30 分钟；读取预算：≤10 个文件、≤20 次工具调用、开工前 ctx≤40%，达 60% 停手；能改：scripts/a.py
## 验收断言
平台能完成鉴权；改动类型：bugfix。
## 证据落点
无
"""

ANALYSIS_IMPL = """# 工单：盘点鉴权材料
## 目标
盘点「导出到」平台所需的字段。
## 边界
任务类型：分析；固定输入：不适用（外部取证）；能改：无；不能改：业务数据
## 验收断言
给出带来源的字段清单；改动类型：other。
## 证据落点
无
"""


class TicketWordingTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "repo"
        self.root.mkdir()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()

    def run_ticket(self, text: str, config: dict | None = None):
        ticket = self.tmp / "ticket.md"
        ticket.write_text(text, encoding="utf-8")
        planning = self.root / ".planning"
        planning.mkdir(exist_ok=True)
        (planning.parent / ".crew" / "orchestration.json").parent.mkdir(parents=True, exist_ok=True)
        (planning.parent / ".crew" / "orchestration.json").write_text(
            json.dumps(config or {}), encoding="utf-8")
        env = {"PATH": str(self.bin), "HOME": str(self.tmp)}
        argv = [*_support.script_argv(PREFLIGHT), "--root", str(self.root),
                "--json", "--ticket", str(ticket)]
        proc = subprocess.run(
            argv, capture_output=True, text=True, env=env, cwd=str(self.tmp))
        return proc, json.loads(proc.stdout)

    @staticmethod
    def wording(data: dict) -> dict:
        return next(item for item in data["checks"]
                    if item["id"] == "ticket_wording")

    def test_execution_implementation_wording_warns(self):
        proc, data = self.run_ticket(EXEC_IMPL)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        item = self.wording(data)
        self.assertFalse(item["ok"])
        self.assertTrue(item["applicable"])
        self.assertIn("导出到", item["detail"])
        self.assertIn("真源指针", item["value"])

    def test_clean_execution_ticket_passes(self):
        proc, data = self.run_ticket(EXEC_CLEAN)
        item = self.wording(data)
        self.assertTrue(item["ok"], item["detail"])
        self.assertIn("通过", item["value"])

    def test_acceptance_assertions_not_flagged(self):
        proc, data = self.run_ticket(EXEC_ACCEPTANCE_ONLY)
        item = self.wording(data)
        self.assertTrue(item["ok"], item["detail"])

    def test_negation_lines_not_flagged(self):
        proc, data = self.run_ticket(EXEC_NEGATION)
        item = self.wording(data)
        self.assertTrue(item["ok"], item["detail"])

    def test_mode_off_disables_warn(self):
        proc, data = self.run_ticket(
            EXEC_IMPL, {"preflight": {"ticketWording": {"mode": "off"}}})
        item = self.wording(data)
        self.assertTrue(item["ok"])
        self.assertEqual("off", item["mode"])
        self.assertIn("关闭", item["value"])

    def test_custom_keywords_replace_defaults(self):
        config = {"preflight": {"ticketWording": {"keywords": ["迁移"]}}}
        proc, data = self.run_ticket(EXEC_IMPL, config)
        self.assertTrue(self.wording(data)["ok"], "默认关键词应被替换")
        ticket = EXEC_CLEAN.replace("平台能完成鉴权。", "把材料迁移过去。")
        proc, data = self.run_ticket(ticket, config)
        self.assertFalse(self.wording(data)["ok"])

    def test_non_execution_ticket_not_applicable(self):
        proc, data = self.run_ticket(ANALYSIS_IMPL)
        item = self.wording(data)
        self.assertTrue(item["ok"])
        self.assertFalse(item["applicable"])
        self.assertIn("不适用", item["value"])

    def test_warn_does_not_change_exit_code(self):
        proc, _ = self.run_ticket(EXEC_IMPL)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)


class TemplateConstraintTest(unittest.TestCase):
    def read(self, relative: str) -> str:
        return (SKILL_ROOT / relative).read_text(encoding="utf-8")

    def test_three_stack_helm_templates_carry_hard_constraint(self):
        shared = self.read("templates/agents/_shared/helm.body.md")
        for needle in ("真源指针", "禁写实现做法"):
            self.assertIn(needle, shared)
        from crew_cli.dispatch import role_base
        for runtime in ("qoder", "claude", "opencode"):
            text = role_base.base_role_text(
                runtime, "helm", {}, shared)
            with self.subTest(runtime=runtime):
                self.assertIn("templates/agents/_shared/helm.body.md", text)

    def test_dispatch_and_receipts_carry_constraint_and_counterexample(self):
        dispatch = self.read("references/orchestration-core.md")
        self.assertIn("真源指针", dispatch)
        self.assertIn("禁写实现方式与结论式做法", dispatch)
        self.assertIn("ic_auth", dispatch)
        receipts = self.read("references/receipts.md")
        self.assertNotIn("红线优先", receipts)
        self.assertNotIn("不得照单执行", receipts)

    def test_ticket_template_carries_constraint(self):
        ticket = self.read("templates/_templates/ticket.md")
        self.assertIn("真源指针", ticket)
        self.assertIn("禁写实现方式", ticket)
        self.assertIn("ic_auth", ticket)

    def test_worker_templates_carry_redline_priority(self):
        workers = [
            "templates/agents/_shared/builder.body.md",
            "templates/agents/_shared/runner.body.md",
            "templates/agents/_shared/scout.body.md",
            "templates/agents/_shared/builder.body.md",
            "templates/agents/_shared/runner.body.md",
            "templates/agents/_shared/scout.body.md",
        ]
        for relative in workers:
            with self.subTest(template=relative):
                text = template_loader.read_template(relative, SKILL_ROOT)
                self.assertIn("红线优先，不得照单执行", text)
                self.assertIn("不得照单执行", text)


if __name__ == "__main__":
    unittest.main()
