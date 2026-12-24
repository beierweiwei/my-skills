#!/usr/bin/env python3
"""T314：plan / backlog / feedback 统一写入命令（只改目标节/行，原子写）。

复用 ops_ext 的流文件解析/错误类型与 `crew_util.atomic_write_text`，不另写
平行 plan 存储；所有校验失败 rc=1 且不写盘，报错附可执行下一步。
"""

from __future__ import annotations

import re
import sys
from datetime import date
from pathlib import Path

from ..core import util as crew_util
from ..docmodel import backlog_doc, plan_doc
from . import ops_ext as _ext

STATUS_VALUES = plan_doc.STATUS_VALUES
DELEGATED_MARK = "代决（可覆盖）"
DECISIONS_SECTION = "Decisions Made"
ERRORS_SECTION = "Errors Encountered"
BACKLOG_SECTION = "Backlog"
CHAIN_SECTION = "业务链"
FEEDBACK_SECTION = backlog_doc.FEEDBACK_SECTION
TODO_LINE_RE = re.compile(r"^(\s*)-\s*\[(?:x|X| )\]\s+(.*)$")
CAPTAIN_PREFIX_RE = re.compile(r"^⏸\s*")
CAPTAIN_SUFFIX_RE = re.compile(r"\s*[（(]\s*待\s*Captain\s*[）)]\s*$")
TODO_STATES = ("todo", "done", "captain")
CHAIN_STATUS_MAP = {
    "[x]": "[x]", "x": "[x]", "done": "[x]", "完成": "[x]",
    "[ ]": "[ ]", "todo": "[ ]", "open": "[ ]", "未做": "[ ]",
    "⏸": "⏸", "captain": "⏸", "待 captain": "⏸", "待captain": "⏸",
}
ERROR_NONE_ROW = "| 无 | - |"
PENDING_RECORD = "待记录"

FEEDBACK_STATUSES = ("待复盘", "已批实施中", "已闭环", "已转出", "已归档")
FEEDBACK_TARGET_PATTERNS = (
    re.compile(r"^已改\s+\S+.*$"),
    re.compile(r"^已批\s*(?:→|->)\s*\S+.*$"),
    re.compile(r"^转_correct$"),
    re.compile(r"^已_inone\s+#\S+.*$"),
    re.compile(r"^归档[（(].+[）)]$"),
)
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PRIORITY_RE = re.compile(r"^P[0-3]$")
FB_ID_RE = re.compile(r"^FB-\d+$")
BACKLOG_PENDING_PREFIX_RE = re.compile(r"^\[待验\]\s*")
TARGET_FROZEN_PREFIX = "Bug 工单"


def _ops():
    return _ext._o()


def _fail(message: str):
    raise _ops().OpsError(message)


def _one_line(raw, field: str) -> str:
    text = "" if raw is None else str(raw)
    if "\n" in text or "\r" in text:
        _fail(f"--{field} 必须是单行文本（禁止换行）；下一步：压成一行后重试")
    text = text.strip()
    if not text:
        _fail(f"--{field} 不能为空；下一步：补全参数后重试（见 --help）")
    return text


def _cell(text: str) -> str:
    return text.replace("|", "／")


def _read_text(path: Path, what: str) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        _fail(f"{what} 不可读: {path}: {exc}；下一步：检查权限或路径后重试")


def _write_text(path: Path, text: str, what: str) -> None:
    try:
        crew_util.atomic_write_text(path, text)
    except OSError as exc:
        _fail(f"{what} 写入失败: {path}: {exc}；下一步：检查磁盘/权限后重试")


def _join_lines(lines: list[str], original: str) -> str:
    return "\n".join(lines) + ("\n" if original.endswith("\n") else "")


def _visible_indices(lines: list[str]) -> list[int]:
    """返回非 HTML 注释/非围栏代码块的行号（0-based）。"""
    visible: list[int] = []
    state = ""
    for idx, raw in enumerate(lines):
        stripped = raw.strip()
        if state == "comment":
            if "-->" in stripped:
                state = ""
            continue
        if state == "fence":
            if stripped.startswith("```"):
                state = ""
            continue
        if stripped.startswith("<!--") and "-->" not in stripped:
            state = "comment"
            continue
        if stripped.startswith("```"):
            state = "fence"
            continue
        visible.append(idx)
    return visible


def _plan_path(root: Path, flow: str) -> Path:
    return _ext._plan_next_step_path(root, flow)


