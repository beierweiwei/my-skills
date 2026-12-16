#!/usr/bin/env python3
"""T204：handoff/registry 矛盾修复与交接成本收敛。

覆盖：
A 读侧权威分层：phase=done + registry 前进 → registry 权威 + handoff_stale；
  phase=started 冲突仍 unknown；--assume-current-helm 合法/非法。
B 冲突口径（T292）：unknown 时零关闭（只报告）；known 现役时旧 helm 仅
  idle/closed 回收，done/working 只报告；handoff.new 不在 registry 但 pane
  仍在 → 按名字回收。
C 写侧：guard.log 嵌 JSON 截断。
D doctor：handoff.registry 检查注册。
E preflight/pane-audit 摘要 ≤2KB。
"""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from crew_cli.reaper import helm as helm  # noqa: E402
from crew_cli.reaper import reconcile as reconcile_mod  # noqa: E402

WS = "wTest"


def tab(tab_id: str, label: str = "总舵", focused: bool = False) -> dict:
    return {"tab_id": tab_id, "label": label, "focused": focused,
            "workspace_id": WS}


def pane(pane_id: str, tab_id: str) -> dict:
    return {"pane_id": pane_id, "tab_id": tab_id, "workspace_id": WS}


def agent(name: str, pane_id: str, tab_id: str, status: str) -> dict:
    return {"name": name, "pane_id": pane_id, "tab_id": tab_id,
            "agent_status": status, "workspace_id": WS}


def registry_entry(pane_id: str, started_at: str) -> dict:
    return {"role": "helm", "runtime": "qoder", "pane": pane_id,
            "startedAt": started_at}


def snapshot(tabs, panes, agents) -> dict:
    return {"tabs": tabs, "panes": panes, "agents": agents}


def _load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class ResolveTest(unittest.TestCase):
    """A：读侧权威分层。"""

    def setUp(self):
        self.snap = snapshot(
            [tab("tGS"), tab("tGY")],
            [pane("w12:p1", "tGS"), pane("w12:p3", "tGY")],
            [agent("helm-old", "w12:p1", "tGS", "done"),
             agent("helm-new", "w12:p3", "tGY", "idle")],
        )
        self.registry = {
            "helm-old": registry_entry("w12:p1", "2026-11-10T08:00:00Z"),
            "helm-new": registry_entry("w12:p3", "2026-11-12T09:00:00Z"),
        }

    def _handoff(self, **overrides) -> dict:
        base = {
            "phase": "done", "result": "ok", "old": "helm-old",
            "oldPane": "w12:p1", "oldTab": "tGS",
            "new": "helm-stale", "newPane": "w12:p9", "newTab": "tGX",
            "time": "2026-11-12T09:00:00Z",
        }
        base.update(overrides)
        return base

    def test_done_registry_authoritative_with_stale_marker(self):
        current = helm.resolve_current_helm(
            self._handoff(), self.registry, self.snap)
        self.assertEqual("registry:helm-new", current.source)
        self.assertEqual("helm-new", current.agent)
        self.assertEqual("helm-stale", current.handoff_stale)

    def test_started_conflict_still_unknown(self):
        current = helm.resolve_current_helm(
            self._handoff(phase="started", new="helm-stale"),
            self.registry, self.snap)
        self.assertEqual("unknown", current.source)
        self.assertIn("矛盾", current.reason)

    def test_assume_valid(self):
        current = helm.resolve_current_helm(
            self._handoff(), self.registry, self.snap, assume="helm-new")
        self.assertEqual("assume:helm-new", current.source)
        self.assertEqual("w12:p3", current.pane)

    def test_assume_unknown_name_rejected(self):
        current = helm.resolve_current_helm(
            self._handoff(), self.registry, self.snap, assume="helm-ghost")
        self.assertEqual("unknown", current.source)
        self.assertIn("不在 registry/agent list", current.reason)

    def test_assume_rejects_non_helm_role(self):
        registry = {"worker": {"role": "builder", "pane": "w12:p1",
                               "startedAt": "2026-11-12T09:00:00Z"}}
        current = helm.resolve_current_helm(
            {}, registry, self.snap, assume="worker")
        self.assertEqual("unknown", current.source)
        self.assertIn("role≠helm", current.reason)

    def test_empty_newtab_resolves_from_agent(self):
        handoff = {"phase": "done", "result": "ok", "old": "helm-old",
                   "oldPane": "w12:p1", "oldTab": "tGS",
                   "new": "helm-new", "newPane": "w12:p3", "newTab": ""}
        current = helm.resolve_current_helm(handoff, {}, self.snap)
        self.assertEqual("handoff:new", current.source)
        self.assertEqual("tGY", current.tab)

    def test_registry_tie_still_unknown(self):
        registry = {
            "a": registry_entry("w12:p1", "2026-11-12T09:00:00Z"),
            "b": registry_entry("w12:p3", "2026-11-12T09:00:00Z"),
        }
        current = helm.resolve_current_helm(self._handoff(), registry, self.snap)
        self.assertEqual("unknown", current.source)


