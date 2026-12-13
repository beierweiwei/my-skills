#!/usr/bin/env python3
"""需求9 P1/P2 回归：crew-ops 分层/参数/多流 handoff/默认 active。"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

spec = importlib.util.spec_from_file_location("crew_ops_under_test",
                                              SCRIPTS / "crew-ops.py")
ops = importlib.util.module_from_spec(spec)
sys.modules["crew_ops_under_test"] = ops
spec.loader.exec_module(ops)

spec2 = importlib.util.spec_from_file_location("crew_workers_cli",
                                               SCRIPTS / "crew-workers.py")
workers_cli = importlib.util.module_from_spec(spec2)
sys.modules["crew_workers_cli"] = workers_cli
spec2.loader.exec_module(workers_cli)


def run_ops(root: Path, *argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = ops.main(["--root", str(root), *argv])
    return code, out.getvalue(), err.getvalue()


class OpsLayeringTest(unittest.TestCase):
    def test_l0_map_under_1kb(self):
        text = ops._l0_map()
        self.assertLessEqual(len(text.encode("utf-8")), 1024)
        for group in ("agent", "task", "receipt", "handoff"):
            self.assertIn(group, text)

    def test_emit_cap_writes_pointer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = io.StringIO()
            with redirect_stdout(out):
                ops._emit("x" * 5000, 2048, "cap-test", root)
            self.assertIn("超帽", out.getvalue())
            files = list((root / ".scratch" / "crew-ops").glob("cap-test-*.txt"))
            self.assertEqual(1, len(files))
            out2 = io.StringIO()
            with redirect_stdout(out2):
                ops._emit("x" * 5000, 2048, "full-test", root, full=True)
            self.assertEqual(5001, len(out2.getvalue().encode("utf-8")))

    def test_no_section_argument(self):
        with self.assertRaises(SystemExit):
            ops.build_parser().parse_args(["task", "show", "T1", "--section", "x"])

    def test_unused_flags_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _, err = run_ops(Path(tmp), "task", "show", "T1", "--all")
            self.assertEqual(1, code)
            self.assertIn("不接受 --all", err)

    def test_priority_numeric_order(self):
        rows = [{"id": "a", "priority": "10"}, {"id": "b", "priority": "9"}]
        rows.sort(key=lambda row: ops._priority_key(row.get("priority")))
        self.assertEqual(["b", "a"], [row["id"] for row in rows])


class HandoffFlowTest(unittest.TestCase):
    def _flow(self, root: Path, name: str, marker: str) -> Path:
        flow = root / ".planning" / name
        flow.mkdir(parents=True)
        (flow / marker).write_text("x\n", encoding="utf-8")
        return flow

    def test_flow_markers_and_missing_handoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._flow(root, "release-2240", "task_plan.md")
            self._flow(root, "release-2244", "handoff-state.md")
            self._flow(root, "t87-review-rules", "plan.md")
            self._flow(root, "portfolio", "task_plan.md")
            flows = {path.name for path in ops._flow_dirs(root)}
            self.assertEqual({"release-2240", "release-2244", "t87-review-rules"},
                             flows)
            code, out, _ = run_ops(root, "handoff", "read")
            self.assertEqual(0, code)
            self.assertIn("缺 handoff 3", out)
            self.assertIn("release-2240 缺 handoff", out)

    def test_multi_flow_file_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("f1", "f2"):
                flow = self._flow(root, name, "task_plan.md")
                (flow / "handoff.md").write_text(
                    f"# {name}\n## 状态\n## 决策\n## 下一步\n## 阻塞\n## 指针\n",
                    encoding="utf-8")
            code, out, _ = run_ops(root, "handoff", "read", "--file")
            self.assertEqual(0, code)
            lines = [line for line in out.splitlines() if line.startswith("path:")]
            self.assertEqual(2, len(lines))

    def test_flow_traversal_rejected(self):
        for bad in ("../x", "/abs", "a/b", "Upper"):
            with self.assertRaises(ops.OpsError):
                ops._validate_flow(bad)
        self.assertEqual("release-2240", ops._validate_flow("release-2240"))


class ReceiptPreviewTest(unittest.TestCase):
    def test_pending_shows_first_20_and_pointer(self):
        rows = [{"receipt_id": f"r{i}", "status": "done", "kind": "work",
                 "from": "w", "task_id": "T", "summary": "s" * 80}
                for i in range(25)]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(ops, "_receipt_rows", return_value=rows):
                code, out, _ = run_ops(root, "receipt", "pending")
            self.assertEqual(0, code)
            self.assertIn("显示前 20", out)
            self.assertIn("其余 5 条", out)
            self.assertLessEqual(len(out.encode("utf-8")), 2048)
            files = list((root / ".scratch" / "crew-ops").glob(
                "receipt-pending-*.txt"))
            self.assertEqual(1, len(files))

    def test_scratch_cleanup_only_old_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / ".scratch" / "crew-ops"
            folder.mkdir(parents=True)
            old = folder / "old.txt"
            new = folder / "new.txt"
            old.write_text("old", encoding="utf-8")
            new.write_text("new", encoding="utf-8")
            stamp = time.time() - 8 * 86400
            os.utime(old, (stamp, stamp))
            keep = folder / "keep-dir"
            keep.mkdir()
            self.assertEqual(1, ops._cleanup_scratch(root))
            self.assertFalse(old.exists())
            self.assertTrue(new.exists())
            self.assertTrue(keep.exists())


class WorkersJsonTest(unittest.TestCase):
    def test_json_default_active_and_all_full(self):
        result = {
            "workers": [
                {"name": "a", "active": True},
                {"name": "b", "active": False},
            ],
            "claudeRuns": [], "active_count": 1,
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(workers_cli.crew_workers, "collect",
                                   return_value=result):
                out = io.StringIO()
                with redirect_stdout(out):
                    workers_cli.main(["--root", str(root), "--json"])
                data = json.loads(out.getvalue())
                self.assertEqual(["a"], [w["name"] for w in data["workers"]])
                out = io.StringIO()
                with redirect_stdout(out):
                    workers_cli.main(["--root", str(root), "--json", "--all"])
                data = json.loads(out.getvalue())
                self.assertEqual(["a", "b"], [w["name"] for w in data["workers"]])


if __name__ == "__main__":
    unittest.main(verbosity=2)
