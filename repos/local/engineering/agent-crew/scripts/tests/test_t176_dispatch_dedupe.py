#!/usr/bin/env python3
"""T176 A2：dispatch 投递去重与 done 即时转换。

覆盖：done_tasks 只收 status=done、queue 项同 task 命中判定、
flush 时同 task 已有 done 回执的排队项被丢弃（不重投）并记 queue-done-skip，
其它 task 正常投递；同 task+正文重复投递沿用 T135 去重（回归）。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import dispatch_dedupe as dd  # noqa: E402


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


dispatch = _load("dispatch_t176", "dispatch.py")


class DoneTasksTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="t176-dd-"))
        self.crew = self.tmp / "crew"
        self.inbox = self.crew / "inbox"
        self.inbox.mkdir(parents=True)

    def write(self, rid: str, task: str, status: str) -> None:
        (self.inbox / f"{rid}.json").write_text(json.dumps({
            "receipt_id": rid, "task": task, "status": status,
        }), encoding="utf-8")

    def test_only_done_tasks(self):
        self.write("r1", "T-1", "done")
        self.write("r2", "T-2", "blocked")
        self.write("r3", "T-3", "captain")
        self.assertEqual({"T-1"}, dd.done_tasks(self.crew))

    def test_missing_inbox_empty(self):
        self.assertEqual(set(), dd.done_tasks(self.tmp / "nope"))

    def test_queue_item_matches_task(self):
        done = {"T-1"}
        self.assertTrue(dd.queue_item_is_done({"task": "T-1"}, done))
        self.assertFalse(dd.queue_item_is_done({"task": "T-2"}, done))
        self.assertFalse(dd.queue_item_is_done({"task": ""}, done))


class FlushDoneSkipTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="t176-dd-flush-"))
        self.root = self.tmp / "proj"
        self.crew = self.root / ".git" / "crew"
        (self.crew / "inbox").mkdir(parents=True)
        (self.crew / "inbox" / "r-done.json").write_text(json.dumps({
            "receipt_id": "r-done", "task": "T-done", "status": "done",
        }), encoding="utf-8")
        self.queue = self.crew / "prompt-queue" / "worker-1.json"
        self.queue.parent.mkdir(parents=True)
        self.inflight = self.queue.with_name(self.queue.name + ".inflight-test")
        self.delivered: list[str] = []
        self._patches = []

    def tearDown(self) -> None:
        for name, original in self._patches:
            setattr(dispatch, name, original)

    def patch(self, name: str, value) -> None:
        self._patches.append((name, getattr(dispatch, name)))
        setattr(dispatch, name, value)

    def test_flush_skips_done_task(self):
        queued = [
            {"message": "继续 T-done", "task": "T-done", "receipt_required": True},
            {"message": "继续 T-live", "task": "T-live", "receipt_required": True},
        ]
        self.queue.write_text(json.dumps({"agent": "worker-1", "messages": queued}),
                              encoding="utf-8")
        self.patch("crew_dir", lambda root: self.crew)
        self.patch("_prompt_check_ctx", lambda *a, **k: "ctx 12%")
        self.patch("_prompt_check_focus", lambda *a, **k: False)
        self.patch("_prompt_check_approvals", lambda *a, **k: None)
        self.patch("_flush_deliver_one",
                   lambda args, info, note, root, item, focused, seen, compact=False:
                   (self.delivered.append(str(item.get("task"))) or True))
        args = SimpleNamespace(agent="worker-1", json=False)
        delivered, deferred = dispatch._flush_deliver_queue(
            args, {}, self.root, queued, self.inflight, self.queue)
        self.assertEqual(1, delivered)
        self.assertEqual(["T-live"], self.delivered)
        self.assertEqual([], deferred)
        rows = [json.loads(line) for line in
                (self.crew / "agent-log.jsonl").read_text(
                    encoding="utf-8").splitlines() if line.strip()]
        self.assertTrue(any(row.get("result") == "queue-done-skip"
                            and row.get("task") == "T-done" for row in rows), rows)


if __name__ == "__main__":
    unittest.main(verbosity=2)
