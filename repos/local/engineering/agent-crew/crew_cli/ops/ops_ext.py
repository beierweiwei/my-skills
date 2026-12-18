#!/usr/bin/env python3
"""T243：crew-ops 扩展（agent show 详情 / wait / receipt 字段化与校验 / plan / progress）。

crew ops 调用 bind_ops(module) 注入自身后复用其数据读取/输出帽/错误类型，
不复制现有实现；测试可继续在 crew-ops 模块上 mock 数据源。
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

from ..core import config as crew_config
from ..core import util as crew_util  # noqa: E402
from ..guard import workers as crew_workers  # noqa: E402

_OPS = None


def bind_ops(module) -> None:
    global _OPS
    _OPS = module


def _o():
    if _OPS is None:
        raise RuntimeError("crew_ops_ext 未绑定 crew-ops 模块")
    return _OPS


CTX_TS_PREFIX = "statusline 文件 "
WAIT_TARGETS = ("unread-receipt", "agent-idle", "agent-done", "task-change")
WAIT_DEFAULT_TIMEOUT, WAIT_MAX_TIMEOUT = 30.0, 300.0
WAIT_DEFAULT_INTERVAL, WAIT_MIN_INTERVAL = 5.0, 0.01
AGENT_RECENT_COUNT, AGENT_FULL_RECENT_COUNT = 3, 8
PLAN_EXCERPT_LINES, PLAN_LINE_CHARS = 10, 240
PROGRESS_DEFAULT_LINES, PROGRESS_MAX_LINES, PROGRESS_LINE_CHARS = 10, 200, 240
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
FIELD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
FIELD_ALIASES = {"id": "receipt_id"}
RECEIPT_FIELDS_FALLBACK = (
    "receipt_id", "from", "runtime", "task", "status", "commit",
    "evidence", "work_slot", "findings", "summary", "ts")


def _agent_log_summary(crew: Path, name: str, recent: int) -> dict:
    rows: list[dict] = []
    last_compact = None
    try:
        with (crew / "agent-log.jsonl").open(
                "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict) or str(row.get("agent") or "") != name:
                    continue
                brief = {k: row[k] for k in ("ts", "action", "task", "sender",
                                             "delivery", "result")
                         if row.get(k) not in (None, "")}
                if row.get("compact"):
                    brief["compact"] = True
                rows = (rows + [brief])[-recent:]
                if row.get("compact") or "compact" in str(row.get("action") or ""):
                    last_compact = brief
    except OSError:
        pass
    return {"last": rows[-1] if rows else None, "recent": rows,
            "last_compact": last_compact}


def _ctx_snapshot(crew: Path, worker: dict) -> dict:
    """ctx 展示值：只读 statusline ctx 文件（唯一源，不读屏）；缺失/过期→unknown。"""
    pane, cwd, session = crew_util.agent_ctx_keys(worker)
    ctx_k, note = crew_util.read_ctx_file(
        crew, pane=pane, cwd=cwd, session=session)
    if ctx_k is not None:
        ts = None
        if note.startswith(CTX_TS_PREFIX):
            name = note[len(CTX_TS_PREFIX):].strip()
            try:
                ts = json.loads((crew / "ctx" / name).read_text(
                    encoding="utf-8")).get("ts") or None
            except (OSError, ValueError, AttributeError):
                ts = None
        return {"ctx_percent": round(ctx_k / 10.0, 1), "ctx_k": ctx_k,
                "ctx_source": note, "last_ctx_at": ts, "ctx_note": ""}
    return {"ctx_percent": None, "ctx_k": None, "ctx_source": "unknown",
            "last_ctx_at": None, "ctx_note": note}


def _agent_payload(root: Path, worker: dict, *, full: bool) -> dict:
    crew = _o()._crew_dir(root)
    recent = AGENT_FULL_RECENT_COUNT if full else AGENT_RECENT_COUNT
    log = _agent_log_summary(crew, worker["name"], recent)
    ctx = _ctx_snapshot(crew, worker)
    helm = _o()._load_cfg(root).get("helm")
    helm = helm if isinstance(helm, dict) else {}
    warn = float(helm.get("ctxWarn", crew_config.CTX_WARN)) * 100
    handoff = float(helm.get("ctxHandoff", crew_config.CTX_HANDOFF)) * 100
    pct = ctx["ctx_percent"]
    state = ("unknown" if pct is None else "handoff" if pct >= handoff
             else "suggested" if pct >= warn else "ok")
    return {
        "name": worker["name"], "pane": worker["pane"] or "",
        "role": worker["role"], "status": worker["agent_status"],
        "active": bool(worker["active"]), "reasons": list(worker["reasons"]),
        "receipt_pending": len(worker["receipt_pending"]),
        "receipt_ids": list(worker["receipt_pending"]),
        "in_flight": worker["in_flight"], "background": worker["background_shells"],
        "background_unknown": bool(worker["background_unknown"]), **ctx,
        "compact_state": state,
        "compact_suggested": bool(pct is not None and pct >= warn),
        "compact_flag": bool(pct is not None and pct >= handoff),
        "last_compact": log.get("last_compact"), "last_activity": log.get("last"),
        "recent_activities": log.get("recent") or [],
    }


def _fmt_activity(brief: dict | None) -> str:
    if not brief:
        return "-"
    parts = [str(brief.get("ts") or "?")]
    for key in ("action", "task", "sender", "delivery", "result"):
        if brief.get(key) not in (None, ""):
            parts.append(f"{key}={brief[key]}")
    if brief.get("compact"):
        parts.append("compact=1")
    return " ".join(parts)


def _agent_show_text(p: dict, *, full: bool) -> str:
    pct = p.get("ctx_percent")
    ctx_text = "unknown" if pct is None else f"{pct:g}%"
    lines = [
        f"name={p['name']}",
        f"pane={p['pane'] or '?'} role={p['role']} status={p['status']} "
        f"active={int(p['active'])} reasons={','.join(p['reasons']) or 'idle'}",
        f"ctx_percent={ctx_text} ctx_source={p['ctx_source']} "
        f"last_ctx_at={p['last_ctx_at'] or '-'}",
        f"compact_state={p['compact_state']} compact_suggested="
        f"{int(p['compact_suggested'])} compact_flag={int(p['compact_flag'])} "
        f"last_compact={_fmt_activity(p['last_compact'])}",
        f"receipt_pending={p['receipt_pending']} in_flight={p['in_flight']} "
        f"background={p['background']}",
        f"last_activity={_fmt_activity(p['last_activity'])}",
    ]
    if p.get("ctx_note"):
        lines.append(f"ctx_note={p['ctx_note']}")
    if full:
        if p["receipt_ids"]:
            lines.append("receipt_ids=" + ",".join(p["receipt_ids"]))
        lines.extend("activity=" + _fmt_activity(row) for row in p["recent_activities"])
    return "\n".join(lines)


def _parse_wait(args, root: Path) -> tuple[float, float]:
    ops_cfg = _o()._load_cfg(root).get("ops")
    wait_cfg = ops_cfg.get("wait") if isinstance(ops_cfg, dict) else None
    max_timeout = WAIT_MAX_TIMEOUT
    try:
        max_timeout = float((wait_cfg or {}).get("maxTimeoutSeconds", max_timeout))
        if max_timeout <= 0:
            max_timeout = WAIT_MAX_TIMEOUT
    except (TypeError, ValueError, AttributeError):
        max_timeout = WAIT_MAX_TIMEOUT
    timeout = WAIT_DEFAULT_TIMEOUT if args.timeout is None else float(args.timeout)
    interval = (WAIT_DEFAULT_INTERVAL if args.interval is None
                else float(args.interval))
    if timeout < 0:
        raise _o().OpsError("--timeout 不能为负")
    if interval < WAIT_MIN_INTERVAL:
        raise _o().OpsError(f"--interval 最小 {WAIT_MIN_INTERVAL}s")
    return min(timeout, max_timeout), interval


def _receipt_hit(kind: str, target: str | None, item: dict) -> dict:
    summary = " ".join(str(item.get("summary") or "").split())
    if len(summary) > 80:
        summary = summary[:77] + "..."
    rid = str(item.get("receipt_id") or "?")
    status = item.get("status") or "-"
    task = item.get("task") or item.get("task_id") or "-"
    line = (f"hit={kind} id={rid} status={status} from={item.get('from') or '-'} "
            f"task={task} summary={summary or '-'}")
    return {"hit": True, "for": kind, "target": target, "receipt_id": rid,
            "status": item.get("status"), "from": item.get("from"),
            "task": item.get("task") or item.get("task_id"),
            "ts": item.get("ts"), "line": line}


def _task_state_map(root: Path) -> dict[str, str]:
    try:
        return {str(i): str((r or {}).get("state") or "")
                for i, r in _o()._tasks(root).items()}
    except Exception:  # noqa: BLE001 - 事件损坏按空表，等待不崩
        return {}


def _wait_probe(kind: str, target: str | None, root: Path,
                baseline: dict[str, str] | None) -> dict | None:
    if kind == "unread-receipt":
        rows = [r for r in _o()._receipt_rows(root, include_all=False, cross_repo=False)
                if not target or target in {
                    str(r.get("from") or "").strip(),
                    str(r.get("to") or "").strip(),
                    str(r.get("work_slot") or "").strip()}]
        if not rows:
            return None
        item = max(rows, key=lambda r: (str(r.get("ts") or ""),
                                        str(r.get("receipt_id") or "")))
        return _receipt_hit(kind, target, item)
    if kind == "task-change":
        current, old = _task_state_map(root), baseline or {}
        ids = [target] if target else sorted(set(current) | set(old))
        changes = [{"task": i, "old": old.get(i), "new": current.get(i)}
                   for i in ids if old.get(i) != current.get(i)]
        if not changes:
            return None
        first = changes[0]
        line = (f"hit=task-change task={first['task']} "
                f"{first['old'] or '-'}->{first['new'] or '-'}")
        if len(changes) > 1:
            line += f" (+{len(changes) - 1})"
        return {"hit": True, "for": kind, "target": target, "task": first["task"],
                "old": first["old"], "new": first["new"], "changes": changes,
                "line": line}
    if kind == "agent-done":
        done = [r for r in _o()._receipt_rows(root, include_all=False, cross_repo=False)
                if str(r.get("from") or "") == (target or "")
                and str(r.get("status") or "") == "done"]
        if done:
            item = max(done, key=lambda r: (str(r.get("ts") or ""),
                                            str(r.get("receipt_id") or "")))
            return _receipt_hit(kind, target, item)
    result = crew_workers.collect(root)
    worker = next((w for w in result.get("workers") or []
                   if str(w.get("name")) == target), None)
    if worker is None:
        return None
    if (kind == "agent-idle" and not worker.get("active")) or (
            kind == "agent-done" and worker.get("agent_status") == "done"):
        reasons = ",".join(worker.get("reasons") or []) or "idle"
        status = worker.get("agent_status")
        return {"hit": True, "for": kind, "target": target, "agent": target,
                "status": status, "reasons": reasons, "via": "state",
                "line": f"hit={kind} agent={target} status={status} "
                        f"reasons={reasons} via=state"}
    return None


def _cmd_wait(args, root: Path) -> int:
    target = (args.target or "").strip() or None
    if args.for_ in ("agent-idle", "agent-done") and not target:
        raise _o().OpsError(f"wait --for {args.for_} 需要 --target <agent>")
    timeout, interval = _parse_wait(args, root)
    baseline = _task_state_map(root) if args.for_ == "task-change" else None
    started = time.monotonic()
    while True:
        hit = _wait_probe(args.for_, target, root, baseline)
        elapsed = round(time.monotonic() - started, 2)
        if hit is not None:
            if args.json:
                hit.pop("line", None)
                sys.stdout.write(json.dumps({**hit, "elapsed_s": elapsed},
                                            ensure_ascii=False,
                                            separators=(",", ":")) + "\n")
            else:
                sys.stdout.write(f"{hit['line']} elapsed={elapsed}s\n")
            return 0
        if time.monotonic() - started >= timeout:
            if args.json:
                sys.stdout.write(json.dumps({
                    "hit": False, "timeout": True, "for": args.for_,
                    "target": target, "timeout_s": timeout, "elapsed_s": elapsed,
                }, ensure_ascii=False, separators=(",", ":")) + "\n")
            else:
                sys.stdout.write(f"timeout wait --for {args.for_} "
                                 f"target={target or '-'} timeout={timeout:g}s "
                                 f"elapsed={elapsed}s\n")
            return 124
        time.sleep(min(interval, max(0.0, timeout - (time.monotonic() - started))))


def _parse_fields(raw: str | None) -> list[str] | None:
    if raw is None:
        return None
    fields = [part.strip() for part in str(raw).split(",") if part.strip()]
    if not fields:
        raise _o().OpsError("--fields 不能为空（例：--fields receipt_id,status）")
    bad = [name for name in fields if not FIELD_RE.fullmatch(name)]
    if bad:
        raise _o().OpsError(f"--fields 非法: {', '.join(bad)}")
    return list(dict.fromkeys(fields))


def _receipt_value(item: dict, field: str):
    key = FIELD_ALIASES.get(field, field)
    if key == "task" and item.get("task") in (None, ""):
        return item.get("task_id")
    if key == "task_id" and item.get("task_id") is None:
        return item.get("task")
    return item.get(key)


def _fmt_value(value, limit: int = 120) -> str:
    if value is None:
        return "-"
    if isinstance(value, (list, tuple)):
        text = ",".join(str(item) for item in value)
    elif isinstance(value, dict):
        text = json.dumps(value, ensure_ascii=False)
    else:
        text = str(value)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _fmt_receipt_fields(item: dict, fields: list[str], limit: int = 40) -> str:
    return " ".join(f"{n}={_fmt_value(_receipt_value(item, n), limit)}"
                    for n in fields)


def _select_receipt(item: dict, fields: list[str] | None) -> dict:
    if fields is None:
        return item
    return {name: _receipt_value(item, name) for name in fields}


def _pending_line(item: dict, fields: list[str] | None, width: int) -> str:
    return (_fmt_receipt_fields(item, fields, width) if fields is not None
            else _o()._fmt_receipt(item, summary_limit=width))


def _receipt_contract():
    """回执字段/体积/状态契约真源在 receipts.msg.common（包内直连，替代子脚本加载）。"""
    from ..receipts.msg import common as msg_common

    try:
        return (tuple(msg_common.RECEIPT_FIELDS), int(msg_common.RECEIPT_MAX_BYTES),
                tuple(msg_common.STATUSES))
    except Exception:  # noqa: BLE001 - 旧安装回退常量
        return (RECEIPT_FIELDS_FALLBACK, 4096, ("done", "blocked", "captain"))


def _verify_receipt(path: Path, receipt) -> dict:
    fields, max_bytes, statuses = _receipt_contract()
    issues: list[str] = []
    try:
        size = path.stat().st_size
    except OSError as exc:
        issues.append(f"size unreadable: {exc}")
        size = -1
    if not isinstance(receipt, dict):
        issues.append("json: not an object")
    else:
        rid = receipt.get("receipt_id")
        if str(rid or "") != path.stem:
            issues.append(f"receipt_id={rid!r} != filename {path.stem!r}")
        missing = [name for name in fields if name not in receipt]
        if missing:
            issues.append("missing fields: " + ", ".join(missing))
        if receipt.get("status") not in statuses:
            issues.append(f"status invalid: {receipt.get('status')!r}")
    if size > max_bytes:
        issues.append(f"size {size}B > {max_bytes}B")
    return {"ok": not issues, "issues": issues, "size_bytes": size,
            "max_bytes": max_bytes, "fields_required": list(fields)}


def _emit_verify_result(args, path: Path, receipt, result: dict,
                        fields: list[str] | None) -> int:
    if args.json:
        sys.stdout.write(json.dumps({
            "path": str(path), "verify": result,
            "receipt": (_select_receipt(receipt, fields)
                        if isinstance(receipt, dict) else receipt),
        }, ensure_ascii=False, separators=(",", ":")) + "\n")
        return 0 if result["ok"] else 1
    issues = "; ".join(result["issues"]) or "-"
    lines = [f"path={path}", f"verify={'pass' if result['ok'] else 'fail'} "
             f"size={result['size_bytes']}B/{result['max_bytes']}B issues={issues}"]
    if isinstance(receipt, dict):
        for key in ("receipt_id", "status", "kind", "from", "to",
                    "task_id", "task", "commit", "summary"):
            if key in receipt:
                lines.append(f"{key}={_fmt_value(receipt.get(key), 160)}")
    lines.append("详情: crew ops receipt show <id> --json")
    _o()._emit("\n".join(lines), _o().CAP_L2, "receipt-verify",
          _o()._resolve_root(getattr(args, "root", None)))
    return 0 if result["ok"] else 1


def _clip_line(line: str, width: int = PLAN_LINE_CHARS) -> str:
    text = line.rstrip("\r")
    return text if len(text) <= width else text[:width - 1] + "…"


def _resolve_flow_file(root: Path, flow: str, names: tuple[str, ...]) -> Path:
    flow = _o()._validate_flow(flow)
    folder = root / ".planning" / flow
    for name in names:
        if (folder / name).is_file():
            return folder / name
    planning = root / ".planning"
    available = [child.name for child in sorted(planning.iterdir())
                 if planning.is_dir() and child.is_dir()
                 and not child.name.startswith(("_", "."))
                 and any((child / n).is_file() for n in names)] if planning.is_dir() else []
    hint = "、".join(available[:12]) + ("…" if len(available) > 12 else "")
    raise _o().OpsError(f"{'/'.join(names)} 不存在: .planning/{flow}/"
                   + (f"；可用流: {hint}" if hint else "；无可用流"))


def _section_range(lines: list[str], section: str) -> tuple[int, int] | None:
    target = section.strip().lstrip("#").strip().casefold()
    if not target:
        raise _o().OpsError("--section 不能为空")
    headings = []
    for idx, line in enumerate(lines):
        match = HEADING_RE.match(line)
        if match:
            headings.append((idx, len(match.group(1)), match.group(2).strip()))
    chosen = next((h for h in headings if h[2].casefold() == target), None)
    if chosen is None:
        chosen = next((h for h in headings if target in h[2].casefold()), None)
    if chosen is None:
        return None
    start, level = chosen[0], chosen[1]
    end = next((idx for idx, lvl, _ in headings if idx > start and lvl <= level),
               len(lines))
    return start, end


def _excerpt_select(lines: list[str], query: str | None,
                    section: str | None) -> tuple[list[int], bool]:
    candidates = list(range(len(lines)))
    if section:
        span = _section_range(lines, section)
        if span is None:
            return [], True
        candidates = list(range(span[0], span[1]))
    if query:
        needle = query.casefold()
        candidates = [idx for idx in candidates if needle in lines[idx].casefold()]
    return [idx + 1 for idx in candidates], False


def _cmd_plan_show(args, root: Path) -> int:
    path = _resolve_flow_file(root, args.flow, ("task_plan.md", "plan.md"))
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise _o().OpsError(f"plan 不可读: {path}: {exc}") from exc
    numbers, missing = _excerpt_select(lines, args.query, args.section)
    header = (f"plan={path} total_lines={len(lines)} "
              f"query={args.query or '-'} section={args.section or '-'}")
    if missing:
        return _o()._emit(f"{header}\nsection 未命中: {args.section}；完整: {path}",
                     _o().CAP_L2, "plan-show", root, full=args.full)
    if args.query and not numbers:
        return _o()._emit(f"{header}\n未命中: {args.query}；完整: {path}",
                     _o().CAP_L2, "plan-show", root, full=args.full)
    shown = numbers if args.full else numbers[:PLAN_EXCERPT_LINES]
    out = [header]
    out.extend(f"L{num}: {_clip_line(lines[num - 1])}" for num in shown)
    if not numbers:
        out.append("（空）")
    out.append(f"... 其余 {len(numbers) - len(shown)} 条见 {path}"
               if len(shown) < len(numbers) else f"完整: {path}")
    return _o()._emit("\n".join(out), _o().CAP_L2, "plan-show", root, full=args.full)


def _progress_body(path: Path, total: int, kept: list[tuple[int, str]],
                   dropped: int) -> str:
    start = kept[0][0] if kept else total + 1
    parts = [f"progress={path} total_lines={total} showing={len(kept)} from=L{start}"]
    if dropped:
        parts.append(f"... 更早 {dropped} 行见 {path}")
    parts.extend(f"L{num}: {text}" for num, text in kept)
    if not dropped:
        parts.append(f"完整: {path}")
    return "\n".join(parts)


def _cmd_progress_tail(args, root: Path) -> int:
    lines_n = PROGRESS_DEFAULT_LINES if args.lines is None else int(args.lines)
    if lines_n < 1 or lines_n > PROGRESS_MAX_LINES:
        raise _o().OpsError(f"--lines 需在 1..{PROGRESS_MAX_LINES} 之间: {lines_n}")
    path = _resolve_flow_file(root, args.flow, ("progress.md",))
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise _o().OpsError(f"progress 不可读: {path}: {exc}") from exc
    total = len(lines)
    dropped = max(0, total - lines_n)
    kept = [(idx + 1, _clip_line(lines[idx], PROGRESS_LINE_CHARS))
            for idx in range(dropped, total)]
    while kept:
        text = _progress_body(path, total, kept, dropped)
        if len((text + "\n").encode("utf-8")) <= _o().CAP_L2:
            break
        kept.pop(0)
        dropped += 1
    if not kept:
        text = f"progress={path} total_lines={total}（单行超帽）\n... 全文见 {path}"
    sys.stdout.write(text + "\n")
    return 0

PROGRESS_APPEND_DEFAULT_SECTION = "自动驾驶里程"
PROGRESS_APPEND_MAX_BYTES = 4096


def _cmd_progress_append(args, root: Path) -> int:
    """T249：统一 progress 写入入口（格式校验 + 原子写 + 兼容 rotation 倒序约定）。

    写入位置：目标 progress.md 的 `## <section>`（默认「自动驾驶里程」）标题下首行，
    保持「最新在顶部」的既有轮转/读取约定；entry 必须单行，自动补 `- ` 前缀。
    """
    entry = str(getattr(args, "entry", "") or "").strip()
    if not entry:
        raise _o().OpsError("progress append 需要 --entry <单行文本>")
    if "\n" in entry or "\r" in entry:
        raise _o().OpsError("--entry 必须是单行文本（禁止换行）")
    if len(entry.encode("utf-8")) > PROGRESS_APPEND_MAX_BYTES:
        raise _o().OpsError(f"--entry 超过 {PROGRESS_APPEND_MAX_BYTES}B 上限")
    if not entry.startswith(("- ", "## ")):
        entry = "- " + entry
    section = str(getattr(args, "section", "") or PROGRESS_APPEND_DEFAULT_SECTION).strip()
    if not section or section.startswith("#"):
        raise _o().OpsError("--section 需为章节标题（不带 #）")
    path = _resolve_flow_file(root, args.flow, ("progress.md",))
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise _o().OpsError(f"progress 不可读: {path}: {exc}") from exc
    lines = text.splitlines()
    heading = f"## {section}"
    idx = next((i for i, line in enumerate(lines)
                if line.strip() == heading), None)
    if idx is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.extend([heading, entry])
    else:
        lines.insert(idx + 1, entry)
    new_text = "\n".join(lines).rstrip("\n") + "\n"
    try:
        crew_util.atomic_write_text(path, new_text)
    except OSError as exc:
        raise _o().OpsError(f"progress 写入失败: {path}: {exc}") from exc
    sys.stdout.write(f"progress appended: {path}\n{entry}\n")
    return 0


PLAN_NEXT_STEP_SECTION = "Next Step"
PLAN_NEXT_STEP_MAX_ITEMS = 10
PLAN_NEXT_STEP_MAX_CHARS = 200
NEXT_STEP_DONE_RE = re.compile(r"✅|\[[xX]\]")
NEXT_STEP_PREFIX_RE = re.compile(r"^-\s*(?:\[(?:x|X| )\]\s*)?")


def _next_step_body(line: str) -> str:
    return NEXT_STEP_PREFIX_RE.sub("", line.strip()).strip()


def _normalize_next_step_entry(raw: object) -> str:
    text = str(raw or "").strip()
    if not text:
        raise _o().OpsError("plan next-step 需要非空条目文本")
    if "\n" in text or "\r" in text:
        raise _o().OpsError("Next Step 条目必须是单行文本（禁止换行）")
    if not text.startswith("- "):
        text = "- " + text
    if NEXT_STEP_DONE_RE.search(text):
        raise _o().OpsError(
            "Next Step 只留未完成动作（禁止 ✅/[x]）；完成项请迁入 `## 最近完成`")
    body = _next_step_body(text)
    if not body:
        raise _o().OpsError("Next Step 条目正文不能为空")
    if len(body) > PLAN_NEXT_STEP_MAX_CHARS:
        raise _o().OpsError(
            f"Next Step 单行 {len(body)} 字符超过上限 "
            f"{PLAN_NEXT_STEP_MAX_CHARS}；压成一行可执行动作")
    return text


def _next_step_span(lines: list[str]) -> tuple[int, int] | None:
    for idx, line in enumerate(lines):
        match = HEADING_RE.match(line)
        if not (match and len(match.group(1)) == 2
                and match.group(2).strip() == PLAN_NEXT_STEP_SECTION):
            continue
        end = len(lines)
        for nxt in range(idx + 1, len(lines)):
            head = HEADING_RE.match(lines[nxt])
            if head and len(head.group(1)) <= 2:
                end = nxt
                break
        return idx, end
    return None


def _next_step_entries(lines: list[str], span: tuple[int, int]) -> list[str]:
    start, end = span
    return [line.strip() for line in lines[start + 1:end] if line.strip()]


def _render_next_step_section(entries: list[str],
                              *, has_next_heading: bool) -> list[str]:
    body: list[str] = []
    if entries:
        body.extend(["", *entries])
    if has_next_heading:
        body.append("")
    return body


def _plan_next_step_path(root: Path, flow: str) -> Path:
    ops = _o()
    try:
        return _resolve_flow_file(root, flow, ("task_plan.md", "plan.md"))
    except ops.OpsError as exc:
        raise ops.OpsError(
            f"{exc}；下一步：核对 --flow（`crew ops plan show --flow <流>`），"
            "或先在 .planning/<流>/ 建 task_plan.md") from exc


def _next_step_matches(entry: str, needle: str) -> bool:
    raw = needle.strip()
    body = _next_step_body(raw)
    if not body:
        return False
    return (entry == raw or _next_step_body(entry) == body
            or body.casefold() in _next_step_body(entry).casefold())


def _apply_next_step_append(args, entries: list[str]) -> str:
    ops = _o()
    entry = _normalize_next_step_entry(args.append)
    if len(entries) + 1 > PLAN_NEXT_STEP_MAX_ITEMS:
        raise ops.OpsError(
            f"Next Step 上限 {PLAN_NEXT_STEP_MAX_ITEMS} 条：现有 {len(entries)} 条，"
            "追加将超限；先用 --remove 移除完成/过期项或 --set 重排")
    entries.append(entry)
    return "append"


def _apply_next_step_remove(args, entries: list[str]) -> str:
    ops = _o()
    needle = str(args.remove or "").strip()
    if not needle or "\n" in needle or "\r" in needle:
        raise ops.OpsError("--remove 需要单行非空匹配文本（整条或唯一子串）")
    matches = [i for i, line in enumerate(entries)
               if _next_step_matches(line, needle)]
    if not matches:
        current = "；".join(entries[:5]) or "（空）"
        raise ops.OpsError(
            f"未找到匹配条目: {needle}；现有: {current}；"
            "可先 `crew ops plan show --flow <流> --section 'Next Step' --full` 核对")
    if len(matches) > 1:
        raise ops.OpsError(
            f"匹配到 {len(matches)} 条（{needle}），请用更精确的整条文本")
    entries.pop(matches[0])
    return "remove"


def _apply_next_step_set(args, entries: list[str]) -> str:
    ops = _o()
    raw = list(getattr(args, "set", None) or [])
    if not raw:
        raise ops.OpsError("--set 至少给一条 Next Step 条目（可重复传 --set）")
    entries[:] = [_normalize_next_step_entry(item) for item in raw]
    if len(entries) > PLAN_NEXT_STEP_MAX_ITEMS:
        raise ops.OpsError(
            f"Next Step 上限 {PLAN_NEXT_STEP_MAX_ITEMS} 条：--set 给了 "
            f"{len(entries)} 条")
    return "set"


def _cmd_plan_next_step(args, root: Path) -> int:
    """T251：plan Next Step 统一写入口（追加/移除/整体设置；只改该节、原子写）。"""
    ops = _o()
    flow = str(getattr(args, "flow", "") or "")
    path = _plan_next_step_path(root, flow)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ops.OpsError(
            f"plan 不可读: {path}: {exc}；下一步：检查权限或 "
            f"`crew ops plan show --flow {flow}`") from exc
    lines = text.splitlines()
    span = _next_step_span(lines)
    if span is None:
        raise ops.OpsError(
            f"plan 缺少 `## Next Step` 节: {path}；下一步：按 "
            "`templates/plans/stream-task_plan.md` 补骨架或 "
            f"`crew ops plan show --flow {flow}` 核对章节")
    entries = _next_step_entries(lines, span)
    if getattr(args, "append", None) is not None:
        action = _apply_next_step_append(args, entries)
    elif getattr(args, "remove", None) is not None:
        action = _apply_next_step_remove(args, entries)
        if len(entries) > PLAN_NEXT_STEP_MAX_ITEMS:
            print(f"crew-ops: 提醒：Next Step 仍有 {len(entries)} 条"
                  f"（上限 {PLAN_NEXT_STEP_MAX_ITEMS}），请继续清理",
                  file=sys.stderr)
    else:
        action = _apply_next_step_set(args, entries)
    start, end = span
    new_lines = lines[:start + 1] + _render_next_step_section(
        entries, has_next_heading=end < len(lines)) + lines[end:]
    new_text = "\n".join(new_lines) + ("\n" if text.endswith("\n") else "")
    try:
        crew_util.atomic_write_text(path, new_text)
    except OSError as exc:
        raise ops.OpsError(f"plan Next Step 写入失败: {path}: {exc}") from exc
    sys.stdout.write(f"plan next-step {action}: {path}\n")
    sys.stdout.write("".join(f"{line}\n" for line in entries)
                     if entries else "（空）\n")
    return 0


def _receipt_show(args, crew: Path, root: Path, fields) -> int:
    ops = _o()
    path = crew / "inbox" / f"{args.target}.json"
    if not path.is_file():
        raise ops.OpsError(
            f"receipt 不存在: {args.target}；下一跳 crew ops receipt pending")
    if args.file:
        sys.stdout.write(f"path: {path}\n")
        return 0
    try:
        receipt = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        if getattr(args, "verify", False) and isinstance(exc, ValueError):
            result = _verify_receipt(path, None)
            result["issues"].insert(0, f"json invalid: {exc}")
            return _emit_verify_result(args, path, None, result, fields)
        raise ops.OpsError(f"receipt 不可读: {path}: {exc}") from exc
    if getattr(args, "verify", False):
        return _emit_verify_result(args, path, receipt,
                                   _verify_receipt(path, receipt), fields)
    if args.json:
        sys.stdout.write(json.dumps(_select_receipt(receipt, fields),
                                    ensure_ascii=False,
                                    separators=(",", ":")) + "\n")
        return 0
    lines = [f"path={path}"]
    if fields is not None:
        lines.append(_fmt_receipt_fields(receipt, fields, limit=160))
    else:
        for key in ("receipt_id", "status", "kind", "from", "to", "task_id",
                    "task", "ts", "summary", "evidence", "missing"):
            if key in receipt:
                lines.append(f"{key}={receipt.get(key)}")
    lines.append(f"详情: crew ops receipt show {args.target} --json")
    return ops._emit("\n".join(lines), ops.CAP_L2, "receipt-show", root,
                     full=args.full)


def _receipt_pending_preview(rows: list[dict], header: str, show_n: int,
                             fields, root: Path) -> int:
    ops = _o()
    total = len(rows)
    full_text = "\n".join(
        [header] + [_pending_line(r, fields, 40) for r in rows]) + "\n"
    path = ops._scratch_write(root, "receipt-pending", full_text)
    lines = [f"{header}（显示前 {show_n}）"]
    lines.extend(_pending_line(r, fields, 40) for r in rows[:show_n])
    pointer = f"... 其余 {total - show_n} 条；全文: {path}"
    lines.append(pointer)
    text = "\n".join(lines)
    while len((text + "\n").encode("utf-8")) > ops.CAP_L1 and len(lines) > 2:
        lines.pop(-2)
        lines[-1] = pointer
        text = "\n".join(lines)
    sys.stdout.write(text + "\n")
    return 0


def _receipt_pending(args, root: Path, fields) -> int:
    ops = _o()
    rows = ops._receipt_rows(root, include_all=args.all,
                             cross_repo=args.cross_repo)
    total = len(rows)
    limit = getattr(args, "limit", None)
    if limit is not None and limit < 0:
        raise ops.OpsError("--limit 不能为负")
    if args.json:
        shown = rows if limit is None else rows[:limit]
        sys.stdout.write(json.dumps(
            {"total": total, "receipts": [_select_receipt(r, fields) for r in shown]},
            ensure_ascii=False, separators=(",", ":")) + "\n")
        return 0
    header = (f"receipt pending（{'全量' if args.all else '未消费'}"
              f"{'+跨仓' if args.cross_repo else ''}）{total}")
    if not rows:
        return ops._emit(header + "\n无；下一跳 crew msg ls --all",
                         ops.CAP_L1, "receipt-pending", root, full=args.full)
    show_n = total if args.full else min(
        total, ops.PENDING_PREVIEW if limit is None else limit)
    if show_n < total:
        return _receipt_pending_preview(rows, header, show_n, fields, root)
    lines = [header] + [_pending_line(r, fields, 40) for r in rows]
    return ops._emit("\n".join(lines), ops.CAP_L1, "receipt-pending", root,
                     full=args.full)


def cmd_receipt(name: str, args, root: Path) -> int:
    fields = _parse_fields(getattr(args, "fields", None))
    if name == "show":
        return _receipt_show(args, _o()._crew_dir(root), root, fields)
    return _receipt_pending(args, root, fields)

def cmd_agent_show(worker: dict, args, root: Path) -> int:
    ops = _o()
    payload = _agent_payload(root, worker, full=args.full)
    if args.json:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False,
                                    separators=(",", ":")) + "\n")
        return 0
    return ops._emit(_agent_show_text(payload, full=args.full), ops.CAP_L2,
                     "agent-show", root, full=args.full)


def cmd_wait(args, root: Path) -> int:
    return _cmd_wait(args, root)


def cmd_plan_show(args, root: Path) -> int:
    return _cmd_plan_show(args, root)


def cmd_plan(args, root: Path) -> int:
    action = getattr(args, "action", None)
    if action == "next-step":
        return _cmd_plan_next_step(args, root)
    if action in ("show", None):
        return _cmd_plan_show(args, root)
    from . import plan_write
    return plan_write.cmd_plan_write(args, root)


def cmd_plan_next_step(args, root: Path) -> int:
    return _cmd_plan_next_step(args, root)


def cmd_progress_tail(args, root: Path) -> int:
    return _cmd_progress_tail(args, root)


def cmd_progress_append(args, root: Path) -> int:
    return _cmd_progress_append(args, root)


def cmd_config(args, root: Path) -> int:
    """编排设置一键查询：输出 parallel.enabled / parallel.max（含来源）。"""
    cfg = crew_config.load_config(root)
    enabled, max_parallel = crew_config.parallel_settings(cfg)
    payload = {"parallel": {"enabled": enabled, "max": max_parallel}}
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    print(f"parallel.enabled = {str(enabled).lower()}")
    print(f"parallel.max = {max_parallel}")
    return 0
