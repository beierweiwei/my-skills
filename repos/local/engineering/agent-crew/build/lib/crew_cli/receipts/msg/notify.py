"""crew_cli.receipts.notify（T271 迁自 scripts/crew-msg.py）。"""

from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.request
from pathlib import Path

from ...core import util as crew_util
from ...core.approvals import pending_approvals
from .common import HERDR_NAME_RE, NOTIFY_THROTTLE_FILENAME, NOTIFY_THROTTLE_SECONDS, inbox_dir
from .store import atomic_write_json


def format_message(receipt: dict) -> str:  # noqa: C901
    lines = [
        f"回执 {receipt['receipt_id']} | {receipt['status']} | "
        f"{receipt['from']}@{receipt['runtime']} | task={receipt['task']}",
        f"summary: {receipt['summary']}",
    ]
    if receipt.get("commit"):
        lines.append(f"commit: {receipt['commit']}")
    if receipt.get("worktree"):
        lines.append(f"worktree: {receipt['worktree']}")
    if receipt.get("branch"):
        lines.append(f"branch: {receipt['branch']}")
    if receipt.get("changed_files"):
        # 旧回执兼容只读
        lines.append("changed_files: " + ", ".join(map(str, receipt["changed_files"])))
    if receipt.get("evidence"):
        lines.append("evidence: " + " | ".join(map(str, receipt["evidence"])))
    if receipt.get("work_slot"):
        lines.append(f"work_slot: {receipt['work_slot']}")
    if receipt.get("findings"):
        lines.append("findings: " + "；".join(map(str, receipt["findings"])))
    if receipt.get("phase"):
        lines.append(f"phase: {receipt['phase']}")
    if receipt.get("decisions_needed"):
        lines.append("decisions_needed: " + "；".join(map(str, receipt["decisions_needed"])))
    if receipt.get("status") == "captain":
        lines.append("status=captain 表示 ⏸ 待 Captain")
    return "\n".join(lines)


