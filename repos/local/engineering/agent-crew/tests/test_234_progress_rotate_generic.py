#!/usr/bin/env python3
"""T234：progress rotate 适配 CASE/通用格式（无 `## 自动驾驶里程`）。

覆盖：
A. 通用条目块：`## YYYY-MM-DD` 小节到下一个 `## ` 标题；`- YYYY-MM-DD` 条目到下一个
   条目/空行边界（非缩进普通行也并入块）；日期小节内的 bullet 归入小节块。
B. rotate：标题块按日期排序归档/保留；保留集标题块超上限被截断且全文归档。
C. 受保护标记（待 Captain/未决/⏸/⚠）的标题块既不归档也不截断。
D. 幂等：二次 apply 零写入。
E. `--handover --rotate-before-handover` 预轮转且不污染摘要；缺 --handover 时拒绝。
fixture 全部为中性占位内容，不含业务词。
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
_spec = _support.spec_from_file_location("plan_status_t234_generic", _SPEC_PATH)
ps = importlib.util.module_from_spec(_spec)
sys.modules["plan_status_t234_generic"] = ps  # dataclass 注解解析需要模块已注册
_spec.loader.exec_module(ps)

BIG_MARK = "BIG-BLOCK-TAIL-234"
PROTECT_MARK = "待 Captain"


def big_heading_block(day: str, size: int = 6000) -> str:
    filler = "填充内容XYZ" * (size // 6 + 1)
    return f"## {day} · 大标题块\n- 首条要点\n{filler}\n- {BIG_MARK}\n"


def case_progress(extra: str = "") -> str:
    """CASE 结构：无 `## 自动驾驶里程`，标题小节 + 普通列表行 + 列表条目。"""
    return (
        "# Progress Log（通用格式夹具）\n\n"
        "> 说明行。\n\n"
        "## 2026-12-01 · 最早小节\n"
        "- 普通列表行 A\n"
        "- 普通列表行 B\n\n"
        "## 2026-12-02 · 中间小节\n"
        "- 普通列表行 C\n\n"
        "## 2026-12-03 · 最新小节\n"
        "- 普通列表行 D\n\n"
        "- 2026-12-04 10:00 列表条目一\n"
        "  缩进续行甲\n"
        "- 2026-12-05 11:00 列表条目二\n"
        f"{extra}"
    )


def make_repo(tmp: Path, progress: str) -> Path:
    root = tmp / "repo"
    portfolio = root / ".planning/portfolio"
    portfolio.mkdir(parents=True)
    (portfolio / "progress.md").write_text(progress, encoding="utf-8")
    return root


def snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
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
            rc = ps.main(["--root", str(root), *args])
        return rc, out.getvalue(), err.getvalue()

    def _progress(self, root: Path) -> str:
        return (root / ".planning/portfolio/progress.md").read_text(encoding="utf-8")

    def _archive(self, root: Path) -> str:
        archives = sorted((root / ".planning/_archive").glob("progress-*.md"))
        self.assertEqual(len(archives), 1, archives)
        return archives[0].read_text(encoding="utf-8")


class GenericBlockTest(_TmpRepoTest):
    def test_heading_and_bullet_blocks(self):
        lines = case_progress().splitlines()
        blocks, fallback = ps._entry_blocks(lines, include_heading_entries=True)
        self.assertTrue(fallback)
        heads = [lines[s] for s, _ in blocks]
        self.assertEqual(heads, [
            "## 2026-12-01 · 最早小节",
            "## 2026-12-02 · 中间小节",
            "## 2026-12-03 · 最新小节",
            "- 2026-12-04 10:00 列表条目一",
            "- 2026-12-05 11:00 列表条目二",
        ])

    def test_bullet_block_swallows_plain_lines_until_blank(self):
        lines = [
            "# t",
            "",
            "- 2026-12-01 甲",
            "普通续行（非缩进）",
            "",
            "- 2026-12-02 乙",
        ]
        blocks, _ = ps._entry_blocks(lines, include_heading_entries=True)
        self.assertEqual([(s, e) for s, e in blocks], [(2, 4), (5, 6)])

    def test_default_counting_unchanged_for_digest(self):
        lines = case_progress().splitlines()
        blocks, fallback = ps._entry_blocks(lines)  # 摘要/告警口径
        self.assertTrue(fallback)
        self.assertEqual([lines[s] for s, _ in blocks], [
            "- 2026-12-04 10:00 列表条目一",
            "- 2026-12-05 11:00 列表条目二",
        ])

    def test_heading_date_and_time_in_rotate_key(self):
        lines = ["## 2026-12-09 11:31 · 交接接手", "- 正文"]
        self.assertEqual(ps._entry_stamp(lines, (0, 2)), "2026-12-09 11:31")
        self.assertEqual(ps._rotate_key(lines, (0, 2))[:2],
                         ("2026-12-09", "11:31"))


class RotateGenericTest(_TmpRepoTest):
    def test_rotates_heading_blocks_and_keeps_newest(self):
        root = make_repo(self.tmp, case_progress())
        rc, out, err = self._run(root, "--rotate", "--keep", "2")
        self.assertEqual(rc, 0, err)
        self.assertIn("条目：5 → 保留 2，移出 3", out)
        rc, out, err = self._run(root, "--rotate", "--keep", "2", "--apply")
        self.assertEqual(rc, 0, err)
        live = self._progress(root)
        self.assertNotIn("最早小节", live)
        self.assertNotIn("中间小节", live)
        self.assertNotIn("最新小节", live)
        self.assertIn("列表条目一", live)
        self.assertIn("列表条目二", live)
        self.assertIn("缩进续行甲", live)
        archive = self._archive(root)
        self.assertIn("最早小节", archive)
        self.assertIn("普通列表行 A", archive)
        self.assertIn("中间小节", archive)

    def test_big_heading_block_trimmed_and_archived(self):
        root = make_repo(self.tmp, case_progress(big_heading_block("2026-12-06")))
        rc, out, err = self._run(
            root, "--rotate", "--keep", "1", "--entry-max-bytes", "1024", "--apply")
        self.assertEqual(rc, 0, err)
        live = self._progress(root)
        self.assertIn("## 2026-12-06 · 大标题块", live)
        self.assertIn(ps.ROTATE_TRIM_MARK, live)
        archive = self._archive(root)
        self.assertIn(BIG_MARK, archive)
        # 标题块 live 部分 ≤ 上限（含指针行）
        lines = live.splitlines()
        blocks, _ = ps._entry_blocks(lines, include_heading_entries=True)
        start = next(s for s, _ in blocks if lines[s].startswith("## 2026-12-06"))
        end = next(e for s, e in blocks if s == start)
        size = sum(len((line + "\n").encode("utf-8")) for line in lines[start:end])
        self.assertLessEqual(size, 1024)

    def test_protected_heading_block_keeps_marker_line_and_archives_rest(self):
        body = case_progress() + (
            f"## 2026-12-00 · 受保护小节\n- {PROTECT_MARK}：保持\n"
            + "填充" * 2000 + "\n")
        root = make_repo(self.tmp, body)
        rc, out, err = self._run(
            root, "--rotate", "--keep", "1", "--entry-max-bytes", "1024", "--apply")
        self.assertEqual(rc, 0, err)
        live = self._progress(root)
        # 不归档；标记行与标题逐字保留，非保护内容截断并归档全文。
        self.assertIn("受保护小节", live)
        self.assertIn(f"- {PROTECT_MARK}：保持", live)
        self.assertIn(ps.ROTATE_TRIM_MARK, live)
        self.assertNotIn("填充填充填充", live)
        archive = self._archive(root)
        self.assertIn("受保护小节", archive)
        self.assertIn("填充填充填充", archive)

    def test_protected_block_second_rotate_idempotent(self):
        body = case_progress() + (
            f"## 2026-12-00 · 受保护小节\n- {PROTECT_MARK}：保持\n"
            + "填充" * 2000 + "\n")
        root = make_repo(self.tmp, body)
        self.assertEqual(self._run(
            root, "--rotate", "--keep", "1", "--entry-max-bytes", "1024", "--apply")[0], 0)
        before = snapshot(root)
        rc, out, err = self._run(
            root, "--rotate", "--keep", "1", "--entry-max-bytes", "1024", "--apply")
        self.assertEqual(rc, 0, err)
        self.assertIn("无需轮转", out)
        self.assertEqual(snapshot(root), before)

    def test_second_apply_idempotent(self):
        root = make_repo(self.tmp, case_progress())
        self.assertEqual(self._run(root, "--rotate", "--keep", "2", "--apply")[0], 0)
        before = snapshot(root)
        rc, out, err = self._run(root, "--rotate", "--keep", "2", "--apply")
        self.assertEqual(rc, 0, err)
        self.assertIn("无需轮转", out)
        self.assertEqual(snapshot(root), before)


class HandoverRotateTest(_TmpRepoTest):
    def _repo(self) -> Path:
        root = make_repo(self.tmp, case_progress())
        portfolio = root / ".planning/portfolio"
        (portfolio / "task_plan.md").write_text(
            "# 组合 plan\n\n## Goal\n组合目标。\n\n## Next Step\n推进。\n\n## Phases\n",
            encoding="utf-8")
        return root

    def test_rotate_before_handover_writes_and_hides_rotate_output(self):
        root = self._repo()
        rc, out, err = self._run(
            root, "--handover", "--rotate-before-handover", "--keep", "1")
        self.assertEqual(rc, 0, err)
        self.assertNotIn("[rotate]", out)
        self.assertIn("[handover] progress 预轮转", err)
        self.assertIn("已落盘", err)
        self.assertIn("列表条目二", self._progress(root))
        self.assertTrue(list((root / ".planning/_archive").glob("progress-*.md")))

    def test_rotate_before_handover_requires_handover(self):
        root = make_repo(self.tmp, case_progress())
        rc, out, err = self._run(root, "--rotate-before-handover")
        self.assertEqual(rc, 1)
        self.assertIn("--handover", err)


if __name__ == "__main__":
    unittest.main()
