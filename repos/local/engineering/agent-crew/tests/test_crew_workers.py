#!/usr/bin/env python3
"""crew_workers.py / crew-workers.py 回归（T130：在跑工位三源判定）。

覆盖五类 fixture：working、done+后台 shell、done+未消费回执、unknown、
真空闲；另含在途任务、stale 注册、helm 排除、helper 进程过滤、CLI 输出。
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

_SCRIPTS = Path(__file__).resolve().parent.parent
_spec = _support.spec_from_file_location("crew_workers", _SCRIPTS / "crew_workers.py")
cw = importlib.util.module_from_spec(_spec)
sys.modules["crew_workers"] = cw
_spec.loader.exec_module(cw)

_cli_spec = _support.spec_from_file_location(
    "crew_workers_cli", _SCRIPTS / "crew-workers.py")
ccw = importlib.util.module_from_spec(_cli_spec)
sys.modules["crew_workers_cli"] = ccw
_cli_spec.loader.exec_module(ccw)


def agent(name: str, status: str, pane: str = "wR:p1") -> dict:
    return {"name": name, "agent_status": status, "pane_id": pane,
            "cwd": "/home/other/worktree"}


def registry(name: str = "worker-1", role: str = "builder",
             pane: str = "wR:p1") -> dict:
    return {name: {"role": role, "pane": pane, "agent": name}}


def process_info(*processes: dict) -> dict:
    return {"foreground_processes": list(processes),
            "foreground_process_group_id": 1, "pane_id": "wR:p1"}


def proc(name: str, *argv: str, pid: int | None = None) -> dict:
    entry = {"name": name, "argv": list(argv), "cmdline": " ".join(argv)}
    if pid is not None:
        entry["pid"] = pid
    return entry


class EvaluateTest(unittest.TestCase):
    def evaluate(self, agents, *, reg=None, receipts=None, read_ids=None,
                 queue=None, process=None):
        return cw.evaluate(
            registry=registry() if reg is None else reg,
            agents=agents,
            receipts=receipts or [],
            read_ids=read_ids or set(),
            queue_counts=queue or {},
            process_info=process,
        )

    def test_working_is_active(self):
        result = self.evaluate([agent("worker-1", "working")])
        worker = result["workers"][0]
        self.assertTrue(worker["active"])
        self.assertEqual(worker["reasons"], ["working"])
        self.assertEqual(result["active_count"], 1)

    def test_done_with_background_shell_is_active(self):
        info = process_info(
            proc("claude", "claude"),
            proc("bash", "bash", "-lc", "uv run pytest -q"),
            proc("node", "node", "/x/node_modules/.bin/zai-mcp-server"))
        result = self.evaluate(
            [agent("worker-1", "done")], process=lambda _pane: info)
        worker = result["workers"][0]
        self.assertEqual(worker["background_shells"], ["bash -lc uv run pytest -q"])
        self.assertTrue(worker["active"])
        self.assertEqual(worker["reasons"], ["background-shell"])

    def test_done_with_unread_receipt_is_active(self):
        receipt = {"receipt_id": "r1", "from": "worker-1", "status": "done"}
        result = self.evaluate(
            [agent("worker-1", "done")], receipts=[receipt],
            process=lambda _pane: process_info())
        worker = result["workers"][0]
        self.assertEqual(worker["receipt_pending"], ["r1"])
        self.assertTrue(worker["active"])
        self.assertEqual(worker["reasons"], ["receipt-pending"])

    def test_done_with_read_receipt_is_idle(self):
        receipt = {"receipt_id": "r1", "from": "worker-1", "status": "done"}
        result = self.evaluate(
            [agent("worker-1", "done")], receipts=[receipt], read_ids={"r1"},
            process=lambda _pane: process_info())
        worker = result["workers"][0]
        self.assertFalse(worker["active"])
        self.assertEqual(worker["receipt_pending"], [])

    def test_done_with_in_flight_task_is_active(self):
        result = self.evaluate(
            [agent("worker-1", "done")], queue={"worker-1": 2},
            process=lambda _pane: process_info())
        worker = result["workers"][0]
        self.assertEqual(worker["in_flight"], 2)
        self.assertTrue(worker["active"])
        self.assertEqual(worker["reasons"], ["in-flight"])

    def test_unknown_status_is_not_idle(self):
        result = self.evaluate([{"name": "worker-1", "pane_id": "wR:p1"}])
        worker = result["workers"][0]
        self.assertEqual(worker["agent_status"], "unknown")
        self.assertTrue(worker["active"])
        self.assertEqual(result["unknown_count"], 1)

    def test_missing_agent_is_stale_not_active(self):
        result = self.evaluate([])
        worker = result["workers"][0]
        self.assertEqual(worker["agent_status"], "missing")
        self.assertFalse(worker["active"])
        self.assertEqual(result["stale_count"], 1)

    def test_process_info_failure_is_unknown_not_idle(self):
        result = self.evaluate(
            [agent("worker-1", "done")],
            process=lambda _pane: (_ for _ in ()).throw(RuntimeError("boom")))
        worker = result["workers"][0]
        self.assertTrue(worker["background_unknown"])
        self.assertIsNone(worker["background_shells"])
        self.assertTrue(worker["active"])
        self.assertEqual(worker["reasons"], ["background-unknown"])

    def test_truly_idle_is_not_active(self):
        result = self.evaluate(
            [agent("worker-1", "idle")], process=lambda _pane: process_info())
        worker = result["workers"][0]
        self.assertFalse(worker["active"])
        self.assertEqual(worker["reasons"], [])

    def test_helm_slot_excluded(self):
        reg = {"crew-helm": {"role": "helm", "pane": "wR:p9"}}
        result = self.evaluate([agent("crew-helm", "working", "wR:p9")], reg=reg)
        self.assertEqual(result["workers"], [])
        self.assertEqual(result["active_count"], 0)

    def test_helpers_and_interactive_shell_not_background(self):
        info = process_info(
            proc("claude", "claude"),
            proc("bash", "bash"),  # 交互 shell：不算在跑
            proc("sh", "sh", "-c", "'zai-mcp-server'"),  # MCP helper
            proc("node", "node", ".../zai-mcp-server"),
            proc("npm", "npm", "exec", "@z_ai/mcp-server@latest"))
        result = self.evaluate(
            [agent("worker-1", "done")], process=lambda _pane: info)
        worker = result["workers"][0]
        self.assertEqual(worker["background_shells"], [])
        self.assertFalse(worker["active"])

    def test_mcp_client_test_command_not_filtered(self):
        """P2-1 复现：文件名含 mcp 的真实前台命令不得被 helper 标记误过滤。"""
        info = process_info(
            proc("claude", "claude"),
            proc("bash", "bash", "-lc", "pytest tests/test_mcp_client.py"))
        result = self.evaluate(
            [agent("worker-1", "done")], process=lambda _pane: info)
        self.assertEqual(
            result["workers"][0]["background_shells"],
            ["bash -lc pytest tests/test_mcp_client.py"])

    def test_agents_unavailable_marks_unknown_active(self):
        result = cw.evaluate(
            registry=registry(), agents=[], receipts=[], read_ids=set(),
            queue_counts={}, process_info=None, agents_ok=False)
        worker = result["workers"][0]
        self.assertEqual(worker["agent_status"], "unknown")
        self.assertTrue(worker["active"])

    def test_external_cwd_agent_matched_by_pane(self):
        """FB-088：dispatch 启在外部 worktree 的工位必须能在注册表口径下识别。"""
        external = agent("worker-1", "working")
        external["cwd"] = "/home/wjj/projects/worktrees/other-repo/slice"
        result = self.evaluate([external])
        self.assertTrue(result["workers"][0]["active"])
        self.assertEqual(result["workers"][0]["reasons"], ["working"])


class ClaudeRunsTest(unittest.TestCase):
    """T133：headless `crew-claude.py run` 存活注册并入单一口径。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.crew = Path(self._tmp.name) / "crew"
        self.runs = self.crew / "runs"
        self.runs.mkdir(parents=True)
        (self.crew / "dispatch-agents.json").write_text("{}", encoding="utf-8")

    def spawn_live_run(self, marker: str = "crew-claude.py") -> subprocess.Popen:
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)", marker],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(self._stop, proc)
        return proc

    @staticmethod
    def _stop(proc: subprocess.Popen) -> None:
        if proc.poll() is None:
            proc.kill()
        proc.wait()

    def write_run(self, name: str, payload) -> None:
        path = self.runs / name
        if isinstance(payload, str):
            path.write_text(payload, encoding="utf-8")
        else:
            path.write_text(json.dumps(payload), encoding="utf-8")

    def test_live_run_counts_in_single_scope(self):
        proc = self.spawn_live_run()
        self.write_run(f"claude-{proc.pid}.json", {
            "pid": proc.pid, "role": "adversary",
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "out_dir": "/tmp/out",
        })
        result = cw.collect(crew_dir=self.crew, list_agents=lambda: [],
                            process_info=lambda _pane: process_info())
        self.assertEqual([proc.pid], [run["pid"] for run in result["claudeRuns"]])
        self.assertEqual("adversary", result["claudeRuns"][0]["role"])
        self.assertEqual(1, result["active_count"])
        self.assertEqual([], result["workers"])
        self.assertFalse(result["runs_unknown"])

    def test_dead_pid_and_bad_json_ignored(self):
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        self.write_run(f"claude-{dead.pid}.json", {"pid": dead.pid,
                                                  "role": "reviewer"})
        self.write_run("claude-bad.json", "{not-json")
        self.write_run("claude-no-pid.json", {"role": "reviewer"})
        info = cw.read_claude_runs(self.crew)
        self.assertEqual([], info["runs"])
        self.assertFalse(info["unknown"])

    def test_pid_reuse_without_marker_ignored(self):
        """CPU 的 pid 被复用给非 crew-claude 进程时不算在跑。"""
        self.write_run(f"claude-{os.getpid()}.json",
                       {"pid": os.getpid(), "role": "adversary"})
        info = cw.read_claude_runs(self.crew)
        self.assertEqual([], info["runs"])

    def test_duplicate_registrations_deduped_and_merged_with_stations(self):
        proc = self.spawn_live_run()
        for suffix in ("a", "b"):
            self.write_run(f"claude-{proc.pid}-{suffix}.json", {
                "pid": proc.pid, "role": "adversary",
                "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            })
        (self.crew / "dispatch-agents.json").write_text(json.dumps({
            "worker-1": {"role": "builder", "pane": "wR:p1"},
        }), encoding="utf-8")
        result = cw.collect(
            crew_dir=self.crew,
            list_agents=lambda: [agent("worker-1", "working")],
            process_info=lambda _pane: process_info())
        self.assertEqual(1, len(result["claudeRuns"]))
        self.assertEqual(1, len(result["workers"]))
        self.assertEqual(2, result["active_count"], "工位与 headless 运行合并计数不重复")

    def test_runs_dir_unreadable_marks_unknown_not_idle(self):
        runs = self.crew / "runs"
        runs.rmdir()
        runs.write_text("not a dir", encoding="utf-8")
        info = cw.read_claude_runs(self.crew)
        self.assertEqual([], info["runs"])
        self.assertTrue(info["unknown"])
        result = cw.collect(crew_dir=self.crew, list_agents=lambda: [],
                            process_info=lambda _pane: process_info())
        self.assertTrue(result["runs_unknown"])
        text = cw.format_text(result, active_only=True)
        self.assertIn("runs 注册不可读", text)

    @unittest.skipIf(os.geteuid() == 0, "root 下 chmod 000 不生效")
    def test_runs_dir_permission_denied_marks_unknown_not_idle(self):
        """P1-1 真负向：真实目录 chmod 000 时不得被 Path.glob 吞成「无运行」。"""
        self.addCleanup(os.chmod, self.runs, 0o755)
        os.chmod(self.runs, 0o000)
        info = cw.read_claude_runs(self.crew)
        self.assertEqual([], info["runs"])
        self.assertTrue(info["unknown"])
        out = io.StringIO()
        with mock.patch.object(cw.herdr_cli, "agents", return_value=[]), \
             redirect_stdout(out):
            code = ccw.main(["--crew-dir", str(self.crew), "--json"])
        self.assertEqual(ccw.EXIT_UNKNOWN, code)
        parsed = json.loads(out.getvalue())
        self.assertTrue(parsed["runs_unknown"])
        self.assertEqual(0, parsed["active_count"])

    @unittest.skipIf(os.geteuid() == 0, "root 下 chmod 000 不生效")
    def test_crew_dir_permission_denied_marks_unknown_not_idle(self):
        """P1-1 真负向：父目录不可读时同样不得判空闲。"""
        self.addCleanup(os.chmod, self.crew, 0o755)
        os.chmod(self.crew, 0o000)
        info = cw.read_claude_runs(self.crew)
        self.assertEqual([], info["runs"])
        self.assertTrue(info["unknown"])

    def test_station_foreground_run_counted_once(self):
        """P2-1：同一 pane 前台跑的 headless run 与工位按 pid 去重，只计 1。"""
        run_proc = self.spawn_live_run()
        self.write_run(f"claude-{run_proc.pid}.json", {
            "pid": run_proc.pid, "role": "adversary",
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        })
        (self.crew / "dispatch-agents.json").write_text(json.dumps({
            "worker-1": {"role": "builder", "pane": "wR:p1"},
        }), encoding="utf-8")
        info = process_info(
            proc("bash", "bash", "-lc", "python3 crew-claude.py run x"),
            proc("python3", "python3", "crew-claude.py", "run", "x",
                 pid=run_proc.pid))
        result = cw.collect(
            crew_dir=self.crew,
            list_agents=lambda: [agent("worker-1", "done")],
            process_info=lambda _pane: info)
        self.assertEqual(1, result["active_count"])
        self.assertTrue(result["claudeRuns"][0]["merged_into_station"])
        text = cw.format_text(result)
        self.assertIn("headless 0", text)
        self.assertIn("已并入工位", text)

    def test_station_foreground_run_without_pid_sources_added(self):
        """P2-1 写死口径：取不到 pid 时各源相加、不去重。"""
        run_proc = self.spawn_live_run()
        self.write_run(f"claude-{run_proc.pid}.json", {
            "pid": run_proc.pid, "role": "adversary",
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        })
        (self.crew / "dispatch-agents.json").write_text(json.dumps({
            "worker-1": {"role": "builder", "pane": "wR:p1"},
        }), encoding="utf-8")
        info = process_info(
            proc("bash", "bash", "-lc", "python3 crew-claude.py run x"))
        result = cw.collect(
            crew_dir=self.crew,
            list_agents=lambda: [agent("worker-1", "done")],
            process_info=lambda _pane: info)
        self.assertEqual(2, result["active_count"])
        self.assertFalse(result["claudeRuns"][0]["merged_into_station"])

    def test_cli_json_exposes_claude_runs(self):
        run_proc = self.spawn_live_run()
        self.write_run(f"claude-{run_proc.pid}.json", {
            "pid": run_proc.pid, "role": "adversary",
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        })
        out = io.StringIO()
        with mock.patch.object(cw.herdr_cli, "agents", return_value=[]), \
             mock.patch.object(cw.herdr_cli, "pane_process_info",
                               return_value=process_info()), \
             redirect_stdout(out):
            code = ccw.main(["--crew-dir", str(self.crew), "--json"])
        self.assertEqual(ccw.EXIT_OK, code)
        parsed = json.loads(out.getvalue())
        self.assertEqual([run_proc.pid],
                         [run["pid"] for run in parsed["claudeRuns"]])
        self.assertEqual(1, parsed["active_count"])

    def test_cli_runs_unknown_returns_3(self):
        fake = {"checked_at": "?", "agents_ok": True, "workers": [],
                "active_count": 0, "unknown_count": 0, "stale_count": 0,
                "claudeRuns": [], "runs_unknown": True}
        out = io.StringIO()
        with mock.patch.object(ccw.crew_workers, "collect", return_value=fake), \
             redirect_stdout(out):
            code = ccw.main([])
        self.assertEqual(ccw.EXIT_UNKNOWN, code)


class CollectTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.crew = Path(self._tmp.name) / "crew"
        (self.crew / "inbox").mkdir(parents=True)
        (self.crew / "prompt-queue").mkdir()
        (self.crew / "dispatch-agents.json").write_text(json.dumps({
            "worker-1": {"role": "builder", "pane": "wR:p1"},
        }), encoding="utf-8")

    def test_collect_reads_files_and_herdr(self):
        (self.crew / "inbox" / "r1.json").write_text(json.dumps({
            "receipt_id": "r1", "from": "worker-1", "status": "done",
        }), encoding="utf-8")
        (self.crew / "prompt-queue" / "worker-1.json").write_text(json.dumps({
            "messages": [{"message": "x"}],
        }), encoding="utf-8")
        (self.crew / "prompt-queue" / "worker-1.json.inflight-abc").write_text(
            json.dumps({"messages": [{"message": "y"}, {"message": "z"}]}),
            encoding="utf-8")
        with mock.patch.object(cw.herdr_cli, "agents",
                               return_value=[agent("worker-1", "done")]), \
             mock.patch.object(cw.herdr_cli, "pane_process_info",
                               return_value=process_info()):
            result = cw.collect(crew_dir=self.crew)
        worker = result["workers"][0]
        self.assertEqual(worker["receipt_pending"], ["r1"])
        self.assertEqual(worker["in_flight"], 3)
        self.assertTrue(worker["active"])

    def test_format_text_active_only(self):
        result = cw.evaluate(
            registry={"w1": {"role": "builder", "pane": "p1"},
                      "w2": {"role": "builder", "pane": "p2"}},
            agents=[agent("w1", "idle", "p1"), agent("w2", "working", "p2")],
            receipts=[], read_ids=set(), queue_counts={},
            process_info=lambda _p: process_info())
        text = cw.format_text(result, active_only=True)
        self.assertIn("[+] w2", text)
        self.assertNotIn("[+] w1", text)
        self.assertIn("在跑 1", text)

    def test_cli_json_and_active(self):
        fake = {
            "checked_at": "2026-11-29T00:00:00Z", "agents_ok": True,
            "workers": [{
                "name": "w1", "pane": "p1", "role": "builder",
                "agent_status": "working", "background_shells": [],
                "background_unknown": False, "receipt_pending": [],
                "in_flight": 0, "active": True, "reasons": ["working"]}],
            "active_count": 1, "unknown_count": 0, "stale_count": 0,
        }
        out = io.StringIO()
        with mock.patch.object(ccw.crew_workers, "collect", return_value=fake), \
             redirect_stdout(out):
            code = ccw.main(["--json", "--active"])
        self.assertEqual(code, 0)
        parsed = json.loads(out.getvalue())
        self.assertEqual(parsed["active_count"], 1)

    def test_cli_agents_unavailable_returns_3(self):
        fake = {"checked_at": "?", "agents_ok": False, "workers": [],
                "active_count": 0, "unknown_count": 0, "stale_count": 0}
        out = io.StringIO()
        with mock.patch.object(ccw.crew_workers, "collect", return_value=fake), \
             redirect_stdout(out):
            code = ccw.main([])
        self.assertEqual(code, ccw.EXIT_UNKNOWN)


if __name__ == "__main__":
    unittest.main()
