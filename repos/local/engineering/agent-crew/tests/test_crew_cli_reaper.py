"""T269 P2：crew_cli.reaper 域（预算、依赖方向、facade 兼容与 CLI 接线）单测。"""

from __future__ import annotations

import ast
import contextlib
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
from crew_cli import reaper as pkg  # noqa: E402
from crew_cli.reaper import pane_audit as pa_pkg  # noqa: E402
from crew_cli.reaper import worktree as wt_pkg  # noqa: E402

PKG_DIR = ROOT / "crew_cli" / "reaper"
SCRIPTS = ROOT / "scripts"


class ReaperPackageBudgetTest(unittest.TestCase):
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
                        self.assertLessEqual(
                            node.end_lineno - node.lineno + 1, 80)

    def test_no_sys_path_insert_or_sibling_spec_load(self) -> None:
        for path in sorted(PKG_DIR.rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            with self.subTest(module=str(path.relative_to(PKG_DIR))):
                self.assertNotIn("sys.path.insert", text)
                self.assertNotIn("spec_from_file_location", text)

    def test_dependency_direction_no_reverse_import(self) -> None:  # noqa: C901
        # F1 去 legacy 脚本桥后 guard 经包内 reaper/pane_audit 调用（不再反向禁止）。
        lower_dirs = ("core", "docmodel", "dispatch")
        for sub in lower_dirs:
            for path in sorted((ROOT / "crew_cli" / sub).rglob("*.py")):
                tree = ast.parse(path.read_text(encoding="utf-8"))
                hits: list[str] = []
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            if "reaper" in alias.name.split("."):
                                hits.append(alias.name)
                    elif isinstance(node, ast.ImportFrom):
                        mod = (node.module or "")
                        if "reaper" in mod.split("."):
                            hits.append(mod)
                        for alias in node.names:
                            if alias.name == "reaper":
                                hits.append(f"{mod} reaper")
                with self.subTest(module=f"{sub}/{path.name}"):
                    self.assertEqual([], hits)


class ReaperFacadeCompatTest(unittest.TestCase):
    def test_facade_exposes_legacy_symbols(self) -> None:
        for name in (
            "ReaperError", "pa", "CurrentHelm", "Report", "Action",
            "HelmTabView", "OldHelmFinding", "DECISION_TEXT",
            "resolve_current_helm", "stale_helm_names", "read_handoff",
            "load_registry", "load_snapshot", "load_live_snapshot",
            "reconcile", "report_payload", "print_report", "run_dispatch",
            "execute_actions",
        ):
            with self.subTest(name=name):
                self.assertTrue(hasattr(pkg, name))

    def test_facade_patch_propagates_to_submodules(self) -> None:
        original = pkg.load_live_snapshot
        fake = lambda: {}  # noqa: E731
        pkg.load_live_snapshot = fake
        try:
            for mod in pkg._loaded:
                self.assertIs(mod.__dict__["load_live_snapshot"], fake)
        finally:
            pkg.load_live_snapshot = original

    def test_pane_audit_facade_exposes_legacy_symbols(self) -> None:
        for name in ("DEFAULT_WHITELIST_PREFIXES", "Finding", "AuditError",
                     "KIND_TEXT", "audit", "probe_empty_pane",
                     "load_helm_labels", "is_helm_tab", "load_flow_plans",
                     "load_flow_incomplete", "resolve_helm_context", "main"):
            with self.subTest(name=name):
                self.assertTrue(hasattr(pa_pkg, name))

    def test_pane_audit_patch_propagates_to_submodules(self) -> None:
        original = pa_pkg.probe_empty_pane
        fake = lambda _pane: None  # noqa: E731
        pa_pkg.probe_empty_pane = fake
        try:
            for mod in pa_pkg._loaded:
                self.assertIs(mod.__dict__["probe_empty_pane"], fake)
        finally:
            pa_pkg.probe_empty_pane = original

    def test_worktree_facade_exposes_sidecar_symbols(self) -> None:
        for name in ("branch_name", "cross_repo_error", "load_sidecar",
                     "parse_worktrees", "prune_sidecar_entries",
                     "repo_key_of", "save_sidecar", "sidecar_entries",
                     "sidecar_path", "main"):
            with self.subTest(name=name):
                self.assertTrue(hasattr(wt_pkg, name))


class ReaperCliWiringTest(unittest.TestCase):
    def _capture(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli.main(argv)
            except SystemExit as exc:
                rc = int(exc.code or 0)
        return rc, out.getvalue(), err.getvalue()

    def test_reaper_help_wired(self) -> None:
        rc, out, _ = self._capture(["reaper", "--help"])
        self.assertEqual(rc, 0)
        for token in ("--apply", "--json", "--cleanup-queues",
                      "--prune-compose", "--snapshot"):
            self.assertIn(token, out)

    def test_pane_audit_help_wired(self) -> None:
        rc, out, _ = self._capture(["pane-audit", "--help"])
        self.assertEqual(rc, 0)
        for token in ("--apply", "--snapshot", "--caller", "--summary"):
            self.assertIn(token, out)

    def test_worktree_watch_help_wired(self) -> None:
        rc, out, _ = self._capture(["worktree-watch", "--help"])
        self.assertEqual(rc, 0)
        for token in ("--cleanup", "--dry-run", "--status", "--whereami"):
            self.assertIn(token, out)

    def test_top_help_marks_reaper_commands_wired(self) -> None:
        rc, out, _ = self._capture(["--help"])
        self.assertEqual(rc, 0)
        for command in ("reaper", "pane-audit", "worktree-watch"):
            line = next(line for line in out.splitlines()
                        if line.strip().startswith(command + " "))
            self.assertIn("已接线", line)

    def test_reaper_cli_help_matches_legacy_script(self) -> None:
        new_rc, new_out, _ = self._capture(["reaper", "--help"])
        old = subprocess.run([*_support.script_argv(SCRIPTS / "crew-reaper.py"),
                              "--help"], capture_output=True, text=True)
        self.assertEqual(0, new_rc)
        self.assertEqual(old.returncode, new_rc)
        self.assertEqual(old.stdout, new_out)
        self.assertEqual(old.stderr, "")

    def test_worktree_cleanup_dry_run_json_cli_equivalence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "main"],
                           check=True)
            (repo / "README.md").write_text("x\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=t",
                            "-c", "user.email=t@t", "add", "README.md"],
                           check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=t",
                            "-c", "user.email=t@t", "commit", "-qm", "init"],
                           check=True)
            old = subprocess.run(
                [*_support.script_argv(SCRIPTS / "worktree-watch.py"),
                 "--cleanup", "--dry-run", "--json"],
                cwd=repo, capture_output=True, text=True)
            cwd = os.getcwd()
            os.chdir(repo)
            try:
                new_rc, new_out, new_err = self._capture(
                    ["worktree-watch", "--cleanup", "--dry-run", "--json"])
            finally:
                os.chdir(cwd)
            self.assertEqual(old.returncode, new_rc, old.stderr)
            self.assertEqual("", new_err)
            self.assertEqual(old.stdout, new_out)
            payload = json.loads(new_out)
            self.assertTrue(payload["dry_run"])
            self.assertFalse(payload["apply"])

    def test_reaper_snapshot_json_cli_equivalence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            project = base / "proj"
            crew = base / "crew"
            project.mkdir()
            crew.mkdir()
            snap = base / "snap.json"
            snap.write_text(json.dumps({
                "tabs": [{"tab_id": "t1", "label": "总舵", "focused": False,
                          "workspace_id": "w1"}],
                "panes": [{"pane_id": "p1", "tab_id": "t1",
                           "workspace_id": "w1"}],
                "agents": [{"name": "helm-x", "pane_id": "p1", "tab_id": "t1",
                            "agent_status": "idle", "workspace_id": "w1"}],
            }), encoding="utf-8")
            args = ["reaper", "--snapshot", str(snap), "--crew-dir", str(crew),
                    "--root", str(project), "--json"]
            new_rc, new_out, new_err = self._capture(args)
            old = subprocess.run(
                [*_support.script_argv(SCRIPTS / "crew-reaper.py"),
                 *args[1:]], capture_output=True, text=True)
            self.assertEqual(0, new_rc, new_err)
            self.assertEqual(old.returncode, new_rc)
            self.assertEqual(old.stdout, new_out)
            payload = json.loads(new_out)
            self.assertEqual("unknown", payload["source"])
            self.assertFalse(payload["applied"])


if __name__ == "__main__":
    unittest.main()
