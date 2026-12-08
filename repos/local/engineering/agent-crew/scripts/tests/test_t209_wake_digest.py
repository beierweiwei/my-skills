#!/usr/bin/env python3
"""T209：guard 叫醒注入带 ≤2KB 回执摘要 + pending 重试（inbox 仍真源）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_2221_stuck_detect import GuardHarness, cg  # noqa: E402

EMPTY = {"verdict": "empty", "reason": "empty_input", "samples": 2,
         "evidence": {"manifest_version": "2026.10.11.1", "state": "idle"}}
CONTENT = {"verdict": "content", "reason": "preview_non_empty", "samples": 1,
           "evidence": {"manifest_version": "2026.10.11.1", "state": "idle"}}


def receipt(rid: str, *, ts: int = 1_700_000_000,
            summary: str = "完成", evidence=None, status: str = "done",
            sender: str = "from-a", task: str = "T-1") -> dict:
    return {"receipt_id": rid, "from": sender, "to": "helm-1",
            "runtime": "claude", "task": task, "status": status,
            "summary": summary, "evidence": evidence or [],
            "changed_files": [], "findings": [], "ts": str(ts)}


class WakeDigestTest(GuardHarness):
    def guard(self):
        guard = self.make_guard()
        guard.wake_mode = "interrupt"
        return guard

    def test_digest_contains_fields_and_cap(self):
        guard = self.guard()
        receipts = [
            receipt("r-1", summary="修好了鉴权" + "细节" * 200,
                    evidence=["/tmp/report.md", "commit:abc1234"], task="T-9",
                    sender="builder-a"),
            receipt("r-2", summary="另一个完成", status="blocked",
                    evidence=["/tmp/e2.md"], sender="runner-b"),
        ]
        message = guard._helm_wake_message(receipts)
        self.assertLessEqual(len(message.encode("utf-8")), 2048)
        for needle in ("builder-a", "task=T-9", "done", "r-1", "证据=",
                       "inbox 仍真源"):
            self.assertIn(needle, message)
        self.assertIn("…", message)  # 长 summary 已截断
        self.assertNotIn("细节" * 200, message)

    def test_digest_caps_many_receipts_with_pointer(self):
        guard = self.guard()
        receipts = [receipt(f"r-{i}", ts=1_700_000_000 + i,
                            summary="完成" + "x" * 100)
                    for i in range(40)]
        message = guard._helm_wake_message(receipts)
        self.assertLessEqual(len(message.encode("utf-8")), 2048)
        self.assertIn("另有", message)
        self.assertIn("inbox", message)

    def test_digest_off_returns_count_only(self):
        guard = self.guard()
        guard.wake_digest = False
        message = guard._helm_wake_message([receipt("r-1")])
        self.assertIn("1 项未消费回执", message)
        self.assertNotIn("回执摘要", message)
        self.assertNotIn("receipt=", message)
        self.assertNotIn("r-1", message)

    def test_delivered_once_not_reinjected(self):
        guard = self.guard()
        item = receipt("r-1")
        due = [("receipt|r-1", item, 600.0)]
        self.assertTrue(guard._deliver_helm_wake(due, [], self.now[0]))
        self.assertEqual(1, len(self.prompt_calls))
        self.assertTrue(guard.unconsumed_woken["receipt|r-1"]["done"])
        self.assertEqual([], guard._helm_wake_due([item], self.now[0] + 3600, 0))
        self.assertEqual(1, len(self.prompt_calls))

    def test_deferred_keeps_pending_and_retries(self):
        guard = self.guard()
        guard.focused_empty_inject = True
        self.agents = [{"name": "helm-1", "focused": True,
                        "agent_status": "idle", "pane_id": "pane-helm-1"}]
        item = receipt("r-1")
        due = [("receipt|r-1", item, 600.0)]
        p1, p2 = (mock.patch.object(cg.crew_prompt_box, "focused_empty_inject",
                                    return_value=CONTENT),
                  mock.patch.object(cg.crew_prompt_box, "audit"))
        with p1, p2:
            self.assertFalse(guard._deliver_helm_wake(
                due, self.agents, self.now[0]))
        self.assertEqual([], self.prompt_calls)
        entry = guard.unconsumed_woken["receipt|r-1"]
        self.assertTrue(entry["pending"])
        self.assertNotIn("done", entry)
        # P1-1：同一延后状态下一轮重试不重复写日志。
        p1b, p2b = (mock.patch.object(cg.crew_prompt_box, "focused_empty_inject",
                                      return_value=CONTENT),
                    mock.patch.object(cg.crew_prompt_box, "audit"))
        with p1b, p2b:
            guard._deliver_helm_wake(due, self.agents, self.now[0] + 60)
        self.assertEqual(1, len([line for line in self.logs if "延后" in line]))
        # 安全门放行后下一轮重试成功，且不再 pending。
        p3, p4 = (mock.patch.object(cg.crew_prompt_box, "focused_empty_inject",
                                    return_value=EMPTY),
                  mock.patch.object(cg.crew_prompt_box, "audit"))
        with p3, p4:
            self.assertTrue(guard._deliver_helm_wake(
                due, self.agents, self.now[0] + 120))
        self.assertEqual(1, len(self.prompt_calls))
        self.assertTrue(guard.unconsumed_woken["receipt|r-1"]["done"])

    def test_unfocused_injects(self):
        guard = self.guard()
        self.agents = [{"name": "helm-1", "focused": False,
                        "agent_status": "idle", "pane_id": "pane-helm-1"}]
        due = [("receipt|r-1", receipt("r-1"), 600.0)]
        self.assertTrue(guard._deliver_helm_wake(due, self.agents, self.now[0]))
        self.assertEqual(1, len(self.prompt_calls))


if __name__ == "__main__":
    unittest.main(verbosity=2)
