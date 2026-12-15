"""承诺视图派生（portfolio Backlog C 行 → 状态证据）。"""

from __future__ import annotations

import fnmatch
import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ..core.paths import CrewPathsError, crew_dir
from ..docmodel import plan_doc
from .const import PHASE_RE, PROGRESS_NAME, STATUS_RE
from .model import Plan, _normalize_section, _tables
from .progress import _progress_path, _read_head
from .receipts import _report_receipts

# —— 承诺视图（2.2.34 工单 08）：portfolio Backlog C 行作登记，状态由证据派生 ——
# 不建台账/状态库、不新增配置键（复用 backlog.captainPrefix/agentPrefix）；不自动改 C 行。
# 派生优先级：已验收（C 行标记完成 + 签认记录）→ 搁置（⏸/待 Captain）→ 已实现
# （done 回执且 evidence 非空）→ 在跑（活工位或相关 Phase in_progress）→ 已派
# （ticket 工单文件或 T 行引用）→ 待派（兜底）。兼容 3–5 列：首列 ID、第二列目标、
# 最后一列状态/阻塞；列数不足只告警不崩。
PROMISE_DONE_MARKS = ("已完成", "已验收", "✅")
PROMISE_PAUSED_MARKS = ("⏸", "待 Captain", "待 C", "留 Captain")
PROMISE_DONE_RE = re.compile(r"(?<![a-z])(?:complete|completed|done)(?![a-z])")
PROMISE_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})(?:[ T](\d{2}:\d{2}))?")
PROMISE_TS_FORMATS = ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S%z",
                      "%Y-%m-%d %H:%M:%S", "%Y-%m-%d")


@dataclass
class PromiseRow:
    ident: str
    target: str
    status: str
    cells: list[str]
    line: int


def _promise_id_re(ident: str) -> re.Pattern:
    """ID 精确匹配（防 C1 命中 C10/C1a）；中文/标点/空格边界均可。"""
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(ident)}(?![A-Za-z0-9])")


def _promise_dt(day: str, clock: str | None) -> datetime:
    fmt = "%Y-%m-%d %H:%M" if clock else "%Y-%m-%d"
    return datetime.strptime(f"{day} {clock}" if clock else day, fmt)


def _promise_parse_ts(value: str) -> datetime | None:
    """回执/注册表时间戳解析（容忍 Z/时区/空格）；统一折算为本地 naive，
    与 ticket mtime 的 `datetime.fromtimestamp` 同口径；失败返回 None 不崩。"""
    text = (value or "").strip()
    if not text:
        return None
    stamp: datetime | None = None
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        for fmt in PROMISE_TS_FORMATS:
            try:
                stamp = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
    if stamp is None:
        return None
    if stamp.tzinfo is not None:
        stamp = stamp.astimezone().replace(tzinfo=None)
    return stamp


def _promise_rows(portfolio: Plan, cap_prefix: str) -> tuple[list[PromiseRow], list[str]]:
    """解析 portfolio `## Backlog` 的 C 行（带行号供 lint）；列数 <3 只告警。

    3 列＝ID/目标/状态；4 列＝ID/目标/…/状态；5 列＝ID/目标/P/依赖/状态。
    最后一列恒为状态/阻塞，中间列不参与状态派生。
    """
    rows: list[PromiseRow] = []
    warnings: list[str] = []
    in_backlog, seen_header = False, False
    try:
        lines = portfolio.path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return rows, [f"portfolio plan 读取失败：{portfolio.rel}"]
    for line_no, raw in enumerate(lines, 1):
        text = raw.strip()
        if text.startswith("## "):
            in_backlog = _normalize_section(text[3:]) == "Backlog"
            seen_header = False
            continue
        if not in_backlog or not (text.startswith("|") and text.endswith("|")):
            continue
        cells = [c.strip() for c in text.strip("|").split("|")]
        if all(set(c) <= set("-: ") for c in cells):
            continue
        if not seen_header:
            seen_header = True
            continue
        if not cells or not cells[0].startswith(cap_prefix):
            continue
        ident = cells[0]
        if len(cells) < 2:
            warnings.append(
                f"C 行「{ident}」（第 {line_no} 行）只有 {len(cells)} 列，"
                "格式不符（应为 ID/目标/…/状态），已按空目标/空状态降级")
        elif len(cells) < 3:
            warnings.append(
                f"C 行「{ident}」（第 {line_no} 行）只有 2 列，"
                "格式不符（应为 3–5 列），状态按空处理")
        rows.append(PromiseRow(
            ident=ident,
            target=cells[1] if len(cells) >= 2 else "",
            status=cells[-1] if len(cells) >= 3 else "",
            cells=cells,
            line=line_no,
        ))
    return rows, warnings


