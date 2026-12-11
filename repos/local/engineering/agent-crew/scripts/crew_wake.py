#!/usr/bin/env python3
"""crew_wake.py — T233 统一唤醒投递决策引擎（M0：纯决策 + 状态仓，不接线）。

设计真源：`.planning/t233-unified-wake/design.md`（R7，PASS）。
- `decide_wake(...)`：纯函数，只读输入，返回 `WakeDecision`；不写盘、不注入、不起线程。
- `WakeStore`：`wake-state.json` v2 读写，flock + lease/CAS + fsync/rename + 损坏恢复。
- 不 import herdr / raamgate；所有副作用只在 `WakeStore` 显式调用时发生。

M0 只提供引擎与状态仓，不修改任何现有调用路径。
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import crew_util  # noqa: E402  # flock / 原子写唯一实现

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


def _verdict_state(verdict: dict | None) -> str:
    if not verdict:
        return "empty"
    state = str(verdict.get("state", "") or "").strip().lower()
    return state if state in VERDICT_STATES else "unknown"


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
                 focused: bool | None, ctx, web_client: bool, force: bool,
                 ack_required: bool, notify_captain: bool) -> dict:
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
                web_client: bool = False,
                policy: ChannelPolicy | None = None,
                cfg: WakeConfig | None = None,
                now: float | None = None) -> WakeDecision:
    """纯决策：按设计 §3.1 顺序「先命中先返回」，不修改任何输入。"""
    cfg = cfg or WakeConfig()
    policy = policy or policy_for(channel)
    now = time.time() if now is None else float(now)
    pending = pending or PendingView()
    edges = _coerce_edges(pending.edges)
    vstate = _verdict_state(verdict)
    first_blocked = pending.first_blocked_at
    first_failure = pending.first_failure_at
    age_s = (now - first_blocked) if first_blocked else None
    force_at = (first_blocked + cfg.force_after) if first_blocked else None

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
                item_patch={"phase": "deferred", "last_reason": reason,
                            "first_blocked_at": blocked_since,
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
                    ack_required=False,
                    item_patch={"phase": "deferred", "last_reason": reason,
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
    if vstate == "content" and not web_client:
        return retry("verdict-content")
    if vstate in ("unknown", "degraded") or web_client:
        if not _verdict_rechecked(verdict):
            return make(
                ACTION_RECHECK,
                "web-client-recheck" if web_client else f"verdict-{vstate}-recheck",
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


@dataclass
class WakeItem:
    """`wake-state.json` v2 单项；时间戳 0 表示缺省。"""

    target: str = ""
    event_id: str = ""
    reason: str = ""
    scope: str = "episode"
    channels_tried: list = field(default_factory=list)
    delivered_channel: str | None = None
    phase: str = "pending"
    created_at: float = 0
    first_failure_at: float = 0
    first_blocked_at: float = 0
    last_attempt_at: float = 0
    next_attempt_at: float = 0
    injecting_at: float = 0
    attempts: int = 0
    clear_failures: int = 0
    last_verdict: str = ""
    last_reason: str = ""
    degraded: bool = False
    web_client: bool = False
    ctx: int | None = None
    notified_at: float = 0
    escalated_at: float = 0
    ack_required: bool = False
    ack_at: float = 0
    delivered_at: float = 0
    delivered_outcome: str | None = None
    dismissed_at: float = 0
    covered_seq: int | None = None
    consumed_unknown: bool = False
    superseded_by: str | None = None
    source_event_id: str | None = None
    delivery: dict | None = None
    inherited_attempts: int = 0
    inherited_clear_failures: int = 0
    lease: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict) -> "WakeItem":
        known = {f.name for f in cls.__dataclass_fields__.values()}
        return cls(**{key: value for key, value in (data or {}).items()
                      if key in known})

    def to_dict(self) -> dict:
        data = copy.deepcopy(self.__dict__)
        data["lease"] = dict(data.get("lease") or {})
        return data


@dataclass(frozen=True)
class Lease:
    key: str
    owner: str
    epoch: int
    expires_at: float
    injecting_at: float


def _empty_state() -> dict:
    return {
        "version": STATE_VERSION,
        "items": {},
        "meta": {"notify_merge": {}, "captain_hour": {}},
    }


def _normalize_state(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    items = raw.get("items")
    if not isinstance(items, dict):
        return None
    state = _empty_state()
    for key, value in items.items():
        if isinstance(value, dict):
            state["items"][str(key)] = value
    meta = raw.get("meta")
    if isinstance(meta, dict):
        for name in ("notify_merge", "captain_hour"):
            if isinstance(meta.get(name), dict):
                state["meta"][name] = meta[name]
    return state


def _read_state_file(path: Path) -> dict | None:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return _normalize_state(json.load(handle))
    except (OSError, ValueError):
        return None


class WakeStore:
    """单一状态仓：所有写操作在 `wake-state.lock` 内读-改-写。

    `WakeStore` 构造与 import 均无副作用；只有显式调用方法才读写磁盘。
    """

    def __init__(self, path: str | Path, *, audit_path: str | Path | None = None,
                 lease_seconds: float = 120, backoff_base: float = 60,
                 backoff_cap: float = 600, clock=time.time,
                 rebuild=None):
        self.path = Path(path)
        self.lock_path = self.path.with_suffix(".lock")
        self.bak_path = self.path.with_name(self.path.name + ".bak")
        self.audit_path = (Path(audit_path) if audit_path
                           else self.path.with_name("wake-decisions.jsonl"))
        self.lease_seconds = float(lease_seconds)
        self.backoff_base = float(backoff_base)
        self.backoff_cap = float(backoff_cap)
        self.clock = clock
        self.rebuild = rebuild
        self.recovery: dict = {}

    # --- 读取 / 写入 ---
    def load(self) -> dict:
        with crew_util.file_lock(self.lock_path, exclusive=False):
            return self._load_unlocked()

    def save(self, state: dict) -> None:
        with crew_util.file_lock(self.lock_path):
            self._save_unlocked(state)

    def _load_unlocked(self) -> dict:
        state = _read_state_file(self.path)
        if state is not None:
            self.recovery = {"source": "primary"}
            return state
        state = _read_state_file(self.bak_path)
        if state is not None:
            self.recovery = {"source": "bak"}
            self._save_unlocked(state)
            self._audit_event("wake-state-recovered", source="bak")
            return state
        corrupt_path = self._isolate_corrupt()
        rebuilt = None
        error = ""
        if self.rebuild is not None:
            try:
                rebuilt = self.rebuild()
            except Exception as exc:  # noqa: BLE001 - 复原失败要降级上报
                error = str(exc)
        state = _empty_state()
        if isinstance(rebuilt, dict):
            normalized = _normalize_state(rebuilt)
            if normalized is not None:
                state = normalized
        self.recovery = {"source": "rebuild" if rebuilt else "empty",
                         "corrupt_path": str(corrupt_path) if corrupt_path else "",
                         "error": error}
        self._save_unlocked(state)
        self._audit_event("wake-state-recovered",
                          source=self.recovery["source"],
                          corrupt_path=self.recovery["corrupt_path"],
                          error=error)
        return state

    def _isolate_corrupt(self) -> Path | None:
        if not self.path.exists():
            return None
        try:
            ts = int(self.clock())
            target = self.path.with_name(
                f"{self.path.stem}.corrupt.{ts}.json")
            os.replace(self.path, target)
            return target
        except OSError:
            return None

    def _save_unlocked(self, state: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if _read_state_file(self.path) is not None:
            try:
                shutil.copy2(self.path, self.bak_path)
            except OSError:
                pass
        payload = copy.deepcopy(state)
        payload["version"] = STATE_VERSION
        crew_util.atomic_write_json(self.path, payload)

    # --- 状态项 ---
    def get_item(self, key: str) -> WakeItem | None:
        state = self.load()
        raw = state["items"].get(key)
        return WakeItem.from_dict(raw) if raw else None

    def pending_view(self, key: str) -> PendingView | None:
        item = self.get_item(key)
        return PendingView.from_item(item) if item else None

    def upsert_item(self, key: str, item: WakeItem) -> WakeItem:
        with crew_util.file_lock(self.lock_path):
            state = self._load_unlocked()
            state["items"][key] = item.to_dict()
            self._save_unlocked(state)
        return item

    def apply_patch(self, key: str, patch: dict, *, phase: str | None = None,
                    now: float | None = None) -> WakeItem | None:
        now = self.clock() if now is None else float(now)
        with crew_util.file_lock(self.lock_path):
            state = self._load_unlocked()
            raw = state["items"].get(key)
            item = WakeItem.from_dict(raw) if raw else WakeItem()
            for name, value in (patch or {}).items():
                if hasattr(item, name):
                    setattr(item, name, value)
            if phase:
                item.phase = phase
            if not item.created_at:
                item.created_at = now
            state["items"][key] = item.to_dict()
            self._save_unlocked(state)
        return item

    # --- lease / CAS ---
    def acquire(self, key: str, owner: str, *, target: str = "",
                event_id: str = "", scope: str = "episode",
                now: float | None = None) -> Lease | None:
        now = self.clock() if now is None else float(now)
        with crew_util.file_lock(self.lock_path):
            state = self._load_unlocked()
            raw = state["items"].get(key)
            item = WakeItem.from_dict(raw) if raw else WakeItem(
                target=target, event_id=event_id, scope=scope,
                created_at=now)
            if item.phase in TERMINAL_PHASES:
                return None
            lease = dict(item.lease or {})
            expires_at = float(lease.get("expires_at") or 0)
            held_by = str(lease.get("owner") or "")
            epoch = int(lease.get("epoch") or 0)
            if held_by and expires_at > now and held_by != owner:
                return None
            if held_by and expires_at <= now:
                epoch += 1
            elif held_by != owner:
                epoch = epoch or 0
            lease = {"owner": owner, "expires_at": now + self.lease_seconds,
                     "epoch": epoch}
            item.lease = lease
            item.injecting_at = now
            item.last_attempt_at = now
            if not item.created_at:
                item.created_at = now
            if not item.target:
                item.target = target
            if not item.event_id:
                item.event_id = event_id
            if not item.scope:
                item.scope = scope
            state["items"][key] = item.to_dict()
            self._save_unlocked(state)
        return Lease(key=key, owner=owner, epoch=epoch,
                     expires_at=now + self.lease_seconds, injecting_at=now)

    def settle(self, key: str, lease: Lease, outcome: str, *,
               channel: str | None = None, now: float | None = None) -> bool:
        """仅在 epoch 与 injecting_at 匹配时落盘；否则丢弃并审计。"""
        now = self.clock() if now is None else float(now)
        with crew_util.file_lock(self.lock_path):
            state = self._load_unlocked()
            raw = state["items"].get(key)
            if raw is None:
                return False
            item = WakeItem.from_dict(raw)
            lease_now = dict(item.lease or {})
            if (int(lease_now.get("epoch") or 0) != int(lease.epoch)
                    or float(item.injecting_at or 0) != float(lease.injecting_at)):
                self._audit_event("wake-lease-lost", target=item.target,
                                  event_id=item.event_id, channel=channel,
                                  expected_epoch=lease.epoch,
                                  actual_epoch=lease_now.get("epoch"))
                return False
            item.lease = {"owner": "", "expires_at": 0,
                          "epoch": int(lease.epoch)}
            item.last_attempt_at = now
            if channel and channel not in item.channels_tried:
                item.channels_tried.append(channel)
            if outcome == "delivered":
                item.phase = "resolved"
                item.delivered_at = now
                item.delivered_channel = channel
                item.delivered_outcome = "delivered"
                item.next_attempt_at = 0
            elif outcome == "not_delivered":
                item.phase = "retry" if item.phase not in TERMINAL_PHASES else item.phase
                item.next_attempt_at = item.next_attempt_at or (
                    now + _backoff(item.attempts + 1, self.backoff_base,
                                   self.backoff_cap))
            elif outcome == "unknown":
                item.consumed_unknown = True
                item.phase = "retry"
            elif outcome in ("inbox", "notify"):
                item.phase = "resolved"
                item.delivered_at = now
                item.delivered_channel = channel
                item.delivered_outcome = outcome
                item.next_attempt_at = 0
            state["items"][key] = item.to_dict()
            self._save_unlocked(state)
        self._audit_event("wake-settle", target=item.target,
                          event_id=item.event_id, channel=channel,
                          outcome=outcome, lease_epoch=lease.epoch)
        return True

    # --- ack / dismiss / 告警 ---
    def acknowledge(self, key: str, by: str, *,
                    now: float | None = None) -> bool:
        now = self.clock() if now is None else float(now)
        with crew_util.file_lock(self.lock_path):
            state = self._load_unlocked()
            raw = state["items"].get(key)
            if raw is None:
                return False
            item = WakeItem.from_dict(raw)
            item.ack_at = now
            if item.phase in ("escalated", "ack_stale"):
                item.phase = "acknowledged"
            state["items"][key] = item.to_dict()
            self._save_unlocked(state)
        self._audit_event("wake-ack", target=item.target,
                          event_id=item.event_id, by=by)
        return True

    def dismiss(self, key: str, reason: str, by: str, *,
                now: float | None = None) -> bool:
        now = self.clock() if now is None else float(now)
        with crew_util.file_lock(self.lock_path):
            state = self._load_unlocked()
            raw = state["items"].get(key)
            if raw is None:
                return False
            item = WakeItem.from_dict(raw)
            item.phase = "resolved"
            item.dismissed_at = now
            item.delivered_at = now
            item.delivered_outcome = "dismissed"
            item.last_reason = reason
            item.delivery = dict(item.delivery or {})
            item.delivery.update({"dismissed_by": by, "dismiss_reason": reason})
            item.next_attempt_at = 0
            state["items"][key] = item.to_dict()
            self._save_unlocked(state)
        self._audit_event("wake-dismiss", target=item.target,
                          event_id=item.event_id, by=by, reason=reason)
        return True

    def pending_acks(self) -> list[dict]:
        state = self.load()
        result = []
        for key, raw in state["items"].items():
            if not isinstance(raw, dict):
                continue
            if raw.get("phase") in ("escalated", "ack_stale") and raw.get("ack_required"):
                result.append({
                    "key": key, "target": raw.get("target", ""),
                    "event_id": raw.get("event_id", ""),
                    "reason_code": raw.get("last_reason", ""),
                    "phase": raw.get("phase", ""),
                    "age_s": (self.clock() - raw["escalated_at"]
                              if raw.get("escalated_at") else None),
                    "ack_required": True,
                })
        return result

    def ack_reminder(self, key: str, *, interval: float = 1800,
                     max_reminders: int = 2,
                     now: float | None = None) -> str | None:
        """无 ack 每 interval 重发，最多 max 次，之后转 `ack_stale`。"""
        now = self.clock() if now is None else float(now)
        with crew_util.file_lock(self.lock_path):
            state = self._load_unlocked()
            raw = state["items"].get(key)
            if raw is None or not raw.get("ack_required"):
                return None
            item = WakeItem.from_dict(raw)
            if item.ack_at:
                return "acked"
            if item.phase not in ("escalated", "ack_stale"):
                return None
            delivery = dict(item.delivery or {})
            reminders = int(delivery.get("ack_reminders") or 0)
            last_at = float(item.notified_at or item.escalated_at or 0)
            if now - last_at < float(interval):
                return None
            if reminders >= int(max_reminders):
                item.phase = "ack_stale"
                state["items"][key] = item.to_dict()
                self._save_unlocked(state)
                action = "ack_stale"
            else:
                delivery["ack_reminders"] = reminders + 1
                item.delivery = delivery
                item.notified_at = now
                state["items"][key] = item.to_dict()
                self._save_unlocked(state)
                action = "resend"
        self._audit_event("wake-ack-reminder", action=action, key=key)
        return action

    # --- supersede ---
    def supersede(self, target: str, new_key: str, *, scope: str = "episode",
                  new_event_id: str = "", new_reason: str = "",
                  now: float | None = None) -> dict:
        """旧 episode 全量 superseded；返回给新项的继承补丁（§4.5）。"""
        now = self.clock() if now is None else float(now)
        inherited: dict = {
            "first_blocked_at": 0,
            "first_failure_at": 0,
            "inherited_attempts": 0,
            "inherited_clear_failures": 0,
        }

        def earliest(current: float, value: float) -> float:
            if not value:
                return current
            if not current:
                return value
            return min(current, value)
        old_keys: list[str] = []
        with crew_util.file_lock(self.lock_path):
            state = self._load_unlocked()
            for key, raw in list(state["items"].items()):
                if key == new_key or not isinstance(raw, dict):
                    continue
                item = WakeItem.from_dict(raw)
                if item.target != target or item.scope != scope:
                    continue
                if item.phase not in ACTIVE_PHASES:
                    continue
                old_keys.append(key)
                inherited["first_blocked_at"] = earliest(
                    inherited["first_blocked_at"], float(item.first_blocked_at or 0))
                inherited["first_failure_at"] = earliest(
                    inherited["first_failure_at"], float(item.first_failure_at or 0))
                inherited["inherited_attempts"] = max(
                    inherited["inherited_attempts"], int(item.attempts or 0))
                inherited["inherited_clear_failures"] = max(
                    inherited["inherited_clear_failures"],
                    int(item.clear_failures or 0))
                item.phase = "superseded"
                item.superseded_by = new_key
                item.next_attempt_at = 0
                state["items"][key] = item.to_dict()
            raw_new = state["items"].get(new_key)
            new_item = (WakeItem.from_dict(raw_new) if raw_new
                        else WakeItem(target=target, event_id=new_event_id,
                                      reason=new_reason, scope=scope,
                                      created_at=now))
            if new_item.phase not in TERMINAL_PHASES:
                new_item.phase = "pending"
            for name in ("first_blocked_at", "first_failure_at",
                         "inherited_attempts", "inherited_clear_failures"):
                if inherited[name]:
                    setattr(new_item, name, inherited[name])
            # attempts/通知/ack 不继承（R3-5）。
            new_item.attempts = int(new_item.attempts or 0)
            state["items"][new_key] = new_item.to_dict()
            self._save_unlocked(state)
        for old_key in old_keys:
            self._audit_event("wake-supersede", target=target,
                              old_key=old_key, new_key=new_key, scope=scope)
        return inherited

    # --- 通知合并 ---
    def note_notification(self, target: str, reason_code: str, *,
                          now: float | None = None,
                          window: float = 600) -> dict:
        now = self.clock() if now is None else float(now)
        merge_key = f"{target}|{reason_code}"
        with crew_util.file_lock(self.lock_path):
            state = self._load_unlocked()
            merge = state["meta"].setdefault("notify_merge", {})
            entry = dict(merge.get(merge_key) or {})
            start = float(entry.get("window_start") or 0)
            if not start or now - start >= float(window):
                entry = {"window_start": now, "count": 0, "oldest_age": 0}
            entry["count"] = int(entry.get("count") or 0) + 1
            entry["oldest_age"] = now - float(entry["window_start"])
            entry["last_notified_at"] = now
            merge[merge_key] = entry
            self._save_unlocked(state)
        return {"merged": entry["count"] > 1, **entry}

    def captain_hour_allows(self, *, now: float | None = None,
                            limit: int = 6) -> bool:
        now = self.clock() if now is None else float(now)
        with crew_util.file_lock(self.lock_path):
            state = self._load_unlocked()
            hour = dict(state["meta"].get("captain_hour") or {})
            start = float(hour.get("hour_start") or 0)
            count = int(hour.get("count") or 0)
            if not start or now - start >= 3600:
                count = 0
                hour = {"hour_start": now, "count": 0}
            allowed = count < int(limit)
            if allowed:
                hour["count"] = count + 1
            state["meta"]["captain_hour"] = hour
            self._save_unlocked(state)
        return allowed

    # --- 审计 ---
    def record_decision(self, decision: WakeDecision) -> None:
        self._append_audit(decision.audit_record())

    def _audit_event(self, kind: str, **fields) -> None:
        record = {"ts": self.clock(), "kind": kind}
        record.update(fields)
        self._append_audit(record)

    def _append_audit(self, record: dict) -> None:
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with open(self.audit_path, "a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())
