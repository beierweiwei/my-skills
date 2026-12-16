#!/usr/bin/env python3
"""worktree-watch.py 的 WT 检查命令（WT2 whereami / WT4 check-merge / WT3 env-diff）。"""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

SCRIPT = Path(__file__).resolve().parent.parent / "worktree-watch.py"


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
        text=True,
    )


def run(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [*_support.script_argv(SCRIPT), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
    )


class WorktreeWatchBase(unittest.TestCase):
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


class WhereamiTest(WorktreeWatchBase):
    def test_pass_in_main_worktree(self):
        proc = run(["--whereami", "--expect-branch", "master", "--json"], self.repo)
        self.assertEqual(0, proc.returncode, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertFalse(data["is_linked"])
        self.assertEqual("master", data["branch"])

    def test_branch_mismatch_fails(self):
        proc = run(["--whereami", "--expect-branch", "nope"], self.repo)
        self.assertEqual(1, proc.returncode)
        self.assertIn("expect_branch: FAIL", proc.stdout)

    def test_linked_worktree_detected(self):
        wt = self.base / "wt"
        git(self.repo, "worktree", "add", "-q", str(wt), "-b", "task/foo")
        data = json.loads(run(["--whereami", "--expect-branch", "task/foo", "--json"], wt).stdout)
        self.assertTrue(data["is_linked"])
        self.assertEqual(str(self.repo.resolve()), data["main_worktree"])

    def test_outside_git_fails(self):
        plain = self.base / "plain"
        plain.mkdir()
        proc = run(["--whereami"], plain)
        self.assertEqual(1, proc.returncode)


class CheckMergeTest(WorktreeWatchBase):
    def _feature_commit(self) -> None:
        git(self.repo, "checkout", "-q", "-b", "task/foo")
        (self.repo / "foo.txt").write_text("foo\n", encoding="utf-8")
        git(self.repo, "add", "foo.txt")
        git(self.repo, "commit", "-qm", "foo")

    def test_unmerged_fails(self):
        self._feature_commit()
        proc = run(["--check-merge", "task/foo", "--base", "master", "--json"], self.repo)
        self.assertEqual(1, proc.returncode, proc.stdout)
        self.assertFalse(json.loads(proc.stdout)["merged"])

    def test_merged_and_clean_passes(self):
        self._feature_commit()
        git(self.repo, "checkout", "-q", "master")
        git(self.repo, "merge", "-q", "--no-ff", "-m", "merge", "task/foo")
        proc = run(["--check-merge", "task/foo", "--base", "master", "--json"], self.repo)
        self.assertEqual(0, proc.returncode, proc.stdout)
        data = json.loads(proc.stdout)
        self.assertTrue(data["merged"])
        self.assertTrue(data["main_clean"])

    def test_dirty_main_fails(self):
        self._feature_commit()
        git(self.repo, "checkout", "-q", "master")
        git(self.repo, "merge", "-q", "--no-ff", "-m", "merge", "task/foo")
        (self.repo / "README.md").write_text("dirty\n", encoding="utf-8")
        proc = run(["--check-merge", "task/foo", "--base", "master"], self.repo)
        self.assertEqual(1, proc.returncode)
        self.assertIn("③ 主仓工作区干净", proc.stdout)


class EnvDiffTest(WorktreeWatchBase):
    def test_reports_missing_local_entries(self):
        (self.repo / ".env").write_text("A=1\n", encoding="utf-8")
        wt = self.base / "wt"
        git(self.repo, "worktree", "add", "-q", str(wt), "-b", "task/foo")
        proc = run(["--env-diff", "--json"], self.repo)
        self.assertEqual(0, proc.returncode, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(1, len(data["rows"]))
        self.assertIn(".env", data["rows"][0]["missing"])

    def test_no_whitelist_entries_is_ok(self):
        wt = self.base / "wt"
        git(self.repo, "worktree", "add", "-q", str(wt), "-b", "task/foo")
        proc = run(["--env-diff"], self.repo)
        self.assertEqual(0, proc.returncode)
        self.assertIn("无需比对", proc.stdout)

    def test_unknown_project_type_explained(self):
        wt = self.base / "wt"
        git(self.repo, "worktree", "add", "-q", str(wt), "-b", "task/foo")
        proc = run(["--env-diff"], self.repo)
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertIn("未识别项目类型", proc.stdout)

    def test_python_project_suggestions(self):
        (self.repo / "scripts").mkdir()
        (self.repo / "scripts/probe.py").write_text("print('x')\n", encoding="utf-8")
        (self.repo / ".venv").mkdir()
        wt = self.base / "wt"
        git(self.repo, "worktree", "add", "-q", str(wt), "-b", "task/foo")
        proc = run(["--env-diff", "--json"], self.repo)
        self.assertEqual(0, proc.returncode, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(["python"], data["types"])
        self.assertTrue(any("Python" in item for item in data["suggestions"]))
        self.assertIn(".venv", data["rows"][0]["missing"])

    def test_node_project_suggestions(self):
        (self.repo / "package.json").write_text("{}\n", encoding="utf-8")
        wt = self.base / "wt"
        git(self.repo, "worktree", "add", "-q", str(wt), "-b", "task/foo")
        data = json.loads(run(["--env-diff", "--json"], self.repo).stdout)
        self.assertEqual(["node"], data["types"])
        self.assertTrue(any("Node" in item for item in data["suggestions"]))


class CheckScopeTest(WorktreeWatchBase):
    def _linked(self) -> Path:
        wt = self.base / "wt"
        git(self.repo, "worktree", "add", "-q", str(wt), "-b", "task/foo")
        return wt

    def _planning_file(self, path: Path) -> None:
        (path / ".planning").mkdir(parents=True, exist_ok=True)
        (path / ".planning/orchestration.json").write_text(
            "{}\n", encoding="utf-8")

    def test_linked_worktree_planning_change_fails(self):
        wt = self._linked()
        self._planning_file(wt)
        proc = run(["--check-scope", "--json"], wt)
        self.assertEqual(1, proc.returncode, proc.stdout)
        data = json.loads(proc.stdout)
        self.assertTrue(data["is_linked"])
        self.assertIn(".planning/orchestration.json", data["violations"])
        self.assertFalse(data["ok"])

    def test_linked_worktree_clean_passes(self):
        wt = self._linked()
        proc = run(["--check-scope"], wt)
        self.assertEqual(0, proc.returncode, proc.stdout)
        self.assertIn("PASS", proc.stdout)

    def test_main_worktree_planning_changes_ignored(self):
        self._planning_file(self.repo)
        proc = run(["--check-scope", "--json"], self.repo)
        self.assertEqual(0, proc.returncode, proc.stdout)
        data = json.loads(proc.stdout)
        self.assertFalse(data["is_linked"])
        self.assertEqual([], data["violations"])

    def test_committed_planning_change_detected(self):
        """P1-1：已提交的 `.planning` 越界也要检出（工作区干净）。"""
        wt = self._linked()
        self._planning_file(wt)
        git(wt, "add", "-A")
        git(wt, "commit", "-qm", "越界写 plan")
        proc = run(["--check-scope", "--json"], wt)
        self.assertEqual(1, proc.returncode, proc.stdout)
        data = json.loads(proc.stdout)
        self.assertEqual([".planning/orchestration.json"], data["committed"])
        self.assertEqual([".planning/orchestration.json"], data["violations"])
        self.assertEqual("main:HEAD", data["base_source"])

    def test_committed_code_change_passes(self):
        wt = self._linked()
        (wt / "code.py").write_text("x = 1\n", encoding="utf-8")
        git(wt, "add", "code.py")
        git(wt, "commit", "-qm", "feature")
        proc = run(["--check-scope", "--json"], wt)
        self.assertEqual(0, proc.returncode, proc.stdout)
        data = json.loads(proc.stdout)
        self.assertEqual([], data["committed"])
        self.assertEqual([], data["violations"])

    def _sidecar(self, wt: Path, **fields) -> Path:
        side = self.repo / ".crew/runtime/worktrees.json"
        side.parent.mkdir(parents=True, exist_ok=True)
        entry = {"path": str(wt.resolve()), "branch": "task/foo", **fields}
        side.write_text(json.dumps({"worktrees": [entry]}), encoding="utf-8")
        return side

    def test_sidecar_base_branch_preferred_over_commit(self):
        """P1-A：base 分支名优先于 base_commit。"""
        wt = self._linked()
        base_sha = git(self.repo, "rev-parse", "master").stdout.strip()
        self._sidecar(wt, base="master", base_commit=base_sha)
        proc = run(["--check-scope", "--json"], wt)
        self.assertEqual(0, proc.returncode, proc.stdout)
        data = json.loads(proc.stdout)
        self.assertEqual("master", data["base"])
        self.assertEqual("sidecar:base", data["base_source"])

    def test_aligned_clean_tree_passes_after_main_advances(self):
        """P1-A：主仓前进 `.planning` 后 worktree 对齐，不应算本树越界。"""
        wt = self._linked()
        stale_sha = git(self.repo, "rev-parse", "master").stdout.strip()
        (self.repo / ".planning").mkdir()
        (self.repo / ".planning/x.json").write_text("{}\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "主仓写 plan")
        git(wt, "reset", "-q", "--hard", "master")  # rebase/merge 后对齐
        self._sidecar(wt, base="master", base_commit=stale_sha)
        proc = run(["--check-scope", "--json"], wt)
        self.assertEqual(0, proc.returncode, proc.stdout)
        data = json.loads(proc.stdout)
        self.assertEqual([], data["violations"])
        self.assertEqual("sidecar:base", data["base_source"])

    def test_aligned_tree_uses_main_head_when_branch_missing(self):
        """P1-A：只有过期 base_commit 时改用主仓 HEAD，不会误报。"""
        wt = self._linked()
        stale_sha = git(self.repo, "rev-parse", "master").stdout.strip()
        (self.repo / ".planning").mkdir()
        (self.repo / ".planning/x.json").write_text("{}\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "主仓写 plan")
        git(wt, "reset", "-q", "--hard", "master")
        self._sidecar(wt, base_commit=stale_sha)
        proc = run(["--check-scope", "--json"], wt)
        self.assertEqual(0, proc.returncode, proc.stdout)
        data = json.loads(proc.stdout)
        self.assertEqual([], data["violations"])
        self.assertEqual("main:HEAD", data["base_source"])

    def test_committed_rename_out_detected(self):
        """P2-A：`git mv .planning/x` 到树外提交后仍要 rc=1。"""
        (self.repo / ".planning").mkdir()
        (self.repo / ".planning/orchestration.json").write_text(
            "{}\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "主仓写 plan")
        wt = self._linked()
        (wt / "docs").mkdir()
        git(wt, "mv", ".planning/orchestration.json", "docs/orchestration.json")
        git(wt, "commit", "-qm", "把 plan 移出")
        proc = run(["--check-scope", "--json"], wt)
        self.assertEqual(1, proc.returncode, proc.stdout)
        data = json.loads(proc.stdout)
        self.assertIn(".planning/orchestration.json", data["violations"])


def init_repo(path: Path) -> Path:
    path.mkdir()
    git(path, "init", "-q", "-b", "master")
    (path / "README.md").write_text("probe\n", encoding="utf-8")
    git(path, "add", "README.md")
    git(path, "commit", "-qm", "init")
    return path


class StatusTest(WorktreeWatchBase):
    def _linked(self, branch: str = "task/foo") -> Path:
        wt = self.base / "wt"
        git(self.repo, "worktree", "add", "-q", str(wt), "-b", branch)
        (wt / "foo.txt").write_text("foo\n", encoding="utf-8")
        git(wt, "add", "foo.txt")
        git(wt, "commit", "-qm", "foo")
        return wt

    def _sidecar(self, data: dict) -> Path:
        path = self.repo / ".crew" / "runtime" / "worktrees.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_lists_main_and_linked_with_fields(self):
        wt = self._linked()
        proc = run(["--status", "--json"], self.repo)
        self.assertEqual(0, proc.returncode, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(str((self.repo / ".git").resolve()), data["repo_key"])
        by_branch = {item["branch"]: item for item in data["items"]}
        self.assertEqual({"master", "task/foo"}, set(by_branch))
        for item in data["items"]:
            self.assertEqual(
                {"path", "branch", "base", "merged", "dirty", "registered", "owner"},
                set(item),
            )
        self.assertEqual(str(self.repo.resolve()), by_branch["master"]["path"])
        self.assertTrue(by_branch["master"]["merged"])
        self.assertFalse(by_branch["master"]["dirty"])
        self.assertFalse(by_branch["master"]["registered"])
        self.assertIsNone(by_branch["master"]["owner"])
        self.assertEqual(str(wt.resolve()), by_branch["task/foo"]["path"])
        self.assertFalse(by_branch["task/foo"]["merged"])
        self.assertTrue(data["warnings"])  # sidecar 缺失只告警不失败

    def test_branch_without_worktree_listed(self):
        git(self.repo, "checkout", "-q", "-b", "task/no-wt")
        (self.repo / "x.txt").write_text("x\n", encoding="utf-8")
        git(self.repo, "add", "x.txt")
        git(self.repo, "commit", "-qm", "x")
        git(self.repo, "checkout", "-q", "master")
        data = json.loads(run(["--status", "--json"], self.repo).stdout)
        item = next(i for i in data["items"] if i["branch"] == "task/no-wt")
        self.assertIsNone(item["path"])
        self.assertFalse(item["merged"])
        self.assertFalse(item["registered"])

    def test_sidecar_marks_registered_and_owner(self):
        wt = self._linked()
        self._sidecar(
            {
                "repo_key": str((self.repo / ".git").resolve()),
                "worktrees": [{"path": str(wt), "branch": "task/foo", "owner": "helm"}],
            }
        )
        proc = run(["--status", "--json"], self.repo)
        self.assertEqual(0, proc.returncode, proc.stdout)
        data = json.loads(proc.stdout)
        item = next(i for i in data["items"] if i["branch"] == "task/foo")
        self.assertTrue(item["registered"])
        self.assertEqual("helm", item["owner"])
        self.assertEqual([], data["warnings"])

    def test_cross_repo_worktree_rejected(self):
        other = init_repo(self.base / "other")
        owt = self.base / "other-wt"
        git(other, "worktree", "add", "-q", str(owt), "-b", "task/bar")
        self._sidecar({"worktrees": [{"path": str(owt), "branch": "task/bar"}]})
        proc = run(["--status", "--json"], self.repo)
        self.assertEqual(1, proc.returncode, proc.stdout)
        self.assertIn("跨仓", proc.stdout + proc.stderr)

    def test_cross_repo_repo_key_rejected(self):
        other = init_repo(self.base / "other")
        self._sidecar({"repo_key": str((other / ".git").resolve())})
        proc = run(["--status", "--json"], self.repo)
        self.assertEqual(1, proc.returncode, proc.stdout)
        self.assertIn("跨仓", proc.stdout + proc.stderr)


class PreMergeTest(WorktreeWatchBase):
    def _feature(self, branch: str = "task/foo") -> None:
        git(self.repo, "checkout", "-q", "-b", branch)
        (self.repo / "foo.txt").write_text("foo\n", encoding="utf-8")
        git(self.repo, "add", "foo.txt")
        git(self.repo, "commit", "-qm", "foo")
        git(self.repo, "checkout", "-q", "master")

    def test_unmerged_lists_branch_and_fails(self):
        self._feature()
        proc = run(["--pre-merge", "--base", "master", "--json"], self.repo)
        self.assertEqual(1, proc.returncode, proc.stdout)
        data = json.loads(proc.stdout)
        self.assertIn("task/foo", data["unmerged"])
        self.assertIn("task/foo", data["blocking"])

    def test_all_merged_passes(self):
        self._feature()
        git(self.repo, "merge", "-q", "--no-ff", "-m", "merge", "task/foo")
        proc = run(["--pre-merge", "--base", "master", "--json"], self.repo)
        self.assertEqual(0, proc.returncode, proc.stdout)
        self.assertEqual([], json.loads(proc.stdout)["blocking"])

    def test_abandoned_branch_stops_blocking(self):
        self._feature()
        self.assertEqual(0, run(["--abandon", "task/foo"], self.repo).returncode)
        proc = run(["--pre-merge", "--base", "master", "--json"], self.repo)
        self.assertEqual(0, proc.returncode, proc.stdout)
        data = json.loads(proc.stdout)
        self.assertEqual([], data["blocking"])
        self.assertEqual("task/foo", data["waived"][0]["branch"])
        self.assertEqual("abandoned", data["waived"][0]["reason"])


class WaiveTest(WorktreeWatchBase):
    def _branch_commit(self, branch: str) -> str:
        git(self.repo, "checkout", "-q", "-b", branch)
        (self.repo / "w.txt").write_text("w\n", encoding="utf-8")
        git(self.repo, "add", "w.txt")
        git(self.repo, "commit", "-qm", "w")
        sha = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        git(self.repo, "checkout", "-q", "master")
        return sha

    def _sidecar_data(self) -> dict:
        path = self.repo / ".crew" / "runtime" / "worktrees.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def test_abandon_existing_branch_keeps_branch(self):
        self._branch_commit("task/old")
        proc = run(["--abandon", "task/old", "--json"], self.repo)
        self.assertEqual(0, proc.returncode, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual("abandon", data["action"])
        self.assertTrue(data["ok"])
        self.assertIn("task/old", self._sidecar_data()["abandoned"])
        self.assertEqual(
            0, git(self.repo, "rev-parse", "--verify", "refs/heads/task/old").returncode
        )

    def test_abandon_missing_branch_fails(self):
        proc = run(["--abandon", "no/such"], self.repo)
        self.assertEqual(1, proc.returncode)
        self.assertIn("不存在", proc.stdout + proc.stderr)

    def test_squash_records_full_sha(self):
        sha = self._branch_commit("task/sq")
        proc = run(["--squash", sha[:8], "--json"], self.repo)
        self.assertEqual(0, proc.returncode, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual("squash", data["action"])
        self.assertEqual(sha, data["commit"])
        self.assertIn(sha, self._sidecar_data()["squashed"])

    def test_squash_missing_commit_fails(self):
        proc = run(["--squash", "deadbeef"], self.repo)
        self.assertEqual(1, proc.returncode)
        self.assertIn("不存在", proc.stdout + proc.stderr)


class CleanupTest(WorktreeWatchBase):
    def _merged_worktree(self) -> Path:
        wt = self.base / "wt"
        git(self.repo, "worktree", "add", "-q", str(wt), "-b", "task/done")
        (wt / "done.txt").write_text("done\n", encoding="utf-8")
        git(wt, "add", "done.txt")
        git(wt, "commit", "-qm", "done")
        git(self.repo, "merge", "-q", "--no-ff", "-m", "merge", "task/done")
        return wt

    def test_dry_run_lists_candidates_and_ignored(self):
        (self.repo / ".gitignore").write_text("*.log\n", encoding="utf-8")
        git(self.repo, "add", ".gitignore")
        git(self.repo, "commit", "-qm", "ignore")
        (self.repo / "debug.log").write_text("x\n", encoding="utf-8")
        wt = self._merged_worktree()
        proc = run(["--cleanup", "--dry-run", "--json"], self.repo)
        self.assertEqual(0, proc.returncode, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["dry_run"])
        self.assertIn(str(wt.resolve()), [row["path"] for row in data["worktrees"]])
        self.assertIn("debug.log", data["ignored"])
        self.assertIn("备份", data["backup_hint"])
        # 零删除：worktree、分支、ignored 文件都还在
        self.assertTrue(wt.exists())
        self.assertEqual(
            0, git(self.repo, "rev-parse", "--verify", "refs/heads/task/done").returncode
        )
        self.assertTrue((self.repo / "debug.log").exists())

    def test_cleanup_without_dry_run_refuses(self):
        wt = self._merged_worktree()
        proc = run(["--cleanup"], self.repo)
        self.assertEqual(2, proc.returncode)
        self.assertIn("dry-run", proc.stdout + proc.stderr)
        self.assertTrue(wt.exists())
        self.assertEqual(
            0, git(self.repo, "rev-parse", "--verify", "refs/heads/task/done").returncode
        )


class DefaultWatchTest(WorktreeWatchBase):
    def test_once_runs(self):
        wt = self.base / "wt"
        git(self.repo, "worktree", "add", "-q", str(wt), "-b", "task/foo")
        proc = run(["--once", "--no-notify"], self.repo)
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertIn("linked worktrees=1", proc.stdout)


if __name__ == "__main__":
    unittest.main()