def _promise_tickets(root: Path) -> list[dict]:
    """`.scratch/<topic>/issues/*.md` 工单文件（ID↔ticket 的「工单文件」来源）。"""
    tickets: list[dict] = []
    try:
        paths = sorted((root / ".scratch").glob("*/issues/*.md"))
    except OSError:
        return tickets
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8")
            stamp = datetime.fromtimestamp(path.stat().st_mtime)
        except (OSError, UnicodeDecodeError):
            continue
        tickets.append({
            "rel": path.relative_to(root).as_posix(),
            "topic": path.parent.parent.name,
            "text": text,
            "time": stamp,
        })
    return tickets


def _promise_registry(root: Path) -> list[dict]:
    """dispatch 注册表（现役工位）；缺失/损坏降级为空（在跑判定只看其他证据）。"""
    try:
        data = json.loads((crew_dir(root) / "dispatch-agents.json")
                          .read_text(encoding="utf-8"))
    except (CrewPathsError, OSError, ValueError):
        return []
    if isinstance(data, dict):
        entries = list(data.values())
    elif isinstance(data, list):
        entries = data
    else:
        return []
    return [entry for entry in entries if isinstance(entry, dict)]


def _promise_phase_blocks(plan: Plan) -> list[tuple[str, str, str]]:
    """(Phase 名, status, 正文) —— 供「相关 Phase in_progress」派生。"""
    blocks: list[tuple[str, str, str]] = []
    name, status, buf = None, "pending", []
    try:
        lines = plan.path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return blocks

    def flush() -> None:
        if name is not None:
            blocks.append((name, status, "\n".join(buf)))

    for raw in lines:
        head = PHASE_RE.match(raw)
        if head:
            flush()
            name, status, buf = head.group(1), "pending", []
            continue
        if raw.startswith("## "):
            flush()
            name, status, buf = None, "pending", []
            continue
        if name is None:
            continue
        match = STATUS_RE.search(raw)
        if match:
            status = match.group(1)
            continue
        buf.append(raw)
    flush()
    return blocks


def _promise_receipt_text(receipt: dict) -> str:
    parts = [str(receipt.get(key) or "")
             for key in ("task", "summary", "work_slot", "phase")]
    for key in ("evidence", "findings"):
        value = receipt.get(key)
        if isinstance(value, list):
            parts += [str(item) for item in value]
    return "\n".join(parts)


_promise_done = plan_doc.promise_row_done

_promise_paused = plan_doc.promise_row_paused

def _promise_signature(root: Path, cfg: dict, portfolio: Plan, ident: str,
                       receipts: list[dict]) -> str:
    """签认记录指针：回执 findings/summary、portfolio Decisions/最近完成、progress 头部。

    C 行自身含「签认」由调用方判；此处找行外记录，返回可读指针，找不到返回空串。
    """
    id_re = _promise_id_re(ident)
    for receipt in receipts:
        text = _promise_receipt_text(receipt)
        if id_re.search(text) and "签认" in text:
            return f"receipt:{receipt.get('receipt_id')}"
    for section in ("Decisions", "最近完成"):
        for line in portfolio.sections.get(section, []):
            if id_re.search(line) and "签认" in line:
                return f"plan:{section}"
    try:
        head = _read_head(_progress_path(root, cfg), 32768)
    except OSError:
        head = ""
    for line in head.splitlines():
        if id_re.search(line) and "签认" in line:
            return f"progress:{PROGRESS_NAME}"
    return ""


