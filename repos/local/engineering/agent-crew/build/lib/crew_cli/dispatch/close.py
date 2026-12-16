"""close 入口与占用释放。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..core import identity as crew_identity
from ..core.paths import crew_dir
from .base import HERDR_LOCKED_TIMEOUT, DispatchError, append_log, utc_now
from .herdr import herdr_agents_locked, registry_lock, run_herdr, sender_agent_name
from .state import load_registry, save_registry
from .worktree import release_occupancy_owners


def _close_actor_guard(args: argparse.Namespace) -> tuple[str, str, bool]:
    """T238/P0-2：关闭是编排动作；worker 需 --by-owner --reason 才可自关。"""
    sender = sender_agent_name()
    sender_role = crew_identity.derive_role(sender)
    by_owner = bool(getattr(args, "by_owner", False))
    close_reason = str(getattr(args, "reason", "") or "").strip()
    worker_roles = {"builder", "runner", "reviewer", "scout", "planner"}
    if (sender != "dispatch" and sender_role in worker_roles
            and not (by_owner and close_reason)):
        raise DispatchError(
            f"close 已拦（worker-self-close）：{sender}"
            f"（{sender_role or '未知角色'}）不得自行关闭工位；回执只写"
            "「工位处置建议：关/留至 HH:MM」，由总舵/大副执行。确需自关请用 "
            "`--by-owner --reason <理由>`（留痕，P0-2/T238）。", 2)
    return sender, sender_role, by_owner



def cmd_close(args: argparse.Namespace, root: Path) -> int:
    # 2.2.31 工单 07B B2：close 与 start 同一 registry.lock 临界区（registry
    # 读改写 + herdr close 上界 timeout），防并发丢条目。
    # 2.2.32/T76/C2：关闭前对账在跑状态（真源=herdr agent list；缺失按注册表
    # 放行）——working/blocked 拒关（--force --reason 人工留痕放行）、
    # awaiting_approval 恒拒；agent-log close 行补 sender/reason/status；最后
    # prompt 后无 close/无回执给提示级警告（不阻断）。
    with registry_lock(root):
        registry = load_registry(root)
        info = registry.get(args.agent)
        if not isinstance(info, dict):
            raise DispatchError(f"{args.agent} 不是 dispatch 托管的 agent；不能用 close 直关")
        # T238/P0-2：worker 只写建议，确需自关须 --by-owner --reason 留痕。
        sender, sender_role, by_owner = _close_actor_guard(args)
        pane = info.get("pane")
        if not pane:
            raise DispatchError(f"注册表缺 pane：{args.agent}；先核对 herdr agent list")
        agent_status = ""
        try:
            agents = herdr_agents_locked()
        except Exception:  # noqa: BLE001 - agent list 不可用不阻断 close（注册表口径）
            agents = []
        entry = next((a for a in agents
                      if isinstance(a, dict)
                      and str(a.get("name") or "") == args.agent), None)
        if entry is not None:
            agent_status = str(entry.get("agent_status") or "").strip()
        if agent_status == "awaiting_approval":
            message = (
                f"拒绝关闭：{args.agent} 正在等待权限审批（awaiting_approval）。"
                "注入可能被审批对话框消费为「批准」；请先人工处置对话框再关闭。")
            print(f"[拒绝] {message}", file=sys.stderr)
            append_log(root, {
                "ts": utc_now(), "action": "close", "agent": args.agent,
                "role": info.get("role"), "runtime": info.get("runtime"),
                "pane": pane, "delivery": "none", "status": agent_status,
                "sender": sender_agent_name(), "result": "refused",
                "reason": "awaiting_approval"})
            return 2
        if agent_status in ("working", "blocked") and not (
                args.force and (args.reason or "").strip()):
            message = (
                f"拒绝关闭：{args.agent} 当前 {agent_status}（在跑任务/阻塞中）。"
                "确认要关请用：crew dispatch close --agent <名> --force"
                " --reason '<原因>'（留痕）；或等其转 idle/done 再关。")
            print(f"[拒绝] {message}", file=sys.stderr)
            append_log(root, {
                "ts": utc_now(), "action": "close", "agent": args.agent,
                "role": info.get("role"), "runtime": info.get("runtime"),
                "pane": pane, "delivery": "none", "status": agent_status,
                "sender": sender_agent_name(), "result": "refused",
                "reason": agent_status})
            return 2
        warnings = _close_orphan_warnings(root, args.agent)
        run_herdr(["herdr", "pane", "close", str(pane)], timeout=HERDR_LOCKED_TIMEOUT)
        registry.pop(args.agent, None)
        save_registry(root, registry)
        # T122：工位关闭即按 owner 释放占用，避免陈旧键让后续切片 O2 卡死。
        released = release_occupancy_owners(root, [args.agent])
        append_log(root, {
            "ts": utc_now(),
            "action": "close",
            "agent": args.agent,
            "role": info.get("role"),
            "runtime": info.get("runtime"),
            "pane": pane,
            "status": agent_status or "unknown",
            "sender": sender_agent_name(),
            "senderRole": sender_role,
            "reason": (args.reason or "").strip() or None,
            "byOwner": by_owner,
            "result": "ok",
            "released": released,
        })
    print(f"已关闭：{args.agent}（pane {pane}）")
    for owner, keys in released.items():
        print(f"已释放占用：{owner} 的 {len(keys)} 个文件")
    for warning in warnings:
        print(f"[警告] {warning}", file=sys.stderr)
    return 0



def _close_orphan_warnings(root: Path, agent: str) -> list[str]:
    """S4 提示级警告：目标 agent 最后一条 prompt 后无 close/无回执（提示不阻断，
    真源=agent-log 与 <crew>/inbox 只读扫描）。"""
    warnings: list[str] = []
    try:
        log_path = crew_dir(root) / "agent-log.jsonl"
        lines = log_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return warnings
    rows: list[dict] = []
    for line in lines[-200:]:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("agent") == agent:
            rows.append(row)
    last_prompt = next((r for r in reversed(rows) if r.get("action") == "prompt"
                        and r.get("result") != "refused"), None)
    if last_prompt is None:
        return warnings
    has_receipt = bool(_receipts_since(root, str(last_prompt.get("ts") or "")))
    has_close = any(r.get("action") == "close" and r.get("result") == "ok"
                    for r in rows[rows.index(last_prompt):])
    if not has_receipt and not has_close:
        warnings.append(
            f"{agent} 最后一次 prompt（{last_prompt.get('ts')}）后无回执无 close，"
            "本次关闭可能吞掉在途任务；建议先核收其回执。")
    return warnings



def _receipts_since(root: Path, ts: str) -> list[str]:
    """ts（ISO 字符串）之后落盘的回执 id（ISO 字符串可字典序比较；坏数据跳过）。"""
    ids: list[str] = []
    try:
        paths = sorted((crew_dir(root) / "inbox").glob("*.json"))
    except OSError:
        return ids
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        receipt_ts = str(data.get("ts") or "") if isinstance(data, dict) else ""
        if receipt_ts and (not ts or receipt_ts >= ts):
            ids.append(str(data.get("receipt_id") or path.stem))
    return ids
