#!/usr/bin/env python3
"""T111（FB-082）：新工位首报吞任务 + 完成叫醒无回执处置。

覆盖：
① dispatch：新工位（start 窗口内、尚无成功 prompt）的派单先入队，
   首报后 `prompt --flush` 重投；已首报/超窗仍按原行为直投；
② guard：完成叫醒无回执时点名工位（供总舵读 pane），有回执保持计数；
   guard 对 idle 工位的排队任务自动 `prompt --flush` 重投；
③ 角色模板：七类角色 × 三栈均含「首报后必须执行已收工单 / 工单明确时
   不等待二次确认」，helm 模板含无回执读 pane 催办规则。
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from argparse import Namespace
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import template_loader
from test_crew_guard import EMPTY_PORTFOLIO, EMPTY_STREAM, GuardTestBase, cg  # noqa: E402

from crew_cli import dispatch as d  # noqa: E402
from crew_cli.core import util as cu  # noqa: E402

SKILL = Path(__file__).resolve().parent.parent
AGENTS = SKILL / "templates" / "agents"
STACKS = ("qoder", "claude", "opencode")
ROLES = ("helm", "firstmate", "builder", "planner", "reviewer", "runner", "scout")
FIRST_REPORT_RULE = "首报后必须执行已收工单"
# S3 起工人共享正文措辞为「首报后直接执行已收工单」，helm/firstmate 保留「必须」。
FIRST_REPORT_RULE_RE = re.compile(r"首报后(?:必须|直接)执行已收工单")
# T141 强化后统一措辞（工单要素已明确则直接实施，不等待二次确认）。
NO_CONFIRM_RULE = "不等待二次确认"


def iso(seconds_ago: float = 0) -> str:
    ts = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


class DispatchFirstReportQueueTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".planning").mkdir()
        self.crew = self.root / ".crew" / "runtime"
        self.crew.mkdir(parents=True, exist_ok=True)
        (self.crew / "dispatch-agents.json").write_text(
            json.dumps({"w-1": {"role": "builder", "runtime": "claude",
                                "agent": "w-1"}}), encoding="utf-8")
        self.msg = self.root / "msg.md"
        self.msg.write_text("T111 工单正文\n", encoding="utf-8")

    # ---------- 夹具 ----------

    def args(self, *, flush: bool = False) -> Namespace:
        return Namespace(agent="w-1", message_file=str(self.msg), json=False,
                         task="T111", no_require_receipt=False,
                         allow_unknown_ctx=False, flush=flush)

    def write_log(self, action: str, result: str | None = None,
                  seconds_ago: float = 0) -> None:
        row = {"ts": iso(seconds_ago), "action": action, "agent": "w-1",
               "role": "builder", "runtime": "claude"}
        if result is not None:
            row["result"] = result
        with (self.crew / "agent-log.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def queue_file(self) -> Path:
        return self.crew / "prompt-queue" / "w-1.json"

    def write_queue(self, messages: list[tuple[str, float]]) -> Path:
        path = self.queue_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "agent": "w-1",
            "messages": [
                {"message": text, "receipt_required": True,
                 "task": "T111", "ts": iso(seconds_ago)}
                for text, seconds_ago in messages
            ],
        }, ensure_ascii=False), encoding="utf-8")
        return path

    def write_inflight(self, messages: list[tuple[str, float]],
                       tag: str = "1-2") -> Path:
        base = self.queue_file()
        base.parent.mkdir(parents=True, exist_ok=True)
        path = base.with_name(f"{base.name}.inflight-{tag}")
        path.write_text(json.dumps({
            "agent": "w-1",
            "messages": [
                {"message": text, "receipt_required": True,
                 "task": "T111", "ts": iso(seconds_ago)}
                for text, seconds_ago in messages
            ],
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
        return stack, run

    @staticmethod
    def prompt_calls(run) -> list[list[str]]:
        """T236：只统计实际 herdr agent prompt 投递（跨仓校验的 agent list 不算）。"""
        return [call.args[0] for call in run.call_args_list
                if call.args and isinstance(call.args[0], list)
                and call.args[0][:3] == ["herdr", "agent", "prompt"]]

    def agent_log(self) -> list[dict]:
        path = self.crew / "agent-log.jsonl"
        return [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]

    # ---------- ① 队列 / 首报后重投 ----------

    def test_new_workstation_prompt_is_queued_not_injected(self):
        self.write_log("start")
        stack, run = self.patches()
        with stack:
            self.assertEqual(0, d.cmd_prompt(self.args(), self.root))
        self.assertEqual([], self.prompt_calls(run))
        payload = json.loads(self.queue_file().read_text(encoding="utf-8"))
        self.assertEqual(1, len(payload["messages"]))
        message = payload["messages"][0]["message"]
        self.assertIn("T111 工单正文", message)
        self.assertIn(d.RECEIPT_LINE, message)
        self.assertTrue(payload["messages"][0]["receipt_required"])
        self.assertEqual("queued", self.agent_log()[-1]["result"])

    def test_flush_injects_queued_message_after_first_report(self):
        self.write_log("start")
        stack, run = self.patches()
        with stack:
            self.assertEqual(0, d.cmd_prompt(self.args(), self.root))
            self.assertEqual(0, d.cmd_prompt(self.args(flush=True), self.root))
        self.assertEqual(1, len(self.prompt_calls(run)))
        argv = self.prompt_calls(run)[-1]
        self.assertEqual(["herdr", "agent", "prompt", "w-1"], argv[:4])
        self.assertIn("T111 工单正文", argv[4])
        self.assertFalse(self.queue_file().exists(), "重投成功后必须清空队列")
        deliveries = [row for row in self.agent_log()
                      if row.get("action") == "prompt"]
        self.assertEqual("ok", deliveries[-1]["result"])
        self.assertTrue(deliveries[-1].get("queuedFlush"))

    def test_prompt_after_successful_prompt_injects_directly(self):
        self.write_log("start", seconds_ago=30)
        self.write_log("prompt", result="ok", seconds_ago=10)
        stack, run = self.patches()
        with stack:
            self.assertEqual(0, d.cmd_prompt(self.args(), self.root))
        self.assertEqual(1, len(self.prompt_calls(run)))
        self.assertFalse(self.queue_file().exists())

    def test_prompt_outside_first_report_window_injects_directly(self):
        self.write_log("start", seconds_ago=d.FIRST_REPORT_QUEUE_SECONDS + 60)
        stack, run = self.patches()
        with stack:
            self.assertEqual(0, d.cmd_prompt(self.args(), self.root))
        self.assertEqual(1, len(self.prompt_calls(run)))
        self.assertFalse(self.queue_file().exists())

    def test_helm_is_never_queued(self):
        (self.crew / "dispatch-agents.json").write_text(
            json.dumps({"w-1": {"role": "helm", "runtime": "claude",
                                "agent": "w-1"}}), encoding="utf-8")
        self.write_log("start")
        stack, run = self.patches()
        with stack:
            self.assertEqual(0, d.cmd_prompt(self.args(), self.root))
        self.assertEqual(1, len(self.prompt_calls(run)))
        self.assertFalse(self.queue_file().exists())

    def test_repeated_prompt_does_not_duplicate_queue(self):
        self.write_log("start")
        stack, run = self.patches()
        with stack:
            self.assertEqual(0, d.cmd_prompt(self.args(), self.root))
            self.assertEqual(0, d.cmd_prompt(self.args(), self.root))
        self.assertEqual([], self.prompt_calls(run))
        payload = json.loads(self.queue_file().read_text(encoding="utf-8"))
        self.assertEqual(1, len(payload["messages"]))

    def test_flush_without_queue_is_noop(self):
        stack, run = self.patches()
        with stack:
            self.assertEqual(0, d.cmd_prompt(self.args(flush=True), self.root))
        self.assertEqual([], self.prompt_calls(run))

    # ---------- P1-1 并发 / 认领 ----------

    def test_concurrent_enqueue_keeps_both(self):
        barrier = threading.Barrier(2)
        errors: list[Exception] = []

        def add(message: str) -> None:
            try:
                barrier.wait(timeout=2)
                d.enqueue_prompt(self.root, "w-1", message, True, "T111")
            except Exception as exc:  # noqa: BLE001 - 收集线程异常
                errors.append(exc)

        threads = [threading.Thread(target=add, args=(msg,))
                   for msg in ("A", "B")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertEqual([], errors)
        payload = json.loads(self.queue_file().read_text(encoding="utf-8"))
        self.assertEqual({"A", "B"},
                         {item["message"] for item in payload["messages"]})

    def test_enqueue_waits_on_same_flock(self):
        lock_path = self.queue_file().with_suffix(".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        done: list[bool] = []

        def add() -> None:
            d.enqueue_prompt(self.root, "w-1", "A", True, "T111")
            done.append(True)

        lock = cu.file_lock(lock_path)
        lock.__enter__()
        try:
            thread = threading.Thread(target=add)
            thread.start()
            time.sleep(0.2)
            self.assertFalse(done, "enqueue 必须等同一把 flock")
            self.assertFalse(self.queue_file().exists())
        finally:
            lock.__exit__(None, None, None)
        thread.join(timeout=5)
        self.assertTrue(done)
        self.assertTrue(self.queue_file().exists())

    def test_flush_does_not_delete_message_enqueued_during_delivery(self):
        self.write_queue([("A", 0)])
        stack, run = self.patches()

        def deliver(*_args, **_kwargs):
            d.enqueue_prompt(self.root, "w-1", "B", True, "T111")

        with stack, mock.patch.object(d, "_prompt_deliver", side_effect=deliver):
            self.assertEqual(0, d.cmd_prompt(self.args(flush=True), self.root))
        self.assertEqual([], self.prompt_calls(run))
        payload = json.loads(self.queue_file().read_text(encoding="utf-8"))
        self.assertEqual(["B"], [item["message"] for item in payload["messages"]])
        self.assertEqual([], list(self.queue_file().parent.glob("*.inflight-*")))

    def test_flush_failure_keeps_undelivered(self):
        self.write_queue([("A", 0), ("B", 0)])
        stack, run = self.patches()
        delivered: list[str] = []

        def deliver(*args, **_kwargs):
            delivered.append(args[5])
            if len(delivered) == 2:
                raise d.DispatchError("deliver boom", 1)

        with stack, mock.patch.object(d, "_prompt_deliver", side_effect=deliver):
            with self.assertRaises(d.DispatchError):
                d.cmd_prompt(self.args(flush=True), self.root)
        self.assertEqual([], self.prompt_calls(run))
        payload = json.loads(self.queue_file().read_text(encoding="utf-8"))
        self.assertEqual(["B"], [item["message"] for item in payload["messages"]])
        self.assertEqual([], list(self.queue_file().parent.glob("*.inflight-*")))

    # ---------- P2-2 / P2-4 队列损坏与过期 ----------

    def test_flush_stale_queue_degrades_to_manual(self):
        self.write_queue([("A", d.PROMPT_QUEUE_MAX_AGE_SECONDS + 60)])
        stack, run = self.patches()
        with stack:
            with self.assertRaises(d.DispatchError) as ctx:
                d.cmd_prompt(self.args(flush=True), self.root)
        self.assertEqual(2, ctx.exception.code)
        self.assertTrue(self.queue_file().exists(), "过期队列必须保留给人工处理")
        self.assertEqual([], self.prompt_calls(run))

    def test_flush_corrupt_queue_errors_and_keeps_file(self):
        path = self.queue_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not-json", encoding="utf-8")
        stack, run = self.patches()
        with stack:
            with self.assertRaises(d.DispatchError) as ctx:
                d.cmd_prompt(self.args(flush=True), self.root)
        self.assertEqual(1, ctx.exception.code)
        self.assertTrue(path.exists(), "损坏队列不得静默清空")
        self.assertEqual([], self.prompt_calls(run))

    def test_flush_empty_queue_unlinks(self):
        path = self.queue_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"agent": "w-1", "messages": []}),
                        encoding="utf-8")
        stack, run = self.patches()
        with stack:
            self.assertEqual(0, d.cmd_prompt(self.args(flush=True), self.root))
        self.assertFalse(path.exists())
        self.assertEqual([], self.prompt_calls(run))

    # ---------- round-3：inflight 孤儿恢复（guard 120s kill / herdr 无超时） ----------

    def mark_owner_dead(self, inflight: Path) -> Path:
        """把 journal 的 owner pid 换成不存在的 pid，模拟进程被杀。

        保留原 created_ns（仍在 300s 租约内），只让「pid 已死」分支触发恢复；
        不再依赖同进程 SystemExit 被当成死亡（T116 定案）。
        """
        base, _, tag = inflight.name.rpartition(".inflight-")
        _, _, created_ns = tag.partition("-")
        dead = inflight.with_name(f"{base}.inflight-999999999-{created_ns}")
        inflight.rename(dead)
        return dead

    def test_live_owner_inflight_not_recovered(self):
        """owner pid 存活且在租约内：后到 flush 不得当孤儿重复投（T116 定案）。"""
        inflight = self.write_inflight(
            [("B", 0)], tag=f"{os.getpid()}-{time.time_ns()}")
        stack, run = self.patches()
        with stack:
            self.assertEqual(0, d.cmd_prompt(self.args(flush=True), self.root))
        self.assertEqual([], self.prompt_calls(run))
        self.assertTrue(inflight.exists(), "在途 inflight 必须保留")

    def test_flush_recovers_inflight_orphan(self):
        """claim 后进程被杀：主队列消失、只剩 inflight，下次 flush 必须恢复重投。"""
        inflight = self.write_inflight([("A", 0)])
        self.assertFalse(self.queue_file().exists())
        stack, run = self.patches()
        with stack:
            self.assertEqual(0, d.cmd_prompt(self.args(flush=True), self.root))
        self.assertEqual(1, len(self.prompt_calls(run)))
        self.assertIn("A", self.prompt_calls(run)[-1][4])
        self.assertFalse(inflight.exists())
        self.assertFalse(self.queue_file().exists())

    def test_flush_merges_inflight_with_main(self):
        self.write_queue([("A", 0)])
        inflight = self.write_inflight([("B", 0)])
        stack, run = self.patches()
        with stack:
            self.assertEqual(0, d.cmd_prompt(self.args(flush=True), self.root))
        sent = [argv[4] for argv in self.prompt_calls(run)]
        self.assertEqual(2, len(sent))
        self.assertTrue(any("A" in msg for msg in sent))
        self.assertTrue(any("B" in msg for msg in sent))
        self.assertFalse(inflight.exists())
        self.assertFalse(self.queue_file().exists())

    def test_flush_corrupt_inflight_degrades_to_manual(self):
        path = self.queue_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        inflight = path.with_name(f"{path.name}.inflight-1-2")
        inflight.write_text("{broken", encoding="utf-8")
        stack, run = self.patches()
        with stack:
            with self.assertRaises(d.DispatchError) as ctx:
                d.cmd_prompt(self.args(flush=True), self.root)
        self.assertEqual(2, ctx.exception.code)
        self.assertTrue(inflight.exists(), "损坏 inflight 必须保留转人工")
        self.assertEqual([], self.prompt_calls(run))

    def test_claim_interrupt_recovery_uses_journal(self):
        """journal 已收缩为剩余 B：恢复只投 B，不重复已投 A。"""
        self.write_inflight([("B", 0)])
        stack, run = self.patches()
        with stack:
            self.assertEqual(0, d.cmd_prompt(self.args(flush=True), self.root))
        self.assertEqual(1, len(self.prompt_calls(run)))
        self.assertIn("B", self.prompt_calls(run)[-1][4])
        self.assertNotIn("A", self.prompt_calls(run)[-1][4])

    def test_kill_after_delivery_leaves_journal_then_recovers(self):
        self.write_queue([("A", 0), ("B", 0)])
        stack, run = self.patches()
        delivered: list[str] = []

        def killed(*args, **_kwargs):
            delivered.append(args[5])
            if len(delivered) == 2:
                raise SystemExit("simulated kill")

        with stack, mock.patch.object(d, "_prompt_deliver", side_effect=killed):
            with self.assertRaises(SystemExit):
                d.cmd_prompt(self.args(flush=True), self.root)
        inflights = d.prompt_queue_inflight_paths(self.root, "w-1")
        self.assertEqual(1, len(inflights), "投递后必须留下剩余 journal")
        payload = json.loads(inflights[0].read_text(encoding="utf-8"))
        self.assertEqual(["B"], [item["message"] for item in payload["messages"]])
        self.mark_owner_dead(inflights[0])

        stack2, run2 = self.patches()
        recovered: list[str] = []

        def deliver(*args, **_kwargs):
            recovered.append(args[5])

        with stack2, mock.patch.object(d, "_prompt_deliver", side_effect=deliver):
            self.assertEqual(0, d.cmd_prompt(self.args(flush=True), self.root))
        self.assertEqual(1, len(recovered))
        self.assertIn("B", recovered[0])
        self.assertEqual([], d.prompt_queue_inflight_paths(self.root, "w-1"))


class GuardNoReceiptTest(GuardTestBase):
    def setUp(self):
        super().setUp()
        self.write_fixture(stream=EMPTY_STREAM, portfolio=EMPTY_PORTFOLIO)

    def _queue(self, name: str = "w-1", seconds_ago: float = 0) -> Path:
        path = self.crew / "prompt-queue" / f"{name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "agent": name,
            "messages": [{"message": "工单", "receipt_required": True,
                          "task": "T111", "ts": iso(seconds_ago)}],
        }, ensure_ascii=False), encoding="utf-8")
        return path

    def _receipt(self, name: str = "w-1", receipt_id: str = "r-1",
                 ts: str | None = None, read: bool = False) -> None:
        path = self.crew / "inbox" / f"{receipt_id}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "receipt_id": receipt_id, "from": name, "status": "done",
            "task": "T111", "delivery": "notification", "summary": "完成",
        }
        if ts is not None:
            data["ts"] = ts
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        if read:
            (self.crew / "inbox-read-cursor.json").write_text(
                json.dumps({"version": 1, "read": {receipt_id: iso()}}),
                encoding="utf-8")

    def _log(self, name: str = "w-1", action: str = "prompt",
             result: str = "ok", seconds_ago: float = 0) -> None:
        path = self.crew / "agent-log.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "ts": iso(seconds_ago), "action": action, "agent": name,
                "role": "builder", "runtime": "claude", "result": result,
            }, ensure_ascii=False) + "\n")

    def test_completion_without_receipt_names_worker(self):
        self.agents = [{"name": "w-1", "agent_status": "working"}]
        guard = self.make_guard()
        guard.run_once()
        self.agents = [{"name": "w-1", "agent_status": "idle"}]
        guard.run_once()  # T278：非 working 确认第 1 轮
        self.assertTrue(guard.run_once()["woke"])
        self.assertIn("完成边沿待核收（1 条）", self.prompt_calls[0][1])
        self.assertIn("w-1", self.prompt_calls[0][1])

    def test_completion_with_receipt_keeps_count_only(self):
        self._receipt()
        self.agents = [{"name": "w-1", "agent_status": "working"}]
        guard = self.make_guard()
        guard.run_once()
        self.agents = [{"name": "w-1", "agent_status": "idle"}]
        guard.run_once()  # T278：非 working 确认第 1 轮
        self.assertTrue(guard.run_once()["woke"])
        self.assertIn("完成边沿待核收（1 条）", self.prompt_calls[0][1])

    def test_queued_prompt_flushed_when_worker_idle(self):
        queue = self._queue()
        self.agents = [{"name": "w-1", "agent_status": "idle"}]
        guard = self.make_guard()
        guard.run_once()
        self.assertIn(["prompt", "--agent", "w-1", "--flush"],
                      self.dispatch_calls)
        self.assertTrue(any("排队任务已重投" in line for line in self.logs), self.logs)
        # guard 只发起重投；队列清理由 dispatch flush 负责（本测试注入 fake dispatch）
        self.assertTrue(queue.exists())

    def test_queued_prompt_not_flushed_while_worker_busy(self):
        self._queue()
        self.agents = [{"name": "w-1", "agent_status": "working"}]
        guard = self.make_guard()
        guard.run_once()
        self.assertFalse([call for call in self.dispatch_calls
                          if call[:2] == ["prompt", "--agent"]])

    # ---------- P1-2 历史回执不掩盖无回执 ----------

    def test_reused_worker_old_read_receipt_is_flagged(self):
        self._receipt(receipt_id="r-old", ts=iso(3600), read=True)
        self._log(action="prompt", result="ok", seconds_ago=0)
        self.agents = [{"name": "w-1", "agent_status": "working"}]
        guard = self.make_guard()
        guard.run_once()
        self.agents = [{"name": "w-1", "agent_status": "idle"}]
        guard.run_once()  # T278：非 working 确认第 1 轮
        self.assertTrue(guard.run_once()["woke"])
        self.assertIn("完成边沿待核收（1 条）", self.prompt_calls[0][1])
        self.assertIn("w-1", self.prompt_calls[0][1])

    def test_reused_worker_fresh_receipt_keeps_count_only(self):
        self._receipt(receipt_id="r-new", ts=iso(0), read=True)
        self._log(action="prompt", result="ok", seconds_ago=60)
        self.agents = [{"name": "w-1", "agent_status": "working"}]
        guard = self.make_guard()
        guard.run_once()
        self.agents = [{"name": "w-1", "agent_status": "idle"}]
        # T233：本任务回执已全部标读（已消费）→ edge 直接 resolved，不再计数叫醒。
        guard.run_once()  # T278：确认第 1 轮
        self.assertFalse(guard.run_once()["woke"])  # 确认第 2 轮仍消费抑制
        self.assertEqual([], self.prompt_calls)

    def test_mixed_finished_lists_only_no_receipt(self):
        self._receipt(name="w-1", receipt_id="r-1")
        self.agents = [
            {"name": "w-1", "agent_status": "working"},
            {"name": "w-2", "agent_status": "working"},
        ]
        guard = self.make_guard()
        guard.run_once()
        self.agents = [
            {"name": "w-1", "agent_status": "idle"},
            {"name": "w-2", "agent_status": "idle"},
        ]
        guard.run_once()  # T278：非 working 确认第 1 轮
        self.assertTrue(guard.run_once()["woke"])
        self.assertIn("完成边沿待核收（2 条）", self.prompt_calls[0][1])
        self.assertIn("w-1", self.prompt_calls[0][1])
        self.assertIn("w-2", self.prompt_calls[0][1])

    # ---------- P2-3 / P2-4 重试、去重与过期 ----------

    def test_stale_queue_not_flushed_and_not_retried(self):
        self._queue(seconds_ago=cg.PROMPT_QUEUE_MAX_AGE_SECONDS + 60)
        self.now[0] = time.time()  # guard 时钟与队列 ts 同口径
        self.agents = [{"name": "w-1", "agent_status": "idle"}]
        guard = self.make_guard()
        guard.run_once()
        guard.run_once()
        self.assertFalse([call for call in self.dispatch_calls
                          if call[:1] == ["prompt"]])
        self.assertTrue(any("过期" in line or "转人工" in line
                            for line in self.logs), self.logs)

    def test_flush_retries_after_10_minutes(self):
        self._queue()
        self.agents = [{"name": "w-1", "agent_status": "idle"}]
        self.dispatch_override = (
            lambda args: (1, "", "boom") if args[:1] == ["prompt"] else None)
        guard = self.make_guard()
        guard.run_once()
        guard.run_once()
        self.assertEqual(1, len([call for call in self.dispatch_calls
                                 if call[:1] == ["prompt"]]))
        self.now[0] += 601
        guard.run_once()
        self.assertEqual(2, len([call for call in self.dispatch_calls
                                 if call[:1] == ["prompt"]]))

    def test_flush_success_stops_repeats(self):
        path = self._queue()
        self.agents = [{"name": "w-1", "agent_status": "idle"}]
        self.dispatch_override = (
            lambda args: (path.unlink(missing_ok=True), (0, "", ""))[1]
            if args[:1] == ["prompt"] else None)
        guard = self.make_guard()
        guard.run_once()
        guard.run_once()
        self.assertEqual(1, len([call for call in self.dispatch_calls
                                 if call[:1] == ["prompt"]]))
        self.assertTrue(any("已重投" in line for line in self.logs), self.logs)

    def test_inflight_orphan_triggers_flush(self):
        """guard 只扫主队列会漏掉 inflight 孤儿；round-3 起必须可见并触发重投。"""
        path = self.crew / "prompt-queue" / "w-1.json.inflight-1-2"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "agent": "w-1",
            "messages": [{"message": "工单", "receipt_required": True,
                          "task": "T111", "ts": iso()}],
        }, ensure_ascii=False), encoding="utf-8")
        self.agents = [{"name": "w-1", "agent_status": "idle"}]
        guard = self.make_guard()
        guard.run_once()
        self.assertIn(["prompt", "--agent", "w-1", "--flush"],
                      self.dispatch_calls)
        self.assertTrue(any("at-least-once" in line for line in self.logs),
                        self.logs)
        self.assertTrue(any("已重投" in line for line in self.logs), self.logs)


class RoleTemplateFirstReportRuleTest(unittest.TestCase):
    def test_all_roles_all_stacks_have_first_report_rule(self):
        for stack in STACKS:
            for role in ROLES:
                text = template_loader.read_template(
                    f"templates/agents/_shared/{role}.body.md", SKILL)
                with self.subTest(stack=stack, role=role):
                    self.assertRegex(text, FIRST_REPORT_RULE_RE)
                    self.assertIn(NO_CONFIRM_RULE, text)

    def test_helm_has_no_receipt_pane_rule(self):
        for stack in STACKS:
            text = template_loader.read_template(
                f"templates/agents/_shared/helm.body.md", SKILL)
            with self.subTest(stack=stack):
                self.assertIn("pane read", text)
                self.assertIn("无回执", text)
                self.assertIn("催", text)

    def test_claude_first_inject_defers_first_report_rule(self):
        # 2.2.108/P0 + T329：首注入只留身份与入口；首报/明确即执行由角色文件承担。
        self.assertNotRegex(d.CLAUDE_FIRST_INJECT_TEMPLATE,
                            FIRST_REPORT_RULE_RE)
        self.assertNotIn(NO_CONFIRM_RULE, d.CLAUDE_FIRST_INJECT_TEMPLATE)
        self.assertIn("crew read role {role}", d.CLAUDE_FIRST_INJECT_TEMPLATE)
        self.assertIn("工单随后续消息投递", d.CLAUDE_FIRST_INJECT_TEMPLATE)
        self.assertNotIn("启动摘要", d.CLAUDE_FIRST_INJECT_TEMPLATE)
        role_text = (SKILL / "templates/agents/_shared/builder.body.md").read_text(
            encoding="utf-8")
        self.assertRegex(role_text, FIRST_REPORT_RULE_RE)


if __name__ == "__main__":
    unittest.main()
