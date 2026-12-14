#!/usr/bin/env python3
"""T137（P1）：外部 worktree 工位缺角色文件——start 按工位 cwd 同步组合产物。

背景（2026-11-30 实证）：start 记 `result=cwdMismatch`（t123/t133/t135-gate
三例）；组合产物只写项目根 `.claude/agents/`，工位 cwd 在外部 worktree 无该
目录，`--agent crew-<role>` 与首动作读取按相对路径失效，工位只能自行补读。

验收断言：
1. 工位 cwd ≠ 项目根 → 组合角色产物同步到 cwd 的 `.claude/agents/`，内容与
   项目根一致，agent-log 记 `cwdMismatch=synced` 且 `result=ok`；
2. 同步幂等：内容一致时不重写（status=in-sync，mtime 不变）；
3. 写失败 → start 拒启（rc=1），不启动 agent、不给首注入，stderr 给 rerun 指引；
4. 预查询 pane cwd 不可得 → 启动后按 agent list 实际 cwd 兜底同步。
"""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_t57_dispatch_claude import (  # noqa: E402
    DispatchClaudeHarness, dispatch_mod)

HERDR_STUB = """#!/usr/bin/env python3
import json, os, sys
with open(os.environ["CREW_TEST_HERDR_LOG"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\\n")
args = sys.argv[1:]
pane_cwd = os.environ.get("CREW_TEST_PANE_CWD", "")
agent_cwd = os.environ.get("CREW_TEST_AGENT_CWD", "")
agent_name = os.environ.get("CREW_TEST_AGENT_NAME", "")
marker = os.environ.get("CREW_TEST_AGENT_MARKER", "")
if args[:2] == ["pane", "list"]:
    panes = [] if not pane_cwd else [
        {"pane_id": "wX:p1", "tab_id": "wX:t1", "cwd": pane_cwd}]
    print(json.dumps({"result": {"panes": panes}}))
elif args[:2] == ["agent", "list"]:
    agents = []
    if marker and os.path.exists(marker):
        agents = [{"name": agent_name, "cwd": agent_cwd,
                   "pane_id": "wX:p1", "tab_id": "wX:t1",
                   "agent_status": "idle"}]
    print(json.dumps({"result": {"agents": agents}}))
elif args[:2] == ["agent", "start"]:
    if marker:
        open(marker, "w", encoding="utf-8").close()
    print(json.dumps({"result": {"ok": True}}))
else:
    print(json.dumps({"result": {"ok": True}}))
"""


