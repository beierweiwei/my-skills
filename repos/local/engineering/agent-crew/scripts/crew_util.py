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
import shutil
import stat
import subprocess
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Iterator

# --- 规则/技能源副本清单（doctor skill.source 与 init --check 唯一实现） ---
# COPY_BASENAMES：规则与验收正文副本；项目内出现同名文件或 manifest 登记即为漂移。
# SOURCE_COPY_BASENAMES：技能源副本扫描口径 = 规则正文 + SKILL.md（守门扫描用）。
COPY_BASENAMES = ("crew-rules.md", "crew-acceptance.md",
                  "orchestration-guide.md", "plan-discipline.md",
                  "verification-redlines.md", "receipts.md")
SOURCE_COPY_BASENAMES = COPY_BASENAMES + ("SKILL.md",)
# 项目级 skills 目录由技能安装器管理；第三方目录同理，不判技能源副本。
PROJECT_SKILLS_PREFIXES = (".qoder/skills/", ".opencode/skills/")
THIRD_PARTY_DIRS = frozenset({".venv", "site-packages", "node_modules"})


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


# --- statusline ctx 文件源（T119） ---
# statusline 渲染时原子写 `<git-common-dir>/crew/ctx/<session>.json`（只写数字），
# guard/doctor 先读文件、10 分钟过期后回退 pane 抓屏；文件是快照，不替代实时读取。
CTX_DIR_NAME = "ctx"
CTX_FILE_TTL_SECONDS = 600  # 10 分钟无渲染即认为过期（空闲会话 ctx 不变，10 分钟足够新）
CTX_FILE_MAX_K = 2000.0  # 每 1M 的 k 值上限，超限视为异常数据


