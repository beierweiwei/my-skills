#!/usr/bin/env python3
"""T137（P1）：外部 worktree 工位角色源（T249 单份真源语义）。

T249 起不再向工位 runtime 目录同步组合产物：角色唯一真源为项目根
`.crew/agents/<role>.md`（同一仓 worktree 若自带该文件则共用）。start 仍校验
并记录工位 cwd 与项目根差异（same-repo），不再写副本/改 exclude。

验收断言：
1. 工位 cwd ≠ 项目根 → start 成功，不落任何 runtime 目录组合产物；
   agent-log 记 `cwdMismatch=same-repo`、`cwdSync=not-needed`、`result=ok`；
2. `sync_composed_agent` 不再写副本：目标已有角色文件 → in-sync（不重写），
   缺失 → not-needed（路径指向项目根角色源）；
3. 预查询 pane cwd 不可得 → 启动后按 agent list 实际 cwd 校验并记 same-repo。
"""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path

import _support  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_t57_dispatch_claude import DispatchClaudeHarness, dispatch_mod  # noqa: E402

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
elif args[:2] == ["pane", "read"]:
    print("user@host:~$ ")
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
        self.write_role_file("builder")

    def write_role_file(self, role_id: str) -> Path:
        path = self.root / ".crew/agents" / f"{role_id}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = {
            "id": role_id, "extends": f"skill:{role_id}", "managed": False,
            "capabilities": ["read", "write-code", "run-commands"],
            "gates": [], "lifecycle": "keep-until",
            "prompt": f".crew/agents/{role_id}.md",
        }
        path.write_text(
            "---\n"
            f"name: {role_id}\ndescription: project {role_id} overlay\n---\n"
            "<!-- crew-role\n" + json.dumps(descriptor, ensure_ascii=False) + "\n-->\n"
            f"# {role_id.capitalize()}\n## 项目约定\nPROJECT_ONLY_MARKER\n",
            encoding="utf-8",
        )
        return path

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

    def role_source_path(self) -> Path:
        return self.root / ".crew/agents/builder.md"

    def external_role_path(self) -> Path:
        return self.external / ".crew/agents/builder.md"

    def log_rows(self) -> list[dict]:
        path = dispatch_mod.crew_dir(self.root) / "agent-log.jsonl"
        return [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_external_cwd_start_succeeds_without_role_copy(self):
        proc = self.start()
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertTrue(self.role_source_path().is_file())
        self.assertFalse(self.external_role_path().exists(),
                         "T249 不再向工位 cwd 同步/复制角色文件")
        self.assertFalse((self.external / ".claude/agents").exists())
        row = self.log_rows()[-1]
        self.assertEqual("same-repo", row["cwdMismatch"])
        self.assertEqual("not-needed", row["cwdSync"])
        self.assertEqual("ok", row["result"])
        prompts = [call for call in self.herdr_calls()
                   if call[:2] == ["agent", "prompt"]]
        self.assertEqual(1, len(prompts))
        self.assertIn("工单随后续消息投递", prompts[0][3])

    def test_sync_composed_agent_reports_in_sync_and_not_needed(self):
        outcome = dispatch_mod.build_compose(self.root, "builder", "claude")
        info = dispatch_mod.sync_composed_agent(outcome, "claude", self.external)
        self.assertEqual("not-needed", info["status"])
        self.assertEqual(str(self.role_source_path()), info["path"])
        self.assertFalse(self.external_role_path().exists())

        target = self.external_role_path()
        target.parent.mkdir(parents=True)
        target.write_text("station local role\n", encoding="utf-8")
        before = target.stat()
        info = dispatch_mod.sync_composed_agent(outcome, "claude", self.external)
        self.assertEqual("in-sync", info["status"])
        self.assertEqual(str(target), info["path"])
        self.assertEqual(before.st_mtime_ns, target.stat().st_mtime_ns,
                         "已有角色文件时不重写")
        self.assertEqual("station local role\n",
                         target.read_text(encoding="utf-8"))

    def test_pane_cwd_unknown_falls_back_to_post_start_verify(self):
        # 空 pane cwd 模拟 pane list 拿不到目标 pane；启动后用 agent 实际 cwd 校验
        proc = self.run_dispatch_env(
            {"CREW_TEST_PANE_CWD": ""},
            "start", "--role", "builder", "--runtime", "claude",
            "--pane", "wX:p1", "--name", "proj-builder", "--json")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertFalse(self.external_role_path().exists())
        row = self.log_rows()[-1]
        self.assertEqual("same-repo", row["cwdMismatch"])
        self.assertEqual("not-needed", row["cwdSync"])
        self.assertEqual("ok", row["result"])

    def run_dispatch_env(self, overrides: dict[str, str], *args: str):
        if args and args[0] == "start" and "--task-kind" not in args:
            args = (*args, "--task-kind", "feature")  # T237
        env = self.env()
        env.update(overrides)
        return subprocess.run(
            [*_support.script_argv("dispatch.py"), "--root", str(self.root),
             *args],
            capture_output=True, text=True, env=env, cwd=str(self.root),
        )


if __name__ == "__main__":
    unittest.main()
