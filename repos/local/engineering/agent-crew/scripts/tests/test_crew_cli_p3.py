"""T285 P3：CLI 装配收尾（start-agent/start-helm 接线、36 项 golden、无路径耦合）。"""

from __future__ import annotations

import ast
import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from crew_cli import cli  # noqa: E402
from crew_cli.admin import start_agent, start_helm  # noqa: E402

PKG_DIR = ROOT / "crew_cli" / "admin"
P3_FILES = (
    ROOT / "crew_cli" / "cli.py",
    PKG_DIR / "start_agent.py",
    PKG_DIR / "start_helm.py",
)
# 30 项与 P0 baseline help 逐字节一致的 golden（其余 6 项差异见证据 golden_diff.txt）
HELP_GOLDEN = {
    "agent-watch.py": (["guard", "watch"], "8aa3d989b984071acab11022cc1fc3579a08e0f899c561d4a82c5c1d74d3609c"),
    "crew-bug.py": (["bug"], "e219a1e8a647a2a3431941a040d93e6662e5b7b6c36a6df60c7569447845bcff"),
    "crew-claude.py": (["claude"], "0c2a559c4668105e2ab842e824e6d2714fe86faac7f3783107c487c060010f76"),
    "crew-evidence.py": (["evidence"], "70732118c4c65cbb0784dc5bc0098f15886e87af3c25e63b2d0e0e0b98b48c11"),
    "crew-guard-watchdog.sh": (["guard", "watchdog"], "63ddcf89c126dcdc091eb93c5093f84ff765d4cdfc06328e310ea23a41dfaf0a"),
    "crew-guard.py": (["guard"], "8eb228bcc96dd6f96be6f3de47c26036c2248f721735166808382f366dc6612b"),
    "crew-handoff.py": (["handoff"], "6110a590e79b90aeda07c78f3d7654a5b5bda16c99a270f16c85bb823be22dc5"),
    "crew-model.py": (["model"], "ff433af3da2c422ffeb8d949d9576e1324f7b89e8250f5209c821596c09491ea"),
    "crew-msg.py": (["msg"], "befe20d165655dd10671072639f8d7a3140229ca474cea17e3fdb93965990046"),
    "crew-ops.py": (["ops"], "c63ae8001b430065eedfd4335c5d7fbcfb97a2f006f574a7f0fe5c0e9df5e6cb"),
    "crew-preflight.py": (["preflight"], "965a3cac3162f1ba16ab3aea3d32866af64d40131d5c62673f94179b112ce21d"),
    "crew-read.py": (["read"], "1aeaf72d1e1d2bc2108fa86b8c2a54e0010dad35615227242346e85133d09734"),
    "crew-reaper.py": (["reaper"], "42198a78d896c78275fcc0ce8b93c4109dcc9886eaa82213ebcb96bfdfe53495"),
    "crew-report.py": (["report"], "2a5953f541838e09e563344b783b256c50291974a512c49b5a2e8d15d9063621"),
    "crew-state.py": (["state"], "cac65c31749bbde857489c37f2b29f4f870f3c271b4a20abc8e19dca40c4578e"),
    "crew-task.py": (["task"], "c748026928dc73d25143282cb7776f462e6b7d25cee7ee41953bca03c6699747"),
    "crew-ticket.py": (["ticket"], "a8258bfd4c5be11ccbbf7aa660d2c9ddb227fc0dba7951829b03987a8752e7dd"),
    "crew-workers.py": (["workers"], "05bc6c2df90e5fb07e70bc630a176ea4ebf207b5dfca4af92d1544192903fab1"),
    "crew-write.py": (["write"], "6490cf268871fcccb3331b4e9463e894da9252994206b811f001cf8c050a6170"),
    "crew_taskstate.py": (["taskstate"], "2c6f71920f5af44d958f8e35fec181b6c09c651d1f6e75dfa20a845b19e9b182"),
    "dispatch.py": (["dispatch"], "a6f0aa707fd4cea27c2cba94e3958ea07a385da25b1ea62f7e71938eb3f1f0fa"),
    "doctor.py": (["doctor"], "c615d3f52c2fa9cb4421991b95a39c317847bcde6b35977b870c0a127b58d6b7"),
    "helm_agent_name.py": (["helm-name"], "dd7533a938f506596e95bdd454425101aa2a373f5ff613819d360961021d4cf7"),
    "herdr-events.py": (["guard", "events"], "1d35611e74ee4e689644f3e369025c6cf5b15419b7f502e016482cd4b212ca07"),
    "pane-audit.py": (["pane-audit"], "f7f33ef644d94c1babc33d274792c8cfa8bf4165bb83f3d2b22d16465b42a6e8"),
    "plan-archive.py": (["plan", "archive"], "8fe222bda0545a216438ab6a1ba4da50bb14ffe0667c94baaf022dcbb4f5d72a"),
    "plan-status.py": (["plan", "status"], "4eb77edd88490e838d9501b42e507d480cd5f5762bbd9535910afb672aa5ed4f"),
    "release-check.py": (["release-check"], "3a960b2abb48188fbd84a04a7e2666ce865a716c7d7915c739e01427b85b8325"),
    "upgrade.py": (["upgrade"], "80ebaca7164d69791408cab0aadd6757512783093a9414831328e5ab2a57390f"),
    "worktree-watch.py": (["worktree-watch"], "6da21c016d95f9a5cd66821c80cb2b296bf490f509dfdf48a12657bba20424a2"),
}


