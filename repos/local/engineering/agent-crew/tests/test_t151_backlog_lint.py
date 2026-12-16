#!/usr/bin/env python3
"""T151/FB-098：`--lint --changelog` 回填提醒用例。

行为断言：
① Backlog 行标非终态（⏸/待办），但其 T-ID 出现在 CHANGELOG 已发布版本段 →
   `--lint --changelog <path>` 输出 `[提醒]` 且 rc=0（不阻断）；
② 不命中：T-ID 未出现在发布段、行已是终态、ID 仅作为其他编号前缀（T1 vs T10）；
③ 默认不扫：不带 `--changelog` 时不读取 CHANGELOG；`--changelog` 只能与 `--lint` 连用；
④ 相对路径按 `--root` 解析；CHANGELOG 不可读时只提醒、不阻断。
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

_SPEC_PATH = Path(__file__).resolve().parent.parent / "plan-status.py"
_spec = _support.spec_from_file_location("plan_status_t151", _SPEC_PATH)
ps = importlib.util.module_from_spec(_spec)
sys.modules["plan_status_t151"] = ps
_spec.loader.exec_module(ps)


def portfolio_body(backlog_rows: tuple[str, ...]) -> str:
    lines = [
        "# 总览 plan", "", "## Goal", "目标。", "", "## Next Step", "推进流 A。", "",
        "## Phases", "",
        "### Phase 1: stream-a",
        "- plan: `.planning/stream-a/task_plan.md`",
        "- owner: test-owner",
        "- [ ] 待办。",
        "**Status:** pending",
        "",
        "## Backlog", "",
        "| # | 目标 | P | 依赖 | 阻塞 |",
        "|---|---|---|---|---|",
    ]
    lines += list(backlog_rows)
    return "\n".join(lines) + "\n"


def stream_body() -> str:
    return "\n".join([
        "# 流 A", "", "## Goal", "目标。", "", "## Next Step", "推进。", "",
        "## Phases", "",
        "### Phase 1: 阶段一",
        "- owner: test-owner",
        "- [ ] 切片。",
        "**Status:** pending",
        "",
    ])


def make_repo(tmp: Path, backlog_rows: tuple[str, ...],
              changelog: str | None) -> Path:
    root = tmp / "repo"
    planning = root / ".planning"
    (planning / "portfolio").mkdir(parents=True)
    (planning / "portfolio" / "task_plan.md").write_text(
        portfolio_body(backlog_rows), encoding="utf-8")
    (planning / "stream-a").mkdir()
    (planning / "stream-a" / "task_plan.md").write_text(
        stream_body(), encoding="utf-8")
    if changelog is not None:
        (root / "CHANGELOG.md").write_text(changelog, encoding="utf-8")
    return root


CHANGELOG = "\n".join([
    "# Changelog",
    "",
    "## 2.2.15 — 2026-11-12",
    "",
    "- **T28 修复**：已发布。",
    "",
    "## 2.2.51 — 2026-12-01",
    "",
    "- **T35 回归护栏**：仅测试。",
    "",
])


def run_main(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = ps.main(argv)
    return rc, out.getvalue(), err.getvalue()


class BacklogChangelogLintTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_released_id_still_pending_warns_rc0(self):
        root = make_repo(self.tmp, (
            "| T28 | 旧任务 | P2 | - | ⏸ 待排期 |",
            "| T151 | 本任务 | P2 | - | ⏸ 待排期 |",
        ), CHANGELOG)
        rc, out, err = run_main(
            ["--root", str(root), "--lint", "--changelog", str(root / "CHANGELOG.md")])
        self.assertEqual(rc, 0, err)
        self.assertIn("lint ok", out)
        self.assertIn("[提醒] CHANGELOG.md:3: [backlog-changelog]", err)
        self.assertIn("T28", err)
        self.assertIn("2.2.15", err)
        self.assertNotIn("T151", err)

    def test_terminal_row_not_warned(self):
        root = make_repo(self.tmp, (
            "| T28 | 旧任务 | P2 | - | ✅ 已随 2.2.15 发布 |",
        ), CHANGELOG)
        rc, _out, err = run_main(
            ["--root", str(root), "--lint", "--changelog", str(root / "CHANGELOG.md")])
        self.assertEqual(rc, 0, err)
        self.assertNotIn("backlog-changelog", err)

    def test_id_prefix_not_matched(self):
        root = make_repo(self.tmp, (
            "| T1 | 前缀任务 | P2 | - | ⏸ 待排期 |",
        ), "# Changelog\n\n## 2.2.15 — 2026-11-12\n\n- T10 已发布。\n")
        rc, _out, err = run_main(
            ["--root", str(root), "--lint", "--changelog", str(root / "CHANGELOG.md")])
        self.assertEqual(rc, 0, err)
        self.assertNotIn("backlog-changelog", err)

    def test_default_does_not_scan_changelog(self):
        root = make_repo(self.tmp, (
            "| T28 | 旧任务 | P2 | - | ⏸ 待排期 |",
        ), CHANGELOG)
        rc, _out, err = run_main(["--root", str(root), "--lint"])
        self.assertEqual(rc, 0, err)
        self.assertNotIn("backlog-changelog", err)

    def test_relative_changelog_resolves_against_root(self):
        root = make_repo(self.tmp, (
            "| T28 | 旧任务 | P2 | - | ⏸ 待排期 |",
        ), CHANGELOG)
        rc, _out, err = run_main(
            ["--root", str(root), "--lint", "--changelog", "CHANGELOG.md"])
        self.assertEqual(rc, 0, err)
        self.assertIn("[backlog-changelog]", err)

    def test_changelog_requires_lint(self):
        root = make_repo(self.tmp, ("| T28 | 旧任务 | P2 | - | ⏸ 待排期 |",), CHANGELOG)
        rc, _out, err = run_main(["--root", str(root), "--changelog", "CHANGELOG.md"])
        self.assertEqual(rc, 1)
        self.assertIn("--changelog 只能与 --lint 一起使用", err)

    def test_missing_changelog_warns_but_not_blocking(self):
        root = make_repo(self.tmp, ("| T28 | 旧任务 | P2 | - | ⏸ 待排期 |",), None)
        rc, _out, err = run_main(
            ["--root", str(root), "--lint", "--changelog", "CHANGELOG.md"])
        self.assertEqual(rc, 0, err)
        self.assertIn("CHANGELOG 不可读", err)


if __name__ == "__main__":
    unittest.main()
