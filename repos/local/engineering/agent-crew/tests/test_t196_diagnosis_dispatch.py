#!/usr/bin/env python3
"""T196（FB-128）：总舵调查边界与诊断任务派单契约。

覆盖：helm 模板入口确认上限与诊断转派、D10 诊断任务字段、
派单前置剧本检查项、guard/G5 只报不查边界、preflight 分析类提示。
"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

SKILL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

from doctor_fixtures import ProjectFixture, dispatch_mod  # noqa: E402

_spec = _support.spec_from_file_location(
    "preflight_t196", SKILL / "scripts/crew-preflight.py")
preflight = importlib.util.module_from_spec(_spec)
sys.modules["preflight_t196"] = preflight
_spec.loader.exec_module(preflight)


def read(rel: str) -> str:
    return (SKILL / rel).read_text(encoding="utf-8")


class HelmInvestigationBoundaryTest(unittest.TestCase):
    def test_helm_template_limits_entry_checks_and_routes_diagnosis(self):
        text = read("templates/agents/_shared/helm.body.md")
        for phrase in ("入口确认 ≤2 条", "跨 ≥2 系统",
                       "转 worker", "目标/验收断言/证据/成本/停手",
                       "总舵只聚合上抛", "D10"):
            self.assertIn(phrase, text)

    def test_three_stack_helm_artifacts_share_boundary_and_fit_10kb(self):
        for runtime in ("qoder", "claude", "opencode"):
            with tempfile.TemporaryDirectory() as td:
                fx = ProjectFixture(Path(td))
                fx.write_role(runtime, "helm")
                outcome = dispatch_mod.build_compose(
                    fx.root, "helm", runtime)
                with self.subTest(runtime=runtime):
                    self.assertTrue(outcome.ok, outcome.report.get("errors"))
                    composed = outcome.composed_body
                    for phrase in ("入口确认 ≤2 条", "跨 ≥2 系统",
                                   "转 worker", "目标/验收断言/证据/成本/停手",
                                   "总舵只聚合上抛", "D10"):
                        self.assertIn(phrase, composed, runtime)
                    self.assertLessEqual(
                        len(composed.encode("utf-8")), 10 * 1024, runtime)

    def test_d10_diagnosis_task_contract(self):
        text = read("references/dispatch.md")
        for phrase in (
            "**T196 诊断任务（FB-128，D10 子条）**",
            "≤2 条入口确认",
            "跨 ≥2 系统",
            "多数据源或多表取证",
            "派 scout/runner",
            "目标/验收断言/证据指针/成本上限/停手",
            "只聚合与上抛",
            "不逐条跑 SQL/日志/跨系统查询",
            "worker 自检项",
            "同转诊断任务",
        ):
            self.assertIn(phrase, text)
        self.assertIn("诊断任务", read("references/crew-rules.md"))

    def test_dispatch_preflight_checklist(self):
        text = read("templates/playbooks/dispatch-preflight.md")
        for phrase in ("诊断任务（T196）", "跨 ≥2 系统",
                       "总舵只聚合上抛、不代查"):
            self.assertIn(phrase, text)

    def test_guard_boundary_documents_diagnosis_handoff(self):
        text = read("references/orchestration-core.md")
        for phrase in ("worker 自检项与跨系统诊断只作信号",
                       "按 D10 派 scout/runner 诊断任务", "只报不查"):
            self.assertIn(phrase, text)

    def test_preflight_analysis_hint_routes_diagnosis(self):
        text = ("# 工单\n## 目标\n诊断跨系统问题。\n## 边界\n"
                "任务类型：分析；事项类别：feature；改动类型：bugfix\n## 验收断言\n通过。\n")
        errors, _values, hints = preflight.validate_task_scope(text)
        self.assertEqual([], errors)
        joined = " ".join(hints)
        for phrase in ("分析类（取证/调研/诊断）", "Scout/runner 诊断任务",
                       "worker 自检项同此路由"):
            self.assertIn(phrase, joined)


if __name__ == "__main__":
    unittest.main(verbosity=2)
