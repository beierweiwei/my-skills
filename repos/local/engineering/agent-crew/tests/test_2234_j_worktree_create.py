#!/usr/bin/env python3
"""2.2.34 工单 09-B：dispatch.py worktree create（worktree 创建唯一入口）。

覆盖：
① 成功：herdr worktree create（不是 git worktree add）+ 登记 sidecar
  （stream/branch/base/owner/created_at/path/workspace/pane）；
② base 三级解析：--base > 配置 worktree.baseBranch > symbolic-ref；ref 不存在 rc=1；
③ 分支已挂载 / 目标 path 已存在 → rc=1，不调 herdr create、不写登记；
④ 在 linked worktree 内建树 → rc=1；
⑤ herdr 失败不写登记；sidecar 写失败只告警（rc=0）；
⑥ 登记可被 worktree-watch 复用读取。

herdr 全用 PATH stub；git worktree add 只用于在临时仓制造 linked/已挂载现场。
运行：python3 -m unittest tests/test_2234_j_worktree_create.py
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

SKILL_DIR = Path(__file__).resolve().parent.parent
SCRIPTS = SKILL_DIR / "scripts"
DISPATCH = SCRIPTS / "dispatch.py"


def _load(name: str, path: Path):
    spec = _support.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


worktree_watch_mod = _load("worktree_watch_j_test", SCRIPTS / "worktree-watch.py")

HERDR_STUB = '''#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
with open(os.environ["CREW_TEST_HERDR_LOG"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps(argv, ensure_ascii=False) + "\\n")
if argv[:2] == ["worktree", "create"]:
    if os.environ.get("CREW_TEST_HERDR_FAIL") == "1":
        sys.stderr.write("stub: create failed\\n")
        sys.exit(1)
    path = os.environ["CREW_TEST_WORKTREE_PATH"]
    print(json.dumps({
        "id": "cli:worktree:create",
        "result": {
            "type": "worktree_created",
            "workspace": {"workspace_id": "wNew"},
            "tab": {"tab_id": "tNew"},
            "root_pane": {"pane_id": "wNew:p1"},
            "worktree": {
                "path": path, "branch": "feat", "is_bare": False,
                "is_detached": False, "is_prunable": False,
                "is_linked_worktree": True, "label": "main",
            },
        },
    }, ensure_ascii=False))
    sys.exit(0)
sys.exit(0)
'''


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args],
        check=True, capture_output=True, text=True,
    )


class WorktreeCreateBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.repo = self.base / "main"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "master")
        (self.repo / "README.md").write_text("probe\n", encoding="utf-8")
        git(self.repo, "add", "README.md")
        git(self.repo, "commit", "-qm", "init")

        self.home = self.base / "home"
        self.home.mkdir()
        self.bin = self.base / "bin"
        self.bin.mkdir()
        stub = self.bin / "herdr"
        stub.write_text(HERDR_STUB, encoding="utf-8")
        stub.chmod(0o755)
        self.herdr_log = self.base / "herdr.log"
        self.target = self.base / "checkouts" / "feat"
        self.write_config({})

    # ---------- fixture ----------

    def write_config(self, extra: dict) -> None:
        config = {"projectId": "j-test", "skillRoot": str(SKILL_DIR)}
        config.update(extra)
        path = self.repo / ".crew/orchestration.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")

    def env(self, **extra: str) -> dict[str, str]:
        env = dict(os.environ)
        env["PATH"] = str(self.bin) + os.pathsep + env.get("PATH", "")
        env["HOME"] = str(self.home)
        env["CREW_TEST_HERDR_LOG"] = str(self.herdr_log)
        env["CREW_TEST_WORKTREE_PATH"] = str(self.target)
        env.pop("CREW_TEST_HERDR_FAIL", None)
        env.update(extra)
        return env

    def run_dispatch(self, *args: str, root: Path | None = None,
                     **env_extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [*_support.script_argv(DISPATCH), "--root", str(root or self.repo), *args],
            capture_output=True, text=True, env=self.env(**env_extra),
            cwd=str(self.repo),
        )

    def herdr_calls(self) -> list[list[str]]:
        if not self.herdr_log.exists():
            return []
        return [json.loads(line) for line in
                self.herdr_log.read_text(encoding="utf-8").splitlines() if line.strip()]

    def create_calls(self) -> list[list[str]]:
        return [c for c in self.herdr_calls() if c[:2] == ["worktree", "create"]]

    def sidecar_path(self) -> Path:
        return self.repo / ".crew/runtime/worktrees.json"

    def sidecar_entries(self) -> list[dict]:
        if not self.sidecar_path().is_file():
            return []
        return worktree_watch_mod.sidecar_entries(
            json.loads(self.sidecar_path().read_text(encoding="utf-8")))

    def default_path(self) -> Path:
        return (self.home / ".herdr/worktrees/main/feat")


class CreateSuccessTest(WorktreeCreateBase):
    def test_create_calls_herdr_and_writes_registration(self):
        proc = self.run_dispatch(
            "worktree", "create", "--stream", "s1", "--branch", "feat",
            "--base", "master", "--json")
        self.assertEqual(0, proc.returncode, proc.stderr)
        calls = self.create_calls()
        self.assertEqual(1, len(calls), self.herdr_calls())
        argv = calls[0]
        self.assertIn("--cwd", argv)
        self.assertEqual(str(self.repo), argv[argv.index("--cwd") + 1])
        self.assertEqual("feat", argv[argv.index("--branch") + 1])
        self.assertEqual("master", argv[argv.index("--base") + 1])
        self.assertNotIn("git", argv)
        report = json.loads(proc.stdout)
        self.assertEqual(str(self.target), report["path"])
        self.assertEqual("wNew", report["workspace"])
        self.assertEqual("wNew:p1", report["pane"])
        entries = self.sidecar_entries()
        self.assertEqual(1, len(entries))
        entry = entries[0]
        self.assertEqual("s1", entry["stream"])
        self.assertEqual("feat", entry["branch"])
        self.assertEqual("master", entry["base"])
        self.assertEqual(str(self.target), entry["path"])
        self.assertEqual("wNew", entry["workspace"])
        self.assertEqual("wNew:p1", entry["pane"])
        self.assertTrue(entry["owner"])
        self.assertTrue(entry["created_at"])

    def test_registration_readable_by_worktree_watch(self):
        proc = self.run_dispatch(
            "worktree", "create", "--stream", "s1", "--branch", "feat")
        self.assertEqual(0, proc.returncode, proc.stderr)
        data, warnings = worktree_watch_mod.load_sidecar(self.sidecar_path())
        self.assertEqual([], warnings)
        self.assertTrue(data["repo_key"])
        self.assertEqual(str(self.target),
                         worktree_watch_mod.sidecar_entries(data)[0]["path"])


class BaseResolutionTest(WorktreeCreateBase):
    def test_base_from_config(self):
        self.write_config({"worktree": {"baseBranch": "master"}})
        proc = self.run_dispatch(
            "worktree", "create", "--stream", "s1", "--branch", "feat")
        self.assertEqual(0, proc.returncode, proc.stderr)
        argv = self.create_calls()[0]
        self.assertEqual("master", argv[argv.index("--base") + 1])

    def test_base_falls_back_to_symbolic_ref(self):
        proc = self.run_dispatch(
            "worktree", "create", "--stream", "s1", "--branch", "feat")
        self.assertEqual(0, proc.returncode, proc.stderr)
        argv = self.create_calls()[0]
        self.assertEqual("master", argv[argv.index("--base") + 1])

    def test_explicit_base_wins_over_config(self):
        self.write_config({"worktree": {"baseBranch": "master"}})
        git(self.repo, "branch", "other", "master")
        proc = self.run_dispatch(
            "worktree", "create", "--stream", "s1", "--branch", "feat",
            "--base", "other")
        self.assertEqual(0, proc.returncode, proc.stderr)
        argv = self.create_calls()[0]
        self.assertEqual("other", argv[argv.index("--base") + 1])

    def test_missing_base_ref_rc1_without_create(self):
        proc = self.run_dispatch(
            "worktree", "create", "--stream", "s1", "--branch", "feat",
            "--base", "nope")
        self.assertEqual(1, proc.returncode)
        self.assertIn("base", proc.stderr)
        self.assertEqual([], self.create_calls())
        self.assertFalse(self.sidecar_path().exists())


class RefusalTest(WorktreeCreateBase):
    def test_mounted_branch_rejected(self):
        git(self.repo, "worktree", "add", "-q", str(self.base / "wt-feat"),
            "-b", "feat")
        proc = self.run_dispatch(
            "worktree", "create", "--stream", "s1", "--branch", "feat")
        self.assertEqual(1, proc.returncode)
        self.assertIn("feat", proc.stderr)
        self.assertEqual([], self.create_calls())
        self.assertFalse(self.sidecar_path().exists())

    def test_existing_target_path_rejected(self):
        target = self.default_path()
        target.mkdir(parents=True)
        proc = self.run_dispatch(
            "worktree", "create", "--stream", "s1", "--branch", "feat")
        self.assertEqual(1, proc.returncode)
        self.assertIn("已存在", proc.stderr)
        self.assertEqual([], self.create_calls())

    def test_linked_worktree_root_rejected(self):
        linked = self.base / "wt-linked"
        git(self.repo, "worktree", "add", "-q", str(linked), "-b", "linked")
        proc = self.run_dispatch(
            "worktree", "create", "--stream", "s1", "--branch", "feat",
            root=linked)
        self.assertEqual(1, proc.returncode)
        self.assertIn("linked", proc.stderr.lower())
        self.assertEqual([], self.create_calls())


class FailureTest(WorktreeCreateBase):
    def test_herdr_failure_writes_no_registration(self):
        proc = self.run_dispatch(
            "worktree", "create", "--stream", "s1", "--branch", "feat",
            CREW_TEST_HERDR_FAIL="1")
        self.assertEqual(1, proc.returncode)
        self.assertEqual(1, len(self.create_calls()))
        self.assertFalse(self.sidecar_path().exists())

    def test_sidecar_write_failure_warns_but_rc0(self):
        path = self.sidecar_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.mkdir()
        proc = self.run_dispatch(
            "worktree", "create", "--stream", "s1", "--branch", "feat")
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertIn("warning", proc.stderr)
        self.assertEqual(1, len(self.create_calls()))


class RepositoryIdentityTest(WorktreeCreateBase):
    """T93：expected 仓库根/remote 硬校验 + base commit 记录。"""

    def setUp(self):
        super().setUp()
        git(self.repo, "remote", "add", "origin", "git@example.com:right.git")
        self.base_sha = git(self.repo, "rev-parse", "master^{commit}").stdout.strip()

    def test_expected_remote_mismatch_rejected(self):
        proc = self.run_dispatch(
            "worktree", "create", "--stream", "s1", "--branch", "feat",
            "--expect-remote", "git@example.com:wrong.git")
        self.assertEqual(1, proc.returncode)
        self.assertIn("remote", proc.stderr)
        self.assertEqual([], self.create_calls())
        self.assertFalse(self.sidecar_path().exists())

    def test_expected_remote_from_config_rejected(self):
        self.write_config({
            "worktree": {"expectedRemote": "git@example.com:wrong.git"}})
        proc = self.run_dispatch(
            "worktree", "create", "--stream", "s1", "--branch", "feat")
        self.assertEqual(1, proc.returncode)
        self.assertIn("remote", proc.stderr)
        self.assertEqual([], self.create_calls())

    def test_expected_remote_match_records_remote_and_base_commit(self):
        proc = self.run_dispatch(
            "worktree", "create", "--stream", "s1", "--branch", "feat",
            "--expect-remote", "git@example.com:right.git", "--json")
        self.assertEqual(0, proc.returncode, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual("git@example.com:right.git", report["remote"])
        self.assertEqual(self.base_sha, report["baseCommit"])
        self.assertEqual(str(self.repo.resolve()), report["toplevel"])
        entry = self.sidecar_entries()[0]
        self.assertEqual(self.base_sha, entry["base_commit"])
        self.assertEqual("git@example.com:right.git", entry["remote"])

    def test_expected_toplevel_mismatch_rejected(self):
        proc = self.run_dispatch(
            "worktree", "create", "--stream", "s1", "--branch", "feat",
            "--expect-toplevel", str(self.base / "other-repo"))
        self.assertEqual(1, proc.returncode)
        self.assertIn("仓库根", proc.stderr)
        self.assertEqual([], self.create_calls())

    def test_base_mismatch_with_expected_main_branch_rejected(self):
        # P2-1 起按 commit 比较：main 必须指向不同 commit 才算不符。
        git(self.repo, "checkout", "-q", "-b", "main")
        git(self.repo, "commit", "--allow-empty", "-qm", "main ahead")
        git(self.repo, "checkout", "-q", "master")
        self.write_config({"worktree": {"expectedBase": "main"}})
        proc = self.run_dispatch(
            "worktree", "create", "--stream", "s1", "--branch", "feat",
            "--base", "master")
        self.assertEqual(1, proc.returncode)
        self.assertIn("预期主分支", proc.stderr)
        self.assertEqual([], self.create_calls())

    def test_expect_base_flag_match_passes(self):
        proc = self.run_dispatch(
            "worktree", "create", "--stream", "s1", "--branch", "feat",
            "--expect-base", "master")
        self.assertEqual(0, proc.returncode, proc.stderr)

    def test_expect_base_same_commit_sha_passes(self):
        """P2-1：--base 给同 commit 的 sha 与 --expect-base 分支名应通过。"""
        proc = self.run_dispatch(
            "worktree", "create", "--stream", "s1", "--branch", "feat",
            "--base", self.base_sha, "--expect-base", "master")
        self.assertEqual(0, proc.returncode, proc.stderr)

    def test_expect_base_unresolvable_rejected(self):
        proc = self.run_dispatch(
            "worktree", "create", "--stream", "s1", "--branch", "feat",
            "--expect-base", "no-such-branch")
        self.assertEqual(1, proc.returncode)
        self.assertIn("no-such-branch", proc.stderr)
        self.assertEqual([], self.create_calls())

    def test_expected_toplevel_from_config_rejected(self):
        """P2-3：worktree.expectedToplevel 配置来源生效。"""
        self.write_config({
            "worktree": {"expectedToplevel": str(self.base / "other-repo")}})
        proc = self.run_dispatch(
            "worktree", "create", "--stream", "s1", "--branch", "feat")
        self.assertEqual(1, proc.returncode)
        self.assertIn("仓库根", proc.stderr)
        self.assertEqual([], self.create_calls())

    def test_expected_toplevel_match_passes(self):
        """P2-3：--expect-toplevel 正例。"""
        proc = self.run_dispatch(
            "worktree", "create", "--stream", "s1", "--branch", "feat",
            "--expect-toplevel", str(self.repo))
        self.assertEqual(0, proc.returncode, proc.stderr)


if __name__ == "__main__":
    unittest.main()
