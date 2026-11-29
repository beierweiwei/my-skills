#!/usr/bin/env python3
"""在跑工位统一判定（唯一实现）：dispatch 托管工位 × 三源同刻核对。

背景（T130 / FB-088+FB-089）：guard 空闲叫醒与总舵汇报对「在跑」不是同一模型——
guard 只认 Herdr `agent_status=working` + `runs/` 注册，且用 cwd 过滤掉了
dispatch 启在外部 worktree 的工位；总舵又凭早前一次采样断言「误报」。两边各说各话。

本模块是唯一判据：枚举 `<crew-dir>/dispatch-agents.json` 的托管工位（排除
role=helm），同一时刻核对三源——
1. Herdr `agent_status`：working 即 active；找不到/解析失败标 unknown，不默认 idle；
2. pane 前台进程：done/idle 但 shell 仍在跑脚本 → active；取不到标 unknown；
3. inbox 未消费回执 + prompt-queue 在途任务：有 → active（完成待回执/任务未投完）。

输出每个工位 `{name,pane,role,agent_status,background_shells,background_unknown,
receipt_pending,in_flight,active,reasons}`，供 CLI（crew-workers.py）与 guard 共用。
纯函数 `evaluate` 不读盘，`collect` 负责取数；进程信息读取失败一律降 unknown，
不把「看不到」当「空闲」。
"""

from __future__ import annotations

import json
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
                      ) -> tuple[list[str] | None, bool]:
    """(后台 shell 列表, 是否 unknown)：只对 idle/done 取进程信息。"""
    if status == "working":
        return [], False
    if status not in ("idle", "done"):
        return None, False
    if not pane or process_info is None:
        return None, True
    try:
        shells = foreground_shells(process_info(pane))
    except Exception:  # noqa: BLE001 - 取数失败降 unknown
        shells = None
    return shells, shells is None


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


def evaluate(
    registry: dict,
    agents: list[dict],
    receipts: list[dict],
    read_ids: set[str],
    queue_counts: dict[str, int] | None = None,
    process_info=None,
    *,
    agents_ok: bool = True,
    now: float | None = None,
) -> dict:
    """纯判定：dispatch 托管工位逐项给 active/reasons；不读盘、不写盘。"""
    queue_counts = queue_counts or {}
    read_ids = set(read_ids or ())
    by_pane, by_name = _index_agents(agents or [])
    workers: list[dict] = []
    for name, info in sorted((registry or {}).items()):
        if not isinstance(info, dict):
            continue
        role = str(info.get("role") or "").strip().lower()
        if role == "helm":
            continue
        status, pane = _resolve_status(name, info, by_pane, by_name, agents_ok)
        background_shells, background_unknown = _background_state(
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

    active = [worker for worker in workers if worker["active"]]
    unknown = [
        worker for worker in workers
        if worker["agent_status"] == "unknown"
        or worker["background_unknown"]]
    return {
        "checked_at": _now_iso(now),
        "agents_ok": agents_ok,
        "workers": workers,
        "active_count": len(active),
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
    return evaluate(
        registry=load_registry(crew),
        agents=agents,
        receipts=load_receipts(crew),
        read_ids=read_read_ids(crew),
        queue_counts=read_queue_counts(crew),
        process_info=process_info or herdr_cli.pane_process_info,
        agents_ok=agents_ok,
    )


def format_text(result: dict, *, active_only: bool = False) -> str:
    workers = result.get("workers") or []
    shown = [worker for worker in workers if worker["active"]] if active_only else workers
    lines = [
        f"在跑 {result.get('active_count', 0)} / 未知 "
        f"{result.get('unknown_count', 0)} / 共 {len(workers)}"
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
    if not result.get("agents_ok", True):
        lines.append("  ! herdr agent list 不可用：全部工位按 unknown 处理（不判空闲）")
    return "\n".join(lines)
