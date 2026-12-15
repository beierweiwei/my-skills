"""reuse 候选评估与工位复用入口。"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from ..core import config as crew_config
from ..core import gitops as crew_gitops
from ..core import identity as crew_identity
from ..core import taskclass as crew_taskclass
from ..core import taskstate as crew_taskstate
from ..core.paths import crew_dir
from .base import REUSE_MAX_BYTES, load_config
from .herdr import herdr_agents
from .state import load_registry


def _reuse_latest_receipt(receipts: list[dict], agent: str,
                          task: str) -> dict | None:
    latest = None
    for receipt in receipts:
        if str(receipt.get("from") or "") != agent:
            continue
        if str(receipt.get("status") or "") != "done":
            continue
        if not crew_taskstate.task_matches(receipt.get("task"), task):
            continue
        if latest is None or str(receipt.get("ts") or "") > str(latest.get("ts") or ""):
            latest = receipt
    return latest



def _reuse_latest_any_receipt(receipts: list[dict], agent: str) -> dict | None:
    """T239：同角色复用不受 task 限制时，取最近一条完成回执。"""
    latest = None
    for receipt in receipts:
        if str(receipt.get("from") or "") != agent:
            continue
        if str(receipt.get("status") or "") != "done":
            continue
        if latest is None or str(receipt.get("ts") or "") > str(latest.get("ts") or ""):
            latest = receipt
    return latest



def _reuse_flow_of(task: object) -> str:
    text = str(task or "").strip()
    match = re.match(r"^flow:([^/]+)/", text)
    if match:
        return match.group(1).strip().lower()
    return crew_taskstate.normalize_task(text)



def _reuse_flow_matches(task: object, flow: str) -> bool:
    if not flow:
        return True
    return (_reuse_flow_of(task) == flow
            or crew_taskstate.task_matches(task, flow))



def _reuse_ctx(crew: Path, pane: str) -> float | None:
    try:
        state = json.loads((crew / "guard.state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    section = state.get("ctxRead") if isinstance(state, dict) else None
    record = section.get(pane) if isinstance(section, dict) else None
    if not isinstance(record, dict):
        return None
    try:
        return float(record.get("lastKnownCtx")) / 1000.0
    except (TypeError, ValueError):
        return None



def _reuse_occupancy(crew: Path) -> set[str]:
    try:
        raw = json.loads((crew / "occupancy.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    files = raw.get("files") if isinstance(raw, dict) and isinstance(raw.get("files"), dict) else raw  # noqa: E501
    if not isinstance(files, dict):
        return set()
    return {str(owner) for owner in files.values() if isinstance(owner, str)}



def _reuse_busy(crew: Path) -> set[str]:
    try:
        rows = crew_taskstate.in_flight(crew)
    except Exception as exc:  # noqa: BLE001 - 查询失败按无在途，但必须留痕
        # T203：异常不静默；状态/占用仍兜底，提示用户结果可能不完整。
        print(f"dispatch: 警告：reuse 在途查询失败（按无在途继续）："
              f"{type(exc).__name__}: {exc}", file=sys.stderr)
        rows = []
    return {str(row.get("agent") or "") for row in rows if row.get("agent")}



def _reuse_kind_filter(info: dict, tasks: dict,
                       wanted_kind: str) -> tuple[str, str | None]:
    """T237：解析候选 task_kind；不匹配时返回排除原因。"""
    candidate_kind = crew_taskclass.normalize_kind(info.get("taskKind"))
    if not candidate_kind:
        info_task = str(info.get("task") or "").strip()
        if info_task:
            candidate_kind = crew_taskclass.normalize_kind(
                (tasks.get(info_task) or {}).get("task_kind"))
    if wanted_kind and candidate_kind != wanted_kind:
        reason = (f"task_kind={candidate_kind}，与 {wanted_kind} 不符"
                  if candidate_kind else "task_kind 未知（先补录或新建时声明）")
        return candidate_kind, reason
    return candidate_kind, None



def _reuse_agent_candidate(agent: dict, *, root: Path, crew: Path,  # noqa: C901, PLR0912, PLR0913
                           receipts: list[dict], registry: dict, tasks: dict,
                           busy: set[str], wanted: str, wanted_task: str,
                           wanted_kind: str, wanted_flow: str,
                           warn: float) -> tuple[dict | None, dict | None]:
    """T239：评估单个工位；返回 (candidate, excluded)，二者至多一个非空。"""
    name = str(agent.get("name") or "").strip()
    if not name:
        return None, None
    status = str(agent.get("agent_status")
                 or agent.get("status") or "").strip().lower()
    if status not in ("idle", "done"):
        return None, None
    info = registry.get(name) if isinstance(registry, dict) else None
    info = info if isinstance(info, dict) else {}
    agent_role = (str(info.get("role") or "").strip().lower()
                  or crew_identity.derive_role(name))
    if wanted and agent_role != wanted:
        return None, None
    # T237：--task-kind 只列同 kind；缺声明排除并给补录提示。
    candidate_kind, kind_reason = _reuse_kind_filter(info, tasks, wanted_kind)
    if kind_reason:
        return None, {"agent": name, "reason": kind_reason}
    # T236：候选只列同仓（common dir 相等）；缺 cwd/非 git 排除并给原因，
    # 不再沿用「缺 cwd 视为包含」的容量口径（复用必须证明同仓）。
    cwd = str(agent.get("cwd") or agent.get("foreground_cwd") or "").strip()
    repo_match = crew_gitops.same_repo(cwd, root) if cwd else None
    if repo_match is not True:
        if not cwd:
            reason = "缺 cwd（无法确认同仓）"
        elif repo_match is None:
            reason = f"cwd 非 git 或不可判定（{cwd}）"
        else:
            reason = f"跨仓（{cwd}）"
        return None, {"agent": name, "reason": reason}
    if name in busy:
        return None, {"agent": name, "reason": "在途或有占用"}
    # T239：同 task 优先；给了 --role 时再列同角色 idle（不同 task），
    # 只提示、不自动发送。
    receipt = (_reuse_latest_receipt(receipts, name, wanted_task)
               if wanted_task else None)
    cross_task = False
    if receipt is None:
        if not wanted:
            return None, None
        receipt = _reuse_latest_any_receipt(receipts, name)
        if receipt is None:
            return None, None
        cross_task = not wanted_task or not crew_taskstate.task_matches(
            receipt.get("task"), wanted_task)
    candidate_task = str(receipt.get("task") or "").strip()
    if wanted_flow and not _reuse_flow_matches(candidate_task, wanted_flow):
        return None, {
            "agent": name,
            "reason": f"flow 不符（{_reuse_flow_of(candidate_task) or '-'}）"}
    pane = str(agent.get("pane_id") or info.get("pane") or "")
    ratio = _reuse_ctx(crew, pane) if pane else None
    if ratio is not None and ratio >= warn:
        return None, {"agent": name,
                      "reason": f"ctx {ratio:.0%} ≥ {warn:.0%}"}
    task_arg = f" --task {wanted_task}" if wanted_task else ""
    return {
        "agent": name,
        "pane": pane,
        "role": agent_role,
        "task_kind": candidate_kind or "-",
        "repo": crew_gitops.repo_identity(cwd)["root"],
        "workspace": str(agent.get("workspace_id") or ""),
        "last_receipt": str(receipt.get("ts") or ""),
        "receipt_task": candidate_task,
        "flow": _reuse_flow_of(candidate_task),
        "cross_task": cross_task,
        "ctx": "未知" if ratio is None else f"{ratio:.0%}",
        # T203/T223：ctx 未知不排除，prompt 门默认放行并审计
        # ctx_unknown_allowed=1，无需再带 --allow-unknown-ctx。
        "ctx_unknown": ratio is None,
        "suggestion": (f"python3 scripts/dispatch.py prompt --agent {name} "
                       f"--message-file <工单文件>{task_arg} --force"),
    }, None



def _reuse_candidates(root: Path, task: str | None, role: str | None,
                      task_kind: str | None = None,
                      flow: str | None = None) -> dict:
    cfg = load_config(root)
    warn = float((cfg.get("helm") or {}).get("ctxWarn", crew_config.CTX_WARN))
    crew = crew_dir(root)
    registry = load_registry(root)
    receipts = crew_taskstate.receipts(crew)
    tasks = crew_taskclass.read_tasks(root)
    busy = _reuse_busy(crew) | _reuse_occupancy(crew)
    wanted_task = str(task or "").strip()
    wanted = (role or "").strip().lower()
    wanted_kind = crew_taskclass.normalize_kind(task_kind)
    wanted_flow = str(flow or "").strip().lower()
    candidates: list[dict] = []
    excluded: list[dict] = []
    for agent in herdr_agents():
        candidate, excluded_row = _reuse_agent_candidate(
            agent, root=root, crew=crew, receipts=receipts,
            registry=registry, tasks=tasks, busy=busy, wanted=wanted,
            wanted_task=wanted_task, wanted_kind=wanted_kind,
            wanted_flow=wanted_flow, warn=warn)
        if excluded_row:
            excluded.append(excluded_row)
        if candidate:
            candidates.append(candidate)
    candidates.sort(key=lambda item: item["last_receipt"], reverse=True)
    # 同 task 候选优先展示；组内仍按最近回执倒序（稳定排序）。
    candidates.sort(key=lambda item: item["cross_task"])
    return {"task": wanted_task, "normalized": crew_taskstate.normalize_task(
                wanted_task), "role": wanted or None,
            "task_kind": wanted_kind or None, "flow": wanted_flow or None,
            "candidates": candidates, "excluded": excluded}



def _reuse_text(data: dict) -> str:
    candidates = data["candidates"]
    task_label = data["task"] or "不限（同角色）"
    flow_label = f"，flow={data['flow']}" if data.get("flow") else ""
    lines = [f"可复用工位（task={task_label}，归一={data['normalized'] or '-'}，"
             f"role={data['role'] or '不限'}，task_kind={data.get('task_kind') or '不限'}"
             f"{flow_label}）：{len(candidates)}"]
    if not candidates:
        lines.append("- 无候选：先 `dispatch.py start` 新建，或确认目标 idle/done、"
                     "无在途/占用、ctx 未超阈；可只给 --role 重查同角色工位")
    for item in candidates[:6]:
        label = "（可复用，不同 task）" if item.get("cross_task") else ""
        lines.append(
            f"- agent={item['agent']}{label} role={item['role']} "
            f"task_kind={item.get('task_kind') or '-'} pane={item['pane']} "
            f"repo={item.get('repo') or '?'} ws={item.get('workspace') or '?'} "
            f"最近回执={item['last_receipt']} ctx={item['ctx']}")
        lines.append(f"  建议：{item['suggestion']}")
    if data["excluded"]:
        names = "；".join(f"{item['agent']}（{item['reason']}）"
                          for item in data["excluded"][:3])
        lines.append(f"- 已排除 {len(data['excluded'])}：{names}")
    if any(item.get("ctx_unknown") for item in candidates):
        lines.append("- 注意：存在 ctx 未知候选；prompt 门将放行并审计 "
                     "ctx_unknown_allowed=1（已知超阈仍拒）")
    lines.append("- 仅提示不自动发送；确认后人工执行建议命令")
    out: list[str] = []
    size = 0
    for line in lines:
        length = len(line.encode("utf-8")) + 1
        if size + length > REUSE_MAX_BYTES:
            out.append("- …（超出 2KB，用 --json 查看全量）")
            break
        out.append(line)
        size += length
    return "\n".join(out) + "\n"



def cmd_reuse(args: argparse.Namespace, root: Path) -> int:
    task = str(getattr(args, "task", "") or "").strip()
    role = str(getattr(args, "role", "") or "").strip()
    flow = str(getattr(args, "flow", "") or "").strip()
    if not task and not role:
        print("dispatch: reuse 需要 --task 或 --role；查同角色工位用 "
              "`reuse --role <role> [--flow <flow>]`（T239）。",
              file=sys.stderr)
        return 2
    data = _reuse_candidates(root, task or None, role or None,
                             getattr(args, "task_kind", None), flow or None)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(_reuse_text(data))
    return 0
