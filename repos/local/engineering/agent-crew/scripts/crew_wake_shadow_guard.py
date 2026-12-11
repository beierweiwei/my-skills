#!/usr/bin/env python3
"""crew_wake_shadow_guard.py — T233 M1 guard 三通道影子适配（只审计）。

主 wake / 未消费回执 / 完成边沿在旧路径执行后旁路调用；旧判定、注入、门控零改动。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import crew_wake_shadow as shadow  # noqa: E402
from crew_wake import EdgeRef, PendingView  # noqa: E402


def _edges(items) -> tuple[EdgeRef, ...]:
    result = []
    for item in items or ():
        if isinstance(item, EdgeRef):
            result.append(item)
            continue
        key, edge = item
        worker = (edge or {}).get("worker") or ""
        seq = (edge or {}).get("seq")
        result.append(EdgeRef(str(key), f"{worker} 完成 #{seq}"))
    return tuple(result)


def main(root, crew_dir, *, target: str, reason: str, agent_status: str,
         verdict: dict | None, approval_open: bool,
         pending: PendingView | None = None,
         edges=(), focused: bool | None = None, ctx: int | None = None,
         legacy_action: str | None = None, pane: str | None = None,
         receipt_ids=(), blocked_keys=(), approval_keys=(),
         receipt_status: str | None = None,
         settings_obj=None, registry_missing: bool = False):
    refs = _edges(edges)
    event_id = shadow.episode_event_id(
        edges=[ref.key for ref in refs], receipt_ids=receipt_ids,
        blocked=blocked_keys, approval=approval_keys)
    return shadow.record(
        root, crew_dir, channel="guard-main", target=target, reason=reason,
        event_id=event_id, legacy_action=legacy_action, verdict=verdict,
        agent_status=agent_status, receipt_status=receipt_status,
        approval_open=approval_open, pending=pending, edges=refs,
        focused=focused, ctx=ctx, pane=pane,
        web_client=None, settings_obj=settings_obj,
        audit_extra={"registry_missing": True} if registry_missing else None)


def unconsumed(root, crew_dir, *, target: str, receipt_id: str,
               receipt_status: str | None, agent_status: str,
               verdict: dict | None, pending: PendingView | None = None,
               legacy_action: str | None = "inject",
               pane: str | None = None, settings_obj=None):
    return shadow.record(
        root, crew_dir, channel="unconsumed", target=target,
        reason="unconsumed-receipt", event_id=f"receipt:{receipt_id}",
        legacy_action=legacy_action, verdict=verdict,
        agent_status=agent_status, receipt_status=receipt_status,
        pending=pending, pane=pane, settings_obj=settings_obj)


def edge(root, crew_dir, *, target: str, key: str, worker: str, seq,
         attempts: int, verdict: dict | None,
         legacy_action: str | None, pane: str | None = None,
         first_blocked_at: float | None = None,
         first_failure_at: float | None = None, settings_obj=None):
    ref = EdgeRef(str(key), f"{worker} 完成 #{seq}")
    return shadow.record(
        root, crew_dir, channel="edge", target=target,
        reason="completion-edge", event_id=f"edge:{worker}|{seq}",
        legacy_action=legacy_action, verdict=verdict,
        pending=PendingView(attempts=int(attempts or 0),
                            first_blocked_at=first_blocked_at,
                            first_failure_at=first_failure_at),
        edges=(ref,), pane=pane, settings_obj=settings_obj)
