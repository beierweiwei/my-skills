"""流判定、活跃流排序、新鲜度告警与在途凭据标注。"""

from __future__ import annotations

import fnmatch
import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from .const import (
    ACTIVE_PROGRESS_DAYS,
    DECISION_PENDING_RE,
    DIGEST_SHOW,
    DIGEST_STALE_DAYS,
    HANDOVER_STREAM_NEXT_STEP_MAX,
    NEXT_STEP_TERMINAL_RE,
    PLAN_REF_RE,
    PROGRESS_NAME,
    STREAM_ORPHAN_DAYS,
)
from .model import (
    _DONE_STEP_RE,
    Plan,
    _clip,
    _iter_streams,
    _next_step_lines,
    _row_resolved,
    _tables,
    _todo_body,
)


def _progress_has_recent(path: Path, days: int = ACTIVE_PROGRESS_DAYS,
                         now: datetime | None = None) -> bool:
    """progress 近 N 天有日期条目（`YYYY-MM-DD` 任意位置）即视为近期有记录。"""
    if not path.is_file():
        return False
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    cutoff = (now or datetime.now()).date() - timedelta(days=max(0, days))
    for line in text.splitlines():
        match = re.search(r"\d{4}-\d{2}-\d{2}", line)
        if not match:
            continue
        try:
            stamp = datetime.strptime(match.group(0), "%Y-%m-%d").date()
        except ValueError:
            continue
        if stamp >= cutoff:
            return True
    return False


def _active_stream_plans(plans: list[Plan], portfolio: Plan | None,
                         now: datetime | None = None) -> list[Plan]:
    """活跃流：各流 plan 的 Phase 非全 complete，或该流 progress 近
    ACTIVE_PROGRESS_DAYS 天有记录。portfolio Phases 不再作为唯一依据。"""
    active: list[Plan] = []
    for plan in plans:
        if portfolio is not None and plan.rel == portfolio.rel:
            continue
        if any(status != "complete" for _, status in plan.phases):
            active.append(plan)
        elif _progress_has_recent(plan.path.parent / PROGRESS_NAME, now=now):
            active.append(plan)
    return active


def _latest_progress_date(path: Path) -> date | None:
    """progress 中最新 `YYYY-MM-DD` 日期；无/不可读返回 None。"""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    latest = None
    for line in text.splitlines():
        match = re.search(r"\d{4}-\d{2}-\d{2}", line)
        if not match:
            continue
        try:
            stamp = datetime.strptime(match.group(0), "%Y-%m-%d").date()
        except ValueError:
            continue
        if latest is None or stamp > latest:
            latest = stamp
    return latest


def _next_step_open(plan: Plan) -> bool:
    """Next Step 是否有未完成项（跳过已完成标记）。"""
    for line in plan.sections.get("Next Step", []):
        text = line.strip()
        if text and not _DONE_STEP_RE.match(text):
            return True
    return False


def stream_rows(root: Path, cfg: dict, plans: list[Plan], orphan_days: int = STREAM_ORPHAN_DAYS,
                now: datetime | None = None) -> list[dict]:
    """各流判定（S7）：活跃 / 孤儿 / 待定；portfolio 与 _archive 下 plan 不计。"""
    now = now or datetime.now()
    today = now.date()
    pattern = cfg["portfolioMatch"]
    portfolio = next((p for p in plans if fnmatch.fnmatch(p.path.parent.name, pattern)), None)
    rows: list[dict] = []
    for plan in sorted(plans, key=lambda p: p.rel):
        slug = plan.path.parent.name
        if portfolio is not None and plan.rel == portfolio.rel:
            continue
        if "_archive" in plan.path.parts:
            continue
        statuses = [status for _, status in plan.phases]
        all_complete = bool(statuses) and all(status == "complete" for status in statuses)
        latest = _latest_progress_date(plan.path.parent / PROGRESS_NAME)
        reference = latest or datetime.fromtimestamp(plan.path.stat().st_mtime).date()
        recent = (today - reference).days <= ACTIVE_PROGRESS_DAYS
        if any(status != "complete" for status in statuses) or recent:
            decision = "active"
        elif all_complete and (today - reference).days > orphan_days:
            decision = "orphan"
        else:
            decision = "uncertain"
        rows.append({
            "slug": slug,
            "path": plan.rel,
            "status": ("complete" if all_complete
                       else "in_progress" if statuses else "empty"),
            "latestProgress": latest.isoformat() if latest else "—",
            "lastActive": reference.isoformat(),
            "nextStepOpen": _next_step_open(plan),
            "decision": decision,
        })
    return rows


