#!/usr/bin/env python3
"""T208：guard 叫醒统一 inject（仅 interrupt）；旧 notify/silent 迁移为 interrupt。

覆盖：
- 配置：缺省 interrupt；只接受 interrupt；旧值 notify/silent 与非法值按
  interrupt 执行并留迁移标记；init 默认与 project.config.json 同源。
- 行为：旧 notify/silent 配置也注入（不再写 wake-file+通知）；迁移告警只记一次。
- 无 30 分钟延迟分支：未读回执不会在 30 分钟时触发一次兜底注入。
- 安全门保持：working 不注入；审批硬门、聚焦+输入区非空、聚焦未知不注入；
  blocked 恒注入。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_2221_stuck_detect import GuardHarness, cg  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def load_init_module(name: str = "init_t208_wakemode"):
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

    def test_default_is_interrupt(self):
        self.assertEqual("interrupt", cg.DEFAULT_WAKE_MODE)
        self.assertEqual(("interrupt",), cg.WAKE_MODES)
        self.assertEqual("interrupt", cg.load_config(self.root)["guard"]["wakeMode"])

    def test_interrupt_case_and_space_tolerant(self):
        for raw in ("interrupt", " INTERRUPT "):
            with self.subTest(raw=raw):
                self.write_config({"wakeMode": raw})
                guard_cfg = cg.load_config(self.root)["guard"]
                self.assertEqual("interrupt", guard_cfg["wakeMode"])
                self.assertNotIn("wakeModeInvalid", guard_cfg)

    def test_legacy_and_invalid_values_migrate_to_interrupt(self):
        for raw in ("notify", "silent", "loud", "", 5, True, None, ["silent"]):
            with self.subTest(raw=raw):
                self.write_config({"wakeMode": raw})
                guard_cfg = cg.load_config(self.root)["guard"]
                self.assertEqual("interrupt", guard_cfg["wakeMode"])
                self.assertIn("wakeModeInvalid", guard_cfg)

    def test_missing_key_has_no_invalid_marker(self):
        self.write_config({"wakeCooldownMinutes": 5})
        guard_cfg = cg.load_config(self.root)["guard"]
        self.assertEqual("interrupt", guard_cfg["wakeMode"])
        self.assertNotIn("wakeModeInvalid", guard_cfg)

    def test_init_default_and_template_match(self):
        init_mod = load_init_module()
        self.assertEqual("interrupt", init_mod.load_defaults()["guard"]["wakeMode"])
        template = json.loads(
            (REPO_ROOT / "templates" / "project.config.json").read_text(encoding="utf-8"))
        self.assertEqual("interrupt", template["guard"]["wakeMode"])


class WakeModeBehaviorTest(GuardHarness):
    def wake_file(self) -> Path:
        return self.crew / "guard.wake"

    def helm_prompts(self) -> list[tuple[str, str]]:
        return [call for call in self.prompt_calls if call[0] == "helm-1"]

    def write_receipt(self, receipt_id: str, *, ts: float,
                      status: str = "done") -> None:
        inbox = self.crew / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        receipt = {
            "receipt_id": receipt_id, "from": "other-builder", "to": "helm-1",
            "runtime": "qoder", "task": "other-flow", "status": status,
            "summary": "完成", "commit": "", "changed_files": [],
            "evidence": [], "work_slot": "builder·other", "findings": [],
            "ts": iso(ts),
        }
        (inbox / f"{receipt_id}.json").write_text(
            json.dumps(receipt, ensure_ascii=False), encoding="utf-8")

    def test_legacy_notify_migrates_and_injects(self):
        self.write_fixture(pending=True)
        self.write_guard_config(wakeMode="notify", wakeCooldownMinutes=1)
        self.agents = [{"name": "worker-1", "agent_status": "idle"}]
        guard = self.make_guard()

        self.assertFalse(guard.run_once()["woke"])  # 连续 2 轮防抖
        self.assertTrue(guard.run_once()["woke"])

        self.assertEqual(1, len(self.helm_prompts()))
        self.assertFalse(self.wake_file().is_file(), "统一 inject 不再只写 wake")
        self.assertTrue(any("迁移告警" in line for line in self.logs), self.logs)

    def test_legacy_silent_migrates_and_injects(self):
        self.write_fixture(pending=True)
        self.write_guard_config(wakeMode="silent", wakeCooldownMinutes=1)
        self.agents = [{"name": "worker-1", "agent_status": "idle"}]
        guard = self.make_guard()

        self.assertFalse(guard.run_once()["woke"])
        self.assertTrue(guard.run_once()["woke"])
        self.assertEqual(1, len(self.helm_prompts()))
        self.assertTrue(any("迁移告警" in line for line in self.logs), self.logs)

    def test_invalid_mode_logs_once_and_injects(self):
        self.write_fixture(pending=True)
        self.write_guard_config(wakeMode="loud", wakeCooldownMinutes=1)
        self.agents = [{"name": "worker-1", "agent_status": "idle"}]
        guard = self.make_guard()

        self.assertFalse(guard.run_once()["woke"])
        self.assertTrue(guard.run_once()["woke"])
        self.assertEqual(1, len(self.helm_prompts()))
        guard.run_once()
        migrated = [line for line in self.logs if "迁移告警" in line]
        self.assertEqual(1, len(migrated), self.logs)

    def test_no_30_minute_delayed_injection_branch(self):
        self.write_fixture(pending=False)
        # 隔离 helm 未读回执路径，验证旧 30 分钟兜底注入已移除。
        self.write_guard_config(helmReceiptWakeMinutes=60)
        self.agents = [{"name": "worker-1", "agent_status": "idle"}]
        self.write_receipt("r-done-old", ts=self.now[0] - 35 * 60)
        guard = self.make_guard()

        guard.run_once()
        self.assertEqual([], self.helm_prompts())
        self.assertFalse(any("静默升级" in line or "notify 升级" in line
                             for line in self.logs), self.logs)
        self.assertFalse(any("仍未核收" in body for _t, body in self.notify_calls))

    def test_working_worker_blocks_injection(self):
        self.write_fixture(pending=True)
        self.agents = [{"name": "worker-1", "agent_status": "working"}]
        guard = self.make_guard()

        self.assertFalse(guard.run_once()["woke"])
        self.assertFalse(guard.run_once()["woke"])
        self.assertEqual([], self.helm_prompts())

    def test_blocked_always_injects(self):
        self.write_fixture(pending=True)
        self.write_guard_config(wakeMode="notify")
        self.agents = [{"name": "worker-1", "agent_status": "blocked"}]
        guard = self.make_guard()

        self.assertTrue(guard.run_once()["woke"])
        self.assertEqual(1, len(self.helm_prompts()))
        self.assertIn("blocked", self.helm_prompts()[0][1])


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
                               side_effect=AssertionError("不应调用")):
            self.wake(guard, self.helm_and_worker())
        self.assertEqual([], self.prompt_calls)
        self.assertEqual(1, len(self.notify_calls))

    def test_focus_unknown_falls_back(self):
        self.panes = [{"pane_id": "pane-helm-1"}]  # 缺 focused 字段
        guard = self.make_guard()
        guard.wake_mode = "interrupt"
        guard.focused_empty_inject = True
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
                               side_effect=AssertionError("不应调用")):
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
