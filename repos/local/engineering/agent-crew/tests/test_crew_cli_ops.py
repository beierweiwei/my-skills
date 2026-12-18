"""T272 P2：crew_cli.ops 域（预算、依赖方向、facade 兼容与 CLI/golden 接线）单测。"""

from __future__ import annotations

import ast
import contextlib
import hashlib
import importlib.util
import io
import json
import os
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
from crew_cli import ops as ops_pkg  # noqa: E402
from crew_cli.ops import preflight as preflight_pkg  # noqa: E402
from crew_cli.ops import read as read_pkg  # noqa: E402

PKG_DIR = ROOT / "crew_cli" / "ops"
SCRIPTS = ROOT / "scripts"
ALLOWED_DOMAINS = {"core", "docmodel", "dispatch", "guard", "reaper",
                   "receipts", "plan"}
HELP_GOLDEN = {
    "crew-ops.py": (["ops", "--help"],
                    "5103fc6b85f19065a62557800b4d1ccfef4d27ab58943c0cb284bdc811fec21f"),
    "crew-state.py": (["state", "--help"],
                      "cac65c31749bbde857489c37f2b29f4f870f3c271b4a20abc8e19dca40c4578e"),
    "crew-task.py": (["task", "--help"],
                     "c748026928dc73d25143282cb7776f462e6b7d25cee7ee41953bca03c6699747"),
    "crew-workers.py": (["workers", "--help"],
                        "48722b2a52eecdeffe8e6d5c1e24e21c79979db411443b21e22badda8ceba20c"),
    "crew-preflight.py": (["preflight", "--help"],
                          "4d64c9d2b1a791e86fc927185e80b3ecc98e732a5684aabccc5d3fe67c8dfa95"),
    "crew-read.py": (["read", "--help"],
                     "1aeaf72d1e1d2bc2108fa86b8c2a54e0010dad35615227242346e85133d09734"),
}


