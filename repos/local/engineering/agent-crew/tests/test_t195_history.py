#!/usr/bin/env python3
"""T195：新舵/新会话历史感知（crew-read history + preflight/doctor warn）。

覆盖：关键词命中/无命中/默认 ≤2KB/--all 全量/指针有效/角色与剧本硬规则。
运行：python3 -m unittest discover -s tests -p 'test_t195_history.py'
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import _support  # noqa: E402

SKILL = Path(__file__).resolve().parent.parent
SCRIPTS = SKILL / "scripts"


def _load_module(name: str, path: Path):
    spec = _support.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


preflight = _load_module("crew_preflight_t195", SCRIPTS / "crew-preflight.py")
doctor_mod = _load_module("doctor_t195", SCRIPTS / "doctor.py")


class HistoryCLITest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self._git("init", "-q")
        self._git("config", "user.email", "t195@example.com")
        self._git("config", "user.name", "T195")
        plan = self.root / ".planning/stream-a/task_plan.md"
        plan.parent.mkdir(parents=True)
        plan.write_text("# Plan\n\n- 询价技能已开发完成\n", encoding="utf-8")
        (self.root / "README.md").write_text("询价技能\n", encoding="utf-8")
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "feat: 询价技能初版")
        inbox = self.root / ".crew/runtime/inbox"
        inbox.mkdir(parents=True)
        (inbox / "r1.json").write_text(json.dumps({
            "receipt_id": "20261206T000000Z-builder-abc",
            "from": "builder", "task": "询价技能补全", "status": "done",
            "summary": "询价技能回执", "evidence": [],
        }, ensure_ascii=False), encoding="utf-8")
        self.sha = self._git("rev-parse", "--short", "HEAD").strip()

    def _git(self, *args: str) -> str:
        proc = subprocess.run(["git", "-C", str(self.root), *args],
                              capture_output=True, text=True, check=True)
        return proc.stdout

    def _history(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [*_support.script_argv(SCRIPTS / "crew-read.py"), "history", *args,
             "--root", str(self.root)],
            capture_output=True, text=True, timeout=60)

    def test_keyword_hits_all_sources_and_valid_pointers(self):
        proc = self._history("询价技能")
        self.assertEqual(0, proc.returncode, proc.stderr)
        out = proc.stdout
        self.assertLessEqual(len(out.encode("utf-8")), 2048)
        self.assertIn(self.sha, out)
        self.assertIn(".planning/stream-a/task_plan.md:3", out)
        self.assertIn("20261206T000000Z-builder-abc", out)
        self.assertIn("未命中不等于未开发", out)

    def test_no_match_does_not_claim_absence(self):
        proc = self._history("完全不存在的关键词")
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertIn("未命中不等于未开发", proc.stdout)
        self.assertIn("--all", proc.stdout)

    def test_all_expands_beyond_default_cap(self):
        for index in range(8):
            (self.root / "README.md").write_text(
                f"询价技能 {index}\n", encoding="utf-8")
            self._git("commit", "-qam", f"feat: 询价技能 {index}")
        default = self._history("询价技能").stdout
        full = self._history("询价技能", "--all").stdout
        self.assertEqual(6, default.count("feat: 询价技能"))
        self.assertEqual(9, full.count("feat: 询价技能"))
        self.assertGreater(len(full.encode("utf-8")), 0)


class PreflightHistoryWarnTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "session.jsonl"
        self.records: list[dict] = []

    def _bash(self, tool_id: str, command: str) -> dict:
        return {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": tool_id, "name": "Bash",
             "input": {"command": command}}]}}

    def _first_report(self) -> dict:
        return self._bash(
            "report", "python3 scripts/crew-msg.py write --from helm "
                      "--runtime claude --task handoff-1 --status done "
                      "--handoff-read-bytes 7960 --summary 首报")

    def _write(self) -> None:
        self.path.write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in self.records),
            encoding="utf-8")

    def test_first_report_without_history_warns(self):
        self.records = [self._bash("t1", "git status"), self._first_report()]
        self._write()
        check = preflight.check_session_budget(self.path)
        self.assertFalse(check["ok"])
        self.assertIn("接手首报未查历史", check["detail"])

    def test_history_before_report_passes(self):
        self.records = [
            self._bash("h1", "python3 scripts/crew-read.py history 询价技能"),
            self._first_report(),
        ]
        self._write()
        check = preflight.check_session_budget(self.path)
        self.assertTrue(check["ok"], check)
        self.assertIn("首报前历史：已查", check["value"])

    def test_warn_can_be_disabled(self):
        self.records = [self._first_report()]
        self._write()
        check = preflight.check_session_budget(self.path, history_warn=False)
        self.assertTrue(check["ok"], check)

    def test_config_off_disables_warn(self):
        root = Path(self._tmp.name)
        (root / ".planning").mkdir()
        (root / ".crew/orchestration.json").parent.mkdir(parents=True, exist_ok=True)
        (root / ".crew/orchestration.json").write_text(
            json.dumps({"history": {"pickupWarn": False}}), encoding="utf-8")
        self.assertFalse(preflight._history_warn_enabled(root))


class DoctorHistoryPickupTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".planning").mkdir()
        (self.root / ".crew/orchestration.json").parent.mkdir(parents=True, exist_ok=True)
        (self.root / ".crew/orchestration.json").write_text(
            json.dumps({"skillRoot": str(SKILL)}), encoding="utf-8")
        self.inbox = self.root / ".crew/runtime/inbox"
        self.inbox.mkdir(parents=True)
        self.doctor = doctor_mod.Doctor(self.root, "dev", False)

    def _receipt(self, summary: str) -> Path:
        path = self.inbox / "handoff.json"
        path.write_text(json.dumps({
            "receipt_id": "20261206T000000Z-helm-abc", "from": "helm",
            "task": "handoff", "status": "done", "summary": summary,
            "handoff_read_bytes": 7960,
        }, ensure_ascii=False), encoding="utf-8")
        return path

    def test_first_report_without_history_warns(self):
        self._receipt("新舵接手，状态正常")
        result = self.doctor.check_history_pickup()
        self.assertEqual("warn", result.status, result)
        self.assertIn("未见历史引用", result.detail)

    def test_first_report_with_history_passes(self):
        self._receipt("接手前已跑 crew-read.py history 询价技能，命中 2 commit")
        result = self.doctor.check_history_pickup()
        self.assertEqual("pass", result.status, result)

    def test_no_receipt_passes(self):
        result = self.doctor.check_history_pickup()
        self.assertEqual("pass", result.status, result)

    def test_old_receipt_not_warned(self):
        path = self._receipt("新舵接手")
        old = time.time() - 73 * 3600
        import os
        os.utime(path, (old, old))
        result = self.doctor.check_history_pickup()
        self.assertEqual("pass", result.status, result)

    def test_config_off_skips(self):
        self._receipt("新舵接手")
        (self.root / ".crew/orchestration.json").parent.mkdir(parents=True, exist_ok=True)
        (self.root / ".crew/orchestration.json").write_text(
            json.dumps({"skillRoot": str(SKILL),
                        "history": {"pickupWarn": False}}), encoding="utf-8")
        doctor = doctor_mod.Doctor(self.root, "dev", False)
        result = doctor.check_history_pickup()
        self.assertEqual("skip", result.status, result)


class RoleRuleContractTest(unittest.TestCase):
    def test_role_templates_require_history_before_first_report(self):
        helm = (SKILL / "templates/agents/_shared/helm.body.md").read_text(
            encoding="utf-8")
        # S1：旧舵把 history 结论写入快照；新舵缺字段才允许 1 次 history。
        # S3 起快照字段与恢复命令表唯一正文在 orchestration-core F11，body 只留指针与条件。
        self.assertIn("快照缺 history", helm)
        self.assertIn("crew read history", helm)
        self.assertIn("快照", helm)
        firstmate = (SKILL / "templates/agents/_shared/firstmate.body.md").read_text(
            encoding="utf-8")
        self.assertIn("缺 history", firstmate)
        self.assertIn("session-pickup", firstmate)
        core = (SKILL / "references/orchestration-core.md").read_text(
            encoding="utf-8")
        self.assertIn("handoff-state.md", core)
        self.assertIn("history-unknown", core)
        self.assertIn("crew read history", core)
        pickup = (SKILL / "templates/playbooks/session-pickup.md").read_text(
            encoding="utf-8")
        self.assertIn("未查不得断言", pickup)

    def test_session_pickup_includes_history_step(self):
        text = (SKILL / "templates/playbooks/session-pickup.md").read_text(
            encoding="utf-8")
        self.assertIn("快照", text)
        self.assertIn("history", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
