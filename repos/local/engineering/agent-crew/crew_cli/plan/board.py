"""看板渲染（--write 产物）：helpers 由 plan CLI 传入，输出与原实现一致。

注：渲染函数通过 bind 注入 helpers 全局（与原 plan-status 单模块语义兼容；
测试仍可用旧的 bind(ps) 方式打桩），故对动态注入名关闭 F821。
"""

# ruff: noqa: F821

from __future__ import annotations

import fnmatch
from datetime import datetime

from .const import (
    ARCHIVE_DIR,
    BOARD_CAPTAIN_LINE_MAX,
    BOARD_HEALTH_LEGEND,
    BOARD_MAX_CAPTAIN,
    BOARD_RECENT_LINE_MAX,
    BOARD_RECENT_MAX,
    BRIEF_TABLE_HEADER,
    HEALTH_BLOCKED,
    HEALTH_DONE,
    HEALTH_WIP,
    PLAN_REF_RE,
    SCRIPT_ROOT,
)
from .fresh import fingerprint_line
from .model import (
    _agent_todo_rows,
    _captain_lines,
    _clip,
    _fit_board,
    _iter_streams,
    _row_resolved,
    _tables,
    _todo_line,
)
from .views import _stream_table_row, _today_changes

_HELPERS: tuple = ()


def bind(*modules) -> None:
    """绑定 helpers 模块（兼容旧单模块绑定；可传入多个模块按顺序合并）。"""
    global _HELPERS
    _HELPERS = tuple(modules)


_OWN_NAMES = {"_HELPERS", "bind", "_ensure", "_OWN_NAMES", "__name__",
              "__doc__", "__package__", "__loader__", "__spec__",
              "__file__", "__builtins__", "annotations",
              "render", "_render_header", "_render_overview", "_render_tail"}


def _ensure() -> None:
    """注入 helpers（每次调用刷新，测试 monkeypatch 可透传）。"""
    for module in _HELPERS:
        for key in set(vars(module)) | set(dir(module)):
            if key in _OWN_NAMES or key.startswith("__"):
                continue
            try:
                value = getattr(module, key)
            except AttributeError:
                continue
            globals()[key] = value


def _render_header(plans: list[Plan], cfg: dict, archive: str | None) -> list[str]:
    title = cfg["board"]["title"]
    archive = cfg["board"]["archive"] if archive is None else archive
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    out = [f"# {title}", "",
           f"> **自动生成，勿手改**（`python3 scripts/plan-status.py --write`，生成于 {now}）。",
           "> 唯一真源：`.planning/*/task_plan.md`。", fingerprint_line(plans, cfg)]
    if archive:
        out.append(f"> 历史全文见 `{archive}`。")
    out.append("")
    return out


def _render_overview(plans: list[Plan], cfg: dict, portfolio: Plan, index: dict,
                     out: list[str]) -> tuple[list, list, list, list, str, str, str]:
    pdir = str(cfg.get("portfolioDir") or ".planning/portfolio").rstrip("/")
    cap_prefix = cfg["backlog"]["captainPrefix"]
    streams: list[tuple[str, Plan | None, str]] = []
    for phase, lines in _iter_streams(portfolio):
        ref = next((PLAN_REF_RE.match(l).group(1) for l in lines  # noqa: E741
                    if PLAN_REF_RE.match(l)), "")
        streams.append((phase, index.get(ref.split("#")[0]), ref))
    name_by_rel = {t.rel: name for name, t, _ in streams if t}
    captain = _captain_lines(plans, portfolio, cap_prefix, name_by_rel)
    fallback_health = HEALTH_BLOCKED if portfolio.deviations else HEALTH_WIP
    active = [(name, target) for name, target, _ in streams
              if target is not None and target.complete < target.total]
    pending = [(name, target) for name, target, _ in streams if target is None]
    healths = [target.health for _, target in active if target is not None]
    if HEALTH_BLOCKED in healths:
        worst = HEALTH_BLOCKED
    elif HEALTH_WIP in healths:
        worst = HEALTH_WIP
    elif healths:
        worst = HEALTH_DONE
    else:
        worst = "—"
    today = datetime.now().strftime("%Y-%m-%d")
    today_lines = _today_changes(plans[0].root if plans else SCRIPT_ROOT, cfg, today)
    has_today = any(line.startswith(f"- {today}") for line in today_lines)
    out += [f"> **现在：** {len(active)} 条活跃流 · {len(pending)} 条待立项（Backlog 承载） · "
            f"最差健康 {worst} · 待 Captain {len(captain)} 条 · "
            f"今日{'有变化' if has_today else '无变化'}",
            BOARD_HEALTH_LEGEND, "", f"## 今日变化（{today}）"]
    out += today_lines
    out += ["", f"## 待 Captain（{len(captain)} 条，人工决策/动作）"]
    if captain:
        out += [_clip(line, BOARD_CAPTAIN_LINE_MAX) for line in captain[:BOARD_MAX_CAPTAIN]]
        hidden = len(captain) - BOARD_MAX_CAPTAIN
        if hidden > 0:
            out.append(f"> …另有 {hidden} 条（见 `{pdir}/task_plan.md` Backlog 与各流 plan）")
    else:
        out.append("—")
    done = [(name, target) for name, target, _ in streams
            if target is not None and target.complete >= target.total]
    visible = active + pending
    out += ["", "## 流表", "", BRIEF_TABLE_HEADER, "|---|---|---|---|---|---|---|"]
    for name, target in visible:
        out.append(_stream_table_row(name, target, fallback_health, portfolio=portfolio))
    if done:
        out.append(f"> …已完成 {len(done)} 条（见各流 plan / --handover）")
    elif not visible:
        out.append("> 无活跃流（portfolio Phases 全部完成或未引用 plan）。")
    return streams, active, pending, captain, pdir, today, fallback_health