def _capture(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = cli.main(argv)
        except SystemExit as exc:
            rc = int(exc.code or 0)
    return rc, out.getvalue(), err.getvalue()


class P3BudgetAndCouplingTest(unittest.TestCase):
    def test_files_within_1000_lines(self) -> None:
        for path in P3_FILES:
            with self.subTest(file=path.name):
                self.assertLessEqual(
                    len(path.read_text(encoding="utf-8").splitlines()), 1000)

    def test_functions_within_80_lines(self) -> None:
        for path in P3_FILES:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    with self.subTest(file=path.name, function=node.name):
                        self.assertLessEqual(
                            node.end_lineno - node.lineno + 1, 80)

    def test_no_implicit_script_path_coupling(self) -> None:
        for path in P3_FILES:
            text = path.read_text(encoding="utf-8")
            with self.subTest(file=path.name):
                self.assertNotIn("sys.path.insert", text)
                self.assertNotIn("spec_from_file_location", text)
                self.assertNotIn("Path(__file__)", text)
                tree = ast.parse(text)
                for node in ast.walk(tree):
                    if not isinstance(node, ast.Call):
                        continue
                    func = node.func
                    name = func.attr if isinstance(func, ast.Attribute) else getattr(
                        func, "id", "")
                    if name not in {"Popen", "run", "call", "check_output", "check_call"}:
                        continue
                    for sub in ast.walk(node):
                        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                            with self.subTest(file=path.name, arg=sub.value):
                                self.assertFalse(sub.value.endswith((".py", ".sh")))
                                self.assertNotIn("scripts/", sub.value)


class P3CliWiringTest(unittest.TestCase):
    def test_top_help_all_wired_without_pending(self) -> None:
        rc, out, _ = _capture(["--help"])
        self.assertEqual(rc, 0)
        self.assertNotIn("待接线", out)
        for command in ("start-agent", "start-helm", "taskstate", "guard"):
            with self.subTest(command=command):
                line = next(line for line in out.splitlines()
                            if line.strip().startswith(command + " "))
                self.assertIn("已接线", line)

    def test_new_commands_help_wired(self) -> None:
        rc, out, err = _capture(["start-agent", "--help"])
        self.assertEqual(rc, 0, err)
        self.assertIn("crew start-agent", out)
        rc, out, err = _capture(["start-helm", "--help"])
        self.assertEqual(rc, 0, err)
        self.assertIn("crew start-helm", out)
        rc, out, err = _capture(["taskstate", "--help"])
        self.assertEqual(rc, 0, err)
        self.assertIn("usage: crew_taskstate.py", out)

    def test_guard_night_routes_to_nightguard(self) -> None:
        with mock.patch("crew_cli.guard.nightguard.main", return_value=7) as fake:
            rc, _, _ = _capture(["guard", "night", "--help"])
        self.assertEqual(rc, 7)
        fake.assert_called_once_with(["--help"])

    def test_help_matches_p0_baseline_golden(self) -> None:
        old_cols = os.environ.get("COLUMNS")
        os.environ["COLUMNS"] = "100"
        try:
            for old, (argv, expected) in HELP_GOLDEN.items():
                with self.subTest(old=old):
                    rc, out, err = _capture([*argv, "--help"])
                    self.assertEqual(rc, 0, err)
                    self.assertEqual("", err)
                    digest = hashlib.sha256(out.encode()).hexdigest()
                    self.assertEqual(expected, digest)
        finally:
            if old_cols is None:
                os.environ.pop("COLUMNS", None)
            else:
                os.environ["COLUMNS"] = old_cols

    def test_help_works_without_project_scripts_in_tmp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "PYTHONPATH": str(ROOT), "COLUMNS": "100"}
            for argv in (["--help"], ["start-agent", "--help"],
                         ["start-helm", "--help"], ["guard", "watchdog", "--help"]):
                with self.subTest(argv=argv):
                    proc = subprocess.run(  # noqa: S603
                        [sys.executable, "-m", "crew_cli", *argv],
                        cwd=tmp, env=env, text=True, capture_output=True, check=False)
                    self.assertEqual(0, proc.returncode, proc.stderr)


