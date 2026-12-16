#!/usr/bin/env python3
"""crew_wake_edge.py — T233 M2 首片：完成边沿（edge）通道引擎接线。

统一唤醒引擎恒接管：
- `wake-state.json` 为唯一事件/退避状态源；
- 本模块 ingest 新边沿、跑 `decide_wake`、恰好一次批量注入；
- 旧队列/内存投影已删除，事件唯一源为 store。
"""

from __future__ import annotations

import time
from pathlib import Path

from .wake_engine import (
    EdgeRef,
    PendingView,
    WakeConfig,
    WakeItem,
    WakeStore,
    decide_wake,  # noqa: E402
    state_key,
)

RETRY_MAX = 3
NOTIFY_INTERVAL = 1800
NOTIFY_MAX = 2
TERMINAL_PHASES = ("resolved", "superseded", "dismissed")


from ..core.wake_store import audit_event  # noqa: E402,F401


def _audit(crew_dir: Path, decision, event_id: str) -> None:
    record = decision.audit_record()
    record.update({"engine_owned": True, "event_id": event_id})
    audit_event(crew_dir, record)


def _item_key(guard, worker: str, seq) -> str:
    return state_key(guard.helm, f"edge:{worker}|{seq}")


def _summary(edge: dict) -> str:
    seq = edge.get("seq")
    return f"{edge.get('worker')}#{seq if seq is not None else '?'}"


def _message(edges: list[dict], forced: bool) -> str:
    detail = "、".join(_summary(edge) for edge in edges)
    suffix = "（强制补发）" if forced else ""
    return (f"guard 叫醒：完成边沿待核收（{len(edges)} 条）{suffix}：{detail}\n"
            "现状：worker 已完成离开 working，回执/产物待核收；"
            "该做什么：按回执摘要核收（`python3 scripts/crew-msg.py read <id>` 后标读；"
            "`python3 scripts/crew-ops.py task show <id>`）；无需翻源码或进度文件。")


def _rebuild_state(guard) -> dict:
    """状态仓损坏时重建为空；edge 事件唯一源为 wake-state.json。"""
    return {"version": 2, "items": {}, "meta": {}}


def _safe_projection(guard, fn, *args, **kwargs):
    """store 写入失败不阻断本轮，记审计与连续失败计数。"""
    try:
        result = fn(*args, **kwargs)
        guard._edge_store_streak = 0
        return result
    except Exception as exc:  # noqa: BLE001
        streak = int(getattr(guard, "_edge_store_streak", 0)) + 1
        guard._edge_store_streak = streak
        name = getattr(fn, "__name__", "store")
        guard.log(f"wake-store-error {name}: {type(exc).__name__} "
                  f"(streak={streak})")
        audit_event(guard.crew_dir, {
            "ts": time.time(), "kind": "wake-store-error", "channel": "edge",
            "error": type(exc).__name__, "operation": name,
            "streak": streak})
        return None


def _notify_due(edge: dict, now: float) -> bool:
    """升级通知限频：无 ack 每 30m 最多 2 次。"""
    count = int(edge.get("notifyCount") or 0)
    last = float(edge.get("notifiedAt") or 0)
    return count < NOTIFY_MAX and (not last or now - last >= NOTIFY_INTERVAL)


