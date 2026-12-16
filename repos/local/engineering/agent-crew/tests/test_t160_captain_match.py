#!/usr/bin/env python3
"""T160 / FB-102：plan-status 待 Captain 汇总判定（状态列为准、done 优先）。

反例：状态列 ✅ 已完成，但描述文本含 ⏸ 的行被计入待 Captain（T44/T63 实况）。
口径：
① 只看状态列（末列）；描述列里的 ⏸/字样不参与判定。
② done/accepted/已完成 状态优先：即使描述含 ⏸ 或 ID 带 C 前缀也不入选。
③ 状态列含 ⏸ 默认入选；仅明确排队/定时词（待排期/下批/进行中/定时/待窗口/
   评估中/攒批/排队）排除；
   「等 Captain/等拍板/待定/待审批/待决策/待确认」归 Captain 侧（不按排队处理）。
④ 裸「待评审/待授权/待 Captain 批」、⛔ 阻塞（无 ⏸）不入选（blocked 有独立桶）。
⑤ 既有正确行为不回归：C 前缀未完成行、业务链 [⏸] 节点仍进汇总。
fixture 全部为中性占位内容。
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
_spec = _support.spec_from_file_location("plan_status_t160", _SPEC_PATH)
ps = importlib.util.module_from_spec(_spec)
sys.modules["plan_status_t160"] = ps  # dataclass 注解解析需要模块已注册
_spec.loader.exec_module(ps)


def make_repo(tmp: Path, plans: dict[str, str]) -> Path:
    root = tmp / "repo"
    planning = root / ".planning"
    planning.mkdir(parents=True)
    for name, body in plans.items():
        d = planning / name
        d.mkdir()
        (d / "task_plan.md").write_text(body, encoding="utf-8")
    return root


def portfolio_body(backlog_rows: tuple[str, ...] = ()) -> str:
    lines = [
        "# 总览 plan", "", "## Goal", "目标。", "", "## Next Step", "推进流 A。", "",
        "## Phases", "", "### Phase 1: stream-a",
        "- plan: `.planning/stream-a/task_plan.md`", "**Status:** pending", "",
        "## Backlog", "", "| # | 目标 | P | 依赖 | 阻塞 |", "|---|---|---|---|---|",
    ]
    lines += list(backlog_rows)
    return "\n".join(lines) + "\n"


def stream_body(backlog_rows: tuple[str, ...] = (),
                chain_rows: tuple[str, ...] = ()) -> str:
    lines = [
        "# 流 A", "", "## Goal", "目标。", "", "## Next Step", "推进下一步。", "",
        "## Phases", "", "### Phase 1: 阶段一", "- owner: test-owner",
        "- [ ] 切片。", "**Status:** pending", "",
    ]
    if chain_rows:
        lines += ["## 业务链", "", "| 节点 | 状态 | 说明 |", "|---|---|---|"]
        lines += list(chain_rows)
        lines.append("")
    if backlog_rows:
        lines += ["## Backlog", "", "| # | 目标 | P | 依赖 | 阻塞 |",
                  "|---|---|---|---|---|"]
        lines += list(backlog_rows)
        lines.append("")
    return "\n".join(lines) + "\n"


def run_main(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = ps.main(argv)
    return rc, out.getvalue(), err.getvalue()


class _TmpRepoTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def brief(self, portfolio_rows: tuple[str, ...] = (),
              stream_rows: tuple[str, ...] = (),
              chain_rows: tuple[str, ...] = ()) -> str:
        root = make_repo(self.tmp, {
            "x-portfolio": portfolio_body(portfolio_rows),
            "stream-a": stream_body(stream_rows, chain_rows),
        })
        rc, out, err = run_main(["--root", str(root), "--brief"])
        self.assertEqual(rc, 0, err)
        return out

    @staticmethod
    def captain(out: str) -> str:
        return out.split("## 待 Captain", 1)[1].split("\n## ", 1)[0]


class CaptainStatusColumnTest(_TmpRepoTest):
    """①/②：只看状态列，done 优先于描述里的 ⏸ 与 C 前缀。"""

    def test_done_status_with_pause_in_description_not_captain(self):
        # T44 实况：描述含「未标 ⏸」，状态列 ✅ 已完成。
        out = self.brief(("| T44 | 样板项未标 ⏸ | P2 | - | ✅ 已完成（2.2.16 发布） |",))
        self.assertNotIn("T44", self.captain(out))

    def test_done_variants_with_pause_text_not_captain(self):
        out = self.brief((
            "| T63 | 含 ⏸ 行一票跳过 | P1 | - | **已完成**（2.2.26） |",
            "| T64 | 加 ⏸ 标记的任务 | P1 | - | 已完成 ⏸ |",
            "| T65 | 已验收 ⏸ 项 | P1 | - | 已验收 |",
        ))
        captain = self.captain(out)
        for ident in ("T63", "T64", "T65"):
            self.assertNotIn(ident, captain)

    def test_c_prefix_done_row_not_captain(self):
        out = self.brief(("| C1 | 决议一 | P1 | - | ✅ 已完成 |",))
        self.assertNotIn("C1", self.captain(out))

    def test_pause_only_in_description_not_captain(self):
        out = self.brief(("| T1 | 描述含 ⏸ 的计划 | P2 | - | — |",))
        self.assertNotIn("T1", self.captain(out))


class CaptainExternalAndQueueTest(_TmpRepoTest):
    """①/③：状态列外部语义入选，排队语义不入选。"""

    def test_external_status_rows_selected(self):
        out = self.brief((
            "| T9 | 待审批事项 | P2 | - | ⏸ 待外部：审批中 |",
            "| T10 | 等拍板事项 | P2 | - | ⏸ 等 Captain |",
        ))
        captain = self.captain(out)
        self.assertIn("T9", captain)
        self.assertIn("T10", captain)

    def test_queue_pause_not_captain(self):
        out = self.brief(("| T160 | 排队项 | P2 | - | ⏸ 待排期（FB-102） |",))
        self.assertNotIn("T160", self.captain(out))

    def test_c_prefix_pending_row_still_selected(self):
        out = self.brief(("| C1 | 决策一 | P0 | - | 待定 |",))
        self.assertIn("C1", self.captain(out))


class CaptainScopeMatrixTest(_TmpRepoTest):
    """r3 矩阵：⏸ 默认入 Captain；仅排队/定时词排除；裸外部词/⛔ 不入选。

    「⏸ 等 Captain/等拍板/待定/待审批/待决策/待确认」是 Captain 侧语义，不得按排队吞掉；
    「⏸ 待评审/待授权」按「⏸ 默认入选」统一（P2-1）；裸「待评审/待授权/待 Captain 批」、
    ⛔ 阻塞（无 ⏸）不入选（blocked 有独立桶）。
    """

    def test_review_authorize_batch_blocked_not_captain(self):
        out = self.brief((
            "| T1 | 待评审项 | P2 | - | 待评审 |",
            "| T2 | 待授权项 | P2 | - | 待授权 |",
            "| T3 | 待批项 | P2 | - | 待 Captain 批 |",
            "| T4 | 阻塞项 | P2 | - | ⛔ 等上游 |",
        ))
        captain = self.captain(out)
        for ident in ("T1", "T2", "T3", "T4"):
            self.assertNotIn(ident, captain)

    def test_external_pause_and_c_prefix_still_captain(self):
        out = self.brief((
            "| T5 | 待外部项 | P2 | - | ⏸ 待外部：审批中 |",
            "| C1 | 决策一 | P0 | - | 待定 |",
        ))
        captain = self.captain(out)
        self.assertIn("T5", captain)
        self.assertIn("C1", captain)

    def test_hint_phrases_stay_captain_a(self):
        out = self.brief((
            "| T11 | 等 Captain 项 | P2 | - | ⏸ 等 Captain |",
            "| T12 | 等拍板项 | P2 | - | ⏸ 等拍板 |",
            "| T13 | 待定项 | P2 | - | ⏸ 待定 |",
        ))
        captain = self.captain(out)
        for ident in ("T11", "T12", "T13"):
            self.assertIn(ident, captain)

    def test_hint_phrases_stay_captain_b(self):
        out = self.brief((
            "| T14 | 待审批项 | P2 | - | ⏸ 待审批 |",
            "| T15 | 待决策项 | P2 | - | ⏸ 待决策 |",
            "| T16 | 待确认项 | P2 | - | ⏸ 待确认 |",
        ))
        captain = self.captain(out)
        for ident in ("T14", "T15", "T16"):
            self.assertIn(ident, captain)

    def test_pause_review_authorize_stay_captain(self):
        # P2-1 定稿：⏸ 默认入选，待评审/待授权不再因措辞被吞。
        out = self.brief((
            "| T17 | 待评审项 | P2 | - | ⏸ 待评审 |",
            "| T18 | 待授权项 | P2 | - | ⏸ 待授权 |",
        ))
        captain = self.captain(out)
        self.assertIn("T17", captain)
        self.assertIn("T18", captain)

    def test_queue_and_done_excluded(self):
        out = self.brief((
            "| T6 | 待排期项 | P2 | - | ⏸ 待排期 |",
            "| T8 | 下批项 | P2 | - | ⏸ 下批 |",
            "| T9 | 待窗口项 | P2 | - | ⏸ 待窗口 |",
            "| T7 | 完成项 ⏸ | P2 | - | ✅ 已完成 |",
        ))
        captain = self.captain(out)
        for ident in ("T6", "T8", "T9", "T7"):
            self.assertNotIn(ident, captain)


class CaptainScopeConsistencyTest(_TmpRepoTest):
    """④：流 Backlog 同口径 + 流表计数一致 + 业务链 ⏸ 不回归。"""

    def test_stream_backlog_done_row_not_captain_and_count_zero(self):
        out = self.brief(stream_rows=(
            "| S1 | 完成项描述 ⏸ | P1 | - | ✅ 已完成 |",
        ))
        self.assertNotIn("S1", self.captain(out))
        row = next(line for line in out.splitlines()
                   if line.startswith("| stream-a |"))
        self.assertEqual(row.split("|")[5].strip(), "0")

    def test_chain_pause_node_still_captain(self):
        out = self.brief(chain_rows=("| 节点乙 | [⏸] | 待放行（待 Captain） |",))
        self.assertIn("节点乙", self.captain(out))
        row = next(line for line in out.splitlines()
                   if line.startswith("| stream-a |"))
        self.assertEqual(row.split("|")[5].strip(), "1")


if __name__ == "__main__":
    unittest.main(verbosity=2)
