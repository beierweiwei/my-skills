#!/usr/bin/env python3
"""2.2.34 工单 08：承诺视图（派生，不建台账）。

行为断言：
① `plan-status.py --promises` 逐 C 行输出 ID/目标/派生状态/证据指针/最后更新；
   派生五态＋待派兜底：已验收（完成＋签认）/搁置（⏸）/已实现（done 回执且
   evidence 非空）/在跑（相关 Phase in_progress）/已派（ticket 或 T 行引用）/
   待派（无证据）；
② 兼容 3–5 列 C 行（首列 ID、第二列目标、最后一列状态）；2 列只告警不崩；
③ guard 只报两类漂移：status=captain 回执无对应 C 行；C 行 48h 无 ticket/无状态变化；
   不自动改 C 行、同一进程去重；
④ lint：C 行标「已完成」但无证据/回执 → 结构失败 rc=1；
⑤ digest 增加「承诺：N 条 + 最近 3 条 + 指针」，总量仍 ≤8192 字节。
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import _support  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
_PS_PATH = REPO_ROOT / "scripts" / "plan-status.py"
_ps_spec = _support.spec_from_file_location("plan_status_2234_promises", _PS_PATH)
ps = importlib.util.module_from_spec(_ps_spec)
sys.modules["plan_status_2234_promises"] = ps
_ps_spec.loader.exec_module(ps)

_GUARD_PATH = REPO_ROOT / "scripts" / "crew-guard.py"
_cg_spec = _support.spec_from_file_location("crew_guard_2234_promises", _GUARD_PATH)
cg = importlib.util.module_from_spec(_cg_spec)
sys.modules["crew_guard_2234_promises"] = cg
_cg_spec.loader.exec_module(cg)


def write_file(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def portfolio_body(captain_rows: list[str], extra: str = "") -> str:
    lines = ["# 测试项目组合 plan", "", "## Goal", "组合目标。", "",
             "## Backlog", "",
             "| # | 目标 | P | 依赖 | 阻塞 |", "|---|---|---|---|---|"]
    lines += captain_rows
    if extra:
        lines += ["", extra]
    return "\n".join(lines) + "\n"


def stream_body(phase: str, status: str, body: str = "") -> str:
    lines = ["# 流 plan", "", "## Goal", "流目标。", "", "## Phases", "",
             f"### Phase 1: {phase}"]
    if body:
        lines.append(f"- {body}")
    lines += [f"**Status:** {status}", ""]
    return "\n".join(lines) + "\n"


def make_repo(tmp: Path, plans: dict[str, str], receipts: list[dict] | None = None,
              tickets: dict[str, str] | None = None,
              config: dict | None = None) -> Path:
    root = tmp / "repo"
    planning = root / ".planning"
    planning.mkdir(parents=True)
    for name, body in plans.items():
        write_file(planning / name / "task_plan.md", body)
    if config is not None:
        write_file(planning.parent / ".crew" / "orchestration.json",
                   json.dumps(config, ensure_ascii=False))
    if receipts:
        for receipt in receipts:
            write_file(root / ".crew" / "runtime" / "inbox" / f"{receipt['receipt_id']}.json",
                       json.dumps(receipt, ensure_ascii=False))
    for rel, body in (tickets or {}).items():
        write_file(root / rel, body)
    return root


def run_ps(root: Path, *args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = ps.main(["--root", str(root), *args])
    return rc, out.getvalue(), err.getvalue()


FIVE_ROWS = [
    "| C1 | 完成签认目标 | P0 | - | **已完成**（Captain 已签认 2026-11-28） |",
    "| C2 | 搁置目标 | P1 | - | ⏸ 待 Captain：预算待批 |",
    "| C3 | 已实现目标 | P0 | T3 | 工单已收口 |",
    "| C4 | 在跑目标 | P0 | - | 实施中 |",
    "| C5 | 已派目标 | P1 | - | 工单 05 |",
    "| C6 | 待派目标 | P2 | - | - |",
]


class PromiseStateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = make_repo(
            Path(self._tmp.name),
            {
                "portfolio": portfolio_body(FIVE_ROWS),
                "stream-a": stream_body("实施 C4 切片", "in_progress",
                                        "待办：落地 C4 派生"),
            },
            receipts=[{
                "receipt_id": "r-c3",
                "from": "builder-a",
                "status": "done",
                "task": "C3 已实现",
                "summary": "C3 实现完成",
                "evidence": ["scripts/x.py", "evidence/c3.txt"],
                "ts": "2026-11-28T10:00:00Z",
            }],
            tickets={".scratch/topic-c5/issues/05-x.md": "# 工单 05\n覆盖 C5。\n"},
        )

    def test_five_states_and_fallback(self):
        rc, out, err = run_ps(self.root, "--promises")
        self.assertEqual(0, rc, err)
        states = {}
        for line in out.splitlines():
            if line.startswith("| C"):
                cells = [c.strip() for c in line.strip("|").split("|")]
                states[cells[0]] = cells[2]
        self.assertEqual("已验收", states["C1"])
        self.assertEqual("搁置", states["C2"])
        self.assertEqual("已实现", states["C3"])
        self.assertEqual("在跑", states["C4"])
        self.assertEqual("已派", states["C5"])
        self.assertEqual("待派", states["C6"])
        self.assertIn("| ID | 目标 | 派生状态 | 证据指针 | 最后更新 |", out)
        self.assertIn("2026-11-28", out)  # C3 回执 ts / C1 行内日期

    def test_read_only(self):
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns)
                  for p in sorted(self.root.rglob("*")) if p.is_file()}
        rc, _out, err = run_ps(self.root, "--promises")
        self.assertEqual(0, rc, err)
        after = {p: (p.read_bytes(), p.stat().st_mtime_ns)
                 for p in sorted(self.root.rglob("*")) if p.is_file()}
        self.assertEqual(before, after)


class PromiseColumnsTest(unittest.TestCase):
    def test_three_four_and_two_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows = [
                "| C7 | 三列目标 | [ ] 待 Captain |",
                "| C8 | 四列目标 | P1 | 待 C 决策 |",
                "| C9 | 两列目标 |",
            ]
            root = make_repo(Path(tmp), {"portfolio": portfolio_body(rows)})
            rc, out, err = run_ps(root, "--promises")
            self.assertEqual(0, rc, err)  # 格式不符只告警不崩
            for ident in ("C7", "C8", "C9"):
                self.assertIn(f"| {ident} |", out)
            self.assertIn("只有 2 列", err)
            three = [line for line in out.splitlines() if line.startswith("| C7 |")][0]
            self.assertEqual("三列目标", three.strip("|").split("|")[1].strip())
            self.assertEqual("搁置", three.strip("|").split("|")[2].strip())


class PromiseLintTest(unittest.TestCase):
    def test_completed_without_evidence_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_repo(Path(tmp), {"portfolio": portfolio_body([
                "| C1 | 完成态目标 | P0 | - | 已完成 |"])})
            cfg = ps.load_config(root)
            plans = ps.load_plans(root)
            rc = ps.run_lint(plans, root=root, cfg=cfg)
            self.assertEqual(1, rc)

    def test_completed_with_evidence_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_repo(Path(tmp), {"portfolio": portfolio_body([
                "| C1 | 已完成有证据 | P0 | - | 已完成（commit `abc1234`） |"])})
            cfg = ps.load_config(root)
            plans = ps.load_plans(root)
            rc = ps.run_lint(plans, root=root, cfg=cfg)
            self.assertEqual(0, rc)


class PromiseDigestTest(unittest.TestCase):
    def test_digest_counts_and_stays_under_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_repo(Path(tmp), {"portfolio": portfolio_body(FIVE_ROWS)})
            rc, out, err = run_ps(root, "--digest")
            self.assertEqual(0, rc, err)
            self.assertLessEqual(len(out.encode("utf-8")), ps.DIGEST_MAX_BYTES)
            self.assertIn("## 6. 承诺（6 条）", out)
            self.assertIn("最近：", out)
            self.assertIn("--promises", out)


class GuardPromiseDriftTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "repo"
        self.crew = self.root / ".crew" / "runtime"
        self.logs: list[str] = []
        self.now = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc).timestamp()

    def make_guard(self) -> "cg.Guard":
        return cg.Guard(root=self.root, crew_dir=self.crew, helm="helm-1",
                        clock=lambda: self.now, pause=lambda _seconds: None,
                        log_fn=self.logs.append)

    def write_portfolio(self, rows: list[str]) -> None:
        write_file(self.root / ".planning" / "portfolio" / "task_plan.md",
                   portfolio_body(rows))

    def test_captain_receipt_without_promise_row(self):
        self.write_portfolio(["| C1 | 已受理目标 | P1 | - | 进行中 2026-11-28 |"])
        write_file(self.crew / "inbox" / "r1.json", json.dumps({
            "receipt_id": "r1", "status": "captain", "task": "C9 待 Captain 确认"}))
        write_file(self.crew / "inbox" / "r2.json", json.dumps({
            "receipt_id": "r2", "status": "captain", "task": "一般请示无编号"}))
        drifts = self.make_guard()._scan_promise_drifts(self.now)
        captain = [d for d in drifts if d["kind"] == cg.PROMISE_DRIFT_CAPTAIN]
        self.assertEqual(2, len(captain))
        by_receipt = {d["receipt"]: d for d in captain}
        self.assertEqual(["C9"], by_receipt["r1"]["promises"])
        self.assertIn("C9", by_receipt["r1"]["detail"])
        self.assertEqual([], by_receipt["r2"]["promises"])
        self.assertIn("未引用", by_receipt["r2"]["detail"])
        self.assertTrue(any("r2" in line for line in self.logs))
        self.assertFalse(any(d["kind"] == cg.PROMISE_DRIFT_STALE for d in drifts))

    def test_captain_receipt_with_matching_row_is_clean(self):
        self.write_portfolio(["| C1 | 已受理目标 | P1 | - | 进行中 2026-11-28 |"])
        write_file(self.crew / "inbox" / "r1.json", json.dumps({
            "receipt_id": "r1", "status": "captain", "task": "C1 待 Captain 确认"}))
        drifts = self.make_guard()._scan_promise_drifts(self.now)
        self.assertEqual([], [d for d in drifts if d["kind"] == cg.PROMISE_DRIFT_CAPTAIN])

    def test_stale_rows_and_skip_done_paused(self):
        self.write_portfolio([
            "| C1 | 旧日期活跃 | P1 | - | 进行中 2026-11-01 |",
            "| C2 | 无任何活动 | P1 | - | 进行中 |",
            "| C3 | 已完成有证据 | P0 | - | 已完成（commit `abc1234`） |",
            "| C4 | 搁置目标 | P1 | - | ⏸ 待 Captain |",
        ])
        drifts = self.make_guard()._scan_promise_drifts(self.now)
        stale = {d["id"]: d for d in drifts if d["kind"] == cg.PROMISE_DRIFT_STALE}
        self.assertEqual({"C1", "C2"}, set(stale))
        self.assertIsNone(stale["C2"]["hours"])
        self.assertGreaterEqual(stale["C1"]["hours"], 48)

    def test_in_progress_phase_clears_stale(self):
        self.write_portfolio(["| C7 | 有阶段目标 | P1 | - | 进行中 |"])
        write_file(self.root / ".planning" / "stream-a" / "task_plan.md",
                   stream_body("实施 C7 切片", "in_progress"))
        drifts = self.make_guard()._scan_promise_drifts(self.now)
        self.assertFalse(any(d["kind"] == cg.PROMISE_DRIFT_STALE for d in drifts))

    def test_recent_ticket_clears_stale_and_logs_once(self):
        self.write_portfolio(["| C5 | 有工单目标 | P1 | - | 进行中 |"])
        write_file(self.root / ".scratch" / "topic-c5" / "issues" / "05-x.md",
                   "# 工单\n覆盖 C5。\n")
        guard = self.make_guard()
        drifts = guard._scan_promise_drifts(self.now)
        self.assertFalse(any(d["kind"] == cg.PROMISE_DRIFT_STALE for d in drifts))
        # 去重：同一进程重复扫描不重复记日志
        self.write_portfolio(["| C6 | 无活动目标 | P1 | - | 进行中 |"])
        first = guard._scan_promise_drifts(self.now)
        count = len(self.logs)
        second = guard._scan_promise_drifts(self.now)
        self.assertEqual(len(self.logs), count)
        self.assertEqual(first, second)
        self.assertTrue(any("承诺漂移" in line for line in self.logs))


if __name__ == "__main__":
    unittest.main()
