#!/usr/bin/env python3
"""crew_wake_core.py — T233 统一唤醒决策引擎：纯决策核心（M0，不接线）。

设计真源：`.planning/t233-unified-wake/design.md`（R7，PASS）。
`decide_wake` 纯函数：只读输入，返回 `WakeDecision`；不写盘、不注入、不起线程。
`verdict` 接口：真实 `crew_prompt_box` 输出键为 `verdict`（兼容旧 `state`）；
第二趟清空复核由适配器传 `rechecked=True`（或 `clear_attempted=True`）标记。
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

if TYPE_CHECKING:  # 仅类型标注，运行时由 crew_wake_store 提供
    from crew_wake_store import WakeItem

# --- 常量（设计 §3/§4/§5） ---
STATE_VERSION = 2
ACTIVE_PHASES = (
    "pending", "retry", "deferred", "escalated", "acknowledged", "ack_stale",
)
TERMINAL_PHASES = ("resolved", "superseded")
BUSY_STATUSES = ("working", "blocked", "awaiting_approval")
VERDICT_STATES = ("empty", "content", "unknown", "degraded")

ACTION_INJECT = "inject"
ACTION_FORCE = "force-inject"
ACTION_RECHECK = "recheck-clear"
ACTION_INBOX = "inbox"
ACTION_WAIT = "wait-retry"
ACTION_ESCALATE = "escalate"


@dataclass(frozen=True)
class EdgeRef:
    """到期完成边沿的键与摘要（force/inject 正文携带，无正文原文）。"""

    key: str
    summary: str = ""


@dataclass(frozen=True)
class ChannelPolicy:
    """通道策略（§2.3）；`inject_allowed=False` 为 transport 排除通道（X*）。"""

    busy_inject: str = "deny"      # deny | allow（allow 仅对 working 生效）
    done_inject: str = "inbox"     # inbox | allow
    force_allowed: bool = True
    inject_allowed: bool = True
    max_attempts: int | None = None
    backoff_base: float | None = None
    backoff_cap: float | None = None


DEFAULT_POLICY = ChannelPolicy()
TRANSPORT_POLICY = ChannelPolicy(
    busy_inject="deny", done_inject="inbox", force_allowed=False,
    inject_allowed=False,
)
CHANNEL_POLICIES: dict[str, ChannelPolicy] = {
    "guard-main": DEFAULT_POLICY,
    "guard-content-fallback": DEFAULT_POLICY,
    "unconsumed": DEFAULT_POLICY,
    "edge": DEFAULT_POLICY,
    "dispatch-notify": DEFAULT_POLICY,
    "crew-msg": DEFAULT_POLICY,
    "night-guard": ChannelPolicy(done_inject="allow"),
    "stall-reinject": ChannelPolicy(busy_inject="allow", done_inject="allow"),
    "opencode-queue": TRANSPORT_POLICY,
    "notification": TRANSPORT_POLICY,
    "sendmessage": TRANSPORT_POLICY,
}
CHANNEL_ALIASES = {
    "content-fallback": "guard-content-fallback",
    "main": "guard-main",
    "notify": "dispatch-notify",
    "crew_msg": "crew-msg",
    "stall": "stall-reinject",
    "night": "night-guard",
    "placeholder": "sendmessage",
}


def normalize_channel(channel: str) -> str:
    name = str(channel or "").strip()
    return CHANNEL_ALIASES.get(name, name)


def policy_for(channel: str) -> ChannelPolicy:
    return CHANNEL_POLICIES.get(normalize_channel(channel), DEFAULT_POLICY)


@dataclass(frozen=True)
class WakeConfig:
    """引擎阈值；适配器只读，force 开关只来自配置/Captain 批准。"""

    max_attempts: int = 3
    escalate_after: float = 3600
    force_after: float = 3600
    lease_seconds: float = 120
    backoff_base: float = 60
    backoff_cap: float = 600
    recheck_backoff_base: float = 300
    recheck_backoff_cap: float = 600
    ttl: float = 86400
    helm_targets: tuple[str, ...] = ()
    channels: tuple[str, ...] = ()
    force_policy_source: str = "default"
    ack_remind_interval: float = 1800
    ack_remind_max: int = 2
    notify_window: float = 600
    captain_hour_limit: int = 6


@dataclass(frozen=True)
class PendingView:
    """现有状态项的事实视图；`covered_seq` 非空表示该完成序号已叫过。"""

    phase: str = "pending"
    attempts: int = 0
    clear_failures: int = 0
    first_failure_at: float | None = None
    first_blocked_at: float | None = None
    next_attempt_at: float | None = None
    notified_at: float | None = None
    escalated_at: float | None = None
    ack_required: bool = False
    ack_at: float | None = None
    delivered_at: float | None = None
    covered_seq: int | None = None
    edges: tuple[EdgeRef, ...] = ()
    last_verdict: str = ""

    @classmethod
    def from_item(cls, item: "WakeItem") -> "PendingView":
        return cls(
            phase=item.phase,
            attempts=int(item.attempts or 0),
            clear_failures=int(item.clear_failures or 0),
            first_failure_at=_ts(item.first_failure_at),
            first_blocked_at=_ts(item.first_blocked_at),
            next_attempt_at=_ts(item.next_attempt_at),
            notified_at=_ts(item.notified_at),
            escalated_at=_ts(item.escalated_at),
            ack_required=bool(item.ack_required),
            ack_at=_ts(item.ack_at),
            delivered_at=_ts(item.delivered_at),
            covered_seq=item.covered_seq,
            last_verdict=item.last_verdict or "",
        )


@dataclass(frozen=True)
class WakeDecision:
    action: str
    reason_code: str
    decision_source: str
    next_at: float | None = None
    force: bool = False
    notify_captain: bool = False
    ack_required: bool = False
    include_edges: bool = False
    item_patch: dict = field(default_factory=dict)
    audit: dict = field(default_factory=dict)
    edge_refs: tuple[EdgeRef, ...] = ()

    def audit_record(self) -> dict:
        """落 `wake-decisions.jsonl` 的完整记录（无正文/屏幕原文）。"""
        record = dict(self.audit)
        record.update({
            "decision": self.action,
            "reason_code": self.reason_code,
            "decision_source": self.decision_source,
            "next_at": self.next_at,
            "forced": self.force,
            "ack_required": self.ack_required,
            "notify_captain": self.notify_captain,
            "include_edges": self.include_edges,
        })
        return record


def _ts(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number or None


def verdict_state(verdict: dict | None) -> str:
    if not verdict:
        return "empty"
    # 兼容真实 crew_prompt_box 输出键 `verdict` 与旧测试/适配器键 `state`。
    state = str(verdict.get("state") or verdict.get("verdict") or "").strip().lower()
    return state if state in VERDICT_STATES else "unknown"


_verdict_state = verdict_state  # 兼容旧引用


def _verdict_rechecked(verdict: dict | None) -> bool:
    if not verdict:
        return False
    return bool(verdict.get("rechecked") or verdict.get("clear_attempted"))


def _coerce_edges(edges) -> tuple[EdgeRef, ...]:
    result: list[EdgeRef] = []
    for edge in edges or ():
        if isinstance(edge, EdgeRef):
            result.append(edge)
        elif isinstance(edge, dict):
            result.append(EdgeRef(str(edge.get("key", "")),
                                   str(edge.get("summary", ""))))
        else:
            result.append(EdgeRef(str(edge), ""))
    return tuple(item for item in result if item.key)


def _backoff(attempt: int, base: float, cap: float) -> float:
    try:
        factor = 2 ** max(0, min(int(attempt), 10))
    except (TypeError, ValueError):
        factor = 1
    return min(float(cap), float(base) * factor)


def _clamp_to_force(next_at: float | None, first_blocked_at: float | None,
                    force_after: float, force_allowed: bool) -> float | None:
    if next_at is None or first_blocked_at is None or not force_allowed:
        return next_at
    force_at = first_blocked_at + force_after
    return min(next_at, force_at)


def _is_helm(target: str, cfg: WakeConfig) -> bool:
    return target in cfg.helm_targets


def _build_audit(*, now: float, channel: str, target: str, event_id: str,
                 reason: str, action: str, source: str, reason_code: str,
                 verdict: str, attempts: int, age_s: float | None,
                 focused: bool | None, ctx, web_client: bool | None,
                 force: bool, ack_required: bool, notify_captain: bool) -> dict:
    return {
        "ts": now,
        "channel": channel,
        "target": target,
        "event_id": event_id,
        "reason": reason,
        "decision": action,
        "decision_source": source,
        "reason_code": reason_code,
        "verdict": verdict,
        "degraded": verdict == "degraded",
        "attempts": attempts,
        "age_s": age_s,
        "pane": None,
        "focused": focused,
        "ctx": ctx,
        "web_client": web_client,
        "web_client_unavailable": web_client is None,
        "forced": force,
        "ack_required": ack_required,
        "notify_captain": notify_captain,
        "lease_epoch": None,
        "delivered_outcome": None,
        "notification_id": None,
    }


def decide_wake(target: str, reason: str, *, channel: str, event_id: str,
                agent_status: str = "unknown",
                receipt_status: str | None = None,
                approval_open: bool = False,
                pending: PendingView | None = None,
                verdict: dict | None = None,
                focused: bool | None = None,
                ctx: int | None = None,
                web_client: bool | None = None,
                policy: ChannelPolicy | None = None,
                cfg: WakeConfig | None = None,
                now: float | None = None) -> WakeDecision:
    """纯决策：按设计 §3.1 顺序「先命中先返回」，不修改任何输入。"""
    cfg = cfg or WakeConfig()
    policy = policy or policy_for(channel)
    now = time.time() if now is None else float(now)
    pending = pending or PendingView()
    edges = _coerce_edges(pending.edges)
    vstate = verdict_state(verdict)
    first_blocked = pending.first_blocked_at
    first_failure = pending.first_failure_at
    age_s = (now - first_blocked) if first_blocked else None
    force_at = (first_blocked + cfg.force_after) if first_blocked else None
    # §3.2：receipt blocked/captain 若落 inbox 必须 ack；done 为通知型不强制。
    inbox_ack = receipt_status in ("blocked", "captain")

    def make(action: str, code: str, source: str, **kwargs) -> WakeDecision:
        ack = bool(kwargs.pop("ack_required", False))
        notify = bool(kwargs.pop("notify_captain", False))
        force = bool(kwargs.pop("force", False))
        patch = kwargs.pop("item_patch", {}) or {}
        audit = _build_audit(
            now=now, channel=normalize_channel(channel), target=target,
            event_id=event_id, reason=reason, action=action, source=source,
            reason_code=code, verdict=vstate,
            attempts=int(patch.get("attempts", pending.attempts)),
            age_s=age_s, focused=focused, ctx=ctx, web_client=web_client,
            force=force, ack_required=ack, notify_captain=notify)
        return WakeDecision(
            action=action, reason_code=code, decision_source=source,
            next_at=kwargs.pop("next_at", None), force=force,
            notify_captain=notify, ack_required=ack,
            include_edges=bool(kwargs.pop("include_edges", False)),
            item_patch=patch, audit=audit,
            edge_refs=tuple(kwargs.pop("edge_refs", edges)),
        )

    # 1. 去重：同键已 delivered/resolved，或 covered_seq 命中。
    if pending.phase in TERMINAL_PHASES or pending.delivered_at:
        return make(ACTION_WAIT, f"already-{pending.phase or 'delivered'}",
                    "dedupe")
    if pending.covered_seq is not None:
        return make(ACTION_WAIT, "covered-seq", "dedupe")

    # transport 排除通道：只允许 inbox/队列，不参与注入判定（§2.3）。
    if not policy.inject_allowed:
        return make(ACTION_INBOX, "transport-notify-only", "policy",
                    ack_required=False,
                    item_patch={"phase": "deferred", "last_reason": reason})

    # 2. 审批硬门：恒 inbox + ack，force 不得越过。
    if approval_open:
        patch = {"phase": "deferred", "last_reason": reason,
                 "ack_required": True}
        if not first_blocked:
            patch["first_blocked_at"] = now
        return make(ACTION_INBOX, "approval-open", "approval",
                    ack_required=True, item_patch=patch)

    # 3. 忙状态硬门；busy_inject=allow 仅放开 working（stall 重投）。
    if agent_status in BUSY_STATUSES:
        if not (policy.busy_inject == "allow" and agent_status == "working"):
            # 忙但不放开时，需要 24h 内可追溯；用当前时间布满空缺。
            blocked_since = first_blocked or now
            busy_age = now - blocked_since
            if busy_age >= cfg.escalate_after:
                next_at = _clamp_to_force(
                    now + _backoff(pending.attempts + 1, cfg.backoff_base,
                                   cfg.backoff_cap),
                    blocked_since, cfg.force_after, policy.force_allowed)
                return make(
                    ACTION_ESCALATE, "busy-escalate", "busy",
                    next_at=next_at, notify_captain=True, ack_required=True,
                    include_edges=bool(edges), edge_refs=edges,
                    item_patch={"phase": "escalated", "last_reason": reason,
                                "ack_required": True, "escalated_at": now,
                                "first_blocked_at": blocked_since,
                                "next_attempt_at": next_at,
                                "last_verdict": vstate})
            return make(
                ACTION_INBOX, f"{agent_status}-inbox", "busy",
                ack_required=inbox_ack,
                item_patch={"phase": "deferred", "last_reason": reason,
                            "first_blocked_at": blocked_since,
                            "ack_required": inbox_ack,
                            "last_verdict": vstate})

    # 4. 强制兜底（前置）：force 仍受审批门约束（已在第 2 步返回）。
    if force_at is not None and now >= force_at and policy.force_allowed:
        return make(ACTION_FORCE, "force-after", "force", force=True,
                    include_edges=bool(edges), edge_refs=edges,
                    item_patch={"phase": "pending", "last_reason": reason,
                                "last_verdict": vstate,
                                "first_blocked_at": first_blocked})

    # 5. receipt-done：非 helm 通知型 inbox；helm 豁免（T76）。
    if (receipt_status == "done" and not _is_helm(target, cfg)
            and policy.done_inject == "inbox"):
        return make(ACTION_INBOX, "receipt-done-inbox", "receipt-done",
                    ack_required=inbox_ack,
                    item_patch={"phase": "deferred", "last_reason": reason,
                                "ack_required": inbox_ack,
                                "last_verdict": vstate})

    max_attempts = policy.max_attempts or cfg.max_attempts
    base = policy.backoff_base or cfg.backoff_base
    cap = policy.backoff_cap or cfg.backoff_cap

    def retry(code: str, *, clear_failure: bool = False,
              short: bool = False) -> WakeDecision:
        attempts_next = int(pending.attempts or 0) + 1
        clear_next = int(pending.clear_failures or 0) + (1 if clear_failure else 0)
        failure_since = first_failure or now
        blocked_since = first_blocked or now
        age_failure = now - failure_since
        should_escalate = (
            attempts_next >= int(max_attempts)
            or clear_next >= 2
            or age_failure >= cfg.escalate_after
        )
        if short:
            backoff = min(cfg.recheck_backoff_cap,
                          cfg.recheck_backoff_base * max(1, clear_next))
        else:
            backoff = _backoff(attempts_next, base, cap)
        next_at = _clamp_to_force(now + backoff, blocked_since,
                                  cfg.force_after, policy.force_allowed)
        patch = {
            "phase": "escalated" if should_escalate else "retry",
            "last_reason": reason,
            "last_verdict": vstate,
            "attempts": attempts_next,
            "clear_failures": clear_next,
            "first_failure_at": failure_since,
            "first_blocked_at": blocked_since,
            "next_attempt_at": next_at,
            "last_attempt_at": now,
        }
        if pending.ack_at:
            # 已 ack 未 delivered：继续重试，但不重复告警（§5 ack_wait_delivery）。
            patch.update({"phase": "acknowledged", "ack_required": True})
            return make(ACTION_WAIT, "ack-wait-delivery", "verdict",
                        next_at=next_at, ack_required=True,
                        item_patch=patch)
        if should_escalate:
            patch.update({"ack_required": True, "escalated_at": now})
            return make(
                ACTION_ESCALATE, code, "verdict", next_at=next_at,
                notify_captain=True, ack_required=True,
                include_edges=bool(edges), edge_refs=edges,
                item_patch=patch)
        return make(ACTION_WAIT, code, "verdict", next_at=next_at,
                    item_patch=patch)

    # 6. 输入区判定：empty 注入；可信 content 延后；unknown/degraded/web 复核。
    if vstate == "empty":
        return make(ACTION_INJECT, "verdict-empty", "verdict",
                    include_edges=bool(edges), edge_refs=edges,
                    item_patch={"phase": "pending", "last_reason": reason,
                                "last_verdict": vstate,
                                "first_blocked_at": first_blocked})
    if vstate == "content" and web_client is not True:
        return retry("verdict-content")
    if vstate in ("unknown", "degraded") or web_client is True:
        if not _verdict_rechecked(verdict):
            return make(
                ACTION_RECHECK,
                "web-client-recheck" if web_client is True else f"verdict-{vstate}-recheck",
                "verdict",
                item_patch={"last_reason": reason, "last_verdict": vstate,
                            "last_attempt_at": now})
        return retry("recheck-failed", clear_failure=True, short=True)
    return make(ACTION_INJECT, "verdict-empty", "verdict",
                include_edges=bool(edges), edge_refs=edges,
                item_patch={"phase": "pending", "last_reason": reason,
                            "last_verdict": vstate,
                            "first_blocked_at": first_blocked})


def state_key(target: str, event_id: str) -> str:
    """状态键 = sha16(target|event_id)；channel 不入键（§2.2）。"""
    import hashlib

    return hashlib.sha256(
        f"{target}|{event_id}".encode("utf-8")).hexdigest()[:16]


def owns_channel(channel: str, cfg: WakeConfig) -> bool:
    """M2 所有权门控的声明式入口；运行时门控点在 M2 各入口补齐（§6.2）。"""
    return normalize_channel(channel) in tuple(cfg.channels or ())


