#!/usr/bin/env python3
"""Backlog legacy 表共享解析 + 元数据块读写（唯一实现，设计 v0.7 §7.1/§10 W1）。

状态口径（guard 与后续闸门/accept 共用，禁止另写一套）：
- 状态列＝`## Backlog` 表末列；判定前去 Markdown 粗体 `**`。
- coarse 类别只看状态列首个标记/词（✅🗄↗🟡⏸❓⛔ 与终态词）；**括号/说明文字
  不改变类别**——T65 的 `🟡 …（survey 已完成）` 归 queued，不得判 done。
- paused 子类另按全状态列（含括号）外部条件词判定，external 优先于
  scheduled/queued；命中「待 Captain/待 C/留 Captain」且元数据
  `requiresCaptain=true` → paused(captain)。T160 r3：等 Captain/等拍板/待定/
  待审批/待决策/待确认/等批准 属 Captain 侧，不得落 scheduled；排队/定时由
  SCHEDULED_MARKS 明确命中（待排期/下批/进行中/定时/待窗口/评估中/攒批/排队
  + T161 口语变体 等排期/等窗口/等批），其余 ⏸ 沿用 scheduled（guard 到期排队
  依赖）；plan-status 待 Captain 展示用 `is_queued_or_scheduled`（外部/Captain
  措辞优先，未知 ⏸ 仍默认 Captain 侧可见）。
- agent 待办计数（T161/FB-103）复用 `classify_status` + `bucket_of`：只算
  pending/queued 桶，描述列 ⏸ 不参与；done/accepted 优先。未知 ⏸
  （paused(scheduled) 且 is_queued_or_scheduled=False，如「⏸ 视情况」）归待
  Captain 单侧，不计 agent 待办（评审 r2 P2）。
- `✅ 已并入` 固定 archived(duplicate)（并入他项，不独立验收）；
  `🗄`=archived、`↗`=handed、`🟡`/「进行中」=paused(queued)。
- 无首标记且无暂停/阻塞词 → todo + 告警（不静默）；整表不可读 →
  BacklogParseError，调用方按 unchecked 处理，不逐行猜。
- 元数据 `status=doing` 仅在调用方给出活工位佐证（live_ids）时判 doing。

元数据块（`task_plan.md` 内、`## Backlog` 表之后）：
`<!-- backlog-meta:begin -->` + ```json 单行 + `<!-- backlog-meta:end -->`。
读写走 flock + 备份 + 文件哈希 CAS + 原子写（crew_util 唯一实现）。

只依赖 stdlib；不引入第三方依赖。
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent))  # noqa: E402

import crew_util  # noqa: E402  # 原子写/flock/时间戳唯一实现
import plan_doc  # noqa: E402  # Markdown 表格解析唯一实现

# —— 状态枚举（canonical）——
TODO = "todo"
DOING = "doing"
PAUSED_QUEUED = "paused(queued)"
PAUSED_EXTERNAL = "paused(external)"
PAUSED_CAPTAIN = "paused(captain)"
PAUSED_SCHEDULED = "paused(scheduled)"
BLOCKED = "blocked"
REVIEW = "review"
DONE = "done"
ACCEPTED = "accepted"
ARCHIVED = "archived"
ARCHIVED_DUPLICATE = "archived(duplicate)"
HANDED = "handed"

PAUSED_STATUSES = (PAUSED_QUEUED, PAUSED_EXTERNAL, PAUSED_CAPTAIN,
                   PAUSED_SCHEDULED)
TERMINAL = frozenset((DONE, ACCEPTED, ARCHIVED, ARCHIVED_DUPLICATE, HANDED))
ALL_STATUSES = frozenset((TODO, DOING, BLOCKED, REVIEW, *PAUSED_STATUSES,
                          *TERMINAL))

# —— 桶（guard 叫醒口径；不是状态）——
BUCKET_PENDING = "pending"
BUCKET_QUEUE = "paused-queue"
BUCKET_EXTERNAL = "paused-external"
BUCKET_BLOCKED = "paused-blocked"
BUCKET_REVIEW = "review"
BUCKET_EXCLUDED = "excluded"


def bucket_of(status: str) -> str:
    """canonical 状态 → guard 桶（唯一实现；BacklogItem 与派生计数共用）。"""
    if status == TODO:
        return BUCKET_PENDING
    if status == BLOCKED:
        return BUCKET_BLOCKED
    if status == REVIEW:
        return BUCKET_REVIEW
    if status in TERMINAL:
        return BUCKET_EXCLUDED
    if status in (DOING, PAUSED_QUEUED, PAUSED_SCHEDULED):
        return BUCKET_QUEUE
    return BUCKET_EXTERNAL  # external / captain：不叫醒


META_BEGIN = "<!-- backlog-meta:begin -->"
META_END = "<!-- backlog-meta:end -->"

# 终态词（✅ 之后的子类，或状态列开头的裸词）
TERMINAL_WORDS = (
    ("已并入", ARCHIVED_DUPLICATE),
    ("已验收", ACCEPTED),
    ("已归档", ARCHIVED),
    ("已移交", HANDED),
    ("已完成", DONE),
)
# paused 子类外部条件词表（含括号内也命中；design §7.1）
EXTERNAL_MARKS = ("待 Captain", "待 C", "留 Captain", "待拍板", "待评审",
                  "待授权", "待外部", "待批")
# T160 r3：Captain 侧措辞（不得按排队吞掉；未单列的 ⏸ 也默认 Captain 侧）。
# T161：等批准/等批示/等批复 与口语排队词「等批」同前缀，Captain 侧优先。
CAPTAIN_HINTS = ("等 Captain", "等拍板", "待定", "待审批", "待决策", "待确认",
                 "等批准", "等批示", "等批复")
# 排队/定时词分组（T161：唯一来源；`_classify` 裸词识别与 is_queued_or_scheduled 共用）。
QUEUED_WORDS = ("进行中", "评估中", "攒批", "排队")
SCHEDULED_WORDS = ("待排期", "下批", "定时", "待窗口")
# 口语变体只参与「⏸ 是否排队」判别，不作无标记裸词识别（避免「等批准」误吞）。
SCHEDULED_COLLOQUIAL = ("等排期", "等窗口", "等批")
SCHEDULED_MARKS = QUEUED_WORDS + SCHEDULED_WORDS + SCHEDULED_COLLOQUIAL
CAPTAIN_MARKS = ("待 Captain", "待 C", "留 Captain")
# 首标记（按设计列出的全部标记；✅ 的子类由紧随文字决定）
# T104：🔁（返工/部分失效，紧跟「并入」时按 duplicate 归档）、❌/🔴（失败/阻塞）
# 是既有台账形态，纳入词表避免每轮报「未识别状态」。
MARKERS = ("✅", "🗄", "↗", "🟡", "⏸", "❓", "⛔", "🔁", "❌", "🔴")
MARKER_ORDER = {marker: index for index, marker in enumerate(MARKERS)}
PAREN_RE = re.compile(r"（[^）]*）|\([^)]*\)")
FENCE_RE = re.compile(r"^\s*```")


class BacklogParseError(ValueError):
    """整表不可读（缺 `## Backlog` 段/表）——调用方按 unchecked 处理。"""


class BacklogMetaError(ValueError):
    """元数据块损坏（缺 end/围栏/JSON 非法）——调用方按 unchecked 处理。"""


class BacklogCASError(RuntimeError):
    """文件哈希 CAS 冲突（写入前内容已变化）。"""


class BacklogLockError(RuntimeError):
    """文件锁超时。"""


@dataclass(frozen=True)
class BacklogItem:
    """单个 Backlog 行：状态枚举 + guard 桶 + 原文。"""

    id: str
    cells: tuple[str, ...]
    status: str
    status_cell: str
    warning: str | None = None

    @property
    def text(self) -> str:
        """guard 历史口径：前两列（ID + 目标）以空格拼接。"""
        return " ".join(self.cells[:2]).strip()

    @property
    def bucket(self) -> str:
        return bucket_of(self.status)

    @property
    def coarse(self) -> str:
        """GT30 A 层归并口径：terminal→excluded、paused 子类→paused。"""
        if self.status == TODO:
            return "pending"
        if self.status == BLOCKED:
            return "blocked"
        if self.status == REVIEW:
            return "review"
        if self.status in TERMINAL:
            return "excluded"
        return "paused"


@dataclass
class BacklogDoc:
    text: str
    items: list[BacklogItem] = field(default_factory=list)
    meta: dict = field(default_factory=dict)
    meta_error: str | None = None
    warnings: list[str] = field(default_factory=list)
    path: Path | None = None


def _strip_comments(lines: Iterable[str]) -> list[str]:
    """剥离 HTML 注释行（与 crew-guard/plan-status 同口径）。"""
    out: list[str] = []
    in_comment = False
    for raw in lines:
        line = raw.rstrip()
        if in_comment:
            if "-->" in line:
                in_comment = False
            continue
        if line.strip().startswith("<!--"):
            if "-->" not in line:
                in_comment = True
            continue
        out.append(line)
    return out


def _section_lines(lines: list[str], section: str) -> list[str]:
    out: list[str] = []
    current: str | None = None
    for line in lines:
        if line.startswith("## "):
            current = line[3:].strip()
            continue
        if current == section:
            out.append(line)
    return out


def section_lines(text: str, section: str) -> list[str]:
    """HTML 注释剥离后取 `## <section>` 段正文（含表头/分隔行）。"""
    return _section_lines(_strip_comments(text.splitlines()), section)


def _strip_parens(text: str) -> str:
    return PAREN_RE.sub("", text)


def _pause_subclass(cell: str, requires_captain: bool) -> str:
    """paused 子类：外部/Captain 侧优先于排队语义。

    T160 r3：等 Captain/等拍板/待定/待审批/待决策/待确认 等措辞不得落 queued/scheduled。
    T161：等批 是口语排队词，但等批准/等批示/等批复 由 CAPTAIN_HINTS 优先判外部。
    未命中任何词的 ⏸ 仍归 scheduled（guard 到期排队依赖该桶）；plan-status 的待 Captain
    展示口径由 is_queued_or_scheduled 判定（未知 ⏸ 默认 Captain 侧）。
    """
    if requires_captain and any(mark in cell for mark in CAPTAIN_MARKS):
        return PAUSED_CAPTAIN
    if (any(mark in cell for mark in EXTERNAL_MARKS)
            or any(mark in cell for mark in CAPTAIN_HINTS)):
        return PAUSED_EXTERNAL
    return PAUSED_SCHEDULED


def is_queued_or_scheduled(status_cell: str) -> bool:
    """状态列是否明确命中排队/定时词（T161：口语变体同义，外部/Captain 措辞优先）。

    plan-status 待 Captain 只排除这些，其余 ⏸ 默认入选。与 guard 的
    `_pause_subclass` 对齐：同一格同时含外部/Captain 措辞时按外部处理。
    """
    cell = status_cell.replace("**", "")
    if any(mark in cell for mark in EXTERNAL_MARKS + CAPTAIN_HINTS):
        return False
    return any(mark in cell for mark in SCHEDULED_MARKS)


def _classify(status_cell: str, *, requires_captain: bool
              ) -> tuple[str, str | None]:
    """状态列 → (canonical 状态, 告警)。首标记优先，括号不参与 coarse 判定。"""
    cell = status_cell.replace("**", "").strip()
    if not cell:
        return TODO, f"状态列为空（按 {TODO} 处理）"
    coarse = _strip_parens(cell)
    # (位置, 词, 状态)；✅/⏸ 先占位，命中后再细化子类
    marker_status = {"✅": "✅", "🗄": ARCHIVED, "↗": HANDED,
                     "🟡": PAUSED_QUEUED, "⏸": "⏸", "❓": REVIEW,
                     "⛔": BLOCKED, "🔁": "🔁", "❌": BLOCKED,
                     "🔴": BLOCKED}
    candidates: list[tuple[int, str, str]] = []
    for marker, status in marker_status.items():
        pos = coarse.find(marker)
        if pos >= 0:
            candidates.append((pos, marker, status))
    lowered = coarse.lower()
    for word, status in TERMINAL_WORDS:
        pos = coarse.find(word)
        if pos >= 0:
            candidates.append((pos, word, status))
    words = [(word, PAUSED_QUEUED) for word in QUEUED_WORDS]
    words += [(word, PAUSED_SCHEDULED) for word in SCHEDULED_WORDS]
    words += [("blocked", BLOCKED), ("review", REVIEW)]
    for word, status in words:
        pos = lowered.find(word.lower())
        if pos >= 0:
            candidates.append((pos, word, status))
    # 英文完成态保留旧 guard 同义口径（词边界，避免 incomplete/undone 误命中）；
    # 设计词表未列，但不保留会造成未登记的行为变化（旧行重新叫醒）。
    for word in ("complete", "completed", "done"):
        match = re.search(rf"(?<![a-z]){word}(?![a-z])", lowered)
        if match:
            candidates.append((match.start(), word, DONE))
    for mark in EXTERNAL_MARKS:
        pos = coarse.find(mark)
        if pos >= 0:
            candidates.append((pos, mark, PAUSED_EXTERNAL))
    if not candidates:
        return TODO, f"未识别状态 {status_cell.strip()!r}（按 {TODO} 处理）"
    pos, token, mapped = min(
        candidates, key=lambda item: (item[0], MARKER_ORDER.get(item[1], 99)))
    if token == "✅":
        after = coarse[pos + 1:].lstrip()
        for word, status in TERMINAL_WORDS:
            if after.startswith(word):
                return status, None
        return DONE, None
    if token == "🔁":
        # T104：返工/部分失效按排队处理；「并入」同 ✅ 子类归 duplicate 归档。
        after = _strip_parens(coarse[pos + 1:]).lstrip()
        if after.startswith("并入"):
            return ARCHIVED_DUPLICATE, None
        for word, status in TERMINAL_WORDS:
            if after.startswith(word):
                return status, None
        return PAUSED_QUEUED, None
    if token == "⏸":
        return _pause_subclass(cell, requires_captain), None
    if mapped == PAUSED_EXTERNAL:
        if requires_captain and any(mark in cell for mark in CAPTAIN_MARKS):
            return PAUSED_CAPTAIN, None
        return PAUSED_EXTERNAL, None
    return mapped, None


def classify_status(status_cell: str, *, requires_captain: bool = False) -> str:
    """状态列 → canonical 状态（公开包装；派生视图复用，禁止另写一套）。"""
    return _classify(status_cell, requires_captain=requires_captain)[0]


def _is_live(ident: str, live_ids) -> bool:
    if live_ids is None:
        return False
    if callable(live_ids):
        return bool(live_ids(ident))
    return ident in live_ids


def _meta_items(meta: dict) -> dict:
    items = (meta or {}).get("items")
    return items if isinstance(items, dict) else {}


def parse_meta_text(text: str) -> dict:
    """解析元数据块；无块返回 {}；损坏抛 BacklogMetaError（不猜）。"""
    lines = text.splitlines()
    begin = next((i for i, line in enumerate(lines)
                  if line.strip() == META_BEGIN), None)
    if begin is None:
        if any(META_END in line for line in lines):
            raise BacklogMetaError("元数据块缺 begin 标记")
        return {}
    end = next((i for i in range(begin + 1, len(lines))
                if lines[i].strip() == META_END), None)
    if end is None:
        raise BacklogMetaError("元数据块缺 end 标记")
    body = [line for line in lines[begin + 1:end]]
    fenced = [line for line in body if FENCE_RE.match(line)]
    if fenced:
        first = next(i for i, line in enumerate(body) if FENCE_RE.match(line))
        last = max(i for i, line in enumerate(body) if FENCE_RE.match(line))
        payload = "\n".join(body[first + 1:last])
    else:
        payload = "\n".join(body)
    try:
        data = json.loads(payload or "{}")
    except ValueError as exc:
        raise BacklogMetaError(f"元数据块 JSON 非法：{exc}") from exc
    if not isinstance(data, dict):
        raise BacklogMetaError("元数据块不是 JSON 对象")
    if not isinstance(_meta_items(data), dict):
        raise BacklogMetaError("元数据块 items 不是对象")
    return data


def render_meta(meta: dict) -> str:
    body = json.dumps(meta, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))
    return "\n".join((META_BEGIN, "```json", body, "```", META_END))


def read_meta(path: Path) -> dict:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise BacklogParseError(f"台账不可读：{exc}") from exc
    return parse_meta_text(text)


def parse_backlog_text(text: str, *, prefix: str = "T",
                       live_ids=None) -> BacklogDoc:
    """解析 legacy 表 + 元数据块；坏元数据只记 meta_error，不拖垮表解析。"""
    doc = BacklogDoc(text=text)
    try:
        doc.meta = parse_meta_text(text)
    except BacklogMetaError as exc:
        doc.meta = {}
        doc.meta_error = str(exc)
        doc.warnings.append(f"元数据块损坏：{exc}")
    rows = plan_doc.parse_tables(section_lines(text, "Backlog"))
    meta_items = _meta_items(doc.meta)
    for cells in rows:
        if len(cells) < 2:
            continue
        ident = cells[0]
        if not ident.startswith(prefix):
            continue
        item_meta = meta_items.get(ident)
        item_meta = item_meta if isinstance(item_meta, dict) else {}
        status_cell = cells[-1]
        requires_captain = item_meta.get("requiresCaptain") is True
        if str(item_meta.get("status", "")).strip() == DOING and _is_live(
                ident, live_ids):
            status, warning = DOING, None
        else:
            status, warning = _classify(
                status_cell, requires_captain=requires_captain)
        if warning:
            doc.warnings.append(f"{ident}：{warning}")
        doc.items.append(BacklogItem(
            id=ident, cells=tuple(cells), status=status,
            status_cell=status_cell, warning=warning))
    return doc


def parse_backlog(path: Path, *, prefix: str = "T",
                  live_ids=None) -> BacklogDoc:
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise BacklogParseError(f"台账不可读：{exc}") from exc
    doc = parse_backlog_text(text, prefix=prefix, live_ids=live_ids)
    doc.path = path
    return doc


FEEDBACK_SECTION = "流程反馈（复盘信箱）"
FEEDBACK_ID_RE = re.compile(r"^FB-\d+$")


@dataclass(frozen=True)
class FeedbackRow:
    """feedback 表一行：ID/场景/影响/建议/预判去向/上报者/日期/状态/去向。"""

    id: str
    cells: tuple[str, ...]
    date: str
    status: str
    target: str

    @property
    def age_days(self) -> int | None:
        try:
            return (date.today() - date.fromisoformat(self.date.strip())).days
        except ValueError:
            return None


def parse_feedback_text(text: str) -> list[FeedbackRow]:
    """解析全文档 `| FB-<n> |` 表行（不依赖所在 section）。

    真实台账曾把 FB-063..080 追加在 `## 历史叙事` 之后（section 外），按段解析
    会得到 0 行；这里只按首列 ID 过滤，布局移动/追加均兼容。
    """
    rows = plan_doc.parse_tables(_strip_comments(text.splitlines()))
    out: list[FeedbackRow] = []
    for cells in rows:
        if len(cells) < 8 or not FEEDBACK_ID_RE.match(cells[0]):
            continue
        out.append(FeedbackRow(
            id=cells[0], cells=tuple(cells), date=cells[6], status=cells[7],
            target=cells[8] if len(cells) > 8 else ""))
    return out


def stale_feedback(rows: Iterable[FeedbackRow], days: int = 7
                   ) -> list[FeedbackRow]:
    """长期未转项：状态仍「待复盘」、去向为空、日期早于 days 天。"""
    stale: list[FeedbackRow] = []
    for row in rows:
        if "待复盘" not in row.status:
            continue
        if row.target.strip() not in ("", "-", "—", "–"):
            continue
        age = row.age_days
        if age is not None and age >= days:
            stale.append(row)
    return stale


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _insert_after_backlog_table(lines: list[str], block: list[str]) -> list[str]:
    """把元数据块插到 `## Backlog` 表最后一行之后；无表抛 BacklogParseError。"""
    last_row = None
    in_backlog = False
    for index, line in enumerate(lines):
        if line.startswith("## "):
            in_backlog = line[3:].strip() == "Backlog"
            continue
        if in_backlog and line.strip().startswith("|"):
            last_row = index
    if last_row is None:
        raise BacklogParseError("`## Backlog` 表缺失，无法写入元数据块")
    return lines[:last_row + 1] + [""] + block + lines[last_row + 1:]


def _replace_block(lines: list[str], block: list[str]) -> list[str]:
    begin = next((i for i, line in enumerate(lines)
                  if line.strip() == META_BEGIN), None)
    if begin is None:
        return _insert_after_backlog_table(lines, block)
    end = next((i for i in range(begin + 1, len(lines))
                if lines[i].strip() == META_END), None)
    if end is None:
        raise BacklogMetaError("元数据块缺 end 标记")
    return lines[:begin] + block + lines[end + 1:]


def _merge_meta(meta: dict, patch: dict[str, dict]) -> dict:
    merged = {key: value for key, value in meta.items() if key != "items"}
    merged.setdefault("schemaVersion", 1)
    items = {ident: dict(data) for ident, data in _meta_items(meta).items()
             if isinstance(data, dict)}
    for ident, data in patch.items():
        current = items.setdefault(ident, {})
        if not isinstance(current, dict):
            current = items[ident] = {}
        current.update(data)
    merged["items"] = items
    return merged


def _acquire_lock(path: Path, timeout: float):
    deadline = time.monotonic() + max(timeout, 0.0)
    while True:
        try:
            handle = open(path, "a+", encoding="utf-8")
        except OSError as exc:
            raise BacklogLockError(f"锁文件不可用：{exc}") from exc
        try:
            crew_util.flock(handle, blocking=False)
            return handle
        except OSError:
            handle.close()
            if time.monotonic() >= deadline:
                raise BacklogLockError(f"锁超时：{path}")
            time.sleep(0.05)


def update_meta(path: Path, patch: dict[str, dict], *,
                expected_sha256: str | None = None,
                backup_dir: Path | None = None,
                lock_timeout: float = 5.0) -> str:
    """锁内读—校验—合并—备份—原子写；返回新内容 sha256。

    expected_sha256 不匹配抛 BacklogCASError（调用方重读一次或按 unchecked）；
    锁超时抛 BacklogLockError；坏元数据块抛 BacklogMetaError，均不写。
    """
    path = Path(path)
    handle = _acquire_lock(Path(str(path) + ".lock"), lock_timeout)
    try:
        try:
            with open(path, "rb") as source:
                original = source.read()
        except OSError as exc:
            raise BacklogParseError(f"台账不可读：{exc}") from exc
        current_sha = hashlib.sha256(original).hexdigest()
        if expected_sha256 is not None and expected_sha256 != current_sha:
            raise BacklogCASError(
                f"CAS 冲突：期望 {expected_sha256[:12]}… 实际 {current_sha[:12]}…")
        text = original.decode("utf-8")
        meta = parse_meta_text(text)
        merged = _merge_meta(meta, patch)
        block = render_meta(merged).splitlines()
        new_lines = _replace_block(text.splitlines(), block)
        new_text = "\n".join(new_lines).rstrip("\n") + "\n"
        target_backup = Path(backup_dir) if backup_dir is not None else (
            path.parent / ".backup")
        target_backup.mkdir(parents=True, exist_ok=True)
        stamp = crew_util.utc_now().replace("-", "").replace(":", "")
        crew_util.atomic_write_bytes(
            target_backup / f"{path.name}.{stamp}.bak", original)
        crew_util.atomic_write_text(path, new_text)
        return sha256_text(new_text)
    finally:
        crew_util.funlock(handle)
        handle.close()
