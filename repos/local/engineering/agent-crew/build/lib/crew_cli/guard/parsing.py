"""plan/backlog 解析辅助与承诺漂移辅助（复用 docmodel）。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

from ..docmodel import backlog_doc, plan_doc
from .config import (
    _strip_comments,
    load_config,
)
from .constants import (
    PAUSE_MARKS,
    PHASE_RE,
    PROMISE_DATE_RE,
    RETRO_FILE_RE,
    RETRO_OPEN_STATUS,
    RETRO_SECTION,
    STATUS_RE,
    TODO_RE,
)
from .helpers import Todo


def _promise_cell_rows(lines: list[str], prefix: str) -> list[list[str]]:
    """Backlog 行中首列前缀命中的行（复用 _table_rows 的 header/分隔行跳过）。"""
    return [cells for cells in _table_rows(lines)
            if cells and cells[0].startswith(prefix) and len(cells) >= 2]

def _promise_stamp(value: str) -> float | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None

def _float_or_none(value: object) -> float | None:
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None

def _int_or_zero(value: object) -> int:
    try:
        return max(0, int(str(value)))
    except (TypeError, ValueError):
        return 0

def _promise_day_stamp(value: str) -> float | None:
    match = PROMISE_DATE_RE.search(value or "")
    if not match:
        return None
    text = match.group(1) + (f" {match.group(2)}" if match.group(2) else "")
    try:
        return datetime.strptime(
            text, "%Y-%m-%d %H:%M" if match.group(2) else "%Y-%m-%d"
        ).replace(tzinfo=UTC).timestamp()
    except ValueError:
        return None

def _promise_receipt_text(data: dict) -> str:
    parts = [str(data.get(key) or "")
             for key in ("task", "summary", "work_slot", "phase")]
    for key in ("evidence", "findings"):
        value = data.get(key)
        if isinstance(value, list):
            parts += [str(item) for item in value]
    return "\n".join(parts)

def _plan_phase_statuses(text: str) -> list[str]:
    """按 `### Phase` 分段取 Status；HTML 注释先剥离，非法值记 pending（plan_doc 统一）。"""
    phases, _warnings = plan_doc.parse_phases(_strip_comments(text.splitlines()))
    return [status for _, status in phases]

def _table_rows(lines: list[str]) -> list[list[str]]:
    return plan_doc.parse_tables(lines)

def _section_lines(path: Path, section: str) -> list[str]:
    lines, current = [], None
    for line in _strip_comments(path.read_text(encoding="utf-8").splitlines()):
        if line.startswith("## "):
            current = line[3:].strip()
            continue
        if current == section:
            lines.append(line)
    return lines

def _parse_plan_todos(path: Path, rel: str, pending: list[Todo], residual: list[Todo]) -> None:
    phases: list[dict] = []
    current: dict | None = None
    for line in _strip_comments(path.read_text(encoding="utf-8").splitlines()):
        if line.startswith("## "):
            current = None
            continue
        head = PHASE_RE.match(line)
        if head:
            current = {"name": head.group(1), "status": "pending", "todos": []}
            phases.append(current)
            continue
        if current is None:
            continue
        status = STATUS_RE.search(line)
        if status:
            current["status"] = status.group(1)
            continue
        todo = TODO_RE.match(line)
        if todo:
            text = todo.group(1).strip()
            if any(mark in text for mark in PAUSE_MARKS):
                continue
            current["todos"].append(text)
    for phase in phases:
        bucket = residual if phase["status"] == "complete" else pending
        for text in phase["todos"]:
            bucket.append(Todo(rel, phase["name"], text))

def _parse_backlog(root: Path, path: Path, rel: str, pending: list[Todo],  # noqa: PLR0913
                   paused: list[Todo],
                   note: Callable[[str], None] | None = None,
                   warn: Callable[[str], None] | None = None) -> None:
    """Backlog 行解析：状态判定唯一实现改由 `backlog_doc`（设计 v0.7 §7.1）。

    本函数只做桶映射，不重写状态规则（禁止 guard 另写一套）：
    - pending（仅 todo）→ 可派，触发既有叫醒通道；
    - 「⏸ 待外部：」paused(external/captain)——不计待办、不叫醒；
    - 「⏸ 排队：」paused(queued/scheduled)/doing——计入待办数据但不即时叫醒
      （文本带状态列全文：到期语义 YYYY-MM-DD 常在 ⏸ 后，_due_entries 依赖）；
    - 「⛔ 阻塞：」blocked；「❓ 待复核：」review——均不叫醒；
    - done/accepted/archived/archived(duplicate)/handed 全部排除。
    未知状态按 todo + 告警（backlog_doc 给出 warning，经 note 落 guard.log）。
    """
    config = load_config(root)
    prefix = config["backlog"]["agentPrefix"]
    doc = backlog_doc.parse_backlog(path, prefix=prefix)
    # T104：warn 供调方按「同状态只报一次」去重；未提供时保持旧口径逐轮记录。
    sink = warn if warn is not None else note
    if sink is not None:
        for warning in doc.warnings:
            sink(f"Backlog 状态告警：{warning}")
    for item in doc.items:
        bucket = item.bucket
        text = item.text
        if bucket == backlog_doc.BUCKET_PENDING:
            pending.append(Todo(rel, "Backlog", text))
        elif bucket == backlog_doc.BUCKET_EXTERNAL:
            paused.append(Todo(rel, "Backlog", f"⏸ 待外部：{text}"))
        elif bucket == backlog_doc.BUCKET_QUEUE:
            paused.append(Todo(rel, "Backlog", f"⏸ 排队：{text}（{item.status_cell}）"))
        elif bucket == backlog_doc.BUCKET_BLOCKED:
            paused.append(Todo(rel, "Backlog", f"⛔ 阻塞：{text}"))
        elif bucket == backlog_doc.BUCKET_REVIEW:
            paused.append(Todo(rel, "Backlog", f"❓ 待复核：{text}"))

def scan_todos(root: Path, *,
               note: Callable[[str], None] | None = None,
               warn: Callable[[str], None] | None = None
               ) -> tuple[list[Todo], list[Todo], list[Todo]]:
    planning = root / ".planning"
    pending: list[Todo] = []
    residual: list[Todo] = []
    paused: list[Todo] = []
    if not planning.is_dir():
        return pending, residual, paused
    config = load_config(root)
    portfolio = (root / config["portfolioDir"] / "task_plan.md").resolve()
    for path in sorted(planning.glob("*/task_plan.md")):
        rel = path.relative_to(root).as_posix()
        try:
            _parse_plan_todos(path, rel, pending, residual)
            if path.resolve() == portfolio:
                _parse_backlog(root, path, rel, pending, paused, note=note,
                               warn=warn)
        except (OSError, UnicodeDecodeError, ValueError):
            # S1：坏 plan（非 UTF-8/不可读）跳过，不拖垮整轮值守
            continue
    return pending, residual, paused

def parse_feedback_open(path: Path, log: Callable[[str], None] | None = None) -> int | None:
    """统计「流程反馈（复盘信箱）」表 `状态=待复盘` 行数；缺失或损坏返回 None（fail-safe）。"""
    def note(message: str) -> None:
        if log is not None:
            log(message)

    try:
        lines = _section_lines(path, RETRO_SECTION)
    except (OSError, ValueError) as exc:
        note(f"feedback.md 读取失败，跳过复盘提醒：{exc}")
        return None
    table = [line for line in lines if line.strip().startswith("|")]
    if not table:
        note("feedback.md 缺「流程反馈（复盘信箱）」表，跳过复盘提醒")
        return None
    header = [cell.strip() for cell in table[0].strip().strip("|").split("|")]
    if "状态" not in header:
        note("feedback.md 复盘信箱表头缺「状态」列，跳过复盘提醒")
        return None
    status_idx = header.index("状态")
    open_rows = 0
    for raw in table[1:]:
        cells = [cell.strip() for cell in raw.strip().strip("|").split("|")]
        if all(set(cell) <= set("-: ") for cell in cells):
            continue
        if len(cells) != len(header):
            note(f"feedback.md 复盘信箱行格式损坏，跳过复盘提醒：{raw.strip()[:80]}")
            return None
        if cells[status_idx] == RETRO_OPEN_STATUS:
            open_rows += 1
    return open_rows

def latest_retro_date(portfolio: Path) -> date | None:
    """扫描 `<portfolio>/retro-YYYYMMDD.md`，返回最大有效日期；无报告返回 None。"""
    latest: date | None = None
    try:
        names = [entry.name for entry in portfolio.iterdir()]
    except OSError:
        return None
    for name in names:
        match = RETRO_FILE_RE.match(name)
        if not match:
            continue
        try:
            value = datetime.strptime(match.group(1), "%Y%m%d").date()
        except ValueError:
            continue
        if latest is None or value > latest:
            latest = value
    return latest
