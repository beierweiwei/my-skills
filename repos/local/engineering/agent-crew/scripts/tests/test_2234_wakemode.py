#!/usr/bin/env python3
"""2.2.34 工单 10-B：guard wakeMode 静默档（silent|notify|interrupt）。

覆盖：
- 配置：缺省 notify；三值合法；非法值 fail-safe 到 notify 并留标记；
  init 默认配置与 project.config.json 同源；每轮重读。
- notify：写 guard.wake + Herdr 通知，不注入。
- silent：写 guard.wake（含「未读完成 N」），不注入不通知；
  未读完成超 pendingHeartbeatMinutes 通知一次；超 30 分钟未消费 prompt 一次（不重复）。
- interrupt：旧行为（注入）。
- blocked：不受 wakeMode 影响，始终走注入。
- 模式切换写 guard.log 审计行；非法值只记一次。

运行：python3 -m unittest scripts/tests/test_2234_wakemode.py -v
"""

from __future__ import annotations

import importlib.util
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_2221_stuck_detect import GuardHarness, cg  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def load_init_module(name: str = "init_2234_wakemode"):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / "init.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def iso(ts: float) -> str:
    return (datetime.fromtimestamp(ts, timezone.utc)
            .replace(microsecond=0).isoformat().replace("+00:00", "Z"))


class WakeModeConfigTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".planning").mkdir()

    def write_config(self, guard: dict) -> None:
        (self.root / ".planning" / "orchestration.json").write_text(
            json.dumps({"guard": guard}), encoding="utf-8")

    def test_default_is_notify(self):
        self.assertEqual("notify", cg.DEFAULT_WAKE_MODE)
        self.assertEqual(("silent", "notify", "interrupt"), cg.WAKE_MODES)
        self.assertEqual("notify", cg.load_config(self.root)["guard"]["wakeMode"])

    def test_valid_values_case_and_space_tolerant(self):
        for raw, expected in (("silent", "silent"), ("notify", "notify"),
                              ("interrupt", "interrupt"), (" SILENT ", "silent")):
            with self.subTest(raw=raw):
                self.write_config({"wakeMode": raw})
                self.assertEqual(expected,
                                 cg.load_config(self.root)["guard"]["wakeMode"])

    def test_invalid_value_fail_safe_to_notify(self):
        for raw in ("loud", "", 5, True, None, ["silent"]):
            with self.subTest(raw=raw):
                self.write_config({"wakeMode": raw})
                guard_cfg = cg.load_config(self.root)["guard"]
                self.assertEqual("notify", guard_cfg["wakeMode"])
                self.assertIn("wakeModeInvalid", guard_cfg)

    def test_missing_key_has_no_invalid_marker(self):
        self.write_config({"wakeCooldownMinutes": 5})
        guard_cfg = cg.load_config(self.root)["guard"]
        self.assertEqual("notify", guard_cfg["wakeMode"])
        self.assertNotIn("wakeModeInvalid", guard_cfg)

    def test_init_default_and_template_match(self):
        init_mod = load_init_module()
        self.assertEqual("notify", init_mod.load_defaults()["guard"]["wakeMode"])
        template = json.loads(
            (REPO_ROOT / "templates" / "project.config.json").read_text(encoding="utf-8"))
        self.assertEqual("notify", template["guard"]["wakeMode"])


