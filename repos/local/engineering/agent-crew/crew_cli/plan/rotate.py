"""台账轮转（--rotate）：progress / task_plan / feedback 归档规划与落盘。"""

from __future__ import annotations

import hashlib
import os
import stat
import sys
from datetime import datetime
from pathlib import Path

from ..core import util as crew_util
from .const import (
    _FEEDBACK_STATUS_RE,
    _TASK_PLAN_ITEM_RE,
    _TASK_PLAN_SKELETON_RE,
    ARCHIVE_DIR,
    FEEDBACK_CLOSED_MARKS,
    FEEDBACK_NAME,
    FEEDBACK_PENDING_MARK,
    FEEDBACK_SECTION,
    PHASE_RE,
    PHASES_SECTION,
    PROGRESS_NAME,
    PROGRESS_SECTION,
    RECENT_DONE_SECTION,
    ROTATE_ENTRY_MAX_BYTES,
    ROTATE_ENTRY_MIN_BYTES,
    ROTATE_LOCK_REL,
    ROTATE_SCOPE_ALL,
    ROTATE_SCOPES,
    ROTATE_TRIM_MARK,
    STATUS_MARK_RE,
    STATUS_RE,
    TASK_PLAN_NAME,
)
from .model import _atomic_write
from .progress import (
    _DATE_HEADING_RE,
    _entry_block_bytes,
    _entry_blocks,
    _entry_stamp,
    _portfolio_file,
    _progress_entry_protected,
    _progress_path,
    _rotate_key,
    _trim_entry_block,
)


def _rotate_partition(lines: list[str], blocks: list[tuple[int, int]],
                      keep: int) -> tuple[list[int], list[int], set[int]]:
    """按条目时间切分保留/移出集；受保护条目强制保留。
    sorted 稳定：同键保持输入序（=文件内相对顺序），二次运行同结果。"""
    total = len(blocks)
    order = sorted(range(total), key=lambda i: _rotate_key(lines, blocks[i]))
    protected = {i for i, block in enumerate(blocks)
                 if _progress_entry_protected(lines, block)}
    keep_set = set(order[total - keep:]) | protected
    kept_idx = [i for i in order if i in keep_set]         # 时间升序
    removed_idx = [i for i in order if i not in keep_set]  # 时间升序
    return kept_idx, removed_idx, protected


def _rotate_rewrite_live(raw_lines: list[str], blocks: list[tuple[int, int]],  # noqa: PLR0913
                         removed: list[tuple[int, int]], trimmed_idx: list[int],
                         entry_max_bytes: int, archive_rel: str,
                         protected: set[int] | frozenset[int] = frozenset()) -> str:
    """移除归档块、把超长保留块替换为摘要，其余字节原样；返回新 live 正文。"""
    drop = {i for start, end in removed for i in range(start, end)}
    replacements = {
        blocks[i][0]: (blocks[i][1],
                       _trim_entry_block(raw_lines[blocks[i][0]:blocks[i][1]],
                                         entry_max_bytes, archive_rel,
                                         protected=i in protected))
        for i in trimmed_idx
    }
    parts: list[str] = []
    i = 0
    while i < len(raw_lines):
        if i in replacements:
            end, summary = replacements[i]
            parts.append(summary)
            i = end
            continue
        if i not in drop:
            parts.append(raw_lines[i])
        i += 1
    remaining = "".join(parts)
    if remaining and not remaining.endswith("\n"):
        remaining += "\n"
    return remaining


def _rotate_pointer(removed_n: int, trimmed_n: int, keep: int,  # noqa: PLR0913
                    entry_max_bytes: int, archive_rel: str, date_dash: str) -> str:
    """live 尾部归档指针（`> ` 开头，非条目，不会被二次 rotate 计数）。"""
    if removed_n:
        pointer = (f"> {date_dash} 归档：{removed_n} 条 progress "
                   f"已移入 `{archive_rel}`（--keep {keep}）")
        if trimmed_n:
            pointer += (f"；另 {trimmed_n} 条保留条目超 {entry_max_bytes} "
                        f"字节已截断，全文同归档")
        return pointer + "。\n"
    return (f"> {date_dash} 归档：{trimmed_n} 条保留条目超 "
            f"{entry_max_bytes} 字节已截断，全文见 `{archive_rel}`。\n")


