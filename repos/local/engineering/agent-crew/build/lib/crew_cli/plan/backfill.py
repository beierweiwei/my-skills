"""看板写入前的派生字段回填（T176 B1）。"""

from __future__ import annotations

import fnmatch
import re
import sys
from pathlib import Path

from .const import STATUS_RE
from .model import Plan, _atomic_write, _next_step_lines, _phase_blocks, _pick_next_step


def backfill_task_plan(path: Path) -> list[str]:
    """T176 B1：Phase 全部 todo 已勾选且 Status 非终态 → 回填 complete。

    只改 `**Status:**` 的值；有未勾选/`[⏸]` todo、或已 complete 的 Phase 不动。
    返回被回填的 Phase 名列表。
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    lines = text.splitlines()
    changed: list[str] = []
    for name, start, end in _phase_blocks(lines):
        block = lines[start:end]
        todos = [line for line in block
                 if re.match(r"^\s*-\s*\[( |x|X|⏸)\]", line)]
        if not todos or not all(
                re.match(r"^\s*-\s*\[(x|X)\]", line) for line in todos):
            continue
        for index in range(start, end):
            match = STATUS_RE.search(lines[index])
            if match and match.group(1) in ("pending", "in_progress"):
                lines[index] = STATUS_RE.sub("**Status:** complete", lines[index])
                changed.append(name)
                break
    if changed:
        _atomic_write(path, "\n".join(lines) + "\n")
    return changed


def _next_step_terminal_warning(plan: Plan) -> str | None:
    """Next Step 全为终态措辞但仍有未完成 Phase → 提醒，不改人工文本。"""
    if not plan.phases or all(status == "complete" for _, status in plan.phases):
        return None
    text, done = _pick_next_step(_next_step_lines(plan))
    if done and text == "—":
        return (
            f"{plan.rel}：Next Step 全为终态措辞（✅/[x]/已完成）但仍有未完成 "
            "Phase，请核对（未改动人工文本）")
    return None


def backfill_plans(plans: list[Plan], cfg: dict, root: Path) -> int:
    """T176 B1：对流 plan 保守回填；portfolio 是编排真源，不改。"""
    changed_total = 0
    for plan in plans:
        if fnmatch.fnmatch(plan.path.parent.name, cfg["portfolioMatch"]):
            continue
        for name in backfill_task_plan(plan.path):
            print(f"回填 {plan.rel}：Phase {name} → complete")
            changed_total += 1
        warning = _next_step_terminal_warning(plan)
        if warning:
            print(warning, file=sys.stderr)
    return changed_total