def _flow_file(root: Path, flow: str, names: tuple[str, ...], hint: str) -> Path:
    try:
        return _ext._resolve_flow_file(root, flow, names)
    except _ops().OpsError as exc:
        _fail(f"{exc}；下一步：{hint}")


def _h2_span(lines: list[str], title: str) -> tuple[int, int] | None:
    """精确匹配二级标题 `## <title>` 的行区间（跳过 HTML 注释/围栏）。"""
    target = title.strip().casefold()
    start = None
    for idx in _visible_indices(lines):
        match = _ext.HEADING_RE.match(lines[idx])
        if not match:
            continue
        level = len(match.group(1))
        if start is None:
            if level == 2 and match.group(2).strip().casefold() == target:
                start = idx
            continue
        if level <= 2:
            return start, idx
    return (start, len(lines)) if start is not None else None


def _section_or_fail(lines: list[str], title: str, hint: str) -> tuple[int, int]:
    span = _h2_span(lines, title)
    if span is None:
        _fail(f"plan 缺少 `## {title}` 节；下一步：{hint}")
    return span


def _table_rows(lines: list[str], span: tuple[int, int]) -> list[int]:
    start, end = span
    rows: list[int] = []
    in_comment = False
    in_fence = False
    for idx in range(start + 1, end):
        stripped = lines[idx].strip()
        if in_comment:
            if "-->" in stripped:
                in_comment = False
            continue
        if stripped.startswith("<!--") and "-->" not in stripped:
            in_comment = True
            continue
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if stripped.startswith("|") and stripped.endswith("|"):
            rows.append(idx)
    return rows


def _append_table_row(lines: list[str], span: tuple[int, int], row: str,
                      section: str) -> list[str]:
    rows = _table_rows(lines, span)
    if len(rows) < 2:
        _fail(f"`## {section}` 段内未找到表格；下一步：按 templates/plans/ 补表头/分隔行")
    last = rows[-1]
    return lines[:last + 1] + [row] + lines[last + 1:]


def _split_row(line: str) -> tuple[str, list[str], str]:
    match = re.match(r"^(?P<lead>\s*)\|(?P<body>.*)\|(?P<tail>\s*)$", line)
    if not match:
        _fail(f"表格行格式异常: {line.strip()[:80]}；下一步：检查该行格式")
    cells = re.split(r"(?<!\\)\|", match.group("body"))
    return match.group("lead"), cells, match.group("tail")


def _join_row(lead: str, cells: list[str], tail: str) -> str:
    return f"{lead}|{'|'.join(cells)}|{tail}"


def _cell_text(raw: str) -> str:
    return raw.strip().replace("\\|", "|")


def _set_cell(line: str, index: int, value: str) -> str:
    lead, cells, tail = _split_row(line)
    if index < 0 or index >= len(cells):
        _fail(f"表格行缺列（索引 {index}）: {line.strip()[:80]}")
    cells[index] = f" {value} "
    return _join_row(lead, cells, tail)


def _update_file(path: Path, original: str, lines: list[str], what: str) -> None:
    _write_text(path, _join_lines(lines, original), what)


# —— 1. Phase Status ——


def _phase_spans(lines: list[str]) -> list[tuple[str, str, int, int]]:
    spans: list[tuple[str, str, int, int]] = []
    idx = 0
    while idx < len(lines):
        match = plan_doc.PHASE_RE.match(lines[idx].strip())
        if not match:
            idx += 1
            continue
        end = len(lines)
        for nxt in range(idx + 1, len(lines)):
            if plan_doc.PHASE_RE.match(lines[nxt].strip()):
                end = nxt
                break
            head = _ext.HEADING_RE.match(lines[nxt].strip())
            if head and len(head.group(1)) <= 2:
                end = nxt
                break
        num_match = re.match(r"^###\s+[Pp]hase\s+(\d+)", lines[idx].strip())
        number = num_match.group(1) if num_match else ""
        spans.append((match.group(1).strip(), number, idx, end))
        idx = end if end > idx else idx + 1
    return spans


def _select_phase(lines: list[str], selector: str):
    low = selector.strip().casefold()
    if not low:
        _fail("--phase 不能为空；下一步：给 Phase 序号（如 1）或名称")
    matches = []
    for name, number, start, end in _phase_spans(lines):
        keys = {name.casefold()}
        if number:
            keys.update({number, f"phase {number}".casefold()})
        if low in keys:
            matches.append((name, start, end))
    if not matches:
        _fail(f"未找到 Phase: {selector}；下一步："
              "`crew ops plan show --flow <流>` 核对 Phase 名称")
    if len(matches) > 1:
        _fail(f"Phase 选择器匹配到 {len(matches)} 个（{selector}）；"
              "下一步：用完整 Phase 名称或序号")
    return matches[0]


