#!/usr/bin/env python3
"""S9 防回潮：lint 组合产物重复 / overlay 预算 / verify 版本 / 配置值 / 证据体积。

每个检查都做「红灯注入 → 红灯」与正常态绿灯断言；输出聚合不刷屏。

运行：python3 -m unittest tests/test_s9_guardrails.py -v
"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))

from doctor_fixtures import ProjectFixture  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"


def load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


lint = load("crew_lint_s9", "crew-lint.py")

LINE = "- 这是技能基类里一条超过三十个字符的通用规则句，用于验证组合产物重复检测。"


class ComposedDuplicateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.skill = self.base / "skill"
        (self.skill / "templates/agents/_shared").mkdir(parents=True)
        (self.skill / "templates/agents/_shared/helm.body.md").write_text(
            f"# Helm\n\n{LINE}\n", encoding="utf-8")
        self.project = self.base / "proj"
        (self.project / ".planning").mkdir(parents=True)
        (self.project / "docs/crew").mkdir(parents=True)
        (self.project / "docs/crew/manifest.json").write_text("{}", encoding="utf-8")
        (self.project / "docs/crew/project-ext").mkdir(parents=True)
        (self.project / ".qoder/agents/crew").mkdir(parents=True)

    def overlay(self, body: str) -> Path:
        path = self.project / ".qoder/agents/helm.md"
        path.write_text("---\nname: helm\n---\n<!-- crew-role\n{}\n-->\n" + body,
                        encoding="utf-8")
        return path

    def test_overlay_repeating_base_fails(self):
        self.overlay(f"{LINE}\n")
        issues = []
        lint.check_composed_duplicates(self.skill, self.project, issues)
        self.assertTrue(any("技能基类" in message for _, _, _, message in issues), issues)

    def test_composed_repeating_base_line_fails(self):
        self.overlay("项目补充见 role-ext。\n")
        composed = self.project / ".qoder/agents/crew/helm.md"
        composed.write_text(
            "---\nname: crew-helm\n---\n<!-- crew-role\n{}\n-->\n"
            f"# Helm\n\n{LINE}\n\n{LINE}\n", encoding="utf-8")
        issues = []
        lint.check_composed_duplicates(self.skill, self.project, issues)
        self.assertTrue(any("组合产物重复基类" in message for _, _, _, message in issues),
                        issues)

    def test_clean_overlay_passes(self):
        self.overlay("项目补充见 `docs/crew/project-ext/role-ext.md`。\n")
        (self.project / ".qoder/agents/crew/helm.md").write_text(
            "---\nname: crew-helm\n---\n<!-- crew-role\n{}\n-->\n"
            f"# Helm\n\n{LINE}\n\n项目补充见 role-ext。\n", encoding="utf-8")
        issues = []
        lint.check_composed_duplicates(self.skill, self.project, issues)
        self.assertEqual([], issues)


class DoctorGuardrailTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fx = ProjectFixture(Path(self._tmp.name))

    def test_overlay_budget_warns_and_mentions_role_ext(self):
        path = self.fx.role_path("qoder", "builder")
        path.write_text(path.read_text(encoding="utf-8") + "x" * 1200 + "\n",
                        encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "role.overlay_budget")
        self.assertEqual(0, rc, report)
        item = self.fx.item(report, "role.overlay_budget")
        self.assertEqual("warn", item["status"], item)
        self.assertIn("role-ext", item.get("next", ""))

    def test_verify_version_mismatch_warns_aggregated(self):
        features = self.fx.root / ".qoder/skills/verify-crew/features"
        features.mkdir(parents=True)
        (features / "a.md").write_text("# A\n\n适用版本：2.2.1\n", encoding="utf-8")
        (features / "b.md").write_text("# B\n\n适用版本：2.1.0\n", encoding="utf-8")
        (features / "README.md").write_text("# README\n", encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "verify.version")
        self.assertEqual(0, rc, report)
        item = self.fx.item(report, "verify.version")
        self.assertEqual("warn", item["status"], item)
        self.assertIn("版本不符 1 篇", item["detail"])
        self.assertNotIn("b.md", item["detail"])  # 与配置 2.1.0 一致

    def test_helm_missing_rounds_invalid_warns(self):
        self.fx.config["guard"] = {"helmMissingRounds": 999}
        self.fx.write_config()
        rc, report = self.fx.doctor_json("--only", "config.schema")
        self.assertEqual(0, rc, report)
        item = self.fx.item(report, "config.schema")
        self.assertEqual("warn", item["status"], item)
        self.assertIn("helmMissingRounds", item["detail"])
        self.assertIn("1–60", item["detail"])

    def test_helm_missing_rounds_valid_passes(self):
        self.fx.config["guard"] = {"helmMissingRounds": 5}
        self.fx.write_config()
        rc, report = self.fx.doctor_json("--only", "config.schema")
        self.assertEqual(0, rc, report)
        self.assertEqual("pass", self.fx.item(report, "config.schema")["status"])

    def test_evidence_budget_warns_on_large_file(self):
        target = self.fx.root / ".planning/demo/evidence/big.txt"
        target.parent.mkdir(parents=True)
        target.write_text("x" * (70 * 1024), encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "evidence.budget")
        self.assertEqual(0, rc, report)
        item = self.fx.item(report, "evidence.budget")
        self.assertEqual("warn", item["status"], item)
        self.assertIn("1 个 evidence 文件", item["detail"])

    def test_evidence_budget_small_passes(self):
        target = self.fx.root / ".planning/demo/evidence/small.txt"
        target.parent.mkdir(parents=True)
        target.write_text("x" * 1024, encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "evidence.budget")
        self.assertEqual(0, rc, report)
        self.assertEqual("pass", self.fx.item(report, "evidence.budget")["status"])


if __name__ == "__main__":
    unittest.main()
