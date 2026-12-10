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
        self.verdict: dict = dict(EMPTY)
        self.agents = [{
            "name": "worker-1", "agent": "claude",
            "agent_status": "idle", "pane_id": "pane-worker-1"}]
        # focused 恒真：raamgate web 客户端实测形态。
        self.panes = [{"pane_id": "pane-worker-1", "focused": True}]

    def verdict_fn(self, target: str) -> dict:
        self.assertIn(target, ("worker-1", "helm-1"))
        return dict(self.verdict)

    def make_guard_for_scan(self, *, stuck=None, verdict=None):
        guard = self.make_guard(
            prompt_box_state=self.verdict_fn,
            stuck_detect=stuck or (lambda _agents, _now: []),
        )
        guard.agent_idle_since = {"worker-1": 0.0}
        guard._unread_inbox_receipts = lambda: [{
            "receipt_id": "r-1", "to": "worker-1", "from": "helm-1",
            "task": "T900", "status": "done", "kind": "receipt"}]
        guard._dispatch_registry = lambda: {}
        if verdict is not None:
            self.verdict = verdict
        return guard

    def audit_actions(self) -> list[str]:
        path = self.crew / "agent-log.jsonl"
        if not path.exists():
            return []
        return [json.loads(line).get("action") for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_focused_empty_injects(self):
        guard = self.make_guard_for_scan(verdict=EMPTY)
        guard._scan_unconsumed_wake(guard.list_agents(), 1000.0)
        self.assertEqual(1, len(self.prompt_calls))
        self.assertEqual("worker-1", self.prompt_calls[0][0])
        self.assertIn("unconsumed-focus", self.audit_actions())

    def test_focused_trusted_content_defers(self):
        guard = self.make_guard_for_scan(verdict=CONTENT)
        guard._scan_unconsumed_wake(guard.list_agents(), 1000.0)
        self.assertEqual([], self.prompt_calls)
        self.assertIn("unconsumed-defer", self.audit_actions())
        self.assertIn("unconsumed-focus", self.audit_actions())

    def test_focused_unknown_falls_back(self):
        guard = self.make_guard_for_scan(verdict=UNKNOWN)
        guard._scan_unconsumed_wake(guard.list_agents(), 1000.0)
        self.assertEqual(1, len(self.prompt_calls))
        self.assertEqual("worker-1", self.prompt_calls[0][0])

    def test_focused_degraded_content_not_treated_as_trusted(self):
        guard = self.make_guard_for_scan(verdict=DEGRADED_CONTENT)
        guard._scan_unconsumed_wake(guard.list_agents(), 1000.0)
        self.assertEqual(1, len(self.prompt_calls))

    def test_focus_audit_only_on_change(self):
        guard = self.make_guard_for_scan(verdict=EMPTY)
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
