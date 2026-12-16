#!/usr/bin/env python3
"""T228：未消费回执唤醒不再以 focused 为门，与主 wake 通道对齐。

覆盖：
- focused=true + 未消费回执 + 输入区 empty → 注入；
- focused=true + 可信 content → 不注入（保护草稿）；
- 输入区 unknown/degraded → 兜底放行（不当作 content 拒绝）；
- focused 只记审计（状态变化一行，不参与判定）。
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_crew_guard import GuardTestBase  # noqa: E402

EMPTY = {"verdict": "empty", "reason": "empty_input", "samples": 1,
         "evidence": {}}
CONTENT = {"verdict": "content", "reason": "preview_non_empty", "samples": 1,
           "evidence": {"preview": "草稿正文"}}
UNKNOWN = {"verdict": "unknown", "reason": "schema_missing", "samples": 1,
           "evidence": {}}
DEGRADED_CONTENT = {"verdict": "content", "reason": "cross_check_content",
                    "degraded": True, "samples": 1,
                    "evidence": {"degraded_from": "schema_missing"}}


class UnconsumedFocusTest(GuardTestBase):
    def setUp(self):
        super().setUp()
        self.verdicts: list[dict] = [dict(EMPTY)]
        self.send_keys_calls: list[tuple[str, tuple[str, ...]]] = []
        self.agents = [{
            "name": "worker-1", "agent": "claude",
            "agent_status": "idle", "pane_id": "pane-worker-1"}]
        # focused 恒真：raamgate web 客户端实测形态。
        self.panes = [{"pane_id": "pane-worker-1", "focused": True}]

    def verdict_fn(self, target: str) -> dict:
        self.assertIn(target, ("worker-1", "helm-1"))
        # 队列耗尽按不可信处理（清空复核失败→延后），避免误判为空。
        return dict(self.verdicts.pop(0) if self.verdicts else UNKNOWN)

    def fake_send_keys(self, pane: str, keys: tuple[str, ...]) -> bool:
        self.send_keys_calls.append((pane, tuple(keys)))
        return True

    def make_guard_for_scan(self, *, stuck=None, verdicts=None):
        guard = self.make_guard(
            prompt_box_state=self.verdict_fn,
            send_keys=self.fake_send_keys,
            stuck_detect=stuck or (lambda _agents, _now: []),
        )
        guard.agent_idle_since = {"worker-1": 0.0}
        guard._unread_inbox_receipts = lambda: [{
            "receipt_id": "r-1", "to": "worker-1", "from": "helm-1",
            "task": "T900", "status": "done", "kind": "receipt"}]
        guard._dispatch_registry = lambda: {}
        if verdicts is not None:
            self.verdicts = [dict(item) for item in verdicts]
        return guard

    def audit_actions(self) -> list[str]:
        path = self.crew / "agent-log.jsonl"
        if not path.exists():
            return []
        return [json.loads(line).get("action") for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_focused_empty_injects(self):
        guard = self.make_guard_for_scan(verdicts=[EMPTY])
        guard._scan_unconsumed_wake(guard.list_agents(), 1000.0)
        self.assertEqual(1, len(self.prompt_calls))
        self.assertEqual("worker-1", self.prompt_calls[0][0])
        self.assertEqual([], self.send_keys_calls)
        self.assertIn("unconsumed-focus", self.audit_actions())

    def test_focused_trusted_content_defers(self):
        guard = self.make_guard_for_scan(verdicts=[CONTENT])
        guard._scan_unconsumed_wake(guard.list_agents(), 1000.0)
        self.assertEqual([], self.prompt_calls)
        self.assertEqual([], self.send_keys_calls)
        self.assertIn("unconsumed-defer", self.audit_actions())
        self.assertIn("unconsumed-focus", self.audit_actions())

    def test_focused_unknown_clears_then_injects(self):
        """P2-4：unknown 不可信 → 清空复核 empty → 注入。"""
        guard = self.make_guard_for_scan(verdicts=[UNKNOWN, EMPTY])
        guard._scan_unconsumed_wake(guard.list_agents(), 1000.0)
        self.assertEqual(1, len(self.prompt_calls))
        self.assertEqual("worker-1", self.prompt_calls[0][0])
        self.assertTrue(self.send_keys_calls)
        self.assertIn("unconsumed-clear", self.audit_actions())

    def test_focused_unknown_clear_failed_defers(self):
        guard = self.make_guard_for_scan(verdicts=[UNKNOWN, UNKNOWN])
        guard._scan_unconsumed_wake(guard.list_agents(), 1000.0)
        self.assertEqual([], self.prompt_calls)
        self.assertTrue(self.send_keys_calls)
        self.assertIn("unconsumed-clear-failed", self.audit_actions())

    def test_focused_degraded_content_clears_then_injects(self):
        guard = self.make_guard_for_scan(verdicts=[DEGRADED_CONTENT, EMPTY])
        guard._scan_unconsumed_wake(guard.list_agents(), 1000.0)
        self.assertEqual(1, len(self.prompt_calls))
        self.assertTrue(self.send_keys_calls)

    def test_focus_audit_only_on_change(self):
        guard = self.make_guard_for_scan(verdicts=[EMPTY, EMPTY])
        agent = guard.list_agents()[0]
        self.assertIsNone(guard._unconsumed_defer_reason(agent, 1000.0))
        self.assertIsNone(guard._unconsumed_defer_reason(agent, 1000.0))
        rows = [json.loads(line) for line in
                (self.crew / "agent-log.jsonl").read_text(
                    encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(
            1, len([row for row in rows
                    if row.get("action") == "unconsumed-focus"]))


if __name__ == "__main__":
    unittest.main()
