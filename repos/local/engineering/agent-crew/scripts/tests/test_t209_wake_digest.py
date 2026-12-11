#!/usr/bin/env python3
"""T209：guard 叫醒注入带 ≤2KB 回执摘要 + pending 重试（inbox 仍真源）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_2221_stuck_detect import GuardHarness  # noqa: E402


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

if __name__ == "__main__":
    unittest.main(verbosity=2)
