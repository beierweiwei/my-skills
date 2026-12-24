"""回执「范围外发现/待分诊」识别单一真源（T340）。

结构化字段 `out_of_scope[]` / `needs_triage[]` 优先；旧回执/自然语言 findings、
remaining 中的关键词（范围外发现/只报不修/待分诊/需后续切片/后续补 等）兼容
识别；否定语境（如「无范围外发现」）不误报。供 crew msg digest/ls/read、
compliance 提醒与 guard 叫醒摘要共用。
"""

from __future__ import annotations

import re

OUT_OF_SCOPE_FIELD = "out_of_scope"
NEEDS_TRIAGE_FIELD = "needs_triage"

TRIAGE_KEYWORD_RE = re.compile(
    r"范围外(?:发现|问题|项)"
    r"|只报不修"
    r"|待分诊"
    r"|需后续切片"
    r"|后续切片"
    r"|后续补"
    r"|待后续(?:处理|跟进|切片|补充|修复)"
)

NEGATION_SUFFIXES = ("无", "没有", "不存在", "未发现", "零", "不涉及", "不含")


def _str_items(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value
            if isinstance(item, str) and item.strip()]


def _natural_hit(text: str) -> bool:
    """关键词命中且非否定语境（「无范围外发现」等不命中）。"""
    for match in TRIAGE_KEYWORD_RE.finditer(text):
        prefix = text[max(0, match.start() - 6):match.start()].rstrip()
        if any(prefix.endswith(word) for word in NEGATION_SUFFIXES):
            continue
        return True
    return False


def _covered(text: str, structured: list[str]) -> bool:
    return any(item in text or text in item for item in structured)


def receipt_triage(receipt: dict) -> dict:
    """返回回执待分诊发现：结构化列表 + findings/remaining 自然语言补充。

    count 为去重后的发现条数：结构化条目优先，自然语言命中若已被结构化文本
    覆盖（双向包含）则不重复计数。
    """
    if not isinstance(receipt, dict):
        return {"out_of_scope": [], "needs_triage": [], "natural": [],
                "count": 0}
    out_of_scope = _str_items(receipt.get(OUT_OF_SCOPE_FIELD))
    needs_triage = _str_items(receipt.get(NEEDS_TRIAGE_FIELD))
    structured = out_of_scope + needs_triage
    natural: list[str] = []
    for key in ("findings", "remaining"):
        for item in _str_items(receipt.get(key)):
            if _natural_hit(item) and not _covered(item, structured):
                natural.append(item)
    count = len(structured) + len(natural)
    return {
        "out_of_scope": out_of_scope,
        "needs_triage": needs_triage,
        "natural": natural,
        "count": count,
    }


def triage_hint(count: int) -> str:
    """统一提示文案（digest/read/guard 共用）；count<=0 返回空串。"""
    return f"本回执含待分诊发现 {count} 条" if count and count > 0 else ""
