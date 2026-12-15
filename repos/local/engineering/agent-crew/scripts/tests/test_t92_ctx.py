#!/usr/bin/env python3
"""T92/T114：ctx 告警——多源长窗口读取 + 持久失败计数 + 40/60 可见提醒。

根因：面板重绘瞬间快照缺状态行（约 3.6s 恢复），T92 单轮窗口约 2.4s 不够长，
失败计数仅内存且只认严格连续 5 轮。T114 修法见
`.planning/portfolio/ctxalert-report.md` §4。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from doctor_fixtures import ProjectFixture
from test_crew_guard import cg
from test_crew_guard import GuardTestBase

_SCRIPTS = Path(__file__).resolve().parent.parent
# T92 旧计划（3 次 recent + visible，总延迟 1.0s）：作 4s 瞬态的回归对照。
OLD_T92_PLAN = (("recent", 0.0), ("recent", 0.5), ("recent", 0.5),
                ("visible", 0.0))


def read_ctxalert(crew: Path, pane: str | None = None,
                  kind: str | None = None):
    """T117/P2-1：读结构化 guard.ctxalert.json（v2 pane→kind→entry）不抛。

    返回归一化后的 `{pane: {kind: entry}}`；指定 pane 时返回该 pane 的
    kind 字典；再指定 kind 时返回单条 entry。
    """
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
    spec = importlib.util.spec_from_file_location("doctor_t92", _SCRIPTS / "doctor.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["doctor_t92"] = module
    spec.loader.exec_module(module)
    return module


DOCTOR_MOD = _load_doctor()


class CtxRetryTest(GuardTestBase):
    def setUp(self):
        super().setUp()
        self.pauses: list[float] = []

    def make_ctx_guard(self, reads, visible, detection=""):
        return self.make_guard(
            pane_read=lambda pane, lines: reads.pop(0) if reads else "",
            pane_read_visible=lambda pane, lines: visible,
            pane_read_detection=lambda pane, lines: detection,
            pause=self.pauses.append,
        )

    def test_transient_empty_snapshot_retries_until_ctx(self):
        guard = self.make_ctx_guard(["", "", "ctx 450k/1M"], "")
        ctx_k, reason = guard._read_ctx_retry("w-1:p1")
        self.assertEqual(450, ctx_k)
        self.assertEqual("", reason)
        self.assertEqual([0.5, 0.5], self.pauses)

    def test_visible_fallback_after_retries(self):
        guard = self.make_ctx_guard(["", "", ""], "ctx 75.4k/1M")
        ctx_k, reason = guard._read_ctx_retry("w-1:p1")
        self.assertEqual(75.4, ctx_k)
        self.assertEqual("", reason)
        self.assertEqual(2, len(self.pauses))

    def test_detection_fallback_after_recent_and_visible(self):
        guard = self.make_ctx_guard([], "", detection="ctx 300k/1M")
        ctx_k, reason = guard._read_ctx_retry("w-1:p1")
        self.assertEqual(300, ctx_k)
        self.assertEqual("", reason)

    def test_four_second_transient_recovers_new_but_not_old_plan(self):
        """T114-A：4s 缺行瞬态——T92 计划失败、新计划恢复（回归对照）。"""
        clock = [0.0]

        def read(source, pane):
            return "" if clock[0] < 4.0 else "ctx 450k/1M"

        def sleep(seconds):
            clock[0] += seconds

        old_ctx, _, _ = cg.crew_util.read_ctx_k(
            "w-1:p1", read, sleep=sleep, plan=OLD_T92_PLAN)
        self.assertIsNone(old_ctx)
        clock[0] = 0.0
        new_ctx, reason, _ = cg.crew_util.read_ctx_k("w-1:p1", read, sleep=sleep)
        self.assertEqual(450, new_ctx)
        self.assertEqual("", reason)

    def test_failure_snapshot_written_readable(self):
        guard = self.make_ctx_guard([], "")
        self.assertIsNone(guard._read_ctx_retry("w-1:p1")[0])
        snapshot = self.crew / "guard.ctxfail-w-1-p1.txt"
        self.assertTrue(snapshot.is_file())
        text = snapshot.read_text(encoding="utf-8")
        self.assertIn("w-1:p1", text)
        self.assertIn("多源重试仍不可解析", text)
        self.assertEqual(0o600, snapshot.stat().st_mode & 0o777)

    def test_failed_rounds_alert_once_without_inject(self):
        guard = self.make_ctx_guard([], "")
        self.agents = [{"name": "helm-1", "agent_status": "idle", "pane_id": "p1"}]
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
        """P1-2：预置新鲜叫醒不被 ctx 告警顶掉；恢复可读后清理 ctxalert。"""
        self.crew.mkdir(parents=True, exist_ok=True)
        fresh = ("generated_at: 2026-11-29T00:00:00Z\n"
                 "worker 完成待核收（1 条）\n")
        (self.crew / "guard.wake").write_text(fresh, encoding="utf-8")
        guard = self.make_ctx_guard([], "")
        self.agents = [{"name": "helm-1", "agent_status": "idle", "pane_id": "p1"}]
        for _ in range(3):
            guard._ctx_for_helm(self.agents)
        self.assertEqual(fresh,
                         (self.crew / "guard.wake").read_text(encoding="utf-8"))
        self.assertIn("guard ctx 告警",
                      read_ctxalert(self.crew, "p1", "alert").get("line", ""))
        guard = self.make_ctx_guard(["ctx 100k/1M"], "")
        self.assertIsNotNone(guard._ctx_for_helm(self.agents))
        self.assertFalse(read_ctxalert(self.crew))

    def test_success_persists_last_known_for_restart_first_failure(self):
        """P1-1：成功读到 550k 后重启，新实例首轮失败仍按临近阈值告警。"""
        self.write_fixture()
        self.agents = [{"name": "helm-1", "agent_status": "idle", "pane_id": "p1"}]
        first = self.make_ctx_guard(["ctx 550k/1M"], "")
        self.assertIsNotNone(first._ctx_for_helm(self.agents))
        restarted = self.make_ctx_guard([], "")
        self.assertIsNone(restarted._ctx_for_helm(self.agents))
        alerts = [call for call in self.notify_calls if "ctx" in call[0]]
        self.assertEqual(1, len(alerts), self.notify_calls)
        self.assertIn("最后已知 ctx 550k/1M ≥ 55%", alerts[0][1])

    def test_failure_snapshot_redacts_and_truncates(self):
        """P2-1：快照只留状态行邻域并打码长串/凭据样串。"""
        secret = "sk-" + "a" * 40
        noisy = f"ctx unknown {secret} " + "x" * 300
        guard = self.make_guard(
            pane_read=lambda pane, lines: noisy,
            pane_read_visible=lambda pane, lines: "",
            pane_read_detection=lambda pane, lines: "",
            pause=lambda _seconds: None,
        )
        self.assertIsNone(guard._read_ctx_retry("w-1:p1")[0])
        snapshot = self.crew / "guard.ctxfail-w-1-p1.txt"
        text = snapshot.read_text(encoding="utf-8")
        self.assertNotIn(secret, text)
        self.assertNotIn("x" * 300, text)
        self.assertIn("<redacted>", text)
        self.assertLessEqual(
            max(len(line) for line in text.splitlines()[5:]), 160)
        self.assertEqual(0o600, snapshot.stat().st_mode & 0o777)

    def test_worker_ctx_failure_uses_same_alert_semantics(self):
        """P2-3（代决保留）：worker 读取失败 3 轮同样告警一次并留痕。"""
        self.write_fixture()
        worker = {"name": "worker-1", "agent_status": "idle",
                  "pane_id": "w1:p2"}
        guard = self.make_guard(
            pane_read=lambda pane, lines: "",
            pane_read_visible=lambda pane, lines: "",
            pane_read_detection=lambda pane, lines: "",
            pause=lambda _seconds: None,
        )
        for _ in range(3):
            self.assertEqual([], guard._scan_worker_ctx([worker], 0))
        alerts = [call for call in self.notify_calls if "ctx" in call[0]]
        self.assertEqual(1, len(alerts), self.notify_calls)
        self.assertIn("w1:p2", alerts[0][1])
        alert = read_ctxalert(self.crew, "w1:p2", "alert")
        self.assertEqual("alert", alert.get("kind"))

    def test_intermittent_failures_alert_once_and_reset_after_recovery(self):
        """10 轮内非连续 3 次失败即告警；恢复可读后计数复位。"""
        self.write_fixture()
        failing_rounds = {0, 2, 3}
        current = [0]
        guard = self.make_guard(
            pane_read=lambda pane, lines: (
                "" if current[0] in failing_rounds else "ctx 100k/1M"),
            pane_read_visible=lambda pane, lines: "",
            pane_read_detection=lambda pane, lines: "",
            pause=lambda _seconds: None,
        )
        self.agents = [{"name": "helm-1", "agent_status": "idle", "pane_id": "p1"}]
        for round_index in range(4):
            current[0] = round_index
            guard._ctx_for_helm(self.agents)
        alerts = [call for call in self.notify_calls if "ctx" in call[0]]
        self.assertEqual(1, len(alerts), self.notify_calls)
        self.assertIn("最近 10 轮 3 次", alerts[0][1])
        state = self._ctx_state()["p1"]
        self.assertEqual(2, state["consecutive"])
        self.assertEqual([1, 0, 1, 1], state["history"])
        current[0] = 4
        self.assertIsNotNone(guard._ctx_for_helm(self.agents))
        state = self._ctx_state()["p1"]
        self.assertEqual(0, state["consecutive"])
        self.assertEqual([1, 0, 1, 1, 0], state["history"])

    def test_failure_count_survives_restart(self):
        first = self.make_ctx_guard([], "")
        self.agents = [{"name": "helm-1", "agent_status": "idle", "pane_id": "p1"}]
        first._ctx_for_helm(self.agents)
        first._ctx_for_helm(self.agents)
        restarted = self.make_ctx_guard([], "")
        self.assertIsNone(restarted._ctx_for_helm(self.agents))
        alerts = [call for call in self.notify_calls if "ctx" in call[0]]
        self.assertEqual(1, len(alerts), self.notify_calls)
        self.assertIn("连续 3 轮", alerts[0][1])
        self.assertEqual(3, self._ctx_state()["p1"]["consecutive"])

    def test_single_failure_near_warn_threshold_alerts(self):
        self.write_fixture()
        guard = self.make_ctx_guard(["ctx 550k/1M", ""], "")
        self.agents = [{"name": "helm-1", "agent_status": "idle", "pane_id": "p1"}]
        self.assertIsNotNone(guard._ctx_for_helm(self.agents))
        self.assertIsNone(guard._ctx_for_helm(self.agents))
        alerts = [call for call in self.notify_calls if "ctx" in call[0]]
        self.assertEqual(1, len(alerts), self.notify_calls)
        self.assertIn("最后已知 ctx 550k/1M ≥ 55%", alerts[0][1])

    def test_normal_read_no_alert(self):
        guard = self.make_ctx_guard(["ctx 450k/1M"] * 5, "")
        self.agents = [{"name": "helm-1", "agent_status": "idle", "pane_id": "p1"}]
        for _ in range(5):
            self.assertIsNotNone(guard._ctx_for_helm(self.agents))
        self.assertEqual([], [c for c in self.notify_calls if "ctx" in c[0]])

    def test_notify_delivery_result_logged(self):
        guard = self.make_ctx_guard([], "")
        guard.notify = lambda title, body: False
        self.agents = [{"name": "helm-1", "agent_status": "idle", "pane_id": "p1"}]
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

    def make_warn_guard(self, reads, **overrides):
        kwargs = dict(
            pane_read=lambda pane, lines: reads.pop(0) if reads else "",
            pane_read_visible=lambda pane, lines: "",
            pane_read_detection=lambda pane, lines: "",
            pause=self.pauses.append,
            list_panes=lambda: [],
            list_tabs=lambda: [],
        )
        kwargs.update(overrides)
        return self.make_guard(**kwargs)

    def test_warn_reminds_every_five_percent_and_handoff_at_sixty(self):
        guard = self.make_warn_guard(
            ["ctx 450k/1M", "ctx 490k/1M", "ctx 500k/1M",
             "ctx 550k/1M", "ctx 600k/1M"])
        actions = [guard._check_handoff(self.agents)["action"]
                   for _ in range(4)]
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
        self.assertEqual("started", guard._check_handoff(self.agents)["action"])

    def test_warn_after_handoff_done_keeps_done_record(self):
        """P2-2：交接 done 后的 warn 只更新独立字段，不回写 phase/result/doneAt。"""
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
        self.assertEqual("warn", guard._check_handoff(self.agents)["action"])
        fields = self.handoff_fields()
        self.assertEqual("done", fields["phase"])
        self.assertEqual("ok", fields["result"])
        self.assertEqual("2026-11-29T00:00:00Z", fields["doneAt"])
        self.assertEqual("450", fields["warnCtx"])
        self.assertIn("warnAtEpoch", fields)

    def test_warn_repeats_after_thirty_minutes(self):
        guard = self.make_warn_guard(
            ["ctx 450k/1M", "ctx 450k/1M", "ctx 450k/1M"])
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

    def make_warn_guard(self, reads, **overrides):
        kwargs = dict(
            pane_read=lambda pane, lines: reads.pop(0) if reads else "",
            pane_read_visible=lambda pane, lines: "",
            pane_read_detection=lambda pane, lines: "",
            pause=self.pauses.append,
            list_panes=lambda: [],
            list_tabs=lambda: [],
        )
        kwargs.update(overrides)
        return self.make_guard(**kwargs)

    def test_forty_five_percent_no_warn_or_inject(self):
        guard = self.make_warn_guard(["ctx 450k/1M"])
        self.assertEqual("none", guard._check_handoff(self.agents)["action"])
        self.assertEqual([], self.prompt_calls)
        self.assertEqual([], [c for c in self.notify_calls
                              if c[0] == "guard 交接预警"])
        self.assertFalse((self.crew / "guard.handoff").exists())

    def test_fifty_five_percent_warns_and_injects_doc_handoff(self):
        guard = self.make_warn_guard(["ctx 550k/1M"] * 3)
        self.assertEqual("warn", guard._check_handoff(self.agents)["action"])
        self.assertEqual(1, len(self.prompt_calls))
        name, message = self.prompt_calls[0]
        self.assertEqual("helm-1", name)
        for needle in ("带文档交接", "60%", "强制换舵"):
            self.assertIn(needle, message)
        # 同读数不重复；+30 分钟按 T114 节奏重提醒。
        self.assertEqual("none", guard._check_handoff(self.agents)["action"])
        self.assertEqual(1, len(self.prompt_calls))
        self.now[0] += 1800
        self.assertEqual("warn", guard._check_handoff(self.agents)["action"])
        self.assertEqual(2, len(self.prompt_calls))

    def test_pending_approval_only_writes_guard_wake(self):
        guard = self.make_warn_guard(
            ["ctx 550k/1M"] * 3,
            stuck_detect=lambda agents, now: [{"agent": "helm-1"}])
        self.assertEqual("warn", guard._check_handoff(self.agents)["action"])
        self.assertEqual([], self.prompt_calls, "审批未闭合不得注入")
        self.assertTrue((self.crew / "guard.wake").exists())
        wake = (self.crew / "guard.wake").read_text(encoding="utf-8")
        self.assertIn("带文档交接", wake)
        self.assertTrue(any("审批未闭合" in line for line in self.logs), self.logs)

    def test_draft_input_only_writes_guard_wake(self):
        guard = self.make_warn_guard(
            ["ctx 550k/1M"] * 3,
            focused_verdict_fn=lambda _target: {
                "verdict": "content", "reason": "draft"})
        self.assertEqual("warn", guard._check_handoff(self.agents)["action"])
        self.assertEqual([], self.prompt_calls, "输入区有草稿不得注入")
        self.assertTrue((self.crew / "guard.wake").exists())
        self.assertTrue(any("输入区非空" in line for line in self.logs), self.logs)

    def test_inject_failure_falls_back_to_guard_wake(self):
        self.prompt_ok = False
        guard = self.make_warn_guard(["ctx 550k/1M"] * 3)
        self.assertEqual("warn", guard._check_handoff(self.agents)["action"])
        wake = (self.crew / "guard.wake").read_text(encoding="utf-8")
        self.assertIn("带文档交接", wake)
        self.assertTrue(any("注入失败" in line for line in self.logs), self.logs)

    def test_sixty_percent_forces_handoff_after_warn_window(self):
        guard = self.make_warn_guard(["ctx 550k/1M", "ctx 600k/1M"])
        self.assertEqual("warn", guard._check_handoff(self.agents)["action"])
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

    def patch_herdr(self, reads, visible=""):
        agents = mock.patch.object(
            DOCTOR_MOD.herdr_cli, "agents",
            return_value=[{"name": "helm-x", "pane_id": "p1"}])
        pane_read = mock.patch.object(
            DOCTOR_MOD.herdr_cli, "pane_read",
            side_effect=lambda pane, lines: reads.pop(0) if reads else "")
        visible_read = mock.patch.object(
            DOCTOR_MOD.herdr_cli, "pane_read_visible", return_value=visible)
        detection_read = mock.patch.object(
            DOCTOR_MOD.herdr_cli, "pane_read_detection", return_value="")
        sleep = mock.patch.object(DOCTOR_MOD.time, "sleep", return_value=None)
        return agents, pane_read, visible_read, detection_read, sleep

    def run_check(self, reads, visible=""):
        agents, pane_read, visible_read, detection_read, sleep = \
            self.patch_herdr(reads, visible)
        with agents, pane_read as read, visible_read, detection_read, sleep:
            result = self.doctor.check_ctx_helm()
        return result, read

    def test_pass_when_readable(self):
        result, _ = self.run_check(["ctx 450k/1M"])
        self.assertEqual("pass", result.status)
        self.assertIn("45%", result.detail)

    def test_transient_snapshot_recovers(self):
        result, read = self.run_check(["", "", "ctx 450k/1M"])
        self.assertEqual("pass", result.status)
        self.assertEqual(3, read.call_count)

    def test_visible_fallback(self):
        result, _ = self.run_check(["", "", ""], visible="ctx 30k/1M")
        self.assertEqual("pass", result.status)

    def test_unreadable_warns_with_next(self):
        result, _ = self.run_check(["", "", ""])
        self.assertEqual("warn", result.status)
        self.assertIn("不可观测", result.detail)
        self.assertTrue(result.next, "warn 必须给 next")

    def test_shows_guard_handoff_phase(self):
        crew = Path(self.fx.root) / ".crew" / "runtime"
        crew.mkdir(parents=True, exist_ok=True)
        (crew / "guard.handoff").write_text(
            "phase=warn\nold=helm-x\n", encoding="utf-8")
        result, _ = self.run_check(["ctx 450k/1M"])
        self.assertEqual("pass", result.status)
        self.assertIn("guard.handoff phase=warn", result.detail)

    def test_name_drift_resolves_newest_helm(self):
        """舵名漂移（helm-x-2 在册、配置名 helm-x）仍应可观测。"""
        drift = [{"name": "helm-x-2", "pane_id": "p2"}]
        with mock.patch.object(DOCTOR_MOD.herdr_cli, "agents", return_value=drift), \
                mock.patch.object(DOCTOR_MOD.herdr_cli, "pane_read",
                                  return_value="ctx 300k/1M"):
            result = self.doctor.check_ctx_helm()
        self.assertEqual("pass", result.status, result.detail)


if __name__ == "__main__":
    unittest.main()