def _promise_last_update(times: list[tuple[datetime, str]]) -> tuple[datetime | None, str]:
    if not times:
        return None, ""
    stamp, pointer = max(times, key=lambda item: item[0])
    return stamp, pointer


def _promise_stamp(stamp: datetime | None) -> str:
    if stamp is None:
        return "—"
    if stamp.hour == 0 and stamp.minute == 0 and stamp.second == 0:
        return stamp.strftime("%Y-%m-%d")
    return stamp.strftime("%Y-%m-%d %H:%M")


def derive_promises(root: Path, cfg: dict, plans: list[Plan]) -> tuple[list[dict], list[str]]:
    """从 portfolio Backlog C 行派生承诺状态；返回 (条目, 格式告警)。

    条目字段：id / target / state / evidence / last_update / last_pointer / line。
    只读 .planning、`.scratch/*/issues/` 与 crew 运行时注册表（inbox/registry），不写文件。
    """
    pattern = cfg["portfolioMatch"]
    portfolio = next((p for p in plans if fnmatch.fnmatch(p.path.parent.name, pattern)), None)
    if portfolio is None:
        return [], ["未找到 portfolio plan，无法派生承诺视图"]
    cap_prefix = cfg["backlog"]["captainPrefix"]
    agt_prefix = cfg["backlog"]["agentPrefix"]
    rows, warnings = _promise_rows(portfolio, cap_prefix)
    if not rows:
        return [], warnings
    receipts = _report_receipts(root)
    tickets = _promise_tickets(root)
    registry = _promise_registry(root)
    portfolio_t_rows = [
        cells for cells in _tables(portfolio.sections.get("Backlog", []))
        if cells and cells[0].startswith(agt_prefix)
    ]
    phase_blocks = [(plan, _promise_phase_blocks(plan)) for plan in plans]
    items = [_promise_derive_item(root, cfg, portfolio, row, tickets,
                                  portfolio_t_rows, receipts, registry, phase_blocks)
             for row in rows]
    return items, warnings


def _promise_related(row: PromiseRow, tickets: list[dict],
                     portfolio_t_rows: list[list[str]],
                     receipts: list[dict]) -> tuple[re.Pattern, list[dict], list[list[str]], list[dict]]:  # noqa: E501
    id_re = _promise_id_re(row.ident)
    related_tickets = [ticket for ticket in tickets
                       if id_re.search(ticket["rel"]) or id_re.search(ticket["text"])]
    related_t_rows = [cells for cells in portfolio_t_rows
                      if any(id_re.search(c) for c in cells)]
    related_receipts = [receipt for receipt in receipts
                        if id_re.search(_promise_receipt_text(receipt))]
    return id_re, related_tickets, related_t_rows, related_receipts


def _promise_row_times(row: PromiseRow, related_tickets: list[dict],
                       related_receipts: list[dict]) -> list[tuple[datetime, str]]:
    times: list[tuple[datetime, str]] = []
    for cell_text in row.cells:
        match = PROMISE_DATE_RE.search(cell_text)
        if match:
            times.append((_promise_dt(match.group(1), match.group(2)),
                          f"row:{row.line}"))
            break
    times += [(ticket["time"], f"ticket:{ticket['rel']}")
              for ticket in related_tickets]
    for receipt in related_receipts:
        stamp = _promise_parse_ts(str(receipt.get("ts") or ""))
        if stamp is not None:
            times.append((stamp, f"receipt:{receipt.get('receipt_id')}"))
    return times


