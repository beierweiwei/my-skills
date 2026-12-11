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
import importlib.util
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import crew_paths
import crew_util

SNAPSHOT_NAME = "handoff-state.md"
PORTFOLIO_INDEX_NAME = "handoff-state.md"
SNAPSHOT_MAX_BYTES = 8192       # 设计 §3.1 文件上限
SNAPSHOT_RENDER_MAX = 5120      # 单流首报读取上限（生成即控，避免读时截断）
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
DEGRADED_TTL_SECONDS = 7200
DEGRADED_FAIL_MINUTES = 10
DEGRADED_FILE = "handoff-degraded.json"
OBSERVE_FILE = "handoff-observe.jsonl"
DEFAULT_NEXT_CHECK_MINUTES = 15
DEGRADED_POINTER_MAX = 200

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


class HandoffStateError(ValueError):
    """快照字段/体积校验失败。"""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace(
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
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def clip(text: object, limit: int) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 1)] + "…"


def text_bytes(text: str) -> int:
    return len(text.encode("utf-8"))


_MODULE_CACHE: dict[str, object] = {}


def _load_module(name: str, filename: str):
    cached = _MODULE_CACHE.get(name)
    if cached is not None:
        return cached
    path = Path(__file__).resolve().parent / filename
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载 {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    _MODULE_CACHE[name] = module
    return module


def _plan_status():
    return _load_module("crew_handoff_plan_status", "plan-status.py")


def _crew_msg():
    return _load_module("crew_handoff_crew_msg", "crew-msg.py")


def resolve_crew_dir(root: Path) -> Path:
    try:
        return crew_paths.crew_dir(root)
    except crew_paths.CrewPathsError:
        return Path(root) / ".crew"


def portfolio_dir(root: Path, cfg: dict | None = None) -> Path:
    rel = (cfg or {}).get("portfolioDir") if cfg else None
    if not rel:
        try:
            data = json.loads(
                (Path(root) / ".planning" / "orchestration.json").read_text(
                    encoding="utf-8"))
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
    """按 §4.3 排序的可处置回执（未读或 blocked/captain；只内部扫描，不输出全量）。"""
    crew_dir = resolve_crew_dir(root)
    try:
        cm = _crew_msg()
        read_map, _warning = cm.load_read_cursor(crew_dir)
        receipts = cm.list_receipts(crew_dir)
    except Exception:  # noqa: BLE001 - 交接读取降级
        return []
    rows: list[dict] = []
    for receipt in receipts:
        rid = str(receipt.get("receipt_id") or "")
        status = str(receipt.get("status") or "")
        if not rid:
            continue
        actionable = (rid not in read_map or status in BLOCKING_STATUSES
                      or bool(receipt.get("required")
                              or receipt.get("receipt_required")))
        if not actionable:
            continue
        rows.append({
            "id": rid,
            "status": status,
            "required": bool(receipt.get("required")
                             or receipt.get("receipt_required")
                             or status in BLOCKING_STATUSES),
            "ts": str(receipt.get("ts") or ""),
            "task": str(receipt.get("task") or ""),
        })
    rows.sort(key=lambda row: (
        0 if row["status"] in BLOCKING_STATUSES or row["required"] else 1,
        row["ts"], row["id"]))
    return rows[:limit]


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


def _last_business_at(plan, now: datetime) -> datetime:
    try:
        stamp = datetime.fromtimestamp(plan.path.stat().st_mtime, tz=timezone.utc)
    except OSError:
        return now
    return min(stamp, now)


def _plan_status_name(plan) -> str:
    text = plan.path.read_text(encoding="utf-8", errors="replace").lower()
    if "blocked" in text:
        return "blocked"
    return "normal"


def build_snapshot(root: Path, flow: str, plan, portfolio, cfg: dict,
                   *, now: datetime | None = None,
                   receipts: list[dict] | None = None,
                   history: str | None = None) -> dict:
    """从既有 plan/portfolio/inbox 聚合快照字段（不读大文件、不复制正文）。"""
    ps = _plan_status()
    now = now or utc_now()
    receipts = receipts if receipts is not None else _receipt_rows(root, limit=100)
    scoped = [row for row in receipts if receipt_belongs(row, flow, plan.rel)]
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
    last_business = _last_business_at(plan, now)
    next_check = now + timedelta(minutes=DEFAULT_NEXT_CHECK_MINUTES)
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
            "next_check_at": iso(next_check),
        },
        "pending_receipts": scoped[:LIST_LIMITS["pending_receipts"]],
        "evidence": evidence,
        "occupancy": [],
        "acceptance": acceptance,
        "running_agents": [],
        "risks": risks,
        "history": clip(history or _history_conclusion(root, plan, flow),
                        FIELD_LIMITS["history"]),
        "process_index": _process_index_conclusion(root, flow),
    }
    validate_fields(fields)
    return fields


