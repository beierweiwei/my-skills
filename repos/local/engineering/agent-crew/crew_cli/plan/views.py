"""派生视图与一屏摘要：brief / reports / promises / decisions。"""

from __future__ import annotations

import fnmatch
import sys
from datetime import datetime
from pathlib import Path

from .const import (
    ACTIVE_PROGRESS_DAYS,
    BOARD_CELL_CLIP,
    BRIEF_CAPTAIN_CELL_MAX,
    BRIEF_MAX_CAPTAIN,
    BRIEF_MAX_LINES,
    BRIEF_MAX_STREAMS,
    BRIEF_MAX_TODAY,
    BRIEF_NEXT_STEP_CELL_MAX,
    BRIEF_TABLE_HEADER,
    BRIEF_TODAY_CELL_MAX,
    BRIEF_TODAY_SCAN,
    ETA_FIELD_RE,
    PHASE_RE,
    PROGRESS_ENTRY_RE,
    REPORT_PHASE_CELL_MAX,
    REPORT_SUMMARY_CELL_MAX,
    REPORT_TABLE_HEADER,
    STRUCT_DEPS_RE,
    STRUCT_ONGOING_RE,
)
from .lint import hygiene_issues
from .model import (
    Plan,
    _captain_lines,
    _clip,
    _digest_stream_names,
    _fit_board,
    _next_step_pick,
    _stream_captain_count,
    _todo_body,
    cell,
    current_phase,
)
from .progress import _fresh_state, _progress_path, _recent_progress
from .promises import derive_promises
from .receipts import _report_receipts
from .streams import _ordered_active_streams


def _today_changes(root: Path, cfg: dict, today: str) -> list[str]:
    """今日变化：progress 顶部带今日日期的条目（≤BRIEF_MAX_TODAY 条 + 溢出注）；
    无今日条目时给出最近日期或缺失提示，保证该节恒有可读输出。"""
    entries = _recent_progress(_progress_path(root, cfg), count=BRIEF_TODAY_SCAN)
    dated = [entry for entry in entries if PROGRESS_ENTRY_RE.match(entry)]
    today_entries = [entry for entry in dated if entry.startswith(f"- {today}")]
    if not today_entries:
        if not dated:
            return [entries[0] if entries and entries[0].startswith("无")
                    else "无（progress 无日期条目）"]
        return [f"无（今日无 progress 记录；最近：{dated[0][2:12]}）"]
    lines = [f"- {_clip(entry[2:], BRIEF_TODAY_CELL_MAX)}"
             for entry in today_entries[:BRIEF_MAX_TODAY]]
    hidden = len(today_entries) - BRIEF_MAX_TODAY
    if hidden > 0:
        lines.append(f"- …另有 {hidden} 条（见 progress）")
    return lines

def _phase_struct_fields(plan: Plan, phase_name: str) -> tuple[str, str]:
    """活跃 Phase 块的结构化字段（2.2.31 board-align）：（依赖, 预计结束 MM-DD）。

    - 依赖：`- 依赖:` 行文本；无该行 → 「—」。
    - 预计结束：`- 在途:` 行中「预计结束 MM-DD」（容忍 `MM-DD HH:MM`）；无该行/
      无该字段/格式异常 → 「—」（格式异常由 --lint 卫生提醒提示，看板不猜）。
    phase_name 不存在（如收口态别名）时返回双「—」。
    """
    deps, eta = "—", "—"
    try:
        lines = plan.path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return deps, eta
    in_block = False
    for line in lines:
        head = PHASE_RE.match(line)
        if head:
            in_block = head.group(1) == phase_name
            continue
        if not in_block:
            continue
        if line.startswith("## "):
            break
        stripped = line.strip()
        m = STRUCT_DEPS_RE.match(stripped)
        if m:
            deps = m.group(1).strip() or "—"
            continue
        m = STRUCT_ONGOING_RE.match(stripped)
        if m:
            eta_m = ETA_FIELD_RE.search(m.group(1))
            if eta_m:
                eta = eta_m.group(1)
    return deps, eta


def _stream_table_row(name: str, target: Plan | None, fallback_health: str = "",
                      portfolio: Plan | None = None) -> str:
    """流表一行（看板与 --brief 同口径）：流/阶段/阶段完成数+健康/下一步一句话 ≤60 字符/
    待 Captain 数/依赖/预计结束（2.2.31 board-align 两列）；无 plan 的流按「Backlog 承载」占位。

    依赖/预计结束读 portfolio 同名 Phase 块的 `- 依赖:`/`- 在途:` 行（单一来源；
    name 即 portfolio Phase 名）；portfolio 缺省时回落 target plan 同名 Phase 块。"""
    deps, eta = "—", "—"
    fields_plan = portfolio if portfolio is not None else target
    if fields_plan is not None:
        deps, eta = _phase_struct_fields(fields_plan, name)
    if target is None:
        return f"| {_clip(cell(name), BOARD_CELL_CLIP)} | — | —（Backlog 承载） | — | 0 | {deps} | {eta} |"  # noqa: E501
    next_step = _next_step_pick(target)
    return (
        f"| {_clip(cell(name), BOARD_CELL_CLIP)} "
        f"| {_clip(cell(current_phase(target)), BOARD_CELL_CLIP)} "
        f"| {target.complete}/{target.total} {target.health or fallback_health} "
        f"| {cell(_clip(_todo_body(next_step), BRIEF_NEXT_STEP_CELL_MAX))} "
        f"| {_stream_captain_count(target)} "
        f"| {cell(_clip(deps, BRIEF_NEXT_STEP_CELL_MAX))} "
        f"| {eta} |"
    )

