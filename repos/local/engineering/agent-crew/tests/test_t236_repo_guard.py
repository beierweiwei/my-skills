#!/usr/bin/env python3
"""T236 跨仓工位护栏测试（2.2.106）。

覆盖：
① repo_identity/same_repo：同仓、linked worktree、symlink、非 git unknown；
② start --pane 跨仓 rc=2（CASE 场景：CASE 根 start --pane 指向另一仓工位）；
③ prompt --agent 跨仓 rc=2；flush 入口拒绝且保留队列；
④ reuse 只列同仓，跨仓/缺 cwd 排除并给原因；
⑤ notify broadcast 放行、task 跨仓 rc=2；
⑥ --force-cross-repo 资格/理由/3 次每小时上限；
⑦ doctor runtime.repo_guard 与 preflight repo 列出跨仓工位。

运行：python3 -m unittest discover -s tests -p 'test_t236_repo_guard.py'
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

SKILL_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL_DIR))

from crew_cli.admin import doctor as doctor_mod  # noqa: E402
from crew_cli.core import gitops as crew_gitops  # noqa: E402

_preflight_spec = _support.spec_from_file_location(
    "crew_preflight_t236", SKILL_DIR / "scripts" / "crew-preflight.py")
crew_preflight = importlib.util.module_from_spec(_preflight_spec)
sys.modules["crew_preflight_t236"] = crew_preflight
_preflight_spec.loader.exec_module(crew_preflight)

_spec = _support.spec_from_file_location(
    "dispatch_t236", SKILL_DIR / "scripts" / "dispatch.py")
dispatch_mod = importlib.util.module_from_spec(_spec)
sys.modules["dispatch_t236"] = dispatch_mod
_spec.loader.exec_module(dispatch_mod)


def git_init(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email",
                    "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "t"],
                   check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-q", "--allow-empty",
                    "-m", "init"], check=True)


class RepoGuardTest(unittest.TestCase):
    def setUp(self):
        crew_gitops._REPO_IDENTITY_CACHE.clear()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.root = base / "case"
        self.other = base / "other"
        git_init(self.root)
        git_init(self.other)
        (self.root / ".planning/portfolio").mkdir(parents=True)
        (self.root / ".planning/orchestration.json").write_text(
            json.dumps({
                "projectId": "case", "projectName": "CASE",
                "portfolioDir": ".planning/portfolio",
                "repoGuard": {"mode": "enforce", "unknownRepo": "warn",
                              "forceActors": [], "forceLimitPerHour": 3,
                              "doctor": "warn", "guardAlert": True,
                              "allow": []},
            }, ensure_ascii=False), encoding="utf-8")
        self.msg = base / "msg.md"
        self.msg.write_text("# 工单\n执行内容。\n", encoding="utf-8")
        self.calls: list[list[str]] = []
        self.agents: list[dict] = []
        self.panes: list[dict] = []

    # ---------- herdr stub ----------

    def fake_herdr(self, argv: list[str], timeout=None) -> str:
        self.calls.append(list(argv))
        if argv[:3] == ["herdr", "agent", "list"]:
            return json.dumps({"result": {"agents": self.agents}})
        if argv[:3] == ["herdr", "pane", "list"]:
            return json.dumps({"result": {"panes": self.panes}})
        return json.dumps({"result": {"ok": True}})

    def dispatch_main(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(dispatch_mod, "run_herdr",
                               side_effect=self.fake_herdr), \
                redirect_stdout(out), redirect_stderr(err):
            code = dispatch_mod.main(["--root", str(self.root), *args])
        return code, out.getvalue(), err.getvalue()

    def write_registry(self, entries: dict) -> None:
        path = dispatch_mod.crew_dir(self.root) / "dispatch-agents.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")

    # ---------- ① 仓库身份 ----------

    def test_repo_identity_worktree_symlink_unknown(self):
        worktree = Path(self._tmp.name) / "case-wt"
        subprocess.run(["git", "-C", str(self.root), "worktree", "add", "-q",
                        str(worktree)], check=True)
        self.assertTrue(crew_gitops.same_repo(self.root, worktree))
        self.assertFalse(crew_gitops.same_repo(self.root, self.other))
        link = Path(self._tmp.name) / "case-link"
        os.symlink(self.root, link)
        self.assertTrue(crew_gitops.same_repo(link, worktree))
        outside = Path(self._tmp.name) / "plain"
        outside.mkdir()
        self.assertIsNone(crew_gitops.same_repo(self.root, outside))
        self.assertEqual("unknown",
                         crew_gitops.repo_identity(outside)["status"])

    # ---------- ② start --pane ----------

    def test_start_cross_repo_rejected_case_replay(self):
        # CASE 场景：CASE 根 start --pane 指向另一仓工位（builder-17）→ rc=2。
        # 组合/名称解析用 patch 短路，只验证跨仓门在首报排队/投递之前拒启。
        self.panes = [{"pane_id": "w13:pW", "cwd": str(self.other),
                       "workspace_id": "w13"}]
        with mock.patch.object(dispatch_mod, "_start_compose_and_role_check",
                               return_value=(None, "qoder", None)), \
                mock.patch.object(dispatch_mod, "_start_resolve_target",
                                  return_value=("bypassPermissions", "default",
                                                "builder-17")):
            code, _out, err = self.dispatch_main(
                "start", "--role", "builder", "--pane", "w13:pW",
                "--task-kind", "feature")
        self.assertEqual(2, code, err)
        self.assertIn("跨仓护栏", err)
        self.assertIn("tab create", err)

    def test_start_same_repo_worktree_and_unknown_allowed(self):
        worktree = Path(self._tmp.name) / "case-wt2"
        subprocess.run(["git", "-C", str(self.root), "worktree", "add", "-q",
                        str(worktree)], check=True)
        self.panes = [{"pane_id": "w1:p1", "cwd": str(worktree),
                       "workspace_id": "w1"}]
        args = dispatch_mod.build_parser().parse_args(
            ["--root", str(self.root), "start", "--role", "builder",
             "--pane", "w1:p1"])
        with mock.patch.object(dispatch_mod, "run_herdr",
                               side_effect=self.fake_herdr):
            info = dispatch_mod._repo_guard_start(args, self.root)
        self.assertEqual("ok", info["status"])
        # 缺 cwd → unknown 告警放行
        self.panes = [{"pane_id": "w1:p2", "workspace_id": "w1"}]
        args = dispatch_mod.build_parser().parse_args(
            ["--root", str(self.root), "start", "--role", "builder",
             "--pane", "w1:p2"])
        with mock.patch.object(dispatch_mod, "run_herdr",
                               side_effect=self.fake_herdr):
            info = dispatch_mod._repo_guard_start(args, self.root)
        self.assertEqual("unknown", info["status"])

    # ---------- ③ prompt ----------

    def test_prompt_cross_repo_rejected(self):
        self.write_registry({"builder-17": {"role": "builder",
                                            "runtime": "claude",
                                            "pane": "w13:pW"}})
        self.agents = [{"name": "builder-17", "cwd": str(self.other),
                        "pane_id": "w13:pW", "agent_status": "idle"}]
        code, _out, err = self.dispatch_main(
            "prompt", "--agent", "builder-17",
            "--message-file", str(self.msg), "--task", "T-CASE")
        self.assertEqual(2, code, err)
        self.assertIn("跨仓护栏", err)
        self.assertIn("notify", err)

    def test_prompt_flush_cross_repo_keeps_queue(self):
        path = dispatch_mod.prompt_queue_path(self.root, "builder-17")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"messages": [{
            "ts": "2026-12-14T00:00:00Z", "message": "旧消息",
            "task": "T-CASE", "receipt_required": False,
        }]}), encoding="utf-8")
        self.write_registry({"builder-17": {"role": "builder",
                                            "runtime": "claude"}})
        self.agents = [{"name": "builder-17", "cwd": str(self.other),
                        "pane_id": "w13:pW", "agent_status": "idle"}]
        code, _out, err = self.dispatch_main(
            "prompt", "--agent", "builder-17", "--flush")
        self.assertEqual(2, code, err)
        self.assertTrue(path.is_file(), "跨仓 flush 必须保留排队消息")

    # ---------- ④ reuse ----------

    def test_reuse_filters_cross_repo_and_missing_cwd(self):
        self.write_registry({
            "builder-cross": {"role": "builder", "runtime": "claude"},
            "builder-nocwd": {"role": "builder", "runtime": "claude"},
        })
        self.agents = [
            {"name": "builder-cross", "cwd": str(self.other),
             "agent_status": "idle", "pane_id": "p1"},
            {"name": "builder-nocwd", "agent_status": "idle", "pane_id": "p2"},
        ]
        with mock.patch.object(dispatch_mod, "run_herdr",
                               side_effect=self.fake_herdr):
            data = dispatch_mod._reuse_candidates(self.root, "T-CASE", "builder")
        reasons = {item["agent"]: item["reason"] for item in data["excluded"]}
        self.assertIn("builder-cross", reasons)
        self.assertIn("跨仓", reasons["builder-cross"])
        self.assertIn("builder-nocwd", reasons)
        self.assertIn("缺 cwd", reasons["builder-nocwd"])

    # ---------- ⑤ notify ----------

    def test_notify_broadcast_allowed_task_blocked(self):
        args = dispatch_mod.build_parser().parse_args(
            ["--root", str(self.root), "notify", "--agent", "ext",
             "--message-file", str(self.msg), "--kind", "broadcast"])
        entry = {"name": "ext", "cwd": str(self.other)}
        self.assertIsNone(dispatch_mod._repo_guard_notify(
            args, self.root, "ext", entry, "broadcast"))
        with self.assertRaises(dispatch_mod.DispatchError) as ctx:
            dispatch_mod._repo_guard_notify(
                args, self.root, "ext", entry, "task")
        self.assertEqual(2, ctx.exception.code)

    def test_notify_task_cross_repo_cli_rejected(self):
        self.agents = [{"name": "ext", "cwd": str(self.other),
                        "pane_id": "p9", "agent_status": "idle"}]
        code, _out, err = self.dispatch_main(
            "notify", "--agent", "ext", "--kind", "task", "--task", "T-CASE",
            "--message-file", str(self.msg))
        self.assertEqual(2, code, err)
        self.assertIn("跨仓护栏", err)

    # ---------- ⑥ override ----------

    def test_force_cross_repo_requires_actor_and_reason_and_rate_limit(self):
        args = dispatch_mod.build_parser().parse_args(
            ["--root", str(self.root), "prompt", "--agent", "builder-17",
             "--message-file", str(self.msg), "--force-cross-repo",
             "--reason", "短期过渡，已核对目标仓与任务边界"])
        # worker 无权
        with mock.patch.dict(os.environ, {"CREW_AGENT_NAME": "crew-builder-9"}):
            with self.assertRaises(dispatch_mod.DispatchError) as ctx:
                dispatch_mod._repo_guard_decision(
                    self.root, args, action="prompt", target="builder-17",
                    target_cwd=str(self.other))
            self.assertIn("force-actor", str(ctx.exception))
        # 理由过短
        short = dispatch_mod.build_parser().parse_args(
            ["--root", str(self.root), "prompt", "--agent", "builder-17",
             "--message-file", str(self.msg), "--force-cross-repo",
             "--reason", "短"])
        with mock.patch.dict(os.environ, {"CREW_AGENT_NAME": "crew-helm"}):
            with self.assertRaises(dispatch_mod.DispatchError) as ctx:
                dispatch_mod._repo_guard_decision(
                    self.root, short, action="prompt", target="builder-17",
                    target_cwd=str(self.other))
            self.assertIn("force-reason", str(ctx.exception))
        # helm 3 次/小时；第 4 次拒绝
        with mock.patch.dict(os.environ, {"CREW_AGENT_NAME": "crew-helm"}):
            for _ in range(3):
                info = dispatch_mod._repo_guard_decision(
                    self.root, args, action="prompt", target="builder-17",
                    target_cwd=str(self.other))
                self.assertEqual("override", info["status"])
            with self.assertRaises(dispatch_mod.DispatchError) as ctx:
                dispatch_mod._repo_guard_decision(
                    self.root, args, action="prompt", target="builder-17",
                    target_cwd=str(self.other))
            self.assertIn("force-rate", str(ctx.exception))
        log = (dispatch_mod.crew_dir(self.root) / "agent-log.jsonl").read_text(
            encoding="utf-8")
        self.assertIn("repoGuardOverride", log)

    # ---------- ⑦ doctor / preflight ----------

    def test_doctor_lists_cross_repo_agent(self):
        self.write_registry({"builder-17": {"role": "builder",
                                            "runtime": "claude",
                                            "pane": "w13:pW"}})
        agents = [{"name": "builder-17", "cwd": str(self.other),
                   "pane_id": "w13:pW"}]
        instance = doctor_mod.Doctor(self.root, "full", False)
        with mock.patch.object(doctor_mod.herdr_cli, "agents",
                               return_value=agents):
            result = instance.check_runtime_repo_guard()
        self.assertEqual("warn", result.status)
        self.assertIn("builder-17", result.detail)

    def test_preflight_lists_cross_repo_agent(self):
        self.write_registry({"builder-17": {"role": "builder",
                                            "runtime": "claude"}})
        agents = [{"name": "builder-17", "cwd": str(self.other),
                   "pane_id": "w13:pW"}]
        with mock.patch.object(crew_preflight, "_herdr_agents",
                               return_value=agents):
            item = crew_preflight.check_repo(self.root)
        self.assertFalse(item["ok"])
        self.assertIn("跨仓", item["value"])
        self.assertIn("builder-17", item["detail"])


if __name__ == "__main__":
    unittest.main()
