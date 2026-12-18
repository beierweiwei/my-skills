#!/usr/bin/env python3
"""T237 同类单工位护栏测试（2.2.107）。

覆盖：
① task_kind 协议/CLI：create --task-kind、缺失 rc=2、kind 补录、list/show 展示；
② start 同类硬门：cleanup 已有 active → rc=2 给 reuse/prompt；不同 kind 放行；
③ 未声明 task_kind → rc=2（helm 启动豁免）；
④ 容量 ≥ warn 时 simple kind 新建一律先复用；
⑤ --force --reason 资格/理由/3 次每小时与 agent-log 留痕；warn 模式只告警；
⑥ reuse --task-kind 只列同 kind；
⑦ doctor runtime.task_class / preflight taskclass / crew-lint --runtime 清单；
⑧ lint 类别：同 flow 同类多工位、轮次新开、清理独立根、相似重复根、待补录。

运行：python3 -m unittest discover -s tests -p 'test_t237_task_class_guard.py'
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
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

SKILL_DIR = Path(__file__).resolve().parent.parent
SCRIPTS = SKILL_DIR / "scripts"
sys.path.insert(0, str(SCRIPTS))

import _support  # noqa: E402

crew_protocol = _support.compat_module("crew_protocol.py")
from crew_cli.admin import doctor as doctor_mod  # noqa: E402
from crew_cli.core import taskclass as crew_taskclass  # noqa: E402

_preflight_spec = _support.spec_from_file_location(
    "crew_preflight_t237", SCRIPTS / "crew-preflight.py")
crew_preflight = importlib.util.module_from_spec(_preflight_spec)
sys.modules["crew_preflight_t237"] = crew_preflight
_preflight_spec.loader.exec_module(crew_preflight)

_spec = _support.spec_from_file_location(
    "dispatch_t237", SCRIPTS / "dispatch.py")
dispatch_mod = importlib.util.module_from_spec(_spec)
sys.modules["dispatch_t237"] = dispatch_mod
_spec.loader.exec_module(dispatch_mod)

TASK = SCRIPTS / "crew-task.py"
LINT = SCRIPTS / "crew-lint.py"


def git_init(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email",
                    "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "t"],
                   check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-q", "--allow-empty",
                    "-m", "init"], check=True)


class TaskClassBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "case"
        git_init(self.root)
        (self.root / ".planning").mkdir(parents=True)
        self.write_config()
        self.msg = Path(self._tmp.name) / "msg.md"
        self.msg.write_text("# 工单\n清理旧栈。\n", encoding="utf-8")

    def write_config(self, **overrides) -> None:
        section = {
            "mode": "enforce", "requireTaskKind": True,
            "simpleKinds": ["cleanup", "ops", "docs"],
            "kinds": ["cleanup", "ops", "docs", "feature", "bugfix",
                      "investigation", "review"],
            "warnKeywords": ["清理", "cleanup"], "forceActors": [],
            "forceLimitPerHour": 3, "doctor": "warn", "guardAlert": True,
            "allowParallel": [],
        }
        section.update(overrides)
        (self.root / ".planning/orchestration.json").write_text(
            json.dumps({"projectId": "case", "taskClassGuard": section},
                       ensure_ascii=False), encoding="utf-8")

    def crew_task(self, *args, check=True) -> subprocess.CompletedProcess:
        return subprocess.run(
            [*_support.script_argv(TASK), "--root", str(self.root), *args],
            capture_output=True, text=True, check=check)

    def make_task(self, ident: str, kind: str, owner: str,
                  title: str = "", running: bool = True) -> None:
        argv = ["create", ident, "--title", title, "--owner", owner]
        if kind:
            argv += ["--task-kind", kind]
        self.crew_task(*argv)
        if running:
            self.crew_task("start", ident, "--owner", owner)

    def registry_path(self) -> Path:
        path = dispatch_mod.crew_dir(self.root) / "dispatch-agents.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def write_registry(self, entries: dict) -> None:
        self.registry_path().write_text(
            json.dumps(entries, ensure_ascii=False), encoding="utf-8")

    def start_args(self, **kw):
        argv = ["--root", str(self.root), "start", "--role",
                kw.get("role", "builder"), "--pane", "w1:p1"]
        if kw.get("task"):
            argv += ["--task", kw["task"]]
        if kw.get("task_kind"):
            argv += ["--task-kind", kw["task_kind"]]
        if kw.get("force"):
            argv += ["--force", "--reason",
                     kw.get("reason", "合法并行，已核对目标与任务边界")]
        if kw.get("message_file"):
            argv += ["--message-file", str(kw["message_file"])]
        args = dispatch_mod.build_parser().parse_args(argv)
        if "capacity_before" in kw:
            args._capacity_before = kw["capacity_before"]
            args._capacity_warn = kw.get("capacity_warn", 7)
        return args

    def run_guard(self, **kw) -> tuple[object, str]:
        args = self.start_args(**kw)
        err = io.StringIO()
        with redirect_stderr(err):
            dispatch_mod._start_task_class_guard(args, self.root, {})
        return args, err.getvalue()


class TaskKindProtocolTest(TaskClassBase):
    def test_create_with_kind_and_show(self):
        self.make_task("T1", "cleanup", "s1", "清理旧栈", running=False)
        payload = json.loads(self.crew_task("show", "T1", "--json").stdout)
        self.assertEqual("cleanup", payload["task_kind"])
        text = self.crew_task("list").stdout
        self.assertIn("cleanup", text)

    def test_missing_kind_rc2(self):
        proc = self.crew_task("create", "T1", check=False)
        self.assertEqual(2, proc.returncode)
        self.assertIn("task_kind", proc.stderr)

    def test_invalid_kind_rc2(self):
        proc = self.crew_task("create", "T1", "--task-kind", "whatever",
                              check=False)
        self.assertEqual(2, proc.returncode)
        self.assertIn("task_kind 非法", proc.stderr)

    def test_backfill_kind_command(self):
        self.crew_task("create", "T1", "--task-kind", "feature")
        self.crew_task("kind", "T1", "ops")
        rec = crew_protocol.derive_state(crew_protocol.read_events(
            crew_protocol.crew_root(self.root)))["tasks"]["T1"]
        self.assertEqual("ops", rec["task_kind"])


class StartGuardTest(TaskClassBase):
    def test_same_class_blocks_with_reuse_commands(self):
        self.make_task("T1", "cleanup", "builder-a", "清理旧栈")
        with self.assertRaises(dispatch_mod.DispatchError) as ctx:
            self.run_guard(task_kind="cleanup", task="T2")
        self.assertEqual(2, ctx.exception.code)
        message = str(ctx.exception)
        self.assertIn("reuse --task", message)
        self.assertIn("--task-kind cleanup", message)
        self.assertIn("prompt --agent builder-a", message)

    def test_different_kind_allowed(self):
        self.make_task("T1", "docs", "builder-a", "文档清扫")
        self.run_guard(task_kind="feature", task="T2")
        self.run_guard(task_kind="ops", task="T2")

    def test_missing_kind_blocks_but_helm_exempt(self):
        with self.assertRaises(dispatch_mod.DispatchError) as ctx:
            self.run_guard(task="T2")
        self.assertEqual(2, ctx.exception.code)
        self.assertIn("事项类别", str(ctx.exception))
        self.assertIn("helm 启动豁免", str(ctx.exception))
        self.run_guard(role="helm", task="T2")

    def test_capacity_warn_blocks_simple_without_same_class(self):
        with self.assertRaises(dispatch_mod.DispatchError) as ctx:
            self.run_guard(task_kind="cleanup", capacity_before=7)
        self.assertIn("容量告警", str(ctx.exception))
        self.run_guard(task_kind="feature", capacity_before=7)

    def test_force_requires_actor_reason_and_rate_limit(self):
        self.make_task("T1", "cleanup", "builder-a", "清理旧栈")
        with mock.patch.dict(os.environ, {"CREW_AGENT_NAME": "crew-builder-9"}):
            with self.assertRaises(dispatch_mod.DispatchError) as ctx:
                self.run_guard(task_kind="cleanup", task="T2", force=True,
                               reason="合法并行，已核对目标与任务边界")
            self.assertIn("force-actor", str(ctx.exception))
        with mock.patch.dict(os.environ, {"CREW_AGENT_NAME": "crew-helm"}):
            with self.assertRaises(dispatch_mod.DispatchError) as ctx:
                self.run_guard(task_kind="cleanup", task="T2", force=True,
                               reason="短")
            self.assertIn("force-reason", str(ctx.exception))
        with mock.patch.dict(os.environ, {"CREW_AGENT_NAME": "crew-helm"}):
            args, _err = self.run_guard(
                task_kind="cleanup", task="T2", force=True,
                reason="合法并行，已核对目标与任务边界")
        self.assertEqual("cleanup", args._task_class_override["taskKind"])
        for _ in range(3):
            dispatch_mod.append_log(self.root, {
                "ts": dispatch_mod.utc_now(), "action": "start",
                "agent": "x", "taskClassGuard": "override",
                "taskClassOverride": {
                    "sender": "crew-helm", "taskKind": "cleanup",
                    "existing": [], "reason": "合法并行理由充分"},
            })
        with mock.patch.dict(os.environ, {"CREW_AGENT_NAME": "crew-helm"}):
            with self.assertRaises(dispatch_mod.DispatchError) as ctx:
                self.run_guard(task_kind="cleanup", task="T2", force=True,
                               reason="合法并行，已核对目标与任务边界")
            self.assertIn("force-rate", str(ctx.exception))

    def test_keyword_only_warns_for_non_simple_kind(self):
        _args, err = self.run_guard(task_kind="feature", task="T1",
                                    message_file=self.msg)
        self.assertIn("关键词", err)
        self.assertIn("清理", err)

    def test_warn_mode_allows_and_marks(self):
        self.write_config(mode="warn")
        self.make_task("T1", "cleanup", "builder-a", "清理旧栈")
        args, err = self.run_guard(task_kind="cleanup", task="T2")
        self.assertIn("同类单工位护栏", err)
        self.assertTrue(args._task_class_warn)

    def test_allow_parallel_config(self):
        self.write_config(allowParallel=[{
            "taskKind": "cleanup", "scope": "模块A/B", "reason": "Captain 批",
            "expiresAt": "2099-01-01T00:00:00Z"}])
        self.make_task("T1", "cleanup", "builder-a", "清理旧栈")
        self.run_guard(task_kind="cleanup", task="T2")

    def test_allow_parallel_missing_expires_rejected(self):
        self.write_config(allowParallel=[{
            "taskKind": "cleanup", "scope": "模块A/B", "reason": "Captain 批"}])
        self.make_task("T1", "cleanup", "builder-a", "清理旧栈")
        with self.assertRaises(dispatch_mod.DispatchError) as ctx:
            self.run_guard(task_kind="cleanup", task="T2")
        self.assertIn("同类单工位", str(ctx.exception))

    def test_allow_parallel_expired_rejected(self):
        self.write_config(allowParallel=[{
            "taskKind": "cleanup", "expiresAt": "2020-01-01T00:00:00Z"}])
        self.make_task("T1", "cleanup", "builder-a", "清理旧栈")
        with self.assertRaises(dispatch_mod.DispatchError) as ctx:
            self.run_guard(task_kind="cleanup", task="T2")
        self.assertIn("同类单工位", str(ctx.exception))

    def test_allow_parallel_invalid_expires_rejected(self):
        cfg = {"allowParallel": [{
            "taskKind": "cleanup", "expiresAt": "not-a-date"}]}
        err = io.StringIO()
        with redirect_stderr(err):
            allowed = dispatch_mod._task_class_allow_parallel(cfg, "cleanup")
        self.assertFalse(allowed)
        self.assertIn("expiresAt", err.getvalue())

    def test_start_warns_idle_same_role_station(self):
        self.write_registry({"reviewer-a": {"role": "reviewer"}})
        args = self.start_args(role="reviewer", task="T9")
        args._live_agents = [{
            "name": "reviewer-a", "agent_status": "idle",
            "cwd": str(self.root)}]
        err = io.StringIO()
        with redirect_stderr(err):
            dispatch_mod._start_station_reuse_warn(args, self.root)
        self.assertIn("同仓已有 idle 同角色工位", err.getvalue())
        self.assertIn("reuse --role reviewer", err.getvalue())

    def test_start_reuse_warn_skips_cross_repo(self):
        self.write_registry({"reviewer-a": {"role": "reviewer"}})
        args = self.start_args(role="reviewer", task="T9")
        args._live_agents = [{
            "name": "reviewer-a", "agent_status": "idle",
            "cwd": "/tmp/other-repo"}]
        err = io.StringIO()
        with redirect_stderr(err):
            dispatch_mod._start_station_reuse_warn(args, self.root)
        self.assertEqual("", err.getvalue())


class ReuseAndInspectionTest(TaskClassBase):
    def test_reuse_filters_by_task_kind(self):
        self.make_task("T1", "cleanup", "builder-a", "清理旧栈")
        self.make_task("T2", "docs", "builder-b", "文档清扫")
        self.write_registry({
            "builder-a": {"role": "builder", "runtime": "claude",
                          "task": "T1", "taskKind": "cleanup"},
            "builder-b": {"role": "builder", "runtime": "claude",
                          "task": "T2", "taskKind": "docs"},
            "builder-old": {"role": "builder", "runtime": "claude"},
        })
        inbox = dispatch_mod.crew_dir(self.root) / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        for name in ("builder-a", "builder-b", "builder-old"):
            (inbox / f"{name}.json").write_text(json.dumps({
                "from": name, "status": "done", "task": "T9",
                "ts": "2026-12-14T00:00:00Z"}), encoding="utf-8")
        agents = [
            {"name": "builder-a", "cwd": str(self.root),
             "agent_status": "idle", "pane_id": "p1"},
            {"name": "builder-b", "cwd": str(self.root),
             "agent_status": "idle", "pane_id": "p2"},
            {"name": "builder-old", "cwd": str(self.root),
             "agent_status": "idle", "pane_id": "p3"},
        ]
        with mock.patch.object(dispatch_mod, "herdr_agents",
                               return_value=agents):
            data = dispatch_mod._reuse_candidates(
                self.root, "T9", "builder", "cleanup")
        self.assertEqual(["builder-a"],
                         [item["agent"] for item in data["candidates"]])
        reasons = {item["agent"]: item["reason"] for item in data["excluded"]}
        self.assertIn("docs", reasons["builder-b"])
        self.assertIn("未知", reasons["builder-old"])

    def test_doctor_and_preflight_list_structure(self):
        self.make_task("T1", "cleanup", "builder-a", "清理旧栈")
        self.make_task("T2", "cleanup", "builder-b", "清理旧栈")
        self.write_registry({"legacy": {"role": "builder", "runtime": "claude"}})
        with mock.patch.object(doctor_mod.herdr_cli, "agents",
                               return_value=[{"name": "legacy"}]):
            result = doctor_mod.Doctor(self.root, "full", False)\
                .check_runtime_task_class()
        self.assertEqual("warn", result.status)
        self.assertIn("同类多工位", result.detail)
        self.assertIn("legacy", result.detail)
        with mock.patch.object(crew_preflight, "_herdr_agents",
                               return_value=[{"name": "legacy"}]):
            item = crew_preflight.check_taskclass(self.root)
        self.assertFalse(item["ok"])
        self.assertIn("同类多工位", item["value"])

    def test_lint_flags_same_role_stations_in_flow(self):
        self.write_registry({
            "rev-a": {"role": "reviewer", "task": "flow:rel/review-r1",
                      "taskKind": "review"},
            "rev-b": {"role": "reviewer", "task": "flow:rel/review-r2",
                      "taskKind": "review"},
            "rev-other": {"role": "reviewer", "task": "flow:other/review-r1",
                          "taskKind": "review"},
        })
        findings = crew_taskclass.lint_work_items(
            self.root, live_names={"rev-a", "rev-b", "rev-other"})
        self.assertEqual(1, len(findings["station_reuse"]))
        item = findings["station_reuse"][0]
        self.assertEqual("rel", item["flow"])
        self.assertEqual("reviewer", item["role"])
        self.assertIn("同角色多工位 1", crew_taskclass.summary(findings))
        self.assertTrue(any("同 flow 同角色" in line
                            for line in crew_taskclass.lint_lines(findings)))

    def test_lint_categories_and_crew_lint_runtime(self):
        self.make_task("T1", "cleanup", "builder-a", "清理旧栈")
        self.make_task("T2", "cleanup", "builder-b", "清理旧栈")
        self.make_task("T3", "review", "builder-a", "评审登录模块 R1")
        self.make_task("T4", "review", "builder-b", "评审登录模块 R2")
        self.make_task("T5", "feature", "builder-a", "导出报表")
        self.make_task("T6", "feature", "builder-b", "导出报表")
        self.write_registry({"legacy": {"role": "builder", "runtime": "claude"}})
        findings = crew_taskclass.lint_work_items(
            self.root, live_names={"legacy"})
        self.assertTrue(findings["same_class"])
        self.assertTrue(findings["review_round"])
        self.assertTrue(findings["cleanup_root"])
        self.assertTrue(findings["similar_roots"])
        self.assertTrue(findings["unrecorded"])
        proc = subprocess.run(
            [*_support.script_argv(LINT), "--runtime", str(self.root)],
            capture_output=True, text=True)
        self.assertEqual(1, proc.returncode)
        self.assertIn("同类多工位", proc.stdout)
        self.assertIn("轮次新开", proc.stdout)
        self.assertIn("清理独立根", proc.stdout)

    def test_registry_and_log_fields(self):
        args = self.start_args(task_kind="cleanup", task="T1")
        args._task_kind = "cleanup"
        outcome = mock.Mock()
        outcome.skill_root = SKILL_DIR
        outcome.base_path = SKILL_DIR / "templates/agents/_shared/builder.body.md"
        outcome.report = {"runtimeResolvedFrom": "config", "baseSource": "x",
                          "baseSha256": "b", "overlayPath": "o",
                          "overlaySha256": "s", "composedSha256": "c"}
        outcome.capabilities = []
        outcome.gates = []
        delivery = {"delivery": "composed-agent", "composePath": "cp"}
        row = dispatch_mod._start_log_row(
            args, outcome, "claude", "builder-a", delivery, "m", "roles.builder",
            "bypass", "cfg", {}, {})
        self.assertEqual("T1", row["task"])
        self.assertEqual("cleanup", row["taskKind"])
        self.assertEqual("ok", row["taskClassGuard"])


if __name__ == "__main__":
    unittest.main()
