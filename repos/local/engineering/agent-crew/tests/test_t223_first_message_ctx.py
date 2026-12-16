#!/usr/bin/env python3
"""T223：ctx 未知放行 + 已知仍门禁（CASE FB-032/T42，Captain 2026-12-10 口径）。

覆盖：
① `start --message-file` 首单落盘 source=start-message；
② ctx 未知（含非首单/旧项）flush → 直接放行并审计 ctx_unknown_allowed=1；
③ prompt 直投 ctx 未知 → 放行并审计；
④ 已知 ctx 40%/60% → 仍拒绝，flush 非 0 且列原因；
⑤ flush 混合（未知放行 + 已知拒）→ 非 0、已投项不重复；
⑥ 排队过期降级 → 主动通知 sender（inbox + agent-log）；
⑦ 未知不再产生 needs_allow_unknown_ctx。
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
from crew_cli import dispatch as d  # noqa: E402


def iso(seconds_ago: float = 0) -> str:
    ts = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


class T223Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".planning").mkdir()
        self.crew = self.root / ".crew" / "runtime"
        self.crew.mkdir(parents=True, exist_ok=True)
        (self.crew / "dispatch-agents.json").write_text(
            json.dumps({"w-1": {"role": "builder", "runtime": "claude",
                                "agent": "w-1", "pane": "wX:p1"}}),
            encoding="utf-8")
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
                    source: str | None = "start-message",
                    sender: str = "firstmate-x") -> Path:
        path = self.queue_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = []
        for text, seconds_ago in messages:
            item = {"message": text, "receipt_required": True,
                    "task": "T223", "ts": iso(seconds_ago),
                    "sender": sender}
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
        stack.enter_context(mock.patch.object(
            d, "_precheck_dispatch", return_value=None))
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

    def audit_rows(self) -> list[dict]:
        return [row for row in self.log_rows()
                if row.get("ctx_unknown_allowed") == 1]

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
            message_file=str(self.msg), task="T223", task_kind="feature")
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
            "_precheck_dispatch": mock.Mock(return_value=None),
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

    # ---------- ② flush：未知放行 + 审计 ----------

    def test_first_message_unknown_ctx_allowed(self):
        self.write_queue([("首单正文\n", 0)], source="start-message")
        stack, deliver = self.patches()
        self.unknown_ctx(stack)
        with stack:
            code = d.cmd_prompt(self.args(), self.root)
        self.assertEqual(0, code)
        deliver.assert_called_once()
        self.assertIn("未知放行", deliver.call_args.args[2])
        audit = self.audit_rows()
        self.assertEqual(1, len(audit))
        self.assertEqual("T223", audit[0]["task"])
        self.assertEqual("start-message", audit[0]["source"])
        self.assertEqual("wX:p1", audit[0]["pane"])
        self.assertFalse(self.queue_file().exists(), "放行后队列应清空")

    def test_non_first_message_unknown_ctx_allowed(self):
        self.write_queue([("普通派单\n", 0)], source=None)
        stack, deliver = self.patches()
        self.unknown_ctx(stack)
        with stack:
            code = d.cmd_prompt(self.args(), self.root)
        self.assertEqual(0, code)
        deliver.assert_called_once()
        audit = self.audit_rows()
        self.assertEqual("enqueue", audit[0]["source"], "旧项无 source 按 enqueue 审计")
        self.assertFalse(self.queue_file().exists())

    def test_prompt_direct_unknown_ctx_allowed(self):
        stack, deliver = self.patches()
        self.unknown_ctx(stack)
        with stack:
            code = d.cmd_prompt(self.args(flush=False), self.root)
        self.assertEqual(0, code)
        deliver.assert_called_once()
        audit = self.audit_rows()
        self.assertEqual(1, len(audit))
        self.assertEqual("prompt", audit[0]["source"])
        self.assertIn("未知放行", deliver.call_args.args[2])

    # ---------- ③ 已知 ctx 仍门禁 ----------

    def test_known_ctx_40pct_rejected_nonzero(self):
        self.write_queue([("A\n", 0), ("B\n", 0)], source="start-message")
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
        self.assertEqual([], self.audit_rows(), "已知超阈不应写未知放行审计")
        self.assertTrue(self.queue_file().exists(), "被拒消息必须保留排队")

    def test_known_ctx_exactly_40pct_allowed(self):
        """P2-A：原 `>40%` 语义保留，恰 40% 放行。"""
        self.write_queue([("A\n", 0)], source="start-message")
        stack, deliver = self.patches()
        stack.enter_context(mock.patch.object(
            d, "worker_ctx_ratio", return_value=(0.4, "ctx 40%")))
        with stack:
            code = d.cmd_prompt(self.args(), self.root)
        self.assertEqual(0, code)
        deliver.assert_called_once()

    def test_known_ctx_60pct_rejected(self):
        self.write_queue([("A\n", 0)], source="start-message")
        stack, deliver = self.patches()
        stack.enter_context(mock.patch.object(
            d, "worker_ctx_ratio", return_value=(0.6, "ctx 60%")))
        with stack:
            with self.assertRaises(d.DispatchError) as ctx:
                d.cmd_prompt(self.args(), self.root)
        self.assertEqual(1, ctx.exception.code)
        self.assertIn("60%", str(ctx.exception))
        deliver.assert_not_called()

    # ---------- ④ 混合 flush：未知放行 + 已知拒 ----------

    def test_mixed_flush_unknown_allowed_known_rejected(self):
        self.write_queue([("未知项\n", 0), ("已知高 ctx\n", 0)],
                         source="start-message")
        stack, deliver = self.patches()
        stack.enter_context(mock.patch.object(
            d, "worker_ctx_ratio",
            side_effect=[(None, "pane wX:p1 ctx 解析失败"),
                         (0.5, "ctx 50%")]))
        with stack:
            with self.assertRaises(d.DispatchError) as ctx:
                d.cmd_prompt(self.args(), self.root)
        self.assertEqual(1, ctx.exception.code)
        self.assertIn("已重投 1 条", str(ctx.exception))
        self.assertIn(">40%", str(ctx.exception))
        self.assertNotIn("needs_allow_unknown_ctx", str(ctx.exception))
        deliver.assert_called_once()
        payload = json.loads(self.queue_file().read_text(encoding="utf-8"))
        self.assertEqual(["已知高 ctx\n"],
                         [item["message"] for item in payload["messages"]])
        self.assertEqual(1, len(self.audit_rows()))

    # ---------- ⑤ 过期降级主动通知（P1-A/P1-B） ----------

    def _stale_args(self) -> None:
        self.write_queue(
            [("旧单\n", d.PROMPT_QUEUE_MAX_AGE_SECONDS + 60)],
            source="start-message", sender="firstmate-x")

    def test_stale_queue_notifies_sender_not_stalled_worker(self):
        """P1-A：收件人是队列项 sender，不是滞留工位 agent。"""
        self._stale_args()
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
        self.assertEqual("firstmate-x", payload["target"],
                         "通知必须发给队列项 sender，而非滞留工位 w-1")
        self.assertIn("w-1", payload["message"])
        notified.assert_called_once()
        rows = self.log_rows()
        audit = [row for row in rows if row.get("result") == "queue-stale-notify"]
        self.assertEqual("firstmate-x", audit[0]["targets"])
        self.assertTrue(self.queue_file().exists(), "过期队列保留给人工处理")

    def test_stale_notification_is_idempotent_across_flushes(self):
        """P1-B：同一队列两次 flush 只落一条 inbox、只弹一次 Herdr。"""
        self._stale_args()
        stack, deliver = self.patches()
        notified = stack.enter_context(
            mock.patch.object(d, "herdr_notify", return_value=True))
        with stack:
            for _ in range(2):
                with self.assertRaises(d.DispatchError):
                    d.cmd_prompt(self.args(), self.root)
        inbox = sorted((self.crew / "inbox").glob("*.json"))
        self.assertEqual(1, len(inbox), "两次 flush 必须幂等去重")
        notified.assert_called_once()
        payload = json.loads(inbox[0].read_text(encoding="utf-8"))
        self.assertNotIn("最旧 3660s", payload["notification_id"],
                         "id 不能含 aging 秒数")
        audit = [row for row in self.log_rows()
                 if row.get("result") == "queue-stale-notify"]
        self.assertEqual(["firstmate-x:written", "firstmate-x:dedup"],
                         [row["inbox"] for row in audit])

    # ---------- ⑥ herdr agent list 不可用：环境错误 ----------

    def test_agent_list_unavailable_is_env_error(self):
        """P2-B：agent list 不可用是环境错误 rc=3，不按未知放行、不记 refused-ctx。"""
        self.write_queue([("普通派单\n", 0)], source="enqueue")
        stack, deliver = self.patches()
        stack.enter_context(mock.patch.object(
            d, "herdr_agents",
            side_effect=d.DispatchError("herdr agent list boom", 3)))
        with stack:
            with self.assertRaises(d.DispatchError) as ctx:
                d.cmd_prompt(self.args(), self.root)
        self.assertEqual(3, ctx.exception.code)
        self.assertIn("环境错误", str(ctx.exception))
        self.assertEqual([], self.audit_rows(), "环境错误不是 ctx 未知放行")
        results = [row.get("result") for row in self.log_rows()]
        self.assertIn("ctx-env-error", results)
        self.assertNotIn("refused-ctx", results)
        deliver.assert_not_called()


if __name__ == "__main__":
    unittest.main()
