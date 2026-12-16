"""init 备份/锁/日志/配置准备（写前备份与 manifest 读取）。"""

from __future__ import annotations

import json
import os
import shutil
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from ...core import util as crew_util
from ...core.paths import CrewPathsError, crew_dir, git_common_dir_reason
from .common import (
    BACKUP_KEEP,
    DEFAULT_ROLES,
    INSTALL_LOG_REL,
    MANIFEST_REL,
    SKILL_DIR,
    InitError,
    InitLocked,
    _deep_merge,
    _script_relative_root,
    _scrub_hooks,
    atomic_write_text,
    existing_config_path,
    load_defaults,
    project_slug,
    sha256_file_raw,
    utc_now,
)


def _crew_dir(root: Path) -> Path:
    try:
        return crew_dir(root)
    except CrewPathsError as exc:
        raise InitError(f"运行时目录解析失败：{exc}") from exc


_pid_alive = crew_util.pid_alive

_lock_text_pid = crew_util.lock_text_pid

GUARD_START_HINT = (
    "提示：未检测到值守 guard（guard.lock 缺失或 pid 不活）；自动叫醒不会发生。"
    "启动：python3 scripts/crew-guard.py"
)


def guard_absent_hint(root: Path) -> str | None:
    """值守不在跑时返回提示行（FB-028）；存活/未安装/非 git 返回 None。"""
    if read_manifest(root) is None or not existing_config_path(root).is_file():
        return None
    common, _code, _detail = git_common_dir_reason(root)
    if common is None:
        return None  # 非 git 回落目录：静默
    try:
        crew = crew_dir(root)
    except CrewPathsError:
        return None
    try:
        text = (crew / "guard.lock").read_text(encoding="utf-8")
    except OSError:
        text = ""
    if text:
        pid = _lock_text_pid(text)
        if pid is not None and pid > 0 and _pid_alive(pid):
            return None
    return GUARD_START_HINT


def acquire_owner(root: Path) -> Path | None:
    """整个 init/refresh 期间的并发属主（pid 文件）；存活则拒绝，崩溃遗留可回收。"""
    crew = _crew_dir(root)
    crew.mkdir(parents=True, exist_ok=True)
    path = crew / "init.owner.json"
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            pid = None
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                pid = int(data.get("pid"))
            except (OSError, ValueError, TypeError):
                pid = None
            if pid and pid != os.getpid() and _pid_alive(pid):
                return None
            try:
                path.unlink()
            except OSError:
                return None
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"pid": os.getpid(), "startedAt": utc_now()}) + "\n")
        return path
    return None


def release_owner(path: Path | None) -> None:
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


@contextmanager
def init_lock(root: Path):
    crew = _crew_dir(root)
    crew.mkdir(parents=True, exist_ok=True)
    lock_path = crew / "init.lock"
    handle = lock_path.open("a+", encoding="utf-8")
    try:
        try:
            crew_util.flock(handle, blocking=False)
        except OSError as exc:
            raise InitLocked(str(exc)) from exc
        yield
    finally:
        if handle.closed is False:
            try:
                lock_path.unlink(missing_ok=True)  # 持锁删除：其他实例非阻塞退出
            except OSError:
                pass
        handle.close()


def append_install_log(root: Path, entry: dict) -> None:
    path = root / INSTALL_LOG_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line)
        handle.flush()
        os.fsync(handle.fileno())


