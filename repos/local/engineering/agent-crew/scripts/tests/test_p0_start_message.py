#!/usr/bin/env python3
"""P0/FB-032：新工位首单静默滞留回归（start-message 不等首报 + fail-loud）。"""

from __future__ import annotations

import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_crew_guard import GuardTestBase  # noqa: E402


def iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


class StartMessageQueueTest(GuardTestBase):
    def setUp(self):
        super().setUp()
        (self.crew / "prompt-queue").mkdir(parents=True)
        (self.crew / "inbox").mkdir(parents=True)

    def write_queue(self, *, now: float, source: str = "start-message",
                    age: float = 0, deadline_offset: float = 900) -> Path:
        path = self.crew / "prompt-queue" / "w-1.json"
        path.write_text(json.dumps({
            "agent": "w-1",
            "messages": [{
                "message": "首单正文\n", "receipt_required": True,
                "task": "P0", "ts": iso(now - age), "source": source,
                "deadline": iso(now + deadline_offset),
            }],
        }, ensure_ascii=False), encoding="utf-8")
        return path

    def notifications(self) -> list[dict]:
        return [json.loads(path.read_text(encoding="utf-8"))
                for path in sorted((self.crew / "inbox").glob("*.json"))]

    def ready_agent(self) -> list[dict]:
        # 非 idle 但 interactive_ready：证明 start-message 不再依赖首报/idle。
        return [{"name": "w-1", "agent_status": "ready",
                 "interactive_ready": True}]

    def test_start_message_flushes_when_interactive_ready_without_first_report(self):
        guard = self.make_guard()
        self.write_queue(now=1000.0)
        guard._flush_prompt_queues(self.ready_agent(), set(), 1000.0)
        self.assertIn(["prompt", "--agent", "w-1", "--flush"],
                      self.dispatch_calls)
        self.assertFalse(guard.prompt_flush_failures.get("w-1"))

    def test_refused_flush_writes_helm_inbox_and_banner(self):
        guard = self.make_guard()
        self.dispatch_override = lambda _args: (
            2, "", "pane 聚焦且输入区不可注入（focused）")
        self.write_queue(now=1000.0)
        guard._flush_prompt_queues(self.ready_agent(), set(), 1000.0)
        notes = self.notifications()
        self.assertEqual(1, len(notes), notes)
        self.assertTrue(notes[0]["receipt_required"])
        self.assertIn("排队首单未投递", notes[0]["message"])
        self.assertIn("reason=gate-refused", notes[0]["message"])
        self.assertTrue(self.notify_calls, "失败必须有横幅")
        self.assertTrue(any("reason=gate-refused" in line for line in self.logs))

    def test_three_failures_escalate_captain(self):
        guard = self.make_guard()
        self.dispatch_override = lambda _args: (2, "", "ctx 门拒绝")
        self.write_queue(now=1000.0)
        for now in (1000.0, 1701.0, 2402.0):
            guard._flush_prompt_queues(self.ready_agent(), set(), now)
        messages = [note["message"] for note in self.notifications()]
        self.assertTrue(any("升级 Captain" in msg for msg in messages), messages)
        self.assertTrue(any("升级 Captain" in title
                            for title, _body in self.notify_calls))

    def test_stale_queue_escalates_without_redelivery(self):
        guard = self.make_guard()
        self.dispatch_override = lambda _args: (0, "", "")
        self.write_queue(now=1000.0, age=7200)
        guard._flush_prompt_queues(self.ready_agent(), set(), 1000.0)
        self.assertEqual([], self.dispatch_calls, "过期队列不得自动重投")
        messages = [note["message"] for note in self.notifications()]
        self.assertTrue(any("reason=stale" in msg for msg in messages), messages)
        self.assertTrue(any("升级 Captain" in msg for msg in messages), messages)

    def test_success_clears_failure_state(self):
        guard = self.make_guard()
        self.write_queue(now=1000.0)
        guard.prompt_flush_failures["w-1"] = {
            "signature": "old", "count": 2, "first": 0.0,
            "notified": True, "escalated": False}
        guard._flush_prompt_queues(self.ready_agent(), set(), 1000.0)
        self.assertNotIn("w-1", guard.prompt_flush_failures)

    def test_not_ready_deadline_expired_fail_loud_without_storm(self):
        guard = self.make_guard()
        self.write_queue(now=1000.0, deadline_offset=-100)
        working = [{"name": "w-1", "agent_status": "working",
                    "interactive_ready": False}]
        guard._flush_prompt_queues(working, set(), 1000.0)
        notes = self.notifications()
        self.assertTrue(any("reason=not-ready" in note["message"]
                            for note in notes), notes)
        self.assertTrue(all(note["receipt_required"] for note in notes), notes)
        self.assertTrue(any("升级 Captain" in note["message"]
                            for note in notes), notes)
        self.assertTrue(self.notify_calls)
        guard._flush_prompt_queues(working, set(), 1001.0)
        self.assertEqual(len(notes), len(self.notifications()),
                         "同签名不得重复通知")
        self.assertEqual([], self.dispatch_calls, "未就绪不得投递")

    def test_not_ready_deadline_future_stays_silent(self):
        guard = self.make_guard()
        self.write_queue(now=1000.0, deadline_offset=900)
        guard._flush_prompt_queues([], set(), 1000.0)
        self.assertEqual([], self.notifications())
        self.assertEqual([], self.notify_calls)

    def test_enqueue_source_does_not_flush_on_interactive_ready(self):
        guard = self.make_guard()
        self.dispatch_override = lambda _args: (0, "", "")
        self.write_queue(now=1000.0, source="enqueue")
        guard._flush_prompt_queues(
            [{"name": "w-1", "agent_status": "ready",
              "interactive_ready": True}], set(), 1000.0)
        self.assertEqual([], self.dispatch_calls,
                         "enqueue 队列仍要求 idle/done 或首报")


if __name__ == "__main__":
    unittest.main(verbosity=2)
