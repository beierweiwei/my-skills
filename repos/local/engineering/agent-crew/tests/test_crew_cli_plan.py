"""T270 P2：crew_cli.plan 域（预算、依赖方向、facade 兼容与 CLI 接线）单测。"""

from __future__ import annotations

import ast
import contextlib
import importlib
import importlib.util
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from crew_cli import cli  # noqa: E402
from crew_cli import plan as pkg  # noqa: E402

PKG_DIR = ROOT / "crew_cli" / "plan"
SCRIPTS = ROOT / "scripts"
STAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}")


def _norm(text: str) -> str:
    return STAMP_RE.sub("<TS>", text)


def _write_repo(root: Path) -> None:
    planning = root / ".planning"
    (planning / "portfolio").mkdir(parents=True, exist_ok=True)
    (planning / "s1").mkdir(parents=True, exist_ok=True)
    (planning / "portfolio" / "task_plan.md").write_text(
        "# Portfolio\n\n## Goal\n- 目标\n\n## Next Step\n- [ ] 推进流\n\n"
        "## Phases\n\n### Phase 1: 流一\n"
        "- plan: `.planning/s1/task_plan.md`\n**Status:** in_progress\n\n"
        "## Backlog\n\n| # | 目标 | P | 依赖 | 阻塞 |\n|---|---|---|---|---|\n"
        "| T1 | 样例待办 | P1 | - | 待排期 |\n", encoding="utf-8")
    (planning / "portfolio" / "progress.md").write_text(
        "# Progress\n\n## 自动驾驶里程\n\n- 2026-12-16 10:00 **进展**：样例\n",
        encoding="utf-8")
    (planning / "s1" / "task_plan.md").write_text(
        "# 流一\n\n## Goal\n- 流目标\n\n## Next Step\n\n"
        "- [ ] 样例下一步\n\n## Phases\n\n### Phase 1: 阶段一\n"
        "- [ ] 动作\n- owner: builder\n**Status:** in_progress\n\n"
        "## 最近完成\n\n- 完成项\n", encoding="utf-8")