def create_backup(root: Path, action: str, paths: list[Path],
                  extra: dict | None = None, keep: int = BACKUP_KEEP) -> str | None:
    existing = [path for path in paths if path.is_file()]
    if not existing:
        return None
    crew = _crew_dir(root)
    base = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")  # noqa: UP017
    backup_id = base
    counter = 1
    while (crew / "backups" / backup_id).exists():
        backup_id = f"{base}-{counter}"
        counter += 1
    directory = crew / "backups" / backup_id
    files: list[dict] = []
    for path in existing:
        rel = path.relative_to(root).as_posix()
        target = directory / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(path.read_bytes())
        files.append({"path": rel, "sha256": sha256_file_raw(path),
                      "size": path.stat().st_size})
    payload = {
        "schemaVersion": 1,
        "backupId": backup_id,
        "action": action,
        "createdAt": utc_now(),
        "root": str(root),
        "files": files,
    }
    if extra:
        payload.update(extra)
    atomic_write_text(directory / "backup-manifest.json",
                      json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    _prune_backups(crew, action, keep)
    return backup_id


def _prune_backups(crew: Path, action: str, keep: int) -> list[str]:
    """清理同 action 旧备份（按 backup-manifest.json 的 action 过滤），保留最近 keep 份。

    目录名含 UTC 时间戳 + 同秒 counter，字典序即时间序；无 manifest 的残留目录
    （写入中断）优先清理。keep<=0 不清理。返回被删除的 backup id。
    """
    if keep <= 0:
        return []
    base = crew / "backups"
    if not base.is_dir():
        return []
    same: list[tuple[str, bool]] = []  # (backup_id, has_manifest)
    for directory in base.iterdir():
        if not directory.is_dir():
            continue
        manifest = directory / "backup-manifest.json"
        if not manifest.is_file():
            same.append((directory.name, False))
            continue
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            same.append((directory.name, False))
            continue
        if data.get("action") == action:
            same.append((directory.name, True))
    same.sort(key=lambda item: item[0])
    removed = [backup_id for backup_id, _ in same[:-keep]] if len(same) > keep else []
    for backup_id in removed:
        shutil.rmtree(base / backup_id, ignore_errors=True)
    return removed


def read_manifest(root: Path) -> dict | None:
    path = root / MANIFEST_REL
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _backup_before_write(root: Path, action: str, paths: list[Path]) -> str | None:
    """写前备份（FB-063/A2）：IO 失败抛 OSError（调用方中止写入，不静默）。

    备份落 `<crew-dir>/backups/<UTC>/`（含 sha256 清单），同 action 保留最近
    BACKUP_KEEP 份；无既有文件（全新写入）返回 None。
    人工回滚：`cp <crew-dir>/backups/<id>/<相对路径> <项目>/<相对路径>`；
    orchestration.json 类备份亦可用 `python3 scripts/upgrade.py --rollback <id>`
    （upgrade 只还原 scripts/ 与 orchestration.json，不含 manifest）。
    """
    backup_id = create_backup(root, action, paths)
    if backup_id is not None:
        crew = _crew_dir(root)
        first_rel = next(
            (path.relative_to(root) for path in paths if path.is_file()), None)
        hint = (f"（回滚：cp {crew / 'backups' / backup_id / first_rel} "
                f"{root / first_rel}）" if first_rel is not None else "")
        print(f"{action}: 写前备份 → {backup_id}{hint}")
    return backup_id


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

def load_config(root: Path, templates: Path | None = None) -> tuple[dict, dict | None]:
    """返回合并后的配置与磁盘原值；损坏时抛 InitError（不静默覆盖）。"""
    defaults = load_defaults(templates)
    path = existing_config_path(root)
    if not path.exists():
        return defaults, None
    try:
        existing = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InitError(f"配置损坏（{path}）：{exc}；先修复或删除后重跑") from exc
    if not isinstance(existing, dict):
        raise InitError(f"配置必须是 JSON 对象：{path}")
    merged = _deep_merge(defaults, existing)
    return merged, existing


def prepare_config(root: Path, cfg: dict, existing: dict | None, skill_version: str,
                   source_dir: Path | None = None) -> dict:
    cfg = json.loads(json.dumps(cfg))
    cfg["projectName"] = cfg.get("projectName") or root.name
    cfg["projectId"] = cfg.get("projectId") or project_slug(cfg["projectName"])
    cfg["skillRoot"] = cfg.get("skillRoot") or _script_relative_root(
        root, source_dir or SKILL_DIR)
    cfg["skillVersion"] = skill_version
    roles = cfg.get("roles")
    if not isinstance(roles, dict) or not isinstance(roles.get("enabled"), list) \
            or not roles.get("enabled"):
        cfg["roles"] = json.loads(json.dumps(DEFAULT_ROLES))
    _scrub_hooks(cfg)
    return cfg


# ---------------------------------------------------------------------------
# 角色 stub / 脚本 / AGENTS
# ---------------------------------------------------------------------------
