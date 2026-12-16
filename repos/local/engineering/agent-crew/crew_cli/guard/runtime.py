"""guard 运行时桥接：herdr/dispatch/reaper/plan-status、锁、轮转、状态清理、交接字段校验。"""

from __future__ import annotations

import json
import os
import subprocess  # noqa: F401  # 兼容：旧测试经模块 globals 打桩 subprocess.run
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ..core import herdr_cli
from ..core import util as crew_util
from ..docmodel import plan_doc
from . import wake_digest as guard_wake_digest
from .config import resolve_helm_name
from .constants import (
    CTX_ALERT_ARCHIVE_FILE,
    DEGRADED_NOTIFY_FILE,
    PROMPT_QUEUE_FLUSH_RETRY_SECONDS,
    PROMPT_QUEUE_MAX_AGE_SECONDS,
)
from .helpers import (
    _queue_deadline,
    _queue_first_message,
)


def herdr_agents() -> list[dict]:
    try:
        return herdr_cli.agents()
    except herdr_cli.HerdrError as exc:
        raise RuntimeError(str(exc)) from exc

def herdr_panes() -> list[dict]:
    try:
        return herdr_cli.panes()
    except herdr_cli.HerdrError as exc:
        raise RuntimeError(str(exc)) from exc

def herdr_tabs() -> list[dict]:
    try:
        return herdr_cli.tabs()
    except herdr_cli.HerdrError as exc:
        raise RuntimeError(str(exc)) from exc

def herdr_prompt(name: str, message: str) -> bool:
    try:
        herdr_cli.prompt(name, message, timeout=60)
        return True
    except (herdr_cli.HerdrError, OSError):
        return False

def herdr_pane_send_keys(pane: str, keys: tuple[str, ...] = ()) -> bool:
    """T219：向 pane 发送按键（清空兜底）；失败返回 False，由调用方 fail-closed。"""
    if not pane or not keys:
        return False
    try:
        herdr_cli.run(["pane", "send-keys", pane, *keys], timeout=5)
        return True
    except (herdr_cli.HerdrError, OSError):
        return False

def herdr_process_info(pane: str) -> dict:
    """T130：pane 前台进程信息（crew_workers 判后台 shell 用；失败抛 RuntimeError）。"""
    try:
        return herdr_cli.pane_process_info(pane)
    except herdr_cli.HerdrError as exc:
        raise RuntimeError(str(exc)) from exc

def run_main_capture(module, argv: list[str]) -> tuple[int, str, str]:
    """进程内调用包内 CLI main(argv)，捕获 stdout/stderr 与退出码（等价子进程语义）。"""
    import contextlib
    import io
    import traceback

    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = int(module.main(argv))
    except SystemExit as exc:
        code = exc.code
        rc = code if isinstance(code, int) else (0 if code is None else 1)
    except Exception:  # noqa: BLE001 - 与子进程非 0 退出等价
        err.write(traceback.format_exc())
        rc = 1
    return rc, out.getvalue(), err.getvalue()

def run_dispatch(root: Path, args: list[str]) -> tuple[int, str, str]:
    """进程内调用 dispatch 包 CLI（等价旧子进程 crew dispatch 调用）。"""
    from ..dispatch import cli as dispatch_cli
    return run_main_capture(dispatch_cli, ["--root", str(root), *args])

def run_reaper_apply(root: Path, crew_dir: Path) -> tuple[int, str]:
    """周期回收：进程内调用包内 reaper（--apply --json），失败由调用方记日志。

    包内模块缺失/异常返回非 0（-1 表示不可用）；不抛异常、不阻断值守。
    """
    try:
        from ..reaper import cli as reaper_cli
    except ImportError:
        return -1, "crew reaper 不存在（跳过周期回收）"
    rc, out, err = run_main_capture(
        reaper_cli, ["--root", str(root), "--crew-dir", str(crew_dir),
                     "--apply", "--json"])
    return rc, (out + err).strip()

