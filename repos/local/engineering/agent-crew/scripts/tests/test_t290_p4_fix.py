#!/usr/bin/env python3
"""T290 P4 遗留修复回归：preflight/msg 导入、release-check 新布局、旧文案清零。"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent.parent
TEMPLATES = SKILL / "templates"
REFERENCES = SKILL / "references"
ROW_RE = re.compile(r"^(\S+)\s+(PASS|FAIL|SKIP)\s+(.*)$", re.MULTILINE)


def run_py_module(module: str, args: list[str], *, env: dict | None = None,
                  cwd: Path | None = None) -> subprocess.CompletedProcess:
    merged = dict(os.environ)
    merged["PYTHONPATH"] = str(SKILL) + os.pathsep + merged.get("PYTHONPATH", "")
    if env:
        merged.update(env)
    return subprocess.run([sys.executable, "-m", module, *args],
                          capture_output=True, text=True, env=merged,
                          cwd=str(cwd) if cwd else None)


def write_fake_herdr(bin_dir: Path, *, focused: str = "false") -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    herdr = bin_dir / "herdr"
    herdr.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "args = sys.argv[1:]\n"
        "log = os.environ.get('FAKE_LOG')\n"
        "if log:\n"
        "    with open(log, 'a') as fh: fh.write(' '.join(args) + '\\n')\n"
        "focused = os.environ.get('FAKE_FOCUS', 'false') == 'true'\n"
        "if args[:2] == ['agent', 'list']:\n"
        "    print(json.dumps({'result': {'agents': [{'name': 'fixture-helm', "
        "'cwd': os.environ.get('FAKE_TARGET_CWD', ''), 'pane_id': 'P1', "
        "'agent_status': 'idle'}]}}))\n"
        "elif args[:2] == ['pane', 'list']:\n"
        "    print(json.dumps({'result': {'panes': [{'pane_id': 'P1', "
        "'focused': focused}]}}))\n"
        "else:\n"
        "    print(json.dumps({'result': {}}))\n",
        encoding="utf-8")
    herdr.chmod(0o755)
    return herdr


class PreflightImportRegressionTest(unittest.TestCase):
    """crew preflight 在 fresh process 中不再因 import crew_capacity 崩溃。"""

    def test_preflight_capacity_available_in_fresh_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            (root / ".crew").mkdir(parents=True)
            (root / ".crew/orchestration.json").write_text('{"projectId":"probe"}\n')
            bin_dir = Path(tmp) / "bin"
            write_fake_herdr(bin_dir)
            env = {"PATH": f"{bin_dir}:{os.environ['PATH']}"}
            proc = run_py_module(
                "crew_cli", ["preflight", "--root", str(root), "--json"], env=env)
            self.assertEqual(0, proc.returncode, proc.stderr)
            self.assertNotIn("ModuleNotFoundError", proc.stderr)
            data = json.loads(proc.stdout)
            checks = {item["id"]: item for item in data["checks"]}
            self.assertIn("capacity", checks)
            self.assertTrue(checks["capacity"]["available"], checks["capacity"])
            self.assertNotIn("ModuleNotFoundError",
                             str(checks["capacity"].get("detail", "")))


class MsgDirectInjectRegressionTest(unittest.TestCase):
    """crew msg 同项目直推路径不再因 crew_wake_crewmsg ModuleNotFoundError 回退。"""

    def test_same_project_direct_inject_herdr(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "proj-x"
            (repo / ".crew/runtime").mkdir(parents=True)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            (repo / ".crew/orchestration.json").write_text(
                '{"projectId":"proj-x","guard":{"focusedEmptyInject":false}}\n')
            bin_dir = base / "bin"
            write_fake_herdr(bin_dir)
            log = base / "fake.log"
            env = {"PATH": f"{bin_dir}:{os.environ['PATH']}",
                   "FAKE_TARGET_CWD": str(repo), "FAKE_FOCUS": "false",
                   "FAKE_LOG": str(log)}
            proc = run_py_module("crew_cli", [
                "msg", "write", "--crew-dir", str(repo / ".crew/runtime"),
                "--from", "fixture-worker", "--runtime", "claude",
                "--task", "t1", "--status", "done", "--summary", "s",
                "--evidence", "cmd:fixture", "--to", "fixture-helm",
                "--via", "herdr", "--json"], env=env)
            self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
            payload = json.loads(proc.stdout[proc.stdout.find("{"):])
            push = payload.get("push", {})
            self.assertEqual("same-project", push.get("runtime"), push)
            self.assertEqual("herdr", push.get("delivery"), push)
            self.assertEqual("herdr-prompt", push.get("delivery_runtime"), push)
            self.assertNotIn("引擎异常", str(push.get("note", "")))
            self.assertIn("agent prompt fixture-helm",
                          log.read_text(encoding="utf-8"))


class ReleaseCheckNewLayoutRegressionTest(unittest.TestCase):
    """release-check 按新技能目录（无 skillRoot）口径给出正确 installed/project 结果。"""

    def make_fixture(self, base: Path) -> tuple[Path, Path]:
        repo = base / "repo"
        src = base / "src"
        repo.mkdir()
        (src / "scripts").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (src / "SKILL.md").write_text(
            "---\nname: fixture-skill\nversion: 9.9.9\n---\n\n# fixture-skill（v9.9.9）\n")
        (src / "CHANGELOG.md").write_text("## 9.9.9\n\n夹具。\n")
        (src / "scripts/init.py").write_text('SKILL_VERSION_FALLBACK = "9.9.9"\n')
        init = run_py_module("crew_cli", ["init", "--root", str(repo), "--yes"])
        self.assertEqual(0, init.returncode, init.stdout + init.stderr)
        (repo / ".crew/orchestration.json").write_text('{"skillVersion": "9.9.9"}\n')
        return repo, src

    @staticmethod
    def rows(proc: subprocess.CompletedProcess) -> dict[str, str]:
        return {m.group(1): m.group(2) for m in ROW_RE.finditer(proc.stdout)}

    def test_new_layout_checks_and_summaries(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, src = self.make_fixture(Path(tmp))
            proc = run_py_module("crew_cli", [
                "release-check", "--root", str(repo), "--source", str(src)])
            self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
            rows = self.rows(proc)
            for cid in ("version.source", "version.project",
                        "version.installed", "install.source_user"):
                self.assertEqual("PASS", rows.get(cid), f"{cid}: {proc.stdout}")
            for cid in ("install.project_source", "upgrade", "init",
                        "doctor", "guard.helm", "guard.doctor"):
                self.assertEqual("SKIP", rows.get(cid), f"{cid}: {proc.stdout}")
            self.assertEqual("FAIL", rows.get("guard.lock"))
            self.assertIn("summary: pass=4 fail=1 waived=0 skip=7 -> rc=1",
                          proc.stdout)
            # pid=1 PermissionError 判存活（S4）+ skip 不阻断
            (repo / ".crew/runtime").mkdir(parents=True, exist_ok=True)
            (repo / ".crew/runtime/guard.lock").write_text("1\n")
            proc2 = run_py_module("crew_cli", [
                "release-check", "--root", str(repo), "--source", str(src)])
            self.assertEqual(0, proc2.returncode, proc2.stdout + proc2.stderr)
            self.assertIn("guard pid=1 存活", proc2.stdout)
            self.assertIn("summary: pass=5 fail=0 waived=0 skip=7 -> rc=0",
                          proc2.stdout)
            # dry-run JSON 与只读
            proc3 = run_py_module("crew_cli", [
                "release-check", "--root", str(repo), "--source", str(src),
                "--dry-run", "--json"])
            data = json.loads(proc3.stdout)
            self.assertTrue(data["dryRun"])
            self.assertEqual(0, data["exitCode"])
            self.assertEqual(0, data["summary"]["fail"])

    def test_new_layout_asset_drift_fails_source_user(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, src = self.make_fixture(Path(tmp))
            target = repo / ".qoder/skills/agent-crew/references/crew-rules.md"
            target.write_text(target.read_text(encoding="utf-8") + "x\n", encoding="utf-8")
            proc = run_py_module("crew_cli", [
                "release-check", "--root", str(repo), "--source", str(src),
                "--json"])
            data = json.loads(proc.stdout)
            checks = {item["id"]: item for item in data["checks"]}
            self.assertEqual("fail", checks["install.source_user"]["status"])
            self.assertIn("crew upgrade", checks["install.source_user"]["next"])
            self.assertEqual(1, proc.returncode)

    def test_new_layout_installed_version_vs_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, src = self.make_fixture(Path(tmp))
            skill_md = repo / ".qoder/skills/agent-crew/SKILL.md"
            skill_md.write_text(skill_md.read_text(encoding="utf-8").replace(
                "version: 2.2.115", "version: 2.2.114"), encoding="utf-8")
            proc = run_py_module("crew_cli", [
                "release-check", "--root", str(repo), "--source", str(src),
                "--json"])
            checks = {item["id"]: item
                      for item in json.loads(proc.stdout)["checks"]}
            self.assertEqual("fail", checks["version.installed"]["status"])
            self.assertIn("2.2.114", checks["version.installed"]["value"])


class LegacyTextAuditTest(unittest.TestCase):
    """清单 7 处旧文案/字段清零：断言不再出现旧指针且新指针存在。"""

    @staticmethod
    def text(rel: str) -> str:
        return (SKILL / rel).read_text(encoding="utf-8")

    def test_cli_old_pointers_removed(self):
        self.assertNotIn("python3 scripts/plan-status.py",
                         self.text("crew_cli/plan/const.py"))
        self.assertIn("crew plan status --write", self.text("crew_cli/plan/const.py"))
        ops = self.text("crew_cli/ops/ops_core.py")
        self.assertNotIn("crew-task.py", ops)
        self.assertIn("crew task list --all", ops)
        self.assertIn('debug_event(root, "crew ops"', ops)
        read_cli = self.text("crew_cli/ops/read/cli.py")
        self.assertNotIn("crew-read.py roles", read_cli)
        self.assertIn("crew read roles", read_cli)
        self.assertNotIn('debug_event(root, "crew-read.py"', read_cli)
        guard_consts = self.text("crew_cli/guard/constants.py")
        self.assertNotIn("scripts/crew-msg.py", guard_consts)
        self.assertIn("crew msg ls --unread", guard_consts)
        backup = self.text("crew_cli/admin/init/backup.py")
        self.assertNotIn("scripts/crew-guard.py", backup)
        self.assertIn("crew guard", backup)
        approvals = self.text("crew_cli/core/approvals.py")
        self.assertNotIn("scripts/crew_approvals.py", approvals)
        self.assertIn("crew_cli.core.approvals", approvals)
        preflight = self.text("crew_cli/ops/preflight/render.py")
        self.assertNotIn("crew-ops.py", preflight)
        self.assertIn("crew ops task running|open|ready|show", preflight)

    def test_templates_and_references_no_bare_old_forms(self):
        for base in (TEMPLATES, REFERENCES, SKILL / "crew_cli/resources"):
            for path in sorted(base.rglob("*.md")):
                text = path.read_text(encoding="utf-8")
                rel = path.relative_to(SKILL) if SKILL in path.parents else path
                self.assertNotIn("crew-msg write", text, f"{rel}: 裸旧写法")
                self.assertNotIn("crew-ticket precommit", text, f"{rel}: 裸旧写法")


if __name__ == "__main__":
    unittest.main()
