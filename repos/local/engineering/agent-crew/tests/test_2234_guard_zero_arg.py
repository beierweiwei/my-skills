#!/usr/bin/env python3
"""2.2.34 工单 14：guard 零参数启动 + 启动总舵自动带值守 + 名字漂移不误退出。

覆盖：
- 零参数 helm 解析：配置 helm.agentName、handoff（warn→old / started|done→new）、
  显式 --helm 覆盖。
- 提示文案统一零参数：doctor/init/release-check 与模板/手册不再写
  `--helm <当前舵> --interval 120`。
- 名字漂移：registry role=helm 能反查到实际 pane 时缺失计数清零、不退出，
  且不重复写「ctx 检查跳过」。
- start-helm.sh：成功后零参数拉起 guard；重复执行只复用不重复拉起（桩模拟）。

运行：python3 -m unittest tests/test_2234_guard_zero_arg.py -v
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import _support  # noqa: E402
import template_loader

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_2221_stuck_detect import GuardHarness, cg  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent


def load_module(name: str, filename: str):
    spec = _support.spec_from_file_location(name, REPO_ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def read(rel: str) -> str:
    return template_loader.read_template(rel, REPO_ROOT)


class ZeroArgHelmResolutionTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.crew = self.root / ".crew" / "runtime"
        (self.root / ".planning").mkdir()
        self.crew.mkdir(parents=True, exist_ok=True)

    def write_config(self, agent_name: str) -> None:
        (self.root / ".crew" / "orchestration.json").parent.mkdir(parents=True, exist_ok=True)
        (self.root / ".crew" / "orchestration.json").write_text(
            json.dumps({"helm": {"agentName": agent_name}}), encoding="utf-8")

    def write_handoff(self, lines: str) -> None:
        (self.crew / "guard.handoff").write_text(lines, encoding="utf-8")

    def test_zero_arg_reads_configured_agent_name(self):
        self.write_config("helm-cfg")
        self.assertEqual("helm-cfg",
                         cg.resolve_guard_helm(self.root, self.crew, None))

    def test_zero_arg_handoff_warn_uses_old(self):
        self.write_config("helm-cfg")
        self.write_handoff("phase=warn\nold=helm-old\n")
        self.assertEqual("helm-old",
                         cg.resolve_guard_helm(self.root, self.crew, None))

    def test_zero_arg_handoff_started_uses_new(self):
        self.write_config("helm-cfg")
        self.write_handoff("phase=started\nold=helm-old\nnew=helm-new\n")
        self.assertEqual("helm-new",
                         cg.resolve_guard_helm(self.root, self.crew, None))

    def test_zero_arg_handoff_done_uses_new(self):
        self.write_config("helm-cfg")
        self.write_handoff("phase=done\nnew=helm-new\nresult=ok\n")
        self.assertEqual("helm-new",
                         cg.resolve_guard_helm(self.root, self.crew, None))

    def test_explicit_helm_overrides_config_and_handoff(self):
        self.write_config("helm-cfg")
        self.write_handoff("phase=started\nold=helm-old\nnew=helm-new\n")
        self.assertEqual(
            "helm-explicit",
            cg.resolve_guard_helm(self.root, self.crew, "helm-explicit"))


class ZeroArgMainTest(unittest.TestCase):
    """无 --helm 时 main 从配置解析 helm（零参数启动的完整接线）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.crew = self.root / ".crew" / "runtime"
        (self.root / ".planning").mkdir()
        (self.root / ".crew" / "orchestration.json").parent.mkdir(parents=True, exist_ok=True)
        (self.root / ".crew" / "orchestration.json").write_text(
            json.dumps({"helm": {"agentName": "helm-cfg"}}), encoding="utf-8")
        (self.root / ".planning" / "empty").mkdir()
        (self.root / ".planning" / "empty" / "task_plan.md").write_text(
            "# Task Plan: Empty\n\n## Phases\n", encoding="utf-8")
        (self.root / ".planning" / "portfolio").mkdir()
        (self.root / ".planning" / "portfolio" / "task_plan.md").write_text(
            "# Task Plan\n\n## Backlog\n\n| # | 目标 | P | 依赖 | 阻塞 |\n"
            "|---|---|---|---|---|\n", encoding="utf-8")

    def test_main_once_without_helm_flag_uses_configured_name(self):
        import contextlib
        import io
        captured: dict = {}

        class FakeGuard:
            def __init__(self, **kwargs):
                captured.update(kwargs)

            def run_once(self):
                return {}

        out = io.StringIO()
        with mock.patch.object(cg, "Guard", FakeGuard), \
                contextlib.redirect_stdout(out):
            code = cg.main(["--root", str(self.root), "--crew-dir", str(self.crew),
                            "--once", "--json"])
        self.assertEqual(0, code)
        self.assertEqual("helm-cfg", captured["helm"],
                         "无 --helm 时应从配置 helm.agentName 解析")
        json.loads(out.getvalue())  # 非空 JSON

    def test_help_documents_zero_arg_defaults(self):
        proc = subprocess.run(
            [*_support.script_argv('scripts/crew-guard.py'), "--help"],
            cwd=REPO_ROOT, capture_output=True, text=True, check=False)
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertIn("零参数长驻", proc.stdout)
        self.assertIn("helm.agentName", proc.stdout)
        self.assertIn("120", proc.stdout)


