#!/usr/bin/env python3
"""T292（FB-166/T291）安全边界回归：现役 unknown / done 语义 / 同名 stale / 跨 workspace。

覆盖：
A 同名 handoff/registry pane 更新 → registry 权威 + handoff_stale，done/working/idle/focused 零动作；
B unknown 现役 → 零关闭只报告；旧 helm done/closed 均不关闭；
C done ≠ 已退出：旧 helm done 只报告，idle/closed 既有回收能力保留；
D --assume-current-helm 覆盖仍排除并留痕保护 registry 最新唯一 helm；
E 跨 workspace / 归属 scope 外：pane-audit 与 reaper 零关闭；显式 --workspace 授权可动作。
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from crew_cli.reaper import cli as reaper_cli  # noqa: E402
from crew_cli.reaper import pane_audit as pa  # noqa: E402
from crew_cli.reaper.reconcile import reconcile  # noqa: E402

WHITELIST = ("Captain·", "流程优化·")
HELM_LABELS = ("总舵",)


def tab(tab_id: str, label: str = "总舵", workspace: str = "wT",
        focused: bool = False) -> dict:
    return {"tab_id": tab_id, "label": label, "focused": focused,
            "workspace_id": workspace}


def pane(pane_id: str, tab_id: str, workspace: str = "wT",
         status: str = "idle", cwd: str = "", focused: bool = False) -> dict:
    item = {"pane_id": pane_id, "tab_id": tab_id, "workspace_id": workspace,
            "agent_status": status, "focused": focused}
    if cwd:
        item["cwd"] = cwd
    return item


def agent(name: str, pane_id: str, tab_id: str, status: str = "idle",
          workspace: str = "wT", cwd: str = "") -> dict:
    item = {"name": name, "pane_id": pane_id, "tab_id": tab_id,
            "agent_status": status, "workspace_id": workspace}
    if cwd:
        item["cwd"] = cwd
    return item


def snapshot(tabs: list[dict], panes: list[dict], agents: list[dict]) -> dict:
    return {"tabs": tabs, "panes": panes, "agents": agents}


def registry_entry(pane_id: str, started_at: str, role: str = "helm") -> dict:
    return {"role": role, "runtime": "qoder", "pane": pane_id,
            "startedAt": started_at}


def reconcile_with(snap: dict, handoff: dict, registry: dict, *, root=None,
                   assume: str = ""):
    return reconcile(
        snap, registry, handoff,
        whitelist_prefixes=WHITELIST, helm_labels=HELM_LABELS,
        empty_probe=None, assume=assume, root=root,
    )


class T291ReplayTest(unittest.TestCase):
    """A：同名 handoff/registry pane 更新 → registry 权威，全状态零动作。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.project = self.tmp / "project"
        self.project.mkdir()

    def _snap(self, status: str) -> dict:
        cwd = str(self.project)
        return snapshot(
            [tab("wQ:t1ND", "总舵", "wQ")],
            [pane("wQ:p26M", "wQ:t1ND", "wQ", status, cwd=cwd)],
            [agent("helm-case_zhiwan-r40", "wQ:p26M", "wQ:t1ND", status,
                   "wQ", cwd=cwd)],
        )

    def _handoff(self) -> dict:
        return {
            "phase": "done", "result": "ok",
            "old": "helm-case_zhiwan-r16", "oldPane": "wQ:p259",
            "oldTab": "wQ:t1M3",
            "new": "helm-case_zhiwan-r40", "newPane": "wQ:p26E",
            "newTab": "wQ:t1N8",
        }

    def _registry(self) -> dict:
        return {
            "helm-case_zhiwan-r16": registry_entry(
                "wQ:p259", "2026-12-15T11:54:30Z"),
            "helm-case_zhiwan-r40": registry_entry(
                "wQ:p26M", "2026-12-16T04:30:47Z"),
        }

    def test_same_name_stale_pane_all_statuses_zero_actions(self):
        for status in ("done", "working", "idle", "focused", "closed"):
            with self.subTest(status=status):
                report = reconcile_with(
                    self._snap(status), self._handoff(), self._registry(),
                    root=self.project)
                self.assertEqual("registry:helm-case_zhiwan-r40",
                                 report.current.source)
                self.assertEqual("helm-case_zhiwan-r40", report.current.agent)
                self.assertEqual("wQ:p26M", report.current.pane)
                self.assertEqual("wQ:t1ND", report.current.tab)
                self.assertEqual("helm-case_zhiwan-r40",
                                 report.current.handoff_stale)
                self.assertEqual([], report.actions)

    def test_cli_apply_json_done_reports_no_close(self):
        crew = self.tmp / "crew"
        crew.mkdir()
        (crew / "dispatch-agents.json").write_text(
            json.dumps(self._registry()), encoding="utf-8")
        handoff = "\n".join(f"{k}={v}" for k, v in self._handoff().items()) + "\n"
        (crew / "guard.handoff").write_text(handoff, encoding="utf-8")
        calls: list[list[str]] = []

        def fake_dispatch(root, argv):
            calls.append(list(argv))
            return 0, "", ""

        out = io.StringIO()
        with mock.patch.object(reaper_cli, "load_live_snapshot",
                               lambda: self._snap("done")), \
                mock.patch.object(reaper_cli, "run_dispatch", fake_dispatch), \
                contextlib.redirect_stdout(out):
            rc = reaper_cli.main([
                "--root", str(self.project), "--crew-dir", str(crew),
                "--apply", "--json",
            ])
        self.assertEqual(0, rc)
        payload = json.loads(out.getvalue())
        self.assertEqual([], calls)
        self.assertEqual([], payload["actions"])
        self.assertEqual("registry:helm-case_zhiwan-r40", payload["source"])
        self.assertEqual("helm-case_zhiwan-r40",
                         payload["current_helm"]["handoff_stale"])


