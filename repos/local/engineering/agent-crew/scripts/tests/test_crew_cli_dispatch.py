"""T267 P2：crew_cli.dispatch 域（拆分模块、facade 兼容与 CLI 接线）单测。"""

from __future__ import annotations

import ast
import contextlib
import io
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from crew_cli import cli  # noqa: E402
from crew_cli import dispatch as pkg  # noqa: E402

PKG_DIR = ROOT / "crew_cli" / "dispatch"


class DispatchPackageBudgetTest(unittest.TestCase):
    def test_files_within_1000_lines(self) -> None:
        for path in sorted(PKG_DIR.glob("*.py")):
            with self.subTest(module=path.name):
                self.assertLessEqual(len(path.read_text(encoding="utf-8").splitlines()), 1000)

    def test_functions_within_80_lines(self) -> None:
        for path in sorted(PKG_DIR.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef):
                    with self.subTest(module=path.name, function=node.name):
                        self.assertLessEqual(node.end_lineno - node.lineno + 1, 80)

    def test_no_sys_path_insert_or_sibling_script_load(self) -> None:
        for path in sorted(PKG_DIR.glob("*.py")):
            text = path.read_text(encoding="utf-8")
            with self.subTest(module=path.name):
                self.assertNotIn("sys.path.insert", text)
                self.assertNotIn("spec_from_file_location", text)


class DispatchFacadeCompatTest(unittest.TestCase):
    def test_facade_exposes_legacy_symbols(self) -> None:
        for name in ("ComposeOutcome", "build_compose", "cmd_start", "cmd_prompt",
                     "cmd_notify", "cmd_close", "cmd_status", "cmd_list",
                     "cmd_tab", "cmd_pane", "cmd_reuse", "cmd_worktree",
                     "CORE_ROLES", "RECEIPT_LINE", "_precheck_dispatch"):
            with self.subTest(name=name):
                self.assertTrue(hasattr(pkg, name))

    def test_facade_patch_propagates_to_submodules(self) -> None:
        original = pkg.append_log
        guard = [original]

        def fake(*_args, **_kw):
            guard[0] = "patched"

        pkg.append_log = fake
        try:
            for mod in pkg._loaded:
                if "append_log" in mod.__dict__:
                    self.assertIs(mod.__dict__["append_log"], fake)
            self.assertIs(pkg.append_log, fake)
        finally:
            pkg.append_log = original
        self.assertIs(pkg.append_log, original)


class DispatchCliWiringTest(unittest.TestCase):
    def _capture(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as exc:
                rc = int(exc.code or 0)
        return rc, out.getvalue(), err.getvalue()

    def test_dispatch_help_wired(self) -> None:
        rc, out, _ = self._capture(["dispatch", "--help"])
        self.assertEqual(rc, 0)
        self.assertIn("compose", out)
        self.assertIn("worktree", out)

    def test_claude_and_model_help_wired(self) -> None:
        rc, out, _ = self._capture(["claude", "--help"])
        self.assertEqual(rc, 0)
        self.assertIn("run", out)
        rc, out, _ = self._capture(["model", "--help"])
        self.assertEqual(rc, 0)
        self.assertIn("settings", out)
        self.assertIn("panes", out)

    def test_unwired_command_still_rc3(self) -> None:
        rc, _, err = self._capture(["start-helm"])
        self.assertEqual(rc, cli.EXIT_ENV)
        self.assertIn("crew start-helm", err)


if __name__ == "__main__":
    unittest.main()