def http_post_json(url: str, payload: dict, timeout: float = 10.0) -> tuple[int, bytes]:
    request = urllib.request.Request(  # noqa: S310
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
        return response.status, response.read()


def notify(title: str, body: str) -> bool:
    if os.environ.get("HERDR_ENV") != "1":
        return False
    try:
        proc = subprocess.run(  # noqa: S603
            ["herdr", "notification", "show", title, "--body", body],  # noqa: S607
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _notify_throttled(crew_dir: Path, target: str, reason: str,  # noqa: PLR0913
                      title: str, body: str, *,
                      now: float | None = None) -> bool:
    """按 (target, reason) 合并的异常通知：窗口内重复只发一条（T225）。

    只用于需要人处理的异常（审批拦截、inbox 写入失败、判定异常）；预期的
    忙/聚焦/草稿跳过默认不调用。节流状态不可读写时 fail-open（照常通知）。
    """
    ts = time.time() if now is None else now
    key = f"{target}|{reason}"
    path = Path(crew_dir) / NOTIFY_THROTTLE_FILENAME
    try:
        with crew_util.file_lock(path.with_suffix(".lock")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            if not isinstance(data, dict):
                data = {}
            row = data.get(key)
            last = row.get("last_ts") if isinstance(row, dict) else None
            if (isinstance(last, (int, float)) and not isinstance(last, bool)
                    and 0 <= ts - last < NOTIFY_THROTTLE_SECONDS):
                return False
            data[key] = {"last_ts": ts}
            try:
                atomic_write_json(path, data)
            except OSError:
                pass
    except OSError:
        return notify(title, body)
    return notify(title, body)


def _notify_result(receipt: dict, crew_dir: Path, runtime: str, note: str) -> dict:
    path = inbox_dir(crew_dir) / f"{receipt['receipt_id']}.json"
    sent = notify(
        f"回执 {receipt['status']}: {receipt['receipt_id']}",
        f"{receipt['summary']}\n{path}",
    )
    return {
        "target": None,
        "runtime": runtime,
        "delivery": "notification",
        "ok": True,
        "notified": sent,
        "note": note,
    }


def herdr_prompt(name: str, message: str, timeout: float = 10.0) -> tuple[bool, str]:
    """通过 herdr 直接把消息推入目标 agent；返回 (ok, 诊断)。"""
    try:
        proc = subprocess.run(  # noqa: S603
            ["herdr", "agent", "prompt", name, message],  # noqa: S607
            text=True,
            capture_output=True,
            check=False,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"{type(exc).__name__}: {exc}"
    if proc.returncode == 0:
        return True, ""
    detail = (proc.stderr or proc.stdout or "").strip()
    error = f"herdr agent prompt 退出码 {proc.returncode}"
    if detail:
        error += f": {detail[:200]}"
    return False, error


def _herdr_target_name(to: str | None) -> str:
    name = str(to or "").strip()
    return name if HERDR_NAME_RE.fullmatch(name) else ""


def pane_focus_state(  # noqa: C901, PLR0912
    name: str, timeout: float = 10.0
) -> tuple[bool | None, str, bool, str]:
    """目标 agent 的 pane 是否聚焦（T37）；None=无法判定，调用方按 fail-safe 不注入。

    返回 (focused, reason, present, agent_status)：present=False 表示目标不可达——
    不在本机 `herdr agent list`，或 agent list 调用失败/输出不可解析。调用方必须
    区分：不可达 → 投递失败（ok=False，非 0 退出）；可达但 pane 聚焦/状态不可判定
    → fail-safe 不注入（inbox_fallback）。解析链：`herdr agent list` 取 pane_id →
    `herdr pane list` 取该 pane 的 focused；pane list 不可用、pane 缺失或 focused
    字段缺失一律返回 None + 原因。agent_status 归一化为小写，缺省为空串；T225 起
    用作注入硬门（working/blocked/awaiting_approval）。
    """
    if not name:
        return None, "缺目标 agent 名", False, ""
    try:
        proc = subprocess.run(
            ["herdr", "agent", "list"],  # noqa: S607
            text=True, capture_output=True, check=False, timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"herdr agent list 调用失败：{exc}", False, ""
    if proc.returncode != 0:
        return None, f"herdr agent list 退出码 {proc.returncode}", False, ""
    try:
        data = json.loads(proc.stdout)
    except ValueError as exc:
        return None, f"herdr agent list 输出非 JSON：{exc}", False, ""
    result = data.get("result") if isinstance(data, dict) else None
    agents = result.get("agents") if isinstance(result, dict) else None
    if not isinstance(agents, list):
        return None, "herdr agent list 缺 agents", False, ""
    entry = next((agent for agent in agents
                  if isinstance(agent, dict) and agent.get("name") == name), None)
    if entry is None:
        return None, f"目标 {name} 不在本机 herdr agent list", False, ""
    status = str(entry.get("agent_status") or "").strip().lower()
    pane_id = str(entry.get("pane_id") or "").strip()
    if not pane_id:
        return None, f"agent list 缺 {name} 的 pane_id", True, status
    try:
        proc = subprocess.run(
            ["herdr", "pane", "list"],  # noqa: S607
            text=True, capture_output=True, check=False, timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"herdr pane list 调用失败：{exc}", True, status
    if proc.returncode != 0:
        return None, f"herdr pane list 退出码 {proc.returncode}", True, status
    try:
        data = json.loads(proc.stdout)
    except ValueError as exc:
        return None, f"herdr pane list 输出非 JSON：{exc}", True, status
    result = data.get("result") if isinstance(data, dict) else None
    panes = result.get("panes") if isinstance(result, dict) else None
    if not isinstance(panes, list):
        return None, "herdr pane list 缺 panes", True, status
    pane = next((item for item in panes
                 if isinstance(item, dict) and str(item.get("pane_id") or "") == pane_id), None)
    if pane is None:
        return None, f"herdr pane list 未找到 pane {pane_id}", True, status
    focused = pane.get("focused")
    if not isinstance(focused, bool):
        return None, f"pane {pane_id} 缺 focused 字段", True, status
    return focused, "", True, status


def herdr_agent_entry(name: str, timeout: float = 10.0) -> tuple[dict | None, str]:
    """`herdr agent list` 中按名取 agent 条目（审批检测用）。"""
    if not name:
        return None, "缺目标 agent 名"
    try:
        proc = subprocess.run(
            ["herdr", "agent", "list"],  # noqa: S607
            text=True, capture_output=True, check=False, timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"herdr agent list 调用失败：{exc}"
    if proc.returncode != 0:
        return None, f"herdr agent list 退出码 {proc.returncode}"
    try:
        data = json.loads(proc.stdout)
    except ValueError as exc:
        return None, f"herdr agent list 输出非 JSON：{exc}"
    result = data.get("result") if isinstance(data, dict) else None
    agents = result.get("agents") if isinstance(result, dict) else None
    if not isinstance(agents, list):
        return None, "herdr agent list 缺 agents"
    entry = next((agent for agent in agents
                  if isinstance(agent, dict) and agent.get("name") == name), None)
    if entry is None:
        return None, f"目标 {name} 不在本机 herdr agent list"
    return entry, ""


def pending_approval_block(name: str, timeout: float = 10.0) -> tuple[bool, str]:
    """目标是否有未闭合审批；检测失败 fail-soft 返回不可判定（不拦截旧行为）。"""
    if pending_approvals is None:
        return False, "审批检测器不可用"
    entry, reason = herdr_agent_entry(name, timeout=timeout)
    if entry is None:
        return False, reason
    try:
        items = pending_approvals([entry], time.time())
    except Exception as exc:  # noqa: BLE001 - 检测失败不阻断投递
        return False, f"审批检测失败：{type(exc).__name__}: {exc}"
    if not items:
        return False, ""
    first = items[0]
    age_minutes = int(first.get("age_seconds") or 0) // 60
    return True, (
        f"目标有未闭合审批（callId {first.get('call_id') or '?'}，"
        f"tool={first.get('tool') or '?'}，等待 {age_minutes} 分钟）")


UNROUTED_NOT_AGENT_NAME = "not_agent_name"      # 名字形态非法，必非 agent 名


UNROUTED_NOT_IN_LIST = "not_in_list"            # 明确不在本机 herdr agent list


UNROUTED_CODES = (UNROUTED_NOT_AGENT_NAME, UNROUTED_NOT_IN_LIST)
