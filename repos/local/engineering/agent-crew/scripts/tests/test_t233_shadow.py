#!/usr/bin/env python3
"""T233 S2/M1：全通道 shadow 采集、差异统计、lease probe（只审计，不接线）。

验收映射：
1. mode=off 零写入、零行为变化；
2. shadow 回放 §7.3 断言 1–5、8–9、13（真实 verdict 形状）；
3. wake-decisions.jsonl 字段齐全、无正文；注入计数 0；
4. lease probe delivered/not_delivered/unknown 三分支；
5. 差异按 reason_code 统计；round-trip 幂等。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cw = _load("crew_wake")
shadow = _load("crew_wake_shadow")
guard_shadow = _load("crew_wake_shadow_guard")
dispatch_shadow = _load("crew_wake_shadow_dispatch")
msg_shadow = _load("crew_wake_shadow_msg")

T0 = 1_700_000_000.0
REQUIRED_FIELDS = {
    "ts", "channel", "target", "event_id", "reason", "decision",
    "decision_source", "reason_code", "verdict", "degraded", "attempts",
    "age_s", "pane", "focused", "ctx", "web_client", "forced",
    "ack_required", "lease_epoch", "delivered_outcome", "notification_id",
}


def make_root(tmp: str, mode: str | None = "shadow") -> Path:
    root = Path(tmp)
    if mode is not None:
        planning = root / ".planning"
        planning.mkdir(parents=True, exist_ok=True)
        (planning / "orchestration.json").write_text(
            json.dumps({"wakeEngine": {"mode": mode},
                        "helm": {"agentName": "helm"}}), encoding="utf-8")
    return root


def read_records(root: Path) -> list[dict]:
    path = root / ".crew" / "wake-decisions.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text("utf-8").splitlines()
            if line.strip()]


class ShadowModeOffTest(unittest.TestCase):
    def test_off_is_default_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp, mode=None)
            self.assertEqual(shadow.shadow_mode(root), "off")
            record = shadow.record(
                root, root / ".crew", channel="guard-main", target="helm",
                reason="off", event_id="ev-off", verdict={"verdict": "empty"})
            self.assertIsNone(record)
            self.assertFalse((root / ".crew" / "wake-decisions.jsonl").exists())

    def test_off_skips_even_with_explicit_off_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp, mode="off")
            self.assertFalse(shadow.enabled(root))
            self.assertEqual(read_records(root), [])


class ShadowFiveChannelsTest(unittest.TestCase):
    def test_five_channels_append_audit_without_body(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            crew = root / ".crew"
            guard_shadow.main(
                root, crew, target="helm", reason="pending",
                agent_status="idle", verdict={"verdict": "empty"},
                approval_open=False, pending=cw.PendingView(), edges=(),
                legacy_action="inject")
            guard_shadow.unconsumed(
                root, crew, target="helm", receipt_id="r-1",
                receipt_status="done", agent_status="idle",
                verdict={"verdict": "content"})
            guard_shadow.edge(
                root, crew, target="helm", key="edge:w|1", worker="w", seq=1,
                attempts=0, verdict={"verdict": "empty"},
                legacy_action="inject")
            dispatch_shadow.notify(
                root, target="worker", notification_ref="notify-1",
                agent_status="idle", approval_open=False, focused=True,
                legacy_action="inject")
            msg_shadow.receipt(
                crew, target="worker", receipt_id="r-2",
                receipt_status="blocked", agent_status="idle", focused=False,
                legacy_action="inbox")

            records = read_records(root)
            self.assertEqual(len(records), 5)
            self.assertEqual({row["channel"] for row in records},
                             {"guard-main", "unconsumed", "edge",
                              "dispatch-notify", "crew-msg"})
            for row in records:
                self.assertTrue(REQUIRED_FIELDS <= set(row), row)
                self.assertTrue(row["shadow"])
                self.assertFalse({"message", "body", "screen", "text"}
                                 & set(row))
            text = (crew / "wake-decisions.jsonl").read_text("utf-8")
            self.assertNotIn("SECRET-SCREEN-TEXT", text)

    def test_shadow_does_not_call_subprocess_or_inject(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            with mock.patch("subprocess.run",
                            side_effect=AssertionError("no inject")), \
                    mock.patch("os.system",
                               side_effect=AssertionError("no inject")):
                record = shadow.record(
                    root, root / ".crew", channel="edge", target="helm",
                    reason="edge", event_id="edge:w|1",
                    verdict={"verdict": "empty"}, now=T0)
            self.assertIsNotNone(record)
            self.assertEqual(record["decision"], "inject")

    def test_adapter_sources_have_no_injection_import(self):
        for name in ("crew_wake_shadow.py", "crew_wake_shadow_guard.py",
                     "crew_wake_shadow_dispatch.py",
                     "crew_wake_shadow_msg.py"):
            text = (SCRIPTS / name).read_text("utf-8")
            self.assertNotIn("import herdr", text, name)
            self.assertNotIn("subprocess", text, name)


class ShadowReplayAssertionsTest(unittest.TestCase):
    def _decide(self, reason="x", **kwargs):
        target = kwargs.pop("target", "helm")
        kwargs.setdefault("channel", "guard-main")
        kwargs.setdefault("event_id", "ev")
        kwargs.setdefault("now", T0)
        return cw.decide_wake(target, reason, **kwargs)

    def test_assertions_1_to_5_8_9_13(self):
        pending = cw.PendingView(first_blocked_at=T0 - 7200,
                                 first_failure_at=T0 - 7200)
        self.assertEqual(self._decide(pending=pending,
                                      verdict={"verdict": "content"}).action,
                         "force-inject")  # 1
        edges = (cw.EdgeRef("edge:w|1", "w 完成 #1"),)
        forced = self._decide(pending=cw.PendingView(
            first_blocked_at=T0 - 7200, edges=edges),
            verdict={"verdict": "unknown"})
        self.assertTrue(forced.include_edges)  # 2
        self.assertEqual(self._decide(
            pending=cw.PendingView(phase="resolved", delivered_at=T0),
            verdict={"verdict": "empty"}).action, "wait-retry")  # 3
        escalated = self._decide(
            pending=cw.PendingView(attempts=2, first_failure_at=T0 - 10,
                                   first_blocked_at=T0 - 10),
            verdict={"verdict": "content"})
        self.assertEqual(escalated.action, "escalate")  # 4
        self.assertTrue(escalated.ack_required)
        approved = self._decide(approval_open=True,
                                verdict={"verdict": "empty"})
        self.assertEqual((approved.action, approved.ack_required),
                         ("inbox", True))  # 5

        t232 = self._decide(
            channel="edge",
            pending=cw.PendingView(attempts=2, first_failure_at=T0 - 10,
                                   first_blocked_at=T0 - 10, edges=edges),
            verdict={"verdict": "content"})
        self.assertEqual(t232.action, "escalate")  # 8
        self.assertTrue(t232.ack_required)
        self.assertTrue(t232.include_edges)
        self.assertEqual(self._decide(
            verdict={"verdict": "unknown"}, web_client=True).action,
            "recheck-clear")  # 9
        short = self._decide(
            verdict={"verdict": "unknown", "rechecked": True})
        self.assertEqual(short.action, "wait-retry")
        self.assertGreaterEqual(short.next_at - T0, 300)

        self.assertEqual(self._decide(
            pending=cw.PendingView(phase="superseded")).action,
            "wait-retry")  # 13
        self.assertEqual(self._decide(
            pending=cw.PendingView(phase="pending")).action, "inject")


class ShadowCompareTest(unittest.TestCase):
    def test_compare_groups_by_reason_code(self):
        records = [
            {"reason_code": "verdict-empty", "decision": "inject",
             "legacy_action": "inject"},
            {"reason_code": "verdict-content", "decision": "wait-retry",
             "legacy_action": "inject"},
            {"reason_code": "verdict-content", "decision": "wait-retry",
             "legacy_action": "wait-retry"},
            {"reason_code": "busy-inbox", "decision": "inbox"},
            {"kind": "wake-shadow-error"},
        ]
        stats = shadow.compare(records)
        self.assertEqual(stats["verdict-empty"]["agree"], 1)
        self.assertEqual(stats["verdict-content"]["mismatch"], 1)
        self.assertEqual(stats["verdict-content"]["pairs"],
                         {"inject->wait-retry": 1})
        self.assertEqual(stats["busy-inbox"]["uncompared"], 1)
        self.assertNotIn("unknown", stats)

    def test_round_trip_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            kwargs = dict(channel="guard-main", target="helm",
                          reason="round-trip", event_id="ev-rt",
                          verdict={"verdict": "content"}, now=T0)
            first = shadow.record(root, root / ".crew", **kwargs)
            second = shadow.record(root, root / ".crew", **kwargs)
            self.assertEqual(first, second)


class LeaseProbeTest(unittest.TestCase):
    def _store(self, tmp: str):
        return cw.WakeStore(Path(tmp) / "wake-state.json", clock=lambda: T0 + 200)

    def _seed(self, path: Path, key: str):
        cw.WakeStore(path, clock=lambda: T0).upsert_item(key, cw.WakeItem(
            target="helm", event_id=key, phase="retry", attempts=1,
            lease={"owner": "old", "expires_at": T0 + 10, "epoch": 1}))

    def test_probe_delivered_resolves(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wake-state.json"
            key = cw.state_key("helm", "p-delivered")
            self._seed(path, key)
            store = self._store(tmp)
            lease = store.acquire(key, "new", probe=lambda _k: "delivered")
            self.assertIsNone(lease)
            self.assertEqual(store.get_item(key).phase, "resolved")
            self.assertEqual(store.get_item(key).delivered_outcome,
                             "probe-delivered")

    def test_probe_not_delivered_grants_lease(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wake-state.json"
            key = cw.state_key("helm", "p-not")
            self._seed(path, key)
            store = self._store(tmp)
            lease = store.acquire(key, "new", probe=lambda _k: "not_delivered")
            self.assertIsNotNone(lease)
            self.assertEqual(lease.epoch, 2)
            self.assertEqual(store.get_item(key).lease["owner"], "new")

    def test_probe_unknown_marks_consumed_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wake-state.json"
            key = cw.state_key("helm", "p-unknown")
            self._seed(path, key)
            store = self._store(tmp)
            lease = store.acquire(key, "new", probe=lambda _k: "unknown")
            self.assertIsNone(lease)
            item = store.get_item(key)
            self.assertTrue(item.consumed_unknown)
            self.assertEqual(item.phase, "retry")
            self.assertIn("wake-lease-probe",
                          (Path(tmp) / "wake-decisions.jsonl").read_text("utf-8"))


if __name__ == "__main__":
    unittest.main()
