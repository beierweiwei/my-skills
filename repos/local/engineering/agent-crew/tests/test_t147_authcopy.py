#!/usr/bin/env python3
"""T147 / FB-095：合并授权文案清理补漏（frontmatter description + 生成物快照）。

覆盖：
① 全部角色模板 frontmatter description 不得同句出现「合并」与授权语义
  （授权/Captain 授权/明确同意）；这是 T144 清理漏网的根因模式；
② firstmate（claude/qoder）description 改为新口径：
  「合并按评审 PASS 执行；worktree 清理由总舵/大副按流程执行」；
③ 清理 checklist 剧本存在，且显式覆盖 frontmatter description、生成物快照两类扫描面；
④ 剧本在 README 索引登记；
⑤ firstmate 共享正文含新合并口径（防正文回退）。

运行：python3 -m unittest tests/test_t147_authcopy.py -v
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
AGENTS = SKILL / "templates" / "agents"
PLAYBOOKS = SKILL / "templates" / "playbooks"
PLAYBOOK = PLAYBOOKS / "auth-copy-cleanup.md"

AUTH_WORDS = ("Captain", "授权", "同意")
FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n", re.S)
CLAUSE_SPLIT = re.compile(r"[，,；。;\n]")


def frontmatter_description(path: Path) -> str | None:
    text = path.read_text(encoding="utf-8")
    match = FRONTMATTER_RE.match(text)
    if not match:
        return None
    for line in match.group(1).splitlines():
        if line.startswith("description:"):
            return line[len("description:"):].strip()
    return None


def agent_docs() -> list[Path]:
    return sorted(AGENTS.rglob("*.md"))


def offending_clauses(path: Path) -> list[str]:
    """同一分句（，,；。; 换行）内同时出现「合并」与授权语义即违规。

    正确口径「推送须 Captain 授权；清理由总舵/大副按流程执行；合并按评审 PASS 执行」分处不同分句，
    不会误报；旧口径「Captain 明确同意后合并」同分句，必须命中。
    """
    bad: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        for clause in CLAUSE_SPLIT.split(line):
            if "合并" in clause and any(w in clause for w in AUTH_WORDS):
                bad.append(clause.strip())
    return bad


class AuthCopyDescriptionTest(unittest.TestCase):
    def test_no_merge_authorization_in_same_clause(self):
        for path in agent_docs():
            bad = offending_clauses(path)
            with self.subTest(path=path.relative_to(SKILL).as_posix()):
                self.assertEqual([], bad, f"同一分句含合并与授权语义：{bad}")

    def test_firstmate_description_states_new_policy(self):
        from crew_cli.dispatch import role_base
        for runtime in ("claude", "qoder"):
            text = "---\n" + role_base.frontmatter_text(runtime, "firstmate") + "\n---\n"
            match = FRONTMATTER_RE.match(text)
            desc = ""
            if match:
                for line in match.group(1).splitlines():
                    if line.startswith("description:"):
                        desc = line[len("description:"):].strip()
            with self.subTest(runtime=runtime):
                self.assertIn("合并按评审 PASS 执行", desc)
                self.assertIn("worktree 清理由总舵/大副按流程执行", desc)

    def test_firstmate_body_states_merge_policy(self):
        text = (AGENTS / "_shared/firstmate.body.md").read_text(encoding="utf-8")
        self.assertIn("合并按评审 PASS", text)


class AuthCopyChecklistTest(unittest.TestCase):
    def test_checklist_playbook_exists_and_covers_gaps(self):
        self.assertTrue(PLAYBOOK.is_file(), PLAYBOOK)
        text = PLAYBOOK.read_text(encoding="utf-8")
        self.assertIn("frontmatter description", text)
        self.assertIn("生成物快照", text)

    def test_checklist_registered_in_readme(self):
        readme = (PLAYBOOKS / "README.md").read_text(encoding="utf-8")
        self.assertIn("auth-copy-cleanup.md", readme)


if __name__ == "__main__":
    unittest.main()
