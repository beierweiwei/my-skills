#!/usr/bin/env python3
"""2.2.28 FB-057② / 需求9 D1：派单 prompt 默认不追加回执与读取预算。

2.2.103 起：派单 prompt 默认只带工单正文与 claim 提示；回执行与读取预算
仅在显式 `--require-receipt` / `--with-read-budget` 时追加（≤60B / ≤300B）。
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

SKILL_DIR = Path(__file__).resolve().parent.parent
DISPATCH = SKILL_DIR / "scripts" / "dispatch.py"
_spec = _support.spec_from_file_location("dispatch_fb057b", DISPATCH)
dispatch_mod = importlib.util.module_from_spec(_spec)
sys.modules["dispatch_fb057b"] = dispatch_mod
_spec.loader.exec_module(dispatch_mod)


class Fb057bPromptReceiptLineTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        self.root.mkdir()
        registry = dispatch_mod.registry_path(self.root)
        registry.parent.mkdir(parents=True, exist_ok=True)
        registry.write_text(json.dumps(
            {"t33-builder": {"role": "builder", "runtime": "claude"}}),
            encoding="utf-8")
        self.calls: list[list[str]] = []

    def fake_herdr(self, argv: list[str]) -> str:
        self.calls.append(list(argv))
        if argv[:3] == ["herdr", "agent", "list"]:
            return json.dumps({"result": {"agents": [
                {"name": "t33-builder", "pane_id": "wX:p2"}]}})
        if argv[:3] == ["herdr", "pane", "list"]:
            return json.dumps({"result": {"panes": [
                {"pane_id": "wX:p2", "focused": False}]}})
        if argv[:3] == ["herdr", "pane", "process-info"]:
            return json.dumps({"result": {"approvals": []}})
        if argv[:3] == ["herdr", "pane", "read"]:
            return "ctx 100k/1M（T69 ctx 门夹具）"
        return ""

    def prompt_message(self) -> str:
        prompts = [call for call in self.calls
                   if call[:3] == ["herdr", "agent", "prompt"]]
        self.assertEqual(1, len(prompts))
        return prompts[0][4]

    def agent_log(self) -> list[dict]:
        path = dispatch_mod.crew_dir(self.root) / "agent-log.jsonl"
        return [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def dispatch_main(self, *args: str) -> int:
        out = io.StringIO()
        with mock.patch.object(dispatch_mod, "_precheck_dispatch",
                return_value=None), \
                mock.patch.object(dispatch_mod, "run_herdr", side_effect=self.fake_herdr):
            with redirect_stdout(out):
                return dispatch_mod.main(["--root", str(self.root), *args])

    def _write_msg(self, text: str) -> str:
        """2.2.32/T76/B3：--message/--message-file 只收文件路径（夹具落盘）。"""
        import tempfile as _tf
        path = Path(_tf.mkstemp(suffix=".md")[1])
        path.write_text(text, encoding="utf-8")
        return str(path)

    def test_prompt_default_has_receipt_line_but_no_budget(self):
        code = self.dispatch_main(
            "prompt", "--agent", "t33-builder",
            "--message-file", self._write_msg("做 T33 切片"), "--json")
        self.assertEqual(0, code)
        message = self.prompt_message()
        self.assertEqual(
            "做 T33 切片\n" + dispatch_mod.CLAIM_LINE + "\n"
            + dispatch_mod.RECEIPT_LINE, message)
        self.assertNotIn("【读取预算】", message)
        row = self.agent_log()[-1]
        self.assertEqual("prompt", row["action"])
        self.assertTrue(row["receipt_required"])

    def test_orchestrator_roles_default_no_receipt_line(self):
        import argparse
        path = self._write_msg("接管")
        args = argparse.Namespace(
            message_file=path, message=None, require_receipt=False,
            no_require_receipt=False, compact=False,
            with_read_budget=False, no_read_budget=False)
        for role in ("helm", "firstmate"):
            with self.subTest(role=role):
                message, required = dispatch_mod._prompt_message(
                    args, {"role": role}, self.root)
                self.assertFalse(required)
                self.assertNotIn(dispatch_mod.RECEIPT_LINE, message)
                self.assertEqual("接管", message)

    def test_prompt_opt_in_receipt_line(self):
        code = self.dispatch_main(
            "prompt", "--agent", "t33-builder",
            "--message-file", self._write_msg("做 T33 切片"),
            "--require-receipt", "--json")
        self.assertEqual(0, code)
        self.assertEqual("做 T33 切片\n" + dispatch_mod.CLAIM_LINE + "\n"
                         + dispatch_mod.RECEIPT_LINE,
                         self.prompt_message())
        self.assertLessEqual(len(dispatch_mod.RECEIPT_LINE.encode("utf-8")), 60)
        self.assertTrue(self.agent_log()[-1]["receipt_required"])

    def test_prompt_opt_out_with_no_require_receipt(self):
        code = self.dispatch_main(
            "prompt", "--agent", "t33-builder",
            "--message-file", self._write_msg("纯查询"), "--no-require-receipt", "--no-read-budget", "--json")
        self.assertEqual(0, code)
        # T98：回执行可关，claim 提示仍随派单下发（写前 O1 提示）。
        self.assertEqual("纯查询\n" + dispatch_mod.CLAIM_LINE,
                         self.prompt_message())
        self.assertFalse(self.agent_log()[-1]["receipt_required"])

    def test_prompt_does_not_duplicate_receipt_line(self):
        code = self.dispatch_main(
            "prompt", "--agent", "t33-builder",
            "--message-file", self._write_msg("已含要求\n" + dispatch_mod.RECEIPT_LINE),
            "--require-receipt", "--json")
        self.assertEqual(0, code)
        self.assertEqual("已含要求\n" + dispatch_mod.CLAIM_LINE + "\n"
                         + dispatch_mod.RECEIPT_LINE,
                         self.prompt_message())

    def test_cli_help_lists_opt_in_flags(self):
        parser = dispatch_mod.build_parser()
        prompt_parser = parser._subparsers._group_actions[0].choices["prompt"]
        help_text = prompt_parser.format_help()
        for flag in ("--require-receipt", "--with-read-budget",
                     "--no-require-receipt", "--no-read-budget"):
            self.assertIn(flag, help_text)


if __name__ == "__main__":
    unittest.main()
