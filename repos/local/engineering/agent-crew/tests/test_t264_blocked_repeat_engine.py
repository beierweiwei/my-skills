#!/usr/bin/env python3
"""T264/FB-155：blocked 重复叫醒真实 wake 引擎集成回归（不绕过引擎）。"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))


def _load(name: str, filename: str | None = None):
    spec = _support.spec_from_file_location(
        name, SCRIPTS / (filename or f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


guard_mod = _load("crew_guard_t264", "crew-guard.py")
cw = _load("crew_wake")
content = _load("crew_wake_content")

FLOW_PLAN = """# 夹具流 plan

## Phases

### Phase 1: 阶段一
- [ ] 探针待办
- **Status:** pending
"""


class BlockedRepeatEngineTest(unittest.TestCase):
    """驱动真实 Guard.run_once → crew_wake_main.process → WakeStore。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.root = self.base / "repo"
        self.crew = self.base / "crew"
        plan = self.root / ".planning" / "demo-flow" / "task_plan.md"
        plan.parent.mkdir(parents=True)
        plan.write_text(FLOW_PLAN, encoding="utf-8")
        (self.root / ".crew").mkdir(parents=True, exist_ok=True)
        (self.root / ".crew" / "orchestration.json").write_text(
            json.dumps({"guard": {"wakeMode": "interrupt",
                                  "wakeDigestMinutes": 0,
                                  "blockedRepeatMinutes": 15,
                                  "blockedGraceMinutes": 30,
                                  "helmMissingRounds": 60}}),
            encoding="utf-8")
        self.now = [1000.0]
        self.logs: list[str] = []
        self.prompt_calls: list[list[str]] = []
        agents = [
            {"name": "helm-fixture", "agent_status": "idle", "pane_id": "P1"},
            {"name": "worker-blocked", "agent_status": "blocked",
             "pane_id": "P2"},
        ]
        self.guard = guard_mod.Guard(
            root=self.root,
            crew_dir=self.crew,
            helm="helm-fixture",
            clock=lambda: self.now[0],
            list_agents=lambda: agents,
            list_panes=lambda: [],
            prompt=lambda name, message: (
                self.prompt_calls.append([name, message]) or True),
            notify=lambda title, body: True,
            dispatch=lambda root_, args_: (0, "", ""),
            run_status=lambda root_, flag: (0, "看板新鲜（fixture）"),
            log_fn=self.logs.append,
        )
        self.guard.prompt_box_state = lambda target: {
            "verdict": "empty", "reason": "fixture", "evidence": {}}

    def _episode_items(self) -> dict[str, dict]:
        state = cw.WakeStore(self.crew / "wake-state.json").load()
        return {key: raw for key, raw in state["items"].items()
                if isinstance(raw, dict) and raw.get("scope") == "episode"}

    def test_blocked_three_rounds_wakes_first_and_third_not_second(self):
        first = self.guard.run_once()
        self.assertTrue(first["woke"])
        self.assertEqual(1, len(self.prompt_calls))
        first_message = self.prompt_calls[0][1]
        self.assertIn("guard 叫醒：worker 卡住（blocked）", first_message)
        self.assertIn("已 blocked 0 分钟", first_message)
        self.assertIn("该做什么：按 blocked/审批项处置", first_message)
        episodes = self._episode_items()
        self.assertEqual(1, len(episodes))
        first_key, first_item = next(iter(episodes.items()))
        self.assertEqual("resolved", first_item["phase"])
        self.assertEqual(1000.0, first_item["delivered_at"])
        self.assertTrue(str(first_item["event_id"]).startswith("episode:"))

        self.now[0] += 60  # t=1060，未到 15 分钟重复间隔
        second = self.guard.run_once()
        self.assertFalse(second["woke"])
        self.assertEqual(1, len(self.prompt_calls))
        self.assertTrue(any("未到重复叫醒间隔" in line for line in self.logs))
        self.assertEqual(episodes, self._episode_items())

        self.now[0] += 1940  # t=3000，距首次叫醒 2000s，已 blocked 33 分钟
        third = self.guard.run_once()
        self.assertTrue(third["woke"])
        self.assertEqual(2, len(self.prompt_calls))
        third_message = self.prompt_calls[1][1]
        self.assertIn("guard 叫醒：worker 卡住（blocked）", third_message)
        self.assertIn("已 blocked 33 分钟", third_message)
        self.assertIn("该做什么：按 blocked/审批项处置", third_message)
        episodes = self._episode_items()
        self.assertEqual(2, len(episodes))
        self.assertIn(first_key, episodes)
        second_key = next(key for key in episodes if key != first_key)
        second_item = episodes[second_key]
        self.assertEqual("resolved", second_item["phase"])
        self.assertEqual(3000.0, second_item["delivered_at"])
        self.assertNotEqual(first_item["event_id"], second_item["event_id"])
        self.assertEqual(3000.0, self.guard.blocked_last_wake["worker-blocked"])
        self.assertEqual(2, self.guard.blocked_wake_epoch["worker-blocked"])

    def test_episode_facts_include_repeat_epoch(self):
        _edges, blocked, _approval = content._episode_facts({
            "blocked": [{"name": "worker-blocked"}],
            "blocked_wake_epochs": {"worker-blocked": "1000.000:1"}},
            False)
        self.assertEqual({"blocked:worker-blocked@1000.000:1"}, blocked)
        _edges, legacy, _approval = content._episode_facts(
            {"blocked": [{"name": "worker-blocked"}]}, False)
        self.assertEqual({"blocked:worker-blocked"}, legacy)


if __name__ == "__main__":
    unittest.main()
