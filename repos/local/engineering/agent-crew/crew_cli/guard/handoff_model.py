#!/usr/bin/env python3
"""CTX-HANDOFF S1：交接快照生成、首报定向读取与 degraded 记账（唯一实现）。

设计：`.planning/ctx-handoff/design.md` §3–§5；工单 `.planning/ctx-handoff/s1-order.md`。
约束：
- 快照是唯一交接状态源；单流 `.planning/<flow>/handoff-state.md`，多流索引
  `.planning/portfolio/handoff-state.md`（portfolio 仅 >1 活跃流时读取）。
- 首报读取预算：多流 ≤9728B（portfolio 2048 + 快照 2048×2 + 回执 3072 + ctx 512）；
  单流 ≤8704B（快照 5120 + 回执 3072 + ctx 512）；输出 ≤1024B。
- degraded 固定 `<crew-dir>/handoff-degraded.json`（flow→row，ISO 时间，flock+原子写），
  `record_degraded()` 是唯一写入者；连续 2 次/超 10 分钟仍无效 → fail-closed（S1 只观测）。
- 只读聚合 plan/inbox/guard，不复制业务原文；不产生第二套权威状态。
"""

from __future__ import annotations

import fnmatch
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ..core import paths as crew_paths
from ..core import util as crew_util
from . import handoff_truth as truth
from .handoff_snapshot import (
    FIELD_LIMITS,
    LIST_ITEM_MAX,
    LIST_LIMITS,
    REQUIRED_FIELDS,  # noqa: F401 - 供调用方/测试按 crew_handoff 统一取字段表
    SNAPSHOT_MAX_BYTES,
    SNAPSHOT_NAME,
    SNAPSHOT_RENDER_MAX,
    clip,
    iso,
    parse_iso,
    parse_snapshot,
    render_for_flow,
    text_bytes,
    utc_now,
    validate_fields,
    validate_snapshot,
)
from .handoff_snapshot import (
    HandoffStateError as HandoffStateError,
)
from .handoff_snapshot import (
    compact_fields as compact_fields,
)
from .handoff_snapshot import (
    render_snapshot as render_snapshot,
)

PORTFOLIO_INDEX_NAME = "handoff-state.md"
PORTFOLIO_MAX_BYTES = 4096
READ_SNAPSHOT_SINGLE = 5120
READ_SNAPSHOT_MULTI = 2048
READ_PORTFOLIO = 2048
READ_RECEIPT = 1024
READ_RECEIPTS_TOTAL = 3072
READ_CTX = 512
READ_MULTI_TOTAL = 9728
READ_SINGLE_TOTAL = 8704
DEGRADED_TOTAL = 8192
DEGRADED_FAIL_MINUTES = 10
DEGRADED_FILE = "handoff-degraded.json"
OBSERVE_FILE = "handoff-observe.jsonl"
DEFAULT_NEXT_CHECK_MINUTES = 15
DEGRADED_POINTER_MAX = 200
BLOCKING_STATUSES = ("blocked", "captain")
STATUS_RANK = {"blocked": 0, "captain": 1, "normal": 2}

# 配置默认值与 crew_config 保持同口径（测试可独立断言，不依赖配置加载顺序）。
CTX_GATE_DEFAULTS = {
    "ctxGate": "on",
    "ctxGateClaude": 30000,
    "ctxGateQoder": 40000,
    "ctxGateQoderInterim": 55000,
    "ctxGateMaxCommands": 2,
    "ctxGateMaxReadBytes": READ_MULTI_TOTAL,
    "ctxGateMaxReadBytesSingle": READ_SINGLE_TOTAL,
}



def _plan_status():
    """包内 plan 域模块（API 与旧 plan-status 单模块一致）。"""
    from .. import plan
    return plan


def _crew_msg():
    """包内 receipts.msg 域模块（API 与旧 crew-msg 单模块一致）。"""
    from ..receipts import msg
    return msg


def resolve_crew_dir(root: Path) -> Path:
    try:
        return crew_paths.crew_dir(root)
    except crew_paths.CrewPathsError:
        return Path(root) / ".crew"


def portfolio_dir(root: Path, cfg: dict | None = None) -> Path:
    rel = (cfg or {}).get("portfolioDir") if cfg else None
    if not rel:
        try:
            cfg_path = Path(root) / ".crew" / "orchestration.json"
            if not cfg_path.is_file():
                cfg_path = Path(root) / ".planning" / "orchestration.json"
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                rel = data.get("portfolioDir")
        except (OSError, ValueError):
            rel = None
    return Path(root) / str(rel or ".planning/portfolio").strip("/")


def snapshot_path(root: Path, flow: str) -> Path:
    return Path(root) / ".planning" / flow / SNAPSHOT_NAME


def portfolio_index_path(root: Path, cfg: dict | None = None) -> Path:
    return portfolio_dir(root, cfg) / PORTFOLIO_INDEX_NAME