class ReconcileTest(unittest.TestCase):
    """B：冲突/unknown 仍回收已关闭旧 helm。"""

    def _report(self, handoff, registry, snap):
        return reconcile_mod.reconcile(
            snap, registry, handoff,
            whitelist_prefixes=("Captain·", "流程优化·"),
            helm_labels=("总舵",),
            empty_probe=None,
        )

    def test_done_conflict_reclaims_old_and_stale(self):
        snap = snapshot(
            [tab("tGS"), tab("tGY")],
            [pane("w12:p1", "tGS"), pane("w12:p3", "tGY")],
            [agent("helm-old", "w12:p1", "tGS", "idle"),
             agent("helm-new", "w12:p3", "tGY", "idle")],
        )
        registry = {
            "helm-old": registry_entry("w12:p1", "2026-11-10T08:00:00Z"),
            "helm-new": registry_entry("w12:p3", "2026-11-12T09:00:00Z"),
        }
        handoff = {"phase": "done", "result": "ok", "old": "helm-old",
                   "oldPane": "w12:p1", "oldTab": "tGS",
                   "new": "helm-stale", "newPane": "w12:p9", "newTab": "tGX"}
        report = self._report(handoff, registry, snap)
        self.assertEqual("registry:helm-new", report.current.source)
        self.assertEqual("helm-stale", report.current.handoff_stale)
        targets = {action.target for action in report.actions}
        self.assertIn("w12:p1", targets)  # 旧 helm-old idle 被回收
        self.assertNotIn("w12:p3", targets)  # 现役不动

    def test_unknown_reports_only_no_close(self):
        # T292：unknown 时零关闭（即使旧 helm 明确 closed 也只报告）。
        snap = snapshot(
            [tab("tGS"), tab("tGY")],
            [pane("w12:p1", "tGS"), pane("w12:p3", "tGY")],
            [agent("helm-old", "w12:p1", "tGS", "closed"),
             agent("helm-new", "w12:p3", "tGY", "working")],
        )
        # started + registry 唯一最新 helm-other ≠ handoff.new → unknown
        registry = {
            "helm-old": registry_entry("w12:p1", "2026-11-10T08:00:00Z"),
            "helm-other": registry_entry("w12:p3", "2026-11-12T09:00:00Z"),
        }
        handoff = {"phase": "started", "result": "ok", "old": "helm-old",
                   "oldPane": "w12:p1", "oldTab": "tGS",
                   "new": "helm-new", "newPane": "w12:p3", "newTab": "tGY"}
        report = self._report(handoff, registry, snap)
        self.assertEqual("unknown", report.current.source)
        self.assertEqual([], report.actions)
        old = next(f for f in report.old_helm if f.name == "helm-old")
        self.assertEqual("report", old.decision)
        self.assertIn("无法判定", old.reason)

    def test_handoff_new_not_in_registry_reclaimed_when_idle(self):
        snap = snapshot(
            [tab("tGS"), tab("tGY"), tab("tGV")],
            [pane("w12:p1", "tGS"), pane("w12:p3", "tGY"),
             pane("w12:p2", "tGV")],
            [agent("helm-old", "w12:p1", "tGS", "done"),
             agent("helm-new", "w12:p3", "tGY", "idle"),
             agent("helm-vanished", "w12:p2", "tGV", "idle")],
        )
        registry = {
            "helm-old": registry_entry("w12:p1", "2026-11-10T08:00:00Z"),
            "helm-new": registry_entry("w12:p3", "2026-11-12T09:00:00Z"),
        }
        # handoff.new 不在 registry（旧值），但 pane 仍在且 idle → 按名字回收
        handoff = {"phase": "done", "result": "ok", "old": "helm-old",
                   "oldPane": "w12:p1", "oldTab": "tGS",
                   "new": "helm-vanished", "newPane": "w12:p2", "newTab": "tGV"}
        report = self._report(handoff, registry, snap)
        self.assertEqual("registry:helm-new", report.current.source)
        self.assertIn("helm-vanished",
                      {finding.name for finding in report.old_helm})
        self.assertIn("w12:p2", {action.target for action in report.actions})


