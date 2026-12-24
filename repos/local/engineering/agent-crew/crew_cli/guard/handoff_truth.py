#!/usr/bin/env python3
"""交接快照真源派生（T343）：活跃工位/占用/待处置回执与通知摘要 + 来源指纹。

只读现场（plan/inbox/registry/occupancy/`workers.collect`）；不写文件、不造状态。
`crew handoff write` / guard 交接与 `crew ops handoff status` 共用本模块。
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

from ..core import paths as crew_paths
from ..core import util as crew_util
from . import workers as crew_workers

RECENT_RECEIPT_HOURS = 24
RECENT_NOTIFICATION_HOURS = 48
MAX_WORKER_ROWS = 10
MAX_RECEIPT_ROWS = 10
MAX_NOTIFICATION_ROWS = 5
MAX_OCCUPANCY_ROWS = 8
MAX_FRESH_SCAN = 200
LIST_TEXT_MAX = 160
PREVIEW_MAX = 80
BLOCKING_STATUSES = ("blocked", "captain")
SOURCES_NOTE = "plan+workers+receipts+notifications"


def _clip(text: object, limit: int) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: max(0, limit - 1)] + "…"


def _crew_dir(root: Path) -> Path:
    try:
        return crew_paths.crew_dir(root)
    except crew_paths.CrewPathsError:
        return Path(root) / ".crew"


def parse_ts(text: object) -> datetime | None:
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


def _age_min(stamp: datetime | None, now: datetime) -> int | None:
    if stamp is None:
        return None
    return max(0, int((now - stamp).total_seconds() // 60))


def _mtime(path: Path) -> datetime | None:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
    except OSError:
        return None


def _read_ids(crew_dir: Path) -> set[str]:
    try:
        data = json.loads(
            (crew_dir / "inbox-read-cursor.json").read_text(encoding="utf-8"))
        read = data.get("read") if isinstance(data, dict) else None
        return {str(key) for key in read} if isinstance(read, dict) else set()
    except (OSError, ValueError):
        return set()


def _is_fresh(stamp: datetime | None, now: datetime, hours: int) -> bool:
    if stamp is None:
        return False
    return (now - stamp).total_seconds() <= hours * 3600


def _epoch(text: object) -> float:
    stamp = parse_ts(text)
    return stamp.timestamp() if stamp else 0.0


def _receipt_row(data: dict, rid: str, now: datetime) -> dict:
    status = str(data.get("status") or "")
    blocking = status in BLOCKING_STATUSES
    stamp = parse_ts(data.get("ts"))
    return {
        "id": rid,
        "status": status or "?",
        "required": bool(
            data.get("required") or data.get("receipt_required") or blocking),
        "ts": str(data.get("ts") or ""),
        "task": _clip(data.get("task"), 80),
        "age_min": _age_min(stamp, now),
        "_blocking": blocking,
    }


def _note_row(data: dict, path: Path, now: datetime) -> dict:
    return {
        "id": str(data.get("notification_id") or path.stem),
        "from": _clip(data.get("from"), 40),
        "ts": str(data.get("ts") or ""),
        "age_min": _age_min(parse_ts(data.get("ts")) or _mtime(path), now),
        "preview": _clip(data.get("message"), PREVIEW_MAX),
    }


def _scan_notification(path: Path, data: dict, now: datetime, state: dict) -> None:
    if str(data.get("status") or "").strip().lower() != "pending":
        return
    state["counts"]["pending_notifications"] += 1
    row = _note_row(data, path, now)
    state["all_notes"].append(row)
    stamp = parse_ts(data.get("ts")) or _mtime(path)
    if _is_fresh(stamp, now, RECENT_NOTIFICATION_HOURS):
        state["notes"].append(row)


def _scan_receipt(path: Path, data: dict, now: datetime, read_ids: set[str],  # noqa: PLR0913
                  state: dict, hours: int) -> None:
    rid = str(data.get("receipt_id") or "")
    if not rid:
        return
    status = str(data.get("status") or "")
    blocking = status in BLOCKING_STATUSES
    unread = rid not in read_ids
    required = bool(data.get("required") or data.get("receipt_required"))
    if not (unread or blocking or required):
        return
    counts = state["counts"]
    counts["actionable"] += 1
    counts["unread"] += int(unread)
    counts["blocking"] += int(blocking)
    row = _receipt_row(data, rid, now)
    state["all_receipts"].append(row)
    stamp = parse_ts(data.get("ts")) or _mtime(path)
    if _is_fresh(stamp, now, hours):
        state["receipts"].append(row)


def scan_inbox(root: Path, now: datetime, *,
               hours: int = RECENT_RECEIPT_HOURS) -> dict:
    """一次扫描 inbox：近期可处置回执/通知（有界）+ 聚合计数。"""
    crew_dir = _crew_dir(root)
    read_ids = _read_ids(crew_dir)
    state = {"receipts": [], "notes": [], "all_receipts": [], "all_notes": [],
             "counts": {"actionable": 0, "unread": 0, "blocking": 0,
                        "pending_notifications": 0}}
    try:
        paths = sorted((crew_dir / "inbox").glob("*.json"))
    except OSError:
        paths = []
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        if data.get("kind") == "notification":
            _scan_notification(path, data, now, state)
        else:
            _scan_receipt(path, data, now, read_ids, state, hours)
    def order(row: dict) -> float:
        return -_epoch(row["ts"])

    receipts = sorted(state["receipts"], key=order)
    counts = state["counts"]
    if not receipts and 0 < len(state["all_receipts"]) <= MAX_FRESH_SCAN:
        receipts = sorted(state["all_receipts"], key=order)
        counts["fresh_receipts"] = len(receipts)
    notes = sorted(state["notes"], key=lambda row: -_epoch(row["ts"]))
    if not notes and 0 < len(state["all_notes"]) <= 5:
        notes = sorted(state["all_notes"], key=lambda row: -_epoch(row["ts"]))
        counts["fresh_notifications"] = len(notes)
    counts.setdefault("fresh_receipts", len(receipts))
    counts["older_actionable"] = max(0, counts["actionable"] - len(receipts))
    counts.setdefault("fresh_notifications", len(notes))
    counts["older_notifications"] = max(
        0, counts["pending_notifications"] - len(notes))
    return {"receipts": receipts[:MAX_FRESH_SCAN],
            "notifications": notes[:MAX_FRESH_SCAN],
            "counts": counts}


def public_receipt(row: dict) -> dict:
    return {key: row.get(key) for key in
            ("id", "status", "required", "ts", "task", "age_min")}


def public_notification(row: dict) -> dict:
    return {key: row.get(key) for key in
            ("id", "from", "ts", "age_min", "preview")}


def belongs_to_flow(row: dict, flow: str, plan_rel: str = "") -> bool:
    task = str(row.get("task") or "").strip("/")
    if not task:
        return True
    if task == flow or task.startswith(flow + "/"):
        return True
    return bool(plan_rel) and (
        task == plan_rel or task.startswith(plan_rel + "/"))


def _attributed_anywhere(task: object, active_flows: list[str]) -> bool:
    value = str(task or "").strip("/")
    if not value:
        return False
    return any(value == flow or value.startswith(flow + "/")
               for flow in active_flows)


def select_receipts(receipts: list[dict], *, flow: str, plan_rel: str = "",  # noqa: PLR0913
                    active_flows: list[str] | None = None, include_global: bool = False,
                    limit: int = MAX_RECEIPT_ROWS) -> list[dict]:
    flows = active_flows or ([flow] if flow else [])
    chosen: list[dict] = []
    for row in receipts:
        if belongs_to_flow(row, flow, plan_rel):
            chosen.append(row)
        elif include_global and not _attributed_anywhere(row.get("task"), flows):
            chosen.append(row)
    return [public_receipt(row) for row in chosen[:limit]]


def select_notifications(notes: list[dict], *, include: bool,
                         limit: int = MAX_NOTIFICATION_ROWS) -> list[dict]:
    if not include:
        return []
    return [public_notification(row) for row in notes[:limit]]


def _has_worker_sources(crew_dir: Path) -> bool:
    try:
        registry = json.loads(
            (crew_dir / "dispatch-agents.json").read_text(encoding="utf-8"))
        if isinstance(registry, dict) and registry:
            return True
    except (OSError, ValueError):
        pass
    for name in ("runs", "prompt-queue"):
        try:
            if any((crew_dir / name).iterdir()):
                return True
        except OSError:
            continue
    return False


def _worker_row(worker: dict, registry: dict) -> str:
    name = str(worker.get("name") or "?")
    info = registry.get(name)
    info = info if isinstance(info, dict) else {}
    task = str(info.get("task") or "—")
    owner = str(info.get("owner") or info.get("work_slot") or name)
    reasons = ",".join(worker.get("reasons") or [])
    return _clip(
        f"{name}[{worker.get('role') or '?'}] "
        f"{worker.get('agent_status') or '?'} task={task} owner={owner} "
        f"reasons={reasons}", LIST_TEXT_MAX)


def collect_active_workers(root: Path, *, collector=None) -> dict:
    """活跃工位/任务行（复用 `workers.collect` 唯一在跑口径；排除 idle 噪声）。"""
    crew_dir = _crew_dir(root)
    if collector is None and not _has_worker_sources(crew_dir):
        return {"rows": [], "active_count": 0, "unknown": False}
    collect = collector or crew_workers.collect
    try:
        result = collect(root)
    except Exception:  # noqa: BLE001 - 交接派生降级
        return {"rows": [], "active_count": 0, "unknown": True}
    registry = crew_workers.load_registry(crew_dir)
    rows = [_worker_row(worker, registry)
            for worker in result.get("workers") or [] if worker.get("active")]
    for run in result.get("claudeRuns") or []:
        if run.get("merged_into_station"):
            continue
        rows.append(_clip(
            f"run:{run.get('role') or '?'} pid={run.get('pid')} "
            f"started={run.get('started_at') or '?'}", LIST_TEXT_MAX))
    return {"rows": rows[:MAX_WORKER_ROWS],
            "active_count": int(result.get("active_count") or 0),
            "unknown": not result.get("agents_ok", True)
            or bool(result.get("runs_unknown"))}


def occupancy_rows(root: Path, *, limit: int = MAX_OCCUPANCY_ROWS) -> list[str]:
    held = crew_util.occupancy_holders(_crew_dir(root))
    rows = [_clip(f"{path} owner={owner}", LIST_TEXT_MAX)
            for path, owner in sorted(held.items())]
    return rows[:limit]


def latest_activity(inbox: dict) -> datetime | None:
    stamps = [parse_ts(row.get("ts"))
              for row in (inbox.get("receipts") or [])
              + (inbox.get("notifications") or [])]
    valid = [stamp for stamp in stamps if stamp is not None]
    return max(valid) if valid else None


def truth_payload(*, flow: str, phase: str, next_step: str,  # noqa: PLR0913
                  workers: list[str], receipts: list[dict],
                  notifications: list[dict]) -> dict:
    return {
        "flow": flow,
        "phase": phase,
        "next_step": next_step,
        "workers": list(workers),
        "receipts": [[row["id"], row["status"], row.get("task", "")]
                     for row in receipts],
        "notifications": [row["id"] for row in notifications],
    }


def source_digest(payload: dict) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _iso(stamp: datetime) -> str:
    return stamp.astimezone(UTC).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z")


def _snapshot_rows(root: Path, now: datetime) -> list[dict]:
    from .handoff_snapshot import parse_snapshot, validate_snapshot
    rows: list[dict] = []
    planning = Path(root) / ".planning"
    try:
        paths = sorted(planning.glob("*/handoff-state.md"))
    except OSError:
        paths = []
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        fields, _body = parse_snapshot(text)
        issues = validate_snapshot(fields, now=now)
        stamps = (fields or {}).get("timestamps") or {}
        rows.append({
            "flow": path.parent.name,
            "snapshot_at": str(stamps.get("snapshot_at") or ""),
            "source_digest": str(((fields or {}).get("runtime") or {}).get(
                "source_digest") or ""),
            "valid": not issues,
            "issues": issues,
        })
    return rows


def status_summary(root: Path, *, flow: str | None = None,
                   now: datetime | None = None, collector=None) -> dict:
    """`crew ops handoff status --json`：固定短命令的运行态摘要。"""
    now = now or datetime.now(UTC)
    inbox = scan_inbox(root, now)
    counts = dict(inbox["counts"])
    receipts = select_receipts(
        inbox["receipts"], flow=flow or "", active_flows=[flow] if flow else [],
        include_global=True)
    if not flow:
        receipts = [public_receipt(row) for row in inbox["receipts"][:MAX_RECEIPT_ROWS]]
    workers = collect_active_workers(root, collector=collector)
    notes = inbox["notifications"]
    note_rows = [public_notification(row) for row in notes[:3]]
    return {
        "checked_at": _iso(now),
        "active_workers": workers["rows"],
        "active_worker_count": workers["active_count"],
        "workers_unknown": bool(workers.get("unknown")),
        "occupancy": occupancy_rows(root),
        "pending_receipts": receipts,
        "receipts_counts": counts,
        "pending_notifications": note_rows,
        "notifications_total": counts["pending_notifications"],
        "snapshots": _snapshot_rows(root, now),
    }


def drift_flows(root: Path, snapshots: list[dict], now: datetime) -> list[str]:
    """对比快照 runtime.source_digest 与当前真源派生指纹（无指纹旧快照跳过）。"""
    candidates = [snap for snap in snapshots
                  if isinstance(snap.get("fields"), dict)
                  and isinstance(snap["fields"].get("runtime"), dict)
                  and snap["fields"]["runtime"].get("source_digest")]
    if not candidates:
        return []
    from . import handoff_model as model
    try:
        streams, portfolio, cfg = model.load_context(root)
    except Exception:  # noqa: BLE001 - 派生失败不判漂移
        return []
    plans = {plan.path.parent.name: plan for _name, plan in streams}
    flows = [plan.path.parent.name for _name, plan in streams]
    primary = flows[0] if flows else ""
    inbox = scan_inbox(root, now)
    workers = collect_active_workers(root)
    occupancy = occupancy_rows(root)
    drifted: list[str] = []
    for snap in candidates:
        flow = snap.get("flow") or ""
        plan = plans.get(flow)
        if plan is None:
            continue
        fresh = model.build_snapshot(
            root, flow, plan, portfolio, cfg, now=now, inbox=inbox,
            workers=workers, occupancy=occupancy, active_flows=flows,
            include_global=(flow == primary))
        stored = snap["fields"]["runtime"].get("source_digest")
        if fresh["runtime"]["source_digest"] != stored:
            drifted.append(flow)
    return drifted


def apply_drift(root: Path, sel: dict, *, now: datetime,
                strict: bool) -> tuple[dict, list[str]]:
    from . import handoff_model as model
    drifted = drift_flows(root, sel["snapshots"], now)
    refreshed: list[str] = []
    if drifted and strict:
        try:
            result = model.write_all(root, now=now, only=drifted)
            if result.get("ok"):
                refreshed = list(drifted)
        except Exception:  # noqa: BLE001 - 刷新失败按残留漂移标 stale
            refreshed = []
        if refreshed:
            sel = model._pickup_selection(root, now)
            drifted = drift_flows(root, sel["snapshots"], now)
    for flow in drifted:
        issue = f"{flow}:snapshot-stale:source-drift"
        if issue not in sel["reasons"]:
            sel["reasons"].append(issue)
        if flow not in sel["degraded_flows"]:
            sel["degraded_flows"].append(flow)
    return sel, refreshed
