#!/usr/bin/env python3
"""T116：并发 flush 不把在途 inflight 当孤儿恢复。

覆盖：
1. owner pid 存活且租约内 → recover 跳过、文件保留、后到 flush 不重复投；
2. 租约过期（进程仍活）→ 按中断恢复并清 inflight；
3. owner pid 已退出 → 按中断恢复；
4. 文件名不可解析（旧格式）→ 仍按孤儿恢复，保持兼容。

运行：python3 -m unittest scripts.tests.test_t116_inflight_lease
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from crew_cli import dispatch as d  # noqa: E402


class InflightLeaseTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.crew = self.root / ".crew" / "runtime"
        self.queue_dir = self.crew / "prompt-queue"
        self.queue_dir.mkdir(parents=True)

    def queue_file(self) -> Path:
        return self.queue_dir / "w-1.json"

    def write_inflight(self, pid: int | str, time_ns: int | str,
                       message: str = "A") -> Path:
        path = self.queue_dir / f"w-1.json.inflight-{pid}-{time_ns}"
        path.write_text(json.dumps({
            "agent": "w-1",
            "messages": [{"message": message, "task": "T1",
                          "ts": "2026-11-30T10:00:00Z"}],
        }, ensure_ascii=False), encoding="utf-8")
        return path

    def queued_messages(self) -> list[str]:
        data = json.loads(self.queue_file().read_text(encoding="utf-8"))
        return [item["message"] for item in data["messages"]]

    def test_active_owner_not_recovered(self):
        path = self.write_inflight(os.getpid(), time.time_ns())
        self.assertEqual(0, d.recover_prompt_inflight(self.root, "w-1"))
        self.assertTrue(path.exists())
        self.assertFalse(self.queue_file().exists())

    def test_expired_lease_recovers(self):
        old_ns = int((time.time() - d.PROMPT_INFLIGHT_LEASE_SECONDS - 60) * 1e9)
        path = self.write_inflight(os.getpid(), old_ns)
        self.assertEqual(1, d.recover_prompt_inflight(self.root, "w-1"))
        self.assertFalse(path.exists())
        self.assertEqual(["A"], self.queued_messages())

    def test_dead_pid_recovers(self):
        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        proc.wait(timeout=10)
        path = self.write_inflight(proc.pid, time.time_ns())
        self.assertEqual(1, d.recover_prompt_inflight(self.root, "w-1"))
        self.assertFalse(path.exists())
        self.assertEqual(["A"], self.queued_messages())

    def test_oversized_pid_does_not_raise_and_recovers(self):
        """超大 pid：pid_alive 吞 OverflowError，按死 owner 恢复，队列不卡。"""
        huge_pid = "1" + "0" * 30
        path = self.write_inflight(huge_pid, time.time_ns())
        self.assertEqual(1, d.recover_prompt_inflight(self.root, "w-1"))
        self.assertFalse(path.exists())
        self.assertEqual(["A"], self.queued_messages())
        self.assertTrue(self.queue_file().exists())

    def test_legacy_unparsable_inflight_recovers(self):
        path = self.write_inflight("abc", "def")
        self.assertEqual(1, d.recover_prompt_inflight(self.root, "w-1"))
        self.assertFalse(path.exists())
        self.assertEqual(["A"], self.queued_messages())

    def test_second_flush_skips_inflight_owned_by_live_process(self):
        path = self.write_inflight(os.getpid(), time.time_ns())
        args = Namespace(agent="w-1", json=False, flush=True)
        with mock.patch.object(d, "run_herdr") as run:
            rc = d._prompt_flush(
                args, self.root, {"role": "builder", "runtime": "claude"})
        self.assertEqual(0, rc)
        run.assert_not_called()
        self.assertTrue(path.exists(), "在途认领不得被后到 flush 清掉")


if __name__ == "__main__":
    unittest.main()
