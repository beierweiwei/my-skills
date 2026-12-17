#!/usr/bin/env python3
"""T164 清理批：FB-066 模板规则 + FB-105 prompt-queue 残留安全核销。

验收断言（工单 T164）：
① 三栈非总舵角色模板（含共享正文展开后）可见「无人值守禁止 shell `rm`/`mv`，
   改用 `shutil`/`os.rename`」类规则；派单模板同步；总舵模板不写；
② `crew-reaper.py --cleanup-queues` 默认 dry-run，`--apply` 才归档；
③ 正例：agent 不可达 + 队列过期/任务已有同工位、同 task 且回执 ts 不早于
   消息 ts 的回执 → 归档队列文件并删除失效 dispatch 登记，审计日志留痕；
④ 反例：工位在 herdr 在跑 / pane 仍存活 / helm / inflight 被存活 owner 持有 /
   新鲜消息且无同工位、同 task 且回执 ts 不早于消息 ts 的回执 / 队列 JSON 损坏
   → 一律不动；
⑤ 幂等：清理后第二次运行零候选；`--snapshot` 与 `--apply` 互斥拒绝。

运行：`python3 tests/test_t164_queue_cleanup.py -v`
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
SKILL_ROOT = SCRIPTS
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS))

from template_loader import read_template  # noqa: E402

from crew_cli.core import util as crew_util  # noqa: E402  # 与实现共用同一把 flock


def _load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cleanup = _load("crew_queue_cleanup_t164", "crew_queue_cleanup.py")
reaper = _load("crew_reaper_t164", "crew-reaper.py")
init_mod = _load("init_t164_packaging", "init.py")

NOW = 1_800_000_000.0
FRESH = NOW - 60
EXPIRED = NOW - 7200
ROLES = ("builder", "firstmate", "planner", "reviewer", "runner", "scout")
RUNTIMES = ("claude", "qoder", "opencode")


def iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def snapshot(agents: list[dict] | None = None,
             panes: list[dict] | None = None) -> dict:
    return {"tabs": [], "panes": panes or [], "agents": agents or []}


def agent(name: str, pane: str, status: str = "idle") -> dict:
    return {"name": name, "pane_id": pane, "agent_status": status}


class CleanupTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.crew = Path(self._tmp.name) / "crew"
        (self.crew / "prompt-queue").mkdir(parents=True)
        (self.crew / "inbox").mkdir(parents=True)

    def queue_path(self, name: str) -> Path:
        return self.crew / "prompt-queue" / name

    def write_queue(self, agent_name: str, messages: list[dict],
                    name: str | None = None) -> Path:
        path = self.queue_path(name or f"{agent_name}.json")
        path.write_text(json.dumps(
            {"agent": agent_name, "messages": messages}, ensure_ascii=False),
            encoding="utf-8")
        return path

    def write_inflight(self, agent_name: str, messages: list[dict],
                       pid: int, created: float) -> Path:
        path = self.queue_path(
            f"{agent_name}.json.inflight-{pid}-{int(created * 1e9)}")
        path.write_text(json.dumps(
            {"agent": agent_name, "messages": messages}, ensure_ascii=False),
            encoding="utf-8")
        return path

    def write_lock(self, agent_name: str) -> Path:
        path = self.queue_path(f"{agent_name}.lock")
        path.write_text("", encoding="utf-8")
        return path

    def write_receipt(self, from_agent: str, task: str,
                      status: str = "done", ts: float | None = None,
                      include_ts: bool = True) -> Path:
        path = self.crew / "inbox" / f"20261203T000000Z-{from_agent}.json"
        payload = {
            "receipt_id": path.stem, "from": from_agent, "task": task,
            "status": status,
        }
        if include_ts:
            payload["ts"] = iso(NOW if ts is None else ts)
        path.write_text(json.dumps(payload, ensure_ascii=False),
                        encoding="utf-8")
        return path

    def write_registry(self, registry: dict) -> None:
        (self.crew / "dispatch-agents.json").write_text(
            json.dumps(registry, ensure_ascii=False), encoding="utf-8")

    def registry_entry(self, pane: str, role: str = "builder",
                       started: str = "2026-12-03T00:00:00Z") -> dict:
        return {"role": role, "runtime": "claude", "pane": pane,
                "startedAt": started}

    def plan(self, snap: dict, registry: dict) -> dict:
        return cleanup.plan_cleanup(
            self.crew, snap, registry, cleanup.read_receipts(self.crew),
            now=NOW)

    def reason_code(self, plan: dict, agent_name: str) -> str:
        for item in plan["skipped"]:
            if item["agent"] == agent_name:
                return item["code"]
        self.fail(f"{agent_name} 未出现在 skipped：{plan}")

    def candidate_agents(self, plan: dict) -> set[str]:
        return {item["agent"] for item in plan["candidates"]}


class PlanTest(CleanupTestBase):
    """判定层正反例：只读，不产生任何动作。"""

    def test_dead_agent_expired_queue_is_candidate(self):
        self.write_queue("crew-runner-old",
                         [{"message": "go", "task": "T-old",
                           "ts": iso(EXPIRED)}])
        plan = self.plan(snapshot(), {})
        self.assertEqual(self.candidate_agents(plan), {"crew-runner-old"})
        self.assertEqual(plan["skipped"], [])

    def test_live_agent_queue_skipped(self):
        self.write_queue("crew-builder-t164",
                         [{"message": "go", "task": "T164",
                           "ts": iso(EXPIRED)}])
        snap = snapshot(agents=[agent("crew-builder-t164", "wX:p1")])
        plan = self.plan(snap, {})
        self.assertEqual(self.candidate_agents(plan), set())
        self.assertEqual(self.reason_code(plan, "crew-builder-t164"), "live-agent")

    def test_live_pane_skipped(self):
        self.write_queue("crew-runner-old",
                         [{"message": "go", "task": "T-old",
                           "ts": iso(EXPIRED)}])
        snap = snapshot(panes=[{"pane_id": "wX:p9"}])
        registry = {"crew-runner-old": self.registry_entry("wX:p9")}
        plan = self.plan(snap, registry)
        self.assertEqual(self.candidate_agents(plan), set())
        self.assertEqual(self.reason_code(plan, "crew-runner-old"), "live-pane")

    def test_helm_skipped(self):
        self.write_queue("helm-old",
                         [{"message": "go", "task": "T-old",
                           "ts": iso(EXPIRED)}])
        registry = {"helm-old": self.registry_entry("wX:p9", role="helm")}
        plan = self.plan(snapshot(), registry)
        self.assertEqual(self.candidate_agents(plan), set())
        self.assertEqual(self.reason_code(plan, "helm-old"), "helm")

    def test_claimed_inflight_skipped(self):
        self.write_queue("crew-runner-old",
                         [{"message": "go", "task": "T-old",
                           "ts": iso(EXPIRED)}])
        self.write_inflight("crew-runner-old",
                            [{"message": "go", "task": "T-old",
                              "ts": iso(EXPIRED)}],
                            pid=os.getpid(), created=NOW)
        plan = self.plan(snapshot(), {})
        self.assertEqual(self.candidate_agents(plan), set())
        self.assertEqual(self.reason_code(plan, "crew-runner-old"),
                         "inflight-claimed")

    def test_orphan_inflight_archived_with_queue(self):
        pid = dead_pid()
        self.write_inflight("crew-runner-old",
                            [{"message": "go", "task": "T-old",
                              "ts": iso(EXPIRED)}],
                            pid=pid, created=EXPIRED)
        plan = self.plan(snapshot(), {})
        self.assertEqual(self.candidate_agents(plan), {"crew-runner-old"})
        self.assertEqual(len(plan["candidates"][0]["files"]), 1)

    def test_fresh_without_receipt_skipped(self):
        self.write_queue("crew-runner-old",
                         [{"message": "go", "task": "T-old",
                           "ts": iso(FRESH)}])
        plan = self.plan(snapshot(), {})
        self.assertEqual(self.candidate_agents(plan), set())
        self.assertEqual(self.reason_code(plan, "crew-runner-old"),
                         "fresh-pending")

    def test_fresh_with_same_agent_receipt_candidate(self):
        self.write_queue("crew-runner-old",
                         [{"message": "go", "task": "T-old",
                           "ts": iso(FRESH)}])
        self.write_receipt("crew-runner-old", "T-old")
        plan = self.plan(snapshot(), {})
        self.assertEqual(self.candidate_agents(plan), {"crew-runner-old"})

    def test_fresh_with_other_agent_receipt_skipped(self):
        self.write_queue("crew-runner-old",
                         [{"message": "go", "task": "T164",
                           "ts": iso(FRESH)}])
        self.write_receipt("crew-reviewer-t164", "T164")
        plan = self.plan(snapshot(), {})
        self.assertEqual(self.candidate_agents(plan), set())
        self.assertEqual(self.reason_code(plan, "crew-runner-old"),
                         "fresh-pending")

    def test_stale_receipt_does_not_match_fresh_message(self):
        self.write_queue("crew-runner-old",
                         [{"message": "go", "task": "T-old",
                           "ts": iso(FRESH)}])
        self.write_receipt("crew-runner-old", "T-old",
                           ts=NOW - 30 * 86400)
        plan = self.plan(snapshot(), {})
        self.assertEqual(self.candidate_agents(plan), set())
        self.assertEqual(self.reason_code(plan, "crew-runner-old"),
                         "fresh-pending")

    def test_receipt_without_ts_does_not_match_fresh_message(self):
        self.write_queue("crew-runner-old",
                         [{"message": "go", "task": "T-old",
                           "ts": iso(FRESH)}])
        self.write_receipt("crew-runner-old", "T-old", include_ts=False)
        plan = self.plan(snapshot(), {})
        self.assertEqual(self.candidate_agents(plan), set())
        self.assertEqual(self.reason_code(plan, "crew-runner-old"),
                         "fresh-pending")

    def test_corrupt_queue_skipped(self):
        self.queue_path("crew-runner-old.json").write_text(
            "{not json", encoding="utf-8")
        plan = self.plan(snapshot(), {})
        self.assertEqual(self.candidate_agents(plan), set())
        self.assertEqual(self.reason_code(plan, "crew-runner-old"),
                         "corrupt-queue")

    def test_invalid_queue_structure_skipped(self):
        variants = ("[]", '{"messages": "oops"}', '{"messages": [{}]}')
        for index, raw in enumerate(variants):
            agent = f"crew-runner-bad{index}"
            self.queue_path(f"{agent}.json").write_text(raw, encoding="utf-8")
            plan = self.plan(snapshot(), {})
            with self.subTest(raw=raw):
                self.assertEqual(self.candidate_agents(plan), set())
                self.assertEqual(self.reason_code(plan, agent),
                                 "corrupt-queue")

    def test_dead_registry_entry_without_queue_candidate(self):
        registry = {"crew-runner-old": self.registry_entry("wX:p9")}
        plan = self.plan(snapshot(), registry)
        self.assertEqual(self.candidate_agents(plan), {"crew-runner-old"})

    def test_empty_queue_file_candidate(self):
        self.write_queue("crew-runner-old", [])
        plan = self.plan(snapshot(), {})
        self.assertEqual(self.candidate_agents(plan), {"crew-runner-old"})

    def test_lock_only_candidate(self):
        self.write_lock("crew-runner-old")
        plan = self.plan(snapshot(), {})
        self.assertEqual(self.candidate_agents(plan), {"crew-runner-old"})
        self.assertEqual(plan["candidates"][0]["files"], [])


class ApplyTest(CleanupTestBase):
    """执行层：归档 + 登记删除 + 审计；反例保持原样。"""

    def apply(self, snap: dict, registry: dict) -> dict:
        if registry is not None:
            self.write_registry(registry)
        return cleanup.run(self.crew, snap, registry, apply=True, now=NOW)

    def test_apply_archives_queue_and_removes_registry(self):
        queue = self.write_queue("crew-runner-old",
                                 [{"message": "go", "task": "T-old",
                                   "ts": iso(EXPIRED)}])
        self.write_lock("crew-runner-old")
        registry = {"crew-runner-old": self.registry_entry("wX:p9"),
                    "crew-builder-live": self.registry_entry("wX:p1")}
        snap = snapshot(agents=[agent("crew-builder-live", "wX:p1")])
        result = self.apply(snap, registry)

        self.assertTrue(result["applied"])
        self.assertFalse(queue.exists())
        self.assertFalse(self.queue_path("crew-runner-old.lock").exists())
        archive = self.crew / result["archive"]
        self.assertTrue((archive / "crew-runner-old.json").is_file())
        registry_now = json.loads(
            (self.crew / "dispatch-agents.json").read_text(encoding="utf-8"))
        self.assertNotIn("crew-runner-old", registry_now)
        self.assertIn("crew-builder-live", registry_now)

        audit = self.crew / "queue-cleanup.log.jsonl"
        rows = [json.loads(line) for line in
                audit.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["applied"])
        self.assertEqual([a["agent"] for a in rows[0]["actions"]],
                         ["crew-runner-old"])

    def test_second_run_is_idempotent(self):
        self.write_queue("crew-runner-old",
                         [{"message": "go", "task": "T-old",
                           "ts": iso(EXPIRED)}])
        self.apply(snapshot(), {})
        result = self.apply(snapshot(), {})
        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["actions"], [])

    def test_claimed_inflight_and_fresh_queue_untouched(self):
        claimed = self.write_inflight(
            "crew-runner-busy",
            [{"message": "go", "task": "T-busy", "ts": iso(FRESH)}],
            pid=os.getpid(), created=NOW)
        fresh = self.write_queue(
            "crew-runner-pending",
            [{"message": "go", "task": "T-pending", "ts": iso(FRESH)}])
        result = self.apply(snapshot(), {})
        self.assertEqual(result["candidates"], [])
        self.assertTrue(claimed.is_file())
        self.assertTrue(fresh.is_file())

    def test_live_agent_registry_kept(self):
        registry = {"crew-builder-live": self.registry_entry("wX:p1")}
        snap = snapshot(agents=[agent("crew-builder-live", "wX:p1",
                                      status="working")])
        self.write_queue("crew-builder-live",
                         [{"message": "go", "task": "T164",
                           "ts": iso(EXPIRED)}])
        self.apply(snap, registry)
        registry_now = json.loads(
            (self.crew / "dispatch-agents.json").read_text(encoding="utf-8"))
        self.assertIn("crew-builder-live", registry_now)
        self.assertTrue(self.queue_path("crew-builder-live.json").is_file())

    def test_dry_run_writes_nothing(self):
        queue = self.write_queue("crew-runner-old",
                                 [{"message": "go", "task": "T-old",
                                   "ts": iso(EXPIRED)}])
        result = cleanup.run(self.crew, snapshot(), {}, apply=False, now=NOW)
        self.assertFalse(result["applied"])
        self.assertEqual(self.candidate_agents(result), {"crew-runner-old"})
        self.assertTrue(queue.is_file())
        self.assertFalse((self.crew / "queue-cleanup.log.jsonl").exists())

    def test_registry_lock_busy_raises_busy_zero_action(self):
        queue = self.write_queue("crew-runner-old",
                                 [{"message": "go", "task": "T-old",
                                   "ts": iso(EXPIRED)}])
        registry = {"crew-runner-old": self.registry_entry("wX:p9")}
        self.write_registry(registry)
        lock_path = self.crew / "registry.lock"
        with lock_path.open("a+", encoding="utf-8") as handle:
            crew_util.flock(handle, blocking=False)
            try:
                with self.assertRaises(cleanup.QueueCleanupBusy):
                    cleanup.run(self.crew, snapshot(), registry,
                                apply=True, now=NOW)
            finally:
                crew_util.funlock(handle)
        self.assertTrue(queue.is_file())
        self.assertTrue(lock_path.is_file())
        registry_now = json.loads(
            (self.crew / "dispatch-agents.json").read_text(encoding="utf-8"))
        self.assertIn("crew-runner-old", registry_now)
        self.assertFalse((self.crew / "queue-cleanup.log.jsonl").exists())
        self.assertEqual(list(self.crew.glob("_stale-queue-*")), [])

    def test_text_report_reflects_skipped_action(self):
        queue = self.write_queue("crew-runner-old",
                                 [{"message": "go", "task": "T-old",
                                   "ts": iso(EXPIRED)}])
        self.write_registry({})
        lock_path = self.queue_path("crew-runner-old.lock")
        with lock_path.open("a+", encoding="utf-8") as handle:
            crew_util.flock(handle, blocking=False)
            try:
                result = cleanup.run(self.crew, snapshot(), {},
                                     apply=True, now=NOW)
            finally:
                crew_util.funlock(handle)
        self.assertEqual(result["actions"][0]["result"], "skipped")
        text = cleanup.format_report(result)
        self.assertIn("跳过 crew-runner-old", text)
        self.assertIn("锁忙", text)
        self.assertNotIn("已归档 crew-runner-old", text)
        self.assertNotIn("registry=删除", text)
        self.assertTrue(queue.is_file())

    def test_archive_failure_reports_real_error_not_lock_busy(self):
        """P2-1：归档失败不得冒充「队列锁忙」，须报实际文件与原因且不丢数据。"""
        queue = self.write_queue("crew-runner-old",
                                 [{"message": "go", "task": "T-old",
                                   "ts": iso(EXPIRED)}])
        self.write_lock("crew-runner-old")
        registry = {"crew-runner-old": self.registry_entry("wX:p9")}
        self.write_registry(registry)
        with mock.patch.object(
                cleanup.os, "replace",
                side_effect=OSError(28, "No space left on device")):
            result = cleanup.run(self.crew, snapshot(), registry,
                                 apply=True, now=NOW)
        action = result["actions"][0]
        self.assertEqual("failed", action["result"])
        self.assertIn("归档", action["reason"])
        self.assertIn("crew-runner-old.json", action["reason"])
        self.assertNotIn("锁忙", action["reason"])
        self.assertTrue(queue.is_file())  # 源文件仍在，数据不丢
        registry_now = json.loads(
            (self.crew / "dispatch-agents.json").read_text(encoding="utf-8"))
        self.assertIn("crew-runner-old", registry_now)
        text = cleanup.format_report(result)
        self.assertIn("失败 crew-runner-old", text)
        self.assertNotIn("锁忙", text)
        self.assertNotIn("归档 crew-runner-old：", text)

    @unittest.skipIf(os.name != "posix" or os.geteuid() == 0,
                     "依赖 POSIX 非 root 目录权限语义")
    def test_mkdir_failure_raises_controlled_error_zero_action(self):
        """T168：只读 crew-dir + 缺队列目录时，mkdir 失败受控报错、零动作。"""
        registry = {"crew-runner-old": self.registry_entry("wX:p9")}
        self.write_registry(registry)
        (self.crew / "registry.lock").write_text("", encoding="utf-8")
        os.rmdir(self.crew / "prompt-queue")
        os.chmod(self.crew, 0o555)
        self.addCleanup(os.chmod, self.crew, 0o755)
        with self.assertRaises(cleanup.QueueCleanupError) as cm:
            cleanup.run(self.crew, snapshot(), registry, apply=True, now=NOW)
        self.assertIn("队列目录准备失败", str(cm.exception))
        self.assertNotIn("锁忙", str(cm.exception))
        self.assertFalse((self.crew / "prompt-queue").exists())
        self.assertEqual([], list(self.crew.glob("_stale-queue-*")))
        self.assertFalse((self.crew / "queue-cleanup.log.jsonl").exists())
        registry_now = json.loads(
            (self.crew / "dispatch-agents.json").read_text(encoding="utf-8"))
        self.assertIn("crew-runner-old", registry_now)


class CliTest(CleanupTestBase):
    """入口层：crew-reaper 路由与 --snapshot/--apply 互斥。"""

    def test_snapshot_apply_cleanup_rejected(self):
        snap = Path(self._tmp.name) / "snap.json"
        snap.write_text(json.dumps(snapshot()), encoding="utf-8")
        rc = reaper.main(["--cleanup-queues", "--snapshot", str(snap),
                          "--apply", "--crew-dir", str(self.crew)])
        self.assertEqual(rc, 2)

    def test_snapshot_dry_run_reports_candidate(self):
        self.write_queue("crew-runner-old",
                         [{"message": "go", "task": "T-old",
                           "ts": iso(time.time() - 7200)}])
        snap = Path(self._tmp.name) / "snap.json"
        snap.write_text(json.dumps(snapshot()), encoding="utf-8")
        rc = reaper.main(["--cleanup-queues", "--snapshot", str(snap),
                          "--crew-dir", str(self.crew), "--json"])
        self.assertEqual(rc, 0)

    def test_apply_via_live_snapshot_runs(self):
        queue = self.write_queue("crew-runner-old",
                                 [{"message": "go", "task": "T-old",
                                   "ts": iso(time.time() - 7200)}])
        original = reaper.load_live_snapshot
        reaper.load_live_snapshot = lambda: snapshot()
        try:
            rc = reaper.main(["--cleanup-queues", "--apply",
                              "--crew-dir", str(self.crew), "--json"])
        finally:
            reaper.load_live_snapshot = original
        self.assertEqual(rc, 0)
        self.assertFalse(queue.exists())

    def test_registry_lock_busy_cli_rc3_no_traceback(self):
        queue = self.write_queue("crew-runner-old",
                                 [{"message": "go", "task": "T-old",
                                   "ts": iso(time.time() - 7200)}])
        lock_path = self.crew / "registry.lock"
        stderr = io.StringIO()
        with lock_path.open("a+", encoding="utf-8") as handle:
            crew_util.flock(handle, blocking=False)
            original = reaper.load_live_snapshot
            reaper.load_live_snapshot = lambda: snapshot()
            try:
                with contextlib.redirect_stderr(stderr):
                    rc = reaper.main(["--cleanup-queues", "--apply",
                                      "--crew-dir", str(self.crew)])
            finally:
                reaper.load_live_snapshot = original
                crew_util.funlock(handle)
        self.assertEqual(rc, 3)
        self.assertNotIn("Traceback", stderr.getvalue())
        self.assertIn("稍后重试", stderr.getvalue())
        self.assertTrue(queue.is_file())

    @unittest.skipIf(os.name != "posix" or os.geteuid() == 0,
                     "依赖 POSIX 非 root 目录权限语义")
    def test_mkdir_failure_cli_rc1_no_traceback(self):
        """T168：mkdir 失败走受控 rc=1 与可读提示，零动作。"""
        registry = {"crew-runner-old": self.registry_entry("wX:p9")}
        self.write_registry(registry)
        (self.crew / "registry.lock").write_text("", encoding="utf-8")
        os.rmdir(self.crew / "prompt-queue")
        os.chmod(self.crew, 0o555)
        self.addCleanup(os.chmod, self.crew, 0o755)
        stderr = io.StringIO()
        original = reaper.load_live_snapshot
        reaper.load_live_snapshot = lambda: snapshot()
        try:
            with contextlib.redirect_stderr(stderr):
                rc = reaper.main(["--cleanup-queues", "--apply",
                                  "--crew-dir", str(self.crew)])
        finally:
            reaper.load_live_snapshot = original
        self.assertEqual(rc, 1)
        self.assertNotIn("Traceback", stderr.getvalue())
        self.assertIn("队列目录准备失败", stderr.getvalue())
        registry_now = json.loads(
            (self.crew / "dispatch-agents.json").read_text(encoding="utf-8"))
        self.assertIn("crew-runner-old", registry_now)
        self.assertEqual([], list(self.crew.glob("_stale-queue-*")))
        self.assertFalse((self.crew / "queue-cleanup.log.jsonl").exists())


class PackagingTest(unittest.TestCase):
    """发布打包：新模块必须随 SCRIPT_MANIFEST 安装，否则项目 reaper import 失败。"""

    def test_queue_cleanup_in_script_manifest(self):
        self.assertIn("crew_queue_cleanup.py", init_mod.SCRIPT_MANIFEST)


class TemplateRuleTest(unittest.TestCase):
    """FB-066：三栈非总舵角色模板 + 派单模板均含一句话规则。"""

    def test_non_helm_roles_have_rule_in_all_runtimes(self):
        # S3 起角色模板只留一句话硬规则，完整替代写法收敛到 receipts.md 唯一正文。
        receipts = (SKILL_ROOT / "references/receipts.md").read_text(
            encoding="utf-8")
        for token in ("os.remove", "shutil.rmtree", "os.rename",
                      "shutil.move"):
            self.assertIn(token, receipts, "references/receipts.md")
        for role in ROLES:
            for runtime in RUNTIMES:
                rel = f"templates/agents/{runtime}/{role}.md"
                text = read_template(rel, SKILL_ROOT)
                with self.subTest(rel=rel):
                    self.assertIn("无人值守", text, rel)
                    self.assertIn("`rm`/`mv`", text, rel)
                    self.assertIn("references/receipts.md", text, rel)

    def test_helm_template_does_not_carry_worker_rule(self):
        text = read_template("templates/agents/claude/helm.md", SKILL_ROOT)
        self.assertNotIn("`rm`/`mv`", text)

    def test_ticket_template_carries_rule(self):
        text = read_template("templates/_templates/ticket.md", SKILL_ROOT)
        self.assertIn("无人值守", text)
        self.assertIn("`rm`/`mv`", text)
        self.assertIn("os.remove", text)
        self.assertIn("shutil.move", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
