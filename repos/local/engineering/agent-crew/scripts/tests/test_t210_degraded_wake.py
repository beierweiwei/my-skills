#!/usr/bin/env python3
"""T210：manifest 未知/schema 缺失时叫醒注入不永久阻塞（降级判定回归）。

覆盖（T226 契约更新）：
- 失焦 pane 同样走输入区检测（focused 仅审计）；
- 降级判定 empty（degraded_*）→ 注入；
- 降级 unknown（schema_unknown_degraded）→ 清空复核失败后写 guard.wake、
  日志带可区分原因（不静默）。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_2221_stuck_detect import GuardHarness, cg  # noqa: E402

LEGACY = "2026.06.10.1"


class DegradedWakeTest(GuardHarness):
    def helm(self, focused: bool) -> list[dict]:
        self.agents = [{"name": "helm-1", "focused": focused}]
        self.panes = [{"pane_id": "pane-helm-1", "focused": focused}]
        return [self.agent_entry(agent) for agent in self.agents]

    def test_unfocused_pane_uses_detector_and_injects(self):
        """T226 契约更新：focused 不再作为门，未聚焦同样看输入区。"""
        agents = self.helm(focused=False)
        guard = self.make_guard()
        guard.focused_empty_inject = True
        empty = {"verdict": "empty", "reason": "empty_input", "evidence": {}}
        with mock.patch.object(cg.crew_prompt_box,
                               "focused_empty_inject",
                               return_value=empty) as detector:
            result = guard._wake("叫醒", agents)
        self.assertEqual("prompt", result)
        self.assertEqual(1, len(self.prompt_calls))
        detector.assert_called_once_with("helm-1")

    def test_focused_degraded_empty_injects(self):
        agents = self.helm(focused=True)
        guard = self.make_guard()
        guard.focused_empty_inject = True
        verdict = {
            "verdict": "empty", "reason": "degraded_last_line_empty",
            "samples": 2,
            "evidence": {"manifest_version": LEGACY,
                         "degraded_from": "schema_missing",
                         "cross_check": "degraded:degraded_last_line_empty"},
        }
        with mock.patch.object(cg.crew_prompt_box, "focused_empty_inject",
                               return_value=verdict), \
                mock.patch.object(cg.crew_prompt_box, "audit") as audit:
            result = guard._wake("叫醒", agents)
        self.assertEqual("prompt", result)
        self.assertEqual([("helm-1", "[guard 叫醒] 叫醒")], self.prompt_calls)
        self.assertEqual("inject", audit.call_args[0][3])

    def test_focused_degraded_unknown_defers_with_distinct_reason(self):
        agents = self.helm(focused=True)
        guard = self.make_guard()
        guard.focused_empty_inject = True
        verdict = {
            "verdict": "unknown", "reason": "schema_unknown_degraded",
            "evidence": {"manifest_version": LEGACY,
                         "degraded_from": "schema_missing"},
        }
        with mock.patch.object(cg.crew_prompt_box, "focused_empty_inject",
                               return_value=verdict), \
                mock.patch.object(cg.crew_prompt_box, "drift_warning",
                                  return_value=None), \
                mock.patch.object(cg.crew_prompt_box, "audit") as audit:
            result = guard._wake("叫醒", agents)
        self.assertEqual("wake-file", result)
        self.assertEqual([], self.prompt_calls)
        self.assertEqual("skip", audit.call_args[0][3])
        self.assertTrue(any("schema_unknown_degraded" in line
                            for line in self.logs), self.logs)


if __name__ == "__main__":
    unittest.main(verbosity=2)
