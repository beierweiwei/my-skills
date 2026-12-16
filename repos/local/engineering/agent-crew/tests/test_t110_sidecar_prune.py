#!/usr/bin/env python3
"""T110：worktree 登记 sidecar 随 create/cleanup 清理悬空条目。

覆盖：
1. prune_sidecar_entries：只保留仍在 git worktree list 且路径存在的条目；
2. `--cleanup --dry-run` 只报告 would_prune、不写盘（T157 返工 P1-1）；
   `--cleanup --apply` 才落盘清理结果，且不触碰未合入 worktree/分支；
3. dispatch register_worktree（create 登记路径）登记前同样清理。

运行：python3 -m unittest scripts.tests.test_t110_sidecar_prune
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

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))


def load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


ww = load("worktree_watch_t110", "worktree-watch.py")
dispatch_mod = load("dispatch_t110", "dispatch.py")


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args],
        check=True, capture_output=True, text=True,
    )


class SidecarPruneBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.repo = self.base / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "README.md").write_text("x\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "init")
        self.live = self.base / "live-wt"
        git(self.repo, "worktree", "add", "-q", "-b", "feat/live", str(self.live))
        self.missing = self.base / "gone-wt"
        self.side = ww.sidecar_path(self.repo)
        self.side.parent.mkdir(parents=True, exist_ok=True)

    def write_sidecar(self) -> None:
        self.side.write_text(json.dumps({
            "repo_key": ww.repo_key_of(self.repo),
            "worktrees": [
                {"path": str(self.live), "branch": "feat/live"},
                {"path": str(self.missing), "branch": "feat/gone"},
            ],
        }, ensure_ascii=False), encoding="utf-8")

    def entries(self) -> list[dict]:
        return ww.sidecar_entries(json.loads(self.side.read_text(encoding="utf-8")))


class PruneEntriesTest(SidecarPruneBase):
    def test_prune_keeps_mounted_and_removes_missing(self):
        self.write_sidecar()
        data = json.loads(self.side.read_text(encoding="utf-8"))
        removed = ww.prune_sidecar_entries(self.repo, data)
        self.assertEqual([str(self.missing)], removed)
        self.assertEqual([str(self.live)],
                         [item["path"] for item in ww.sidecar_entries(data)])

    def test_cleanup_dry_run_reports_without_writing(self):
        self.write_sidecar()
        before = self.side.read_bytes()
        proc = subprocess.run(
            [*_support.script_argv(SCRIPTS / "worktree-watch.py"),
             "--cleanup", "--dry-run", "--base", "main"],
            cwd=str(self.repo), capture_output=True, text=True, check=False,
        )
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("would prune 悬空 sidecar 条目 1 条", proc.stdout + proc.stderr)
        self.assertEqual(before, self.side.read_bytes(), "dry-run 不得写 sidecar")
        self.assertEqual([str(self.live), str(self.missing)],
                         [item["path"] for item in self.entries()])
        self.assertTrue(self.live.exists(), "dry-run 不得删除真实 worktree")

    def test_cleanup_apply_prunes_sidecar(self):
        self.write_sidecar()
        bin_dir = self.base / "bin"
        bin_dir.mkdir()
        stub = bin_dir / "herdr"
        stub.write_text(
            "#!/usr/bin/env python3\n"
            "import json\n"
            "print(json.dumps({'result': {'workspaces': [], 'panes': [], 'agents': []}}))\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
        env = dict(os.environ)
        env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
        proc = subprocess.run(
            [*_support.script_argv(SCRIPTS / "worktree-watch.py"),
             "--cleanup", "--apply", "--base", "main"],
            cwd=str(self.repo), capture_output=True, text=True, check=False, env=env,
        )
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("已清理悬空 sidecar 条目 1 条", proc.stdout + proc.stderr)
        self.assertFalse(self.live.exists())
        self.assertEqual([], self.entries())

    def test_register_worktree_prunes_before_append(self):
        self.write_sidecar()
        new_entry = {"path": str(self.base / "new-wt"), "branch": "feat/new",
                     "owner": "crew-x"}
        path, warnings = dispatch_mod.register_worktree(self.repo, new_entry)
        self.assertEqual(str(self.side), path, warnings)
        self.assertEqual([], warnings)
        paths = [item["path"] for item in self.entries()]
        self.assertNotIn(str(self.missing), paths)
        self.assertIn(str(self.base / "new-wt"), paths)
        self.assertIn(str(self.live), paths)


if __name__ == "__main__":
    unittest.main()
