#!/usr/bin/env python3
"""T185：任务状态表 + 派单前查重（只读）。

三段：执行中（agent-log 有派单、无对应回执）/ 近 1 天已完成（inbox done）/
待办（portfolio Backlog 未终态）。供 `dispatch.py prompt/notify` 发送前查重，
也可独立输出 ≤2KB 状态表。

用法:
    python3 scripts/crew_taskstate.py [--json] [--task T181] [--target <agent>]
                                      [--hours 24] [--root <path>]
退出码: 0 正常；3 根目录/crew 目录不可读。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.dont_write_bytecode = True
SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import crew_paths  # noqa: E402

STATE_MAX_BYTES = 2048
STATE_MAX_LINES = 10
DEFAULT_HOURS = 24
IN_FLIGHT_TTL_MINUTES = 120
TERMINAL_MARKS = ("✅", "完成", "closed", "done", "已闭环", "已归档")
LOG_TAIL_LINES = 5000
TASK_SUFFIX_RE = re.compile(
    r"[-_](?:r|round)\d+$|[-_](?:fix|rework|addendum|patch|p\d+)$",
    re.IGNORECASE)


def _parse_ts(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _iso_now(now: datetime | None = None) -> datetime:
    return now or datetime.now(timezone.utc)


def _load_json_lines(path: Path) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-LOG_TAIL_LINES:]
    except OSError:
        return []
    rows: list[dict] = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _read_receipts(crew_dir: Path) -> list[dict]:
    folder = crew_dir / "inbox"
    if not folder.is_dir():
        return []
    receipts: list[dict] = []
    for path in sorted(folder.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            data.setdefault("receipt_id", path.stem)
            receipts.append(data)
    return receipts


def receipts(crew_dir: Path) -> list[dict]:
    """公开只读入口：inbox 回执列表（复用候选查询等不重复实现扫描）。"""
    return _read_receipts(crew_dir)


def _task_key(value: object) -> str:
    return str(value or "").strip().casefold()


def normalize_task(value: object) -> str:
    """去掉 -r2/-round2/-fix/-rework/-addendum 等轮次/状态后缀。"""
    key = _task_key(value)
    while True:
        stripped = TASK_SUFFIX_RE.sub("", key)
        if stripped == key:
            return key
        key = stripped


def task_matches(left: object, right: object) -> bool:
    """同 task 归一化匹配：全等或前缀 + 分隔符（T181 vs T181-T186）。"""
    first, second = normalize_task(left), normalize_task(right)
    if not first or not second:
        return False
    if first == second:
        return True
    shorter, longer = (first, second) if len(first) <= len(second) else (second, first)
    return longer.startswith(shorter) and longer[len(shorter)] in "-_/"


def _completed_by(receipts: list[dict], agent: str, task: str,
                  since: datetime) -> dict | None:
    """该 agent 在派单后是否有对应回执；task 为空时按 agent+时间窗匹配。"""
    for receipt in sorted(receipts, key=lambda item: str(item.get("ts", "")),
                          reverse=True):
        if str(receipt.get("from") or "") != agent:
            continue
        if task and not task_matches(receipt.get("task"), task):
            continue
        if receipt.get("status") not in ("done", "blocked", "captain"):
            continue
        ts = _parse_ts(receipt.get("ts"))
        if ts is not None and ts >= since:
            return receipt
    return None


def in_flight(crew_dir: Path, hours: int = DEFAULT_HOURS,
              now: datetime | None = None,
              ttl_minutes: int = IN_FLIGHT_TTL_MINUTES) -> list[dict]:
    """agent-log 最近派单后未收到对应回执 → 执行中；超过 TTL 自动过期。"""
    current = _iso_now(now)
    cutoff = current - timedelta(hours=hours)
    ttl_cutoff = current - timedelta(minutes=max(1, ttl_minutes))
    receipts = _read_receipts(crew_dir)
    latest: dict[str, dict] = {}
    for row in _load_json_lines(crew_dir / "agent-log.jsonl"):
        if row.get("action") != "prompt" or row.get("result") != "ok":
            continue
        ts = _parse_ts(row.get("ts"))
        if ts is None or ts < cutoff or ts < ttl_cutoff:
            continue
        agent = str(row.get("agent") or "")
        if not agent:
            continue
        key = f"{agent}\0{_task_key(row.get('task'))}"
        if key not in latest or ts >= latest[key]["_ts"]:
            latest[key] = {**row, "_ts": ts}
    rows: list[dict] = []
    for row in latest.values():
        agent = str(row.get("agent") or "")
        since = max(cutoff, row["_ts"])
        if _completed_by(receipts, agent, row.get("task") or "", since):
            continue
        rows.append({"agent": agent, "task": row.get("task") or "（空 task）",
                     "ts": row["_ts"].isoformat().replace("+00:00", "Z"),
                     "digest": row.get("message_digest") or ""})
    rows.sort(key=lambda item: item["ts"], reverse=True)
    return rows


def recent_done(crew_dir: Path, hours: int = DEFAULT_HOURS,
                now: datetime | None = None) -> list[dict]:
    cutoff = _iso_now(now) - timedelta(hours=hours)
    rows = []
    for receipt in _read_receipts(crew_dir):
        if receipt.get("status") != "done":
            continue
        ts = _parse_ts(receipt.get("ts"))
        if ts is None or ts < cutoff:
            continue
        rows.append({"agent": str(receipt.get("from") or ""),
                     "task": str(receipt.get("task") or ""),
                     "ts": str(receipt.get("ts") or ""),
                     "receipt": str(receipt.get("receipt_id") or "")})
    rows.sort(key=lambda item: item["ts"], reverse=True)
    return rows


def _find_portfolio(root: Path) -> Path | None:
    try:
        cfg_path = root / ".crew" / "orchestration.json"
        if not cfg_path.is_file():
            cfg_path = root / ".planning" / "orchestration.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    pattern = str(cfg.get("portfolioMatch") or "*portfolio*")
    planning = root / ".planning"
    if not planning.is_dir():
        return None
    for path in sorted(planning.glob("*/task_plan.md")):
        if Path(path.parent.name).match(pattern):
            return path
    return None


def todo(root: Path) -> list[dict]:
    """portfolio Backlog 中非终态的 T 行。"""
    plan = _find_portfolio(root)
    if plan is None:
        return []
    rows: list[dict] = []
    in_backlog = False
    try:
        lines = plan.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        if line.startswith("## "):
            in_backlog = line.strip().lower().startswith("## backlog")
            continue
        if not in_backlog or not line.lstrip().startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 5 or not cells[0].upper().startswith("T"):
            continue
        if any(mark in cells[-1] for mark in TERMINAL_MARKS):
            continue
        rows.append({"id": cells[0], "goal": cells[1],
                     "priority": cells[2], "status": cells[-1]})
    return rows


def check(root: Path, crew_dir: Path, task: str | None = None,
          target: str | None = None, digest: str | None = None,
          hours: int = DEFAULT_HOURS,
          ttl_minutes: int = IN_FLIGHT_TTL_MINUTES) -> list[dict]:
    """发送前查重：同 task 命中在途/近 1 天完成；同目标+同正文命中在途。"""
    match_task = normalize_task(task)
    matches: list[dict] = []
    if match_task:
        for row in in_flight(crew_dir, hours, ttl_minutes=ttl_minutes):
            if task_matches(row.get("task"), task):
                matches.append({**row, "source": "in-flight"})
        for row in recent_done(crew_dir, hours):
            if task_matches(row.get("task"), task):
                matches.append({**row, "source": "recent-done"})
    elif target and digest:
        for row in in_flight(crew_dir, hours, ttl_minutes=ttl_minutes):
            if row.get("agent") == target and row.get("digest") == digest:
                matches.append({**row, "source": "in-flight"})
    if target:
        matches = [row for row in matches
                   if not row.get("agent") or row.get("agent") == target] or matches
    return matches


def _cap(lines: list[str], limit: int = STATE_MAX_BYTES) -> tuple[list[str], bool]:
    out: list[str] = []
    used = 0
    for line in lines:
        raw = (line + "\n").encode("utf-8")
        if used + len(raw) > limit:
            return out, True
        out.append(line)
        used += len(raw)
    return out, False


def render(root: Path, crew_dir: Path, task: str | None = None,
           target: str | None = None, hours: int = DEFAULT_HOURS,
           ttl_minutes: int = IN_FLIGHT_TTL_MINUTES) -> str:
    lines = [f"# 任务状态表（近 {hours}h，在途 TTL {ttl_minutes}m）", "## 执行中"]
    active = in_flight(crew_dir, hours, ttl_minutes=ttl_minutes)[:3]
    lines += [f"- {row['task']} @ {row['agent']}" for row in active] or ["- 无"]
    lines.append("## 近 1 天完成")
    done = recent_done(crew_dir, hours)[:3]
    lines += [f"- {row['task']} @ {row['agent']} §{row['receipt']}"
              for row in done] or ["- 无"]
    lines.append("## 待办")
    pending = todo(root)[:4]
    lines += [f"- {row['id']} {row['goal']}" for row in pending] or ["- 无"]
    if task or target:
        hits = check(root, crew_dir, task=task, target=target, hours=hours,
                     ttl_minutes=ttl_minutes)
        lines.append("## 查重")
        lines += [f"- 命中 {row['source']}：{row.get('task')} @ "
                  f"{row.get('agent')} §{row.get('receipt', '—')}" for row in hits]
        if not hits:
            lines.append("- 未命中")
    capped, truncated = _cap(lines)
    if truncated:
        capped.append("〔已截断：`crew_taskstate.py --json` 看全量〕")
    return "\n".join(capped[:STATE_MAX_LINES + 4])


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="任务状态表（执行中/近 1 天完成/待办）与派单查重；只读。")
    parser.add_argument("--root", help="目标仓根（默认 cwd 向上找 .planning）")
    parser.add_argument("--task", help="按 task 查重")
    parser.add_argument("--target", help="按目标 agent 查重")
    parser.add_argument("--hours", type=int, default=DEFAULT_HOURS,
                        help=f"时间窗小时数（默认 {DEFAULT_HOURS}）")
    parser.add_argument("--ttl-minutes", type=int, default=IN_FLIGHT_TTL_MINUTES,
                        help=f"在途行过期分钟数（默认 {IN_FLIGHT_TTL_MINUTES}）")
    parser.add_argument("--json", action="store_true", help="JSON 输出")
    return parser


def _resolve_root(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    current = Path.cwd().resolve()
    for candidate in (current, *current.parents):
        if (candidate / ".planning").is_dir():
            return candidate
    return current


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = _resolve_root(args.root)
    try:
        crew_dir = crew_paths.crew_dir(root)
    except crew_paths.CrewPathsError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    if args.json:
        payload = {"in_flight": in_flight(crew_dir, args.hours,
                                          ttl_minutes=args.ttl_minutes),
                   "recent_done": recent_done(crew_dir, args.hours),
                   "todo": todo(root)}
        if args.task or args.target:
            payload["matches"] = check(root, crew_dir, task=args.task,
                                       target=args.target, hours=args.hours,
                                       ttl_minutes=args.ttl_minutes)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(render(root, crew_dir, task=args.task, target=args.target,
                     hours=args.hours, ttl_minutes=args.ttl_minutes))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
