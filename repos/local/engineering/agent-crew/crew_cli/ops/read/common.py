"""read 域共享字节裁剪原语（T272 拆出，供 cli/history 共用，避免模块循环）。"""

from __future__ import annotations


def _text_bytes(text: str) -> int:
    return len(text.encode())


def _cap_lines(lines: list[str], limit: int, pointer: str) -> tuple[str, bool]:
    """按行装配并硬 ≤limit 字节；超限追加指针，返回 (文本, 是否截断)。"""
    reserve = _text_bytes(pointer) + 1 if pointer else 0
    budget = max(1, limit - reserve)
    kept: list[str] = []
    used = 0
    truncated = False
    for line in lines:
        cost = _text_bytes(line) + 1
        if used + cost > budget:
            truncated = True
            break
        kept.append(line)
        used += cost
    if truncated and pointer:
        remaining = max(0, limit - used - 1)
        kept.append(pointer.encode("utf-8")[:remaining].decode("utf-8", errors="ignore"))
    text = "\n".join(kept) + ("\n" if kept else "")
    return text, truncated

