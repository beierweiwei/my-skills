#!/usr/bin/env python3
"""S4 交接真源：活跃流派生 + 新鲜度门 + G6 + 字节机器测量。

覆盖：
- 活跃流从各流 plan 的 Phase Status / 近期 progress 派生；未登记 portfolio 的流
  也能识别；已完成且无近期 progress 的流不算活跃。
- Next Step 终态措辞 / plan mtime 超阈值 → digest 新鲜度告警（不静默）。
- digest 增加「未落盘决策」段（Decisions 待办措辞 + Deviation 未解决行）。
- 末尾 `<!-- digest_bytes=N -->` 的 N == 输出总字节；digest 硬 ≤8192B。
- start-helm 接手指令走 S1 快照 + 指定回执，不再整读 portfolio 三文件；helm 模板
  首报引用快照实际读取字节（handoff_read_bytes）、不自报。

运行：python3 -m unittest tests/test_s4_handoff_truth.py -v
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import template_loader

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_2234_digest import (  # noqa: E402
    make_repo,
    portfolio_body,
    ps,
    run,
    stream_body,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
DIGEST_BYTES_RE = re.compile(r"<!-- digest_bytes=(\d+) -->\n?$")


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class ActiveStreamDerivationTest(unittest.TestCase):
    def test_unregistered_active_stream_is_detected(self):
        root = make_repo(self.tmp, {
            "portfolio": portfolio_body([]),
            "patch-2234": stream_body([("阶段一", "in_progress")],
                                      next_step="推进 S4 交接真源。"),
        })
        rc, out, _ = run(root, "--digest")
        self.assertEqual(0, rc)
        self.assertIn("patch-2234", out)
        self.assertIn("推进 S4 交接真源", out)

    def test_recent_progress_marks_completed_stream_active(self):
        root = make_repo(self.tmp, {
            "portfolio": portfolio_body([]),
            "done-flow": stream_body([("全部", "complete")], next_step="已收口。"),
        })
        today = datetime.now().strftime("%Y-%m-%d")
        write(root / ".planning" / "done-flow" / "progress.md",
              f"# Progress\n\n## 自动驾驶里程\n\n- {today} 收尾记录。\n")
        streams = ps._ordered_active_streams(
            ps.load_plans(root), self._portfolio(root))
        self.assertEqual(["done-flow"], [plan.path.parent.name for _, plan in streams])

    def test_completed_without_recent_progress_is_inactive(self):
        root = make_repo(self.tmp, {
            "portfolio": portfolio_body([]),
            "old-flow": stream_body([("全部", "complete")], next_step="已收口。"),
        })
        old = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
        write(root / ".planning" / "old-flow" / "progress.md",
              f"# Progress\n\n## 自动驾驶里程\n\n- {old} 历史记录。\n")
        streams = ps._ordered_active_streams(
            ps.load_plans(root), self._portfolio(root))
        self.assertEqual([], streams)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def _portfolio(self, root: Path):
        plans = ps.load_plans(root)
        return next((p for p in plans
                     if p.path.parent.name == "portfolio"), None)


class FreshnessWarningTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_terminal_next_step_warns(self):
        root = make_repo(self.tmp, {
            "portfolio": portfolio_body([]),
            "flow-a": stream_body([("阶段一", "in_progress")],
                                  next_step="已发布并收口。"),
        })
        rc, out, _ = run(root, "--digest")
        self.assertEqual(0, rc)
        self.assertIn("新鲜度告警", out)
        self.assertIn("终态措辞", out)

    def test_stale_plan_mtime_warns(self):
        root = make_repo(self.tmp, {
            "portfolio": portfolio_body([]),
            "flow-a": stream_body([("阶段一", "in_progress")],
                                  next_step="继续推进。"),
        })
        plan = root / ".planning" / "flow-a" / "task_plan.md"
        old = (datetime.now() - timedelta(days=ps.DIGEST_STALE_DAYS + 5)).timestamp()
        os.utime(plan, (old, old))
        rc, out, _ = run(root, "--digest")
        self.assertEqual(0, rc)
        self.assertIn("新鲜度告警", out)
        self.assertIn("天未修改", out)


class UnsettledDecisionTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_g6_section_lists_pending_decisions_and_deviations(self):
        body = stream_body([("阶段一", "in_progress")], next_step="推进。")
        body += "\n## Decisions\n- 待确认：采样阈值。\n- 已定：走方案 A。\n"
        body += ("\n## Deviation\n\n| 项 | 原因 | 状态 |\n|---|---|---|\n"
                 "| 偏离一 | 兼容旧数据 | 未解决 |\n"
                 "| 偏离二 | 已补 | 已解决（2026-11-28） |\n")
        root = make_repo(self.tmp, {
            "portfolio": portfolio_body([]),
            "flow-a": body,
        })
        rc, out, _ = run(root, "--digest")
        self.assertEqual(0, rc)
        section = out.split("## 7. 未落盘决策", 1)[1].split("\n## ", 1)[0]
        self.assertIn("采样阈值", section)
        self.assertIn("偏离一", section)
        self.assertNotIn("偏离二", section)
        self.assertNotIn("走方案 A", section)

    def test_g6_section_none(self):
        root = make_repo(self.tmp, {
            "portfolio": portfolio_body([]),
            "flow-a": stream_body([("阶段一", "in_progress")], next_step="推进。"),
        })
        rc, out, _ = run(root, "--digest")
        self.assertEqual(0, rc)
        section = out.split("## 7. 未落盘决策", 1)[1].split("\n## ", 1)[0]
        self.assertIn("- 无", section)


class DigestBytesTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_marker_equals_actual_bytes_and_limit(self):
        plans = {"portfolio": portfolio_body([])}
        for index in range(10):
            plans[f"flow-{index}"] = stream_body(
                [("阶段一", "in_progress")], next_step=f"推进流 {index}。")
        root = make_repo(self.tmp, plans)
        rc, out, _ = run(root, "--digest")
        self.assertEqual(0, rc)
        match = DIGEST_BYTES_RE.search(out)
        self.assertIsNotNone(match, "digest 缺 digest_bytes 标记")
        self.assertEqual(int(match.group(1)), len(out.encode("utf-8")))
        self.assertLessEqual(len(out.encode("utf-8")), ps.DIGEST_MAX_BYTES)


class RecentProgressByTimeTest(unittest.TestCase):
    """R1：digest 的「最近 progress」按条目时间取最新 3 条，不依赖文件顶部顺序。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_digest_picks_latest_by_entry_time_not_file_top(self):
        progress = (
            "# Progress\n\n## 自动驾驶里程\n\n"
            "- 2026-11-01 顶部旧甲\n"
            "- 2026-11-02 顶部旧乙\n"
            "- 2026-11-03 顶部旧丙\n"
            "- 2026-11-20 底部最新丁\n"
        )
        root = make_repo(self.tmp, {"portfolio": portfolio_body([])},
                         progress=progress)
        rc, out, _ = run(root, "--digest")
        self.assertEqual(0, rc)
        recent = out.split("## 最近 progress", 1)[1].split("## 最近完成", 1)[0]
        self.assertIn("底部最新丁", recent)
        self.assertIn("顶部旧丙", recent)
        self.assertIn("顶部旧乙", recent)
        self.assertNotIn("顶部旧甲", recent)  # 最旧条目按时间排序不入选