def streams(root: Path, cfg: dict, plans: list[Plan], orphan_days: int,
            as_json: bool) -> int:
    """--streams：活跃/孤儿/待定清单（人类表格或 JSON）。"""
    rows = stream_rows(root, cfg, plans, orphan_days)
    counts = {key: sum(1 for row in rows if row["decision"] == key)
              for key in ("active", "orphan", "uncertain")}
    if as_json:
        print(json.dumps({"orphanDays": orphan_days, "counts": counts,
                          "streams": rows}, ensure_ascii=False, indent=2))
        return 0
    print(f"流判定（孤儿阈值 {orphan_days} 天）：活跃 {counts['active']} / "
          f"孤儿 {counts['orphan']} / 待定 {counts['uncertain']}")
    print("| slug | Status | 最近 progress | Next Step | 判定 |")
    print("|---|---|---|---|---|")
    for row in rows:
        next_step = "未完成" if row["nextStepOpen"] else "无"
        print(f"| {row['slug']} | {row['status']} | {row['latestProgress']} | "
              f"{next_step} | {row['decision']} |")
    return 0


def _ordered_active_streams(plans: list[Plan], portfolio: Plan | None,
                            now: datetime | None = None) -> list[tuple[str, Plan]]:
    """活跃流（流名, plan）：portfolio 引用者按 portfolio 顺序在前，其余按 rel 排序；
    流名优先取 portfolio Phase 名，未登记流用目录名。"""
    active = _active_stream_plans(plans, portfolio, now=now)
    by_rel = {plan.rel: plan for plan in active}
    ordered: list[tuple[str, Plan]] = []
    seen: set[str] = set()
    if portfolio is not None:
        index = {p.rel: p for p in plans}
        for name, lines in _iter_streams(portfolio):
            ref = next((PLAN_REF_RE.match(l).group(1) for l in lines  # noqa: E741
                        if PLAN_REF_RE.match(l)), "")
            target = index.get(ref.split("#")[0])
            if target is None or target.rel not in by_rel or target.rel in seen:
                continue
            seen.add(target.rel)
            ordered.append((name, by_rel[target.rel]))
    for rel in sorted(by_rel):
        if rel not in seen:
            plan = by_rel[rel]
            ordered.append((plan.path.parent.name, plan))
    return ordered


def _freshness_warnings(streams: list[tuple[str, Plan]], portfolio: Plan | None,
                        now: datetime | None = None) -> list[str]:
    """新鲜度告警：Next Step 终态措辞，或 plan mtime 超 DIGEST_STALE_DAYS 天未更新。"""
    now = now or datetime.now()
    targets: list[tuple[str, Plan]] = list(streams)
    if portfolio is not None:
        targets.append(("portfolio", portfolio))
    warnings: list[str] = []
    for name, plan in targets:
        text = " ".join(_next_step_lines(plan))
        match = NEXT_STEP_TERMINAL_RE.search(text)
        if match:
            warnings.append(
                f"- ⚠ {name}：Next Step 含终态措辞「{match.group(0)}」，请更新 plan")
        try:
            age = (now - datetime.fromtimestamp(plan.path.stat().st_mtime)).days
        except OSError:
            continue
        if age > DIGEST_STALE_DAYS:
            warnings.append(
                f"- ⚠ {name}：plan 已 {age} 天未修改（疑似陈旧，内容未更新）")
    return warnings[:DIGEST_SHOW]


def _unsettled_decisions(streams: list[tuple[str, Plan]]) -> list[str]:
    """活跃流 Decisions/Deviation 未解决项（G6）：Decisions 含待办措辞 +
    Deviation 未标已解决行。"""
    items: list[str] = []
    for name, plan in streams:
        for line in plan.sections.get("Decisions", []):
            if DECISION_PENDING_RE.search(line):
                items.append(f"{name}：{_clip(_todo_body(line), HANDOVER_STREAM_NEXT_STEP_MAX)}")
        for row in _tables(plan.sections.get("Deviation", [])):
            if row and not _row_resolved(row):
                items.append(
                    f"{name} Deviation：{_clip(row[0], HANDOVER_STREAM_NEXT_STEP_MAX)}")
    return items


_INFLIGHT_RE = re.compile(r"在途|待回执|待核收")
_INFLIGHT_CRED_RE = re.compile(
    # T203：裸 hex 不再当作 commit（如「在途 1234567」）；需 commit/receipt
    # 前缀，或 7–40 位 hex 紧跟「提交/commit/sha」上下文。
    r"(?:receipt(?:_id)?\s*[:：=]?\s*[\w./-]+"
    r"|(?:commit|sha|提交|版本)\s*[:：=]?\s*[0-9a-f]{7,40}(?![0-9a-f])"
    r"|[0-9a-f]{7,40}(?![0-9a-f])\s*(?:提交|commit|sha))", re.IGNORECASE)


def _annotate_inflight(line: str) -> str:
    """T201：在途/待核收项缺回执 id 或 commit 时标「凭据待识别」。"""
    if not line or not _INFLIGHT_RE.search(line):
        return line
    if _INFLIGHT_CRED_RE.search(line):
        return line
    return f"{line}（凭据待识别）"
