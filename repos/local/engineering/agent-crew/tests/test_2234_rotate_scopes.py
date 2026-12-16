#!/usr/bin/env python3
"""2.2.34 工单 02：portfolio 三台账 rotate（progress / task_plan / feedback）。

覆盖：
A. 作用域：缺省仍只轮转 progress（现有行为不变）；--rotate-scope task_plan|feedback|
   all 选择范围；--rotate-scope 必须与 --rotate 连用。
B. task_plan：`## 最近完成` 保留最近 N 条、旧条移出；已完成 Phase 只保留
   标题/plan/owner/Status 骨架，明细移出；Next Step/Backlog/Decisions/Deviation
   逐字保留；指针行以 `> ` 开头。
C. feedback：状态为已闭环/已改/已归档的表格行移出；待复盘行（含去向/正文提到
   「已闭环」的行）必须保留；表头与其余章节不动。
D. 守恒 / dry-run 零写入 / 幂等 / flock 冲突 rc=2 / live 写入失败不改 live /
   同日二次归档以 `---` 追加不覆盖。
fixture 全部为中性占位内容，不含业务词。
"""

from __future__ import annotations

import contextlib
import fcntl
import importlib.util
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

_SPEC_PATH = Path(__file__).resolve().parent.parent / "plan-status.py"
_spec = _support.spec_from_file_location("plan_status_rotate_scopes", _SPEC_PATH)
ps = importlib.util.module_from_spec(_spec)
sys.modules["plan_status_rotate_scopes"] = ps  # dataclass 注解解析需要模块已注册
_spec.loader.exec_module(ps)


# —— 夹具 ——

def make_repo(tmp: Path, *, progress: str | None = None, task_plan: str | None = None,
              feedback: str | None = None) -> Path:
    root = tmp / "repo"
    portfolio = root / ".planning/portfolio"
    portfolio.mkdir(parents=True)
    if progress is not None:
        (portfolio / "progress.md").write_text(progress, encoding="utf-8")
    if task_plan is not None:
        (portfolio / "task_plan.md").write_text(task_plan, encoding="utf-8")
    if feedback is not None:
        (portfolio / "feedback.md").write_text(feedback, encoding="utf-8")
    return root


def progress_body(entries: list[tuple[str, str]]) -> str:
    lines = ["# Progress", "", "## 自动驾驶里程", ""]
    for day, text in entries:
        lines.append(f"- {day} {text}")
    return "\n".join(lines) + "\n"


def numbered_entries(n: int) -> list[tuple[str, str]]:
    return [(f"2026-11-{(i % 28) + 1:02d}", f"条目 {i:03d}") for i in range(1, n + 1)]


def task_plan_body(recent: int = 6, completed_detail: bool = True,
                   completed_status: str = "complete") -> str:
    lines = [
        "# Task Plan", "", "## Goal", "组合目标。", "",
        "## Next Step", "- 推进甲（NEXT-STEP-甲）。", "- 推进乙（NEXT-STEP-乙）。", "",
        "## 最近完成", "",
    ]
    for i in range(1, recent + 1):
        lines.append(f"- [x] 完成 {i:02d} — 2026-11-{i:02d}")
    lines += ["", "## Phases", ""]
    lines += [
        "### Phase 1: 旧阶段",
        "- plan: `.planning/s1/task_plan.md`",
        "- owner: owner-a",
    ]
    if completed_detail:
        lines += ["- [x] 明细甲", "- [x] 明细乙", "  续行明细丙"]
    lines += [f"**Status:** {completed_status}", ""]
    lines += [
        "### Phase 2: 活跃阶段",
        "- plan: `.planning/s2/task_plan.md`",
        "- owner: owner-b",
        "- [ ] 进行中明细",
        "**Status:** in_progress", "",
    ]
    lines += [
        "## Backlog", "", "| # | 目标 |", "|---|---|", "| C01 | 待拍板事项 |", "",
        "## Decisions Made", "", "- 决策一（DECISION-未落盘）", "",
        "## Deviation", "", "- 偏差一（DEVIATION-保留）", "",
    ]
    return "\n".join(lines) + "\n"


