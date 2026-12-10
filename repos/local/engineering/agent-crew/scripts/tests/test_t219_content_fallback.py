#!/usr/bin/env python3
"""T219：guard 连续判 content 后强制清空输入并注入兜底。

（python3 scripts/tests/test_t219_content_fallback.py 或
  python3 -m unittest discover -s scripts/tests）

覆盖 r2 验收 a–i 与 r3 新增 j–o 的核心路径：阈值触发、无待办不动作、
仅 prompt 清零、审批/working/empty/unknown 清零、窗口续计/超窗、目标变化、
清空失败、注入失败 retry_pending、连续 3 次暂停与恢复、未聚焦不递增、
helm 回执作为 wake_pending、触发轮不重复叫醒、审计不落原文、非 qoder 不生效。
"""

from __future__ import annotations

import json
import unittest

from test_crew_guard import (
    EMPTY_PORTFOLIO,
    EMPTY_STREAM,
    PORTFOLIO_PLAN,
    STREAM_PLAN,
    GuardTestBase,
    cg,
    write_file,
)

CONTENT = {"verdict": "content", "reason": "preview_non_empty",
           "evidence": {"preview": "secret draft text", "region_bytes": 17}}
EMPTY = {"verdict": "empty", "reason": "empty_input", "evidence": {}}
UNKNOWN = {"verdict": "unknown", "reason": "state_working", "evidence": {}}


