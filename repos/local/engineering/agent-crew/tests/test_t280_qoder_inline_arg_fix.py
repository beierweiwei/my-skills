#!/usr/bin/env python3
"""T280：qoder 内联 --append-system-prompt 安全单行化 + start 前 pane 就绪等待。

覆盖：
- 一层（herdr 0.9.5 AGENT_ARG 编码拒绝控制字符）：_herdr_safe_agent_arg 替换
  Cc 控制字符、保留其余内容与角色指针/正文；特殊字符/空正文/空参数/长度；
  invalid_agent_argument 与启动 timeout fail-loud 明确提示；
- 二层（新 pane shell 未就绪导致 agent start 30s 超时）：wait_pane_ready
  有界/可配、超时/缺 pane 明确提示、0=跳过；三类 runtime deliver 均在
  agent start 前等待；env > 配置 > 默认优先级；
- 真实 herdr 0.9.5 probe（无 herdr 或非 0.9.5 则 skip）：sanitized 角色参数
  不再触发 invalid_agent_argument。
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_SCRIPTS))
_SPEC = _support.spec_from_file_location("dispatch_t280", _SCRIPTS / "dispatch.py")
dm = importlib.util.module_from_spec(_SPEC)
sys.modules["dispatch_t280"] = dm
_SPEC.loader.exec_module(dm)


def _outcome(root: Path | None, body: str, role_id: str = "builder"):
    return dm.ComposeOutcome(
        report={"composedSha256": "sha"}, root=root, role_id=role_id,
        composed_body=body, disallowed_tools=[])


def _has_cc(text: str) -> bool:
    return any(unicodedata.category(ch) == "Cc" for ch in text)


def _role_root(tmp: str) -> Path:
    root = Path(tmp) / "proj"
    role = root / ".crew/agents/builder.md"
    role.parent.mkdir(parents=True, exist_ok=True)
    role.write_text("---\nname: builder\n---\n# Builder\n", encoding="utf-8")
    return root


class SafeAgentArgTest(unittest.TestCase):
    """一层：AGENT_ARG 单行化与校验。"""

    def test_safe_arg_replaces_all_cc_controls(self):
        controls = ["\n", "\r", "\t", "\x00", "\x01", "\x07", "\x08", "\x0b",
                    "\x0c", "\x1b", "\x7f", "\x80", "\x85", "\x9b", "\x9f"]
        raw = "A" + "".join(controls) + "B"
        safe = dm._herdr_safe_agent_arg(raw)
        self.assertEqual("A" + " " * len(controls) + "B", safe)
        self.assertFalse(_has_cc(safe))

    def test_safe_arg_preserves_special_chars_and_unicode(self):
        special = "引号'\" $HOME `cmd` \\ 中文😀 <!-- crew-role --> | & ; ( )"
        safe = dm._herdr_safe_agent_arg(special + "\n" + special)
        self.assertEqual(special + " " + special, safe)

    def test_multiline_role_body_folds_single_line_without_content_loss(self):
        body = ("# Builder\n\n## 职责边界\n- 做：BASE_ONLY_MARKER\n"
                "- 项目：PROJECT_ONLY_MARKER\n\n## 项目约定\n- 增量\n")
        outcome = _outcome(Path("/proj"), body)
        raw = dm._append_system_prompt(outcome)
        arg = dm._qoder_agent_arg(outcome)
        self.assertFalse(_has_cc(arg))
        self.assertNotIn("\n", arg)
        self.assertNotIn("\r", arg)
        self.assertNotIn("\t", arg)
        self.assertIn("角色定义", arg)
        self.assertNotIn(".crew/agents/builder.md", arg)
        self.assertIn("BASE_ONLY_MARKER", arg)
        self.assertIn("PROJECT_ONLY_MARKER", arg)
        self.assertEqual(" ".join(raw.split()), " ".join(arg.split()))

    def test_empty_body_keeps_role_heading(self):
        arg = dm._qoder_agent_arg(_outcome(Path("/proj"), ""))
        self.assertTrue(arg.strip())
        self.assertIn("角色定义", arg)
        self.assertNotIn(".crew/agents/builder.md", arg)
        self.assertFalse(_has_cc(arg))

    def test_empty_prompt_fails_loud(self):
        outcome = _outcome(Path("/proj"), "")
        with mock.patch.object(dm, "_append_system_prompt", return_value="\n\t\x01 "):
            with self.assertRaises(dm.DispatchError) as ctx:
                dm._qoder_agent_arg(outcome)
        self.assertIn("内联角色提示为空", str(ctx.exception))
        self.assertEqual("", dm._herdr_safe_agent_arg(""))

    def test_prompt_length_guard(self):
        limit = dm.QODER_INLINE_PROMPT_MAX_BYTES
        ok_body = "a" * (limit - 500)
        arg = dm._qoder_agent_arg(_outcome(Path("/proj"), ok_body))
        self.assertLessEqual(len(arg.encode("utf-8")), limit)
        with self.assertRaises(dm.DispatchError) as ctx:
            dm._qoder_agent_arg(_outcome(Path("/proj"), "a" * limit))
        self.assertIn("内联角色提示过长", str(ctx.exception))

    def test_deliver_qoder_argv_safe_and_pane_wait_before_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _role_root(tmp)
            body = "# Builder\n## 职责边界\n- BASE_ONLY_MARKER\n"
            calls: list[list[str]] = []

            def fake(argv, **_kw):
                calls.append(argv)
                return "user@host:~/proj$ " if argv[:3] == ["herdr", "pane", "read"] else ""

            with mock.patch.object(dm, "run_herdr", side_effect=fake):
                result = dm.deliver_qoder(
                    _outcome(root, body), "b-280", "wX:p1", root, None, None)
            self.assertEqual("inline-role", result["delivery"])
            wait_idx = next(i for i, c in enumerate(calls)
                            if c[:3] == ["herdr", "pane", "read"])
            start_idx = next(i for i, c in enumerate(calls)
                             if c[:3] == ["herdr", "agent", "start"])
            self.assertLess(wait_idx, start_idx)
            self.assertIn("wX:p1", calls[wait_idx])
            start = calls[start_idx]
            prompt = start[start.index("--append-system-prompt") + 1]
            self.assertFalse(_has_cc(prompt))
            self.assertIn("角色定义", prompt)
            self.assertNotIn(".crew/agents/builder.md", prompt)
            self.assertIn("BASE_ONLY_MARKER", prompt)
            self.assertFalse(any(_has_cc(part) for part in start))

    def test_invalid_agent_argument_fails_loud_with_actionable_hint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _role_root(tmp)
            err = ('herdr 命令失败（rc=1）：herdr agent start b-1 --kind qodercli '
                   '--pane wX:p1 -- --append-system-prompt 【角色真源】…\n'
                   '{"error":{"code":"invalid_agent_argument","message":"agent '
                   'arguments cannot be encoded safely for the target shell"},'
                   '"id":"cli:agent:start"}')

            def fake(argv, **_kw):
                if argv[:3] == ["herdr", "pane", "read"]:
                    return "user@host:~/proj$ "
                raise dm.DispatchError(err, 1)

            with mock.patch.object(dm, "run_herdr", side_effect=fake):
                with self.assertRaises(dm.DispatchError) as ctx:
                    dm.deliver_qoder(_outcome(root, "# B\n"), "b-1", "wX:p1",
                                     root, None, None)
            msg = str(ctx.exception)
            self.assertEqual(1, ctx.exception.code)
            self.assertIn("invalid_agent_argument", msg)
            self.assertIn("herdr --version", msg)
            self.assertIn("≥0.9.5", msg)
            self.assertIn("herdr 返回：", msg)

    def test_start_timeout_fails_loud_with_pane_hint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _role_root(tmp)
            err = ('herdr 命令失败（rc=1）：herdr agent start b-1 ... --name b-1\n'
                   '{"error":{"code":"timeout","message":"timed out waiting for '
                   'agent startup"},"id":"cli:agent:start"}')

            def fake(argv, **_kw):
                if argv[:3] == ["herdr", "pane", "read"]:
                    return "user@host:~/proj$ "
                raise dm.DispatchError(err, 1)

            with mock.patch.object(dm, "run_herdr", side_effect=fake):
                with self.assertRaises(dm.DispatchError) as ctx:
                    dm.deliver_qoder(_outcome(root, "# B\n"), "b-1", "wX:p1",
                                     root, None, None)
            msg = str(ctx.exception)
            self.assertEqual(1, ctx.exception.code)
            self.assertIn("启动超时", msg)
            self.assertIn("paneReadyTimeoutMs", msg)
            self.assertIn("CREW_PANE_READY_TIMEOUT_MS", msg)

    def test_all_runtimes_wait_for_pane_before_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _role_root(tmp)
            for runtime in ("qoder", "claude", "opencode"):
                with self.subTest(runtime=runtime):
                    calls: list[list[str]] = []

                    def fake(argv, **_kw):
                        calls.append(argv)
                        return ("user@host:~/proj$ " if argv[:3] == ["herdr", "pane", "read"]
                                else "")

                    with mock.patch.object(dm, "run_herdr", side_effect=fake):
                        if runtime == "qoder":
                            dm.deliver_qoder(_outcome(root, "# B\n"), "n-1",
                                             "wX:p2", root, None, None)
                        elif runtime == "claude":
                            dm.deliver_claude(_outcome(root, "# B\n"), "n-1",
                                              "wX:p2", root, None, None)
                        else:
                            dm.deliver_opencode(_outcome(root, "# B\n"), "n-1",
                                                "wX:p2", root, None)
                    wait_idx = next(i for i, c in enumerate(calls)
                                    if c[:3] == ["herdr", "pane", "read"])
                    start_idx = next(i for i, c in enumerate(calls)
                                     if c[:3] == ["herdr", "agent", "start"])
                    self.assertLess(wait_idx, start_idx)
                    self.assertEqual("wX:p2", calls[wait_idx][3])


class PaneReadyWaitTest(unittest.TestCase):
    """二层：pane 就绪等待有界/可配、失败明确提示。"""

    def test_wait_pane_ready_success_argv(self):
        calls: list[list[str]] = []

        def fake(argv, **_kw):
            calls.append(argv)
            return "user@host:~/proj$ "

        with mock.patch.object(dm, "run_herdr", side_effect=fake):
            dm.wait_pane_ready("wX:p1", timeout_ms=2500, poll_seconds=0)
        self.assertEqual(1, len(calls))
        self.assertEqual(
            ["herdr", "pane", "read", "wX:p1", "--source", "visible",
             "--lines", str(dm.PANE_READY_LINES), "--format", "text"], calls[0])

    def test_wait_pane_ready_timeout_fails_loud(self):
        err = ('herdr 命令失败（rc=1）：herdr pane wait-output --source visible '
               '--regex \\S --timeout 500 wX:p1\n'
               '{"error":{"code":"timeout","message":"timed out waiting for pane '
               'output"},"id":"cli:pane:wait-output"}')
        with mock.patch.object(dm, "run_herdr",
                               side_effect=dm.DispatchError(err, 1)):
            with self.assertRaises(dm.DispatchError) as ctx:
                dm.wait_pane_ready("wX:p1", timeout_ms=500)
        msg = str(ctx.exception)
        self.assertEqual(1, ctx.exception.code)
        self.assertIn("未在 500ms 内就绪", msg)
        self.assertIn("dispatch.paneReadyTimeoutMs", msg)
        self.assertIn("CREW_PANE_READY_TIMEOUT_MS", msg)
        self.assertIn("herdr ≥0.9.5", msg)

    def test_wait_pane_ready_pane_not_found_hint(self):
        err = ('herdr 命令失败（rc=1）：herdr pane wait-output ... wQ:nope\n'
               '{"error":{"code":"pane_not_found","message":"pane wQ:nope not found"},'
               '"id":"cli:pane:wait-output"}')
        with mock.patch.object(dm, "run_herdr",
                               side_effect=dm.DispatchError(err, 1)):
            with self.assertRaises(dm.DispatchError) as ctx:
                dm.wait_pane_ready("wQ:nope", timeout_ms=800)
        self.assertIn("不存在或已关闭", str(ctx.exception))
        self.assertIn("wQ:nope", str(ctx.exception))

    def test_wait_pane_ready_zero_disables_wait(self):
        with mock.patch.object(dm, "run_herdr") as run:
            dm.wait_pane_ready("wX:p1", timeout_ms=0)
        run.assert_not_called()

    def test_pane_ready_timeout_resolution_precedence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / ".crew/orchestration.json"
            with mock.patch.dict(os.environ, {"CREW_PANE_READY_TIMEOUT_MS": ""}):
                self.assertEqual(dm.pane_ready_timeout_ms(root), 10000)
            cfg.parent.mkdir(parents=True, exist_ok=True)
            cfg.write_text(json.dumps({"dispatch": {"paneReadyTimeoutMs": 4321}}),
                           encoding="utf-8")
            with mock.patch.dict(os.environ, {"CREW_PANE_READY_TIMEOUT_MS": ""}):
                self.assertEqual(dm.pane_ready_timeout_ms(root), 4321)
            with mock.patch.dict(os.environ, {"CREW_PANE_READY_TIMEOUT_MS": "1234"}):
                self.assertEqual(dm.pane_ready_timeout_ms(root), 1234)
            with mock.patch.dict(os.environ, {"CREW_PANE_READY_TIMEOUT_MS": "bad"}):
                self.assertEqual(dm.pane_ready_timeout_ms(root), 4321)
            for bad in ("abc", -5, True, None):
                cfg.write_text(json.dumps({"dispatch": {"paneReadyTimeoutMs": bad}}),
                               encoding="utf-8")
                with mock.patch.dict(os.environ, {"CREW_PANE_READY_TIMEOUT_MS": ""}):
                    self.assertEqual(dm.pane_ready_timeout_ms(root), 10000)


class RealHerdrProbeTest(unittest.TestCase):
    """集成：真实 herdr 0.9.5 编码阶段 probe（不启动真实 agent、不写状态）。"""

    def test_real_herdr_probe_accepts_sanitized_role_prompt(self):
        herdr = shutil.which("herdr")
        if not herdr:
            self.skipTest("环境中无 herdr，跳过真实 herdr probe")
        version = subprocess.run([herdr, "--version"], capture_output=True,
                                 text=True, check=False).stdout.strip()
        if not version.startswith("herdr 0.9.5"):
            self.skipTest(f"herdr 版本非 0.9.5（{version}），跳过编码 probe")
        body = ("# Helm（总舵 · qoder）\n\n## 职责边界\n- 做：编排、核收。\n"
                "- 不做：业务实现。\n\n## 项目约定\n- BASE_ONLY_MARKER\n"
                "- 中文/符号：$HOME `cmd` \"quote\" \\ path\n")
        arg = dm._qoder_agent_arg(_outcome(Path("/proj"), body))
        proc = subprocess.run(
            [herdr, "agent", "start", f"probe-t280-{os.getpid()}",
             "--kind", "qodercli", "--pane", "wQ:nope-t280", "--",
             "--append-system-prompt", arg],
            capture_output=True, text=True, timeout=20, check=False)
        output = proc.stdout + proc.stderr
        self.assertNotIn("invalid_agent_argument", output)
        self.assertIn("agent_pane_not_found", output)
        self.assertNotEqual(0, proc.returncode)


if __name__ == "__main__":
    unittest.main()
