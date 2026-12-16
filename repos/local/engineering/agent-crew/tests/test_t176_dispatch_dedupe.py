#!/usr/bin/env python3
"""T176 A2：dispatch 投递去重与 done 即时转换。

P1-1 修复后口径：只有「同 task 且 done 回执 ts >= 排队项 ts」才丢弃排队项；
旧 done 不得吞掉后续新派单，缺 ts 保守投递。覆盖：
- done_tasks 只收 status=done 并取最新 ts；
- 时间边界（旧 done + 新排队 → 投递；新 done + 旧排队 → 跳过；缺 ts → 投递）；
- flush 时 done task 被丢弃并记 queue-done-skip，其它 task 正常投递。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

from crew_cli.dispatch import dedupe as dd  # noqa: E402


def _load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


dispatch = _load("dispatch_t176", "dispatch.py")
TS = dd.parse_ts


class DoneTasksTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="t176-dd-"))
        self.crew = self.tmp / "crew"
        self.inbox = self.crew / "inbox"
        self.inbox.mkdir(parents=True)

    def write(self, rid: str, task: str, status: str, ts: str) -> None:
        (self.inbox / f"{rid}.json").write_text(json.dumps({
            "receipt_id": rid, "task": task, "status": status, "ts": ts,
        }), encoding="utf-8")

    def test_only_done_tasks_latest_ts(self):
        self.write("r1", "T-1", "done", "2026-12-05T00:00:00Z")
        self.write("r2", "T-1", "done", "2026-12-05T02:00:00Z")
        self.write("r3", "T-2", "blocked", "2026-12-05T03:00:00Z")
        tasks = dd.done_tasks(self.crew)
        self.assertEqual({"T-1"}, set(tasks))
        self.assertEqual(TS("2026-12-05T02:00:00Z"), tasks["T-1"])

    def test_missing_inbox_empty(self):
        self.assertEqual({}, dd.done_tasks(self.tmp / "nope"))

    def test_queue_item_respects_time(self):
        done = {"T-1": TS("2026-12-05T01:00:00Z")}
        # done 晚于排队项 → 跳过
        self.assertTrue(dd.queue_item_is_done(
            {"task": "T-1", "ts": "2026-12-05T00:00:00Z"}, done))
        # 旧 done 不得吞新派单
        self.assertFalse(dd.queue_item_is_done(
            {"task": "T-1", "ts": "2026-12-05T02:00:00Z"}, done))
        # 缺 ts 保守投递
        self.assertFalse(dd.queue_item_is_done({"task": "T-1"}, done))
        self.assertFalse(dd.queue_item_is_done(
            {"task": "T-2", "ts": "2026-12-05T00:00:00Z"}, done))


class FlushDoneSkipTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="t176-dd-flush-"))
        self.root = self.tmp / "proj"
        self.crew = self.root / ".git" / "crew"
        (self.crew / "inbox").mkdir(parents=True)
        self.queue = self.crew / "prompt-queue" / "worker-1.json"
        self.queue.parent.mkdir(parents=True)
        self.inflight = self.queue.with_name(self.queue.name + ".inflight-test")
        self.delivered: list[str] = []
        self._patches = []
        self.write_done("2026-12-05T01:00:00Z")
        self.patch("crew_dir", lambda root: self.crew)
        self.patch("_prompt_check_ctx", lambda *a, **k: "ctx 12%")
        self.patch("_prompt_check_focus", lambda *a, **k: False)
        self.patch("_prompt_check_approvals", lambda *a, **k: None)
        self.patch("_flush_deliver_one",
                   lambda args, info, note, root, item, focused, seen, compact=False:
                   (self.delivered.append(str(item.get("task"))) or True))

    def tearDown(self) -> None:
        for name, original in self._patches:
            setattr(dispatch, name, original)

    def patch(self, name: str, value) -> None:
        self._patches.append((name, getattr(dispatch, name)))
        setattr(dispatch, name, value)

    def write_done(self, ts: str) -> None:
        (self.crew / "inbox" / "r-done.json").write_text(json.dumps({
            "receipt_id": "r-done", "task": "T-done", "status": "done",
            "ts": ts,
        }), encoding="utf-8")

    def flush(self, queued: list[dict]):
        self.queue.write_text(json.dumps({"agent": "worker-1", "messages": queued}),
                              encoding="utf-8")
        args = SimpleNamespace(agent="worker-1", json=False)
        return dispatch._flush_deliver_queue(
            args, {}, self.root, queued, self.inflight, self.queue)

    def test_flush_skips_task_with_newer_done(self):
        delivered, deferred = self.flush([
            {"message": "继续 T-done", "task": "T-done",
             "ts": "2026-12-05T00:30:00Z"},
            {"message": "继续 T-live", "task": "T-live",
             "ts": "2026-12-05T00:30:00Z"},
        ])
        self.assertEqual(1, delivered)
        self.assertEqual(["T-live"], self.delivered)
        self.assertEqual([], deferred)
        rows = [json.loads(line) for line in
                (self.crew / "agent-log.jsonl").read_text(
                    encoding="utf-8").splitlines() if line.strip()]
        self.assertTrue(any(row.get("result") == "queue-done-skip"
                            and row.get("task") == "T-done" for row in rows), rows)

    def test_old_done_does_not_swallow_new_dispatch(self):
        self.write_done("2026-01-01T00:00:00Z")
        delivered, _deferred = self.flush([
            {"message": "新派单 T-done", "task": "T-done",
             "ts": "2026-12-05T00:30:00Z"},
        ])
        self.assertEqual(1, delivered)
        self.assertEqual(["T-done"], self.delivered)


class FlushForceDedupeTest(unittest.TestCase):
    """T198：flush --force 命中 seen 仍投递并记 dedupe-force。"""

    def _run(self, force: bool):
        item = {"message": "继续 T-1", "task": "T-1", "receipt_required": False}
        digest = dispatch.message_digest(item["message"])
        seen = {digest: {"T-1"}}
        delivered: list[str] = []
        logs: list[dict] = []
        args = SimpleNamespace(agent="worker-1", force=force)
        with mock.patch.object(
                dispatch, "_prompt_deliver",
                side_effect=lambda *a, **k: delivered.append(a[5])), \
                mock.patch.object(
                    dispatch, "append_log",
                    side_effect=lambda _root, row: logs.append(row)):
            ok = dispatch._flush_deliver_one(
                args, {}, "ctx 12%", Path("/tmp"), item, False, seen)
        return ok, delivered, logs

    def test_force_seen_delivers_and_logs(self):
        ok, delivered, logs = self._run(force=True)
        self.assertTrue(ok)
        self.assertEqual(["继续 T-1"], delivered)
        self.assertTrue(any(row.get("result") == "dedupe-force" for row in logs))

    def test_no_force_seen_skips(self):
        ok, delivered, logs = self._run(force=False)
        self.assertFalse(ok)
        self.assertEqual([], delivered)
        self.assertFalse(any(row.get("result") == "dedupe-force" for row in logs))


if __name__ == "__main__":
    unittest.main(verbosity=2)
