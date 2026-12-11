#!/usr/bin/env python3
"""crew_wake_store.py — T233 唤醒状态仓（wake-state.json v2）。

flock + lease/epoch CAS + fsync/rename 原子写 + `.bak`/rebuild 损坏恢复；
不 import herdr，不做注入；只有显式方法调用才读写磁盘。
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
from crew_wake_core import (  # noqa: E402
    ACTIVE_PHASES, STATE_VERSION, TERMINAL_PHASES, PendingView, WakeDecision,
    _backoff,
)

def audit_event(crew_path: str | Path, record: dict) -> None:
    """追加引擎审计（无正文）；唯一实现，失败静默。"""
    path = Path(crew_path) / "wake-decisions.jsonl"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
    except OSError:
        pass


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
    notify_count: int = 0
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

    def lock_held(self) -> bool:
        """探测 `wake-state.lock` 是否被持有（probe 自检/排障用）。"""
        return crew_util.lock_held(self.lock_path)[0]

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

    def apply_patches(self, patches: dict[str, dict], *,
                      now: float | None = None) -> int:
        """批量合并补丁：一次锁、一次落盘；返回更新条数。"""
        if not patches:
            return 0
        now = self.clock() if now is None else float(now)
        with crew_util.file_lock(self.lock_path):
            state = self._load_unlocked()
            for key, patch in patches.items():
                raw = state["items"].get(key)
                item = WakeItem.from_dict(raw) if raw else WakeItem()
                for name, value in (patch or {}).items():
                    if hasattr(item, name):
                        setattr(item, name, value)
                if not item.created_at:
                    item.created_at = now
                state["items"][key] = item.to_dict()
            self._save_unlocked(state)
        return len(patches)

    def upsert_items(self, items: dict[str, WakeItem]) -> int:
        """批量 upsert：一次锁、一次落盘。"""
        if not items:
            return 0
        with crew_util.file_lock(self.lock_path):
            state = self._load_unlocked()
            for key, item in items.items():
                state["items"][key] = item.to_dict()
            self._save_unlocked(state)
        return len(items)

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
    @staticmethod
    def _lease_signature(item: WakeItem) -> tuple:
        lease = dict(item.lease or {})
        return (str(lease.get("owner") or ""),
                float(lease.get("expires_at") or 0),
                int(lease.get("epoch") or 0),
                float(item.injecting_at or 0))

    def _grant_lease(self, item: WakeItem, owner: str, epoch: int,
                     now: float) -> Lease:
        item.lease = {"owner": owner,
                      "expires_at": now + self.lease_seconds,
                      "epoch": epoch}
        item.injecting_at = now
        item.last_attempt_at = now
        return Lease(key="", owner=owner, epoch=epoch,
                     expires_at=now + self.lease_seconds, injecting_at=now)

    @staticmethod
    def _run_probe(probe, key: str) -> str:
        """probe 必须在锁外执行且只读；异常按 unknown。"""
        try:
            result = str(probe(key) or "unknown").strip().lower()
        except Exception:  # noqa: BLE001 - probe 失败按 unknown
            return "unknown"
        return result if result in ("delivered", "not_delivered", "unknown") else "unknown"

    def _fill_item(self, item: WakeItem, target: str, event_id: str,
                   scope: str, now: float) -> None:
        if not item.created_at:
            item.created_at = now
        if not item.target:
            item.target = target
        if not item.event_id:
            item.event_id = event_id
        if not item.scope:
            item.scope = scope

    def acquire(self, key: str, owner: str, *, target: str = "",
                event_id: str = "", scope: str = "episode",
                now: float | None = None, probe=None) -> Lease | None:
        """获取 lease；接管过期 lease 时 `probe(key)` 在锁外执行（必须只读）。

        锁内只做快照/CAS/读写；probe 返回 delivered/not_delivered/unknown。
        """
        now = self.clock() if now is None else float(now)
        snapshot = None
        snapshot_epoch = 0
        with crew_util.file_lock(self.lock_path):
            state = self._load_unlocked()
            raw = state["items"].get(key)
            item = WakeItem.from_dict(raw) if raw else WakeItem(
                target=target, event_id=event_id, scope=scope,
                created_at=now)
            if item.phase in TERMINAL_PHASES:
                return None
            held_by, expires_at, epoch, _ = self._lease_signature(item)
            if held_by and expires_at > now and held_by != owner:
                return None
            takeover = bool(held_by and expires_at <= now)
            if not takeover:
                granted = self._grant_lease(item, owner, epoch, now)
                self._fill_item(item, target, event_id, scope, now)
                state["items"][key] = item.to_dict()
                self._save_unlocked(state)
                return Lease(key=key, owner=granted.owner,
                             epoch=granted.epoch,
                             expires_at=granted.expires_at,
                             injecting_at=granted.injecting_at)
            snapshot = self._lease_signature(item)
            snapshot_epoch = epoch
        probe_result = self._run_probe(probe, key) if probe is not None else None
        granted = None
        with crew_util.file_lock(self.lock_path):
            state = self._load_unlocked()
            raw = state["items"].get(key)
            if raw is None:
                return None
            item = WakeItem.from_dict(raw)
            if item.phase in TERMINAL_PHASES:
                return None
            if self._lease_signature(item) != snapshot:
                self._audit_event("wake-lease-race", key=key)
                return None
            epoch = snapshot_epoch + 1
            if probe_result == "delivered":
                item.phase = "resolved"
                item.delivered_at = now
                item.delivered_outcome = "probe-delivered"
                item.lease = {"owner": "", "expires_at": 0, "epoch": epoch}
                item.injecting_at = 0
            elif probe_result == "unknown":
                item.consumed_unknown = True
                item.phase = "retry"
                item.lease = {"owner": "", "expires_at": 0, "epoch": epoch}
                item.injecting_at = 0
                item.next_attempt_at = now + _backoff(
                    int(item.attempts or 0) + 1, self.backoff_base,
                    self.backoff_cap)
            else:
                lease = self._grant_lease(item, owner, epoch, now)
                granted = Lease(key=key, owner=lease.owner, epoch=lease.epoch,
                                expires_at=lease.expires_at,
                                injecting_at=lease.injecting_at)
            self._fill_item(item, target, event_id, scope, now)
            state["items"][key] = item.to_dict()
            self._save_unlocked(state)
        if probe_result:
            self._audit_event("wake-lease-probe", key=key,
                              result=probe_result)
        return granted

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
