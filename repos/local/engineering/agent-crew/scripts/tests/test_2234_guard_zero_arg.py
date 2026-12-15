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

运行：python3 -m unittest scripts/tests/test_2234_guard_zero_arg.py -v
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import template_loader
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_2221_stuck_detect import GuardHarness, cg  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def load_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / filename)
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
            [sys.executable, "scripts/crew-guard.py", "--help"],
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
        "templates/agents/qoder/helm.md",
        "templates/agents/opencode/helm.md",
        "templates/agents/claude/helm.md",
        "templates/agents/qoder/firstmate.md",
        "templates/agents/opencode/firstmate.md",
        "templates/agents/claude/firstmate.md",
    )

    def test_skill_prompts_use_zero_arg_command(self):
        for rel in self.SKILL_FILES:
            text = read(rel)
            with self.subTest(rel=rel):
                self.assertIn("crew-guard.py", text)
                self.assertNotIn("--helm <当前舵>", text)
                self.assertNotIn("--helm {helm}", text)
                self.assertNotIn("--interval 120", text)

    def test_init_hint_uses_zero_arg_command(self):
        init_mod = load_module("init_2234_zero_arg", "init.py")
        self.assertEqual(
            "提示：未检测到值守 guard（guard.lock 缺失或 pid 不活）；"
            "自动叫醒不会发生。启动：python3 scripts/crew-guard.py",
            init_mod.GUARD_START_HINT)

    def test_release_check_guard_start_uses_zero_arg_command(self):
        rc_mod = load_module("release_check_2234_zero_arg", "release-check.py")
        ctx = rc_mod.Context(
            root=Path("/tmp/proj"), source=None, source_note="",
            crew=Path("/tmp/crew"), timeout=1)
        self.assertEqual("python3 scripts/crew-guard.py", ctx.guard_start())


class StartHelmGuardTest(unittest.TestCase):
    """桩模拟 start-helm.sh：herdr/dispatch/crew-guard 全部替身，不触真实会话。"""

    def setUp(self):
        if shutil.which("bash") is None or shutil.which("setsid") is None:
            self.skipTest("需要 bash 与 setsid")
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.scripts = self.root / "scripts"
        self.scripts.mkdir(parents=True)
        shutil.copy(REPO_ROOT / "scripts" / "start-helm.sh",
                    self.scripts / "start-helm.sh")
        shutil.copy(REPO_ROOT / "scripts" / "crew_paths.py",
                    self.scripts / "crew_paths.py")
        self.write_stub("helm_agent_name.py", (
            "print('AGENT_NAME=helm-test')\n"
            "print('TAB_LABEL=总舵')\n"
            "print('PORTFOLIO_DIR=.planning/portfolio')\n"
            "print('DOC_CONTEXT=CONTEXT.md')\n"))
        self.write_stub("dispatch.py", (
            "import json, sys\n"
            "args = sys.argv[1:]\n"
            "if 'tab' in args and 'create' in args:\n"
            "    print(json.dumps({'tab': 't1', 'pane': 'p1'}))\n"
            "sys.exit(0)\n"))
        self.write_stub("crew-guard.py", (
            "import os, time\n"
            "from pathlib import Path\n"
            "root = Path(__file__).resolve().parent.parent\n"
            "with open(root / 'guard-spawns.txt', 'a', encoding='utf-8') as fh:\n"
            "    fh.write(f'{os.getpid()}\\n')\n"
            "crew = root / '.crew' / 'runtime'\n"
            "crew.mkdir(parents=True, exist_ok=True)\n"
            "(crew / 'guard.lock').write_text(f'{os.getpid()}\\n', encoding='utf-8')\n"
            "time.sleep(120)\n"))
        self.bin = self.root / "bin"
        self.bin.mkdir()
        herdr = self.bin / "herdr"
        herdr.write_text(
            "#!/usr/bin/env bash\n"
            "if [ \"${1:-}\" = agent ] && [ \"${2:-}\" = list ]; then\n"
            "  echo '{\"result\":{\"agents\":[]}}'\n"
            "  exit 0\n"
            "fi\n"
            "exit 0\n", encoding="utf-8")
        herdr.chmod(herdr.stat().st_mode | stat.S_IXUSR)
        self.env = {**os.environ, "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}"}

    def tearDown(self):
        lock = self.root / ".crew" / "runtime" / "guard.lock"
        try:
            pid = int(lock.read_text(encoding="utf-8").strip())
            os.kill(pid, 15)
        except (OSError, ValueError):
            pass

    def write_stub(self, name: str, body: str) -> None:
        (self.scripts / name).write_text(body, encoding="utf-8")

    def run_script(self) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(self.scripts / "start-helm.sh")],
            cwd=self.root, env=self.env, capture_output=True, text=True,
            timeout=30, check=False)

    def spawn_count(self) -> int:
        path = self.root / "guard-spawns.txt"
        if not path.is_file():
            return 0
        return len(path.read_text(encoding="utf-8").splitlines())

    def test_starts_guard_once_and_reuses_on_second_run(self):
        first = self.run_script()
        self.assertEqual(0, first.returncode, first.stdout + first.stderr)
        self.assertRegex(first.stdout, r"值守 guard：pid \d+（已启动）")
        self.assertEqual(1, self.spawn_count())

        second = self.run_script()
        self.assertEqual(0, second.returncode, second.stdout + second.stderr)
        self.assertRegex(second.stdout, r"值守 guard：pid \d+（已在运行）")
        self.assertEqual(1, self.spawn_count(), "重复执行不得再拉起 guard")


if __name__ == "__main__":
    unittest.main()
