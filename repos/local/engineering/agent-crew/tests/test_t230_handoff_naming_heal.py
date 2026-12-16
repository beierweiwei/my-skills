#!/usr/bin/env python3
"""T230：handoff 命名扁平化、failed 自愈、清理队列与首报可观测。

覆盖：
A 命名：扁平递增、seq 持久化、旧代名基准解析、32 字符/合法性校验。
B failed 自愈：reaper registry 权威；guard registry 自愈/显式 reset。
C 清理队列：幂等入队、有界重试、总舵/现役保护、容量上限、损坏 fail-safe。
D 首报：firstReportAt/firstReportSec、幂等、agent-log 事件、缺字段 fail-safe。
E brief：路径写回 handoff 且文件可读。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from crew_cli.reaper import helm as helm  # noqa: E402


def _load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


GUARD = _load("t230_guard_mod", "crew-guard.py")


def _no_stuck(agents, now):
    return []


def make_guard(tmp: str, name: str = "helm-case_zhiwan-15-1-4-11-b3-2"):
    guard = object.__new__(GUARD.Guard)
    guard.root = Path(tmp) / "proj"
    guard.crew_dir = Path(tmp) / "crew"
    guard.root.mkdir(parents=True, exist_ok=True)
    guard.crew_dir.mkdir(parents=True, exist_ok=True)
    (guard.root / ".planning").mkdir(parents=True, exist_ok=True)
    guard.helm = name
    guard.logs: list[str] = []
    guard.log = lambda message: guard.logs.append(message)
    guard.dispatch = lambda root, args: (0, "", "")
    guard.clock = lambda: 1_000_000.0
    return guard


class NamingTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.guard = make_guard(self._tmp.name)

    def test_flat_incremental_with_persisted_seq(self):
        (self.guard.root / ".planning" / "orchestration.json").write_text(
            json.dumps({"projectName": "case_zhiwan"}), encoding="utf-8")
        agents = [{"name": self.guard.helm}]
        first = self.guard._successor_name(agents)
        second = self.guard._successor_name(agents)
        self.assertEqual("helm-case_zhiwan-r1", first)
        self.assertEqual("helm-case_zhiwan-r2", second)
        self.assertTrue(GUARD.HERDR_AGENT_NAME_RE.match(first))
        seq_file = self.guard.crew_dir / GUARD.HELM_NAME_SEQ_FILE
        self.assertEqual("2", seq_file.read_text(encoding="utf-8").strip())

    def test_collision_skips_existing_name(self):
        (self.guard.root / ".planning" / "orchestration.json").write_text(
            json.dumps({"projectName": "case_zhiwan"}), encoding="utf-8")
        (self.guard.crew_dir / GUARD.HELM_NAME_SEQ_FILE).write_text(
            "0\n", encoding="utf-8")
        agents = [{"name": self.guard.helm},
                  {"name": "helm-case_zhiwan-r1"}]
        self.assertEqual("helm-case_zhiwan-r2",
                         self.guard._successor_name(agents))

    def test_old_generation_name_base_and_seq(self):
        self.assertEqual(
            "helm-case_zhiwan",
            GUARD.helm_name_base("helm-case_zhiwan-15-1-4-11-b3-2"))
        self.assertEqual("helm-case_zhiwan",
                         GUARD.helm_name_base("helm-case_zhiwan-r7"))
        self.assertEqual(7, GUARD.parse_helm_seq("helm-case_zhiwan-r7"))
        self.assertEqual(0, GUARD.parse_helm_seq("helm-case_zhiwan-2-2"))

    def test_long_project_name_fits_herdr_limit(self):
        base = GUARD.helm_name_base(self.guard.helm, "p" * 60)
        candidate = GUARD.fit_helm_name(base, 12)
        self.assertLessEqual(len(candidate), GUARD.HELM_NAME_MAX)
        self.assertTrue(GUARD.HERDR_AGENT_NAME_RE.match(candidate))

    def test_illegal_base_sanitized(self):
        for base in ("9bad", "", "中文"):
            candidate = GUARD.fit_helm_name(base, 3)
            self.assertTrue(GUARD.HERDR_AGENT_NAME_RE.match(candidate),
                            candidate)
            self.assertLessEqual(len(candidate), GUARD.HELM_NAME_MAX)


def _snapshot(tabs, panes, agents) -> dict:
    return {"tabs": tabs, "panes": panes, "agents": agents}


def _helm_agent(name: str, pane: str, tab: str, status: str) -> dict:
    return {"name": name, "pane_id": pane, "tab_id": tab,
            "agent_status": status}


class FailedSelfHealTest(unittest.TestCase):
    def test_reaper_failed_uses_unique_registry_helm(self):
        snap = _snapshot(
            [{"tab_id": "t1", "label": "总舵"},
             {"tab_id": "t2", "label": "总舵"}],
            [{"pane_id": "p1", "tab_id": "t1"},
             {"pane_id": "p2", "tab_id": "t2"}],
            [_helm_agent("helm-old", "p1", "t1", "idle"),
             _helm_agent("helm-new", "p2", "t2", "idle")],
        )
        registry = {
            "helm-old": {"role": "helm", "pane": "p1",
                         "startedAt": "2026-12-10T08:00:00Z"},
            "helm-new": {"role": "helm", "pane": "p2",
                         "startedAt": "2026-12-10T09:00:00Z"},
        }
        handoff = {"phase": "done", "result": "failed",
                   "old": "helm-old", "new": "helm-stale"}
        current = helm.resolve_current_helm(handoff, registry, snap)
        self.assertEqual("helm-new", current.agent)
        self.assertEqual("registry:helm-new", current.source)
        self.assertEqual("helm-stale", current.handoff_stale)

    def test_reaper_failed_without_locatable_helm_stays_unknown(self):
        snap = _snapshot([], [], [])
        registry = {"helm-ghost": {"role": "helm", "pane": "p9",
                                   "startedAt": "2026-12-10T09:00:00Z"}}
        current = helm.resolve_current_helm(
            {"phase": "done", "result": "failed", "new": "helm-ghost"},
            registry, snap)
        self.assertEqual("unknown", current.source)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.guard = make_guard(self._tmp.name, "helm-old")
        self.written: list[dict] = []
        self.guard._write_handoff = lambda **kw: self.written.append(kw)
        self.guard._notify_handoff = lambda *args: None
        self.guard._dispatch_registry = lambda: {
            "helm-old": {"role": "helm", "pane": "p1",
                         "startedAt": "2026-12-10T08:00:00Z"},
            "helm-new": {"role": "helm", "pane": "p2",
                         "startedAt": "2026-12-10T09:00:00Z"},
        }
        self.guard.stuck_detect = _no_stuck
        self.agents = [_helm_agent("helm-new", "p2", "t2", "idle")]

    def test_guard_registry_self_heal_rewrites_handoff(self):
        fields = {"new": "helm-new", "old": "helm-old", "result": "failed"}
        healed = self.guard._recover_failed_handoff_via_registry(
            fields, self.agents)
        self.assertTrue(healed)
        update = self.written[-1]
        self.assertEqual("done", update["phase"])
        self.assertEqual("ok", update["result"])
        self.assertEqual("helm-new", update["new"])
        self.assertEqual("p2", update["newPane"])
        self.assertEqual("t2", update["newTab"])
        self.assertEqual("failed", update["recoveredFrom"])
        self.assertEqual("", update["error"])
        self.assertEqual("helm-new", self.guard.helm)

    def test_guard_registry_self_heal_requires_live_unique_agent(self):
        self.guard._dispatch_registry = lambda: {
            "helm-new": {"role": "helm", "pane": "p2"}}
        self.assertFalse(self.guard._recover_failed_handoff_via_registry(
            {"new": "helm-new"}, []))
        duplicate = self.agents + [_helm_agent("helm-new", "p2", "t2", "idle")]
        self.assertFalse(self.guard._recover_failed_handoff_via_registry(
            {"new": "helm-new"}, duplicate))

    def test_blocked_successor_does_not_self_heal(self):
        agents = [_helm_agent("helm-new", "p2", "t2", "blocked")]
        self.assertFalse(self.guard._recover_failed_handoff_via_registry(
            {"new": "helm-new"}, agents))
        self.assertEqual([], self.written)

    def test_unknown_successor_does_not_self_heal(self):
        agents = [_helm_agent("helm-new", "p2", "t2", "unknown")]
        self.assertFalse(self.guard._recover_failed_handoff_via_registry(
            {"new": "helm-new"}, agents))
        self.assertEqual([], self.written)

    def test_working_successor_self_heals(self):
        agents = [_helm_agent("helm-new", "p2", "t2", "working")]
        self.assertTrue(self.guard._recover_failed_handoff_via_registry(
            {"new": "helm-new"}, agents))
        self.assertEqual("ok", self.written[-1]["result"])

    def test_approval_pending_successor_does_not_self_heal(self):
        self.guard.stuck_detect = lambda agents, now: [
            {"agent": "helm-new", "pane": "p2"}]
        self.assertFalse(self.guard._recover_failed_handoff_via_registry(
            {"new": "helm-new"}, self.agents))
        self.assertEqual([], self.written)

    def test_first_report_heal_rejects_unknown_successor(self):
        self.guard._inbox_receipts = lambda: [
            {"from": "helm-new", "status": "done",
             "ts": "2026-12-10T10:00:00Z"}]
        fields = {"new": "helm-new", "startedAt": "2026-12-10T09:00:00Z"}
        self.assertFalse(self.guard._recover_failed_handoff(
            fields, [_helm_agent("helm-new", "p2", "t2", "unknown")]))
        self.assertEqual([], self.written)

    def test_blocked_failed_stays_failed_without_cleanup(self):
        # P1-1 回归：blocked 失败后不继续到残留清理（不关旧舵 pane/tab）。
        fields = {
            "phase": "done", "result": "failed", "old": "helm-old",
            "new": "helm-new", "retry": "0",
            "error": "首报等待: 继任 helm-new blocked（连续 3 轮）",
        }
        cleaned: list[bool] = []
        self.guard._read_handoff = lambda: dict(fields)
        self.guard._recover_failed_handoff = lambda f, a: False
        self.guard._reclaim_residual_old_helm = (
            lambda f, a: cleaned.append(True))
        self.guard.handoff_failed_noted = False
        result = self.guard._check_handoff(
            [_helm_agent("helm-new", "p2", "t2", "blocked")])
        self.assertEqual("none", result["action"])
        self.assertEqual([], self.written)
        self.assertEqual([], cleaned)

    def test_guard_config_fallback_when_registry_has_no_helm(self):
        (self.guard.root / ".planning" / "orchestration.json").write_text(
            json.dumps({"helm": {"agentName": "helm-new"}}), encoding="utf-8")
        self.guard._dispatch_registry = dict
        self.assertTrue(self.guard._recover_failed_handoff_via_registry(
            {"new": "helm-old"}, self.agents))

    def test_explicit_reset_clears_failed_state(self):
        early = self.guard._resolve_failed_handoff(
            {"reset": "1", "result": "failed"}, self.agents)
        self.assertEqual({"action": "none"}, early[3])
        update = self.written[-1]
        self.assertEqual("ok", update["result"])
        self.assertEqual("", update["error"])
        self.assertEqual("explicit-reset", update["recoveredFrom"])


class CleanupQueueTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.guard = make_guard(self._tmp.name, "helm-live")
        self.tabs = [
            {"tab_id": "t1", "label": "总舵·旧", "focused": False},
            {"tab_id": "t2", "label": "总舵", "focused": False},
            {"tab_id": "t3", "label": "工作", "focused": False},
        ]
        self.panes = [
            {"pane_id": "p1", "tab_id": "t1", "focused": False},
            {"pane_id": "p2", "tab_id": "t2", "focused": False},
            {"pane_id": "p9", "tab_id": "t9", "focused": False},
        ]
        self.agents = [_helm_agent("helm-live", "p9", "t9", "idle")]
        self.guard.list_tabs = lambda: self.tabs
        self.guard.list_panes = lambda: self.panes
        self.guard.list_agents = lambda: self.agents
        self.calls: list[list[str]] = []
        self.results: list[tuple[int, str, str]] = []
        self.guard.dispatch = self._dispatch

    def _dispatch(self, root, args):
        self.calls.append(args)
        if self.results:
            return self.results.pop(0)
        return 0, "", ""

    def _items(self) -> dict:
        return self.guard._load_cleanup_queue()["items"]

    def test_enqueue_is_idempotent(self):
        self.guard._cleanup_enqueue("tab", "t3", "first")
        self.guard._cleanup_enqueue("tab", "t3", "second")
        items = self._items()
        self.assertEqual(1, len(items))
        self.assertEqual(0, items["tab:t3"]["attempts"])
        self.assertEqual("second", items["tab:t3"]["reason"])

    def test_retry_is_bounded_and_idempotent(self):
        self.guard._cleanup_enqueue("tab", "t3", "boom")
        self.results = [(1, "", "fail")] * 5
        for _ in range(4):
            self.guard._process_cleanup_queue(self.agents)
        item = self._items()["tab:t3"]
        self.assertEqual(GUARD.CLEANUP_MAX_ATTEMPTS, item["attempts"])
        self.assertTrue(item["exhausted"])
        self.assertEqual(GUARD.CLEANUP_MAX_ATTEMPTS, len(self.calls))

    def test_helm_label_tab_never_auto_closed(self):
        self.guard._cleanup_enqueue("tab", "t2", "protected")
        self.guard._process_cleanup_queue(self.agents)
        self.assertEqual([], self.calls)
        self.assertNotIn("tab:t2", self._items())

    def test_old_handoff_tab_allowed_to_close(self):
        # 旧舵 pane 已关闭、tab 已空，才允许带 allowHelm 标记关闭。
        self.panes = [
            {"pane_id": "p2", "tab_id": "t2", "focused": False},
            {"pane_id": "p9", "tab_id": "t9", "focused": False},
        ]
        self.guard.list_panes = lambda: self.panes
        self.guard._cleanup_enqueue(
            "tab", "t1", "old helm", allow_helm=True)
        self.guard._process_cleanup_queue(self.agents)
        self.assertEqual(1, len(self.calls))
        self.assertEqual("tab", self.calls[0][0])
        self.assertNotIn("tab:t1", self._items())

    def test_current_pane_protected(self):
        self.guard._cleanup_enqueue(
            "pane", "p9", "current", allow_helm=True)
        self.guard._process_cleanup_queue(self.agents)
        self.assertEqual([], self.calls)
        self.assertNotIn("pane:p9", self._items())

    def test_success_removes_item_and_failure_keeps(self):
        self.guard._cleanup_enqueue("tab", "t3", "x")
        self.results = [(1, "", "fail"), (0, "", "")]
        self.guard._process_cleanup_queue(self.agents)
        self.assertIn("tab:t3", self._items())
        self.guard._process_cleanup_queue(self.agents)
        self.assertNotIn("tab:t3", self._items())

    def test_queue_is_capped(self):
        for index in range(GUARD.CLEANUP_QUEUE_MAX_ITEMS + 5):
            self.guard._cleanup_enqueue("tab", f"tx{index}", "x")
        self.assertLessEqual(len(self._items()), GUARD.CLEANUP_QUEUE_MAX_ITEMS)

    def test_corrupt_queue_is_fail_safe(self):
        (self.guard.crew_dir / GUARD.CLEANUP_QUEUE_FILE).write_text(
            "{not-json", encoding="utf-8")
        self.guard._process_cleanup_queue(self.agents)
        self.assertEqual([], self.calls)


class FirstReportTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.guard = make_guard(self._tmp.name, "helm-old")
        self.written: list[dict] = []
        self.audit: list[tuple] = []
        self.guard._write_handoff = lambda **kw: self.written.append(kw)
        self.guard._audit_agent_log = (
            lambda action, name, **kw: self.audit.append((action, name, kw)))
        self.guard._notify_handoff = lambda *args: None
        self.guard._inbox_receipts = list

    def test_record_first_report_and_duration(self):
        fields = {"startedAt": "2026-12-11T00:00:00Z",
                  "time": "2026-12-11T00:00:00Z"}
        first = self.guard._record_first_report(
            "helm-new", fields, "2026-12-11T00:02:05Z", "receipt")
        self.assertEqual("2026-12-11T00:02:05Z", first)
        self.assertEqual("125", fields["firstReportSec"])
        self.assertEqual("125", self.written[-1]["firstReportSec"])
        self.assertEqual("handoff-first-report", self.audit[-1][0])
        self.assertEqual("125", self.audit[-1][2]["durationSec"])

    def test_record_first_report_is_idempotent(self):
        fields = {"startedAt": "2026-12-11T00:00:00Z"}
        self.guard._record_first_report(
            "helm-new", fields, "2026-12-11T00:01:00Z", "receipt")
        count = len(self.written)
        self.guard._record_first_report(
            "helm-new", fields, "2026-12-11T00:02:00Z", "receipt")
        self.assertEqual(count, len(self.written))
        self.assertEqual(1, len(self.audit))

    def test_wait_records_first_report_on_status_done_without_receipt(self):
        fields = {"new": "helm-new", "old": "helm-old",
                  "oldPane": "p1", "oldTab": "t1",
                  "startedAt": "2026-12-11T00:00:00Z"}
        agents = [_helm_agent("helm-new", "p2", "t2", "done")]
        ctx, early = self.guard._continue_handoff_wait(fields, agents)
        self.assertIsNone(early)
        self.assertIsNotNone(ctx)
        self.assertTrue(fields.get("firstReportAt"))
        self.assertEqual("status=done", self.audit[-1][2]["source"])

    def test_missing_started_at_is_fail_safe(self):
        fields = {"new": "helm-new", "old": "helm-old"}
        agents = [_helm_agent("helm-new", "p2", "t2", "done")]
        ctx, early = self.guard._continue_handoff_wait(fields, agents)
        self.assertIsNone(early)
        self.assertIsNotNone(ctx)
        self.assertTrue(fields.get("firstReportAt"))
        self.assertEqual("", fields.get("firstReportSec"))

    def test_brief_file_written_and_recorded(self):
        ctx = {"base": {}, "successor": "helm-new", "ctx_k": 600, "pct": 0.6}
        self.assertIsNone(self.guard._handoff_send_brief(ctx))
        brief = Path(ctx["base"]["briefFile"])
        self.assertTrue(brief.exists())
        self.assertIn("交接接手", brief.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
