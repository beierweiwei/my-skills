"""progress/台账进度段解析与轮转切片原语。"""

from __future__ import annotations

import re
from pathlib import Path

from .const import (
    HANDOVER_RECENT,
    PROGRESS_ENTRY_RE,
    PROGRESS_NAME,
    PROGRESS_RECENT_WINDOWS,
    PROGRESS_SECTION,
    PROGRESS_TAIL_BYTES,
    PROGRESS_WARN_BYTES,
    PROGRESS_WARN_ENTRIES,
    ROTATE_DEFAULT_KEEP,
    ROTATE_PROTECT_MARKERS,
    ROTATE_TRIM_MARK,
)
from .fresh import _fingerprint_parts, parse_fingerprint
from .model import Plan


def _portfolio_file(root: Path, cfg: dict, name: str) -> Path:
    return root / str(cfg.get("portfolioDir") or ".planning/portfolio") / name


def _progress_path(root: Path, cfg: dict) -> Path:
    return _portfolio_file(root, cfg, PROGRESS_NAME)


_DATE_HEADING_RE = re.compile(r"^##\s+\d{4}-\d{2}-\d{2}(?:\s|$)")
# rotate 生成的尾部归档指针（`> YYYY-MM-DD 归档：...`）：条目块到此终止，二次 rotate
# 不会把指针并入条目（否则会被重复归档/被截断摘要吞掉）。
_ARCHIVE_POINTER_RE = re.compile(r"^> \d{4}-\d{2}-\d{2} 归档：")


def _fallback_entry_blocks(lines: list[str]) -> list[tuple[int, int]]:
    """无 `## 自动驾驶里程` 时的通用条目块（T234）：
    - `## YYYY-MM-DD[ HH:MM] ...` 小节：块延续到下一个 `## ` 标题或下一个条目起点前；
    - `- YYYY-MM-DD ...` 列表条目：块延续到下一个条目起点或空行边界；位于日期小节内
      的归入小节块，不单独切分（避免同一内容被计两次）。"""
    blocks: list[tuple[int, int]] = []
    i, total = 0, len(lines)
    while i < total:
        line = lines[i]
        if _DATE_HEADING_RE.match(line):
            j = i + 1
            while (j < total and not lines[j].startswith("## ")
                   and not PROGRESS_ENTRY_RE.match(lines[j])
                   and not _ARCHIVE_POINTER_RE.match(lines[j])):
                j += 1
            blocks.append((i, j))
            i = j
            continue
        if PROGRESS_ENTRY_RE.match(line):
            j = i + 1
            while j < total:
                nxt = lines[j]
                if (not nxt.strip() or PROGRESS_ENTRY_RE.match(nxt)
                        or _DATE_HEADING_RE.match(nxt)
                        or _ARCHIVE_POINTER_RE.match(nxt)):
                    break
                j += 1
            blocks.append((i, j))
            i = j
            continue
        i += 1
    return blocks


def _entry_blocks(lines: list[str], *, fallback_stops_at_heading: bool = False,
                  include_heading_entries: bool = False
                  ) -> tuple[list[tuple[int, int]], bool]:
    """条目块行下标区间 [(start, end)) 与 fallback 标记：`- YYYY-MM-DD` 行首起 +
    后随缩进续行；仅 `## 自动驾驶里程` 节内计入，遇下一个 `## ` 标题停止；
    无该节时全文件按日期前缀兜底（fallback=True）；fallback_stops_at_heading=True 时
    兜底模式遇 `## ` 标题即停止计条目（摘要/告警计数用，防 digest 日期行混入）。
    include_heading_entries=True 时兜底模式改用 T234 通用口径（`## YYYY-MM-DD` 小节 +
    `- YYYY-MM-DD` 列表块），供 rotate 使用；默认保持摘要/告警原有计数。"""
    has_section = any(line.strip().startswith("## ") and PROGRESS_SECTION in line
                      for line in lines)
    if not has_section and include_heading_entries:
        return _fallback_entry_blocks(lines), True
    blocks, i = [], 0
    in_section = not has_section
    while i < len(lines):
        stripped = lines[i].strip()
        if stripped.startswith("## "):
            if has_section:
                in_section = PROGRESS_SECTION in stripped
            elif fallback_stops_at_heading:
                break
            i += 1
            continue
        if in_section and PROGRESS_ENTRY_RE.match(lines[i]):
            j = i + 1
            while j < len(lines) and lines[j][:1] in (" ", "\t"):
                j += 1
            blocks.append((i, j))
            i = j
        else:
            i += 1
    return blocks, not has_section