def feedback_body(closed: int = 4, pending: int = 2) -> str:
    lines = [
        "# 编排体系自学习反馈", "",
        "> 信箱说明。", "",
        "## 流程反馈（复盘信箱）", "",
        "| ID | 场景/问题 | 影响 | 建议（文件+条目） | 预判去向 | 上报者 | 日期 | 状态 | 去向 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for i in range(1, closed + 1):
        lines.append(
            f"| FB-{i:03d} | 已处理问题 {i} | 影响 {i} | 改脚本 | 改脚本 | helm "
            f"| 2026-11-0{i} | 已闭环 | 已改 scripts/x.py |")
    for i in range(1, pending + 1):
        n = closed + i
        lines.append(
            f"| FB-{n:03d} | 待办问题 {n} | 影响 {n} | 改脚本 | 改脚本（待复盘） | helm "
            f"| 2026-11-1{i} | 待复盘 |  |")
    lines += [
        "",
        "## Bug 工单（历史，只读）", "",
        "| ID | 标题 | 状态 |", "|---|---|---|", "| BUG-001 | 历史缺陷 | closed |", "",
        "## 历史叙事（只读）", "", "### F-001 历史条目", "", "- 叙事正文（NARRATIVE-保留）", "",
    ]
    return "\n".join(lines) + "\n"


def snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
    """文件内容 + mtime 快照；flock 锁文件按设计常驻，不计入「零写入」断言。"""
    return {
        p.relative_to(root).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in sorted(root.rglob("*"))
        if p.is_file() and p.name != ".plan-rotate.lock"
    }


class _TmpRepoTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def _run(self, root: Path, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = ps.main(["--root", str(root), "--rotate", *args])
        return rc, out.getvalue(), err.getvalue()

    def _read(self, root: Path, name: str) -> str:
        return (root / ".planning/portfolio" / name).read_text(encoding="utf-8")

    def _archives(self, root: Path, prefix: str) -> list[Path]:
        d = root / ".planning/_archive"
        return sorted(d.glob(f"{prefix}-*.md")) if d.is_dir() else []


# —— A. 作用域 ——

class ScopeTest(_TmpRepoTest):
    def _full_repo(self) -> Path:
        return make_repo(self.tmp, progress=progress_body(numbered_entries(6)),
                         task_plan=task_plan_body(), feedback=feedback_body())

    def test_default_scope_is_progress_only(self):
        repo = self._full_repo()
        before = snapshot(repo)
        rc, out, err = self._run(repo, "--keep", "3")
        self.assertEqual(rc, 0, err)
        self.assertIn("progress", out)
        self.assertNotIn("task_plan", out)
        self.assertNotIn("feedback", out)
        self.assertEqual(snapshot(repo), before)

    def test_scope_without_rotate_rejected(self):
        repo = self._full_repo()
        before = snapshot(repo)
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = ps.main(["--root", str(repo), "--rotate-scope", "all"])
        self.assertEqual(rc, 1)
        self.assertIn("--rotate", err.getvalue())
        self.assertEqual(snapshot(repo), before)

    def test_all_scope_dry_run_reports_three_and_zero_write(self):
        repo = self._full_repo()
        before = snapshot(repo)
        rc, out, err = self._run(repo, "--rotate-scope", "all", "--keep", "3")
        self.assertEqual(rc, 0, err)
        for needle in ("progress", "task_plan", "feedback"):
            self.assertIn(needle, out)
        self.assertIn("dry-run", out)
        self.assertEqual(snapshot(repo), before)
        self.assertFalse((repo / ".planning/_archive").exists())

    def test_help_documents_scope(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit) as cm:
                ps.main(["--help"])
        self.assertEqual(cm.exception.code, 0)
        text = out.getvalue()
        for token in ("--rotate-scope", "task_plan", "feedback", "all"):
            self.assertIn(token, text)

    def test_missing_selected_file_rejected(self):
        root = make_repo(self.tmp, progress=progress_body(numbered_entries(3)))
        rc, _out, err = self._run(root, "--rotate-scope", "feedback")
        self.assertEqual(rc, 1)
        self.assertIn("feedback", err)


# —— B. task_plan ——

class TaskPlanRotateTest(_TmpRepoTest):
    def test_dry_run_zero_write(self):
        repo = make_repo(self.tmp, task_plan=task_plan_body())
        before = snapshot(repo)
        rc, out, err = self._run(repo, "--rotate-scope", "task_plan", "--keep", "3")
        self.assertEqual(rc, 0, err)
        self.assertIn("最近完成", out)
        self.assertIn("task_plan", out)
        self.assertIn("dry-run", out)
        self.assertEqual(snapshot(repo), before)

    def test_apply_archives_old_recent_and_completed_details(self):
        repo = make_repo(self.tmp, task_plan=task_plan_body())
        source = self._read(repo, "task_plan.md")
        source_sha = ps.hashlib.sha256(source.encode("utf-8")).hexdigest()
        rc, out, err = self._run(repo, "--rotate-scope", "task_plan", "--keep", "3", "--apply")
        self.assertEqual(rc, 0, err)
        live = self._read(repo, "task_plan.md")

        # 最近完成：保留文件前 3 条（最近约定在顶部），旧 3 条移出
        for keep in ("完成 01", "完成 02", "完成 03"):
            self.assertIn(keep, live)
        for moved in ("完成 04", "完成 05", "完成 06"):
            self.assertNotIn(moved, live)
        # 已完成 Phase：标题/plan/owner/Status 骨架保留，明细移出
        self.assertIn("### Phase 1: 旧阶段", live)
        self.assertIn("- plan: `.planning/s1/task_plan.md`", live)
        self.assertIn("- owner: owner-a", live)
        self.assertIn("**Status:** complete", live)
        for detail in ("明细甲", "明细乙", "续行明细丙"):
            self.assertNotIn(detail, live)
        # 活跃 Phase 原样保留
        self.assertIn("### Phase 2: 活跃阶段", live)
        self.assertIn("- [ ] 进行中明细", live)
        self.assertIn("**Status:** in_progress", live)
        # 红线区逐字保留
        for needle in ("NEXT-STEP-甲", "NEXT-STEP-乙", "| C01 | 待拍板事项 |",
                       "DECISION-未落盘", "DEVIATION-保留"):
            self.assertIn(needle, live)

        # 指针行以 `> ` 开头且指向归档
        archives = self._archives(repo, "portfolio-task_plan")
        self.assertEqual(len(archives), 1)
        pointers = [l for l in live.splitlines() if l.startswith("> ") and "归档" in l]
        self.assertEqual(len(pointers), 2)  # 最近完成 + Phases 各一行
        for p in pointers:
            self.assertIn(archives[0].name, p)

        # 归档正文逐字含被移内容 + 头字段
        text = archives[0].read_text(encoding="utf-8")
        for moved in ("完成 04", "完成 05", "完成 06", "明细甲", "明细乙", "  续行明细丙"):
            self.assertIn(moved, text)
        self.assertIn("> 来源：`.planning/portfolio/task_plan.md`", text)
        self.assertIn(f"> 源文件归档前 sha256：{source_sha}", text)
        self.assertIn("> 操作角色：", text)

        # 守恒：最近完成条目 3(live)+3(归档)=6；已完成阶段明细 3 行进归档
        live_recent = [l for l in live.splitlines() if l.startswith("- [x] 完成")]
        self.assertEqual(len(live_recent), 3)
        self.assertEqual(text.count("- [x] 完成"), 3)
        self.assertEqual(3 + 3, 6)
        self.assertIn("明细归档", text)

    def test_nothing_to_archive_zero_write(self):
        repo = make_repo(self.tmp, task_plan=task_plan_body(
            recent=2, completed_detail=False, completed_status="in_progress"))
        before = snapshot(repo)
        rc, out, err = self._run(repo, "--rotate-scope", "task_plan", "--keep", "3", "--apply")
        self.assertEqual(rc, 0, err)
        self.assertIn("无需轮转", out)
        self.assertEqual(snapshot(repo), before)

    def test_board_recent_count_ignores_archive_pointer(self):
        repo = make_repo(self.tmp, task_plan=task_plan_body(recent=12))
        rc, _out, err = self._run(repo, "--rotate-scope", "task_plan", "--keep", "10", "--apply")
        self.assertEqual(rc, 0, err)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(ps.main(["--root", str(repo), "--board"]), 0)
        # live 保留 10 条 → 看板展示 5 条 + 「另有 5 条」；归档指针行不得计入
        self.assertIn("另有 5 条", out.getvalue())

    def test_second_apply_idempotent_with_completed_last_phase(self):
        # Phases 节以已完成阶段收尾：归档指针落在该块尾部，二次轮转不得把它当明细再移出
        body = (
            "# Task Plan\n\n## Next Step\n- 推进甲。\n\n## 最近完成\n- [x] 完成 01\n\n"
            "## Phases\n\n### Phase 1: 收尾段\n- plan: `.planning/s1/task_plan.md`\n"
            "- [x] 明细甲\n**Status:** complete\n")
        repo = make_repo(self.tmp, task_plan=body)
        self.assertEqual(
            self._run(repo, "--rotate-scope", "task_plan", "--keep", "10", "--apply")[0], 0)
        before = snapshot(repo)
        rc, out, err = self._run(repo, "--rotate-scope", "task_plan", "--keep", "10", "--apply")
        self.assertEqual(rc, 0, err)
        self.assertIn("无需轮转", out)
        self.assertEqual(snapshot(repo), before)
        live = self._read(repo, "task_plan.md")
        self.assertIn("归档", live)  # 指针仍在 live
        archive = self._archives(repo, "portfolio-task_plan")[0].read_text(encoding="utf-8")
        self.assertEqual(archive.count("源文件归档前 sha256："), 1)  # 同批未二次追加

    def test_second_apply_idempotent(self):
        repo = make_repo(self.tmp, task_plan=task_plan_body())
        self.assertEqual(
            self._run(repo, "--rotate-scope", "task_plan", "--keep", "3", "--apply")[0], 0)
        before = snapshot(repo)
        rc, out, err = self._run(repo, "--rotate-scope", "task_plan", "--keep", "3", "--apply")
        self.assertEqual(rc, 0, err)
        self.assertIn("无需轮转", out)
        self.assertEqual(snapshot(repo), before)

    def test_live_write_failure_keeps_live(self):
        repo = make_repo(self.tmp, task_plan=task_plan_body())
        source = self._read(repo, "task_plan.md")
        real_replace = os.replace

        def fake_replace(src, dst):
            if Path(dst).name == "task_plan.md":
                raise OSError("模拟 rename 失败")
            return real_replace(src, dst)

        with mock.patch.object(ps.os, "replace", side_effect=fake_replace):
            rc, _out, err = self._run(
                repo, "--rotate-scope", "task_plan", "--keep", "3", "--apply")
        self.assertEqual(rc, 1)
        self.assertIn("task_plan", err)
        self.assertEqual(self._read(repo, "task_plan.md"), source)

    def test_keep_below_one_rejected(self):
        repo = make_repo(self.tmp, task_plan=task_plan_body())
        before = snapshot(repo)
        rc, _out, err = self._run(repo, "--rotate-scope", "task_plan", "--keep", "0", "--apply")
        self.assertEqual(rc, 1)
        self.assertIn("--keep 必须 ≥1", err)
        self.assertEqual(snapshot(repo), before)


# —— C. feedback ——

class FeedbackRotateTest(_TmpRepoTest):
    def test_apply_archives_closed_keeps_pending(self):
        repo = make_repo(self.tmp, feedback=feedback_body(closed=4, pending=2))
        rc, out, err = self._run(repo, "--rotate-scope", "feedback", "--apply")
        self.assertEqual(rc, 0, err)
        live = self._read(repo, "feedback.md")

        for i in range(1, 5):
            self.assertNotIn(f"FB-{i:03d} | 已处理问题 {i}", live)
        for i in (5, 6):
            self.assertIn(f"FB-{i:03d} | 待办问题 {i}", live)
        # 表头/分隔线与其他章节不动
        self.assertIn("| ID | 场景/问题 | 影响 |", live)
        self.assertIn("## Bug 工单（历史，只读）", live)
        self.assertIn("BUG-001", live)
        self.assertIn("NARRATIVE-保留", live)

        archives = self._archives(repo, "portfolio-feedback")
        self.assertEqual(len(archives), 1)
        text = archives[0].read_text(encoding="utf-8")
        for i in range(1, 5):
            self.assertIn(f"FB-{i:03d} | 已处理问题 {i}", text)
        self.assertNotIn("FB-005", text)
        self.assertIn("> 来源：`.planning/portfolio/feedback.md`", text)

        # 守恒：归档 4 行 + live 2 行 == 轮转前 6 行
        self.assertEqual(text.count("| FB-"), 4)
        self.assertEqual(live.count("| FB-"), 2)

    def test_pending_row_mentioning_closed_marker_stays(self):
        body = feedback_body(closed=1, pending=1).replace(
            "| 待复盘 |  |", "| 待复盘 | 历史已闭环但需复查 |")
        repo = make_repo(self.tmp, feedback=body)
        rc, _out, err = self._run(repo, "--rotate-scope", "feedback", "--apply")
        self.assertEqual(rc, 0, err)
        live = self._read(repo, "feedback.md")
        self.assertIn("FB-002 | 待办问题 2", live)  # 状态列为待复盘：不得归档

    def test_closed_row_outside_section_archived_fenced_example_kept(self):
        body = feedback_body(closed=1, pending=1) + (
            "\n## F-009 历史叙事\n\n- 叙事行（NARRATIVE）\n\n"
            "| FB-098 | 章节外已处理 | 影响 | 建议 | 预判 | helm | 2026-11-20 | 已闭环 | 已改 |\n"
            "\n```\n| FB-099 | 代码块示例 | 影响 | 建议 | 预判 | helm | 2026-11-20 | 已闭环 | 已改 |\n```\n")
        repo = make_repo(self.tmp, feedback=body)
        rc, _out, err = self._run(repo, "--rotate-scope", "feedback", "--apply")
        self.assertEqual(rc, 0, err)
        live = self._read(repo, "feedback.md")
        self.assertNotIn("FB-098", live)
        self.assertIn("FB-099", live)  # 围栏代码块内示例不动
        self.assertIn("NARRATIVE", live)
        archive = self._archives(repo, "portfolio-feedback")[0].read_text(encoding="utf-8")
        self.assertIn("FB-098", archive)

    def test_nothing_to_archive_zero_write(self):
        repo = make_repo(self.tmp, feedback=feedback_body(closed=0, pending=2))
        before = snapshot(repo)
        rc, out, err = self._run(repo, "--rotate-scope", "feedback", "--apply")
        self.assertEqual(rc, 0, err)
        self.assertIn("无需轮转", out)
        self.assertEqual(snapshot(repo), before)

    def test_same_day_second_batch_appends_with_separator(self):
        repo = make_repo(self.tmp, feedback=feedback_body(closed=2, pending=1))
        self.assertEqual(self._run(repo, "--rotate-scope", "feedback", "--apply")[0], 0)
        archive = self._archives(repo, "portfolio-feedback")[0]
        first = archive.read_text(encoding="utf-8")
        # 追加一条新的已闭环行后再轮转
        live_path = repo / ".planning/portfolio/feedback.md"
        live = live_path.read_text(encoding="utf-8")
        live = live.replace(
            "| FB-003 | 待办问题 3 |",
            "| FB-009 | 新处理问题 | 影响 | 改脚本 | 改脚本 | helm | 2026-11-09 | 已闭环 | 已改 |\n"
            "| FB-003 | 待办问题 3 |")
        live_path.write_text(live, encoding="utf-8")
        rc, _out, err = self._run(repo, "--rotate-scope", "feedback", "--apply")
        self.assertEqual(rc, 0, err)
        second = archive.read_text(encoding="utf-8")
        self.assertIn("---", second)
        self.assertIn("| FB-009 | 新处理问题 |", second)
        self.assertTrue(second.startswith(first.rstrip("\n")))

    def test_live_write_failure_keeps_live(self):
        repo = make_repo(self.tmp, feedback=feedback_body())
        source = self._read(repo, "feedback.md")
        real_replace = os.replace

        def fake_replace(src, dst):
            if Path(dst).name == "feedback.md":
                raise OSError("模拟 rename 失败")
            return real_replace(src, dst)

        with mock.patch.object(ps.os, "replace", side_effect=fake_replace):
            rc, _out, err = self._run(repo, "--rotate-scope", "feedback", "--apply")
        self.assertEqual(rc, 1)
        self.assertIn("feedback", err)
        self.assertEqual(self._read(repo, "feedback.md"), source)


# —— D. 锁 ——

class ScopeLockTest(_TmpRepoTest):
    def test_lock_busy_rc2_zero_write_all_scope(self):
        repo = make_repo(self.tmp, progress=progress_body(numbered_entries(6)),
                         task_plan=task_plan_body(), feedback=feedback_body())
        before = snapshot(repo)
        lock_path = repo / ".planning/.plan-rotate.lock"
        with open(lock_path, "a", encoding="utf-8") as holder:
            fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
            rc, _out, err = self._run(repo, "--rotate-scope", "all", "--keep", "3", "--apply")
            fcntl.flock(holder, fcntl.LOCK_UN)
        self.assertEqual(rc, 2)
        self.assertIn("被占用", err)
        self.assertEqual(snapshot(repo), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
