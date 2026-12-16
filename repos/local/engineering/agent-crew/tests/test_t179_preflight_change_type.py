#!/usr/bin/env python3
"""T179：preflight --ticket 读取 change_type（缺失/非法/feature 误标只告警）。"""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

SKILL_ROOT = Path(__file__).resolve().parent.parent
PREFLIGHT = SKILL_ROOT / "scripts" / "crew-preflight.py"

BASE = """# 工单：示例执行单
## 目标
{goal}
## 边界
任务类型：执行；事项类别：feature；固定输入：路径 scripts/a.py、命令 python3 -m unittest；成本上限：轮次 ≤3、时长 1 小时、1 个工位；停手：时间 1 小时、ctx 引用 helm.ctxWarn；读取预算：≤10 个文件、≤20 次工具调用、开工前 ctx≤40%，达 60% 停手；能改：scripts/a.py
## 验收断言
修复后复现测试通过；{change}证据类型：repro；证据层级：单点
## 证据落点
无
"""

VALID = BASE.format(goal="修既有模块内部 bug。", change="改动类型：bugfix；")
MISSING = BASE.format(goal="修既有模块内部 bug。", change="")
INVALID = BASE.format(goal="修既有模块内部 bug。", change="改动类型：修 bug；")
MISLABEL = BASE.format(goal="新增模块化配置开关。", change="改动类型：bugfix；")

BOUNDARY_EMPTY = """# 工单：示例执行单
## 目标
修一个既有模块内部 bug。
## 边界
任务类型：执行；事项类别：feature；固定输入：路径 scripts/a.py、命令 python3 -m unittest；成本上限：轮次 ≤3、时长 1 小时、1 个工位；停手：时间 1 小时、ctx 引用 helm.ctxWarn；读取预算：≤10 个文件、≤20 次工具调用、开工前 ctx≤40%，达 60% 停手；改动类型：无；能改：scripts/a.py
## 验收断言
修复后复现测试通过；改动类型：bugfix；证据类型：repro；证据层级：单点
## 证据落点
无
"""


class T179ChangeTypeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "repo"
        self.root.mkdir()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()

    def write_config(self, mode: str | None) -> None:
        planning = self.root / ".planning"
        planning.mkdir(exist_ok=True)
        config = {}
        if mode is not None:
            config = {"preflight": {"taskScope": {"mode": mode}}}
        (planning.parent / ".crew" / "orchestration.json").parent.mkdir(parents=True, exist_ok=True)
        (planning.parent / ".crew" / "orchestration.json").write_text(
            json.dumps(config), encoding="utf-8")

    def run_ticket(self, text: str, *, mode: str | None = None):
        ticket = self.tmp / "ticket.md"
        ticket.write_text(text, encoding="utf-8")
        self.write_config(mode)
        env = {"PATH": str(self.bin), "HOME": str(self.tmp)}
        argv = [*_support.script_argv(PREFLIGHT), "--root", str(self.root),
                "--json", "--ticket", str(ticket)]
        return subprocess.run(
            argv, capture_output=True, text=True, env=env, cwd=str(self.tmp))

    @staticmethod
    def scope(data: dict) -> dict:
        return next(item for item in data["checks"]
                    if item["id"] == "task_scope")

    def test_valid_change_type_passes(self):
        proc = self.run_ticket(VALID)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        scope = self.scope(data)
        self.assertTrue(scope["ok"])
        self.assertEqual("bugfix", scope["change_type"])
        self.assertEqual("bugfix", data["task_scope"]["change_type"])

    def test_missing_change_type_warns_not_rejects(self):
        proc = self.run_ticket(MISSING, mode="enforce")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        scope = self.scope(data)
        self.assertFalse(scope["ok"])
        self.assertFalse(scope["enforce_block"])
        self.assertIn("改动类型", " ".join(scope["errors"]))
        self.assertEqual("", scope["change_type"])

    def test_invalid_change_type_warns_not_rejects(self):
        proc = self.run_ticket(INVALID, mode="enforce")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        scope = self.scope(json.loads(proc.stdout))
        self.assertFalse(scope["ok"])
        self.assertFalse(scope["enforce_block"])
        self.assertIn("非法", " ".join(scope["errors"]))

    def test_feature_mislabel_heuristic_warns(self):
        proc = self.run_ticket(MISLABEL, mode="enforce")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        scope = self.scope(json.loads(proc.stdout))
        self.assertFalse(scope["ok"])
        self.assertFalse(scope["enforce_block"])
        self.assertIn("feature", " ".join(scope["errors"]))
        self.assertIn("四项设计", " ".join(scope.get("hint") or []))

    def test_boundary_empty_value_does_not_shadow_acceptance(self):
        """P2-1：边界节「无」不得遮蔽验收断言的有效改动类型。"""
        proc = self.run_ticket(BOUNDARY_EMPTY)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        scope = self.scope(json.loads(proc.stdout))
        self.assertTrue(scope["ok"], scope)
        self.assertEqual("bugfix", scope["change_type"])

    def test_enforce_non_blocking_error_shows_warn(self):
        """P2-2：enforce 下非拒派项只提示告警，不显示「拒绝派出」。"""
        proc = self.run_ticket(MISSING, mode="enforce")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        scope = self.scope(json.loads(proc.stdout))
        self.assertIn("仅告警", scope["value"])
        self.assertNotIn("拒绝派出", scope["value"])

    def test_feature_mislabel_covers_other_types(self):
        """P2-3：other/data-migration/security 标成小改也可被启发式提醒。"""
        for change_type in ("other", "data-migration", "security"):
            text = BASE.format(goal="新增模块化配置开关。",
                               change=f"改动类型：{change_type}；")
            proc = self.run_ticket(text, mode="enforce")
            self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
            scope = self.scope(json.loads(proc.stdout))
            self.assertFalse(scope["ok"], change_type)
            self.assertFalse(scope["enforce_block"], change_type)
            self.assertIn("feature", " ".join(scope["errors"]), change_type)


if __name__ == "__main__":
    unittest.main(verbosity=2)
