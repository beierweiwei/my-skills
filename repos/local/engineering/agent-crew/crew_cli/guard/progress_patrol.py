"""T341：guard 无进度任务巡检（每小时一轮，逾期优先上报 Captain）。

判定真源（不新造状态）：`.planning/*/task_plan.md`（Phase 非 complete 的活跃流）+ 流
`progress.md` 最新日期条目 / plan 与 progress 文件 mtime 作为最后进展信号；ETA 复用
Phase `- 在途:` 行「预计结束 MM-DD[ HH:MM]」。仅 guard 去重状态落
`<crew-dir>/guard.progress-patrol.json`（lastRunAt/lastSignature，重启不重复）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

from ..core import util as crew_util
from ..docmodel import plan_doc
from ..plan.model import load_plans
from .config import load_config, resolve_root
from .constants import (
    DEFAULT_PROGRESS_PATROL_MINUTES,
    DEFAULT_PROGRESS_PATROL_NEAR_DUE_HOURS,
    DEFAULT_PROGRESS_PATROL_STALE_MINUTES,
    PROGRESS_PATROL_MAX_ITEMS,
    PROGRESS_PATROL_MINUTES_MAX,
    PROGRESS_PATROL_MINUTES_MIN,
    PROGRESS_PATROL_NEAR_DUE_HOURS_MAX,
    PROGRESS_PATROL_NEAR_DUE_HOURS_MIN,
    PROGRESS_PATROL_STALE_MINUTES_MAX,
    PROGRESS_PATROL_STALE_MINUTES_MIN,
    PROGRESS_PATROL_STATE_FILE,
)

PAUSE_MARKS = ("⏸", "待 Captain", "留 Captain")
ETA_RE = re.compile(r"预计结束\s*(\d{2})-(\d{2})(?:\s+(\d{1,2}):(\d{2}))?")
PROGRESS_DATE_RE = re.compile(
    r"^(?:-\s+|##\s+)(\d{4})-(\d{2})-(\d{2})(?:\s+(\d{1,2}):(\d{2}))?")
TODO_OPEN_RE = re.compile(r"^-\s*\[\s\]\s+(.*)$")
OWNER_RE = re.compile(r"^-\s*owner:\s*(.*)$")


def _clamp(value, default: int, low: int, high: int) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return max(low, min(high, value))
    return default


def _parse_eta(text: str, now_dt: datetime) -> tuple[datetime | None, str]:
    """解析 `预计结束 MM-DD[ HH:MM]`；无/非法返回 None；跨年按 180 天回溯判定。"""
    match = ETA_RE.search(text or "")
    if not match:
        return None, ""
    month, day = int(match.group(1)), int(match.group(2))
    has_time = match.group(3) is not None
    hour = int(match.group(3)) if has_time else 23
    minute = int(match.group(4)) if has_time else 59
    if not (1 <= month <= 12 and 1 <= day <= 31 and 0 <= hour <= 23
            and 0 <= minute <= 59):
        return None, ""
    try:
        dt = datetime(now_dt.year, month, day, hour, minute, 0 if has_time else 59)
    except ValueError:
        return None, ""
    if dt - now_dt > timedelta(days=180):
        try:
            dt = dt.replace(year=dt.year - 1)
        except ValueError:
            return None, ""
    elif now_dt - dt > timedelta(days=180):
        try:
            dt = dt.replace(year=dt.year + 1)
        except ValueError:
            return None, ""
    label = f"{month:02d}-{day:02d}"
    if has_time:
        label += f" {int(match.group(3)):02d}:{match.group(4)}"
    return dt, label


def _eta_fields(eta_dt: datetime | None, eta_label: str,
                now_dt: datetime, near_hours: int) -> dict:
    if eta_dt is None:
        return {"eta": "", "dueCategory": "none", "daysOverdue": 0,
                "hoursOverdue": 0.0, "hoursToDue": None, "etaLabel": "无预计结束"}
    delta = (eta_dt - now_dt).total_seconds()
    if delta < 0:
        hours = -delta / 3600
        days = max(0, (now_dt.date() - eta_dt.date()).days)
        return {"eta": eta_label, "dueCategory": "overdue", "daysOverdue": days,
                "hoursOverdue": round(hours, 1), "hoursToDue": round(delta / 3600, 1),
                "etaLabel": "预计结束 " + eta_label}
    category = "near" if delta <= near_hours * 3600 else "normal"
    return {"eta": eta_label, "dueCategory": category, "daysOverdue": 0,
            "hoursOverdue": 0.0, "hoursToDue": round(delta / 3600, 1),
            "etaLabel": "预计结束 " + eta_label}


def _phase_block(lines: list[str], phase_name: str) -> list[str] | None:
    """取指定 Phase 的正文行（首个匹配；HTML 注释行跳过）。"""
    inside, comment, block = False, False, []
    for raw in lines:
        stripped = raw.strip()
        if comment:
            if "-->" in stripped:
                comment = False
            continue
        if stripped.startswith("<!--") and "-->" not in stripped:
            comment = True
            continue
        head = plan_doc.PHASE_RE.match(raw)
        if head:
            if inside:
                break
            inside = head.group(1).strip() == phase_name
            continue
        if inside and raw.startswith("## "):
            break
        if inside:
            block.append(raw)
    return block if inside else (block if block else None)


def _task_paused(inflight: str, open_todos: list[str], plan) -> bool:
    if any(mark in inflight for mark in PAUSE_MARKS):
        return True
    if open_todos and all(any(mark in item for mark in PAUSE_MARKS)
                          for item in open_todos):
        return True
    next_lines = [line.strip() for line in plan.sections.get("Next Step", [])
                  if line.strip()]
    return bool(next_lines) and all(
        any(mark in line for mark in PAUSE_MARKS) for line in next_lines)


def _active_phase(plan, lines: list[str]):
    """首个非 complete Phase 的结构化信息；全部完成返回 None。"""
    active = next(((name, status) for name, status in plan.phases
                   if status != "complete"), None)
    if active is None:
        return None
    phase_name, phase_status = active
    block = _phase_block(lines, phase_name)
    if block is None:
        return None
    owner, inflight, open_todos = "", "", []
    for raw in block:
        stripped = raw.strip()
        owner_match = OWNER_RE.match(stripped)
        if owner_match:
            owner = owner_match.group(1).strip()
            continue
        ongoing = plan_doc.STRUCT_ONGOING_RE.match(stripped)
        if ongoing:
            inflight = ongoing.group(1).strip()
            continue
        todo = TODO_OPEN_RE.match(stripped)
        if todo:
            open_todos.append(todo.group(1).strip())
    return {"name": phase_name, "status": phase_status, "owner": owner,
            "inflight": inflight, "paused": _task_paused(inflight, open_todos, plan)}


def _progress_entry_ts(lines: list[str], now_ts: float) -> float | None:
    latest: float | None = None
    for raw in lines:
        match = PROGRESS_DATE_RE.match(raw.strip())
        if not match:
            continue
        try:
            year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
            if match.group(4) is not None:
                stamp = datetime(year, month, day, int(match.group(4)),
                                 int(match.group(5))).timestamp()
            else:
                stamp = datetime(year, month, day, 23, 59, 59).timestamp()
        except ValueError:
            continue
        if stamp > now_ts:
            stamp = now_ts
        if latest is None or stamp > latest:
            latest = stamp
    return latest


def _last_progress(plan, now_ts: float) -> float | None:
    """最后进展信号：progress 日期条目 + plan/progress 文件 mtime，取最大。"""
    signals: list[float] = []
    try:
        signals.append(plan.path.stat().st_mtime)
    except OSError:
        pass
    progress_path = plan.path.parent / "progress.md"
    if progress_path.is_file():
        try:
            signals.append(progress_path.stat().st_mtime)
            lines = progress_path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            lines = []
        entry_ts = _progress_entry_ts(lines, now_ts)
        if entry_ts is not None:
            signals.append(entry_ts)
    return max(signals) if signals else None


def _suggestion(flow: str, phase: str, due: dict, stale_hours: float) -> str:
    cmd = (f'crew ops plan extend --flow {flow} --phase "{phase}" '
           '--eta MM-DD --reason "<原因>"')
    if due["dueCategory"] == "overdue":
        return f"已逾期：请确认现状并决定延期（{cmd}）或关闭/推进"
    if due["dueCategory"] == "near":
        return f"临近预计结束：确认能否按期，否则申请延期（{cmd}）"
    if due["dueCategory"] == "normal":
        return f"无进度 {stale_hours:.1f}h：核进度并更新 plan/progress，或申请延期（{cmd}）"
    return f"无预计结束且无进度 {stale_hours:.1f}h：补预计结束（{cmd}）或说明关闭"


def _due_text(task: dict) -> str:
    if task["dueCategory"] == "overdue":
        if task["hoursOverdue"] >= 48:
            return f"已逾期 {task['daysOverdue']} 天"
        return f"已逾期 {task['hoursOverdue']:.1f} 小时"
    if task["dueCategory"] == "near":
        return f"临近预计结束（剩 {task['hoursToDue']:.1f} 小时）"
    if task["dueCategory"] == "normal":
        return f"预计结束 {task['eta']}"
    return "无预计结束"


def _sort_key(task: dict):
    rank = {"overdue": 0, "near": 1, "normal": 2, "none": 3}[task["dueCategory"]]
    if task["etaTs"] is not None:
        return (rank, task["etaTs"], task["flow"], task["phase"])
    return (rank, -task["staleMinutes"], task["flow"], task["phase"])


def _build_task(plan, phase: dict, now_ts: float, stale_minutes: float,
                near_hours: int) -> dict:
    now_dt = datetime.fromtimestamp(now_ts)
    flow = plan.path.parent.name
    eta_dt, eta_label = _parse_eta(phase["inflight"], now_dt)
    due = _eta_fields(eta_dt, eta_label, now_dt, near_hours)
    last_ts = _last_progress(plan, now_ts)
    stale_hours = round(stale_minutes / 60, 1)
    task = {
        "key": f"{flow}::{phase['name']}",
        "flow": flow,
        "title": plan.title or flow,
        "phase": phase["name"],
        "phaseStatus": phase["status"],
        "owner": phase["owner"],
        "lastProgress": (datetime.fromtimestamp(last_ts).strftime("%Y-%m-%d %H:%M")
                         if last_ts is not None else "—"),
        "staleMinutes": round(stale_minutes, 1),
        "staleHours": stale_hours,
        **due,
    }
    task["etaTs"] = eta_dt.timestamp() if eta_dt is not None else None
    task["dueLabel"] = _due_text(task)
    task["suggestion"] = _suggestion(flow, phase["name"], due, stale_hours)
    return task


def collect_stale_tasks(root: Path, guard_cfg: dict, now: float) -> list[dict]:
    """收集超过阈值无进度的活跃任务，按逾期优先排序（逾期/临近/未来/无 ETA）。"""
    now_ts = float(now)
    stale_limit = _clamp(guard_cfg.get("progressPatrolStaleMinutes"),
                         DEFAULT_PROGRESS_PATROL_STALE_MINUTES,
                         PROGRESS_PATROL_STALE_MINUTES_MIN,
                         PROGRESS_PATROL_STALE_MINUTES_MAX)
    near_hours = _clamp(guard_cfg.get("progressPatrolNearDueHours"),
                        DEFAULT_PROGRESS_PATROL_NEAR_DUE_HOURS,
                        PROGRESS_PATROL_NEAR_DUE_HOURS_MIN,
                        PROGRESS_PATROL_NEAR_DUE_HOURS_MAX)
    portfolio_dir = str(guard_cfg.get("portfolioDir") or "").strip()
    if not portfolio_dir:
        try:
            portfolio_dir = str(load_config(root).get("portfolioDir") or "")
        except Exception:  # noqa: BLE001 - 配置不可读用默认目录
            portfolio_dir = ""
    portfolio = (root / (portfolio_dir or ".planning/portfolio")
                 / "task_plan.md").resolve()
    tasks: list[dict] = []
    try:
        plans = load_plans(root)
    except OSError:
        return tasks
    for plan in plans:
        if "_archive" in plan.path.parts or plan.path.resolve() == portfolio:
            continue
        try:
            lines = plan.path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        phase = _active_phase(plan, lines)
        if phase is None or phase["paused"]:
            continue
        last_ts = _last_progress(plan, now_ts)
        if last_ts is None:
            continue
        stale_minutes = max(0.0, (now_ts - last_ts) / 60)
        if stale_minutes < stale_limit:
            continue
        tasks.append(_build_task(plan, phase, now_ts, stale_minutes,
                                 near_hours))
    tasks.sort(key=_sort_key)
    return tasks


def report_signature(tasks: list[dict]) -> str:
    material = "\n".join(sorted(
        f"{task['key']}|{task['eta']}|{task['dueCategory']}|{task['phaseStatus']}"
        for task in tasks))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]


def format_report(tasks: list[dict], stale_limit: int, now: float) -> str:
    """一屏可读汇报：逾期优先排序、编号 + 流名 + 阶段 + 最后进度 + 建议动作。"""
    stamp = datetime.fromtimestamp(float(now)).strftime("%Y-%m-%d %H:%M")
    lines = [f"# 任务进度巡检（{stamp}；无进度≥{stale_limit} 分钟；"
             f"共 {len(tasks)} 条，逾期优先）"]
    for index, task in enumerate(tasks[:PROGRESS_PATROL_MAX_ITEMS], 1):
        lines.append(
            f"{index}. [{task['dueLabel']}] {task['flow']} / {task['phase']}"
            f"（owner: {task['owner'] or '—'}；阶段: {task['phaseStatus']}；"
            f"预计结束: {task['eta'] or '无预计结束'}）")
        lines.append(
            f"   最后进度 {task['lastProgress']}（停滞 {task['staleHours']:.1f}h）；"
            f"建议：{task['suggestion']}")
    if len(tasks) > PROGRESS_PATROL_MAX_ITEMS:
        lines.append(f"…另有 {len(tasks) - PROGRESS_PATROL_MAX_ITEMS} 条"
                     "（crew guard patrol --json）")
    lines.append(
        "处置：Captain 决定延期 → `crew ops plan extend --flow <流> --phase "
        "\"<阶段>\" --eta MM-DD --reason \"<原因>\"`；完成/关闭 → "
        "`crew ops plan phase-status --flow <流> --phase \"<阶段>\" --status "
        "complete` 或 `crew ops task cancel`；查看 → `crew guard patrol`。"
        "请 helm 转述 Captain 并按回复执行。")
    return "\n".join(lines)


def collect_progress_report(root: Path, guard_cfg: dict, now: float) -> dict:
    stale_limit = _clamp(guard_cfg.get("progressPatrolStaleMinutes"),
                         DEFAULT_PROGRESS_PATROL_STALE_MINUTES,
                         PROGRESS_PATROL_STALE_MINUTES_MIN,
                         PROGRESS_PATROL_STALE_MINUTES_MAX)
    near_hours = _clamp(guard_cfg.get("progressPatrolNearDueHours"),
                        DEFAULT_PROGRESS_PATROL_NEAR_DUE_HOURS,
                        PROGRESS_PATROL_NEAR_DUE_HOURS_MIN,
                        PROGRESS_PATROL_NEAR_DUE_HOURS_MAX)
    tasks = collect_stale_tasks(root, guard_cfg, now)
    return {
        "generatedAt": datetime.fromtimestamp(float(now)).strftime(
            "%Y-%m-%d %H:%M:%S"),
        "thresholdMinutes": stale_limit,
        "nearDueHours": near_hours,
        "total": len(tasks),
        "tasks": tasks,
        "signature": report_signature(tasks),
        "text": format_report(tasks, stale_limit, now) if tasks else "",
    }


class ProgressPatrolMixin:
    def _patrol_state_load(self) -> dict:
        path = Path(self.crew_dir) / PROGRESS_PATROL_STATE_FILE
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _patrol_state_save(self, state: dict) -> None:
        try:
            crew_util.atomic_write_json(
                Path(self.crew_dir) / PROGRESS_PATROL_STATE_FILE, state)
        except OSError as exc:
            self.log(f"任务进度巡检状态写入失败：{type(exc).__name__}: {exc}")

    def _deliver_progress_patrol(self, report: dict) -> dict:
        message = report["text"]
        status, ident = self._write_notification(message, receipt_required=True)
        sent = False
        try:
            sent = bool(self.notify("Captain 任务进度巡检（逾期优先）", message))
        except Exception as exc:  # noqa: BLE001 - 通知失败不阻断值守
            self.log(f"任务进度巡检通知异常：{type(exc).__name__}: {exc}")
        self.log(f"任务进度巡检通知：inbox={status} id={ident} "
                 f"notify={'成功' if sent else '失败'}")
        return {"ok": status in ("written", "dedup") or sent,
                "inbox": status, "notificationId": ident, "notify": sent}

    def _progress_patrol_step(self, guard_cfg: dict, now: float) -> dict:
        """run_once 挂钩：巡检异常只记日志，不阻断值守与既有叫醒。"""
        try:
            return self._run_progress_patrol(guard_cfg, now)
        except Exception as exc:  # noqa: BLE001
            self.log(f"任务进度巡检异常：{type(exc).__name__}: {exc}")
            return {"enabled": True, "error": str(exc)}

    def _run_progress_patrol(self, guard_cfg: dict, now: float) -> dict:
        minutes = _clamp(guard_cfg.get("progressPatrolMinutes"),
                         DEFAULT_PROGRESS_PATROL_MINUTES,
                         PROGRESS_PATROL_MINUTES_MIN, PROGRESS_PATROL_MINUTES_MAX)
        if minutes <= 0:
            return {"enabled": False, "due": False, "reported": False}
        state = self._patrol_state_load()
        last_run = state.get("lastRunAt")
        if (isinstance(last_run, (int, float)) and not isinstance(last_run, bool)
                and now - float(last_run) < minutes * 60):
            return {"enabled": True, "due": False, "reported": False,
                    "lastRunAt": last_run, "intervalMinutes": minutes}
        report = collect_progress_report(self.root, guard_cfg, now)
        state.update({
            "lastRunAt": now,
            "lastSignature": report["signature"],
            "lastTotal": report["total"],
            "intervalMinutes": minutes,
        })
        result = {"enabled": True, "due": True, "reported": False,
                  "total": report["total"], "signature": report["signature"],
                  "intervalMinutes": minutes}
        if report["tasks"]:
            delivery = self._deliver_progress_patrol(report)
            result["reported"] = bool(delivery.get("ok"))
            result["delivery"] = delivery
            state["lastReportAt"] = now
            state["reportCount"] = int(state.get("reportCount") or 0) + 1
            state["lastKeys"] = [task["key"] for task in report["tasks"]]
            self.log(f"任务进度巡检上报：{report['total']} 条"
                     f"（逾期优先；签名={report['signature']}；"
                     f"通知={'成功' if delivery.get('ok') else '失败'}）")
        self._patrol_state_save(state)
        return result


def main(argv: list[str] | None = None) -> int:
    """`crew guard patrol`：按当前 plan/progress 只读生成同一份巡检报告。"""
    parser = argparse.ArgumentParser(
        prog="crew-guard.py patrol",
        description="无进度任务巡检（只读；与 guard 每小时上报同口径）")
    parser.add_argument("--root", help="目标仓根目录")
    parser.add_argument("--json", action="store_true", help="JSON 输出（含 tasks 排序）")
    parser.add_argument("--stale-minutes", type=int,
                        help="覆盖无进度阈值分钟（默认读 guard.progressPatrolStaleMinutes）")
    parser.add_argument("--near-due-hours", type=int,
                        help="覆盖临近逾期小时（默认读 guard.progressPatrolNearDueHours）")
    args = parser.parse_args(argv)
    root = resolve_root(args.root)
    cfg = load_config(root)["guard"]
    if args.stale_minutes is not None:
        cfg["progressPatrolStaleMinutes"] = _clamp(
            args.stale_minutes, DEFAULT_PROGRESS_PATROL_STALE_MINUTES,
            PROGRESS_PATROL_STALE_MINUTES_MIN, PROGRESS_PATROL_STALE_MINUTES_MAX)
    if args.near_due_hours is not None:
        cfg["progressPatrolNearDueHours"] = _clamp(
            args.near_due_hours, DEFAULT_PROGRESS_PATROL_NEAR_DUE_HOURS,
            PROGRESS_PATROL_NEAR_DUE_HOURS_MIN,
            PROGRESS_PATROL_NEAR_DUE_HOURS_MAX)
    report = collect_progress_report(root, cfg, time.time())
    if args.json:
        payload = {key: value for key, value in report.items() if key != "text"}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(report["text"] or "任务进度巡检：无无进度任务")
    return 0
