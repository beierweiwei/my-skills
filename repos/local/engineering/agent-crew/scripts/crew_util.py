#!/usr/bin/env python3
"""共享小工具（唯一实现）：ctx 解析、原子写、flock。

本模块只依赖 stdlib，不 import 任何本地模块（避免循环依赖）；各脚本原实现
的参数/输出/退出码/文件格式保持不变，仅把重复函数体收敛到此处。
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Iterator

# --- UTC 时间戳（各脚本唯一实现） ---
def utc_now() -> str:
    """UTC ISO 秒级时间戳（`YYYY-MM-DDTHH:MM:SSZ`）。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- pid 存活与锁 pid 解析（唯一实现） ---
def pid_alive(pid: int) -> bool:
    """pid 存活：ProcessLookupError/OverflowError=死；PermissionError=活；
    其余 OSError 按死处理（值守/体检不因坏 pid 崩溃）。"""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OverflowError:
        return False
    except OSError:
        return False
    return True


def lock_text_pid(text: str) -> int | None:
    """锁文件 pid 解析：JSON 对象取 pid 字段，否则取首行首列；失败返回 None。"""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        data = None
    if isinstance(data, dict):
        try:
            return int(data.get("pid"))
        except (ValueError, TypeError):
            return None
    try:
        return int(text.strip().split()[0])
    except (ValueError, IndexError):
        return None


# --- ctx 解析（crew-guard / dispatch / crew-preflight 共用） ---
CTX_RE = re.compile(
    r"ctx\s*\(?\s*(?:"
    r"(?P<used>\d+(?:\.\d+)?)\s*k\s*/\s*(?P<total>\d+(?:\.\d+)?)\s*(?P<unit>[kKmM])"
    r"|(?P<percent>\d+(?:\.\d+)?)\s*%"
    r")\s*\)?",
    re.IGNORECASE,
)
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def parse_ctx_k(text: str) -> float | None:
    """从 `herdr pane read` 文本解析 ctx，统一折算为每 1M 的 k 值。

    兼容 `ctx (412k/1M)`、`ctx 75.4k/1M`（小数）、`ctx ( 75.4k / 1M )`、
    `ctx 62.3%`（百分比折算为 623）；多行取最后一个匹配。解析失败
    （含 `ctx unknown`、空串、缺总量 `ctx 75.4k`）返回 None，不抛异常。
    """
    if not isinstance(text, str):
        return None
    matches = list(CTX_RE.finditer(ANSI_RE.sub("", text)))
    if not matches:
        return None
    match = matches[-1]
    percent = match.group("percent")
    if percent is not None:
        return float(percent) * 10.0
    used = float(match.group("used"))
    total = float(match.group("total"))
    if total <= 0:
        return None
    total_k = total * (1000.0 if match.group("unit").lower() == "m" else 1.0)
    return used / total_k * 1000.0


# --- ctx 多源重试读取（T114/FB-084，guard 与 doctor 共用唯一实现） ---
# 单次 `herdr pane read` 实测约 0.34s。T92 的 3 次 recent + visible 总窗口约
# 2.4s，短于面板重绘缺状态行的实测窗口约 3.6s，一次长重绘可让整轮读取失败。
# 计划保持 T92 的前三读（成功路径零延迟），失败后继续 visible → detection →
# 再补一次 recent，总延迟 4.0s，含调用耗时约 6s，覆盖 3.6s 瞬态。
CTX_READ_PLAN: tuple[tuple[str, float], ...] = (
    ("recent", 0.0),
    ("recent", 0.5),
    ("recent", 0.5),
    ("visible", 0.0),
    ("detection", 1.5),
    ("recent", 1.5),
)
CTX_SOURCE_NAMES = {
    "recent": "recent 快照",
    "visible": "visible 快照",
    "detection": "detection 快照",
}


def read_ctx_k(pane: str, read, *, sleep=time.sleep,
               plan: tuple[tuple[str, float], ...] = CTX_READ_PLAN
               ) -> tuple[float | None, str, str]:
    """按计划多源读取 pane ctx；返回 (ctx_k|None, 失败原因, 最近一次原始文本)。

    `read(source, pane) -> str` 由调用方注入（guard 可替换为可测桩，doctor 用
    herdr_cli）。正常首读成功不 sleep；仅失败路径按计划的延迟序列等待。
    """
    last_reason = "快照缺 ctx 状态行"
    last_text = ""
    for source, delay in plan:
        if delay:
            sleep(delay)
        label = CTX_SOURCE_NAMES.get(source, source)
        try:
            text = read(source, pane)
        except Exception as exc:  # noqa: BLE001 - 单次失败按瞬态继续下一源
            last_reason = f"{label}读取失败：{type(exc).__name__}: {exc}"
            continue
        last_text = text if isinstance(text, str) else ""
        ctx_k = parse_ctx_k(last_text)
        if ctx_k is not None:
            return ctx_k, "", last_text
        last_reason = f"{label}缺 ctx 状态行"
    return None, f"{last_reason}；多源重试仍不可解析", last_text


# --- 原子写（同目录临时文件 + fsync + os.replace） ---
def _existing_mode(path: Path) -> int | None:
    try:
        return stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return None


def atomic_write_bytes(path: Path, data: bytes, *, mode: int | None = None,
                       sync_dir: bool = False) -> None:
    """同目录临时文件 + fsync + os.replace；异常时清理临时文件。

    mode 缺省沿用目标现有权限（目标不存在时保持 mkstemp 的 0600）。
    sync_dir=True 额外 fsync 父目录（plan-archive 归档持久性口径）。
    """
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
    atomic_write_bytes(path, text.encode("utf-8"), mode=mode, sync_dir=sync_dir)


def atomic_write_json(path: Path, data, *, mode: int | None = None) -> None:
    atomic_write_text(
        path, json.dumps(data, ensure_ascii=False, indent=2) + "\n", mode=mode)


# --- flock（持有/释放 + 非阻塞探测） ---
def flock(handle: IO, *, exclusive: bool = True, blocking: bool = True) -> None:
    """对已打开文件取 flock；非阻塞冲突抛 OSError。"""
    flags = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    if not blocking:
        flags |= fcntl.LOCK_NB
    fcntl.flock(handle.fileno(), flags)


def funlock(handle: IO) -> None:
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


def lock_held(path: Path) -> tuple[bool, str]:
    """非阻塞探测文件是否被 flock 持有；返回 (held, error)。

    只读打开：锁文件在 is_file 与 open 之间被删时返回 (False, 原因)，
    不会留下空锁文件污染后续判断。
    """
    try:
        with open(path, "r", encoding="utf-8") as handle:
            try:
                flock(handle, blocking=False)
            except OSError:
                return True, ""
            funlock(handle)
            return False, ""
    except OSError as exc:
        return False, str(exc)