def _edge_from_item(raw: dict) -> dict:
    event_id = str(raw.get("event_id") or "")
    body = event_id[len("edge:"):] if event_id.startswith("edge:") else event_id
    worker, _, seq_text = body.rpartition("|")
    seq = int(seq_text) if seq_text.lstrip("-").isdigit() else None
    queued = float(raw.get("created_at") or 0)
    blocked_raw = raw.get("first_blocked_at")
    failure_raw = raw.get("first_failure_at")
    if "first_blocked_at" in raw:
        blocked = (float(blocked_raw)
                   if isinstance(blocked_raw, (int, float))
                   and not isinstance(blocked_raw, bool) and blocked_raw > 0
                   else None)
    else:
        blocked = queued
    if "first_failure_at" in raw:
        failure = (float(failure_raw)
                   if isinstance(failure_raw, (int, float))
                   and not isinstance(failure_raw, bool) and failure_raw > 0
                   else None)
    else:
        failure = queued
    return {"worker": worker, "seq": seq, "queuedAt": queued,
            "firstBlockedAt": blocked,
            "firstFailureAt": failure,
            "nextAt": float(raw.get("next_attempt_at") or 0),
            "attempts": int(raw.get("attempts") or 0),
            "notifyCount": int(raw.get("notify_count") or 0),
            "notifiedAt": float(raw.get("notified_at") or 0),
            "event_id": event_id}


def _unique_ingest_seq(guard, worker: str, seq, known: dict, now: float):
    """T278/RC1：新完成不得被同键旧 resolved 边沿吞掉；None 序号不许入仓。"""
    if not isinstance(seq, int) or isinstance(seq, bool):
        return None
    key = _item_key(guard, worker, seq)
    if key not in known:
        return seq
    if str(known[key].get("phase") or "") not in TERMINAL_PHASES:
        return None  # 同一完成仍在途：去重跳过
    base = max(int(getattr(guard, "_edge_seq_epoch", 0) or 0), int(now))
    while True:
        base += 1
        if _item_key(guard, worker, base) not in known:
            guard._edge_seq_epoch = base
            return base


def _ingest_edges(guard, facts: dict, now: float, store, state: dict) -> dict:
    """把新一轮完成边沿写入 wake-state（自 process 拆出）。"""
    known = state.get("items") or {}
    new_items = {}
    for worker, seq in ((facts or {}).get("finished_seqs") or {}).items():
        seq = _unique_ingest_seq(guard, str(worker), seq, known, now)
        if seq is None:
            continue
        key = _item_key(guard, str(worker), seq)
        queued = now
        new_items[key] = WakeItem(
            target=guard.helm, event_id=f"edge:{worker}|{seq}", scope="edge",
            phase="pending", created_at=queued, first_blocked_at=queued,
            first_failure_at=queued)
    if new_items:
        _safe_projection(guard, store.upsert_items, new_items)
        state = store.load()
    return state


def _due_edges(guard, state: dict, store, now: float) -> list:
    """收集到期边沿并落 consumed/superseded 终态（自 process 拆出）。

    T278：先查消费/关闭/跨通道（deferred 也在到期前即取消），再查 due；
    遗留活跃 `|None` 序号边沿标 superseded，不再补发 `#None`。
    """
    due: list[tuple[str, dict]] = []
    terminal: dict[str, dict] = {}
    for key, raw in (state.get("items") or {}).items():
        if str(raw.get("scope") or "") != "edge":
            continue
        if str(raw.get("phase") or "") in TERMINAL_PHASES:
            continue
        edge = _edge_from_item(raw)
        if edge.get("seq") is None:
            terminal[key] = {"phase": "superseded", "superseded_by": "no-seq",
                             "next_attempt_at": 0}
            continue
        if guard._edge_consumed_state(edge) is True:
            terminal[key] = {"phase": "resolved", "delivered_at": now,
                             "delivered_outcome": "consumed",
                             "next_attempt_at": 0}
            continue
        if float(edge.get("nextAt") or 0) > now:
            continue
        due.append((key, edge))
    if terminal:
        _safe_projection(guard, store.apply_patches, terminal, now=now)
    return due


