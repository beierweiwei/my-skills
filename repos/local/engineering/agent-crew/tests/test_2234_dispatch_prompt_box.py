#!/usr/bin/env python3
"""dispatch 三入口之一：prompt / notify 复用「聚焦且输入区空才注入」。

覆盖：
① prompt：helm/worker + 开关开 + 聚焦 + 输入区空 → 注入（带前缀、日志
   focus=focused-empty）；输入区非空/unknown → rc=2 拒绝；开关关 → 原 T37 拒绝；
   审批硬门先于检测；audit 记 inject/skip。
② notify：helm/worker + 开关开 + 聚焦 + 空 → 注入；非空 → inbox_fallback + 通知。
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from argparse import Namespace
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from crew_cli import dispatch as d  # noqa: E402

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
        (self.root / ".crew" / "runtime").mkdir(parents=True, exist_ok=True)
        self.write_config(flag=True)
        (self.root / ".crew" / "runtime" / "dispatch-agents.json").write_text(
            '{"helm-x": {"role": "helm", "runtime": "claude", "agent": "helm-x"}, '
            '"crew-worker": {"role": "builder", "runtime": "claude", '
            '"agent": "crew-worker"}}',
            encoding="utf-8")
        self.msg = self.root / "msg.md"
        self.msg.write_text("叫醒测试\n", encoding="utf-8")

    def write_config(self, flag: bool) -> None:
        (self.root / ".crew" / "orchestration.json").parent.mkdir(parents=True, exist_ok=True)
        (self.root / ".crew" / "orchestration.json").write_text(
            '{"helm": {"agentName": "helm-x"}, '
            f'"guard": {{"focusedEmptyInject": {str(flag).lower()}}}}}',
            encoding="utf-8")

    def agent_log(self) -> list[dict]:
        path = self.root / ".crew" / "runtime" / "agent-log.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def args(self, agent: str = "helm-x", *, flush: bool = False) -> Namespace:
        return Namespace(agent=agent, message_file=str(self.msg),
                         json=True, task=None, no_require_receipt=False,
                         allow_unknown_ctx=False, flush=flush)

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
        audit = stack.enter_context(mock.patch.object(d.crew_prompt_box, "audit"))
        # T235：本文件测输入框注入，不测派单判重；隔离台账判定。
        stack.enter_context(mock.patch.object(
            d, "_precheck_dispatch", return_value=None))
        stack.enter_context(mock.patch.object(
            d.crew_prompt_box, "drift_warning", return_value=None))
        run = stack.enter_context(mock.patch.object(d, "run_herdr"))
        return stack, detector, audit, run

    @staticmethod
    def prompt_calls(run) -> list[list[str]]:
        """T236：只统计实际 herdr agent prompt 投递（跨仓校验的 agent list 不算）。"""
        return [call.args[0] for call in run.call_args_list
                if call.args and isinstance(call.args[0], list)
                and call.args[0][:3] == ["herdr", "agent", "prompt"]]

    def test_prompt_focused_empty_injects_with_prefix(self):
        stack, _det, audit, run = self.patches(EMPTY)
        with stack:
            self.assertEqual(0, d.cmd_prompt(self.args(), self.root))
        self.assertEqual(1, len(self.prompt_calls(run)))
        argv = self.prompt_calls(run)[-1]
        self.assertEqual(["herdr", "agent", "prompt", "helm-x"], argv[:4])
        self.assertTrue(argv[4].startswith("[guard 叫醒]"))
        self.assertEqual("inject", audit.call_args[0][3])

    def test_prompt_focused_content_refused_rc2(self):
        stack, _det, audit, run = self.patches(CONTENT)
        with stack:
            with self.assertRaises(d.DispatchError) as ctx:
                d.cmd_prompt(self.args(), self.root)
        self.assertEqual(2, ctx.exception.code)
        self.assertIn("输入区不可注入", str(ctx.exception))
        self.assertEqual([], self.prompt_calls(run))
        self.assertEqual("skip", audit.call_args[0][3])

    def test_prompt_flag_off_keeps_t37(self):
        self.write_config(flag=False)
        stack, det, _audit, run = self.patches(EMPTY)
        with stack:
            with self.assertRaises(d.DispatchError) as ctx:
                d.cmd_prompt(self.args(), self.root)
        self.assertEqual(2, ctx.exception.code)
        self.assertIn("聚焦", str(ctx.exception))
        det.assert_not_called()
        self.assertEqual([], self.prompt_calls(run))

    def test_prompt_approval_gate_precedes_detector(self):
        stack, det, _audit, run = self.patches(EMPTY, pending=APPROVAL)
        with stack:
            with self.assertRaises(d.DispatchError) as ctx:
                d.cmd_prompt(self.args(), self.root)
        self.assertEqual(2, ctx.exception.code)
        self.assertIn("审批", str(ctx.exception))
        det.assert_not_called()
        self.assertEqual([], self.prompt_calls(run))

    def test_prompt_worker_focused_empty_injects_with_prefix(self):
        """T132：worker 目标同样放行（不再限 helm）。"""
        stack, _det, audit, run = self.patches(EMPTY)
        with stack:
            self.assertEqual(0, d.cmd_prompt(
                self.args("crew-worker"), self.root))
        self.assertEqual(1, len(self.prompt_calls(run)))
        argv = self.prompt_calls(run)[-1]
        self.assertEqual(["herdr", "agent", "prompt", "crew-worker"], argv[:4])
        self.assertTrue(argv[4].startswith("[guard 叫醒]"))
        self.assertEqual("inject", audit.call_args[0][3])
        self.assertEqual("dispatch", audit.call_args[0][4]["entry"])
        self.assertEqual("builder", audit.call_args[0][4]["role"])

    def test_prompt_worker_content_refused_rc2(self):
        """T132：worker 有内容同样拒绝，不覆盖用户草稿。"""
        stack, _det, audit, run = self.patches(CONTENT)
        with stack:
            with self.assertRaises(d.DispatchError) as ctx:
                d.cmd_prompt(self.args("crew-worker"), self.root)
        self.assertEqual(2, ctx.exception.code)
        self.assertIn("输入区不可注入", str(ctx.exception))
        self.assertEqual([], self.prompt_calls(run))
        self.assertEqual("skip", audit.call_args[0][3])
        row = self.agent_log()[-1]
        self.assertEqual("refused", row["result"])
        self.assertEqual("skip", row["promptBox"]["action"])

    def test_prompt_worker_unknown_refused_rc2(self):
        """T132：unknown 仍 fail-safe 拒绝。"""
        unknown = {"verdict": "unknown", "reason": "state_working",
                   "samples": 1, "evidence": {}}
        stack, _det, audit, run = self.patches(unknown)
        with stack:
            with self.assertRaises(d.DispatchError) as ctx:
                d.cmd_prompt(self.args("crew-worker"), self.root)
        self.assertEqual(2, ctx.exception.code)
        self.assertIn("state_working", str(ctx.exception))
        self.assertEqual([], self.prompt_calls(run))
        self.assertEqual("skip", audit.call_args[0][3])
        row = self.agent_log()[-1]
        self.assertEqual("refused", row["result"])
        self.assertEqual("skip", row["promptBox"]["action"])

    def test_prompt_worker_approval_gate_precedes_detector(self):
        """T132：worker 目标的审批硬门同样先于检测。"""
        stack, det, _audit, run = self.patches(EMPTY, pending=APPROVAL)
        with stack:
            with self.assertRaises(d.DispatchError) as ctx:
                d.cmd_prompt(self.args("crew-worker"), self.root)
        self.assertEqual(2, ctx.exception.code)
        self.assertIn("审批", str(ctx.exception))
        det.assert_not_called()
        self.assertEqual([], self.prompt_calls(run))

    def test_prompt_worker_flag_off_keeps_t37(self):
        """T132：开关关闭时 worker 聚焦行为不变（T37 拒绝）。"""
        self.write_config(flag=False)
        stack, det, _audit, run = self.patches(EMPTY)
        with stack:
            with self.assertRaises(d.DispatchError) as ctx:
                d.cmd_prompt(self.args("crew-worker"), self.root)
        self.assertEqual(2, ctx.exception.code)
        self.assertIn("聚焦", str(ctx.exception))
        det.assert_not_called()
        self.assertEqual([], self.prompt_calls(run))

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
        self.assertEqual(1, len(self.prompt_calls(run)))
        self.assertTrue(self.prompt_calls(run)[-1][4].startswith("[guard 叫醒]"))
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
        self.assertEqual("content", skipped)
        self.assertTrue(notified)
        self.assertEqual([], self.prompt_calls(run))
        notify.assert_called_once()

    def test_flush_focused_empty_injects_with_prefix(self):
        """T132/P2-1：队列重投（flush）同样走聚焦空输入判定并加前缀。"""
        d.enqueue_prompt(self.root, "crew-worker", "排队消息\n", False, None)
        path = d.prompt_queue_path(self.root, "crew-worker")
        stack, _det, audit, run = self.patches(EMPTY)
        with stack:
            self.assertEqual(0, d.cmd_prompt(
                self.args("crew-worker", flush=True), self.root))
        self.assertEqual(1, len(self.prompt_calls(run)))
        argv = self.prompt_calls(run)[-1]
        self.assertEqual(["herdr", "agent", "prompt", "crew-worker"], argv[:4])
        self.assertTrue(argv[4].startswith("[guard 叫醒]"))
        self.assertEqual("inject", audit.call_args[0][3])
        self.assertFalse(path.exists())

    def test_flush_content_refused_keeps_queue(self):
        """T132/P2-1：队列重投遇有内容 → rc=2 且消息并回队列不丢。"""
        d.enqueue_prompt(self.root, "crew-worker", "排队消息\n", False, None)
        path = d.prompt_queue_path(self.root, "crew-worker")
        stack, _det, audit, run = self.patches(CONTENT)
        with stack:
            with self.assertRaises(d.DispatchError) as ctx:
                d.cmd_prompt(self.args("crew-worker", flush=True), self.root)
        self.assertEqual(2, ctx.exception.code)
        self.assertEqual([], self.prompt_calls(run))
        self.assertEqual("skip", audit.call_args[0][3])
        self.assertEqual(1, len(d.load_prompt_queue(path)))

    def test_flush_flag_off_keeps_t37_and_queue(self):
        """T132/P2-1：开关关闭时队列重投保持 T37 拒绝且消息不丢。"""
        self.write_config(flag=False)
        d.enqueue_prompt(self.root, "crew-worker", "排队消息\n", False, None)
        path = d.prompt_queue_path(self.root, "crew-worker")
        stack, det, _audit, run = self.patches(EMPTY)
        with stack:
            with self.assertRaises(d.DispatchError) as ctx:
                d.cmd_prompt(self.args("crew-worker", flush=True), self.root)
        self.assertEqual(2, ctx.exception.code)
        self.assertIn("聚焦", str(ctx.exception))
        det.assert_not_called()
        self.assertEqual([], self.prompt_calls(run))
        self.assertEqual(1, len(d.load_prompt_queue(path)))

    def test_notify_worker_focused_empty_injects(self):
        """T132：notify 对 worker 同样使用聚焦空输入判定。"""
        with mock.patch.object(d, "pane_focus_state",
                               return_value=(True, "", True)), \
                mock.patch.object(d, "pending_approval_for", return_value=[]), \
                mock.patch.object(d.crew_prompt_box, "focused_empty_inject",
                                  return_value=EMPTY), \
                mock.patch.object(d.crew_prompt_box, "audit") as audit, \
                mock.patch.object(d.crew_prompt_box, "drift_warning",
                                  return_value=None), \
                mock.patch.object(d, "run_herdr") as run, \
                mock.patch.object(d, "herdr_notify") as notify:
            channel, skipped, _reason, notified, _skip = d._notify_deliver(
                "crew-worker", {"name": "crew-worker", "agent_status": "idle"},
                [{"name": "crew-worker", "agent_status": "idle"}],
                "通知正文", "", root=self.root)
        self.assertEqual("herdr", channel)
        self.assertIsNone(skipped)
        self.assertEqual(1, len(self.prompt_calls(run)))
        self.assertTrue(self.prompt_calls(run)[-1][4].startswith("[guard 叫醒]"))
        notify.assert_not_called()
        self.assertEqual("inject", audit.call_args[0][3])
        self.assertEqual("dispatch", audit.call_args[0][4]["entry"])
        self.assertEqual("builder", audit.call_args[0][4]["role"])

    def test_notify_worker_content_falls_back(self):
        """T132：worker 输入区有内容 → inbox_fallback + 通知；audit=skip。"""
        with mock.patch.object(d, "pane_focus_state",
                               return_value=(True, "", True)), \
                mock.patch.object(d, "pending_approval_for", return_value=[]), \
                mock.patch.object(d.crew_prompt_box, "focused_empty_inject",
                                  return_value=CONTENT), \
                mock.patch.object(d.crew_prompt_box, "audit") as audit, \
                mock.patch.object(d.crew_prompt_box, "drift_warning",
                                  return_value=None), \
                mock.patch.object(d, "run_herdr") as run, \
                mock.patch.object(d, "herdr_notify",
                                  return_value=True) as notify:
            channel, skipped, _reason, notified, _skip = d._notify_deliver(
                "crew-worker", {"name": "crew-worker", "agent_status": "idle"},
                [{"name": "crew-worker", "agent_status": "idle"}],
                "通知正文", "", root=self.root)
        self.assertEqual("inbox_fallback", channel)
        self.assertEqual("content", skipped)
        self.assertTrue(notified)
        self.assertEqual([], self.prompt_calls(run))
        notify.assert_called_once()
        self.assertIn("preview_non_empty", notify.call_args[0][1])
        self.assertEqual("skip", audit.call_args[0][3])

    def test_notify_worker_approval_skips_detector(self):
        """T132：worker 有未闭合审批 → 不检测、不注入。"""
        with mock.patch.object(d, "pane_focus_state",
                               return_value=(True, "", True)), \
                mock.patch.object(
                    d, "pending_approval_for", return_value=APPROVAL), \
                mock.patch.object(d.crew_prompt_box, "focused_empty_inject") as det, \
                mock.patch.object(d.crew_prompt_box, "audit") as audit, \
                mock.patch.object(d, "run_herdr") as run, \
                mock.patch.object(d, "herdr_notify",
                                  return_value=True) as notify:
            channel, skipped, _reason, notified, _skip = d._notify_deliver(
                "crew-worker", {"name": "crew-worker", "agent_status": "idle"},
                [{"name": "crew-worker", "agent_status": "idle"}],
                "通知正文", "", root=self.root)
        self.assertEqual("inbox_fallback", channel)
        self.assertEqual("approval", skipped)
        self.assertTrue(notified)
        self.assertIn("未闭合审批", notify.call_args[0][1])
        det.assert_not_called()
        audit.assert_not_called()
        self.assertEqual([], self.prompt_calls(run))


    def test_notify_focused_empty_disabled_falls_back_to_inbox(self):
        # P1-1：focusedEmptyInject=false 时聚焦目标保守落 inbox。
        with mock.patch.object(d, "pane_focus_state",
                               return_value=(True, "", True)), \
                mock.patch.object(d, "pending_approval_for", return_value=[]), \
                mock.patch.object(d.crew_prompt_box, "focused_empty_enabled",
                                  return_value=False), \
                mock.patch.object(d.crew_prompt_box, "audit"), \
                mock.patch.object(d, "run_herdr") as run, \
                mock.patch.object(d, "herdr_notify",
                                  return_value=True) as notify:
            channel, _skipped, _reason, _notified, _skip = d._notify_deliver(
                "helm-x", {"name": "helm-x", "agent_status": "idle"},
                [{"name": "helm-x", "agent_status": "idle"}],
                "通知正文", "", root=self.root)
        self.assertIn("inbox", channel)
        self.assertEqual([], self.prompt_calls(run))
        notify.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
