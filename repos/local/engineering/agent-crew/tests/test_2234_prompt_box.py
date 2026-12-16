#!/usr/bin/env python3
"""crew_prompt_box：总舵输入区检测（D7 2026-11-28）。

覆盖：
① 主判据夹具：空 / 单行草稿 / 多行粘贴 / working / blocked / 菜单 / 字段缺失 /
   preview 截断 / region_bytes 异常 / explain 异常 / manifest 版本不参与判定；
   T210：qodercli（无 live_prompt_box 规则）与未知 agent 类型走读屏降级；
② 交叉校验：pane visible body 非空 → content；边框缺失 → unknown；提示词 → unknown；
③ 双采样：两采均空且状态序号不变 → empty；序号变化 → unknown；第二采非空 → content；
④ 配置开关默认 false、严格布尔；审计字段落盘；漂移告警一次性。
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from crew_cli.core import prompt_box as pb  # noqa: E402

MANIFEST = pb.EXPECTED_MANIFEST_VERSION
AGENTS = [{"name": "helm-x", "pane_id": "wR:pX",
           "revision": 1, "state_change_seq": 5}]
EMPTY_SCREEN = "历史输出\n────\n❯\n────\n  status bar\n"
DRAFT_SCREEN = "历史输出\n────\n❯ 正在写的内容\n────\n  status bar\n"
# T210：qoder TUI 实测结构——上边框带标题，提示行在框外，输入标记为 `*`。
QODER_EMPTY_SCREEN = (
    "历史输出\n"
    "─────────────────────────────────────\n"
    " YOLO 按 Shift+Tab 切换到自动模式\n"
    "──────────────── helm-x ─\n"
    " *   输入消息或 @path/to/file\n"
    "─────────────────────────────────────\n"
    " [status] ctx 1k/1M\n")
QODER_DRAFT_SCREEN = QODER_EMPTY_SCREEN.replace(
    " *   输入消息或 @path/to/file", " * 草稿内容")


def explain(**over) -> dict:
    rule = {
        "id": over.pop("rule_id", "live_prompt_box"),
        "matched": over.pop("matched", True),
        "state": over.pop("rule_state", "idle"),
        "priority": 950,
        "region": "prompt_box_body",
        "evidence": {
            "region_bytes": over.pop("region_bytes", 4),
            "region_preview": over.pop("preview", "❯\n"),
        },
    }
    data = {
        "agent": over.pop("agent", "claude"),
        "manifest_version": over.pop("manifest", MANIFEST),
        "state": over.pop("state", "idle"),
        "matched_rule": {"id": rule["id"], "priority": rule["priority"],
                         "region": rule["region"], "state": rule["state"]},
        "visible_blocker": over.pop("blocker", False),
        "visible_working": over.pop("working", False),
        "screen_detection_skipped": over.pop("skipped", False),
        "warning": over.pop("warning", None),
        "evaluated_rules": [rule],
    }
    data.update(over)
    return data


def qoder_explain() -> dict:
    """qodercli 实测结构：无 live_prompt_box 规则、matched_rule 为 null。"""
    return {
        "agent": "qodercli",
        "manifest_version": "2026.06.10.1",
        "cached_remote_version": "2026.06.10.1",
        "state": "idle",
        "matched_rule": None,
        "evaluated_rules": [],
        "fallback_reason": "default_known_agent_idle_fallback",
    }


def state(data=None, screen=EMPTY_SCREEN, agents=None) -> dict:
    return pb.prompt_box_state(
        "helm-x",
        explain_fn=lambda _t: data if data is not None else explain(),
        agents_fn=lambda: agents if agents is not None else AGENTS,
        pane_read_fn=lambda _p: screen)


class VerdictFixturesTest(unittest.TestCase):
    def test_empty(self):
        out = state()
        self.assertEqual("empty", out["verdict"])
        self.assertEqual(4, out["evidence"]["region_bytes"])

    def test_single_line_draft_is_content(self):
        out = state(explain(preview="❯ 写了一半", region_bytes=12),
                    screen=DRAFT_SCREEN)
        self.assertEqual("content", out["verdict"])

    def test_multiline_paste_is_content(self):
        preview = ("❯\xa0[Pasted text #1 +44 lines] …[Pasted\n"
                   "  text #2 +3 lines] …")
        out = state(explain(preview=preview, region_bytes=184),
                    screen=DRAFT_SCREEN)
        self.assertEqual("content", out["verdict"])

    def test_working_rule_never_empty(self):
        out = state(explain(state="working", rule_id="osc_title_working"))
        self.assertEqual("unknown", out["verdict"])
        self.assertIn("state_working", out["reason"])

    def test_blocked_rule_never_empty(self):
        out = state(explain(rule_id="bash_permission_prompt",
                            blocker=True, state="blocked"))
        self.assertEqual("unknown", out["verdict"])

    def test_menu_hint_in_preview_unknown(self):
        out = state(explain(preview="❯\n enter to select", region_bytes=20))
        self.assertEqual("unknown", out["verdict"])
        self.assertIn("hint", out["reason"])

    def test_schema_missing_degrades_to_screen_verdict(self):
        out = state({"state": "idle"})
        self.assertEqual("empty", out["verdict"])
        self.assertEqual("schema_missing", out["evidence"]["degraded_from"])

    def test_preview_truncated_but_bytes_over_is_content(self):
        out = state(explain(preview="❯ …", region_bytes=120),
                    screen=DRAFT_SCREEN)
        self.assertEqual("content", out["verdict"])

    def test_region_bytes_missing_and_over(self):
        bad = explain()
        del bad["evaluated_rules"][0]["evidence"]["region_bytes"]
        self.assertEqual("unknown", state(bad)["verdict"])
        self.assertEqual("content",
                         state(explain(region_bytes=9))["verdict"])

    def test_explain_error_unknown(self):
        def boom(_t):
            raise RuntimeError("timeout")
        out = pb.prompt_box_state("helm-x", explain_fn=boom,
                                  agents_fn=lambda: AGENTS,
                                  pane_read_fn=lambda _p: EMPTY_SCREEN)
        self.assertEqual("unknown", out["verdict"])
        self.assertIn("explain_error", out["reason"])

    def test_manifest_version_not_gating(self):
        out = state(explain(manifest="2099.1.1"))
        self.assertEqual("empty", out["verdict"])
        self.assertEqual("2099.1.1", out["evidence"]["manifest_version"])

    def test_qoder_explain_degrades_and_judges_screen(self):
        empty = state(qoder_explain(), screen=QODER_EMPTY_SCREEN)
        self.assertEqual("empty", empty["verdict"])
        self.assertEqual("2026.06.10.1", empty["evidence"]["manifest_version"])
        self.assertEqual("qodercli", empty["evidence"]["agent"])
        self.assertEqual("schema_missing", empty["evidence"]["degraded_from"])
        draft = state(qoder_explain(), screen=QODER_DRAFT_SCREEN)
        self.assertEqual("content", draft["verdict"])
        tail = state(qoder_explain(), screen="历史输出\n *\n")
        self.assertEqual("empty", tail["verdict"])
        self.assertIn("cross_check_empty", tail["evidence"]["cross_check"])
        placeholder = state(
            qoder_explain(), screen="历史输出\n *   输入消息或 @path/to/file\n")
        self.assertEqual("empty", placeholder["verdict"])
        self.assertIn("placeholder", placeholder["evidence"]["cross_check"])

    def test_unknown_agent_kind_degrades(self):
        out = state(explain(agent="mysterycli"), screen=DRAFT_SCREEN)
        self.assertEqual("content", out["verdict"])
        self.assertEqual("agent_unknown:mysterycli",
                         out["evidence"]["degraded_from"])

    def test_degraded_content_never_injects(self):
        out = state({"state": "idle"}, screen=DRAFT_SCREEN)
        self.assertEqual("content", out["verdict"])
        self.assertIn("content", out["reason"])

    def test_degraded_marker_without_border_empty(self):
        # FB-028：边框缺失但有输入标记行，尾部窗口可判空（原仅末行 `❯`）。
        out = state({"state": "idle"}, screen="历史输出\n❯\n")
        self.assertEqual("empty", out["verdict"])
        self.assertIn("cross_check_empty", out["evidence"]["cross_check"])

    def test_degraded_unparseable_defers_with_reason(self):
        out = state({"state": "idle"}, screen="纯输出\n没有输入区标记\n")
        self.assertEqual("unknown", out["verdict"])
        self.assertEqual(pb.DEGRADED_UNKNOWN_REASON, out["reason"])
        self.assertEqual("schema_missing", out["evidence"]["degraded_from"])

    # T210 返工（P1）：降级路径同样执行 state/visible 硬门，不得判 empty。
    def test_degraded_blocked_state_never_empty(self):
        out = state({"state": "blocked"}, screen=EMPTY_SCREEN)
        self.assertEqual("unknown", out["verdict"])
        self.assertIn("state_blocked", out["reason"])

    def test_degraded_working_state_never_empty(self):
        out = state({"state": "working"}, screen="历史输出\n❯\n")
        self.assertEqual("unknown", out["verdict"])
        self.assertIn("state_working", out["reason"])

    def test_degraded_visible_gate_never_empty(self):
        out = state({"state": "idle", "visible_blocker": True},
                    screen=EMPTY_SCREEN)
        self.assertEqual("unknown", out["verdict"])
        self.assertEqual("visible_gate", out["reason"])
        out = state({"state": "idle", "visible_working": True},
                    screen="历史输出\n❯\n")
        self.assertEqual("unknown", out["verdict"])

    def test_qoder_blocked_explain_never_empty(self):
        # 合成 explain：qodercli 在 blocked 状态下无 live_prompt_box 规则。
        data = dict(qoder_explain(), state="blocked")
        out = state(data, screen=QODER_EMPTY_SCREEN)
        self.assertEqual("unknown", out["verdict"])
        self.assertIn("state_blocked", out["reason"])

    def test_degraded_idle_gate_false_still_empty(self):
        out = state({"state": "idle", "visible_blocker": False,
                     "visible_working": False}, screen=EMPTY_SCREEN)
        self.assertEqual("empty", out["verdict"])

    # T210 返工（P2）：菜单/审批提示不得被末行兜底覆盖成 empty。
    def test_degraded_menu_hint_not_fallback_empty(self):
        out = state({"state": "idle"},
                    screen="历史输出\n❯\n esc to cancel\n")
        self.assertEqual("unknown", out["verdict"])
        self.assertEqual(pb.DEGRADED_UNKNOWN_REASON, out["reason"])

    def test_degraded_bordered_menu_hint_unknown(self):
        out = state({"state": "idle"},
                    screen="────\n❯\n enter to select\n────\n")
        self.assertEqual("unknown", out["verdict"])
        self.assertIn("hint", out["evidence"]["cross_check"])

    def test_cross_check_content_disagrees(self):
        out = state(screen=DRAFT_SCREEN)
        self.assertEqual("content", out["verdict"])

    def test_cross_check_marker_without_border_empty(self):
        # FB-028：无边框但尾部窗口定位到 `❯` 空输入行 → 允许注入。
        out = state(screen="没有边框的输出\n❯\n")
        self.assertEqual("empty", out["verdict"])
        self.assertEqual("cross_check_empty", out["evidence"]["cross_check"])

    def test_cross_check_borders_missing_unknown(self):
        out = state(screen="没有边框的输出\n也没有输入标记\n")
        self.assertEqual("unknown", out["verdict"])
        self.assertEqual("cross_check_borders_missing", out["reason"])

    def test_cross_check_hint_unknown(self):
        screen = "────\n❯\n esc to cancel\n────\n"
        out = state(screen=screen)
        self.assertEqual("unknown", out["verdict"])
        self.assertIn("hint", out["reason"])


class DoubleSampleTest(unittest.TestCase):
    def test_two_empty_samples_with_stable_seq(self):
        calls = {"n": 0}

        def explain_fn(_t):
            calls["n"] += 1
            return explain()
        out = pb.focused_empty_inject(
            "helm-x", delay=0, sleep=lambda _s: None,
            explain_fn=explain_fn, agents_fn=lambda: AGENTS,
            pane_read_fn=lambda _p: EMPTY_SCREEN)
        self.assertEqual("empty", out["verdict"])
        self.assertEqual(2, out["samples"])
        self.assertEqual(2, calls["n"])

    def test_state_seq_changes_unknown(self):
        counter = {"n": 0}

        def agents_fn():
            counter["n"] += 1
            seq = 5 if counter["n"] < 4 else 6
            return [dict(AGENTS[0], state_change_seq=seq)]
        out = pb.focused_empty_inject(
            "helm-x", delay=0, sleep=lambda _s: None,
            explain_fn=lambda _t: explain(), agents_fn=agents_fn,
            pane_read_fn=lambda _p: EMPTY_SCREEN)
        self.assertEqual("unknown", out["verdict"])
        self.assertEqual("state_changed", out["reason"])

    def test_second_sample_content(self):
        replies = iter([explain(), explain(preview="❯ 草稿", region_bytes=12)])

        def explain_fn(_t):
            return next(replies)
        out = pb.focused_empty_inject(
            "helm-x", delay=0, sleep=lambda _s: None,
            explain_fn=explain_fn, agents_fn=lambda: AGENTS,
            pane_read_fn=lambda _p: EMPTY_SCREEN)
        self.assertEqual("content", out["verdict"])

    def test_pane_unresolved_unknown(self):
        out = pb.focused_empty_inject(
            "helm-x", delay=0, sleep=lambda _s: None,
            explain_fn=lambda _t: explain(),
            agents_fn=lambda: [], pane_read_fn=lambda _p: EMPTY_SCREEN)
        self.assertEqual("unknown", out["verdict"])
        self.assertIn(out["reason"], ("pane_unresolved", "state_seq_unavailable"))

    def test_state_seq_missing_unknown(self):
        agents = [{"name": "helm-x", "pane_id": "wR:pX"}]
        out = pb.focused_empty_inject(
            "helm-x", delay=0, sleep=lambda _s: None,
            explain_fn=lambda _t: explain(),
            agents_fn=lambda: agents, pane_read_fn=lambda _p: EMPTY_SCREEN)
        self.assertEqual("unknown", out["verdict"])
        self.assertEqual("state_seq_unavailable", out["reason"])


class ConfigAndAuditTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".planning").mkdir()

    def write_guard(self, value) -> None:
        (self.root / ".planning/orchestration.json").write_text(
            json.dumps({"guard": {"focusedEmptyInject": value}}),
            encoding="utf-8")

    def test_flag_default_true_and_strict_bool(self):
        self.assertTrue(pb.focused_empty_enabled(self.root))
        for value in ("false", "true", "yes", 1, None):
            self.write_guard(value)
            self.assertFalse(pb.focused_empty_enabled(self.root), value)
        self.write_guard(True)
        self.assertTrue(pb.focused_empty_enabled(self.root))
        self.write_guard(False)
        self.assertFalse(pb.focused_empty_enabled(self.root))

    def test_audit_fields_and_drift_once(self):
        crew = self.root / ".git/crew"
        verdict = state({"state": "idle"}, screen="纯输出\n没有输入区标记\n")
        pb.audit(crew, "helm-x", verdict, "skip")
        rows = (crew / pb.AUDIT_NAME).read_text(encoding="utf-8").splitlines()
        row = json.loads(rows[-1])
        for key in ("manifest_version", "degraded_from", "state",
                    "matched_rule", "region_bytes", "preview", "verdict",
                    "action"):
            self.assertIn(key, row)
        self.assertEqual("skip", row["action"])
        self.assertEqual(pb.DEGRADED_UNKNOWN_REASON, row["reason"])
        first = pb.drift_warning(crew, verdict)
        self.assertIsNotNone(first)
        self.assertIsNone(pb.drift_warning(crew, verdict))  # 一次性

    def test_audit_records_legacy_manifest_version(self):
        crew = self.root / ".git/crew"
        verdict = state(qoder_explain())
        pb.audit(crew, "helm-x", verdict, "inject")
        rows = (crew / pb.AUDIT_NAME).read_text(encoding="utf-8").splitlines()
        row = json.loads(rows[-1])
        self.assertEqual("2026.06.10.1", row["manifest_version"])
        self.assertEqual("qodercli", row["agent"])
        self.assertEqual("schema_missing", row["degraded_from"])
        self.assertEqual("empty", row["verdict"])

    def test_prefix_idempotent(self):
        self.assertEqual("[guard 叫醒] hi", pb.prefixed("hi"))
        self.assertEqual("[guard 叫醒] hi", pb.prefixed(pb.prefixed("hi")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