def _status_lines(lines: list[str], start: int, end: int) -> list[int]:
    out: list[int] = []
    in_comment = False
    for idx in range(start + 1, end):
        stripped = lines[idx].strip()
        if in_comment:
            if "-->" in stripped:
                in_comment = False
            continue
        if stripped.startswith("<!--") and "-->" not in stripped:
            in_comment = True
            continue
        if plan_doc.STATUS_MARK_RE.search(lines[idx]):
            out.append(idx)
    return out


def cmd_plan_phase_status(args, root: Path) -> int:
    flow = str(getattr(args, "flow", "") or "")
    selector = _one_line(getattr(args, "phase", None), "phase")
    status = _one_line(getattr(args, "status", None), "status")
    if status not in STATUS_VALUES:
        _fail(f"--status 非法: {status}；可选: {'|'.join(STATUS_VALUES)}")
    path = _plan_path(root, flow)
    original = _read_text(path, "plan")
    lines = original.splitlines()
    name, start, end = _select_phase(lines, selector)
    rows = _status_lines(lines, start, end)
    if len(rows) != 1:
        _fail(
            f"Phase「{name}」应有恰好 1 行 **Status:**，实际 {len(rows)} 行；"
            "下一步：先修正该 Phase 结构后重试")
    idx = rows[0]
    lines[idx] = re.sub(
        r"(\*\*Status:\s*\*\*)\s*.*$", rf"\1 {status}", lines[idx])
    _update_file(path, original, lines, "plan phase-status")
    sys.stdout.write(f"plan phase-status: {path}\n{name}: {status}\n")
    return 0


# —— 2. Decisions Made ——


def cmd_plan_decision(args, root: Path) -> int:
    flow = str(getattr(args, "flow", "") or "")
    decision = _cell(_one_line(getattr(args, "decision", None), "decision"))
    rationale = _cell(_one_line(getattr(args, "rationale", None), "rationale"))
    if getattr(args, "delegated", False) and DELEGATED_MARK not in decision:
        decision = f"{decision}（{DELEGATED_MARK}）"
    path = _plan_path(root, flow)
    original = _read_text(path, "plan")
    lines = original.splitlines()
    span = _section_or_fail(
        lines, DECISIONS_SECTION,
        "按 templates/plans/ 补 `## Decisions Made` 表（| Decision | Rationale |）")
    row = f"| {decision} | {rationale} |"
    new_lines = _append_table_row(lines, span, row, DECISIONS_SECTION)
    _update_file(path, original, new_lines, "plan decision")
    sys.stdout.write(f"plan decision: {path}\n{row}\n")
    return 0


# —— 3. Errors Encountered ——


def _is_placeholder_row(cells: list[str]) -> bool:
    return all(
        not cell or cell in {"-", "无"} or PENDING_RECORD in cell
        for cell in cells)


def _apply_error_none(lines: list[str], span: tuple[int, int]) -> list[str]:
    rows = _table_rows(lines, span)
    if len(rows) < 2:
        _fail("`## Errors Encountered` 段内未找到表格；下一步：按 templates/plans/ 补表")
    data_rows = rows[2:]
    for idx in data_rows:
        _, raw_cells, _ = _split_row(lines[idx])
        cells = [_cell_text(cell) for cell in raw_cells]
        if not _is_placeholder_row(cells):
            _fail(
                "已有错误记录，--none 仅用于空表；下一步：用 "
                "--error/--resolution 追加记录")
    removed = set(data_rows)
    insert_at = rows[1] + 1
    head = lines[:insert_at]
    tail = [line for idx, line in enumerate(lines)
            if idx >= insert_at and idx not in removed]
    return head + [ERROR_NONE_ROW] + tail