def _rotate_archive_body(raw_lines: list[str], blocks: list[tuple[int, int]],
                         removed: list[tuple[int, int]], trimmed_idx: list[int],
                         entry_max_bytes: int) -> str:
    """归档正文：被移出条目全文 + 被截断保留条目全文（无数据丢失）。"""
    body_parts: list[str] = []
    if removed:
        body_parts.append("\n\n".join("".join(raw_lines[s:e]).rstrip("\r\n")
                                      for s, e in removed))
    if trimmed_idx:
        full = "\n\n".join(
            "".join(raw_lines[blocks[i][0]:blocks[i][1]]).rstrip("\r\n")
            for i in trimmed_idx)
        body_parts.append(f"## 保留条目全文（超出 {entry_max_bytes} 字节截断补档）\n\n{full}")
    return "\n\n".join(part for part in body_parts if part)


def _rotate_archive_text(path: Path, root: Path, *, date_dash: str, boundary: str,  # noqa: PLR0913
                         kept_label: str, kept_span: str, trim_line: str,
                         before_lines: int, before_bytes: int, after_lines: int,
                         after_bytes: int, digest: str, body: str) -> str:
    """拼装归档头（来源/边界/守恒/校验）+ 正文。"""
    role = os.environ.get("CREW_ROLE") or "unknown"
    return (
        f"# progress 归档（{date_dash}）\n\n"
        f"> 来源：`{path.relative_to(root).as_posix()}`\n"
        f"> 归档日期：{datetime.now().strftime('%Y-%m-%d %H:%M')}\n"
        f"> 截止边界：{boundary}；"
        f"{kept_label}（{kept_span}）\n"
        f"{trim_line}"
        f"> 行数：{before_lines} → {after_lines}；字节：{before_bytes} → {after_bytes}\n"
        f"> 源文件归档前 sha256：{digest}\n"
        f"> 操作角色：{role}\n\n"
    ) + body + "\n"