class UnknownAndDoneTest(unittest.TestCase):
    """B/C：unknown 零关闭；旧 helm done 只报告，idle/closed 保留回收能力。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.project = Path(self._tmp.name) / "project"
        self.project.mkdir()

    def _snap_status(self, status: str) -> dict:
        return snapshot(
            [tab("t1", "总舵", "wT"), tab("tN", "旧舵", "wT")],
            [pane("pnew", "t1", "wT", "working"),
             pane("pold", "tN", "wT", status)],
            [agent("helm-new", "pnew", "t1", "working"),
             agent("helm-old", "pold", "tN", status)],
        )

    def _known_inputs(self):
        handoff = {"phase": "done", "result": "ok",
                   "old": "helm-old", "oldPane": "pold", "oldTab": "tN",
                   "new": "helm-new", "newPane": "pnew", "newTab": "t1"}
        registry = {
            "helm-old": registry_entry("pold", "2026-11-10T08:00:00Z"),
            "helm-new": registry_entry("pnew", "2026-11-12T09:00:00Z"),
        }
        return handoff, registry

    def test_done_old_helm_report_only(self):
        handoff, registry = self._known_inputs()
        report = reconcile_with(
            self._snap_status("done"), handoff, registry, root=self.project)
        self.assertEqual([], report.actions)
        finding = next(f for f in report.old_helm if f.name == "helm-old")
        self.assertEqual("report", finding.decision)
        self.assertIn("done", finding.reason)

    def test_idle_and_closed_old_helm_still_reclaimable(self):
        handoff, registry = self._known_inputs()
        for status in ("idle", "closed"):
            with self.subTest(status=status):
                report = reconcile_with(
                    self._snap_status(status), handoff, registry,
                    root=self.project)
                targets = {(a.action, a.target) for a in report.actions}
                self.assertIn(("pane close", "pold"), targets)

    def test_unknown_zero_close_even_closed_old_helm(self):
        snap = snapshot(
            [tab("t1", "总舵", "wT"), tab("tN", "旧舵", "wT")],
            [pane("pold", "tN", "wT", "closed"),
             pane("pother", "t1", "wT", "working")],
            [agent("helm-old", "pold", "tN", "closed"),
             agent("helm-other", "pother", "t1", "working")],
        )
        registry = {
            "helm-old": registry_entry("pold", "2026-11-10T08:00:00Z"),
            "helm-other": registry_entry("pother", "2026-11-12T09:00:00Z"),
        }
        handoff = {"phase": "started", "result": "ok",
                   "old": "helm-old", "oldPane": "pold", "oldTab": "tN",
                   "new": "helm-new", "newPane": "pnew", "newTab": "t1"}
        report = reconcile_with(snap, handoff, registry, root=self.project)
        self.assertEqual("unknown", report.current.source)
        self.assertEqual([], report.actions)


class AssumeProtectionTest(unittest.TestCase):
    """D：assume 覆盖仍保护 registry 最新唯一 helm 并留痕。"""

    def test_assume_protects_registry_latest_unique_helm(self):
        snap = snapshot(
            [tab("t1", "总舵"), tab("t2", "杂活")],
            [pane("p1", "t1"), pane("p2", "t2")],
            [agent("helm-old", "p1", "t1", "idle"),
             agent("helm-new", "p2", "t2", "idle")],
        )
        registry = {
            "helm-old": registry_entry("p1", "2026-11-10T08:00:00Z"),
            "helm-new": registry_entry("p2", "2026-11-12T09:00:00Z"),
        }
        report = reconcile_with(snap, {}, registry, assume="helm-old")
        self.assertEqual("assume:helm-old", report.current.source)
        self.assertEqual([], report.actions)
        finding = next(f for f in report.old_helm if f.name == "helm-new")
        self.assertEqual("keep", finding.decision)
        self.assertIn("保护", finding.reason)
        self.assertIn("assume", finding.reason)


class CrossWorkspaceReaperTest(unittest.TestCase):
    """E：reaper 跨 workspace/混合归属动作降级为只报告。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.project = self.tmp / "project"
        self.foreign = self.tmp / "foreign"
        self.project.mkdir()
        self.foreign.mkdir()

    def test_foreign_workspace_helm_tab_not_closed(self):
        cwd_project = str(self.project)
        cwd_foreign = str(self.foreign)
        snap = snapshot(
            [tab("wQ:t1ND", "总舵", "wQ"),
             tab("w22:t74", "总舵", "w22"),
             tab("w22:t65", "总舵", "w22")],
            [pane("wQ:p1", "wQ:t1ND", "wQ", "working", cwd=cwd_project),
             pane("w22:p7E", "w22:t74", "w22", "working",
                  cwd=cwd_project),
             pane("w22:p6F", "w22:t65", "w22", "idle", cwd=cwd_foreign)],
            [agent("builder", "wQ:p1", "wQ:t1ND", "working", "wQ",
                   cwd=cwd_project),
             agent("helm-case_zhiwan-r40", "w22:p7E", "w22:t74", "working",
                   "w22", cwd=cwd_project),
             agent("helm-crew-orchestrator-r5", "w22:p6F", "w22:t65",
                   "idle", "w22", cwd=cwd_foreign)],
        )
        registry = {
            "helm-case_zhiwan-r40": registry_entry(
                "w22:p7E", "2026-12-16T04:29:37Z"),
        }
        handoff = {"phase": "done", "result": "ok",
                   "old": "helm-old", "oldPane": "wQ:pOLD", "oldTab": "wQ:tOLD",
                   "new": "helm-case_zhiwan-r40", "newPane": "wQ:p26E",
                   "newTab": "wQ:t1N8"}
        report = reconcile_with(snap, handoff, registry, root=self.project)
        self.assertEqual("registry:helm-case_zhiwan-r40",
                         report.current.source)
        self.assertEqual([], report.actions)
        foreign_tab = next(v for v in report.helm_tabs
                           if v.tab_id == "w22:t65")
        self.assertEqual("report", foreign_tab.decision)
        self.assertIn("scope", foreign_tab.reason)