def _render_brief(root: Path, cfg: dict, plans: list[Plan]) -> tuple[list[str], int]:  # noqa: C901
    """一屏摘要行（--brief 与 --handover 预算共用同一渲染口径）：活跃流表（流/阶段/
    阶段完成数+健康/下一步/待 Captain 计数）+ 待 Captain 摘要（portfolio C 前缀与 ⏸ 项 +
    各流 Backlog/业务链 ⏸）+ 今日变化（progress 今日条目 ≤3 行）；末尾附卫生 lint
    提醒计数。返回 (≤BRIEF_MAX_LINES 行的输出, 截断前超出行数；0=未截断)。"""
    pattern = cfg["portfolioMatch"]
    portfolio = next((p for p in plans if fnmatch.fnmatch(p.path.parent.name, pattern)), None)
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    out = [f"# 进度速览（{now.strftime('%Y-%m-%d %H:%M')}） · 看板"
           f"{_fresh_state(root, cfg, plans)}", ""]

    streams = _ordered_active_streams(plans, portfolio)
    name_by_rel: dict[str, str] = {target.rel: name for name, target in streams}
    if portfolio is None:
        out += [f"> 未找到 portfolio plan（`.planning/{pattern}/task_plan.md`）；"
                "活跃流按各流 plan 派生。", ""]
        captain: list[str] = []
    else:
        name_by_rel.setdefault(portfolio.rel, "portfolio")  # portfolio 自身条目标注简名
        captain = _captain_lines(plans, portfolio, cfg["backlog"]["captainPrefix"], name_by_rel)
    if portfolio is not None or streams:
        out += [BRIEF_TABLE_HEADER, "|---|---|---|---|---|---|---|"]
        for name, target in streams[:BRIEF_MAX_STREAMS]:
            out.append(_stream_table_row(name, target, portfolio=portfolio))
        if len(streams) > BRIEF_MAX_STREAMS:
            out.append(f"- …另有 {len(streams) - BRIEF_MAX_STREAMS} 个活跃流"
                       "（见看板流表 / --handover）")
        elif not streams:
            out.append("无活跃流（各流 plan 均 complete 且近 "
                       f"{ACTIVE_PROGRESS_DAYS} 天无 progress）。")
    if portfolio is not None:
        out += ["", f"## 待 Captain（{len(captain)} 条）"]
        if captain:
            out += [_clip(line, BRIEF_CAPTAIN_CELL_MAX)
                    for line in captain[:BRIEF_MAX_CAPTAIN]]
            hidden = len(captain) - BRIEF_MAX_CAPTAIN
            if hidden > 0:
                out.append(f"- …另有 {hidden} 条（见看板 / --handover）")
        else:
            out.append("无")
        out.append("")

    out.append(f"## 今日变化（{today}）")
    out += _today_changes(root, cfg, today)
    hygiene = hygiene_issues(plans)
    if hygiene:
        out += ["",
                f"> lint 提醒 {len(hygiene)} 条"
                "（`python3 scripts/plan-status.py --lint` 查看，不阻断）。"]
    exceeded = 0
    if len(out) > BRIEF_MAX_LINES:
        exceeded = len(out)
        out = out[: BRIEF_MAX_LINES - 1] + [
            "- …（已截断：完整内容见看板 / --handover）"
        ]
    return out, exceeded

