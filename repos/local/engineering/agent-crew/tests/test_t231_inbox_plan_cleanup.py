#!/usr/bin/env python3
"""T231：inbox 归档 + plan/运行目录定期清理。

覆盖：
- inbox：done+已读+超期归档；unread/blocked/captain 不动；游标损坏零归档；幂等；dry-run 零写。
- Backlog：完成且超期的 T 行归档；待办/⏸ 不动；按月分片；dry-run 零写。
- feedback：已转/已处理且超期归档；待复盘/近期不动。
- 单流：Phase 全完成且 Next Step 无未完成才归档；未完成不归档。
- 运行目录：compose TTL；日志 50/10MB 策略（测试用 1/0MB）；dry-run 零写。
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent


def load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cm = load("crew_msg_t231", "crew-msg.py")
ps = load("plan_status_t231", "plan-status.py")


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def old_ts(days: int = 40) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def run(main, argv: list[str]) -> tuple[int, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = main(argv)
    return rc, out.getvalue() + err.getvalue()


class InboxArchiveTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.crew = self.root / ".git" / "crew"
        self.inbox = self.crew / "inbox"
        self.inbox.mkdir(parents=True)

    def receipt(self, rid: str, status: str = "done", days: int = 40,
                read: bool = True) -> Path:
        path = self.inbox / f"{rid}.json"
        write(path, json.dumps({
            "receipt_id": rid, "from": "builder", "runtime": "claude",
            "task": "T-x", "status": status, "commit": "",
            "changed_files": [], "evidence": [], "work_slot": "",
            "findings": [], "summary": "x", "ts": old_ts(days),
        }, ensure_ascii=False))
        if read:
            self.mark_read(rid)
        return path

    def mark_read(self, rid: str) -> None:
        cursor = self.crew / "inbox-read-cursor.json"
        data = {"version": 1, "read": {}}
        if cursor.is_file():
            data = json.loads(cursor.read_text(encoding="utf-8"))
        data["read"][rid] = old_ts(1)
        write(cursor, json.dumps(data, ensure_ascii=False))

    def archive(self, *args: str) -> tuple[int, str]:
        return run(cm.main, ["archive", "--crew-dir", str(self.crew), *args])

    def test_dry_run_zero_write(self):
        self.receipt("done-old")
        before = sorted(p.as_posix() for p in self.crew.rglob("*"))
        rc, out = self.archive()
        self.assertEqual(0, rc, out)
        after = sorted(p.as_posix() for p in self.crew.rglob("*"))
        self.assertEqual(before, after)
        self.assertIn("dry-run", out)
        self.assertIn("候选 1 条", out)

    def test_apply_moves_only_done_read_old(self):
        done = self.receipt("done-old")
        self.receipt("processed-old", status="processed")
        self.receipt("done-new", days=1)
        self.receipt("done-unread", read=False)
        self.receipt("blocked-old", status="blocked")
        self.receipt("captain-old", status="captain")
        self.receipt("pending-old", status="pending")
        # 无 ts：无法证明超期，保留。
        no_ts = self.receipt("no-ts-old")
        data = json.loads(no_ts.read_text(encoding="utf-8"))
        data.pop("ts", None)
        write(no_ts, json.dumps(data, ensure_ascii=False))
        # invalid：损坏 JSON 一律不归档。
        write(self.inbox / "invalid-old.json", "{bad json")
        rc, out = self.archive("--apply")
        self.assertEqual(0, rc, out)
        target = self.inbox / "archive"
        archives = list(target.rglob("done-old.json"))
        self.assertEqual(1, len(archives), out)
        self.assertEqual(1, len(list(target.rglob("processed-old.json"))), out)
        for name in ("done-new", "done-unread", "blocked-old", "captain-old",
                     "pending-old", "no-ts-old", "invalid-old"):
            self.assertTrue((self.inbox / f"{name}.json").is_file(), name)
        self.assertFalse(done.exists())
        cursor = json.loads(
            (self.crew / "inbox-read-cursor.json").read_text(encoding="utf-8"))
        self.assertNotIn("done-old", cursor["read"])
        self.assertTrue((self.crew / "cleanup-log.jsonl").is_file())
        # 幂等：第二次无候选
        rc, out = self.archive("--apply")
        self.assertEqual(0, rc, out)
        self.assertIn("候选 0 条", out)

    def test_corrupt_cursor_archives_nothing(self):
        self.receipt("done-old")
        write(self.crew / "inbox-read-cursor.json", "{bad json")
        rc, out = self.archive("--apply")
        self.assertEqual(0, rc, out)
        self.assertTrue((self.inbox / "done-old.json").is_file())
        self.assertIn("fail-safe", out)


class PlanArchiveDoneTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.planning = self.root / ".planning"
        (self.planning / "portfolio").mkdir(parents=True)

    def run_ps(self, *args: str) -> tuple[int, str]:
        return run(ps.main, ["--root", str(self.root), *args])

    def test_backlog_archive_done_old_only(self):
        today = datetime.now().strftime("%Y-%m-%d")
        write(self.planning / "portfolio" / "task_plan.md", "\n".join([
            "# Task Plan", "", "## Goal", "", "- x", "", "## Backlog", "",
            "| # | 目标 | P | 依赖 | 阻塞 |",
            "|---|------|---|---|------|",
            "| T1 | 旧完成 | P1 | - | **已完成**（2026-01-01） |",
            "| T2 | 待办 | P1 | - | 待办 |",
            f"| T3 | 新完成 | P1 | - | **已完成**（{today}） |",
            "| T4 | 已完成但待 Captain | P1 | - | ⏸ 待 Captain（2026-01-01） |",
            "| T5 | 已完成但仍在途 | P1 | - | **已完成**（2026-01-01）；在途 |",
            "| T6 | 已完成但 blocked | P1 | - | **已完成**（2026-01-01）；blocked |",
            "",
        ]) + "\n")
        rc, out = self.run_ps("--archive-done", "--archive-scope", "backlog")
        self.assertEqual(0, rc, out)
        self.assertIn("dry-run", out)
        self.assertFalse((self.planning / "portfolio" / "_archive").exists())
        rc, out = self.run_ps("--archive-done", "--archive-scope", "backlog",
                              "--apply")
        self.assertEqual(0, rc, out)
        live = (self.planning / "portfolio" / "task_plan.md").read_text(
            encoding="utf-8")
        self.assertNotIn("T1 |", live)
        for kept in ("T2 |", "T3 |", "T4 |", "T5 |", "T6 |"):
            self.assertIn(kept, live, kept)
        archives = list((self.planning / "portfolio" / "_archive").glob(
            "backlog-*.md"))
        self.assertEqual(1, len(archives))
        first = archives[0].read_text(encoding="utf-8")
        self.assertIn("T1 |", first)
        self.assertNotIn("T5 |", first)
        self.assertNotIn("T6 |", first)
        self.assertTrue((self.planning / "_archive" / "cleanup-log.jsonl").is_file())
        # 幂等：再次 apply 无候选、归档不重复追加
        rc, out = self.run_ps("--archive-done", "--archive-scope", "backlog",
                              "--apply")
        self.assertEqual(0, rc, out)
        self.assertIn("无可归档条目", out)
        self.assertEqual(first, archives[0].read_text(encoding="utf-8"))

    def test_archive_read_failure_does_not_overwrite(self):
        # T231 P2-1：旧归档不可读时中止，严禁用新文本覆盖旧文件。
        target = (self.planning / "portfolio" / "_archive"
                  / "backlog-202601.md")
        write(target, "OLD-ARCHIVE")
        with mock.patch.object(Path, "read_text", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                ps._merge_archive_text(target, "NEW-ARCHIVE", "digest")
        self.assertEqual("OLD-ARCHIVE", target.read_text(encoding="utf-8"))

    def test_feedback_archive_closed_and_old_only(self):
        today = datetime.now().strftime("%Y-%m-%d")
        write(self.planning / "portfolio" / "feedback.md", "\n".join([
            "# 编排体系自学习反馈", "", "## 流程反馈（复盘信箱）", "",
            "| ID | 场景/问题 | 影响 | 建议（文件+条目） | 预判去向 | 上报者 | 日期 | 状态 | 去向 |",
            "|---|---|---|---|---|---|---|---|---|",
            "| FB-1 | 旧已转 | x | y | T9 | u | 2026-01-01 | 已转 T9 | T9 |",
            "| FB-2 | 待复盘 | x | y | T9 | u | 2026-01-01 | 待复盘 | - |",
            f"| FB-3 | 新已转 | x | y | T9 | u | {today} | 已转 T9 | T9 |",
            "",
        ]) + "\n")
        rc, out = self.run_ps("--archive-done", "--archive-scope", "feedback",
                              "--apply")
        self.assertEqual(0, rc, out)
        live = (self.planning / "portfolio" / "feedback.md").read_text(
            encoding="utf-8")
        self.assertNotIn("FB-1", live)
        self.assertIn("FB-2", live)
        self.assertIn("FB-3", live)
        archives = list((self.planning / "portfolio" / "_archive").glob(
            "feedback-*.md"))
        self.assertEqual(1, len(archives))
        self.assertIn("FB-1", archives[0].read_text(encoding="utf-8"))

    def test_streams_require_complete_and_no_open_next_step(self):
        old = (datetime.now() - timedelta(days=40)).strftime("%Y-%m-%d")
        for slug, next_step in (("done-stream", "- [x] 完成。"),
                                ("open-stream", "- [ ] 还有待办。")):
            write(self.planning / slug / "task_plan.md",
                  "# 流\n\n## Next Step\n"
                  f"{next_step}\n\n## Phases\n\n"
                  "### Phase 1: 阶段\n**Status:** complete\n")
            write(self.planning / slug / "progress.md",
                  f"# Progress\n\n## 自动驾驶里程\n\n- {old} 旧记录。\n")
        rc, out = self.run_ps("--archive-done", "--archive-scope", "streams",
                              "--apply")
        self.assertEqual(0, rc, out)
        archive = self.planning / "_archive"
        self.assertTrue((archive / "done-stream" / "task_plan.md").is_file())
        self.assertFalse((self.planning / "done-stream").exists())
        self.assertTrue((self.planning / "open-stream" / "task_plan.md").is_file())
        self.assertIn("Next Step 仍有未完成项", out)


class RuntimeCleanupTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.crew = Path(self._tmp.name) / ".git" / "crew"
        self.compose = self.crew / "compose"
        self.compose.mkdir(parents=True)

    def cleanup(self, *args: str) -> tuple[int, str]:
        return run(cm.main, ["cleanup", "--crew-dir", str(self.crew), *args])

    def test_compose_ttl_dry_run_then_apply(self):
        old = self.compose / "20200101T000000Z-old"
        old.mkdir()
        (old / "role.md").write_text("x", encoding="utf-8")
        now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        fresh = self.compose / f"{now}-fresh"
        fresh.mkdir()
        archived = self.compose / "_archive-20200101"
        archived.mkdir()
        rc, out = self.cleanup()
        self.assertEqual(0, rc, out)
        self.assertIn("dry-run", out)
        self.assertTrue(old.is_dir())
        rc, out = self.cleanup("--apply")
        self.assertEqual(0, rc, out)
        self.assertFalse(old.exists())
        self.assertTrue(fresh.is_dir())
        self.assertTrue(archived.is_dir())
        self.assertTrue((self.crew / "cleanup-log.jsonl").is_file())

    def test_log_sliding_window(self):
        # 小阈值模拟 50/10MB：>1MB 删最早部分，保留最新 0MB（测试用）。
        log = self.crew / "agent-log.jsonl"
        line = ('{"event":"x","pad":"' + "a" * 200 + '"}\n')
        body = line * 6000  # ≈1.2MB
        log.write_text(body, encoding="utf-8")
        before = log.stat().st_size
        rc, out = self.cleanup("--log-max-mb", "1", "--log-keep-mb", "0",
                               "--apply")
        self.assertEqual(0, rc, out)
        after = log.stat().st_size
        self.assertLess(after, before)
        self.assertIn("已轮转日志 1 个", out)
        self.assertIn("日志轮转", log.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