def herdr_notify(title: str, body: str) -> bool:
    """返回通知是否真实送达；非 0 退出按失败返回 False（A-3 审计真实性）。"""
    if os.environ.get("HERDR_ENV") != "1":
        return False
    try:
        herdr_cli.notify(title, body, timeout=5)
        return True
    except (herdr_cli.HerdrError, OSError):
        return False

def run_plan_status_args(root: Path, args: list[str]) -> tuple[int, str]:
    """按 argv 列表调用包内 plan status（多参数逐元素，禁止拼成单参数串）。"""
    from ..plan import status as plan_status_cli
    rc, out, err = run_main_capture(plan_status_cli, [*args, "--root", str(root)])
    return rc, (out + err).strip()

def run_plan_status(root: Path, flag: str) -> tuple[int, str]:
    return run_plan_status_args(root, [flag])

def acquire_lock(crew_dir: Path):
    """单实例锁；拿不到返回 None（第二实例静默退出）。"""
    crew_dir.mkdir(parents=True, exist_ok=True)
    handle = (crew_dir / "guard.lock").open("a+", encoding="utf-8")
    try:
        crew_util.flock(handle, blocking=False)
    except OSError:
        handle.close()
        return None
    handle.seek(0)
    handle.truncate()
    handle.write(f"{os.getpid()}\n")
    handle.flush()
    return handle

atomic_write_text = crew_util.atomic_write_text

atomic_write_json = crew_util.atomic_write_json

def rotate_log_locked(path: Path, max_bytes: int, keep_bytes: int,
                      *, stamp: str) -> dict | None:
    """T227：日志滑动窗口（调用方必须持有 guard.log.lock 排他锁）。

    超过 max_bytes 时删除最早部分、保留最新 keep_bytes；按换行字节对齐
    （UTF-8 多字节字符不含 0x0A，中文不会截断）；原子替换、不留 .1/.gz 备份。
    返回 {before, after, removed}；未触发返回 None。
    """
    try:
        before = path.stat().st_size
    except FileNotFoundError:
        return None
    if before <= max_bytes:
        return None
    keep = max(0, min(keep_bytes, before))
    offset = before - keep
    tmp = path.with_name(path.name + ".rotate.tmp")
    try:
        with path.open("rb") as handle:
            if offset > 0:
                handle.seek(offset - 1)
                prev = handle.read(1)
                handle.seek(offset)
                tail = handle.read()
                if prev != b"\n":
                    # 起点落在行中：丢弃该残行，从下一行行首开始。
                    newline = tail.find(b"\n")
                    tail = tail[newline + 1:] if newline >= 0 else b""
            else:
                tail = handle.read()
        mode = path.stat().st_mode & 0o777
        note = (f"{stamp} 日志轮转：原 {before} 字节，删除最早 "
                f"{before - len(tail)} 字节，保留 {len(tail)} 字节\n").encode()
        with tmp.open("wb") as handle:
            handle.write(note)
            handle.write(tail)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        try:
            os.chmod(path, mode)
        except OSError:
            pass  # 权限继承失败不影响轮转结果
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
    return {"before": before, "after": len(note) + len(tail),
            "removed": before - len(tail)}

def _remove_if_stale(path: Path, now: float, ttl_seconds: float) -> bool:
    try:
        stale = now - path.stat().st_mtime > ttl_seconds
    except OSError:
        return False
    if not stale:
        return False
    try:
        path.unlink()
    except OSError:
        return False
    return True

