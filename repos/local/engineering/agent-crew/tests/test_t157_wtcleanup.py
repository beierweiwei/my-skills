#!/usr/bin/env python3
"""T157：worktree 清理自动化（herdr 工作区感知 + --apply）。

覆盖：
① 空闲工作区 + 已合入 → 关区 + 删树 + 删分支（默认基线 crew-v2）；
② 工作区有 working/blocked agent → 跳过；
③ 未合入 → 保留；
④ 脏 worktree → 保留；
⑤ --dry-run 不产生删除副作用且不写 sidecar；
⑥ --apply 幂等（重复跑无副作用）；
⑦ detached 已合入树允许删除（无分支可删）；
⑧ herdr 读取失败/未安装 → 保守跳过（未安装可显式 --assume-no-herdr）；
⑨ workspace close / worktree remove 失败 → 树与分支保留；
⑩ master/main/backup/* 与当前树/基线树受保护；stale prune 首跑删已合入分支；
⑪ 主 checkout 在 master、base=crew-v2 时，已合入分支按 base 校验后用 -D 删除；
⑫ 仅 checkout_path 绑定候选树可正常处置；pane-cwd 命中一律 unknown 跳过（T159/FB-101）。

herdr 全用 PATH stub；git 现场用临时仓制造。
运行：python3 -m unittest scripts.tests.test_t157_wtcleanup
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
SCRIPT = SCRIPTS / "worktree-watch.py"

HERDR_STUB = '''#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
log = os.environ.get("CREW_TEST_HERDR_LOG")
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(argv, ensure_ascii=False) + "\\n")
if os.environ.get("CREW_TEST_HERDR_FAIL") == "1":
    sys.stderr.write("stub: herdr unavailable\\n")
    sys.exit(1)
state = {}
state_path = os.environ.get("CREW_TEST_HERDR_STATE")
if state_path and os.path.exists(state_path):
    with open(state_path, encoding="utf-8") as fh:
        state = json.load(fh)
if argv[:2] == ["workspace", "list"]:
    print(json.dumps({"result": {"workspaces": state.get("workspaces", [])}}))
elif argv[:2] == ["pane", "list"]:
    print(json.dumps({"result": {"panes": state.get("panes", [])}}))
elif argv[:2] == ["agent", "list"]:
    print(json.dumps({"result": {"agents": state.get("agents", [])}}))
elif argv[:2] == ["workspace", "close"]:
    if os.environ.get("CREW_TEST_HERDR_CLOSE_FAIL") == "1":
        sys.stderr.write("stub: close failed\\n")
        sys.exit(1)
    print(json.dumps({"result": {"type": "workspace_closed"}}))
sys.exit(0)
'''


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args],
        check=check, capture_output=True, text=True,
    )


class T157Base(unittest.TestCase):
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
        git(self.repo, "branch", "crew-v2")

        self.bin = self.base / "bin"
        self.bin.mkdir()
        stub = self.bin / "herdr"
        stub.write_text(HERDR_STUB, encoding="utf-8")
        stub.chmod(0o755)
        self.state_path = self.base / "herdr-state.json"
        self.herdr_log = self.base / "herdr.log"

    # ---------- fixtures ----------

    def _worktree(self, branch: str, merge: bool) -> Path:
        wt = self.base / "wt"
        git(self.repo, "worktree", "add", "-q", "-b", branch, str(wt), "crew-v2")
        (wt / "feat.txt").write_text("feat\n", encoding="utf-8")
        git(wt, "add", "feat.txt")
        git(wt, "commit", "-qm", "feat")
        if merge:
            # 与真实发布一致：清理在基线分支（crew-v2）的树内执行，HEAD 即基线
            git(self.repo, "checkout", "-q", "crew-v2")
            git(self.repo, "merge", "-q", "--no-ff", "-m", f"merge {branch}", branch)
        return wt

    def _state(self, workspace: str | None = "w9", agent_statuses=("idle",),
               path: Path | None = None) -> None:
        state: dict[str, list] = {"workspaces": [], "panes": [], "agents": []}
        if workspace:
            checkout = str(path or (self.base / "wt"))
            state["workspaces"].append({
                "workspace_id": workspace, "agent_status": agent_statuses[0],
                "worktree": {"checkout_path": checkout},
            })
            state["panes"].append({
                "workspace_id": workspace, "cwd": checkout,
                "foreground_cwd": checkout,
            })
            for index, status in enumerate(agent_statuses):
                state["agents"].append({
                    "workspace_id": workspace, "agent_status": status,
                    "pane_id": f"{workspace}:p{index}",
                })
        self.state_path.write_text(json.dumps(state), encoding="utf-8")

    def _write_state(self, workspaces: list[dict], panes: list[dict],
                     agents: list[dict] | None = None) -> None:
        state = {"workspaces": workspaces, "panes": panes,
                 "agents": agents if agents is not None else []}
        self.state_path.write_text(json.dumps(state), encoding="utf-8")

    def env(self, **extra: str) -> dict[str, str]:
        env = dict(os.environ)
        env["PATH"] = str(self.bin) + os.pathsep + env.get("PATH", "")
        env["CREW_TEST_HERDR_STATE"] = str(self.state_path)
        env["CREW_TEST_HERDR_LOG"] = str(self.herdr_log)
        for flag in ("CREW_TEST_HERDR_FAIL", "CREW_TEST_HERDR_CLOSE_FAIL"):
            env.pop(flag, None)
        env.update(extra)
        return env

    def run_ww(self, *args: str, cwd: Path | None = None,
               **env_extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [*_support.script_argv(SCRIPT), *args], cwd=str(cwd or self.repo),
            capture_output=True, text=True, env=self.env(**env_extra),
        )

    def herdr_calls(self) -> list[list[str]]:
        if not self.herdr_log.exists():
            return []
        return [json.loads(line) for line in
                self.herdr_log.read_text(encoding="utf-8").splitlines() if line.strip()]

    def close_calls(self) -> list[list[str]]:
        return [call for call in self.herdr_calls()
                if call[:2] == ["workspace", "close"]]

    def branch_exists(self, branch: str) -> bool:
        return git(self.repo, "rev-parse", "--verify", "--quiet",
                   f"refs/heads/{branch}", check=False).returncode == 0


class ApplyTest(T157Base):
    def test_idle_workspace_closed_tree_and_branch_removed(self):
        wt = self._worktree("slice/t157-x", merge=True)
        self._state()
        proc = self.run_ww("--cleanup", "--apply", "--json")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["apply"])
        self.assertEqual("crew-v2", data["base"])
        row = data["worktrees"][0]
        self.assertEqual("removed", row["result"])
        self.assertEqual("w9", row["workspace"])
        self.assertTrue(row["workspace_closed"])
        self.assertTrue(row["branch_deleted"])
        self.assertFalse(wt.exists())
        self.assertFalse(self.branch_exists("slice/t157-x"))
        self.assertIn(["workspace", "close", "w9"], self.close_calls())

    def _assert_active_agent_skips(self, status: str) -> None:
        wt = self._worktree("slice/t157-x", merge=True)
        self._state(agent_statuses=(status,))
        proc = self.run_ww("--cleanup", "--apply", "--json")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        row = json.loads(proc.stdout)["worktrees"][0]
        self.assertEqual("skipped", row["result"])
        self.assertIn(status, row["skip_reason"])
        self.assertTrue(wt.exists())
        self.assertTrue(self.branch_exists("slice/t157-x"))
        self.assertEqual([], self.close_calls())

    def test_working_agent_skips_workspace(self):
        self._assert_active_agent_skips("working")

    def test_blocked_agent_skips_workspace(self):
        self._assert_active_agent_skips("blocked")

    def test_unknown_agent_skips_workspace(self):
        self._assert_active_agent_skips("unknown")

    def test_unmerged_worktree_kept(self):
        wt = self._worktree("slice/t157-x", merge=False)
        self._state()
        proc = self.run_ww("--cleanup", "--apply", "--base", "crew-v2", "--json")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        row = next(item for item in json.loads(proc.stdout)["worktrees"]
                   if item["branch"] == "slice/t157-x")
        self.assertEqual("skipped", row["result"])
        self.assertIn("未合入", row["skip_reason"])
        self.assertTrue(wt.exists())
        self.assertTrue(self.branch_exists("slice/t157-x"))
        self.assertEqual([], self.close_calls())

    def test_dirty_worktree_kept(self):
        wt = self._worktree("slice/t157-x", merge=True)
        (wt / "feat.txt").write_text("dirty\n", encoding="utf-8")
        self._state()
        proc = self.run_ww("--cleanup", "--apply", "--json")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        row = json.loads(proc.stdout)["worktrees"][0]
        self.assertEqual("skipped", row["result"])
        self.assertIn("未提交", row["skip_reason"])
        self.assertTrue(wt.exists())
        self.assertTrue(self.branch_exists("slice/t157-x"))
        self.assertEqual([], self.close_calls())

    def test_detached_merged_worktree_removed(self):
        wt = self.base / "detached"
        git(self.repo, "worktree", "add", "-q", "--detach", str(wt), "crew-v2")
        self._state(workspace=None)
        proc = self.run_ww("--cleanup", "--apply", "--json")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        row = json.loads(proc.stdout)["worktrees"][0]
        self.assertEqual("(detached)", row["branch"])
        self.assertEqual("removed", row["result"])
        self.assertFalse(row["branch_deleted"])
        self.assertFalse(wt.exists())

    def test_apply_is_idempotent(self):
        wt = self._worktree("slice/t157-x", merge=True)
        self._state()
        first = self.run_ww("--cleanup", "--apply", "--json")
        self.assertEqual(0, first.returncode, first.stdout + first.stderr)
        close_count = len(self.close_calls())
        second = self.run_ww("--cleanup", "--apply", "--json")
        self.assertEqual(0, second.returncode, second.stdout + second.stderr)
        data = json.loads(second.stdout)
        self.assertEqual([], data["worktrees"])
        self.assertEqual(0, data["summary"]["worktrees_removed"])
        self.assertEqual(close_count, len(self.close_calls()))
        self.assertFalse(wt.exists())

    def test_protected_master_and_backup_branches_kept(self):
        wt = self._worktree("slice/t157-x", merge=True)
        git(self.repo, "branch", "main", "crew-v2")
        git(self.repo, "branch", "backup/pre-t157", "crew-v2")
        self._state(workspace=None)
        proc = self.run_ww("--cleanup", "--apply", "--json")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertFalse(wt.exists())
        self.assertFalse(self.branch_exists("slice/t157-x"))
        for branch in ("master", "main", "backup/pre-t157", "crew-v2"):
            self.assertTrue(self.branch_exists(branch), f"受保护分支被删：{branch}")

    def test_locked_worktree_remove_failure_keeps_branch(self):
        wt = self._worktree("slice/t157-x", merge=True)
        git(self.repo, "worktree", "lock", str(wt))
        self._state()
        proc = self.run_ww("--cleanup", "--apply", "--json")
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        row = json.loads(proc.stdout)["worktrees"][0]
        self.assertEqual("skipped", row["result"])
        self.assertIn("locked", row["error"])
        self.assertTrue(wt.exists())
        self.assertTrue(self.branch_exists("slice/t157-x"))

    def test_stale_worktree_prune_deletes_merged_branch_first_run(self):
        wt = self._worktree("slice/stale", merge=True)
        shutil.rmtree(wt)  # 路径消失但 git 仍登记 → stale/prunable
        self._state(workspace=None)
        first = self.run_ww("--cleanup", "--apply", "--json")
        self.assertEqual(0, first.returncode, first.stdout + first.stderr)
        data = json.loads(first.stdout)
        self.assertEqual(1, data["summary"]["worktrees_pruned"])
        self.assertFalse(self.branch_exists("slice/stale"))
        second = self.run_ww("--cleanup", "--apply", "--json")
        self.assertEqual(0, second.returncode, second.stdout + second.stderr)
        self.assertEqual([], json.loads(second.stdout)["worktrees"])

    def test_workspace_close_failure_keeps_worktree(self):
        wt = self._worktree("slice/t157-x", merge=True)
        self._state()
        proc = self.run_ww("--cleanup", "--apply", "--json",
                           CREW_TEST_HERDR_CLOSE_FAIL="1")
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        row = json.loads(proc.stdout)["worktrees"][0]
        self.assertEqual("skipped", row["result"])
        self.assertIn("close", row["error"])
        self.assertTrue(wt.exists())
        self.assertTrue(self.branch_exists("slice/t157-x"))


class PaneCwdFallbackTest(T157Base):
    """T159/FB-101：仅 checkout_path 专属绑定可正常处置；pane-cwd 回退一律 unknown 跳过。"""

    def _workspace(self, checkout: Path | None = None) -> dict:
        workspace = {"workspace_id": "w9", "agent_status": "idle"}
        if checkout is not None:
            workspace["worktree"] = {"checkout_path": str(checkout)}
        return workspace

    def _panes(self, *cwds: Path) -> list[dict]:
        return [{"workspace_id": "w9", "pane_id": f"w9:p{index}",
                 "cwd": str(cwd), "foreground_cwd": str(cwd)}
                for index, cwd in enumerate(cwds)]

    def _assert_skipped_unknown(self, proc: subprocess.CompletedProcess,
                                *expected: str) -> None:
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        row = json.loads(proc.stdout)["worktrees"][0]
        self.assertEqual("skipped", row["result"])
        self.assertIn("非专属工作区", row["skip_reason"])
        for text in expected:
            self.assertIn(text, row["skip_reason"])
        self.assertEqual([], self.close_calls())

    def test_bound_to_candidate_workspace_handled_normally(self):
        wt = self._worktree("slice/t157-x", merge=True)
        self._write_state([self._workspace(wt)], self._panes(wt))
        proc = self.run_ww("--cleanup", "--apply", "--json")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        row = json.loads(proc.stdout)["worktrees"][0]
        self.assertEqual("removed", row["result"])
        self.assertEqual("w9", row["workspace"])
        self.assertIn(["workspace", "close", "w9"], self.close_calls())
        self.assertFalse(wt.exists())

    def test_unbound_workspace_pane_cwd_match_skipped_unknown(self):
        wt = self._worktree("slice/t157-x", merge=True)
        self._write_state([self._workspace()], self._panes(wt))
        proc = self.run_ww("--cleanup", "--apply", "--json")
        self._assert_skipped_unknown(proc, "w9", "w9:p0", f"cwd={wt}", "checkout_path=无")
        self.assertTrue(wt.exists())
        self.assertTrue(self.branch_exists("slice/t157-x"))

    def test_shared_workspace_with_helm_pane_not_closed(self):
        wt = self._worktree("slice/t157-x", merge=True)
        # 舵区形态：绑定主仓、含 helm pane；另一 pane cwd 落在候选树内
        self._write_state([self._workspace(self.repo)], self._panes(self.repo, wt))
        proc = self.run_ww("--cleanup", "--apply", "--json")
        self._assert_skipped_unknown(
            proc, "w9", "w9:p1", f"cwd={wt}", f"checkout_path={self.repo}")
        self.assertTrue(wt.exists())
        self.assertTrue(self.branch_exists("slice/t157-x"))


class ProtectActiveTreesTest(T157Base):
    def test_current_worktree_is_not_deleted(self):
        wt = self._worktree("slice/t157-x", merge=True)
        self._state(workspace=None)
        proc = self.run_ww("--cleanup", "--apply", "--json", cwd=wt)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertEqual([], json.loads(proc.stdout)["worktrees"])
        self.assertTrue(wt.exists())
        self.assertTrue(self.branch_exists("slice/t157-x"))

    def test_base_branch_worktree_is_protected(self):
        wt = self._worktree("slice/t157-x", merge=True)
        git(self.repo, "checkout", "-q", "master")
        base_wt = self.base / "skill-src"
        git(self.repo, "worktree", "add", "-q", str(base_wt), "crew-v2")
        self._state(workspace=None)
        proc = self.run_ww("--cleanup", "--apply", "--json")
        # 判定与删除均按 base=crew-v2：已合入分支可删，基线树本身不受影响
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual([], [row for row in data["worktrees"]
                              if row["branch"] == "crew-v2"])
        self.assertTrue(base_wt.exists())
        self.assertTrue(self.branch_exists("crew-v2"))
        self.assertFalse(wt.exists())
        self.assertFalse(self.branch_exists("slice/t157-x"))


class BaseHeadMismatchTest(T157Base):
    """主 checkout 在 master、base=crew-v2（真实发布布局）：判定与删除都应按 base。"""

    def _merged_into_base_then_back_to_master(self) -> Path:
        wt = self._worktree("slice/t157-x", merge=True)
        git(self.repo, "checkout", "-q", "master")
        return wt

    def test_merged_branch_deleted_first_run_when_head_is_master(self):
        wt = self._merged_into_base_then_back_to_master()
        self._state(workspace=None)
        proc = self.run_ww("--cleanup", "--apply", "--json")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        row = json.loads(proc.stdout)["worktrees"][0]
        self.assertEqual("removed", row["result"])
        self.assertTrue(row["branch_deleted"])
        self.assertFalse(wt.exists())
        self.assertFalse(self.branch_exists("slice/t157-x"))

    def test_unmerged_branch_kept_when_head_is_master(self):
        wt = self._worktree("slice/t157-x", merge=False)
        git(self.repo, "checkout", "-q", "master")
        self._state(workspace=None)
        proc = self.run_ww("--cleanup", "--apply", "--json", "--base", "crew-v2")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        row = json.loads(proc.stdout)["worktrees"][0]
        self.assertEqual("skipped", row["result"])
        self.assertTrue(wt.exists())
        self.assertTrue(self.branch_exists("slice/t157-x"))

    def test_protected_branch_kept_when_head_is_master(self):
        wt = self._worktree("backup/keep", merge=True)
        git(self.repo, "checkout", "-q", "master")
        self._state(workspace=None)
        proc = self.run_ww("--cleanup", "--apply", "--json")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertEqual([], json.loads(proc.stdout)["worktrees"])
        self.assertTrue(wt.exists())
        self.assertTrue(self.branch_exists("backup/keep"))

    def test_merged_branch_without_worktree_deleted_when_head_is_master(self):
        wt = self._merged_into_base_then_back_to_master()
        git(self.repo, "worktree", "remove", str(wt))
        self._state(workspace=None)
        proc = self.run_ww("--cleanup", "--apply", "--json")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual([], data["worktrees"])
        self.assertEqual(1, data["summary"]["branches_deleted"])
        self.assertFalse(self.branch_exists("slice/t157-x"))


class DryRunTest(T157Base):
    def test_dry_run_lists_actions_without_side_effects(self):
        wt = self._worktree("slice/t157-x", merge=True)
        self._state()
        proc = self.run_ww("--cleanup", "--dry-run", "--json")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["dry_run"])
        self.assertEqual("remove", data["worktrees"][0]["action"])
        self.assertEqual("w9", data["worktrees"][0]["workspace"])
        self.assertTrue(wt.exists())
        self.assertTrue(self.branch_exists("slice/t157-x"))
        self.assertEqual([], self.close_calls())

    def test_dry_run_does_not_write_sidecar(self):
        side = self.repo / ".crew/runtime/worktrees.json"
        side.parent.mkdir(parents=True, exist_ok=True)
        side.write_text(json.dumps({
            "repo_key": str((self.repo / ".git").resolve()),
            "worktrees": [{"path": str(self.base / "gone"), "branch": "slice/gone"}],
        }), encoding="utf-8")
        before = side.read_bytes()
        proc = self.run_ww("--cleanup", "--dry-run", "--json")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertEqual(1, json.loads(proc.stdout)["would_prune"])
        self.assertEqual(before, side.read_bytes(), "dry-run 不得写 sidecar")


class HerdrUnavailableTest(T157Base):
    def test_herdr_read_failure_skips_conservatively(self):
        wt = self._worktree("slice/t157-x", merge=True)
        self._state()
        proc = self.run_ww("--cleanup", "--apply", "--json", CREW_TEST_HERDR_FAIL="1")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        row = data["worktrees"][0]
        self.assertEqual("skipped", row["result"])
        self.assertIn("herdr", row["skip_reason"])
        self.assertTrue(any("herdr" in item for item in data["warnings"]))
        self.assertTrue(wt.exists())
        self.assertTrue(self.branch_exists("slice/t157-x"))

    def _run_without_herdr(self, *args: str) -> subprocess.CompletedProcess:
        # PATH 只留 git，模拟 herdr 未安装
        git_dir = Path(subprocess.run(
            ["which", "git"], capture_output=True, text=True, check=True
        ).stdout.strip()).parent
        plain_bin = self.base / "plain-bin"
        plain_bin.mkdir(exist_ok=True)
        (plain_bin / "git").symlink_to(git_dir / "git")
        env = self.env()
        env["PATH"] = str(plain_bin)
        return subprocess.run(
            [*_support.script_argv(SCRIPT), *args],
            cwd=str(self.repo), capture_output=True, text=True, env=env,
        )

    def test_herdr_missing_skips_conservatively(self):
        wt = self._worktree("slice/t157-x", merge=True)
        self._state()
        proc = self._run_without_herdr("--cleanup", "--apply", "--json")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(any("未安装" in item for item in data["warnings"]))
        self.assertTrue(any("--assume-no-herdr" in item for item in data["warnings"]))
        row = data["worktrees"][0]
        self.assertEqual("skipped", row["result"])
        self.assertIn("herdr", row["skip_reason"])
        self.assertTrue(wt.exists())
        self.assertTrue(self.branch_exists("slice/t157-x"))

    def test_assume_no_herdr_allows_removal(self):
        wt = self._worktree("slice/t157-x", merge=True)
        proc = self._run_without_herdr(
            "--cleanup", "--apply", "--json", "--assume-no-herdr")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(any("--assume-no-herdr" in item for item in data["warnings"]))
        self.assertEqual("removed", data["worktrees"][0]["result"])
        self.assertFalse(wt.exists())
        self.assertFalse(self.branch_exists("slice/t157-x"))


if __name__ == "__main__":
    unittest.main()
