#!/usr/bin/env python3
"""T184：交接包 ≤2KB + 回执批量核收汇总 ≤2KB。"""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402
from test_crew_msg import CrewDirTestBase, cm, make_receipt

SCRIPTS = Path(__file__).resolve().parent.parent


class HandoffPackTest(unittest.TestCase):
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
            "# Portfolio\n\n## Goal\n演示\n\n## Phases\n\n"
            "### Phase 1: 演示\n- owner: helm\n- [ ] 收回执\n"
            "**Status:** in_progress\n\n## Backlog\n"
            "| # | 目标 | P | 依赖 | 阻塞 |\n|---|---|---|---|---|\n"
            "| T1 | 演示待办 | P1 | - | - |\n",
            encoding="utf-8")
        crew = self.root / ".crew" / "runtime"
        crew.mkdir(parents=True, exist_ok=True)
        (crew / "guard.handoff").write_text(
            "phase=done\nresult=ok\nnew=helm-2\n", encoding="utf-8")
        (crew / "inbox").mkdir()
        for rid, status in (("r-done", "done"), ("r-blocked", "blocked")):
            cm.write_receipt(
                crew,
                make_receipt(receipt_id=rid, status=status,
                             ts="2026-12-06T00:00:00Z"),
                push=False)

    def test_handoff_pack_size_and_sections(self):
        proc = subprocess.run(
            [*_support.script_argv(SCRIPTS / "crew-read.py"), "handoff",
             "--root", str(self.root)],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertLessEqual(len(proc.stdout.encode("utf-8")), 2048)
        for section in ("## 活跃流", "## 待处置回执", "## 在途",
                        "## guard", "## 未决"):
            self.assertIn(section, proc.stdout)
        self.assertIn("guard done/ok", proc.stdout)

    def test_handoff_json_includes_text(self):
        proc = subprocess.run(
            [*_support.script_argv(SCRIPTS / "crew-read.py"), "handoff",
             "--root", str(self.root), "--json"],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(0, proc.returncode, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertIn("## 活跃流", payload["text"])
        self.assertLessEqual(payload["output_bytes"], 2048)


class DigestTest(CrewDirTestBase):
    def setUp(self):
        super().setUp()
        self.cursor = self.crew / "inbox-read-cursor.json"
        for index, (rid, status) in enumerate(
                (("d1", "done"), ("d2", "done"), ("b1", "blocked"))):
            cm.write_receipt(
                self.crew,
                make_receipt(receipt_id=rid, status=status,
                             task=f"T-{index}", ts=f"2026-12-06T00:00:0{index}Z"),
                push=False)

    def _run_digest(self, *extra):
        return self._run(["digest", "--crew-dir", str(self.crew), *extra])

    def _read_ids(self) -> set[str]:
        if not self.cursor.exists():
            return set()
        return set(json.loads(self.cursor.read_text(encoding="utf-8"))["read"])

    def test_digest_auto_acks_done_only(self):
        code, out, err = self._run_digest()
        self.assertEqual(0, code, err)
        self.assertIn("已核收 2 条", out + err)
        self.assertIn("blocked=1", out)
        self.assertIn("crew msg ack <id> --confirm", err)
        self.assertEqual({"d1", "d2"}, self._read_ids())

    def test_digest_no_ack_preview(self):
        code, out, err = self._run_digest("--no-ack")
        self.assertEqual(0, code, err)
        self.assertEqual(set(), self._read_ids())
        self.assertIn("done=2", out)

    def test_digest_size_cap(self):
        for index in range(20):
            cm.write_receipt(
                self.crew,
                make_receipt(receipt_id=f"x{index}", status="blocked",
                             task=f"T-X{index}", ts="2026-12-06T00:00:00Z"),
                push=False)
        code, out, err = self._run_digest("--no-ack")
        self.assertEqual(0, code, err)
        self.assertLessEqual(len(out.encode("utf-8")), 2048)


if __name__ == "__main__":
    unittest.main()