def _render_tail(portfolio: Plan, out: list[str], cfg: dict, pdir: str) -> None:
    cap_prefix = cfg["backlog"]["captainPrefix"]
    blocks = cfg["backlog"].get("captainBlocks") or {}
    recent = [l.strip() for l in portfolio.sections.get("最近完成", [])  # noqa: E741
              if l.strip() and not l.strip().startswith(">")]
    out += ["", f"## 最近完成（最近 {BOARD_RECENT_MAX} 条）"]
    if recent:
        out += [_clip(_todo_line(l), BOARD_RECENT_LINE_MAX)
                for l in recent[:BOARD_RECENT_MAX]]  # noqa: E741
        hidden = len(recent) - BOARD_RECENT_MAX
        if hidden > 0:
            out.append(f"> …另有 {hidden} 条（见 `{pdir}/task_plan.md`）")
    else:
        out.append("—")
    deviations_all = _tables(portfolio.sections.get("Deviation", []))
    deviations = [r for r in deviations_all if not _row_resolved(r)]
    resolved_count = len(deviations_all) - len(deviations)
    out += ["", "## 偏差"]
    if deviations:
        out.append(f"- 活跃 {len(deviations)} 条（详情见 `{pdir}/task_plan.md`）")
        if resolved_count:
            out.append(f"- 已解决 {resolved_count} 条（折叠）")
    elif resolved_count:
        out.append(f"—（{resolved_count} 条已解决，全部折叠）")
    else:
        out.append("—")
    backlog = _tables(portfolio.sections.get("Backlog", []))
    todo = _agent_todo_rows(backlog, cap_prefix)
    blocked = sum(1 for row in todo if row[0] in blocks)
    out += ["", "## Backlog（agent 可执行）"]
    if todo:
        out.append(f"- agent 待办 {len(todo)} 条（待 {cap_prefix} 阻塞 {blocked} 条）；"
                   f"详情见 `{pdir}/task_plan.md`")
    else:
        out.append("—")
    out += ["", "## 证据/plan 指针",
            f"- task_plan: `{pdir}/task_plan.md`",
            f"- progress: `{pdir}/progress.md`",
            f"- feedback: `{pdir}/feedback.md`",
            "- 详情 grep：逐流 plan `.planning/*/task_plan.md`；历史/全文用 `--handover`"
            f" 或 `{ARCHIVE_DIR}/`"]


def render(plans: list[Plan], cfg: dict, archive: str | None = None) -> str:
    _ensure()
    pattern = cfg["portfolioMatch"]
    portfolio = next((p for p in plans
                      if fnmatch.fnmatch(p.path.parent.name, pattern)), None)
    out = _render_header(plans, cfg, archive)
    if portfolio is None:
        out += [f"> 未找到 portfolio plan（`.planning/{pattern}/task_plan.md`），"
                "看板不完整。", ""]
        return "\n".join(out) + "\n"
    index = {p.rel: p for p in plans}
    _, _, _, _, pdir, _, _ = _render_overview(plans, cfg, portfolio, index, out)
    _render_tail(portfolio, out, cfg, pdir)
    return "\n".join(_fit_board(out, pdir)) + "\n"
