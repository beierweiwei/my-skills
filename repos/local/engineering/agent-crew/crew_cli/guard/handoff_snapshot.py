#!/usr/bin/env python3
"""CTX-HANDOFF 快照模型：字段/体积校验、渲染、解析（单一实现）。

被 `crew_handoff.py` 复用并原样再导出；本模块不读外部状态、不写文件。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

SNAPSHOT_NAME = "handoff-state.md"
SNAPSHOT_MAX_BYTES = 8192       # 设计 §3.1 文件上限
SNAPSHOT_RENDER_MAX = 5120      # 单流首报读取上限（生成即控，避免读时截断）
DEGRADED_TTL_SECONDS = 7200

FIELD_LIMITS = {
    "goal": 200,
    "phase": 100,
    "next_step": 300,
    "history": 200,
    "process_index": 200,
}
LIST_LIMITS = {
    "decisions": 8,
    "deviation": 5,
    "pending_receipts": 10,
    "pending_notifications": 5,
    "evidence": 8,
    "occupancy": 8,
    "acceptance": 5,
    "running_agents": 10,
    "risks": 5,
}
LIST_ITEM_MAX = 300
REQUIRED_FIELDS = (
    "flow", "goal", "phase", "next_step", "decisions", "timestamps",
    "pending_receipts", "evidence", "acceptance", "history", "process_index",
)


class HandoffStateError(ValueError):
    """快照字段/体积校验失败。"""


def utc_now() -> datetime:
    return datetime.now(UTC)


def iso(value: datetime) -> str:
    return value.astimezone(UTC).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z")


def parse_iso(text: str) -> datetime | None:
    value = str(text or "").strip()
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def clip(text: object, limit: int) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 1)] + "…"


def text_bytes(text: str) -> int:
    return len(text.encode("utf-8"))


def validate_fields(fields: dict) -> None:  # noqa: C901, PLR0912
    if not isinstance(fields, dict):
        raise HandoffStateError("快照字段必须是对象")
    missing = [name for name in REQUIRED_FIELDS if name not in fields]
    if missing:
        raise HandoffStateError(f"快照缺必填字段：{', '.join(missing)}")
    for name, limit in FIELD_LIMITS.items():
        value = fields.get(name, "")
        if not isinstance(value, str) or len(value) > limit:
            raise HandoffStateError(f"{name} 须为 ≤{limit} 字符字符串")
    for name, limit in LIST_LIMITS.items():
        value = fields.get(name, [])
        if not isinstance(value, list) or len(value) > limit:
            raise HandoffStateError(f"{name} 须为 ≤{limit} 项数组")
        for item in value:
            if isinstance(item, str):
                if len(item) > LIST_ITEM_MAX:
                    raise HandoffStateError(
                        f"{name} 单项须 ≤{LIST_ITEM_MAX} 字符")
            elif not isinstance(item, dict):
                raise HandoffStateError(f"{name} 项须为字符串或对象")
    stamps = fields.get("timestamps")
    if not isinstance(stamps, dict):
        raise HandoffStateError("timestamps 必须是对象")
    for key in ("last_business_at", "snapshot_at", "next_check_at"):
        if parse_iso(stamps.get(key, "")) is None:
            raise HandoffStateError(f"timestamps.{key} 须为 ISO-8601 UTC")
    for row in fields.get("pending_receipts", []):
        if not isinstance(row, dict) or not row.get("id") or not row.get("status"):
            raise HandoffStateError("pending_receipts 项须含 id/status")
        if not isinstance(row.get("required"), bool):
            raise HandoffStateError("pending_receipts.required 须为布尔")
    for row in fields.get("pending_notifications", []):
        if not isinstance(row, dict) or not row.get("id"):
            raise HandoffStateError("pending_notifications 项须含 id")
    runtime = fields.get("runtime")
    if runtime is not None:
        if not isinstance(runtime, dict):
            raise HandoffStateError("runtime 必须是对象")
        for key in ("checked_at", "source_digest", "sources"):
            if not isinstance(runtime.get(key), str) or not runtime.get(key):
                raise HandoffStateError(f"runtime.{key} 须为非空字符串")
        if parse_iso(runtime.get("checked_at")) is None:
            raise HandoffStateError("runtime.checked_at 须为 ISO-8601 UTC")


def _body(fields: dict, recent: list[str], captain: list[str]) -> str:
    """快照 body：只留进展与指针；next_step/证据/验收以 frontmatter 为准。"""
    lines = ["## 当前进展"]
    lines += [f"- {clip(line, 200)}" for line in recent[:2]] or ["- —"]
    lines.append("## 待回执与待 Captain")
    pending = [row for row in fields["pending_receipts"]
               if str(row.get("status") or "").lower() != "processed"]
    lines += [f"- {row['status']} {row['id']}（required={row['required']}）"
              for row in pending[:3]] or ["- 无"]
    lines += [f"- {clip(line, 200)}" for line in captain[:2]] or ["- 无"]
    lines.append("## 指针")
    lines.append("- next_step / evidence / acceptance / runtime（来源与指纹）见 frontmatter；"
                 "补查仅用 `crew ops handoff status --json`。")
    return "\n".join(lines)


def render_snapshot(fields: dict, *, recent: list[str] | None = None,
                    captain: list[str] | None = None,
                    max_bytes: int = SNAPSHOT_RENDER_MAX) -> str:
    front = json.dumps(fields, ensure_ascii=False, indent=2, sort_keys=True)
    body = _body(fields, recent or [], captain or [])
    text = f"---\n{front}\n---\n\n{body}\n"
    if text_bytes(text) > max_bytes:
        raise HandoffStateError(
            f"快照 {text_bytes(text)}B 超首报读取上限 {max_bytes}B；"
            f"先删指针/缩短字段（文件硬上限 {SNAPSHOT_MAX_BYTES}B）")
    return text


def compact_fields(fields: dict) -> dict:
    """多流快照压缩：保留必填字段，裁掉大列表与长指针，确保 ≤2KB 读帽。"""
    compact = dict(fields)
    compact["goal"] = clip(fields.get("goal"), 80)
    compact["phase"] = clip(fields.get("phase"), 40)
    compact["next_step"] = clip(fields.get("next_step"), 150)
    compact["history"] = clip(fields.get("history"), 80)
    compact["process_index"] = clip(fields.get("process_index"), 80)
    compact["decisions"] = [clip(item, 60) for item in
                            (fields.get("decisions") or [])[:2]]
    compact["deviation"] = []
    compact["evidence"] = [clip(item, 60) for item in
                           (fields.get("evidence") or [])[:1]]
    compact["acceptance"] = [clip(item, 60) for item in
                             (fields.get("acceptance") or [])[:1]]
    compact["occupancy"] = []
    compact["running_agents"] = [
        clip(item, 80) for item in (fields.get("running_agents") or [])[:3]]
    compact["risks"] = []
    compact["pending_receipts"] = [
        {"id": clip(row.get("id"), 48), "status": clip(row.get("status"), 16),
         "required": bool(row.get("required")),
         "task": clip(row.get("task"), 40), "age_min": row.get("age_min")}
        for row in (fields.get("pending_receipts") or [])[:3]
        if isinstance(row, dict)]
    compact["pending_notifications"] = [
        {"id": clip(row.get("id"), 48), "from": clip(row.get("from"), 24),
         "age_min": row.get("age_min")}
        for row in (fields.get("pending_notifications") or [])[:2]
        if isinstance(row, dict)]
    validate_fields(compact)
    return compact


def shrink_fields(fields: dict, level: int) -> dict:
    """分层截断：先砍大列表，再压短字段（预算内保住必填与指纹）。"""
    out = dict(fields)
    steps = (
        (5, 5, 2, 4, 4, 3, 3),
        (3, 3, 1, 2, 2, 1, 1),
        (1, 1, 0, 1, 1, 0, 0),
        (0, 0, 0, 0, 1, 0, 0),
        (0, 0, 0, 0, 0, 0, 0),
    )
    w, r, n, d, e, a, v = steps[min(level - 1, len(steps) - 1)]
    out["running_agents"] = list(out.get("running_agents") or [])[:w]
    out["pending_receipts"] = list(out.get("pending_receipts") or [])[:r]
    out["pending_notifications"] = list(out.get("pending_notifications") or [])[:n]
    out["decisions"] = list(out.get("decisions") or [])[:d]
    out["evidence"] = list(out.get("evidence") or [])[:e]
    out["acceptance"] = list(out.get("acceptance") or [])[:a]
    out["deviation"] = list(out.get("deviation") or [])[:v]
    out["risks"] = list(out.get("risks") or [])[:min(v, 2)]
    out["occupancy"] = list(out.get("occupancy") or [])[:min(v, 2)]
    if level >= 4:
        out["next_step"] = clip(out.get("next_step"), 160)
        out["goal"] = clip(out.get("goal"), 100)
        out["phase"] = clip(out.get("phase"), 60)
        out["history"] = clip(out.get("history"), 120)
        out["process_index"] = clip(out.get("process_index"), 100)
    return out


def render_fitted(fields: dict, *, max_bytes: int, recent: list[str],
                   captain: list[str]) -> tuple[dict, str]:
    current = dict(fields)
    for level in range(6):
        if level:
            current = shrink_fields(current, level)
        try:
            text = render_snapshot(current, recent=recent, captain=captain,
                                   max_bytes=max_bytes)
            validate_fields(current)
            return current, text
        except HandoffStateError:
            continue
    raise HandoffStateError(f"快照无法压入 {max_bytes}B")


def render_for_flow(fields: dict, *, recent: list[str], captain: list[str],
                     multi: bool, render_cap: int) -> tuple[dict, str]:
    if not multi:
        return render_fitted(fields, max_bytes=render_cap, recent=recent,
                              captain=captain)
    try:
        text = render_snapshot(fields, recent=recent, captain=captain,
                               max_bytes=render_cap)
        validate_fields(fields)
        return fields, text
    except HandoffStateError:
        compact = compact_fields(fields)
        return render_fitted(compact, max_bytes=render_cap, recent=[],
                              captain=[])



def parse_snapshot(text: str) -> tuple[dict | None, str]:
    if not text.startswith("---\n"):
        return None, text
    end = text.find("\n---", 4)
    if end < 0:
        return None, text
    raw = text[4:end]
    body = text[end + 4:].lstrip("\n")
    try:
        fields = json.loads(raw)
    except ValueError:
        return None, body
    return (fields if isinstance(fields, dict) else None), body


def validate_snapshot(fields: dict | None, *, now: datetime | None = None) -> list[str]:
    """返回失效原因；空列表表示有效（TTL 2h 且 snapshot_at ≥ last_business_at）。"""
    if not fields:
        return ["snapshot-missing"]
    try:
        validate_fields(fields)
    except HandoffStateError as exc:
        return [f"snapshot-invalid:{exc}"]
    now = now or utc_now()
    stamps = fields["timestamps"]
    snapshot_at = parse_iso(stamps["snapshot_at"])
    last_business = parse_iso(stamps["last_business_at"])
    if snapshot_at is None or last_business is None:
        return ["snapshot-invalid:timestamps"]
    if snapshot_at < last_business:
        return ["snapshot-stale:snapshot_at<last_business_at"]
    if (now - snapshot_at).total_seconds() > DEGRADED_TTL_SECONDS:
        return ["snapshot-stale:ttl>2h"]
    return []