def _edge_decisions(guard, due: list, now: float) -> list:
    """逐边沿调用统一决策引擎（自 process 拆出）。"""
    decisions: list[tuple[str, dict, object]] = []
    for key, edge in due:
        worker, seq = str(edge.get("worker") or ""), edge.get("seq")
        decision = decide_wake(
            guard.helm, "completion-edge", channel="edge",
            event_id=f"edge:{worker}|{seq}",
            pending=PendingView(
                attempts=int(edge.get("attempts") or 0),
                first_blocked_at=edge.get("firstBlockedAt"),
                first_failure_at=edge.get("firstFailureAt"),
                edges=(EdgeRef(key, f"{worker} 完成 #{seq}"),)),
            verdict=guard.wake_input_verdict, now=now,
            cfg=WakeConfig(max_attempts=RETRY_MAX))
        decisions.append((key, edge, decision))
        _audit(guard.crew_dir, decision, f"edge:{worker}|{seq}")
    return decisions


def _apply_inject(guard, decisions: list, store, *, now: float, agents: list,  # noqa: PLR0913
                  guard_cfg: dict) -> int:
    """注入一次并写 owner/完成记账（自 process 拆出）。"""
    inject = [(k, e, d) for k, e, d in decisions
              if d.action in ("inject", "force-inject")]
    if not inject:
        return 0
    # 全局冷却（guard.wakeCooldownMinutes）仍属传输限流：与主 wake 语义一致。
    cooldown = float(guard_cfg.get("wakeCooldownMinutes") or 0) * 60
    last_wake = getattr(guard, "last_wake_at", None)
    if (cooldown > 0 and last_wake is not None
            and now - last_wake < cooldown):
        guard.log("冷却中，跳过叫醒：完成边沿")
        # T278/RC2：冷却属传输限流——按冷却剩余排期（不套 pendingHeartbeat），
        # 清空阻塞/失败计时（0=无计时），避免 1h 后误判 force-after。
        next_at = float(last_wake) + cooldown
        patches = {}
        for key, edge, _decision in inject:
            edge["nextAt"] = next_at
            patches[key] = {
                "phase": "deferred",
                "first_blocked_at": 0,
                "first_failure_at": 0,
                "next_attempt_at": next_at}
        _safe_projection(guard, store.apply_patches, patches, now=now)
        return 0
    forced = any(d.action == "force-inject" for _k, _e, d in inject)
    outcome = guard._wake(_message([e for _k, e, _d in inject], forced),
                          agents, now)
    patches = {}
    if outcome == "prompt":
        # 真实注入写 owner，主 wake 同轮不再二次注入。
        first_edge = inject[0][1]
        guard.round_wake_owner = {
            "event_id": f"edge:{first_edge['worker']}|{first_edge['seq']}",
            "channel": "edge"}
        guard.last_wake_at = now
        for key, edge, _decision in inject:
            if isinstance(edge.get("seq"), int):
                guard.woken_completion[str(edge.get("worker"))] = {
                    "seq": edge["seq"], "at": now}
            patches[key] = {
                "phase": "resolved", "delivered_at": now,
                "delivered_outcome": "delivered", "next_attempt_at": 0}
        guard.log(f"wake-state resolved {len(inject)} edge(s) delivered")
    else:
        heartbeat = guard_cfg["pendingHeartbeatMinutes"] * 60
        for key, edge, _decision in inject:
            edge["nextAt"] = now + heartbeat
            patches[key] = {
                "phase": "deferred",
                "first_blocked_at": float(edge.get("queuedAt") or now),
                "next_attempt_at": edge["nextAt"]}
        if float(now) - float(inject[0][1].get("queuedAt") or now) >= 3600:
            guard._write_notification(
                _message([e for _k, e, _d in inject], forced=True),
                receipt_required=True)
    _safe_projection(guard, store.apply_patches, patches, now=now)
    return len(inject)