def _rotate_plan(root: Path, cfg: dict, keep: int,
                 entry_max_bytes: int = ROTATE_ENTRY_MAX_BYTES) -> dict | None:
    """计算轮转产物（纯函数式，不落盘）；无移出且无需瘦身时返回 None（幂等）。
    含待 Captain/未决/⏸/⚠ 的条目受保护必须留在 live（R2）：归档集=时间序最旧但不
    受保护的条目，保留集=最新 keep 条 ∪ 受保护条目。
    T229：保留集单条超过 entry_max_bytes 即截断为摘要（首行时间戳保留），被截全文
    随归档落盘；归档按「轮转月份」分片 `_archive/progress-YYYYMM.md`（同月追加不覆盖）。
    受保护块（待 Captain/未决/⏸/⚠）不归档；超长时只保留首行 + 含标记行、其余截断归档，
    标记不截掉，避免二次 rotate 误归档（P1-1/T234）。
    `total <= keep` 但存在超长保留条目时仍会瘦身（不再直接跳过）。"""
    path = _progress_path(root, cfg)
    if not path.is_file():
        return None
    entry_max_bytes = max(ROTATE_ENTRY_MIN_BYTES, entry_max_bytes)
    source = path.read_text(encoding="utf-8")
    raw_lines = source.splitlines(keepends=True)
    lines = [line.rstrip("\r\n") for line in raw_lines]
    blocks, fallback = _entry_blocks(lines, include_heading_entries=True)
    total = len(blocks)
    kept_idx, removed_idx, protected = _rotate_partition(lines, blocks, keep)
    removed = [blocks[i] for i in sorted(removed_idx)]  # 归档块按文件顺序拼接
    # 保留集里超过单条上限的条目 → 截断摘要，被截全文进归档。
    # 受保护块（P1-1/T234）：日期标题块保留标记行、其余截断；bullet 条目维持 T229
    # 整条不截断。已截断块不再重复处理（幂等）。
    trimmed_idx = [i for i in kept_idx
                   if _entry_block_bytes(raw_lines[blocks[i][0]:blocks[i][1]])
                   > entry_max_bytes
                   and ROTATE_TRIM_MARK not in "".join(
                       raw_lines[blocks[i][0]:blocks[i][1]])
                   and not (i in protected
                            and not _DATE_HEADING_RE.match(lines[blocks[i][0]]))]
    if not removed_idx and not trimmed_idx:
        return None
    date = datetime.now().strftime("%Y%m%d")
    date_dash = f"{date[:4]}-{date[4:6]}-{date[6:]}"
    archive_path = root / ARCHIVE_DIR / f"progress-{date[:6]}.md"
    archive_rel = archive_path.relative_to(root).as_posix()
    remaining = _rotate_rewrite_live(raw_lines, blocks, removed, trimmed_idx,
                                     entry_max_bytes, archive_rel, protected)
    new_live = remaining + _rotate_pointer(
        len(removed), len(trimmed_idx), keep, entry_max_bytes, archive_rel, date_dash)

    def _stamp(idx: int) -> str:
        return _entry_stamp(lines, blocks[idx])

    archive_span = (f"{_stamp(removed_idx[0])} → {_stamp(removed_idx[-1])}"
                    if removed_idx else "—")
    kept_span = (f"{_stamp(kept_idx[0])} → {_stamp(kept_idx[-1])}"
                 if kept_idx else "—")
    kept_label = (f"保留最近 {keep} 条" if not protected
                  else f"保留 {len(kept_idx)} 条（其中 {len(protected)} 条受保护）")
    before_lines, before_bytes = len(source.splitlines()), len(source.encode("utf-8"))
    after_lines, after_bytes = len(new_live.splitlines()), len(new_live.encode("utf-8"))
    body = _rotate_archive_body(raw_lines, blocks, removed, trimmed_idx, entry_max_bytes)
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    boundary = (f"归档 {len(removed)} 条（{archive_span}）" if removed_idx
                else f"截断补档 {len(trimmed_idx)} 条")
    trim_line = (
        f"> 截断补档：{len(trimmed_idx)} 条保留条目超出 {entry_max_bytes} 字节，"
        f"全文见「保留条目全文」段\n" if trimmed_idx else "")
    archive_text = _rotate_archive_text(
        path, root, date_dash=date_dash, boundary=boundary, kept_label=kept_label,
        kept_span=kept_span, trim_line=trim_line, before_lines=before_lines,
        before_bytes=before_bytes, after_lines=after_lines, after_bytes=after_bytes,
        digest=digest, body=body)
    return {
        "path": path, "rel": path.relative_to(root).as_posix(),
        "total": total, "keep": keep, "fallback": fallback,
        "removed": len(removed), "archive_span": archive_span, "kept_span": kept_span,
        "trimmed": len(trimmed_idx), "entry_max_bytes": entry_max_bytes,
        "before_lines": before_lines, "before_bytes": before_bytes,
        "after_lines": after_lines, "after_bytes": after_bytes,
        "archive_path": archive_path, "archive_rel": archive_rel,
        "archive_text": archive_text, "new_live": new_live,
        "digest": digest, "boundary": boundary,
        "protected": len(protected), "kept": len(kept_idx),
        "mode": stat.S_IMODE(path.stat().st_mode),
    }


def _print_rotate_plan(plan: dict) -> None:
    print(f"[rotate] progress：{plan['rel']}")
    print(f"  条目：{plan['total']} → 保留 {plan['kept']}，移出 {plan['removed']}")
    if plan.get("protected"):
        print(f"  受保护保留：{plan['protected']} 条（含待 Captain/未决/⏸/⚠，禁止归档）")
    print(f"  保留集时间戳：{plan['kept_span']}")
    print(f"  归档集时间戳：{plan['archive_span']}")
    if plan.get("trimmed"):
        print(f"  保留条目瘦身：{plan['trimmed']} 条超 {plan['entry_max_bytes']} 字节，"
              f"已截断为摘要（全文入归档）")
    print(f"  行数：{plan['before_lines']} → {plan['after_lines']}；"
          f"字节：{plan['before_bytes']} → {plan['after_bytes']}")
    trim_note = f" + 瘦身补档 {plan['trimmed']} 条" if plan.get("trimmed") else ""
    print(f"  归档：{plan['archive_rel']}（移出 {plan['removed']} 条{trim_note}）")
    if plan["fallback"]:
        print(f"  提示：未找到 `## {PROGRESS_SECTION}` 节，已按 `##`/`-` YYYY-MM-DD "
              f"通用条目兜底计条目。")