class PlanPackageBudgetTest(unittest.TestCase):
    def test_files_within_1000_lines(self) -> None:
        for path in sorted(PKG_DIR.rglob("*.py")):
            with self.subTest(module=str(path.relative_to(PKG_DIR))):
                self.assertLessEqual(
                    len(path.read_text(encoding="utf-8").splitlines()), 1000)

    def test_functions_within_80_lines(self) -> None:
        for path in sorted(PKG_DIR.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    with self.subTest(module=str(path.relative_to(PKG_DIR)),
                                      function=node.name):
                        self.assertLessEqual(node.end_lineno - node.lineno + 1, 80)

    def test_no_sys_path_insert_or_sibling_spec_load(self) -> None:
        for path in sorted(PKG_DIR.rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            with self.subTest(module=str(path.relative_to(PKG_DIR))):
                self.assertNotIn("sys.path.insert", text)
                self.assertNotIn("spec_from_file_location", text)

    def test_dependency_direction(self) -> None:  # noqa: C901
        # F1 去 legacy 脚本桥后 plan 复用包内 preflight（ops）；guard 经包内 plan 调用（下条放行）。
        allowed = {"core", "docmodel", "guard", "plan", "ops"}
        for path in sorted(PKG_DIR.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                mod = ""
                if isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    if node.level == 2 and mod:
                        self.assertIn(mod.split(".")[0], allowed,
                                      f"{path.name}: {mod}")
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.startswith("crew_cli."):
                            self.assertIn(alias.name.split(".")[1], allowed,
                                          f"{path.name}: {alias.name}")
        for sub in ("core", "docmodel", "dispatch", "reaper"):
            for path in sorted((ROOT / "crew_cli" / sub).rglob("*.py")):
                tree = ast.parse(path.read_text(encoding="utf-8"))
                hits: list[str] = []
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            if "plan" in alias.name.split("."):
                                hits.append(alias.name)
                    elif isinstance(node, ast.ImportFrom):
                        mod = node.module or ""
                        if "plan" in mod.split("."):
                            hits.append(mod)
                with self.subTest(module=f"{sub}/{path.name}"):
                    self.assertEqual([], hits)


class PlanFacadeCompatTest(unittest.TestCase):
    def test_facade_exposes_legacy_symbols(self) -> None:
        for name in (
            "Plan", "load_config", "load_plans", "resolve_root", "parse_plan",
            "render", "handover", "digest", "brief", "check_fresh", "run_lint",
            "rotate", "archive_done", "streams", "main", "build_parser",
            "selftest", "derive_promises", "_handover_budget", "_entry_blocks",
            "BOARD_VERSION", "HANDOVER_MAX_BYTES", "BRIEF_TABLE_HEADER",
            "BOOT_MAX_BYTES", "DIGEST_MAX_BYTES",
        ):
            with self.subTest(name=name):
                self.assertTrue(hasattr(pkg, name))

    def test_facade_patch_propagates_to_submodules(self) -> None:
        original = pkg._boot_runtime
        fake = lambda _root, _cfg: {"available": False, "error": "stub"}  # noqa: E731
        pkg._boot_runtime = fake
        try:
            self.assertIs(pkg._boot_runtime, fake)
            patched = [mod for mod in pkg._loaded
                       if "_boot_runtime" in mod.__dict__]
            self.assertTrue(patched)
            for mod in patched:
                self.assertIs(mod.__dict__["_boot_runtime"], fake)
        finally:
            pkg._boot_runtime = original

    def test_old_script_thin_delegate_forwards_symbols(self) -> None:
        spec = _support.spec_from_file_location(
            "plan_status_t270_probe", SCRIPTS / "plan-status.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["plan_status_t270_probe"] = mod
        spec.loader.exec_module(mod)
        try:
            self.assertTrue(callable(mod.render))
            self.assertTrue(mod.Plan is importlib.import_module(
                "crew_cli.plan.model").Plan)
        finally:
            sys.modules.pop("plan_status_t270_probe", None)


class PlanCliWiringTest(unittest.TestCase):
    def _capture(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as exc:
                rc = int(exc.code or 0)
        return rc, out.getvalue(), err.getvalue()

    def test_help_matches_legacy_scripts(self) -> None:
        for cmd, script, args in (
                ("status", "plan-status.py", ["plan", "status", "--help"]),
                ("archive", "plan-archive.py", ["plan", "archive", "--help"])):
            with self.subTest(cmd=cmd):
                new_rc, new_out, new_err = self._capture(args)
                old = subprocess.run(
                    [*_support.script_argv(SCRIPTS / script), "--help"],
                    capture_output=True, text=True)
                self.assertEqual(0, new_rc)
                self.assertEqual(old.returncode, new_rc)
                self.assertEqual(old.stdout, new_out)
                self.assertEqual(old.stderr, new_err)
                self.assertEqual("", new_err)

    def test_plan_group_help_and_top_help_wired(self) -> None:
        rc, out, _ = self._capture(["plan", "--help"])
        self.assertEqual(0, rc)
        self.assertIn("status", out)
        self.assertIn("archive", out)
        top_rc, top_out, _ = self._capture(["--help"])
        self.assertEqual(0, top_rc)
        line = next(line for line in top_out.splitlines() if "plan 域命令" in line)
        self.assertIn("已接线", line)

    def test_brief_write_check_fresh_handover_and_lint_equivalence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            _write_repo(root)
            for args in (
                    ["--brief"],
                    ["--write"],
                    ["--check-fresh"],
                    ["--handover"],
                    ["--lint"]):
                with self.subTest(args=args):
                    new_rc, new_out, new_err = self._capture(
                        ["plan", "status", "--root", str(root), *args])
                    old = subprocess.run(
                        [*_support.script_argv(SCRIPTS / "plan-status.py"),
                         "--root", str(root), *args],
                        capture_output=True, text=True)
                    self.assertEqual(old.returncode, new_rc)
                    self.assertEqual(_norm(old.stdout), _norm(new_out))
                    self.assertEqual(_norm(old.stderr), _norm(new_err))

    def test_archive_dry_run_equivalence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            _write_repo(root)
            new_rc, new_out, new_err = self._capture(
                ["plan", "archive", "--root", str(root), "--task", "s1"])
            old = subprocess.run(
                [*_support.script_argv(SCRIPTS / "plan-archive.py"),
                 "--root", str(root), "--task", "s1"],
                capture_output=True, text=True)
            self.assertEqual(old.returncode, new_rc)
            self.assertEqual(old.stdout, new_out)
            self.assertEqual(old.stderr, new_err)

    def test_any_cwd_import_and_run(self) -> None:
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            try:
                rc, out, err = self._capture(["plan", "status", "--help"])
            finally:
                os.chdir(cwd)
        self.assertEqual(0, rc)
        self.assertIn("plan-status.py", out)
        self.assertEqual("", err)


if __name__ == "__main__":
    unittest.main()
