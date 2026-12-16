#!/usr/bin/env python3
"""T161 / FB-103：看板「agent 待办」计数按状态列 canonical 分类（done 优先）。

反例：plan_board 与 selftest 旧口径按「行内任意 ⏸」分流——已完成行只要描述里
没有 ⏸ 就被计入，待办行只要描述里带 ⏸ 就被漏掉（真实仓显示 150 条）。
口径（工单 T161）：
① 状态列（末列）走 `backlog_doc.classify_status`；描述列的 ⏸ 不参与判定；
② 只计 pending/queued 桶（todo/doing/paused(queued)/paused(scheduled)）；
   external/captain/blocked/review/终态一律不计，C 前缀行归 Captain 不计数；
③ 口语排队变体「⏸ 等排期/等窗口/等批」与 canonical 定时词同义：plan-status
   不列待 Captain，guard 归 paused(scheduled)（两视图一致）；
④ 跨视图互斥：同一行不会既进待 Captain 又进 agent 待办；未知 ⏸（「⏸ 视情况」）
   只归待 Captain 单侧，不计数（评审 P1）。
fixture 全部为中性占位内容。
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import re
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))  # noqa: E402  # plan-status 自身也插过，这里便于直取
from crew_cli.docmodel import backlog_doc as backlog_doc  # noqa: E402

_SPEC_PATH = SCRIPTS / "plan-status.py"
_spec = _support.spec_from_file_location("plan_status_t161", _SPEC_PATH)
ps = importlib.util.module_from_spec(_spec)
sys.modules["plan_status_t161"] = ps  # dataclass 注解解析需要模块已注册
_spec.loader.exec_module(ps)

TABLE = "| # | 目标 | P | 依赖 | 阻塞 |\n|---|---|---|---|---|"


def mini_doc(rows: tuple[str, ...]) -> str:
    return "## Backlog\n\n" + TABLE + "\n" + "\n".join(rows) + "\n"


def portfolio_body(backlog_rows: tuple[str, ...]) -> str:
    lines = [
        "# 总览 plan", "", "## Goal", "目标。", "", "## Next Step", "推进流 A。", "",
        "## Phases", "", "### Phase 1: stream-a",
        "- plan: `.planning/stream-a/task_plan.md`", "**Status:** pending", "",
        "## Backlog", "", TABLE,
    ]
    lines += list(backlog_rows)
    return "\n".join(lines) + "\n"


def stream_body() -> str:
    return ("# 流 A\n\n## Goal\n目标。\n\n## Next Step\n推进下一步。\n\n"
            "## Phases\n\n### Phase 1: 阶段一\n**Status:** pending\n")


def make_repo(tmp: Path, rows: tuple[str, ...]) -> Path:
    root = tmp / "repo"
    planning = root / ".planning"
    planning.mkdir(parents=True)
    for name, body in (("x-portfolio", portfolio_body(rows)),
                       ("stream-a", stream_body())):
        directory = planning / name
        directory.mkdir()
        (directory / "task_plan.md").write_text(body, encoding="utf-8")
    return root


def board_for(root: Path) -> str:
    return ps.render(ps.load_plans(root), ps.load_config(root))


def agent_todo_count(board: str) -> int | None:
    found = re.search(r"agent 待办 (\d+) 条", board)
    return int(found.group(1)) if found else None


def captain_section(out: str) -> str:
    return out.split("## 待 Captain", 1)[1].split("\n## ", 1)[0]


class _TmpRepoTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)


class AgentTodoBucketTest(_TmpRepoTest):
    """①/②：状态列 canonical 分类，只计 pending/queued，描述列 ⏸ 不参与。"""

    def test_done_rows_never_counted(self):
        root = make_repo(self.tmp, (
            "| T1 | 描述含 ⏸ 的已完成项 | P2 | - | ✅ 已完成（2.2.61） |",
            "| T2 | 无标记的已完成项 | P2 | - | 已完成 |",
            "| T3 | 纯待办 | P2 | - | — |",
        ))
        self.assertEqual(agent_todo_count(board_for(root)), 1)

    def test_description_pause_does_not_hide_todo(self):
        # 旧口径扫全行 ⏸：待办行描述带 ⏸ 会被漏计。
        root = make_repo(self.tmp, (
            "| T1 | 描述含 ⏸ 的待办 | P2 | - | — |",
            "| T2 | 等 C1 的待外部项 | P2 | - | 待 C1 |",
        ))
        self.assertEqual(agent_todo_count(board_for(root)), 1)

    def test_only_pending_and_queue_buckets(self):
        root = make_repo(self.tmp, (
            "| T1 | 普通待办 | P2 | - | — |",
            "| T2 | 排期项 | P2 | - | ⏸ 待排期 |",
            "| T3 | 进行中项 | P2 | - | 🟡 进行中 |",
            "| T4 | 待外部项 | P2 | - | ⏸ 待外部：审批中 |",
            "| T5 | 阻塞项 | P2 | - | ⛔ 等上游 |",
            "| T6 | 待复核项 | P2 | - | ❓ 待复核 |",
            "| T7 | 已完成项 | P2 | - | ✅ 已完成 |",
            "| C1 | 待 Captain 项 | P0 | - | — |",
        ))
        self.assertEqual(agent_todo_count(board_for(root)), 3)

    def test_unknown_pause_counted_only_as_captain(self):
        # 评审 P1：「⏸ 视情况」无法归排队/外部词 → 只进待 Captain，agent 待办 0。
        root = make_repo(self.tmp, ("| T1 | 视情况项 | P2 | - | ⏸ 视情况 |",))
        board = board_for(root)
        self.assertIsNone(agent_todo_count(board))  # 计数行为 0 时不输出
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = ps.main(["--root", str(root), "--brief"])
        self.assertEqual(rc, 0, err.getvalue())
        self.assertIn("T1", captain_section(out.getvalue()))

    def test_unknown_pause_not_double_counted_mixed(self):
        # 同一夹具混合：未知 ⏸ 只归 Captain；已知排队/普通待办仍计入。
        root = make_repo(self.tmp, (
            "| T1 | 视情况项 | P2 | - | ⏸ 视情况 |",
            "| T2 | 待排期项 | P2 | - | ⏸ 待排期 |",
            "| T3 | 普通待办 | P2 | - | — |",
        ))
        self.assertEqual(agent_todo_count(board_for(root)), 2)
        self.assertFalse(ps._agent_todo_rows(
            [["T1", "视情况项", "P2", "-", "⏸ 视情况"]], "C"))

    def test_selftest_uses_same_count(self):
        root = make_repo(self.tmp, (
            "| T1 | 描述含 ⏸ 的已完成项 | P2 | - | ✅ 已完成 |",
            "| T2 | 待办 | P2 | - | — |",
        ))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ps.main(["--root", str(root), "--selftest"]), 0)


class QueueVocabularyConsistencyTest(unittest.TestCase):
    """③：口语排队变体在 guard 与 plan-status 两侧同义。"""

    VARIANTS = ("⏸ 等排期", "⏸ 等窗口", "⏸ 等批")

    def test_variants_are_scheduled_and_not_captain(self):
        for status in self.VARIANTS:
            with self.subTest(status=status):
                self.assertEqual(backlog_doc.classify_status(status),
                                 backlog_doc.PAUSED_SCHEDULED)
                self.assertTrue(backlog_doc.is_queued_or_scheduled(status))
                item = backlog_doc.parse_backlog_text(
                    mini_doc((f"| T1 | 队列项 | P2 | - | {status} |",))).items[0]
                self.assertEqual(item.bucket, backlog_doc.BUCKET_QUEUE)
                self.assertFalse(ps._row_is_captain(
                    ["T1", "队列项", "P2", "-", status]))

    def test_approval_phrase_not_swallowed_by_batch_variant(self):
        # 「等批」是「等批准/等批示」的前缀：Captain 语义优先，不能被排队词吞。
        for status in ("⏸ 等批准", "⏸ 等批示"):
            with self.subTest(status=status):
                self.assertEqual(backlog_doc.classify_status(status),
                                 backlog_doc.PAUSED_EXTERNAL)
                self.assertFalse(backlog_doc.is_queued_or_scheduled(status))
                self.assertTrue(ps._row_is_captain(
                    ["T1", "审批项", "P2", "-", status]))


class CrossViewConsistencyTest(_TmpRepoTest):
    """④：同一行不会既进待 Captain 又进 agent 待办。"""

    def test_captain_and_agent_todo_are_mutually_exclusive(self):
        statuses = ("—", "⏸ 视情况", "⏸", "⏸ 待排期", "⏸ 等排期",
                    "⏸ 待外部：审批中", "⛔ 等上游", "❓ 待复核", "✅ 已完成")
        for status in statuses:
            with self.subTest(status=status):
                row = ["T1", "项", "P2", "-", status]
                captain = ps._row_is_captain(row)
                todo = bool(ps._agent_todo_rows([row], "C"))
                self.assertFalse(captain and todo, "同一行不可双计")

    def test_queued_variant_and_external_view_agree(self):
        root = make_repo(self.tmp, (
            "| T1 | 待外部项 | P2 | - | ⏸ 待外部：审批中 |",
            "| T2 | 等排期项 | P2 | - | ⏸ 等排期 |",
            "| T3 | 已完成描述含 ⏸ | P2 | - | ✅ 已完成 |",
            "| T4 | 普通待办 | P2 | - | — |",
        ))
        board = board_for(root)
        self.assertEqual(agent_todo_count(board), 2)  # T2 排队 + T4 待办
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = ps.main(["--root", str(root), "--brief"])
        self.assertEqual(rc, 0, err.getvalue())
        captain = captain_section(out.getvalue())
        self.assertIn("T1", captain)      # 待外部 → 待 Captain
        self.assertNotIn("T2", captain)   # 排队变体 → 不进待 Captain
        self.assertNotIn("T3", captain)   # 已完成 → 不进待 Captain
        self.assertNotIn("T4", captain)   # 普通待办 → 不进待 Captain


if __name__ == "__main__":
    unittest.main(verbosity=2)