def _heading_sections(lines: list[str]) -> list[tuple[str, int, int]]:
    """`## ` 二级标题分区 [(名称, 标题行下标, 结束下标(独占))]；`### ` 不计入。"""
    heads = [i for i, line in enumerate(lines) if line.startswith("## ")]
    return [(lines[i][3:].strip(), i, heads[pos + 1] if pos + 1 < len(heads) else len(lines))
            for pos, i in enumerate(heads)]


def _archive_plan_common(root: Path, path: Path, source: str, new_live: str, date: str,  # noqa: PLR0913
                         boundary: str, body: str, title: str) -> dict:
    """三台账共用归档头字段与守恒统计；archive_text/body 由各台账拼装。"""
    archive_path = root / ARCHIVE_DIR / f"{title}-{date}.md"
    archive_rel = archive_path.relative_to(root).as_posix()
    before_lines, before_bytes = len(source.splitlines()), len(source.encode("utf-8"))
    after_lines, after_bytes = len(new_live.splitlines()), len(new_live.encode("utf-8"))
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    role = os.environ.get("CREW_ROLE") or "unknown"
    archive_text = (
        f"# {title} 归档（{date[:4]}-{date[4:6]}-{date[6:]}）\n\n"
        f"> 来源：`{path.relative_to(root).as_posix()}`\n"
        f"> 归档日期：{datetime.now().strftime('%Y-%m-%d %H:%M')}\n"
        f"> 截止边界：{boundary}；\n"
        f"> 行数：{before_lines} → {after_lines}；字节：{before_bytes} → {after_bytes}\n"
        f"> 源文件归档前 sha256：{digest}\n"
        f"> 操作角色：{role}\n\n"
    ) + body + "\n"
    return {
        "path": path, "rel": path.relative_to(root).as_posix(),
        "before_lines": before_lines, "before_bytes": before_bytes,
        "after_lines": after_lines, "after_bytes": after_bytes,
        "archive_path": archive_path, "archive_rel": archive_rel,
        "archive_text": archive_text, "new_live": new_live,
        "digest": digest, "boundary": boundary,
        "mode": stat.S_IMODE(path.stat().st_mode),
    }


def _task_plan_rotate_plan(root: Path, cfg: dict, keep: int) -> dict | None:
    """task_plan 轮转计划（纯函数式，不落盘）：`## 最近完成` 保留文件前 keep 条
    （最近在顶部），其余移出；已完成 Phase 只留标题/- plan:/- owner:/- 依赖:/- 在途:/
    **Status:** 骨架，明细移出。Next Step/Backlog/Decisions/Deviation 等节永不触碰。"""
    path = _portfolio_file(root, cfg, TASK_PLAN_NAME)
    source = path.read_text(encoding="utf-8")
    raw = source.splitlines(keepends=True)
    lines = [line.rstrip("\r\n") for line in raw]
    removed, recent_moved, phase_moved, recent_total, recent_keep, pointer_sections = (
        _task_plan_scan(lines, raw, keep))
    if not recent_moved and not phase_moved:
        return None
    date = datetime.now().strftime("%Y%m%d")
    archive_rel = (root / ARCHIVE_DIR / f"portfolio-{TASK_PLAN_NAME[:-3]}-{date}.md"
                   ).relative_to(root).as_posix()
    pointers = _task_plan_pointers(date, archive_rel, recent_total, keep, phase_moved)
    parts = _task_plan_archive_parts(recent_moved, phase_moved, recent_total, recent_keep)
    new_live = _task_plan_apply_lines(raw, removed, pointer_sections, pointers)
    boundary = (f"{RECENT_DONE_SECTION}归档 {recent_total - recent_keep} 条"
                f"（保留 {recent_keep}）；已完成阶段明细 "
                f"{sum(len(d) for _, d in phase_moved)} 行（{len(phase_moved)} 个阶段）")
    plan = _archive_plan_common(root, path, source, new_live, date, boundary,
                                "\n".join(parts), f"portfolio-{TASK_PLAN_NAME[:-3]}")
    plan.update({"recent_total": recent_total, "recent_keep": recent_keep,
                 "recent_removed": recent_total - recent_keep,
                 "phase_count": len(phase_moved),
                 "phase_lines": sum(len(d) for _, d in phase_moved)})
    return plan


