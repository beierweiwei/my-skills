#!/usr/bin/env python3
"""2.2.34 工单 06：门禁项目化——技能只留不可自批/ Captain 签认，门清单归项目 AGENTS。

doctor agents.gates 只读检查：有项目门禁声明 pass，无声明 warn（不阻断）。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from doctor_fixtures import SKILL_DIR, ProjectFixture

GUIDE = SKILL_DIR / "references/orchestration-guide.md"
AGENTS_TEMPLATE = SKILL_DIR / "templates/AGENTS-编排节.md"
ACCEPTANCE = SKILL_DIR / "references/crew-acceptance.md"
ROLE_TEMPLATES = SKILL_DIR / "templates/agents"


class DoctorAgentsGatesTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fx = ProjectFixture(Path(self._tmp.name))

    def test_declared_gates_pass(self):
        rc, report = self.fx.doctor_json("--only", "agents.gates")
        self.assertEqual(0, rc, report)
        item = self.fx.item(report, "agents.gates")
        self.assertEqual("pass", item["status"], item["detail"])

    def test_missing_declaration_warns_without_failing(self):
        self.fx.write_agents(block="## 协作编排\n- 通用规则见技能源。\n")
        self.fx.write_manifest()
        rc, report = self.fx.doctor_json("--only", "agents.gates")
        self.assertEqual(0, rc, report)
        item = self.fx.item(report, "agents.gates")
        self.assertEqual("warn", item["status"], item["detail"])
        self.assertIn("init.py --refresh-block", item["next"])

    def test_missing_agents_skips(self):
        (self.fx.root / "AGENTS.md").unlink()
        rc, report = self.fx.doctor_json("--only", "agents.gates")
        self.assertEqual(0, rc, report)
        self.assertEqual("skip", self.fx.item(report, "agents.gates")["status"])


class SkillGateDeclarationsTest(unittest.TestCase):
    def test_guide_section6_defers_gate_list_to_project(self):
        text = GUIDE.read_text(encoding="utf-8")
        start = text.index("## 6.")
        end = text.index("## 7.", start)
        section = text[start:end]
        self.assertIn("项目 `AGENTS.md` 定义", section)
        self.assertIn("不可由 Agent 自批", section)
        self.assertIn("门禁签认属 Captain", section)
        self.assertNotIn("单需求需求门", section)

    def test_agents_template_keeps_default_three_as_editable(self):
        text = AGENTS_TEMPLATE.read_text(encoding="utf-8")
        self.assertIn("项目门禁", text)
        self.assertIn("不预设", text)
        self.assertIn("门清单由项目", text)
        self.assertNotIn("缺省模板为三道门", text)
        self.assertIn("不可自批", text)
        self.assertIn("签认属 Captain", text)

    def test_role_templates_reference_project_gates(self):
        for path in ROLE_TEMPLATES.glob("*/*.md"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("三道", text, path.as_posix())
        for runtime in ("qoder", "opencode", "claude"):
            for role in ("helm", "firstmate"):
                text = (ROLE_TEMPLATES / runtime / f"{role}.md").read_text(encoding="utf-8")
                self.assertIn("项目门禁（见本项目 AGENTS）", text, f"{runtime}/{role}")
            reviewer = (ROLE_TEMPLATES / runtime / "reviewer.md").read_text(encoding="utf-8")
            self.assertIn("项目验收门（按项目 AGENTS）", reviewer, f"{runtime}/reviewer")
        for runtime in ("qoder", "claude"):
            planner = (ROLE_TEMPLATES / runtime / "planner.md").read_text(encoding="utf-8")
            self.assertIn("不自批项目门禁（见本项目 AGENTS）", planner, f"{runtime}/planner")

    def test_acceptance_a32_references_project_gate(self):
        text = ACCEPTANCE.read_text(encoding="utf-8")
        self.assertIn("**A3.2 项目验收门（按项目 AGENTS）**", text)


if __name__ == "__main__":
    unittest.main()
