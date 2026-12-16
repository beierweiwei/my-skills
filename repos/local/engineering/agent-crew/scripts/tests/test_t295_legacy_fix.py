#!/usr/bin/env python3
"""T295: remove legacy scripts bridge (F1), upgrade apply JSON (F2),
watchdog runtime dir (F3), old script copy cleanup (F4)."""

from __future__ import annotations

import contextlib
import importlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from crew_cli.admin import upgrade  # noqa: E402
from crew_cli.guard import handoff_model, runtime, watchdog  # noqa: E402
from crew_cli.ops.preflight import checks as preflight_checks  # noqa: E402
from crew_cli.plan import status as plan_status  # noqa: E402


def write_fixture_repo(root: Path) -> None:
    planning = root / ".planning"
    (planning / "portfolio").mkdir(parents=True)
    (planning / "s1").mkdir(parents=True)
    (root / ".crew" / "runtime").mkdir(parents=True)
    (planning / "portfolio" / "task_plan.md").write_text(
        "# Portfolio\n\n## Goal\n- 目标\n\n## Next Step\n- [ ] 推进流\n\n"
        "## Phases\n\n### Phase 1: 流一\n"
        "- plan: `.planning/s1/task_plan.md`\n**Status:** in_progress\n\n"
        "## Backlog\n\n| # | 目标 | P | 依赖 | 阻塞 |\n|---|---|---|---|---|\n"
        "| T1 | 样例待办 | P1 | - | 待排期 |\n",
        encoding="utf-8",
    )
    (planning / "portfolio" / "progress.md").write_text(
        "# Progress\n\n## 自动驾驶里程\n\n- 2026-12-16 10:00 **进展**：样例\n",
        encoding="utf-8",
    )
    (planning / "s1" / "task_plan.md").write_text(
        "# 流一\n\n## Goal\n- 流目标\n\n## Next Step\n\n"
        "- [ ] 样例下一步\n\n## Phases\n\n### Phase 1: 阶段一\n"
        "- [ ] 动作\n- owner: builder\n**Status:** in_progress\n\n"
        "## 最近完成\n\n- 完成项\n",
        encoding="utf-8",
    )