def _task_plan_scan(lines: list[str], raw: list[str], keep: int) -> tuple[  # noqa: C901, PLR0912
        set[int], list[str], list[tuple[str, list[str]]], int, int, dict[int, str]]:
    removed: set[int] = set()
    recent_moved: list[str] = []
    phase_moved: list[tuple[str, list[str]]] = []
    recent_keep = 0
    recent_total = 0
    pointer_sections: dict[int, str] = {}

    for name, head, end in _heading_sections(lines):
        if name == RECENT_DONE_SECTION:
            blocks, i = [], head + 1
            while i < end:
                if _TASK_PLAN_ITEM_RE.match(lines[i]):
                    j = i + 1
                    while j < end and lines[j][:1] in (" ", "\t"):
                        j += 1
                    blocks.append((i, j))
                    i = j
                else:
                    i += 1
            recent_total, recent_keep = len(blocks), min(keep, len(blocks))
            for start, stop in blocks[keep:]:
                removed.update(range(start, stop))
                recent_moved.extend(raw[start:stop])
            if recent_moved:
                pointer_sections[end] = "recent"
        elif name == PHASES_SECTION:
            i = head + 1
            while i < end:
                m = PHASE_RE.match(lines[i])
                if not m:
                    i += 1
                    continue
                j = i + 1
                while j < end and not PHASE_RE.match(lines[j]):
                    j += 1
                complete = any(
                    (s := STATUS_RE.search(lines[k])) and s.group(1) == "complete"
                    for k in range(i + 1, j))
                if complete:
                    detail_idx = [
                        k for k in range(i + 1, j)
                        if lines[k].strip()
                        and not lines[k].lstrip().startswith(">")  # 归档指针不是明细
                        and not STATUS_MARK_RE.search(lines[k])
                        and not _TASK_PLAN_SKELETON_RE.match(lines[k])]
                    if detail_idx:
                        phase_moved.append((lines[i], [raw[k] for k in detail_idx]))
                        removed.update(detail_idx)
                i = j
            if phase_moved:
                pointer_sections[end] = "phases"

    return removed, recent_moved, phase_moved, recent_total, recent_keep, pointer_sections


def _task_plan_pointers(date: str, archive_rel: str, recent_total: int, keep: int,
                        phase_moved: list[tuple[str, list[str]]]) -> dict[str, str]:
    return {
        "recent": (f"> {date[:4]}-{date[4:6]}-{date[6:]} 归档：{recent_total - keep} "
                   f"条「最近完成」已移入 `{archive_rel}`（--keep {keep}）。\n"),
        "phases": (f"> {date[:4]}-{date[4:6]}-{date[6:]} 归档：{len(phase_moved)} 个已完成阶段"
                   f"明细（{sum(len(d) for _, d in phase_moved)} 行）已移入 `{archive_rel}`。\n"),
    }


def _task_plan_archive_parts(recent_moved: list[str],
                             phase_moved: list[tuple[str, list[str]]],
                             recent_total: int, recent_keep: int) -> list[str]:
    parts: list[str] = []
    if recent_moved:
        parts.append(f"## {RECENT_DONE_SECTION}（归档 {recent_total - recent_keep} 条）\n\n"
                     + "".join(recent_moved).rstrip("\n") + "\n")
    if phase_moved:
        parts.append(f"## {PHASES_SECTION} 已完成阶段明细"
                     f"（归档 {len(phase_moved)} 个阶段 / "
                     f"{sum(len(d) for _, d in phase_moved)} 行）\n")
        for header, detail in phase_moved:
            parts.append(f"{header}（明细归档）\n\n" + "".join(detail).rstrip("\n") + "\n")
    return parts


