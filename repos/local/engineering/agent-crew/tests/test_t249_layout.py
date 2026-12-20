#!/usr/bin/env python3
"""T249：.crew 单一布局 / 角色单份真源 / progress 统一写入口 / 迁移门禁。"""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
ROOT = SCRIPTS
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from crew_cli.admin import init as init_lib  # noqa: E402
from crew_cli.core import paths as crew_paths  # noqa: E402


def load_module(name: str, filename: str):
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


dispatch = load_module("dispatch_t249", "dispatch.py")
crew_config = load_module("crew_config_t249", "crew_config.py")
doctor_mod = load_module("doctor_t249", "doctor.py")
crew_read = load_module("crew_read_t249", "crew-read.py")
crew_ops_ext = load_module("crew_ops_ext_t249", "crew_ops_ext.py")
crew_ops = load_module("crew_ops_t249", "crew-ops.py")


def write_role(root: Path, role: str = "builder", *, runtime_field: bool = False) -> Path:
    path = root / ".crew/agents" / f"{role}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = {
        "id": role,
        "extends": f"skill:{role}",
        "managed": False,
        "capabilities": ["read", "write-code", "run-commands"],
        "gates": [],
        "lifecycle": "keep-until",
        "prompt": f".crew/agents/{role}.md",
    }
    if runtime_field:
        descriptor["runtime"] = "qoder"
    path.write_text(
        "---\n"
        f"name: {role}\n"
        "description: 项目 Builder\n"
        "---\n"
        "<!-- crew-role\n"
        + json.dumps(descriptor, ensure_ascii=False)
        + "\n-->\n# Builder\n\n## 项目补充\n- 项目增量\n",
        encoding="utf-8",
    )
    return path


def make_project(root: Path, *, config_dir: str = ".crew") -> Path:
    (root / ".git").mkdir(parents=True, exist_ok=True)
    cfg_dir = root / config_dir
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = cfg_dir / "orchestration.json"
    cfg_path.write_text(json.dumps({
        "schemaVersion": 1,
        "projectId": "demo",
        "skillRoot": str(ROOT),
        "agents": {"default": {"backend": "claude", "model": ""},
                   "roles": {"builder": {"backend": "claude", "model": ""}}},
    }), encoding="utf-8")
    return cfg_path


class LayoutTest(unittest.TestCase):
    def test_crew_dir_and_peer_inbox_use_new_runtime_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
            self.assertEqual(root.resolve() / ".crew/runtime", crew_paths.crew_dir(root))
            inbox, code, _ = crew_paths.peer_inbox(root)
            self.assertEqual("ok", code)
            self.assertEqual(root.resolve() / ".crew/runtime/inbox", inbox)

    def test_find_config_prefers_crew_and_keeps_legacy_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".planning").mkdir()
            legacy = root / ".planning/orchestration.json"
            legacy.write_text("{}", encoding="utf-8")
            self.assertEqual((legacy, ".planning/orchestration.json"),
                             crew_paths.find_config(root))
            new = root / ".crew/orchestration.json"
            new.parent.mkdir()
            new.write_text("{}", encoding="utf-8")
            self.assertEqual((new, ".crew/orchestration.json"),
                             crew_paths.find_config(root))
            self.assertEqual(new, crew_config.resolve_config_path(root))

    def test_ensure_runtime_ignored_migrates_old_crew_ignore(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".gitignore").write_text(".crew/\nfoo\n", encoding="utf-8")
            self.assertTrue(crew_paths.ensure_runtime_ignored(root))
            lines = (root / ".gitignore").read_text(encoding="utf-8").splitlines()
            self.assertNotIn(".crew/", lines)
            self.assertIn(".crew/runtime/", lines)
            self.assertFalse(crew_paths.ensure_runtime_ignored(root))

    def test_migrate_legacy_config_roles_runtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
            make_project(root, config_dir=".planning")
            old_role = root / ".qoder/agents/crew/builder.md"
            old_role.parent.mkdir(parents=True)
            old_role.write_text("<!---->\n", encoding="utf-8")
            old_stub = root / ".claude/agents/builder.md"
            old_stub.parent.mkdir(parents=True)
            old_stub.write_text(
                "---\nname: builder\n---\n<!-- crew-role\n{}\n-->\n## 项目补充\n- 旧增量\n",
                encoding="utf-8")
            (root / ".git/crew").mkdir(parents=True)
            (root / ".git/crew/agent-log.jsonl").write_text("{}\n", encoding="utf-8")
            self.assertTrue(init_lib.migrate_legacy_config(root))
            self.assertTrue((root / ".crew/orchestration.json").is_file())
            self.assertFalse((root / ".planning/orchestration.json").exists())
            removed = init_lib.migrate_legacy_roles(root)
            self.assertIn(".qoder/agents/crew/builder.md", removed)
            self.assertFalse(init_lib.legacy_role_files(root))
            new_role = root / ".crew/agents/builder.md"
            self.assertTrue(new_role.is_file())
            self.assertNotIn('"runtime"', new_role.read_text(encoding="utf-8"))
            self.assertIn("旧增量", new_role.read_text(encoding="utf-8"))
            init_lib.migrate_legacy_runtime(root)
            self.assertTrue((root / ".crew/runtime/agent-log.jsonl").is_file())
            self.assertFalse((root / ".git/crew").exists())


