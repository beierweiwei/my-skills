#!/usr/bin/env python3
"""T98/FB-076：开工前 claim 检查与提示（dispatch prompt + crew-preflight）。

覆盖：
1. `crew_util.claim_coverage` 四态：clean / claimed / unclaimed / skip；
2. preflight `claim` 检查项：有改动无占用 → ok=False 并给 claim 指引；
   有占用、干净、配置关闭 → ok=True；该项为 warn（不改变默认/严格退出码语义）；
3. `dispatch.py prompt` 对 worker 角色在回执行前追加 CLAIM_LINE（去重），
   helm/firstmate 编排角色不追加。
"""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
PREFLIGHT = SCRIPTS / "crew-preflight.py"
DISPATCH = SCRIPTS / "dispatch.py"
sys.path.insert(0, str(SCRIPTS))
from crew_cli.core import config as crew_config  # noqa: E402
from crew_cli.core import util as crew_util  # noqa: E402


def _ignore_runtime_git(root: Path) -> None:
    """T249：.crew/runtime 默认由 .gitignore 忽略；夹具用本地 exclude 模拟。"""
    exclude = root / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_text(".crew/runtime/\n", encoding="utf-8")


def load_module(name: str, path: Path):
    spec = _support.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


pf = load_module("crew_preflight_t98", PREFLIGHT)
dispatch_mod = load_module("dispatch_t98", DISPATCH)


class ClaimCoverageTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "repo"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.crew = self.root / ".crew" / "runtime"
        self.crew.mkdir(parents=True, exist_ok=True)
        _ignore_runtime_git(self.root)

    def write_occupancy(self, files: dict) -> None:
        (self.crew / "occupancy.json").write_text(
            json.dumps({"files": files}, ensure_ascii=False), encoding="utf-8")

    def test_clean_worktree(self):
        coverage = crew_util.claim_coverage(self.root, self.crew)
        self.assertEqual("clean", coverage["status"])

    def test_dirty_without_claim_is_unclaimed(self):
        (self.root / "a.py").write_text("x\n", encoding="utf-8")
        coverage = crew_util.claim_coverage(self.root, self.crew)
        self.assertEqual("unclaimed", coverage["status"])
        self.assertIn("a.py", coverage["changed"])

    def test_dirty_with_claim_is_claimed(self):
        (self.root / "a.py").write_text("x\n", encoding="utf-8")
        self.write_occupancy({"a.py": "builder-1"})
        coverage = crew_util.claim_coverage(self.root, self.crew)
        self.assertEqual("claimed", coverage["status"])
        self.assertEqual({"a.py": "builder-1"}, coverage["held"])
        self.assertEqual([], coverage["uncovered"])

    def test_dirty_file_not_in_occupancy_is_unclaimed(self):
        """返工 P1-1 反例：占用表非空但 key 与改动路径不符 → 仍算未声明。"""
        (self.root / "a.py").write_text("x\n", encoding="utf-8")
        self.write_occupancy({"b.py": "other-stream"})
        coverage = crew_util.claim_coverage(self.root, self.crew)
        self.assertEqual("unclaimed", coverage["status"])
        self.assertEqual(["a.py"], coverage["uncovered"])

    def test_partial_coverage_reports_only_uncovered(self):
        (self.root / "a.py").write_text("x\n", encoding="utf-8")
        (self.root / "b.py").write_text("y\n", encoding="utf-8")
        self.write_occupancy({"a.py": "builder-1"})
        coverage = crew_util.claim_coverage(self.root, self.crew)
        self.assertEqual("unclaimed", coverage["status"])
        self.assertEqual(["b.py"], coverage["uncovered"])

    def test_planning_paths_are_exempt(self):
        planning = self.root / ".planning" / "portfolio"
        planning.mkdir(parents=True)
        (planning / "task_plan.md").write_text("# plan\n", encoding="utf-8")
        self.write_occupancy({"b.py": "other-stream"})
        coverage = crew_util.claim_coverage(
            self.root, self.crew,
            exempt=crew_config.claim_exempt_paths(self.root))
        self.assertEqual("clean", coverage["status"])
        self.assertEqual([], coverage["changed"])

    def test_board_path_is_exempt(self):
        board = self.root / "docs" / "进度追踪.md"
        board.parent.mkdir(parents=True)
        board.write_text("# board\n", encoding="utf-8")
        self.write_occupancy({"b.py": "other-stream"})
        coverage = crew_util.claim_coverage(
            self.root, self.crew,
            exempt=crew_config.claim_exempt_paths(self.root))
        self.assertEqual("clean", coverage["status"])

    def test_non_git_is_skip(self):
        plain = Path(self._tmp.name) / "plain"
        plain.mkdir()
        coverage = crew_util.claim_coverage(plain, self.crew)
        self.assertEqual("skip", coverage["status"])


class PreflightClaimCheckTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "repo"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.crew = self.root / ".crew" / "runtime"
        self.crew.mkdir(parents=True, exist_ok=True)
        _ignore_runtime_git(self.root)

    def test_unclaimed_flags_with_claim_hint(self):
        (self.root / "a.py").write_text("x\n", encoding="utf-8")
        item = pf.check_claim(self.root, self.crew)
        self.assertTrue(item["available"])
        self.assertFalse(item["ok"])
        self.assertIn("未覆盖 1 项", item["value"])
        self.assertIn("crew ticket claim", item["detail"])
        self.assertIn("a.py", item["detail"])

    def test_claimed_passes(self):
        (self.root / "a.py").write_text("x\n", encoding="utf-8")
        (self.crew / "occupancy.json").write_text(
            json.dumps({"files": {"a.py": "builder-1"}}), encoding="utf-8")
        item = pf.check_claim(self.root, self.crew)
        self.assertTrue(item["ok"])
        self.assertIn("均有占用", item["value"])

    def test_other_file_claim_does_not_cover(self):
        """返工 P1-1：占用表有 b.py 但不能覆盖改动 a.py。"""
        (self.root / "a.py").write_text("x\n", encoding="utf-8")
        (self.crew / "occupancy.json").write_text(
            json.dumps({"files": {"b.py": "other-stream"}}), encoding="utf-8")
        item = pf.check_claim(self.root, self.crew)
        self.assertFalse(item["ok"])
        self.assertIn("未覆盖 1", item["value"])
        self.assertIn("claim", item["detail"])
        self.assertIn("a.py", item["detail"])

    def test_planning_changes_do_not_flag(self):
        planning = self.root / ".planning" / "stream"
        planning.mkdir(parents=True)
        (planning / "task_plan.md").write_text("# plan\n", encoding="utf-8")
        item = pf.check_claim(self.root, self.crew)
        self.assertTrue(item["ok"])

    def test_clean_passes(self):
        item = pf.check_claim(self.root, self.crew)
        self.assertTrue(item["ok"])
        self.assertIn("工作区干净", item["value"])

    def test_config_can_disable_check(self):
        config = self.root / ".crew" / "orchestration.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"occupancy": {"warnUnclaimed": False}}),
                          encoding="utf-8")
        (self.root / "a.py").write_text("x\n", encoding="utf-8")
        item = pf.check_claim(self.root, self.crew)
        self.assertTrue(item["ok"])
        self.assertIn("已配置关闭", item["value"])

    def test_missing_crew_dir_is_unavailable(self):
        item = pf.check_claim(self.root, None, "crew 目录不可用：fixture")
        self.assertFalse(item["available"])
        self.assertIn("不可用", item["value"])


class PreflightCliTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "repo"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / "a.py").write_text("x\n", encoding="utf-8")
        (self.root / ".crew" / "runtime").mkdir(parents=True)

    def test_claim_item_present_and_does_not_block(self):
        env = {"PATH": "/usr/bin:/bin", "HOME": self._tmp.name}
        proc = subprocess.run(
            [*_support.script_argv(PREFLIGHT), "--root", str(self.root), "--json"],
            capture_output=True, text=True, env=env)
        self.assertEqual(0, proc.returncode, proc.stderr)
        data = json.loads(proc.stdout)
        claim = next(item for item in data["checks"] if item["id"] == "claim")
        self.assertFalse(claim["ok"])
        self.assertIn("未覆盖 1 项", claim["value"])


class DispatchClaimReminderTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        self.root.mkdir()
        registry = dispatch_mod.registry_path(self.root)
        registry.parent.mkdir(parents=True, exist_ok=True)
        registry.write_text(json.dumps({
            "t98-builder": {"role": "builder", "runtime": "claude"},
            "t98-helm": {"role": "helm", "runtime": "claude"},
        }), encoding="utf-8")
        self.calls: list[list[str]] = []

    def fake_herdr(self, argv: list[str]) -> str:
        self.calls.append(list(argv))
        if argv[:3] == ["herdr", "agent", "list"]:
            return json.dumps({"result": {"agents": [
                {"name": "t98-builder", "pane_id": "wX:p2"},
                {"name": "t98-helm", "pane_id": "wX:p3"},
            ]}})
        if argv[:3] == ["herdr", "pane", "list"]:
            return json.dumps({"result": {"panes": [
                {"pane_id": "wX:p2", "focused": False},
                {"pane_id": "wX:p3", "focused": False},
            ]}})
        if argv[:3] == ["herdr", "pane", "process-info"]:
            return json.dumps({"result": {"approvals": []}})
        if argv[:3] == ["herdr", "pane", "read"]:
            return "ctx 100k/1M"
        return ""

    def dispatch_main(self, *args: str) -> int:
        out = io.StringIO()
        with mock.patch.object(dispatch_mod, "_precheck_dispatch",
                return_value=None), \
                mock.patch.object(dispatch_mod, "run_herdr",
                               side_effect=self.fake_herdr):
            with redirect_stdout(out):
                return dispatch_mod.main(["--root", str(self.root), *args])

    def write_msg(self, text: str) -> str:
        path = Path(tempfile.mkstemp(suffix=".md")[1])
        path.write_text(text, encoding="utf-8")
        return str(path)

    def prompt_message(self) -> str:
        prompts = [call for call in self.calls
                   if call[:3] == ["herdr", "agent", "prompt"]]
        self.assertEqual(1, len(prompts))
        return prompts[0][4]

    def test_worker_prompt_carries_claim_line_before_receipt(self):
        code = self.dispatch_main(
            "prompt", "--agent", "t98-builder",
            "--message-file", self.write_msg("做 T98 切片"),
            "--require-receipt", "--json")
        self.assertEqual(0, code)
        message = self.prompt_message()
        self.assertIn(dispatch_mod.CLAIM_LINE, message)
        self.assertLess(message.index(dispatch_mod.CLAIM_LINE),
                        message.index(dispatch_mod.RECEIPT_LINE))
        self.assertTrue(message.startswith("做 T98 切片\n"))
        self.assertTrue(message.endswith(dispatch_mod.RECEIPT_LINE))

    def test_claim_line_not_duplicated(self):
        code = self.dispatch_main(
            "prompt", "--agent", "t98-builder",
            "--message-file", self.write_msg("已含提示\n" + dispatch_mod.CLAIM_LINE),
            "--json")
        self.assertEqual(0, code)
        self.assertEqual(1, self.prompt_message().count(dispatch_mod.CLAIM_LINE))

    def test_orchestrator_prompt_has_no_claim_line(self):
        code = self.dispatch_main(
            "prompt", "--agent", "t98-helm",
            "--message-file", self.write_msg("接管"), "--json")
        self.assertEqual(0, code)
        self.assertNotIn(dispatch_mod.CLAIM_LINE, self.prompt_message())

    def test_opt_out_receipt_still_carries_claim_line(self):
        code = self.dispatch_main(
            "prompt", "--agent", "t98-builder",
            "--message-file", self.write_msg("纯查询"), "--no-require-receipt",
            "--json")
        self.assertEqual(0, code)
        message = self.prompt_message()
        self.assertIn(dispatch_mod.CLAIM_LINE, message)
        self.assertNotIn(dispatch_mod.RECEIPT_LINE, message)


if __name__ == "__main__":
    unittest.main(verbosity=2)