def _task_plan_apply_lines(raw: list[str], removed: set[int],
                           pointer_sections: dict[int, str],
                           pointers: dict[str, str]) -> str:
    out: list[str] = []
    for i, line in enumerate(raw):
        if i in pointer_sections:
            out.append(pointers[pointer_sections[i]])
        if i not in removed:
            out.append(line)
    if len(raw) in pointer_sections:
        out.append(pointers[pointer_sections[len(raw)]])
    new_live = "".join(out)
    if new_live and not new_live.endswith("\n"):
        new_live += "\n"
    return new_live


def _print_task_plan_plan(plan: dict) -> None:
    print(f"[rotate] task_plan：{plan['rel']}")
    print(f"  最近完成：{plan['recent_total']} → 保留 {plan['recent_keep']}，"
          f"移出 {plan['recent_removed']}")
    print(f"  已完成阶段明细：{plan['phase_count']} 个阶段 / {plan['phase_lines']} 行")
    print(f"  行数：{plan['before_lines']} → {plan['after_lines']}；"
          f"字节：{plan['before_bytes']} → {plan['after_bytes']}")
    print(f"  归档：{plan['archive_rel']}")


def _feedback_rotate_plan(root: Path, cfg: dict, keep: int | None = None) -> dict | None:
    """feedback 轮转计划（纯函数式）：全文件 `| FB-` 表格行（跳过围栏代码块），
    状态单元格精确命中已闭环/已改/已归档则移出；出现待复盘状态单元格的行一律保留。
    表头、其他章节、BUG- 行与历史叙事不动。"""
    path = _portfolio_file(root, cfg, FEEDBACK_NAME)
    source = path.read_text(encoding="utf-8")
    raw = source.splitlines(keepends=True)
    lines = [line.rstrip("\r\n") for line in raw]
    in_fence = False
    removed: set[int] = set()
    moved: list[str] = []
    total = 0
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not stripped.startswith("| FB-"):
            continue
        total += 1
        marks = [cell.strip() for cell in stripped.strip("|").split("|")
                 if _FEEDBACK_STATUS_RE.match(cell.strip())]
        if any(mark.startswith(FEEDBACK_PENDING_MARK) for mark in marks):
            continue
        if any(mark.startswith(closed) for mark in marks for closed in FEEDBACK_CLOSED_MARKS):
            removed.add(i)
            moved.append(raw[i])
    if not moved:
        return None

    date = datetime.now().strftime("%Y%m%d")
    new_live = "".join(line for i, line in enumerate(raw) if i not in removed)
    if new_live and not new_live.endswith("\n"):
        new_live += "\n"
    body = f"## {FEEDBACK_SECTION}（归档 {len(moved)} 条）\n\n" + "".join(moved).rstrip("\n") + "\n"
    boundary = f"流程反馈闭环条目归档 {len(moved)} 条（表内共 {total} 条，保留 {total - len(moved)}）"  # noqa: E501
    plan = _archive_plan_common(root, path, source, new_live, date, boundary, body,
                                f"portfolio-{FEEDBACK_NAME[:-3]}")
    plan.update({"total": total, "removed": len(moved), "kept": total - len(moved)})
    return plan


def _print_feedback_plan(plan: dict) -> None:
    print(f"[rotate] feedback：{plan['rel']}")
    print(f"  条目：{plan['total']} → 保留 {plan['kept']}（含待复盘），移出 {plan['removed']}")
    print(f"  行数：{plan['before_lines']} → {plan['after_lines']}；"
          f"字节：{plan['before_bytes']} → {plan['after_bytes']}")
    print(f"  归档：{plan['archive_rel']}（{plan['removed']} 条）")

_SCOPE_FILES = {"progress": PROGRESS_NAME, "task_plan": TASK_PLAN_NAME,
                "feedback": FEEDBACK_NAME}
_SCOPE_PLANNERS = {"progress": _rotate_plan, "task_plan": _task_plan_rotate_plan,
                   "feedback": _feedback_rotate_plan}
_SCOPE_PRINTERS = {"progress": _print_rotate_plan, "task_plan": _print_task_plan_plan,
                   "feedback": _print_feedback_plan}


