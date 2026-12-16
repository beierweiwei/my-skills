"""统一读入口 history 子命令（T272 从 crew-read.py 拆出，保持行为一致）。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from ...core import paths as crew_paths
from .common import _cap_lines, _text_bytes

HISTORY_MAX_BYTES = 2048
HISTORY_POINTER = "〔已截断：`crew-read.py history <关键词> --all` 看全量〕"
HISTORY_LIMITS = {"commits": 6, "plans": 6, "receipts": 4}
HISTORY_SKIP_DIRS = {"_archive", "node_modules", ".git", "__pycache__"}


def _history_commits(root: Path, query: str, limit: int | None) -> list[str]:
    """git log --all --grep 命中（sha/日期/标题），非 git 或失败返回空。"""
    argv = ["git", "-C", str(root), "log", "--all", "--date=short",
            "--pretty=format:%h %ad %s", "--regexp-ignore-case",
            "--fixed-strings", f"--grep={query}"]
    if limit:
        argv.append(f"-n{limit}")
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,  # noqa: S603
                              timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def _history_plan_hits(root: Path, query: str, limit: int | None) -> list[str]:
    """`.planning` 与 `需求*/**/*.md` 关键词命中（path:line + 片段）。"""
    needle = query.casefold()
    bases = [root / ".planning", *sorted(root.glob("需求*"))]
    hits: list[str] = []
    for base in bases:
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.md")):
            if any(part in HISTORY_SKIP_DIRS for part in path.parts):
                continue
            try:
                if path.stat().st_size > 512 * 1024:
                    continue
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for number, line in enumerate(lines, 1):
                if needle not in line.casefold():
                    continue
                hits.append(
                    f"{path.relative_to(root).as_posix()}:{number} {line.strip()[:120]}")
                if limit and len(hits) >= limit:
                    return hits
    return hits


def _history_receipts(root: Path, query: str, limit: int | None) -> list[str]:
    """crew inbox 回执命中（receipt_id/from/status/task → 路径）。"""
    try:
        inbox = crew_paths.crew_dir(root) / "inbox"
    except crew_paths.CrewPathsError:
        return []
    if not inbox.is_dir():
        return []
    needle = query.casefold()
    hits: list[str] = []
    for path in sorted(inbox.glob("*.json"), reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        text = " ".join(
            json.dumps(data.get(key, ""), ensure_ascii=False)
            for key in ("task", "summary", "findings", "evidence",
                        "changed_files", "commit", "worktree", "branch"))
        if needle not in text.casefold():
            continue
        hits.append(
            f"{data.get('receipt_id', path.stem)} {data.get('from', '?')} "
            f"[{data.get('status', '?')}] {data.get('task', '?')} → "
            f"{path.relative_to(root).as_posix()}")
        if limit and len(hits) >= limit:
            break
    return hits


def _cmd_history(args, root: Path) -> int:
    """T195：按关键词查历史（commits/工单 plan/回执）；默认 ≤2KB，--all 全量。"""

    query = args.query.strip()
    limits = None if args.all else HISTORY_LIMITS
    commits = _history_commits(root, query, limits and limits["commits"])
    plans = _history_plan_hits(root, query, limits and limits["plans"])
    receipts = _history_receipts(root, query, limits and limits["receipts"])
    lines = [f"# 历史感知：{query}"
             f"（commit {len(commits)} / 工单plan {len(plans)} / 回执 {len(receipts)}）"]
    lines.append("## 相关 commit")
    lines += [f"- {line}" for line in commits] or ["- 未命中"]
    lines.append("## 相关工单/plan")
    lines += [f"- {line}" for line in plans] or ["- 未命中"]
    lines.append("## 相关回执/证据")
    lines += [f"- {line}" for line in receipts] or ["- 未命中"]
    if commits or plans or receipts:
        lines.append("- 引用上述 sha/路径到首报；未命中不等于未开发。")
    else:
        lines.append("- 未命中不等于未开发：换关键词、用 `--all`，或查会话记录/需求目录。")
    if limits:
        text, truncated = _cap_lines(lines, HISTORY_MAX_BYTES, HISTORY_POINTER)
    else:
        text = "\n".join(lines) + "\n"
        truncated = False
    if args.json:
        print(json.dumps({"kind": "history", "query": query, "text": text,
                          "commits": commits, "plans": plans, "receipts": receipts,
                          "output_bytes": _text_bytes(text),
                          "truncated": truncated}, ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(text)
    return 0


