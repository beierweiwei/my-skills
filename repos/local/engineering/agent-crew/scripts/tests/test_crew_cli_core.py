"""T266 P1：crew_cli.core（paths/config/util）与 cli 顶层入口单测。"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from crew_cli import __version__, cli  # noqa: E402
from crew_cli.core import config, paths, util  # noqa: E402


def _make_skill(root: Path, rel: str, version: str | None = "2.2.115",
                *, references: bool = True) -> Path:
    d = root / rel
    (d).mkdir(parents=True, exist_ok=True)
    if references:
        (d / "references").mkdir(exist_ok=True)
    front = "---\nname: agent-crew\n"
    if version is not None:
        front += f"version: {version}\n"
    front += "---\n# agent-crew\n"
    (d / "SKILL.md").write_text(front, encoding="utf-8")
    return d


class SkillRootDiscoveryTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_missing_raises_with_crew_init_guidance(self) -> None:
        with self.assertRaises(paths.ProjectSkillRootError) as ctx:
            paths.discover_skill_root(self.root)
        self.assertIn("crew init", str(ctx.exception))

    def test_priority_qoder_over_claude(self) -> None:
        _make_skill(self.root, ".claude/skills/agent-crew")
        qoder = _make_skill(self.root, ".qoder/skills/agent-crew")
        self.assertEqual(paths.discover_skill_root(self.root), qoder.resolve())

    def test_single_runtime_fallback(self) -> None:
        claude = _make_skill(self.root, ".claude/skills/agent-crew")
        self.assertEqual(paths.discover_skill_root(self.root), claude.resolve())

    def test_candidate_without_references_is_skipped(self) -> None:
        _make_skill(self.root, ".qoder/skills/agent-crew", references=False)
        claude = _make_skill(self.root, ".claude/skills/agent-crew")
        self.assertEqual(paths.discover_skill_root(self.root), claude.resolve())

    def test_multiple_same_version_takes_first(self) -> None:
        qoder = _make_skill(self.root, ".qoder/skills/agent-crew", "2.2.115")
        _make_skill(self.root, ".opencode/skills/agent-crew", "2.2.115")
        self.assertEqual(paths.discover_skill_root(self.root), qoder.resolve())

    def test_multiple_version_conflict_raises_listing_candidates(self) -> None:
        _make_skill(self.root, ".qoder/skills/agent-crew", "2.2.115")
        _make_skill(self.root, ".claude/skills/agent-crew", "2.2.114")
        with self.assertRaises(paths.ProjectSkillRootError) as ctx:
            paths.discover_skill_root(self.root)
        msg = str(ctx.exception)
        self.assertIn(".qoder/skills/agent-crew", msg)
        self.assertIn(".claude/skills/agent-crew", msg)
        self.assertIn("2.2.114", msg)

    def test_read_skill_version_and_errors(self) -> None:
        skill = _make_skill(self.root, ".qoder/skills/agent-crew", "2.2.115")
        self.assertEqual(paths.read_skill_version(skill), "2.2.115")
        bad = _make_skill(self.root, ".claude/skills/agent-crew", version=None)
        with self.assertRaises(paths.ProjectSkillRootError):
            paths.read_skill_version(bad)
        with self.assertRaises(paths.ProjectSkillRootError):
            paths.read_skill_version(self.root / "nope")


class PathsCompatTest(unittest.TestCase):
    def test_layout_helpers_and_config_priority(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".crew").mkdir()
            (root / ".planning").mkdir()
            (root / ".planning/orchestration.json").write_text("{}", encoding="utf-8")
            self.assertEqual(paths.crew_dir(root), root.resolve() / ".crew/runtime")
            self.assertEqual(paths.crew_root(root), root.resolve() / ".crew")
            self.assertEqual(paths.agents_dir(root), root.resolve() / ".crew/agents")
            self.assertEqual(paths.config_rel(root), ".planning/orchestration.json")
            (root / ".crew/orchestration.json").write_text("{}", encoding="utf-8")
            self.assertEqual(paths.config_rel(root), ".crew/orchestration.json")

    def test_peer_inbox_non_git_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inbox, code, detail = paths.peer_inbox(tmp)
            self.assertIsNone(inbox)
            self.assertEqual(code, "not_git")
            self.assertTrue(detail)


class ConfigTest(unittest.TestCase):
    def test_deep_merge_and_load(self) -> None:
        merged = config.deep_merge({"a": {"b": 1, "c": 2}}, {"a": {"b": 3}})
        self.assertEqual(merged, {"a": {"b": 3, "c": 2}})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = config.load_config(root)
            self.assertEqual(cfg["portfolioDir"], ".planning/portfolio")
            (root / ".crew").mkdir()
            (root / ".crew/orchestration.json").write_text(
                json.dumps({"helm": {"tabLabel": "自定义总舵"}}), encoding="utf-8")
            cfg = config.load_config(root)
            self.assertEqual(cfg["helm"]["tabLabel"], "自定义总舵")

    def test_helm_tab_recognition(self) -> None:
        labels = config.load_helm_labels(".")
        self.assertIn("总舵", labels)
        self.assertTrue(config.is_helm_tab({"label": "总舵·继任3"}, labels))
        self.assertTrue(config.is_helm_tab({"label": "【总舵】"}, labels))
        self.assertFalse(config.is_helm_tab({"label": "非总舵"}, labels))
        agents = [{"tab_id": "t1", "pane_id": "p1"}]
        panes = [{"pane_id": "p1", "tab_id": "t1"}]
        tabs = [{"tab_id": "t1", "label": "总舵"}]
        self.assertEqual(len(config.agents_in_helm_tabs(agents, panes, tabs)), 1)


class UtilTest(unittest.TestCase):
    def test_utc_now_format(self) -> None:
        self.assertRegex(util.utc_now(), r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

    def test_atomic_writes_and_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            text_path = root / "a.txt"
            util.atomic_write_text(text_path, "hello")
            self.assertEqual(text_path.read_text(encoding="utf-8"), "hello")
            os.chmod(text_path, 0o640)
            util.atomic_write_text(text_path, "world")
            self.assertEqual(text_path.stat().st_mode & 0o777, 0o640)
            json_path = root / "b.json"
            util.atomic_write_json(json_path, {"k": "值"})
            self.assertEqual(json.loads(json_path.read_text(encoding="utf-8")), {"k": "值"})

    def test_file_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "x.lock"
            with util.file_lock(lock):
                self.assertTrue(lock.exists())


class CliTest(unittest.TestCase):
    def _capture(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as exc:
                rc = int(exc.code or 0)
        return rc, out.getvalue(), err.getvalue()

    def test_version(self) -> None:
        rc, out, _ = self._capture(["--version"])
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), f"crew {__version__}")
        self.assertRegex(__version__, r"^\d+\.\d+\.\d+$")

    def test_help_lists_domains(self) -> None:
        rc, out, _ = self._capture(["--help"])
        self.assertEqual(rc, 0)
        for name in ("dispatch", "guard", "plan", "msg", "ops", "handoff",
                     "doctor", "init", "ticket", "start-helm"):
            self.assertIn(name, out)

    def test_no_command_prints_help(self) -> None:
        rc, out, _ = self._capture([])
        self.assertEqual(rc, 0)
        self.assertIn("usage: crew", out)

    def test_wired_commands_help(self) -> None:
        # T268..T273 已接线；T285 P3 收尾壳命令与 taskstate 全部接线
        rc, out, _ = self._capture(["dispatch", "--help"])
        self.assertEqual(rc, 0)
        self.assertIn("compose", out)
        rc, out, _ = self._capture(["guard", "--help"])
        self.assertEqual(rc, 0)
        self.assertIn("--self-check", out)
        rc, out, _ = self._capture(["handoff", "--help"])
        self.assertEqual(rc, 0)
        self.assertIn("write", out)
        rc, out, _ = self._capture(["init", "--help"])
        self.assertEqual(rc, 0)
        self.assertIn("usage: init.py", out)
        rc, out, _ = self._capture(["doctor", "--help"])
        self.assertEqual(rc, 0)
        self.assertIn("usage: doctor.py", out)
        rc, out, _ = self._capture(["start-agent", "--help"])
        self.assertEqual(rc, 0)
        self.assertIn("crew start-agent", out)
        rc, out, _ = self._capture(["start-helm", "--help"])
        self.assertEqual(rc, 0)
        self.assertIn("crew start-helm", out)
        rc, out, _ = self._capture(["taskstate", "--help"])
        self.assertEqual(rc, 0)
        self.assertIn("usage: crew_taskstate.py", out)

    def test_group_help(self) -> None:
        rc, out, _ = self._capture(["guard", "--help"])
        self.assertEqual(rc, 0)
        self.assertIn("--root", out)
        self.assertIn("--once", out)


if __name__ == "__main__":
    unittest.main()
