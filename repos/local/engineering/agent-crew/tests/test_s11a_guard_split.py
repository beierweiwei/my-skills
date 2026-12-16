#!/usr/bin/env python3
"""S11a：crew-guard 入口收薄 + run_once 拆分（逻辑与返回结构不变）。"""

from __future__ import annotations

import ast
import importlib.util
import sys
import unittest
from pathlib import Path

import _support  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_2221_stuck_detect import GuardHarness  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
GUARD = REPO_ROOT / "scripts" / "crew-guard.py"


def load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, REPO_ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


core = load("guard_core_s11a", "guard_core.py")

BASE_KEYS = {
    "pending", "residual", "running", "blocked", "blockedAges", "stuck",
    "consecutive", "backlogPaused", "idleQuietRounds", "idleWake", "woke",
    "reason", "planPath", "rework", "promises", "workers", "claudeRuns",
    "handoff",
}
SPLIT_FUNCS = (
    "run_once", "_round_prelude", "_collect_round", "_update_signals",
    "_build_reason", "_build_result", "_handoff_gate", "_retro_gate",
    "_idle_fallback_gate", "_idle_change_gate", "_wake_or_skip", "_wake_message",
)


class GuardCoreTest(unittest.TestCase):
    def test_wake_condition_and_consecutive(self):
        self.assertTrue(core.wake_condition(True, [], []))
        self.assertFalse(core.wake_condition(False, [], []))
        self.assertFalse(core.wake_condition(True, [1], []))
        self.assertFalse(core.wake_condition(True, [], [1]))
        self.assertEqual(1, core.next_consecutive(0, True))
        self.assertEqual(0, core.next_consecutive(3, False))

    def test_handoff_and_reclaim_windows(self):
        for phase in ("warn", "started"):
            self.assertTrue(core.is_handoff_window(phase))
        for phase in ("", None, "done", "failed"):
            self.assertFalse(core.is_handoff_window(phase))
        for status in ("", None, "idle", "done", "unknown"):
            self.assertTrue(core.reclaim_status_allowed(status))
        for status in ("working", "blocked"):
            self.assertFalse(core.reclaim_status_allowed(status))


class GuardSplitStructureTest(unittest.TestCase):
    def test_functions_within_budget(self):
        seen = {}
        pkg = REPO_ROOT / "crew_cli" / "guard"
        for path in sorted(pkg.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef) and node.name in SPLIT_FUNCS:
                    seen.setdefault(node.name, node.end_lineno - node.lineno + 1)
        self.assertEqual(set(SPLIT_FUNCS), set(seen))
        for name, lines in seen.items():
            self.assertLessEqual(lines, 80, f"{name} {lines} 行 >80")



class GuardResultKeysTest(GuardHarness):
    def test_run_once_result_keys_unchanged(self):
        self.write_fixture()
        self.agents = [{"name": "worker-1", "agent_status": "idle"}]
        guard = self.make_guard()
        result = guard.run_once()
        self.assertTrue(BASE_KEYS <= set(result), BASE_KEYS - set(result))
        self.assertNotIn("guardExit", result)


if __name__ == "__main__":
    unittest.main()
