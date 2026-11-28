#!/usr/bin/env python3
"""dispatch 三入口之一：prompt / notify 复用「聚焦且输入区空才注入」。

覆盖：
① prompt：helm + 开关开 + 聚焦 + 输入区空 → 注入（带前缀、日志 focus=focused-empty）；
   输入区非空 → rc=2 拒绝；开关关 → 原 T37 拒绝；审批硬门先于检测。
② notify：helm + 开关开 + 聚焦 + 空 → 注入；非空 → inbox_fallback + 通知。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from argparse import Namespace
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import dispatch as d  # noqa: E402

EMPTY = {"verdict": "empty", "reason": "empty_input", "samples": 2,
         "evidence": {"manifest_version": "2026.10.11.1", "state": "idle",
                      "matched_rule": "live_prompt_box", "region_bytes": 4,
                      "preview": "❯"}}
CONTENT = {"verdict": "content", "reason": "preview_non_empty", "samples": 1,
           "evidence": {"manifest_version": "2026.10.11.1", "state": "idle",
                        "matched_rule": "live_prompt_box", "region_bytes": 40,
                        "preview": "❯ 草稿"}}
APPROVAL = [{"agent": "helm-x", "call_id": "call_1", "tool": "Bash",
             "age_seconds": 60}]


class PromptBoxDispatchTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".planning").mkdir()
        (self.root / ".crew").mkdir()
        self.write_config(flag=True)
        (self.root / ".crew" / "dispatch-agents.json").write_text(
            '{"helm-x": {"role": "helm", "runtime": "claude", "agent": "helm-x"}}',
            encoding="utf-8")
        self.msg = self.root / "msg.md"
        self.msg.write_text("叫醒测试\n", encoding="utf-8")

    def write_config(self, flag: bool) -> None:
        (self.root / ".planning" / "orchestration.json").write_text(
            '{"helm": {"agentName": "helm-x"}, '
            f'"guard": {{"focusedEmptyInject": {str(flag).lower()}}}}}',
            encoding="utf-8")

    def args(self) -> Namespace:
        return Namespace(agent="helm-x", message_file=str(self.msg),
                         json=True, task=None, no_require_receipt=False,
                         allow_unknown_ctx=False)

    def patches(self, verdict, *, pending=None):
        stack = ExitStack()
        stack.enter_context(mock.patch.object(
            d, "pane_focus_state", return_value=(True, "", True)))
        stack.enter_context(mock.patch.object(
            d, "check_worker_ctx", return_value=(0.1, "ctx")))
        stack.enter_context(mock.patch.object(
            d, "pending_approval_for", return_value=(pending or [])))
        detector = stack.enter_context(mock.patch.object(
            d.crew_prompt_box, "focused_empty_inject", return_value=verdict))
        stack.enter_context(mock.patch.object(d.crew_prompt_box, "audit"))
        stack.enter_context(mock.patch.object(
            d.crew_prompt_box, "drift_warning", return_value=None))
        run = stack.enter_context(mock.patch.object(d, "run_herdr"))
        return stack, detector, run

    def test_prompt_focused_empty_injects_with_prefix(self):
        stack, _det, run = self.patches(EMPTY)
        with stack:
            self.assertEqual(0, d.cmd_prompt(self.args(), self.root))
        run.assert_called_once()
        argv = run.call_args[0][0]
        self.assertEqual(["herdr", "agent", "prompt", "helm-x"], argv[:4])
        self.assertTrue(argv[4].startswith("[guard 叫醒]"))

    def test_prompt_focused_content_refused_rc2(self):
        stack, _det, run = self.patches(CONTENT)
        with stack:
            with self.assertRaises(d.DispatchError) as ctx:
                d.cmd_prompt(self.args(), self.root)
        self.assertEqual(2, ctx.exception.code)
        self.assertIn("输入区不可注入", str(ctx.exception))
        run.assert_not_called()

    def test_prompt_flag_off_keeps_t37(self):
        self.write_config(flag=False)
        stack, det, run = self.patches(EMPTY)
        with stack:
            with self.assertRaises(d.DispatchError) as ctx:
                d.cmd_prompt(self.args(), self.root)
        self.assertEqual(2, ctx.exception.code)
        self.assertIn("聚焦", str(ctx.exception))
        det.assert_not_called()
        run.assert_not_called()

    def test_prompt_approval_gate_precedes_detector(self):
        stack, det, run = self.patches(EMPTY, pending=APPROVAL)
        with stack:
            with self.assertRaises(d.DispatchError) as ctx:
                d.cmd_prompt(self.args(), self.root)
        self.assertEqual(2, ctx.exception.code)
        self.assertIn("审批", str(ctx.exception))
        det.assert_not_called()
        run.assert_not_called()

    def test_notify_focused_empty_injects(self):
        with mock.patch.object(d, "pane_focus_state",
                               return_value=(True, "", True)), \
                mock.patch.object(d, "pending_approval_for", return_value=[]), \
                mock.patch.object(d.crew_prompt_box, "focused_empty_inject",
                                  return_value=EMPTY), \
                mock.patch.object(d.crew_prompt_box, "audit"), \
                mock.patch.object(d.crew_prompt_box, "drift_warning",
                                  return_value=None), \
                mock.patch.object(d, "run_herdr") as run, \
                mock.patch.object(d, "herdr_notify") as notify:
            channel, skipped, _reason, notified, _skip = d._notify_deliver(
                "helm-x", {"name": "helm-x", "agent_status": "idle"},
                [{"name": "helm-x", "agent_status": "idle"}],
                "通知正文", "", root=self.root)
        self.assertEqual("herdr", channel)
        self.assertIsNone(skipped)
        run.assert_called_once()
        self.assertTrue(run.call_args[0][0][4].startswith("[guard 叫醒]"))
        notify.assert_not_called()

    def test_notify_focused_content_falls_back(self):
        with mock.patch.object(d, "pane_focus_state",
                               return_value=(True, "", True)), \
                mock.patch.object(d, "pending_approval_for", return_value=[]), \
                mock.patch.object(d.crew_prompt_box, "focused_empty_inject",
                                  return_value=CONTENT), \
                mock.patch.object(d.crew_prompt_box, "audit"), \
                mock.patch.object(d.crew_prompt_box, "drift_warning",
                                  return_value=None), \
                mock.patch.object(d, "run_herdr") as run, \
                mock.patch.object(d, "herdr_notify",
                                  return_value=True) as notify:
            channel, skipped, _reason, notified, _skip = d._notify_deliver(
                "helm-x", {"name": "helm-x", "agent_status": "idle"},
                [{"name": "helm-x", "agent_status": "idle"}],
                "通知正文", "", root=self.root)
        self.assertEqual("inbox_fallback", channel)
        self.assertEqual("focused", skipped)
        self.assertTrue(notified)
        run.assert_not_called()
        notify.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
