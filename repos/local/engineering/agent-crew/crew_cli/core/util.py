"""L0 共享 IO 原语最小集（行为与 scripts/crew_util.py 一致，P2 起按需扩展）。

只依赖标准库，不 import 上层模块。
"""

from __future__ import annotations

import fcntl
import json
import os
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import IO


def utc_now() -> str:
    """UTC ISO 秒级时间戳（`YYYY-MM-DDTHH:MM:SSZ`）。"""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _existing_mode(path: Path) -> int | None:
    try:
        return stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return None


def atomic_write_bytes(path: Path, data: bytes, *, mode: int | None = None,
                       sync_dir: bool = False) -> None:
    """同目录临时文件 + fsync + os.replace；异常时清理临时文件。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if mode is None:
        mode = _existing_mode(path)
    fd, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise
    if sync_dir:
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)


def atomic_write_text(path: Path, text: str, *, mode: int | None = None,
                      sync_dir: bool = False) -> None:
    """原子写 UTF-8 文本。"""
    atomic_write_bytes(path, text.encode("utf-8"), mode=mode, sync_dir=sync_dir)


def atomic_write_json(path: Path, data, *, mode: int | None = None) -> None:
    """原子写 JSON（indent=2，末尾换行）。"""
    atomic_write_text(
        path, json.dumps(data, ensure_ascii=False, indent=2) + "\n", mode=mode)


def flock(handle: IO, *, exclusive: bool = True, blocking: bool = True) -> None:
    """对已打开文件取 flock；非阻塞冲突抛 OSError。"""
    flags = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    if not blocking:
        flags |= fcntl.LOCK_NB
    fcntl.flock(handle.fileno(), flags)


def funlock(handle: IO) -> None:
    """释放 flock。"""
    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def file_lock(path: Path, *, exclusive: bool = True,
              blocking: bool = True) -> Iterator[None]:
    """打开/创建锁文件并持锁；退出释放。非阻塞冲突抛 OSError。"""
    with open(Path(path), "a+", encoding="utf-8") as handle:
        flock(handle, exclusive=exclusive, blocking=blocking)
        try:
            yield
        finally:
            funlock(handle)