class HandoffInstructionTest(unittest.TestCase):
    def test_start_helm_uses_snapshot_not_full_three_files(self):
        text = (REPO_ROOT / "crew_cli" / "admin" / "start_helm.py").read_text(encoding="utf-8")
        self.assertIn("crew handoff read", text)
        self.assertIn("handoff-state.md", text)
        self.assertIn("handoff_read_bytes", text)
        self.assertIn("快照是唯一交接状态源", text)
        self.assertNotIn("task_plan.md/findings.md/progress.md", text)

    def test_start_helm_caps_startup_commands_and_reads(self):
        """S1 首报：命令 ≤2，快照优先，禁止 BOOT/digest 作首报必读。"""
        text = (REPO_ROOT / "crew_cli" / "admin" / "start_helm.py").read_text(encoding="utf-8")
        for command in ("crew handoff read", "Next Step", "handoff_read_bytes"):
            self.assertIn(command, text)
        self.assertIn("首报前 ≤2 命令", text)
        self.assertIn("首报协议（R2）", text)
        self.assertIn("只回「已收工单/无」", text)
        self.assertIn("禁止 --digest --boot / history / process-index 作为首报必读",
                      text)
        self.assertIn("累计 >64KB 停手收口", text)
        self.assertIn("首报格式不变", text)

    def test_helm_templates_reference_machine_bytes(self):
        # S3：模板只留字段与回执通道指针，「实际字节」口径正文在 receipts.md。
        receipts = (REPO_ROOT / "references" / "receipts.md").read_text(encoding="utf-8")
        self.assertNotIn("实际读取的 portfolio/快照字节", receipts)
        self.assertNotIn("实际字节", receipts)
        for stack in ("qoder", "opencode", "claude"):
            text = template_loader.read_template(
                f"templates/agents/_shared/helm.body.md", REPO_ROOT)
            with self.subTest(stack=stack):
                # S1：首报改引用快照/回执实际字节，不再自报 digest 字节。
                self.assertIn("handoff_read_bytes", text)
                self.assertIn("--handoff-read-bytes", text)


if __name__ == "__main__":
    unittest.main()
