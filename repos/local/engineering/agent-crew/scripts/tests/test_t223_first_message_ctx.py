#!/usr/bin/env python3
"""T223：新工位首单 ctx 引导死锁（CASE FB-032/T42）回归。

覆盖：
① `start --message-file` 首单落盘 source=start-message；
② ctx 未知 + 首单 flush → bootstrap 自动投递；
③ ctx 未知 + 非首单 → fail-closed，全拒不假成功；
④ ctx 有数值 → 首单仍走正常阈值门；
⑤ 排队过期降级 → 主动通知 sender（inbox + agent-log）。
"""

from __future__ import annotations

import argparse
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
import dispatch as d  # noqa: E402


def iso(seconds_ago: float = 0) -> str:
    ts = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


class T223Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".planning").mkdir()
        self.crew = self.root / ".crew"
        self.crew.mkdir()
        (self.crew / "dispatch-agents.json").write_text(
            json.dumps({"w-1": {"role": "builder", "runtime": "claude",
                                "agent": "w-1"}}), encoding="utf-8")
        self.msg = self.root / "msg.md"
        self.msg.write_text("T223 工单正文\n", encoding="utf-8")

    # ---------- 夹具 ----------

    def args(self, *, flush: bool = True) -> Namespace:
        return Namespace(agent="w-1", message_file=str(self.msg), json=False,
                         task="T223", no_require_receipt=False,
                         allow_unknown_ctx=False, flush=flush, force=False)

    def queue_file(self) -> Path:
        return self.crew / "prompt-queue" / "w-1.json"

    def write_queue(self, messages: list[tuple[str, float]],
                    source: str | None = "start-message") -> Path:
        path = self.queue_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = []
        for text, seconds_ago in messages:
            item = {"message": text, "receipt_required": True,
                    "task": "T223", "ts": iso(seconds_ago)}
            if source is not None:
                item["source"] = source
            rows.append(item)
        path.write_text(json.dumps({"agent": "w-1", "messages": rows},
                                   ensure_ascii=False), encoding="utf-8")
        return path

    def patches(self):
        stack = ExitStack()
        stack.enter_context(mock.patch.object(
            d, "pane_focus_state", return_value=(False, "", True)))
        stack.enter_context(mock.patch.object(
            d, "pending_approval_for", return_value=[]))
        stack.enter_context(mock.patch.object(d, "run_herdr"))
        deliver = stack.enter_context(mock.patch.object(d, "_prompt_deliver"))
        return stack, deliver

    def unknown_ctx(self, stack: ExitStack):
        stack.enter_context(mock.patch.object(
            d, "worker_ctx_ratio",
            return_value=(None, "pane wX:p1 ctx 解析失败")))

    def log_rows(self) -> list[dict]:
        path = self.crew / "agent-log.jsonl"
        if not path.is_file():
            return []
        return [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]

    # ---------- ① start 首单落 source ----------

    def test_start_message_enqueue_marks_source(self):
        path = d.enqueue_prompt(
            self.root, "w-1", "首单正文\n", False, "T223",
            source="start-message")
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual("start-message", payload["messages"][0]["source"])

    def test_cmd_start_passes_start_message_source(self):
        outcome = object()
        args = argparse.Namespace(
            role="builder", runtime="claude", pane="wX:p1", name="w-1",
            instance=None, permission_mode=None, model="", json=True,
            message_file=str(self.msg), task="T223")
        patches = {
            "_start_reject_lifecycle_args": mock.Mock(return_value=None),
            "_start_load_config": mock.Mock(return_value=({}, None)),
            "_start_capacity_guard": mock.Mock(return_value=({}, None)),
            "_start_compose_and_role_check": mock.Mock(
                return_value=(outcome, "claude", None)),
            "_start_resolve_target": mock.Mock(
                return_value=("default", "config", "w-1")),
            "_start_first_message": mock.Mock(
                return_value=("首单正文\n", False)),
            "_precheck_taskstate": mock.Mock(return_value=None),
            "_start_helm_tab_gate": mock.Mock(return_value=None),
            "_start_sync_role_for_station": mock.Mock(return_value={}),
            "crew_dir": mock.Mock(return_value=self.crew),
            "run_id": mock.Mock(return_value="rid"),
            "resolve_model_from_config": mock.Mock(return_value=("m", "default")),
            "_start_deliver": mock.Mock(return_value={"delivery": "composed-agent"}),
            "_start_save_registry": mock.Mock(return_value=None),
            "enqueue_prompt": mock.Mock(return_value=self.queue_file()),
            "append_log": mock.Mock(return_value=None),
            "_helm_tab_after": mock.Mock(return_value=None),
            "_start_log_row": mock.Mock(return_value={}),
            "_start_verify_cwd": mock.Mock(return_value=None),
            "_start_print_result": mock.Mock(return_value=None),
        }
        with mock.patch.multiple(d, **patches), \
                mock.patch("sys.stderr", new_callable=mock.MagicMock()):
            code = d.cmd_start(args, self.root)
        self.assertEqual(0, code)
        kwargs = patches["enqueue_prompt"].call_args.kwargs
        self.assertEqual("start-message", kwargs["source"])

    # ---------- ② 首单 ctx 未知 bootstrap ----------

    def test_first_message_bootstraps_unknown_ctx(self):
        self.write_queue([("首单正文\n", 0)], source="start-message")
        stack, deliver = self.patches()
        self.unknown_ctx(stack)
        with stack:
            code = d.cmd_prompt(self.args(), self.root)
        self.assertEqual(0, code)
        deliver.assert_called_once()
        ctx_note = deliver.call_args.args[2]
        self.assertIn("bootstrap 自动放行", ctx_note)
        self.assertFalse(self.queue_file().exists(), "首单投递后队列应清空")

    # ---------- ③ 非首单 ctx 未知仍拒绝 + 全拒显式失败 ----------

    def test_non_first_message_unknown_ctx_fails_closed(self):
        self.write_queue([("普通派单\n", 0)], source=None)
        stack, deliver = self.patches()
        self.unknown_ctx(stack)
        with stack:
            with self.assertRaises(d.DispatchError) as ctx:
                d.cmd_prompt(self.args(), self.root)
        self.assertEqual(1, ctx.exception.code)
        self.assertIn("needs_allow_unknown_ctx", str(ctx.exception))
        deliver.assert_not_called()
        self.assertTrue(self.queue_file().exists(), "被拒消息必须保留排队")

    def test_all_rejected_flush_is_nonzero(self):
        self.write_queue([("A\n", 0), ("B\n", 0)], source="enqueue")
        stack, deliver = self.patches()
        self.unknown_ctx(stack)
        with stack:
            with self.assertRaises(d.DispatchError) as ctx:
                d.cmd_prompt(self.args(), self.root)
        self.assertNotEqual(0, ctx.exception.code)
        self.assertIn("均被 ctx 门拒绝", str(ctx.exception))
        deliver.assert_not_called()

    # ---------- ④ ctx 有数值时正常门禁不变 ----------

    def test_first_message_with_ctx_value_still_hits_threshold(self):
        self.write_queue([("首单正文\n", 0)], source="start-message")
        stack, deliver = self.patches()
        stack.enter_context(mock.patch.object(
            d, "worker_ctx_ratio", return_value=(0.5, "ctx 50%")))
        with stack:
            with self.assertRaises(d.DispatchError) as ctx:
                d.cmd_prompt(self.args(), self.root)
        self.assertEqual(1, ctx.exception.code)
        self.assertIn(">40%", str(ctx.exception))
        self.assertNotIn("needs_allow_unknown_ctx", str(ctx.exception))
        deliver.assert_not_called()

    # ---------- ⑤ 过期降级主动通知 ----------

    def test_stale_queue_notifies_sender(self):
        self.write_queue(
            [("旧单\n", d.PROMPT_QUEUE_MAX_AGE_SECONDS + 60)],
            source="start-message")
        stack, deliver = self.patches()
        notified = stack.enter_context(
            mock.patch.object(d, "herdr_notify", return_value=True))
        with stack:
            with self.assertRaises(d.DispatchError) as ctx:
                d.cmd_prompt(self.args(), self.root)
        self.assertEqual(2, ctx.exception.code)
        self.assertIn("已主动通知 sender", str(ctx.exception))
        inbox = sorted((self.crew / "inbox").glob("*.json"))
        self.assertEqual(1, len(inbox), "过期队列应落一条 inbox 通知")
        payload = json.loads(inbox[0].read_text(encoding="utf-8"))
        self.assertEqual("notification", payload["kind"])
        self.assertEqual("w-1", payload["target"])
        self.assertIn("已降级人工确认", payload["message"])
        notified.assert_called_once()
        rows = self.log_rows()
        self.assertTrue(any(row.get("result") == "queue-stale-notify"
                            for row in rows))
        self.assertTrue(self.queue_file().exists(), "过期队列保留给人工处理")


if __name__ == "__main__":
    unittest.main()
