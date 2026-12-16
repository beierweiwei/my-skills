"""按年龄归档已完成条目（--archive-done）：Backlog/feedback/单流。"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import stat
import sys
from datetime import datetime, timedelta
from pathlib import Path

from ..core import util as crew_util
from ..docmodel import backlog_doc
from .const import (
    ARCHIVE_DONE_DAYS_MAX,
    ARCHIVE_DONE_LOG,
    ARCHIVE_DONE_SCOPE_ALL,
    ARCHIVE_DONE_SCOPES,
    BACKLOG_ARCHIVE_HOLD_MARKS,
    FEEDBACK_CLOSED_MARKS,
    FEEDBACK_NAME,
    FEEDBACK_PENDING_MARK,
    PORTFOLIO_ARCHIVE_SUBDIR,
    ROTATE_LOCK_REL,
)
from .model import Plan, _atomic_write
from .progress import _portfolio_file
from .promises import (
    PROMISE_DATE_RE,
    PromiseRow,
    _promise_done,
    _promise_paused,
    _promise_related,
    _promise_row_times,
    _promise_rows,
    _promise_tickets,
)
from .receipts import _report_receipts


def _archive_age_days(stamp: datetime, now: datetime) -> float:
    if stamp.tzinfo is not None:
        stamp = stamp.astimezone().replace(tzinfo=None)
    return (now - stamp).total_seconds() / 86400.0


def _archive_header(title: str, rel: str, digest: str, boundary: str,
                    now: datetime) -> str:
    role = os.environ.get("CREW_ROLE") or "unknown"
    return (
        f"# {title}\n\n"
        f"> 来源：`{rel}`\n"
        f"> 归档日期：{now.strftime('%Y-%m-%d %H:%M')}\n"
        f"> 截止边界：{boundary}\n"
        f"> 源文件归档前 sha256：{digest}\n"
        f"> 操作角色：{role}\n"
        f"<!-- archive-run: {digest} -->\n\n"
    )


def _merge_archive_text(path: Path, text: str, digest: str) -> str | None:
    """同月归档追加不覆盖；同一批重试按源 sha 去重（返回 None 表示已落）。"""
    if not path.exists():
        return text
    # T231 P2-1：读旧归档失败必须中止（异常上抛），严禁用新文本覆盖旧归档。
    prior = path.read_text(encoding="utf-8")
    if f"<!-- archive-run: {digest} -->" in prior:
        return None
    return prior.rstrip("\n") + "\n\n---\n\n" + text


def _write_archive_done_plan(plan: dict) -> None:
    """先写归档（追加/去重）再原子重写 live；归档失败即中止。"""
    live_mode = stat.S_IMODE(plan["path"].stat().st_mode)
    for group in plan["groups"]:
        archive_path: Path = group["path"]
        archive_path.parent.mkdir(parents=True, exist_ok=True)
        text = _merge_archive_text(archive_path, group["text"], plan["digest"])
        if text is None:
            continue
        mode = (stat.S_IMODE(archive_path.stat().st_mode)
                if archive_path.exists() else live_mode)
        _atomic_write(archive_path, text, mode=mode)
    _atomic_write(plan["path"], plan["new_live"], mode=live_mode)


def _append_archive_done_log(root: Path, record: dict) -> str | None:
    path = root / ARCHIVE_DONE_LOG
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return None
    except OSError as exc:
        return f"清理记录写入失败（{path}）：{exc}"


def _backlog_archive_hold(row: PromiseRow) -> str:
    """返回保留原因（paused/in_flight），空串表示可参与完成归档判定。"""
    joined = " ".join(row.cells)
    if "⏸" in joined or _promise_paused(row.cells):
        return "paused"
    low = joined.casefold()
    if any(mark.casefold() in low for mark in BACKLOG_ARCHIVE_HOLD_MARKS):
        return "in_flight"
    return ""


def _backlog_archive_plan(root: Path, cfg: dict, plans: list[Plan], days: int,  # noqa: C901
                          now: datetime | None = None) -> dict | None:
    """Backlog T 行按年龄归档：完成（✅/已完成/已验收/已发布/终态）且最后活动 >N 天。

    最后活动取行内日期、关联工单 mtime、关联回执 ts 的最大值；缺时间证据的行保留
    （不猜）。⏸/待 Captain/阻塞行永不归档。
    """
    now = now or datetime.now()
    pattern = cfg["portfolioMatch"]
    portfolio = next((p for p in plans if fnmatch.fnmatch(p.path.parent.name, pattern)), None)
    if portfolio is None:
        return None
    prefix = cfg["backlog"]["agentPrefix"]
    rows, _warnings = _promise_rows(portfolio, prefix)
    receipts = _report_receipts(root)
    tickets = _promise_tickets(root)
    t_rows = [row.cells for row in rows]
    selected: list[tuple[PromiseRow, datetime]] = []
    skipped = {"paused": 0, "in_flight": 0, "no_time": 0}
    for row in rows:
        joined = " ".join(row.cells)
        hold = _backlog_archive_hold(row)
        if hold:
            skipped[hold] += 1
            continue
        done = (_promise_done(row.cells) or "已发布" in joined
                or (bool(row.cells)
                    and backlog_doc.classify_status(row.cells[-1])
                    in backlog_doc.TERMINAL))
        if not done:
            continue
        _id_re, rel_tickets, _rel_rows, rel_receipts = _promise_related(
            row, tickets, t_rows, receipts)
        times = _promise_row_times(row, rel_tickets, rel_receipts)
        stamp = max((item[0] for item in times), default=None)
        if stamp is None:
            skipped["no_time"] += 1
            continue
        if _archive_age_days(stamp, now) <= days:
            continue
        selected.append((row, stamp))
    if not selected:
        return None

    source = portfolio.path.read_text(encoding="utf-8")
    raw = source.splitlines(keepends=True)
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    archive_dir = portfolio.path.parent / PORTFOLIO_ARCHIVE_SUBDIR
    groups: dict[str, list[tuple[PromiseRow, datetime]]] = {}
    removed: set[int] = set()
    for row, stamp in selected:
        groups.setdefault(stamp.strftime("%Y%m"), []).append((row, stamp))
        removed.add(row.line - 1)
    boundary = (f"已完成且最后活动早于 "
                f"{(now - timedelta(days=days)).strftime('%Y-%m-%d')}（>{days} 天）")
    rel = portfolio.rel
    built: list[dict] = []
    for month in sorted(groups):
        entries = groups[month]
        body = "".join(
            raw[row.line - 1] for row, _stamp in entries
            if 0 <= row.line - 1 < len(raw))
        text = (_archive_header(f"Backlog 归档（{month[:4]}-{month[4:]}）", rel,
                                digest, boundary, now)
                + f"## 归档 {len(entries)} 条\n\n" + body.rstrip("\n") + "\n")
        path = archive_dir / f"backlog-{month}.md"
        built.append({"month": month, "path": path,
                      "archive_rel": path.relative_to(root).as_posix(),
                      "count": len(entries), "text": text})
    new_live = "".join(line for i, line in enumerate(raw) if i not in removed)
    if new_live and not new_live.endswith("\n"):
        new_live += "\n"
    return {
        "scope": "backlog", "path": portfolio.path, "rel": rel,
        "new_live": new_live, "digest": digest, "groups": built,
        "removed": len(selected), "kept": len(rows) - len(selected),
        "skipped": skipped,
        "items": [(row.ident, stamp, row.line)
                  for row, stamp in selected],
    }


def _feedback_columns(lines: list[str]) -> tuple[int, int] | None:
    header_idx = next((i for i, line in enumerate(lines)
                       if line.strip().startswith("| ID |")), None)
    if header_idx is None:
        return None
    header = [cell.strip() for cell in lines[header_idx].strip().strip("|").split("|")]
    date_idx = header.index("日期") if "日期" in header else 6
    status_idx = header.index("状态") if "状态" in header else 7
    return date_idx, status_idx


def _feedback_archive_scan(lines: list[str], date_idx: int, status_idx: int,
                           days: int, now: datetime) -> tuple[
        list[tuple[int, str, datetime]], set[int], dict]:
    """扫描 FB 行：闭环/已转且表内日期 >N 天入选；围栏代码块与待复盘跳过。"""
    in_fence = False
    removed: set[int] = set()
    selected: list[tuple[int, str, datetime]] = []
    skipped = {"pending": 0, "no_date": 0}
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not stripped.startswith("| FB-"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        status = cells[status_idx] if status_idx < len(cells) else ""
        if status.startswith(FEEDBACK_PENDING_MARK):
            skipped["pending"] += 1
            continue
        if not any(status.startswith(mark) for mark in FEEDBACK_CLOSED_MARKS):
            continue
        date_text = cells[date_idx] if date_idx < len(cells) else ""
        match = PROMISE_DATE_RE.search(date_text)
        if not match:
            skipped["no_date"] += 1
            continue
        try:
            stamp = datetime.strptime(match.group(1), "%Y-%m-%d")
        except ValueError:
            skipped["no_date"] += 1
            continue
        if _archive_age_days(stamp, now) <= days:
            continue
        selected.append((i, cells[0] if cells else f"line-{i}", stamp))
        removed.add(i)
    return selected, removed, skipped


def _feedback_archive_plan(root: Path, cfg: dict, days: int,
                           now: datetime | None = None) -> dict | None:
    """feedback 已处理/已转单条目按表内日期 >N 天归档；待复盘永不归档。"""
    now = now or datetime.now()
    path = _portfolio_file(root, cfg, FEEDBACK_NAME)
    if not path.is_file():
        return None
    source = path.read_text(encoding="utf-8")
    raw = source.splitlines(keepends=True)
    lines = [line.rstrip("\r\n") for line in raw]
    columns = _feedback_columns(lines)
    if columns is None:
        return None
    selected, removed, skipped = _feedback_archive_scan(lines, *columns, days, now)
    if not selected:
        return None
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    archive_dir = path.parent / PORTFOLIO_ARCHIVE_SUBDIR
    groups: dict[str, list[int]] = {}
    for i, _ident, stamp in selected:
        groups.setdefault(stamp.strftime("%Y%m"), []).append(i)
    boundary = (f"状态已闭环/已转/已处理且表内日期早于 "
                f"{(now - timedelta(days=days)).strftime('%Y-%m-%d')}（>{days} 天）")
    rel = path.relative_to(root).as_posix()
    built: list[dict] = []
    for month in sorted(groups):
        idxs = groups[month]
        body = "".join(raw[i] for i in idxs)
        text = (_archive_header(f"feedback 归档（{month[:4]}-{month[4:]}）", rel,
                                digest, boundary, now)
                + f"## 归档 {len(idxs)} 条\n\n" + body.rstrip("\n") + "\n")
        target = archive_dir / f"feedback-{month}.md"
        built.append({"month": month, "path": target,
                      "archive_rel": target.relative_to(root).as_posix(),
                      "count": len(idxs), "text": text})
    new_live = "".join(line for i, line in enumerate(raw) if i not in removed)
    if new_live and not new_live.endswith("\n"):
        new_live += "\n"
    return {
        "scope": "feedback", "path": path, "rel": rel,
        "new_live": new_live, "digest": digest, "groups": built,
        "removed": len(selected), "kept": "—", "skipped": skipped,
        "items": [(ident, stamp, i + 1) for i, ident, stamp in selected],
    }


def _print_archive_done_plan(plan: dict, days: int) -> None:
    print(f"[archive-done] {plan['scope']}：{plan['rel']}")
    print(f"  可归档 {plan['removed']} 条；保留 {plan['kept']}"
          f"（paused {plan['skipped'].get('paused', 0)} / "
          f"in_flight {plan['skipped'].get('in_flight', 0)} / "
          f"pending {plan['skipped'].get('pending', 0)} / "
          f"缺时间 {plan['skipped'].get('no_time', 0) + plan['skipped'].get('no_date', 0)}）")
    for item in plan["items"][:100]:
        ident, stamp, line = item
        print(f"  - {ident}（{stamp.strftime('%Y-%m-%d')}，第 {line} 行）")
    if len(plan["items"]) > 100:
        print(f"  …另有 {len(plan['items']) - 100} 条")
    for group in plan["groups"]:
        print(f"  归档：{group['count']} 条 → `{group['archive_rel']}`")
    print(f"  阈值：>{days} 天；live 行数 {len(plan['new_live'].splitlines())} 行")

def _archive_streams(root: Path, days: int, apply: bool) -> int:
    """单流整目录归档：复用 plan-archive 的唯一实现（Phase 全完成 + 无待办）。"""
    from importlib import import_module
    archive = import_module(f"{__package__}.archive")
    role = os.environ.get("CREW_ROLE") or "unknown"
    return archive.archive_orphan_streams(root, days, apply, f"plan-status({role})")

def _write_archive_done_record(root: Path, plan: dict, days: int,
                               now: datetime) -> str | None:
    _write_archive_done_plan(plan)
    warning = _append_archive_done_log(root, {
        "ts": now.astimezone().isoformat(timespec="seconds"),
        "kind": "plan-archive",
        "scope": plan["scope"],
        "olderThanDays": days,
        "source": plan["rel"],
        "moved": plan["removed"],
        "groups": [{"target": group["archive_rel"], "count": group["count"]}
                   for group in plan["groups"]],
        "items": [{"id": ident, "ts": stamp.isoformat(), "line": line}
                  for ident, stamp, line in plan["items"]],
    })
    print(f"  已写入：{plan['rel']} + "
          f"{', '.join(group['archive_rel'] for group in plan['groups'])}")
    return warning


def _apply_archive_done(root: Path, compute, scopes: list[str], days: int,
                        now: datetime) -> int:
    lock_path = root / ROTATE_LOCK_REL
    try:
        lock_fd = open(lock_path, "a", encoding="utf-8")
    except OSError as exc:
        print(f"[archive-done] 无法创建锁文件 {ROTATE_LOCK_REL}：{exc}",
              file=sys.stderr)
        return 1
    try:
        try:
            crew_util.flock(lock_fd, blocking=False)
        except OSError:
            print(f"[archive-done] 已有 rotate/archive 在运行（锁 {ROTATE_LOCK_REL} "
                  "被占用），本次零写入。", file=sys.stderr)
            return 2
        found = compute()
        for plan in found:
            try:
                warning = _write_archive_done_record(root, plan, days, now)
            except OSError as exc:
                print(f"[archive-done] 写入失败（live {plan['rel']} 保持不变）：{exc}",
                      file=sys.stderr)
                return 1
            if warning:
                print(f"  告警：{warning}")
    finally:
        lock_fd.close()
    if "streams" in scopes:
        rc = _archive_streams(root, days, True)
        if rc:
            return rc
    if not found and "streams" not in scopes:
        print("无可归档条目（零写入）。")
    return 0


def archive_done(root: Path, cfg: dict, plans: list[Plan], days: int,  # noqa: C901, PLR0913
                 apply: bool, scope: str = ARCHIVE_DONE_SCOPE_ALL) -> int:
    """按年龄归档 Backlog/feedback/单流；默认 dry-run，--apply 走锁 + 原子写。"""
    if not (1 <= days <= ARCHIVE_DONE_DAYS_MAX):
        print(f"--older-than 必须在 1–{ARCHIVE_DONE_DAYS_MAX} 天之间（收到 {days}）。",
              file=sys.stderr)
        return 1
    scopes = list(ARCHIVE_DONE_SCOPES) if scope == ARCHIVE_DONE_SCOPE_ALL else [scope]
    now = datetime.now()

    def _compute() -> list[dict]:
        found: list[dict] = []
        if "backlog" in scopes:
            plan = _backlog_archive_plan(root, cfg, plans, days, now)
            if plan is not None:
                _print_archive_done_plan(plan, days)
                found.append(plan)
        if "feedback" in scopes:
            plan = _feedback_archive_plan(root, cfg, days, now)
            if plan is not None:
                _print_archive_done_plan(plan, days)
                found.append(plan)
        return found

    if not apply:
        found = _compute()
        if "streams" in scopes:
            rc = _archive_streams(root, days, False)
            if rc:
                return rc
        if not found and "streams" not in scopes:
            print("无可归档条目（零写入）。")
            return 0
        print("  提示：dry-run 未写入；--apply 才落盘（flock + 原子写）。")
        return 0
    return _apply_archive_done(root, _compute, scopes, days, now)
