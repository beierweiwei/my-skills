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
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from crew_wake import EdgeRef, PendingView, WakeConfig, WakeItem, WakeStore, \
    decide_wake, state_key  # noqa: E402

RETRY_MAX = 3
NOTIFY_INTERVAL = 1800
NOTIFY_MAX = 2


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


def audit_event(crew_dir: Path, record: dict) -> None:
    """追加引擎审计（无正文）；失败静默。"""
    path = Path(crew_dir) / "wake-decisions.jsonl"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
    except OSError:
        pass


def _audit(crew_dir: Path, decision, event_id: str) -> None:
    record = decision.audit_record()
    record.update({"engine_owned": True, "event_id": event_id,
                   "legacy_action": None})
    audit_event(crew_dir, record)


def _item_key(guard, worker: str, seq) -> str:
    return state_key(guard.helm, f"edge:{worker}|{seq}")


def _summary(edge: dict) -> str:
    return f"{edge.get('worker')}#{edge.get('seq')}"


def _message(edges: list[dict], forced: bool) -> str:
    detail = "、".join(_summary(edge) for edge in edges)
    suffix = "（强制补发）" if forced else ""
    return f"guard 叫醒：完成边沿待核收（{len(edges)} 条）{suffix}：{detail}"


def _rebuild_state(guard) -> dict:
    """状态仓损坏时从 `wake_queue` 重建，保留 attempts/升级计时。"""
    items = {}
    for edge in guard.pending_edges.values():
        worker = str(edge.get("worker") or "")
        seq = edge.get("seq")
        queued = float(edge.get("queuedAt") or 0)
        items[_item_key(guard, worker, seq)] = WakeItem(
            target=guard.helm, event_id=f"edge:{worker}|{seq}", scope="edge",
            phase="retry", created_at=queued, first_blocked_at=queued,
            first_failure_at=queued, attempts=int(edge.get("attempts") or 0),
            notify_count=int(edge.get("notifyCount") or 0),
            notified_at=float(edge.get("notifiedAt") or 0),
            next_attempt_at=float(edge.get("nextAt") or 0)).to_dict()
    return {"version": 2, "items": items, "meta": {}}


def _safe_projection(guard, fn, *args, **kwargs):
    """双写/状态写入失败不阻断旧队列持久化，记审计与连续失败计数。"""
    try:
        result = fn(*args, **kwargs)
        guard._edge_dualwrite_streak = 0
        return result
    except Exception as exc:  # noqa: BLE001
        streak = int(getattr(guard, "_edge_dualwrite_streak", 0)) + 1
        guard._edge_dualwrite_streak = streak
        name = getattr(fn, "__name__", "projection")
        guard.log(f"wake-dualwrite-error {name}: {type(exc).__name__} "
                  f"(streak={streak})")
        audit_event(guard.crew_dir, {
            "ts": time.time(),
            "kind": "wake-dualwrite-error", "channel": "edge",
            "error": type(exc).__name__, "operation": name,
            "streak": streak})
        if streak >= 3:
            guard.log(f"wake-dualwrite-error 连续 {streak} 次，"
                      "以旧队列/内存为准继续")
        return None


def _notify_due(edge: dict, now: float) -> bool:
    """升级通知限频：无 ack 每 30m 最多 2 次。"""
    count = int(edge.get("notifyCount") or 0)
    last = float(edge.get("notifiedAt") or 0)
    return count < NOTIFY_MAX and (not last or now - last >= NOTIFY_INTERVAL)


