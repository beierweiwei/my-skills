"""L0 共享 IO 原语与占用覆盖（行为与 scripts/crew_util.py 一致，P2 起按需扩展）。

只依赖标准库，不 import 上层模块。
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
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

# --- 规则/技能源副本清单（doctor skill.source 与 init --check 唯一实现） ---
COPY_BASENAMES = ("crew-rules.md", "crew-acceptance.md",
                  "verification-redlines.md", "receipts.md")
SOURCE_COPY_BASENAMES = COPY_BASENAMES + ("SKILL.md",)
PROJECT_SKILLS_PREFIXES = (".qoder/skills/", ".opencode/skills/")
THIRD_PARTY_DIRS = frozenset({".venv", "site-packages", "node_modules"})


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


def _agent_str(agent: dict, keys: tuple[str, ...]) -> str:
    for key in keys:
        value = agent.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def agent_ctx_keys(agent) -> tuple[str, str, str]:
    """从 herdr/worker 记录取 ctx 文件匹配键：(pane, cwd, session)。"""
    if not isinstance(agent, dict):
        return "", "", ""
    pane = _agent_str(agent, ("pane_id", "pane"))
    cwd = _agent_str(agent, ("cwd", "foreground_cwd"))
    session = ""
    info = agent.get("agent_session")
    if isinstance(info, dict):
        value = info.get("value")
        if isinstance(value, str) and value.strip():
            session = value.strip()
    if not session:
        session = _agent_str(agent, ("session_id", "sessionId"))
    return pane, cwd, session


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
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def ctx_k_from_file(record) -> float | None:
    """statusline ctx 文件 → 每 1M 的 k 值（ctx 口径：k/1M）。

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


