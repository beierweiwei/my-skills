#!/usr/bin/env python3
"""crew_wake_content.py — T233 M2 第四片：content-fallback 通道引擎接线。

仅在 `wakeEngine.mode=on` 且 `channels` 含 `content-fallback` 时接管：
- content → wait（保护草稿）；empty → inject；unknown/degraded → 清空复核/短退避；
- approval/busy → inbox；
- 主 wake 共用 episode 键；episode 交付后为所含 receipt 写 delivered 存根。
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


def owns(root: str | Path) -> bool:
    try:
        data = json.loads((Path(root) / ".planning" / "orchestration.json")
                          .read_text(encoding="utf-8"))
        engine = data.get("wakeEngine") or {}
        channels = set(engine.get("channels") or [])
        return (str(engine.get("mode") or "off").lower() == "on"
                and bool({"content-fallback", "guard-content-fallback"}
                         & channels))
    except (OSError, ValueError, AttributeError, TypeError):
        return False


def _sha16(text: str) -> str:
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()[:16]


def _episode_id(receipt_keys: set[str], reason: str) -> str:
    material = "|".join(sorted(receipt_keys)) or str(reason or "")
    return "episode:" + _sha16(material)


def _receipt_id(key: str) -> str:
    text = str(key or "")
    return text.split("|", 1)[1] if text.startswith("receipt|") else text


def _audit(crew_dir: Path, decision, event_id: str) -> None:
    record = decision.audit_record()
    record.update({"engine_owned": True, "channel": "guard-content-fallback",
                   "event_id": event_id, "legacy_action": None})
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


def _save_wait(guard, state: dict, verdict: dict, decision, now: float,
               pane: str) -> None:
    patch = decision.item_patch or {}
    state = dict(state or {})
    state.update({
        "helm": guard.helm, "pane_id": pane,
        "first_blocked_at": state.get("first_blocked_at") or now,
        "last_at": now, "last_verdict": verdict.get("verdict"),
        "last_reason": verdict.get("reason"),
        "attempts": int(patch.get("attempts", state.get("attempts") or 0)),
        "clear_failures": int(patch.get(
            "clear_failures", state.get("clear_failures") or 0)),
        "retry_pending": False})
    guard._save_content_streak(state)


def process(guard, *, ctx: dict, agents: list, reason: str,
            ctx_alerts: list, now: float, guard_cfg: dict) -> dict:
    """content-fallback 单轮决策；返回 {handled, action, injected}。"""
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
    approval = bool(guard._helm_has_pending_ask(helm_agent, now))
    verdict = guard._content_sample()
    state = guard._load_content_streak() or {}
    first_blocked = state.get("first_blocked_at")
    event_id = _episode_id(receipt_keys, reason)
    view = PendingView(
        attempts=int(state.get("attempts") or 0),
        clear_failures=int(state.get("clear_failures") or 0),
        first_blocked_at=(float(first_blocked)
                          if isinstance(first_blocked, (int, float)) else None),
        first_failure_at=(float(first_blocked)
                          if isinstance(first_blocked, (int, float)) else None))
    decision = decide_wake(
        guard.helm, "content-fallback", channel="guard-content-fallback",
        event_id=event_id, agent_status=status, approval_open=approval,
        pending=view, verdict=verdict, now=now,
        cfg=WakeConfig(helm_targets=(guard.helm,)))
    _audit(guard.crew_dir, decision, event_id)
    if decision.action == "recheck-clear":
        cleared, _meta = guard._clear_input_attempts(pane)
        if not cleared:
            return {"handled": True, "action": "wait-retry", "injected": 0}
        verdict = guard._content_sample()
        decision = decide_wake(
            guard.helm, "content-fallback", channel="guard-content-fallback",
            event_id=event_id, agent_status=status, approval_open=approval,
            pending=view, verdict=verdict, now=now,
            cfg=WakeConfig(helm_targets=(guard.helm,)))
        _audit(guard.crew_dir, decision, event_id)
        if decision.action not in ("inject", "force-inject"):
            _save_wait(guard, state, verdict, decision, now, pane)
            return {"handled": True, "action": decision.action,
                    "injected": 0}
    if decision.action in ("inject", "force-inject"):
        outcome = guard._wake(message, agents, now)
        if outcome == "prompt":
            guard._content_reset("delivered")
            _deliver_stubs(guard, receipt_keys, event_id, now)
            return {"handled": True, "action": decision.action, "injected": 1}
        _save_wait(guard, state, verdict, decision, now, pane)
        return {"handled": True, "action": "wait-retry", "injected": 0}
    if decision.action == "inbox":
        guard._write_wake_file(message)
        guard._write_notification(
            message, receipt_required=bool(decision.ack_required))
        guard._notify_logged("guard 叫醒", message, "content-inbox")
        _save_wait(guard, state, verdict, decision, now, pane)
        return {"handled": True, "action": "inbox", "injected": 0}
    _save_wait(guard, state, verdict, decision, now, pane)
    return {"handled": True, "action": decision.action, "injected": 0}
