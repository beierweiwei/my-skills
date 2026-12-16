#!/usr/bin/env python3
"""S15 防回潮检查：悬空编号 / 三栈角色一致 / 项目剧本漂移 / 项目侧重复覆盖。

每项都做「红灯注入 → 报红」与「正常态 → 绿」；违规输出聚合为一条（前 5 项 + 计数）。

运行：python3 -m unittest tests/test_s15_antiregression.py -v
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

SCRIPTS = Path(__file__).resolve().parent.parent


def load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


lint = load("crew_lint_s15", "crew-lint.py")

SHARED = "templates/agents/_shared/builder.body.md"
ROLE_TEMPLATE = """---
name: builder
description: fixture
---
<!-- crew-role
{{"id": "builder"}}
-->
# Builder

{{{{include:{shared}}}}}

## 运行时补充（{runtime}）
- 通信：{extra}
"""


class DanglingIdTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "skill"
        self.root.mkdir()

    def write(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def definitions(self) -> tuple[set[str], set[str], set[str]]:
        self.write(
            "references/crew-rules.md",
            "## D 派单\n- **D1 规则**：说明。\n- **D2 规则**：说明。\n"
            "- **D3 规则**：说明。\n- **D4 规则**：说明。\n"
            "- **W1 工位**：说明。\n- **WT1 工作树**：说明。\n- **P1 并发**：说明。\n",
        )
        self.write(
            "references/crew-acceptance.md",
            "## A1 抽验\n- **A1.1 时点**：说明。\n",
        )
        self.write("references/verification-redlines.md", "## VR1 证据层级\n说明。\n")
        return lint.parse_defined_ids(self.root)

    def test_dangling_ids_red_and_aggregated(self):
        rules, acceptance, redlines = self.definitions()
        self.write(
            "references/orchestration-guide.md",
            "# 机制\n\n见 D9、A1.5、VR7。\n",
        )
        issues: list[tuple[str, int, str, str]] = []
        lint.check_rule_refs(self.root, set(), rules, acceptance, redlines, issues)
        self.assertEqual(1, len(issues), issues)
        message = issues[0][3]
        self.assertIn("3 处悬空编号", message)
        for ident in ("D9", "A1.5", "VR7"):
            self.assertIn(f"{ident} not indexed/defined", message)

    def test_dangling_range_interior(self):
        self.write(
            "references/crew-rules.md",
            "## D 派单\n- **D1 规则**：说明。\n- **D3 规则**：说明。\n",
        )
        self.write("references/crew-acceptance.md", "## A1 抽验\n")
        self.write("references/verification-redlines.md", "## VR1 证据层级\n")
        rules, acceptance, redlines = lint.parse_defined_ids(self.root)
        self.write("references/guide.md", "范围 D1–D3。\n")
        issues: list[tuple[str, int, str, str]] = []
        lint.check_rule_refs(self.root, set(), rules, acceptance, redlines, issues)
        self.assertTrue(any("D2 not indexed/defined" in item[3] for item in issues), issues)

    def test_defined_ids_and_priority_marker_green(self):
        rules, acceptance, redlines = self.definitions()
        self.write(
            "references/guide.md",
            "# 机制\n\n见 D1–D4、W1、WT1、A1.1、VR1；优先级 [P0]/P1。\n",
        )
        issues: list[tuple[str, int, str, str]] = []
        lint.check_rule_refs(self.root, set(), rules, acceptance, redlines, issues)
        self.assertEqual([], issues)


class RoleParityTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "skill"
        self.root.mkdir()
        self.write(SHARED, "## 共同正文\n- 双方必须一致的一条规则。\n")

    def write(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def role(self, runtime: str, extra: str = "", body: str | None = None) -> str:
        text = body if body is not None else ROLE_TEMPLATE.format(
            shared=SHARED, runtime=runtime, extra=extra)
        return text

    def make_triad(self) -> None:
        self.write("templates/agents/qoder/builder.md", self.role("qoder", "Decline"))
        self.write("templates/agents/claude/builder.md",
                   self.role("claude", "人工审批"))
        self.write("templates/agents/opencode/builder.md",
                   "# Builder\n\n## 共同正文\n- 独立正文。\n")

    def issues(self) -> list[tuple[str, int, str, str]]:
        out: list[tuple[str, int, str, str]] = []
        lint.check_role_parity(self.root, out)
        return out

    def test_parity_green_after_runtime_supplement(self):
        self.make_triad()
        self.assertEqual([], self.issues())

    def test_parity_red_on_body_drift(self):
        self.make_triad()
        self.write(
            "templates/agents/qoder/builder.md",
            "# Builder\n\n{{include:" + SHARED + "}}\n\n差异行。\n\n"
            "## 运行时补充（qoder）\n- 通信：Decline\n",
        )
        issues = self.issues()
        self.assertEqual(1, len(issues), issues)
        self.assertIn("qoder/claude 不一致", issues[0][3])
        self.assertIn("builder", issues[0][3])
        self.assertIn("差异行", issues[0][3])

    def test_opencode_runtime_words_red(self):
        self.make_triad()
        self.write(
            "templates/agents/opencode/builder.md",
            "# Builder\n\nQoder 审批请 Decline。\n",
        )
        issues = self.issues()
        self.assertEqual(1, len(issues), issues)
        self.assertIn("opencode 运行时字样", issues[0][3])
        self.assertIn("Qoder", issues[0][3])
        self.assertIn("Decline", issues[0][3])

    def test_missing_include_red(self):
        self.make_triad()
        self.write(
            "templates/agents/qoder/builder.md",
            self.role("qoder", "", body="# Builder\n\n{{include:nope.md}}\n"),
        )
        issues = self.issues()
        self.assertTrue(any("include 文件不存在" in item[3] for item in issues), issues)


class ProjectDuplicateCoverageTest(unittest.TestCase):
    """item 3：既有 check_composed_duplicates 覆盖项目角色覆盖层（不重复实现）。"""

    LINE = "- 项目扩展文件里一条超过三十个字符的规则句，用于验证项目侧重复覆盖检测。"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.skill = base / "skill"
        (self.skill / "templates/agents/qoder").mkdir(parents=True)
        (self.skill / "templates/agents/qoder/helm.md").write_text(
            "# Helm\n\n## 规则\n", encoding="utf-8")
        self.project = base / "proj"
        (self.project / ".planning").mkdir(parents=True)
        (self.project / "docs/crew").mkdir(parents=True)
        (self.project / "docs/crew/manifest.json").write_text("{}", encoding="utf-8")
        (self.project / "docs/crew/project-ext").mkdir(parents=True)
        (self.project / "docs/crew/project-ext/role-ext.md").write_text(
            f"# role-ext\n\n{self.LINE}\n", encoding="utf-8")
        (self.project / ".qoder/agents").mkdir(parents=True)

    def test_project_overlay_repeating_role_ext_fails(self):
        overlay = self.project / ".qoder/agents/helm.md"
        overlay.write_text(
            "---\nname: helm\n---\n<!-- crew-role\n{}\n-->\n" + self.LINE + "\n",
            encoding="utf-8")
        issues: list[tuple[str, int, str, str]] = []
        lint.check_composed_duplicates(self.skill, self.project, issues)
        self.assertTrue(
            any("role-ext.md" in message for _, _, _, message in issues), issues)


class PlaybookDriftTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fx = ProjectFixture(Path(self._tmp.name))

    def seed_text(self, name: str) -> str:
        return (self.fx.skill / "templates/playbooks" / name).read_text(
            encoding="utf-8")

    def test_whole_copy_warns(self):
        target = self.fx.root / ".planning/playbooks/babysit.md"
        target.write_text(self.seed_text("babysit.md"), encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "playbooks.drift")
        self.assertEqual(0, rc, report)
        item = self.fx.item(report, "playbooks.drift")
        self.assertEqual("warn", item["status"], item)
        self.assertIn("babysit.md", item["detail"])
        self.assertIn("90%", item["detail"])
        self.assertIn("只写增量", item["next"])

    def test_incremental_project_playbook_passes(self):
        target = self.fx.root / ".planning/playbooks/dispatch-preflight.md"
        target.write_text(
            "# 项目增量剧本\n\n只写项目特有步骤，不复述技能层通用流程。\n",
            encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "playbooks.drift")
        self.assertEqual(0, rc, report)
        item = self.fx.item(report, "playbooks.drift")
        self.assertEqual("pass", item["status"], item)

    def test_missing_project_dir_skips(self):
        (self.fx.root / ".planning/playbooks/README.md").unlink()
        (self.fx.root / ".planning/playbooks").rmdir()
        rc, report = self.fx.doctor_json("--only", "playbooks.drift")
        self.assertEqual(0, rc, report)
        item = self.fx.item(report, "playbooks.drift")
        self.assertEqual("skip", item["status"], item)


if __name__ == "__main__":
    unittest.main(verbosity=2)
