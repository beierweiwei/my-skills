#!/usr/bin/env python3
"""T341：guard 无进度任务巡检 + 逾期优先汇报 + 延期命令。"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

_TESTS = Path(__file__).resolve().parent
if str(_TESTS) not in sys.path:
    sys.path.insert(0, str(_TESTS))

from test_2221_stuck_detect import GuardHarness  # noqa: E402

from crew_cli import ops as ops_pkg  # noqa: E402
from crew_cli.guard import cli as guard_cli  # noqa: E402
from crew_cli.guard import progress_patrol as patrol  # noqa: E402
from crew_cli.guard.config import _config_defaults, load_config  # noqa: E402
from crew_cli.guard.engine import Guard  # noqa: E402

SKILL = Path(__file__).resolve().parent.parent
NOW_DT = datetime(2026, 12, 23, 12, 0, 0)
NOW = NOW_DT.timestamp()
OLD = NOW - 5 * 86400

PLAN_HEAD = "# Task Plan: {title}\n\n## Goal\ng\n\n## Next Step\n{next_step}\n\n## Phases\n"
PLAN_TAIL = "\n## Decisions Made\n| Decision | Rationale |\n|---|---|\n"


def _phase(name: str, status: str, *, owner: str = "builder",
           ongoing: str | None = None, todos=("- [ ] work",)) -> str:
    lines = [f"### Phase 1: {name}", f"- owner: {owner}"]
    lines.extend(todos)
    if ongoing is not None:
        lines.append(f"- 在途: {ongoing}")
    lines.append(f"- **Status:** {status}")
    return "\n".join(lines) + "\n"


def _write_flow(root: Path, slug: str, *, phase_body: str,
                next_step: str = "- 推进", old: bool = True,
                progress: list[str] | None = None,
                progress_old: bool = True) -> Path:
    folder = root / ".planning" / slug
    folder.mkdir(parents=True, exist_ok=True)
    plan = folder / "task_plan.md"
    plan.write_text(PLAN_HEAD.format(title=slug, next_step=next_step)
                    + phase_body + PLAN_TAIL, encoding="utf-8")
    stamp = OLD if old else NOW
    os.utime(plan, (stamp, stamp))
    if progress is not None:
        pp = folder / "progress.md"
        pp.write_text("# progress\n\n## 自动驾驶里程\n\n"
                      + "\n".join(progress) + "\n", encoding="utf-8")
        pstamp = OLD if progress_old else NOW
        os.utime(pp, (pstamp, pstamp))
    return plan


def _make_root(tmp: str) -> Path:
    root = Path(tmp) / "repo"
    (root / ".planning" / "portfolio").mkdir(parents=True)
    (root / ".planning" / "portfolio" / "task_plan.md").write_text(
        "# Task Plan: portfolio\n\n## Goal\ng\n\n## Phases\n", encoding="utf-8")
    return root


def _capture_ops(root: Path, *argv: str):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = ops_pkg.main(["--root", str(root), *argv])
    return code, out.getvalue(), err.getvalue()


class ConfigTest(unittest.TestCase):
    def test_defaults_and_clamps(self):
        defaults = _config_defaults()["guard"]
        self.assertEqual(60, defaults["progressPatrolMinutes"])
        self.assertEqual(120, defaults["progressPatrolStaleMinutes"])
        self.assertEqual(24, defaults["progressPatrolNearDueHours"])
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_root(tmp)
            (root / ".crew").mkdir()
            (root / ".crew" / "orchestration.json").write_text(json.dumps({
                "guard": {
                    "progressPatrolMinutes": 0,
                    "progressPatrolStaleMinutes": 2,
                    "progressPatrolNearDueHours": 999,
                }}), encoding="utf-8")
            cfg = load_config(root)["guard"]
            self.assertEqual(0, cfg["progressPatrolMinutes"])
            self.assertEqual(5, cfg["progressPatrolStaleMinutes"])
            self.assertEqual(168, cfg["progressPatrolNearDueHours"])

    def test_invalid_values_fall_back_to_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_root(tmp)
            (root / ".crew").mkdir()
            (root / ".crew" / "orchestration.json").write_text(json.dumps({
                "guard": {"progressPatrolMinutes": "x", "progressPatrolStaleMinutes": True,
                          "progressPatrolNearDueHours": None}}), encoding="utf-8")
            cfg = load_config(root)["guard"]
            self.assertEqual(60, cfg["progressPatrolMinutes"])
            self.assertEqual(120, cfg["progressPatrolStaleMinutes"])
            self.assertEqual(24, cfg["progressPatrolNearDueHours"])


class DetectionSortTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = _make_root(self._tmp.name)
        old_progress = ["- 2026-12-15 10:00 进展：已启动"]
        _write_flow(self.root, "overdue-flow", phase_body=_phase(
            "build", "in_progress",
            ongoing="开始 12-01，更新 12-20，预计结束 12-20"),
            progress=old_progress)
        _write_flow(self.root, "near-flow", phase_body=_phase(
            "verify", "in_progress", ongoing="预计结束 12-24 06:00"),
            progress=old_progress)
        _write_flow(self.root, "future-flow", phase_body=_phase(
            "docs", "pending", ongoing="预计结束 01-15"),
            progress=old_progress)
        _write_flow(self.root, "noeta-flow", phase_body=_phase(
            "no-eta", "in_progress"), progress=old_progress)
        _write_flow(self.root, "fresh-flow", phase_body=_phase(
            "active", "in_progress",
            ongoing="预计结束 12-20"), old=False,
            progress=["- 2026-12-23 11:30 刚刚有进展"], progress_old=False)
        _write_flow(self.root, "done-flow", phase_body=_phase(
            "done", "complete", ongoing="预计结束 12-01"),
            progress=old_progress)
        _write_flow(self.root, "paused-flow", phase_body=_phase(
            "paused", "in_progress", todos=("- [ ] ⏸ 等待 Captain 决定",)),
            progress=old_progress)
        self.cfg = load_config(self.root)["guard"]

    def test_collects_only_stale_sorted_by_due_priority(self):
        tasks = patrol.collect_stale_tasks(self.root, self.cfg, NOW)
        flows = [task["flow"] for task in tasks]
        self.assertEqual(["overdue-flow", "near-flow", "future-flow", "noeta-flow"], flows)
        self.assertEqual("overdue", tasks[0]["dueCategory"])
        self.assertEqual(3, tasks[0]["daysOverdue"])
        self.assertEqual("near", tasks[1]["dueCategory"])
        self.assertEqual("normal", tasks[2]["dueCategory"])
        self.assertEqual("none", tasks[3]["dueCategory"])
        self.assertEqual("无预计结束", tasks[3]["etaLabel"])
        self.assertNotIn("fresh-flow", flows)
        self.assertNotIn("done-flow", flows)
        self.assertNotIn("paused-flow", flows)

    def test_report_text_has_numbering_and_extension_instruction(self):
        report = patrol.collect_progress_report(self.root, self.cfg, NOW)
        text = report["text"]
        self.assertIn("任务进度巡检", text)
        self.assertIn("1. [已逾期 3 天] overdue-flow / build", text)
        self.assertIn("临近预计结束", text)
        self.assertIn("无预计结束", text)
        self.assertIn("crew ops plan extend", text)
        self.assertIn("crew guard patrol", text)
        self.assertEqual(4, report["total"])
        self.assertTrue(report["signature"])

    def test_stale_threshold_boundary(self):
        root = _make_root(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(root.parent))
        _write_flow(root, "recent", phase_body=_phase("a", "in_progress"),
                    progress=["- 2026-12-23 10:30 有进展"], progress_old=False)
        tasks = patrol.collect_stale_tasks(root, self.cfg, NOW)
        self.assertEqual([], tasks)
        _write_flow(root, "too-old", phase_body=_phase("b", "in_progress"),
                    old=True, progress=["- 2026-12-23 09:59 有进展"],
                    progress_old=True)
        flows = [task["flow"] for task in
                 patrol.collect_stale_tasks(root, self.cfg, NOW)]
        self.assertEqual(["too-old"], flows)

    def test_plan_mtime_is_progress_signal(self):
        root = _make_root(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(root.parent))
        _write_flow(root, "mtime-old", phase_body=_phase("a", "in_progress"),
                    old=True)
        _write_flow(root, "mtime-new", phase_body=_phase("b", "in_progress"),
                    old=False)
        flows = [task["flow"] for task in
                 patrol.collect_stale_tasks(root, self.cfg, NOW)]
        self.assertEqual(["mtime-old"], flows)

    def test_custom_portfolio_dir_is_excluded(self):
        root = _make_root(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(root.parent))
        (root / ".crew").mkdir()
        (root / ".crew" / "orchestration.json").write_text(
            json.dumps({"portfolioDir": ".planning/my-portfolio"}),
            encoding="utf-8")
        _write_flow(root, "my-portfolio", phase_body=_phase(
            "flow", "in_progress", ongoing="预计结束 12-20"),
            progress=["- 2026-12-15 10:00 进展"])
        cfg = load_config(root)["guard"]
        self.assertEqual([], patrol.collect_stale_tasks(root, cfg, NOW))

    def test_eta_year_rollover_around_new_year(self):
        jan = datetime(2027, 1, 2, 12, 0, 0)
        dt, label = patrol._parse_eta("预计结束 12-30", jan)
        self.assertEqual((2026, 12, 30), (dt.year, dt.month, dt.day))
        self.assertEqual("12-30", label)
        dec = datetime(2026, 12, 23, 12, 0, 0)
        dt2, _ = patrol._parse_eta("预计结束 01-15", dec)
        self.assertEqual((2027, 1, 15), (dt2.year, dt2.month, dt2.day))

    def test_paused_inflight_excluded(self):
        root = _make_root(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(root.parent))
        _write_flow(root, "paused", phase_body=_phase(
            "p", "in_progress", ongoing="⏸ 待 Captain 确认，预计结束 12-20"))
        self.assertEqual([], patrol.collect_stale_tasks(root, self.cfg, NOW))


class PatrolMixinTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = _make_root(self._tmp.name)
        self.crew = self.root / ".crew" / "runtime"
        (self.crew / "inbox").mkdir(parents=True)
        _write_flow(self.root, "stale-flow", phase_body=_phase(
            "build", "in_progress", ongoing="预计结束 12-20"),
            progress=["- 2026-12-15 10:00 进展"])
        self.cfg = load_config(self.root)["guard"]

    def make_guard(self, notify_calls):
        return Guard(
            root=self.root, crew_dir=self.crew, helm="helm-1",
            list_agents=lambda: [], prompt=lambda *_a: False,
            notify=lambda title, body: (notify_calls.append((title, body)), True)[1],
            log_fn=lambda _line: None)

    def test_hourly_frequency_dedupe_and_persistence(self):
        calls: list[tuple] = []
        guard = self.make_guard(calls)
        first = guard._run_progress_patrol(self.cfg, NOW)
        self.assertTrue(first["due"])
        self.assertTrue(first["reported"])
        self.assertEqual(1, len(calls))
        self.assertEqual(1, len(list((self.crew / "inbox").glob("notify-*.json"))))
        notification = json.loads(
            next((self.crew / "inbox").glob("notify-*.json")).read_text(encoding="utf-8"))
        self.assertEqual("notification", notification["kind"])
        self.assertTrue(notification["receipt_required"])
        self.assertIn("crew ops plan extend", notification["message"])
        self.assertIn("stale-flow / build", notification["message"])
        self.assertFalse((self.crew / "guard.wake").exists())
        state = json.loads(
            (self.crew / "guard.progress-patrol.json").read_text(encoding="utf-8"))
        self.assertEqual(NOW, state["lastRunAt"])
        # 同小时不再上报
        second = guard._run_progress_patrol(self.cfg, NOW + 600)
        self.assertFalse(second["due"])
        self.assertEqual(1, len(calls))
        # 重启后同小时仍不重复（状态持久化）
        calls2: list[tuple] = []
        restarted = self.make_guard(calls2)
        third = restarted._run_progress_patrol(self.cfg, NOW + 1200)
        self.assertFalse(third["due"])
        self.assertEqual(0, len(calls2))
        # 下一小时窗口再次提醒（每小时最多一轮）
        fourth = restarted._run_progress_patrol(self.cfg, NOW + 3601)
        self.assertTrue(fourth["due"])
        self.assertTrue(fourth["reported"])
        self.assertEqual(1, len(calls2))

    def test_disabled_and_no_tasks(self):
        calls: list[tuple] = []
        guard = self.make_guard(calls)
        disabled = dict(self.cfg, progressPatrolMinutes=0)
        result = guard._run_progress_patrol(disabled, NOW)
        self.assertFalse(result["enabled"])
        self.assertEqual(0, len(calls))
        self.assertFalse((self.crew / "guard.progress-patrol.json").exists())
        # 无无进度任务：到点检查但不上报
        report_root = _make_root(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(report_root.parent))
        (report_root / ".crew" / "runtime" / "inbox").mkdir(parents=True)
        calls2: list[tuple] = []
        quiet = Guard(
            root=report_root, crew_dir=report_root / ".crew" / "runtime",
            helm="helm-1", list_agents=lambda: [], prompt=lambda *_a: False,
            notify=lambda title, body: (calls2.append((title, body)), True)[1],
            log_fn=lambda _line: None)
        cfg = load_config(report_root)["guard"]
        result = quiet._run_progress_patrol(cfg, NOW)
        self.assertTrue(result["due"])
        self.assertEqual(0, result["total"])
        self.assertFalse(result["reported"])
        self.assertEqual(0, len(calls2))


class ExtendCommandTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = _make_root(self._tmp.name)
        self.plan = _write_flow(
            self.root, "demo",
            phase_body=_phase("build", "in_progress",
                              ongoing="开始 12-01，更新 12-20，预计结束 12-23"),
            old=False)
        portfolio = self.root / ".planning" / "portfolio" / "task_plan.md"
        portfolio.write_text(
            "# Task Plan: portfolio\n\n## Goal\ng\n\n## Phases\n\n"
            "### Phase 1: demo\n- plan: `.planning/demo/task_plan.md`\n"
            "- owner: helm\n- **Status:** in_progress\n\n"
            "## Decisions Made\n| Decision | Rationale |\n|---|---|\n",
            encoding="utf-8")

    def test_extend_updates_eta_records_decision_and_refreshes_board(self):
        code, out, err = _capture_ops(
            self.root, "plan", "extend", "--flow", "demo", "--phase", "1",
            "--eta", "12-30", "--reason", "等上游接口")
        self.assertEqual(0, code, err)
        self.assertIn("第 1 次延期", out)
        text = self.plan.read_text(encoding="utf-8")
        self.assertIn("开始 12-01，更新 12-20，预计结束 12-30", text)
        self.assertIn(
            "| 延期记录【build】#1：预计结束 12-30（原 12-23） | "
            "Captain 决策：等上游接口 |", text)
        self.assertTrue((self.root / "docs" / "进度追踪.md").is_file())
        code, out, err = _capture_ops(
            self.root, "plan", "extend", "--flow", "demo", "--phase", "build",
            "--eta", "01-05 18:00", "--reason", "再次延期")
        self.assertEqual(0, code, err)
        text = self.plan.read_text(encoding="utf-8")
        self.assertIn("预计结束 01-05 18:00", text)
        self.assertIn("延期记录【build】#2：预计结束 01-05 18:00（原 12-30）",
                      text)

    def test_extend_inserts_inflight_line_when_missing(self):
        path = _write_flow(self.root, "no-inflight",
                           phase_body=_phase("work", "in_progress"), old=False)
        code, _out, err = _capture_ops(
            self.root, "plan", "extend", "--flow", "no-inflight",
            "--phase", "1", "--eta", "12-30")
        self.assertEqual(0, code, err)
        text = path.read_text(encoding="utf-8")
        self.assertIn("- 在途: 预计结束 12-30\n- **Status:** in_progress", text)
        self.assertIn("Captain 决策：Captain 决策延期", text)

    def test_extend_rejects_invalid_eta_and_unknown_phase_without_write(self):
        original = self.plan.read_text(encoding="utf-8")
        for eta in ("2026-12-30", "13-40", "12-32", "12-30 25:00", ""):
            code, _out, err = _capture_ops(
                self.root, "plan", "extend", "--flow", "demo", "--phase", "1",
                "--eta", eta)
            self.assertNotEqual(0, code, repr(eta))
            self.assertIn("--eta", err)
            self.assertEqual(original, self.plan.read_text(encoding="utf-8"))
        code, _out, err = _capture_ops(
            self.root, "plan", "extend", "--flow", "demo", "--phase", "9",
            "--eta", "12-30")
        self.assertNotEqual(0, code)
        self.assertIn("未找到 Phase", err)
        self.assertEqual(original, self.plan.read_text(encoding="utf-8"))


class PatrolRunOnceHookTest(GuardHarness):
    def test_run_once_calls_patrol_without_wake_side_effect(self):
        _write_flow(self.root, "stale-hook", phase_body=_phase(
            "build", "in_progress", ongoing="预计结束 12-20"),
            progress=["- 2020-01-01 10:00 old"])
        for path in (self.root / ".planning" / "stale-hook").iterdir():
            os.utime(path, (1_600_000_000, 1_600_000_000))
        guard = self.make_guard()
        result = guard.run_once()
        self.assertIn("progressPatrol", result)
        self.assertTrue(result["progressPatrol"]["enabled"])
        self.assertEqual(1, result["progressPatrol"]["total"])
        self.assertEqual(["stale-hook::build"],
                         json.loads((self.crew / "guard.progress-patrol.json")
                                    .read_text(encoding="utf-8"))["lastKeys"])


class DocsAndCliExposureTest(unittest.TestCase):
    def test_docs_and_templates_expose_patrol_and_extend(self):
        core = (SKILL / "references/orchestration-core.md").read_text(encoding="utf-8")
        for needle in ("无进度任务巡检", "crew guard patrol", "crew ops plan extend",
                       "逾期"):
            self.assertIn(needle, core)
        skill = (SKILL / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("crew guard patrol", skill)
        self.assertIn("extend", skill)
        babysit = (SKILL / "templates/playbooks/babysit.md").read_text(encoding="utf-8")
        self.assertIn("任务进度巡检", babysit)
        self.assertIn("crew ops plan extend", babysit)
        stream = (SKILL / "templates/plans/stream-task_plan.md").read_text(
            encoding="utf-8")
        self.assertIn("- 在途:", stream)
        self.assertIn("crew ops plan extend", stream)
        cfg_tpl = (SKILL / "templates/project.config.json").read_text(encoding="utf-8")
        for key in ("progressPatrolMinutes", "progressPatrolStaleMinutes",
                    "progressPatrolNearDueHours"):
            self.assertIn(key, cfg_tpl)
        help_text = guard_cli.build_parser().format_help()
        self.assertIn("任务进度巡检", help_text)
        self.assertIn("progressPatrolMinutes", help_text)
        self.assertIn("crew ops plan extend", help_text)

    def test_guard_patrol_cli_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_root(tmp)
            _write_flow(root, "cli-flow", phase_body=_phase(
                "build", "in_progress", ongoing="预计结束 12-20"),
                progress=["- 2020-01-01 10:00 很久以前"])
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = guard_cli.main(["patrol", "--root", str(root), "--json"])
            self.assertEqual(0, code, err.getvalue())
            payload = json.loads(out.getvalue())
            self.assertEqual(1, payload["total"])
            self.assertEqual("cli-flow", payload["tasks"][0]["flow"])
            self.assertTrue(payload["tasks"][0]["key"].startswith("cli-flow::"))


if __name__ == "__main__":
    unittest.main()
