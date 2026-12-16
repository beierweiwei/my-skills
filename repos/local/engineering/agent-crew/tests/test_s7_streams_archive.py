#!/usr/bin/env python3
"""S7 plan 语料治理：--streams 判定 + 孤儿流归档（dry-run/apply/INDEX）。

覆盖：
- 判定：Phase 非全 complete 或近 7 天 progress → active；全 complete 且最近活动
  超 30 天 → orphan；其余 uncertain；portfolio 不计入；活跃流拒绝归档。
- 归档：默认 dry-run 零写入；--apply 只移孤儿（task_plan/progress/findings），
  写 `.planning/_archive/INDEX.md`；活跃/待定不动；无删除、可回滚。

运行：python3 -m unittest tests/test_s7_streams_archive.py -v
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import _support  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"


def load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


ps = load("plan_status_s7", "plan-status.py")
pa = load("plan_archive_s7", "plan-archive.py")


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def stream_plan(status: str, next_step: str = "- [x] 已完成。") -> str:
    return ("# 流 plan\n\n## Goal\n目标。\n\n"
            f"## Next Step\n{next_step}\n\n"
            f"## Phases\n\n### Phase 1: 阶段\n**Status:** {status}\n")


def today(offset: int = 0) -> str:
    return (datetime.now() + timedelta(days=offset)).strftime("%Y-%m-%d")


class StreamRowsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        write(self.root / ".planning/active/task_plan.md", stream_plan("in_progress"))
        write(self.root / ".planning/active/progress.md",
              f"# Progress\n\n## 自动驾驶里程\n\n- {today()} 进行中。\n")
        write(self.root / ".planning/orphan/task_plan.md", stream_plan("complete"))
        write(self.root / ".planning/orphan/progress.md",
              f"# Progress\n\n## 自动驾驶里程\n\n- {today(-40)} 旧记录。\n")
        write(self.root / ".planning/uncertain/task_plan.md", stream_plan("complete"))
        write(self.root / ".planning/uncertain/progress.md",
              f"# Progress\n\n## 自动驾驶里程\n\n- {today(-10)} 近期记录。\n")
        write(self.root / ".planning/portfolio/task_plan.md", stream_plan("complete"))

    def rows(self, days: int = 30) -> dict[str, dict]:
        cfg = ps.load_config(self.root)
        plans = ps.load_plans(self.root)
        return {row["slug"]: row for row in ps.stream_rows(self.root, cfg, plans, days)}

    def test_decisions(self):
        rows = self.rows(30)
        self.assertEqual("active", rows["active"]["decision"])
        self.assertEqual("orphan", rows["orphan"]["decision"])
        self.assertEqual("uncertain", rows["uncertain"]["decision"])
        self.assertNotIn("portfolio", rows)

    def test_threshold_switch(self):
        self.assertEqual("uncertain", self.rows(60)["orphan"]["decision"])
        self.assertEqual("orphan", self.rows(7)["uncertain"]["decision"])

    def test_streams_cli_json(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = ps.main(["--root", str(self.root), "--streams", "--json"])
        self.assertEqual(0, rc)
        payload = json.loads(out.getvalue())
        self.assertEqual(3, len(payload["streams"]))
        self.assertEqual(1, payload["counts"]["orphan"])


class OrphanArchiveTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        write(self.root / ".planning/active/task_plan.md", stream_plan("in_progress"))
        write(self.root / ".planning/active/progress.md",
              f"# Progress\n\n- {today()} 进行中。\n")
        write(self.root / ".planning/orphan/task_plan.md", stream_plan("complete"))
        write(self.root / ".planning/orphan/progress.md", f"# Progress\n\n- {today(-40)} 旧。\n")
        write(self.root / ".planning/orphan/findings.md", "# Findings\n")

    def run_archive(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = pa.main(["--root", str(self.root), "--orphan-streams", *args])
        return rc, out.getvalue()

    def test_dry_run_moves_nothing(self):
        before = sorted(p.relative_to(self.root).as_posix()
                        for p in self.root.rglob("*") if p.is_file())
        rc, out = self.run_archive()
        self.assertEqual(0, rc, out)
        after = sorted(p.relative_to(self.root).as_posix()
                       for p in self.root.rglob("*") if p.is_file())
        self.assertEqual(before, after)
        self.assertIn("dry-run", out)
        self.assertFalse((self.root / ".planning/_archive").exists())

    def test_apply_moves_only_orphan_and_writes_index(self):
        rc, out = self.run_archive("--apply", "--owner", "tester")
        self.assertEqual(0, rc, out)
        archive = self.root / ".planning/_archive"
        self.assertTrue((archive / "orphan/task_plan.md").is_file())
        self.assertTrue((archive / "orphan/progress.md").is_file())
        self.assertTrue((archive / "orphan/findings.md").is_file())
        self.assertFalse((self.root / ".planning/orphan").exists())
        self.assertTrue((self.root / ".planning/active/task_plan.md").is_file())
        index = (archive / "INDEX.md").read_text(encoding="utf-8")
        self.assertIn("| orphan |", index)
        self.assertIn("complete", index)
        self.assertIn(".planning/orphan/", index)
        self.assertIn("回滚", out)  # dry-run 说明；apply 输出也保留回滚提示

    def test_apply_requires_owner(self):
        rc, out = self.run_archive("--apply")
        self.assertEqual(1, rc, out)
        self.assertFalse((self.root / ".planning/_archive").exists())

    def test_active_stream_not_moved_even_at_low_threshold(self):
        # 阈值 0 非法之外，用最小合法 1 天；活跃流仍按 Phase 非 complete 判定 active
        rc, out = self.run_archive("--apply", "--owner", "tester", "--orphan-days", "1")
        self.assertEqual(0, rc, out)
        self.assertTrue((self.root / ".planning/active/task_plan.md").is_file())

    def test_complete_but_open_next_step_not_moved(self):
        # T231：Phase 全完成但 Next Step 仍有未完成项 → 不算可归档（待办未清）。
        write(self.root / ".planning/open/task_plan.md",
              stream_plan("complete", "- [ ] 还有待办。"))
        write(self.root / ".planning/open/progress.md",
              f"# Progress\n\n- {today(-40)} 旧。\n")
        rc, out = self.run_archive("--apply", "--owner", "tester")
        self.assertEqual(0, rc, out)
        self.assertTrue((self.root / ".planning/open/task_plan.md").is_file())
        self.assertIn("Next Step 仍有未完成项", out)


if __name__ == "__main__":
    unittest.main()