class StartAgentRoutingTest(unittest.TestCase):
    def test_keeps_pane_and_extra_args(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(start_agent.dispatch_cli, "main",
                                   return_value=0) as fake:
                rc, _, _ = _capture([
                    "start-agent", "--root", tmp, "builder", "wX:p40",
                    "--instance", "2"])
        self.assertEqual(0, rc)
        expected = ["--root", str(Path(tmp).resolve()), "start", "--role",
                    "builder", "--pane", "wX:p40", "--instance", "2"]
        self.assertEqual(expected, fake.call_args.args[0])

    def test_without_pane_passes_options_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(start_agent.dispatch_cli, "main",
                                   return_value=0) as fake:
                rc, _, _ = _capture(
                    ["start-agent", "--root", tmp, "builder", "--instance", "2"])
        self.assertEqual(0, rc)
        expected = ["--root", str(Path(tmp).resolve()), "start", "--role",
                    "builder", "--instance", "2"]
        self.assertEqual(expected, fake.call_args.args[0])

    def test_missing_role_is_usage_error(self) -> None:
        rc, _, err = _capture(["start-agent"])
        self.assertEqual(2, rc)
        self.assertIn("role", err)


class StartHelmBehaviorTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".crew").mkdir()
        (self.root / ".crew" / "orchestration.json").write_text(json.dumps({
            "projectName": "demo",
            "helm": {"agentName": "helm-demo", "tabLabel": "总舵"},
        }), encoding="utf-8")

    def test_already_running_syncs_then_guards(self) -> None:
        calls: list[str] = []
        with mock.patch.object(start_helm, "_helm_running", return_value=True), \
                mock.patch.object(start_helm, "_sync_agent_name",
                                  side_effect=lambda *_: calls.append("sync")), \
                mock.patch.object(start_helm, "_ensure_guard",
                                  side_effect=lambda *_: (calls.append("guard"), 0)[1]):
            rc, out, err = _capture(["start-helm", "--root", str(self.root)])
        self.assertEqual(0, rc, err)
        self.assertIn("总舵已在运行（agent helm-demo）。切过去：herdr agent focus helm-demo",
                      out)
        self.assertEqual(["sync", "guard"], calls)

    def test_launch_runs_tab_start_prompt_in_order(self) -> None:
        calls: list[list[str]] = []
        handoff: dict[str, str] = {}

        def fake_dispatch(_root, argv):
            calls.append(list(argv))
            if argv[:2] == ["tab", "create"]:
                return 0, json.dumps({"pane": "wX:p99"})
            if argv[0] == "prompt":
                path = Path(argv[argv.index("--message-file") + 1])
                handoff["text"] = path.read_text(encoding="utf-8")
                handoff["path"] = str(path)
                return 0, ""
            return 0, ""

        with mock.patch.object(start_helm, "_helm_running", return_value=False), \
                mock.patch.object(start_helm, "_run_dispatch",
                                  side_effect=fake_dispatch), \
                mock.patch.object(start_helm, "_sync_agent_name") as sync, \
                mock.patch.object(start_helm, "_ensure_guard", return_value=0):
            rc, out, err = _capture(["start-helm", "--root", str(self.root)])
        self.assertEqual(0, rc, err)
        self.assertEqual(["tab", "create"], calls[0][:2])
        self.assertEqual(["start", "--role", "helm", "--pane", "wX:p99"], calls[1])
        self.assertEqual("prompt", calls[2][0])
        self.assertIn("--dedupe-key", calls[2])
        self.assertIn("start-helm:helm-demo", calls[2])
        self.assertIn("--replay", calls[2])
        self.assertEqual(start_helm.HANDOFF_MESSAGE, handoff["text"])
        self.assertFalse(Path(handoff["path"]).exists())
        sync.assert_called_once()
        self.assertIn("总舵已启动：tab「总舵」，agent helm-demo，pane wX:p99", out)
        self.assertIn("切过去：herdr agent focus helm-demo", out)
        self.assertIn(f"停止：  python3 {self.root}/scripts/dispatch.py", out)

    def test_start_failure_closes_created_pane(self) -> None:
        calls: list[list[str]] = []

        def fake_dispatch(_root, argv):
            calls.append(list(argv))
            if argv[:2] == ["tab", "create"]:
                return 0, json.dumps({"pane": "wX:p7"})
            if argv[0] == "start":
                return 1, ""
            return 0, ""

        with mock.patch.object(start_helm, "_helm_running", return_value=False), \
                mock.patch.object(start_helm, "_run_dispatch",
                                  side_effect=fake_dispatch):
            rc, _, err = _capture(["start-helm", "--root", str(self.root)])
        self.assertEqual(1, rc)
        self.assertIn("启动总舵失败", err)
        self.assertEqual(["pane", "close", "--pane", "wX:p7"], calls[-1])

    def test_prompt_failure_keeps_pane(self) -> None:
        calls: list[list[str]] = []

        def fake_dispatch(_root, argv):
            calls.append(list(argv))
            if argv[:2] == ["tab", "create"]:
                return 0, json.dumps({"pane": "wX:p8"})
            if argv[0] == "prompt":
                return 1, ""
            return 0, ""

        with mock.patch.object(start_helm, "_helm_running", return_value=False), \
                mock.patch.object(start_helm, "_run_dispatch",
                                  side_effect=fake_dispatch):
            rc, _, err = _capture(["start-helm", "--root", str(self.root)])
        self.assertEqual(1, rc)
        self.assertIn("接手指令发送失败", err)
        self.assertFalse(any(argv[:2] == ["pane", "close"] for argv in calls))

    def test_extract_pane_rejects_bad_json(self) -> None:
        self.assertEqual("", start_helm._extract_pane("not-json"))
        self.assertEqual("", start_helm._extract_pane("[]"))
        self.assertEqual("", start_helm._extract_pane(json.dumps({"pane": 3})))
        self.assertEqual("p1", start_helm._extract_pane(json.dumps({"pane": "p1"})))

    def test_ensure_guard_reuses_running_pid(self) -> None:
        with mock.patch.object(start_helm, "_guard_pid", return_value=321), \
                mock.patch.object(start_helm.subprocess, "Popen") as popen:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = start_helm._ensure_guard(self.root)
        self.assertEqual(0, rc)
        self.assertIn("值守 guard：pid 321（已在运行）", out.getvalue())
        popen.assert_not_called()

    def test_ensure_guard_launches_module_and_waits(self) -> None:
        with mock.patch.object(start_helm, "_guard_pid",
                               side_effect=[None, 456]), \
                mock.patch.object(start_helm.subprocess, "Popen") as popen, \
                mock.patch.object(start_helm.time, "sleep"):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = start_helm._ensure_guard(self.root)
        self.assertEqual(0, rc)
        self.assertIn("值守 guard：pid 456（已启动）", out.getvalue())
        args = popen.call_args.args[0]
        self.assertEqual(sys.executable, args[0])
        self.assertEqual(["-m", "crew_cli", "guard", "--root"], args[1:5])
        self.assertEqual(str(self.root), args[5])
        self.assertTrue(popen.call_args.kwargs["start_new_session"])

    def test_ensure_guard_failure_reports_die(self) -> None:
        with mock.patch.object(start_helm, "_guard_pid", return_value=None), \
                mock.patch.object(start_helm.subprocess, "Popen",
                                  side_effect=OSError("no python")), \
                mock.patch.object(start_helm.time, "sleep"), \
                mock.patch.object(start_helm, "GUARD_WAIT_POLLS", 2):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = start_helm._ensure_guard(self.root)
        self.assertEqual(1, rc)
        self.assertIn("值守 guard 启动失败", err.getvalue())

    def test_guard_pid_reads_lock_and_checks_alive(self) -> None:
        crew = self.root / ".crew" / "runtime"
        crew.mkdir(parents=True, exist_ok=True)
        self.assertIsNone(start_helm._guard_pid(self.root))
        (crew / "guard.lock").write_text(f"{os.getpid()}\n", encoding="utf-8")
        self.assertEqual(os.getpid(), start_helm._guard_pid(self.root))
        (crew / "guard.lock").write_text("99999999\n", encoding="utf-8")
        self.assertIsNone(start_helm._guard_pid(self.root))


if __name__ == "__main__":
    unittest.main()
