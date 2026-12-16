#!/usr/bin/env python3
"""S0：start-agent.sh 去掉手传参数 + runtime 配置解析接线。

覆盖：
- start-agent.sh 文本不再含 `--permission-mode` / 硬编码 `--runtime qoder`。
- 桩集成：`start-agent.sh builder [pane]` 透传给 dispatch 的 argv 只有
  `start --role builder`（+可选 --pane），不出现 --runtime/--permission-mode。
- runtime 配置解析纯函数：roles > default、大小写/空格容错、非法 backend 忽略。

配置解析的 compose 端到端（builder→claude、helm/firstmate→qoder、registry
回落）见 test_2218_fb043_compose_runtime.py。

运行：python3 -m unittest tests/test_s0_start_agent_runtime.py -v
"""

from __future__ import annotations

import importlib.util
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "crew_cli" / "admin" / "start_agent.py"

_spec = _support.spec_from_file_location(
    "dispatch_s0", REPO_ROOT / "scripts" / "dispatch.py")
dispatch_mod = importlib.util.module_from_spec(_spec)
sys.modules["dispatch_s0"] = dispatch_mod
_spec.loader.exec_module(dispatch_mod)


class StartAgentScriptTest(unittest.TestCase):
    def test_script_has_no_manual_runtime_or_permission_flags(self):
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn('"--permission-mode"', text)
        self.assertNotIn('"--runtime"', text)
        self.assertIn('["start", "--role", args.role]', text)


class StartAgentStubTest(unittest.TestCase):
    """mock dispatch_cli.main 记录 argv；不触真实 herdr/dispatch。"""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="s0-start-agent-"))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        import importlib
        self.sa = importlib.import_module("crew_cli.admin.start_agent")

    def _run(self, *args: str) -> list[str]:
        from unittest import mock
        with mock.patch.object(self.sa.dispatch_cli, "main", return_value=0) as m:
            rc = self.sa.main(["--root", str(self.root), *args])
        self.assertEqual(0, rc)
        return list(m.call_args[0][0])

    def test_builder_invocation_passes_role_only(self):
        argv = self._run("builder")
        self.assertIn(["start", "--role", "builder"],
                      [argv[i:i + 3] for i in range(len(argv) - 2)], argv)
        self.assertNotIn("--runtime", argv)
        self.assertNotIn("--permission-mode", argv)

    def test_pane_and_extra_args_are_passed_through(self):
        argv = self._run("builder", "wX:p40", "--instance", "2")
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