def list_snapshot_flows(root: Path) -> list[str]:
    """活跃流快照目录名；排除 portfolio 索引本身（`*portfolio*` 与配置目录）。"""
    planning = Path(root) / ".planning"
    if not planning.is_dir():
        return []
    pdir = portfolio_dir(root)
    flows: list[str] = []
    for path in planning.glob(f"*/{SNAPSHOT_NAME}"):
        if not path.is_file():
            continue
        parent = path.parent
        if parent.resolve() == pdir.resolve():
            continue
        if fnmatch.fnmatch(parent.name, "*portfolio*"):
            continue
        flows.append(parent.name)
    return sorted(flows)


def load_context(root: Path) -> tuple[list, object | None, dict]:
    """返回 (活跃流 [(name, Plan)], portfolio Plan|None, cfg)；无 .planning 时为空。"""
    ps = _plan_status()
    cfg = ps.load_config(root)
    plans = ps.load_plans(root)
    pattern = cfg.get("portfolioMatch") or "*portfolio*"
    portfolio = next(
        (plan for plan in plans
         if fnmatch.fnmatch(plan.path.parent.name, pattern)), None)
    streams = ps._ordered_active_streams(plans, portfolio)
    return streams, portfolio, cfg


def _receipt_rows(root: Path, limit: int = 10) -> list[dict]:
    """近期待处置回执摘要（复用真源扫描；旧噪声只进聚合计数，不占列表）。"""
    try:
        inbox = truth.scan_inbox(root, utc_now())
    except Exception:  # noqa: BLE001 - 交接读取降级
        return []
    return truth.select_receipts(
        inbox["receipts"], flow="", active_flows=[], include_global=True,
        limit=limit)


def receipt_belongs(row: dict, flow: str, plan_rel: str = "") -> bool:
    """回执 task 归属：`flow/...` 或 `plan_rel` 前缀；空 task 视为全局。"""
    task = str(row.get("task") or "").strip("/")
    if not task:
        return True
    if task == flow or task.startswith(flow + "/"):
        return True
    return bool(plan_rel) and (task == plan_rel or task.startswith(plan_rel + "/"))


def _section_lines(plan, names: tuple[str, ...], limit: int) -> list[str]:
    for name in names:
        lines = plan.sections.get(name) or []
        items = [clip(line.strip().lstrip("-* ").strip(), LIST_ITEM_MAX)
                 for line in lines if line.strip() and not line.strip().startswith(">")]
        if items:
            return items[:limit]
    return []


def _process_index_conclusion(root: Path, flow: str) -> str:
    path = portfolio_dir(root) / "process-index.md"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "process-index 未提供（不阻断）"
    hits = [line.strip() for line in text.splitlines() if flow in line]
    if not hits:
        return f"未命中 {flow}（`{path.relative_to(root).as_posix()}`）"
    return clip(f"命中 {len(hits)} 行：{hits[0]}（`{path.relative_to(root).as_posix()}`）", 200)


def _history_conclusion(root: Path, plan, flow: str) -> str:
    ps = _plan_status()
    cfg = ps.load_config(root)
    try:
        progress = ps._recent_progress(ps._progress_path(root, cfg), count=2,
                                       by_time=True)
    except Exception:  # noqa: BLE001 - 历史结论降级
        progress = []
    parts = [clip(line, 80) for line in progress[:2] if line.strip()]
    tail = f"；详见 `{plan.rel}`" if getattr(plan, "rel", "") else ""
    return clip("最近：" + ("；".join(parts) if parts else "无进展记录") + tail, 200)


def _last_business_at(plan, now: datetime, extra: datetime | None = None) -> datetime:
    stamps = []
    try:
        stamps.append(datetime.fromtimestamp(plan.path.stat().st_mtime, tz=UTC))
    except OSError:
        pass
    if extra is not None:
        stamps.append(extra)
    if not stamps:
        return now
    return min(max(stamps), now)


def _plan_status_name(plan) -> str:
    text = plan.path.read_text(encoding="utf-8", errors="replace").lower()
    if "blocked" in text:
        return "blocked"
    return "normal"