class ContentFallbackTest(GuardTestBase):
    def setUp(self):
        super().setUp()
        self.verdict = dict(CONTENT)
        self.verdict_queue: list[dict] = []
        self.send_keys_calls: list[tuple[str, tuple[str, ...]]] = []
        self.send_keys_ok = True
        self.prompt_plan: list[bool] = []
        self.stuck_override: list[dict] = []

    def sample(self, _target: str) -> dict:
        if self.verdict_queue:
            return dict(self.verdict_queue.pop(0))
        return dict(self.verdict)

    def fake_send_keys(self, pane: str, keys: tuple[str, ...]) -> bool:
        self.send_keys_calls.append((pane, tuple(keys)))
        return self.send_keys_ok

    def fake_stuck(self, _agents, _now):
        return list(self.stuck_override)

    def setup_helm(self, *, kind: str = "qodercli", status: str = "idle",
                   focused: bool = True) -> None:
        self.agents = [
            {"name": "helm-1", "agent": kind, "agent_status": status},
            {"name": "worker-1", "agent": "claude", "agent_status": "idle"},
        ]
        self.panes = [{"pane_id": "pane-helm-1", "focused": focused}]

    def make_guard_with_seams(self, **overrides):
        def prompt(name: str, message: str) -> bool:
            self.prompt_calls.append((name, message))
            if self.prompt_plan:
                return self.prompt_plan.pop(0)
            return self.prompt_ok

        kwargs = dict(
            prompt_box_state=self.sample,
            send_keys=self.fake_send_keys,
            prompt=prompt,
            stuck_detect=self.fake_stuck,
        )
        kwargs.update(overrides)
        guard = self.make_guard(**kwargs)
        # 普通 _wake 通道同样用注入判定，避免测试触达真实 herdr。
        guard._focused_empty_verdict = lambda: dict(self.verdict)
        return guard

    def run_rounds(self, guard, count: int, step: int = 120) -> None:
        for index in range(count):
            if index:
                self.now[0] += step
            guard.run_once()

    def state(self) -> dict:
        path = self.crew / cg.CONTENT_STREAK_FILE
        if not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))

    def use_threshold(self, threshold: int, *, stream: str = STREAM_PLAN,
                      portfolio: str = PORTFOLIO_PLAN, **extra) -> None:
        guard_cfg = {"focusedContentFallbackRounds": threshold}
        guard_cfg.update(extra)
        self.write_fixture(stream=stream, portfolio=portfolio,
                           config={"guard": guard_cfg})

    def audit_rows(self, action: str) -> list[dict]:
        path = self.crew / "agent-log.jsonl"
        if not path.exists():
            return []
        rows = [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [row for row in rows if row.get("action") == action]

    # a/i：阈值触发 + 清空顺序 + 注入成功
    def test_threshold_triggers_clear_and_inject(self):
        self.use_threshold(3)
        self.setup_helm()
        guard = self.make_guard_with_seams()
        self.run_rounds(guard, 2)
        self.assertEqual(self.send_keys_calls, [])
        self.assertEqual(self.state()["count"], 2)

        self.verdict_queue = [CONTENT, EMPTY]
        self.now[0] += 120
        guard.run_once()

        self.assertEqual(self.send_keys_calls,
                         [("pane-helm-1", ("ctrl+a", "ctrl+k"))])
        self.assertEqual(len(self.prompt_calls), 1)
        self.assertIn("guard 叫醒", self.prompt_calls[0][1])
        self.assertEqual(self.state(), {})
        self.assertFalse((self.crew / cg.WAKE_FILE_NAME).exists())
        self.assertEqual(self.audit_rows("content-clear-inject")[0]["count"], 3)

    def test_explicit_rounds_threshold_still_supported(self):
        """T226 契约更新：轮次阈值改为显式 opt-in；默认走 1h 时间阈值。"""
        self.use_threshold(10)
        self.setup_helm()
        guard = self.make_guard_with_seams()
        self.run_rounds(guard, 9)
        self.assertEqual(self.send_keys_calls, [])
        self.verdict_queue = [CONTENT, EMPTY]
        self.now[0] += 120
        guard.run_once()
        self.assertEqual(len(self.send_keys_calls), 1)

    # b/m：无待办不采样、不建状态文件
    def test_no_pending_never_samples(self):
        self.write_fixture(stream=EMPTY_STREAM, portfolio=EMPTY_PORTFOLIO)
        self.setup_helm()
        guard = self.make_guard_with_seams()
        self.run_rounds(guard, 12)
        self.assertEqual(self.send_keys_calls, [])
        self.assertEqual(self.state(), {})

    # d：审批/working/empty/unknown 清零
    def test_pending_ask_resets_streak(self):
        self.use_threshold(3)
        self.setup_helm()
        guard = self.make_guard_with_seams()
        self.run_rounds(guard, 2)
        self.assertEqual(self.state()["count"], 2)
        self.stuck_override = [{"agent": "helm-1", "call_id": "c1"}]
        self.now[0] += 120
        guard.run_once()
        self.assertEqual(self.state(), {})
        self.assertEqual(self.send_keys_calls, [])

    def test_working_status_resets_streak(self):
        self.use_threshold(3)
        self.setup_helm()
        guard = self.make_guard_with_seams()
        self.run_rounds(guard, 2)
        self.setup_helm(status="working")
        self.now[0] += 120
        guard.run_once()
        self.assertEqual(self.state(), {})
        self.assertEqual(self.send_keys_calls, [])

    def test_empty_verdict_never_clears(self):
        """T226 契约更新：可信 empty 不进入清空兜底。"""
        self.use_threshold(3)
        self.setup_helm()
        guard = self.make_guard_with_seams()
        self.run_rounds(guard, 2)
        self.verdict = dict(EMPTY)
        self.now[0] += 120
        guard.run_once()
        self.assertEqual(self.send_keys_calls, [])

    def test_unknown_verdict_enters_degraded_fallback(self):
        """T226 复审 P2-1：unknown 不走旧轮次阈值，直接进入清空复核。"""
        self.use_threshold(0)  # 关闭旧轮次兜底，验证 unknown 自身触发清空
        self.setup_helm()
        guard = self.make_guard_with_seams()
        self.run_rounds(guard, 2)
        self.verdict = dict(UNKNOWN)
        self.now[0] += 120
        guard.run_once()
        self.assertTrue(self.send_keys_calls)
        self.assertIsNotNone(self.state().get("first_blocked_at"))
        self.assertTrue(self.audit_rows("content-degraded-clear-failed"))

    # T226 契约更新：focused 不参与判定，未聚焦同样累计
    def test_unfocused_still_accumulates(self):
        self.use_threshold(10)
        self.setup_helm(focused=False)
        guard = self.make_guard_with_seams()
        self.run_rounds(guard, 9)
        self.assertEqual(self.state()["count"], 9)
        self.assertEqual(self.send_keys_calls, [])

    # e：窗口内续计、超窗清零
    def test_window_resume_and_expire(self):
        self.use_threshold(5)
        self.setup_helm()
        self.now[0] = 10_000.0
        write_file(
            self.crew / cg.CONTENT_STREAK_FILE,
            json.dumps({"helm": "helm-1", "pane_id": "pane-helm-1",
                        "count": 3, "first_at": 9_900.0,
                        "last_at": 9_900.0}))
        guard = self.make_guard_with_seams()
        self.run_rounds(guard, 1)
        self.assertEqual(self.state()["count"], 4)

        self.now[0] += 2_000
        guard.run_once()
        self.assertEqual(self.state()["count"], 1)

    # e：helm/pane 变化清零
    def test_target_change_resets(self):
        self.use_threshold(3)
        self.setup_helm()
        self.now[0] = 1_000.0
        write_file(
            self.crew / cg.CONTENT_STREAK_FILE,
            json.dumps({"helm": "old-helm", "pane_id": "old-pane",
                        "count": 2, "last_at": 990.0}))
        guard = self.make_guard_with_seams()
        self.run_rounds(guard, 1)
        self.assertEqual(self.state()["count"], 1)
        self.assertEqual(self.state()["pane_id"], "pane-helm-1")

    # f：清空残留不注入、保留 wake-file
    def test_clear_failure_keeps_wake_file(self):
        self.use_threshold(3)
        self.setup_helm()
        guard = self.make_guard_with_seams()
        self.run_rounds(guard, 2)
        self.verdict_queue = [CONTENT, CONTENT, CONTENT, CONTENT]
        self.now[0] += 120
        guard.run_once()
        self.assertEqual(len(self.send_keys_calls), 3)  # 1 + 2 次重试
        self.assertEqual(self.prompt_calls, [])
        self.assertTrue((self.crew / cg.WAKE_FILE_NAME).exists())
        self.assertEqual(self.state()["clear_failures"], 1)

    def test_clear_failure_three_times_short_backoff(self):
        """T226 契约更新：连续清空失败改为短退避（300–600s），不再暂停 1h。"""
        self.use_threshold(3)
        self.setup_helm()
        # 默认判定恒 content：每轮采样 content + 3 次清空后仍 content。
        guard = self.make_guard_with_seams()
        self.run_rounds(guard, 5)
        self.assertEqual(self.prompt_calls, [])
        state = self.state()
        self.assertIsNotNone(state.get("degraded_backoff_until"))
        self.assertNotIn("paused_at", state)
        self.assertEqual(state["count"], 0)
        self.assertTrue(self.notify_calls)

    # k：注入失败 → retry_pending；empty 不清零；下一轮绕过冷却重试
    def test_inject_failure_then_retry_without_clear(self):
        self.use_threshold(3)
        self.setup_helm()
        self.prompt_plan = [False, True]
        guard = self.make_guard_with_seams()
        self.run_rounds(guard, 2)
        self.verdict_queue = [CONTENT, EMPTY]
        self.now[0] += 120
        guard.run_once()
        state = self.state()
        self.assertTrue(state["retry_pending"])
        self.assertEqual(state["attempts"], 1)
        self.assertEqual(state["count"], 3)

        self.verdict = dict(EMPTY)
        self.now[0] += 120
        guard.run_once()
        self.assertEqual(self.state(), {})
        self.assertEqual(len(self.send_keys_calls), 1)
        self.assertEqual(len(self.prompt_calls), 2)

    # l/o：连续 3 次注入失败暂停，TTL 后恢复
    def test_three_inject_failures_short_backoff_and_recover(self):
        """T226 契约更新：注入失败不再暂停 1h，改短退避后续试。"""
        # 本用例验证退避；把 1h 强制阈值抬高，避免 force 抢占。
        self.use_threshold(3, forceInjectAfterSeconds=86400)
        self.setup_helm()
        self.prompt_plan = [False, False, False]
        guard = self.make_guard_with_seams()
        self.run_rounds(guard, 2)
        self.verdict_queue = [CONTENT, EMPTY]
        self.now[0] += 120
        guard.run_once()
        self.verdict = dict(EMPTY)
        self.run_rounds(guard, 2)
        state = self.state()
        self.assertIsNotNone(state.get("degraded_backoff_until"))
        self.assertNotIn("paused_at", state)
        self.assertEqual(state["attempts"], 0)
        self.assertTrue(self.notify_calls)

        # 短退避窗内不再注入；输入仍有 content，不能提前解除
        self.verdict = dict(CONTENT)
        calls = len(self.prompt_calls)
        self.now[0] += 300
        guard.run_once()
        self.assertEqual(len(self.prompt_calls), calls)
        self.assertIsNotNone(self.state().get("degraded_backoff_until"))

        # 退避到期恢复采样（从 1 起算）
        self.verdict = dict(CONTENT)
        self.now[0] += cg.DEFAULT_DEGRADED_BACKOFF_SECONDS + 1
        guard.run_once()
        self.assertEqual(self.state()["count"], 1)
        self.assertIsNone(self.state().get("degraded_backoff_until"))

    # P0-1：retry_pending 轮不看 verdict、不再清空、不清零 attempts
    def test_retry_bypasses_clear_even_when_content(self):
        self.use_threshold(3)
        self.setup_helm()
        self.prompt_plan = [False, False, False]
        guard = self.make_guard_with_seams()
        self.run_rounds(guard, 2)
        self.verdict_queue = [CONTENT, EMPTY]
        self.now[0] += 120
        guard.run_once()
        self.assertEqual(len(self.send_keys_calls), 1)
        self.assertEqual(len(self.prompt_calls), 1)
        self.assertEqual(self.state()["attempts"], 1)
        self.assertTrue(self.state()["retry_pending"])

        # retry 轮输入仍被误判 content：直接 prompt，不再清空
        self.verdict = dict(CONTENT)
        for expected in (2, 3):
            self.now[0] += 120
            guard.run_once()
            self.assertEqual(len(self.send_keys_calls), 1)
            self.assertEqual(len(self.prompt_calls), expected)

        rows = self.audit_rows("content-inject-failed")
        self.assertEqual([row["attempts"] for row in rows], [1, 2, 3])
        state = self.state()
        self.assertIsNotNone(state.get("degraded_backoff_until"))
        self.assertEqual(state["attempts"], 0)

    # P1-1：兜底注入成功要把 helm 回执标 done，下一轮不重复叫醒
    def test_success_marks_receipt_done_no_duplicate_next_round(self):
        self.use_threshold(3, stream=EMPTY_STREAM,
                           portfolio=EMPTY_PORTFOLIO)
        self.setup_helm()
        self.now[0] = 1_800_000_000.0
        write_file(
            self.crew / "inbox" / "r1.json",
            json.dumps({"receipt_id": "r1", "from": "builder-1",
                        "to": "helm-1", "status": "done", "kind": "receipt",
                        "ts": "2026-01-01T00:00:00Z"}))
        guard = self.make_guard_with_seams()
        self.run_rounds(guard, 2)
        self.verdict_queue = [CONTENT, EMPTY]
        self.now[0] += 120
        guard.run_once()
        self.assertEqual(len(self.prompt_calls), 1)
        self.assertEqual(len(self.send_keys_calls), 1)

        self.now[0] += 120
        guard.run_once()
        self.assertEqual(len(self.prompt_calls), 1)
        self.assertEqual(len(self.send_keys_calls), 1)
        self.assertEqual(self.state(), {})
        self.assertTrue(guard.unconsumed_woken["receipt|r1"]["done"])

    # P1-2：handoff 是 episode 边界，旧 streak 清零
    def test_handoff_resets_streak(self):
        self.use_threshold(5)
        self.setup_helm()
        self.now[0] = 1_000.0
        write_file(
            self.crew / cg.CONTENT_STREAK_FILE,
            json.dumps({"helm": "helm-1", "pane_id": "pane-helm-1",
                        "count": 3, "last_at": 990.0}))
        guard = self.make_guard_with_seams()
        guard._check_handoff = lambda _agents: {
            "action": "wait", "reason": "换舵窗口"}
        guard.run_once()
        self.assertEqual(self.state(), {})
        self.assertTrue(any(
            row.get("reason") == "handoff"
            for row in self.audit_rows("content-streak-reset")))

    # P1-3：interval > 360 时窗口按 3×interval 放大
    def test_interval_over_360_extends_window(self):
        self.use_threshold(5)
        self.setup_helm()
        self.now[0] = 10_000.0
        write_file(
            self.crew / cg.CONTENT_STREAK_FILE,
            json.dumps({"helm": "helm-1", "pane_id": "pane-helm-1",
                        "count": 3, "last_at": 9_500.0}))
        guard = self.make_guard_with_seams(interval=600)
        guard.run_once()
        self.assertEqual(self.state()["count"], 4)
        latest = self.audit_rows("content-streak")[-1]
        self.assertEqual(latest["interval"], 600)

        self.now[0] += 2_000
        guard.run_once()
        self.assertEqual(self.state()["count"], 1)

    # P1-3：focusedEmptyInject=false 时不累积
    def test_focused_empty_inject_off_does_not_accumulate(self):
        self.use_threshold(3, focusedEmptyInject=False)
        self.setup_helm()
        guard = self.make_guard_with_seams()
        self.run_rounds(guard, 5)
        self.assertEqual(self.state(), {})
        self.assertEqual(self.send_keys_calls, [])

    # m：helm 未读回执也算 wake_pending
    def test_helm_receipt_counts_as_wake_pending(self):
        self.use_threshold(3, stream=EMPTY_STREAM,
                           portfolio=EMPTY_PORTFOLIO)
        self.setup_helm()
        self.now[0] = 1_800_000_000.0
        write_file(
            self.crew / "inbox" / "r1.json",
            json.dumps({"receipt_id": "r1", "from": "builder-1",
                        "to": "helm-1", "status": "done", "kind": "receipt",
                        "ts": "2026-01-01T00:00:00Z"}))
        guard = self.make_guard_with_seams()
        self.run_rounds(guard, 2)
        self.verdict_queue = [CONTENT, EMPTY]
        self.now[0] += 120
        guard.run_once()
        self.assertEqual(len(self.send_keys_calls), 1)
        self.assertEqual(len(self.prompt_calls), 1)
        self.assertIn("未消费回执", self.prompt_calls[0][1])

    # g/n：触发轮只注入一次，不再走普通 _wake
    def test_trigger_round_no_double_wake(self):
        self.use_threshold(3)
        self.setup_helm()
        guard = self.make_guard_with_seams()
        self.run_rounds(guard, 2)
        self.verdict_queue = [CONTENT, EMPTY]
        self.now[0] += 120
        guard.run_once()
        self.assertEqual(len(self.prompt_calls), 1)

    # h：审计只落长度/哈希，不落原文
    def test_audit_does_not_store_raw_preview(self):
        self.use_threshold(3)
        self.setup_helm()
        guard = self.make_guard_with_seams()
        self.run_rounds(guard, 2)
        self.verdict_queue = [CONTENT, EMPTY]
        self.now[0] += 120
        guard.run_once()
        rows = self.audit_rows("content-streak")
        self.assertTrue(rows)
        line = json.dumps(rows[0], ensure_ascii=False)
        self.assertNotIn("secret draft text", line)
        self.assertGreater(rows[0]["preview_len"], 0)
        self.assertEqual(len(rows[0]["preview_hash"]), 12)

    # h：仅 qodercli 生效
    def test_non_qoder_agent_is_inert(self):
        self.use_threshold(3)
        self.setup_helm(kind="claude")
        guard = self.make_guard_with_seams()
        self.run_rounds(guard, 6)
        self.assertEqual(self.state(), {})
        self.assertEqual(self.send_keys_calls, [])

    # dry-run：只审计不动作
    def test_dry_run_does_not_clear_or_inject(self):
        self.use_threshold(3, focusedContentFallbackDryRun=True)
        self.setup_helm()
        guard = self.make_guard_with_seams()
        self.run_rounds(guard, 4)
        self.assertEqual(self.send_keys_calls, [])
        self.assertEqual(self.prompt_calls, [])
        self.assertTrue(self.audit_rows("content-fallback-dry-run"))

    # 开关关闭即回退现状
    def test_feature_disabled_is_inert(self):
        self.use_threshold(3, focusedContentFallback=False)
        self.setup_helm()
        guard = self.make_guard_with_seams()
        self.run_rounds(guard, 6)
        self.assertEqual(self.state(), {})
        self.assertEqual(self.send_keys_calls, [])


if __name__ == "__main__":
    unittest.main()
