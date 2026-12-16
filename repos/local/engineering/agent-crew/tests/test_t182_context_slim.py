#!/usr/bin/env python3
"""T182：启动上下文瘦身（角色基类/CONTEXT/AGENTS 受管块/BOOT）。

覆盖：
① 角色基类渲染后体积：helm/firstmate 与其他角色均 ≤10KB；
② CONTEXT 骨架 ≤3KB、AGENTS 编排节模板 ≤6KB（doctor 常量同口径）；
③ doctor `context.baseline`：CONTEXT >3KB 或 AGENTS 受管块 >6KB → warn；
④ doctor `role.overlay_budget`：组合产物 >10KB → warn；helm/firstmate 另留 100B 余量（≤10140B，T265 与 doctor 同口径）；
⑤ BOOT 独立预算 4KB：超限裁剪且保留待 Captain 编号/guard 锚点；
⑥ T265：本项目真实覆盖层装配三栈 helm/firstmate 组合 ≤10140B（防最小夹具掩盖超线）。

运行：PYTHONPATH=tests python3 -m unittest scripts.tests.test_t182_context_slim
"""

from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

_TESTS_DIR = Path(__file__).resolve().parent
SKILL = _TESTS_DIR.parent

_spec = _support.spec_from_file_location(
    "plan_status_t182", SKILL / "scripts" / "plan-status.py")
ps = importlib.util.module_from_spec(_spec)
sys.modules["plan_status_t182"] = ps
_spec.loader.exec_module(ps)
from doctor_fixtures import ProjectFixture, dispatch_mod  # noqa: E402

plan_digest = _support.compat_module("plan_digest.py")  # noqa: E402

RUNTIMES = ("qoder", "claude", "opencode")
ROLES = ("helm", "firstmate", "builder", "planner", "reviewer", "runner", "scout")
HELM_FIRSTMATE_MAX = 10 * 1024
ROLE_MAX = 10 * 1024
# T198：helm/firstmate 组合产物留 ≥100B 余量，防小改即破线。
HELM_FIRSTMATE_HEADROOM = 100
HELM_FIRSTMATE_LIMIT = HELM_FIRSTMATE_MAX - HELM_FIRSTMATE_HEADROOM


def project_root() -> Path | None:
    """定位本项目根（支持 CREW_PROJECT_ROOT；开发副本旁路 crew-orchestrator）。"""
    override = os.environ.get("CREW_PROJECT_ROOT")
    if override:
        return Path(override)
    parents = SKILL.parents
    if len(parents) <= 4:
        return None
    candidate = parents[4]
    if (candidate / "AGENTS.md").is_file() and (candidate / ".crew/agents").is_dir():
        return candidate
    sibling = candidate / "crew-orchestrator"
    if (sibling / ".crew/agents").is_dir():
        return sibling
    return None


PROJECT_ROOT = project_root()


class RoleArtifactSizeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fx = ProjectFixture(Path(self._tmp.name))

    def test_composed_artifacts_fit_10kb(self):
        for runtime in RUNTIMES:
            for role in ROLES:
                self.fx.write_role(runtime, role)
                outcome = dispatch_mod.build_compose(self.fx.root, role, runtime)
                with self.subTest(runtime=runtime, role=role):
                    self.assertTrue(outcome.ok, outcome.report.get("errors"))
                    # 口径统一（T200 P2-6）：门禁只测运行时注入正文，不含
                    # frontmatter；原始产物文件体积（含 frontmatter）不参与。
                    size = outcome.composed_body_bytes
                    limit = (HELM_FIRSTMATE_MAX if role in ("helm", "firstmate")
                             else ROLE_MAX)
                    self.assertLessEqual(size, limit,
                                         f"{runtime}/{role} 组合 {size}B > {limit}B")
                    if role in ("helm", "firstmate"):
                        self.assertLessEqual(
                            size, HELM_FIRSTMATE_MAX - HELM_FIRSTMATE_HEADROOM,
                            f"{runtime}/{role} 余量不足 {HELM_FIRSTMATE_HEADROOM}B：{size}B")

    def test_shared_bodies_keep_rule_pointers(self):
        for role in ("helm", "firstmate"):
            text = (SKILL / f"templates/agents/_shared/{role}.body.md").read_text(
                encoding="utf-8")
            with self.subTest(role=role):
                self.assertIn("{{crew_rules}}", text)
                self.assertIn("{{crew_acceptance}}", text)


class RealProjectRoleBudgetTest(unittest.TestCase):
    """T265：真实项目覆盖层装配口径（与 doctor 同阈值 ≤10140B）。"""

    @unittest.skipUnless(PROJECT_ROOT is not None, "无真实项目或夹具布局不适用")
    def test_real_project_helm_firstmate_fit_budget(self):
        for runtime in RUNTIMES:
            for role in ("helm", "firstmate"):
                outcome = dispatch_mod.build_compose(
                    PROJECT_ROOT, role, runtime, skill_root=SKILL)
                with self.subTest(runtime=runtime, role=role):
                    self.assertTrue(outcome.ok, outcome.report.get("errors"))
                    size = outcome.composed_body_bytes
                    self.assertLessEqual(
                        size, HELM_FIRSTMATE_LIMIT,
                        f"{runtime}/{role} 真实项目组合 {size}B > "
                        f"{HELM_FIRSTMATE_LIMIT}B（{HELM_FIRSTMATE_HEADROOM}B 余量）")


