#!/usr/bin/env python3
"""T256：角色文件减法 + 项目规则优先级措辞统一。

覆盖：
① 三栈 7 角色模板展开后，`## 引用` 首条为统一的优先级口径；
② 旧误导措辞在技能源生产目录（templates/references/scripts，排除 tests）grep 清零；
③ 规则正文（plan-discipline/crew-acceptance/firstmate-dispatch）同步优先级口径；
④ 角色文件体量较 T256 前下降/不增，旧角色摘录已移除；
⑤ 脚本已默认强制的校验细节不再在角色模板复述。
"""

from __future__ import annotations

import unittest
from pathlib import Path

import template_loader

SKILL = Path(__file__).resolve().parent.parent
ROLES = ("helm", "firstmate", "builder", "planner", "reviewer", "runner", "scout")
STACKS = ("qoder", "claude", "opencode")
SHARED = "templates/agents/_shared/%s.body.md"
PRIORITY_LINE = (
    "项目规则优先级最高；与技能规则或角色定义冲突时以项目规则为准。"
    "项目规则与角色定义已由运行时注入，禁止重复整读；"
    "细节用 `grep -n` + Read offset+limit 定向取段。"
)
OLD_PHRASES = (
    "项目 `AGENTS.md` 与 `{{doc_context}}` 优先",
    "项目 AGENTS.md 与 {{doc_context}} 优先",
    "以项目 AGENTS 为准",
    "以项目 `AGENTS.md` 为准",
    "以 AGENTS 为准",
    "按项目 AGENTS 的交付依据",
    "AGENTS 与角色定义已注入",
    "见本项目 AGENTS",
)
# T256 改动前字节数（shared body + opencode 模板；helm/firstmate 已含头寸线约束）
BASELINE_BYTES = {
    "templates/agents/_shared/helm.body.md": 4859,
    "templates/agents/_shared/firstmate.body.md": 4927,
    "templates/agents/_shared/builder.body.md": 5707,
    "templates/agents/_shared/planner.body.md": 4219,
    "templates/agents/_shared/reviewer.body.md": 3771,
    "templates/agents/_shared/runner.body.md": 4163,
    "templates/agents/_shared/scout.body.md": 4207,
    "templates/agents/opencode/builder.md": 6115,
    "templates/agents/opencode/firstmate.md": 10866,
    "templates/agents/opencode/helm.md": 5986,
    "templates/agents/opencode/planner.md": 4075,
    "templates/agents/opencode/reviewer.md": 6240,
    "templates/agents/opencode/runner.md": 6376,
    "templates/agents/opencode/scout.md": 4785,
}


def read(rel: str) -> str:
    return (SKILL / rel).read_text(encoding="utf-8")


class PriorityWordingTest(unittest.TestCase):
    def test_all_role_templates_put_priority_line_first_under_citation(self):
        for stack in STACKS:
            for role in ROLES:
                rel = f"templates/agents/{stack}/{role}.md"
                text = template_loader.read_template(rel, SKILL)
                with self.subTest(rel=rel):
                    self.assertIn(PRIORITY_LINE, text)
                    section = text.split("## 引用", 1)[1].split("\n## ", 1)[0]
                    bullets = [line.strip() for line in section.splitlines()
                               if line.strip().startswith("- ")]
                    self.assertTrue(bullets, rel)
                    self.assertIn(PRIORITY_LINE, bullets[0], rel)

    def test_old_misleading_phrases_are_gone_from_production_dirs(self):
        hits = []
        for sub in ("templates", "references", "scripts"):
            for path in sorted((SKILL / sub).rglob("*")):
                if not path.is_file() or path.suffix not in (".md", ".py", ".json"):
                    continue
                rel = path.relative_to(SKILL).as_posix()
                if rel.startswith("tests/"):
                    continue
                text = path.read_text(encoding="utf-8", errors="ignore")
                # review.md 两轴 Standards 场景保留限定语境「开发细节以项目
                # `AGENTS.md` 为准」（不涉优先级冲突）；剥离后扫描其余旧口径。
                scoped = "开发细节以项目 `AGENTS.md` 为准"
                if rel == "references/review.md":
                    text = text.replace(scoped, "")
                for phrase in OLD_PHRASES:
                    if phrase in text:
                        hits.append(f"{rel}: {phrase}")
        self.assertEqual([], hits)

    def test_rule_docs_use_priority_wording(self):
        for rel in ("references/plan-discipline.md",
                    "references/crew-acceptance.md",
                    "templates/skills/firstmate-dispatch/SKILL.md"):
            with self.subTest(rel=rel):
                self.assertRegex(read(rel), r"项目[^。；\n]*优先级最高")


class SlimmingTest(unittest.TestCase):
    def test_role_files_did_not_grow(self):
        # S3 起运行时补充正文收敛进 _shared body，同角色按同一文件集合
        # （shared body + opencode 模板）合计体量对照 T256 前基线。
        for role in ROLES:
            shared = SHARED % role
            opencode = f"templates/agents/opencode/{role}.md"
            before = BASELINE_BYTES[shared] + BASELINE_BYTES[opencode]
            size = (SKILL / shared).stat().st_size + (
                SKILL / opencode).stat().st_size
            with self.subTest(role=role):
                self.assertLessEqual(
                    size, before, f"{role} {size}B > {before}B")

    def test_role_details_old_extracts_removed(self):
        for role in ROLES:
            rel = SHARED % role
            with self.subTest(rel=rel):
                text = read(rel)
                self.assertNotIn("共享正文原文", text)
                self.assertNotIn("运行时补充/扩展原文", text)

    def test_script_defaulted_validation_not_restated_in_role_templates(self):
        builder = read(SHARED % "builder")
        self.assertNotIn("空/公式化会被拒收", builder)
        self.assertNotIn("不传 changed_files", builder)
        self.assertNotIn("本文件只写动作", builder)
        for role in ROLES:
            text = read(SHARED % role)
            with self.subTest(role=role):
                self.assertNotIn("本文件只写动作", text)
                self.assertNotIn("T242 提交/回执", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