def cmd_plan_error(args, root: Path) -> int:
    flow = str(getattr(args, "flow", "") or "")
    is_none = bool(getattr(args, "none", False))
    raw_error = getattr(args, "error", None)
    raw_resolution = getattr(args, "resolution", None)
    if is_none and (raw_error is not None or raw_resolution is not None):
        _fail("--none 不能与 --error/--resolution 同用；下一步：二选一")
    row = None
    if not is_none:
        if raw_error is None or raw_resolution is None:
            _fail("需要同时给 --error 与 --resolution，或用 --none 写空表「无」")
        error = _one_line(raw_error, "error")
        resolution = _one_line(raw_resolution, "resolution")
        if PENDING_RECORD in error or PENDING_RECORD in resolution:
            _fail("不允许留「待记录」；下一步：填写真实 Error/Resolution 后重试")
        row = f"| {_cell(error)} | {_cell(resolution)} |"
    path = _plan_path(root, flow)
    original = _read_text(path, "plan")
    lines = original.splitlines()
    span = _section_or_fail(
        lines, ERRORS_SECTION,
        "按 templates/plans/ 补 `## Errors Encountered` 表（| Error | Resolution |）")
    if is_none:
        new_lines = _apply_error_none(lines, span)
    else:
        new_lines = _append_table_row(lines, span, row, ERRORS_SECTION)
    _update_file(path, original, new_lines, "plan error")
    sys.stdout.write(f"plan error: {path}\n{row or ERROR_NONE_ROW}\n")
    return 0


# —— 4. Backlog [待验] 登记/勾销 ——


def _prefix(root: Path) -> str:
    cfg = _ops()._load_cfg(root)
    backlog = cfg.get("backlog") if isinstance(cfg.get("backlog"), dict) else {}
    return str(backlog.get("agentPrefix") or "T")


def _next_backlog_id(ids: set[str], prefix: str) -> str:
    numbers = []
    pattern = re.compile(rf"^{re.escape(prefix)}(\d+)$")
    for ident in ids:
        match = pattern.match(ident)
        if match:
            numbers.append(int(match.group(1)))
    return f"{prefix}{max(numbers, default=0) + 1}"


def _backlog_span(lines: list[str]) -> tuple[int, int]:
    return _section_or_fail(
        lines, BACKLOG_SECTION,
        "portfolio plan 需有 `## Backlog` 表（| # | 目标 | P | 依赖 | 阻塞 |）")


def _backlog_header_ok(lines: list[str], span: tuple[int, int]) -> None:
    rows = _table_rows(lines, span)
    if len(rows) < 2:
        _fail("`## Backlog` 段内未找到表格；下一步：按 templates/plans/portfolio-task_plan.md 补表")
    _, raw_cells, _ = _split_row(lines[rows[0]])
    if len(raw_cells) != 5:
        _fail(
            f"`## Backlog` 表列数应为 5（| # | 目标 | P | 依赖 | 阻塞 |），"
            f"实际 {len(raw_cells)}；下一步：先修正表头")
    return rows


def _existing_ids(root: Path, plan_path: Path, text: str, prefix: str) -> set[str]:
    doc = backlog_doc.parse_backlog_text(text, prefix=prefix)
    ids = {item.id for item in doc.items}
    feedback = plan_path.parent / "feedback.md"
    if feedback.is_file():
        try:
            rows = backlog_doc.parse_feedback_text(
                feedback.read_text(encoding="utf-8"))
        except OSError:
            rows = []
        ids.update(row.id for row in rows)
    return ids


def _normalize_pending_target(raw: str, source: str) -> str:
    target = _cell(raw).strip()
    body = BACKLOG_PENDING_PREFIX_RE.sub("", target).strip()
    if not body:
        _fail("--target 去掉 [待验] 后为空；下一步：填写待验目标")
    source_cell = _cell(source)
    return f"[待验] {body}（来源：{source_cell}）"


def cmd_backlog_defer(args, root: Path) -> int:
    flow = str(getattr(args, "flow", "") or "")
    target = _one_line(getattr(args, "target", None), "target")
    source = _one_line(getattr(args, "source", None), "source")
    priority = _one_line(getattr(args, "priority", None) or "P2", "priority")
    if not PRIORITY_RE.match(priority):
        _fail(f"--priority 须为 P0–P3，实际：{priority}")
    depends = _cell(_one_line(getattr(args, "depends", None) or "-", "depends"))
    path = _plan_path(root, flow)
    original = _read_text(path, "plan")
    lines = original.splitlines()
    span = _backlog_span(lines)
    _backlog_header_ok(lines, span)
    prefix = _prefix(root)
    existing = _existing_ids(root, path, original, prefix)
    ident = str(getattr(args, "id", "") or "").strip()
    if ident:
        if not re.match(rf"^{re.escape(prefix)}\d+$", ident):
            _fail(f"--id 须形如 {prefix}123，实际：{ident}")
        if ident in existing:
            _fail(f"ID 重复：{ident}；下一步：换一个未占用 ID 或省略 --id 自动取下一个")
    else:
        ident = _next_backlog_id(existing, prefix)
    target_cell = _normalize_pending_target(target, source)
    row = f"| {ident} | {target_cell} | {priority} | {depends} | - |"
    new_lines = _append_table_row(lines, span, row, BACKLOG_SECTION)
    _update_file(path, original, new_lines, "backlog defer")
    sys.stdout.write(f"backlog defer: {path}\n{row}\n")
    return 0