def _promise_slots(registry: list[dict], id_re: re.Pattern,
                   related_tickets: list[dict],
                   times: list[tuple[datetime, str]]) -> list[str]:
    slots: list[str] = []
    for entry in registry:
        name = str(entry.get("agent") or entry.get("name") or "")
        if not name:
            continue
        if id_re.search(name) or any(
                ticket["topic"] and ticket["topic"] in name
                for ticket in related_tickets):
            slots.append(name)
            stamp = _promise_parse_ts(str(entry.get("startedAt") or ""))
            if stamp is not None:
                times.append((stamp, f"workslot:{name}"))
    return slots


def _promise_active_phase(phase_blocks: list[tuple[Plan, list[tuple[str, str, str]]]],
                          id_re: re.Pattern,
                          times: list[tuple[datetime, str]]) -> str:
    active_phase = ""
    for plan, blocks in phase_blocks:
        for name, status, body in blocks:
            if status != "in_progress":
                continue
            if id_re.search(name) or id_re.search(body):
                active_phase = f"{plan.rel}#{name}"
                try:
                    times.append((datetime.fromtimestamp(plan.path.stat().st_mtime),
                                  f"phase:{active_phase}"))
                except OSError:
                    pass
                break
        if active_phase:
            break
    return active_phase


def _promise_state(root: Path, cfg: dict, portfolio: Plan, row: PromiseRow, ident: str,  # noqa: C901, PLR0913
                   related_receipts: list[dict], active_phase: str, slots: list[str],
                   related_tickets: list[dict], related_t_rows: list[list[str]]) -> tuple[str, str]:
    done = _promise_done(row.cells)
    state, evidence = "", ""
    if done and any("签认" in c for c in row.cells):
        state, evidence = "已验收", f"row:{row.line}"
    elif done:
        signature = _promise_signature(root, cfg, portfolio, ident, related_receipts)
        if signature:
            state, evidence = "已验收", signature
    if not state and _promise_paused(row.cells):
        state, evidence = "搁置", row.status or f"row:{row.line}"
    if not state:
        implemented = next(
            (receipt for receipt in related_receipts
             if str(receipt.get("status")) == "done" and receipt.get("evidence")),
            None)
        if implemented is not None:
            state, evidence = "已实现", f"receipt:{implemented.get('receipt_id')}"
    if not state and (active_phase or slots):
        state = "在跑"
        evidence = f"phase:{active_phase}" if active_phase else f"workslot:{slots[0]}"
    if not state and (related_tickets or related_t_rows or related_receipts):
        state = "已派"
        if related_tickets:
            evidence = f"ticket:{related_tickets[0]['rel']}"
        elif related_t_rows:
            evidence = f"row:{related_t_rows[0][0]}"
        else:
            evidence = f"receipt:{related_receipts[0].get('receipt_id')}"
    if not state:
        state, evidence = "待派", "-"
    return state, evidence


def _promise_derive_item(root: Path, cfg: dict, portfolio: Plan, row: PromiseRow,  # noqa: PLR0913
                         tickets: list[dict], portfolio_t_rows: list[list[str]],
                         receipts: list[dict], registry: list[dict],
                         phase_blocks: list[tuple[Plan, list[tuple[str, str, str]]]]) -> dict:
    ident = row.ident
    id_re, related_tickets, related_t_rows, related_receipts = _promise_related(
        row, tickets, portfolio_t_rows, receipts)
    times = _promise_row_times(row, related_tickets, related_receipts)
    slots = _promise_slots(registry, id_re, related_tickets, times)
    active_phase = _promise_active_phase(phase_blocks, id_re, times)
    state, evidence = _promise_state(root, cfg, portfolio, row, ident,
                                     related_receipts, active_phase, slots,
                                     related_tickets, related_t_rows)
    stamp, pointer = _promise_last_update(times)
    return {
        "id": ident,
        "target": row.target,
        "state": state,
        "evidence": evidence,
        "last_update": _promise_stamp(stamp),
        "last_pointer": pointer,
        "line": row.line,
    }
