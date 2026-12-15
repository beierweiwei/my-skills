#!/usr/bin/env python3
"""S1 口径统一：ctx 阈值只引配置键 / 决策清单唯一源 / 指针修正。

覆盖（技能源 + 项目侧）：
- 文档层不再出现 30/40/50/60 裸百分比，统一按 `helm.ctxWarn`/`helm.ctxHandoff`
  （默认 0.4/0.6）；组合产物与 manifest composedAgents 一致。
- 决策清单集合 = 项目配置 captainDecisions：SKILL / 使用指南 / qoder 覆盖层 /
  AGENTS 受管块；role-ext 与角色基类只留指针，不复述清单。
- CA 的 A4 只做项目验收口径映射（不预设维度）；交付纪律无「未配置」占位；A3.4 只留指针。

运行：python3 -m unittest scripts/tests/test_s1_consistency.py -v
"""

from __future__ import annotations

import hashlib
import json
import re
import unittest
from pathlib import Path

import template_loader

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
PERCENT_RE = re.compile(r"(?:30|40|50|60)%")

SKILL_DOC_FILES = (
    "references/herdr-cheatsheet.md",
    "references/crew-acceptance.md",
    "templates/playbooks/dispatch-preflight.md",
    "templates/playbooks/autonomous-run.md",
    "templates/skills/firstmate-dispatch/SKILL.md",
) + tuple(
    f"templates/agents/{stack}/{role}.md"
    for stack in ("qoder", "opencode", "claude")
    for role in ("helm", "firstmate", "builder", "planner", "reviewer",
                 "runner", "scout")
)


def project_root() -> Path | None:
    candidate = REPO_ROOT.parents[4]
    if (candidate / "AGENTS.md").is_file() and (candidate / ".planning").is_dir():
        return candidate
    return None


PROJECT_ROOT = project_root()


def read(rel: str) -> str:
    return template_loader.read_template(rel, REPO_ROOT)


def read_project(rel: str) -> str:
    assert PROJECT_ROOT is not None
    return (PROJECT_ROOT / rel).read_text(encoding="utf-8")


def bullet_set(block: str) -> set[str]:
    items = set()
    for line in block.splitlines():
        line = line.strip()
        if line.startswith("- "):
            item = line[2:].strip().rstrip("。")
            if item and not item.endswith("："):
                items.add(item)
    return items


def section(text: str, start: str, end: str) -> str:
    begin = text.find(start)
    if begin < 0:
        raise AssertionError(f"缺少起点：{start}")
    tail = text.find(end, begin + len(start))
    if tail < 0:
        raise AssertionError(f"缺少终点：{end}")
    return text[begin:tail]


class CtxThresholdDocsTest(unittest.TestCase):
    def test_skill_docs_have_no_naked_percentages(self):
        for rel in SKILL_DOC_FILES:
            with self.subTest(rel=rel):
                self.assertIsNone(PERCENT_RE.search(read(rel)),
                                  f"{rel} 仍有裸 ctx 百分比")
                if rel.startswith("templates/agents/"):
                    text = read(rel)
                    if "ctx" in text:
                        self.assertIn("helm.ctxWarn", text)
                        self.assertIn("helm.ctxHandoff", text)


@unittest.skipIf(PROJECT_ROOT is None, "独立分发布局无项目侧文件")
class ProjectCtxThresholdTest(unittest.TestCase):
    def test_project_docs_and_overlays_have_no_naked_percentages(self):
        files = [
            ".qoder/agents/helm.md",
            ".qoder/agents/firstmate.md",
            ".opencode/agent/firstmate.md",
            ".qoder/skills/verify-crew/features/worker-gates.md",
            ".qoder/skills/verify-crew/features/README.md",
            "docs/crew/使用指南-新增技能与编排.md",
            "docs/交付纪律.md",
        ]
        for rel in files:
            with self.subTest(rel=rel):
                self.assertIsNone(PERCENT_RE.search(read_project(rel)),
                                  f"{rel} 仍有裸 ctx 百分比")

    def test_composed_agents_clean_and_manifest_consistent(self):
        manifest = json.loads(read_project("docs/crew/manifest.json"))
        entries = manifest.get("composedAgents") or []
        self.assertTrue(entries, "manifest 缺 composedAgents")
        for entry in entries:
            rel = entry["path"]
            text = read_project(rel)
            with self.subTest(rel=rel):
                self.assertIsNone(PERCENT_RE.search(text),
                                  f"{rel} 仍有裸 ctx 百分比")
                digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
                self.assertEqual(entry["sha256"], digest,
                                 f"{rel} 与 manifest 不一致，需重生成")


