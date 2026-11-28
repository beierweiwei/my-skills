#!/usr/bin/env python3
"""模板 include 展开唯一实现（R4）。

`{{include:<技能根相对路径>}}` 仅技能源模板使用；路径须为技能根内已存在文件，
绝对路径/越界/缺失/循环/嵌套过深一律抛 `IncludeError`，不静默。

调用方（dispatch 组合、crew-lint 静态校验）共用本模块，不得各自实现一套语义。
"""

from __future__ import annotations

import re
from pathlib import Path

INCLUDE_LINE_RE = re.compile(
    r"^\{\{include:(?P<path>[^{}\n]+)\}\}[ \t]*$", re.MULTILINE)
INCLUDE_MAX_DEPTH = 5


class IncludeError(ValueError):
    """include 路径非法、缺失、越界、循环或嵌套过深。"""


def expand_includes(text: str, skill_root: Path, _depth: int = 0,
                    _stack: tuple[str, ...] = ()) -> str:
    """展开文本中的 include 行；递归展开并被调用方计数校验。"""
    if _depth > INCLUDE_MAX_DEPTH:
        raise IncludeError(
            f"include 嵌套过深（>{INCLUDE_MAX_DEPTH}）：{list(_stack)}")
    root = Path(skill_root).resolve()

    def replace(match: re.Match) -> str:
        rel = match.group("path").strip()
        if not rel:
            raise IncludeError("include 路径为空")
        candidate = Path(rel)
        if candidate.is_absolute():
            raise IncludeError(f"include 不允许绝对路径：{rel}")
        target = (root / candidate).resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise IncludeError(f"include 越出技能根：{rel}") from exc
        if not target.is_file():
            raise IncludeError(f"include 文件不存在：{rel}（技能根 {root}）")
        if target.as_posix() in _stack:
            raise IncludeError(f"include 循环引用：{rel}")
        try:
            inner = target.read_text(encoding="utf-8")
        except OSError as exc:
            raise IncludeError(f"include 读取失败：{rel}：{exc}") from exc
        return expand_includes(inner.rstrip("\n"), root, _depth=_depth + 1,
                               _stack=_stack + (target.as_posix(),))

    return INCLUDE_LINE_RE.sub(replace, text)