class LogClipTest(unittest.TestCase):
    """C：guard.log 嵌入 JSON/超长行截断。"""

    @classmethod
    def setUpClass(cls):
        cls.guard = _load("t204_guard_mod", "crew-guard.py")

    def test_large_json_clipped(self):
        big = '{"k": "' + "x" * 900 + '"}'
        text = self.guard._clip_log_message(f"事件 {big} 结束")
        self.assertLess(len(text), 700)
        self.assertIn("JSON截断", text)

    def test_small_json_kept(self):
        text = self.guard._clip_log_message('事件 {"k": "v"} 结束')
        self.assertEqual('事件 {"k": "v"} 结束', text)

    def test_long_plain_line_clipped(self):
        text = self.guard._clip_log_message("x" * 2000)
        self.assertLessEqual(len(text), 1250)
        self.assertIn("行截断", text)


class GuardSyncTest(unittest.TestCase):
    """C：guard 在 done 后按 registry 权威自愈 handoff（≥2 轮）。"""

    @classmethod
    def setUpClass(cls):
        cls.guard_mod = _load("t204_guard_mod", "crew-guard.py")

    def _make(self, handoff_new: str, registry_helm: str = "helm-new"):
        guard = object.__new__(self.guard_mod.Guard)
        guard.handoff_stale_rounds = 0
        guard.written: list[dict] = []
        guard.logs: list[str] = []
        guard._read_handoff = lambda: {
            "phase": "done", "result": "ok", "new": handoff_new}
        guard._dispatch_registry = lambda: {
            registry_helm: {"role": "helm", "pane": "w1",
                            "startedAt": "2026-12-01T00:00:00Z"}}
        guard.list_agents = lambda: [
            {"name": registry_helm, "tab_id": "t1"}]
        guard._write_handoff = lambda **kw: guard.written.append(kw)
        guard.log = lambda message: guard.logs.append(message)
        return guard

    def test_first_round_observes_only(self):
        guard = self._make("helm-old")
        guard._sync_handoff_registry()
        self.assertEqual([], guard.written)
        self.assertEqual(1, guard.handoff_stale_rounds)
        self.assertIn("handoff stale 观察", guard.logs[0])

    def test_second_round_heals_to_registry(self):
        guard = self._make("helm-old")
        guard._sync_handoff_registry()
        guard._sync_handoff_registry()
        self.assertEqual(1, len(guard.written))
        update = guard.written[0]
        self.assertEqual("helm-new", update["new"])
        self.assertEqual("w1", update["newPane"])
        self.assertEqual("t1", update["newTab"])
        self.assertIn("handoff 自愈", guard.logs[-1])

    def test_consistent_resets_counter(self):
        guard = self._make("helm-new")
        guard.handoff_stale_rounds = 3
        guard._sync_handoff_registry()
        self.assertEqual(0, guard.handoff_stale_rounds)
        self.assertEqual([], guard.written)

    def test_heal_without_agents_clears_newtab(self):
        # P1-1：list_agents 异常时 newTab 必须写空，不能沿用旧 helm 的 tab。
        guard = self._make("helm-old")
        guard._sync_handoff_registry()
        def boom():
            raise RuntimeError("herdr down")
        guard.list_agents = boom
        guard._sync_handoff_registry()
        self.assertEqual(1, len(guard.written))
        self.assertEqual("", guard.written[0]["newTab"])
        self.assertEqual("w1", guard.written[0]["newPane"])

    def test_heal_without_unique_match_clears_newtab(self):
        guard = self._make("helm-old")
        guard._sync_handoff_registry()
        guard.list_agents = lambda: [
            {"name": "helm-new", "tab_id": "t1"},
            {"name": "helm-new", "tab_id": "t2"},
        ]
        guard._sync_handoff_registry()
        self.assertEqual(1, len(guard.written))
        self.assertEqual("", guard.written[0]["newTab"])


