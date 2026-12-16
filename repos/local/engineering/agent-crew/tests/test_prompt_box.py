#!/usr/bin/env python3
"""crew_prompt_box 占位符/降级判定回归（FB-028/T37）。

运行：python3 -m pytest tests/test_prompt_box.py

样例来自 2026-12-09/10 实机 pane visible 捕获（qoder TUI wQ:p1MT / wQ:p1ME /
wQ:p1QT / wQ:p1RS），不是构造的理想文本：qoder 输入框上边框带标题、
下边框可能滚出可见区、状态栏在输入框下方、重绘帧可能暂未画出输入行。
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from crew_cli.core import prompt_box as pb  # noqa: E402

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

# 2026-12-10 实机捕获 wQ:p1QT（planner，聚焦空闲、输入区空、带标题上边框）。
QODER_REAL_EMPTY = "\n".join([
    " ● 3 scheduled tasks found — /crontab to",
    "   view and claim.",
    "",
    "                          按 ? 查看快捷键",
    "─────────────────────────────────────────",
    " YOLO 按 Shift+Tab 切换到自动模式",
    "",
    "  3 个 AGENTS.md 文件 · 77 个 skill",
    "─────────────────── case-zhiwan-planner ─",
    " *   输入消息或 @path/to/file",
    "─────────────────────────────────────────",
    "[DeepSeek-Flash]  ctx --  📦 CASE_ZHIWAN…",
])

# 2026-12-10 实机捕获 wQ:p1RS（helm，框内有真实草稿，不得注入）。
QODER_REAL_DRAFT = "\n".join([
    "─────────────────────────────────────────",
    " YOLO 按 Shift+Tab 切换到自动模式",
    "",
    "  3 个 AGENTS.md 文件 · 77 个 skill",
    "────── helm-case_zhiwan-15-1-4-11-2-2-2 ─",
    " * 只撤上游，CASE 当前项目仍改，重启 T40",
    "─────────────────────────────────────────",
    "[DeepSeek-Flash]  ctx 211k/1M  📦 CASE_Z…",
])

# T37 重绘帧：下边框滚出可见区 + 输入行尚未画出，框外只剩 chrome/输出。
QODER_REDRAW_FRAME = "\n".join([
    " ● 3 scheduled tasks found — /crontab to",
    "   view and claim.",
    "",
    "                          按 ? 查看快捷键",
    "─────────────────────────────────────────",
    " YOLO 按 Shift+Tab 切换到自动模式",
    "",
    "  3 个 AGENTS.md 文件 · 77 个 skill",
    "─────────────────── case-zhiwan-planner ─",
])

# 重绘中间态：状态栏先于输入行画出，同样不得把状态栏当草稿。
QODER_REDRAW_STATUS = "\n".join([
    "─────────────────────────────────────────",
    " YOLO 按 Shift+Tab 切换到自动模式",
    "",
    "  3 个 AGENTS.md 文件 · 77 个 skill",
    "─────────────────── case-zhiwan-planner ─",
    "[DeepSeek-Flash]  ctx --  📦 CASE_ZHIWAN…",
])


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

    def test_qoder_real_empty_screen_empty(self):
        verdict, reason = pb._visible_body_state(QODER_REAL_EMPTY)
        self.assertEqual((verdict, reason), ("empty", "cross_check_placeholder"))

    def test_qoder_real_draft_screen_content(self):
        self.assertEqual(pb._visible_body_state(QODER_REAL_DRAFT)[0], "content")

    def test_qoder_redraw_frame_bottom_cut_empty(self):
        # 框外有 chrome/输出、框内尚未画出输入行：不能把框外当草稿（T37）。
        self.assertEqual(pb._visible_body_state(QODER_REDRAW_FRAME)[0], "empty")

    def test_qoder_redraw_status_before_input_empty(self):
        self.assertEqual(pb._visible_body_state(QODER_REDRAW_STATUS)[0], "empty")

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

    def test_real_empty_screen_allows_inject(self):
        result = self._state(QODER_REAL_EMPTY)
        self.assertEqual(result["verdict"], "empty")
        self.assertNotIn("screen_sample", result["evidence"])

    def test_redraw_frame_allows_inject(self):
        result = self._state(QODER_REDRAW_FRAME)
        self.assertEqual(result["verdict"], "empty")
        self.assertEqual(result["evidence"]["cross_check"],
                         "degraded:cross_check_empty")

    def test_placeholder_bottom_cut_allows_inject(self):
        result = self._state(QODER_EMPTY_BOTTOM_CUT)
        self.assertEqual(result["verdict"], "empty")
        self.assertEqual(result["evidence"]["cross_check"],
                         "degraded:cross_check_placeholder")

    def test_real_draft_rejects(self):
        result = self._state(QODER_REAL_DRAFT)
        self.assertEqual(result["verdict"], "content")
        self.assertIn("只撤上游", result["evidence"]["screen_sample"])

    def test_real_draft_bottom_cut_rejects(self):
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
        self.assertIn("screen_sample", result["evidence"])

    def test_non_idle_state_stays_unknown(self):
        explain = dict(_qoder_explain(), state="busy")
        result = self._state(QODER_EMPTY_BOTTOM_CUT, explain)
        self.assertEqual((result["verdict"], result["reason"]),
                         ("unknown", "state_busy"))


class AuditSampleTest(unittest.TestCase):
    """T37：skip 判定的审计带 ≤2KB 有界屏样，下次误判可直接定因。"""

    def test_skip_audit_keeps_bounded_screen_sample(self):
        long_draft = QODER_REAL_DRAFT + "\n" + "\n".join(
            f"  草稿第 {index} 行 " + "x" * 80 for index in range(60))
        result = pb.prompt_box_state(
            "helm-case_zhiwan-15-1-4-11",
            explain_fn=lambda _t: _qoder_explain(),
            agents_fn=_agents,
            pane_read_fn=lambda _p: long_draft,
        )
        with tempfile.TemporaryDirectory() as crew:
            pb.audit(Path(crew), "helm-case_zhiwan-15-1-4-11", result, "skip")
            row = json.loads(
                (Path(crew) / pb.AUDIT_NAME).read_text(encoding="utf-8"))
        sample = row["screen_sample"]
        self.assertLessEqual(len(sample.encode("utf-8")),
                             pb.SCREEN_SAMPLE_BYTES)
        self.assertTrue(sample.endswith("x" * 80))
        self.assertEqual(row["verdict"], "content")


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
