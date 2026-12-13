#!/usr/bin/env python3
"""T186：回执证据指针校验（独立模块，供 crew-msg write 复用）。

证据必须可识别：文件 / 命令 / commit / receipt / report / changelog /
cross / review-commit / fingerprint；空值与公式化拒收，重复项去重。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

EVIDENCE_PLACEHOLDERS = {
    "", "无", "n/a", "na", "none", "-", "—", "todo", "tbd", "待补", "待填",
    "见回执", "同上", "原样证据", "略",
}
EVIDENCE_COMMAND_PREFIXES = (
    "python", "pytest", "npm", "node", "bash", "sh ", "make ", "git ",
    "rg ", "grep ", "curl ", "go ", "cargo ", "java ", "dotnet ",
)
EVIDENCE_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
EVIDENCE_LEADING_SHA_RE = re.compile(r"^([0-9a-fA-F]{7,40})(?=$|[\s（(])")
EVIDENCE_TEST_RESULT_RE = re.compile(
    r"(?:^|\s)[1-9]\d*\s*(?:OK|PASS|PASSED|FAIL|FAILED|passed|failed)\b",
    re.IGNORECASE)


class EvidenceError(ValueError):
    """证据指针非法（调用方转成自己的错误类型）。"""


def valid_command(text: str) -> bool:
    return (text.startswith(EVIDENCE_COMMAND_PREFIXES) or " -> " in text
            or "→" in text or bool(EVIDENCE_TEST_RESULT_RE.search(text)))


def path_ok(text: str, root: Path | None) -> bool:
    path = Path(text).expanduser()
    if path.is_file() or path.is_dir():
        return True
    base = root or Path.cwd()
    return (base / path).is_file() or (base / path).is_dir()


def leading_sha(payload: str) -> bool:
    return bool(EVIDENCE_LEADING_SHA_RE.match(payload.strip()))


def _check_pointer(index: int, text: str, root: Path | None,
                   crew_dir: Path | None) -> None:
    kind, _, payload = text.partition(":")
    if kind in ("commit", "review-commit"):
        if not leading_sha(payload):
            raise EvidenceError(
                f"证据 #{index} {kind} 非法（{payload.strip() or '空'}）：需 7-40 位 sha")
    elif kind == "fingerprint":
        if not payload.strip() or payload.strip().casefold() in EVIDENCE_PLACEHOLDERS:
            raise EvidenceError(f"证据 #{index} fingerprint 为空或公式化")
    elif kind == "cross":
        project, sep, ident = payload.partition(":")
        if not sep or not project.strip() or not ident.strip():
            raise EvidenceError(
                f"证据 #{index} cross 非法：需 cross:<项目>:<ID>（两段均非空）")
    elif kind == "receipt":
        rid = payload.strip()
        if not rid or (crew_dir is not None
                       and not (crew_dir / "inbox" / f"{rid}.json").is_file()):
            raise EvidenceError(f"证据 #{index} receipt 不在 inbox（{rid or '空'}）")
    elif kind in ("report", "changelog", "file"):
        if not path_ok(payload.strip(), root):
            raise EvidenceError(
                f"证据 #{index} {kind} 路径不存在（{payload.strip() or '空'}）")
    elif kind == "cmd":
        if not payload.strip():
            raise EvidenceError(f"证据 #{index} cmd 为空")
    elif kind == "url":
        if not payload.strip().startswith(("http://", "https://")):
            raise EvidenceError(f"证据 #{index} url 非法（{payload.strip() or '空'}）")
    elif kind == text and valid_command(text):
        return
    elif not path_ok(text, root):
        raise EvidenceError(
            f"证据 #{index} 不可识别（{text}）：需文件/命令/commit:/receipt:/"
            "report:/changelog:/cross:/review-commit:/fingerprint:")


def validate_evidence_refs(evidence: list[str], root: Path | None,
                           crew_dir: Path | None) -> list[str]:
    """校验、去重；非法抛 EvidenceError。"""
    cleaned: list[str] = []
    seen: set[str] = set()
    for index, raw in enumerate(evidence, start=1):
        text = str(raw).strip()
        low = text.casefold()
        if not text or low in EVIDENCE_PLACEHOLDERS:
            raise EvidenceError(
                f"证据 #{index} 为空或公式化（{text or '空'}）：必须写文件/命令/"
                "commit/receipt 指针")
        _check_pointer(index, text, root, crew_dir)
        if low in seen:
            print(f"warning: 证据重复已去重：{text}", file=sys.stderr)
            continue
        seen.add(low)
        cleaned.append(text)
    return cleaned