def prune_runtime_state(crew_dir: Path, now: float, ttl_seconds: float,  # noqa: C901, PLR0912
                        archive_max_lines: int) -> dict:
    """T227：清理过期状态文件；只命中已知前缀，活跃文件按 mtime 保护。"""
    removed: list[str] = []
    trimmed: list[str] = []
    for path in crew_dir.glob("guard.ctxfail-*.txt"):
        if _remove_if_stale(path, now, ttl_seconds):
            removed.append(path.name)
    for name in (guard_wake_digest.DIGEST_FILE,):
        path = crew_dir / name
        if path.exists() and _remove_if_stale(path, now, ttl_seconds):
            removed.append(name)
    notify = crew_dir / DEGRADED_NOTIFY_FILE
    if notify.exists():
        data = None
        try:
            data = json.loads(notify.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict):
            kept = {
                str(key): value for key, value in data.items()
                if isinstance(value, (int, float))
                and not isinstance(value, bool)
                and now - float(value) <= ttl_seconds}
            if kept != data:
                try:
                    if kept:
                        atomic_write_json(notify, kept)
                    else:
                        notify.unlink()
                    removed.append(
                        f"{DEGRADED_NOTIFY_FILE}({len(data) - len(kept)} 条)")
                except OSError:
                    pass
        elif _remove_if_stale(notify, now, ttl_seconds):
            removed.append(DEGRADED_NOTIFY_FILE)
    archive = crew_dir / CTX_ALERT_ARCHIVE_FILE
    if archive.exists():
        try:
            lines = archive.read_text(encoding="utf-8").splitlines()
            if len(lines) > archive_max_lines:
                atomic_write_text(
                    archive,
                    "\n".join(lines[-archive_max_lines:]) + "\n", mode=0o600)
                trimmed.append(
                    f"{CTX_ALERT_ARCHIVE_FILE}({len(lines)}→{archive_max_lines})")
        except OSError:
            pass
    return {"removed": removed, "trimmed": trimmed}

def guard_self_check(crew_dir: Path) -> tuple[bool, str, int | None]:
    """T227：guard 存活探测（供 watchdog/doctor 使用，退出码可判定）。

    以单实例锁为准：锁被持有=运行中；锁空闲/缺失=未运行。pid 仅作展示。
    """
    path = Path(crew_dir) / "guard.lock"
    if not path.exists():
        return False, "guard.lock 缺失", None
    pid: int | None = None
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        if lines and lines[0].strip():
            pid = int(lines[0].strip())
    except (OSError, ValueError):
        pid = None
    held, error = crew_util.lock_held(path)
    if error:
        return False, f"guard.lock 探测失败：{error}", pid
    if held:
        return True, "guard 运行中（单实例锁被持有）", pid
    return False, "guard 未运行（单实例锁空闲）", pid

def read_handoff_state(crew_dir: Path) -> dict[str, str]:
    return plan_doc.parse_handoff(crew_dir / "guard.handoff")

def pane_tab_lookup(
    pane_id: str,
    agents: list[dict] | None,
    panes: list[dict] | None,
) -> tuple[str, str]:
    """以 pane 反查所在 tab：返回 (tab_id, source)，source ∈ {"panes","agents",""}。

    pane list 是 pane→tab 的权威来源，agent list 兜底；都查不到返回 ("","")。
    FB-045：手工 handoff 的 oldTab 可能沿用上一轮旧值，必须以 oldPane 反查为准。
    """
    if not pane_id:
        return "", ""
    for pane in panes or []:
        if not isinstance(pane, dict):
            continue
        if str(pane.get("pane_id") or "") != pane_id:
            continue
        tab_id = str(pane.get("tab_id") or "").strip()
        if tab_id:
            return tab_id, "panes"
    for agent in agents or []:
        if not isinstance(agent, dict):
            continue
        value = agent.get("pane_id") or agent.get("pane")
        if str(value or "").strip() != pane_id:
            continue
        tab_id = str(agent.get("tab_id") or "").strip()
        if tab_id:
            return tab_id, "agents"
    return "", ""

def pane_present(
    pane_id: str,
    agents: list[dict] | None,
    panes: list[dict] | None,
) -> bool:
    """pane 是否仍存在于 pane list 或 agent list（两路任一命中即算存在）。

    两路都没有才判定「pane/agent 消失」；仅一路有（如 registry 残留或 pane list
    过滤）时仍按存在处理，交给 dispatch 关闭结果做最终裁决（失败转人工）。
    """
    if not pane_id:
        return False
    for pane in panes or []:
        if isinstance(pane, dict) and str(pane.get("pane_id") or "") == pane_id:
            return True
    for agent in agents or []:
        if not isinstance(agent, dict):
            continue
        value = agent.get("pane_id") or agent.get("pane")
        if str(value or "").strip() == pane_id:
            return True
    return False

