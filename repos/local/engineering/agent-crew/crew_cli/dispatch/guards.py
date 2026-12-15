"""派单护栏：同类单工位、仓库边界、查重预检与 kind 解析。"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from ..core import gitops as crew_gitops
from ..core import identity as crew_identity
from ..core import taskclass as crew_taskclass
from ..core.paths import CrewPathsError, crew_dir
from . import dedupe as dispatch_dedupe
from .base import (
    DISPATCH_KIND_RE,
    REPO_GUARD_DEFAULTS,
    REPO_GUARD_OVERRIDE_WINDOW_SECONDS,
    TASK_CLASS_OVERRIDE_WINDOW_SECONDS,
    DispatchError,
    append_log,
    load_config,
    utc_now,
)
from .herdr import (
    _pane_info,
    herdr_agents,
    project_identity,
    resolve_agent_entry,
    run_herdr,
    sender_agent_name,
)
from .prompt_queue import message_digest, parse_iso_ts


def _task_class_override_count(root: Path, sender: str, kind: str) -> int:
    """近 1 小时同发送方/同 kind 的 override 次数（读 start 行）。"""
    path = crew_dir(root) / "agent-log.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-2000:]
    except OSError:
        return 0
    now = time.time()
    count = 0
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("taskClassGuard") != "override":
            continue
        detail = row.get("taskClassOverride")
        if not isinstance(detail, dict):
            continue
        if (str(detail.get("sender") or "") != sender
                or str(detail.get("taskKind") or "") != kind):
            continue
        stamp = parse_iso_ts(row.get("ts"))
        if stamp is not None and now - stamp <= TASK_CLASS_OVERRIDE_WINDOW_SECONDS:
            count += 1
    return count



def _task_class_force_check(root: Path, cfg: dict, kind: str,
                            args: argparse.Namespace) -> tuple[bool, str]:
    """同类门逃生口：资格 / 理由 / 3 次每小时（只对本次调用生效）。"""
    sender = sender_agent_name()
    role = crew_identity.derive_role(sender)
    reason = str(getattr(args, "reason", "") or "").strip()
    if len(reason) < 10:
        return False, (
            "同类单工位放行已拦（force-reason）：`--force` 必须同时带 "
            "`--reason <≥10 字理由>`。")
    actors = {str(item) for item in cfg.get("forceActors") or []}
    if not (sender == "dispatch" or role in ("helm", "firstmate")
            or sender in actors or (role and role in actors)):
        return False, (
            f"同类单工位放行已拦（force-actor）：{sender}（{role or '未知角色'}）"
            "无权使用 `--force`；仅 helm/firstmate/手工 CLI 或 "
            "taskClassGuard.forceActors 显式列名的工位可用。")
    limit = int(cfg.get("forceLimitPerHour", 3))
    used = _task_class_override_count(root, sender, kind)
    if used >= limit:
        return False, (
            f"同类单工位放行已拦（force-rate）：{sender} 近 1 小时对 "
            f"task_kind={kind} 已放行 {used} 次（上限 {limit}）；请收敛后转 "
            "Captain 决策，或在配置 taskClassGuard.allowParallel 登记长期允许。")
    return True, ""



def _task_class_allow_parallel(cfg: dict, kind: str) -> bool:
    """taskClassGuard.allowParallel 命中（taskKind 一致且未过期）。

    T237：必须显式 `expiresAt`（ISO8601）；缺失/非法/已过期一律不生效，
    防止一次性放行被当成长期许可（不再默认永久有效）。
    """
    now = time.time()
    invalid = False
    for item in cfg.get("allowParallel") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("taskKind") or "").strip().lower() != kind:
            continue
        expires = parse_iso_ts(item.get("expiresAt"))
        if expires is None:
            invalid = True
            continue
        if expires > now:
            return True
    if invalid:
        print("dispatch: 警告：taskClassGuard.allowParallel 存在缺/非法 "
              "expiresAt 的条目，已忽略（须写 ISO8601 到期时间，T237）。",
              file=sys.stderr)
    return False



def _start_task_class_guard(args: argparse.Namespace, root: Path,  # noqa: C901, PLR0912
                            config: dict) -> None:
    """T237：task_kind 声明 + simple kind 单 owner 硬门 + 容量联动。

    `mode=off` 完全不拦；`mode=warn` 只告警放行；`mode=enforce`（默认）
    未声明/同类多工位 rc=2，`--force --reason` 人工兜底并留痕。
    """
    cfg = crew_taskclass.load_config(root)
    tasks = crew_taskclass.read_tasks(root)
    kind, source = crew_taskclass.resolve_task_kind(
        root, explicit=getattr(args, "task_kind", None),
        task=getattr(args, "task", None), tasks=tasks)
    args._task_kind = kind
    args._task_kind_source = source
    if cfg["mode"] == "off":
        return
    message_file = getattr(args, "message_file", None)
    text = ""
    if message_file:
        try:
            text = Path(str(message_file)).read_text(encoding="utf-8")
        except OSError:
            text = ""
    hits = crew_taskclass.keyword_hits(text or str(getattr(args, "task", "") or ""),
                                       cfg)
    args._task_class_keywords = hits
    if hits:
        print(f"dispatch: 警告：消息命中简单事项关键词 {hits}；"
              "task_kind 声明仍是硬要求（关键词不能替代声明，T237）。",
              file=sys.stderr)
    role = str(args.role).strip().lower()
    enforce = cfg["mode"] == "enforce"
    if not kind and cfg.get("requireTaskKind") and enforce and role != "helm":
        raise DispatchError(crew_taskclass.missing_kind_message(cfg), 2)
    if kind and not crew_taskclass.valid_kind(kind, cfg):
        if enforce:
            raise DispatchError(
                f"task_kind 非法：{kind!r}；可选 "
                + "/".join(cfg.get("kinds") or []) + "（T237）。", 2)
        print(f"dispatch: 警告：task_kind={kind!r} 不在配置枚举内。",
              file=sys.stderr)
    if not kind or not crew_taskclass.is_simple(kind, cfg):
        return
    live_names = getattr(args, "_live_agent_names", None)
    entries = crew_taskclass.active_same_class(
        root, kind, exclude_task=getattr(args, "task", None),
        exclude_agent=args.name, live_names=live_names)
    capacity_before = getattr(args, "_capacity_before", None)
    capacity_warn = getattr(args, "_capacity_warn", None)
    at_warn = (capacity_before is not None and capacity_warn is not None
               and capacity_before >= capacity_warn)
    if not entries and not at_warn:
        return
    if _task_class_allow_parallel(cfg, kind):
        print(f"dispatch: task_kind={kind} 命中 allowParallel，跳过同类硬门。",
              file=sys.stderr)
        return
    if cfg["mode"] == "warn":
        print(crew_taskclass.block_message(
            kind, entries, cfg, capacity_warn=at_warn and not entries),
            file=sys.stderr)
        args._task_class_warn = True
        return
    if args.force:
        ok, why = _task_class_force_check(root, cfg, kind, args)
        if not ok:
            raise DispatchError(why, 2)
        args._task_class_override = {
            "sender": sender_agent_name(), "taskKind": kind,
            "existing": [
                {"task": item["task"], "owner": item["owner"],
                 "agent": item["agent"]} for item in entries[:8]],
            "reason": str(getattr(args, "reason", "") or "").strip(),
        }
        return
    raise DispatchError(
        crew_taskclass.block_message(
            kind, entries, cfg, capacity_warn=at_warn and not entries), 2)



def _resolve_dispatch_kind(args: argparse.Namespace, task: str | None,
                           default_broadcast: bool = False) -> str:
    """T235：先分类再判重。CLI `--kind` 优先，其次消息首行 `kind:`，最后按
    是否带 task/key 推断；notify 无 key 默认 broadcast，prompt/start 为
    unclassified（执行派单无 key 默认 block）。"""
    explicit = str(getattr(args, "kind", "") or "").strip().lower()
    if explicit in ("task", "broadcast"):
        return explicit
    if task or getattr(args, "dedupe_key", None):
        return "task"
    source = str(getattr(args, "_source_message", "") or "")
    match = DISPATCH_KIND_RE.match(source)
    if match:
        return match.group(1).lower()
    return "broadcast" if default_broadcast else "unclassified"



def _repo_guard_config(root: Path, config: dict | None = None) -> dict:
    """repoGuard 配置（热读；非法值回退缺省，mode 仅 enforce/warn/off）。"""
    source = config
    if source is None:
        try:
            source = load_config(root)
        except (DispatchError, OSError):
            source = {}
    section = source.get("repoGuard") if isinstance(source, dict) else None
    merged = dict(REPO_GUARD_DEFAULTS)
    if isinstance(section, dict):
        merged.update({key: value for key, value in section.items()
                       if value is not None})
    mode = str(merged.get("mode") or "enforce").strip().lower()
    merged["mode"] = mode if mode in ("enforce", "warn", "off") else "enforce"
    unknown = str(merged.get("unknownRepo") or "warn").strip().lower()
    merged["unknownRepo"] = "block" if unknown == "block" else "warn"
    actors = merged.get("forceActors")
    merged["forceActors"] = ([str(item) for item in actors]
                             if isinstance(actors, list) else [])
    allow = merged.get("allow")
    merged["allow"] = ([item for item in allow if isinstance(item, dict)]
                       if isinstance(allow, list) else [])
    try:
        merged["forceLimitPerHour"] = max(
            1, int(merged.get("forceLimitPerHour", 3)))
    except (TypeError, ValueError):
        merged["forceLimitPerHour"] = 3
    return merged



def _agent_target_info(name: str) -> dict:
    """目标 agent 的 cwd/workspace（herdr agent list）；不可判定返回原因。"""
    try:
        agents = herdr_agents()
    except Exception as exc:  # noqa: BLE001 - herdr 不可用/输出异常按 unknown 放行
        return {"cwd": "", "workspace": "",
                "reason": f"herdr agent list 不可用：{exc}"}
    entry = resolve_agent_entry(agents, name)
    if entry is None:
        return {"cwd": "", "workspace": "",
                "reason": f"目标 {name} 不在本机 herdr agent list"}
    cwd = str(entry.get("cwd") or entry.get("foreground_cwd") or "").strip()
    workspace = str(entry.get("workspace_id") or entry.get("workspace") or "").strip()
    return {"cwd": cwd, "workspace": workspace,
            "reason": "" if cwd else f"agent {name} 缺 cwd 字段"}



def _repo_guard_target(root: Path, target_cwd: str,
                       target_workspace: str = "") -> dict:
    """组装跨仓判定事实（不改策略）：from/to 仓、是否同仓。"""
    source = crew_gitops.repo_identity(root)
    text = str(target_cwd or "").strip()
    target = (crew_gitops.repo_identity(text) if text
              else {"root": "", "common": "", "status": "unknown"})
    match = None
    if source["status"] == "known" and target["status"] == "known" and text:
        match = source["common"] == target["common"]
    return {
        "fromRepo": source["common"] or str(root),
        "fromRoot": source["root"] or str(root),
        "toRepo": target["common"],
        "toRoot": target["root"],
        "targetCwd": text,
        "targetWorkspace": str(target_workspace or "").strip(),
        "repoMatch": match,
        "status": "unknown" if match is None else ("ok" if match else "cross"),
    }



def _repo_value_matches(value: object, root: str, common: str) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    try:
        resolved = str(Path(text).expanduser().resolve())
    except (OSError, RuntimeError, ValueError):
        resolved = text
    return resolved in (root, common)



def _repo_guard_allow_hit(cfg: dict, info: dict) -> bool:
    """repoGuard.allow 命中（fromRepo/toRepo 对，expiresAt 过期即失效）。"""
    now = time.time()
    for entry in cfg.get("allow") or []:
        expires = parse_iso_ts(entry.get("expiresAt"))
        if expires is not None and expires <= now:
            continue
        if (_repo_value_matches(entry.get("fromRepo"), info["fromRoot"],
                                info["fromRepo"])
                and _repo_value_matches(entry.get("toRepo"), info["toRoot"],
                                        info["toRepo"])):
            return True
    return False



def _repo_guard_override_count(root: Path, sender: str, from_repo: str,
                               to_repo: str) -> int:
    """近 1 小时同发送方/同仓对的 override 次数（读 agent-log 尾部）。"""
    path = crew_dir(root) / "agent-log.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-2000:]
    except OSError:
        return 0
    now = time.time()
    count = 0
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("repoGuard") != "override":
            continue
        detail = row.get("repoGuardOverride")
        if not isinstance(detail, dict):
            continue
        if (str(detail.get("sender") or "") != sender
                or str(detail.get("fromRepo") or "") != from_repo
                or str(detail.get("toRepo") or "") != to_repo):
            continue
        stamp = parse_iso_ts(row.get("ts"))
        if stamp is not None and now - stamp <= REPO_GUARD_OVERRIDE_WINDOW_SECONDS:
            count += 1
    return count



def _repo_guard_force_check(root: Path, cfg: dict, info: dict,
                            args: argparse.Namespace) -> tuple[bool, str]:
    """逃生口资格/理由/限流；返回 (ok, 拒绝文案)。"""
    sender = sender_agent_name()
    role = crew_identity.derive_role(sender)
    reason = str(getattr(args, "reason", "") or "").strip()
    if len(reason) < 10:
        return False, (
            "跨仓放行已拦（force-reason）：`--force-cross-repo` 必须同时带 "
            "`--reason <≥10 字理由>`。")
    actors = {str(item) for item in cfg.get("forceActors") or []}
    if not (sender == "dispatch" or role in ("helm", "firstmate")
            or sender in actors or (role and role in actors)):
        return False, (
            f"跨仓放行已拦（force-actor）：{sender}（{role or '未知角色'}）无权使用 "
            "`--force-cross-repo`；仅 helm/firstmate/手工 CLI 或 "
            "repoGuard.forceActors 显式列名的工位可用。")
    limit = int(cfg.get("forceLimitPerHour", 3))
    used = _repo_guard_override_count(
        root, sender, info["fromRepo"], info["toRepo"])
    if used >= limit:
        return False, (
            f"跨仓放行已拦（force-rate）：{sender} 近 1 小时对该仓对已放行 "
            f"{used} 次（上限 {limit}）；请收敛后转 Captain 决策，或在配置 "
            "repoGuard.allow 登记长期允许。")
    return True, ""



def _repo_guard_block_message(action: str, info: dict, role: str = "",
                              detail: str = "") -> str:
    target_root = info.get("toRoot") or info.get("targetCwd") or "<目标仓>"
    if detail:
        return (
            f"跨仓护栏：无法判定目标 {info.get('target') or ''} 的仓库归属"
            f"（{detail}）。按 repoGuard.unknownRepo=block 拒绝；"
            "确认目标 cwd 后重试。")
    if action == "start":
        workspace = info.get("targetWorkspace") or "<ws>"
        role_text = role or "<角色>"
        return (
            f"跨仓护栏：目标 pane 的 cwd={info.get('targetCwd')} 属于另一仓库"
            f"（{target_root}），与项目根 {info.get('fromRoot')} 不同仓。\n"
            "请在目标仓建独立 tab 后启动：\n"
            f"  python3 scripts/dispatch.py --root {target_root} tab create "
            f"--workspace {workspace} --label <流>·{role_text} --cwd {target_root}\n"
            f"  python3 scripts/dispatch.py --root {target_root} start --role "
            f"{role_text} --pane <新pane>\n"
            "确需在此启动：helm/firstmate/手工 CLI 加 "
            "`--force-cross-repo --reason <≥10 字理由>`。")
    if action == "notify":
        return (
            "跨仓护栏：notify 的执行派单（task/dedupe-key）目标在另一仓库"
            f"（{target_root}），与发送方 {info.get('fromRoot')} 不同仓。"
            "notify 只做跨项目通报；执行任务请在目标仓派单（start/prompt），"
            "或改为 `--kind broadcast` 纯通报。")
    return (
        f"跨仓护栏：目标 {info.get('target') or ''} 在另一仓库"
        f"（{target_root}），与项目根 {info.get('fromRoot')} 不同仓。"
        "请到目标仓起工位后派单，或改用 notify 发通报。"
        "确需跨仓：helm/firstmate/手工 CLI 加 "
        "`--force-cross-repo --reason <≥10 字理由>`。")



def _log_repo_guard_override(root: Path, info: dict) -> None:
    payload = {
        "sender": info.get("sender") or sender_agent_name(),
        "fromRepo": info.get("fromRepo"),
        "toRepo": info.get("toRepo"),
        "reason": info.get("reason") or "",
    }
    info["repoGuardOverride"] = payload
    append_log(root, {
        "ts": utc_now(), "action": info.get("action") or "repo-guard",
        "agent": info.get("target"), "sender": payload["sender"],
        "repoGuard": "override", "repoGuardOverride": payload,
        "result": "override",
    })



def _repo_guard_decision(root: Path, args: argparse.Namespace, *,  # noqa: PLR0913
                         action: str, target: str, target_cwd: str,
                         target_workspace: str = "", role: str = "",
                         target_reason: str = "",
                         config: dict | None = None) -> dict:
    """T236 跨仓门：同仓/不可观测/allow/warn 放行，enforce 跨仓 rc=2。

    判定结果挂到 `args._repo_guard` 供 agent-log/台账复用；override 立即写
    agent-log（`repoGuardOverride`），限流按同发送方/同仓对近 1 小时计数。
    """
    cfg = _repo_guard_config(root, config)
    info = _repo_guard_target(root, target_cwd, target_workspace)
    info.update({"action": action, "target": target, "mode": cfg["mode"],
                 "role": role,
                 "reason": str(getattr(args, "reason", "") or "").strip()})
    args._repo_guard = info
    if cfg["mode"] == "off":
        info["status"] = "off"
        return info
    if info["status"] == "unknown":
        if cfg["unknownRepo"] == "block":
            raise DispatchError(
                _repo_guard_block_message(action, info, role,
                                          detail=target_reason), 2)
        return info
    if info["status"] == "ok":
        return info
    if _repo_guard_allow_hit(cfg, info):
        info["status"] = "allow"
        return info
    if getattr(args, "force_cross_repo", False):
        ok, why = _repo_guard_force_check(root, cfg, info, args)
        if not ok:
            raise DispatchError(why, 2)
        info["status"] = "override"
        info["sender"] = sender_agent_name()
        _log_repo_guard_override(root, info)
        return info
    if cfg["mode"] == "warn":
        info["status"] = "warn"
        print(f"dispatch: 警告：{target} 在另一仓库"
              f"（{info['toRoot'] or target_cwd}），repoGuard=warn 放行"
              "（mode=enforce 将拒绝）", file=sys.stderr)
        return info
    raise DispatchError(_repo_guard_block_message(action, info, role), 2)



def _repo_guard_start(args: argparse.Namespace, root: Path,
                      config: dict | None = None) -> dict | None:
    """start --pane 门：目标 pane cwd known 且契约仓不同 → rc=2。"""
    pane = str(getattr(args, "pane", "") or "").strip()
    if not pane:
        return None
    info = _pane_info(pane)
    return _repo_guard_decision(
        root, args, action="start", target=pane, target_cwd=info["cwd"],
        target_workspace=info["workspace"], role=str(args.role),
        target_reason=info["reason"], config=config)



def _repo_guard_prompt(args: argparse.Namespace, root: Path) -> dict | None:
    """prompt --agent 门：目标 agent cwd known 且跨仓 → rc=2。"""
    info = _agent_target_info(args.agent)
    return _repo_guard_decision(
        root, args, action="prompt", target=args.agent, target_cwd=info["cwd"],
        target_workspace=info["workspace"], target_reason=info["reason"])



def _repo_guard_notify(args: argparse.Namespace, root: Path, target: str,
                       target_entry: dict | None, kind: str) -> dict | None:
    """notify 门：仅 task 类拦截；broadcast 跨项目通报放行但保留审计字段。"""
    entry = target_entry if isinstance(target_entry, dict) else {}
    cwd = str(entry.get("cwd") or entry.get("foreground_cwd") or "").strip()
    workspace = str(entry.get("workspace_id") or "").strip()
    if kind != "task":
        info = _repo_guard_target(root, cwd, workspace)
        info.update({"action": "notify", "target": target, "role": "",
                     "reason": "",
                     "mode": _repo_guard_config(root)["mode"]})
        args._repo_guard = info
        return None
    reason = "" if cwd else "目标不在本机 herdr agent list 或缺 cwd"
    return _repo_guard_decision(
        root, args, action="notify", target=target, target_cwd=cwd,
        target_workspace=workspace, target_reason=reason)



def _repo_guard_log_fields(args: argparse.Namespace) -> dict:
    """prompt/notify 台账字段（方案 4）。"""
    info = getattr(args, "_repo_guard", None)
    if not isinstance(info, dict):
        return {}
    fields = {
        "senderRepo": info.get("fromRepo"),
        "targetRepo": info.get("toRepo") or None,
        "targetCwd": info.get("targetCwd") or None,
        "targetWorkspace": info.get("targetWorkspace") or None,
        "repoGuard": info.get("status"),
    }
    if isinstance(info.get("repoGuardOverride"), dict):
        fields["repoGuardOverride"] = info["repoGuardOverride"]
    return fields



def _repo_guard_start_fields(args: argparse.Namespace) -> dict:
    """start 台账字段（方案 4：workspace/repoRoot/repoCommon/repoMatch）。"""
    info = getattr(args, "_repo_guard", None)
    if not isinstance(info, dict):
        return {}
    return {
        "workspace": info.get("targetWorkspace") or None,
        "repoRoot": info.get("toRoot") or None,
        "repoCommon": info.get("toRepo") or None,
        "repoMatch": info.get("repoMatch"),
        "repoGuard": info.get("status"),
    }



def _dispatch_dedupe_config(root: Path) -> dict:
    try:
        config = load_config(root)
    except (DispatchError, OSError):
        return {}
    value = config.get("dispatchDedupe")
    return value if isinstance(value, dict) else {}



def _dispatch_stop_notice(root: Path, owner: str, task: str | None,
                          new_target: str, old_id: str) -> None:
    """改派后向旧 owner 发 `[stop]`（幂等键由台账 superseded 承担）。"""
    if not owner:
        return
    text = (f"[stop] 派单 {old_id} 已改派给 {new_target}"
            f"（task={task or '—'}）。请停止该任务范围内的工作，保留现有证据。")
    result = "ok"
    try:
        run_herdr(["herdr", "agent", "prompt", owner, text])
    except DispatchError as exc:
        result = "failed"
        print(f"warning: [stop] 通知旧 owner {owner} 失败：{exc}", file=sys.stderr)
    append_log(root, {
        "ts": utc_now(), "action": "dispatch-stop", "agent": owner,
        "sender": sender_agent_name(), "task": task, "result": result,
        "reason": f"superseded by {new_target}（dispatch {old_id}）",
    })



def _precheck_dispatch(args: argparse.Namespace, root: Path, target: str,  # noqa: PLR0913
                       message: str, task: str | None,
                       *, default_broadcast: bool = False,
                       receipt_required: bool = False):
    """T235：发送前统一查重并预留 intent；block 直接拒发。

    身份/精确/owner/资源冲突默认 block；近似重复只 warn；显式 broadcast 按类型
    放行。`--force --reason` 仅人工兜底；`--allow-multi-target --reason` 放行
    跨目标重复并留痕。
    """
    kind = _resolve_dispatch_kind(args, task, default_broadcast)
    key = getattr(args, "dedupe_key", None) or task
    if kind == "unclassified" and bool(
            _dispatch_dedupe_config(root).get("requireDedupeKey", True)):
        raise DispatchError(
            "派单已拦（unclassified）：执行派单必须带 `--task` 或 "
            "`--dedupe-key`；广播用 `--kind broadcast`；确需无 key 执行派单用 "
            "`--force --reason <理由>`。", 2)
    if (default_broadcast and receipt_required and not key
            and kind != "task"):
        raise DispatchError(
            "notify 已拦：`--require-receipt` 意味着存在执行 owner，"
            "必须带 `--task` 或 `--dedupe-key`；纯通报去掉回执要求或用 "
            "`--kind broadcast`。", 2)
    source = str(getattr(args, "_source_message", "") or message)
    replay = bool(getattr(args, "replay", False))
    force = bool(getattr(args, "force", False)) or replay
    reason = str(getattr(args, "reason", "") or "")
    if replay and not reason:
        reason = f"replay {getattr(args, 'task', None) or ''}".strip()
    repo_info = getattr(args, "_repo_guard", None)
    repo_info = repo_info if isinstance(repo_info, dict) else {}
    source_identity = crew_gitops.repo_identity(root)
    try:
        decision = dispatch_dedupe.precheck_and_reserve(
            crew_dir(root),
            project=project_identity(root),
            sender=sender_agent_name(),
            target=target,
            kind=kind,
            task=task,
            dedupe_key=key,
            message=source,
            message_digest=message_digest(message),
            config=_dispatch_dedupe_config(root),
            root=root,
            files=getattr(args, "files", None) or [],
            allow_multi_target=bool(getattr(args, "allow_multi_target", False)),
            reason=reason,
            supersedes=str(getattr(args, "supersedes", "") or ""),
            force=force,
            # T236：台账补仓信息（判重键不变，仅审计字段）
            source_repo=(source_identity["common"] or str(root)),
            target_repo=str(repo_info.get("toRepo") or ""),
            target_cwd=str(repo_info.get("targetCwd") or ""),
            target_workspace=str(repo_info.get("targetWorkspace") or ""),
        )
    except (CrewPathsError, OSError) as exc:
        # 台账不可读：fail-open 放行，但显式告警（plan 4：回退不硬拦）。
        print(f"warning: 派单台账不可用，已放行（{exc}）", file=sys.stderr)
        return None
    if decision.action == "block":
        raise DispatchError(decision.message, 2)
    for warning in decision.warnings:
        print(f"warning: 派单查重 {warning}", file=sys.stderr)
        append_log(root, {
            "ts": utc_now(), "action": "dispatch-dup-warn", "agent": target,
            "sender": sender_agent_name(), "task": task,
            "message_digest": message_digest(message),
            "result": "warn", "reason": warning,
        })
    if decision.superseded_owner:
        _dispatch_stop_notice(root, decision.superseded_owner,
                              decision.superseded_task, target,
                              str(getattr(args, "supersedes", "")))
    return decision



def _log_dispatch_skip(root: Path, target: str, task: str | None,  # noqa: PLR0913
                       message: str, decision, info: dict | None = None) -> None:
    """T235：同 target 同源正文幂等跳过，留审计行（不投递）。"""
    append_log(root, {
        "ts": utc_now(), "action": "prompt", "agent": target,
        "role": (info or {}).get("role"),
        "runtime": (info or {}).get("runtime"),
        "delivery": "none", "focus": "dispatch-idempotent-skip",
        "sender": sender_agent_name(), "task": task,
        "message_digest": message_digest(message),
        "result": "dispatch-skip",
        "reason": decision.message or "同一源正文已投递给该目标",
    })
    print(f"dispatch: 跳过投递：{decision.message}", file=sys.stderr)