def build_snapshot(root: Path, flow: str, plan, portfolio, cfg: dict,  # noqa: PLR0913
                   *, now: datetime | None = None,
                   history: str | None = None,
                   inbox: dict | None = None,
                   workers: dict | None = None,
                   occupancy: list[str] | None = None,
                   active_flows: list[str] | None = None,
                   include_global: bool = False,
                   collector=None) -> dict:
    """从真源现场聚合快照字段（plan/workers/占用/inbox；不复制业务正文）。"""
    ps = _plan_status()
    now = now or utc_now()
    inbox = inbox if inbox is not None else truth.scan_inbox(root, now)
    workers = workers if workers is not None else truth.collect_active_workers(
        root, collector=collector)
    occupancy = occupancy if occupancy is not None else truth.occupancy_rows(root)
    flows = active_flows or [flow]
    phase = clip(ps.current_phase(plan) if hasattr(ps, "current_phase") else
                 next((name for name, status in reversed(plan.phases)
                       if status != "complete"), ""), FIELD_LIMITS["phase"])
    next_step = clip(ps._next_step_pick(plan), FIELD_LIMITS["next_step"]) or "—"
    goal = clip(plan.title or flow, FIELD_LIMITS["goal"])
    decisions = _section_lines(plan, ("Decisions",), LIST_LIMITS["decisions"]) or ["无"]
    deviation = _section_lines(plan, ("Deviation", "偏差"), LIST_LIMITS["deviation"])
    evidence = _section_lines(plan, ("证据入口", "证据", "Evidence"),
                              LIST_LIMITS["evidence"]) or [plan.rel]
    acceptance = _section_lines(plan, ("验收断言", "验收", "Acceptance"),
                                LIST_LIMITS["acceptance"]) or ["全量测试绿（工单验收）"]
    risks = _section_lines(plan, ("风险", "Risks"), LIST_LIMITS["risks"])
    scoped = truth.select_receipts(
        inbox["receipts"], flow=flow, plan_rel=plan.rel, active_flows=flows,
        include_global=include_global, limit=LIST_LIMITS["pending_receipts"])
    notes = truth.select_notifications(
        inbox["notifications"], include=include_global,
        limit=LIST_LIMITS["pending_notifications"])
    payload = truth.truth_payload(
        flow=flow, phase=phase or "—", next_step=next_step,
        workers=workers["rows"], receipts=scoped, notifications=notes)
    runtime = {
        "checked_at": iso(now),
        "sources": truth.SOURCES_NOTE,
        "source_digest": truth.source_digest(payload),
        "active_workers": int(workers["active_count"]),
        "actionable_receipts": int(inbox["counts"]["actionable"]),
        "older_actionable": int(inbox["counts"]["older_actionable"]),
        "pending_notifications": int(inbox["counts"]["pending_notifications"]),
        "workers_unknown": bool(workers.get("unknown")),
    }
    last_business = _last_business_at(plan, now, truth.latest_activity(inbox))
    fields = {
        "flow": flow,
        "goal": goal,
        "phase": phase or "—",
        "next_step": next_step,
        "decisions": decisions,
        "deviation": deviation,
        "timestamps": {
            "last_business_at": iso(last_business),
            "snapshot_at": iso(now),
            "next_check_at": iso(now + timedelta(minutes=DEFAULT_NEXT_CHECK_MINUTES)),
        },
        "pending_receipts": scoped,
        "pending_notifications": notes,
        "evidence": evidence,
        "occupancy": list(occupancy)[:LIST_LIMITS["occupancy"]],
        "acceptance": acceptance,
        "running_agents": list(workers["rows"])[:LIST_LIMITS["running_agents"]],
        "risks": risks,
        "history": clip(history or _history_conclusion(root, plan, flow),
                        FIELD_LIMITS["history"]),
        "process_index": _process_index_conclusion(root, flow),
        "runtime": runtime,
    }
    validate_fields(fields)
    return fields


def write_snapshot(root: Path, flow: str, fields: dict, text: str) -> Path:
    validate_fields(fields)
    path = snapshot_path(root, flow)
    crew_util.atomic_write_text(path, text)
    return path


def _portfolio_rows(root: Path, streams: list, cfg: dict,
                    now: datetime) -> list[dict]:
    ps = _plan_status()
    rows: list[dict] = []
    receipts = _receipt_rows(root, limit=100)
    for name, plan in streams:
        flow = plan.path.parent.name
        status = "captain" if any(
            (row.get("status") == "captain" or row.get("required"))
            and receipt_belongs(row, flow, plan.rel)
            for row in receipts) else _plan_status_name(plan)
        rows.append({
            "flow": flow,
            "name": clip(name, 80),
            "goal": clip(plan.title or name, 120),
            "phase": clip(ps.current_phase(plan) if hasattr(ps, "current_phase") else "—", 80),
            "next_step": clip(ps._next_step_pick(plan), 160) or "—",
            "snapshot": snapshot_path(root, flow).relative_to(root).as_posix(),
            "next_check_at": iso(now + timedelta(minutes=DEFAULT_NEXT_CHECK_MINUTES)),
            "status": status,
        })
    rows.sort(key=lambda row: (STATUS_RANK.get(row["status"], 9),
                               row["next_check_at"], row["flow"]))
    return rows


def render_portfolio(rows: list[dict]) -> str:
    lines = [
        "# 交接流索引（handoff-state，≤4KB）",
        "| flow | goal | phase | next_step 指针 | snapshot | next_check_at | status |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        cells = [row["flow"], row["goal"], row["phase"], row["next_step"],
                 row["snapshot"], row["next_check_at"], row["status"]]
        lines.append("| " + " | ".join(clip(cell, 160) for cell in cells) + " |")
    text = "\n".join(lines) + "\n"
    if text_bytes(text) > PORTFOLIO_MAX_BYTES:
        # 先删普通流行，保留 blocked/captain；仍超则硬截断并留指针。
        kept = [line for line in lines[:3]]
        for row, line in zip(rows, lines[3:]):  # noqa: B905
            if STATUS_RANK.get(row["status"], 9) <= 1:
                kept.append(line)
        kept.append(f"- 其余流见各流 `{SNAPSHOT_NAME}`（索引超 4KB 已截断）")
        text = "\n".join(kept) + "\n"
    if text_bytes(text) > PORTFOLIO_MAX_BYTES:
        text = text.encode("utf-8")[:PORTFOLIO_MAX_BYTES - 20].decode(
            "utf-8", errors="ignore") + "\n- …（已截断）\n"
    return text


