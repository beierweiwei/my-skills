#!/usr/bin/env python3
"""T197/FB-129：首报窗口误判与 flush 去重误拦的回归夹具。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from argparse import Namespace
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from crew_cli import dispatch as d  # noqa: E402


def iso(seconds_ago: float = 0) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


class PromptFlushT197Test(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".planning").mkdir()
        self.crew = self.root / ".crew" / "runtime"
        self.crew.mkdir(parents=True, exist_ok=True)
        (self.crew / "dispatch-agents.json").write_text(json.dumps({
            "w-1": {"role": "builder", "runtime": "claude", "agent": "w-1"},
        }), encoding="utf-8")
        self.msg = self.root / "msg.md"
        self.msg.write_text("T197 工单正文\n", encoding="utf-8")

    def args(self, *, flush: bool = False, force: bool = False) -> Namespace:
        return Namespace(agent="w-1", message_file=str(self.msg), json=False,
                         task="T197", no_require_receipt=False,
                         allow_unknown_ctx=False, flush=flush, force=force)

    def log(self, row: dict) -> None:
        with (self.crew / "agent-log.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def write_queue(self, message: str = "T197 工单正文\n") -> Path:
        path = self.crew / "prompt-queue" / "w-1.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "agent": "w-1",
            "messages": [{"message": message, "receipt_required": True,
                          "task": "T197", "ts": iso(120)}],
        }, ensure_ascii=False), encoding="utf-8")
        return path

    def patches(self):
        stack = ExitStack()
        stack.enter_context(mock.patch.object(
            d, "pane_focus_state", return_value=(False, "", True)))
        stack.enter_context(mock.patch.object(
            d, "check_worker_ctx", return_value=(0.1, "ctx 10%")))
        stack.enter_context(mock.patch.object(
            d, "pending_approval_for", return_value=[]))
        run = stack.enter_context(mock.patch.object(d, "run_herdr"))
        self.addCleanup(stack.close)
        return run

    @staticmethod
    def prompt_calls(run) -> int:
        """实际 herdr agent prompt 投递次数（T236：agent list 校验不计入）。"""
        return sum(
            1 for call in run.call_args_list
            if call.args and isinstance(call.args[0], list)
            and call.args[0][:3] == ["herdr", "agent", "prompt"])

    def log_rows(self) -> list[dict]:
        return [json.loads(line) for line in
                (self.crew / "agent-log.jsonl").read_text(encoding="utf-8")
                .splitlines() if line.strip()]

    def test_late_start_row_does_not_hide_first_report(self):
        self.log({"ts": iso(120), "action": "start", "agent": "w-1",
                  "role": "builder", "runtime": "claude"})
        self.log({"ts": iso(120), "action": "prompt", "agent": "w-1",
                  "kind": "first-report", "result": "ok"})
        self.log({"ts": iso(120), "action": "start", "agent": "w-1",
                  "role": "builder", "runtime": "claude", "baseRef": "x"})
        self.assertFalse(d._prompt_is_first_report_pending(
            self.root, "w-1", {"role": "builder"}))
        run = self.patches()
        with mock.patch.object(d, "_precheck_dispatch", return_value=None):
            self.assertEqual(0, d.cmd_prompt(self.args(), self.root))
        # T236：prompt 三处跨仓校验会 live 读 agent list；投递仍只有一次。
        self.assertEqual(1, self.prompt_calls(run))
        self.assertFalse((self.crew / "prompt-queue/w-1.json").exists())

    def test_flush_delivers_after_first_report_despite_start_message_log(self):
        message = "T197 工单正文\n"
        self.write_queue(message)
        self.log({"ts": iso(120), "action": "start", "agent": "w-1",
                  "role": "builder", "runtime": "claude"})
        self.log({"ts": iso(120), "action": "prompt", "agent": "w-1",
                  "task": "T197", "delivery": "queued", "source": "start-message",
                  "message_digest": d.message_digest(message),
                  "result": "queued"})
        self.log({"ts": iso(60), "action": "prompt", "agent": "w-1",
                  "kind": "first-report", "result": "ok"})
        self.log({"ts": iso(10), "action": "start", "agent": "w-1",
                  "role": "builder", "runtime": "claude", "baseRef": "x"})
        run = self.patches()
        self.assertEqual(0, d.cmd_prompt(self.args(flush=True), self.root))
        self.assertEqual(1, self.prompt_calls(run))
        self.assertFalse((self.crew / "prompt-queue/w-1.json").exists())
        self.assertFalse([row for row in self.log_rows()
                          if row.get("result") == "dedupe-skip"])

    def test_flush_delivers_only_once(self):
        self.write_queue()
        self.log({"ts": iso(120), "action": "start", "agent": "w-1",
                  "role": "builder", "runtime": "claude"})
        self.log({"ts": iso(60), "action": "prompt", "agent": "w-1",
                  "kind": "first-report", "result": "ok"})
        run = self.patches()
        self.assertEqual(0, d.cmd_prompt(self.args(flush=True), self.root))
        self.assertEqual(0, d.cmd_prompt(self.args(flush=True), self.root))
        self.assertEqual(1, self.prompt_calls(run))

    def test_empty_or_corrupt_log_falls_back_to_direct(self):
        (self.crew / "agent-log.jsonl").write_text(
            "{not-json}\n", encoding="utf-8")
        self.assertFalse(d._prompt_is_first_report_pending(
            self.root, "w-1", {"role": "builder"}))
        run = self.patches()
        with mock.patch.object(d, "_precheck_dispatch", return_value=None):
            self.assertEqual(0, d.cmd_prompt(self.args(), self.root))
        self.assertEqual(1, self.prompt_calls(run))


if __name__ == "__main__":
    unittest.main(verbosity=2)
