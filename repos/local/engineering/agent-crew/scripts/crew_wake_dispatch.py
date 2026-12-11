#!/usr/bin/env python3
"""crew_wake_dispatch.py — T233 M2 第五片：dispatch notify 通道引擎接线。

仅在 `wakeEngine.mode=on` 且 `channels` 含 `dispatch-notify`（或别名 `notify`）
时接管 `dispatch.py:_notify_deliver` 的注入判定：
- 事件键 `notify:<notification_id>`（内容寻址，同通知幂等、新 id 新建）；
- 硬门（working/blocked/awaiting_approval）、approval、content/unknown/degraded、
  force（60m 或显式 `--force-inject`）统一走 `decide_wake`；
- 通知合并 / ack 跟踪 / herdr 横幅（`_notify_result`、`_notify_throttled`）仍由
  dispatch 原逻辑负责，本模块不做。
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import replace
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from crew_wake import PendingView, WakeConfig, WakeStore, decide_wake, \
    state_key  # noqa: E402

FORCE_AFTER = 3600.0


def owns(root: str | Path) -> bool:
    """M2 所有权：mode=on 且 channels 含 dispatch-notify/notify；读失败不接管。"""
    try:
        data = json.loads((Path(root) / ".planning" / "orchestration.json")
                          .read_text(encoding="utf-8"))
        engine = data.get("wakeEngine") or {}
        channels = set(engine.get("channels") or [])
        return (str(engine.get("mode") or "off").lower() == "on"
                and bool({"dispatch-notify", "notify"} & channels))
    except (OSError, ValueError, AttributeError, TypeError):
        return False


def audit_event(crew_path: str | Path, record: dict) -> None:
    """追加引擎审计（无正文）；失败静默。"""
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


def process(crew_path: str | Path, *, target: str, notification_id: str,
            status: str, approval_open: bool, verdict: dict | None,
            focused, force_inject: bool, now: float,
            rechecked: bool = False) -> dict:
    """acquire → decide → 落状态；投递与 settle 由调用方完成。"""
    crew_path = Path(crew_path)
    crew_path.mkdir(parents=True, exist_ok=True)
    event_id = f"notify:{notification_id}"
    key = state_key(target, event_id)
    store = WakeStore(crew_path / "wake-state.json")
    owner = f"dispatch-notify:{os.getpid()}"
    lease = store.acquire(key, owner, target=target, event_id=event_id,
                          scope="notify", now=now)
    if lease is None:
        item = store.get_item(key)
        reason = ("already-delivered"
                  if item is not None and item.phase in ("resolved", "superseded")
                  else "lease-held")
        audit_event(crew_path, {
            "ts": now, "kind": "wake-decision", "channel": "dispatch-notify",
            "engine_owned": True, "event_id": event_id,
            "action": "wait-retry", "reason_code": reason})
        return {"action": "wait-retry", "decision": None, "event_id": event_id,
                "reason_code": reason}
    # P2（notify 复审）：退避窗内直接等待，避免高频重发立即重试/提前升级；
    # 60m force 与显式 force 优先（force 不因退避被挡）。
    item = store.get_item(key)
    next_at = float(getattr(item, "next_attempt_at", 0) or 0) if item else 0
    force_due = False
    if force_inject:
        force_due = True
    elif item is not None and item.first_blocked_at:
        force_due = now - float(item.first_blocked_at) >= FORCE_AFTER
    if next_at > now and not force_due:
        store.settle(key, lease, "not_delivered",
                     channel="dispatch-notify", now=now)
        audit_event(crew_path, {
            "ts": now, "kind": "wake-decision", "channel": "dispatch-notify",
            "engine_owned": True, "event_id": event_id,
            "action": "wait-retry", "reason_code": "backoff-window",
            "next_at": next_at})
        return {"action": "wait-retry", "decision": None, "event_id": event_id,
                "reason_code": "backoff-window", "settled": True}
    if rechecked and verdict is not None:
        verdict = dict(verdict)
        verdict["rechecked"] = True
    view = store.pending_view(key) or PendingView(phase="pending")
    if force_inject and view.first_blocked_at is None:
        view = replace(view, first_blocked_at=now)
    cfg = WakeConfig(force_after=0.0 if force_inject else FORCE_AFTER,
                     helm_targets=(target,))
    decision = decide_wake(
        target, "dispatch-notify", channel="dispatch-notify",
        event_id=event_id, agent_status=status, approval_open=approval_open,
        pending=view, verdict=verdict, focused=focused, now=now, cfg=cfg)
    _audit(crew_path, decision, event_id)
    store.apply_patch(key, decision.item_patch, now=now)
    return {"action": decision.action, "decision": decision,
            "event_id": event_id, "reason_code": decision.reason_code,
            "store": store, "key": key, "lease": lease}


def settle(result: dict, outcome: str, now: float) -> None:
    """按 lease 落 delivered/not_delivered；失败由调用方审计。"""
    if result.get("store") and result.get("lease"):
        result["store"].settle(result["key"], result["lease"], outcome,
                               channel="dispatch-notify", now=now)


def audit_error(crew_path: str | Path, event_id: str, exc: Exception,
                now: float) -> None:
    audit_event(crew_path, {
        "ts": now, "kind": "wake-engine-error",
        "channel": "dispatch-notify", "event_id": event_id,
        "error": type(exc).__name__})
