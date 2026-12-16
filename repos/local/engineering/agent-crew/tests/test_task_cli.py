#!/usr/bin/env python3
"""crew-task.py 薄 CLI 用例：create/list/done/block/dep/ready。"""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
TASK = SCRIPTS / "crew-task.py"


class TaskCliTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True,
                       capture_output=True)

    def tearDown(self):
        self._tmp.cleanup()

    def cli(self, *args, check=True):
        proc = subprocess.run(
            [*_support.script_argv(TASK), "--root", str(self.root), *args],
            capture_output=True, text=True)
        if check and proc.returncode != 0:
            self.fail(f"exit {proc.returncode}: {proc.stderr or proc.stdout}")
        return proc

    def create(self, ident, **opts):
        args = ["create", ident]
        if "task_kind" not in opts:  # T237：新任务必须声明事项类别
            args.extend(["--task-kind", "feature"])
        for name, value in opts.items():
            args.extend(["--" + name.replace("_", "-"), str(value)])
        return self.cli(*args)

    def test_create_and_list(self):
        self.create("T1", title="alpha", priority="2", owner="s1")
        payload = json.loads(self.cli("list", "--json").stdout)
        self.assertEqual(payload[0]["id"], "T1")
        self.assertEqual(payload[0]["state"], "ready")
        self.assertEqual(payload[0]["title"], "alpha")
        text = self.cli("list").stdout
        self.assertIn("T1", text)
        self.assertIn("alpha", text)

    def test_create_idempotent(self):
        self.create("T1")
        self.create("T1")
        payload = json.loads(self.cli("list", "--json").stdout)
        self.assertEqual(len(payload), 1)

    def test_done_with_owner_and_evidence(self):
        self.create("T1", owner="s1")
        self.cli("start", "T1", "--owner", "s1")
        self.cli("done", "T1", "--evidence", "cmd:ok")
        payload = json.loads(self.cli("show", "T1", "--json").stdout)
        self.assertEqual(payload["state"], "done")
        self.assertIn("cmd:ok", payload["evidence"])

    def test_done_requires_evidence(self):
        self.create("T1", owner="s1")
        self.cli("start", "T1", "--owner", "s1")
        denied = self.cli("done", "T1", check=False)
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn("evidence", denied.stderr)

    def test_block_requires_reason(self):
        self.create("T1", owner="s1")
        self.cli("start", "T1", "--owner", "s1")
        denied = self.cli("block", "T1", check=False)
        self.assertNotEqual(denied.returncode, 0)
        self.cli("block", "T1", "--reason", "need:decision")
        payload = json.loads(self.cli("show", "T1", "--json").stdout)
        self.assertEqual(payload["state"], "blocked")
        self.assertEqual(payload["reason"], "need:decision")

    def test_dep_add_and_graph(self):
        self.create("T1")
        self.create("T2")
        self.cli("dep", "add", "T1", "T2")
        payload = json.loads(self.cli("show", "T1", "--json").stdout)
        self.assertEqual(payload["depends_on"], ["T2"])
        self.assertIn("T1 -> T2", self.cli("dep", "graph").stdout)

    def test_ready_order_by_priority(self):
        self.create("T1", priority="3")
        self.create("T2", priority="1")
        self.create("T3", priority="5")
        payload = json.loads(self.cli("ready", "--json").stdout)
        self.assertEqual([row["id"] for row in payload], ["T2", "T1", "T3"])


if __name__ == "__main__":
    unittest.main()
