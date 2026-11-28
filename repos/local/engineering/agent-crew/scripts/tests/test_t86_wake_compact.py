#!/usr/bin/env python3
"""T86：唤醒去重与话术瘦身。

金标正文：
- 一行 `guard 叫醒：<原因> | worker=… | receipt=…`；多条合并为一条（列 id）；
- ctx 告警才附 compact 保真清单；看板新鲜不写；无待办不写「请接手编排」；
- 已 herdr 直投的回执不再列入；同一 completion_seq 已叫且回执已标读不重复叫。
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from test_crew_guard import EMPTY_PORTFOLIO, EMPTY_STREAM, GuardTestBase, cg


class WakeTextGoldenTest(GuardTestBase):
    def setUp(self):
        super().setUp()
        self.write_fixture(stream=EMPTY_STREAM, portfolio=EMPTY_PORTFOLIO)
        self.guard = self.make_guard()

    def ctx(self, **overrides) -> dict:
        base = {
            "finished": set(), "fast_wake": False, "blocked": [],
            "approval_due": [], "blocked_since": {},
            "guard_cfg": {"blockedGraceMinutes": 30}, "pending": [],
        }
        base.update(overrides)
        return base

    def receipt(self, receipt_id: str, sender: str, **overrides) -> None:
        data = {"receipt_id": receipt_id, "from": sender, "status": "done",
                "task": "T-1", "delivery": "notification", "summary": "完成"}
        data.update(overrides)
        path = self.crew / "inbox" / f"{receipt_id}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def test_normal_completion_is_one_line(self):
        message = self.guard._wake_message(
            self.ctx(finished={"w-1"}, fast_wake=True),
            "worker 完成待核收：w-1", [], 0)
        lines = message.splitlines()
        self.assertEqual(
            "guard 叫醒：worker 完成待核收：w-1 | worker=w-1 | receipt=-",
            lines[0])
        self.assertEqual(1, sum(line.startswith("guard 叫醒：") for line in lines))
        self.assertIn("请核收", message)
        self.assertNotIn("请接手编排", message)
        self.assertNotIn("看板新鲜", message)

    def test_multi_receipts_merge_into_one_line(self):
        self.receipt("r-1", "w-1")
        self.receipt("r-2", "w-2")
        message = self.guard._wake_message(
            self.ctx(finished={"w-1", "w-2"}, fast_wake=True),
            "worker 完成待核收：w-1, w-2", [], 0)
        lines = message.splitlines()
        self.assertEqual(1, sum(line.startswith("guard 叫醒：") for line in lines))
        self.assertIn("worker=w-1, w-2", lines[0])
        self.assertIn("receipt=r-1, r-2", lines[0])

    def test_herdr_delivered_receipt_not_listed(self):
        self.receipt("r-1", "w-1", delivery="herdr")
        message = self.guard._wake_message(
            self.ctx(finished={"w-1"}, fast_wake=True),
            "worker 完成待核收：w-1", [], 0)
        self.assertIn("receipt=-", message.splitlines()[0])

    def test_ctx_alert_appends_compact_checklist_only(self):
        alert = [{"name": "w-1", "ratio": 0.5}]
        with_alert = self.guard._wake_message(
            self.ctx(finished={"w-1"}, fast_wake=True), "r", alert, 0)
        without = self.guard._wake_message(
            self.ctx(finished={"w-1"}, fast_wake=True), "r", [], 0)
        self.assertIn(cg.COMPACT_CHECKLIST, with_alert)
        self.assertNotIn(cg.COMPACT_CHECKLIST, without)

    def test_pending_action_line_only_with_pending(self):
        pending = [SimpleNamespace(label=".planning/a/task_plan.md · 待办A")]
        with_pending = self.guard._wake_message(
            self.ctx(pending=pending), "有待办 1 条", [], 0)
        without = self.guard._wake_message(self.ctx(), "无待办", [], 0)
        self.assertIn("请接手编排", with_pending)
        self.assertNotIn("请接手编排", without)

    def test_freshness_only_when_stale(self):
        self.status_result = (1, "plan 已变更：flow-a")
        stale = self.guard._wake_message(
            self.ctx(finished={"w-1"}, fast_wake=True), "r", [], 0)
        self.assertIn("看板已过期", stale)
        self.status_result = (0, "看板新鲜")
        fresh = self.guard._wake_message(
            self.ctx(finished={"w-1"}, fast_wake=True), "r", [], 0)
        self.assertNotIn("看板", fresh)


class CompletionDedupTest(GuardTestBase):
    def setUp(self):
        super().setUp()
        self.write_fixture(stream=EMPTY_STREAM, portfolio=EMPTY_PORTFOLIO)
        self.agents = [
            {"name": "helm-1", "agent_status": "idle", "focused": False},
            {"name": "w-1", "agent_status": "working", "completion_seq": 7},
        ]

    def _write_receipt(self) -> None:
        path = self.crew / "inbox" / "r-1.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "receipt_id": "r-1", "from": "w-1", "status": "done",
            "task": "T-1", "delivery": "notification", "summary": "完成",
        }, ensure_ascii=False), encoding="utf-8")

    def test_same_completion_seq_after_read_is_not_rewoken(self):
        guard = self.make_guard()
        self.now[0] = 0
        guard.run_once()
        self.assertEqual([], self.prompt_calls)

        self.agents[1]["agent_status"] = "done"
        self._write_receipt()
        self.now[0] = 100
        guard.run_once()
        self.assertEqual(1, len(self.prompt_calls))
        self.assertIn("worker=w-1", self.prompt_calls[0][1])
        self.assertIn("receipt=r-1", self.prompt_calls[0][1])
        self.assertEqual(7, guard.woken_completion["w-1"]["seq"])

        # 回执已标读 + 同一 completion_seq 再次出现完成边沿 → 不重复叫
        (self.crew / "inbox-read-cursor.json").write_text(
            json.dumps({"version": 1, "read": {"r-1": "2026-11-09T00:00:00Z"}}),
            encoding="utf-8")
        guard.prev_working = {"w-1"}
        self.now[0] = 2000
        guard.run_once()
        self.assertEqual(1, len(self.prompt_calls), "已读回执 + 同 seq 不得重复叫")
        self.assertTrue(any("完成边沿已叫" in line for line in self.logs), self.logs)


if __name__ == "__main__":
    unittest.main()