def _write_rotate_plan(plan: dict) -> None:
    """归档追加（同日不覆盖、同批重试去重）后原子替换 live。"""
    archive_path = plan["archive_path"]
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    archive_text = plan["archive_text"]
    if archive_path.exists():
        prior = archive_path.read_text(encoding="utf-8")
        already = (f"源文件归档前 sha256：{plan['digest']}" in prior
                   and f"截止边界：{plan['boundary']}；" in prior)
        if already:
            archive_text = None  # 同一批重试：归档已落，不重复追加
        else:
            # 同日另一次轮转：追加新段，绝不覆盖既有归档（只归档、不删除）
            archive_text = prior.rstrip("\n") + "\n\n---\n\n" + archive_text
    if archive_text is not None:
        _atomic_write(archive_path, archive_text, mode=plan["mode"])
    _atomic_write(plan["path"], plan["new_live"])


def rotate(root: Path, cfg: dict, keep: int, apply: bool,  # noqa: C901, PLR0913
           scope: str = "progress",
           entry_max_bytes: int = ROTATE_ENTRY_MAX_BYTES) -> int:
    """portfolio 台账轮转：默认 dry-run 零写入；--apply 走 flock + 原子替换落盘。
    scope=progress|task_plan|feedback|all。apply 先取锁再计算轮转计划，避免
    「读旧 → 等锁 → 按旧计划写」竞态；逐文件原子（失败文件的 live 不变）。
    entry_max_bytes 仅作用于 progress 保留集单条瘦身上限（T229）。"""
    if keep < 1:
        print(f"--keep 必须 ≥1（收到 {keep}），不做任何写入。", file=sys.stderr)
        return 1
    if entry_max_bytes < ROTATE_ENTRY_MIN_BYTES:
        print(f"--entry-max-bytes 必须 ≥{ROTATE_ENTRY_MIN_BYTES}"
              f"（收到 {entry_max_bytes}），不做任何写入。", file=sys.stderr)
        return 1
    scopes = list(ROTATE_SCOPES) if scope == ROTATE_SCOPE_ALL else [scope]
    missing = [name for name in scopes
               if not _portfolio_file(root, cfg, _SCOPE_FILES[name]).is_file()]
    if missing:
        print(f"{'、'.join(missing)} 不存在："
              f"{_portfolio_file(root, cfg, _SCOPE_FILES[missing[0]])}", file=sys.stderr)
        return 1

    def _plans() -> list[tuple[str, dict]]:
        found = []
        for name in scopes:
            kwargs = {"entry_max_bytes": entry_max_bytes} if name == "progress" else {}
            plan = _SCOPE_PLANNERS[name](root, cfg, keep, **kwargs)
            if plan is not None:
                _SCOPE_PRINTERS[name](plan)
                found.append((name, plan))
        return found

    if not apply:
        found = _plans()
        if not found:
            print(f"{'、'.join(scopes)} 条目均在保留范围内，无需轮转（零写入）。")
            return 0
        print("  提示：dry-run 未写入；--apply 才落盘（flock + 临时文件 + os.replace）。")
        return 0

    lock_path = root / ROTATE_LOCK_REL
    try:
        lock_fd = open(lock_path, "a", encoding="utf-8")
    except OSError as exc:
        print(f"[rotate] 无法创建锁文件 {ROTATE_LOCK_REL}：{exc}", file=sys.stderr)
        return 1
    try:
        try:
            crew_util.flock(lock_fd, blocking=False)
        except OSError:
            print(f"[rotate] 已有 rotate 在运行（锁 {ROTATE_LOCK_REL} 被占用），本次零写入。",
                  file=sys.stderr)
            return 2
        found = _plans()
        if not found:
            print(f"{'、'.join(scopes)} 条目均在保留范围内，无需轮转（零写入）。")
            return 0
        for name, plan in found:
            try:
                _write_rotate_plan(plan)
            except OSError as exc:
                print(f"[rotate] 写入失败（live {name} 保持不变）：{exc}", file=sys.stderr)
                return 1
    finally:
        lock_fd.close()
    for _name, plan in found:
        print(f"  已写入：{plan['rel']} + {plan['archive_rel']}（原始内容全部保留在归档）。")
    return 0
