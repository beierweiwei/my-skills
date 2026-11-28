#!/usr/bin/env python3
"""S6 文档瘦身：AGENTS / OG / 使用指南 / verify-crew / 历史归档。

只在项目侧存在时运行。
- AGENTS 受管块外 ≤5.3KB；交付纪律不再 11 条逐条复述；数据安全不在块外重复。
- orchestration-guide ≤26KB 且无 fenced 命令块。
- 使用指南 ≤6KB、版本=当前技能版本、无 `~/` 绝对路径。
- verify-crew 篇数与 README 索引一致、每篇有适用版本、已删篇目不存在。
- agents-rewrite 归档在 docs/历史/，原路径无残留。

运行：python3 -m unittest scripts/tests/test_s6_docs_slim.py -v
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
AGENTS_OUTSIDE_LIMIT = int(5.3 * 1024)
OG_LIMIT = 26 * 1024
UG_LIMIT = 6 * 1024


def project_root() -> Path | None:
    candidate = REPO_ROOT.parents[4]
    if (candidate / "AGENTS.md").is_file() and (candidate / ".planning").is_dir():
        return candidate
    return None


PROJECT_ROOT = project_root()


def skill_version() -> str:
    text = (REPO_ROOT / "SKILL.md").read_text(encoding="utf-8")
    match = re.search(r"^version:\s*([0-9.]+)", text, re.MULTILINE)
    if not match:
        raise AssertionError("SKILL.md 缺 version")
    return match.group(1)


@unittest.skipIf(PROJECT_ROOT is None, "独立分发布局无项目侧文件")
class DocsSlimTest(unittest.TestCase):
    def test_agents_outside_block_size_and_pointer(self):
        text = (PROJECT_ROOT / "AGENTS.md").read_text(encoding="utf-8")
        start = text.find("<!-- agent-crew:orchestration:start -->")
        end = text.find("<!-- agent-crew:orchestration:end -->")
        self.assertGreater(end, start)
        outside = text[:start] + text[end:]
        self.assertLessEqual(len(outside.encode("utf-8")), AGENTS_OUTSIDE_LIMIT)
        self.assertIn("docs/交付纪律.md", outside)
        self.assertNotIn("## 数据安全（项目红线）", outside)
        self.assertNotIn("1. **输入输出契约**", outside)

    def test_orchestration_guide_size_and_no_fenced_commands(self):
        path = REPO_ROOT / "references" / "orchestration-guide.md"
        text = path.read_text(encoding="utf-8")
        self.assertLessEqual(len(text.encode("utf-8")), OG_LIMIT)
        fenced = [line for line in text.splitlines()
                  if line.strip().startswith("```")]
        self.assertEqual([], fenced, "OG 不应再有可执行命令块")

    def test_user_guide_size_version_and_paths(self):
        text = (PROJECT_ROOT / "docs/crew/使用指南-新增技能与编排.md").read_text(
            encoding="utf-8")
        self.assertLessEqual(len(text.encode("utf-8")), UG_LIMIT)
        self.assertIn(f"适用版本：{skill_version()}", text)
        self.assertNotIn("~/.qoder", text)
        self.assertNotIn("~/.claude", text)

    def test_verify_feature_index_and_versions(self):
        features = PROJECT_ROOT / ".qoder/skills/verify-crew/features"
        files = sorted(p.name for p in features.glob("*.md") if p.name != "README.md")
        self.assertGreaterEqual(len(files), 24)
        self.assertLessEqual(len(files), 28)
        for name in ("crew-msg-mark-read-default.md", "release-check-config-snapshot.md",
                     "dispatch-claude.md", "doctor-runtime-lock.md",
                     "doctor-guard-presence.md", "doctor-config-git-clean.md",
                     "guard-wake-state-driven.md"):
            self.assertFalse((features / name).exists(), f"已合并篇目仍存在：{name}")
        readme = (features / "README.md").read_text(encoding="utf-8")
        links = set(re.findall(r"\]\(\./([^)]+)\)", readme))
        self.assertEqual(set(files), links, "README 索引与 feature 文件不一致")
        for name in files:
            text = (features / name).read_text(encoding="utf-8")
            with self.subTest(feature=name):
                self.assertIn("适用版本：", text)
                for heading in ("## Sub-features", "## How to get to it",
                                "## Driving it", "## Gotchas"):
                    self.assertIn(heading, text)

    def test_agents_rewrite_archived(self):
        self.assertFalse((PROJECT_ROOT / "docs/crew/agents-rewrite-20261110.md").exists())
        archived = PROJECT_ROOT / "docs/历史/agents-rewrite-20261110.md"
        self.assertTrue(archived.is_file())


if __name__ == "__main__":
    unittest.main()