def validate_fields(fields: dict) -> None:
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


def _body(fields: dict, recent: list[str], captain: list[str]) -> str:
    lines = ["## 当前进展"]
    lines += [f"- {clip(line, 200)}" for line in recent[:2]] or ["- —"]
    lines += ["## Next Step", f"- {fields['next_step']}"]
    lines.append("## 待回执与待 Captain")
    for row in fields["pending_receipts"][:3]:
        lines.append(f"- {row['status']} {row['id']}（required={row['required']}）")
    lines += [f"- {clip(line, 200)}" for line in captain[:2]] or ["- 无"]
    lines.append("## 证据入口")
    lines += [f"- {item}" for item in fields["evidence"][:5]] or ["- 无"]
    lines.append("## 验收断言")
    lines += [f"- {item}" for item in fields["acceptance"][:5]] or ["- 无"]
    return "\n".join(lines)

def render_snapshot(fields: dict, *, recent: list[str] | None = None,
                    captain: list[str] | None = None) -> str:
    front = json.dumps(fields, ensure_ascii=False, indent=2, sort_keys=True)
    body = _body(fields, recent or [], captain or [])
    text = f"---\n{front}\n---\n\n{body}\n"
    if text_bytes(text) > SNAPSHOT_RENDER_MAX:
        raise HandoffStateError(
            f"快照 {text_bytes(text)}B 超首报读取上限 {SNAPSHOT_RENDER_MAX}B；"
            f"先删指针/缩短字段（文件硬上限 {SNAPSHOT_MAX_BYTES}B）")
    return text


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
        for row, line in zip(rows, lines[3:]):
            if STATUS_RANK.get(row["status"], 9) <= 1:
                kept.append(line)
        kept.append(f"- 其余流见各流 `{SNAPSHOT_NAME}`（索引超 4KB 已截断）")
        text = "\n".join(kept) + "\n"
    if text_bytes(text) > PORTFOLIO_MAX_BYTES:
        text = text.encode("utf-8")[:PORTFOLIO_MAX_BYTES - 20].decode(
            "utf-8", errors="ignore") + "\n- …（已截断）\n"
    return text


def write_all(root: Path, *, now: datetime | None = None,
              history_map: dict[str, str] | None = None,
              only: list[str] | None = None) -> dict:
    """生成全部活跃流快照；>1 流写 portfolio 索引，单流删除旧索引。"""
    root = Path(root).resolve()
    now = now or utc_now()
    try:
        streams, portfolio, cfg = load_context(root)
    except Exception as exc:  # noqa: BLE001 - guard 交接路径不因快照失败中断
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "flows": []}
    if only:
        wanted = set(only)
        streams = [(name, plan) for name, plan in streams
                   if plan.path.parent.name in wanted]
    if not streams:
        return {"ok": True, "flows": [], "portfolio": ""}
    ps = _plan_status()
    receipts = _receipt_rows(root, limit=100)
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
    for name, plan in streams:
        flow = plan.path.parent.name
        try:
            recent = ps._recent_progress(ps._progress_path(root, cfg), count=2,
                                         by_time=True)
            fields = build_snapshot(
                root, flow, plan, portfolio, cfg, now=now, receipts=receipts,
                history=(history_map or {}).get(flow))
            text = render_snapshot(fields, recent=recent,
                                   captain=captain_by_rel.get(plan.rel, []))
            write_snapshot(root, flow, fields, text)
            written.append(snapshot_path(root, flow).relative_to(root).as_posix())
        except Exception as exc:  # noqa: BLE001 - 单流失败继续其余
            errors.append(f"{flow}: {type(exc).__name__}: {exc}")
    index_written = ""
    if len(streams) > 1:
        rows = _portfolio_rows(root, streams, cfg, now)
        path = portfolio_index_path(root, cfg)
        crew_util.atomic_write_text(path, render_portfolio(rows))
        index_written = path.relative_to(root).as_posix()
    else:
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
                "next_check_at": iso(datetime.fromtimestamp(mtime, tz=timezone.utc)),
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


