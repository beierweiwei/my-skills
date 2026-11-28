#!/usr/bin/env python3
"""T92：ctx 告警失效修复——瞬态重试 + visible 回退 + 连续失败告警 + doctor 可观测。

根因：面板重绘瞬间快照缺状态行（约 3.6s 恢复），值守单次读取且静默。
"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from doctor_fixtures import ProjectFixture
from test_crew_guard import cg
from test_crew_guard import GuardTestBase

_SCRIPTS = Path(__file__).resolve().parent.parent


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

    def make_ctx_guard(self, reads, visible):
        return self.make_guard(
            pane_read=lambda pane, lines: reads.pop(0) if reads else "",
            pane_read_visible=lambda pane, lines: visible,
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

    def test_five_failed_rounds_notify_once_without_inject(self):
        guard = self.make_ctx_guard([], "")
        self.agents = [{"name": "helm-1", "agent_status": "idle", "pane_id": "p1"}]
        for _ in range(5):
            self.assertIsNone(guard._ctx_for_helm(self.agents))
        self.assertEqual([], self.prompt_calls)
        alerts = [call for call in self.notify_calls if "ctx" in call[0]]
        self.assertEqual(1, len(alerts), self.notify_calls)
        self.assertIn("连续 5 轮不可观测", alerts[0][1])
        self.assertIn("guard ctx 告警", alerts[0][1])
        self.assertTrue(any("不注入总舵" in line for line in self.logs), self.logs)

    def test_normal_read_no_alert(self):
        guard = self.make_ctx_guard(["ctx 450k/1M"] * 5, "")
        self.agents = [{"name": "helm-1", "agent_status": "idle", "pane_id": "p1"}]
        for _ in range(5):
            self.assertIsNotNone(guard._ctx_for_helm(self.agents))
        self.assertEqual([], [c for c in self.notify_calls if "ctx" in c[0]])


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
        sleep = mock.patch.object(DOCTOR_MOD.time, "sleep", return_value=None)
        return agents, pane_read, visible_read, sleep

    def run_check(self, reads, visible=""):
        agents, pane_read, visible_read, sleep = self.patch_herdr(reads, visible)
        with agents, pane_read as read, visible_read, sleep:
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