class DoctorRegistrationTest(unittest.TestCase):
    """D：doctor 检查注册。"""

    @classmethod
    def setUpClass(cls):
        cls.doctor = _load("t204_doctor_mod", "doctor.py")

    def test_handoff_registry_registered(self):
        self.assertIn("handoff.registry", self.doctor.CHECKS)
        self.assertEqual("check_handoff_registry",
                         self.doctor.METHODS["handoff.registry"])
        self.assertTrue(hasattr(self.doctor.Doctor, "check_handoff_registry"))


class SummaryTest(unittest.TestCase):
    """E：preflight/pane-audit 摘要 ≤2KB。"""

    @classmethod
    def setUpClass(cls):
        cls.preflight = _load("t204_preflight_mod", "crew-preflight.py")
        cls.audit = _load("t204_audit_mod", "pane-audit.py")

    def test_preflight_summary_only_failures(self):
        checks = [
            {"id": "a", "available": True, "ok": True, "detail": "ok"},
            {"id": "b", "available": True, "ok": False, "detail": "坏了" * 200},
        ]
        text = self.preflight.render_summary(checks, None)
        self.assertIn("2 项，失败 1", text)
        self.assertIn("b：", text)
        self.assertNotIn("a：", text)
        self.assertLessEqual(len(text.encode("utf-8")), 2048)

    def test_audit_summary_capped(self):
        findings = [
            self.audit.Finding("empty-tab", f"t{i}", "-", "多余空 tab",
                               "tab", "可关闭")
            for i in range(20)
        ]
        text = self.audit.render_audit_summary(findings, {})
        self.assertIn("20 项告警", text)
        self.assertIn("另有 15 项", text)
        self.assertLessEqual(len(text.encode("utf-8")), 2048)

    def test_preflight_summary_truncation_counts_suffix(self):
        # P2-1：截断后缀计入 2KB 预算。
        checks = [{"id": f"x{i}", "available": True, "ok": False,
                   "detail": "坏" * 300} for i in range(20)]
        text = self.preflight.render_summary(checks, None)
        self.assertLessEqual(len(text.encode("utf-8")), 2048)
        self.assertIn("已截断", text)

    def test_audit_summary_truncation_counts_suffix(self):
        # P2-1：下调预算强制触发截断，验证后缀计入预算、总长不超过预算。
        old = self.audit.AUDIT_SUMMARY_MAX_BYTES
        self.audit.AUDIT_SUMMARY_MAX_BYTES = 500
        try:
            findings = [
                self.audit.Finding("empty-tab", f"t{i}", "l" * 100,
                                   "多余空 tab", "tab", "可关闭")
                for i in range(20)
            ]
            text = self.audit.render_audit_summary(findings, {})
        finally:
            self.audit.AUDIT_SUMMARY_MAX_BYTES = old
        self.assertLessEqual(len(text.encode("utf-8")), 500)
        self.assertIn("已截断", text)


if __name__ == "__main__":
    unittest.main()