def _find_backlog_row(lines: list[str], span: tuple[int, int], ident: str):
    rows = _table_rows(lines, span)
    matches = []
    for idx in rows[2:]:
        _, raw_cells, _ = _split_row(lines[idx])
        if raw_cells and _cell_text(raw_cells[0]) == ident:
            matches.append((idx, raw_cells))
    if not matches:
        _fail(
            f"未找到 Backlog 行: {ident}；下一步："
            "`crew ops plan show --flow <流> --section Backlog --full` 核对 ID")
    if len(matches) > 1:
        _fail(f"Backlog 中 {ident} 出现 {len(matches)} 次；下一步：先去重")
    return matches[0]


def cmd_backlog_accept(args, root: Path) -> int:
    flow = str(getattr(args, "flow", "") or "")
    ident = _one_line(getattr(args, "id", None), "id")
    day = str(getattr(args, "date", "") or "").strip() or date.today().isoformat()
    if not DATE_RE.match(day):
        _fail(f"--date 须为 YYYY-MM-DD，实际：{day}")
    try:
        date.fromisoformat(day)
    except ValueError:
        _fail(f"--date 非法日期：{day}")
    path = _plan_path(root, flow)
    original = _read_text(path, "plan")
    lines = original.splitlines()
    span = _backlog_span(lines)
    _backlog_header_ok(lines, span)
    idx, raw_cells = _find_backlog_row(lines, span, ident)
    if len(raw_cells) != 5:
        _fail(f"Backlog 行 {ident} 列数异常（应为 5 列）")
    target_cell = _cell_text(raw_cells[1])
    if "[待验]" not in target_cell:
        _fail(f"Backlog 行 {ident} 不是 [待验] 项；下一步：核对目标列是否以 [待验] 开头")
    status_cell = _cell_text(raw_cells[-1])
    if "已验收" in status_cell:
        _fail(f"Backlog 行 {ident} 已勾销（{status_cell}）；禁止重复验收")
    lines[idx] = _set_cell(lines[idx], len(raw_cells) - 1, f"已验收（{day}）")
    _update_file(path, original, lines, "backlog accept")
    sys.stdout.write(f"backlog accept: {path}\n{ident}: 已验收（{day}）\n")
    return 0


def cmd_backlog(args, root: Path) -> int:
    action = getattr(args, "action", None)
    if action == "defer":
        return cmd_backlog_defer(args, root)
    return cmd_backlog_accept(args, root)


# —— 5. feedback 状态/去向流转 ——


def _feedback_path(root: Path, flow: str) -> Path:
    return _flow_file(
        root, flow, ("feedback.md",),
        "确认 --flow（通常 portfolio）且有 feedback.md（原 .planning/portfolio/feedback.md）")


def _validate_feedback_target(value: str) -> str:
    text = _one_line(value, "target")
    if not any(pattern.match(text) for pattern in FEEDBACK_TARGET_PATTERNS):
        _fail(
            "去向非法；可选五值：已改 <文件:条目> / 已批 → <工单/流> / "
            "转_correct / 已_inone #<id> / 归档（原因）")
    return _cell(text)


def _validate_feedback_status(value: str) -> str:
    text = _one_line(value, "status")
    if text not in FEEDBACK_STATUSES:
        _fail(
            f"状态非法: {text}；可选: {' / '.join(FEEDBACK_STATUSES)}")
    return text


def _find_feedback_row(lines: list[str], ident: str):
    matches = []
    section = ""
    for idx in _visible_indices(lines):
        stripped = lines[idx].strip()
        if stripped.startswith("## "):
            section = stripped[3:].strip()
            continue
        if section.startswith(TARGET_FROZEN_PREFIX):
            continue
        if not (stripped.startswith("|") and stripped.endswith("|")):
            continue
        _, raw_cells, _ = _split_row(lines[idx])
        if raw_cells and _cell_text(raw_cells[0]) == ident:
            matches.append((idx, raw_cells))
    if not matches:
        _fail(
            f"未找到 feedback 行: {ident}；下一步：核对 ID 或查看 portfolio/feedback.md")
    if len(matches) > 1:
        _fail(f"feedback 中 {ident} 出现 {len(matches)} 次；下一步：先去重")
    idx, raw_cells = matches[0]
    if len(raw_cells) < 9:
        _fail(f"feedback 行 {ident} 列数不足 9 列；下一步：检查表格结构")
    return idx, raw_cells


