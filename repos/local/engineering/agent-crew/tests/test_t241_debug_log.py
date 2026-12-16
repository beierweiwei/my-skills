#!/usr/bin/env python3
"""T241：debugger 调用日志开关（默认关；开启落 JSONL；不污染输出）。"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from crew_cli.core import config as crew_config  # noqa: E402


def run_ops(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [*_support.script_argv(SCRIPTS / "crew-ops.py"), "--root", str(root), *args],
        capture_output=True, text=True, check=False)


class DebugSwitchTest(unittest.TestCase):
    def make_root(self, tmp: str, debug: dict | None = None) -> Path:
        root = Path(tmp) / "repo"
        (root / ".planning").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        (root / ".crew" / "runtime").mkdir(parents=True)
        config = {"projectId": "probe"}
        if debug is not None:
            config["debug"] = debug
        (root / ".crew" / "orchestration.json").parent.mkdir(parents=True, exist_ok=True)
        (root / ".crew" / "orchestration.json").write_text(
            json.dumps(config), encoding="utf-8")
        return root

    def test_default_off_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.make_root(tmp)
            proc = run_ops(root, "task", "running")
            self.assertEqual(0, proc.returncode, proc.stderr)
            self.assertFalse((root / ".crew" / "runtime" / "debug.jsonl").exists())

    def test_enabled_logs_call_without_changing_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            off_root = self.make_root(f"{tmp}/off")
            on_root = self.make_root(f"{tmp}/on", {"enabled": True})
            off = run_ops(off_root, "task", "running")
            on = run_ops(on_root, "task", "running")
            self.assertEqual(off.stdout, on.stdout)
            self.assertEqual(off.returncode, on.returncode)
            log = on_root / ".crew" / "runtime" / "debug.jsonl"
            self.assertTrue(log.is_file())
            event = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
            self.assertEqual("crew ops", event["script"])
            self.assertEqual(0, event["rc"])
            self.assertIn("task", event["argv"])
            self.assertIn("running", event["argv"])
            self.assertIn("ts", event)
            self.assertIn("duration_ms", event)

    def test_custom_log_path_and_strict_bool(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.make_root(tmp, {"enabled": True, "logPath": "logs/dbg.jsonl"})
            proc = run_ops(root, "task", "running")
            self.assertEqual(0, proc.returncode, proc.stderr)
            self.assertTrue((root / "logs" / "dbg.jsonl").is_file())
            self.assertFalse(crew_config.debug_enabled({"debug": {"enabled": "yes"}}))
            self.assertFalse(crew_config.debug_enabled({"debug": {"enabled": 1}}))
            self.assertTrue(crew_config.debug_enabled({"debug": {"enabled": True}}))


if __name__ == "__main__":
    unittest.main()
