#!/usr/bin/env python3
"""crew_wake_nightguard.py — T233 M2 第三片：night-guard 通道引擎接线。

仅在 `wakeEngine.mode=on` 且 `channels` 含 `night-guard` 时接管：
- 事件键 `night:<helm>|<idle_since>`；done/idle 为唤醒信号（`done_inject=allow`）；
- 与 guard 共享 `wake-state.json` lease/CAS，保证跨进程不双 prompt；
- 审计写 `wake-decisions.jsonl`，无正文；正文仍由调用方原样传入。
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from crew_wake import WakeConfig, decide_wake, state_key  # noqa: E402
from crew_wake_store import WakeStore  # noqa: E402


def owns(root: str | Path) -> bool:
    try:
        data = json.loads((Path(root) / ".planning" / "orchestration.json")
                          .read_text(encoding="utf-8"))
        engine = data.get("wakeEngine") or {}
        channels = set(engine.get("channels") or [])
        return (str(engine.get("mode") or "off").lower() == "on"
                and bool({"night-guard", "night"} & channels))
    except (OSError, ValueError, AttributeError, TypeError):
        return False


def _audit(crew_dir: Path, record: dict) -> None:
    try:
        path = Path(crew_dir) / "wake-decisions.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
    except OSError:
        pass


def audit_error(crew_dir: Path, helm: str, idle_since: float,
                error: str) -> None:
    _audit(crew_dir, {"ts": idle_since, "kind": "wake-engine-error",
                      "channel": "night-guard",
                      "event_id": f"night:{helm}|{int(idle_since)}",
                      "error": error})


def notification_ident(source: str, target: str, message: str,
                       receipt_required: bool = False) -> str:
    """与 guard `_notification_ident` 同口径；source 命名空间不同，不互相去重。"""
    material = "\x1f".join(
        [source, target, message, "1" if receipt_required else "0"])
    return "notify-" + hashlib.sha256(
        material.encode("utf-8")).hexdigest()[:16]


def _write_inbox(crew_dir: Path, helm: str, event_id: str, message: str,
                 receipt_required: bool, now: float) -> None:
    ident = notification_ident(f"night-guard|{event_id}", helm, message,
                               receipt_required)
    path = Path(crew_dir) / "inbox" / f"{ident}.json"
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"kind": "notification", "notification_id": ident,
               "from": "night-guard", "target": helm, "ts": now,
               "message": message, "receipt_required": bool(receipt_required)}
    path.write_text(json.dumps(payload, ensure_ascii=False) + "\n",
                    encoding="utf-8")


def notify_error(crew_dir: str | Path, helm: str, idle_since: float,
                 now: float) -> None:
    """引擎异常告警：写 crew inbox（receipt_required=True），不得静默。"""
    crew_dir = Path(crew_dir)
    crew_dir.mkdir(parents=True, exist_ok=True)
    _write_inbox(crew_dir, helm, f"night:{helm}|{int(idle_since)}",
                 f"night-guard 引擎异常（{helm}），本轮唤醒未执行，请检查。",
                 True, now)


def process(root: str | Path, *, crew_dir: str | Path, helm: str,
            idle_since: float, status: str, message: str, prompt_fn,
            approval_open: bool | None = None,
            now: float | None = None) -> dict:
    """night-guard 单次唤醒决策；注入恰一次，inbox 不注入。"""
    now = float(now) if now is not None else float(idle_since)
    crew_dir = Path(crew_dir)
    crew_dir.mkdir(parents=True, exist_ok=True)
    event_id = f"night:{helm}|{int(idle_since)}"
    key = state_key(helm, event_id)
    store = WakeStore(crew_dir / "wake-state.json")
    pending = store.pending_view(key)
    decision = decide_wake(
        helm, "night-guard", channel="night-guard", event_id=event_id,
        agent_status=status, approval_open=bool(approval_open), pending=pending,
        verdict={"verdict": "empty"}, now=now,
        cfg=WakeConfig(helm_targets=(helm,)))
    record = decision.audit_record()
    record.update({"engine_owned": True, "event_id": event_id,
                   "legacy_action": None,
                   "approval_unavailable": approval_open is None})
    _audit(crew_dir, record)
    if decision.action in ("inject", "force-inject"):
        lease = store.acquire(key, owner=f"night-guard:{os.getpid()}",
                              target=helm, event_id=event_id, now=now)
        if lease is None:
            next_at = now + 60
            store.apply_patch(key, {"next_attempt_at": next_at}, now=now)
            return {"action": "wait-retry", "injected": 0,
                    "reason": "lease-held", "next_at": next_at}
        try:
            prompted = bool(prompt_fn(helm, message))
        except Exception:  # noqa: BLE001 - 注入失败按未送达
            prompted = False
        if prompted:
            store.settle(key, lease, "delivered", channel="night-guard",
                         now=now)
            return {"action": decision.action, "injected": 1}
        attempts = int((pending.attempts if pending else 0) or 0) + 1
        next_at = now + min(600, 60 * (2 ** min(attempts, 4)))
        first_failure = ((pending.first_failure_at if pending else None) or now)
        store.apply_patch(key, {
            "attempts": attempts, "first_failure_at": first_failure,
            "next_attempt_at": next_at, "phase": "retry"}, now=now)
        store.settle(key, lease, "not_delivered", channel="night-guard",
                     now=now)
        return {"action": decision.action, "injected": 0,
                "next_at": next_at}
    if decision.action in ("inbox", "escalate"):
        _write_inbox(crew_dir, helm, event_id, message,
                     bool(decision.ack_required), now)
    return {"action": decision.action, "injected": 0}