def cmd_feedback_update(args, root: Path) -> int:
    flow = str(getattr(args, "flow", "") or "")
    ident = _one_line(getattr(args, "id", None), "id")
    if not FB_ID_RE.match(ident):
        _fail(f"--id 须形如 FB-001，实际：{ident}")
    raw_status = getattr(args, "status", None)
    raw_target = getattr(args, "target", None)
    if raw_status is None and raw_target is None:
        _fail("至少给 --status 或 --target 之一；下一步：见 --help")
    status = _validate_feedback_status(raw_status) if raw_status is not None else None
    target = _validate_feedback_target(raw_target) if raw_target is not None else None
    path = _feedback_path(root, flow)
    original = _read_text(path, "feedback.md")
    lines = original.splitlines()
    idx, raw_cells = _find_feedback_row(lines, ident)
    current_status = _cell_text(raw_cells[7])
    current_target = _cell_text(raw_cells[8])
    new_status = status if status is not None else current_status
    new_target = target if target is not None else current_target
    if new_status in ("已闭环", "已归档") and not any(
            pattern.match(new_target) for pattern in FEEDBACK_TARGET_PATTERNS):
        _fail(
            f"状态「{new_status}」需要有效去向；下一步：用 --target 给五值之一"
            "（已改 <文件:条目> / 已批 → <工单/流> / 转_correct / "
            "已_inone #<id> / 归档（原因））")
    line = lines[idx]
    if new_status != current_status:
        line = _set_cell(line, 7, new_status)
    if new_target != current_target:
        line = _set_cell(line, 8, new_target)
    lines[idx] = line
    _update_file(path, original, lines, "feedback update")
    sys.stdout.write(
        f"feedback update: {path}\n{ident}: status={new_status} 去向={new_target}\n")
    return 0


def cmd_feedback(args, root: Path) -> int:
    return cmd_feedback_update(args, root)


# —— 6. 业务链节点 / todo / 待 Captain 标记 ——


def _chain_span(lines: list[str]) -> tuple[int, int]:
    return _section_or_fail(
        lines, CHAIN_SECTION,
        "按 templates/plans/ 补 `## 业务链` 节（| 节点 | 状态 | 说明 |）")


def _normalize_chain_status(raw) -> str:
    text = _one_line(raw, "status")
    key = text.casefold()
    mapped = CHAIN_STATUS_MAP.get(text) or CHAIN_STATUS_MAP.get(key)
    if mapped is None:
        _fail(
            f"--status 非法: {text}；可选: [x]（完成）/ [ ]（未做）/ ⏸（待 Captain）"
            "，或 done/todo/captain")
    return mapped


def _chain_rows(lines: list[str], span: tuple[int, int]) -> list[int]:
    rows = _table_rows(lines, span)
    if len(rows) < 2:
        _fail("`## 业务链` 段内未找到表格；下一步：按模板补节点表")
    _, header, _ = _split_row(lines[rows[0]])
    names = [_cell_text(cell) for cell in header]
    if len(header) < 3 or "节点" not in names or "状态" not in names:
        _fail("`## 业务链` 表头应为 `| 节点 | 状态 | 说明 |`；下一步：先修正表头")
    return rows


def cmd_plan_chain_status(args, root: Path) -> int:
    flow = str(getattr(args, "flow", "") or "")
    node = _one_line(getattr(args, "node", None), "node")
    status = _normalize_chain_status(getattr(args, "status", None))
    path = _plan_path(root, flow)
    original = _read_text(path, "plan")
    lines = original.splitlines()
    span = _chain_span(lines)
    rows = _chain_rows(lines, span)
    matches = []
    for idx in rows[2:]:
        _, raw_cells, _ = _split_row(lines[idx])
        if raw_cells and _cell_text(raw_cells[0]) == node:
            matches.append((idx, raw_cells))
    if not matches:
        _fail(
            f"未找到业务链节点: {node}；下一步："
            "`crew ops plan show --flow <流> --section 业务链 --full` 核对节点名")
    if len(matches) > 1:
        _fail(f"业务链节点「{node}」出现 {len(matches)} 次；下一步：先去重")
    idx, raw_cells = matches[0]
    if len(raw_cells) < 3:
        _fail(f"业务链节点「{node}」列数不足 3 列；下一步：检查表格结构")
    lines[idx] = _set_cell(lines[idx], 1, status)
    _update_file(path, original, lines, "plan chain-status")
    sys.stdout.write(f"plan chain-status: {path}\n{node}: {status}\n")
    return 0


