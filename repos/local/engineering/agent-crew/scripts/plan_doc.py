#!/usr/bin/env python3
"""plan 文档解析统一实现：Phase/Status、Markdown 表格、guard.handoff、承诺行、流前缀匹配。

只依赖 stdlib；供 plan-status / crew-guard / pane-audit / plan-archive / crew-reaper 共用。
口径：
- Phase 标题 `### Phase N: 名称`；Status 允许尾随说明（如 `complete（2026-11-28）`），
  值归一化为 pending / in_progress / complete；非法值保留原值并进入 warnings。
- 表格只取数据行（跳过分隔行与表头）。
- handoff 解析 `key=value` 行，缺 phase 视为无状态。
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

PHASE_RE = re.compile(r"^### Phase\s+\d+\s*[:：]\s*(.+?)\s*$")
# 首个词为状态，允许尾随说明/全角括号；忽略大小写与空格/下划线/连字符差异。
STATUS_RAW_RE = re.compile(r"\*\*Status:\*\*\s*([A-Za-z_ -]+)")
STATUS_RE = re.compile(r"\*\*Status:\*\*\s+(pending|in_progress|complete)")
STATUS_MARK_RE = re.compile(r"\*\*Status:\s*\*\*")
STRUCT_ONGOING_RE = re.compile(r"^-\s*在途:\s*(.*)$")
ETA_FIELD_RE = re.compile(r"预计结束\s*(\d{2}-\d{2})(?:\s+\d{1,2}:\d{2})?")
STATUS_VALUES = ("pending", "in_progress", "complete")
PROMISE_DONE_MARKS = ("已完成", "已验收", "✅")
PROMISE_PAUSED_MARKS = ("⏸", "待 Captain", "待 C", "留 Captain")
PROMISE_DONE_RE = re.compile(r"(?<![a-z])(?:complete|completed|done)(?![a-z])")


def normalize_status(raw: str) -> str:
    """状态归一化：in progress / in-progress / In_Progress → in_progress；其余小写。"""
    return re.sub(r"[\s-]+", "_", str(raw).strip().lower())


def parse_phases(lines: list[str]) -> tuple[list[tuple[str, str]], list[str]]:
    """解析所有 Phase 的 (名称, 状态) 与非法状态告警；缺 Status 视为 pending。"""
    phases: list[tuple[str, str]] = []
    warnings: list[str] = []
    current: str | None = None
    for line in lines:
        head = PHASE_RE.match(line)
        if head:
            current = head.group(1).strip()
            phases.append((current, "pending"))
            continue
        if current is None:
            continue
        if line.startswith("## "):
            current = None
            continue
        match = STATUS_RAW_RE.search(line)
        if not match:
            continue
        status = normalize_status(match.group(1))
        if status not in STATUS_VALUES:
            warnings.append(f"Phase「{current}」Status 非法：{match.group(1)!r}（按 pending 处理）")
            status = "pending"
        phases[-1] = (current, status)
    return phases, warnings


def parse_tables(lines: list[str]) -> list[list[str]]:
    """Markdown 表格数据行（跳过分隔行与每段第一行表头）。"""
    rows: list[list[str]] = []
    seen_header = False
    for line in lines:
        text = line.strip()
        if not (text.startswith("|") and text.endswith("|")):
            continue
        cells = [cell.strip() for cell in text.strip("|").split("|")]
        if all(set(cell) <= set("-: ") for cell in cells):
            continue
        if not seen_header:
            seen_header = True
            continue
        rows.append(cells)
    return rows


def parse_handoff_text(text: str) -> dict[str, str]:
    """`key=value` 行解析；缺 phase 返回 {}（与 crew-guard read_handoff_state 同口径）。"""
    fields: dict[str, str] = {}
    for line in text.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key:
            fields[key] = value.strip()
    return fields if fields.get("phase") else {}


def parse_handoff(path: Path) -> dict[str, str]:
    try:
        return parse_handoff_text(Path(path).read_text(encoding="utf-8"))
    except OSError:
        return {}


def promise_row_done(cells: list[str]) -> bool:
    """承诺行完成态：任一列含已完成/已验收/✅/[x]，或 complete/done 词。"""
    text = " ".join(cells)
    if any(mark in text for mark in PROMISE_DONE_MARKS):
        return True
    if any(re.search(r"\[[xX]\]", cell) for cell in cells):
        return True
    return bool(PROMISE_DONE_RE.search(text.lower()))


def promise_row_paused(cells: list[str]) -> bool:
    """承诺行暂停态：任一列含 ⏸/待 Captain/待 C/留 Captain。"""
    return any(mark in " ".join(cells) for mark in PROMISE_PAUSED_MARKS)


def promise_stamp(value: object) -> datetime | None:
    """解析回执/工单时间戳（ISO 或 `YYYY-MM-DD HH:MM`）；失败返回 None。"""
    text = str(value or "").strip().replace("Z", "+00:00")
    if not text:
        return None
    for fmt in (None, "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.fromisoformat(text) if fmt is None else datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def todo_body(text: str) -> str:
    """todo 行去掉 checkbox 前缀后的正文。"""
    return re.sub(r"^-\s*(?:\[(?:x|X| )\]\s*)?", "", text).strip()


def clip(text: str, limit: int) -> str:
    """压成单行并按字符截断（超限加 …）。"""
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def match_stream_prefix(task: str, rels: list[str]) -> str:
    """最长前缀流匹配：返回 rels 中作为 task 前缀的最长项（带 `/` 边界），无则空串。"""
    best = ""
    for rel in rels:
        stem = rel.split("/task_plan.md", 1)[0]
        if task == stem or task.startswith(stem + "/"):
            if len(stem) > len(best):
                best = stem
    return best