def read_ctx_file(crew_dir, *, pane: str = "", cwd: str = "",  # noqa: C901, PLR0912, PLR0913
                  session: str = "", now: float | None = None,
                  ttl: float = CTX_FILE_TTL_SECONDS) -> tuple[float | None, str]:
    """读 statusline 原子写的 ctx 快照：返回 (ctx_k|None, 说明)。

    匹配优先级（P1-1/P1-2 复核修复）：
    1. `session` 精确匹配文件 `session_id`（herdr `agent_session.value`，最可靠）；
    2. `pane` 精确匹配文件 `pane`（statusline 写 HERDR_PANE_ID）——仅当文件
       `session_id` 为空或等于当前 `session` 时采用；同 pane 但 session 不同
       视为会话重启前的旧快照，不采用（P1-2：否则重启后会误读旧值并误触发交接）；
    3. `cwd` 兜底——**仅限文件 `pane` 为空且候选唯一**（旧数据兼容）。同 cwd
       下带非空 pane 的其它会话快照一律不采用，宁可返回未知，也不把别人的
       ctx 当目标读数。

    会话 id 口径：Claude Code 的 herdr `agent_session.value` 与 statusline
    stdin `session_id` 实测一致；Qoder 的 transcript `sessionId` 与 herdr
    `agent_session.value` 实测一致（如进程 resume id），statusline 共用同一
    schema，按同一口径处理。若某 runtime 未来不一致，pane 分支会因 session
    不匹配返回未知——安全侧，不会误读。

    ts 过期、schema 非法、无有效 ctx 信号一律忽略，原因写进说明。没有可用
    匹配返回 `(None, 原因)`，调用方按 ctx 未知处理（不读屏）。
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


def _valid_ctx_k(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if 0 < value <= CTX_FILE_MAX_K else None


def _ctx_last_known_from_state(crew: Path, pane: str) -> float | None:
    if not pane:
        return None
    try:
        state = json.loads(
            (crew / "guard.state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    section = state.get("ctxRead") if isinstance(state, dict) else None
    record = section.get(pane) if isinstance(section, dict) else None
    return _valid_ctx_k(record.get("lastKnownCtx")) if isinstance(record, dict) else None


def _snapshot_match_priority(record: dict, pane: str, session: str) -> int | None:
    rec_pane = str(record.get("pane") or "").strip()
    rec_session = str(record.get("session_id") or "").strip()
    if session and rec_session == session:
        return 0
    if pane and rec_pane == pane:
        if session and rec_session and rec_session != session:
            return None  # 同 pane 旧会话快照，不当作当前最后已知
        return 1
    return None


def _snapshot_candidate(path: Path, pane: str,
                        session: str) -> tuple[int, float, float, str] | None:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    ts = parse_iso_epoch(record.get("ts"))
    if ts is None:
        return None
    priority = _snapshot_match_priority(record, pane, session)
    if priority is None:
        return None
    ctx_k = ctx_k_from_file(record)
    if ctx_k is None or ctx_k <= 0 or ctx_k > CTX_FILE_MAX_K:
        return None
    return priority, ts, ctx_k, path.name


def _ctx_last_known_from_snapshots(crew: Path, pane: str,
                                   session: str) -> tuple[float | None, str]:
    folder = crew / CTX_DIR_NAME
    buckets: dict[int, list[tuple[float, float, str]]] = {}
    if folder.is_dir():
        for path in sorted(folder.glob("*.json")):
            if not path.is_file():
                continue
            item = _snapshot_candidate(path, pane, session)
            if item is None:
                continue
            priority, ts, ctx_k, name = item
            buckets.setdefault(priority, []).append((ts, ctx_k, name))
    for priority in (0, 1):
        items = buckets.get(priority)
        if items:
            _ts, ctx_k, name = max(items, key=lambda item: item[0])
            return ctx_k, f"ctx 快照 {name}"
    return None, ""


def _alert_line_ctx_k(entry) -> float | None:
    if not isinstance(entry, dict):
        return None
    match = re.search(
        r"最后已知 ctx\s*([0-9]+(?:\.[0-9]+)?)k/1M",
        str(entry.get("line") or ""))
    return _valid_ctx_k(float(match.group(1))) if match else None


def _ctx_last_known_from_alerts(crew: Path,
                                pane: str) -> tuple[float | None, str]:
    if not pane:
        return None, ""
    try:
        doc = json.loads(
            (crew / "guard.ctxalert.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, ""
    alerts = doc.get("alerts") if isinstance(doc, dict) else None
    entries = alerts.get(pane) if isinstance(alerts, dict) else None
    found: list[tuple[float, float, str]] = []
    if isinstance(entries, dict):
        for kind, entry in entries.items():
            ctx_k = _alert_line_ctx_k(entry)
            if ctx_k is None:
                continue
            epoch = parse_iso_epoch(entry.get("generated_epoch")) or 0.0
            found.append((epoch, ctx_k, str(kind)))
    if not found:
        return None, ""
    _epoch, ctx_k, kind = max(found, key=lambda item: item[0])
    return ctx_k, f"guard.ctxalert.json {kind}"


def read_ctx_last_known(crew_dir, *, pane: str = "",
                        session: str = "") -> tuple[float | None, str]:
    """无新鲜 statusline 时的最后已知 ctx 水位（既有真源，不新建存储）。

    仅做目标 (pane, session) 精确匹配，不采用同 cwd 其它会话：
    1. `guard.state.json` `ctxRead[pane].lastKnownCtx`（guard 持久化）；
    2. `<crew>/ctx/*.json` 精确 session/pane 最新快照（含过期文件，旧
       session 不采用）；
    3. `guard.ctxalert.json` 告警行「最后已知 ctx Xk/1M」（按时间最新）。
    返回 (ctx_k|None, 来源说明)；无记录返回 (None, "")。
    """
    crew = Path(crew_dir)
    pane_key = str(pane or "").strip()
    session_key = str(session or "").strip()
    known = _ctx_last_known_from_state(crew, pane_key)
    if known is not None:
        return known, f"guard.state.json ctxRead[{pane_key}]"
    known, source = _ctx_last_known_from_snapshots(crew, pane_key, session_key)
    if known is not None:
        return known, source
    return _ctx_last_known_from_alerts(crew, pane_key)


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


def lock_held(path: Path) -> tuple[bool, str]:
    """非阻塞探测文件是否被 flock 持有；返回 (held, error)。

    只读打开：锁文件在 is_file 与 open 之间被删时返回 (False, 原因)，
    不会留下空锁文件污染后续判断。
    """
    try:
        with open(path, encoding="utf-8") as handle:
            try:
                flock(handle, blocking=False)
            except OSError:
                return True, ""
            funlock(handle)
            return False, ""
    except OSError as exc:
        return False, str(exc)


CACHE_DIR_NAMES = ("__pycache__", ".pytest_cache")
CACHE_FILE_SUFFIXES = (".pyc", ".pyo")

def clean_cache_dirs(base: Path) -> list[str]:  # noqa: C901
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


# --- 占用声明覆盖（T85 doctor / T98 preflight 唯一实现） ---
def git_status_paths(root: Path) -> list[str] | None:
    """`git status --porcelain -z -uall` 的改动路径；非 git 或失败返回 None。

    `-z` 免引号转义，含空格的路径原样返回；重命名/复制记录取新路径并跳过
    紧随其后的原路径记录。`-uall` 展开未跟踪目录为具体文件，避免整目录
    一条记录无法与占用键比对。
    """
    try:
        proc = subprocess.run(  # noqa: S603, S607
            ["git", "-C", str(root), "-c", "core.quotepath=false",  # noqa: S607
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
