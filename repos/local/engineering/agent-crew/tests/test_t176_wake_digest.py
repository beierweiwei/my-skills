#!/usr/bin/env python3
"""T176 A1：guard 叫醒 5 分钟窗口聚合（digest）。

覆盖：窗口内只 hold、窗口满合并一条、同 key 去重、跨调用持久化、
urgent 清空、坏状态 fail-safe、Guard 接线（窗口内 0 次通知，满后 1 次）。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

from crew_cli.guard import wake_digest as gwd  # noqa: E402


def _load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cg = _load("crew_guard_t176", "crew-guard.py")

NOW = 1_800_000_000.0


class DigestWindowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="t176-digest-"))
        self.crew = self.tmp / "crew"
        self.crew.mkdir(parents=True, exist_ok=True)

    def test_holds_until_window_then_merges_once(self):
        self.assertIsNone(gwd.hold(self.crew, [("k1", "事件一")], NOW, 300))
        self.assertIsNone(gwd.hold(self.crew, [("k2", "事件二")], NOW + 240, 300))
        digest = gwd.hold(self.crew, [("k3", "事件三")], NOW + 300, 300)
        self.assertIsNotNone(digest)
        stamp = datetime.fromtimestamp(NOW + 300).strftime("%m-%d %H:%M")
        self.assertEqual(
            f"guard 叫醒：{stamp} · 5 分钟聚合 3 条事件",
            digest.splitlines()[0])
        self.assertIn("3 条事件", digest)
        self.assertEqual(["- 事件一", "- 事件二", "- 事件三"],
                         digest.splitlines()[1:])
        for text in ("事件一", "事件二", "事件三"):
            self.assertIn(text, digest)
        # 已清空：下一轮重新起窗
        self.assertIsNone(gwd.hold(self.crew, [("k4", "事件四")], NOW + 301, 300))

    def test_first_line_uses_wake_now_local(self):
        # 首行时间取「触发 digest 的 now」，而非首事件时间。
        gwd.hold(self.crew, [("k1", "事件一")], NOW, 300)
        digest = gwd.hold(self.crew, [("k2", "事件二")], NOW + 300, 300)
        self.assertIsNotNone(digest)
        stamp = datetime.fromtimestamp(NOW + 300).strftime("%m-%d %H:%M")
        self.assertEqual(
            f"guard 叫醒：{stamp} · 5 分钟聚合 2 条事件",
            digest.splitlines()[0])
        self.assertEqual(["- 事件一", "- 事件二"], digest.splitlines()[1:])

    def test_same_key_deduped(self):
        gwd.hold(self.crew, [("same", "同一事件")], NOW, 300)
        gwd.hold(self.crew, [("same", "同一事件")], NOW + 60, 300)
        digest = gwd.hold(self.crew, [("same", "同一事件")], NOW + 300, 300)
        self.assertIn("1 条事件", digest)

    def test_state_persisted_between_calls(self):
        gwd.hold(self.crew, [("k1", "事件一")], NOW, 300)
        # 重新读取文件（无进程内共享状态）
        state = json.loads((self.crew / gwd.DIGEST_FILE).read_text(encoding="utf-8"))
        self.assertEqual(1, len(state["events"]))

    def test_clear_empties_buffer(self):
        gwd.hold(self.crew, [("k1", "事件一")], NOW, 300)
        self.assertEqual(1, gwd.clear(self.crew, "urgent"))
        self.assertIsNone(gwd.hold(self.crew, [("k2", "事件二")], NOW + 1, 300))

    def test_bad_state_failsafe(self):
        (self.crew / gwd.DIGEST_FILE).write_text("{broken", encoding="utf-8")
        self.assertIsNone(gwd.hold(self.crew, [("k1", "事件一")], NOW, 300))


class GuardWiringTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="t176-digest-guard-"))
        self.root = self.tmp / "proj"
        self.crew = self.root / ".git" / "crew"
        self.crew.mkdir(parents=True, exist_ok=True)
        self.now = [NOW]
        self.notify_calls: list[tuple[str, str]] = []
        self.prompt_calls: list[tuple[str, str]] = []

    def make_guard(self):
        return cg.Guard(
            root=self.root, crew_dir=self.crew, helm="crew-helm-live",
            clock=lambda: self.now[0], list_agents=lambda: [],
            list_panes=lambda: [{"pane_id": "wQ:p1", "focused": False}],
            prompt=lambda name, message: (
                self.prompt_calls.append((name, message)) or True),
            notify=lambda title, body: (
                self.notify_calls.append((title, body)) or True),
            stuck_detect=lambda agents, now: [],
            pause=lambda _seconds: None, log_fn=lambda _line: None,
        )

    def ctx(self) -> dict:
        return {
            "blocked": [], "stuck": [], "approval_due": [],
            "pending_idle": True, "fast_wake": False, "due_edges": [],
            "approval_repeat_due": False, "finished_seqs": {},
            "display_due_edges": [],
        }

    def guard_cfg(self) -> dict:
        return {
            "wakeDigestMinutes": 5, "wakeCooldownMinutes": 10,
            "pendingHeartbeatMinutes": 15, "blockedRepeatMinutes": 15,
            "approvalRepeatMinutes": 30,
        }

    def test_window_holds_then_injects_once(self):
        guard = self.make_guard()
        # T233：主唤醒判定归引擎；显式注入空输入 verdict 走真实注入路径。
        guard.wake_input_verdict = {"verdict": "empty", "reason": "test",
                                    "evidence": {}}
        result = {"woke": False}
        guard._wake_or_skip(result, self.ctx(), "worker 完成待核收（1 条）", [],
                            self.guard_cfg(), [], self.now[0])
        self.assertEqual([], self.prompt_calls)
        self.assertFalse(result["woke"])
        self.now[0] += 300
        result2 = {"woke": False}
        guard._wake_or_skip(result2, self.ctx(), "worker 完成待核收（1 条）", [],
                            self.guard_cfg(), [], self.now[0])
        self.assertEqual(1, len(self.prompt_calls))
        self.assertTrue(result2["woke"])
        self.assertIn("1 条事件", self.prompt_calls[0][1])

    def test_window_flushes_without_new_reason(self):
        """T332：聚合缓冲到期后无新 reason 也必须补发，不得静默吞掉。"""
        guard = self.make_guard()
        guard.wake_input_verdict = {"verdict": "empty", "reason": "test",
                                    "evidence": {}}
        result = {"woke": False}
        guard._wake_or_skip(result, self.ctx(), "worker ctx 超阈值：w1 40%", [],
                            self.guard_cfg(), [], self.now[0])
        self.assertEqual([], self.prompt_calls)
        self.assertFalse(result["woke"])
        self.now[0] += 300
        result2 = {"woke": False}
        guard._flush_pending_digest(
            result2, self.ctx(), [], self.guard_cfg(), self.now[0])
        self.assertEqual(1, len(self.prompt_calls))
        self.assertTrue(result2["woke"])
        self.assertIn("1 条事件", self.prompt_calls[0][1])
        self.assertIn("worker ctx 超阈值", self.prompt_calls[0][1])

    def test_urgent_clears_buffer(self):
        guard = self.make_guard()
        guard.wake_mode = "notify"
        guard.wake_input_verdict = {"verdict": "empty", "reason": "test",
                                    "evidence": {}}
        # 先普通事件入缓冲
        guard._wake_or_skip({"woke": False}, self.ctx(), "worker 完成待核收", [],
                            self.guard_cfg(), [], self.now[0])
        # urgent（blocked）叫醒即时且清空缓冲
        blocked_ctx = self.ctx()
        blocked_ctx["blocked"] = [{"name": "w1", "agent_status": "blocked",
                                   "pane_id": "wQ:p2"}]
        guard._wake_or_skip({"woke": False}, blocked_ctx, "worker 卡住（blocked）",
                            [], self.guard_cfg(), [], self.now[0] + 1)
        self.assertEqual(1, len(self.prompt_calls))
        self.assertFalse((self.crew / gwd.DIGEST_FILE).exists() and
                         json.loads((self.crew / gwd.DIGEST_FILE).read_text(
                             encoding="utf-8")).get("events"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
