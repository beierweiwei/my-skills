#!/usr/bin/env python3
"""crew_wake_content.py — T233 M2 第四片：content-fallback 通道引擎接线。

统一唤醒引擎恒接管：
- content → wait（保护草稿）；empty → inject；unknown/degraded → 清空复核/短退避；
- 清空/复核失败累计 clear_failures/attempts，达阈值 escalate（wake-file + ack）；
- approval/busy → inbox；
- episode 键按 §2.2 公式聚合 receipt/edge/blocked/approval 事实；
- 成功交付同步旧采集状态（unconsumed_woken done + 持久化 + 删 guard.wake），
  episode 交付后为所含 receipt 写 delivered 存根。
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from crew_wake import PendingView, WakeConfig, decide_wake, state_key  # noqa: E402
from crew_wake_store import WakeStore  # noqa: E402

DEFAULT_FORCE_AFTER = 3600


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


def _sha16(text: str) -> str:
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()[:16]


def _episode_id(receipt_keys: set[str], reason: str,
                *fact_groups: set[str]) -> str:
    """§2.2：sha16(sorted(unread_receipt_ids + due_edge_keys + blocked + approval))。"""
    keys = {_receipt_id(key) for key in receipt_keys}
    for group in fact_groups:
        keys.update(group or ())
    material = "|".join(sorted(keys)) or str(reason or "")
    return "episode:" + _sha16(material)


def _episode_facts(ctx: dict, approval: bool) -> tuple[set[str], set[str],
                                                      set[str]]:
    """当轮事实键：到期边沿 / blocked worker（带 repeat epoch）/ 审批（排序后进 episode 键）。"""
    facts = ctx.get("edge_facts") or {}
    edges = {f"edge:{worker}|{seq}"
             for worker, seq in (facts.get("finished_seqs") or {}).items()
             if seq is not None}
    for item in ctx.get("due_edges") or []:
        key = None
        if isinstance(item, (tuple, list)) and item:
            key = item[0]
        elif isinstance(item, dict):
            key = item.get("key")
        if key:
            edges.add(str(key))
    epochs = ctx.get("blocked_wake_epochs") or {}
    blocked = set()
    for agent in ctx.get("blocked") or []:
        name = str(agent.get("name") or agent.get("pane_id")
                   or agent.get("pane") or "").strip()
        if not name:
            continue
        epoch = epochs.get(name)
        suffix = f"@{epoch}" if epoch not in (None, "") else ""
        blocked.add(f"blocked:{name}{suffix}")
    approval_keys = {"approval:helm"} if approval else set()
    return edges, blocked, approval_keys


def _receipt_id(key: str) -> str:
    text = str(key or "")
    return text.split("|", 1)[1] if text.startswith("receipt|") else text


def _num(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


def _view(state: dict) -> PendingView:
    first_blocked = _num(state.get("first_blocked_at"))
    return PendingView(
        phase=str(state.get("phase") or "pending"),
        attempts=int(state.get("attempts") or 0),
        clear_failures=int(state.get("clear_failures") or 0),
        first_blocked_at=first_blocked,
        first_failure_at=_num(state.get("first_failure_at")) or first_blocked,
        escalated_at=_num(state.get("escalated_at")))


def _backoff_active(state: dict, guard_cfg: dict, now: float) -> bool:
    """短退避窗内不再采样/清空；1h 强制注入优先于退避。"""
    next_at = _num(state.get("next_at")) or _num(
        state.get("degraded_backoff_until"))
    if next_at is None or now >= next_at:
        return False
    first_blocked = _num(state.get("first_blocked_at"))
    force_after = float(guard_cfg.get("forceInjectAfterSeconds")
                        or DEFAULT_FORCE_AFTER)
    return not (first_blocked is not None
                and now - first_blocked >= force_after)


def _audit(crew_dir: Path, decision, event_id: str) -> None:
    record = decision.audit_record()
    record.update({"engine_owned": True,
                   "channel": "guard-content-fallback",
                   "event_id": event_id})
    try:
        path = Path(crew_dir) / "wake-decisions.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
    except OSError:
        pass


def _deliver_stubs(guard, receipt_keys: set[str], event_id: str,
                   now: float) -> None:
    """episode 交付后为所含 receipt 写 delivered 存根（§2.2.1）。"""
    if not receipt_keys:
        return
    try:
        store = WakeStore(Path(guard.crew_dir) / "wake-state.json")
        for key in receipt_keys:
            rid = _receipt_id(key)
            if not rid:
                continue
            store.apply_patch(state_key(guard.helm, f"receipt:{rid}"), {
                "phase": "resolved", "delivered_at": now,
                "delivered_outcome": "episode", "source_event_id": event_id,
                "next_attempt_at": 0}, now=now)
    except Exception:  # noqa: BLE001 - 存根失败不影响本次投递
        pass


def _save_wait(guard, state: dict, verdict: dict, decision,
               now: float, pane: str) -> dict:
    """持久化等待/升级状态：attempts/clear_failures/next_at/首失败（P1-2）。"""
    patch = decision.item_patch or {}
    state = dict(state or {})
    next_at = patch.get("next_attempt_at")
    state.update({
        "helm": guard.helm, "pane_id": pane,
        "phase": patch.get("phase") or state.get("phase") or "retry",
        "first_blocked_at": (patch.get("first_blocked_at")
                             or state.get("first_blocked_at") or now),
        "first_failure_at": (patch.get("first_failure_at")
                             or state.get("first_failure_at")),
        "last_at": now, "last_verdict": verdict.get("verdict"),
        "last_reason": verdict.get("reason"),
        "attempts": int(patch.get("attempts", state.get("attempts") or 0)),
        "clear_failures": int(patch.get(
            "clear_failures", state.get("clear_failures") or 0)),
        "next_at": next_at,
        "degraded_backoff_until": next_at,
        "escalated_at": (patch.get("escalated_at")
                         or state.get("escalated_at")),
        "retry_pending": False})
    guard._save_content_state(state)
    return state


def _decide(guard, status: str, approval: bool, view: PendingView,
            verdict: dict, now: float, event_id: str):
    return decide_wake(
        guard.helm, "content-fallback", channel="guard-content-fallback",
        event_id=event_id, agent_status=status, approval_open=approval,
        pending=view, verdict=verdict, now=now,
        cfg=WakeConfig(helm_targets=(guard.helm,)))


def _audit_dry_run(guard, reason: str) -> None:
    """dry-run：只审计，不清屏/不采样/不注入（T226 安全语义）。"""
    try:
        guard._audit_agent_log(
            "content-fallback-dry-run", guard.helm,
            reason=str(reason or ""), event_id="content-episode")
    except Exception:  # noqa: BLE001 - 审计失败不改变短路
        pass


def _dry_run_gate(guard, helm_agent, reason: str, now: float):
    """dry-run 短路：只审计接管；未开启审批未闭合返回 None 交还主 wake。

    T226 安全语义：仅在 content fallback 实际适用时短路本轮。T233 M3b-8：
    审批未闭合时不接管——交还主 wake 处理 approval inbox/ack（与旧
    `_content_fallback_step` 在 `_helm_has_pending_ask` 时 return False 一致）。
    """
    if not getattr(guard, "content_fallback_dry_run", False):
        return None
    if guard._helm_has_pending_ask(helm_agent, now):
        return {"handled": False}
    _audit_dry_run(guard, reason)
    return {"handled": True, "injected": 0}


def _run_recheck(guard, *, state: dict, message: str, decision, verdict: dict,
                 view: PendingView, pane: str | None, event_id: str,
                 now: float, status: str, approval: bool):
    """清空复核（自 process 拆出）：返回 (decision, verdict, early_result)。

    early_result 非 None 表示本轮已处置完；None 表示继续后续投递分支。
    """
    if getattr(guard, "content_fallback_dry_run", False):
        # 防御（调整后不可达）：process 仅在 applicable 时短路 dry-run，
        # 任何进入本函数的路径 dry_run 均为 False；保留作纵深防御。
        return decision, verdict, {"handled": True, "injected": 0}
    if decision.action != "recheck-clear":
        return decision, verdict, None

    def failed_round(current: dict) -> dict:
        failed = dict(current)
        failed["rechecked"] = True
        next_decision = _decide(guard, status, approval, view, failed, now,
                                event_id)
        _audit(guard.crew_dir, next_decision, event_id)
        return next_decision, failed

    def early_for(next_decision, failed: dict) -> dict:
        if next_decision.action == "escalate":
            return _escalate(guard, message, next_decision, state, failed,
                             pane, event_id, now)
        _save_wait(guard, state, failed, next_decision, now, pane)
        return {"handled": True, "action": next_decision.action,
                "injected": 0}

    can_clear = _clearable(verdict)
    cleared = False
    if can_clear:
        cleared, _meta = guard._clear_input_attempts(pane)
    if not cleared:
        # P1-2：清空失败按复核失败累计（attempts/clear_failures/短退避）。
        if can_clear:
            _record_failure(guard, "clear-failed")
        verdict = {**verdict, "rechecked": True, "clear_ok": False}
        failed_decision, failed = failed_round(verdict)
        return failed_decision, verdict, early_for(failed_decision, failed)
    # P0：清空成功即直接注入，不再二次采样复核。
    verdict = {**verdict, "rechecked": True, "clear_ok": True}
    decision = _decide(guard, status, approval, view, verdict, now, event_id)
    _audit(guard.crew_dir, decision, event_id)
    if decision.action == "recheck-clear":
        # 防御：clear_ok 已置 true，正常不应再命中；按复核失败累计。
        failed_decision, failed = failed_round(verdict)
        return failed_decision, verdict, early_for(failed_decision, failed)
    return decision, verdict, None


def _escalate(guard, message: str, decision, state: dict, verdict: dict,
              pane: str, event_id: str, now: float) -> dict:
    """达阈值升级：写 wake-file + ack 通知；同一 episode 不再重复升级。"""
    state = _save_wait(guard, state, verdict, decision, now, pane)
    state["escalated_event_id"] = event_id
    guard._save_content_state(state)
    _record_failure(guard, "engine-escalate", force_escalate=True)
    try:
        guard._write_wake_file(message)
        guard._write_notification(message, receipt_required=True)
        guard._notify_logged("guard content 兜底升级", message,
                             "content-escalate")
    except Exception as exc:  # noqa: BLE001 - 升级通道失败不阻断值守
        guard.log(f"content 升级通知失败：{type(exc).__name__}: {exc}")
    return {"handled": True, "action": "escalate", "injected": 0}


def _deliver_fallback(guard, message: str, state: dict, decision, verdict:
                      dict, now: float, pane: str) -> dict:
    """inbox/其他延后动作：落 wake-file + 通知并保存等待状态。"""
    if decision.action == "inbox":
        guard._write_wake_file(message)
        guard._write_notification(
            message, receipt_required=bool(decision.ack_required))
        guard._notify_logged("guard 叫醒", message, "content-inbox")
        _save_wait(guard, state, verdict, decision, now, pane)
        return {"handled": True, "action": "inbox", "injected": 0}
    _save_wait(guard, state, verdict, decision, now, pane)
    return {"handled": True, "action": decision.action, "injected": 0}


def process(guard, *, ctx: dict, agents: list, reason: str,
            ctx_alerts: list, now: float, guard_cfg: dict) -> dict:
    """content-fallback 单轮决策；返回 {handled, action, injected}。"""
    if getattr(guard, "round_wake_owner", None):
        # T233 M3：本轮已有主动唤醒真实注入，单决策源不再二次注入。
        return {"handled": True, "action": "wait-retry", "injected": 0}
    helm_agent = guard._find_agent(agents, guard.helm)
    if not (guard_cfg.get("focusedContentFallback")
            and guard.focused_empty_inject):
        return {"handled": False}
    kind = str((helm_agent or {}).get("agent") or "").strip().lower()
    pane = guard._agent_pane(helm_agent)
    if (helm_agent is None
            or kind not in (guard_cfg.get("focusedContentFallbackAgents") or ())
            or not pane):
        return {"handled": False}
    status = str(helm_agent.get("agent_status") or "")
    if status not in ("idle", "done"):
        return {"handled": False}
    pending, message, receipt_keys = guard._content_wake_pending(
        ctx, agents, reason, ctx_alerts, now)
    if not pending:
        return {"handled": False}
    early = _dry_run_gate(guard, helm_agent, reason, now)
    if early is not None:
        return early
    approval = bool(guard._helm_has_pending_ask(helm_agent, now))
    state = guard._load_content_state() or {}
    event_id = _episode_id(receipt_keys, reason,
                           *_episode_facts(ctx, approval))
    # 已升级的同一 episode 不再重复告警；新事实集合（新键）重新判定。
    if state.get("escalated_event_id") == event_id:
        return {"handled": True, "action": "wait-retry", "injected": 0,
                "escalated": True}
    if _backoff_active(state, guard_cfg, now):
        return {"handled": True, "action": "backoff-wait", "injected": 0}
    view = _view(state)
    verdict = guard._content_sample()
    decision = _decide(guard, status, approval, view, verdict, now, event_id)
    _audit(guard.crew_dir, decision, event_id)
    decision, verdict, early = _run_recheck(
        guard, state=state, message=message, decision=decision,
        verdict=verdict, view=view, pane=pane, event_id=event_id,
        now=now, status=status, approval=approval)
    if early is not None:
        return early
    if decision.action == "escalate":
        return _escalate(guard, message, decision, state, verdict, pane,
                         event_id, now)
    if decision.action == "force-inject":
        # 复用旧 force 原语：最后一次 best-effort 清空后直接注入。
        # P2-2（content 复审）：原语成功时显式置 wake_prompt_this_round，
        # 据此返回实际注入数（早退/失败保持 0）。
        guard._force_inject_after_threshold(
            state, message, helm_agent, guard_cfg, pane, now, receipt_keys,
            verdict)
        injected = 1 if guard.wake_prompt_this_round else 0
        if injected:
            _record_success(guard)
        else:
            _record_failure(guard, "inject-failed")
        return {"handled": True, "action": decision.action,
                "injected": injected}
    if decision.action == "inject":
        outcome = guard._wake(message, agents, now)
        if outcome == "prompt":
            _record_success(guard)
            # P1-1：同步旧采集状态（done + 持久化 + 删 guard.wake）。
            guard._content_success(state, message, now, receipt_keys)
            _deliver_stubs(guard, receipt_keys, event_id, now)
            return {"handled": True, "action": decision.action, "injected": 1}
        _record_failure(guard, "inject-failed")
        _save_wait(guard, state, verdict, decision, now, pane)
        return {"handled": True, "action": "wait-retry", "injected": 0}
    return _deliver_fallback(
        guard, message, state, decision, verdict, now, pane)
