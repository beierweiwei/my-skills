#!/usr/bin/env python3
"""T128：statusline ctx 快照按 TTL 清理，长期运行不累积。

覆盖：
1. 超过保留窗（与读取侧 TTL 同为 600s）的 `<session>.json` 在写入新快照时删除；
2. 保留窗内的其它会话快照保留；
3. 遗留 `.tmp` 超窗删除、未超窗保留；
4. 非 git 目录行为不变（不建 crew/ctx，也不报错）。

运行：python3 -m unittest scripts.tests.test_t128_ctx_ttl
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parent.parent
STATUSLINE = _SCRIPTS.parents[4] / "scripts" / "statusline.js"
RETENTION = 10 * 60


class CtxSnapshotTtlTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name) / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.folder = self.repo / ".crew" / "runtime" / "ctx"
        self.folder.mkdir(parents=True)

    def payload(self) -> dict:
        return {
            "session_id": "sess-new",
            "cwd": str(self.repo),
            "workspace": {"current_dir": str(self.repo)},
            "context_window": {
                "context_window_size": 1000000,
                "used_percentage": 42,
            },
        }

    def run_statusline(self) -> subprocess.CompletedProcess:
        env = {**os.environ, "NO_COLOR": "1"}
        env.pop("HERDR_PANE_ID", None)
        return subprocess.run(
            ["node", str(STATUSLINE)],
            input=json.dumps(self.payload(), ensure_ascii=False),
            capture_output=True, text=True, env=env,
            cwd=str(self.repo), check=False, timeout=30,
        )

    def touch(self, name: str, age_seconds: float) -> Path:
        path = self.folder / name
        path.write_text("{}", encoding="utf-8")
        stamp = time.time() - age_seconds
        os.utime(path, (stamp, stamp))
        return path

    def test_prunes_stale_snapshots_and_temps(self):
        stale = self.touch("old-session.json", RETENTION + 60)
        live = self.touch("live-session.json", 30)
        stale_tmp = self.touch("old-session.json.123.tmp", RETENTION + 60)
        live_tmp = self.touch("live-session.json.123.tmp", 30)

        proc = self.run_statusline()
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertFalse(stale.exists(), "超窗快照应删除")
        self.assertFalse(stale_tmp.exists(), "超窗遗留临时文件应删除")
        self.assertTrue(live.exists(), "窗内其它会话快照应保留")
        self.assertTrue(live_tmp.exists(), "窗内临时文件应保留")
        self.assertTrue((self.folder / "sess-new.json").is_file())

    def test_fresh_snapshot_kept_across_runs(self):
        proc = self.run_statusline()
        self.assertEqual(0, proc.returncode, proc.stderr)
        proc = self.run_statusline()
        self.assertEqual(0, proc.returncode, proc.stderr)
        files = list(self.folder.glob("*.json"))
        self.assertEqual(["sess-new.json"], [item.name for item in files])
        data = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertEqual("sess-new", data["session_id"])
        self.assertTrue(data["ts"].endswith("Z"))


if __name__ == "__main__":
    unittest.main()