def _todo_span(lines: list[str], span: tuple[int, int],
               node: str | None) -> tuple[int, int]:
    if not node:
        return span
    start, end = span
    target = node.strip().casefold()
    head_idx = None
    for idx in _visible_indices(lines):
        if idx <= start or idx >= end:
            continue
        match = re.match(r"^###\s+(.+?)\s+todo\s*$", lines[idx].strip(),
                         re.IGNORECASE)
        if not match:
            continue
        if match.group(1).strip().casefold() != target:
            continue
        head_idx = idx
        break
    if head_idx is None:
        _fail(
            f"未找到节点 todo 小节: {node}；下一步："
            "核对 `### <节点名> todo` 标题（`crew ops plan show --flow <流> "
            "--section 业务链 --full`）")
    stop = end
    for idx in range(head_idx + 1, end):
        head = _ext.HEADING_RE.match(lines[idx])
        if head and len(head.group(1)) <= 3:
            stop = idx
            break
    return head_idx + 1, stop


def _match_todos(lines: list[str], span: tuple[int, int],
                 needle: str) -> list[int]:
    matches = []
    low = needle.casefold()
    for idx in _visible_indices(lines):
        if idx < span[0] or idx >= span[1]:
            continue
        match = TODO_LINE_RE.match(lines[idx])
        if not match:
            continue
        body = match.group(2)
        if low in lines[idx].casefold() or low in body.casefold():
            matches.append(idx)
    if not matches:
        _fail(
            f"未找到匹配 todo 项: {needle}；下一步："
            "`crew ops plan show --flow <流> --section 业务链 --full` 核对文本")
    if len(matches) > 1:
        _fail(f"todo 匹配到 {len(matches)} 条（{needle}），请用更精确的整条文本")
    return matches


def _normalize_todo_state(raw) -> str:
    text = _one_line(raw, "state").casefold()
    aliases = {"todo": "todo", "open": "todo", "未做": "todo",
               "done": "done", "complete": "done", "完成": "done",
               "captain": "captain", "待 captain": "captain",
               "待captain": "captain"}
    state = aliases.get(text)
    if state is None:
        _fail(f"--state 非法: {text}；可选: todo|done|captain")
    return state


def _render_todo_line(line: str, state: str) -> str:
    match = TODO_LINE_RE.match(line)
    if not match:
        _fail(f"todo 行格式异常: {line.strip()[:80]}")
    lead, body = match.group(1), match.group(2).strip()
    base = CAPTAIN_SUFFIX_RE.sub("", CAPTAIN_PREFIX_RE.sub("", body)).strip()
    if not base:
        _fail(f"todo 项正文为空: {line.strip()[:80]}")
    if state == "done":
        return f"{lead}- [x] {base}"
    if state == "todo":
        return f"{lead}- [ ] {base}"
    return f"{lead}- [ ] ⏸ {base}（待 Captain）"


def cmd_plan_todo(args, root: Path) -> int:
    flow = str(getattr(args, "flow", "") or "")
    node = getattr(args, "node", None)
    node = _one_line(node, "node") if node is not None else None
    item = _one_line(getattr(args, "item", None), "item")
    state = _normalize_todo_state(getattr(args, "state", None))
    path = _plan_path(root, flow)
    original = _read_text(path, "plan")
    lines = original.splitlines()
    base_span = _chain_span(lines)
    span = _todo_span(lines, base_span, node)
    idx = _match_todos(lines, span, item)[0]
    lines[idx] = _render_todo_line(lines[idx], state)
    _update_file(path, original, lines, "plan todo")
    sys.stdout.write(f"plan todo: {path}\n{lines[idx].strip()}\n")
    return 0


ETA_ARG_RE = re.compile(r"^(\d{2})-(\d{2})(?:\s+(\d{1,2}):(\d{2}))?$")


def _valid_eta_arg(raw) -> str:
    text = _one_line(raw, "eta")
    match = ETA_ARG_RE.match(text)
    if not match:
        _fail("--eta 格式应为 MM-DD 或 MM-DD HH:MM（例 12-30 / 12-30 18:00）；下一步：修正后重试")
    month, day = int(match.group(1)), int(match.group(2))
    try:
        date(2024, month, day)
    except ValueError:
        _fail(f"--eta 日期非法: {text}；下一步：按 MM-DD 填写有效日期")
    if match.group(3) is not None:
        hour, minute = int(match.group(3)), int(match.group(4))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            _fail(f"--eta 时刻非法: {text}；下一步：HH:MM 范围 00:00–23:59")
        return f"{month:02d}-{day:02d} {hour:02d}:{minute:02d}"
    return f"{month:02d}-{day:02d}"


