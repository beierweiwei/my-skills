#!/usr/bin/env python3
"""S5 覆盖层瘦身：指针化 + 单一项目扩展文件 + 与基类重复行=0。

只在项目侧存在时运行（独立分发布局 skip）。
- qoder helm/firstmate、opencode firstmate 覆盖层 ≤1.5KB；其他覆盖层 ≤1KB。
- 覆盖层正文与基类模板的归一化整行重复 = 0（排除 frontmatter/描述符/标题）。
- 项目独有内容（决策分流/问题升级（三样补齐）/需求完成度节点法/事故教训/
  数据安全指针/运行时差异）可在 `docs/crew/project-ext/role-ext.md` 找到。
- 组合产物与 manifest composedAgents sha 一致。

运行：python3 -m unittest scripts/tests/test_s5_overlay_slim.py -v
"""

from __future__ import annotations

import hashlib
import json
import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
ROLES = ("helm", "firstmate", "builder", "planner", "reviewer", "runner", "scout")
STACKS = ("qoder", "opencode", "claude")


def project_root() -> Path | None:
    candidate = REPO_ROOT.parents[4]
    if (candidate / "AGENTS.md").is_file() and (candidate / ".planning").is_dir():
        return candidate
    return None


PROJECT_ROOT = project_root()


def overlay_path(root: Path, stack: str, role: str) -> Path:
    if stack == "qoder":
        return root / ".qoder" / "agents" / f"{role}.md"
    if stack == "opencode":
        return root / ".opencode" / "agent" / f"{role}.md"
    return root / ".claude" / "agents" / f"{role}.md"


def body_lines(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    body = text.split("-->\n", 1)[1] if "-->\n" in text else text
    return [line.strip() for line in body.splitlines()]


def normalized(lines: list[str]) -> set[str]:
    out = set()
    for line in lines:
        if not line or line.startswith("#") or line.startswith("---") or line.startswith("<!--"):
            continue
        out.add(re.sub(r"\s+", " ", line))
    return out


@unittest.skipIf(PROJECT_ROOT is None, "独立分发布局无项目侧文件")
class OverlaySlimTest(unittest.TestCase):
    def test_size_limits(self):
        for stack in STACKS:
            for role in ROLES:
                path = overlay_path(PROJECT_ROOT, stack, role)
                size = path.stat().st_size
                limit = 1536 if role in ("helm", "firstmate") else 1024
                with self.subTest(path=str(path.relative_to(PROJECT_ROOT))):
                    self.assertLessEqual(size, limit, f"{path} {size}B > {limit}B")

    def test_no_duplicate_lines_with_base(self):
        offenders = []
        for stack in STACKS:
            for role in ROLES:
                base = normalized(
                    (REPO_ROOT / "templates" / "agents" / stack / f"{role}.md")
                    .read_text(encoding="utf-8").splitlines())
                overlay = normalized(
                    body_lines(overlay_path(PROJECT_ROOT, stack, role)))
                for line in sorted(overlay & base):
                    offenders.append(f"{stack}/{role}: {line[:60]}")
        self.assertEqual([], offenders, "覆盖层与基类存在重复行")

    def test_overlays_point_to_role_ext(self):
        for stack in STACKS:
            for role in ROLES:
                text = overlay_path(PROJECT_ROOT, stack, role).read_text(encoding="utf-8")
                with self.subTest(stack=stack, role=role):
                    self.assertIn("docs/crew/project-ext/role-ext.md", text)

    def test_unique_content_migrated(self):
        ext = (PROJECT_ROOT / "docs" / "crew" / "project-ext" / "role-ext.md").read_text(
            encoding="utf-8")
        for key in ("决策分流", "问题升级（三样补齐）", "需求完成度＝流程图节点法",
                    "事故教训", "数据安全指针", "运行时差异"):
            self.assertIn(key, ext, f"role-ext 缺少：{key}")

    def test_composed_manifest_matches(self):
        manifest = json.loads(
            (PROJECT_ROOT / "docs" / "crew" / "manifest.json").read_text(encoding="utf-8"))
        entries = manifest.get("composedAgents") or []
        self.assertTrue(entries)
        for entry in entries:
            text = (PROJECT_ROOT / entry["path"]).read_text(encoding="utf-8")
            with self.subTest(path=entry["path"]):
                self.assertEqual(entry["sha256"],
                                 hashlib.sha256(text.encode("utf-8")).hexdigest())


if __name__ == "__main__":
    unittest.main()