def write_all(root: Path, *, now: datetime | None = None,  # noqa: C901, PLR0912, PLR0915
              history_map: dict[str, str] | None = None,
              only: list[str] | None = None) -> dict:
    """生成全部活跃流快照；>1 流写 portfolio 索引，单流删除旧索引。"""
    root = Path(root).resolve()
    now = now or utc_now()
    try:
        streams, portfolio, cfg = load_context(root)
    except Exception as exc:  # noqa: BLE001 - guard 交接路径不因快照失败中断
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "flows": []}
    all_streams = streams
    if only:
        wanted = set(only)
        streams = [(name, plan) for name, plan in streams
                   if plan.path.parent.name in wanted]
    if not streams:
        return {"ok": True, "flows": [], "portfolio": ""}
    multi = len(all_streams) > 1
    render_cap = READ_SNAPSHOT_MULTI if multi else SNAPSHOT_RENDER_MAX
    ps = _plan_status()
    inbox = truth.scan_inbox(root, now)
    workers = truth.collect_active_workers(root)
    occupancy = truth.occupancy_rows(root)
    active_names = [plan.path.parent.name for _name, plan in all_streams]
    primary = active_names[0] if active_names else ""
    captain_by_rel: dict[str, list[str]] = {}
    if portfolio is not None:
        names = {plan.rel: name for name, plan in streams}
        try:
            all_captain = ps._captain_lines(
                ps.load_plans(root), portfolio,
                cfg["backlog"]["captainPrefix"], names)
        except Exception:  # noqa: BLE001
            all_captain = []
        for name, plan in streams:
            captain_by_rel[plan.rel] = [clip(line, 200) for line in all_captain
                                        if f"（{name}）" in line][:2]
    written: list[str] = []
    errors: list[str] = []
    for name, plan in streams:  # noqa: B007
        flow = plan.path.parent.name
        try:
            recent = ps._recent_progress(ps._progress_path(root, cfg), count=2,
                                         by_time=True)
            fields = build_snapshot(
                root, flow, plan, portfolio, cfg, now=now,
                history=(history_map or {}).get(flow), inbox=inbox,
                workers=workers, occupancy=occupancy, active_flows=active_names,
                include_global=(flow == primary))
            fields, text = render_for_flow(
                fields, recent=recent,
                captain=captain_by_rel.get(plan.rel, []), multi=multi,
                render_cap=render_cap)
            write_snapshot(root, flow, fields, text)
            written.append(snapshot_path(root, flow).relative_to(root).as_posix())
        except Exception as exc:  # noqa: BLE001 - 单流失败继续其余
            errors.append(f"{flow}: {type(exc).__name__}: {exc}")
    index_written = ""
    if multi and not errors:
        rows = _portfolio_rows(root, all_streams, cfg, now)
        path = portfolio_index_path(root, cfg)
        crew_util.atomic_write_text(path, render_portfolio(rows))
        index_written = path.relative_to(root).as_posix()
    elif not multi and not only:
        stale = portfolio_index_path(root, cfg)
        try:
            stale.unlink()
        except OSError:
            pass
    return {"ok": not errors, "flows": written, "portfolio": index_written,
            "errors": errors}


def _read_capped(path: Path, cap: int) -> tuple[str, int, bool]:
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return "", 0, False
    truncated = len(raw) > cap
    raw = raw[:cap]
    return raw.decode("utf-8", errors="replace"), len(raw), truncated


def _parse_portfolio(text: str) -> list[dict]:
    rows: list[dict] = []
    for line in text.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 7 or cells[0] in ("flow", "---"):
            continue
        rows.append({
            "flow": cells[0], "goal": cells[1], "phase": cells[2],
            "next_step": cells[3], "snapshot": cells[4],
            "next_check_at": cells[5], "status": cells[6],
        })
    return rows


def _snapshot_candidates(root: Path, rows: list[dict] | None) -> list[dict]:
    if rows:
        candidates = [row for row in rows if row.get("flow")]
    else:
        candidates = []
        for flow in list_snapshot_flows(root):
            path = snapshot_path(root, flow)
            try:
                mtime = path.stat().st_mtime
            except OSError:
                mtime = 0
            candidates.append({
                "flow": flow, "status": "normal",
                "next_check_at": iso(datetime.fromtimestamp(mtime, tz=UTC)),
                "snapshot": path.relative_to(root).as_posix(),
            })
    candidates.sort(key=lambda row: (
        STATUS_RANK.get(row.get("status", "normal"), 9),
        row.get("next_check_at", ""), row.get("flow", "")))
    return candidates


def _read_receipts(root: Path, ids: list[str], *, degraded: bool,
                   reasons: list[str]) -> tuple[list[str], int, int]:
    crew_dir = resolve_crew_dir(root)
    read_ids: list[str] = []
    total = 0
    for rid in ids[:3]:
        path = crew_dir / "inbox" / f"{rid}.json"
        text, size, _truncated = _read_capped(path, READ_RECEIPT)
        if not text:
            if degraded:
                reasons.append(f"receipt-missing:{rid}")
            continue
        total += size
        read_ids.append(rid)
    return read_ids, total, len(read_ids)


