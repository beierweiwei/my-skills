"""交接摘要与必读预算（--handover）：行组装、预算封顶、确定性截断。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from ..core.paths import CrewPathsError, crew_dir
from .const import (
    ARCHIVE_DIR,
    HANDOVER_BUDGET_BYTES,
    HANDOVER_BUDGET_HINT,
    HANDOVER_BUDGET_PART_NAMES,
    HANDOVER_CAPTAIN_LINE_MAX,
    HANDOVER_FEEDBACK_MAX_BYTES,
    HANDOVER_FEEDBACK_MAX_LINES,
    HANDOVER_FIELD_CLIP,
    HANDOVER_HANDOFF_WARN_BYTES,
    HANDOVER_MAX_CAPTAIN,
    HANDOVER_MAX_NOTIFICATIONS,
    HANDOVER_READONLY_NOTE,
    HANDOVER_RECENT,
    HANDOVER_STREAM_NAME_MAX,
    HANDOVER_STREAM_NEXT_STEP_MAX,
)
from .model import (
    Plan,
    _captain_lines,
    _clip,
    _next_step_pick,
    _pick_next_step,
    _stream_captain_count,
    _todo_line,
    cell,
    current_phase,
)
from .progress import _fresh_state, _progress_path, _recent_progress
from .streams import _annotate_inflight, _ordered_active_streams
from .views import _render_brief


def _handover_budget(root: Path, cfg: dict, pdir: str, stream_bytes: int,  # noqa: PLR0913
                     summary_bytes: int, plans: list[Plan]) -> dict:
    """交接必读量估算（UTF-8 字节，V2/D-2 + A1 + S-1）：摘要（不含活跃流行）+ brief
    一屏 + 活跃流整行（流名/路径/阶段/Next Step 首条/待 Captain 计数）+ feedback 待复盘
    命中（最多计 10 行且 ≤HANDOVER_FEEDBACK_MAX_BYTES）+ guard.handoff。整看板/整 plan
    不整读、不计入；Decisions/Deviation/Backlog 不整读、不计入；total 硬
    ≤HANDOVER_MAX_BYTES（超出按 handoff → feedback → brief → streams → summary
    确定性封顶并置 capped）。

    B-1：另返回封顶前原值 raw_total / raw 分项 / 被截分项 clipped——封顶只保证输出可行，
    不用于把「实际要求读的段」报少；报告行必须同时给出原值。估算不含预算行自身
    （差异 < 两行）。"""
    brief_lines, _exceeded = _render_brief(root, cfg, plans)
    brief = len(("\n".join(brief_lines) + "\n").encode("utf-8"))
    feedback, feedback_raw, feedback_clipped = _handover_feedback_bytes(root, pdir)
    handoff_raw = _handover_handoff_bytes(root)
    handoff = handoff_raw
    summary, streams = summary_bytes, stream_bytes
    raw_total = summary_bytes + brief + stream_bytes + feedback_raw + handoff_raw
    clipped = ["feedback"] if feedback_clipped else []
    summary, brief, streams, feedback, handoff = _handover_cap(
        summary, brief, streams, feedback, handoff, clipped)
    total = summary + brief + streams + feedback + handoff
    return {
        "total": total,
        "summary": summary, "brief": brief, "board": 0,
        "streams": streams, "feedback": feedback, "handoff": handoff,
        "capped": int(bool(clipped)),
        "over_budget": int(raw_total > HANDOVER_BUDGET_BYTES),
        "raw_total": raw_total,
        "raw": {"summary": summary_bytes, "brief": brief, "streams": stream_bytes,
                "feedback": feedback_raw, "handoff": handoff_raw},
        "clipped": clipped,
    }


def _handover_feedback_bytes(root: Path, pdir: str) -> tuple[int, int, bool]:
    feedback = 0
    feedback_raw = 0
    feedback_clipped = False
    feedback_path = root / pdir / "feedback.md"
    try:
        feedback_text = feedback_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        feedback_text = ""
    matched = 0
    for line in feedback_text.splitlines():
        if "待复盘" not in line:
            continue
        matched += 1
        if matched > HANDOVER_FEEDBACK_MAX_LINES:
            feedback_clipped = True
            break
        cost = len(line.encode("utf-8")) + 1
        feedback_raw += cost  # 原始必读（未封顶）用于 over_budget 与原值输出
        remaining = HANDOVER_FEEDBACK_MAX_BYTES - feedback
        if remaining <= 0:
            feedback_clipped = True
            continue  # 已封顶仍继续累计 raw，保证「原始必读超预算」判定准确
        if cost > remaining:
            feedback += remaining
            feedback_clipped = True
            continue
        feedback += cost
    return feedback, feedback_raw, feedback_clipped


def _handover_handoff_bytes(root: Path) -> int:
    try:
        handoff_path = crew_dir(root) / "guard.handoff"
        if handoff_path.is_file():
            return len(handoff_path.read_bytes())
    except (CrewPathsError, OSError):
        pass
    return 0


def _shrink_to(value: int, limit: int, name: str, clipped: list[str]) -> int:
    shrunk = max(0, min(value, limit))
    if shrunk != value:
        if name not in clipped:
            clipped.append(name)
        return shrunk
    return value


def _handover_cap(summary: int, brief: int, streams: int, feedback: int,  # noqa: PLR0913
                  handoff: int, clipped: list[str]) -> tuple[int, int, int, int, int]:
    # S4：预算封顶/超预算判定用 HANDOVER_BUDGET_BYTES（32KB 预算语义不变）；
    # 输出自身硬上限由 handover() 按 HANDOVER_MAX_BYTES（8KB）独立截断。
    total = summary + brief + streams + feedback + handoff
    if total > HANDOVER_BUDGET_BYTES:
        # 最小收缩档下理论不可达；确定性封顶，保证 total 硬 ≤32KB（A1）。
        # 每次收缩记录被截分项，供报告归因（B-1）。
        handoff = _shrink_to(handoff, HANDOVER_BUDGET_BYTES - (
            summary + brief + streams + feedback), "handoff", clipped)
        total = summary + brief + streams + feedback + handoff
    if total > HANDOVER_BUDGET_BYTES:
        feedback = _shrink_to(feedback, HANDOVER_BUDGET_BYTES - (
            summary + brief + streams + handoff), "feedback", clipped)
        total = summary + brief + streams + feedback + handoff
    if total > HANDOVER_BUDGET_BYTES:
        brief = _shrink_to(brief, HANDOVER_BUDGET_BYTES - (summary + streams),
                           "brief", clipped)
        total = summary + brief + streams + feedback + handoff
    if total > HANDOVER_BUDGET_BYTES:
        streams = _shrink_to(streams, HANDOVER_BUDGET_BYTES - summary, "streams", clipped)
        total = summary + brief + streams + feedback + handoff
    if total > HANDOVER_BUDGET_BYTES:
        summary = _shrink_to(summary, HANDOVER_BUDGET_BYTES, "summary", clipped)
    return summary, brief, streams, feedback, handoff


def _pending_notifications(root: Path) -> list[tuple[Path, dict]]:
    """收件方 inbox 未处理跨项目通知（kind=notification 且 status=pending）。

    未处理口径可终结：收件方处置后 `dispatch.py notify --ack <id>` 置 processed，
    下一次 handover 不再列出；非通知文件/非 pending/无法解析一律跳过。
    """
    try:
        folder = crew_dir(root) / "inbox"
    except CrewPathsError:
        return []
    if not folder.is_dir():
        return []
    items: list[tuple[Path, dict]] = []
    for path in sorted(folder.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("kind") != "notification":
            continue
        if str(data.get("status") or "").strip().lower() != "pending":
            continue
        items.append((path, data))
    items.sort(key=lambda item: str(item[1].get("ts") or ""), reverse=True)
    return items


def _notification_lines(root: Path, items: list[tuple[Path, dict]]) -> list[str]:
    if not items:
        return ["## 未处理通知", "- 无"]
    header = (
        f"## 未处理通知（{len(items)} 条；"
        "`python3 scripts/dispatch.py notify --ack <id>` 标记已处理）")
    lines = [header]
    for path, data in items[:HANDOVER_MAX_NOTIFICATIONS]:
        try:
            display = path.relative_to(root).as_posix()
        except ValueError:
            display = str(path)
        preview = " ".join(str(data.get("message") or "").split())
        if len(preview) > 40:
            preview = preview[:40] + "…"
        ident = data.get("notification_id") or path.stem
        lines.append(
            f"- `{display}` — {ident} {data.get('from') or '?'}：{preview or '（无正文）'}")
    hidden = len(items) - HANDOVER_MAX_NOTIFICATIONS
    if hidden > 0:
        lines.append(f"- …另有 {hidden} 条（见 {items[0][0].parent}）")
    return lines

def _handover_goal_lines(portfolio: Plan | None, count: int) -> list[str]:
    """Goal ≤count 行（每条压成单行并截断）；缺 plan/Goal 时降级为「—」。"""
    if portfolio is None:
        return ["—"]
    lines = [_clip(line, HANDOVER_FIELD_CLIP)
             for line in portfolio.sections.get("Goal", []) if line.strip()]
    return (lines or ["—"])[:count]

def _handover_streams(root: Path, cfg: dict, portfolio: Plan | None,  # noqa: PLR0913
                      plans: list[Plan], max_streams: int,
                      now: datetime | None = None) -> tuple[list[str], dict[str, str]]:
    """活跃流行（每流一行：plan 路径 + 当前阶段 + Next Step 首条 ≤200 字符 + 待 Captain
    计数）与流名映射；活跃流从各流 plan 派生（S4）。超出 max_streams 截断并注溢出。"""
    active: list[str] = []
    name_by_rel: dict[str, str] = {}
    ordered = _ordered_active_streams(plans, portfolio, now=now)
    for name, target in ordered:
        name_by_rel[target.rel] = name
        next_step = _next_step_pick(target)
        active.append(_annotate_inflight(
            f"- **{_clip(cell(name), HANDOVER_STREAM_NAME_MAX)}**"
            f"（`{target.rel}`）"
            f"— 当前阶段：{_clip(cell(current_phase(target)), HANDOVER_STREAM_NAME_MAX)}；"
            f"Next Step：{_clip(next_step, HANDOVER_STREAM_NEXT_STEP_MAX)}；"
            f"待 Captain：{_stream_captain_count(target)}"
        ))
    if len(active) > max_streams:
        more = len(active) - max_streams
        active = active[:max_streams] + [f"- …另有 {more} 个活跃流（见看板流表）"]
    return active, name_by_rel


def _handover_lines(root: Path, cfg: dict, plans: list[Plan], portfolio: Plan | None,  # noqa: PLR0913
                    pdir: str, *, max_streams: int, drop_recent_done: bool,
                    progress_clip: int | None, include_next_step: bool,
                    goal_lines_count: int) -> tuple[list[str], int, int]:
    """渲染交接摘要主体（不含预算块）；返回 (行, 活跃流内容起始下标, 内容行数)，
    供预算剔除活跃流整行后单列计算（S-1：活跃流整行计入 streams）。"""
    active, name_by_rel = _handover_streams(root, cfg, portfolio, plans, max_streams)
    captain: list[str] = []
    if portfolio is not None:
        all_captain = _captain_lines(
            plans, portfolio, cfg["backlog"]["captainPrefix"], name_by_rel)
        captain = [_clip(line, HANDOVER_CAPTAIN_LINE_MAX)
                   for line in all_captain[:HANDOVER_MAX_CAPTAIN]]
        hidden = len(all_captain) - HANDOVER_MAX_CAPTAIN
        if hidden > 0:
            captain.append(f"- …另有 {hidden} 条待 Captain（见看板）")

    if drop_recent_done or portfolio is None:
        recent_done = ["—"]
    else:
        recent_done = [_clip(_todo_line(line.strip()), HANDOVER_FIELD_CLIP)
                       for line in portfolio.sections.get("最近完成", [])
                       if line.strip() and not line.strip().startswith(">")
                       ][:HANDOVER_RECENT] or ["—"]

    recent_progress = _recent_progress(_progress_path(root, cfg), by_time=True)
    if progress_clip is not None:
        recent_progress = [_clip(line, progress_clip) for line in recent_progress]

    if include_next_step and portfolio is not None:
        # S5：portfolio Next Step 同口径——只取未完成首条，不整段拼行。
        next_text, next_done = _pick_next_step(
            portfolio.sections.get("Next Step", []))
        if next_done:
            next_text = f"{next_text}（另有 {next_done} 条已完成）"
        next_step = _clip(next_text, HANDOVER_STREAM_NEXT_STEP_MAX) or "—"
    else:
        next_step = "—"

    out = ["## Goal"] + _handover_goal_lines(portfolio, goal_lines_count)
    out += ["## Next Step", next_step]
    out.append("## 活跃流")
    stream_start = len(out)
    out += active or ["- 无"]
    stream_count = len(active) or 1
    out += ["## 待 Captain"] + (captain or ["无"])
    out += _notification_lines(root, _pending_notifications(root))
    out += ["## 最近 progress（按时间最新 3 条）"] + recent_progress
    out += ["## 最近完成（最近 3 条）"] + recent_done
    out += [
        "## 证据入口",
        f"- task_plan: `{pdir}/task_plan.md`",
        f"- progress: `{pdir}/progress.md`",
        f"- feedback: `{pdir}/feedback.md`",
        f"- archive: `{ARCHIVE_DIR}/`",
        "## 看板",
        _fresh_state(root, cfg, plans),
    ]
    return out, stream_start, stream_count


def _handover_capped_note(clipped: list[str]) -> str:
    """封顶说明（B-1）：按实际被截分项归因，不再固定只归因 feedback。"""
    names = "、".join(name for key, name in HANDOVER_BUDGET_PART_NAMES
                     if key in clipped) or "超出分项"
    return (f"- 预算已封顶：{names} 按上限截计（封顶前原值见上），"
            "超出的部分不计入必读、其余按需 grep")


def _handover_budget_lines(budget: dict) -> list[str]:
    out = [
        "## 交接必读预算",
        f"- 本次必读字节：{budget['total']}（阈值 {HANDOVER_BUDGET_BYTES}；"
        f"摘要 {budget['summary']} / brief {budget['brief']} / "
        f"看板（不整读）{budget['board']} / 活跃流 {budget['streams']} / "
        f"feedback {budget['feedback']} / handoff {budget['handoff']}）",
    ]
    if budget.get("capped") or budget.get("over_budget"):
        raw = budget["raw"]
        out.append(
            f"- 封顶前实际必读：{budget['raw_total']}（摘要 {raw['summary']} / "
            f"brief {raw['brief']} / 活跃流 {raw['streams']} / "
            f"feedback {raw['feedback']} / handoff {raw['handoff']}）")
    out.append(HANDOVER_READONLY_NOTE)
    if budget.get("over_budget"):
        out.append(HANDOVER_BUDGET_HINT)
    if budget.get("capped"):
        out.append(_handover_capped_note(budget["clipped"]))
    if budget["raw"]["handoff"] > HANDOVER_HANDOFF_WARN_BYTES:
        out.append(
            f"- guard.handoff 过大（{budget['raw']['handoff']} B）：交接者需实读该文件，"
            "先清理/精简再交接；其余按需 grep")
    return out



def _hard_truncate(lines: list[str], marker: str, limit: int) -> list[str]:
    """最后兜底：按行保留前缀 + 截断标记，保证输出 ≤limit 字节（段头在前优先保留）。"""
    kept: list[str] = []
    used = 0
    marker_bytes = len(marker.encode("utf-8")) + 1
    for line in lines:
        cost = len(line.encode("utf-8")) + 1
        if used + cost + marker_bytes > limit:
            break
        kept.append(line)
        used += cost
    return kept + [marker]
