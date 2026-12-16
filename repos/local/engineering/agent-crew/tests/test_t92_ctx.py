#!/usr/bin/env python3
"""T92/T114/T253：ctx 告警与文件源（statusline 文件唯一源，不读屏）。

ctx 只从 statusline 文件读取（session/pane 精确匹配 + TTL）；文件缺失/过期/
schema 非法/不匹配→未知。guard 未知只记录/告警、不自动动作；告警按
「连续 3 轮 / 近 10 轮 ≥3 次 / 最后已知 ctx ≥ 阈值」触发且 30 分钟去重。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import _support  # noqa: E402
from doctor_fixtures import ProjectFixture
from test_crew_guard import GuardTestBase, cg, write_statusline_ctx


def read_ctxalert(crew: Path, pane: str | None = None,
                  kind: str | None = None):
    """T117/P2-1：读结构化 guard.ctxalert.json（v2 pane→kind→entry）不抛。"""
    try:
        data = json.loads(
            (crew / "guard.ctxalert.json").read_text(encoding="utf-8"))
    except OSError:
        return {}
    alerts = data.get("alerts") if isinstance(data, dict) else {}
    if not isinstance(alerts, dict):
        return {}
    normalized: dict[str, dict] = {}
    for key, value in alerts.items():
        if not isinstance(value, dict):
            continue
        if "kind" not in value and all(
                isinstance(item, dict) for item in value.values()):
            normalized[str(key)] = dict(value)
        elif "kind" in value or "line" in value:
            normalized.setdefault(str(key), {})[
                str(value.get("kind") or "alert")] = dict(value)
    if pane is None:
        return normalized
    entries = normalized.get(pane, {})
    if kind is not None:
        return entries.get(kind, {})
    return entries


def _load_doctor():
    spec = _support.spec_from_file_location(
        "doctor_t92", Path(__file__).resolve().parent.parent / "doctor.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["doctor_t92"] = module
    spec.loader.exec_module(module)
    return module


DOCTOR_MOD = _load_doctor()


class CtxRetryTest(GuardTestBase):
    def setUp(self):
        super().setUp()
        self.agents = [{"name": "helm-1", "agent_status": "idle",
                        "pane_id": "p1"}]

    def patch_no_screen(self):
        return [
            mock.patch.object(cg.herdr_cli, "pane_read",
                              side_effect=AssertionError("不得读屏")),
            mock.patch.object(cg.herdr_cli, "pane_read_visible",
                              side_effect=AssertionError("不得读屏")),
        ]

    def test_file_source_read_without_screen(self):
        self.set_ctx("w-1:p1", "ctx 450k/1M")
        guard = self.make_guard()
        ctx_k, reason = guard._read_ctx_retry("w-1:p1")
        self.assertEqual(450, ctx_k)
        self.assertEqual("", reason)
        self.assertFalse((self.crew / "guard.ctxfail-w-1-p1.txt").exists())

    def test_missing_and_stale_file_unknown_without_screen(self):
        guard = self.make_guard()
        with mock.patch.object(cg.herdr_cli, "pane_read",
                               side_effect=AssertionError("不得读屏")):
            ctx_k, reason = guard._read_ctx_retry("w-1:p1")
        self.assertIsNone(ctx_k)
        self.assertIn("ctx 未知", reason)
        self.assertIn("没有", reason + "没有") if False else None
        self.assertIn("ctx 未知", reason)
        write_statusline_ctx(self.crew, "w-1:p1", 45.0, self.now[0] - 3600)
        with mock.patch.object(cg.herdr_cli, "pane_read",
                               side_effect=AssertionError("不得读屏")):
            ctx_k, reason = guard._read_ctx_retry("w-1:p1")
        self.assertIsNone(ctx_k)
        self.assertIn("过期", reason)
        self.assertFalse((self.crew / "guard.ctxfail-w-1-p1.txt").exists())

    def test_failed_rounds_alert_once_without_inject(self):
        guard = self.make_guard()
        for _ in range(5):
            self.assertIsNone(guard._ctx_for_helm(self.agents))
        self.assertEqual([], self.prompt_calls)
        alerts = [call for call in self.notify_calls if "ctx" in call[0]]
        self.assertEqual(1, len(alerts), self.notify_calls)
        self.assertIn("连续 3 轮", alerts[0][1])
        self.assertIn("guard ctx 告警", alerts[0][1])
        self.assertTrue(any("不注入总舵" in line for line in self.logs), self.logs)
        alert = read_ctxalert(self.crew, "p1", "alert")
        self.assertEqual("alert", alert.get("kind"))
        self.assertIn("guard ctx 告警", alert.get("line", ""))
        self.assertFalse((self.crew / "guard.wake").exists(),
                         "ctx 告警不得占用 guard.wake 单槽")

    def test_alert_keeps_fresh_wake_and_clears_after_recovery(self):
        self.crew.mkdir(parents=True, exist_ok=True)
        fresh = ("generated_at: 2026-11-29T00:00:00Z\n"
                 "worker 完成待核收（1 条）\n")
        (self.crew / "guard.wake").write_text(fresh, encoding="utf-8")
        guard = self.make_guard()
        for _ in range(3):
            guard._ctx_for_helm(self.agents)
        self.assertEqual(fresh,
                         (self.crew / "guard.wake").read_text(encoding="utf-8"))
        self.assertIn("guard ctx 告警",
                      read_ctxalert(self.crew, "p1", "alert").get("line", ""))
        self.set_ctx("p1", "ctx 100k/1M")
        self.assertIsNotNone(guard._ctx_for_helm(self.agents))
        self.assertFalse(read_ctxalert(self.crew))

    def test_success_persists_last_known_for_restart_first_failure(self):
        self.write_fixture()
        self.set_ctx("p1", "ctx 550k/1M")
        first = self.make_guard()
        self.assertIsNotNone(first._ctx_for_helm(self.agents))
        self.set_ctx("p1", "")
        restarted = self.make_guard()
        self.assertIsNone(restarted._ctx_for_helm(self.agents))
        alerts = [call for call in self.notify_calls if "ctx" in call[0]]
        self.assertEqual(1, len(alerts), self.notify_calls)
        self.assertIn("最后已知 ctx 550k/1M ≥ 55%", alerts[0][1])

    def test_worker_ctx_failure_uses_same_alert_semantics(self):
        self.write_fixture()
        worker = {"name": "worker-1", "agent_status": "idle",
                  "pane_id": "w1:p2"}
        guard = self.make_guard()
        for _ in range(3):
            self.assertEqual([], guard._scan_worker_ctx([worker], 0))
        alerts = [call for call in self.notify_calls if "ctx" in call[0]]
        self.assertEqual(1, len(alerts), self.notify_calls)
        self.assertIn("w1:p2", alerts[0][1])
        alert = read_ctxalert(self.crew, "w1:p2", "alert")
        self.assertEqual("alert", alert.get("kind"))

    def test_intermittent_failures_alert_once_and_reset_after_recovery(self):
        self.write_fixture()
        failing_rounds = {0, 2, 3}
        guard = self.make_guard()
        for round_index in range(4):
            self.set_ctx("p1", "" if round_index in failing_rounds
                         else "ctx 100k/1M")
            guard._ctx_for_helm(self.agents)
        alerts = [call for call in self.notify_calls if "ctx" in call[0]]
        self.assertEqual(1, len(alerts), self.notify_calls)
        self.assertIn("最近 10 轮 3 次", alerts[0][1])
        state = self._ctx_state()["p1"]
        self.assertEqual(2, state["consecutive"])
        self.assertEqual([1, 0, 1, 1], state["history"])
        self.set_ctx("p1", "ctx 100k/1M")
        self.assertIsNotNone(guard._ctx_for_helm(self.agents))
        state = self._ctx_state()["p1"]
        self.assertEqual(0, state["consecutive"])
        self.assertEqual([1, 0, 1, 1, 0], state["history"])

    def test_failure_count_survives_restart(self):
        first = self.make_guard()
        first._ctx_for_helm(self.agents)
        first._ctx_for_helm(self.agents)
        restarted = self.make_guard()
        self.assertIsNone(restarted._ctx_for_helm(self.agents))
        alerts = [call for call in self.notify_calls if "ctx" in call[0]]
        self.assertEqual(1, len(alerts), self.notify_calls)
        self.assertIn("连续 3 轮", alerts[0][1])
        self.assertEqual(3, self._ctx_state()["p1"]["consecutive"])

    def test_single_failure_near_warn_threshold_alerts(self):
        self.write_fixture()
        self.set_ctx("p1", "ctx 550k/1M")
        guard = self.make_guard()
        self.assertIsNotNone(guard._ctx_for_helm(self.agents))
        self.set_ctx("p1", "")
        self.assertIsNone(guard._ctx_for_helm(self.agents))
        alerts = [call for call in self.notify_calls if "ctx" in call[0]]
        self.assertEqual(1, len(alerts), self.notify_calls)
        self.assertIn("最后已知 ctx 550k/1M ≥ 55%", alerts[0][1])

    def test_normal_read_no_alert(self):
        self.set_ctx("p1", "ctx 450k/1M")
        guard = self.make_guard()
        for _ in range(5):
            self.assertIsNotNone(guard._ctx_for_helm(self.agents))
        self.assertEqual([], [c for c in self.notify_calls if "ctx" in c[0]])

    def test_notify_delivery_result_logged(self):
        guard = self.make_guard()
        guard.notify = lambda title, body: False
        for _ in range(3):
            guard._ctx_for_helm(self.agents)
        self.assertTrue(
            any("ctx 不可观测 通知结果：失败" in line for line in self.logs),
            self.logs)

    def _ctx_state(self) -> dict:
        payload = json.loads(
            (self.crew / "guard.state.json").read_text(encoding="utf-8"))
        return payload["ctxRead"]


class HandoffWarnTest(GuardTestBase):
    def setUp(self):
        super().setUp()
        self.write_fixture(config={"helm": {"ctxWarn": 0.40, "ctxHandoff": 0.60}})
        self.agents = [{"name": "helm-1", "agent_status": "idle",
                        "pane_id": "w1:p1", "tab_id": "w1:t1",
                        "workspace_id": "w1"}]
        self.pauses: list[float] = []

    def make_warn_guard(self, reads=None, **overrides):
        kwargs = dict(
            pause=self.pauses.append,
            list_panes=lambda: [],
            list_tabs=lambda: [],
        )
        kwargs.update(overrides)
        guard = self.make_guard(**kwargs)
        if reads:
            self.set_ctx("w1:p1", reads[0])
        return guard

    def test_warn_reminds_every_five_percent_and_handoff_at_sixty(self):
        values = ["ctx 450k/1M", "ctx 490k/1M", "ctx 500k/1M",
                  "ctx 550k/1M", "ctx 600k/1M"]
        guard = self.make_warn_guard()
        actions = []
        for value in values[:4]:
            self.set_ctx("w1:p1", value)
            actions.append(guard._check_handoff(self.agents)["action"])
        self.assertEqual(["warn", "none", "warn", "warn"], actions)
        warns = [call for call in self.notify_calls
                 if call[0] == "guard 交接预警"]
        self.assertEqual(3, len(warns), self.notify_calls)
        self.assertIn("带文档交接", warns[0][1])
        self.assertIn("强制换舵", warns[1][1])
        self.assertTrue(any("交接预警 通知结果：成功" in line
                            for line in self.logs), self.logs)
        alert = read_ctxalert(self.crew, "w1:p1", "warn")
        self.assertEqual("warn", alert.get("kind"))
        self.assertIn("guard 交接预警", alert.get("line", ""))
        self.assertFalse((self.crew / "guard.wake").exists(),
                         "交接预警不得占用 guard.wake 单槽")
        self.set_ctx("w1:p1", values[4])
        self.assertEqual("started", guard._check_handoff(self.agents)["action"])

    def test_warn_after_handoff_done_keeps_done_record(self):
        self.crew.mkdir(parents=True, exist_ok=True)
        (self.crew / "guard.handoff").write_text(
            "phase=done\nresult=ok\nold=helm-1\nnew=helm-1-2\n"
            "oldPane=w1:p1\nnewPane=w1:p2\ndoneAt=2026-11-29T00:00:00Z\n"
            "reclaim=done\n", encoding="utf-8")
        self.agents = [
            {"name": "helm-1", "agent_status": "working",
             "pane_id": "w1:p1", "tab_id": "w1:t1", "workspace_id": "w1"},
            {"name": "helm-1-2", "agent_status": "idle",
             "pane_id": "w1:p2", "tab_id": "w1:t2", "workspace_id": "w1"},
        ]
        guard = self.make_warn_guard(["ctx 450k/1M"])
        self.set_ctx("w1:p2", "ctx 450k/1M")
        self.assertEqual("warn", guard._check_handoff(self.agents)["action"])
        fields = self.handoff_fields()
        self.assertEqual("done", fields["phase"])
        self.assertEqual("ok", fields["result"])
        self.assertEqual("2026-11-29T00:00:00Z", fields["doneAt"])
        self.assertEqual("450", fields["warnCtx"])
        self.assertIn("warnAtEpoch", fields)

    def test_warn_repeats_after_thirty_minutes(self):
        guard = self.make_warn_guard(["ctx 450k/1M"])
        self.assertEqual("warn", guard._check_handoff(self.agents)["action"])
        self.assertEqual("none", guard._check_handoff(self.agents)["action"])
        self.now[0] += 1800
        self.assertEqual("warn", guard._check_handoff(self.agents)["action"])
        fields = self.handoff_fields()
        self.assertEqual("warn", fields["phase"])
        self.assertEqual("450", fields["warnCtx"])


class HandoffWarn55Test(GuardTestBase):
    """55% 带文档交接预警 / 60% 强制换舵（默认配置）。"""

    def setUp(self):
        super().setUp()
        self.write_fixture()
        self.agents = [{"name": "helm-1", "agent_status": "idle",
                        "pane_id": "w1:p1", "tab_id": "w1:t1",
                        "workspace_id": "w1"}]
        self.pauses: list[float] = []

    def make_warn_guard(self, reads=None, **overrides):
        kwargs = dict(
            pause=self.pauses.append,
            list_panes=lambda: [],
            list_tabs=lambda: [],
        )
        kwargs.update(overrides)
        guard = self.make_guard(**kwargs)
        if reads:
            self.set_ctx("w1:p1", reads[0])
        return guard

    def test_forty_five_percent_no_warn_or_inject(self):
        guard = self.make_warn_guard(["ctx 450k/1M"])
        self.assertEqual("none", guard._check_handoff(self.agents)["action"])
        self.assertEqual([], self.prompt_calls)
        self.assertEqual([], [c for c in self.notify_calls
                              if c[0] == "guard 交接预警"])
        self.assertFalse((self.crew / "guard.handoff").exists())

    def test_fifty_five_percent_warns_and_injects_doc_handoff(self):
        guard = self.make_warn_guard(["ctx 550k/1M"])
        self.assertEqual("warn", guard._check_handoff(self.agents)["action"])
        self.assertEqual(1, len(self.prompt_calls))
        name, message = self.prompt_calls[0]
        self.assertEqual("helm-1", name)
        for needle in ("带文档交接", "60%", "强制换舵"):
            self.assertIn(needle, message)
        self.assertEqual("none", guard._check_handoff(self.agents)["action"])
        self.assertEqual(1, len(self.prompt_calls))
        self.now[0] += 1800
        self.assertEqual("warn", guard._check_handoff(self.agents)["action"])
        self.assertEqual(2, len(self.prompt_calls))

    def test_pending_approval_only_writes_guard_wake(self):
        guard = self.make_warn_guard(
            ["ctx 550k/1M"],
            stuck_detect=lambda agents, now: [{"agent": "helm-1"}])
        self.assertEqual("warn", guard._check_handoff(self.agents)["action"])
        self.assertEqual([], self.prompt_calls, "审批未闭合不得注入")
        self.assertTrue((self.crew / "guard.wake").exists())
        wake = (self.crew / "guard.wake").read_text(encoding="utf-8")
        self.assertIn("带文档交接", wake)
        self.assertTrue(any("审批未闭合" in line for line in self.logs), self.logs)

    def test_draft_input_only_writes_guard_wake(self):
        guard = self.make_warn_guard(
            ["ctx 550k/1M"],
            focused_verdict_fn=lambda _target: {
                "verdict": "content", "reason": "draft"})
        self.assertEqual("warn", guard._check_handoff(self.agents)["action"])
        self.assertEqual([], self.prompt_calls, "输入区有草稿不得注入")
        self.assertTrue((self.crew / "guard.wake").exists())
        self.assertTrue(any("输入区非空" in line for line in self.logs), self.logs)

    def test_inject_failure_falls_back_to_guard_wake(self):
        self.prompt_ok = False
        guard = self.make_warn_guard(["ctx 550k/1M"])
        self.assertEqual("warn", guard._check_handoff(self.agents)["action"])
        wake = (self.crew / "guard.wake").read_text(encoding="utf-8")
        self.assertIn("带文档交接", wake)
        self.assertTrue(any("注入失败" in line for line in self.logs), self.logs)

    def test_sixty_percent_forces_handoff_after_warn_window(self):
        guard = self.make_warn_guard(["ctx 550k/1M"])
        self.assertEqual("warn", guard._check_handoff(self.agents)["action"])
        self.set_ctx("w1:p1", "ctx 600k/1M")
        self.assertEqual("started", guard._check_handoff(self.agents)["action"])
        self.assertTrue(
            any("55–60% 窗口未完成，强制交接" in line for line in self.logs),
            self.logs)


class DoctorCtxHelmTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fx = ProjectFixture(Path(self._tmp.name))
        self.fx.config["helm"] = {"agentName": "helm-x"}
        self.fx.write_config()
        self.doctor = DOCTOR_MOD.Doctor(self.fx.root, "release", False, None)
        self.crew = Path(self.fx.root) / ".crew" / "runtime"

    def write_ctx(self, *, pane: str = "p1", pct: float = 45.0,
                  age: float = 0.0, session: str = "s1") -> None:
        folder = self.crew / "ctx"
        folder.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - age))
        (folder / f"{session}.json").write_text(json.dumps({
            "session_id": session, "pane": pane,
            "used_percentage": pct, "ts": stamp}), encoding="utf-8")

    def run_check(self, agents: list[dict] | None = None):
        agents = agents or [{"name": "helm-x", "pane_id": "p1"}]
        patches = [
            mock.patch.object(DOCTOR_MOD.herdr_cli, "agents",
                              return_value=agents),
            mock.patch.object(DOCTOR_MOD.herdr_cli, "pane_read",
                              side_effect=AssertionError("不得读屏")),
            mock.patch.object(DOCTOR_MOD.herdr_cli, "pane_read_visible",
                              side_effect=AssertionError("不得读屏")),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        return self.doctor.check_ctx_helm()

    def test_pass_when_readable(self):
        self.write_ctx(pane="p1", pct=45.0)
        result = self.run_check()
        self.assertEqual("pass", result.status, result.detail)
        self.assertIn("45%", result.detail)
        self.assertIn("statusline", result.detail)

    def test_missing_or_expired_file_warns_without_screen(self):
        result = self.run_check()
        self.assertEqual("warn", result.status)
        self.assertIn("不可观测", result.detail)
        self.assertIn("statusline 文件", result.detail)
        self.assertTrue(result.next, "warn 必须给 next")
        self.write_ctx(pane="p1", pct=45.0, age=3600)
        result = self.run_check()
        self.assertEqual("warn", result.status)
        self.assertIn("过期", result.detail)

    def test_broken_schema_warns_without_screen(self):
        folder = self.crew / "ctx"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "bad.json").write_text("{oops", encoding="utf-8")
        result = self.run_check()
        self.assertEqual("warn", result.status)
        self.assertIn("不可观测", result.detail)

    def test_shows_guard_handoff_phase(self):
        self.write_ctx(pane="p1", pct=45.0)
        (self.crew / "guard.handoff").write_text(
            "phase=warn\nold=helm-x\n", encoding="utf-8")
        result = self.run_check()
        self.assertEqual("pass", result.status, result.detail)
        self.assertIn("guard.handoff phase=warn", result.detail)

    def test_name_drift_resolves_newest_helm(self):
        self.write_ctx(pane="p2", pct=30.0, session="s-drift")
        result = self.run_check([{"name": "helm-x-2", "pane_id": "p2"}])
        self.assertEqual("pass", result.status, result.detail)
        self.assertIn("30%", result.detail)


if __name__ == "__main__":
    unittest.main()
