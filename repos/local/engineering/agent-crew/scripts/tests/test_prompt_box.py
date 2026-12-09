#!/usr/bin/env python3
"""crew_prompt_box 占位符/降级判定回归（FB-028/T37）。

运行：python3 scripts/tests/test_prompt_box.py

样例来自 2026-12-09 实机 pane visible 捕获（qoder TUI wQ:p1MT / wQ:p1ME），
不是构造的理想文本：qoder 输入框上边框带标题、下边框可能滚出可见区、
状态栏在输入框下方。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import crew_prompt_box as pb  # noqa: E402

QODER_EMPTY_FULL = "\n".join([
    "  上一轮输出……",
    "─────────────── case-zhiwan-reviewer-s3 ─",
    " *   输入消息或 @path/to/file",
    "─────────────────────────────────────────",
    "[DeepSeek-Flash]  ctx 83.5k/1M  📦 CASE_…",
])

# 下边框滚出可见区时的真实布局：最后两条边框是提示区分隔线 + 输入框上边框。
QODER_EMPTY_BOTTOM_CUT = "\n".join([
    "─────────────────────────────────────────",
    " YOLO 按 Shift+Tab 切换到自动模式",
    "",
    "  3 个 AGENTS.md 文件 · 77 个 skill",
    "──────────── helm-case_zhiwan-15-1-4-11 ─",
    " *   输入消息或 @path/to/file",
])

QODER_DRAFT_BOTTOM_CUT = "\n".join([
    "─────────────────────────────────────────",
    " YOLO 按 Shift+Tab 切换到自动模式",
    "",
    "  3 个 AGENTS.md 文件 · 77 个 skill",
    "──────────── helm-case_zhiwan-15-1-4-11 ─",
    " * 重启 guard 让修复生效",
])

# 末行是状态栏、输入行在其上方（audit 23:51 degraded_no_prompt_mark 形态）。
QODER_TAIL_STATUS = "\n".join([
    " *   输入消息或 @path/to/file",
    "─────────────────────────────────────────",
    "[DeepSeek-Flash]  ctx 83.5k/1M  📦 CASE_…",
])

QODER_NO_MARK = "\n".join([
    "  3 个 AGENTS.md 文件 · 77 个 skill",
    "[DeepSeek-Flash]  ctx 83.5k/1M  📦 CASE_…",
])

# 占位行没有输入标记（极少见），也必须按占位判空。
QODER_BARE_PLACEHOLDER = "\n".join([
    "上一轮输出",
    "  输入消息或 @path/to/file",
])

CLAUDE_EMPTY = "\n".join([
    "──────────────────────────────",
    "❯",
    "──────────────────────────────",
    "  [deepseek/…]  ctx 129k/1M  📦 crew-orchestrator",
    "  ⏵⏵ bypass permissions on (shift+tab to cycle)",
])

CLAUDE_DRAFT = CLAUDE_EMPTY.replace("\n❯\n", "\n❯ hello\n")


def _qoder_explain():
    return {
        "agent": "qodercli",
        "manifest_version": "2026.06.10.1",
        "state": "idle",
        "matched_rule": None,
        "visible_blocker": False,
        "visible_working": False,
        "screen_detection_skipped": False,
        "warning": None,
    }


def _claude_explain(preview=""):
    return {
        "agent": "claude",
        "manifest_version": "2026.10.11.1",
        "state": "idle",
        "matched_rule": {"id": "live_prompt_box"},
        "live_prompt_box": {
            "matched": True,
            "state": "matched",
            "evidence": {"region_bytes": 0, "region_preview": preview},
        },
        "visible_blocker": False,
        "visible_working": False,
        "screen_detection_skipped": False,
        "warning": None,
    }


def _agents(name="wQ:p1ME"):
    return [{"name": "helm-case_zhiwan-15-1-4-11", "pane_id": name}]


class PlaceholderMatchTest(unittest.TestCase):
    def test_placeholder_variants_are_empty(self):
        for text in (
            "输入消息或 @path/to/file",
            "输入消息或@path/to/file",
            "\u00a0输入消息或\u00a0@path/to/file",
            "输入消息或\u3000@path/to/file",
            "*   输入消息或 @path/to/file",
            "❯ 输入消息或 @path/to/file",
            "Type your message",
            "type your message…",
        ):
            with self.subTest(text=text):
                self.assertTrue(pb._is_placeholder(pb._normalize_region(text)))

    def test_real_text_is_not_placeholder(self):
        for text in (
            "重启 guard 让修复生效",
            "输入消息或在吗",  # 仅共享「输入消息或」不算占位
            "❯",
            "*",
            "",
        ):
            with self.subTest(text=text):
                self.assertFalse(pb._is_placeholder(pb._normalize_region(text)))


class VisibleBodyStateTest(unittest.TestCase):
    def test_qoder_placeholder_full_layout_empty(self):
        self.assertEqual(pb._visible_body_state(QODER_EMPTY_FULL)[0], "empty")

    def test_qoder_placeholder_bottom_border_cut_empty(self):
        verdict, reason = pb._visible_body_state(QODER_EMPTY_BOTTOM_CUT)
        self.assertEqual((verdict, reason), ("empty", "cross_check_placeholder"))

    def test_qoder_real_draft_bottom_border_cut_content(self):
        verdict, _ = pb._visible_body_state(QODER_DRAFT_BOTTOM_CUT)
        self.assertEqual(verdict, "content")

    def test_claude_marker_empty_and_draft(self):
        self.assertEqual(pb._visible_body_state(CLAUDE_EMPTY)[0], "empty")
        self.assertEqual(pb._visible_body_state(CLAUDE_DRAFT)[0], "content")

    def test_hint_gate_unknown(self):
        text = CLAUDE_EMPTY + "\n  esc to cancel"
        self.assertEqual(pb._visible_body_state(text),
                         ("unknown", "cross_check_hint:esc to cancel"))


class DegradedStateTest(unittest.TestCase):
    def _state(self, visible, explain=None):
        return pb.prompt_box_state(
            "helm-case_zhiwan-15-1-4-11",
            explain_fn=lambda _t: explain or _qoder_explain(),
            agents_fn=_agents,
            pane_read_fn=lambda _p: visible,
        )

    def test_placeholder_bottom_cut_allows_inject(self):
        result = self._state(QODER_EMPTY_BOTTOM_CUT)
        self.assertEqual(result["verdict"], "empty")
        self.assertEqual(result["evidence"]["cross_check"],
                         "degraded:cross_check_placeholder")

    def test_real_draft_rejects(self):
        result = self._state(QODER_DRAFT_BOTTOM_CUT)
        self.assertEqual(result["verdict"], "content")

    def test_status_bar_last_line_not_deadlock(self):
        # audit 23:51 形态：边框不足两条、末行是状态栏，输入行在窗口内。
        result = self._state(QODER_TAIL_STATUS)
        self.assertEqual(result["verdict"], "empty")

    def test_bare_placeholder_without_marker_empty(self):
        result = self._state(QODER_BARE_PLACEHOLDER)
        self.assertEqual(result["verdict"], "empty")

    def test_unjudgeable_stays_unknown(self):
        result = self._state(QODER_NO_MARK)
        self.assertEqual(result["verdict"], "unknown")
        self.assertEqual(result["reason"], pb.DEGRADED_UNKNOWN_REASON)

    def test_non_idle_state_stays_unknown(self):
        explain = dict(_qoder_explain(), state="busy")
        result = self._state(QODER_EMPTY_BOTTOM_CUT, explain)
        self.assertEqual((result["verdict"], result["reason"]),
                         ("unknown", "state_busy"))


class NormalPathTest(unittest.TestCase):
    """claude（live_prompt_box 可用）分支行为不变。"""

    def _state(self, visible, preview=""):
        return pb.prompt_box_state(
            "wQ:p1ME",
            explain_fn=lambda _t: _claude_explain(preview),
            agents_fn=_agents,
            pane_read_fn=lambda _p: visible,
        )

    def test_empty_allows(self):
        result = self._state(CLAUDE_EMPTY)
        self.assertEqual((result["verdict"], result["reason"]),
                         ("empty", "empty_input"))

    def test_draft_rejects_by_preview(self):
        result = self._state(CLAUDE_EMPTY, preview="draft")
        self.assertEqual((result["verdict"], result["reason"]),
                         ("content", "preview_non_empty"))

    def test_draft_rejects_by_cross_check(self):
        result = self._state(CLAUDE_DRAFT)
        self.assertEqual((result["verdict"], result["reason"]),
                         ("content", "cross_check_content"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
