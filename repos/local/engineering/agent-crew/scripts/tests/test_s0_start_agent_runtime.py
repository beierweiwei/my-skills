#!/usr/bin/env python3
"""S0：start-agent.sh 去掉手传参数 + runtime 配置解析接线。

覆盖：
- start-agent.sh 文本不再含 `--permission-mode` / 硬编码 `--runtime qoder`。
- 桩集成：`start-agent.sh builder [pane]` 透传给 dispatch 的 argv 只有
  `start --role builder`（+可选 --pane），不出现 --runtime/--permission-mode。
- runtime 配置解析纯函数：roles > default、大小写/空格容错、非法 backend 忽略。

配置解析的 compose 端到端（builder→claude、helm/firstmate→qoder、registry
回落）见 test_2218_fb043_compose_runtime.py。

运行：python3 -m unittest scripts/tests/test_s0_start_agent_runtime.py -v
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SCRIPT = REPO_ROOT / "scripts" / "start-agent.sh"

_spec = importlib.util.spec_from_file_location(
    "dispatch_s0", REPO_ROOT / "scripts" / "dispatch.py")
dispatch_mod = importlib.util.module_from_spec(_spec)
sys.modules["dispatch_s0"] = dispatch_mod
_spec.loader.exec_module(dispatch_mod)


class StartAgentScriptTest(unittest.TestCase):
    def test_script_has_no_manual_runtime_or_permission_flags(self):
        text = SCRIPT.read_text(encoding="utf-8")
        active = [line for line in text.splitlines()
                  if not line.lstrip().startswith("#")]
        body = "\n".join(active)
        self.assertNotIn("--permission-mode", body)
        self.assertNotIn("--runtime qoder", body)
        self.assertIn('ARGS=(start --role "$ROLE")', body)


class StartAgentStubTest(unittest.TestCase):
    """用假 dispatch.py 记录 argv；不触真实 herdr/dispatch。"""

    def setUp(self):
        if shutil.which("bash") is None:
            self.skipTest("需要 bash")
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        scripts = self.root / "scripts"
        scripts.mkdir(parents=True)
        shutil.copy(SCRIPT, scripts / "start-agent.sh")
        (scripts / "dispatch.py").write_text(
            "import json, os, sys\n"
            "with open(os.environ['CREW_TEST_ARGV_LOG'], 'w', encoding='utf-8') as fh:\n"
            "    json.dump(sys.argv[1:], fh, ensure_ascii=False)\n"
            "sys.exit(0)\n", encoding="utf-8")
        self.argv_log = self.root / "argv.json"
        self.env = {**os.environ, "CREW_TEST_ARGV_LOG": str(self.argv_log)}

    def run_script(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(self.root / "scripts" / "start-agent.sh"), *args],
            cwd=self.root, env=self.env, capture_output=True, text=True,
            timeout=15, check=False)

    def recorded_argv(self) -> list[str]:
        return json.loads(self.argv_log.read_text(encoding="utf-8"))

    def test_builder_invocation_passes_role_only(self):
        proc = self.run_script("builder")
        self.assertEqual(0, proc.returncode, proc.stderr)
        argv = self.recorded_argv()
        self.assertIn(["start", "--role", "builder"],
                      [argv[i:i + 3] for i in range(len(argv) - 2)], argv)
        self.assertNotIn("--runtime", argv)
        self.assertNotIn("--permission-mode", argv)

    def test_pane_and_extra_args_are_passed_through(self):
        proc = self.run_script("builder", "wX:p40", "--instance", "2")
        self.assertEqual(0, proc.returncode, proc.stderr)
        argv = self.recorded_argv()
        self.assertIn("--pane", argv)
        self.assertEqual("wX:p40", argv[argv.index("--pane") + 1])
        self.assertEqual(["2"], argv[argv.index("--instance") + 1:])


class ResolveRuntimeFromConfigTest(unittest.TestCase):
    def test_role_backend_wins_over_default(self):
        config = {"agents": {"roles": {"builder": {"backend": "claude"}},
                             "default": {"backend": "qoder"}}}
        self.assertEqual(("claude", "config:roles.builder"),
                         dispatch_mod.resolve_runtime_from_config(config, "builder"))

    def test_default_backend_when_role_unset(self):
        config = {"agents": {"roles": {}, "default": {"backend": "claude"}}}
        self.assertEqual(("claude", "config:default"),
                         dispatch_mod.resolve_runtime_from_config(config, "builder"))

    def test_case_and_space_tolerant(self):
        config = {"agents": {"roles": {"builder": {"backend": " Claude "}}}}
        self.assertEqual(("claude", "config:roles.builder"),
                         dispatch_mod.resolve_runtime_from_config(config, "builder"))

    def test_invalid_backend_ignored(self):
        config = {"agents": {"roles": {"builder": {"backend": "rust"}},
                             "default": {"backend": "nope"}}}
        self.assertEqual((None, None),
                         dispatch_mod.resolve_runtime_from_config(config, "builder"))

    def test_missing_agents_config(self):
        self.assertEqual((None, None),
                         dispatch_mod.resolve_runtime_from_config({}, "builder"))


if __name__ == "__main__":
    unittest.main()
