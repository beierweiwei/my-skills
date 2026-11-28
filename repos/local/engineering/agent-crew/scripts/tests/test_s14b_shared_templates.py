#!/usr/bin/env python3
"""S14b：角色模板共享正文（_shared）与 compose include 展开。

覆盖：
① 7 个角色 × qoder/claude 模板各含且仅含一条 `{{include:..._shared/<role>.body.md}}`；
② 共享正文文件存在且非空；
③ compose 成功时共享正文进入组合产物，且不残留 `{{include:`;
④ include 路径不存在 → fail（不静默）；
⑤ include 越出技能根 → fail。

运行：python3 -m unittest scripts/tests/test_s14b_shared_templates.py -v
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import template_loader

SKILL = Path(__file__).resolve().parent.parent.parent
DISPATCH = SKILL / "scripts" / "dispatch.py"
_spec = importlib.util.spec_from_file_location("dispatch_s14b", DISPATCH)
dispatch_mod = importlib.util.module_from_spec(_spec)
sys.modules["dispatch_s14b"] = dispatch_mod
_spec.loader.exec_module(dispatch_mod)

ROLES = ("helm", "firstmate", "builder", "planner", "reviewer", "runner", "scout")
BUILDER_CAPS = ["read", "write-code", "run-commands"]

CONFIG = {
    "projectId": "proj",
    "projectName": "Probe Project",
    "portfolioDir": ".planning/portfolio",
    "roles": {"enabled": ["builder"]},
    "captainDecisions": ["合并/推送"],
    "redLines": ["原始数据不全量读取"],
    "hooks": {"gatePolicy": {"appendGates": []}, "customRoles": []},
}

INCLUDE_LINE = "{{include:templates/agents/_shared/%s.body.md}}"


def substantive(text: str) -> set[str]:
    """非空、非标题行（用于确认共享正文确实进入组合产物）。"""
    return {
        line.strip() for line in text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    }


class SharedBodyTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.skill = self.base / "skill"
        shutil.copytree(SKILL / "templates/agents",
                        self.skill / "templates/agents")
        refs = self.skill / "references"
        refs.mkdir()
        for name in ("crew-rules.md", "crew-acceptance.md", "plan-discipline.md"):
            (refs / name).write_text(f"# {name}\n", encoding="utf-8")
        (self.skill / "SKILL.md").write_text(
            "---\nname: agent-crew\nversion: 9.9.9\n---\n# skill\n",
            encoding="utf-8")
        self.root = self.base / "proj"
        self.root.mkdir()
        (self.root / ".planning/portfolio").mkdir(parents=True)
        self.config = dict(CONFIG, skillRoot=str(self.skill))
        self.write_config()
        self.write_role("qoder", "builder")
        self.write_role("claude", "builder")

    def write_config(self) -> None:
        path = self.root / ".planning/orchestration.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.config, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")

    def write_role(self, runtime: str, role: str) -> None:
        rel = (Path(".qoder/agents") if runtime == "qoder"
               else Path(".claude/agents")) / f"{role}.md"
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = {
            "id": role, "runtime": runtime, "extends": f"skill:{role}",
            "managed": False, "capabilities": BUILDER_CAPS, "gates": [],
            "lifecycle": "keep-until", "prompt": rel.as_posix(),
        }
        path.write_text(
            "---\nname: %s\ndescription: project overlay\n---\n" % role
            + "<!-- crew-role\n" + json.dumps(descriptor, ensure_ascii=False)
            + "\n-->\n# %s\n## 项目约定\nPROJECT_ONLY_MARKER\n" % role,
            encoding="utf-8")

    def compose(self, runtime: str = "qoder", role: str = "builder"):
        return dispatch_mod.build_compose(self.root, role, runtime,
                                          skill_root=self.skill)

    # ---- ① ② 模板与共享正文 ----

    def test_templates_reference_shared_body_once(self):
        for runtime in ("qoder", "claude"):
            for role in ROLES:
                rel = f"templates/agents/{runtime}/{role}.md"
                text = (self.skill / rel).read_text(encoding="utf-8")
                expected = INCLUDE_LINE % role
                with self.subTest(rel=rel):
                    self.assertEqual(1, text.count("{{include:"), rel)
                    self.assertIn(expected, text)
                    shared = self.skill / f"templates/agents/_shared/{role}.body.md"
                    self.assertTrue(shared.is_file(), shared)
                    self.assertTrue(shared.read_text(encoding="utf-8").strip())

    # ---- ③ compose 展开 ----

    def test_compose_embeds_shared_body_without_residual_include(self):
        shared = (self.skill / "templates/agents/_shared/builder.body.md"
                  ).read_text(encoding="utf-8")
        # token 占位符会被渲染成路径，取不含 token 的正文行核对展开结果
        expected = {
            line.strip() for line in shared.splitlines()
            if line.strip() and not line.strip().startswith("#")
            and "{{" not in line
        }
        for runtime in ("qoder", "claude"):
            outcome = self.compose(runtime)
            with self.subTest(runtime=runtime):
                self.assertTrue(outcome.ok, outcome.errors)
                self.assertNotIn("{{include:", outcome.composed_body)
                self.assertTrue(
                    expected <= substantive(outcome.composed_body),
                    "共享正文未完整进入组合产物")

    # ---- ③b 产物结构 ----

    def test_expanded_templates_have_no_duplicate_h2_headings(self):
        for runtime in ("qoder", "claude"):
            for role in ROLES:
                text = template_loader.read_template(
                    f"templates/agents/{runtime}/{role}.md", self.skill)
                heads = [
                    line.strip() for line in text.splitlines()
                    if line.startswith("## ")
                ]
                with self.subTest(runtime=runtime, role=role):
                    self.assertEqual(len(heads), len(set(heads)), heads)

    def test_runtime_sections_have_no_work_item_ids(self):
        pattern = re.compile(r"\b(?:T\d+|FB-\d+|2\.2\.\d+)\b")
        for runtime in ("qoder", "claude"):
            for role in ROLES:
                text = (self.skill / f"templates/agents/{runtime}/{role}.md"
                        ).read_text(encoding="utf-8")
                with self.subTest(runtime=runtime, role=role):
                    self.assertIsNone(pattern.search(text), text[:80])

    # ---- ④ ⑤ include 失败 ----

    def _rewrite_include(self, value: str) -> None:
        path = self.skill / "templates/agents/qoder/builder.md"
        text = path.read_text(encoding="utf-8")
        start = text.index("{{include:")
        end = text.index("}}", start) + 2
        path.write_text(text[:start] + value + text[end:], encoding="utf-8")

    def test_missing_include_fails(self):
        self._rewrite_include(
            "{{include:templates/agents/_shared/not-there.body.md}}")
        outcome = self.compose()
        self.assertFalse(outcome.ok)
        self.assertTrue(any("include 文件不存在" in err for err in outcome.errors),
                        outcome.errors)

    def test_include_outside_skill_root_fails(self):
        self._rewrite_include("{{include:../outside.body.md}}")
        outcome = self.compose()
        self.assertFalse(outcome.ok)
        self.assertTrue(any("越出技能根" in err for err in outcome.errors),
                        outcome.errors)


if __name__ == "__main__":
    unittest.main(verbosity=2)