_ENTRY_TIME_RE = re.compile(r"\b(\d{1,2}):(\d{2})\b")
_ENTRY_DATE_RE = re.compile(r"^(?:- |##\s+)(\d{4}-\d{2}-\d{2})")


def _entry_date(line: str) -> str:
    """条目首行日期：`- YYYY-MM-DD ...` 或 `## YYYY-MM-DD ...`（T234）；无则空串。"""
    m = _ENTRY_DATE_RE.match(line)
    return m.group(1) if m else ""


def _entry_time(line: str) -> str:
    """条目首行内第一个合法 HH:MM（时 ≤23、分 ≤59，容忍 H:MM 补零）；无则空串。
    19:4x 等遮蔽写法不满足两位数字要求，自动落到日期粒度；解析失败不抛异常。"""
    for m in _ENTRY_TIME_RE.finditer(line):
        if int(m.group(1)) <= 23 and int(m.group(2)) <= 59:
            return f"{int(m.group(1)):02d}:{m.group(2)}"
    return ""


def _entry_stamp(lines: list[str], block: tuple[int, int]) -> str:
    """条目时间戳（排序键的显示形态）：`YYYY-MM-DD` + 可解析的 ` HH:MM`。"""
    first = lines[block[0]]
    date = _entry_date(first) or "—"
    t = _entry_time(first)
    return f"{date} {t}" if t else date


def _rotate_key(lines: list[str], block: tuple[int, int]) -> tuple[str, str, int]:
    """rotate 排序键：(日期, 时刻, 文件内起始行)。无时刻按 00:00 参与排序；
    同键（同日同时刻/同日均无时刻）按文件内相对顺序稳定 tie-break，确定性可复算。"""
    first = lines[block[0]]
    return (_entry_date(first) or "9999-99-99", _entry_time(first) or "00:00", block[0])


def _progress_entry_protected(lines: list[str], block: tuple[int, int]) -> bool:
    """条目块含待 Captain/未决/⏸/⚠ 任一标记 → 受保护，rotate 不得归档。"""
    text = "\n".join(lines[block[0]:block[1]])
    return any(marker in text for marker in ROTATE_PROTECT_MARKERS)


def _entry_block_bytes(raw_block: list[str]) -> int:
    """条目块字节数（T229 单条瘦身判据，按 UTF-8 实际字节而非字符）。"""
    return sum(len(line.encode("utf-8")) for line in raw_block)


def _truncate_utf8(text: str, max_bytes: int) -> str:
    """按 UTF-8 字节上限截断，绝不切碎多字节字符；空串返回空串。"""
    data = text.encode("utf-8")[:max_bytes]
    while data:
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            data = data[:-1]  # 去掉被切碎的多字节字符尾字节
    return ""


def _trim_entry_block(raw_block: list[str], limit: int, archive_rel: str,
                      protected: bool = False) -> str:
    """把超上限的保留条目压成 ≤limit 字节的摘要（首行时间戳保留），
    并追加缩进指针行（缩进续行，仍属同一条目块，不被二次 rotate 计为新条目）。
    被截掉的全文由调用方写入归档；未超限时原样返回（逐字节不动）。

    T234：protected=True 且块为 `## YYYY-MM-DD` 标题块时，首行 + 所有含标记的行逐字保留
    （标记不截断，防二次 rotate 失去保护），其余内容省略并归档——块因此可能仍 >limit。
    `- YYYY-MM-DD` 受保护条目维持 T229 契约：整条不截断（直接原样返回）。
    已截断过的块（含 ROTATE_TRIM_MARK）原样返回，保证二次 rotate 幂等。"""
    text = "".join(raw_block)
    if len(text.encode("utf-8")) <= limit or ROTATE_TRIM_MARK in text:
        return text
    if protected:
        if not _DATE_HEADING_RE.match(raw_block[0]):
            return text  # T229：bullet 受保护条目整条不截断
        keep = [raw_block[0]]
        keep += [line for line in raw_block[1:]
                 if any(marker in line for marker in ROTATE_PROTECT_MARKERS)]
        body = "".join(keep)
        if not body.endswith("\n"):
            body += "\n"
        return body + f"  > {ROTATE_TRIM_MARK} `{archive_rel}`\n"
    note = f"  > {ROTATE_TRIM_MARK} `{archive_rel}`\n"
    note_bytes = len(note.encode("utf-8"))
    budget = max(16, limit - note_bytes - 4)  # 预留省略号 "…\n" 4 字节
    out: list[str] = []
    used = 0
    for line in raw_block:
        line_bytes = len(line.encode("utf-8"))
        if used + line_bytes <= budget:
            out.append(line)
            used += line_bytes
            continue
        remain = budget - used
        head = _truncate_utf8(line, remain).rstrip("\r\n") if remain > 0 else ""
        if head:
            out.append(head + "…\n")
        break
    body = "".join(out)
    if not body.endswith("\n"):
        body += "\n"
    return body + note


