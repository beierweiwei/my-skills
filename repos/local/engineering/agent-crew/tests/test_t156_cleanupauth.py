#!/usr/bin/env python3
"""T156：worktree 清理不再需 Captain 授权（两态：数据清理仍须授权）。

Captain 2026-12-03 口令：worktree/分支清理不需要授权，改由总舵/大副按流程执行；
push、删除/清理数据（含客户数据）等其他不可逆动作仍按原红线。

本测试守护两态：
① worktree/分支清理不得与授权语义同句共现；
② 数据删除/清理必须仍与授权语义同句（防被 ① 的豁免连带放过）；
③ 旧 worktree 清理授权短语为 0，新口径在场。

运行：python3 -m unittest tests/test_t156_cleanupauth.py -v
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
SCAN_GLOBS = (
    "SKILL.md",
    "templates/CONTEXT-骨架.md",
    "templates/AGENTS-编排节.md",
    "templates/agents/**/*.md",
    "templates/_templates/**/*.md",
    "templates/playbooks/*.md",
    "templates/skills/**/*.md",
    "references/*.md",
)
AUTH_RE = re.compile(r"Captain|授权|同意|签认")
WORKTREE_WORDS = ("worktree", "工作树", "分支")
CLAUSE_SPLIT = re.compile(r"[；。;\n]")
NEW_POLICY = "worktree/分支清理由总舵/大副按流程执行"
# 旧口径：worktree/分支清理本身被授权语义约束（清理数据须授权属正确口径，不在此列）。
OLD_WORKTREE_CLEANUP_AUTH_RE = re.compile(
    r"(?:worktree|分支|工作树)[^；。;\n]{0,10}清理[^；。;\n]{0,12}(?:Captain|授权|同意|签认)"
    r"|清理[^；。;\n]{0,6}(?:worktree|分支|工作树)[^；。;\n]{0,12}(?:Captain|授权|同意|签认)"
    r"|清理\s*(?:须|需|要|应)[^；。;\n]{0,10}(?:Captain|授权|同意|签认)"
    r"|(?:Captain|授权|同意|签认)[^；。;\n]{0,10}清理\s*(?:worktree|分支|工作树)"
)


def scan_files() -> list[Path]:
    files: list[Path] = []
    for pattern in SCAN_GLOBS:
        for path in sorted(SKILL.glob(pattern)):
            if path.is_file():
                files.append(path)
    return files


SEGMENT_SPLIT = re.compile(r"[；。;\n，,]")
DATA_CLEANUP_RE = re.compile(r"数据(?:清理|删除)")


def clauses(path: Path):
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        for clause in CLAUSE_SPLIT.split(line):
            yield lineno, clause


def _worktree_cleanup_head(segment: str) -> str:
    """段内 worktree/分支清理语义，截掉「数据清理」之后仍须授权的正确口径。"""
    return DATA_CLEANUP_RE.split(segment)[0]


def _worktree_cleanup_authorized(clause: str) -> bool:
    for segment in SEGMENT_SPLIT.split(clause):
        if ("清理" not in segment
                or not any(word in segment for word in WORKTREE_WORDS)):
            continue
        head = _worktree_cleanup_head(segment)
        if "豁免" in head:
            continue
        if AUTH_RE.search(head):
            return True
    return False


class CleanupAuthCopyTest(unittest.TestCase):
    def test_no_worktree_cleanup_authorization_in_same_clause(self):
        bad: list[str] = []
        for path in scan_files():
            for lineno, clause in clauses(path):
                if _worktree_cleanup_authorized(clause):
                    bad.append(f"{path.relative_to(SKILL).as_posix()}:{lineno}: {clause.strip()}")
        self.assertEqual([], bad, "worktree/分支清理与授权语义同句共现：\n" + "\n".join(bad))

    def test_data_cleanup_stays_captain_authorized(self):
        for rel, phrase in {
            "references/orchestration-core.md": "删除/清理数据（含客户数据）",
            "SKILL.md": "客户数据与对接人（含删除/清理数据）",
        }.items():
            with self.subTest(rel=rel):
                self.assertIn(phrase, (SKILL / rel).read_text(encoding="utf-8"))
        found = any(
            "数据" in clause and "清理" in clause and AUTH_RE.search(clause)
            for path in scan_files() for _, clause in clauses(path))
        self.assertTrue(found, "未找到「数据清理仍须授权」的分句")

    def test_old_worktree_cleanup_authorization_phrases_absent(self):
        hits: list[str] = []
        for path in scan_files():
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                for segment in SEGMENT_SPLIT.split(line):
                    if not any(word in segment for word in WORKTREE_WORDS):
                        continue
                    head = _worktree_cleanup_head(segment)
                    if OLD_WORKTREE_CLEANUP_AUTH_RE.search(head):
                        hits.append(
                            f"{path.relative_to(SKILL).as_posix()}:{lineno}: {line.strip()}")
                        break
        self.assertEqual([], hits, "旧 worktree 清理授权口径残留：\n" + "\n".join(hits))

    def test_new_policy_present(self):
        expected = {
            "references/parallel-worktree.md": "实删由总舵/大副按流程执行",
        }
        for rel in (
            "references/parallel-worktree.md",
            "references/orchestration-core.md",
            "references/herdr-cheatsheet.md",
            "templates/agents/_shared/helm.body.md",
            "templates/agents/_shared/firstmate.body.md",
        ):
            with self.subTest(rel=rel):
                text = (SKILL / rel).read_text(encoding="utf-8")
                if rel in expected:
                    self.assertIn("worktree/分支清理", text)
                    self.assertIn(expected[rel], text)
                else:
                    self.assertIn(NEW_POLICY, text)

    def test_generic_irreversible_clauses_keep_data_red_line(self):
        for rel in ("templates/CONTEXT-骨架.md", "templates/AGENTS-编排节.md"):
            text = (SKILL / rel).read_text(encoding="utf-8")
            with self.subTest(rel=rel):
                self.assertIn("worktree/分支清理", text)
                self.assertIn("删除数据", text)

    def test_captain_decisions_drop_worktree_cleanup(self):
        config = (SKILL / "templates/project.config.json").read_text(encoding="utf-8")
        self.assertNotIn("worktree 清理", config)
        self.assertIn('"推送"', config)


if __name__ == "__main__":
    unittest.main()