class DriftNotMissingTest(GuardHarness):
    def test_registry_resolved_drift_resets_missing_and_logs_once(self):
        self.write_fixture()
        self.write_guard_config(helmMissingRounds=2)
        self.agents = [
            {"name": "helm-1-2", "pane_id": "pX", "agent_status": "idle"}
        ]
        guard = self.make_guard()

        first = guard.run_once()
        self.assertNotIn("guardExit", first)
        self.assertEqual(1, guard.helm_missing_rounds)  # registry 尚无记录＝缺失

        self.crew.mkdir(parents=True, exist_ok=True)
        (self.crew / "dispatch-agents.json").write_text(
            json.dumps({"helm-1": {"role": "helm", "pane": "pX"}}),
            encoding="utf-8")
        for _ in range(3):
            result = guard.run_once()
            self.assertNotIn("guardExit", result)
            self.assertEqual(0, guard.helm_missing_rounds)

        self.assertEqual(1, sum("ctx 检查跳过" in line for line in self.logs),
                         "registry 解析到现役舵后不得重复写 ctx 检查跳过")
        self.assertGreaterEqual(sum("helm 名漂移" in line for line in self.logs), 1)


class PromptTextTest(unittest.TestCase):
    SKILL_FILES = (
        "templates/playbooks/release.md",
        "templates/playbooks/session-pickup.md",
        "templates/AGENTS-编排节.md",
        "references/herdr-cheatsheet.md",
        "references/orchestration-core.md",
        "templates/agents/_shared/helm.body.md",
        "templates/agents/_shared/helm.body.md",
        "templates/agents/_shared/helm.body.md",
        "templates/agents/_shared/firstmate.body.md",
        "templates/agents/_shared/firstmate.body.md",
        "templates/agents/_shared/firstmate.body.md",
    )

    def test_skill_prompts_use_zero_arg_command(self):
        for rel in self.SKILL_FILES:
            text = read(rel)
            with self.subTest(rel=rel):
                self.assertIn("crew guard", text)
                self.assertNotIn("--helm <当前舵>", text)
                self.assertNotIn("--helm {helm}", text)
                self.assertNotIn("--interval 120", text)

    def test_init_hint_uses_zero_arg_command(self):
        init_mod = load_module("init_2234_zero_arg", "init.py")
        self.assertEqual(
            "提示：未检测到值守 guard（guard.lock 缺失或 pid 不活）；"
            "自动叫醒不会发生。启动：crew guard",
            init_mod.GUARD_START_HINT)

    def test_release_check_guard_start_uses_zero_arg_command(self):
        rc_mod = load_module("release_check_2234_zero_arg", "release-check.py")
        ctx = rc_mod.Context(
            root=Path("/tmp/proj"), source=None, source_note="",
            crew=Path("/tmp/crew"), timeout=1)
        self.assertEqual("crew guard", ctx.guard_start())


class StartHelmGuardTest(unittest.TestCase):
    """start-helm 值守 guard 逻辑：包内函数桩测，不触真实会话。"""

    def setUp(self):
        import importlib
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".crew" / "runtime").mkdir(parents=True)
        self.sh = importlib.import_module("crew_cli.admin.start_helm")
        self.spawned: list[list[str]] = []

    def _fake_popen(self, argv, **kwargs):
        self.spawned.append(list(argv))
        return types.SimpleNamespace(pid=4242, poll=lambda: None)

    def test_starts_guard_once_and_reuses_on_second_run(self):
        from unittest import mock
        out = io.StringIO()
        with mock.patch.object(self.sh.subprocess, "Popen",
                               side_effect=self._fake_popen), \
                mock.patch.object(self.sh, "_guard_pid",
                                  side_effect=[None, os.getpid(), os.getpid()]), \
                mock.patch.object(self.sh.time, "sleep"), \
                contextlib.redirect_stdout(out):
            rc1 = self.sh._ensure_guard(self.root)
            out1 = out.getvalue()
            out.seek(0)
            out.truncate(0)
            rc2 = self.sh._ensure_guard(self.root)
            out2 = out.getvalue()
        self.assertEqual(0, rc1)
        self.assertEqual(0, rc2)
        self.assertRegex(out1, r"值守 guard：pid \d+（已启动）")
        self.assertRegex(out2, r"值守 guard：pid \d+（已在运行）")
        self.assertEqual(1, len(self.spawned), "重复执行不得再拉起 guard")


if __name__ == "__main__":
    unittest.main()