def _read_head(path: Path, max_bytes: int = PROGRESS_TAIL_BYTES) -> str:
    """只读文件头部 max_bytes（大文件禁止整读）；文件未超出窗口时全读，
    超出时截断处丢弃最后一个不完整行。"""
    with open(path, "rb") as fh:
        data = fh.read(max_bytes + 1)
    if len(data) <= max_bytes:
        return data.decode("utf-8", errors="replace")
    data = data[:max_bytes]
    newline = data.rfind(b"\n")
    data = data[:newline + 1] if newline >= 0 else b""
    return data.decode("utf-8", errors="replace")


def _recent_progress(path: Path, count: int = HANDOVER_RECENT, *,
                     by_time: bool = False) -> list[str]:
    """`## 自动驾驶里程` 节内 count 个条目块，每块压成一行（续行并入条目行，不输出
    碎片）。by_time=False 取文件顶部条目（progress 约定倒序，今日变化/回看用）；
    by_time=True 按 `_rotate_key` 条目时间取最新 count 条（交接/digest 用，不依赖
    文件位置；输出新→旧）。头部 16KB 内条目块不足 count（如首条超长/多条续行）时，
    扩到 64KB 再退全文，保证条目读得到。"""
    if not path.is_file():
        return ["无（progress 缺失）"]
    lines: list[str] = []
    blocks: list[tuple[int, int]] = []
    for window in PROGRESS_RECENT_WINDOWS:
        if window is None:
            lines = path.read_text(encoding="utf-8").splitlines()
        else:
            lines = _read_head(path, window).splitlines()
        blocks, _fallback = _entry_blocks(lines, fallback_stops_at_heading=True)
        if len(blocks) >= count:
            # 第 count 条续行触及窗口末尾时先扩容重读，避免续行被静默截断
            truncated = (count > 0 and window is not None
                         and blocks[count - 1][1] >= len(lines)
                         and path.stat().st_size > window)
            if not truncated:
                break
    if by_time and count > 0:
        # 按条目时间取最新（新→旧），不再依赖文件顶部顺序；同键按文件内顺序 tie-break。
        order = sorted(range(len(blocks)),
                       key=lambda i: _rotate_key(lines, blocks[i]), reverse=True)
        picked = [blocks[i] for i in order[:count]]
    else:
        picked = blocks[:count] if count > 0 else []
    out = [" ".join(part.strip() for part in lines[s:e] if part.strip())
           for s, e in picked]
    return out or ["无"]


def _fresh_state(root: Path, cfg: dict, plans: list[Plan]) -> str:
    """看板新鲜状态（新鲜/过期）；不打印、不改文件，供 --handover 单行引用。"""
    board_path = root / cfg["board"]["path"]
    try:
        board_rel = board_path.relative_to(root).as_posix()
    except ValueError:
        board_rel = str(board_path)
    if not board_path.is_file():
        return f"过期（看板不存在：{board_rel}）"
    embedded = parse_fingerprint(board_path.read_text(encoding="utf-8"))
    if embedded is None:
        return f"过期（看板缺少源指纹：{board_rel}）"
    version, cfg_hash, sources = _fingerprint_parts(plans, cfg)
    if embedded != (version, cfg_hash, sources):
        return f"过期（{board_rel} 落后于 plan/配置）"
    return f"新鲜（{board_rel}）"

def progress_size_warning(root: Path, cfg: dict) -> str | None:
    """--write 体量告警：progress ≥40960 字节或 ≥100 条时返回 stderr 提示，否则 None。"""
    path = _progress_path(root, cfg)
    if not path.is_file():
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    entries = len(_entry_blocks(
        data.decode("utf-8", errors="replace").splitlines(),
        fallback_stops_at_heading=True)[0])
    reasons = []
    if len(data) >= PROGRESS_WARN_BYTES:
        reasons.append(f"{len(data)} 字节 ≥ {PROGRESS_WARN_BYTES}")
    if entries >= PROGRESS_WARN_ENTRIES:
        reasons.append(f"{entries} 条 ≥ {PROGRESS_WARN_ENTRIES}")
    if not reasons:
        return None
    return (f"[警告] portfolio progress 体量偏大（{'；'.join(reasons)}），"
            f"建议交接时 --rotate --apply --keep {ROTATE_DEFAULT_KEEP} 归档。")