def record_degraded(root: Path, flow: str, *, valid: bool,
                    now: datetime | None = None) -> dict:
    """唯一写入者：flock + 原子写；valid 时清该 flow，空表删文件。"""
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
        row["count"] = int(row.get("count") or 0) + 1
        row["first_at"] = str(row.get("first_at") or iso(now))
        row["last_at"] = iso(now)
        data[flow] = row
        crew_util.atomic_write_json(path, data)
        return {"flow": flow, **row}


def record_degraded_for_current_state(root: Path, *,
                                      now: datetime | None = None) -> dict:
    """guard 首报时调用：按当前快照有效性记账（无快照记 helm=degraded）。"""
    now = now or utc_now()
    try:
        streams, _portfolio, _cfg = load_context(root)
        active = {plan.path.parent.name for _name, plan in streams}
    except Exception:  # noqa: BLE001 - 活跃流派生失败时按快照目录
        active = set()
    flows = sorted(active) if active else list_snapshot_flows(root)
    if not flows:
        return {"flows": ["helm"], "rows": {"helm": record_degraded(
            root, "helm", valid=False, now=now)}}
    rows: dict[str, dict] = {}
    # 已有真实流快照后，清除首报前的 helm 哨兵行，避免恢复后仍残留。
    record_degraded(root, "helm", valid=True, now=now)
    for flow in flows:
        text, _size, _truncated = _read_capped(snapshot_path(root, flow),
                                               SNAPSHOT_MAX_BYTES)
        fields, _body = parse_snapshot(text)
        issues = validate_snapshot(fields, now=now)
        rows[flow] = record_degraded(root, flow, valid=not issues, now=now)
    return {"flows": flows, "rows": rows}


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


def _pickup_selection(root: Path, now: datetime) -> dict:
    """首报读取选择：活跃流数量、portfolio（仅多流）、≤2 快照与 deferred 指针。"""
    reasons: list[str] = []
    flows = list_snapshot_flows(root)
    try:
        streams, _portfolio, _cfg = load_context(root)
        active_flows = [plan.path.parent.name for _name, plan in streams]
    except Exception:  # noqa: BLE001 - 无法派生时退化为快照目录计数
        active_flows = list(flows)
    if not flows and not active_flows:
        reasons.append("snapshot-missing")
    multi = len(active_flows) > 1
    for flow in active_flows:
        if not snapshot_path(root, flow).is_file():
            reasons.append(f"snapshot-missing:{flow}")
    portfolio_bytes = 0
    portfolio_rows: list[dict] = []
    portfolio_read = False
    if multi:
        text, portfolio_bytes, truncated = _read_capped(
            portfolio_index_path(root), READ_PORTFOLIO)
        portfolio_read = bool(text)
        if not text:
            reasons.append("portfolio-missing")
        elif truncated:
            reasons.append("portfolio-truncated")
        portfolio_rows = _parse_portfolio(text)
    candidates = _snapshot_candidates(root, portfolio_rows if multi else None)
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
        if not fields:
            issues = issues or ["snapshot-missing"]
        if truncated:
            issues.append("snapshot-over-read-cap")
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
        else:
            valid_flows.append(flow)
    return {"reasons": reasons, "multi": multi, "portfolio_bytes": portfolio_bytes,
            "portfolio_rows": portfolio_rows, "portfolio_read": portfolio_read,
            "snapshots": snapshots, "snapshot_bytes": snapshot_bytes,
            "valid_flows": valid_flows, "deferred": deferred}


