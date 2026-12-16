#!/usr/bin/env python3
"""按编号读取规则唯一正文（S3 文档重构配套）。

`references/crew-rules.md` 自 S1 起只是编号 → 文档的索引页；规则正文散在
`references/*.md`。测试不再整读索引页正文，而是：

    from rule_docs import rule_doc, rule_line, rule_text
    self.assertIn("命令 → 通过/失败", rule_text("F6"))

定位失败一律抛出带编号与路径的 `RuleDocError`，不静默跳过——索引漂移时
测试必须显式报红。
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
INDEX_FILE = "references/crew-rules.md"

PREFIXES = r"WT|VR|D|R|W|O|F|P|G|S|X|A"
RANGE_RE = re.compile(
    rf"({PREFIXES})(\d+)(?:\.(\d+))?\s*[–—\-]\s*"
    rf"((?:{PREFIXES}))?(\d+)(?:\.(\d+))?"
)
SINGLE_RE = re.compile(
    rf"(?<![A-Za-z0-9\[])({PREFIXES})(\d+)(?:\.(\d+))?(?![A-Za-z0-9])"
)
DOC_RE = re.compile(r"`([A-Za-z0-9._-]+\.md)`")


class RuleDocError(LookupError):
    """编号不在索引、索引目标缺失或正文未定义。"""


def _expand_range(match: re.Match) -> list[str]:
    prefix, start, start_sub, end_prefix, end, end_sub = match.groups()
    end_prefix = end_prefix or prefix
    start_i, end_i = int(start), int(end)
    if start_sub is not None:
        start_s, end_s = int(start_sub), int(end_sub or start_sub)
        if start_i == end_i:
            return [f"{prefix}{start_i}.{i}" for i in range(start_s, end_s + 1)]
        # 跨基数/混合子号：索引只保证端点（与 crew-lint 同口径）。
        return [f"{prefix}{start_i}.{start_s}", f"{end_prefix}{end_i}.{end_s}"]
    if end_sub is not None:
        return [f"{prefix}{start_i}", f"{end_prefix}{end_i}.{end_sub}"]
    return [f"{prefix}{i}" for i in range(start_i, end_i + 1)]


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuleDocError(f"无法读取 {path}: {exc}") from exc


def rule_index() -> dict[str, str]:  # noqa: C901
    """解析索引入口：编号 → 文档相对路径。"""
    index_path = REPO_ROOT / INDEX_FILE
    text = _read(index_path)
    mapping: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 3 or set(cells[0]) <= set("-: "):
            continue
        if cells[0] in ("入口", "编号") or cells[1] == "唯一正文":
            continue
        doc_match = DOC_RE.search(cells[1])
        if not doc_match:
            continue
        if "§0" in cells[0]:
            continue  # 入口指针不是编号路由
        doc = doc_match.group(1)
        ids: set[str] = set()
        for match in RANGE_RE.finditer(cells[0]):
            ids.update(_expand_range(match))
        for match in SINGLE_RE.finditer(cells[0]):
            ident = match.group(1) + match.group(2)
            if match.group(3):
                ident += "." + match.group(3)
            ids.add(ident)
        for ident in ids:
            mapping.setdefault(ident, doc)
    return mapping


def rule_doc(rule_id: str) -> Path:
    """返回该编号的唯一正文文档（绝对路径）。"""
    doc = rule_index().get(rule_id)
    if not doc:
        raise RuleDocError(
            f"编号 {rule_id} 不在 {INDEX_FILE} 索引内（索引漂移？）")
    path = REPO_ROOT / "references" / doc
    if not path.is_file():
        raise RuleDocError(f"编号 {rule_id} 的正文文档不存在：{path}")
    return path


def _locate(rule_id: str, text: str) -> tuple[int, re.Match]:
    heading = re.compile(rf"^(#{{1,6}})\s+({re.escape(rule_id)})\s", re.MULTILINE)
    bold = re.compile(
        rf"^[ \t]*(?:[-*+][ \t]+)?\*\*({re.escape(rule_id)})\s", re.MULTILINE)
    matches = [(m.start(), len(m.group(1)), m) for m in heading.finditer(text)]
    matches += [(m.start(), 0, m) for m in bold.finditer(text)]
    if not matches:
        raise RuleDocError(f"编号 {rule_id} 在正文中未找到定义")
    matches.sort(key=lambda item: item[0])
    offset, level, match = matches[0]
    return offset, match, level


def rule_line(rule_id: str) -> int:
    """返回编号在正文中的 1-based 行号。"""
    path = rule_doc(rule_id)
    text = _read(path)
    offset, _match, _level = _locate(rule_id, text)
    return text.count("\n", 0, offset) + 1


def rule_text(rule_id: str) -> str:
    """返回编号对应的规则正文：标题返回整节，行首加粗返回该行。"""
    path = rule_doc(rule_id)
    text = _read(path)
    offset, match, level = _locate(rule_id, text)
    if not level:
        line_end = text.find("\n", offset)
        return text[offset: line_end if line_end >= 0 else len(text)].strip()
    end = len(text)
    for other in re.finditer(r"^(#{1,6})\s", text[offset + len(match.group(0)):],
                             re.MULTILINE):
        if len(other.group(1)) <= level:
            end = offset + len(match.group(0)) + other.start()
            break
    return text[offset:end].strip()
