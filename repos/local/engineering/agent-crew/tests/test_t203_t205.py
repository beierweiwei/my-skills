#!/usr/bin/env python3
"""T205：guard.wake 旧文案同步 + 未读计数口径。

覆盖：
- 未读计数只认 `to=现役 helm`，排除旧代际 helm 名与 `from=自己`；
- 未读集合清空后删除 helm 回执类 guard.wake；集合变化时重写计数；
- preflight 对过期 guard.wake 不展示旧叫醒正文（只标注过期）。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import _support  # noqa: E402

_TESTS_DIR = Path(__file__).resolve().parent
_SCRIPTS = _TESTS_DIR.parent
sys.path.insert(0, str(_SCRIPTS))
sys.dont_write_bytecode = True


def _load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, _SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cg = _load("crew_guard_t205", "crew-guard.py")
pf = _load("crew_preflight_t205", "crew-preflight.py")


class WakeSyncFixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name).resolve()
        self.root = self.base / "proj"
        self.crew = self.root / ".git" / "crew"
        (self.crew / "inbox").mkdir(parents=True)
        self.now = [1_700_000_000.0]
        self.logs: list[str] = []
        self.notify_calls: list[tuple[str, str]] = []

    def make_guard(self) -> "cg.Guard":
        return cg.Guard(
            root=self.root,
            crew_dir=self.crew,
            helm="helm-1",
            clock=lambda: self.now[0],
            list_agents=lambda: [],
            list_panes=lambda: [{"pane_id": "pane-1",
                                 "focused": getattr(self, "helm_focused", False)}],
            prompt=lambda _name, _message: True,
            notify=lambda title, body: (
                self.notify_calls.append((title, body)) or True),
            stuck_detect=lambda _agents, _now: [],
            pause=lambda _seconds: None,
            log_fn=self.logs.append,
        )

    def agent(self, name: str = "helm-1") -> dict:
        return {"name": name, "agent_status": "idle", "pane_id": "pane-1",
                "cwd": "/home/fixture/proj"}

    def receipt(self, rid: str, *, to: str = "helm-1",
                sender: str = "builder-a", status: str = "done",
                age_seconds: int = 600) -> None:
        stamp = datetime.fromtimestamp(
            self.now[0] - age_seconds, timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ")
        payload = {"receipt_id": rid, "from": sender, "status": status,
                   "ts": stamp, "task": "T205", "summary": "测试回执"}
        if to:
            payload["to"] = to
        (self.crew / "inbox" / f"{rid}.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def mark_read(self, *rids: str) -> None:
        (self.crew / "inbox-read-cursor.json").write_text(
            json.dumps({"read": {rid: "2026-12-07T00:00:00Z" for rid in rids}}),
            encoding="utf-8")

    def wake_text(self) -> str:
        path = self.crew / "guard.wake"
        return path.read_text(encoding="utf-8") if path.is_file() else ""


class UnreadCountTest(WakeSyncFixture):
    def test_counts_only_current_helm_and_excludes_self(self):
        self.receipt("r-current", to="helm-1")
        self.receipt("r-old-gen", to="helm-0")
        self.receipt("r-self", to="helm-1", sender="helm-1")
        self.receipt("r-generic-other", to="helm-0", sender="builder-b")
        guard = self.make_guard()
        ids = [r["receipt_id"] for r in guard._unread_done_receipts()]
        self.assertEqual(["r-current"], ids)

    def test_generic_helm_resolves_to_current_instance(self):
        (self.root / ".planning").mkdir(parents=True)
        (self.root / ".planning" / "orchestration.json").write_text(
            json.dumps({"helm": {"agentName": "helm-1"}}), encoding="utf-8")
        self.receipt("r-generic", to="helm")
        guard = self.make_guard()
        self.assertEqual(
            ["r-generic"],
            [r["receipt_id"] for r in guard._unread_done_receipts()])

    def test_no_to_receipt_not_counted(self):
        self.receipt("r-no-to", to="")
        guard = self.make_guard()
        self.assertEqual([], guard._unread_done_receipts())


class WakeFileSyncTest(WakeSyncFixture):
    def setUp(self):
        super().setUp()
        # 聚焦 + focusedEmptyInject 默认关 → 走 guard.wake 回退，验证文件同步。
        self.helm_focused = True

    def test_wake_removed_after_unread_cleared(self):
        self.receipt("r-1")
        self.receipt("r-2")
        guard = self.make_guard()
        agents = [self.agent()]
        guard._scan_unconsumed_wake([], self.now[0], all_agents=agents)
        self.assertIn("你名下有 2 项", self.wake_text())

        self.mark_read("r-1", "r-2")
        guard._scan_unconsumed_wake([], self.now[0] + 60, all_agents=agents)
        self.assertFalse((self.crew / "guard.wake").exists())

    def test_wake_rewritten_when_unread_set_changes(self):
        self.receipt("r-1")
        self.receipt("r-2")
        guard = self.make_guard()
        agents = [self.agent()]
        guard._scan_unconsumed_wake([], self.now[0], all_agents=agents)
        self.assertIn("r-1", self.wake_text())
        self.assertIn("r-2", self.wake_text())

        self.mark_read("r-1")
        guard._scan_unconsumed_wake([], self.now[0] + 60, all_agents=agents)
        text = self.wake_text()
        self.assertIn("你名下有 1 项", text)
        self.assertIn("r-2", text)
        self.assertNotIn("r-1", text)

    def test_other_wake_reason_not_touched(self):
        (self.crew / "guard.wake").write_text(
            "generated_at: 2026-12-07T00:00:00Z\nguard 叫醒：有待办\n",
            encoding="utf-8")
        guard = self.make_guard()
        guard._sync_helm_wake_file([])
        self.assertTrue((self.crew / "guard.wake").exists())

    def test_generic_helm_receipt_wakes_helm_without_completion_edge(self):
        """T331：回执到达无 completion edge（仅 helm 在册）也能叫醒 helm。"""
        (self.root / ".planning").mkdir(parents=True)
        (self.root / ".planning" / "orchestration.json").write_text(
            json.dumps({"helm": {"agentName": "helm-1"}}), encoding="utf-8")
        self.receipt("r-generic-wake", to="helm")
        guard = self.make_guard()
        guard._scan_unconsumed_wake([], self.now[0], all_agents=[self.agent()])
        self.assertIn("r-generic-wake", self.wake_text())

    def test_generic_helm_receipt_wakes_while_worker_still_working(self):
        """T332：worker 仍在 working 但回执已 done 也能叫醒 helm（不依赖边沿）。"""
        (self.root / ".planning").mkdir(parents=True)
        (self.root / ".planning" / "orchestration.json").write_text(
            json.dumps({"helm": {"agentName": "helm-1"}}), encoding="utf-8")
        self.receipt("r-worker-working", to="helm", sender="builder-a")
        worker = {"name": "builder-a", "agent_status": "working",
                  "pane_id": "pane-2", "cwd": "/home/fixture/proj"}
        guard = self.make_guard()
        guard._scan_unconsumed_wake(
            [worker], self.now[0], all_agents=[self.agent(), worker])
        self.assertIn("r-worker-working", self.wake_text())

    def test_unmatched_receipt_log_rate_limited(self):
        """T332：无在册归属回执日志去重限频，不再每轮刷屏。"""
        self.receipt("r-unattr", to="")
        guard = self.make_guard()
        guard._scan_unconsumed_wake([], self.now[0], all_agents=[])
        guard._scan_unconsumed_wake([], self.now[0] + 60, all_agents=[])
        lines = [line for line in self.logs if "无在册归属" in line]
        self.assertEqual(1, len(lines), lines)
        self.assertIn("r-unattr", lines[0])
        guard._scan_unconsumed_wake([], self.now[0] + 1800, all_agents=[])
        lines = [line for line in self.logs if "无在册归属" in line]
        self.assertEqual(2, len(lines), lines)


class PreflightExpiredWakeTest(WakeSyncFixture):
    def test_expired_wake_body_not_exposed(self):
        old = datetime.fromtimestamp(
            self.now[0] - 3 * 3600, timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ")
        (self.crew / "guard.wake").write_text(
            f"generated_at: {old}\n旧叫醒正文 SHOULD-NOT-SHOW\n",
            encoding="utf-8")
        item = pf.check_wake(self.crew)
        self.assertFalse(item["ok"])
        self.assertIn("过期", item["value"])
        self.assertIn("generated_at", item["value"])
        self.assertNotIn("SHOULD-NOT-SHOW", item["detail"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