@dataclass(frozen=True)
class HandoffTabCheck:
    """手工 handoff 字段校验结果（独立可测，不依赖 Guard/main 循环）。"""

    status: str  # ok | missing_handoff_tab | mismatch | unresolved | unresolved_data | pane_gone
    old_tab: str  # 校正后的 oldTab（沿用或反查值）
    resolved_tab: str = ""
    source: str = ""
    pane_exists: bool = False
    note: str = ""

def validate_handoff_fields(
    fields: dict[str, str],
    agents: list[dict] | None,
    panes: list[dict] | None,
) -> HandoffTabCheck:
    """校验 handoff `oldTab` 必须属于 `oldPane` 所在 tab。

    - 反查到 tab：缺失则纠正（missing_handoff_tab）、不一致则以反查为准（mismatch）；
    - 反查不到但 pane/agent 仍在：unresolved，沿用 handoff oldTab（不静默）；
    - 反查不到且 pane/agent 消失：pane_gone，fail-soft（不清空、不按 oldTab 操作）；
    - panes=None（pane list 不可用）：unresolved_data，保持 legacy 兜底。
    """
    old_pane = str(fields.get("oldPane") or "").strip()
    handoff_tab = str(fields.get("oldTab") or "").strip()
    if panes is None:
        return HandoffTabCheck(
            "unresolved_data", handoff_tab, pane_exists=bool(old_pane),
            note="pane list 不可用，沿用 handoff oldTab",
        )
    if not old_pane:
        return HandoffTabCheck(
            "pane_gone", handoff_tab,
            note="handoff 缺 oldPane，无法反查",
        )
    resolved, source = pane_tab_lookup(old_pane, agents, panes)
    exists = pane_present(old_pane, agents, panes)
    if resolved:
        if not handoff_tab:
            return HandoffTabCheck(
                "missing_handoff_tab", resolved, resolved, source, True,
                f"handoff 缺 oldTab，按 {old_pane} 反查纠正为 {resolved}",
            )
        if handoff_tab != resolved:
            return HandoffTabCheck(
                "mismatch", resolved, resolved, source, True,
                f"handoff oldTab={handoff_tab} 与 {old_pane} 反查 {resolved} 不一致",
            )
        return HandoffTabCheck("ok", handoff_tab, resolved, source, True)
    if exists:
        return HandoffTabCheck(
            "unresolved", handoff_tab, "", "", True,
            f"未反查到 {old_pane} 所在 tab，沿用 handoff oldTab={handoff_tab or '空'}",
        )
    return HandoffTabCheck(
        "pane_gone", handoff_tab, "", "", False,
        f"旧 pane {old_pane} 已不存在",
    )

def resolve_guard_helm(root: Path, crew_dir: Path, explicit: str | None) -> str:
    """交接后重启 guard 时按 handoff 状态识别现役总舵（显式 --helm 不覆盖）。

    phase=warn → old（当前现役总舵）；phase=started / done(result≠failed)
    → new（继任）；done(result=failed) 或其它 → 配置 helm，不采用失败继任名。
    """
    current = resolve_helm_name(root, explicit)
    if explicit:
        return current
    state = read_handoff_state(crew_dir)
    phase = state.get("phase")
    if phase == "warn":
        return state.get("old") or current
    if phase == "started":
        return state.get("new") or current
    if phase == "done" and state.get("result") != "failed":
        return state.get("new") or current
    return current