def _degraded_extras(root: Path, flow: str, *, ctx: int | None,
                     reasons: list[str]) -> tuple[dict, int]:
    """degraded 白名单：guard.handoff ≤2KB + Next Step ≤1KB + process-index ≤1KB
    + ctx ≤0.5KB；指定回执字节由 `_read_receipts` 统一计一次（≤3KB）。"""
    blocks: dict[str, str] = {}
    total = 0
    crew_dir = resolve_crew_dir(root)
    guard_text, size, _ = _read_capped(crew_dir / "guard.handoff", 2048)
    total += size
    blocks["guard.handoff"] = guard_text.strip()[:2048]
    next_text = ""
    try:
        ps = _plan_status()
        streams, _portfolio, _cfg = load_context(root)
        target = next((plan for _name, plan in streams
                       if plan.path.parent.name == flow), None)
        if target is None and streams:
            target = streams[0][1]
        if target is not None:
            next_text = ps._next_step_pick(target)
    except Exception:  # noqa: BLE001 - degraded 块降级
        next_text = ""
    next_text = clip(next_text, 1024)
    total += text_bytes(next_text)
    blocks["next_step"] = next_text
    index = ""
    path = portfolio_dir(root) / "process-index.md"
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if flow in line:
                index = clip(line, 1024)
                break
    except OSError:
        index = ""
    total += text_bytes(index)
    blocks["process_index"] = index
    ctx_text = f"ctx={ctx}" if ctx is not None else ""
    total += text_bytes(ctx_text[:READ_CTX])
    blocks["ctx"] = ctx_text
    if total > DEGRADED_TOTAL:
        reasons.append(f"degraded-over-budget:{total}>{DEGRADED_TOTAL}")
        total = DEGRADED_TOTAL
    return blocks, total


def evaluate_ctx_gate(cfg: dict, runtime: str, ctx: int | None) -> dict:
    helm = cfg.get("helm") or {}
    merged = {**CTX_GATE_DEFAULTS, **helm}
    gate_on = str(merged.get("ctxGate") or "on").lower() not in ("off", "0", "false")
    limit = int(merged.get("ctxGateClaude") or 30000) if runtime == "claude" else int(
        merged.get("ctxGateQoderInterim") or 55000)
    if not gate_on:
        return {"state": "off", "limit": limit, "block": False, "mode": "observe"}
    if ctx is None:
        return {"state": "unknown", "limit": limit, "block": False, "mode": "observe"}
    if ctx <= limit:
        return {"state": "ok", "limit": limit, "block": False, "mode": "observe"}
    # S1 只观测：claude 的 30k 硬门在 S2a、qoder 的 40k 在 S3 后才启用。
    return {"state": "warn", "limit": limit, "block": False, "mode": "observe",
            "staged": "S2a" if runtime == "claude" else "S3"}


EVENT_RE = re.compile(r"^\s*firstReportAt\s*[:=]\s*(.+?)\s*$")


def _guard_report_event(root: Path) -> str:
    """事件键：guard.handoff 的 firstReportAt（`key=value` 真实格式，兼容 `:`）。

    缺失时回退 agent-log.jsonl 最近一条 handoff-first-report 的首报时间；
    仍无则返回空，由 `record_degraded` 标 `event-missing` 并去重。
    """
    crew_dir = resolve_crew_dir(root)
    try:
        for line in (crew_dir / "guard.handoff").read_text(
                encoding="utf-8").splitlines():
            match = EVENT_RE.match(line)
            if match:
                return match.group(1)
    except (OSError, UnicodeDecodeError):
        pass
    log = crew_dir / "agent-log.jsonl"
    try:
        with log.open("rb") as handle:
            handle.seek(0, 2)
            handle.seek(max(0, handle.tell() - 65536))
            lines = handle.read().decode("utf-8", errors="ignore").splitlines()
        for line in reversed(lines):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if (row.get("action") == "handoff-first-report"
                    and row.get("firstReportAt")):
                return str(row["firstReportAt"])
    except OSError:
        pass
    return ""


def record_degraded(root: Path, flow: str, *, valid: bool,
                    now: datetime | None = None, event: str = "") -> dict:
    """唯一写入者：flock + 原子写；valid 时清该 flow，空表删文件。

    event 非空时按事件幂等：同一 `firstReportAt` 只 +1 一次。
    """
    now = now or utc_now()
    crew_dir = resolve_crew_dir(root)
    crew_dir.mkdir(parents=True, exist_ok=True)
    path = crew_dir / DEGRADED_FILE
    lock = crew_dir / (DEGRADED_FILE + ".lock")
    with crew_util.file_lock(lock):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = {}
        if valid:
            data.pop(flow, None)
            if data:
                crew_util.atomic_write_json(path, data)
            else:
                try:
                    path.unlink()
                except OSError:
                    pass
            return {"flow": flow, "count": 0, "first_at": "", "last_at": ""}
        row = data.get(flow)
        if not isinstance(row, dict):
            row = {"count": 0, "first_at": iso(now), "last_at": iso(now)}
        key = event or "event-missing"
        if str(row.get("event") or "") == key:
            return {"flow": flow, **row}
        row["count"] = int(row.get("count") or 0) + 1
        row["first_at"] = str(row.get("first_at") or iso(now))
        row["last_at"] = iso(now)
        row["event"] = key
        data[flow] = row
        crew_util.atomic_write_json(path, data)
        return {"flow": flow, **row}