def process(guard, facts: dict, now: float, agents: list, guard_cfg: dict) -> dict:
    """接管 edge：ingest → decide → 注入一次 → 双写投影。异常由调用方隔离。"""
    if getattr(guard, "round_wake_owner", None):
        # T233 M3：本轮已真实注入，单决策源留待下一轮再处理边沿。
        return {"handled": True, "injected": 0}
    store = WakeStore(Path(guard.crew_dir) / "wake-state.json",
                      rebuild=lambda: _rebuild_state(guard))
    _safe_projection(guard, store.load)  # 触发损坏恢复/从 wake_queue 重建
    changed = False
    new_items = {}
    for worker, seq in ((facts or {}).get("finished_seqs") or {}).items():
        key = guard._edge_key(str(worker), seq)
        if key in guard.pending_edges:
            continue
        guard.pending_edges[key] = {
            "worker": str(worker), "seq": seq, "queuedAt": now,
            "nextAt": now, "attempts": 0}
        new_items[_item_key(guard, str(worker), seq)] = WakeItem(
            target=guard.helm, event_id=f"edge:{worker}|{seq}", scope="edge",
            phase="pending", created_at=now, first_blocked_at=now,
            first_failure_at=now)
        changed = True
    _safe_projection(guard, store.upsert_items, new_items)

    due: list[tuple[str, dict]] = []
    drop_keys: list[str] = []
    for key, edge in list(guard.pending_edges.items()):
        if float(edge.get("nextAt") or 0) > now:
            continue
        if guard._edge_consumed_state(edge) is True:
            guard.pending_edges.pop(key, None)
            drop_keys.append(key)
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
        patches = {}
        if outcome == "prompt":
            for key, edge, decision in inject:
                guard.pending_edges.pop(key, None)
                patches[_item_key(guard, edge["worker"], edge["seq"])] = {
                    "phase": "resolved", "delivered_at": now,
                    "delivered_outcome": "delivered", "next_attempt_at": 0}
                guard.log(f"wake-dualwrite-sync drop {key} delivered")
            changed = True
        else:
            heartbeat = guard_cfg["pendingHeartbeatMinutes"] * 60
            for key, edge, decision in inject:
                edge["nextAt"] = now + heartbeat
                patches[_item_key(guard, edge["worker"], edge["seq"])] = {
                    "phase": "deferred",
                    "first_blocked_at": float(edge.get("queuedAt") or now),
                    "next_attempt_at": edge["nextAt"]}
                guard.log(f"wake-dualwrite-sync upsert {key} "
                          f"attempts={edge.get('attempts')} "
                          f"nextAt={edge['nextAt']}")
            if float(now) - float(inject[0][1].get("queuedAt") or now) >= 3600:
                guard._write_notification(
                    _message([e for _k, e, _d in inject], forced=True),
                    receipt_required=True)
            changed = True
        _safe_projection(guard, store.apply_patches, patches, now=now)

    retry_patches = {}
    for key, edge, decision in decisions:
        if decision.action != "wait-retry":
            continue
        patch = decision.item_patch or {}
        edge["attempts"] = int(patch.get("attempts", edge.get("attempts") or 0))
        next_at = patch.get("next_attempt_at")
        if isinstance(next_at, (int, float)) and next_at:
            edge["nextAt"] = float(next_at)
        retry_patches[_item_key(guard, edge["worker"], edge["seq"])] = {
            "attempts": edge["attempts"],
            "next_attempt_at": edge.get("nextAt") or 0,
            "first_failure_at": float(edge.get("queuedAt") or now)}
        guard.log(f"wake-dualwrite-sync upsert {key} "
                  f"attempts={edge['attempts']} nextAt={edge.get('nextAt')}")
        changed = True
    _safe_projection(guard, store.apply_patches, retry_patches, now=now)

    escalated = [(k, e, d) for k, e, d in decisions if d.action == "escalate"]
    if escalated:
        notify_edges: list[dict] = []
        patches = {}
        for key, edge, decision in escalated:
            patch = decision.item_patch or {}
            edge["attempts"] = int(patch.get("attempts", 3))
            if isinstance(patch.get("next_attempt_at"), (int, float)):
                edge["nextAt"] = float(patch["next_attempt_at"])
            if _notify_due(edge, now):
                edge["notifyCount"] = int(edge.get("notifyCount") or 0) + 1
                edge["notifiedAt"] = now
                notify_edges.append(edge)
            patches[_item_key(guard, edge["worker"], edge["seq"])] = {
                "phase": "escalated", "attempts": edge["attempts"],
                "notify_count": int(edge.get("notifyCount") or 0),
                "notified_at": float(edge.get("notifiedAt") or 0),
                "next_attempt_at": edge.get("nextAt") or 0}
            guard.log(f"wake-dualwrite-sync upsert {key} escalated "
                      f"attempts={edge['attempts']}")
        _safe_projection(guard, store.apply_patches, patches, now=now)
        if notify_edges:
            message = _message(notify_edges, forced=False)
            guard._write_wake_file(message)  # 断言 8：escalate = wake-file + ack
            guard._write_notification(message, receipt_required=True)
            guard._notify_logged("guard 叫醒兜底", message, "边沿升级")
        changed = True

    inboxed = [(k, e, d) for k, e, d in decisions if d.action == "inbox"]
    if inboxed:
        message = _message([e for _k, e, _d in inboxed], forced=False)
        guard._write_notification(message)  # 收件方 inbox JSON
        guard._write_wake_file(message)
        guard._notify_logged("guard 叫醒", message, "边沿待核收")
    if drop_keys:
        changed = True
    if changed:
        guard._persist_pending_edges()
    return {"due": len(due), "injected": len(inject),
            "escalated": len(escalated), "inboxed": len(inboxed)}