def _clip_embedded_json(message: str, limit: int = 500) -> str:  # noqa: C901, PLR0912
    """T204-E：把日志行里超过 limit 的 JSON 片段截断，避免单行撑爆上下文。"""
    if limit <= 0 or len(message) <= limit:
        return message
    out: list[str] = []
    i, n = 0, len(message)
    while i < n:
        if message[i] not in "{[":
            out.append(message[i])
            i += 1
            continue
        opener = message[i]
        closer = "}" if opener == "{" else "]"
        depth, j, in_str, escape = 0, i, False, False
        while j < n:
            ch = message[j]
            if in_str:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch == opener:
                depth += 1
            elif ch == closer:
                depth -= 1
                if depth == 0:
                    break
            j += 1
        if j >= n:  # 未闭合：按普通文本处理
            out.append(message[i])
            i += 1
            continue
        fragment = message[i:j + 1]
        if len(fragment) > limit:
            out.append(fragment[:limit] + f"…(JSON截断{len(fragment) - limit}字符)")
        else:
            out.append(fragment)
        i = j + 1
    return "".join(out)

def _clip_log_message(message: str, json_limit: int = 500,
                      line_limit: int = 1200) -> str:
    text = _clip_embedded_json(message, json_limit)
    if len(text) > line_limit:
        text = text[:line_limit] + f"…(行截断{len(text) - line_limit}字符)"
    return text

if TYPE_CHECKING:
    from .engine import Guard


def _flush_prompt_queue_one(guard: Guard, name: str, files: list[Path],  # noqa: PLR0913
                            signature: str, now: float, agents: list[dict],
                            idle_done: set[str], start_ready: set[str],
                            finished_names: set[str]) -> None:
    first = _queue_first_message(files[0])
    source = str((first or {}).get("source") or "enqueue")
    # 有 inflight 残留：交给 dispatch 先恢复再投（at-least-once）；
    # 无则按主队列新鲜度决定是否自动重投。
    has_inflight = any(".inflight-" in path.name for path in files)
    if has_inflight:
        guard.log(f"检测到中断残留 inflight，按 at-least-once 恢复"
                 f"（可能重复投递）：{name}")
    else:
        state = guard._prompt_queue_state(files[0], now)
        if state == "empty":
            files[0].unlink(missing_ok=True)
            guard.log(f"排队队列为空/非法，已清理：{name}")
            return
        if state in ("stale", "corrupt"):
            guard.prompt_flush_manual[name] = signature
            reason = ("队列已过期（>"
                      f"{PROMPT_QUEUE_MAX_AGE_SECONDS}s）"
                      if state == "stale" else "队列 JSON 损坏")
            guard._prompt_flush_fail_loud(
                name, signature, reason, now, kind=state, escalate=True)
            return
    # P1-1：未就绪工位也要巡检 deadline，首单静默不能无通知。
    if source == "start-message" and name not in start_ready:
        deadline = _queue_deadline(first, files[0])
        if deadline is not None and now >= deadline:
            status = next(
                (str(agent.get("agent_status") or "未知")
                 for agent in agents
                 if agent.get("name") == name),
                "未出现在 herdr agent list")
            guard._prompt_flush_fail_loud(
                name, signature,
                f"agent 未就绪（{status}）且已过 deadline "
                f"{int(now - deadline)}s", now, kind="not-ready",
                escalate=True)
        return
    # P2-1：普通队列维持首报完成/idle 语义，不因 interactive_ready 提前投。
    if source != "start-message" and name not in (idle_done | finished_names):
        return
    last = guard.prompt_flush_last.get(name)
    if last is not None and now - last < PROMPT_QUEUE_FLUSH_RETRY_SECONDS:
        return
    guard.prompt_flush_last[name] = now
    try:
        code, output, error = guard.dispatch(
            guard.root, ["prompt", "--agent", name, "--flush"])
    except Exception as exc:  # noqa: BLE001 - 单次失败不中断值守
        guard._prompt_flush_fail_loud(
            name, signature, f"{type(exc).__name__}: {exc}", now,
            kind="exception")
        return
    if code == 0:
        guard.prompt_flush_manual.pop(name, None)
        guard.prompt_flush_failures.pop(name, None)
        guard.log(f"排队任务已重投：{name}")
        return
    detail = (error or output).strip().splitlines()
    reason = detail[0] if detail else f"退出码 {code}"
    kind = "gate-refused" if code == 2 else "flush-error"
    guard._prompt_flush_fail_loud(name, signature, reason, now, kind=kind)