class TemplateBudgetTest(unittest.TestCase):
    def test_context_skeleton_within_3kb(self):
        size = (SKILL / "templates/CONTEXT-骨架.md").stat().st_size
        self.assertLessEqual(size, 3 * 1024, f"CONTEXT 骨架 {size}B > 3KB")

    def test_agents_block_template_within_6kb(self):
        size = (SKILL / "templates/AGENTS-编排节.md").stat().st_size
        self.assertLessEqual(size, 6 * 1024, f"AGENTS 编排节 {size}B > 6KB")


class DoctorBudgetWarnTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fx = ProjectFixture(Path(self._tmp.name))

    def check(self, item_id: str) -> dict:
        _rc, report = self.fx.doctor_json("--only", item_id)
        return self.fx.item(report, item_id)

    def test_context_over_3kb_warns(self):
        (self.fx.root / "CONTEXT.md").write_bytes(b"c" * (3 * 1024 + 1))
        item = self.check("context.baseline")
        self.assertEqual("warn", item["status"], item["detail"])
        self.assertIn("CONTEXT", item["detail"])
        self.assertIn("3073B", item["detail"])
        self.assertIn("role-context-slimming.md", item["next"])

    def test_agents_block_over_6kb_warns(self):
        self.fx.write_agents(block="x" * (6 * 1024 + 1))
        item = self.check("context.baseline")
        self.assertEqual("warn", item["status"], item["detail"])
        self.assertIn("受管块", item["detail"])
        self.assertGreater(item["evidence"]["agentsBlockBytes"], 6 * 1024)

    def test_default_fixture_passes(self):
        item = self.check("context.baseline")
        self.assertEqual("pass", item["status"], item["detail"])

    def test_composed_over_10kb_warns(self):
        base = self.fx.skill / "templates/agents/qoder/builder.md"
        for _ in range(2):
            outcome = dispatch_mod.build_compose(self.fx.root, "builder", "qoder")
            self.assertTrue(outcome.ok, outcome.errors)
            current = outcome.composed_body_bytes
            delta = 10 * 1024 + 1 - current
            if delta == 0:
                break
            data = base.read_bytes()
            base.write_bytes(data + b"x" * delta if delta > 0 else data[:len(data) + delta])
        item = self.check("role.overlay_budget")
        self.assertEqual("warn", item["status"], item["detail"])
        self.assertIn("10240", item["detail"])
        self.assertIn("role-context-slimming.md", item["next"])

    def _pad_role_composed(self, role: str, target: int) -> None:
        """把夹具内三栈同角色组合正文同步垫/裁到 target（只改 fixture 模板）。"""
        self.fx.write_role("qoder", role)
        for _ in range(4):
            sizes = []
            for runtime in RUNTIMES:
                outcome = dispatch_mod.build_compose(self.fx.root, role, runtime)
                self.assertTrue(outcome.ok, outcome.report.get("errors"))
                sizes.append(outcome.composed_body_bytes)
            delta = target - max(sizes)
            if delta == 0:
                return
            for runtime in RUNTIMES:
                base = self.fx.skill / f"templates/agents/{runtime}/{role}.md"
                data = base.read_bytes()
                if delta > 0:
                    base.write_bytes(data + b"x" * delta)
                else:
                    base.write_bytes(data[:len(data) + delta])
        self.fail(f"{role} 组合正文未能对齐到 {target}B")

    def _composed_max(self, role: str) -> int:
        return max(dispatch_mod.build_compose(self.fx.root, role, runtime)
                   .composed_body_bytes for runtime in RUNTIMES)

    def test_helm_firstmate_headroom_boundary_10140_passes_10141_warns(self):
        # T265：与 test 常量同口径——helm/firstmate 至 10140B 通过，10141B 触发 warn。
        self._pad_role_composed("helm", HELM_FIRSTMATE_LIMIT)
        self.assertEqual(HELM_FIRSTMATE_LIMIT, self._composed_max("helm"))
        item = self.check("role.overlay_budget")
        self.assertEqual("pass", item["status"], item["detail"])
        self._pad_role_composed("helm", HELM_FIRSTMATE_LIMIT + 1)
        self.assertEqual(HELM_FIRSTMATE_LIMIT + 1, self._composed_max("helm"))
        item = self.check("role.overlay_budget")
        self.assertEqual("warn", item["status"], item["detail"])
        self.assertIn("10141", item["detail"])
        self.assertIn("10140", item["detail"])


class BootBudgetTest(unittest.TestCase):
    def test_boot_constant_is_4kb(self):
        self.assertEqual(4 * 1024, ps.BOOT_MAX_BYTES)

    def test_boot_cap_trims_and_keeps_anchors(self):
        plan_digest.bind(ps)
        plan_digest._ensure()
        lines = ["## 0. BOOT", "- 活跃流 1："]
        lines += [f"  - 流{i} 阶段=阶段一；Next Step=" + "推" * 200
                  for i in range(1, 12)]
        lines += ["- 待 Captain 1：", "  - **C01** 待拍板甲", "- guard.wake：待处理",
                  "- guard：phase=done；pid=1", "- 未读回执：无",
                  "- 未处理通知：无", "- 未落盘决策：无"]
        capped = plan_digest._boot_cap(lines, ps.BOOT_MAX_BYTES)
        text = "\n".join(capped)
        self.assertLessEqual(len(text.encode("utf-8")), ps.BOOT_MAX_BYTES)
        self.assertIn("**C01**", text)
        self.assertIn("guard.wake：待处理", text)
        self.assertIn("已裁", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