def _apply_eta_to_phase(lines: list[str], start: int, end: int,
                        eta: str) -> tuple[int, str]:
    """更新 Phase 内 `- 在途:` 的预计结束（无该行则插到 Status 前）；返回 (end, 原值)。"""
    ongoing_idx = None
    for idx in range(start + 1, end):
        if plan_doc.STRUCT_ONGOING_RE.match(lines[idx].strip()):
            ongoing_idx = idx
            break
    old_eta = ""
    if ongoing_idx is not None:
        line = lines[ongoing_idx]
        match = plan_doc.ETA_FULL_RE.search(line)
        if match:
            old_eta = match.group(1).strip()
            line = line[:match.start()] + f"预计结束 {eta}" + line[match.end():]
        else:
            line = line.rstrip() + f"，预计结束 {eta}"
        lines[ongoing_idx] = line
        return end, old_eta
    status_idx = next((idx for idx in range(start + 1, end)
                       if plan_doc.STATUS_MARK_RE.search(lines[idx])), None)
    if status_idx is not None:
        indent = lines[status_idx][:len(lines[status_idx]) - len(lines[status_idx].lstrip())]
        insert_at = status_idx
    else:
        insert_at = end
        while insert_at > start + 1 and not lines[insert_at - 1].strip():
            insert_at -= 1
        indent = ""
    lines.insert(insert_at, f"{indent}- 在途: 预计结束 {eta}")
    return end + 1, old_eta


def _next_extension_no(lines: list[str], phase_name: str) -> int:
    pattern = re.compile(rf"延期记录【{re.escape(phase_name)}】#(\d+)")
    numbers = [int(match.group(1)) for line in lines
               if (match := pattern.search(line))]
    return max(numbers, default=0) + 1


def _refresh_board(root: Path) -> str:
    """写后刷新派生看板；失败返回错误摘要（不吞、不阻断已完成写入）。"""
    import contextlib
    import io

    try:
        from ..plan import status as plan_status_cli
    except Exception as exc:  # noqa: BLE001
        return f"{type(exc).__name__}: {exc}"
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = int(plan_status_cli.main(["--root", str(root), "--write"]))
    except SystemExit as exc:
        rc = int(exc.code or 0)
    except Exception as exc:  # noqa: BLE001
        return f"{type(exc).__name__}: {exc}"
    if rc != 0:
        return (err.getvalue() or out.getvalue()).strip()[:200] or f"rc={rc}"
    return ""


def cmd_plan_extend(args, root: Path) -> int:
    flow = str(getattr(args, "flow", "") or "")
    selector = _one_line(getattr(args, "phase", None), "phase")
    eta = _valid_eta_arg(getattr(args, "eta", None))
    reason = _one_line(getattr(args, "reason", None) or "Captain 决策延期", "reason")
    path = _plan_path(root, flow)
    original = _read_text(path, "plan")
    lines = original.splitlines()
    name, start, end = _select_phase(lines, selector)
    end, old_eta = _apply_eta_to_phase(lines, start, end, eta)
    number = _next_extension_no(lines, name)
    decision = _cell(
        f"延期记录【{name}】#{number}：预计结束 {eta}（原 {old_eta or '无'}）")
    rationale = _cell(f"Captain 决策：{reason}")
    span = _section_or_fail(
        lines, DECISIONS_SECTION,
        "按 templates/plans/ 补 `## Decisions Made` 表（| Decision | Rationale |）")
    lines = _append_table_row(lines, span, f"| {decision} | {rationale} |",
                              DECISIONS_SECTION)
    _update_file(path, original, lines, "plan extend")
    board_error = _refresh_board(root)
    if board_error:
        print(f"warning: 看板刷新失败：{board_error}", file=sys.stderr)
    sys.stdout.write(
        f"plan extend: {path}\n{name}: 预计结束 {eta}"
        f"（第 {number} 次延期；原 {old_eta or '无'}）\n")
    return 0


def cmd_plan_write(args, root: Path) -> int:
    action = getattr(args, "action", None)
    handlers = {
        "phase-status": cmd_plan_phase_status,
        "decision": cmd_plan_decision,
        "error": cmd_plan_error,
        "chain-status": cmd_plan_chain_status,
        "todo": cmd_plan_todo,
        "extend": cmd_plan_extend,
    }
    handler = handlers.get(action)
    if handler is None:
        _fail(f"未知 plan 写命令: {action}")
    return handler(args, root)
