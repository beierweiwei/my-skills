#!/usr/bin/env python3
"""crew_wake_crewmsg.py — T233 M2 第六片：crew-msg 回执推送引擎接线。

仅在 `wakeEngine.mode=on` 且 `channels` 含 `crew-msg` 时接管
`crew-msg.py:deliver_qoder` 的注入判定：
- 事件键 `receipt:<receipt_id>`（与 unconsumed 同键，先到先得、后到 W）；
- 硬门（working/blocked/awaiting_approval）、approval、content/unknown/degraded、
  60m force 统一走 `decide_wake`；
- 投递结果/返回码/回退语义不变；通知/信箱仍由 crew-msg 原逻辑负责。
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

FORCE_AFTER = 3600.0


def owns(root: str | Path) -> bool:
    """M2 所有权：mode=on 且 channels 含 crew-msg/crew_msg；读失败不接管。"""
    try:
        data = json.loads((Path(root) / ".planning" / "orchestration.json")
                          .read_text(encoding="utf-8"))
        engine = data.get("wakeEngine") or {}
        channels = set(engine.get("channels") or [])
        return (str(engine.get("mode") or "off").lower() == "on"
                and bool({"crew-msg", "crew_msg"} & channels))
    except (OSError, ValueError, AttributeError, TypeError):
        return False


def audit_event(crew_path: str | Path, record: dict) -> None:
    path = Path(crew_path) / "wake-decisions.jsonl"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
    except OSError:
        pass


def _audit(crew_path: Path, decision, event_id: str) -> None:
    record = decision.audit_record()
    record.update({"engine_owned": True, "event_id": event_id,
                   "legacy_action": None})
    audit_event(crew_path, record)


def _rebuild(crew_path: Path) -> dict:
    """状态仓损坏时从回执 inbox 重建（真源）；delivery=herdr 视为已投递。

    回执仍在 inbox 且未标 herdr → pending，按 at-least-once 重投。
    """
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


def process(crew_path: str | Path, *, target: str, receipt_id: str,
            status: str, receipt_status: str | None, approval_open: bool,
            verdict: dict | None, focused, now: float,
            rechecked: bool = False) -> dict:
    """acquire → decide → 落状态；投递与 settle 由调用方完成。"""
    crew_path = Path(crew_path)
    crew_path.mkdir(parents=True, exist_ok=True)
    event_id = f"receipt:{receipt_id}"
    key = state_key(target, event_id)
    store = WakeStore(crew_path / "wake-state.json",
                      rebuild=lambda: _rebuild(crew_path))
    owner = f"crew-msg:{os.getpid()}"
    lease = store.acquire(key, owner, target=target, event_id=event_id,
                          scope="receipt", now=now)
    if lease is None:
        item = store.get_item(key)
        reason = ("already-delivered"
                  if item is not None and item.phase in ("resolved", "superseded")
                  else "lease-held")
        audit_event(crew_path, {
            "ts": now, "kind": "wake-decision", "channel": "crew-msg",
            "engine_owned": True, "event_id": event_id,
            "action": "wait-retry", "reason_code": reason})
        return {"action": "wait-retry", "decision": None, "event_id": event_id,
                "reason_code": reason}
    item = store.get_item(key)
    next_at = float(getattr(item, "next_attempt_at", 0) or 0) if item else 0
    force_due = bool(item is not None and item.first_blocked_at
                     and now - float(item.first_blocked_at) >= FORCE_AFTER)
    if next_at > now and not force_due:
        store.settle(key, lease, "not_delivered", channel="crew-msg", now=now)
        audit_event(crew_path, {
            "ts": now, "kind": "wake-decision", "channel": "crew-msg",
            "engine_owned": True, "event_id": event_id,
            "action": "wait-retry", "reason_code": "backoff-window",
            "next_at": next_at})
        return {"action": "wait-retry", "decision": None, "event_id": event_id,
                "reason_code": "backoff-window", "settled": True}
    if rechecked and verdict is not None:
        verdict = dict(verdict)
        verdict["rechecked"] = True
    view = store.pending_view(key) or PendingView(phase="pending")
    cfg = WakeConfig(force_after=FORCE_AFTER, helm_targets=(target,))
    decision = decide_wake(
        target, "crew-msg", channel="crew-msg", event_id=event_id,
        agent_status=status, receipt_status=receipt_status,
        approval_open=approval_open, pending=view, verdict=verdict,
        focused=focused, now=now, cfg=cfg)
    _audit(crew_path, decision, event_id)
    store.apply_patch(key, decision.item_patch, now=now)
    return {"action": decision.action, "decision": decision,
            "event_id": event_id, "reason_code": decision.reason_code,
            "store": store, "key": key, "lease": lease}


def settle(result: dict, outcome: str, now: float) -> None:
    if result.get("store") and result.get("lease"):
        result["store"].settle(result["key"], result["lease"], outcome,
                               channel="crew-msg", now=now)


def audit_error(crew_path: str | Path, event_id: str, exc: Exception,
                now: float) -> None:
    audit_event(crew_path, {
        "ts": now, "kind": "wake-engine-error", "channel": "crew-msg",
        "event_id": event_id, "error": type(exc).__name__})