def read_pickup(root: Path, *, runtime: str = "claude", ctx: int | None = None,
                now: datetime | None = None, strict: bool = False) -> dict:
    """首报最小读取：单流不读 portfolio；多流 portfolio + ≤2 快照；回执 ≤3。"""
    root = Path(root).resolve()
    now = now or utc_now()
    sel = _pickup_selection(root, now)
    reasons, multi = sel["reasons"], sel["multi"]
    portfolio_bytes, portfolio_rows = sel["portfolio_bytes"], sel["portfolio_rows"]
    portfolio_read = sel["portfolio_read"]
    snapshots, snapshot_bytes = sel["snapshots"], sel["snapshot_bytes"]
    valid_flows, deferred = sel["valid_flows"], sel["deferred"]
    receipt_ids: list[str] = []
    for item in snapshots:
        for row in (item["fields"].get("pending_receipts") or []):
            rid = str(row.get("id") or "")
            if rid and rid not in receipt_ids:
                receipt_ids.append(rid)
    if not receipt_ids and not snapshots:
        receipt_ids = [row["id"] for row in _receipt_rows(root, limit=3)]
    read_ids, receipt_bytes, receipt_count = _read_receipts(
        root, receipt_ids, degraded=not valid_flows, reasons=reasons)
    degraded = bool(reasons) or not valid_flows
    degraded_rows: dict[str, dict] = {}
    fail_closed = False
    extra_bytes = 0
    blocks: dict[str, str] = {}
    if degraded:
        flow = (snapshots[0]["flow"] if snapshots else
                (portfolio_rows[0]["flow"] if portfolio_rows else "helm"))
        row = record_degraded(root, flow, valid=False, now=now)
        degraded_rows[flow] = row
        fail_closed = _fail_closed(row, now=now)
        blocks, extra_bytes = _degraded_extras(
            root, flow, ctx=ctx, reasons=reasons)
    else:
        for flow in valid_flows:
            record_degraded(root, flow, valid=True, now=now)
    read_total = portfolio_bytes + snapshot_bytes + receipt_bytes + extra_bytes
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
    gate = evaluate_ctx_gate(cfg, runtime, ctx)
    first = "已收工单" if snapshots and valid_flows else "无"
    summary = {
        "kind": "handoff-pickup",
        "first_report": first,
        "flows": [item["flow"] for item in snapshots],
        "snapshot_paths": [item["path"] for item in snapshots if item["path"]],
        "next_step": (snapshots[0]["fields"].get("next_step", "")
                      if snapshots else ""),
        "pending_receipts": read_ids,
        "portfolio_read": portfolio_read,
        "single_stream": not multi,
        "commands": 3 if degraded else 2,
        "handoff_read_bytes": read_total,
        "budget": {"limit": budget, "multi": multi,
                   "portfolio": portfolio_bytes, "snapshots": snapshot_bytes,
                   "receipts": receipt_bytes},
        "degraded": {"active": degraded, "reasons": reasons,
                     "rows": degraded_rows, "fail_closed": fail_closed,
                     "block": fail_closed,
                     "blocks": sorted(blocks),
                     "received_receipts": receipt_count},
        "deferred_read": deferred,
        "ctx_gate": gate,
    }
    summary["output_bytes"] = text_bytes(render_pickup_text(summary))
    _observe_first_report(root, runtime, ctx, read_total, summary,
                          degraded, fail_closed, gate)
    return summary


def _observe_first_report(root: Path, runtime: str, ctx: int | None,
                          read_total: int, summary: dict, degraded: bool,
                          fail_closed: bool, gate: dict) -> None:
    record_observation(root, {
        "kind": "first-report", "runtime": runtime, "ctx": ctx,
        "handoff_read_bytes": read_total,
        "commands": summary["commands"], "degraded": degraded,
        "fail_closed": fail_closed, "gate": gate.get("state"),
    })


def render_pickup_text(summary: dict) -> str:
    lines = [
        f"handoff_read_bytes={summary['handoff_read_bytes']}",
        f"first_report={summary['first_report']}",
        f"flow={','.join(summary['flows']) or '无'}",
        f"next_step={clip(summary.get('next_step') or '—', 160)}",
        f"pending={','.join(summary['pending_receipts']) or '无'}",
        f"degraded={'yes' if summary['degraded']['active'] else 'no'}",
        f"ctx_gate={summary['ctx_gate'].get('state', 'unknown')}",
    ]
    text = "\n".join(lines) + "\n"
    if text_bytes(text) > 1024:
        raw = text.encode("utf-8")[:1000]
        text = raw.decode("utf-8", errors="ignore") + "\n…（首报输出截断）\n"
    return text


def check_snapshots(root: Path, *, now: datetime | None = None) -> dict:
    now = now or utc_now()
    rows: dict[str, list[str]] = {}
    for flow in list_snapshot_flows(root):
        text, _size, _truncated = _read_capped(snapshot_path(root, flow),
                                               SNAPSHOT_MAX_BYTES)
        fields, _body = parse_snapshot(text)
        rows[flow] = validate_snapshot(fields, now=now)
    return {"ok": not any(rows.values()), "flows": rows}
