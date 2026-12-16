"""T273 P2：crew_cli.admin 域（预算、依赖方向、facade 兼容与 CLI/golden 接线）单测。"""

from __future__ import annotations

import ast
import contextlib
import hashlib
import importlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from crew_cli import cli  # noqa: E402
from crew_cli.admin import crew_lint as lint_pkg  # noqa: E402
from crew_cli.admin import doctor as doctor_pkg  # noqa: E402
from crew_cli.admin import init as init_pkg  # noqa: E402
from crew_cli.admin import (  # noqa: E402
    lint_ratchet,  # noqa: E402
    release_check,
)

PKG_DIR = ROOT / "crew_cli" / "admin"
SCRIPTS = ROOT / "scripts"
ALLOWED_DOMAINS = {"core", "docmodel", "dispatch", "guard", "reaper",
                   "receipts", "plan", "ops", "admin"}
HELP_GOLDEN = {
    "upgrade.py": (["upgrade", "--help"],
                   "80ebaca7164d69791408cab0aadd6757512783093a9414831328e5ab2a57390f"),
    "doctor.py": (["doctor", "--help"],
                  "c615d3f52c2fa9cb4421991b95a39c317847bcde6b35977b870c0a127b58d6b7"),
    "release-check.py": (["release-check", "--help"],
                         "23eef94282fb99ea9f8197ef40e7ac477a695adf8b77b8a8086c1ba841c2320e"),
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


class AdminPackageBudgetTest(unittest.TestCase):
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
                if not target:
                    continue
                with self.subTest(module=str(path.relative_to(PKG_DIR)),
                                  target=".".join(target)):
                    self.assertIn(target[0], ALLOWED_DOMAINS)
        for path in sorted((ROOT / "crew_cli").rglob("*.py")):
            if PKG_DIR in path.parents:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            hits: list[str] = []
            for node in tree.body:
                target = _import_target(path, node)
                if target and target[0] == "admin":
                    hits.append(".".join(target))
            with self.subTest(module=str(path.relative_to(ROOT))):
                self.assertEqual([], hits)


class AdminFacadeCompatTest(unittest.TestCase):
    def test_facades_expose_legacy_symbols(self) -> None:
        probes = {
            init_pkg: ("main", "run", "SCRIPT_MANIFEST", "SKILL_DIR",
                       "resolve_source", "run_check", "run_apply", "create_backup"),
            doctor_pkg: ("main", "Doctor", "CHECKS", "METHODS", "Result",
                         "config_hash", "_run_plan_status"),
            lint_pkg: ("main", "build_parser", "BUDGETS", "check_rule_refs",
                       "check_role_parity", "expand_includes"),
        }
        for pkg, names in probes.items():
            for name in names:
                with self.subTest(pkg=pkg.__name__, name=name):
                    self.assertTrue(hasattr(pkg, name))

    def test_init_facade_patch_propagates_to_submodules(self) -> None:
        original = init_pkg.read_skill_version
        fake = lambda _skill_dir=None: "9.9.9"  # noqa: E731
        init_pkg.read_skill_version = fake
        try:
            for mod in init_pkg._loaded:
                if "read_skill_version" in mod.__dict__:
                    self.assertIs(mod.__dict__["read_skill_version"], fake)
        finally:
            init_pkg.read_skill_version = original
        self.assertIs(init_pkg.read_skill_version, original)

    def test_old_scripts_thin_delegate_forward_symbols(self) -> None:
        probes = {
            "init.py": "SCRIPT_MANIFEST",
            "upgrade.py": "diff_report",
            "doctor.py": "Doctor",
            "release-check.py": "main",
            "crew-lint.py": "check_rule_refs",
            "crew_lint_core.py": "BUDGETS",
            "crew_lint_docs.py": "check_duplicates",
            "crew_lint_roles.py": "check_ticket_slim",
        }
        for script, symbol in probes.items():
            with self.subTest(script=script):
                name = f"probe_admin_{script.replace('-', '_').replace('.', '_')}"
                spec = _support.spec_from_file_location(
                    name, SCRIPTS / script)
                mod = importlib.util.module_from_spec(spec)
                sys.modules[name] = mod
                try:
                    spec.loader.exec_module(mod)
                    self.assertTrue(hasattr(mod, symbol))
                finally:
                    sys.modules.pop(name, None)


class AdminCliWiringTest(unittest.TestCase):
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

    def test_admin_help_and_top_help_wired(self) -> None:
        rc, out, err = _capture(["init", "--help"])
        self.assertEqual(0, rc, err)
        self.assertIn("usage: init.py", out)
        self.assertIn("--refresh-block", out)
        rc, out, err = _capture(["skill-lint", "--help"])
        self.assertEqual(0, rc, err)
        self.assertIn("usage: crew-lint.py", out)
        self.assertIn("--purity", out)
        rc, out, err = _capture(["helm-name", "--help"])
        self.assertEqual(0, rc, err)
        self.assertIn("AGENT_NAME=", out)
        rc, out, _ = _capture(["--help"])
        self.assertEqual(0, rc)
        for command in ("init", "upgrade", "doctor", "release-check",
                        "skill-lint", "lint-ratchet", "helm-name"):
            with self.subTest(command=command):
                line = next(line for line in out.splitlines()
                            if line.strip().startswith(command + " "))
                self.assertIn("已接线", line)

    def test_doctor_checks_registry_complete(self) -> None:
        self.assertEqual(len(doctor_pkg.CHECKS), len(set(doctor_pkg.CHECKS)))
        self.assertLessEqual(set(doctor_pkg.CHECKS), set(doctor_pkg.METHODS))
        for method_name in doctor_pkg.METHODS.values():
            with self.subTest(method=method_name):
                self.assertTrue(hasattr(doctor_pkg.Doctor, method_name))

    def test_release_check_parser_defaults(self) -> None:
        parser = release_check.build_parser()
        args = parser.parse_args(["--dry-run"])
        self.assertEqual(".", args.root)
        self.assertTrue(args.dry_run)
        self.assertEqual(120, args.timeout)


class LintRatchetBehaviorTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.baseline = self.root / ".ruff-baseline.json"
        patches = [
            mock.patch.object(lint_ratchet, "ROOT", self.root),
            mock.patch.object(lint_ratchet, "BASELINE", self.baseline),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def test_pass_warn_fail_and_update_baseline(self) -> None:
        self.baseline.write_text(json.dumps({"counts": {"a.py": {"E501": 1}}}),
                                 encoding="utf-8")
        with mock.patch.object(lint_ratchet, "run_ruff", return_value=[]):
            rc, out, _ = _capture(["lint-ratchet"])
        self.assertEqual(0, rc)
        self.assertIn("无新增违规", out)

        violation = {"filename": str(self.root / "new.py"), "code": "E501",
                     "location": {"row": 3, "column": 1}, "message": "Line too long"}
        with mock.patch.object(lint_ratchet, "run_ruff", return_value=[violation]):
            rc, out, err = _capture(["lint-ratchet"])
        self.assertEqual(1, rc)
        self.assertIn("new.py:3:1: E501 Line too long", out)
        self.assertIn("新增 1 条", err)

        with mock.patch.object(lint_ratchet, "run_ruff", return_value=[violation]):
            rc, out, _ = _capture(["lint-ratchet", "--update-baseline"])
        self.assertEqual(0, rc)
        data = json.loads(self.baseline.read_text(encoding="utf-8"))
        self.assertEqual({"new.py": {"E501": 1}}, data["counts"])

    def test_missing_baseline_returns_2(self) -> None:
        with mock.patch.object(lint_ratchet, "run_ruff", return_value=[]):
            rc, out, _ = _capture(["lint-ratchet", "--help"])
        self.assertEqual(2, rc)
        self.assertIn("未找到 .ruff-baseline.json", out)


if __name__ == "__main__":
    unittest.main()
