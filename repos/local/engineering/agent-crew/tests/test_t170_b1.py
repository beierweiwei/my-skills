#!/usr/bin/env python3
"""T170 B1：preflight `--ticket` 任务范围校验（任务类型/固定输入/停手）。

先红后绿：本文件与 `test_preflight_ticket.py` 中 `ValidateTaskScopeTest` 在实现前
应失败。覆盖执行类缺固定输入/缺停手、执行类齐全、决策/分析/复核不误伤、
复核缺评审 commit、占位符、旧工单 warn 不崩、warn rc=0 / enforce rc=1、
无 `--ticket` 不新增检查项、`--json` 字段。
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
PREFLIGHT = SCRIPTS / "crew-preflight.py"

EXEC_OK = """# 工单：示例执行单
## 目标
生成报告。
## 边界
任务类型：执行；事项类别：feature；固定输入：输入路径 /data/in.csv，输出期望 OK；停手：30 分钟，ctx 引用 helm.ctxWarn；成本上限：轮次 ≤3、时长 30 分钟、1 工位；读取预算：≤10 个文件、≤20 次工具调用、开工前 ctx≤40%，达 60% 停手；能改：scripts/report.py；不能改：其它
## 验收断言
报告生成成功；改动类型：bugfix。
## 证据落点
无
"""

EXEC_MISSING_INPUT = """# 工单：示例执行单
## 目标
从台账选供应商。
## 边界
任务类型：执行；事项类别：feature；固定输入：；停手：30 分钟；能改：scripts/a.py；不能改：其它
## 验收断言
选出 5 家；改动类型：bugfix。
## 证据落点
无
"""

EXEC_PLACEHOLDER_INPUT = """# 工单：示例执行单
## 目标
生成报告。
## 边界
任务类型：执行；事项类别：feature；固定输入：<名单/ID/路径/字段/命令/期望值>；停手：30 分钟；能改：scripts/a.py
## 验收断言
报告生成成功；改动类型：bugfix。
## 证据落点
无
"""

EXEC_MISSING_STOP = """# 工单：示例执行单
## 目标
生成报告。
## 边界
任务类型：执行；事项类别：feature；固定输入：/data/in.csv；能改：scripts/a.py；不能改：其它
## 验收断言
报告生成成功；改动类型：bugfix。
## 证据落点
无
"""

ANALYSIS_OK = """# 工单：示例分析单
## 目标
盘点可选供应商。
## 边界
任务类型：分析；事项类别：feature；固定输入：不适用（外部取证）；能改：无；不能改：业务数据
## 验收断言
给出带来源的候选清单；改动类型：other。
## 证据落点
无
"""

DECISION_OK = """# 工单：示例决策单
## 目标
拍板供应商。
## 边界
任务类型：决策；事项类别：feature；能改：无；不能改：代码
## 验收断言
给出决策与依据；改动类型：other。
## 证据落点
无
"""

REVIEW_OK = """# 工单：示例复核单
## 目标
复核切片。
## 边界
任务类型：复核；事项类别：feature；固定输入：评审对象 commit 337ce4f；读取预算：≤10 个文件、≤20 次工具调用、开工前 ctx≤40%，达 60% 停手；能改：无；不能改：代码
## 验收断言
PASS/BLOCK；改动类型：bugfix。
## 证据落点
无
"""

REVIEW_MISSING_COMMIT = """# 工单：示例复核单
## 目标
复核切片。
## 边界
任务类型：复核；事项类别：feature；固定输入：；能改：无；不能改：代码
## 验收断言
PASS/BLOCK；改动类型：bugfix。
## 证据落点
无
"""

LEGACY = """# 工单：旧格式
## 目标
演示旧工单。
## 边界
事项类别：feature；
只改示例文件。
## 验收断言
preflight 通过。
"""


class T170B1CliTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "repo"
        self.root.mkdir()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()

    def write_ticket(self, text: str) -> Path:
        ticket = self.tmp / "ticket.md"
        ticket.write_text(text, encoding="utf-8")
        return ticket

    def write_config(self, mode: str | None) -> None:
        planning = self.root / ".planning"
        planning.mkdir(exist_ok=True)
        config = {}
        if mode is not None:
            config = {"preflight": {"taskScope": {"mode": mode}}}
        (planning.parent / ".crew" / "orchestration.json").parent.mkdir(parents=True, exist_ok=True)
        (planning.parent / ".crew" / "orchestration.json").write_text(
            json.dumps(config), encoding="utf-8")

    def run_ticket(self, text: str, *, mode: str | None = None,
                   extra_args: list[str] | None = None,
                   json_out: bool = True):
        ticket = self.write_ticket(text)
        self.write_config(mode)
        env = {"PATH": str(self.bin), "HOME": str(self.tmp)}
        argv = [*_support.script_argv(PREFLIGHT), "--root", str(self.root)]
        if json_out:
            argv.append("--json")
        argv.extend(["--ticket", str(ticket)])
        argv.extend(extra_args or [])
        return subprocess.run(
            argv, capture_output=True, text=True, env=env, cwd=str(self.tmp))

    @staticmethod
    def scope(data: dict) -> dict:
        return next(item for item in data["checks"]
                    if item["id"] == "task_scope")

    def test_warn_missing_input_rc_zero_but_reports(self):
        proc = self.run_ticket(EXEC_MISSING_INPUT)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        scope = self.scope(data)
        self.assertEqual("warn", scope["mode"])
        self.assertFalse(scope["ok"])
        self.assertTrue(scope["errors"])
        self.assertIn("固定输入", " ".join(scope["errors"]))
        self.assertTrue(scope.get("hint"))
        self.assertEqual("warn", data["task_scope"]["mode"])
        self.assertFalse(data["task_scope"]["ok"])

    def test_enforce_missing_input_rejected(self):
        proc = self.run_ticket(EXEC_MISSING_INPUT, mode="enforce")
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertFalse(self.scope(data)["ok"])
        # P2-2：enforce 拒派项让顶层 ok=false。
        self.assertFalse(data["ok"])
        self.assertTrue(data["task_scope"]["enforce_block"])

    def test_default_text_command_shows_hint(self):
        """P2-1：不带 --json 的默认命令也能看到修复提示。"""
        # 2.2.109：默认 summary；修复提示逐项形态用 --full
        proc = self.run_ticket(EXEC_MISSING_INPUT, json_out=False,
                               extra_args=["--full"])
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("修复", proc.stdout)
        self.assertIn("固定输入", proc.stdout)

    def test_legacy_ticket_enforce_not_blocked(self):
        """P2-4：旧工单缺任务类型只告警，enforce 下不拒派。"""
        proc = self.run_ticket(LEGACY, mode="enforce")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertFalse(data["task_scope"]["ok"])
        self.assertFalse(data["task_scope"]["enforce_block"])

    def test_invalid_type_enforce_blocked(self):
        bad = EXEC_OK.replace("任务类型：执行", "任务类型：跑腿")
        proc = self.run_ticket(bad, mode="enforce")
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertTrue(json.loads(proc.stdout)["task_scope"]["enforce_block"])

    def test_valid_exec_passes_both_modes(self):
        for mode in (None, "enforce"):
            with self.subTest(mode=mode):
                proc = self.run_ticket(EXEC_OK, mode=mode)
                self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
                data = json.loads(proc.stdout)
                scope = self.scope(data)
                self.assertTrue(scope["ok"], scope)
                self.assertEqual([], scope["errors"])

    def test_exec_missing_stop_rejected_in_enforce(self):
        proc = self.run_ticket(EXEC_MISSING_STOP, mode="enforce")
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertIn("停手", " ".join(self.scope(data)["errors"]))

    def test_read_budget_semicolon_separated_accepted(self):
        """T192：读取预算内部用分号分隔也应按完整一行解析，不误报缺项。"""
        text = EXEC_OK.replace(
            "读取预算：≤10 个文件、≤20 次工具调用、开工前 ctx≤40%，达 60% 停手；",
            "读取预算：≤10 个文件；≤20 次工具调用；开工前 ctx≤40%，达 60% 停手；")
        proc = self.run_ticket(text, mode="enforce")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertTrue(json.loads(proc.stdout)["task_scope"]["has_read_budget"])

    def test_exec_missing_read_budget_warn_with_hint(self):
        """T192：执行单缺读取预算 → warn 且有可执行补齐提示。"""
        bad = EXEC_OK.replace(
            "读取预算：≤10 个文件、≤20 次工具调用、开工前 ctx≤40%，达 60% 停手；", "")
        proc = self.run_ticket(bad)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        scope = self.scope(json.loads(proc.stdout))
        self.assertFalse(scope["ok"])
        self.assertIn("读取预算", " ".join(scope["errors"]))
        self.assertIn("读取预算", " ".join(scope["hint"]))

    def test_exec_missing_read_budget_enforce_rejected(self):
        bad = EXEC_OK.replace(
            "读取预算：≤10 个文件、≤20 次工具调用、开工前 ctx≤40%，达 60% 停手；", "")
        proc = self.run_ticket(bad, mode="enforce")
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["task_scope"]["enforce_block"])
        self.assertFalse(data["task_scope"]["has_read_budget"])

    def test_read_budget_incomplete_rejected(self):
        bad = EXEC_OK.replace(
            "读取预算：≤10 个文件、≤20 次工具调用、开工前 ctx≤40%，达 60% 停手；",
            "读取预算：≤10 个文件；")
        proc = self.run_ticket(bad, mode="enforce")
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        errors = " ".join(data["task_scope"]["errors"])
        self.assertIn("读取预算", errors)
        self.assertTrue("命令数" in errors or "ctx" in errors, errors)
        self.assertFalse(data["task_scope"]["has_read_budget"])

    def test_read_budget_angle_operators_accepted(self):
        """T192 返工 P1-1：`>`/`<=`/`>=` 是合法预算表达，不得误判占位。"""
        for budget in (
            "禁整读>20KB；≤15 次调用；ctx>=40%",
            "禁整读>20KB；≤15 次调用；ctx<=40%",
        ):
            with self.subTest(budget=budget):
                text = EXEC_OK.replace(
                    "读取预算：≤10 个文件、≤20 次工具调用、开工前 ctx≤40%，达 60% 停手；",
                    f"读取预算：{budget}；")
                proc = self.run_ticket(text, mode="enforce")
                self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
                self.assertTrue(
                    json.loads(proc.stdout)["task_scope"]["has_read_budget"])

    def test_read_budget_incomplete_not_placeholder(self):
        """T192 返工 P1-1：`≤3 个文件` 只是缺项，不应整行判占位。"""
        text = EXEC_OK.replace(
            "读取预算：≤10 个文件、≤20 次工具调用、开工前 ctx≤40%，达 60% 停手；",
            "读取预算：≤3 个文件；")
        proc = self.run_ticket(text, mode="enforce")
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        errors = " ".join(
            json.loads(proc.stdout)["task_scope"]["errors"])
        self.assertIn("命令数", errors)
        self.assertIn("ctx", errors)
        self.assertNotIn("（读取预算）", errors)

    def test_read_budget_template_placeholder_rejected(self):
        """T192 r3：`<N> 个文件；` 非整值模板，按缺要素拒绝而非整值占位。"""
        text = EXEC_OK.replace(
            "读取预算：≤10 个文件、≤20 次工具调用、开工前 ctx≤40%，达 60% 停手；",
            "读取预算：<N> 个文件；")
        proc = self.run_ticket(text, mode="enforce")
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        errors = " ".join(
            json.loads(proc.stdout)["task_scope"]["errors"])
        self.assertIn("缺读取预算要素", errors)

    def test_placeholder_input_rejected(self):
        proc = self.run_ticket(EXEC_PLACEHOLDER_INPUT, mode="enforce")
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("固定输入", " ".join(self.scope(json.loads(proc.stdout))["errors"]))

    def test_analysis_decision_pass_without_fixed_input_requirement(self):
        for name, text in (("analysis", ANALYSIS_OK), ("decision", DECISION_OK)):
            with self.subTest(case=name):
                proc = self.run_ticket(text, mode="enforce")
                self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
                data = json.loads(proc.stdout)
                self.assertTrue(self.scope(data)["ok"], self.scope(data))

    def test_review_requires_commit(self):
        proc = self.run_ticket(REVIEW_MISSING_COMMIT, mode="enforce")
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("commit", " ".join(self.scope(json.loads(proc.stdout))["errors"]))
        ok_proc = self.run_ticket(REVIEW_OK, mode="enforce")
        self.assertEqual(0, ok_proc.returncode, ok_proc.stdout + ok_proc.stderr)

    def test_legacy_ticket_warn_not_crash(self):
        proc = self.run_ticket(LEGACY)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        scope = self.scope(data)
        self.assertFalse(scope["ok"])
        self.assertTrue(scope["errors"])

    def test_invalid_mode_falls_back_to_warn(self):
        proc = self.run_ticket(EXEC_MISSING_INPUT, mode="bogus")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertEqual("warn", self.scope(json.loads(proc.stdout))["mode"])

    def test_without_ticket_no_scope_check(self):
        self.write_config(None)
        env = {"PATH": str(self.bin), "HOME": str(self.tmp)}
        proc = subprocess.run(
            [*_support.script_argv(PREFLIGHT), "--root", str(self.root), "--json"],
            capture_output=True, text=True, env=env, cwd=str(self.tmp))
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertIsNone(data.get("task_scope"))
        self.assertFalse(any(item["id"] == "task_scope"
                             for item in data["checks"]))

    def test_json_scope_fields_present(self):
        proc = self.run_ticket(EXEC_OK, mode="enforce")
        data = json.loads(proc.stdout)
        scope = data["task_scope"]
        for key in ("mode", "ok", "applicable", "enforce_block", "errors", "hint"):
            self.assertIn(key, scope, key)


if __name__ == "__main__":
    unittest.main(verbosity=2)
