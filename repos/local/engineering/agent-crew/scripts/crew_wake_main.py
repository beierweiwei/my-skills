#!/usr/bin/env python3
"""crew_wake_main.py — T233 M2 最后一片：主 wake（guard-main）引擎接线。

统一唤醒引擎恒接管
`crew_guard._wake_or_skip` 的注入判定：
- episode 键 `sha16(sorted(receipt_ids + due_edge_keys + blocked + approval))`，
  与 content-fallback 共用同一公式与 receipt 存根；
- 同一 episode 先到先得；新 episode supersede 旧 pending/retry（§4.5）；
- 引擎单次注入或落 inbox；transport 仅在 guard 侧。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from crew_wake import ACTIVE_PHASES, PendingView, WakeConfig, WakeStore, \
    decide_wake, state_key  # noqa: E402
from crew_wake_content import _episode_facts, _episode_id, _receipt_id  # noqa: E402

TERMINAL = ("resolved", "superseded")
FORCE_AFTER = 3600.0


from crew_wake_store import audit_event  # noqa: E402,F401


def _runtime(agent: dict | None) -> str:
    return str((agent or {}).get("agent") or "")


def _clearable(verdict: dict) -> bool:
    import crew_prompt_adapters
    return crew_prompt_adapters.clearable(verdict)


def _record_failure(guard, reason: str, *, runtime: str = "",
                    force_escalate: bool = False) -> None:
    """真实清空/注入失败：强提醒 + 连续失败升级（不阻断本轮）。"""
    try:
        import crew_prompt_adapters
        crew_prompt_adapters.record_inject_failure(
            guard.crew_dir, guard.helm, runtime=runtime, reason=reason,
            force_escalate=force_escalate)
    except Exception:  # noqa: BLE001 - 记账失败不阻断叫醒
        pass


def _record_success(guard) -> None:
    try:
        import crew_prompt_adapters
        crew_prompt_adapters.record_inject_success(guard.crew_dir, guard.helm)
    except Exception:  # noqa: BLE001
        pass


def _audit(crew_path: Path, decision, event_id: str) -> None:
    record = decision.audit_record()
    record.update({"engine_owned": True, "event_id": event_id})
    audit_event(crew_path, record)


def audit_error(crew_path: str | Path, exc: Exception, now: float) -> None:
    audit_event(crew_path, {
        "ts": now, "kind": "wake-engine-error", "channel": "guard-main",
        "event_id": "episode:batch", "error": type(exc).__name__})


def _receipt_candidates(guard, now: float) -> list[dict]:
    try:
        registry = guard._dispatch_registry()
        unread = [receipt for receipt in guard._unread_inbox_receipts()
                  if str(receipt.get("kind") or "receipt") != "notification"]
        receipts, _keys = guard._helm_target_receipts(unread, registry)
        due = guard._helm_wake_due(
            receipts, now, guard._helm_wake_settings())
        return [receipt for _key, receipt, _age in due]
    except Exception:  # noqa: BLE001 - 采集失败按无回执
        return []


def _collect_receipts(guard, store: WakeStore, now: float) -> list[dict]:
    """采集剔除：已 delivered 存根/lease 被占的回执不进入 episode。"""
    kept = []
    for receipt in _receipt_candidates(guard, now):
        rid = _receipt_id(f"receipt|{receipt.get('receipt_id') or ''}")
        if not rid:
            continue
        event_id = f"receipt:{rid}"
        key = state_key(guard.helm, event_id)
        item = store.get_item(key)
        if item is not None and (item.phase in TERMINAL or item.delivered_at):
            guard._audit_agent_log("wake-receipt-skip", guard.helm,
                                   receipt_id=rid, reason="delivered-stub")
            continue
        lease = store.acquire(key, f"guard-main:{os.getpid()}",
                              target=guard.helm, event_id=event_id,
                              scope="receipt", now=now)
        if lease is None:
            guard._audit_agent_log("wake-receipt-skip", guard.helm,
                                   receipt_id=rid, reason="lease-held")
            continue
        kept.append({"receipt": receipt, "rid": rid, "event_id": event_id,
                     "store_key": key, "lease": lease})
    return kept


def _supersede(store: WakeStore, helm: str, new_key: str,
               now: float) -> dict:
    """§4.5：supersede 同目标旧 episode，返回需继承的最早计时。"""
    inherited = {"first_failure_at": None, "first_blocked_at": None}
    try:
        items = (store.load().get("items") or {})
    except Exception:  # noqa: BLE001
        return inherited
    for key, raw in items.items():
        if key == new_key or not isinstance(raw, dict):
            continue
        if (raw.get("target") == helm and raw.get("scope") == "episode"
                and raw.get("phase") in ACTIVE_PHASES):
            for name in ("first_failure_at", "first_blocked_at"):
                value = raw.get(name)
                if isinstance(value, (int, float)) and value > 0:
                    old = inherited[name]
                    inherited[name] = (value if old is None
                                       else min(old, value))
            store.apply_patch(key, {
                "phase": "superseded", "superseded_by": new_key,
                "next_attempt_at": 0}, now=now)
    return inherited


def _settle_receipts(store: WakeStore, kept: list[dict], outcome: str,
                     now: float) -> None:
    for item in kept:
        try:
            store.settle(item["store_key"], item["lease"], outcome,
                         channel="guard-main", now=now)
        except Exception:  # noqa: BLE001
            pass


def _write_stubs(store: WakeStore, kept: list[dict], episode_id: str,
                 now: float) -> None:
    for item in kept:
        try:
            store.apply_patch(item["store_key"], {
                "phase": "resolved", "delivered_at": now,
                "delivered_outcome": "episode",
                "source_event_id": episode_id, "next_attempt_at": 0},
                now=now)
        except Exception:  # noqa: BLE001
            pass


def _mark_unconsumed_done(guard, kept: list[dict], now: float) -> None:
    if not kept:
        return
    for item in kept:
        entry = guard.unconsumed_woken.setdefault(
            f"receipt|{item['rid']}", {})
        entry.update({"via": "helm-receipt", "pending": False, "done": True,
                      "at": now, "skipLogged": False, "deferReason": None})
    try:
        guard._persist_unconsumed()
    except Exception:  # noqa: BLE001
        pass


def _decide(guard, ep_id: str, status: str, approval: bool, view,
            verdict: dict, now: float):
    return decide_wake(
        guard.helm, "guard-main", channel="guard-main", event_id=ep_id,
        agent_status=status, approval_open=approval, pending=view,
        verdict=verdict, now=now,
        cfg=WakeConfig(helm_targets=(guard.helm,)))


def _supersede_active(store: WakeStore, helm: str, reason: str,
                      new_key: str, now: float) -> int:
    """同 reason 的新主动唤醒 event 置旧 active 项 superseded（批量一次落盘）。"""
    patches = {}
    try:
        items = (store.load().get("items") or {})
    except Exception:  # noqa: BLE001
        return 0
    for key, raw in items.items():
        if key == new_key or not isinstance(raw, dict):
            continue
        if (raw.get("target") == helm and raw.get("scope") == "active"
                and raw.get("last_reason") == reason
                and raw.get("phase") in ACTIVE_PHASES):
            patches[key] = {"phase": "superseded", "superseded_by": new_key,
                            "next_attempt_at": 0}
    if patches:
        try:
            store.apply_patches(patches, now=now)
        except Exception:  # noqa: BLE001
            return 0
        audit_event(Path(store.path).parent, {
            "ts": now, "kind": "wake-active-supersede",
            "channel": "guard-main", "reason": reason,
            "new_event_id": new_key, "count": len(patches)})
    return len(patches)


def _recheck_clear(guard, verdict: dict, helm_agent, *, event_id: str,
                   reason: str, status: str, approval: bool, view,
                   now: float):
    """P0：recheck-clear 时清空一次并直接重判（clear_ok 交引擎），不二次采样。"""
    can_clear = _clearable(verdict)
    cleared = False
    if can_clear:
        cleared, _meta = guard._clear_input_attempts(
            guard._agent_pane(helm_agent))
    verdict = {**verdict, "rechecked": True, "clear_ok": bool(cleared)}
    if can_clear and not cleared:
        _record_failure(guard, "clear-failed", runtime=_runtime(helm_agent))
    decision = decide_wake(
        guard.helm, reason, channel="guard-main", event_id=event_id,
        agent_status=status, approval_open=approval, pending=view,
        verdict=verdict, now=now, cfg=WakeConfig(helm_targets=(guard.helm,)))
    return decision, verdict


def process_active(guard, *, event_id: str, reason: str, message: str,
                   agents: list[dict], now: float, state: dict) -> dict:
    """4 处主动唤醒统一入口：owner 去重 → acquire → decide → 单次注入。

    返回 {action, outcome, injected}；仅真实注入（prompt/force-prompt）写
    `guard.round_wake_owner`，inbox/escalate/wait 不写。
    """
    owner = getattr(guard, "round_wake_owner", None)
    if owner:
        audit_event(Path(guard.crew_dir), {
            "ts": now, "kind": "wake-decision", "channel": "guard-main",
            "engine_owned": True, "event_id": event_id,
            "action": "wait-retry", "reason_code": "owner-held"})
        return {"action": "wait-retry", "outcome": "wake-file",
                "injected": 0}
    store = WakeStore(Path(guard.crew_dir) / "wake-state.json")
    key = state_key(guard.helm, event_id)
    _supersede_active(store, guard.helm, reason, key, now)
    lease = store.acquire(key, f"guard-main:{os.getpid()}",
                          target=guard.helm, event_id=event_id,
                          scope="active", now=now)
    if lease is None:
        return {"action": "wait-retry", "outcome": "wake-file",
                "injected": 0}
    helm_agent = guard._find_agent(agents, guard.helm)
    status = str((helm_agent or {}).get("agent_status") or "")
    approval = bool(guard._helm_has_pending_ask(helm_agent, now))
    verdict = (guard.wake_input_verdict
               if guard.wake_input_verdict is not None
               else guard._input_verdict(guard.helm))
    view = store.pending_view(key) or PendingView(phase="pending")
    decision = decide_wake(
        guard.helm, reason, channel="guard-main", event_id=event_id,
        agent_status=status, approval_open=approval, pending=view,
        verdict=verdict, now=now,
        cfg=WakeConfig(helm_targets=(guard.helm,)))
    _audit(guard.crew_dir, decision, event_id)
    if decision.action == "recheck-clear":
        decision, verdict = _recheck_clear(
            guard, verdict, helm_agent, event_id=event_id, reason=reason,
            status=status, approval=approval, view=view, now=now)
        _audit(guard.crew_dir, decision, event_id)
    store.apply_patch(key, decision.item_patch, now=now)
    if decision.action in ("inject", "force-inject"):
        ok = bool(guard._prompt_wake(message, verdict))
        if ok:
            _record_success(guard)
            state["injected"] = True
            outcome = ("force-prompt" if decision.action == "force-inject"
                       else "prompt")
            store.settle(key, lease, "delivered",
                         channel="guard-main", now=now)
            store.apply_patch(key, {"delivered_outcome": outcome}, now=now)
            guard.round_wake_owner = {"event_id": event_id,
                                      "channel": "guard-main"}
            return {"action": decision.action, "outcome": outcome,
                    "injected": 1, "owner": event_id}
        _record_failure(guard, "inject-failed", runtime=_runtime(helm_agent))
        store.settle(key, lease, "unknown", channel="guard-main", now=now)
        guard._write_wake_file(message)
        return {"action": decision.action, "outcome": "wake-file",
                "injected": 0}
    store.settle(key, lease, "not_delivered", channel="guard-main", now=now)
    guard._write_wake_file(message)
    if decision.action in ("inbox", "escalate"):
        if decision.action == "escalate":
            _record_failure(guard, "engine-escalate",
                            runtime=_runtime(helm_agent),
                            force_escalate=True)
        guard._write_notification(
            message, receipt_required=bool(decision.ack_required))
        try:
            guard._notify_logged("guard 主动唤醒", message,
                                 "active-inbox")
        except Exception:  # noqa: BLE001
            pass
    return {"action": decision.action, "outcome": "wake-file", "injected": 0}


def process(guard, *, ctx: dict, agents: list[dict], message: str,
            reason: str, now: float, state: dict) -> str:
    """主 wake 单次决策；返回 transport outcome（prompt/wake-file）。"""
    if getattr(guard, "round_wake_owner", None):
        audit_event(Path(guard.crew_dir), {
            "ts": now, "kind": "wake-decision", "channel": "guard-main",
            "engine_owned": True, "event_id": "episode:owner-held",
            "action": "wait-retry", "reason_code": "owner-held"})
        # P2-1：owner 已占本轮注入，主 wake 事件落 wake-file 载体。
        guard._write_wake_file(message)
        return "wake-file"
    store = WakeStore(Path(guard.crew_dir) / "wake-state.json")
    helm_agent = guard._find_agent(agents, guard.helm)
    status = str((helm_agent or {}).get("agent_status") or "")
    approval = bool(guard._helm_has_pending_ask(helm_agent, now))
    kept = _collect_receipts(guard, store, now)
    receipt_keys = {f"receipt|{item['rid']}" for item in kept}
    edges, blocked, approval_keys = _episode_facts(ctx, approval)
    ep_id = _episode_id(receipt_keys, reason, edges, blocked, approval_keys)
    ep_key = state_key(guard.helm, ep_id)
    inherited = _supersede(store, guard.helm, ep_key, now)
    lease = store.acquire(ep_key, f"guard-main:{os.getpid()}",
                          target=guard.helm, event_id=ep_id,
                          scope="episode", now=now)
    if lease is None:
        _settle_receipts(store, kept, "not_delivered", now)
        return "wake-file"
    if any(value for value in inherited.values()):
        store.apply_patch(ep_key, {
            name: value for name, value in inherited.items() if value},
            now=now)
    verdict = (guard.wake_input_verdict
               if guard.wake_input_verdict is not None
               else guard._input_verdict(guard.helm))
    view = store.pending_view(ep_key) or PendingView(phase="pending")
    decision = _decide(guard, ep_id, status, approval, view, verdict, now)
    _audit(guard.crew_dir, decision, ep_id)
    if decision.action == "recheck-clear":
        decision, verdict = _recheck_clear(
            guard, verdict, helm_agent, event_id=ep_id, reason="guard-main",
            status=status, approval=approval, view=view, now=now)
        _audit(guard.crew_dir, decision, ep_id)
    store.apply_patch(ep_key, decision.item_patch, now=now)
    if decision.action in ("inject", "force-inject"):
        ok = bool(guard._prompt_wake(message, verdict))
        if ok:
            _record_success(guard)
            state["injected"] = True
            store.settle(ep_key, lease, "delivered",
                         channel="guard-main", now=now)
            _write_stubs(store, kept, ep_id, now)
            _mark_unconsumed_done(guard, kept, now)
            return "prompt"
        _record_failure(guard, "inject-failed", runtime=_runtime(helm_agent))
        store.settle(ep_key, lease, "unknown",
                     channel="guard-main", now=now)
        _settle_receipts(store, kept, "not_delivered", now)
        guard._write_wake_file(message)
        return "wake-file"
    store.settle(ep_key, lease, "not_delivered",
                 channel="guard-main", now=now)
    _settle_receipts(store, kept, "not_delivered", now)
    guard._write_wake_file(message)
    if decision.action in ("inbox", "escalate"):
        if decision.action == "escalate":
            _record_failure(guard, "engine-escalate",
                            runtime=_runtime(helm_agent),
                            force_escalate=True)
        guard._write_notification(
            message, receipt_required=bool(decision.ack_required))
        try:
            guard._notify_logged("guard 主 wake", message, "main-inbox")
        except Exception:  # noqa: BLE001
            pass
    return "wake-file"