class WorktreeRoleSyncTest(DispatchClaudeHarness):
    def setUp(self):
        super().setUp()
        # T236：外部工位必须是「同仓 linked worktree」才允许启动（跨仓由
        # 跨仓护栏 rc=2 拒绝）；这里按同仓 worktree 构造，保留 T137 同步语义。
        self.external = Path(self._tmp.name) / "external"
        subprocess.run(
            ["git", "-C", str(self.root), "-c", "user.email=t@t",
             "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "init"],
            check=True)
        subprocess.run(
            ["git", "-C", str(self.root), "worktree", "add", "-q",
             str(self.external)], check=True)
        self.marker = Path(self._tmp.name) / "agent-started"
        stub = self.bin / "herdr"
        stub.write_text(HERDR_STUB, encoding="utf-8")
        stub.chmod(0o755)
        self.write_role("claude", "builder")
        self.write_composed("claude", "builder")

    def env(self) -> dict[str, str]:
        env = super().env()
        env.update({
            "CREW_TEST_PANE_CWD": str(self.external),
            "CREW_TEST_AGENT_CWD": str(self.external),
            "CREW_TEST_AGENT_NAME": "proj-builder",
            "CREW_TEST_AGENT_MARKER": str(self.marker),
        })
        return env

    def start(self):
        return self.run_dispatch(
            "start", "--role", "builder", "--runtime", "claude",
            "--pane", "wX:p1", "--name", "proj-builder", "--json")

    def synced_path(self) -> Path:
        return self.external / ".claude/agents/crew-builder.md"

    def log_rows(self) -> list[dict]:
        path = dispatch_mod.crew_dir(self.root) / "agent-log.jsonl"
        return [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_external_cwd_syncs_role_file_and_logs_synced(self):
        proc = self.start()
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertTrue(self.synced_path().is_file(), "角色产物必须落到工位 cwd")
        source = self.root / ".claude/agents/crew-builder.md"
        self.assertEqual(source.read_text(encoding="utf-8"),
                         self.synced_path().read_text(encoding="utf-8"))
        ignored = subprocess.run(
            ["git", "-C", str(self.external), "check-ignore", "-q",
             ".claude/agents/crew-builder.md"], check=False)
        self.assertEqual(0, ignored.returncode,
                         "同步副本须被工位仓本地 exclude 忽略，避免污染 stage")
        row = self.log_rows()[-1]
        # T236：同仓 linked worktree 标 same-repo（与跨仓事故区分），同步语义不变。
        self.assertEqual("same-repo", row["cwdMismatch"])
        self.assertEqual("synced", row["cwdSync"])
        self.assertEqual("ok", row["result"])
        prompts = [call for call in self.herdr_calls()
                   if call[:2] == ["agent", "prompt"]]
        self.assertEqual(1, len(prompts))
        self.assertIn("以工单与已注入内容为入口", prompts[0][3])

    def test_sync_is_idempotent(self):
        proc = self.start()
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        before = self.synced_path().stat()
        outcome = dispatch_mod.build_compose(self.root, "builder", "claude")
        info = dispatch_mod.sync_composed_agent(outcome, "claude", self.external)
        self.assertEqual("in-sync", info["status"])
        after = self.synced_path().stat()
        self.assertEqual(before.st_mtime_ns, after.st_mtime_ns,
                         "内容一致时不得重写角色文件")

    def test_tracked_role_file_skips_exclude_with_warning(self):
        """T137 残余：已跟踪文件不受 info/exclude 影响，跳过写入并告警。"""
        target = self.synced_path()
        target.parent.mkdir(parents=True)
        target.write_text("tracked by station\n", encoding="utf-8")
        git = ["git", "-C", str(self.external), "-c", "user.email=t@t",
               "-c", "user.name=t"]
        subprocess.run([*git, "add", ".claude/agents/crew-builder.md"], check=True)
        subprocess.run([*git, "commit", "-qm", "track role file"], check=True)
        outcome = dispatch_mod.build_compose(self.root, "builder", "claude")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            info = dispatch_mod.sync_composed_agent(
                outcome, "claude", self.external)
        self.assertEqual("synced", info["status"])
        self.assertIn("已被工位仓跟踪", err.getvalue(),
                      "已跟踪文件必须显式告警，不得静默写 exclude")
        exclude = self.external / ".git/info/exclude"
        text = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
        self.assertNotIn(".claude/agents/crew-*.md", text,
                         "已跟踪文件不得再写 exclude（写了也不生效）")

    def test_write_failure_refuses_start(self):
        blocker = self.external / ".claude"
        blocker.write_text("not a directory\n", encoding="utf-8")
        proc = self.start()
        self.assertEqual(1, proc.returncode)
        self.assertIn("角色文件同步到工位 cwd 失败", proc.stderr)
        self.assertIn("close", proc.stderr)
        calls = self.herdr_calls()
        self.assertEqual([], [call for call in calls
                              if call[:2] in (["agent", "start"],
                                              ["agent", "prompt"])])
        self.assertFalse(self.marker.exists(), "拒启时不得启动 agent")

    def test_pane_cwd_unknown_falls_back_to_post_start_sync(self):
        # 空 pane cwd 模拟 pane list 拿不到目标 pane；启动后用 agent 实际 cwd 兜底
        proc = self.run_dispatch_env(
            {"CREW_TEST_PANE_CWD": ""},
            "start", "--role", "builder", "--runtime", "claude",
            "--pane", "wX:p1", "--name", "proj-builder", "--json")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertTrue(self.synced_path().is_file(),
                        "启动后按 agent list cwd 兜底同步角色产物")
        row = self.log_rows()[-1]
        self.assertEqual("same-repo", row["cwdMismatch"])
        self.assertEqual("ok", row["result"])

    def run_dispatch_env(self, overrides: dict[str, str], *args: str):
        if args and args[0] == "start" and "--task-kind" not in args:
            args = (*args, "--task-kind", "feature")  # T237
        env = self.env()
        env.update(overrides)
        return subprocess.run(
            [sys.executable, str(dispatch_mod.__file__), "--root", str(self.root),
             *args],
            capture_output=True, text=True, env=env, cwd=str(self.root),
        )


if __name__ == "__main__":
    unittest.main()
