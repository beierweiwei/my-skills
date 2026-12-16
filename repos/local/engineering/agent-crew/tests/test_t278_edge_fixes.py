#!/usr/bin/env python3
"""T278/FB-160：guard 完成边沿四缺陷根因修复回归（RC1–RC4 + 潜在漏叫）。

5 组回归：
1. RC1 完成序号/身份：herdr working 无 completion_seq → done 轮取真实 seq；
   缺失/复用生成单调 epoch；消息不再 `#None`；同工位二次完成 event_id 不同且
   T86 抑制可生效（既有 test_t86_wake_compact 同步补确认轮）。
2. RC2 冷却跳过：按冷却剩余排期而非 60m 心跳；清空 first_blocked_at/first_failure_at
   使 1h 后不误判 force-after；到期首次投递为普通 inject；已关闭/已消费 deferred
   到期前即取消不补发。
3. RC3 单轮抖动：working→idle 一轮→working 不产生完成边沿；真实完成需连续
   2 轮非 working 后正常叫醒。
4. RC4 消费判定：游标陈旧时纳入回执送达（delivery herdr）/agent-log close/
   跨通道已唤醒（wake-state receipt delivered / unconsumed_woken）不重复叫。
5. 潜在漏叫：旧 resolved 键（含历史 `|None`）不吞同工位后续完成；遗留
   `edge:*|None` 活跃项标 superseded 不再注入。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_2221_stuck_detect import GuardHarness  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
T0 = 1_700_000_000.0


def _load(name: str, filename: str) -> object:
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cw = _load("crew_wake_t278", "crew_wake.py")
edge = _load("crew_wake_edge_t278", "crew_wake_edge.py")

CFG = {"pendingHeartbeatMinutes": 60, "wakeCooldownMinutes": 10}


def _root(tmp: str) -> Path:
    root = Path(tmp)
    (root / ".planning").mkdir(parents=True, exist_ok=True)
    (root / ".planning" / "orchestration.json").write_text(
        json.dumps({"helm": {"agentName": "helm"}}), encoding="utf-8")
    return root


class EdgeFakeGuard:
    def __init__(self, root: Path):
        self.root = root
        self.crew_dir = root / ".crew" / "runtime"
        self.crew_dir.mkdir(parents=True, exist_ok=True)
        self.helm = "helm"
        self.wake_input_verdict = None
        self.logs: list[str] = []
        self.injections: list[str] = []
        self.woken_completion: dict = {}
        self.wake_files: list[str] = []
        self.notifications: list[tuple] = []
        self.last_wake_at = None
        self.consumed = False

    def _edge_consumed_state(self, _edge):
        return self.consumed

    def _wake(self, message, _agents, _now):
        self.injections.append(message)
        return "prompt"

    def _write_wake_file(self, message):
        self.wake_files.append(message)

    def _notify_logged(self, *_args):
        return True

    def _write_notification(self, message, *, receipt_required=False):
        self.notifications.append((message, receipt_required))
        return "written", "notify-test"

    def log(self, message):
        self.logs.append(message)


def _store(fake: EdgeFakeGuard) -> "cw.WakeStore":
    return cw.WakeStore(fake.crew_dir / "wake-state.json")


def _seed(fake: EdgeFakeGuard, worker: str, seq, *, phase: str = "pending",
          queued: float = T0, next_at: float = 0) -> str:
    event_id = f"edge:{worker}|{seq}"
    key = cw.state_key("helm", event_id)
    _store(fake).upsert_item(key, cw.WakeItem(
        target="helm", event_id=event_id, scope="edge", phase=phase,
        created_at=queued, first_blocked_at=queued,
        first_failure_at=queued, next_attempt_at=next_at))
    return key


def _item(fake: EdgeFakeGuard, worker: str, seq):
    return _store(fake).get_item(
        cw.state_key("helm", f"edge:{worker}|{seq}"))


def _audit_rows(fake: EdgeFakeGuard) -> list[dict]:
    path = fake.crew_dir / "wake-decisions.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text("utf-8").splitlines()
            if line.strip()]


class Rc1IdentityTest(unittest.TestCase):
    def test_seq_missing_fallback_epoch_and_no_none_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = EdgeFakeGuard(_root(tmp))
            result = edge.process(fake, {"finished_seqs": {"w1": None}},
                                  T0, [], CFG)
            # None 序号不入仓（不再写 edge:w1|None）
            self.assertEqual(0, result["injected"])
            self.assertFalse(any("None" in with_s for with_s in fake.injections))

    def test_resolved_old_key_does_not_swallow_new_completion(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = EdgeFakeGuard(_root(tmp))
            old_key = _seed(fake, "w1", 7, phase="resolved")
            result = edge.process(fake, {"finished_seqs": {"w1": 7}},
                                  T0, [], CFG)
            self.assertEqual(1, result["injected"])
            self.assertEqual(1, len(fake.injections))
            self.assertNotIn("#None", fake.injections[0])
            old = _store(fake).get_item(old_key)
            self.assertEqual("resolved", old.phase)
            event_ids = [row.get("event_id") for row in _audit_rows(fake)
                         if row.get("engine_owned")]
            self.assertTrue(event_ids)
            self.assertNotEqual("edge:w1|7", event_ids[-1])
            self.assertNotIn("None", str(event_ids[-1]))

    def test_legacy_none_edge_superseded_not_injected(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = EdgeFakeGuard(_root(tmp))
            key = _seed(fake, "w1", None)
            result = edge.process(fake, {}, T0, [], CFG)
            self.assertEqual(0, result["injected"])
            self.assertEqual([], fake.injections)
            self.assertEqual("superseded", _store(fake).get_item(key).phase)


class Rc1GuardIdentityTest(GuardHarness):
    def test_missing_completion_seq_generates_epoch_not_none(self):
        self.write_fixture(pending=False)
        self.agents = [{"name": "worker-a", "agent_status": "working"}]
        guard = self.make_guard()
        guard.run_once()
        self.agents = [{"name": "worker-a", "agent_status": "done"}]
        self.now[0] += 120
        guard.run_once()  # 确认第 1 轮
        self.assertEqual([], self.prompt_calls)
        self.now[0] += 120
        guard.run_once()  # 确认第 2 轮 → 兜底 epoch 序号
        self.assertEqual(1, len(self.prompt_calls))
        msg = self.prompt_calls[0][1]
        self.assertNotIn("#None", msg)
        self.assertTrue(any(token in msg for token in ("worker-a#1700",)),
                        msg)
        rows = [row for row in _audit_rows(guard)
                if row.get("engine_owned") and row.get("channel") == "edge"]
        event_id = rows[-1]["event_id"]
        self.assertNotIn("None", str(event_id))
        self.assertRegex(str(event_id), r"^edge:worker-a\|\d+$")

        # 二次完成（仍无 completion_seq）必须生成不同 event_id 并叫醒
        self.now[0] += 1200
        self.agents = [{"name": "worker-a", "agent_status": "working"}]
        guard.run_once()
        self.agents = [{"name": "worker-a", "agent_status": "done"}]
        guard.run_once()
        self.now[0] += 120
        guard.run_once()
        self.assertEqual(2, len(self.prompt_calls))
        event_ids = [row.get("event_id") for row in _audit_rows(guard)
                     if row.get("engine_owned")
                     and row.get("channel") == "edge"]
        self.assertEqual(len(event_ids), len(set(event_ids)), event_ids)


class Rc2CooldownTest(unittest.TestCase):
    def test_cooldown_defers_by_remaining_cooldown_not_heartbeat(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = EdgeFakeGuard(_root(tmp))
            fake.last_wake_at = T0 - 599  # 冷却 10m 中，仅剩 1s（最坏计时）
            edge.process(fake, {"finished_seqs": {"w1": 23727}},
                         T0, [], CFG)
            self.assertEqual([], fake.injections)
            item = _item(fake, "w1", 23727)
            self.assertEqual("deferred", item.phase)
            self.assertEqual(T0 - 599 + 600, item.next_attempt_at)
            self.assertNotEqual(T0 + 3600, item.next_attempt_at)
            self.assertEqual(0, item.first_blocked_at)
            self.assertEqual(0, item.first_failure_at)
            # 1h+（跳过中间轮、冷却早已到期）后首次投递仍是普通 inject，不误 force
            fake.wake_input_verdict = {"verdict": "empty"}
            edge.process(fake, {}, T0 + 3720, [], CFG)
            self.assertEqual(1, len(fake.injections))
            self.assertNotIn("强制补发", fake.injections[0])
            rows = [row for row in _audit_rows(fake) if row.get("engine_owned")]
            self.assertEqual("inject", rows[-1]["decision"])
            self.assertFalse(rows[-1]["forced"])

    def test_cooldown_deferred_consumed_cancelled_before_due(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = EdgeFakeGuard(_root(tmp))
            fake.last_wake_at = T0 - 60
            edge.process(fake, {"finished_seqs": {"w1": 23727}}, T0, [], CFG)
            fake.consumed = True
            fake.wake_input_verdict = {"verdict": "empty"}
            edge.process(fake, {}, T0 + 120, [], CFG)  # 到期前也已取消
            self.assertEqual([], fake.injections)
            self.assertEqual("resolved", _item(fake, "w1", 23727).phase)
            edge.process(fake, {}, T0 + 3720, [], CFG)
            self.assertEqual([], fake.injections)


class Rc3FlapTest(GuardHarness):
    def _guard(self):
        self.write_fixture(pending=False)
        return self, self.make_guard()

    def test_status_flap_working_idle_working_no_edge(self):
        h, guard = self._guard()
        h.agents = [{"name": "worker-a", "agent_status": "working"}]
        guard.run_once()
        h.agents = [{"name": "worker-a", "agent_status": "idle"}]
        self.assertFalse(guard.run_once()["woke"])
        h.agents = [{"name": "worker-a", "agent_status": "working"}]
        self.assertFalse(guard.run_once()["woke"])
        h.agents = [{"name": "worker-a", "agent_status": "idle"}]
        self.assertFalse(guard.run_once()["woke"])
        self.assertEqual([], h.prompt_calls, "working↔非working 抖动不得提前叫醒")

    def test_real_completion_after_two_nonworking_rounds_wakes(self):
        h, guard = self._guard()
        h.agents = [{"name": "worker-a", "agent_status": "working"}]
        guard.run_once()
        h.agents = [{"name": "worker-a", "agent_status": "done",
                     "completion_seq": 23727}]
        h.now[0] += 120
        guard.run_once()  # 确认第 1 轮
        self.assertEqual([], h.prompt_calls)
        h.now[0] += 120
        guard.run_once()  # 确认第 2 轮 → 真实完成叫醒
        self.assertEqual(1, len(h.prompt_calls))
        self.assertIn("worker-a#23727", h.prompt_calls[0][1])
        self.assertNotIn("#None", h.prompt_calls[0][1])

    def test_second_completion_rearmed_gets_new_event_id_even_same_seq(self):
        h, guard = self._guard()
        h.agents = [{"name": "worker-a", "agent_status": "working"}]
        guard.run_once()
        h.agents = [{"name": "worker-a", "agent_status": "done",
                     "completion_seq": 23727}]
        guard.run_once()
        h.now[0] += 120
        guard.run_once()
        self.assertEqual(1, len(h.prompt_calls))
        first_msg = h.prompt_calls[0][1]
        h.now[0] += 1200  # 过冷却
        h.agents = [{"name": "worker-a", "agent_status": "working"}]
        guard.run_once()  # 重新开工 → 重臂
        h.agents = [{"name": "worker-a", "agent_status": "done",
                     "completion_seq": 23727}]  # herdr seq 复用也须新身份
        guard.run_once()
        h.now[0] += 120
        guard.run_once()
        self.assertEqual(2, len(h.prompt_calls), "二次完成不得被旧 resolved 键吞")
        second_msg = h.prompt_calls[1][1]
        self.assertNotEqual(first_msg.splitlines()[0],
                            second_msg.splitlines()[0])
        rows = [row for row in _audit_rows(guard)
                if row.get("engine_owned") and row.get("channel") == "edge"]
        event_ids = {row.get("event_id") for row in rows}
        self.assertEqual(2, len(event_ids))
        self.assertFalse(any("None" in str(eid) for eid in event_ids))


class Rc4ConsumedTest(GuardHarness):
    def _guard_with_due_edge(self, *, start_ago: float = 600):
        h = self
        h.write_fixture(pending=False)
        h.crew.mkdir(parents=True, exist_ok=True)
        h.agents = [{"name": "helm-1", "agent_status": "idle",
                     "agent": "qoder"}]
        guard = h.make_guard()
        h.now[0] = 1_700_000_000.0
        import datetime
        iso = datetime.datetime.fromtimestamp(
            h.now[0] - start_ago, datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        _append_log(h.crew, {"ts": iso, "action": "start",
                             "agent": "worker-a", "result": "ok"})
        _seed_edge(h.crew, guard.helm, "worker-a", 23727)
        return h, guard

    def test_close_consumes_edge_even_with_stale_cursor(self):
        h, guard = self._guard_with_due_edge()
        import datetime
        close_iso = datetime.datetime.fromtimestamp(
            h.now[0] - 60, datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        _append_log(h.crew, {"ts": close_iso, "action": "close",
                             "agent": "worker-a", "result": "ok",
                             "reason": "receipt consumed; disposition=关"})
        guard.run_once()
        self.assertEqual([], h.prompt_calls, "工位已关闭不得再叫醒")
        item = _edge_item(h.crew, guard.helm, "worker-a", 23727)
        self.assertEqual("resolved", item["phase"])
        self.assertEqual("consumed", item["delivered_outcome"])

    def test_receipt_direct_delivered_consumes_edge(self):
        h, guard = self._guard_with_due_edge()
        _write_receipt(h.crew, "r-1", "worker-a", ts=h.now[0] - 30,
                       delivery="herdr")
        guard.run_once()
        self.assertEqual([], h.prompt_calls)
        self.assertEqual("resolved", _edge_item(h.crew, guard.helm, "worker-a", 23727)["phase"])

    def test_cross_channel_receipt_wake_consumes_edge(self):
        h, guard = self._guard_with_due_edge()
        _write_receipt(h.crew, "r-2", "worker-a", ts=h.now[0] - 30)
        _mark_receipt_woken(h.crew, guard.helm, "r-2", h.now[0] - 20)
        guard.run_once()
        self.assertEqual([], h.prompt_calls)
        self.assertEqual("resolved", _edge_item(h.crew, guard.helm, "worker-a", 23727)["phase"])

    def test_unconsumed_edge_still_wakes_with_stale_cursor(self):
        h, guard = self._guard_with_due_edge()
        guard.run_once()
        self.assertEqual(1, len(h.prompt_calls), "未消费仍应提醒核收")
        self.assertIn("worker-a#23727", h.prompt_calls[0][1])


def _append_log(crew_dir: Path, row: dict) -> None:
    crew_dir.mkdir(parents=True, exist_ok=True)
    with (crew_dir / "agent-log.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _seed_edge(crew_dir: Path, helm: str, worker: str, seq: int) -> None:
    store = cw.WakeStore(crew_dir / "wake-state.json")
    event_id = f"edge:{worker}|{seq}"
    store.upsert_item(cw.state_key(helm, event_id), cw.WakeItem(
        target="helm", event_id=event_id, scope="edge", phase="pending",
        created_at=1_700_000_000.0 - 30,
        first_blocked_at=1_700_000_000.0 - 30,
        first_failure_at=1_700_000_000.0 - 30))


def _edge_item(crew_dir: Path, helm: str, worker: str, seq: int) -> dict:
    store = cw.WakeStore(crew_dir / "wake-state.json")
    raw = store.get_item(cw.state_key(helm, f"edge:{worker}|{seq}"))
    return raw.to_dict() if raw is not None else {}


def _write_receipt(crew_dir: Path, rid: str, worker: str, *, ts: float,
                   delivery: str | None = None) -> None:
    import datetime
    iso = datetime.datetime.fromtimestamp(ts, datetime.UTC).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    data = {"receipt_id": rid, "from": worker, "to": "helm-1",
            "status": "done", "task": "T-1", "ts": iso, "kind": "work"}
    if delivery is not None:
        data["delivery"] = delivery
    inbox = crew_dir / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / f"{rid}.json").write_text(json.dumps(data, ensure_ascii=False),
                                       encoding="utf-8")


def _mark_receipt_woken(crew_dir: Path, helm: str, rid: str,
                        now: float) -> None:
    store = cw.WakeStore(crew_dir / "wake-state.json")
    event_id = f"receipt:{rid}"
    key = cw.state_key(helm, event_id)
    store.upsert_item(key, cw.WakeItem(
        target=helm, event_id=event_id, scope="receipt", phase="resolved",
        delivered_at=now, delivered_outcome="delivered"))


if __name__ == "__main__":
    unittest.main()