def record_degraded_for_current_state(root: Path, *,
                                      now: datetime | None = None) -> dict:
    """guard 首报时调用：按当前快照有效性记账。

    无活跃流且无快照＝没有待交接状态，不记 degraded 并清除历史 helm 哨兵行（T282）。
    """
    now = now or utc_now()
    try:
        streams, _portfolio, _cfg = load_context(root)
        active = {plan.path.parent.name for _name, plan in streams}
    except Exception:  # noqa: BLE001 - 活跃流派生失败时按快照目录
        active = set()
    flows = sorted(active) if active else list_snapshot_flows(root)
    event = _guard_report_event(root)
    if not flows:
        # 无活跃流且无快照：没有待交接状态，不是降级（T282）；
        # 清掉历史 helm 哨兵行，避免旧记账残留继续被读侧聚合。
        record_degraded(root, "helm", valid=True, now=now)
        return {"flows": [], "rows": {}}
    rows: dict[str, dict] = {}
    # 已有真实流快照后，清除首报前的 helm 哨兵行，避免恢复后仍残留。
    record_degraded(root, "helm", valid=True, now=now)
    for flow in flows:
        text, _size, _truncated = _read_capped(snapshot_path(root, flow),
                                               SNAPSHOT_MAX_BYTES)
        fields, _body = parse_snapshot(text)
        issues = validate_snapshot(fields, now=now)
        rows[flow] = record_degraded(root, flow, valid=not issues, now=now,
                                     event=event)
    return {"flows": flows, "rows": rows}


def load_degraded_row(root: Path, flow: str) -> dict | None:
    """只读 degraded 记账；写入者固定为 guard（`record_degraded*`）。"""
    path = resolve_crew_dir(root) / DEGRADED_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    row = data.get(flow) if isinstance(data, dict) else None
    return row if isinstance(row, dict) else None


def _fail_closed(row: dict | None, *, now: datetime) -> bool:
    if not row:
        return False
    if int(row.get("count") or 0) >= 2:
        return True
    first = parse_iso(row.get("first_at", ""))
    if first is None:
        return False
    return (now - first).total_seconds() > DEGRADED_FAIL_MINUTES * 60


def record_observation(root: Path, row: dict) -> None:
    crew_dir = resolve_crew_dir(root)
    crew_dir.mkdir(parents=True, exist_ok=True)
    path = crew_dir / OBSERVE_FILE
    lock = crew_dir / (OBSERVE_FILE + ".lock")
    with crew_util.file_lock(lock), open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"ts": iso(utc_now()), **row},
                                ensure_ascii=False) + "\n")


def _pickup_selection(root: Path, now: datetime) -> dict:  # noqa: C901, PLR0912, PLR0915
    """首报读取选择：活跃流数量、portfolio（仅多流）、≤2 快照与 deferred 指针。"""
    reasons: list[str] = []
    degraded_flows: list[str] = []
    flows = list_snapshot_flows(root)
    try:
        streams, _portfolio, _cfg = load_context(root)
        active_flows = [plan.path.parent.name for _name, plan in streams]
    except Exception:  # noqa: BLE001 - 无法派生时退化为快照目录计数
        active_flows = list(flows)
    # 无活跃流＝没有待交接状态（T282）：不判 snapshot-missing，读取视为 clean；
    # 有活跃流时缺快照仍逐流记 snapshot-missing:<flow> 并走 fail-closed 兜底。
    expect_snapshots = bool(active_flows)
    multi = len(active_flows) > 1
    for flow in active_flows:
        if not snapshot_path(root, flow).is_file():
            reasons.append(f"snapshot-missing:{flow}")
            degraded_flows.append(flow)
    portfolio_bytes = 0
    portfolio_rows: list[dict] = []
    portfolio_read = False
    if multi:
        text, portfolio_bytes, _truncated = _read_capped(
            portfolio_index_path(root), READ_PORTFOLIO)
        portfolio_read = bool(text)
        if not text:
            reasons.append("portfolio-missing")
        # portfolio 2KB 读帽截断属设计允许（blocked/captain 优先），不算 degraded。
        portfolio_rows = _parse_portfolio(text)
    candidates = _snapshot_candidates(root, portfolio_rows if multi else None)
    if not multi:
        candidates = [row for row in candidates
                      if row.get("flow") in active_flows]
    limit = 2 if multi else 1
    cap = READ_SNAPSHOT_MULTI if multi else READ_SNAPSHOT_SINGLE
    chosen = candidates[:limit]
    deferred: list[str] = []
    for row in candidates[limit:]:
        if len(deferred) >= 2:
            break
        if row.get("status") in BLOCKING_STATUSES:
            deferred.append(clip(
                f"{row['flow']} {row.get('status')} "
                f"{row.get('snapshot', '')}（首报后按 §4.4 读取）", DEGRADED_POINTER_MAX))
    snapshots: list[dict] = []
    snapshot_bytes = 0
    valid_flows: list[str] = []
    for row in chosen:
        flow = row.get("flow") or ""
        path = snapshot_path(root, flow)
        text, size, truncated = _read_capped(path, cap)
        snapshot_bytes += size
        fields, body = parse_snapshot(text)
        issues = validate_snapshot(fields, now=now)
        if truncated:
            # 读帽截断只标 over-read-cap；截断导致解析失败时不得再标 missing。
            issues = [issue for issue in issues if issue != "snapshot-missing"]
            issues.append("snapshot-over-read-cap")
        elif not fields:
            issues = issues or ["snapshot-missing"]
        snapshots.append({
            "flow": flow,
            "path": path.relative_to(root).as_posix() if path.exists() else "",
            "bytes": size,
            "fields": fields or {},
            "body": body[:400],
            "issues": issues,
        })
        if issues:
            reasons.extend(f"{flow}:{issue}" for issue in issues)
            degraded_flows.append(flow)
        else:
            valid_flows.append(flow)
    return {"reasons": reasons, "multi": multi, "portfolio_bytes": portfolio_bytes,
            "portfolio_rows": portfolio_rows, "portfolio_read": portfolio_read,
            "snapshots": snapshots, "snapshot_bytes": snapshot_bytes,
            "valid_flows": valid_flows, "degraded_flows": degraded_flows,
            "expect_snapshots": expect_snapshots, "deferred": deferred}


