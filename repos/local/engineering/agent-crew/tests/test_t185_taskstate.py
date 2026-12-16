#!/usr/bin/env python3
"""T185：任务状态表与派单前查重。"""

from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
_spec = _support.spec_from_file_location(
    "crew_taskstate", SCRIPTS / "crew_taskstate.py")
ts = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ts)


def _iso(delta_minutes: int = 0) -> str:
    value = datetime.now(timezone.utc) + timedelta(minutes=delta_minutes)
    return value.isoformat().replace("+00:00", "Z")


class TaskStateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        planning = self.root / ".planning" / "portfolio"
        planning.mkdir(parents=True)
        (self.root / ".crew" / "orchestration.json").parent.mkdir(parents=True, exist_ok=True)
        (self.root / ".crew" / "orchestration.json").write_text(
            json.dumps({"portfolioMatch": "*portfolio*"}), encoding="utf-8")
        (planning / "task_plan.md").write_text(
            "# Portfolio\n\n## Backlog\n"
            "| # | 目标 | P | 依赖 | 阻塞 |\n|---|---|---|---|---|\n"
            "| T1 | 在途任务 | P1 | - | - |\n"
            "| T9 | 已完成 | P1 | - | ✅ 已完成 |\n",
            encoding="utf-8")
        self.crew = self.root / ".crew" / "runtime"
        (self.crew / "inbox").mkdir(parents=True)
        self.log = self.crew / "agent-log.jsonl"
        self.log.write_text("\n".join([
            json.dumps({"ts": _iso(-5), "action": "prompt", "agent": "w1",
                        "task": "T1", "result": "ok",
                        "message_digest": "d1"}),
            json.dumps({"ts": _iso(-10), "action": "prompt", "agent": "w2",
                        "task": "T2", "result": "ok",
                        "message_digest": "d2"}),
            json.dumps({"ts": _iso(-1500), "action": "prompt", "agent": "w3",
                        "task": "T3", "result": "ok",
                        "message_digest": "d3"}),
        ]) + "\n", encoding="utf-8")
        receipt = {
            "receipt_id": "r-t2", "from": "w2", "runtime": "claude",
            "task": "T2", "status": "done", "ts": _iso(-1),
            "summary": "done",
        }
        (self.crew / "inbox" / "r-t2.json").write_text(
            json.dumps(receipt), encoding="utf-8")

    def test_in_flight_and_recent_done(self):
        active = ts.in_flight(self.crew)
        self.assertEqual(["T1"], [row["task"] for row in active])
        done = ts.recent_done(self.crew)
        self.assertEqual(["T2"], [row["task"] for row in done])

    def test_check_same_task(self):
        hits = ts.check(self.root, self.crew, task="T1")
        self.assertEqual("in-flight", hits[0]["source"])
        hits = ts.check(self.root, self.crew, task="T2")
        self.assertEqual("recent-done", hits[0]["source"])
        self.assertEqual([], ts.check(self.root, self.crew, task="T8"))

    def test_check_target_and_digest_without_task(self):
        hits = ts.check(self.root, self.crew, target="w1", digest="d1")
        self.assertEqual(1, len(hits))
        hits = ts.check(self.root, self.crew, target="w1", digest="other")
        self.assertEqual([], hits)

    def _append_prompt(self, agent: str, task: str, minutes: int) -> None:
        with self.log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "ts": _iso(minutes), "action": "prompt", "agent": agent,
                "task": task, "result": "ok",
                "message_digest": f"d-{agent}-{task}"}) + "\n")

    def _write_receipt(self, rid: str, agent: str, task: str,
                       minutes: int) -> None:
        (self.crew / "inbox" / f"{rid}.json").write_text(json.dumps({
            "receipt_id": rid, "from": agent, "runtime": "claude",
            "task": task, "status": "done", "ts": _iso(minutes),
            "summary": "done"}), encoding="utf-8")

    def test_task_none_matches_agent_receipt(self):
        self._append_prompt("w4", "", -5)
        self.assertIn("w4", [row["agent"] for row in ts.in_flight(self.crew)])
        self._write_receipt("r-w4", "w4", "T-other", -1)
        self.assertNotIn("w4", [row["agent"] for row in ts.in_flight(self.crew)])

    def test_empty_task_receipt_before_prompt_still_in_flight(self):
        self._append_prompt("w7", "", -5)
        self._write_receipt("r-w7-old", "w7", "T-old", -60)
        self.assertIn("w7", [row["agent"] for row in ts.in_flight(self.crew)])
        hits = ts.check(self.root, self.crew, target="w7", digest="d-w7-")
        self.assertEqual("in-flight", hits[0]["source"])

    def test_task_name_variant_matches(self):
        self._append_prompt("w5", "rules-batch", -5)
        self._write_receipt("r-w5", "w5", "rules-batch-T181-T186", -1)
        self.assertNotIn("w5", [row["agent"] for row in ts.in_flight(self.crew)])
        hits = ts.check(self.root, self.crew, task="rules-batch")
        self.assertEqual("recent-done", hits[0]["source"])

    def test_task_suffix_normalization(self):
        self.assertTrue(ts.task_matches("T181", "T181-T186"))
        self.assertTrue(ts.task_matches("rules-batch-r2", "rules-batch"))
        self.assertFalse(ts.task_matches("T18", "T181"))

    def test_in_flight_expires_after_ttl(self):
        self._append_prompt("w6", "T-expired", -180)
        self.assertNotIn("w6", [row["agent"] for row in ts.in_flight(self.crew)])
        rows = ts.in_flight(self.crew, ttl_minutes=300)
        self.assertIn("w6", [row["agent"] for row in rows])

    def test_todo_skips_terminal(self):
        self.assertEqual(["T1"], [row["id"] for row in ts.todo(self.root)])

    def test_cli_size_and_rc(self):
        proc = subprocess.run(
            [*_support.script_argv(SCRIPTS / "crew_taskstate.py"),
             "--root", str(self.root), "--task", "T1"],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertLessEqual(len(proc.stdout.encode("utf-8")), 2048)
        self.assertIn("命中 in-flight", proc.stdout)

    def _dispatch(self):
        spec = _support.spec_from_file_location(
            "dispatch_t185", SCRIPTS / "dispatch.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules["dispatch_t185"] = module
        spec.loader.exec_module(module)
        return module

    def test_dispatch_precheck_blocks_and_force_logs(self):
        # T235：查重真源改为发送方台账（_precheck_dispatch），不再读 agent-log。
        dispatch = self._dispatch()
        args = argparse.Namespace(
            force=False, kind="task", dedupe_key=None,
            allow_multi_target=False, reason="", supersedes="", files=None)
        dispatch._precheck_dispatch(args, self.root, "w1", "继续 T1", "T1")
        with self.assertRaises(dispatch.DispatchError) as ctx:
            dispatch._precheck_dispatch(args, self.root, "w2", "继续 T1", "T1")
        self.assertEqual(2, ctx.exception.code)
        self.assertIn("派单已拦", str(ctx.exception))
        args.force = True
        args.reason = "人工确认重派"
        dispatch._precheck_dispatch(args, self.root, "w2", "继续 T1", "T1")
        log = self.log.read_text(encoding="utf-8")
        self.assertIn("dispatch-dup-warn", log)


if __name__ == "__main__":
    unittest.main()