class RoleComposeTest(unittest.TestCase):
    def test_compose_single_role_and_manual_compose(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_project(root)
            write_role(root)
            outcome = dispatch.build_compose(root, "builder", "claude")
            self.assertTrue(outcome.ok, outcome.errors)
            self.assertEqual(".crew/agents/builder.md",
                             outcome.role_path.relative_to(root).as_posix())
            self.assertIn("项目增量", outcome.composed_body)
            self.assertIn("Builder", outcome.composed_body)

    def test_descriptor_rejects_legacy_runtime_field(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_project(root)
            write_role(root, runtime_field=True)
            outcome = dispatch.build_compose(root, "builder", "claude")
            self.assertFalse(outcome.ok)
            self.assertTrue(any("runtime" in item for item in outcome.errors))

    def test_role_file_absent_gives_layout_guidance(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_project(root)
            legacy = root / ".claude/agents/crew-builder.md"
            legacy.parent.mkdir(parents=True)
            legacy.write_text("x", encoding="utf-8")
            with self.assertRaises(dispatch.DispatchError) as ctx:
                dispatch.locate_role(root, "builder", "claude")
            self.assertIn(".crew/agents/builder.md", str(ctx.exception))
            self.assertIn(".claude/agents/crew-builder.md", str(ctx.exception))

    def test_first_inject_template_points_to_role_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_project(root)
            write_role(root)
            message = dispatch._build_first_message(root, "b-t249", "builder")
            self.assertIn("crew read role builder", message)
            self.assertIn("工单随后续消息投递，收到后执行", message)
            self.assertNotIn(".crew/agents/builder.md", message)
            self.assertNotIn("启动摘要", message)
            self.assertNotIn("动作清单", message)
            self.assertNotIn("职责边界", message)


class DeliverTest(unittest.TestCase):
    def test_deliver_qoder_uses_inline_system_prompt_and_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_project(root)
            write_role(root)
            outcome = dispatch.build_compose(root, "builder", "qoder")
            self.assertTrue(outcome.ok, outcome.errors)
            calls = []
            with mock.patch.object(
                    dispatch, "run_herdr",
                    side_effect=lambda argv, **kw: (
                        calls.append(argv) or (
                            "user@host:~$ " if argv[:3] == ["herdr", "pane", "read"]
                            else ""))):
                result = dispatch.deliver_qoder(outcome, "b-1", "pane-1", root,
                                                "bypass_permissions", "")
            self.assertEqual("inline-role", result["delivery"])
            self.assertEqual(".crew/agents/builder.md", result["roleFile"])
            starts = [c for c in calls if c[:3] == ["herdr", "agent", "start"]]
            prompts = [c for c in calls if c[:3] == ["herdr", "agent", "prompt"]]
            self.assertEqual(1, len(starts), calls)
            self.assertEqual(1, len(prompts), calls)
            start = starts[0]
            self.assertIn("--append-system-prompt", start)
            self.assertNotIn("--agent", start)
            self.assertEqual(
                dispatch._build_first_message(root, "b-1", "builder"),
                prompts[0][-1])
            self.assertIn("crew read role builder", prompts[0][-1])
            self.assertIn(".crew/agents/builder.md", outcome.role_path.as_posix())
            self.assertFalse((root / ".qoder/agents").exists())

    def test_deliver_claude_ignores_legacy_runtime_agent_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_project(root)
            write_role(root)
            outcome = dispatch.build_compose(root, "builder", "claude")
            calls = []
            with mock.patch.object(
                    dispatch, "run_herdr",
                    side_effect=lambda argv, **kw: (
                        calls.append(argv) or (
                            "user@host:~$ " if argv[:3] == ["herdr", "pane", "read"]
                            else ""))):
                result = dispatch.deliver_claude(outcome, "b-1", "pane-1", root,
                                                 "bypass_permissions", "")
            self.assertEqual("single-role", result["delivery"])
            self.assertEqual(".crew/agents/builder.md", result["roleFile"])
            prompts = [c for c in calls if c[:3] == ["herdr", "agent", "prompt"]]
            self.assertEqual(1, len(prompts), calls)
            self.assertEqual(
                dispatch._build_first_message(root, "b-1", "builder"),
                prompts[0][-1])
            self.assertIn("crew read role builder", prompts[0][-1])
            self.assertFalse((root / ".claude/agents").exists())

    def test_deliver_opencode_uses_same_minimal_first_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_project(root)
            write_role(root)
            outcome = dispatch.build_compose(root, "builder", "opencode")
            self.assertTrue(outcome.ok, outcome.errors)
            calls = []
            with mock.patch.object(
                    dispatch, "run_herdr",
                    side_effect=lambda argv, **kw: (
                        calls.append(argv) or (
                            "user@host:~$ " if argv[:3] == ["herdr", "pane", "read"]
                            else ""))):
                dispatch.deliver_opencode(outcome, "b-1", "pane-1", root, None)
            prompts = [c for c in calls if c[:3] == ["herdr", "agent", "prompt"]]
            self.assertEqual(1, len(prompts), calls)
            self.assertEqual(
                dispatch._build_first_message(root, "b-1", "builder"),
                prompts[0][-1])
            self.assertIn("crew read role builder", prompts[0][-1])


class ReadRoleTest(unittest.TestCase):
    def test_crew_read_resolves_single_role_and_composes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_project(root)
            write_role(root)
            path = crew_read._resolve_role("builder", root, "claude")
            self.assertEqual((root / ".crew/agents/builder.md").resolve(),
                             path.resolve())
            text = crew_read._load_role_text(path, root, "claude")
            self.assertIn("项目增量", text)
            self.assertIn("角色真源", text)

    def test_crew_read_legacy_layout_hint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_project(root)
            old = root / ".qoder/agents/crew/builder.md"
            old.parent.mkdir(parents=True)
            old.write_text("x", encoding="utf-8")
            with self.assertRaises(FileNotFoundError) as ctx:
                crew_read._resolve_role("builder", root, "qoder")
            self.assertIn("crew init --yes", str(ctx.exception))


class ProgressAppendTest(unittest.TestCase):
    def test_progress_append_top_and_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            flow = root / ".planning/release-demo"
            flow.mkdir(parents=True)
            path = flow / "progress.md"
            path.write_text("# Progress\n\n## 自动驾驶里程\n- 2026-12-14 old\n\n## 其它\n- x\n",
                            encoding="utf-8")
            crew_ops_ext.bind_ops(crew_ops)
            args = type("Args", (), {"flow": "release-demo",
                                     "entry": "2026-12-15 new",
                                     "section": "自动驾驶里程"})()
            out = io.StringIO()
            with redirect_stdout(out):
                rc = crew_ops_ext.cmd_progress_append(args, root)
            self.assertEqual(0, rc)
            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertEqual("- 2026-12-15 new", lines[3])
            self.assertEqual("- 2026-12-14 old", lines[4])
            # 格式非法：空/换行/超长
            for bad in ("", "a\nb", "x" * 5000):
                args = type("Args", (), {"flow": "release-demo",
                                         "entry": bad,
                                         "section": "自动驾驶里程"})()
                with self.assertRaises(crew_ops.OpsError):
                    crew_ops_ext.cmd_progress_append(args, root)
            # section 不存在时创建
            args = type("Args", (), {"flow": "release-demo",
                                     "entry": "entry2",
                                     "section": "新节"})()
            with redirect_stdout(io.StringIO()):
                self.assertEqual(0, crew_ops_ext.cmd_progress_append(args, root))
            self.assertIn("- entry2", path.read_text(encoding="utf-8"))
            self.assertFalse(list(flow.glob("progress.md.*.tmp")))


class ListCommandTest(unittest.TestCase):
    """T252：单份角色源 runtime=None 时 `dispatch list` 文本/JSON 均不崩。"""

    @staticmethod
    def _args(as_json: bool):
        return type("Args", (), {"json": as_json, "queues": False, "stale": False})()

    def _make_root(self, root: Path) -> None:
        make_project(root)
        for role in dispatch.CORE_ROLES:
            write_role(root, role)

    def test_list_text_tolerates_null_runtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_root(root)
            out = io.StringIO()
            with redirect_stdout(out):
                rc = dispatch.cmd_list(self._args(False), root)
            self.assertEqual(0, rc)
            lines = out.getvalue().splitlines()
            self.assertEqual(len(dispatch.CORE_ROLES), len(lines))
            self.assertTrue(all(line.startswith("-       ") for line in lines))
            self.assertEqual(set(dispatch.CORE_ROLES), {line.split()[1] for line in lines})

    def test_list_json_keeps_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_root(root)
            out = io.StringIO()
            with redirect_stdout(out):
                rc = dispatch.cmd_list(self._args(True), root)
            self.assertEqual(0, rc)
            payload = json.loads(out.getvalue())
            roles = payload["roles"]
            self.assertEqual(len(dispatch.CORE_ROLES), len(roles))
            self.assertEqual({None}, {role["runtime"] for role in roles})
            self.assertEqual(
                {"path", "runtime", "core", "id", "extends", "enabled", "errors"},
                set(roles[0]))
            self.assertEqual(set(dispatch.CORE_ROLES), {role["id"] for role in roles})


class DoctorLayoutTest(unittest.TestCase):
    def _run_doctor(self, root: Path) -> dict:
        fx = doctor_mod.Doctor(root, strict=False, profile="dev")
        results = {
            "role.legacy_layout": fx.check_role_legacy_layout(),
            "role.progress_guard": fx.check_role_progress_guard(),
        }
        return {key: (value.status, value.detail) for key, value in results.items()}

    def test_doctor_flags_legacy_layout_and_progress_direct_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_project(root)
            (root / ".planning").mkdir(parents=True, exist_ok=True)
            (root / ".planning/orchestration.json").write_text("{}", encoding="utf-8")
            old = root / ".qoder/agents/crew/builder.md"
            old.parent.mkdir(parents=True)
            old.write_text("x", encoding="utf-8")
            role = write_role(root)
            role.write_text(role.read_text(encoding="utf-8") + "\n读取请直接 Read progress.md\n",
                            encoding="utf-8")
            results = self._run_doctor(root)
            self.assertEqual("fail", results["role.legacy_layout"][0])
            self.assertEqual("fail", results["role.progress_guard"][0])

    def test_doctor_passes_clean_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_project(root)
            write_role(root)
            results = self._run_doctor(root)
            self.assertEqual("pass", results["role.legacy_layout"][0])
            self.assertEqual("pass", results["role.progress_guard"][0])

    def test_overlay_label_uses_any_for_null_runtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_project(root)
            role = write_role(root)
            role.write_text(role.read_text(encoding="utf-8") + "\n" + "x" * 1200 + "\n",
                            encoding="utf-8")
            result = doctor_mod.Doctor(root, strict=False, profile="dev") \
                .check_role_overlay_budget()
            self.assertNotIn("None/", result.detail)
            self.assertIn("any/builder", result.detail)


class PreflightLayoutTest(unittest.TestCase):
    """T250：preflight layout 检查项必须有标题（T249 漏登记 TITLES → KeyError）。"""

    def test_layout_check_clean_and_legacy_have_title(self):
        preflight = load_module("crew_preflight_t249", "crew-preflight.py")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_project(root)
            clean = preflight.check_layout(root)
            self.assertEqual("layout", clean["id"])
            self.assertTrue(clean["title"])
            self.assertTrue(clean["ok"])
            legacy = root / ".qoder/agents/crew/builder.md"
            legacy.parent.mkdir(parents=True)
            legacy.write_text("x", encoding="utf-8")
            dirty = preflight.check_layout(root)
            self.assertFalse(dirty["ok"])
            self.assertEqual(clean["title"], dirty["title"])


if __name__ == "__main__":
    unittest.main()