def parse_iso_epoch(value) -> float | None:
    """ISO 时间戳（`YYYY-MM-DDTHH:MM:SSZ` 或 `+00:00`）→ epoch 秒；非法返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def ctx_k_from_file(record) -> float | None:
    """statusline ctx 文件 → 每 1M 的 k 值（与 parse_ctx_k 同口径）。

    `used_percentage` 为官方预计算（input + cache 读写），优先使用；缺失时用
    `current_usage` 三项和 ÷ `context_window_size`。无有效信号返回 None。
    """
    if not isinstance(record, dict):
        return None
    try:
        pct = float(record.get("used_percentage"))
    except (TypeError, ValueError):
        pct = None
    if pct is not None and pct > 0:
        return pct * 10.0
    cu = record.get("current_usage")
    if not isinstance(cu, dict):
        return None
    try:
        size = float(record.get("context_window_size"))
        used = sum(float(cu.get(key) or 0) for key in (
            "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    except (TypeError, ValueError):
        return None
    if size <= 0 or used <= 0:
        return None
    return used / size * 1000.0


def read_ctx_file(crew_dir, *, pane: str = "", cwd: str = "",
                  session: str = "", now: float | None = None,
                  ttl: float = CTX_FILE_TTL_SECONDS) -> tuple[float | None, str]:
    """读 statusline 原子写的 ctx 快照：返回 (ctx_k|None, 说明)。

    匹配优先级（P1-1/P1-2 复核修复）：
    1. `session` 精确匹配文件 `session_id`（herdr `agent_session.value`，最可靠）；
    2. `pane` 精确匹配文件 `pane`（statusline 写 HERDR_PANE_ID）——仅当文件
       `session_id` 为空或等于当前 `session` 时采用；同 pane 但 session 不同
       视为会话重启前的旧快照，不采用（P1-2：否则重启后会误读旧值并误触发交接）；
    3. `cwd` 兜底——**仅限文件 `pane` 为空且候选唯一**（旧数据兼容）。同 cwd
       下带非空 pane 的其它会话快照一律不采用，宁可回退抓屏，也不把别人的
       ctx 当目标读数。

    会话 id 口径：Claude Code 的 herdr `agent_session.value` 与 statusline
    stdin `session_id` 实测一致；Qoder 的 transcript `sessionId` 与 herdr
    `agent_session.value` 实测一致（如进程 resume id），statusline 共用同一
    schema，按同一口径处理。若某 runtime 未来不一致，pane 分支会因 session
    不匹配回退抓屏——安全侧，不会误读。

    ts 过期、schema 非法、无有效 ctx 信号一律忽略，原因写进说明（调用方决定
    是否记日志）。没有可用匹配返回 `(None, 原因)`，调用方回退 pane 抓屏。
    """
    folder = Path(crew_dir) / CTX_DIR_NAME
    if not folder.is_dir():
        return None, "ctx 文件目录不存在"
    current = time.time() if now is None else now
    stale: list[str] = []
    bad: list[str] = []
    cwd_others: list[str] = []
    buckets: dict[int, list[tuple[float, float, str]]] = {}  # priority → [(ts, ctx_k, name)]
    cwd_key = str(cwd).rstrip("/") if cwd else ""
    session_key = str(session).strip()
    for path in sorted(folder.glob("*.json")):
        if not path.is_file():
            continue
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            bad.append(f"{path.name}（{type(exc).__name__}）")
            continue
        if not isinstance(record, dict):
            bad.append(f"{path.name}（非对象）")
            continue
        ts = parse_iso_epoch(record.get("ts"))
        if ts is None:
            bad.append(f"{path.name}（缺 ts）")
            continue
        if current - ts > ttl or ts - current > 60:
            stale.append(path.name)
            continue
        rec_pane = str(record.get("pane") or "").strip()
        rec_cwd = str(record.get("cwd") or "").rstrip("/")
        rec_session = str(record.get("session_id") or "").strip()
        priority = None
        if session_key and rec_session == session_key:
            priority = 0
        elif pane and rec_pane == pane:
            if session_key and rec_session and rec_session != session_key:
                # P1-2：同 pane 的旧会话快照（会话重启前），不采用。
                stale.append(f"{path.name}（pane 同、session 旧）")
                continue
            priority = 1
        elif cwd_key and rec_cwd == cwd_key and not rec_pane:
            priority = 2  # cwd 兜底只认 pane 为空的记录
        elif cwd_key and rec_cwd == cwd_key:
            cwd_others.append(path.name)
            continue
        if priority is None:
            continue
        ctx_k = ctx_k_from_file(record)
        if ctx_k is None or ctx_k <= 0 or ctx_k > CTX_FILE_MAX_K:
            bad.append(f"{path.name}（无有效 ctx）")
            continue
        buckets.setdefault(priority, []).append((ts, ctx_k, path.name))
    return _pick_ctx_candidate(buckets, stale, bad, cwd_others)


def _pick_ctx_candidate(buckets, stale: list[str], bad: list[str],
                        cwd_others: list[str]) -> tuple[float | None, str]:
    """按 session → pane → 无 pane 的 cwd（唯一）选一个候选并给出来源/回退原因。"""
    for priority in (0, 1, 2):
        items = buckets.get(priority)
        if not items:
            continue
        if priority == 2 and len(items) > 1:
            stale.append(f"cwd 候选不唯一（{len(items)} 个）")
            continue
        ts, ctx_k, name = max(items, key=lambda item: item[0])
        return ctx_k, f"statusline 文件 {name}"
    notes: list[str] = []
    if stale:
        notes.append(f"过期/不采用 {len(stale)} 个：{'；'.join(stale[:3])}")
    if cwd_others:
        notes.append(f"同 cwd 其它会话 {len(cwd_others)} 个"
                     "（pane 非空，不采用）")
    if bad:
        notes.append(f"忽略 {len(bad)} 个：{'；'.join(bad[:3])}")
    if not notes:
        notes.append("无匹配的 session/pane/cwd")
    return None, "；".join(notes)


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


# --- 副本缓存清理（T120） ---
CACHE_DIR_NAMES = ("__pycache__", ".pytest_cache")
CACHE_FILE_SUFFIXES = (".pyc", ".pyo")


def clean_cache_dirs(base: Path) -> list[str]:
    """删除副本目录内的 Python/测试缓存，返回已删相对路径。

    只在 base 目录内动作，不跟随符号链接；base 不是目录或本身是符号链接时
    不处理（安全删除）。先收目录再删文件，缓存目录内的 `.pyc` 随目录一并删除。
    """
    base = Path(base)
    try:
        if base.is_symlink() or not base.is_dir():
            return []
        targets: list[Path] = []
        for path in base.rglob("*"):
            if path.is_symlink():
                continue
            try:
                if path.is_dir() and path.name in CACHE_DIR_NAMES:
                    targets.append(path)
                elif path.is_file() and path.suffix in CACHE_FILE_SUFFIXES:
                    targets.append(path)
            except OSError:
                continue
    except OSError:
        return []
    removed: list[str] = []
    for path in sorted(targets, key=lambda item: len(item.parts)):
        try:
            if not path.exists():
                continue
            rel = path.relative_to(base).as_posix()
            if path.is_dir():
                shutil.rmtree(path)
                removed.append(rel + "/")
            else:
                path.unlink()
                removed.append(rel)
        except OSError:
            continue
    return removed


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


# --- 占用声明覆盖（T85 doctor / T98 preflight 唯一实现） ---
def git_status_paths(root: Path) -> list[str] | None:
    """`git status --porcelain -z -uall` 的改动路径；非 git 或失败返回 None。

    `-z` 免引号转义，含空格的路径原样返回；重命名/复制记录取新路径并跳过
    紧随其后的原路径记录。`-uall` 展开未跟踪目录为具体文件，避免整目录
    一条记录无法与占用键比对。
    """
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "-c", "core.quotepath=false",
             "status", "--porcelain", "-z", "-uall"],
            capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    paths: list[str] = []
    records = proc.stdout.split("\0")
    index = 0
    while index < len(records):
        entry = records[index]
        index += 1
        if len(entry) < 4:
            continue
        status, path = entry[:2], entry[3:]
        if "R" in status or "C" in status:
            index += 1  # 原路径记录：占用比对只取新路径
        paths.append(path)
    return paths


def occupancy_holders(crew: Path | None) -> dict:
    """读取 occupancy.json 占用表（files 容器或旧平铺格式）；损坏按空表。"""
    if crew is None:
        return {}
    path = Path(crew) / "occupancy.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    held = data.get("files") if isinstance(data, dict) and "files" in data else data
    return held if isinstance(held, dict) else {}


def _path_exempt(path: str, exempt) -> bool:
    """改动路径是否属于编排自写豁免（`.planning/**`、派生看板等）。"""
    for prefix in exempt or ():
        base = str(prefix).strip().rstrip("/")
        if base and (path == base or path.startswith(base + "/")):
            return True
    return False


def _path_covered(path: str, held: dict) -> bool:
    """改动路径是否有对应占用键（与 crew-ticket.overlap_keys 同口径：
    精确相等，或一方以 `/<另一方>` 结尾——兼容旧式子目录相对键）。"""
    return any(key == path or key.endswith("/" + path)
               or path.endswith("/" + key) for key in held)


def claim_coverage(root: Path, crew: Path | None, *,
                   exempt=()) -> dict:
    """工作区改动与占用记录按路径比对（O1 未声明检测，T98）。

    `exempt` 为编排自写路径前缀（`.planning/`、派生看板），不计入覆盖检查。
    返回 {"status": clean|claimed|unclaimed|skip, "changed": [计入的改动],
    "held": {...}, "uncovered": [未覆盖改动], "reason": str}；只做提醒依据，
    不改变任何退出码。判定口径：改动有对应占用＝已声明，而非「占用表非空」。
    """
    changed = git_status_paths(root)
    if changed is None:
        return {"status": "skip", "changed": [], "held": {}, "uncovered": [],
                "reason": "非 git 项目或 git 不可用"}
    relevant = [path for path in changed if not _path_exempt(path, exempt)]
    if not relevant:
        reason = ("工作区干净" if not changed
                  else "改动均为编排自写路径（.planning/派生看板）")
        return {"status": "clean", "changed": [], "held": {}, "uncovered": [],
                "reason": reason}
    held = occupancy_holders(crew)
    uncovered = [path for path in relevant if not _path_covered(path, held)]
    if not uncovered:
        return {"status": "claimed", "changed": relevant, "held": held,
                "uncovered": [], "reason": ""}
    return {"status": "unclaimed", "changed": relevant, "held": held,
            "uncovered": uncovered, "reason": ""}