class LegacyBridgeRemovedTest(unittest.TestCase):
    def test_no_legacy_bridge_in_package(self) -> None:
        hits: list[str] = []
        for path in (ROOT / "crew_cli").rglob("*.py"):
            if "resources" in path.parts:
                continue
            text = path.read_text(encoding="utf-8")
            if ("load_scripts_module" in text or "guard.legacy" in text
                    or "from .legacy" in text):
                hits.append(str(path.relative_to(ROOT)))
        self.assertEqual([], hits)
        with self.assertRaises(ModuleNotFoundError):
            importlib.import_module("crew_cli.guard.legacy")

    def test_runtime_plan_status_uses_package(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_fixture_repo(root)
            code, output = runtime.run_plan_status_args(root, ["--write"])
            self.assertEqual(0, code, output)
            self.assertTrue((root / "docs" / "进度追踪.md").is_file())

    def test_reaper_apply_uses_package_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(
                    runtime, "run_main_capture", return_value=(0, "{}", "")) as cap:
                code, output = runtime.run_reaper_apply(
                    Path(tmp), Path(tmp) / ".crew" / "runtime")
        self.assertEqual((0, "{}"), (code, output))
        module = cap.call_args.args[0]
        argv = cap.call_args.args[1]
        self.assertEqual("crew_cli.reaper.cli", module.__name__)
        self.assertIn("--apply", argv)
        self.assertIn("--json", argv)

    def test_handoff_model_uses_package_modules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_fixture_repo(root)
            streams, portfolio, _cfg = handoff_model.load_context(root)
            self.assertEqual(1, len(streams))
            self.assertIsNotNone(portfolio)
            self.assertEqual([], handoff_model._receipt_rows(root))
        self.assertTrue(hasattr(handoff_model._plan_status(), "load_config"))
        self.assertTrue(hasattr(handoff_model._crew_msg(), "list_receipts"))

    def test_digest_boot_uses_package_preflight(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_fixture_repo(root)
            self.assertTrue(hasattr(
                plan_status._load_preflight_module(), "check_wake"))
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = plan_status.main(
                    ["--root", str(root), "--digest", "--boot"])
            self.assertEqual(0, rc, err.getvalue())
            self.assertNotIn("预检检查器加载失败", out.getvalue())

    def test_preflight_board_uses_package_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_fixture_repo(root)
            result = preflight_checks.check_board(root)
        self.assertNotIn("scripts/", result["source"])
        self.assertTrue(result["available"])


class UpgradeApplyJsonTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.report = {
            "root": str(self.root),
            "cliVersion": "1.0.0",
            "skillDir": ".qoder/skills/agent-crew",
            "skillVersion": {"installed": "0.9", "config": "0.9", "source": "1.0.0"},
            "assets": [],
            "changed": [".qoder/skills/agent-crew/SKILL.md"],
            "migrationNeeded": False,
            "versionMismatch": True,
        }
        self.patches = [
            mock.patch.object(upgrade, "_load_manifest", return_value={"skillVersion": "0.9"}),
            mock.patch.object(upgrade, "diff_report", return_value=self.report),
            mock.patch.object(upgrade, "skill_version", return_value="1.0.0"),
            mock.patch.object(upgrade.skill_store, "cli_version", return_value="1.0.0"),
            mock.patch.object(upgrade, "_apply_locked",
                              return_value=(None, {"backupId": "b123",
                                                   "written": ["SKILL.md"],
                                                   "migration": False})),
            mock.patch.object(upgrade.init_lib, "guard_absent_hint", return_value=""),
            mock.patch.object(upgrade.init_lib, "init_lock",
                              side_effect=lambda _root: contextlib.nullcontext()),
        ]
        for patcher in self.patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_main(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = upgrade.main(["--root", str(self.root), *args])
        return rc, out.getvalue(), err.getvalue()

    def test_apply_json_stdout_and_out_file(self) -> None:
        out_file = self.root / "upgrade.json"
        rc, out, err = self.run_main(
            "--apply", "--confirm", "--json", "--out", str(out_file))
        self.assertEqual(0, rc, err)
        payload = json.loads(out)
        self.assertEqual(payload, json.loads(out_file.read_text(encoding="utf-8")))
        self.assertTrue(payload["ok"])
        self.assertEqual("apply", payload["action"])
        self.assertEqual("b123", payload["backupId"])
        self.assertEqual(["SKILL.md"], payload["written"])
        self.assertEqual(self.report["changed"], payload["changed"])
        self.assertIn("upgrade 完成", payload["message"])
        self.assertNotIn("_error_stdout", payload)

    def test_apply_human_default_output_unchanged(self) -> None:
        rc, out, err = self.run_main("--apply", "--confirm")
        self.assertEqual(0, rc, err)
        self.assertIn("upgrade 完成：技能目录", out)
        self.assertIn("backup=b123", out)
        self.assertNotIn('"ok": true', out)

    def test_apply_json_missing_confirm(self) -> None:
        rc, out, err = self.run_main("--apply", "--json")
        self.assertEqual(2, rc)
        payload = json.loads(out)
        self.assertFalse(payload["ok"])
        self.assertIn("--confirm", payload["error"])
        self.assertEqual("", err)

    def test_apply_json_error_is_json(self) -> None:
        with mock.patch.object(upgrade, "_load_manifest",
                               side_effect=upgrade.UpgradeError("boom")):
            rc, out, err = self.run_main("--apply", "--confirm", "--json")
        self.assertEqual(1, rc)
        payload = json.loads(out)
        self.assertEqual("boom", payload["error"])
        self.assertEqual("", err)


class FakeProc:
    pid = 4242

    def poll(self):
        return None


class WatchdogRuntimeDirTest(unittest.TestCase):
    def _run_watchdog(self, root: Path, env: dict | None = None) -> int:
        probe = SimpleNamespace(returncode=1, stdout="", stderr="")
        with mock.patch.object(watchdog.subprocess, "run", return_value=probe), \
                mock.patch.object(watchdog.subprocess, "Popen",
                                  return_value=FakeProc()), \
                mock.patch.object(watchdog.time, "sleep", return_value=None):
            with mock.patch.dict(os.environ, env or {}, clear=True):
                return watchdog.main(["--root", str(root)])

    def test_default_log_under_crew_runtime_no_git_crew(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(root / ".crew" / "runtime", watchdog._crew_dir(root))
            self.assertEqual(0, self._run_watchdog(root))
            log = root / ".crew" / "runtime" / "guard.watchdog.log"
            self.assertIn("已拉起", log.read_text(encoding="utf-8"))
            self.assertFalse((root / ".git" / "crew").exists())

    def test_git_repo_log_under_crew_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            self.assertEqual(root / ".crew" / "runtime", watchdog._crew_dir(root))
            self.assertEqual(0, self._run_watchdog(root))
            self.assertTrue((root / ".crew" / "runtime" / "guard.watchdog.log").is_file())
            self.assertFalse((root / ".git" / "crew").exists())

    def test_env_override_keeps_custom_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            custom = root / "custom" / "watch.log"
            self.assertEqual(0, self._run_watchdog(
                root, {"CREW_GUARD_WATCHDOG_LOG": str(custom)}))
            self.assertIn("已拉起", custom.read_text(encoding="utf-8"))
            self.assertFalse(
                (root / ".crew" / "runtime" / "guard.watchdog.log").exists())


class UserFacingCopyTest(unittest.TestCase):
    def test_no_python_scripts_pointers_in_crew_cli(self) -> None:
        pattern = re.compile(r"python3\s+scripts/")
        # 白名单：旧派单装饰行去重兼容正则（存量 prompt 仍需识别），非用户面文案。
        whitelist = {"crew_cli/dispatch/dedupe.py"}
        hits: list[str] = []
        for path in (ROOT / "crew_cli").rglob("*.py"):
            if "resources" in path.parts:
                continue
            rel = path.relative_to(ROOT).as_posix()
            if rel in whitelist:
                continue
            for lineno, line in enumerate(
                    path.read_text(encoding="utf-8").splitlines(), 1):
                if pattern.search(line):
                    hits.append(f"{rel}:{lineno}")
        self.assertEqual([], hits)

    def test_help_examples_use_crew_commands(self) -> None:
        from crew_cli import cli

        commands = (
            ("guard", "watch"), ("guard", "events"), ("plan", "archive"),
            ("taskstate",), ("report",), ("evidence",), ("model",),
            ("pane-audit",), ("preflight",),
        )
        for argv in commands:
            with self.subTest(argv=argv):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    try:
                        rc = cli.main([*argv, "--help"])
                    except SystemExit as exc:
                        rc = int(exc.code or 0)
                self.assertEqual(0, rc, err.getvalue())
                self.assertNotIn("python3 scripts/", out.getvalue())

    def test_pane_audit_next_steps_use_crew(self) -> None:
        checks_src = (ROOT / "crew_cli" / "reaper" / "pane_audit"
                      / "checks.py").read_text(encoding="utf-8")
        self.assertIn("crew pane-audit --apply", checks_src)
        self.assertNotIn("python3 scripts/pane-audit.py", checks_src)


if __name__ == "__main__":
    unittest.main()
