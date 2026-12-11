#!/usr/bin/env python3
"""crew_wake_stall.py — T233 M2 第二片：stall-reinject 通道引擎接线。

统一唤醒引擎恒接管：
- 旧 `_advance_stalled_worker` 的 `prompt` 调用短路，改由本模块 `decide_wake`；
- `busy_inject=allow`（working 是重投对象），approval/content 硬门照常；
- 事件键 `stall:<agent>|<fingerprint>|<since>`；每次处置至多一次注入。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from crew_wake import PendingView, WakeConfig, decide_wake  # noqa: E402

STALL_REINJECT_TEMPLATE = (
    "[guard 停滞重投] 你的工位处于 done、本任务尚无回执且输出未变化，"
    "请直接继续执行工单：工单要素已明确则直接实施，不等待二次确认；"
    "禁止使用交互式选择框、提问工具或「请确认后继续」式等待，"
    "遇阻立即停止并按 blocked 回执（--missing 写清事实/授权/数据/环境）上报总舵。")


def _facts(defer_reason: str | None) -> tuple[bool, dict]:
    """把旧安全门结果映射为引擎事实；未知一律按已复核失败处理。"""
    if defer_reason == "目标有未闭合审批":
        return True, {"verdict": "empty"}
    if defer_reason == "目标输入区有可信草稿":
        return False, {"verdict": "content"}
    if defer_reason:
        return False, {"verdict": "unknown", "rechecked": True}
    return False, {"verdict": "empty"}


def _event_id(name: str, fingerprint: str, since: float) -> str:
    return f"stall:{name}|{fingerprint}|{int(since)}"


def _audit(crew_dir: Path, decision, event_id: str) -> None:
    record = decision.audit_record()
    record.update({"engine_owned": True, "channel": "stall-reinject",
                   "event_id": event_id})
    try:
        path = Path(crew_dir) / "wake-decisions.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
    except OSError:
        pass


def _escalate(guard, name: str, entry: dict, fingerprint: str) -> dict:
    """限次用尽升级（同 decision retry/escalate 口径）。"""
    entry["escalated"] = True
    message = (f"{name} 接单后已重投 2 次仍无新输出/回执，"
               "请人工查看 pane 或重派。")
    guard._write_notification(message, receipt_required=True)
    guard._notify_logged("guard 停滞升级", message, "stall-escalate")
    guard._audit_agent_log("stall-escalate", name, retries=2,
                           fingerprint=fingerprint)
    guard.log(f"停滞重投 2 次仍未响应（{name}），升级通知后停止")
    return {"action": "escalate", "injected": 0}


def process(guard, *, name: str, agent: dict, entry: dict,
            fingerprint: str, defer_reason: str | None,
            now: float) -> dict:
    """单工位停滞处置；返回 action/injected。异常由调用方隔离。"""
    since = float(entry.get("since") or now)
    attempts = int(entry.get("retries") or 0)
    if attempts >= 2:
        # 限次：empty 分支优先注入，这里显式收敛为升级（T233 M3b-5）。
        return _escalate(guard, name, entry, fingerprint)
    approval_open, verdict = _facts(defer_reason)
    event_id = _event_id(name, fingerprint, since)
    decision = decide_wake(
        name, "stall-reinject", channel="stall-reinject", event_id=event_id,
        agent_status=str(agent.get("agent_status") or "working"),
        approval_open=approval_open,
        pending=PendingView(attempts=attempts, first_failure_at=since,
                            first_blocked_at=since),
        verdict=verdict, now=now, cfg=WakeConfig(max_attempts=2))
    _audit(guard.crew_dir, decision, event_id)
    if decision.action in ("inject", "force-inject"):
        try:
            prompted = bool(guard.prompt(name, STALL_REINJECT_TEMPLATE))
        except Exception:  # noqa: BLE001 - 注入失败按限次继续
            prompted = False
        entry["retries"] = attempts + 1
        entry["last_at"] = now
        entry["skipReason"] = ""
        guard.log(f"停滞重投 {entry['retries']}/2（{name}，"
                  f"{'已注入' if prompted else '注入失败'}）")
        guard._audit_agent_log(
            "stall-inject", name, retry=entry["retries"], max=2,
            prompted=prompted, fingerprint=fingerprint)
        return {"action": decision.action, "injected": 1 if prompted else 0}
    if decision.action == "escalate":
        return _escalate(guard, name, entry, fingerprint)
    if decision.action == "inbox":
        reason = ("目标有未闭合审批" if approval_open
                  else "目标忙，停滞重投落 inbox")
        message = (f"{name} 停滞但当前不可注入（审批/忙），"
                   "已落 inbox 待处理。")
        guard._write_notification(
            message, receipt_required=bool(decision.ack_required))
        guard._notify_logged("guard 停滞延后", message, "stall-inbox")
        if entry.get("skipReason") != reason:
            entry["skipReason"] = reason
            guard._audit_agent_log("stall-skip", name, reason=reason,
                                   retries=attempts, fingerprint=fingerprint)
        return {"action": decision.action, "injected": 0}
    # 同一 defer 原因只审计一次（避免每轮刷屏）；原因优先用安全门中文描述。
    reason = defer_reason or decision.reason_code
    if entry.get("skipReason") != reason:
        entry["skipReason"] = reason
        guard._audit_agent_log("stall-skip", name, reason=reason,
                               retries=attempts, fingerprint=fingerprint)
    return {"action": decision.action, "injected": 0}