def _degraded_state(root: Path, sel: dict, *, ctx: int | None,
                    now: datetime, reasons: list[str]) -> tuple:
    """多流 degraded 聚合：返回全部相关流行、fail_closed、主读取流与白名单。"""
    related: list[str] = []
    for name in sel["degraded_flows"]:
        if name not in related:
            related.append(name)
    if not related:
        snapshots, portfolio_rows = sel["snapshots"], sel["portfolio_rows"]
        related = [snapshots[0]["flow"] if snapshots else
                   (portfolio_rows[0]["flow"] if portfolio_rows else "helm")]
    rows: dict[str, dict] = {}
    for flow in related:
        row = load_degraded_row(root, flow)
        rows[flow] = ({"flow": flow, **row} if row else
                      {"flow": flow, "count": 0, "first_at": "", "last_at": ""})
    counted = [row for row in rows.values() if row.get("first_at")]
    fail_closed = any(_fail_closed(row, now=now) for row in counted)
    primary = (max(counted, key=lambda row: int(row.get("count") or 0))["flow"]
               if counted else related[0])
    blocks, extra_bytes = _degraded_extras(
        root, primary, ctx=ctx, reasons=reasons)
    return rows, fail_closed, primary, blocks, extra_bytes


def _snapshot_receipt_ids(root: Path, snapshots: list[dict]) -> list[str]:
    ids: list[str] = []
    for item in snapshots:
        for row in item["fields"].get("pending_receipts") or []:
            rid = str(row.get("id") or "")
            if rid and rid not in ids:
                ids.append(rid)
    if not ids and not snapshots:
        ids = [row["id"] for row in _receipt_rows(root, limit=3)]
    return ids


def _pickup_summary(sel: dict, *, read_ids: list[str], receipt_bytes: int,  # noqa: PLR0913
                    receipt_count: int, read_total: int, budget: int,
                    degraded: bool, fail_closed: bool, blocks: dict,
                    degraded_rows: dict, gate: dict, strict: bool,
                    refreshed: list[str]) -> dict:
    snapshots = sel["snapshots"]
    reasons = sel["reasons"]
    first = ("已收工单（degraded）" if degraded else "已收工单") \
        if snapshots and sel["valid_flows"] else "无"
    return {
        "kind": "handoff-pickup",
        "first_report": first,
        "flows": [item["flow"] for item in snapshots],
        "snapshot_paths": [item["path"] for item in snapshots if item["path"]],
        "next_step": (snapshots[0]["fields"].get("next_step", "")
                      if snapshots else ""),
        "pending_receipts": read_ids,
        "portfolio_read": sel["portfolio_read"],
        "single_stream": not sel["multi"],
        "commands": 3 if degraded else 2,
        "handoff_read_bytes": read_total,
        "budget": {"limit": budget, "multi": sel["multi"],
                   "portfolio": sel["portfolio_bytes"],
                   "snapshots": sel["snapshot_bytes"],
                   "receipts": receipt_bytes},
        "degraded": {"active": degraded, "reasons": reasons,
                     "rows": degraded_rows, "fail_closed": fail_closed,
                     "block": bool(fail_closed and strict), "strict": strict,
                     "blocks": sorted(blocks),
                     "received_receipts": receipt_count},
        "deferred_read": sel["deferred"],
        "ctx_gate": gate,
        "refreshed": refreshed,
    }


