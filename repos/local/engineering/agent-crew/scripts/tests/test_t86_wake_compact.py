#!/usr/bin/env python3
"""T86 + T242：唤醒首行保留原因，后附现状/口径/动作/命令；完成边沿去重。

金标（T242 修订）：
- 首行仍是 `guard 叫醒：<一句话原因>`；完成只报计数「（N 条）」；
- 首行不出现回执编号、「看板新鲜」「请接手编排」等尾巴；
- ctx 告警在后续行给口径区别（worker 开工前 40% vs helm 55%/60%）与动作/命令，
  避免总舵翻源码确认阈值；
- 同一 completion_seq 已叫且回执已标读不重复叫。
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from test_crew_guard import EMPTY_PORTFOLIO, EMPTY_STREAM, GuardTestBase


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

    def assert_first_line(self, message: str, expected: str) -> list[str]:
        lines = message.splitlines()
        self.assertEqual(expected, lines[0])
        self.assertGreaterEqual(len(lines), 2, "T242：叫醒需带可执行信息行")
        for token in ("receipt=", "看板", "请接手编排", "please", "worker="):
            self.assertNotIn(token, message, f"正文不得含 {token!r}")
        return lines

    def test_completion_reports_count_only(self):
        message = self.guard._wake_message(
            self.ctx(finished={"w-1", "w-2"}, fast_wake=True),
            "worker 完成待核收（2 条）", [], 0)
        self.assert_first_line(message, "guard 叫醒：worker 完成待核收（2 条）")

    def test_ctx_alert_explains_threshold_and_action(self):
        alerts = [{"name": "w-1", "ratio": 0.45, "role": "worker"}]
        message = self.guard._wake_message(
            self.ctx(finished={"w-1"}, fast_wake=True),
            "worker ctx 超阈值：w-1 45%", alerts, 0)
        lines = self.assert_first_line(message, "guard 叫醒：worker ctx 超阈值：w-1 45%")
        body = "\n".join(lines[1:])
        self.assertIn("开工前预警线", body)
        self.assertIn("不是总舵交接线", body)
        self.assertIn("crew-ops.py task", body)

    def test_pending_and_blocked_details_are_not_attached(self):
        pending = [SimpleNamespace(label=".planning/a/task_plan.md · 待办A")]
        message = self.guard._wake_message(
            self.ctx(pending=pending, blocked=[{"name": "w-1"}]),
            "worker 卡住（blocked）：w-1", [], 0)
        self.assert_first_line(message, "guard 叫醒：worker 卡住（blocked）：w-1")

    def test_stale_board_is_not_appended(self):
        self.status_result = (1, "plan 已变更：flow-a")
        message = self.guard._wake_message(
            self.ctx(finished={"w-1"}, fast_wake=True),
            "worker 完成待核收（1 条）", [], 0)
        self.assert_first_line(message, "guard 叫醒：worker 完成待核收（1 条）")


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
        guard.run_once()  # T278：非 working 确认第 1 轮
        self.assertEqual([], self.prompt_calls)
        guard.run_once()  # 确认第 2 轮 → 真实完成叫醒
        self.assertEqual(1, len(self.prompt_calls))
        # T226 契约更新：focused 不再决定注入通道，统一走输入区注入并加
        # `[guard 叫醒]` 前缀（原未聚焦直投路径已移除）。
        self.assertTrue(self.prompt_calls[0][1].startswith(
            "[guard 叫醒] guard 叫醒：完成边沿待核收（1 条）：w-1#7"),
            self.prompt_calls[0][1])
        self.assertIn("待核收", self.prompt_calls[0][1])
        self.assertEqual(7, guard.woken_completion["w-1"]["seq"])

        # 回执已标读 + 同一 completion_seq 再次出现完成边沿 → 不重复叫
        (self.crew / "inbox-read-cursor.json").write_text(
            json.dumps({"version": 1, "read": {"r-1": "2026-11-09T00:00:00Z"}}),
            encoding="utf-8")
        guard.prev_working = {"w-1"}
        self.now[0] = 2000
        guard.run_once()  # 确认第 1 轮
        guard.run_once()  # 确认第 2 轮 → T86 抑制
        self.assertEqual(1, len(self.prompt_calls), "已读回执 + 同 seq 不得重复叫")
        self.assertTrue(any("完成边沿已叫" in line for line in self.logs), self.logs)


if __name__ == "__main__":
    unittest.main()
