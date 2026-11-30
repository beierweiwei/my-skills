#!/usr/bin/env python3
"""在跑工位统一判定（唯一实现）：dispatch 托管工位 × 三源同刻核对。

背景（T130 / FB-088+FB-089）：guard 空闲叫醒与总舵汇报对「在跑」不是同一模型——
guard 只认 Herdr `agent_status=working` + `runs/` 注册，且用 cwd 过滤掉了
dispatch 启在外部 worktree 的工位；总舵又凭早前一次采样断言「误报」。两边各说各话。

本模块是唯一判据（G4 三源同刻）：枚举 `<crew-dir>/dispatch-agents.json` 的托管工位
（排除 role=helm），同一时刻核对——
1. Herdr `agent_status`：working 即 active；找不到/解析失败标 unknown，不默认 idle；
2. `<crew-dir>/runs/` 存活注册（headless `crew-claude.py run`）：存活 pid 即 active，
   存活须过 cmdline 校验（pid 复用剔除）；死 pid/坏 JSON 忽略，runs 目录不可读标 unknown；
   与 dispatch 工位合并计数：活跃工位 pane 前台进程 pid 与 runs 注册 pid 相同时
   只计一次（优先算工位），拿不到 pid 时各源相加、不去重；
3. pane 前台进程：done/idle 但 shell 仍在跑脚本 → active；取不到标 unknown；
   inbox 未消费回执 + prompt-queue 在途任务：有 → active（完成待回执/任务未投完）。

输出每个工位 `{name,pane,role,agent_status,background_shells,background_unknown,
receipt_pending,in_flight,active,reasons}` 与 headless 运行明细 `claudeRuns`，
供 CLI（crew-workers.py）与 guard 共用。纯函数 `evaluate` 不读盘，`collect` 负责取数；
进程/注册读取失败一律降 unknown，不把「看不到」当「空闲」。
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import crew_paths  # noqa: E402  # crew 运行时目录唯一实现
import crew_util  # noqa: E402  # 时间解析/原子写唯一实现
import herdr_cli  # noqa: E402  # herdr 调用/解析唯一实现

# 与 guard 的 `PROMPT_QUEUE_MAX_AGE_SECONDS` 对齐：超过 1h 的排队消息是「转人工」，
# 不再算在途任务（否则 stale 队列会永久压制空闲叫醒，且无人被通知）。
IN_FLIGHT_MAX_AGE_SECONDS = 3600

AGENT_PROCESS_NAMES = frozenset(
    {"claude", "qodercli", "qoderclicn", "codex", "opencode"})
SHELL_PROCESS_NAMES = frozenset(
    {"sh", "bash", "zsh", "dash", "fish", "ksh", "tcsh", "csh"})
# 精确 helper 标记（不能用裸 `mcp`：会误过滤 `pytest tests/test_mcp_client.py`
# 这类真实前台命令）。覆盖本机实测的 MCP helper：`zai-mcp-server`、
# `@z_ai/mcp-server`、`@modelcontextprotocol/*`。
HELPER_MARKERS = ("mcp-server", "z_ai", "modelcontextprotocol")
KNOWN_STATUSES = frozenset(
    {"working", "idle", "done", "blocked", "starting", "unknown", "missing"})

# headless 运行注册（`crew-claude.py run` 写入 `<crew-dir>/runs/*.json`）：
# 与 guard `_claude_runs` 同一口径——cmdline 含 marker 才算本人，超龄且无法核验剔除。
CLAUDE_PROCESS_MARKER = "crew-claude"
CLAUDE_RUN_MAX_AGE_SECONDS = 24 * 3600
PID_MAX_VALID = 2 ** 31 - 1


def _basename(value: object) -> str:
    return Path(str(value or "")).name.strip().lower()


def _pane_of(item: object) -> str:
    if not isinstance(item, dict):
        return ""
    for key in ("pane", "pane_id"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _argv_of(process: dict) -> list[str]:
    argv = process.get("argv")
    if isinstance(argv, list) and argv:
        return [str(item) for item in argv]
    cmdline = process.get("cmdline")
    if isinstance(cmdline, str) and cmdline.strip():
        return cmdline.split()
    return []


def _shell_runs_command(process: dict) -> bool:
    """shell 是否在执行脚本/命令：argv 有非选项参数（脚本路径或 -c 命令串）。"""
    argv = _argv_of(process)
    if len(argv) <= 1:
        return False
    return any(not arg.startswith("-") for arg in argv[1:])


def foreground_shells(process_info: object) -> list[str] | None:
    """从 `herdr pane process-info` 取「仍在跑命令的 shell」cmdline 列表。

    返回 None = 取数/解析失败（unknown，不默认空闲）；[] = 明确没有。
    只认前台进程组内的 shell（pane-audit 同源口径，后台 job 不在组内时不可见，
    由未消费回执/在途任务两源兜底，文档已注明）。
    """
    if not isinstance(process_info, dict):
        return None
    processes = process_info.get("foreground_processes")
    if not isinstance(processes, list):
        return None
    shells: list[str] = []
    for process in processes:
        if not isinstance(process, dict):
            continue
        name = _basename(process.get("name"))
        cmdline = str(process.get("cmdline") or "").strip()
        folded = f"{name} {cmdline}".casefold()
        if any(marker in folded for marker in HELPER_MARKERS):
            continue
        if name in AGENT_PROCESS_NAMES:
            continue
        if name not in SHELL_PROCESS_NAMES:
            continue
        if _shell_runs_command(process):
            shells.append(cmdline or name)
    return sorted(set(shells))


def foreground_pids(process_info: object) -> set[int]:
    """pane 前台进程 pid 集合（与 runs 注册按 pid 去重；取不到 pid 返回空集）。"""
    if not isinstance(process_info, dict):
        return set()
    processes = process_info.get("foreground_processes")
    if not isinstance(processes, list):
        return set()
    pids: set[int] = set()
    for entry in processes:
        if not isinstance(entry, dict):
            continue
        try:
            pid = int(entry.get("pid"))
        except (TypeError, ValueError):
            continue
        if pid > 0:
            pids.add(pid)
    return pids


def read_queue_counts(crew_dir: Path, *, now: float | None = None,
                      max_age_seconds: float = IN_FLIGHT_MAX_AGE_SECONDS
                      ) -> dict[str, int]:
    """`prompt-queue/<agent>.json` 与 `.json.inflight-*` 的**新鲜**在途消息条数。

    逐条按消息 `ts`（缺失用文件 mtime）判龄；超过 max_age_seconds 的按转人工，
    不计在途——staleness 由 guard 的 flush 逻辑负责转人工，本判定不重复承担。
    """
    counts: dict[str, int] = {}
    queue_dir = Path(crew_dir) / "prompt-queue"
    try:
        paths = sorted(queue_dir.iterdir())
    except OSError:
        return counts
    stamp = time.time() if now is None else now
    for path in paths:
        if not path.is_file() or path.name.endswith(".lock"):
            continue
        base, sep, _suffix = path.name.partition(".json")
        if not sep:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        messages = data.get("messages") if isinstance(data, dict) else None
        if not isinstance(messages, list):
            continue
        try:
            fallback = path.stat().st_mtime
        except OSError:
            fallback = stamp
        fresh = 0
        for message in messages:
            if not isinstance(message, dict) or not message.get("message"):
                continue
            ts = crew_util.parse_iso_epoch(message.get("ts"))
            if ts is None:
                ts = fallback
            if stamp - ts <= max_age_seconds:
                fresh += 1
        if fresh:
            counts[base] = counts.get(base, 0) + fresh
    return counts


def _proc_cmdline(pid: int) -> str:
    """读 /proc/<pid>/cmdline（NUL 转空格）；不可读时抛 OSError。"""
    return (
        Path(f"/proc/{pid}/cmdline")
        .read_bytes()
        .replace(b"\0", b" ")
        .decode("utf-8", "replace")
        .strip()
    )


def _run_age_seconds(started_at: object, now: float) -> float | None:
    """运行注册 started_at（UTC ISO Z）→ 已运行秒数；缺失/不可解析返回 None。"""
    text = str(started_at or "").strip()
    if not text:
        return None
    try:
        started = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    return (datetime.fromtimestamp(now, timezone.utc) - started).total_seconds()


def read_claude_runs(crew_dir: Path, *, now: float | None = None) -> dict:
    """`<crew-dir>/runs/*.json` 的存活注册（headless `crew-claude.py run`）。

    返回 `{"runs": [...], "unknown": bool}`：
    - 存活判定与 guard `_claude_runs` 同口径：pid 存活（PermissionError 视为活）、
      cmdline 含 `crew-claude`；cmdline 不可读时以 started_at 判龄（>24h 剔除），
      started_at 也缺失/不可解析按存活计入（fail-safe，宁可误等不误叫醒）；
    - 死 pid / 坏 JSON / 缺 pid / 超范围 pid 忽略（只读命令不删除注册文件）；
    - 同一 pid 多份注册按 pid 去重；
    - runs 目录不可读 → `unknown=True`，不默认「没有运行」。
    """
    stamp = time.time() if now is None else now
    runs_dir = Path(crew_dir) / "runs"
    # 用 os.scandir 而不是 Path.glob：Python 3.14 的 Path.glob 会静默吞掉
    # PermissionError 返回空列表，把「目录不可读」误判成「没有运行」。
    # FileNotFoundError（缺目录）不算 unknown；其余 OSError（权限拒绝/非目录）
    # 一律 unknown，不默认空闲。root 下 chmod 000 不生效，测试按 euid=0 skip。
    try:
        with os.scandir(runs_dir) as entries:
            paths = sorted(
                runs_dir / entry.name for entry in entries
                if entry.name.endswith(".json") and entry.is_file())
    except FileNotFoundError:
        paths = []
    except OSError:
        return {"runs": [], "unknown": True}
    seen: set[int] = set()
    runs: list[dict] = []
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        pid = data.get("pid")
        if isinstance(pid, bool) or not isinstance(pid, int):
            continue
        if pid <= 0 or pid > PID_MAX_VALID or pid in seen:
            continue
        if not crew_util.pid_alive(pid):
            continue
        try:
            cmdline: str | None = _proc_cmdline(pid)
        except OSError:
            cmdline = None
        if cmdline is not None and CLAUDE_PROCESS_MARKER not in cmdline:
            continue
        if cmdline is None:
            age = _run_age_seconds(data.get("started_at"), stamp)
            if age is not None and age > CLAUDE_RUN_MAX_AGE_SECONDS:
                continue
        seen.add(pid)
        runs.append({
            "pid": pid,
            "role": str(data.get("role") or ""),
            "started_at": str(data.get("started_at") or ""),
            "out_dir": str(data.get("out_dir") or ""),
        })
    runs.sort(key=lambda run: run["pid"])
    return {"runs": runs, "unknown": False}


def load_registry(crew_dir: Path) -> dict:
    try:
        data = json.loads(
            (Path(crew_dir) / "dispatch-agents.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load_receipts(crew_dir: Path) -> list[dict]:
    try:
        paths = sorted((Path(crew_dir) / "inbox").glob("*.json"))
    except OSError:
        return []
    receipts: list[dict] = []
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            receipts.append(data)
    return receipts


def read_read_ids(crew_dir: Path) -> set[str]:
    try:
        cursor = json.loads(
            (Path(crew_dir) / "inbox-read-cursor.json").read_text(encoding="utf-8"))
        return {str(key) for key in (cursor.get("read") or {})}
    except (OSError, ValueError, AttributeError):
        return set()


def _receipt_related(receipt: dict, name: str) -> bool:
    if str(receipt.get("from") or "") == name:
        return True
    if str(receipt.get("to") or "").strip() == name:
        return True
    return str(receipt.get("work_slot") or "").strip() == name


def _now_iso(now: float | None) -> str:
    stamp = time.time() if now is None else now
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _index_agents(agents: list[dict]) -> tuple[dict[str, dict], dict[str, dict]]:
    by_pane: dict[str, dict] = {}
    by_name: dict[str, dict] = {}
    for agent in agents:
        if not isinstance(agent, dict):
            continue
        pane = _pane_of(agent)
        name = str(agent.get("name") or "").strip()
        if pane:
            by_pane[pane] = agent
        if name:
            by_name[name] = agent
    return by_pane, by_name


def _resolve_status(name: str, info: dict, by_pane: dict, by_name: dict,
                    agents_ok: bool) -> tuple[str, str]:
    """工位状态与 pane：找到 agent 用其状态；找不到 → missing（Herdr 失败 → unknown）。"""
    pane = _pane_of(info)
    agent = by_pane.get(pane) if pane else None
    if agent is None:
        agent = by_name.get(str(name))
    if agent is None:
        return ("unknown" if not agents_ok else "missing"), pane
    status = str(agent.get("agent_status") or "").strip().lower()
    if status not in KNOWN_STATUSES:
        status = "unknown"
    return status, (pane or _pane_of(agent))


def _background_state(status: str, pane: str, process_info
                      ) -> tuple[list[str] | None, bool, set[int]]:
    """(后台 shell 列表, 是否 unknown, 前台进程 pid)：只对 idle/done 取进程信息。

    pid 用于把「同 pane 前台跑的 headless run」与 runs 注册去重；working 工位
    不取进程信息，拿不到 pid 时各源相加（口径见 G4 / `--active` 文案）。
    """
    if status == "working":
        return [], False, set()
    if status not in ("idle", "done"):
        return None, False, set()
    if not pane or process_info is None:
        return None, True, set()
    try:
        info = process_info(pane)
    except Exception:  # noqa: BLE001 - 取数失败降 unknown
        return None, True, set()
    shells = foreground_shells(info)
    if shells is None:
        return None, True, set()
    return shells, False, foreground_pids(info)


def _pending_receipts(receipts: list[dict], read_ids: set[str],
                      name: str) -> list[str]:
    return sorted(
        str(receipt.get("receipt_id") or "?") for receipt in receipts
        if str(receipt.get("receipt_id") or "") not in read_ids
        and _receipt_related(receipt, name))


def _active_reasons(status: str, background_shells: list[str] | None,
                    background_unknown: bool, receipt_pending: list[str],
                    in_flight: int) -> list[str]:
    reasons: list[str] = []
    if status == "working":
        reasons.append("working")
    elif status == "unknown":
        reasons.append("status-unknown")
    elif status in ("idle", "done"):
        if background_unknown:
            reasons.append("background-unknown")
        elif background_shells:
            reasons.append("background-shell")
    if receipt_pending:
        reasons.append("receipt-pending")
    if in_flight:
        reasons.append("in-flight")
    return reasons


def _merge_runs_with_stations(
    claude_runs: list[dict] | None, active_pane_pids: set[int]
) -> tuple[list[dict], list[dict]]:
    """headless 运行按 pid 去重，并标记与活跃工位同一物理 run 的项。"""
    runs_by_pid: dict[int, dict] = {}
    for run in claude_runs or []:
        if not isinstance(run, dict):
            continue
        pid = run.get("pid")
        if isinstance(pid, bool) or not isinstance(pid, int):
            continue
        runs_by_pid.setdefault(pid, run)
    runs: list[dict] = []
    for pid in sorted(runs_by_pid):
        run = dict(runs_by_pid[pid])
        run["merged_into_station"] = pid in active_pane_pids
        runs.append(run)
    counted_runs = [run for run in runs if not run["merged_into_station"]]
    return runs, counted_runs


def evaluate(
    registry: dict,
    agents: list[dict],
    receipts: list[dict],
    read_ids: set[str],
    queue_counts: dict[str, int] | None = None,
    process_info=None,
    *,
    agents_ok: bool = True,
    claude_runs: list[dict] | None = None,
    runs_unknown: bool = False,
    now: float | None = None,
) -> dict:
    """纯判定：dispatch 托管工位逐项给 active/reasons；headless 运行并入总数。

    `claude_runs` 是 `read_claude_runs` 的存活明细；活跃工位 pane 前台进程的 pid
    与 runs 注册 pid 相同则视为同一物理 run，只计一次（优先算工位），
    `merged_into_station=True` 标记被并入项；pid 不可得（working 工位或取数失败）
    时各源相加、不去重。`runs_unknown` 表示注册不可读——不把「看不到」当空闲。
    guard 只消费 `workers`/active 布尔、未传 `claude_runs`，去重只影响
    `active_count` 与 `claudeRuns` 展示，不改变唤醒语义。不读盘、不写盘。
    """
    queue_counts = queue_counts or {}
    read_ids = set(read_ids or ())
    by_pane, by_name = _index_agents(agents or [])
    workers: list[dict] = []
    active_pane_pids: set[int] = set()
    for name, info in sorted((registry or {}).items()):
        if not isinstance(info, dict):
            continue
        role = str(info.get("role") or "").strip().lower()
        if role == "helm":
            continue
        status, pane = _resolve_status(name, info, by_pane, by_name, agents_ok)
        background_shells, background_unknown, pane_pids = _background_state(
            status, pane, process_info)
        receipt_pending = _pending_receipts(receipts, read_ids, str(name))
        in_flight = int(queue_counts.get(str(name), 0) or 0)
        reasons = _active_reasons(status, background_shells, background_unknown,
                                  receipt_pending, in_flight)
        workers.append({
            "name": str(name),
            "pane": pane,
            "role": role,
            "agent_status": status,
            "background_shells": background_shells,
            "background_unknown": background_unknown,
            "receipt_pending": receipt_pending,
            "in_flight": in_flight,
            "active": bool(reasons),
            "reasons": reasons,
        })
        if reasons:
            active_pane_pids |= pane_pids

    runs, counted_runs = _merge_runs_with_stations(claude_runs, active_pane_pids)

    active = [worker for worker in workers if worker["active"]]
    unknown = [
        worker for worker in workers
        if worker["agent_status"] == "unknown"
        or worker["background_unknown"]]
    return {
        "checked_at": _now_iso(now),
        "agents_ok": agents_ok,
        "workers": workers,
        "claudeRuns": runs,
        "runs_unknown": bool(runs_unknown),
        "active_count": len(active) + len(counted_runs),
        "unknown_count": len(unknown),
        "stale_count": sum(
            1 for worker in workers if worker["agent_status"] == "missing"),
    }


def collect(
    root: Path | str | None = None,
    *,
    crew_dir: Path | str | None = None,
    list_agents=None,
    process_info=None,
) -> dict:
    """取数后调用 evaluate：CLI 与 guard 共用同一判定。"""
    base = Path(root or Path.cwd()).expanduser().resolve()
    crew = Path(crew_dir) if crew_dir else crew_paths.crew_dir(base)
    agents_ok = True
    if list_agents is None:
        try:
            agents = herdr_cli.agents()
        except herdr_cli.HerdrError:
            agents, agents_ok = [], False
    else:
        agents = list_agents()
    runs_info = read_claude_runs(crew)
    return evaluate(
        registry=load_registry(crew),
        agents=agents,
        receipts=load_receipts(crew),
        read_ids=read_read_ids(crew),
        queue_counts=read_queue_counts(crew),
        process_info=process_info or herdr_cli.pane_process_info,
        agents_ok=agents_ok,
        claude_runs=runs_info["runs"],
        runs_unknown=runs_info["unknown"],
    )


def format_text(result: dict, *, active_only: bool = False) -> str:
    workers = result.get("workers") or []
    runs = result.get("claudeRuns") or []
    counted_runs = [run for run in runs if not run.get("merged_into_station")]
    shown = [worker for worker in workers if worker["active"]] if active_only else workers
    station_active = sum(1 for worker in workers if worker["active"])
    lines = [
        f"在跑 {result.get('active_count', 0)}"
        f"（工位 {station_active} + headless {len(counted_runs)}） / 未知 "
        f"{result.get('unknown_count', 0)} / 工位共 {len(workers)}"
        f"（{result.get('checked_at', '?')}）"
    ]
    for worker in shown:
        marker = "+" if worker["active"] else "-"
        reasons = ",".join(worker["reasons"]) or "idle"
        bg = worker["background_shells"]
        if bg is None:
            bg_text = "unknown"
        else:
            bg_text = "; ".join(bg) if bg else "none"
        lines.append(
            f"  [{marker}] {worker['name']} pane={worker['pane'] or '?'} "
            f"status={worker['agent_status']} reasons={reasons} "
            f"background={bg_text} pending_receipts={len(worker['receipt_pending'])} "
            f"in_flight={worker['in_flight']}")
    for run in runs:
        merged = "（前台同 pane，已并入工位不重复计）" \
            if run.get("merged_into_station") else ""
        lines.append(
            f"  [run] role={run.get('role') or '?'} pid={run.get('pid')} "
            f"started={run.get('started_at') or '?'} out={run.get('out_dir') or '?'}"
            f"{merged}")
    if result.get("runs_unknown"):
        lines.append("  ! runs 注册不可读：headless 运行状态未知（不判空闲）")
    if not result.get("agents_ok", True):
        lines.append("  ! herdr agent list 不可用：全部工位按 unknown 处理（不判空闲）")
    return "\n".join(lines)