class WakeModeBehaviorTest(GuardHarness):
    def wake_lines(self) -> list[str]:
        path = self.crew / "guard.wake"
        return path.read_text(encoding="utf-8").splitlines() if path.is_file() else []

    def helm_prompts(self) -> list[tuple[str, str]]:
        return [call for call in self.prompt_calls if call[0] == "helm-1"]

    def test_notify_mode_writes_wake_and_notifies_without_prompt(self):
        self.write_fixture(pending=True)
        self.write_guard_config(wakeMode="notify", wakeCooldownMinutes=1)
        self.agents = [{"name": "worker-1", "agent_status": "idle"}]
        guard = self.make_guard()

        self.assertFalse(guard.run_once()["woke"])  # 连续 2 轮防抖
        self.assertTrue(guard.run_once()["woke"])

        self.assertEqual([], self.prompt_calls)
        self.assertEqual(1, len(self.notify_calls))
        self.assertTrue(self.wake_lines())
        self.assertTrue(any("wakeMode=notify" in line for line in self.logs))
        # P2：通知结果一行可核验。
        self.assertTrue(any("通知结果：成功" in line for line in self.logs), self.logs)

    def test_silent_mode_writes_wake_with_unread_count_without_prompt_notify(self):
        self.write_fixture(pending=True)
        self.write_guard_config(wakeMode="silent", wakeCooldownMinutes=1)
        self.agents = [{"name": "worker-1", "agent_status": "idle"}]
        guard = self.make_guard()

        self.assertFalse(guard.run_once()["woke"])
        self.assertTrue(guard.run_once()["woke"])

        self.assertEqual([], self.prompt_calls)
        self.assertEqual([], self.notify_calls)
        lines = self.wake_lines()
        self.assertTrue(lines)
        self.assertTrue(any("未读完成" in line for line in lines), lines)
        self.assertTrue(any("wakeMode=silent" in line for line in self.logs))

    def test_interrupt_mode_keeps_old_prompt_behavior(self):
        self.write_fixture(pending=True)
        self.write_guard_config(wakeMode="interrupt", wakeCooldownMinutes=1)
        self.agents = [{"name": "worker-1", "agent_status": "idle"}]
        guard = self.make_guard()

        self.assertFalse(guard.run_once()["woke"])
        self.assertTrue(guard.run_once()["woke"])
        self.assertEqual(1, len(self.helm_prompts()))
        self.assertEqual([], self.notify_calls)
        self.assertFalse((self.crew / "guard.wake").is_file())

    def test_blocked_always_injects_regardless_of_silent(self):
        self.write_fixture(pending=True)
        self.write_guard_config(wakeMode="silent")
        self.agents = [{"name": "worker-1", "agent_status": "blocked"}]
        guard = self.make_guard()

        self.assertTrue(guard.run_once()["woke"])
        self.assertEqual(1, len(self.helm_prompts()))
        self.assertIn("blocked", self.helm_prompts()[0][1])

    def test_silent_escalates_notify_then_prompt_once(self):
        self.write_fixture(pending=False)
        self.write_guard_config(wakeMode="silent", pendingHeartbeatMinutes=5)
        self.agents = [{"name": "worker-1", "agent_status": "idle"}]
        receipt_ts = self.now[0] - 10 * 60  # 超过 5 分钟、未到 30 分钟
        self.write_receipt("r-done-1", ts=receipt_ts)
        guard = self.make_guard()

        guard.run_once()
        # T114：同轮可能有 ctx 告警通知；只统计静默升级通知。
        silent = [call for call in self.notify_calls if "静默" in call[0]]
        self.assertEqual(1, len(silent))
        self.assertEqual([], self.helm_prompts())

        guard.run_once()  # 同一 episode 不重复通知
        self.assertEqual(1, len([c for c in self.notify_calls
                                 if "静默" in c[0]]))
        self.assertEqual([], self.helm_prompts())

        # 未读 35 分钟未消费 → prompt 一次（不打断但不漏）
        self.now[0] += 25 * 60
        guard.run_once()
        self.assertEqual(1, len(self.helm_prompts()))
        self.assertIn("静默升级", self.helm_prompts()[0][1])

        guard.run_once()
        self.assertEqual(1, len(self.helm_prompts()))
        self.assertEqual(1, len([c for c in self.notify_calls
                                 if "静默" in c[0]]))

    def test_silent_escalation_prompt_respects_helm_focus(self):
        self.write_fixture(pending=False)
        self.write_guard_config(wakeMode="silent", pendingHeartbeatMinutes=5)
        self.agents = [
            {"name": "helm-1", "focused": True, "agent_status": "idle"},
            {"name": "worker-1", "agent_status": "idle"},
        ]
        self.write_receipt("r-done-1", ts=self.now[0] - 40 * 60)
        guard = self.make_guard()

        guard.run_once()
        self.assertEqual([], self.helm_prompts())  # 不打断聚焦中的总舵
        self.assertEqual(1, len(self.notify_calls))  # 退化为 guard.wake + 通知
        self.assertTrue(any("静默升级" in line for line in self.wake_lines()))

    def test_notify_escalates_notify_then_prompt_once(self):
        """P0-2：notify 档也不再一次性结束——15 分钟再通知、30 分钟尝试注入一次。"""
        self.write_fixture(pending=False)
        self.write_guard_config(wakeMode="notify", pendingHeartbeatMinutes=5)
        self.agents = [{"name": "worker-1", "agent_status": "idle"}]
        self.write_receipt("r-done-n1", ts=self.now[0] - 10 * 60)
        guard = self.make_guard()

        guard.run_once()  # 10 分钟：>5 分钟心跳，通知一次「仍未核收」
        # T114：同轮可能有 ctx 告警通知；只统计未读提醒。
        unread = [call for call in self.notify_calls if "未读提醒" in call[0]]
        self.assertEqual(1, len(unread))
        self.assertTrue(any("仍未核收" in body for _t, body in unread))
        self.assertEqual([], self.helm_prompts())

        guard.run_once()  # 同一 episode 不重复通知
        self.assertEqual(1, len([c for c in self.notify_calls
                                 if "未读提醒" in c[0]]))

        self.now[0] += 25 * 60  # 35 分钟：过 30 分钟阈值，尝试注入一次
        guard.run_once()
        self.assertEqual(1, len(self.helm_prompts()))
        self.assertIn("仍未核收", self.helm_prompts()[0][1])
        self.assertTrue(any("notify 升级" in line for line in self.logs))

        guard.run_once()  # 每档只升一次
        self.assertEqual(1, len(self.helm_prompts()))
        self.assertEqual(1, len([c for c in self.notify_calls
                                 if "未读提醒" in c[0]]))

    def test_notify_escalation_respects_helm_focus(self):
        """P0-2：注入尝试受 T37 聚焦守卫——聚焦时保留通知并记日志。"""
        self.write_fixture(pending=False)
        # helmReceiptWakeMinutes 抬高，隔离本用例要验证的 notify 升级通道。
        self.write_guard_config(wakeMode="notify", pendingHeartbeatMinutes=5,
                                helmReceiptWakeMinutes=60)
        self.agents = [
            {"name": "helm-1", "focused": True, "agent_status": "idle"},
            {"name": "worker-1", "agent_status": "idle"},
        ]
        self.write_receipt("r-done-n2", ts=self.now[0] - 40 * 60)
        guard = self.make_guard()

        guard.run_once()
        self.assertEqual([], self.helm_prompts())
        self.assertEqual(1, len(self.notify_calls))  # 聚焦拦截 → 写 wake + 通知
        self.assertTrue(any("聚焦" in line for line in self.logs), self.logs)
        self.assertTrue(any("notify 升级" in line for line in self.logs))

    def test_notify_escalation_resets_on_new_episode(self):
        """新回执使 episode 变化 → 允许再升一次（每事件一次，不是永久静音）。"""
        self.write_fixture(pending=False)
        self.write_guard_config(wakeMode="notify", pendingHeartbeatMinutes=5)
        self.agents = [{"name": "worker-1", "agent_status": "idle"}]
        self.write_receipt("r-done-a", ts=self.now[0] - 10 * 60)
        guard = self.make_guard()
        guard.run_once()
        self.assertEqual(1, len(self.notify_calls))

        self.write_receipt("r-done-b", ts=self.now[0] - 10 * 60)
        guard.run_once()
        self.assertEqual(2, len(self.notify_calls))

    def test_mode_switch_writes_audit_log(self):
        self.write_fixture(pending=False)
        self.write_guard_config(wakeMode="notify")
        self.agents = [{"name": "worker-1", "agent_status": "idle"}]
        guard = self.make_guard()

        guard.run_once()
        self.write_guard_config(wakeMode="silent")
        guard.run_once()
        self.assertTrue(any(
            "wakeMode" in line and "notify" in line and "silent" in line
            for line in self.logs), self.logs)

    def test_invalid_mode_logs_once_and_behaves_as_notify(self):
        self.write_fixture(pending=True)
        self.write_guard_config(wakeMode="loud", wakeCooldownMinutes=1)
        self.agents = [{"name": "worker-1", "agent_status": "idle"}]
        guard = self.make_guard()

        self.assertFalse(guard.run_once()["woke"])
        self.assertTrue(guard.run_once()["woke"])
        self.assertEqual([], self.prompt_calls)
        self.assertEqual(1, len(self.notify_calls))
        invalid_lines = [line for line in self.logs if "非法" in line]
        self.assertEqual(1, len(invalid_lines), self.logs)
        guard.run_once()
        self.assertEqual(1, len([line for line in self.logs if "非法" in line]))

    # —— 辅助：写未读回执（无 to/task 归属，避免未消费桶注入 worker） ——
    def write_receipt(self, receipt_id: str, *, ts: float, status: str = "done") -> None:
        inbox = self.crew / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        receipt = {
            "receipt_id": receipt_id,
            "from": "other-builder",
            "to": "helm-1",  # T205：未读计数只认 to=现役 helm
            "runtime": "qoder",
            "task": "other-flow",
            "status": status,
            "summary": "完成",
            "commit": "",
            "changed_files": [],
            "evidence": [],
            "work_slot": "builder·other",
            "findings": [],
            "ts": iso(ts),
        }
        (inbox / f"{receipt_id}.json").write_text(
            json.dumps(receipt, ensure_ascii=False), encoding="utf-8")


