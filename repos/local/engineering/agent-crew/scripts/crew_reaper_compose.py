#!/usr/bin/env python3
"""compose 快照保留策略（T176 D 段）：默认 dry-run，--apply 才归档。

规则（并集保留）：
- 最近 N 天（默认 14）内的 compose 目录全部保留；
- 每个角色（目录内顶层 `<role>.md` 文件名）最新 3 份保留，即使超过 N 天；
- 其余目录移动到 `<crew-dir>/compose/_archive-<YYYYMMDD>/<run-id>`。

无角色标记（目录内无顶层 .md）的目录不参与「每角色最新 3 份」配额，只按天数
判定，避免误删无法识别的产物。目录时间优先取 run-id 前缀时间戳，解析失败回落
目录 mtime（UTC）。

边界：只读/移动 compose 目录，不碰其它 crew 状态、不调 herdr、不改 git。
"""

from __future__ import annotations

import re
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

RUN_STAMP_RE = re.compile(r"^(\d{8}T\d{6}Z)")
DEFAULT_KEEP_DAYS = 14
DEFAULT_KEEP_PER_ROLE = 3
ARCHIVE_PREFIX = "_archive-"


class PruneComposeError(RuntimeError):
    """compose 目录不可读或移动失败。"""


def parse_run_time(name: str, path: Path) -> datetime:
    """run-id 前缀时间戳（UTC）；解析失败回落目录 mtime，再失败用 mtime(0)。"""
    match = RUN_STAMP_RE.match(name)
    if match:
        try:
            return datetime.strptime(
                match.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    try:
        stamp = path.stat().st_mtime
    except OSError:
        stamp = 0
    return datetime.fromtimestamp(stamp, tz=timezone.utc)


def run_role(path: Path) -> str:
    """目录内顶层 `<role>.md` 的 stem；多个取字典序首个；无则空串。"""
    try:
        names = sorted(child.stem for child in path.iterdir()
                       if child.is_file() and child.suffix == ".md")
    except OSError:
        return ""
    return names[0] if names else ""


def _compose_entries(compose_dir: Path) -> list[tuple[str, Path, datetime, str]]:
    if not compose_dir.is_dir():
        return []
    entries: list[tuple[str, Path, datetime, str]] = []
    for path in sorted(compose_dir.iterdir()):
        if not path.is_dir() or path.name.startswith(ARCHIVE_PREFIX):
            continue
        entries.append((path.name, path, parse_run_time(path.name, path),
                        run_role(path)))
    return entries


def _archive_dir_name(compose_dir: Path, now: datetime) -> Path:
    base = f"{ARCHIVE_PREFIX}{now:%Y%m%d}"
    target = compose_dir / base
    index = 2
    while target.exists():
        target = compose_dir / f"{base}-{index}"
        index += 1
    return target


def prune_plan(compose_dir: Path, *, keep_days: int = DEFAULT_KEEP_DAYS,
               keep_per_role: int = DEFAULT_KEEP_PER_ROLE,
               now: datetime | None = None) -> dict:
    """计算保留/归档清单；不写文件。"""
    current = now or datetime.now(timezone.utc)
    entries = _compose_entries(compose_dir)
    cutoff = current - timedelta(days=max(0, int(keep_days)))
    recent = {name for name, _path, stamp, _role in entries if stamp >= cutoff}
    by_role: dict[str, list[tuple[datetime, str]]] = {}
    for name, _path, stamp, role in entries:
        if role:
            by_role.setdefault(role, []).append((stamp, name))
    quota_keep: set[str] = set()
    for items in by_role.values():
        items.sort(reverse=True)
        quota_keep.update(name for _stamp, name in items[:max(0, keep_per_role)])
    keep = recent | quota_keep
    archive = sorted(name for name, _path, _stamp, _role in entries
                     if name not in keep)
    return {
        "compose_dir": str(compose_dir),
        "keep": sorted(keep),
        "archive": archive,
        "roles": {role: len(items) for role, items in sorted(by_role.items())},
        "archive_dir": str(_archive_dir_name(compose_dir, current)),
        "keep_days": int(keep_days),
        "keep_per_role": int(keep_per_role),
    }


def apply_plan(plan: dict, compose_dir: Path, *, now: datetime | None = None,
               apply: bool = False) -> dict:
    """按 plan 归档；apply=False 时零写入。移动失败抛 PruneComposeError。"""
    archive_dir = Path(plan.get("archive_dir") or _archive_dir_name(
        compose_dir, now or datetime.now(timezone.utc)))
    names = list(plan.get("archive") or [])
    if not apply:
        return {"applied": False, "moved": 0, "archive_dir": str(archive_dir),
                "moved_names": []}
    moved: list[str] = []
    try:
        if names:
            archive_dir.mkdir(parents=True, exist_ok=True)
        for name in names:
            source = compose_dir / name
            if not source.is_dir():
                continue
            target = archive_dir / name
            if target.exists():
                target = archive_dir / f"{name}-{datetime.now():%H%M%S}"
            shutil.move(str(source), str(target))
            moved.append(name)
    except OSError as exc:
        raise PruneComposeError(f"归档 compose 失败：{exc}") from exc
    return {"applied": True, "moved": len(moved), "archive_dir": str(archive_dir),
            "moved_names": moved}


def run(crew_dir: Path, *, keep_days: int = DEFAULT_KEEP_DAYS,
        keep_per_role: int = DEFAULT_KEEP_PER_ROLE, apply: bool = False,
        now: datetime | None = None) -> dict:
    """入口：计算 + 可选归档，返回可 JSON 序列化的结果。"""
    compose_dir = Path(crew_dir) / "compose"
    plan = prune_plan(compose_dir, keep_days=keep_days,
                      keep_per_role=keep_per_role, now=now)
    result = apply_plan(plan, compose_dir, now=now, apply=apply)
    payload = dict(plan)
    payload.update(result)
    return payload


def format_report(payload: dict) -> str:
    lines = [
        f"compose 保留策略（keep_days={payload['keep_days']}，"
        f"keep_per_role={payload['keep_per_role']}）：",
        f"  保留 {len(payload['keep'])} 份；归档 {len(payload['archive'])} 份"
        f" → {payload['archive_dir']}",
    ]
    if payload.get("roles"):
        lines.append("  角色份数：" + ", ".join(
            f"{role}={count}" for role, count in payload["roles"].items()))
    if payload["archive"]:
        lines.append("  待归档：" + ", ".join(payload["archive"]))
    if payload["applied"]:
        lines.append(f"  已归档 {payload['moved']} 份。")
    else:
        lines.append("  （dry-run：未写入；确认后加 --apply）")
    return "\n".join(lines)