def read_pickup(root: Path, *, runtime: str = "claude", ctx: int | None = None,
                now: datetime | None = None, strict: bool = False) -> dict:
    """首报最小读取：单流不读 portfolio；多流 portfolio + ≤2 快照；回执 ≤3。"""
    root = Path(root).resolve()
    now = now or utc_now()
    sel = _pickup_selection(root, now)
    sel, refreshed = truth.apply_drift(root, sel, now=now, strict=strict)
    reasons, multi = sel["reasons"], sel["multi"]
    snapshots = sel["snapshots"]
    receipt_ids = _snapshot_receipt_ids(root, snapshots)
    # 无活跃流时 valid_flows 为空属正常（没有待交接状态），不据此判 degraded（T282）。
    degraded = bool(reasons) or (sel["expect_snapshots"] and not sel["valid_flows"])
    read_ids, receipt_bytes, receipt_count = _read_receipts(
        root, receipt_ids, degraded=degraded, reasons=reasons)
    degraded = degraded or bool(reasons)
    degraded_rows: dict[str, dict] = {}
    fail_closed = False
    extra_bytes = 0
    blocks: dict[str, str] = {}
    if degraded:
        degraded_rows, fail_closed, _primary, blocks, extra_bytes = \
            _degraded_state(root, sel, ctx=ctx, now=now, reasons=reasons)
    read_total = (sel["portfolio_bytes"] + sel["snapshot_bytes"]
                  + receipt_bytes + extra_bytes)
    try:
        cfg = _plan_status().load_config(root)
    except Exception:  # noqa: BLE001 - 配置缺失按默认
        cfg = {}
    helm = cfg.get("helm") if isinstance(cfg.get("helm"), dict) else {}
    budget_key = "ctxGateMaxReadBytes" if multi else "ctxGateMaxReadBytesSingle"
    budget = int(helm.get(budget_key)
                 or (READ_MULTI_TOTAL if multi else READ_SINGLE_TOTAL))
    if read_total > budget:
        reasons.append(f"over-budget:{read_total}>{budget}")
        degraded = True
    gate = evaluate_ctx_gate(cfg, runtime, ctx)
    summary = _pickup_summary(
        sel, read_ids=read_ids, receipt_bytes=receipt_bytes,
        receipt_count=receipt_count, read_total=read_total, budget=budget,
        degraded=degraded, fail_closed=fail_closed, blocks=blocks,
        degraded_rows=degraded_rows, gate=gate, strict=strict,
        refreshed=refreshed)
    summary["output_bytes"] = text_bytes(render_pickup_text(summary))
    _observe_first_report(root, runtime, ctx, read_total, summary,
                          degraded, fail_closed, gate)
    return summary


def _observe_first_report(root: Path, runtime: str, ctx: int | None,  # noqa: PLR0913
                          read_total: int, summary: dict, degraded: bool,
                          fail_closed: bool, gate: dict) -> None:
    record_observation(root, {
        "kind": "first-report", "runtime": runtime, "ctx": ctx,
        "handoff_read_bytes": read_total,
        "commands": summary["commands"], "degraded": degraded,
        "fail_closed": fail_closed, "gate": gate.get("state"),
    })


def render_pickup_text(summary: dict) -> str:
    deg = summary["degraded"]
    lines = [
        f"handoff_read_bytes={summary['handoff_read_bytes']}",
        f"first_report={summary['first_report']}",
        f"flow={','.join(summary['flows']) or '无'}",
        f"next_step={clip(summary.get('next_step') or '—', 160)}",
        f"pending={','.join(summary['pending_receipts']) or '无'}",
        (f"degraded={'yes' if deg['active'] else 'no'}"
         f" fail_closed={'yes' if deg['fail_closed'] else 'no'}"
         f" block={'yes' if deg['block'] else 'no'}"),
        f"ctx_gate={summary['ctx_gate'].get('state', 'unknown')}",
    ]
    if deg.get("reasons"):
        lines.append(f"reason={clip(';'.join(deg['reasons']), 240)}")
    if summary.get("refreshed"):
        lines.append(f"refreshed={','.join(summary['refreshed'])}")
    text = "\n".join(lines) + "\n"
    if text_bytes(text) > 1024:
        suffix = "\n…（首报输出截断）\n"
        keep = 1024 - text_bytes(suffix)
        text = (text.encode("utf-8")[:keep].decode("utf-8", errors="ignore")
                + suffix)
    return text


def check_snapshots(root: Path, *, now: datetime | None = None) -> dict:
    now = now or utc_now()
    try:
        streams, _portfolio, _cfg = load_context(root)
        multi = len(streams) > 1
    except Exception:  # noqa: BLE001 - 活跃流派生失败按单流口径
        multi = False
    render_cap = READ_SNAPSHOT_MULTI if multi else SNAPSHOT_RENDER_MAX
    rows: dict[str, list[str]] = {}
    snaps: list[dict] = []
    for flow in list_snapshot_flows(root):
        path = snapshot_path(root, flow)
        text, _size, _truncated = _read_capped(path, SNAPSHOT_MAX_BYTES)
        fields, _body = parse_snapshot(text)
        issues = validate_snapshot(fields, now=now)
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        if size > SNAPSHOT_MAX_BYTES:
            issues.append(f"snapshot-over-file-cap:{size}>{SNAPSHOT_MAX_BYTES}")
        elif size > render_cap:
            issues.append(f"snapshot-over-read-cap:{size}>{render_cap}")
        rows[flow] = issues
        snaps.append({"flow": flow, "fields": fields})
    for flow in truth.drift_flows(root, snaps, now):
        rows.setdefault(flow, []).append("snapshot-stale:source-drift")
    return {"ok": not any(rows.values()), "flows": rows}
