"""start 生命周期入口（容量/仓库/任务类护栏编排与启动报告）。"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from ..core import capacity as crew_capacity
from ..core import gitops as crew_gitops
from ..core import identity as crew_identity
from ..core.paths import crew_dir
from . import dedupe as dispatch_dedupe
from .base import (
    INSTANCE_NAME_RE,
    START_MESSAGE_DEADLINE_SECONDS,
    START_MESSAGE_POLL_SECONDS,
    START_MESSAGE_READY_TIMEOUT_SECONDS,
    DispatchError,
    append_log,
    composed_agent_rel,
    config_preflight_errors,
    load_config,
    print_json,
    utc_now,
)
from .compose import ComposeOutcome, build_compose
from .deliver import (
    deliver_claude,
    deliver_opencode,
    deliver_qoder,
    print_compose_human,
    print_runtime_resolution_human,
    resolve_model_from_config,
    resolve_permission_mode,
)
from .guards import (
    _log_dispatch_skip,
    _precheck_dispatch,
    _repo_guard_start,
    _repo_guard_start_fields,
    _resolve_dispatch_kind,
    _start_task_class_guard,
)
from .herdr import (
    _helm_tab_after,
    _pane_cwd,
    _start_helm_tab_gate,
    herdr_agent_names,
    herdr_agents,
    herdr_agents_locked,
    registry_lock,
    sender_agent_name,
)
from .prompt import (
    _prompt_check_approvals,
    _prompt_check_ctx,
    _prompt_check_focus,
    _prompt_deliver,
    _start_first_message,
)
from .prompt_queue import enqueue_prompt, iso_after, message_digest, prompt_queue_path
from .state import agent_name_for, ensure_role_enabled, load_registry, save_registry


def _start_reject_lifecycle_args(args: argparse.Namespace) -> int | None:
    """2.2.32/T76/C2：生命周期参数只从配置解析，手传一律拒绝。"""
    if (args.model or "").strip():
        message = ("dispatch start 不再接受手传 --model：模型由配置解析"
                   "（orchestration.json agents.roles.<role> > agents.default）；"
                   "请改配置后重试。")
        if args.json:
            print_json({"errors": [message]})
        print(f"[拒绝] {message}", file=sys.stderr)
        return 2
    if (args.permission_mode or "").strip():
        message = (
            "dispatch start 不再接受手传 --permission-mode：权限模式由配置/模板解析"
            "（qoder/claude：orchestration.json agents.permissionMode；opencode：角色"
            "模板 frontmatter）；请改配置后重试。")
        if args.json:
            print_json({"errors": [message]})
        print(f"[拒绝] {message}", file=sys.stderr)
        return 2
    return None



def _start_load_config(args: argparse.Namespace,
                       root: Path) -> tuple[dict, int | None]:
    config = load_config(root)
    preflight = config_preflight_errors(root, config)
    if preflight:
        if args.json:
            print_json({"errors": preflight})
        for error in preflight:
            print(f"[拒绝] {error}", file=sys.stderr)
        return config, 1
    return config, None



def _start_capacity_guard(args: argparse.Namespace, root: Path,
                          config: dict) -> tuple[dict, int | None]:
    """2.2.31 工单 07B：工位容量硬检查（B1/B2）。

    registry.lock 临界区内取 live herdr 计数（timeout 上界）：>hard 拒建
    （rc=1，文案列计数+清单+--force 用法+勿先 tab create）；role=helm 豁免
    （换舵是替换、净工位不增，D7 B1）；--force 人工覆盖放行；锁忙（rc=3）与
    容量拒建（rc=1）可区分。拒建发生在组合之前（省组合开销）；capacity_row
    经 agent-log start 行留痕。
    """
    helm_name = str((config.get("helm") or {}).get("agentName") or "").strip()
    capacity_row: dict = {}
    with registry_lock(root):
        live_agents = herdr_agents_locked()
        cap = crew_capacity.count_crew_agents(live_agents, root, helm_name)
        capacity_cfg = crew_capacity.load_capacity_config(root)
        capacity_before = cap["total"]
        # T237：同类门复用本次计数，避免二次统计（不改返回结构，测试口径不变）
        args._capacity_before = capacity_before
        args._capacity_warn = capacity_cfg["warn"]
        args._live_agent_names = {
            str(agent.get("name") or "") for agent in live_agents
            if isinstance(agent, dict)}
        # T239：同角色复用提示复用本次 agent list，避免二次调用 herdr。
        args._live_agents = [agent for agent in live_agents
                             if isinstance(agent, dict)]
        is_helm_role = str(args.role).strip().lower() == "helm"
        if capacity_before >= capacity_cfg["hard"] and not is_helm_role:
            if not args.force:
                listing = "\n".join(f"  - {item}" for item in cap["names"][:20])
                message = (
                    f"容量拒建：本仓 crew 工位 {capacity_before} 个已超硬上限 "
                    f"{capacity_cfg['hard']}（warn={capacity_cfg['warn']}）。"
                    "\n必须关闭清单（按 pane-audit 安全规则回收，working/blocked "
                    "永不关；评审循环中的 reviewer 工位保留，先回收 one-shot "
                    "builder/runner）：\n" + listing
                    + "\n人工确认后可 --force 强制创建（留痕）："
                    "python3 scripts/dispatch.py start --role <role> --pane <pane> "
                    "--force\n提示：勿先 tab create（tab create 不在拒建范围，"
                    "空 tab 只会加重容量）。")
                if args.json:
                    print_json({"errors": [message], "capacity": cap})
                print(f"[拒绝] {message}", file=sys.stderr)
                return {}, 1
            capacity_row = {"capacityOverride": "force",
                            "capacityBefore": capacity_before,
                            "capacityHard": capacity_cfg["hard"]}
        elif is_helm_role and capacity_before >= capacity_cfg["hard"]:
            capacity_row = {"capacityOverride": "helm-handoff",
                            "capacityBefore": capacity_before,
                            "capacityHard": capacity_cfg["hard"]}
    return capacity_row, None



def _start_station_reuse_warn(args: argparse.Namespace, root: Path) -> None:
    """T239：新建同角色工位前提示同仓 idle 同角色工位（只提示，不阻断）。"""
    role = str(getattr(args, "role", "") or "").strip().lower()
    if not role or role == "helm":
        return
    try:
        agents = getattr(args, "_live_agents", None)
        if agents is None:
            agents = herdr_agents()
        registry = load_registry(root)
    except Exception:  # noqa: BLE001 - 提示项，查询失败不阻断启动
        return
    idle: list[str] = []
    for agent in agents:
        name = str(agent.get("name") or "").strip()
        if not name:
            continue
        status = str(agent.get("agent_status")
                     or agent.get("status") or "").strip().lower()
        if status != "idle":
            continue
        info = registry.get(name) if isinstance(registry, dict) else None
        info = info if isinstance(info, dict) else {}
        agent_role = (str(info.get("role") or "").strip().lower()
                      or crew_identity.derive_role(name))
        if agent_role != role:
            continue
        cwd = str(agent.get("cwd") or agent.get("foreground_cwd") or "").strip()
        if not cwd or crew_gitops.same_repo(cwd, root) is not True:
            continue
        idle.append(name)
    if not idle:
        return
    task = str(getattr(args, "task", "") or "").strip()
    flow_arg = f" --flow {task}" if task else ""
    print(f"dispatch: 提示：同仓已有 idle 同角色工位 {'、'.join(idle[:5])}；"
          f"新建前先复用 `python3 scripts/dispatch.py reuse --role {role}"
          f"{flow_arg}`（只提示，不阻断，T239）。", file=sys.stderr)



def _start_compose_and_role_check(
        args: argparse.Namespace, root: Path,
        config: dict) -> tuple[ComposeOutcome, str, int | None]:
    outcome = build_compose(root, args.role, args.runtime)
    if not outcome.ok:
        if args.json:
            print_json(outcome.report)
        else:
            print_compose_human(outcome.report)
        return outcome, "", 1
    runtime = outcome.runtime
    assert runtime is not None  # noqa: S101
    errors = ensure_role_enabled(config, args.role, outcome.custom)
    if runtime == "opencode":
        mode = outcome.mode or outcome.project_mode
        if mode == "subagent":
            errors.append("opencode subagent 不允许 dispatch 直接启动；由 primary 通过 Task 派生")
    if errors:
        if args.json:
            print_json({"errors": errors, "compose": outcome.report})
        for error in errors:
            print(f"[拒绝] {error}", file=sys.stderr)
        return outcome, runtime, 1
    return outcome, runtime, None



def _start_resolve_target(args: argparse.Namespace, config: dict, root: Path,
                          outcome: ComposeOutcome,
                          runtime: str) -> tuple[str, str, str]:
    if runtime == "opencode":
        permission_mode, permission_source = "template", "template"
    else:
        permission_mode, permission_source = resolve_permission_mode(config, None)
    if not args.pane:
        if runtime == "opencode":
            hint = "split 源 pane（dispatch 负责创建带 OPENCODE_CONFIG_DIR 的 pane）"
        else:
            hint = "目标 pane"
        raise DispatchError(f"{runtime} start 需要 --pane（{hint}）")

    name = args.name
    if name is not None:
        if not INSTANCE_NAME_RE.match(name):
            raise DispatchError(f"--name 非法：{name!r}（要求 {INSTANCE_NAME_RE.pattern}）")
    else:
        name = agent_name_for(config, args.role, outcome.custom, args.instance, root)
    if name in herdr_agent_names():
        raise DispatchError(
            f"Herdr 实例名 {name} 已存在。三个可执行选项：①关闭旧 agent；"
            "②改 projectId；③改自定义角色 alias（仅自定义）。dispatch 不自动改名/杀进程"
        )
    return permission_mode, permission_source, name



def _start_deliver(runtime: str, outcome: ComposeOutcome, name: str,  # noqa: PLR0913
                   args: argparse.Namespace, run_dir: Path,
                   permission_mode: str, model: str) -> dict:
    if runtime == "qoder":
        return deliver_qoder(outcome, name, args.pane, run_dir,
                             permission_mode, model)
    if runtime == "claude":
        return deliver_claude(outcome, name, args.pane, run_dir,
                              permission_mode, model)
    return deliver_opencode(outcome, name, args.pane, run_dir, model)



def _start_save_registry(root: Path, args: argparse.Namespace,  # noqa: PLR0913
                         outcome: ComposeOutcome, runtime: str, name: str,
                         delivery: dict, model: str, model_source: str,
                         permission_mode: str, permission_source: str) -> None:
    registry = load_registry(root)
    registry[name] = {
        "role": args.role,
        "runtime": runtime,
        "runtimeSource": outcome.report.get("runtimeResolvedFrom"),
        "agent": name,
        "pane": delivery.get("pane", args.pane),
        "composedSha256": outcome.report["composedSha256"],
        "model": model,
        "modelSource": model_source,
        "permissionMode": permission_mode,
        "permissionModeSource": permission_source,
        "task": getattr(args, "task", None) or "",
        "taskKind": getattr(args, "_task_kind", "") or "",
        "owner": name,
        "startedAt": utc_now(),
    }
    save_registry(root, registry)



def _start_log_row(args: argparse.Namespace, outcome: ComposeOutcome,  # noqa: PLR0913
                   runtime: str, name: str, delivery: dict, model: str,
                   model_source: str, permission_mode: str,
                   permission_source: str, config: dict,
                   capacity_row: dict) -> dict:
    skill_root = outcome.skill_root
    base_rel = outcome.base_path.relative_to(skill_root).as_posix() if outcome.base_path else ""
    skill_version = str(config.get("skillVersion") or "")
    row = {
        "ts": utc_now(),
        "action": "start",
        "role": args.role,
        "runtime": runtime,
        "runtimeSource": outcome.report.get("runtimeResolvedFrom"),
        "agent": name,
        "model": model,
        "modelSource": model_source,
        "permissionMode": permission_mode,
        "permissionModeSource": permission_source,
        "delivery": delivery["delivery"],
        "policySource": "base",
        "baseRef": f"{skill_version or 'unknown'}:{base_rel}",
        "baseSource": outcome.report["baseSource"],
        "baseSha256": outcome.report["baseSha256"],
        "overlayPath": outcome.report["overlayPath"],
        "overlaySha256": outcome.report["overlaySha256"],
        "composedSha256": outcome.report["composedSha256"],
        "composedPath": delivery.get("composedPath"),
        "agentFile": delivery.get("agentFile"),
        "capabilities": outcome.capabilities,
        "gates": outcome.gates,
        "result": "ok",
    }
    row.update(capacity_row)  # 2.2.31 工单 07B：helm 豁免/--force 覆盖留痕
    # T236：跨仓护栏审计（workspace/repoRoot/repoCommon/repoMatch/repoGuard）
    row.update(_repo_guard_start_fields(args))
    # T237：事项类别与同类门审计（task/taskKind/taskClassGuard/override）
    row["task"] = getattr(args, "task", None) or ""
    row["taskKind"] = getattr(args, "_task_kind", "") or ""
    task_class_override = getattr(args, "_task_class_override", None)
    if task_class_override:
        row["taskClassGuard"] = "override"
        row["taskClassOverride"] = task_class_override
    elif getattr(args, "_task_class_warn", False):
        row["taskClassGuard"] = "warn"
    elif row["taskKind"]:
        row["taskClassGuard"] = "ok"
    else:
        row["taskClassGuard"] = "unknown"
    if getattr(args, "_task_class_keywords", None):
        row["taskClassKeywords"] = args._task_class_keywords
    override = getattr(args, "_helm_tab_override", None)
    # T118/P1：每行显式标注守卫结论（clean/blocked/unknown），异常放行不得与正常行无差别
    row["helmTabGuard"] = getattr(args, "_helm_tab_guard", "clean")
    row["helmTabOverride"] = bool(override)
    if override:  # --allow-helm-tab 覆盖与前后 tab 留痕
        row["helmTab"] = override.get("helmTab")
        row["helmTabBefore"] = override.get("before")
        row["helmTabAfter"] = override.get("after")
    return row



def _same_path(left: str, right: str) -> bool:
    try:
        return Path(left).resolve() == Path(right).resolve()
    except OSError:
        return os.path.abspath(left) == os.path.abspath(right)



def _ignore_pattern(rel: Path) -> str:
    name = "crew-*.md" if rel.name.startswith("crew-") else "*.md"
    parent = rel.parent.as_posix()
    return name if parent == "." else f"{parent}/{name}"



def _ensure_cwd_sync_ignored(station_cwd: Path, rel: Path) -> None:
    """把同步副本加入工位仓本地 `info/exclude`（幂等；非 git/失败只告警）。

    副本是 dispatch 生成物；不忽略会让 builder 的 `crew-ticket stage` 把它当
    清单外改动拒绝。只写工位仓本地 exclude，不动任何入库文件。

    T137 残余：exclude 对已跟踪文件无效。写前用 `git ls-files` 检测，命中则
    跳过并告警（该路径属工位仓版本管理，同步内容会以普通改动出现在 git
    status；是否入库或改回项目根启动由工位/派单方决定）。
    """
    try:
        proc = subprocess.run(  # noqa: S603
            ["git", "-C", str(station_cwd), "ls-files", "--error-unmatch",  # noqa: S607
             "--", rel.as_posix()], capture_output=True, text=True, check=False)
        if proc.returncode == 0:
            print(f"dispatch: 警告：{rel.as_posix()} 已被工位仓跟踪，"
                  "info/exclude 对其不生效（跳过写入）；同步内容会出现在 git "
                  "status，请人工决定是否纳入版本管理或改在项目根启动",
                  file=sys.stderr)
            return
        proc = subprocess.run(  # noqa: S603
            ["git", "-C", str(station_cwd), "rev-parse", "--git-path",  # noqa: S607
             "info/exclude"], capture_output=True, text=True, check=False)
        if proc.returncode != 0 or not proc.stdout.strip():
            return
        exclude = Path(proc.stdout.strip())
        if not exclude.is_absolute():
            exclude = station_cwd / exclude
        pattern = _ignore_pattern(rel)
        text = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
        if pattern in text.splitlines():
            return
        exclude.parent.mkdir(parents=True, exist_ok=True)
        prefix = "" if not text or text.endswith("\n") else "\n"
        with exclude.open("a", encoding="utf-8") as handle:
            handle.write(f"{prefix}# agent-crew T137: dispatch 同步的工位角色副本\n"
                         f"{pattern}\n")
    except OSError as exc:
        print(f"dispatch: 警告：工位 cwd 忽略规则写入失败（{station_cwd}）：{exc}",
              file=sys.stderr)



def sync_composed_agent(outcome: ComposeOutcome, runtime: str,
                        dest_root: Path) -> dict:
    """T249：不再向工位 runtime 目录同步组合产物。

    工位 cwd 与项目根不同时，角色唯一真源仍以项目根 `.crew/agents/<role>.md`
    为准（或同一仓 worktree 自带该文件）；这里校验目标 cwd 可用角色路径并返回
    `not-needed`/`present`，不写副本。
    """
    _ = runtime
    rel = composed_agent_rel("", outcome.role_id)
    dest = Path(dest_root) / rel
    if dest.is_file():
        return {"status": "in-sync", "path": str(dest), "rel": rel.as_posix()}
    return {"status": "not-needed", "path": str(outcome.root / rel),
            "rel": rel.as_posix()}



def _start_sync_role_for_station(args: argparse.Namespace,
                                 outcome: ComposeOutcome, runtime: str) -> dict:
    """T137：start 前按目标 pane 的 cwd 预同步角色产物。

    cwd 可判定且 ≠ 项目根 → 同步（失败拒启）；cwd 与项目根一致 → not-needed；
    cwd 不可判定 → unknown，交由启动后校验兜底重试同步。
    """
    cwd, reason = _pane_cwd(args.pane)
    if not cwd:
        return {"status": "unknown", "cwd": "", "reason": reason}
    if _same_path(cwd, str(outcome.root)):
        return {"status": "not-needed", "cwd": cwd}
    info = sync_composed_agent(outcome, runtime, Path(cwd))
    info["cwd"] = cwd
    return info



def _start_verify_cwd(root: Path, name: str, row: dict,
                      sync: dict | None = None, resync=None) -> None:
    """S9+T137：启动后校验工位 cwd==项目根。

    cwd 不符且角色产物已同步 → log 记 `cwdMismatch=synced`（result 保持 ok）；
    未同步时用 resync 兜底补同步，失败或不可补时仍记 `result=cwdMismatch`
    并给 close 重跑/工位内 cd 的显式处置。
    """
    cwd_expected = str(root)
    cwd_actual = ""
    try:
        agents = herdr_agents()
        entry = next((a for a in agents if a.get("name") == name), None)
        cwd_actual = str((entry or {}).get("cwd")
                         or (entry or {}).get("foreground_cwd") or "").strip()
    except Exception as exc:  # noqa: BLE001 - 校验失败不阻断启动结果
        cwd_actual = ""
        print(f"dispatch: 警告：启动后 cwd 校验失败（herdr agent list 不可用）：{exc}",
              file=sys.stderr)
    cwd_mismatch = bool(cwd_actual) and not _same_path(cwd_actual, cwd_expected)
    row["cwd"] = cwd_actual or "unknown"
    row["cwdExpected"] = cwd_expected
    # T236：同仓不同目录（linked worktree/子目录）与跨仓区分；后者才是护栏事故。
    repo_match = (crew_gitops.same_repo(cwd_actual, cwd_expected)
                  if cwd_actual else None)
    row["repoMatch"] = repo_match
    info = sync if isinstance(sync, dict) else {}
    if not cwd_mismatch:
        if cwd_actual and info.get("status") in ("synced", "in-sync"):
            row["cwdSync"] = "not-needed"
        if not cwd_actual:
            row["cwd"] = "unknown"
            print(
                f"dispatch: 警告：无法确认工位 {name} 的 cwd（agent list 缺字段）",
                file=sys.stderr)
        return
    if info.get("status") in ("synced", "in-sync") and _same_path(
            cwd_actual, str(info.get("cwd") or "")):
        row["cwdMismatch"] = "same-repo" if repo_match is True else "synced"
        print(f"dispatch: 工位 {name} cwd={cwd_actual} ≠ 项目根 {cwd_expected}；"
              f"已同步角色产物到 {info.get('path')}"
              f"（cwdMismatch={row['cwdMismatch']}）")
        return
    if resync is not None:
        try:
            info = resync(cwd_actual)
            row["cwdMismatch"] = "same-repo" if repo_match is True else "synced"
            row["cwdSync"] = info.get("status", "synced")
            print(f"dispatch: 工位 {name} cwd={cwd_actual} ≠ 项目根 {cwd_expected}；"
                  f"已补同步角色产物到 {info.get('path')}"
                  f"（cwdMismatch={row['cwdMismatch']}）")
            return
        except DispatchError as exc:
            row["result"] = "cwdMismatch"
            row["cwdSync"] = "failed"
            print(f"dispatch: 警告：{exc}；角色文件未落地，--agent/首动作会失效："
                  f"请 close {name} 后重新 start（或先 cd 到项目根）",
                  file=sys.stderr)
            return
    row["result"] = "cwdMismatch"
    print(
        f"dispatch: 警告：工位 {name} cwd={cwd_actual} ≠ 项目根 {cwd_expected}"
        "（cwdMismatch）：建议 close 后在项目根重新 start；工位内 cd 到项目根"
        "可临时纠正",
        file=sys.stderr)



def _start_print_result(args: argparse.Namespace, name: str, runtime: str,  # noqa: PLR0913
                        outcome: ComposeOutcome, delivery: dict, model: str,
                        model_source: str,
                        first_message: str | None = None) -> None:
    payload = {
        "agent": name,
        "role": args.role,
        "runtime": runtime,
        "runtimeResolvedFrom": outcome.report.get("runtimeResolvedFrom"),
        "model": model,
        "modelSource": model_source,
        "delivery": delivery["delivery"],
        "firstMessage": first_message,
        "composedSha256": outcome.report["composedSha256"],
        "composedPath": delivery.get("composedPath", ""),
        "gates": outcome.gates,
    }
    if args.json:
        print_json(payload)
    else:
        print(f"已启动 {name}（{runtime}，delivery={delivery['delivery']}）")
        print_runtime_resolution_human(outcome.report)
        print(f"角色文件：{delivery.get('composedPath', '')}")



def _wait_agent_ready(name: str,
                      timeout: float | None = None) -> tuple[bool, str]:
    """P0/FB-032：等待新工位 `interactive_ready=true` 且 `agent_status=idle`。

    上限 timeout 秒；herdr list 不可用立即返回未就绪（交由队列 + guard 兜底）。
    """
    limit = START_MESSAGE_READY_TIMEOUT_SECONDS if timeout is None else timeout
    deadline = time.time() + max(0.0, limit)
    last = "目标尚未出现在 herdr agent list"
    while True:
        try:
            agents = herdr_agents()
        except DispatchError as exc:
            return False, f"herdr agent list 不可用：{exc}"
        entry = next((item for item in agents
                      if item.get("name") == name), None)
        if entry is not None:
            status = str(entry.get("agent_status") or "").strip().lower()
            ready = bool(entry.get("interactive_ready"))
            if ready and status == "idle":
                return True, "interactive_ready+idle"
            last = (f"interactive_ready={ready}，"
                    f"agent_status={status or '未知'}")
        if time.time() >= deadline:
            return False, last
        time.sleep(START_MESSAGE_POLL_SECONDS)



def _start_deliver_first_message(args: argparse.Namespace, root: Path,  # noqa: PLR0913
                                 info: dict, name: str, message: str,
                                 receipt_required: bool,
                                 task: str | None,
                                 dispatch_id: str | None = None) -> tuple[bool, str]:
    """P0：start 就绪后直投首单；走与 prompt 相同的 ctx/聚焦/审批/投递门。"""
    # 复用 prompt 参数口径（agent/task/compact），但不污染 start --json 输出。
    deliver_args = argparse.Namespace(**vars(args))
    deliver_args.agent = name
    deliver_args.task = task
    deliver_args.compact = False
    try:
        ctx_note = _prompt_check_ctx(
            deliver_args, info, root, task=task, source="start-message")
        focused_empty = _prompt_check_focus(
            deliver_args, info, ctx_note, receipt_required, root)
        _prompt_check_approvals(
            deliver_args, info, ctx_note, receipt_required, root)
        _prompt_deliver(
            deliver_args, info, ctx_note, receipt_required, root, message,
            focused_empty=focused_empty, task=task, source="start-message",
            quiet=True, dispatch_id=dispatch_id)
    except DispatchError as exc:
        return False, str(exc)
    except Exception as exc:  # noqa: BLE001 - 首单不丢：异常也回退入队
        return False, f"{type(exc).__name__}: {exc}"
    return True, ctx_note



def _start_first_message_precheck(args: argparse.Namespace, root: Path,
                                  name: str, message: str
                                  ) -> tuple[str | None, str | None]:
    """T235/T275：start 首单发送前查重；命中 skip 直接 fail-loud 不启动工位。"""
    decision = _precheck_dispatch(
        args, root, name, message, getattr(args, "task", None),
        default_broadcast=False)
    if decision is None:
        return message, None
    if decision.action == "skip":
        _log_dispatch_skip(root, name, getattr(args, "task", None),
                           message, decision)
        raise DispatchError(
            "首单被幂等跳过，未启动工位（避免新工位空转）："
            f"{decision.message} "
            "确认旧派单未消费时用同一 start 命令加 `--replay` 重跑"
            "（等价 --force 并留痕）；或按提示检查 dispatch 台账后再操作。",
            2)
    return message, decision.dispatch_id


def _start_handle_first_message(args: argparse.Namespace, root: Path,  # noqa: PLR0913
                                name: str, runtime: str, message: str,
                                receipt_required: bool,
                                dispatch_id: str | None = None) -> str:
    """P0：首单就绪即投，否则入队并记录 deadline；返回 start 行 firstMessage。"""
    registry_info = load_registry(root).get(name)
    info = (registry_info if isinstance(registry_info, dict)
            else {"role": args.role, "runtime": runtime})
    ready, ready_note = _wait_agent_ready(name)
    delivered = False
    why = ready_note
    if ready:
        delivered, why = _start_deliver_first_message(
            args, root, info, name, message, receipt_required,
            getattr(args, "task", None), dispatch_id=dispatch_id)
    if delivered:
        # 投递行由 _prompt_deliver 记 source=start-message/result=ok。
        return "herdr"
    deadline = iso_after(START_MESSAGE_DEADLINE_SECONDS)
    try:
        enqueue_prompt(root, name, message, receipt_required,
                       getattr(args, "task", None), source="start-message",
                       deadline=deadline,
                       meta={"dispatch_id": dispatch_id,
                             "kind": _resolve_dispatch_kind(args, getattr(args, "task", None))})
        if dispatch_id:
            # T238/P0-1：入队不等于消费；queued 超宽限才允许同文重投。
            dispatch_dedupe.mark(crew_dir(root), dispatch_id, "queued")
    except DispatchError as exc:
        # P2-3：队列损坏先隔离再重投，避免 prompt 再次命中同一损坏队列。
        queue_path = prompt_queue_path(root, name)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        recovery = (f"mv {queue_path} {queue_path}.corrupt-{stamp} && "
                    f"python3 scripts/dispatch.py prompt --agent {name} "
                    f"--message-file {getattr(args, 'message_file', '<file>')}")
        append_log(root, {
            "ts": utc_now(), "action": "prompt", "agent": name,
            "role": args.role, "runtime": runtime, "delivery": "none",
            "focus": "start-message-queue-error",
            "sender": sender_agent_name(),
            "task": getattr(args, "task", None),
            "source": "start-message", "result": "queue-error",
            "reason": str(exc)[:200], "recovery": recovery,
        })
        print(f"首单入队失败（工位已启动）：{exc}\n"
              f"恢复命令：{recovery}", file=sys.stderr)
        return "queue-error"
    # ctx 未知按 T223 默认放行；未就绪/门拒绝都给出可执行原因。
    print(f"首单已入队（start-message）：{why}；deadline={deadline}，"
          "agent 就绪（idle）即由 guard flush，不依赖首报；"
          "ctx 未知将放行并审计 ctx_unknown_allowed=1。", file=sys.stderr)
    append_log(root, {
        "ts": utc_now(), "action": "prompt", "agent": name,
        "role": args.role, "runtime": runtime, "delivery": "queued",
        "focus": "deferred-start-message", "sender": sender_agent_name(),
        "task": getattr(args, "task", None), "ctx": None,
        "receipt_required": receipt_required,
        "message_digest": message_digest(message),
        "source": "start-message", "result": "queued",
        "reason": why[:200], "deadline": deadline,
    })
    return "queued"



def cmd_start(args: argparse.Namespace, root: Path) -> int:  # noqa: C901
    # —— 2.2.32/T76/C2：生命周期参数只从配置解析，手传一律拒绝（防漂移与
    # BUG-010 同型事故；改 orchestration.json 后重启工位生效）。参数校验先于
    # load_config/预检/compose/容量——配置缺失或损坏时也先给参数指引。 ——
    code = _start_reject_lifecycle_args(args)
    if code is not None:
        return code
    config, code = _start_load_config(args, root)
    if code is not None:
        return code
    capacity_row, code = _start_capacity_guard(args, root, config)
    if code is not None:
        return code
    # T237：同类单工位硬门（在组合/投递之前拒启；容量计数已由上一门取得）。
    _start_task_class_guard(args, root, config)
    # T239：同角色工位复用提示（只提示，不阻断）。
    _start_station_reuse_warn(args, root)
    outcome, runtime, code = _start_compose_and_role_check(args, root, config)
    if code is not None:
        return code
    permission_mode, permission_source, name = _start_resolve_target(
        args, config, root, outcome, runtime)
    # T236：跨仓硬门——目标 pane 属另一仓库即 rc=2；无法判定按 unknownRepo
    # 告警放行并留痕（repoGuard=unknown）。位置在组合/名称校验之后、首报排队与
    # 投递之前：拒启不写台账、不入队、不触碰目标工位。
    _repo_guard_start(args, root, config)
    # T194：--message-file 在启动前读完并查重；启动成功后原子入首报队列
    first_message: str | None = None
    first_message_text: str | None = None
    first_receipt_required = False
    first_dispatch_id: str | None = None
    if getattr(args, "message_file", None):
        candidate_text, first_receipt_required = _start_first_message(
            args, args.role, root)
        first_message_text, first_dispatch_id = _start_first_message_precheck(
            args, root, name, candidate_text)
    code = _start_helm_tab_gate(args, root, config)  # T118：worker 不得落总舵 tab
    if code is not None:
        return code
    # T137：外部 worktree 工位 cwd 没有项目根的 .claude/.qoder/.opencode 角色
    # 产物，先按目标 pane cwd 同步；写失败在此拒启（工位尚未创建）。
    sync_info = _start_sync_role_for_station(args, outcome, runtime)
    run_dir = None  # T242：启动不再生成 compose 快照；参数保留兼容
    # 2.2.32/T76/C2：模型按配置级联解析（roles.<role> > default；三栈通用），
    # T275/FB-158：传入实际解析出的 runtime，跨 backend 的 model 不下发。
    # registry/agent-log 记 modelSource 保审计链（手传已在上方拒绝）。
    model, model_source = resolve_model_from_config(
        config, args.role, runtime=runtime)
    delivery = _start_deliver(runtime, outcome, name, args, run_dir,
                              permission_mode, model)
    _start_save_registry(root, args, outcome, runtime, name, delivery, model,
                         model_source, permission_mode, permission_source)
    if first_message_text is not None:
        first_message = _start_handle_first_message(
            args, root, name, runtime, first_message_text,
            first_receipt_required, dispatch_id=first_dispatch_id)
    _helm_tab_after(args)  # T118：override 启动后记录落点 tab（前后状态留痕）
    row = _start_log_row(args, outcome, runtime, name, delivery, model,
                         model_source, permission_mode, permission_source,
                         config, capacity_row)
    row["firstMessage"] = first_message
    row["cwdSync"] = sync_info.get("status", "unknown")
    if sync_info.get("path"):
        row["cwdSyncPath"] = sync_info["path"]
    _start_verify_cwd(
        root, name, row, sync=sync_info,
        resync=lambda cwd: sync_composed_agent(outcome, runtime, Path(cwd)))
    append_log(root, row)
    _start_print_result(args, name, runtime, outcome, delivery, model,
                        model_source, first_message)
    return 0
