#!/usr/bin/env python3
"""T226：guard 对 degraded/unknown 输入区判定走清空复核 + 短退避。

覆盖：
- degraded content → 清空 → 复核 empty → 注入；
- degraded/unknown 清空失败 → 短退避 300–600s + 升级通知（不暂停 1h）；
- 审计记录清空方法（keys/耗时/verdict）与 screen_sample；
- raamgate web 客户端 CASE 12:24–12:36 屏样（脱敏）判空回归。
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import crew_prompt_box as pb  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_crew_guard import GuardTestBase, cg, write_file  # noqa: E402

DEGRADED = {"verdict": "content", "reason": "cross_check_content",
            "degraded": True, "samples": 1,
            "evidence": {"degraded_from": "schema_missing",
                         "screen_sample": "…suggestion…"}}
UNKNOWN = {"verdict": "unknown", "reason": "schema_unknown_degraded",
           "degraded": True, "samples": 1,
           "evidence": {"degraded_from": "schema_missing"}}
EMPTY = {"verdict": "empty", "reason": "degraded_last_line_empty",
         "degraded": True, "samples": 1,
         "evidence": {"degraded_from": "schema_missing"}}
TRUSTED_EMPTY = {"verdict": "empty", "reason": "empty_input",
                 "samples": 2, "evidence": {}}

# raamgate web 客户端 CASE 12:24–12:36 屏样（脱敏）：空输入框渲染为建议文案。
RAAMGATE_SCREEN = (
    "历史输出：\n"
    "   - [P0] 示例任务 19:35\n"
    "   - [P1] 示例文档 10% 19:59\n"
    "\n"
    "─────────────────────────────────────────\n"
    " YOLO 按 Shift+Tab 切换到自动模式\n"
    "\n"
    "  3 个 AGENTS.md 文件 · 7 个 skill\n"
    "─────── helm-x ─\n"
    " * 示例建议动作 a–f\n"
    "─────────────────────────────────────────\n"
    "[DeepSeek-Flash]  ctx 330k/1M  📦 X\n")


class DegradedFallbackTest(GuardTestBase):
    def setUp(self):
        super().setUp()
        self.verdicts: list[dict] = []
        self.send_keys_calls: list[tuple[str, tuple[str, ...]]] = []
        self.send_keys_ok = True

    def sample(self, _target: str) -> dict:
        if self.verdicts:
            return dict(self.verdicts.pop(0))
        return dict(DEGRADED)

    def fake_send_keys(self, pane: str, keys: tuple[str, ...]) -> bool:
        self.send_keys_calls.append((pane, tuple(keys)))
        return self.send_keys_ok

    def setup_helm(self, *, focused: bool = True) -> None:
        self.agents = [
            {"name": "helm-1", "agent": "qodercli", "agent_status": "idle"},
            {"name": "worker-1", "agent": "claude", "agent_status": "idle"},
        ]
        self.panes = [{"pane_id": "pane-helm-1", "focused": focused}]

    def make_guard_with_seams(self, **overrides):
        kwargs = dict(
            prompt_box_state=self.sample,
            send_keys=self.fake_send_keys,
            stuck_detect=lambda _agents, _now: [],
        )
        kwargs.update(overrides)
        guard = self.make_guard(**kwargs)
        guard._focused_empty_verdict = lambda: dict(
            self.verdicts[0] if self.verdicts else DEGRADED)
        return guard

    def state(self) -> dict:
        path = self.crew / cg.CONTENT_STREAK_FILE
        if not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))

    def audit_rows(self, action: str) -> list[dict]:
        path = self.crew / "agent-log.jsonl"
        if not path.exists():
            return []
        rows = [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [row for row in rows if row.get("action") == action]

    def test_degraded_clear_empty_injects(self):
        self.write_fixture()
        self.setup_helm()
        self.verdicts = [DEGRADED, TRUSTED_EMPTY]
        guard = self.make_guard_with_seams()
        guard.run_once()
        self.assertEqual(1, len(self.prompt_calls))
        self.assertEqual({}, self.state())

    def test_degraded_clear_failed_short_backoff(self):
        self.write_fixture()
        self.setup_helm()
        self.verdicts = [DEGRADED]
        self.send_keys_ok = False
        guard = self.make_guard_with_seams()
        self.now[0] = 1_000.0
        guard.run_once()
        self.assertEqual([], self.prompt_calls)
        state = self.state()
        until = state["degraded_backoff_until"]
        self.assertGreaterEqual(until - self.now[0],
                                cg.DEGRADED_BACKOFF_MIN)
        self.assertLessEqual(until - self.now[0], cg.DEGRADED_BACKOFF_MAX)
        self.assertTrue(any("不可信" in title or "短退避" in body
                            for title, body in self.notify_calls))
        rows = self.audit_rows("content-degraded-clear-failed")
        self.assertTrue(rows)
        attempts = rows[-1]["clear_attempts"]
        keys = [item["keys"] for item in attempts]
        self.assertIn("ctrl+a+ctrl+k", keys)
        self.assertIn("ctrl+u", keys)
        self.assertTrue(all("elapsed_ms" in item for item in attempts))

    def test_unknown_clear_failure_also_short_backoff(self):
        self.write_fixture()
        self.setup_helm()
        self.verdicts = [UNKNOWN]
        self.send_keys_ok = False
        guard = self.make_guard_with_seams()
        guard.run_once()
        self.assertEqual([], self.prompt_calls)
        self.assertIn("degraded_backoff_until", self.state())

    def test_degraded_empty_injects(self):
        """T226 返工：empty（即便 degraded）就是输入为空，直接注入，不清空。"""
        self.write_fixture()
        self.setup_helm()
        self.verdicts = [EMPTY]
        guard = self.make_guard_with_seams()
        guard.focused_empty_inject = True
        agents = [self.agent_entry(agent) for agent in self.agents]
        result = guard._wake("guard 叫醒：测试", agents)
        self.assertEqual("prompt", result)
        self.assertEqual([], self.send_keys_calls)
        self.assertEqual(1, len(self.prompt_calls))

    def test_focused_true_does_not_block_fallback(self):
        self.write_fixture()
        self.setup_helm(focused=True)
        self.verdicts = [DEGRADED, TRUSTED_EMPTY]
        guard = self.make_guard_with_seams()
        guard.run_once()
        self.assertEqual(1, len(self.prompt_calls))

    def test_degraded_dry_run_no_clear_inject(self):
        """T226 P2-2：dry-run 只审计，不清空/不注入。"""
        self.write_fixture(
            config={"guard": {"focusedContentFallbackDryRun": True}})
        self.setup_helm()
        self.verdicts = [DEGRADED]
        guard = self.make_guard_with_seams()
        guard.run_once()
        self.assertEqual([], self.send_keys_calls)
        self.assertEqual([], self.prompt_calls)
        self.assertTrue(self.audit_rows("content-degraded-dry-run"))

    def test_force_dry_run_no_clear_inject(self):
        self.write_fixture(config={"guard": {
            "focusedContentFallbackDryRun": True,
            "forceInjectAfterSeconds": 3600}})
        self.setup_helm()
        self.now[0] = 10_000.0
        write_file(
            self.crew / cg.CONTENT_STREAK_FILE,
            json.dumps({"helm": "helm-1", "pane_id": "pane-helm-1",
                        "first_blocked_at": 6_400.0, "last_at": 9_990.0}))
        self.verdicts = [DEGRADED]
        guard = self.make_guard_with_seams()
        guard.run_once()
        self.assertEqual([], self.send_keys_calls)
        self.assertEqual([], self.prompt_calls)
        self.assertTrue(self.audit_rows("content-force-dry-run"))

    def test_wake_degraded_dry_run_no_clear_inject(self):
        self.write_fixture(
            config={"guard": {"focusedContentFallbackDryRun": True}})
        self.setup_helm()
        self.verdicts = [DEGRADED]
        guard = self.make_guard_with_seams()
        guard.focused_empty_inject = True
        guard.content_fallback_dry_run = True
        agents = [self.agent_entry(agent) for agent in self.agents]
        result = guard._wake("guard 叫醒：测试", agents)
        self.assertEqual("wake-file", result)
        self.assertEqual([], self.send_keys_calls)
        self.assertEqual([], self.prompt_calls)
        self.assertTrue(self.audit_rows("content-degraded-dry-run"))

    def test_wake_notify_once_without_streak(self):
        """T226 P2-4：无 streak 时升级通知也要持久去重（fallback 关闭场景）。"""
        self.write_fixture()
        self.setup_helm()
        self.verdicts = [DEGRADED]
        self.send_keys_ok = False
        guard = self.make_guard_with_seams()
        guard.focused_empty_inject = True
        agents = [self.agent_entry(agent) for agent in self.agents]
        guard._wake("guard 叫醒：测试", agents)
        guard._wake("guard 叫醒：测试", agents)
        notices = [call for call in self.notify_calls
                   if "不可信" in call[0]]
        self.assertEqual(1, len(notices))
        self.assertTrue((self.crew / cg.DEGRADED_NOTIFY_FILE).is_file())

    def test_raamgate_web_screen_is_degraded(self):
        agents = [{"name": "helm-x", "pane_id": "wR:pX",
                   "revision": 1, "state_change_seq": 5}]
        explain = {
            "agent": "qodercli",
            "manifest_version": "2026.06.10.1",
            "state": "idle",
            "matched_rule": None,
            "evaluated_rules": [],
        }
        out = pb.prompt_box_state(
            "helm-x", explain_fn=lambda _t: explain,
            agents_fn=lambda: agents,
            pane_read_fn=lambda _p: RAAMGATE_SCREEN)
        self.assertEqual("content", out["verdict"])
        self.assertEqual("cross_check_content", out["reason"])
        self.assertTrue(out.get("degraded"))
        self.assertTrue(pb.is_degraded(out))
        self.assertEqual("schema_missing", out["evidence"]["degraded_from"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
