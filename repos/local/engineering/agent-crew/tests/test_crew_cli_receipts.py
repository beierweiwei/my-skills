"""T271 P2：crew_cli.receipts 域（预算、依赖方向、facade 兼容与 CLI/golden 接线）单测。"""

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
from crew_cli.receipts import gate as gate_pkg  # noqa: E402
from crew_cli.receipts import msg as msg_pkg  # noqa: E402

PKG_DIR = ROOT / "crew_cli" / "receipts"
SCRIPTS = ROOT / "scripts"
ALLOWED_DOMAINS = {"core", "docmodel", "guard", "reaper", "receipts"}
HELP_GOLDEN = {
    "crew-msg.py": (["msg", "--help"],
                    "befe20d165655dd10671072639f8d7a3140229ca474cea17e3fdb93965990046"),
    "crew-bug.py": (["bug", "--help"],
                    "e219a1e8a647a2a3431941a040d93e6662e5b7b6c36a6df60c7569447845bcff"),
    "crew-write.py": (["write", "--help"],
                      "fb7500b63155c1ad775520825e8754981084d7750b93c65b57bde23fc7530adc"),
    "crew-report.py": (["report", "--help"],
                       "2a5953f541838e09e563344b783b256c50291974a512c49b5a2e8d15d9063621"),
    "crew-evidence.py": (["evidence", "--help"],
                         "4fe6b99fe65b7b2d8c9c4fe6709c14370aa9722e905cca2b9ed1658a461ae7ef"),
    "crew-ticket.py": (["ticket", "--help"],
                       "a8258bfd4c5be11ccbbf7aa660d2c9ddb227fc0dba7951829b03987a8752e7dd"),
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
    """解析 import 目标（相对 crew_cli 的包路径）；绝对外部模块返回 None。"""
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


class ReceiptsPackageBudgetTest(unittest.TestCase):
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
                if not target or target[0] in ("receipts", ""):
                    continue
                with self.subTest(module=str(path.relative_to(PKG_DIR)),
                                  target=".".join(target)):
                    self.assertIn(target[0], ALLOWED_DOMAINS)
        for sub in ("core", "docmodel", "dispatch", "guard", "reaper", "plan"):
            for path in sorted((ROOT / "crew_cli" / sub).rglob("*.py")):
                tree = ast.parse(path.read_text(encoding="utf-8"))
                hits: list[str] = []
                for node in tree.body:
                    target = _import_target(path, node)
                    if target and target[0] == "receipts":
                        hits.append(".".join(target))
                with self.subTest(module=f"{sub}/{path.name}"):
                    self.assertEqual([], hits)


class ReceiptsFacadeCompatTest(unittest.TestCase):
    def test_msg_facade_exposes_legacy_symbols(self) -> None:
        for name in (
            "build_receipt", "write_receipt", "deliver_receipt", "notify",
            "_cmd_write", "_cmd_ls", "_cmd_read", "_cmd_push", "_cmd_ack",
            "_cmd_todo", "_cmd_digest", "_cmd_compliance", "_cmd_archive",
            "_cmd_cleanup", "validate_evidence_refs", "build_parser", "main",
            "RECEIPT_FIELDS", "CrewMsgError",
        ):
            with self.subTest(name=name):
                self.assertTrue(hasattr(msg_pkg, name))

    def test_msg_facade_patch_propagates_to_submodules(self) -> None:
        original = msg_pkg.notify
        fake = lambda _t, _b: True  # noqa: E731
        msg_pkg.notify = fake
        try:
            self.assertIs(msg_pkg.notify, fake)
            patched = [mod for mod in msg_pkg._loaded
                       if "notify" in mod.__dict__]
            self.assertTrue(patched)
            for mod in patched:
                self.assertIs(mod.__dict__["notify"], fake)
        finally:
            msg_pkg.notify = original

    def test_gate_facade_exposes_and_propagates(self) -> None:
        for name in ("evaluate_receipt", "attach_gate", "parse_refs",
                     "evidence_header_missing", "load_gate_config", "CHANGE_TYPES"):
            with self.subTest(name=name):
                self.assertTrue(hasattr(gate_pkg, name))
        original = gate_pkg.GATE_LOG_NAME
        gate_pkg.GATE_LOG_NAME = "probe.jsonl"
        try:
            for mod in gate_pkg._loaded:
                if "GATE_LOG_NAME" in mod.__dict__:
                    self.assertEqual(sys.modules[mod.__name__].GATE_LOG_NAME,
                                     "probe.jsonl")
        finally:
            gate_pkg.GATE_LOG_NAME = original

    def test_old_script_thin_delegate_forwards_symbols(self) -> None:
        probes = {
            "crew-msg.py": "build_receipt",
            "receipt_gate.py": "evaluate_receipt",
            "crew-write.py": "main",
            "crew-report.py": "main",
            "crew-evidence.py": "main",
            "crew-ticket.py": "main",
            "crew-bug.py": "main",
            "crew_evidence.py": "validate_evidence_refs",
            "crew_protocol.py": "derive_receipt_fields",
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


class ReceiptsCliWiringTest(unittest.TestCase):
    def test_help_matches_p0_baseline_golden(self) -> None:
        old_cols = os.environ.get("COLUMNS")
        os.environ["COLUMNS"] = "100"
        try:
            for script, (argv, expected) in HELP_GOLDEN.items():
                with self.subTest(script=script):
                    rc, out, err = _capture(argv)
                    self.assertEqual(0, rc)
                    self.assertEqual("", err)
                    digest = hashlib.sha256(out.encode()).hexdigest()
                    self.assertEqual(expected, digest)
        finally:
            if old_cols is None:
                os.environ.pop("COLUMNS", None)
            else:
                os.environ["COLUMNS"] = old_cols

    def test_top_help_lists_receipts_commands_wired(self) -> None:
        rc, out, _ = _capture(["--help"])
        self.assertEqual(0, rc)
        msg_line = next(line for line in out.splitlines() if "msg 域命令" in line)
        self.assertIn("已接线", msg_line)
        for command in ("write", "report", "evidence", "ticket", "bug"):
            with self.subTest(command=command):
                line = next(line for line in out.splitlines()
                            if line.strip().startswith(command + " "))
                self.assertIn("已接线", line)

    def test_msg_subcommand_error_matches_legacy_script(self) -> None:
        new_rc, new_out, new_err = _capture(
            ["msg", "write", "--change-type", "新功能"])
        old = subprocess.run(
            [*_support.script_argv(SCRIPTS / "crew-msg.py"),
             "write", "--change-type", "新功能"],
            capture_output=True, text=True)
        self.assertEqual(2, new_rc)
        self.assertEqual(old.returncode, new_rc)
        self.assertEqual(old.stderr, new_err)


    def test_msg_cli_write_ls_read_ack_digest_cleanup_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            crew = Path(tmp) / ".git" / "crew"
            args = ["msg", "write", "--crew-dir", str(crew),
                    "--from", "b1", "--runtime", "opencode", "--task", "T1",
                    "--status", "done", "--summary", "切片完成",
                    "--commit", "abc1234", "--evidence", "python3 -m unittest"]
            rc, out, err = _capture(args)
            self.assertEqual(0, rc, err)
            inbox = sorted((crew / "inbox").glob("*.json"))
            self.assertEqual(1, len(inbox))
            rid = inbox[0].stem
            rc, out, err = _capture(["msg", "ls", "--crew-dir", str(crew), "--json"])
            self.assertEqual(0, rc, err)
            self.assertIn(rid, out)
            rc, out, err = _capture(["msg", "read", "--crew-dir", str(crew), rid])
            self.assertEqual(0, rc, err)
            receipt = json.loads(out)
            self.assertEqual("done", receipt["status"])
            self.assertEqual("T1", receipt["task"])
            rc, _, err = _capture(["msg", "ack", "--crew-dir", str(crew), rid])
            self.assertEqual(0, rc, err)
            rc, out, err = _capture(["msg", "digest", "--crew-dir", str(crew)])
            self.assertEqual(0, rc, err)
            self.assertTrue(out.strip())
            rc, out, err = _capture(["msg", "cleanup", "--crew-dir", str(crew)])
            self.assertEqual(0, rc, err)
            self.assertIn("dry-run", out)

    def test_bug_cli_and_any_cwd(self) -> None:
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            try:
                rc, out, err = _capture(["bug", "--help"])
            finally:
                os.chdir(cwd)
        self.assertEqual(0, rc)
        self.assertIn("crew-bug.py", out)
        self.assertEqual("", err)


if __name__ == "__main__":
    unittest.main()