def reports(root: Path, cfg: dict, plans: list[Plan]) -> int:
    """回执派生视图（只读，不注入、不打断）：每流一行 = 流名 / 阶段 / 最新回执状态 /
    结果摘要 / decisions_needed 数；受看板同口径预算（120 行 / 24KB）约束。

    数据来源＝inbox 回执 + 各流 plan（不新增真源）：流名取 portfolio Phase 名；
    阶段优先最新回执自带 `phase`，缺失回退 plan `current_phase`；最新回执按流目录名
    （`.planning/<dir>/`）匹配 task/work_slot 子串、ts 取最大；无对应回执标「未上报」。
    `--decisions` 单独列待 Captain 项（plan 侧 ⏸ 节，不在此重复）。
    """
    now = datetime.now()
    pattern = cfg["portfolioMatch"]
    portfolio = next((p for p in plans if fnmatch.fnmatch(p.path.parent.name, pattern)), None)
    pdir = str(cfg.get("portfolioDir") or ".planning/portfolio").rstrip("/")
    names = _digest_stream_names(portfolio, plans)
    receipts = _report_receipts(root)
    streams = [p for p in plans if p is not portfolio]

    out = [
        f"# 回执派生视图（{now.strftime('%Y-%m-%d %H:%M')}） · 只读 .planning + inbox",
        "",
        REPORT_TABLE_HEADER,
        "|---|---|---|---|---|",
    ]
    for plan in streams:
        key = plan.path.parent.name.lower()
        matched = [r for r in receipts
                   if key and (key in r["task"].lower() or key in r["work_slot"].lower())]
        matched.sort(key=lambda r: (r["ts"], r["receipt_id"]))
        latest = matched[-1] if matched else None
        name = names.get(plan.rel) or plan.title or plan.path.parent.name
        phase = (latest["phase"] if latest and latest["phase"]
                 else current_phase(plan))
        status = latest["status"] if latest else "未上报"
        summary = (_clip(latest["summary"], REPORT_SUMMARY_CELL_MAX)
                   if latest else "—")
        decisions = latest["decisions"] if latest else 0
        out.append(
            f"| {cell(_clip(name, BRIEF_NEXT_STEP_CELL_MAX))} "
            f"| {cell(_clip(phase, REPORT_PHASE_CELL_MAX))} "
            f"| {cell(status)} | {cell(summary)} | {decisions} |")
    if not streams:
        out.append("| — | — | — | 无流 plan | 0 |")
    out += [
        "",
        "> 派生口径：最新回执按 task/work_slot 含流目录名匹配；`待决策`＝该回执 "
        "`decisions_needed` 条数；待 Captain 全量用 `--decisions`，未读回执用 "
        "`crew-msg.py ls --unread`。",
    ]
    sys.stdout.write("\n".join(_fit_board(out, pdir)) + "\n")
    return 0


PROMISE_TARGET_CELL_MAX = 60
PROMISE_TABLE_HEADER = "| ID | 目标 | 派生状态 | 证据指针 | 最后更新 |"


def promises_view(root: Path, cfg: dict, plans: list[Plan]) -> int:
    """承诺视图（全量，只读派生）：每个 portfolio Backlog C 行一行。

    状态由证据派生（见 derive_promises），不写回 C 行、不建台账；格式不符只告警
    （stderr）不崩。数据源缺失时降级为一句说明，rc=0。
    """
    now = datetime.now()
    pdir = str(cfg.get("portfolioDir") or ".planning/portfolio").rstrip("/")
    items, warnings = derive_promises(root, cfg, plans)
    for warning in warnings:
        print(f"[警告] {warning}", file=sys.stderr)
    out = [f"# 承诺视图（{len(items)} 条，{now.strftime('%Y-%m-%d %H:%M')}） · 只读派生"]
    if not items:
        out += ["", "- 无登记：portfolio Backlog 无 C 行（或未找到 portfolio plan）。"]
        sys.stdout.write("\n".join(out) + "\n")
        return 0
    out += ["", PROMISE_TABLE_HEADER, "|---|---|---|---|---|"]
    for item in items:
        out.append(
            f"| {cell(item['id'])} "
            f"| {cell(_clip(item['target'], PROMISE_TARGET_CELL_MAX))} "
            f"| {cell(item['state'])} "
            f"| {cell(_clip(item['evidence'], PROMISE_TARGET_CELL_MAX))} "
            f"| {cell(item['last_update'])} |")
    out += [
        "",
        "> 派生口径：已验收＝C 行完成且有签认记录；搁置＝⏸/待 Captain；"
        "已实现＝done 回执且 evidence 非空；在跑＝活工位或相关 Phase in_progress；"
        "已派＝有 ticket（`.scratch/*/issues/`）或 T 行引用；待派＝无证据。"
        "格式告警见 stderr；真源仍是 " + f"`{pdir}/task_plan.md` Backlog。",
    ]
    sys.stdout.write("\n".join(_fit_board(out, pdir)) + "\n")
    return 0


def decisions(cfg: dict, plans: list[Plan]) -> int:
    """待 Captain 决策清单（只读）：复用看板同一「待 Captain」节（portfolio C 前缀 /
    Backlog ⏸ / 业务链 ⏸），全量展开，不截断到 3 条；不新增重复数据源。"""
    now = datetime.now()
    pattern = cfg["portfolioMatch"]
    portfolio = next((p for p in plans if fnmatch.fnmatch(p.path.parent.name, pattern)), None)
    pdir = str(cfg.get("portfolioDir") or ".planning/portfolio").rstrip("/")
    out = [f"# 待 Captain 决策（{now.strftime('%Y-%m-%d %H:%M')}） · 只读 plan"]
    if portfolio is None:
        out += ["", f"> 未找到 portfolio plan（`.planning/{pattern}/task_plan.md`），"
                    "无法汇总待 Captain 条目。"]
    else:
        captain = _captain_lines(
            plans, portfolio, cfg["backlog"]["captainPrefix"],
            _digest_stream_names(portfolio, plans))
        out += ["", f"## 待 Captain（{len(captain)} 条）"]
        out += captain or ["- 无"]
        out += ["", f"- 指针：`{pdir}/task_plan.md` Backlog 与 "
                    "`.planning/*/task_plan.md`（grep ⏸ / 待 Captain）"]
    sys.stdout.write("\n".join(_fit_board(out, pdir)) + "\n")
    return 0
