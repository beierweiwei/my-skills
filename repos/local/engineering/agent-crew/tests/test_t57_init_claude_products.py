#!/usr/bin/env python3
"""T249：init/upgrade 单份角色源与组合产物废弃后的布局契约。

覆盖：
① role_stub_path 对 qoder/opencode/claude 统一落 `.crew/agents/<role>.md`；
② role_stub_content runtime 无关：frontmatter 仅 name/description，描述符无 runtime；
③ regenerate_composed_agents 返回空且不写 `.claude/.qoder/.opencode` 组合产物；
④ init 写 manifest：composedAgents 清空，roleStubs 指向 `.crew/agents` 单份角色源；
⑤ 旧组合产物辅助路径仅作迁移/诊断，不会被落盘。

运行：python3 -m unittest scripts.tests.test_t57_init_claude_products -v
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL_DIR))
from crew_cli.admin import init as init_mod  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from doctor_fixtures import ProjectFixture  # noqa: E402


class ClaudeSingleSourcePathContractTest(unittest.TestCase):
    def test_role_stub_path_single_source_for_all_runtimes(self):
        for runtime in ("qoder", "opencode", "claude"):
            with self.subTest(runtime=runtime):
                self.assertEqual(
                    Path(".crew/agents/builder.md"),
                    init_mod.role_stub_path(runtime, "builder"))

    def test_role_stub_content_claude(self):
        text = init_mod.role_stub_content("claude", "builder")
        self.assertIn("name: builder\n", text)
        self.assertIn("description: ", text)
        self.assertNotIn('"runtime"', text)
        self.assertIn('"id": "builder"', text)
        self.assertIn('"prompt": ".crew/agents/builder.md"', text)

    def test_role_stub_content_marks_claude_runtime_in_descriptor(self):
        text = init_mod.role_stub_content("claude", "runner")
        self.assertIn('"extends": "skill:runner"', text)
        self.assertNotIn('"runtime"', text)

    def test_role_stub_content_frontmatter_only_name_and_description(self):
        text = init_mod.role_stub_content("claude", "builder")
        frontmatter = text.split("---\n", 2)[1]
        keys = [line.split(":", 1)[0] for line in frontmatter.splitlines() if line.strip()]
        self.assertEqual(["name", "description"], keys)

    def test_role_stub_content_same_for_all_runtimes(self):
        texts = {runtime: init_mod.role_stub_content(runtime, "builder")
                 for runtime in ("qoder", "opencode", "claude")}
        self.assertEqual(1, len(set(texts.values())))


class ClaudeComposedProductRetiredTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fx = ProjectFixture(Path(self._tmp.name))
        self.fx.write_role("claude", "builder")

    def test_regenerate_composed_agents_returns_empty_and_writes_nothing(self):
        role = self.fx.root / ".crew/agents/builder.md"
        before = role.read_text(encoding="utf-8")
        generated = init_mod.regenerate_composed_agents(self.fx.root,
                                                        skill_root=self.fx.skill)
        self.assertEqual([], generated)
        self.assertEqual(before, role.read_text(encoding="utf-8"))
        for rel in (".claude/agents", ".qoder/agents", ".opencode/agent"):
            self.assertFalse((self.fx.root / rel).exists(), rel)

    def test_legacy_composed_agent_path_is_not_written(self):
        # 旧路径辅助函数保留作迁移/诊断引用，但 init 不再据此落盘。
        legacy = init_mod.composed_agent_path("claude", "builder")
        self.assertEqual(Path(".claude/agents/crew-builder.md"), legacy)
        self.assertFalse((self.fx.root / legacy).exists())

    def test_init_manifest_clears_composed_agents_and_tracks_role_stubs(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = init_mod.run(["--root", str(self.fx.root), "--yes"])
        self.assertEqual(0, code, out.getvalue())
        manifest = json.loads(
            (self.fx.root / "docs/crew/manifest.json").read_text(encoding="utf-8"))
        self.assertEqual([], manifest["composedAgents"])
        stub_paths = [item["path"] for item in manifest["roleStubs"]]
        self.assertIn(".crew/agents/builder.md", stub_paths)
        self.assertTrue(all(path.startswith(".crew/agents/")
                            for path in stub_paths), stub_paths)
        for rel in (".claude/agents", ".qoder/agents", ".opencode/agent"):
            self.assertFalse((self.fx.root / rel).exists(), rel)


if __name__ == "__main__":
    unittest.main()
