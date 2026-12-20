#!/usr/bin/env python3
"""T337：pane 就绪判定修复——识别 shell 提示符/交互阻塞提示，避免命令截字。

覆盖：
1. classify_pane_readiness 识别 oh-my-zsh 更新提示、Password/确认提示、zsh/bash
   常见提示符（含 ANSI），不把普通启动输出/空输出当就绪；
2. wait_pane_ready 正常提示符就绪；空输出→提示符等待；oh-my-zsh 更新提示自动回
   n+Enter 后继续等待；重复未消失 fail-loud；Password 等交互/认证提示 fail-loud；
   超时含 pane 可见输出摘要与可执行下一步；
3. deliver 在交互提示时不调用 herdr agent start（不注入被截字）。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from crew_cli import dispatch as dm  # noqa: E402

OH_ZSH_UPDATE = (
    "[oh-my-zsh] Would you like to update? [Y/n] clau\n"
    "de --disallowedTools SendMessage Monitor\n")
OH_ZSH_READY = "➜  CASE_ZHIWAN git:(master) ✗ "
BASH_READY = "user@host:~/proj$ "
AUTH_PROMPT = "Password: "


def _outcome(root: Path, body: str = "# Builder\n"):
    return dm.ComposeOutcome(
        report={"composedSha256": "sha"}, root=root, role_id="builder",
        composed_body=body, disallowed_tools=[])


def _role_root(tmp: str) -> Path:
    root = Path(tmp) / "proj"
    role = root / ".crew/agents/builder.md"
    role.parent.mkdir(parents=True, exist_ok=True)
    role.write_text("---\nname: builder\n---\n# Builder\n", encoding="utf-8")
    return root


class PaneClassifyTest(unittest.TestCase):
    def test_prompt_styles_ready(self):
        for text in (
                BASH_READY, OH_ZSH_READY, "❯ ", "root@host:/# ",
                "host% ", "\x1b[32muser@host:~/proj$\x1b[0m ",
                "\n".join(["banner line", OH_ZSH_READY])):
            with self.subTest(text=repr(text)):
                self.assertEqual("ready", dm.classify_pane_readiness(text)[0])

    def test_interactive_prompts_not_ready(self):
        self.assertEqual(
            "oh_my_zsh_update",
            dm.classify_pane_readiness(OH_ZSH_UPDATE)[0])
        for text in (
                AUTH_PROMPT, "[sudo] password for user: ",
                "Are you sure you want to continue? [y/N] ",
                "Continue? (y/n) ", "Enter passphrase for key: ",
                "Verification code: "):
            with self.subTest(text=text):
                self.assertEqual(
                    "interactive_blocked",
                    dm.classify_pane_readiness(text)[0])

    def test_empty_and_plain_output_waiting(self):
        for text in ("", "   \n", "Welcome to Ubuntu\nStarting shell...\n",
                     "done ->\n"):
            with self.subTest(text=repr(text)):
                self.assertEqual("waiting", dm.classify_pane_readiness(text)[0])


class WaitPaneReadyTest(unittest.TestCase):
    def run_wait(self, outputs, *, timeout_ms=200, **kwargs):
        seq = list(outputs)
        calls: list[list[str]] = []

        def fake(argv, **_kw):
            calls.append(list(argv))
            if argv[:3] == ["herdr", "pane", "read"]:
                return seq.pop(0) if len(seq) > 1 else seq[0]
            return ""

        with mock.patch.object(dm, "run_herdr", side_effect=fake):
            try:
                dm.wait_pane_ready("wX:p1", timeout_ms=timeout_ms,
                                   poll_seconds=0, **kwargs)
                error = None
            except dm.DispatchError as exc:
                error = exc
        return error, calls

    def test_ready_prompt_returns(self):
        error, calls = self.run_wait([BASH_READY])
        self.assertIsNone(error)
        self.assertEqual(["herdr", "pane", "read", "wX:p1", "--source",
                          "visible", "--lines", str(dm.PANE_READY_LINES),
                          "--format", "text"], calls[0])

    def test_wait_until_prompt(self):
        error, calls = self.run_wait(["", "booting...\n", OH_ZSH_READY])
        self.assertIsNone(error)
        self.assertEqual(3, len([c for c in calls if c[:3] == ["herdr", "pane", "read"]]))

    def test_oh_my_zsh_update_auto_declined_then_ready(self):
        error, calls = self.run_wait([OH_ZSH_UPDATE, OH_ZSH_READY])
        self.assertIsNone(error)
        texts = [c for c in calls if c[:3] == ["herdr", "pane", "send-text"]]
        keys = [c for c in calls if c[:3] == ["herdr", "pane", "send-keys"]]
        self.assertEqual(1, len(texts))
        self.assertEqual("n", texts[0][-1])
        self.assertEqual("Enter", keys[0][-1])

    def test_oh_my_zsh_update_stuck_after_answer_fails_loud(self):
        error, calls = self.run_wait([OH_ZSH_UPDATE])
        self.assertIsNotNone(error)
        msg = str(error)
        self.assertIn("oh-my-zsh 更新提示自动回 n 后仍未消失", msg)
        self.assertIn("DISABLE_AUTO_UPDATE", msg)
        self.assertEqual(1, len(
            [c for c in calls if c[:3] == ["herdr", "pane", "send-text"]]))

    def test_password_prompt_fails_loud_without_inject(self):
        error, _calls = self.run_wait([AUTH_PROMPT])
        self.assertIsNotNone(error)
        msg = str(error)
        self.assertEqual(1, error.code)
        self.assertIn("交互/认证提示阻塞", msg)
        self.assertIn("Password", msg)
        self.assertIn("拒绝注入 agent start", msg)

    def test_timeout_has_output_summary_and_next_step(self):
        error, _calls = self.run_wait(
            ["Welcome to shell\nstill booting...\n"], timeout_ms=15)
        self.assertIsNotNone(error)
        msg = str(error)
        self.assertIn("未在 15ms 内就绪", msg)
        self.assertIn("still booting", msg)
        self.assertIn("oh-my-zsh", msg)
        self.assertIn("dispatch.paneReadyTimeoutMs", msg)
        self.assertIn("CREW_PANE_READY_TIMEOUT_MS", msg)

    def test_deliver_claude_does_not_start_on_blocked_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _role_root(tmp)
            calls: list[list[str]] = []

            def fake(argv, **_kw):
                calls.append(list(argv))
                if argv[:3] == ["herdr", "pane", "read"]:
                    return AUTH_PROMPT
                return ""

            with mock.patch.object(dm, "run_herdr", side_effect=fake):
                with self.assertRaises(dm.DispatchError) as ctx:
                    dm.deliver_claude(_outcome(root), "n-1", "wX:p2",
                                      root, None, None)
            self.assertIn("交互/认证提示阻塞", str(ctx.exception))
            self.assertFalse(
                [c for c in calls if c[:3] == ["herdr", "agent", "start"]],
                f"交互提示时不得注入 agent start：{calls}")

    def test_deliver_claude_auto_declines_oh_my_zsh_then_starts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _role_root(tmp)
            reads = [OH_ZSH_UPDATE, OH_ZSH_READY]
            calls: list[list[str]] = []

            def fake(argv, **_kw):
                calls.append(list(argv))
                if argv[:3] == ["herdr", "pane", "read"]:
                    return reads.pop(0) if reads else OH_ZSH_READY
                return ""

            with mock.patch.object(dm, "run_herdr", side_effect=fake):
                dm.deliver_claude(_outcome(root), "n-1", "wX:p2",
                                  root, None, None)
            starts = [c for c in calls if c[:3] == ["herdr", "agent", "start"]]
            self.assertEqual(1, len(starts))
            sends = [c for c in calls if c[:3] == ["herdr", "pane", "send-text"]]
            self.assertEqual(["herdr", "pane", "send-text", "wX:p2", "n"], sends[0])

    def test_start_timeout_error_includes_pane_output_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _role_root(tmp)
            err = ('herdr 命令失败（rc=1）：herdr agent start n-1 --kind claude\n'
                   '{"error":{"code":"timeout","message":"timed out waiting for '
                   'agent startup"},"id":"cli:agent:start"}')

            def fake(argv, **_kw):
                if argv[:3] == ["herdr", "pane", "read"]:
                    return BASH_READY
                if argv[:3] == ["herdr", "agent", "start"]:
                    raise dm.DispatchError(err, 1)
                return ""

            with mock.patch.object(dm, "run_herdr", side_effect=fake):
                with self.assertRaises(dm.DispatchError) as ctx:
                    dm.deliver_claude(_outcome(root), "n-1", "wX:p2",
                                      root, None, None)
            msg = str(ctx.exception)
            self.assertIn("启动超时", msg)
            self.assertIn("pane 可见输出摘要", msg)
            self.assertIn("user@host", msg)
            self.assertIn("oh-my-zsh", msg)


if __name__ == "__main__":
    unittest.main()
