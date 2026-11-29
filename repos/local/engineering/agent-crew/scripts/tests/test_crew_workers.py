#!/usr/bin/env python3
"""crew_workers.py / crew-workers.py 回归（T130：在跑工位三源判定）。

覆盖五类 fixture：working、done+后台 shell、done+未消费回执、unknown、
真空闲；另含在途任务、stale 注册、helm 排除、helper 进程过滤、CLI 输出。
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

_SCRIPTS = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("crew_workers", _SCRIPTS / "crew_workers.py")
cw = importlib.util.module_from_spec(_spec)
sys.modules["crew_workers"] = cw
_spec.loader.exec_module(cw)

_cli_spec = importlib.util.spec_from_file_location(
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


def proc(name: str, *argv: str) -> dict:
    return {"name": name, "argv": list(argv), "cmdline": " ".join(argv)}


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
