#!/usr/bin/env python3
"""T233 M3b-2：旧决策分支已删除的结构断言（防回潮）。"""

from __future__ import annotations

import importlib.util
import inspect
import sys
import unittest
from pathlib import Path

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent


def _load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cg = _load("crew_guard_m3b2", "crew-guard.py")
cm = _load("crew_msg_m3b2", "crew-msg.py")
dispatch = _load("dispatch_m3b2", "dispatch.py")


class LegacyDecisionRemovedTest(unittest.TestCase):
    def test_guard_old_decisions_removed(self):
        for name in (
                "_wake_input_box", "_content_fallback_step",
                "_content_accumulate", "_queue_edges_pre_wake",
                "_due_pending_edges", "_display_due_edges",
                "_drop_pending_keys", "_finish_pending_edges",
                "_deliver_helm_wake", "_queue_pending_edges",
                # M3b-6：旧 content/degraded 决策残留（dry-run 旧逻辑所在）。
                "_degraded_fallback", "_content_fallback_trigger",
                "_content_state_ready", "_content_prompt_after_clear",
                "_content_retry_inject"):
            self.assertFalse(hasattr(cg.Guard, name), name)

    def test_crewmsg_guard_injection_removed(self):
        self.assertFalse(hasattr(cm, "_guard_injection"))

    def test_dispatch_notify_has_no_legacy_decision_tail(self):
        source = inspect.getsource(dispatch._notify_deliver)
        self.assertNotIn("_notify_defer", source)
        self.assertNotIn("_notify_prompt_box_inject", source)

    def test_wake_is_transport_only(self):
        source = inspect.getsource(cg.Guard._wake)
        self.assertIn("_prompt_wake", source)
        self.assertNotIn("focused", source)


if __name__ == "__main__":
    unittest.main()