@unittest.skipIf(PROJECT_ROOT is None, "独立分发布局无项目侧文件")
class DecisionListConsistencyTest(unittest.TestCase):
    def canonical(self) -> set[str]:
        config = json.loads(
            (PROJECT_ROOT / ".planning" / "orchestration.json").read_text(
                encoding="utf-8"))
        return set(config["captainDecisions"])

    def test_five_places_share_same_set(self):
        expected = self.canonical()
        skill_line = next(
            line for line in read("SKILL.md").splitlines()
            if "属 Captain 决策" in line)
        for item in expected:
            self.assertIn(item, skill_line, f"SKILL 缺：{item}")

        ug_block = section(read_project("docs/crew/使用指南-新增技能与编排.md"),
                           "## 4. 必须你拍板", "## 5.")
        ug_bullets = bullet_set(ug_block)
        self.assertTrue(expected <= ug_bullets, f"使用指南缺配置项：{expected - ug_bullets}")
        self.assertNotIn("合并、推送、清理临时工作副本（worktree）", ug_block)

        # S5 起覆盖层只留指针：决策清单单一源仍是配置/AGENTS 受管块。
        overlay = read_project(".qoder/agents/helm.md")
        self.assertIn("docs/crew/project-ext/role-ext.md", overlay)
        self.assertNotIn("花钱采购", overlay)
        # S14c 起 role-ext 只留指针：清单以 AGENTS 受管块与项目配置为唯一源。
        ext = read_project("docs/crew/project-ext/role-ext.md")
        self.assertIn("AGENTS 受管块", ext)
        self.assertIn(".planning/orchestration.json", ext)
        self.assertNotIn("花钱采购", ext)

        # T189：编排正文可能在独立文件；AGENTS.md 只留引用行
        agents_text = read_project("AGENTS.md")
        if "<!-- agent-crew:orchestration:start -->" not in agents_text:
            agents_text = read_project("docs/crew/AGENTS-orchestration.md")
        agents_block = section(agents_text,
                               "必须 Captain 决策：", "项目红线：")
        # T121：受管块在决策清单后追加「收口判定」（A3.5，非 Captain 决策项），
        # 本断言仍只约束 captainDecisions 集合，显式排除该已知非决策条目。
        agents_items = {item for item in bullet_set(agents_block)
                        if not item.startswith("**收口判定**")}
        self.assertEqual(expected, agents_items, "AGENTS 受管块不一致")

    def test_role_bases_point_to_managed_block_without_copy(self):
        for stack in ("qoder", "opencode", "claude"):
            text = read(f"templates/agents/{stack}/helm.md")
            with self.subTest(stack=stack):
                self.assertIn("受管块「必须 Captain 决策」", text)
                self.assertNotIn("花钱采购", text)


class PointerFixTest(unittest.TestCase):
    def test_ca_a4_maps_project_criteria(self):
        text = read("references/crew-acceptance.md")
        self.assertIn("A4 项目验收口径映射", text)
        self.assertIn("验收口径由项目规则（`AGENTS.md`/交付纪律）定义", text)
        self.assertIn("技能不预设维度、不引入方法论", text)
        self.assertNotIn("交付纪律第 8 条", text)

    def test_ca_a34_is_pointer_not_restatement(self):
        line = next(line for line in read("references/crew-acceptance.md").splitlines()
                    if line.startswith("- **A3.4"))
        self.assertIn("verification-redlines.md", line)
        self.assertLess(len(line), 200, "A3.4 仍过长（疑似复述）")
        self.assertNotIn("①面向最终用户的业务功能交付", line)

    @unittest.skipIf(PROJECT_ROOT is None, "独立分发布局无项目侧文件")
    def test_delivery_discipline_keeps_numbering_without_placeholder(self):
        text = read_project("docs/交付纪律.md")
        self.assertNotIn("未配置——按 AOP", text)
        # 验收口径原地改写，5/8 编号与 1–11 总数保留
        self.assertIn("5. **", text)
        self.assertIn("8. **", text)
        self.assertEqual(11, len(re.findall(r"^\d+\. \*\*", text, flags=re.MULTILINE)))


if __name__ == "__main__":
    unittest.main()
