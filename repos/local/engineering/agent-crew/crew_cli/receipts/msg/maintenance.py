"""crew_cli.receipts.maintenance（T271 迁自 scripts/crew-msg.py）。"""

from __future__ import annotations

import json
import os
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path

from ...core import util as crew_util
from .common import (
    CLEANUP_LOG_NAME,
    COMPOSE_DAYS_MAX,
    CURSOR_LOCK_FILENAME,
    CURSOR_VERSION,
    INBOX_ARCHIVE_DAYS_MAX,
    INBOX_ARCHIVE_SUBDIR,
    LOG_MB_MAX,
    RUNTIME_LOG_NAMES,
    CrewMsgError,
    inbox_dir,
    utc_now,
)
from .inbox import _receipt_ts_value
from .store import atomic_write_json, load_read_cursor, read_cursor_path


def _append_cleanup_log(crew_dir: Path, record: dict) -> str | None:
    """追加一份清理记录（JSONL）；失败只告警，不影响已完成的移动。"""
    path = Path(crew_dir) / CLEANUP_LOG_NAME
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return None
    except OSError as exc:
        return f"清理记录写入失败（{path}）：{exc}"


def _inbox_archive_candidates(crew_dir: Path, days: int,
                              now: float | None = None) -> tuple[list[dict], dict, str | None]:
    """inbox 归档候选：status=done + 已读 + 回执 ts 早于 N 天。

    游标损坏/不可读按「全量未读」fail-safe：返回空候选并给告警，绝不误归档。
    """
    read_map, warning = load_read_cursor(crew_dir)
    if warning:
        return [], {"unread": 0}, warning
    folder = inbox_dir(crew_dir)
    cutoff = days * 86400
    now = time.time() if now is None else now
    candidates: list[dict] = []
    stats = {"unread": 0, "blocked": 0, "captain": 0, "pending": 0,
             "invalid": 0, "recent": 0, "no_ts": 0}
    for path in sorted(folder.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("不是 JSON 对象")
        except (OSError, ValueError):
            stats["invalid"] += 1
            continue
        status = str(data.get("status") or "")
        if status not in ("done", "processed"):
            stats[status if status in ("blocked", "captain", "pending")
                  else "invalid"] += 1
            continue
        receipt_id = str(data.get("receipt_id") or path.stem).strip()
        if receipt_id not in read_map:
            stats["unread"] += 1
            continue
        ts = _receipt_ts_value(data)
        if ts is None:
            stats["no_ts"] += 1
            continue
        if now - ts <= cutoff:
            stats["recent"] += 1
            continue
        month = datetime.fromtimestamp(ts, tz=UTC).strftime("%Y%m")
        candidates.append({
            "path": path,
            "receipt_id": receipt_id,
            "ts": str(data.get("ts") or ""),
            "target": folder / INBOX_ARCHIVE_SUBDIR / month / path.name,
        })
    return candidates, stats, None


def _move_inbox_candidates(candidates: list[dict]) -> tuple[list[dict], list[str]]:
    """逐条移动到 archive/YYYYMM/；目标已存在且内容相同视为已完成，不同则拒绝覆盖。"""
    moved: list[dict] = []
    conflicts: list[str] = []
    for item in candidates:
        source: Path = item["path"]
        target: Path = item["target"]
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                if target.read_bytes() == source.read_bytes():
                    source.unlink()
                    moved.append(item)
                else:
                    conflicts.append(f"{source.name}：目标已存在且内容不同，保留原文件")
                continue
            os.rename(source, target)
            moved.append(item)
        except OSError as exc:
            conflicts.append(f"{source.name}：{exc}")
    return moved, conflicts


def _prune_read_cursor(crew_dir: Path, receipt_ids: list[str]) -> tuple[int, str | None]:
    """归档成功后从已读游标移除对应 id（幂等；失败只告警，归档结果不变）。"""
    if not receipt_ids:
        return 0, None
    cursor = read_cursor_path(crew_dir)
    try:
        crew_dir.mkdir(parents=True, exist_ok=True)
        with crew_util.file_lock(crew_dir / CURSOR_LOCK_FILENAME):
            current, _warning = load_read_cursor(crew_dir)
            removed = [rid for rid in receipt_ids if rid in current]
            if removed:
                for receipt_id in removed:
                    current.pop(receipt_id, None)
                atomic_write_json(cursor, {
                    "version": CURSOR_VERSION,
                    "read": {rid: current[rid] for rid in sorted(current)},
                })
            return len(removed), None
    except OSError as exc:
        return 0, f"已读游标裁剪失败（{cursor}）：{exc}"


def _cmd_archive(args, crew_dir: Path) -> int:
    days = args.older_than
    if not (0 <= days <= INBOX_ARCHIVE_DAYS_MAX):
        raise CrewMsgError(
            f"--older-than 必须在 0–{INBOX_ARCHIVE_DAYS_MAX} 天之间（收到 {days}）")
    candidates, stats, warning = _inbox_archive_candidates(crew_dir, days)
    mode = "apply" if args.apply else "dry-run"
    print(f"[{mode}] inbox 归档：阈值 >{days} 天，status=done/processed 且已读")
    if warning:
        print(f"  告警：{warning}")
        print("  已按全量未读 fail-safe，本次归档 0 条（零写入）。")
        return 0
    kept = sum(stats.values())
    print(f"  候选 {len(candidates)} 条；保留 {kept} 条"
          f"（unread {stats['unread']} / blocked {stats['blocked']} / "
          f"captain {stats['captain']} / pending {stats['pending']} / "
          f"invalid {stats['invalid']} / recent {stats['recent']} / "
          f"no_ts {stats['no_ts']}）")
    for item in candidates[:200]:
        print(f"  - {item['receipt_id']} {item['ts']}："
              f"{item['path'].name} → {item['target'].relative_to(crew_dir).as_posix()}")
    if len(candidates) > 200:
        print(f"  …另有 {len(candidates) - 200} 条，apply 后见 {CLEANUP_LOG_NAME}")
    if not args.apply:
        print("  提示：dry-run 未写入；--apply 才移动（只移动，不删除）。")
        return 0
    moved, conflicts = _move_inbox_candidates(candidates)
    pruned, prune_warning = _prune_read_cursor(
        crew_dir, [item["receipt_id"] for item in moved])
    audit_warning = _append_cleanup_log(crew_dir, {
        "ts": utc_now(),
        "kind": "inbox-archive",
        "olderThanDays": days,
        "source": inbox_dir(crew_dir).as_posix(),
        "target": (inbox_dir(crew_dir) / INBOX_ARCHIVE_SUBDIR).as_posix(),
        "moved": len(moved),
        "kept": kept,
        "cursorPruned": pruned,
        "items": [{"receipt_id": item["receipt_id"], "ts": item["ts"],
                   "source": item["path"].name,
                   "target": item["target"].relative_to(crew_dir).as_posix()}
                  for item in moved],
    })
    print(f"  已归档 {len(moved)} 条，保留 {kept} 条；游标裁剪 {pruned} 条。")
    if conflicts:
        print(f"  冲突/跳过 {len(conflicts)} 条：")
        for line in conflicts[:20]:
            print(f"    - {line}")
    if prune_warning:
        print(f"  告警：{prune_warning}")
    if audit_warning:
        print(f"  告警：{audit_warning}")
    return 0


def _load_guard_log_rotator():
    """复用 T227 的 guard 日志滑动窗口唯一实现（包内直连，无路径耦合）。"""
    from ...guard.runtime import rotate_log_locked
    return rotate_log_locked


def _compose_stale_entries(crew_dir: Path, days: int,
                           now: datetime) -> list[tuple[Path, datetime]]:
    compose_dir = Path(crew_dir) / "compose"
    if not compose_dir.is_dir():
        return []
    try:
        from ...reaper import compose as compose_mod
    except Exception:  # noqa: BLE001  # 旧安装缺模块时按 mtime 兜底
        compose_mod = None
    stale: list[tuple[Path, datetime]] = []
    cutoff = days * 86400
    for path in sorted(compose_dir.iterdir()):
        if not path.is_dir() or path.is_symlink() or path.name.startswith("_archive-"):
            continue
        if compose_mod is not None:
            stamp = compose_mod.parse_run_time(path.name, path)
        else:
            try:
                stamp = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
            except OSError:
                continue
        if (now - stamp).total_seconds() > cutoff:
            stale.append((path, stamp))
    return stale


def _cleanup_args(args) -> tuple[int, int, int]:
    days = args.compose_days
    max_mb, keep_mb = args.log_max_mb, args.log_keep_mb
    if not (0 <= days <= COMPOSE_DAYS_MAX):
        raise CrewMsgError(
            f"--compose-days 必须在 0–{COMPOSE_DAYS_MAX} 天之间（收到 {days}）")
    if not (1 <= max_mb <= LOG_MB_MAX):
        raise CrewMsgError(f"--log-max-mb 必须在 1–{LOG_MB_MAX} 之间（收到 {max_mb}）")
    if not (0 <= keep_mb < max_mb):
        raise CrewMsgError(
            f"--log-keep-mb 必须在 0–{max_mb - 1} 之间（收到 {keep_mb}）")
    return days, max_mb, keep_mb


def _runtime_log_actions(crew_dir: Path, max_mb: int,
                         keep_mb: int) -> list[dict]:
    actions: list[dict] = []
    for name in RUNTIME_LOG_NAMES:
        path = Path(crew_dir) / name
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size > max_mb * 1024 * 1024:
            actions.append({"name": name, "path": path, "before": size,
                            "after": keep_mb * 1024 * 1024})
    return actions


def _delete_compose_dirs(stale: list[tuple[Path, datetime]]) -> tuple[int, list[str]]:
    deleted, errors = 0, []
    for path, _stamp in stale:
        try:
            shutil.rmtree(path)
            deleted += 1
        except OSError as exc:
            errors.append(f"{path.name}：{exc}")
    return deleted, errors


def _rotate_runtime_logs(log_actions: list[dict], max_mb: int, keep_mb: int,
                         now: datetime) -> tuple[list[dict], list[str]]:
    rotated: list[dict] = []
    errors: list[str] = []
    rotate_log_locked = None
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    for action in log_actions:
        if rotate_log_locked is None:
            try:
                rotate_log_locked = _load_guard_log_rotator()
            except Exception as exc:  # noqa: BLE001
                errors.append(f"日志轮转实现不可用（{type(exc).__name__}: {exc}）")
                break
        path: Path = action["path"]
        lock_path = path.with_name(path.name + ".cleanup.lock")
        try:
            lock_handle = open(lock_path, "a", encoding="utf-8")
        except OSError as exc:
            errors.append(f"{action['name']} 锁不可用：{exc}")
            continue
        try:
            try:
                crew_util.flock(lock_handle, blocking=False)
            except OSError:
                errors.append(f"{action['name']} 正在轮转（锁被占用），本次跳过")
                continue
            result = rotate_log_locked(path, max_mb * 1024 * 1024,
                                       keep_mb * 1024 * 1024, stamp=stamp)
            if result:
                rotated.append({"name": action["name"], **result})
        except OSError as exc:
            errors.append(f"{action['name']} 轮转失败：{exc}")
        finally:
            lock_handle.close()
    return rotated, errors


def _cmd_cleanup(args, crew_dir: Path) -> int:
    days, max_mb, keep_mb = _cleanup_args(args)
    now = datetime.now(UTC)
    stale = _compose_stale_entries(crew_dir, days, now)
    log_actions = _runtime_log_actions(crew_dir, max_mb, keep_mb)
    mode = "apply" if args.apply else "dry-run"
    print(f"[{mode}] 运行目录清理：compose TTL >{days} 天；"
          f"日志 >{max_mb}MB 保留最新 {keep_mb}MB")
    for path, stamp in stale:
        print(f"  - compose 删除：{path.name}（run 时间 "
              f"{stamp.astimezone().strftime('%Y-%m-%d %H:%M')}）")
    for action in log_actions:
        print(f"  - 日志轮转：{action['name']} {action['before']} → "
              f"≈{action['after']} 字节（删最早部分，不备份）")
    if not stale and not log_actions:
        print("  无可清理项（零写入）。")
        return 0
    if not args.apply:
        print("  提示：dry-run 未写入；--apply 才删除/轮转。")
        return 0
    deleted, errors = _delete_compose_dirs(stale)
    rotated, rotate_errors = _rotate_runtime_logs(log_actions, max_mb, keep_mb, now)
    errors += rotate_errors
    audit_warning = _append_cleanup_log(crew_dir, {
        "ts": utc_now(),
        "kind": "runtime-cleanup",
        "composeTtlDays": days,
        "logMaxMb": max_mb,
        "logKeepMb": keep_mb,
        "source": Path(crew_dir).as_posix(),
        "composeDeleted": deleted,
        "logsRotated": rotated,
        "items": [{"path": p.name, "runTime": s.isoformat()} for p, s in stale],
    })
    print(f"  已删除 compose {deleted} 个；已轮转日志 {len(rotated)} 个。")
    for item in rotated:
        print(f"    - {item['name']}：{item['before']} → {item['after']} "
              f"（删 {item['removed']} 字节）")
    for line in errors:
        print(f"  告警：{line}")
    if audit_warning:
        print(f"  告警：{audit_warning}")
    return 0
