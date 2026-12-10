#!/usr/bin/env python3
"""T226：wake_pending 持续 1h 无法注入 → 最后一次清空后强制注入。

覆盖：59min 不注入 / 60min content 强制注入；degraded + 清空失败到点强制；
未闭合审批即使 60min 也不注入；working 不强制；跨重启 first_blocked_at 续算；
成功送达清零、无 pending 清零；强制通知一次性。
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_crew_guard import (  # noqa: E402
    EMPTY_PORTFOLIO,
    EMPTY_STREAM,
    GuardTestBase,
    cg,
    write_file,
)

CONTENT = {"verdict": "content", "reason": "preview_non_empty",
           "evidence": {"preview": "draft", "region_bytes": 5}}
DEGRADED = {"verdict": "content", "reason": "cross_check_content",
            "degraded": True,
            "evidence": {"degraded_from": "schema_missing",
                         "screen_sample": "…draft…"}}
EMPTY = {"verdict": "empty", "reason": "empty_input", "evidence": {}}


class ForceAfter60mTest(GuardTestBase):
    def setUp(self):
        super().setUp()
        self.verdict = dict(CONTENT)
        self.send_keys_calls: list[tuple[str, tuple[str, ...]]] = []
        self.send_keys_ok = True
        self.approvals: list[dict] = []

    def sample(self, _target: str) -> dict:
        return dict(self.verdict)

    def fake_send_keys(self, pane: str, keys: tuple[str, ...]) -> bool:
        self.send_keys_calls.append((pane, tuple(keys)))
        return self.send_keys_ok

    def fake_stuck(self, _agents, _now):
        return list(self.approvals)

    def setup_helm(self, *, kind: str = "qodercli", status: str = "idle"):
        self.agents = [{"name": "helm-1", "agent": kind,
                        "agent_status": status}]
        self.panes = [{"pane_id": "pane-helm-1", "focused": True}]

    def make_guard_with_seams(self, **overrides):
        kwargs = dict(
            prompt_box_state=self.sample,
            send_keys=self.fake_send_keys,
            stuck_detect=self.fake_stuck,
        )
        kwargs.update(overrides)
        guard = self.make_guard(**kwargs)
        guard._focused_empty_verdict = lambda: dict(self.verdict)
        return guard

    def configure(self, **guard):
        self.write_fixture(config={"guard": guard})

    def state(self) -> dict:
        path = self.crew / cg.CONTENT_STREAK_FILE
        if not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))

    def audit_rows(self, action: str) -> list[dict]:
        path = self.crew / "agent-log.jsonl"
        if not path.exists():
            return []
        rows = [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [row for row in rows if row.get("action") == action]

    def test_content_59min_skips_60min_forces(self):
        self.configure(forceInjectAfterSeconds=3600)
        self.setup_helm()
        guard = self.make_guard_with_seams()
        guard.run_once()  # t=0 首次阻塞
        self.now[0] = 3599
        guard.run_once()
        self.assertEqual(self.prompt_calls, [])
        self.assertEqual(self.send_keys_calls, [])

        self.now[0] = 3600
        guard.run_once()
        self.assertEqual(len(self.prompt_calls), 1)
        self.assertTrue(self.send_keys_calls)
        row = self.audit_rows("content-force-inject")[-1]
        self.assertEqual(1, row["force_after_60m"])
        self.assertEqual(3600, row["pending_age_seconds"])
        self.assertEqual("content", row["verdict"])
        self.assertEqual({}, self.state())  # 成功送达清零

    def test_degraded_clear_failed_forced_at_60min(self):
        self.configure(forceInjectAfterSeconds=3600,
                       degradedBackoffSeconds=300)
        self.setup_helm()
        self.verdict = dict(DEGRADED)
        self.send_keys_ok = False
        guard = self.make_guard_with_seams()
        guard.run_once()  # degraded：清空失败 → 短退避
        self.assertEqual(self.prompt_calls, [])
        self.assertTrue(self.send_keys_calls)
        self.assertIsNotNone(self.state().get("degraded_backoff_until"))

        self.now[0] = 3599
        guard.run_once()
        self.assertEqual(self.prompt_calls, [])

        self.now[0] = 3600
        guard.run_once()
        self.assertEqual(len(self.prompt_calls), 1)
        row = self.audit_rows("content-force-inject")[-1]
        self.assertEqual(1, row["force_after_60m"])
        self.assertFalse(row["cleared"])
        self.assertTrue(row["degraded"])
        self.assertTrue(row["clear_attempts"])

    def test_approval_blocks_force_after_60min(self):
        self.configure(forceInjectAfterSeconds=3600)
        self.setup_helm()
        guard = self.make_guard_with_seams()
        guard.run_once()
        self.approvals = [{"agent": "helm-1", "call_id": "c1"}]
        self.now[0] = 3601
        guard.run_once()
        self.assertEqual(self.prompt_calls, [])
        self.assertFalse(self.audit_rows("content-force-inject"))

    def test_working_status_never_forces(self):
        self.configure(forceInjectAfterSeconds=3600)
        self.setup_helm()
        self.verdict = dict(DEGRADED)
        guard = self.make_guard_with_seams()
        guard.run_once()
        self.setup_helm(status="working")
        self.now[0] = 3600
        guard.run_once()
        self.assertEqual(self.prompt_calls, [])
        self.assertEqual({}, self.state())

    def test_cross_restart_resumes_timer(self):
        self.configure(forceInjectAfterSeconds=3600)
        self.setup_helm()
        self.now[0] = 10_000.0
        write_file(
            self.crew / cg.CONTENT_STREAK_FILE,
            json.dumps({"helm": "helm-1", "pane_id": "pane-helm-1",
                        "count": 5, "first_blocked_at": 9_000.0,
                        "last_at": 9_990.0}))
        guard = self.make_guard_with_seams()
        guard.run_once()  # elapsed=1000，未到阈值
        self.assertEqual(self.prompt_calls, [])

        self.now[0] = 12_600.0  # elapsed=3600，跨“重启”后按持久化起点续算
        guard.run_once()
        self.assertEqual(len(self.prompt_calls), 1)
        self.assertTrue(self.audit_rows("content-force-inject"))
        self.assertEqual({}, self.state())

    def test_no_pending_clears_timer(self):
        self.configure(forceInjectAfterSeconds=3600)
        self.setup_helm()
        self.verdict = dict(DEGRADED)
        guard = self.make_guard_with_seams()
        guard.run_once()
        self.assertTrue(self.state())

        self.write_fixture(
            stream=EMPTY_STREAM, portfolio=EMPTY_PORTFOLIO,
            config={"guard": {"forceInjectAfterSeconds": 3600}})
        self.now[0] = 3600
        guard.run_once()
        self.assertEqual({}, self.state())
        self.assertEqual(self.prompt_calls, [])

    def test_force_notifies_once(self):
        self.configure(forceInjectAfterSeconds=3600)
        self.setup_helm()
        self.verdict = dict(DEGRADED)
        self.send_keys_ok = False
        self.prompt_ok = False
        guard = self.make_guard_with_seams()
        guard.run_once()
        self.now[0] = 3600
        guard.run_once()
        first = [call for call in self.notify_calls
                 if "强制注入" in call[0]]
        self.assertEqual(1, len(first))
        self.assertEqual(1, len(self.prompt_calls))
        self.assertIsNotNone(self.state().get("force_retry_at"))

        # P2-3：force 失败后短退避，窗内不重复清空/重投
        sends = len(self.send_keys_calls)
        self.now[0] = 3720
        guard.run_once()
        second = [call for call in self.notify_calls
                  if "强制注入" in call[0]]
        self.assertEqual(1, len(second))
        self.assertEqual(1, len(self.prompt_calls))
        self.assertEqual(sends, len(self.send_keys_calls))

        # 退避到期允许再次强制
        self.now[0] = (3600 + cg.DEFAULT_DEGRADED_BACKOFF_SECONDS + 1)
        guard.run_once()
        self.assertEqual(2, len(self.prompt_calls))


if __name__ == "__main__":
    unittest.main(verbosity=2)
