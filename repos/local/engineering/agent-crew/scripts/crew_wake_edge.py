#!/usr/bin/env python3
"""crew_wake_edge.py — T233 M2 首片：完成边沿（edge）通道引擎接线。

仅在 `wakeEngine.mode=on` 且 `channels` 含 `edge` 时接管：
- 旧 `_queue_edges_pre_wake/_finish_pending_edges/_drop_pending_keys` 由 guard 门控短路；
- 本模块 ingest 新边沿、跑 `decide_wake`、恰好一次批量注入；
- `wake_queue` 由双写维护：delivered/superseded 删除，未完成项 attempts/nextAt 单向投影；
- 每次状态变更记 `wake-dualwrite-sync`。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from crew_wake import EdgeRef, PendingView, WakeConfig, WakeItem, WakeStore, \
    decide_wake, state_key  # noqa: E402

RETRY_MAX = 3


def owns(root: str | Path) -> bool:
    """M2 所有权：mode=on 且 channels 含 edge；读失败按不接管。"""
    try:
        data = json.loads((Path(root) / ".planning" / "orchestration.json")
                          .read_text(encoding="utf-8"))
        engine = data.get("wakeEngine") or {}
        channels = engine.get("channels") or []
        return (str(engine.get("mode") or "off").lower() == "on"
                and "edge" in channels)
    except (OSError, ValueError, AttributeError, TypeError):
        return False


def _audit(crew_dir: Path, decision, event_id: str) -> None:
    record = decision.audit_record()
    record.update({"engine_owned": True, "event_id": event_id,
                   "legacy_action": None})
    path = Path(crew_dir) / "wake-decisions.jsonl"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
    except OSError:
        pass


def _item_key(guard, worker: str, seq) -> str:
    return state_key(guard.helm, f"edge:{worker}|{seq}")


def _summary(edge: dict) -> str:
    return f"{edge.get('worker')}#{edge.get('seq')}"


def _message(edges: list[dict], forced: bool) -> str:
    detail = "、".join(_summary(edge) for edge in edges)
    suffix = "（强制补发）" if forced else ""
    return f"guard 叫醒：完成边沿待核收（{len(edges)} 条）{suffix}：{detail}"


def process(guard, facts: dict, now: float, agents: list, guard_cfg: dict) -> dict:
    """接管 edge：ingest → decide → 注入一次 → 双写投影。异常由调用方隔离。"""
    store = WakeStore(Path(guard.crew_dir) / "wake-state.json")
    changed = False
    finished = (facts or {}).get("finished_seqs") or {}
    for worker, seq in finished.items():
        key = guard._edge_key(str(worker), seq)
        if key in guard.pending_edges:
            continue
        guard.pending_edges[key] = {
            "worker": str(worker), "seq": seq, "queuedAt": now,
            "nextAt": now, "attempts": 0}
        store.upsert_item(_item_key(guard, str(worker), seq), WakeItem(
            target=guard.helm, event_id=f"edge:{worker}|{seq}", scope="edge",
            phase="pending", created_at=now, first_blocked_at=now,
            first_failure_at=now))
        changed = True
    due: list[tuple[str, dict]] = []
    for key, edge in list(guard.pending_edges.items()):
        if float(edge.get("nextAt") or 0) > now:
            continue
        if guard._edge_consumed_state(edge) is True:
            guard.pending_edges.pop(key, None)
            changed = True
            guard.log(f"wake-dualwrite-sync drop {key} delivered(consumed)")
            continue
        due.append((key, edge))
    decisions: list[tuple[str, dict, object]] = []
    for key, edge in due:
        worker, seq = str(edge.get("worker") or ""), edge.get("seq")
        queued = float(edge.get("queuedAt") or now)
        decision = decide_wake(
            guard.helm, "completion-edge", channel="edge",
            event_id=f"edge:{worker}|{seq}",
            pending=PendingView(
                attempts=int(edge.get("attempts") or 0),
                first_blocked_at=queued, first_failure_at=queued,
                edges=(EdgeRef(key, f"{worker} 完成 #{seq}"),)),
            verdict=guard.wake_input_verdict, now=now,
            cfg=WakeConfig(max_attempts=RETRY_MAX))
        decisions.append((key, edge, decision))
        _audit(guard.crew_dir, decision, f"edge:{worker}|{seq}")

    inject = [(k, e, d) for k, e, d in decisions
              if d.action in ("inject", "force-inject")]
    if inject:
        forced = any(d.action == "force-inject" for _k, _e, d in inject)
        outcome = guard._wake(_message([e for _k, e, _d in inject], forced),
                              agents, now)
        if outcome == "prompt":
            for key, edge, decision in inject:
                guard.pending_edges.pop(key, None)
                store.apply_patch(_item_key(guard, edge["worker"], edge["seq"]),
                                  {"phase": "resolved", "delivered_at": now,
                                   "delivered_outcome": "delivered",
                                   "next_attempt_at": 0}, now=now)
                guard.log(f"wake-dualwrite-sync drop {key} delivered")
            changed = True
        else:
            heartbeat = guard_cfg["pendingHeartbeatMinutes"] * 60
            for key, edge, decision in inject:
                edge["nextAt"] = now + heartbeat
                store.apply_patch(_item_key(guard, edge["worker"], edge["seq"]), {
                    "phase": "deferred", "first_blocked_at":
                    float(edge.get("queuedAt") or now),
                    "next_attempt_at": edge["nextAt"]}, now=now)
                guard.log(f"wake-dualwrite-sync upsert {key} "
                          f"attempts={edge.get('attempts')} "
                          f"nextAt={edge['nextAt']}")
            if float(now) - float(inject[0][1].get("queuedAt") or now) >= 3600:
                guard._write_notification(
                    _message([e for _k, e, _d in inject], forced=True),
                    receipt_required=True)
            changed = True

    for key, edge, decision in decisions:
        if decision.action in ("inject", "force-inject"):
            continue
        if decision.action != "wait-retry":
            continue
        patch = decision.item_patch or {}
        edge["attempts"] = int(patch.get("attempts", edge.get("attempts") or 0))
        next_at = patch.get("next_attempt_at")
        if isinstance(next_at, (int, float)) and next_at:
            edge["nextAt"] = float(next_at)
        store.apply_patch(_item_key(guard, edge["worker"], edge["seq"]),
                          {"attempts": edge["attempts"],
                           "next_attempt_at": edge.get("nextAt") or 0,
                           "first_failure_at": float(edge.get("queuedAt") or now)},
                          now=now)
        guard.log(f"wake-dualwrite-sync upsert {key} "
                  f"attempts={edge['attempts']} nextAt={edge.get('nextAt')}")
        changed = True

    escalated = [(k, e, d) for k, e, d in decisions
                 if d.action == "escalate"]
    if escalated:
        guard._write_notification(
            _message([e for _k, e, _d in escalated], forced=False),
            receipt_required=True)
        guard._notify_logged("guard 叫醒兜底", _message(
            [e for _k, e, _d in escalated], forced=False), "边沿升级")
        for key, edge, decision in escalated:
            patch = decision.item_patch or {}
            edge["attempts"] = int(patch.get("attempts", 3))
            if isinstance(patch.get("next_attempt_at"), (int, float)):
                edge["nextAt"] = float(patch["next_attempt_at"])
            store.apply_patch(_item_key(guard, edge["worker"], edge["seq"]),
                              {"phase": "escalated",
                               "attempts": edge["attempts"],
                               "next_attempt_at": edge.get("nextAt") or 0},
                              now=now)
            guard.log(f"wake-dualwrite-sync upsert {key} escalated "
                      f"attempts={edge['attempts']}")
        changed = True

    inboxed = [(k, e, d) for k, e, d in decisions if d.action == "inbox"]
    if inboxed:
        message = _message([e for _k, e, _d in inboxed], forced=False)
        guard._write_wake_file(message)
        guard._notify_logged("guard 叫醒", message, "边沿待核收")
    if changed:
        guard._persist_pending_edges()
    return {"due": len(due), "injected": len(inject),
            "escalated": len(escalated), "inboxed": len(inboxed)}
