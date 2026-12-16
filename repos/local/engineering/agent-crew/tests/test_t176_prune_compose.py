#!/usr/bin/env python3
"""T176 D 段：compose 快照保留策略（crew_reaper_compose）。

覆盖：最近 N 天保留、每角色最新 3 份保留、其余归档、dry-run 零写入、
apply 移动与幂等、入口 --prune-compose 文本/JSON。
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

from crew_cli.reaper import compose as pc  # noqa: E402

NOW = datetime(2026, 12, 5, 12, 0, 0, tzinfo=timezone.utc)


def make_run(compose: Path, stamp: str, role: str | None = "builder") -> Path:
    run = compose / stamp
    run.mkdir(parents=True)
    if role:
        (run / f"{role}.md").write_text("x\n", encoding="utf-8")
    return run


class PrunePlanTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="t176-compose-"))
        self.compose = self.tmp / "compose"
        self.compose.mkdir()

    def test_recent_days_kept(self):
        make_run(self.compose, "20261204T120000Z-a1", "builder")
        make_run(self.compose, "20261101T120000Z-b1", "builder")
        # b1 超 14 天但仍是 builder 最近 3 份之一 → 保留
        plan = pc.prune_plan(self.compose, keep_days=14, keep_per_role=3, now=NOW)
        self.assertIn("20261101T120000Z-b1", plan["keep"])

    def test_per_role_latest_three_kept(self):
        for index in range(5):
            make_run(self.compose, f"2026110{index + 1}T120000Z-b{index}", "builder")
        for index in range(4):
            make_run(self.compose, f"2026110{index + 1}T120000Z-r{index}", "runner")
        plan = pc.prune_plan(self.compose, keep_days=0, keep_per_role=3, now=NOW)
        # keep_days=0 时只留每角色最新 3 份
        builder_kept = [item for item in plan["keep"] if "T120000Z-b" in item]
        runner_kept = [item for item in plan["keep"] if "T120000Z-r" in item]
        self.assertEqual(3, len(builder_kept), plan)
        self.assertEqual(3, len(runner_kept), plan)
        self.assertEqual(6, len(plan["keep"]))

    def test_run_without_role_not_pruned_by_quota(self):
        # 无角色目录只按天数保留：keep_days=0 时进入归档；不因配额丢失判断
        make_run(self.compose, "20261101T120000Z-x1", role=None)
        plan = pc.prune_plan(self.compose, keep_days=0, keep_per_role=3, now=NOW)
        self.assertIn("20261101T120000Z-x1", plan["archive"])

    def test_archive_has_no_keep_overlap(self):
        make_run(self.compose, "20261101T120000Z-a", "builder")
        make_run(self.compose, "20261204T120000Z-b", "builder")
        plan = pc.prune_plan(self.compose, keep_days=14, keep_per_role=3, now=NOW)
        self.assertFalse(set(plan["keep"]) & set(plan["archive"]))

    def test_skips_archive_dirs(self):
        make_run(self.compose, "_archive-20261101", "builder")
        make_run(self.compose, "20261204T120000Z-a", "builder")
        plan = pc.prune_plan(self.compose, keep_days=14, keep_per_role=3, now=NOW)
        self.assertNotIn("_archive-20261101", plan["keep"] + plan["archive"])


class ApplyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="t176-compose-apply-"))
        self.compose = self.tmp / "compose"
        self.compose.mkdir()
        # 4 个超 14 天的 builder：配额只留最新 3 份（old4/old3/old2），old1 归档
        for day in (1, 2, 3, 4):
            make_run(self.compose, f"2026100{day}T120000Z-old{day}", "builder")
        make_run(self.compose, "20261204T120000Z-new", "builder")

    def test_dry_run_writes_nothing(self):
        plan = pc.prune_plan(self.compose, keep_days=14, keep_per_role=3, now=NOW)
        self.assertEqual(["20261001T120000Z-old1", "20261002T120000Z-old2"],
                         plan["archive"])
        result = pc.apply_plan(plan, self.compose, now=NOW, apply=False)
        self.assertEqual(0, result["moved"])
        self.assertTrue((self.compose / "20261001T120000Z-old1").is_dir())
        self.assertFalse((self.compose / "_archive-20261205").exists())

    def test_apply_moves_archive(self):
        plan = pc.prune_plan(self.compose, keep_days=14, keep_per_role=3, now=NOW)
        result = pc.apply_plan(plan, self.compose, now=NOW, apply=True)
        self.assertEqual(2, result["moved"])
        self.assertFalse((self.compose / "20261001T120000Z-old1").exists())
        self.assertTrue(
            (self.compose / "_archive-20261205" / "20261001T120000Z-old1").is_dir())
        self.assertTrue((self.compose / "20261204T120000Z-new").is_dir())

    def test_apply_idempotent(self):
        plan = pc.prune_plan(self.compose, keep_days=14, keep_per_role=3, now=NOW)
        pc.apply_plan(plan, self.compose, now=NOW, apply=True)
        plan2 = pc.prune_plan(self.compose, keep_days=14, keep_per_role=3, now=NOW)
        result = pc.apply_plan(plan2, self.compose, now=NOW, apply=True)
        self.assertEqual(0, result["moved"])


class CliTest(unittest.TestCase):
    def test_cli_dry_run_json(self):
        tmp = Path(tempfile.mkdtemp(prefix="t176-compose-cli-"))
        crew = tmp / ".git" / "crew"
        compose = crew / "compose"
        compose.mkdir(parents=True)
        make_run(compose, "20261101T120000Z-old", "builder")
        proc = subprocess.run(
            [*_support.script_argv(SCRIPTS / "crew-reaper.py"),
             "--root", str(tmp), "--crew-dir", str(crew),
             "--prune-compose", "--keep-days", "0", "--keep-per-role", "0",
             "--json"],
            capture_output=True, text=True,
        )
        self.assertEqual(0, proc.returncode, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["applied"] is False)
        self.assertIn("20261101T120000Z-old", payload["archive"])
        self.assertTrue((compose / "20261101T120000Z-old").is_dir())


if __name__ == "__main__":
    unittest.main(verbosity=2)