EMPTY_VERDICT = {
    "verdict": "empty", "reason": "empty_input", "samples": 2,
    "evidence": {"manifest_version": "2026.10.11.1", "state": "idle",
                 "matched_rule": "live_prompt_box", "region_bytes": 4,
                 "preview": "❯"},
}
CONTENT_VERDICT = {
    "verdict": "content", "reason": "preview_non_empty", "samples": 1,
    "evidence": {"manifest_version": "2026.10.11.1", "state": "idle",
                 "matched_rule": "live_prompt_box", "region_bytes": 40,
                 "preview": "❯ 草稿"},
}


class FocusedEmptyInjectTest(GuardHarness):
    """D7：总舵聚焦且输入区空才注入（guard._wake 与 B2 桶共用）。"""

    def helm_and_worker(self, focused: bool = True) -> list[dict]:
        self.agents = [
            {"name": "helm-1", "focused": focused, "agent_status": "idle",
             "pane_id": "pane-helm-1"},
            {"name": "worker-1", "agent_status": "idle",
             "pane_id": "pane-worker-1"},
        ]
        return self.agents

    def write_done_receipt(self, receipt_id: str, ts: float) -> None:
        inbox = self.crew / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        (inbox / f"{receipt_id}.json").write_text(json.dumps({
            "receipt_id": receipt_id, "from": "other-builder",
            "to": "helm-1",  # T205：未读计数只认 to=现役 helm
            "runtime": "qoder", "task": "other-flow", "status": "done",
            "summary": "完成", "commit": "", "changed_files": [],
            "evidence": [], "work_slot": "builder·other", "findings": [],
            "ts": iso(ts),
        }, ensure_ascii=False), encoding="utf-8")

    def wake(self, guard, agents) -> None:
        guard._wake("guard 叫醒：测试", agents, self.now[0])

    def patched(self, verdict):
        return (
            mock.patch.object(cg.crew_prompt_box, "focused_empty_inject",
                              return_value=verdict),
            mock.patch.object(cg.crew_prompt_box, "audit"),
            mock.patch.object(cg.crew_prompt_box, "drift_warning",
                              return_value=None),
        )

    def test_focused_empty_injects_with_prefix(self):
        guard = self.make_guard()
        guard.wake_mode = "interrupt"
        guard.focused_empty_inject = True
        agents = self.helm_and_worker()
        p1, p2, p3 = self.patched(EMPTY_VERDICT)
        with p1 as detector, p2, p3:
            self.wake(guard, agents)
        self.assertEqual(1, len(self.prompt_calls))
        self.assertTrue(self.prompt_calls[0][1].startswith("[guard 叫醒]"))
        detector.assert_called_once_with("helm-1")
        self.assertTrue(any("输入区空" in line for line in self.logs), self.logs)

    def test_focused_content_falls_back(self):
        guard = self.make_guard()
        guard.wake_mode = "interrupt"
        guard.focused_empty_inject = True
        p1, p2, p3 = self.patched(CONTENT_VERDICT)
        with p1, p2, p3:
            self.wake(guard, self.helm_and_worker())
        self.assertEqual([], self.prompt_calls)
        self.assertEqual(1, len(self.notify_calls))
        self.assertTrue(any("聚焦但不注入" in line for line in self.logs))

    def test_flag_off_keeps_t37(self):
        guard = self.make_guard()
        guard.wake_mode = "interrupt"
        guard.focused_empty_inject = False
        with mock.patch.object(cg.crew_prompt_box, "focused_empty_inject",
                               side_effect=AssertionError("不应调用")) :
            self.wake(guard, self.helm_and_worker())
        self.assertEqual([], self.prompt_calls)
        self.assertEqual(1, len(self.notify_calls))

    def test_approval_gate_precedes_detector(self):
        guard = self.make_guard()
        guard.wake_mode = "interrupt"
        guard.focused_empty_inject = True
        self.approvals = [{"agent": "helm-1", "call_id": "call_1",
                           "tool": "Bash", "age_seconds": 60}]
        with mock.patch.object(cg.crew_prompt_box, "focused_empty_inject",
                               side_effect=AssertionError("不应调用")) :
            self.wake(guard, self.helm_and_worker())
        self.assertEqual([], self.prompt_calls)
        self.assertEqual(1, len(self.notify_calls))
        self.assertTrue(any("审批" in line for line in self.logs), self.logs)

    def test_b2_helm_receipt_uses_focused_empty(self):
        self.crew.joinpath("inbox").mkdir(parents=True)
        (self.crew / "inbox/r-b2-fe.json").write_text(json.dumps({
            "receipt_id": "r-b2-fe", "from": "worker-x", "runtime": "claude",
            "task": "t", "status": "done", "summary": "完成", "to": "helm-1",
        }), encoding="utf-8")
        guard = self.make_guard()
        guard.wake_mode = "interrupt"
        guard.focused_empty_inject = True
        agents = self.helm_and_worker()
        p1, p2, p3 = self.patched(EMPTY_VERDICT)
        with p1, p2, p3:
            guard._scan_unconsumed_wake([], self.now[0], all_agents=agents)
        self.assertEqual(1, len(self.prompt_calls))
        self.assertTrue(self.prompt_calls[0][1].startswith("[guard 叫醒]"))

    def test_notify_escalation_urgent_uses_focused_empty(self):
        self.write_fixture(pending=False)
        self.write_guard_config(wakeMode="notify", pendingHeartbeatMinutes=5,
                                focusedEmptyInject=True)
        self.agents = self.helm_and_worker()
        self.write_done_receipt("r-fe-urgent", self.now[0] - 40 * 60)
        guard = self.make_guard()
        p1, p2, p3 = self.patched(EMPTY_VERDICT)
        with p1, p2, p3:
            guard.run_once()
        self.assertEqual(1, len(self.prompt_calls))
        self.assertTrue(self.prompt_calls[0][1].startswith("[guard 叫醒]"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