def _apply_retry(guard, decisions: list, store, *, now: float) -> None:
    """持久化 wait-retry 的 attempts/next_at（自 process 拆出）。"""
    retry_patches = {}
    for key, edge, decision in decisions:
        if decision.action != "wait-retry":
            continue
        patch = decision.item_patch or {}
        attempts = int(patch.get("attempts", edge.get("attempts") or 0))
        next_at = patch.get("next_attempt_at")
        failure = patch.get("first_failure_at")
        if not isinstance(failure, (int, float)):
            failure = edge.get("firstFailureAt")
        if failure is None:
            failure = edge.get("queuedAt") or now
        blocked = patch.get("first_blocked_at")
        if not isinstance(blocked, (int, float)):
            blocked = edge.get("firstBlockedAt")
        retry_patches[key] = {
            "attempts": attempts,
            "next_attempt_at": float(next_at)
            if isinstance(next_at, (int, float)) and next_at else 0,
            "first_failure_at": float(failure)}
        if isinstance(blocked, (int, float)):
            retry_patches[key]["first_blocked_at"] = float(blocked)
    _safe_projection(guard, store.apply_patches, retry_patches, now=now)


def _apply_escalate(guard, decisions: list, store, *, now: float) -> int:
    """边沿升级：wake-file + ack 通知（自 process 拆出）。"""
    escalated = [(k, e, d) for k, e, d in decisions if d.action == "escalate"]
    if not escalated:
        return 0
    notify_edges: list[dict] = []
    patches = {}
    for key, edge, decision in escalated:
        patch = decision.item_patch or {}
        attempts = int(patch.get("attempts", 3))
        next_at = patch.get("next_attempt_at")
        if isinstance(next_at, (int, float)) and next_at:
            edge["nextAt"] = float(next_at)
        if _notify_due(edge, now):
            edge["notifyCount"] = int(edge.get("notifyCount") or 0) + 1
            edge["notifiedAt"] = now
            notify_edges.append(edge)
        patches[key] = {
            "phase": "escalated", "attempts": attempts,
            "notify_count": int(edge.get("notifyCount") or 0),
            "notified_at": float(edge.get("notifiedAt") or 0),
            "next_attempt_at": float(edge.get("nextAt") or 0)}
    _safe_projection(guard, store.apply_patches, patches, now=now)
    guard.log(f"wake-state escalated {len(escalated)} edge(s)")
    if notify_edges:
        message = _message(notify_edges, forced=False)
        guard._write_wake_file(message)  # 断言 8：escalate = wake-file + ack
        guard._write_notification(message, receipt_required=True)
        guard._notify_logged("guard 叫醒兜底", message, "边沿升级")
    return len(escalated)


def _apply_inbox(guard, decisions: list) -> int:
    """边沿 inbox 通知（自 process 拆出）。"""
    inboxed = [(k, e, d) for k, e, d in decisions if d.action == "inbox"]
    if not inboxed:
        return 0
    message = _message([e for _k, e, _d in inboxed], forced=False)
    guard._write_notification(message)  # 收件方 inbox JSON
    guard._write_wake_file(message)
    guard._notify_logged("guard 叫醒", message, "边沿待核收")
    return len(inboxed)


def process(guard, facts: dict, now: float, agents: list, guard_cfg: dict) -> dict:
    """接管 edge：ingest → decide → 注入一次；状态唯一源 wake-state.json。"""
    if getattr(guard, "round_wake_owner", None):
        # T233 M3：本轮已真实注入，单决策源留待下一轮再处理边沿。
        return {"handled": True, "injected": 0}
    store = WakeStore(Path(guard.crew_dir) / "wake-state.json",
                      rebuild=lambda: _rebuild_state(guard))
    state = _ingest_edges(guard, facts, now, store, store.load())
    due = _due_edges(guard, state, store, now)

    decisions = _edge_decisions(guard, due, now)

    injected = _apply_inject(guard, decisions, store, now=now, agents=agents,
                             guard_cfg=guard_cfg)

    _apply_retry(guard, decisions, store, now=now)

    escalated = _apply_escalate(guard, decisions, store, now=now)
    inboxed = _apply_inbox(guard, decisions)
    return {"due": len(due), "injected": injected,
            "escalated": escalated, "inboxed": inboxed}
