#!/usr/bin/env python3
"""crew_wake_unconsumed.py — T233 M2 第七片：未消费回执（unconsumed）引擎接线。

统一唤醒引擎恒接管
`crew_guard._wake_helm_unconsumed` 的注入判定：
- 事件键 `receipt:<receipt_id>`，与 crew-msg 同键；采集阶段剔除已 delivered 存根；
- 多回执合并为一次注入；不可注入落 inbox/wake-file；
- `unconsumed_woken` 为引擎交付记账；`wake-state.json` 为决策状态。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from crew_wake import PendingView, WakeConfig, WakeItem, WakeStore, \
    decide_wake, state_key  # noqa: E402

TERMINAL = ("resolved", "superseded")
_SEVERITY = {"inject": 0, "force-inject": 0, "wait-retry": 1,
             "inbox": 2, "escalate": 3}


from crew_wake_store import audit_event  # noqa: E402,F401


def _clearable(verdict: dict) -> bool:
    import crew_prompt_adapters
    return crew_prompt_adapters.clearable(verdict)


def _record_failure(guard, reason: str, *, force_escalate: bool = False) -> None:
    try:
        import crew_prompt_adapters
        crew_prompt_adapters.record_inject_failure(
            guard.crew_dir, guard.helm, reason=reason,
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
        "ts": now, "kind": "wake-engine-error", "channel": "unconsumed",
        "event_id": "receipt:batch", "error": type(exc).__name__})


def _receipt_id(receipt: dict) -> str:
    return str(receipt.get("receipt_id") or "")


def _rebuild(crew_path: Path) -> dict:
    """状态仓损坏时从回执 inbox 重建（真源）；delivery=herdr 视为已投递。"""
    items = {}
    inbox = crew_path / "inbox"
    try:
        files = sorted(inbox.glob("*.json"))
    except OSError:
        files = []
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        rid = str(data.get("receipt_id") or path.stem)
        target = str(data.get("to") or "")
        if not target:
            continue
        event_id = f"receipt:{rid}"
        delivered = str(data.get("delivery") or "") == "herdr"
        items[state_key(target, event_id)] = WakeItem(
            target=target, event_id=event_id, scope="receipt",
            phase="resolved" if delivered else "pending",
            delivered_at=1.0 if delivered else 0.0,
            delivered_outcome="rebuilt" if delivered else "").to_dict()
    return {"version": 2, "items": items, "meta": {}}


def _decide_all(guard, kept: list[dict], *, status: str, approval: bool,
                verdict: dict, now: float, store: WakeStore) -> list:
    config = WakeConfig(helm_targets=(guard.helm,))
    decisions = []
    for item in kept:
        view = store.pending_view(item["store_key"]) or PendingView(
            phase="pending")
        decision = decide_wake(
            guard.helm, "unconsumed-receipt", channel="unconsumed",
            event_id=item["event_id"], agent_status=status,
            receipt_status=str(item["receipt"].get("status") or "") or None,
            approval_open=approval, pending=view, verdict=verdict, now=now,
            cfg=config)
        _audit(guard.crew_dir, decision, item["event_id"])
        decisions.append(decision)
    return decisions


def _apply(store: WakeStore, kept: list[dict], decisions: list,
           now: float) -> None:
    patches = {item["store_key"]: (decision.item_patch or {})
               for item, decision in zip(kept, decisions)}
    try:
        store.apply_patches(patches, now=now)
    except Exception:  # noqa: BLE001 - 投影失败按 at-least-once
        pass


def _settle(store: WakeStore, kept: list[dict], outcome: str,
            now: float) -> None:
    for item in kept:
        try:
            store.settle(item["store_key"], item["lease"], outcome,
                         channel="unconsumed", now=now)
        except Exception:  # noqa: BLE001
            pass


def _mark(guard, kept: list[dict], *, done: bool, reason: str,
          now: float) -> None:
    for item in kept:
        receipt = item["receipt"]
        entry = guard.unconsumed_woken.setdefault(item["key"], {})
        if done:
            entry.update({"via": "helm-receipt", "pending": False,
                          "done": True, "at": now, "skipLogged": False,
                          "deferReason": None})
            guard._audit_agent_log(
                "wake-receipt", guard.helm,
                receipt_id=receipt.get("receipt_id"), count=len(kept),
                ageMinutes=(int(item["age"] // 60)
                            if item.get("age") is not None else None),
                outcome="prompt")
        else:
            entry.update({"via": "helm-receipt", "pending": True,
                          "deferReason": reason})
            entry.pop("done", None)
            entry.pop("at", None)
    try:
        guard._persist_unconsumed()
    except Exception:  # noqa: BLE001
        pass


def _skip(guard, receipt: dict, reason: str, now: float) -> None:
    try:
        guard._audit_agent_log(
            "wake-receipt-skip", guard.helm,
            receipt_id=receipt.get("receipt_id"), reason=reason)
    except Exception:  # noqa: BLE001
        pass


def _defer_reason(action: str, decision, status: str,
                  approval: bool) -> str:
    if approval:
        return "目标有未闭合审批"
    if status in ("working", "blocked", "awaiting_approval"):
        return f"helm-{status}"
    if action == "escalate":
        return "escalate"
    code = decision.reason_code if decision is not None else "wait"
    if code == "verdict-content":
        return "目标输入区有可信草稿"
    return f"输入区不可信（{code}）"


def _collect_due(guard, *, helm_receipts: list[dict], now: float, store):
    """采集到期未消费回执并逐个 acquire（自 process 拆出）。"""
    due = guard._helm_wake_due(
        helm_receipts, now, guard._helm_wake_settings())
    kept: list[dict] = []
    for key, receipt, age in due:
        rid = _receipt_id(receipt)
        if not rid:
            continue
        event_id = f"receipt:{rid}"
        store_key = state_key(guard.helm, event_id)
        item = store.get_item(store_key)
        if item is not None and (item.phase in TERMINAL
                                 or item.delivered_at):
            _skip(guard, receipt, "delivered-stub", now)
            continue
        lease = store.acquire(store_key, f"unconsumed:{os.getpid()}",
                              target=guard.helm, event_id=event_id,
                              scope="receipt", now=now)
        if lease is None:
            _skip(guard, receipt, "lease-held", now)
            continue
        state_item = store.get_item(store_key)
        next_at = float(getattr(state_item, "next_attempt_at", 0) or 0)
        first_blocked = float(getattr(state_item, "first_blocked_at", 0) or 0)
        if (next_at > now
                and not (first_blocked and now - first_blocked >= 3600)):
            store.settle(store_key, lease, "not_delivered",
                         channel="unconsumed", now=now)
            _skip(guard, receipt, "backoff-window", now)
            continue
        kept.append({"key": key, "receipt": receipt, "age": age,
                     "event_id": event_id, "store_key": store_key,
                     "lease": lease})
    return due, kept


def _deliver(guard, *, state: dict, kept: list[dict], decisions: list,
             store, now: float, agents: list[dict], status: str,
             approval: bool) -> dict:
    """按最严格动作批量投递/inbox（自 process 拆出）。"""
    # P2-1：批量取最严格动作（escalate > inbox > wait > inject），避免首条覆盖。
    rep = max(decisions, key=lambda d: _SEVERITY.get(d.action, 1))
    action = rep.action
    message = guard._helm_wake_message([item["receipt"] for item in kept])
    _apply(store, kept, decisions, now)
    if action in ("inject", "force-inject"):
        outcome = guard._wake(message, agents, now)
        if outcome == "prompt":
            _record_success(guard)
            state["injected"] = True
            # P1-2：真实注入写 owner，主 wake 同轮不再二次注入。
            guard.round_wake_owner = {
                "event_id": "unconsumed-batch", "channel": "unconsumed"}
            guard.last_wake_at = now
            # T205：注入后仍保留 guard.wake 未读摘要（真源仍是 inbox），
            # 标读后由 _sync_helm_wake_file 删除。
            guard._write_wake_file(message)
            _settle(store, kept, "delivered", now)
            _mark(guard, kept, done=True, reason="", now=now)
            return {"handled": True, "injected": 1,
                    "receipts": len(kept)}
        _record_failure(guard, "inject-failed")
        _settle(store, kept, "not_delivered", now)
        _mark(guard, kept, done=False, reason="safety-gate", now=now)
        return {"handled": True, "injected": 0}
    _settle(store, kept, "not_delivered", now)
    reason = _defer_reason(action, rep, status, approval)
    _mark(guard, kept, done=False, reason=reason, now=now)
    # P2-3：延后审计/横幅并入 defer 节流，同一状态 10 分钟只记一次，避免刷屏。
    allowed = True
    try:
        allowed = guard._defer_log_allowed(f"receipt-batch|{reason}", now)
    except Exception:  # noqa: BLE001
        pass
    if allowed:
        try:
            guard._audit_agent_log(
                "wake-receipt-defer", guard.helm,
                receipt_ids=", ".join(_receipt_id(item["receipt"])
                                      for item in kept),
                count=len(kept), reason=reason, outcome="deferred")
        except Exception:  # noqa: BLE001
            pass
        if action in ("inbox", "escalate"):
            if action == "escalate":
                _record_failure(guard, "engine-escalate",
                                force_escalate=True)
            guard._write_wake_file(message)
            guard._write_notification(
                message, receipt_required=bool(rep.ack_required))
            try:
                guard._notify_logged("guard 未消费回执", message,
                                     "unconsumed-inbox")
            except Exception:  # noqa: BLE001
                pass
    return {"handled": True, "injected": 0, "action": action}


def process(guard, *, helm_receipts: list[dict], agents: list[dict],
            now: float, state: dict) -> dict:
    """采集剔除 → 逐回执 acquire/decide → 批量注入一次或 inbox。"""
    if getattr(guard, "round_wake_owner", None):
        return {"handled": True, "injected": 0, "action": "wait-retry"}
    crew_path = Path(guard.crew_dir)
    store = WakeStore(crew_path / "wake-state.json",
                      rebuild=lambda: _rebuild(crew_path))
    due, kept = _collect_due(guard, helm_receipts=helm_receipts, now=now,
                             store=store)
    if not kept:
        return {"handled": True, "injected": 0, "skipped": len(due)}

    helm_agent = guard._find_agent(agents, guard.helm)
    status = str((helm_agent or {}).get("agent_status") or "")
    approval = bool(guard._helm_has_pending_ask(helm_agent, now))
    verdict = (guard.wake_input_verdict
               if guard.wake_input_verdict is not None
               else guard._input_verdict(guard.helm))
    decisions = _decide_all(guard, kept, status=status, approval=approval,
                            verdict=verdict, now=now, store=store)
    if any(decision.action == "recheck-clear" for decision in decisions):
        can_clear = _clearable(verdict)
        cleared = False
        if can_clear:
            cleared, _meta = guard._clear_input_attempts(
                guard._agent_pane(helm_agent))
        # P0：清空一次后直接注入；不再二次采样（clear_ok 交引擎判定）。
        verdict = {**verdict, "rechecked": True, "clear_ok": bool(cleared)}
        if can_clear and not cleared:
            _record_failure(guard, "clear-failed")
        decisions = _decide_all(
            guard, kept, status=status, approval=approval, verdict=verdict,
            now=now, store=store)

    return _deliver(guard, state=state, kept=kept, decisions=decisions,
                    store=store, now=now, agents=agents, status=status,
                    approval=approval)
