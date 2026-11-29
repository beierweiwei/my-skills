#!/usr/bin/env python3
"""crew_prompt_box：总舵输入区检测（D7 2026-11-28）。

覆盖：
① 主判据夹具：空 / 单行草稿 / 多行粘贴 / working / blocked / 菜单 / 字段缺失 /
   preview 截断 / region_bytes 异常 / explain 异常 / manifest 版本变化；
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

import crew_prompt_box as pb  # noqa: E402

MANIFEST = pb.EXPECTED_MANIFEST_VERSION
AGENTS = [{"name": "helm-x", "pane_id": "wR:pX",
           "revision": 1, "state_change_seq": 5}]
EMPTY_SCREEN = "历史输出\n────\n❯\n────\n  status bar\n"
DRAFT_SCREEN = "历史输出\n────\n❯ 正在写的内容\n────\n  status bar\n"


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

    def test_schema_missing_fields_unknown(self):
        out = state({"state": "idle"})
        self.assertEqual("unknown", out["verdict"])
        self.assertIn("schema_", out["reason"])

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

    def test_manifest_version_change_unknown(self):
        out = state(explain(manifest="2099.1.1"))
        self.assertEqual("unknown", out["verdict"])
        self.assertEqual("manifest_version_changed", out["reason"])

    def test_cross_check_content_disagrees(self):
        out = state(screen=DRAFT_SCREEN)
        self.assertEqual("content", out["verdict"])

    def test_cross_check_borders_missing_unknown(self):
        out = state(screen="没有边框的输出\n❯\n")
        self.assertEqual("unknown", out["verdict"])
        self.assertIn("cross_check", out["reason"])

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
        verdict = state(explain(manifest="2099.1.1"))
        pb.audit(crew, "helm-x", verdict, "skip")
        rows = (crew / pb.AUDIT_NAME).read_text(encoding="utf-8").splitlines()
        row = json.loads(rows[-1])
        for key in ("manifest_version", "state", "matched_rule",
                    "region_bytes", "preview", "verdict", "action"):
            self.assertIn(key, row)
        self.assertEqual("skip", row["action"])
        first = pb.drift_warning(crew, verdict)
        self.assertIsNotNone(first)
        self.assertIsNone(pb.drift_warning(crew, verdict))  # 一次性

    def test_prefix_idempotent(self):
        self.assertEqual("[guard 叫醒] hi", pb.prefixed("hi"))
        self.assertEqual("[guard 叫醒] hi", pb.prefixed(pb.prefixed("hi")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