def _capture(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = cli.main(argv)
        except SystemExit as exc:
            rc = int(exc.code or 0)
    return rc, out.getvalue(), err.getvalue()


def _import_target(rel_file: Path, node: ast.AST) -> tuple[str, ...] | None:
    if isinstance(node, ast.Import):
        for alias in node.names:
            if alias.name.startswith("crew_cli."):
                return tuple(alias.name.split(".")[1:])
        return None
    if not isinstance(node, ast.ImportFrom):
        return None
    mod = node.module or ""
    if node.level == 0:
        if mod.startswith("crew_cli."):
            return tuple(mod.split(".")[1:])
        if mod == "crew_cli":
            return ()
        return None
    pkg_parts = list(rel_file.relative_to(PKG_DIR.parent).parent.parts)
    up = node.level - 1
    base = pkg_parts[:len(pkg_parts) - up] if up else pkg_parts
    return tuple(base) + tuple(part for part in mod.split(".") if part)


class OpsPackageBudgetTest(unittest.TestCase):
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

    def test_dependency_direction(self) -> None:
        for path in sorted(PKG_DIR.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in tree.body:
                target = _import_target(path, node)
                if not target or target[0] in ("ops", ""):
                    continue
                with self.subTest(module=str(path.relative_to(PKG_DIR)),
                                  target=".".join(target)):
                    self.assertIn(target[0], ALLOWED_DOMAINS)
        for sub in ("core", "docmodel", "dispatch", "guard", "reaper",
                    "plan", "receipts"):
            for path in sorted((ROOT / "crew_cli" / sub).rglob("*.py")):
                tree = ast.parse(path.read_text(encoding="utf-8"))
                hits: list[str] = []
                for node in tree.body:
                    target = _import_target(path, node)
                    if target and target[0] == "ops":
                        hits.append(".".join(target))
                with self.subTest(module=f"{sub}/{path.name}"):
                    self.assertEqual([], hits)


class OpsFacadeCompatTest(unittest.TestCase):
    def test_ops_facade_exposes_legacy_symbols(self) -> None:
        for name in ("build_parser", "main", "_l0_map", "_emit", "_tasks",
                     "_crew_dir", "_receipt_rows", "OpsError",
                     "crew_ops_ext", "crew_workers"):
            with self.subTest(name=name):
                self.assertTrue(hasattr(ops_pkg, name))

    def test_ops_facade_patch_propagates_to_submodules(self) -> None:
        original = ops_pkg._tasks
        fake = lambda _root: {}  # noqa: E731
        ops_pkg._tasks = fake
        try:
            for mod in ops_pkg._loaded:
                if "_tasks" in mod.__dict__:
                    self.assertIs(mod.__dict__["_tasks"], fake)
        finally:
            ops_pkg._tasks = original

    def test_preflight_facade_exposes_symbols_and_patch_propagates(self) -> None:
        for name in ("main", "build_parser", "collect_checks", "render_text",
                     "render_summary", "check_board", "check_agents",
                     "summarize_session", "check_session_budget", "TITLES"):
            with self.subTest(name=name):
                self.assertTrue(hasattr(preflight_pkg, name))
        original = preflight_pkg.resolve_crew_dir
        fake = lambda _root: Path("/tmp/probe")  # noqa: E731
        preflight_pkg.resolve_crew_dir = fake
        try:
            for mod in preflight_pkg._loaded:
                if "resolve_crew_dir" in mod.__dict__:
                    self.assertIs(mod.__dict__["resolve_crew_dir"], fake)
        finally:
            preflight_pkg.resolve_crew_dir = original

    def test_read_facade_exposes_symbols(self) -> None:
        for name in ("main", "build_parser", "_resolve_role", "_load_role_text",
                     "_cmd_history", "HISTORY_MAX_BYTES", "ROLE_MAX_BYTES"):
            with self.subTest(name=name):
                self.assertTrue(hasattr(read_pkg, name))

    def test_old_scripts_thin_delegate_forward_symbols(self) -> None:
        probes = {
            "crew-ops.py": "_l0_map",
            "crew_ops_ext.py": "_cmd_wait",
            "crew-state.py": "cmd_transition",
            "crew-task.py": "cmd_create",
            "crew-workers.py": "build_parser",
            "crew-preflight.py": "check_board",
            "crew-read.py": "_resolve_role",
        }
        for script, symbol in probes.items():
            with self.subTest(script=script):
                name = f"probe_{script.replace('-', '_').replace('.', '_')}"
                spec = _support.spec_from_file_location(
                    name, SCRIPTS / script)
                mod = importlib.util.module_from_spec(spec)
                sys.modules[name] = mod
                try:
                    spec.loader.exec_module(mod)
                    self.assertTrue(hasattr(mod, symbol))
                finally:
                    sys.modules.pop(name, None)


class OpsCliWiringTest(unittest.TestCase):
    def test_help_matches_p0_baseline_golden(self) -> None:
        old_cols = os.environ.get("COLUMNS")
        os.environ["COLUMNS"] = "100"
        try:
            for script, (argv, expected) in HELP_GOLDEN.items():
                with self.subTest(script=script):
                    rc, out, err = _capture(argv)
                    self.assertEqual(0, rc, err)
                    self.assertEqual("", err)
                    digest = hashlib.sha256(out.encode()).hexdigest()
                    self.assertEqual(expected, digest)
        finally:
            if old_cols is None:
                os.environ.pop("COLUMNS", None)
            else:
                os.environ["COLUMNS"] = old_cols

    def test_top_help_lists_ops_domain_and_commands_wired(self) -> None:
        rc, out, _ = _capture(["--help"])
        self.assertEqual(0, rc)
        group_line = next(line for line in out.splitlines()
                          if "ops 域命令" in line)
        self.assertIn("已接线", group_line)
        for command in ("state", "task", "workers", "preflight", "read"):
            with self.subTest(command=command):
                line = next(line for line in out.splitlines()
                            if line.strip().startswith(command + " "))
                self.assertIn("已接线", line)

    def test_ops_l0_map_and_subcommand_help(self) -> None:
        rc, out, err = _capture(["ops", "--help"])
        self.assertEqual(0, rc)
        self.assertIn("crew-ops.py", out)
        rc, out, err = _capture(["ops"])
        self.assertEqual(0, rc, err)
        self.assertIn("crew ops：公共操作", out)
        old_cols = os.environ.get("COLUMNS")
        os.environ["COLUMNS"] = "100"
        try:
            rc, out, err = _capture(["ops", "plan", "next-step", "--help"])
        finally:
            if old_cols is None:
                os.environ.pop("COLUMNS", None)
            else:
                os.environ["COLUMNS"] = old_cols
        self.assertEqual(0, rc, err)
        self.assertEqual(
            "863684e3faec488f2485b86b8080621efd51ab55fcb7adad190db28895d31ff6",
            hashlib.sha256(out.encode()).hexdigest())

    def test_wait_help_warns_automation_only(self) -> None:
        old_cols = os.environ.get("COLUMNS")
        os.environ["COLUMNS"] = "200"
        try:
            for argv in (["ops", "--help"], ["ops", "wait", "--help"]):
                with self.subTest(argv=argv):
                    rc, out, err = _capture(argv)
                    self.assertEqual(0, rc, err)
                    self.assertIn("仅脚本/CI/后台/测试", out)
                    self.assertIn("编排会话", out)
                    self.assertIn("禁止前台", out)
            rc, out, err = _capture(["ops"])
        finally:
            if old_cols is None:
                os.environ.pop("COLUMNS", None)
            else:
                os.environ["COLUMNS"] = old_cols
        self.assertEqual(0, rc, err)
        self.assertIn("仅脚本/CI/后台/测试", out)
        self.assertIn("编排禁前台", out)

    def test_state_task_wiring_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q", str(root)], check=True,
                           capture_output=True)
            rc, out, err = _capture(["state", "--root", str(root), "status", "--json"])
            self.assertEqual(0, rc, err)
            self.assertIn('"tasks"', out)
            args = ["task", "--root", str(root), "create", "T1",
                    "--title", "demo", "--task-kind", "feature"]
            rc, out, err = _capture(args)
            self.assertEqual(0, rc, err)
            rc, out, err = _capture(["task", "--root", str(root), "list", "--json"])
            self.assertEqual(0, rc, err)
            self.assertEqual("T1", json.loads(out)[0]["id"])

    def test_any_cwd_help_for_ops_domain(self) -> None:
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            try:
                rc, out, err = _capture(["ops", "--help"])
                self.assertEqual(0, rc)
                self.assertIn("crew-ops.py", out)
            finally:
                os.chdir(cwd)
        self.assertEqual("", err)


if __name__ == "__main__":
    unittest.main()
