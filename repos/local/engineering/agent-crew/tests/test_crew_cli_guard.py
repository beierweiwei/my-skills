"""T268 P2：crew_cli.guard 域（拆分预算、依赖方向、facade 兼容与 CLI 接线）单测。"""

from __future__ import annotations

import ast
import contextlib
import io
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from crew_cli import cli  # noqa: E402
from crew_cli import guard as pkg  # noqa: E402

PKG_DIR = ROOT / "crew_cli" / "guard"


class GuardPackageBudgetTest(unittest.TestCase):
    def test_files_within_1000_lines(self) -> None:
        for path in sorted(PKG_DIR.glob("*.py")):
            with self.subTest(module=path.name):
                self.assertLessEqual(
                    len(path.read_text(encoding="utf-8").splitlines()), 1000)

    def test_functions_within_80_lines(self) -> None:
        for path in sorted(PKG_DIR.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    with self.subTest(module=path.name, function=node.name):
                        self.assertLessEqual(
                            node.end_lineno - node.lineno + 1, 80)

    def test_no_sys_path_insert_or_sibling_spec_load(self) -> None:
        for path in sorted(PKG_DIR.glob("*.py")):
            text = path.read_text(encoding="utf-8")
            with self.subTest(module=path.name):
                self.assertNotIn("sys.path.insert", text)
                self.assertNotIn("spec_from_file_location", text)

    def test_dependency_direction_no_reverse_import(self) -> None:  # noqa: C901
        lower_dirs = ("core", "docmodel", "dispatch")
        for sub in lower_dirs:
            for path in sorted((ROOT / "crew_cli" / sub).glob("*.py")):
                tree = ast.parse(path.read_text(encoding="utf-8"))
                hits: list[str] = []
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            if "guard" in alias.name.split("."):
                                hits.append(alias.name)
                    elif isinstance(node, ast.ImportFrom):
                        mod = (node.module or "")
                        if "guard" in mod.split("."):
                            hits.append(mod)
                        for alias in node.names:
                            if alias.name == "guard":
                                hits.append(f"{mod} guard")
                with self.subTest(module=f"{sub}/{path.name}"):
                    self.assertEqual([], hits)


class GuardFacadeCompatTest(unittest.TestCase):
    def test_facade_exposes_legacy_symbols(self) -> None:
        for name in ("Guard", "scan_todos", "load_config", "resolve_guard_helm",
                     "validate_handoff_fields", "herdr_agents", "run_plan_status_args",
                     "rotate_log_locked", "REAPER_EVERY_ROUNDS",
                     "HANDOFF_STALL_ROUNDS", "DEFAULT_CTX_WARN"):
            with self.subTest(name=name):
                self.assertTrue(hasattr(pkg, name))

    def test_facade_patch_propagates_to_submodules(self) -> None:
        original = pkg.scan_todos
        fake = lambda *_a, **_kw: ([], [], [])  # noqa: E731
        pkg.scan_todos = fake
        try:
            for mod in pkg._loaded:
                if "scan_todos" in mod.__dict__:
                    self.assertIs(mod.__dict__["scan_todos"], fake)
            self.assertIs(pkg.scan_todos, fake)
        finally:
            pkg.scan_todos = original
        self.assertIs(pkg.scan_todos, original)


class GuardCliWiringTest(unittest.TestCase):
    def _capture(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as exc:
                rc = int(exc.code or 0)
        return rc, out.getvalue(), err.getvalue()

    def test_guard_help_wired(self) -> None:
        rc, out, _ = self._capture(["guard", "--help"])
        self.assertEqual(rc, 0)
        self.assertIn("--self-check", out)
        self.assertIn("--once", out)

    def test_guard_subcommands_help_wired(self) -> None:
        rc, out, _ = self._capture(["guard", "watch", "--help"])
        self.assertEqual(rc, 0)
        self.assertIn("--edge-only", out)
        rc, out, _ = self._capture(["guard", "events", "--help"])
        self.assertEqual(rc, 0)
        self.assertIn("--once", out)
        rc, out, _ = self._capture(["guard", "watchdog", "--help"])
        self.assertEqual(rc, 0)
        self.assertIn("--dry-run", out)

    def test_handoff_help_wired(self) -> None:
        rc, out, _ = self._capture(["handoff", "--help"])
        self.assertEqual(rc, 0)
        for sub in ("write", "read", "check", "degraded", "observe"):
            self.assertIn(sub, out)

    def test_top_help_marks_guard_and_handoff_wired(self) -> None:
        rc, out, _ = self._capture(["--help"])
        self.assertEqual(rc, 0)
        guard_line = next(line for line in out.splitlines()
                          if "guard" in line and "域命令" in line)
        self.assertIn("已接线", guard_line)
        self.assertIn("guard", out)


if __name__ == "__main__":
    unittest.main()