class PaneAuditScopeTest(unittest.TestCase):
    """E：pane-audit 跨 workspace 零关闭；显式 --workspace 授权可关闭。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.project = self.tmp / "project"
        self.foreign = self.tmp / "foreign"
        self.project.mkdir()
        self.foreign.mkdir()
        self.crew = self.tmp / "crew"
        self.crew.mkdir()

    def _write_inputs(self, handoff: dict | None = None,
                      registry: dict | None = None) -> None:
        if handoff is not None:
            text = "\n".join(f"{k}={v}" for k, v in handoff.items()) + "\n"
            (self.crew / "guard.handoff").write_text(text, encoding="utf-8")
        if registry is not None:
            (self.crew / "dispatch-agents.json").write_text(
                json.dumps(registry), encoding="utf-8")

    def _run_apply(self, data: dict, extra: list[str] | None = None):
        recorded = {"panes": [], "tabs": [],
                    ("dispatch", "pane"): [], ("dispatch", "tab"): []}

        def fake_dispatch_runner(root: Path, caller: str = ""):
            def runner(kind: str, target: str) -> bool:
                recorded[("dispatch", kind)].append(target)
                return True
            return runner

        def fake_close_pane(pane_id: str) -> bool:
            recorded["panes"].append(pane_id)
            return True

        def fake_close_tab(tab_id: str) -> bool:
            recorded["tabs"].append(tab_id)
            return True

        argv = ["--root", str(self.project), "--crew-dir", str(self.crew)]
        argv.extend(extra or [])
        argv.append("--apply")
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(pa, "make_dispatch_runner",
                               fake_dispatch_runner), \
                mock.patch.object(pa, "close_pane", fake_close_pane), \
                mock.patch.object(pa, "close_tab", fake_close_tab), \
                mock.patch.object(pa, "probe_empty_pane", lambda _p: None), \
                mock.patch.object(pa, "load_live_snapshot", lambda: data), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            rc = pa.main(argv)
        return rc, out.getvalue(), err.getvalue(), recorded

    def _replay_data(self) -> dict:
        cwd_project = str(self.project)
        cwd_foreign = str(self.foreign)
        return snapshot(
            [{"tab_id": "wQ:t1ND", "label": "总舵", "workspace_id": "wQ",
              "focused": False},
             {"tab_id": "w22:t74", "label": "总舵", "workspace_id": "w22",
              "focused": False},
             {"tab_id": "w22:t65", "label": "总舵", "workspace_id": "w22",
              "focused": False}],
            [{"pane_id": "wQ:p26M", "tab_id": "wQ:t1ND",
              "workspace_id": "wQ", "agent_status": "working",
              "focused": False, "cwd": cwd_project},
             {"pane_id": "w22:p7E", "tab_id": "w22:t74",
              "workspace_id": "w22", "agent_status": "working",
              "focused": False, "cwd": cwd_project},
             {"pane_id": "w22:p6F", "tab_id": "w22:t65",
              "workspace_id": "w22", "agent_status": "idle",
              "focused": False, "cwd": cwd_foreign}],
            [{"name": "helm-case_zhiwan-r40", "pane_id": "w22:p7E",
              "tab_id": "w22:t74", "workspace_id": "w22",
              "agent_status": "working", "cwd": cwd_project},
             {"name": "helm-crew-orchestrator-r5", "pane_id": "w22:p6F",
              "tab_id": "w22:t65", "workspace_id": "w22",
              "agent_status": "idle", "cwd": cwd_foreign}],
        )

    def test_cross_workspace_helm_tab_not_closed(self):
        self._write_inputs(
            {"phase": "done", "result": "ok",
             "old": "helm-old", "oldPane": "wQ:pOLD", "oldTab": "wQ:tOLD",
             "new": "helm-case_zhiwan-r40", "newPane": "wQ:p26E",
             "newTab": "wQ:t1N8"},
            {"helm-case_zhiwan-r40": registry_entry(
                "w22:p7E", "2026-12-16T04:29:37Z")},
        )
        data = self._replay_data()
        rc, out, err, recorded = self._run_apply(data)
        self.assertEqual(0, rc, err)
        self.assertEqual([], recorded["tabs"])
        self.assertEqual([], recorded["panes"])
        self.assertEqual([], recorded[("dispatch", "tab")])
        self.assertEqual([], recorded[("dispatch", "pane")])
        self.assertIn("跨 workspace 或归属不在本项目 scope", out)

    def test_foreign_empty_tab_not_closed(self):
        cwd_project = str(self.project)
        data = snapshot(
            [{"tab_id": "wP:t1", "label": "杂活", "workspace_id": "wP",
              "focused": False},
             {"tab_id": "wF:tEmpty", "label": "杂活", "workspace_id": "wF",
              "focused": False}],
            [{"pane_id": "wP:p1", "tab_id": "wP:t1", "workspace_id": "wP",
              "agent_status": "working", "focused": False,
              "cwd": cwd_project}],
            [{"name": "builder", "pane_id": "wP:p1", "tab_id": "wP:t1",
              "workspace_id": "wP", "agent_status": "working",
              "cwd": cwd_project}],
        )
        rc, out, err, recorded = self._run_apply(data)
        self.assertEqual(0, rc, err)
        self.assertEqual([], recorded["tabs"])
        self.assertIn("跨 workspace 或归属不在本项目 scope", out)

    def test_explicit_workspace_authorizes_close(self):
        data = snapshot(
            [{"tab_id": "wF:tEmpty", "label": "杂活", "workspace_id": "wF",
              "focused": False}],
            [], [],
        )
        rc, _out, err, recorded = self._run_apply(
            data, ["--workspace", "wF"])
        self.assertEqual(0, rc, err)
        self.assertEqual(["wF:tEmpty"], recorded["tabs"])

    def test_done_old_helm_tab_report_only(self):
        self._write_inputs(
            {"phase": "done", "result": "ok",
             "old": "helm-old", "oldPane": "wQ:pRQ", "oldTab": "wQ:tGS",
             "new": "helm-new", "newPane": "wQ:pNEW", "newTab": "wQ:tGY"},
            {"helm-old": registry_entry("wQ:pRQ", "2026-11-10T08:00:00Z"),
             "helm-new": registry_entry("wQ:pNEW", "2026-11-12T09:00:00Z")},
        )
        data = snapshot(
            [{"tab_id": "wQ:tGS", "label": "总舵", "workspace_id": "wQ",
              "focused": False},
             {"tab_id": "wQ:tGY", "label": "总舵", "workspace_id": "wQ",
              "focused": False}],
            [{"pane_id": "wQ:pRQ", "tab_id": "wQ:tGS",
              "workspace_id": "wQ", "agent_status": "done",
              "focused": False},
             {"pane_id": "wQ:pNEW", "tab_id": "wQ:tGY",
              "workspace_id": "wQ", "agent_status": "working",
              "focused": False}],
            [{"name": "helm-old", "pane_id": "wQ:pRQ", "tab_id": "wQ:tGS",
              "workspace_id": "wQ", "agent_status": "done"},
             {"name": "helm-new", "pane_id": "wQ:pNEW", "tab_id": "wQ:tGY",
              "workspace_id": "wQ", "agent_status": "working"}],
        )
        rc, out, err, recorded = self._run_apply(data)
        self.assertEqual(0, rc, err)
        self.assertEqual([], recorded[("dispatch", "tab")])
        self.assertEqual([], recorded["tabs"])
        self.assertIn("done", out)

    def test_scope_resolver_matrix(self):
        cwd_project = str(self.project)
        mixed = snapshot(
            [tab("wQ:t1", "总舵", "wQ"), tab("w22:t1", "总舵", "w22")],
            [pane("wQ:p1", "wQ:t1", "wQ", "idle", cwd=cwd_project),
             pane("w22:p1", "w22:t1", "w22", "idle", cwd=cwd_project),
             pane("w22:p2", "w22:t1", "w22", "idle",
                  cwd=str(self.foreign))],
            [],
        )
        scope = pa.resolve_project_scope(mixed, self.project)
        self.assertTrue(scope.active)
        self.assertEqual({"wQ"}, set(scope.workspaces))
        self.assertTrue(scope.allows("wQ"))
        self.assertFalse(scope.allows("w22"))

        no_cwd_multi = snapshot(
            [tab("wA:t1", "杂活", "wA"), tab("wB:t1", "杂活", "wB")], [], [])
        ambiguous = pa.resolve_project_scope(no_cwd_multi, self.project)
        self.assertTrue(ambiguous.active)
        self.assertEqual(frozenset(), ambiguous.workspaces)
        self.assertFalse(ambiguous.allows("wA"))

        no_cwd_single = snapshot([tab("wA:t1", "杂活", "wA")], [], [])
        single = pa.resolve_project_scope(no_cwd_single, self.project)
        self.assertTrue(single.active)
        self.assertTrue(single.allows("wA"))

        legacy = snapshot(
            [{"tab_id": "t1", "label": "杂活"}],
            [{"pane_id": "p1", "tab_id": "t1"}], [])
        self.assertFalse(pa.resolve_project_scope(legacy, self.project).active)


if __name__ == "__main__":
    unittest.main(verbosity=2)
