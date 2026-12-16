#!/usr/bin/env python3
"""T67 收口：qoder 审批数据链从 `[permission-ask]` 日志迁到 segment 事件。

覆盖：
- segment `permission.requested/resolved` 按 tool_call_id 配对；
- 未解决→pending（含年龄/工具/预览）、已解决→空、乱序/多请求、坏行跳过；
- segment 优先于旧日志；segment 无权限事件/不可读时回退旧日志；
- pid → run_id → 同名 segment 映射；CLI 段文件入口 rc=0。
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "approval-segment-20261202.jsonl"
NOW = datetime(2026, 11, 13, 7, 0, 0, tzinfo=timezone.utc).timestamp()
SESSION = "a4e2f779-3a22-460f-8098-91ebccf00263"
RUN_ID = "2026-11-13T06-00-00-000+08-00-t67seg-p424242"
SLUG = "-home-wjj-projects-demo"


def load_script(module_name: str, filename: str):
    spec = _support.spec_from_file_location(module_name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


ca = load_script("crew_approvals_t67", "crew_approvals.py")


def write_file(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def legacy_ask(ts: str, call_id: str) -> str:
    return (f"{ts} INFO  debug.message [permission-ask] prompt tool=Bash "
            f'id={call_id} message="Allow Bash to run: echo legacy?" attribution=other')


def fixture_events() -> list[dict]:
    events = []
    for raw in FIXTURE.read_text(encoding="utf-8").splitlines():
        event = ca._segment_event(raw)
        if event is not None:
            events.append(event)
    return events


class SegmentParserTest(unittest.TestCase):
    def test_unresolved_requests_are_pending_with_age_and_preview(self):
        items, reason, has_events = ca.read_segment_approvals(FIXTURE, NOW)
        self.assertEqual("", reason)
        self.assertTrue(has_events)
        by_id = {item["call_id"]: item for item in items}
        self.assertEqual({"call_t67_open", "call_t67_question"}, set(by_id))
        self.assertEqual(1800, by_id["call_t67_open"]["age_seconds"])
        self.assertEqual("Bash", by_id["call_t67_open"]["tool"])
        self.assertIn("echo demo", by_id["call_t67_open"]["command_preview"])
        self.assertEqual("AskUserQuestion", by_id["call_t67_question"]["tool"])
        self.assertIn("Answer questions?", by_id["call_t67_question"]["command_preview"])

    def test_resolved_pair_and_orphan_resolve_are_not_pending(self):
        ids = {item["call_id"] for item in ca.read_segment_approvals(FIXTURE, NOW)[0]}
        self.assertNotIn("call_t67_closed", ids)
        self.assertNotIn("call_t67_orphan", ids)

    def test_out_of_order_lines_still_pair_by_seq(self):
        # 夹具中 resolved 行在 request 行之前，seq 才是逻辑顺序。
        ids = {item["call_id"] for item in ca.parse_segment_events(
            list(reversed(fixture_events())), NOW)}
        self.assertEqual({"call_t67_open", "call_t67_question"}, ids)

    def test_malformed_line_skipped_without_failing_batch(self):
        items, reason, _ = ca.read_segment_approvals(FIXTURE, NOW)
        self.assertEqual("", reason)
        self.assertEqual(2, len(items))

    def test_unreadable_segment_fail_soft(self):
        with tempfile.TemporaryDirectory() as raw:
            entries, reason, has_events = ca.read_segment_approvals(raw, NOW)
        self.assertEqual([], entries)
        self.assertTrue(reason)
        self.assertFalse(has_events)


class SegmentMappingTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name) / "qoder-home"
        self.segment = (self.home / "logs" / "sessions" / SLUG / SESSION
                        / "segments" / f"{RUN_ID}.jsonl")
        self.run_log = self.home / "logs" / "runs" / RUN_ID / "qodercli.log"

    def agent(self, *, session: str = SESSION) -> dict:
        entry = {"name": "worker-1", "pane_id": "wX:p1", "cwd": "/work"}
        if session:
            entry["agent_session"] = {"agent": "qodercli", "value": session}
        return entry

    def test_segment_events_preferred_over_legacy_log(self):
        write_file(self.segment, FIXTURE.read_text(encoding="utf-8"))
        write_file(self.run_log, legacy_ask("2026-11-13T06:40:00Z", "call_legacy") + "\n")
        items = ca.pending_approvals([self.agent()], NOW, qoder_home=self.home)
        self.assertEqual({"call_t67_open", "call_t67_question"},
                         {item["call_id"] for item in items})

    def test_segment_without_events_falls_back_to_legacy_log(self):
        write_file(self.segment, "{}\n")
        write_file(self.run_log, legacy_ask("2026-11-13T06:40:00Z", "call_legacy") + "\n")
        items = ca.pending_approvals([self.agent()], NOW, qoder_home=self.home)
        self.assertEqual(["call_legacy"], [item["call_id"] for item in items])

    def test_unreadable_segment_falls_back_to_legacy_log(self):
        self.segment.mkdir(parents=True)
        write_file(self.run_log, legacy_ask("2026-11-13T06:40:00Z", "call_legacy") + "\n")
        logs: list[str] = []
        items = ca.pending_approvals([self.agent()], NOW, qoder_home=self.home,
                                     log=logs.append)
        self.assertEqual(["call_legacy"], [item["call_id"] for item in items])
        self.assertTrue(any("segment 不可读" in line for line in logs))

    def test_pid_run_id_maps_to_same_named_segment(self):
        write_file(self.segment, "{}\n")
        write_file(self.run_log, "")
        write_file(self.run_log.parent / "manifest.json",
                   json.dumps({"run_id": RUN_ID, "pid": 424242}))
        found = ca.agent_segment(self.agent(session=""), qoder_home=self.home,
                                 now=NOW, process_info=lambda pane: 424242)
        self.assertEqual(self.segment, found)


class CliReplayTest(unittest.TestCase):
    def test_segment_file_entry_rc_zero(self):
        proc = subprocess.run(
            [*_support.script_argv(SCRIPTS / "crew_approvals.py"), str(FIXTURE)],
            text=True, capture_output=True, check=False,
        )
        self.assertEqual(0, proc.returncode, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertNotIn("error", payload)
        self.assertEqual({"call_t67_open", "call_t67_question"},
                         {item["call_id"] for item in payload["pending"]})


if __name__ == "__main__":
    unittest.main(verbosity=2)
