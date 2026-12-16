"""notify 入口与唤醒引擎投递通道。"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from ..core import notify as crew_wake_dispatch
from ..core import prompt_adapters as crew_prompt_adapters
from ..core import prompt_box as crew_prompt_box
from ..core.paths import crew_dir
from . import dedupe as dispatch_dedupe
from .base import _NOTIFY_HARD_STATUSES, DispatchError, append_log, print_json, utc_now
from .guards import (
    _log_dispatch_skip,
    _precheck_dispatch,
    _repo_guard_log_fields,
    _repo_guard_notify,
    _resolve_dispatch_kind,
)
from .herdr import (
    cmd_notify_ack,
    herdr_agents,
    herdr_notify,
    notification_id_for,
    pane_focus_state,
    pending_approval_for,
    project_identity,
    resolve_agent_entry,
    resolve_notify_target,
    resolve_peer_inbox,
    run_herdr,
    sender_agent_name,
    write_peer_notification,
)
from .prompt import _audit_prompt_box, _message_with_receipt, _verdict_untrusted


def cmd_notify(args: argparse.Namespace, root: Path) -> int:
    """跨项目通知：先落收件方 inbox，再 herdr agent prompt；不查/不写注册表，
    不 start/close/碰 pane/tab。T221：done/working/blocked/审批中硬门不注入；
    其余以输入区 verdict 为主（empty 注入，content/unknown 默认 inbox，
    `--force-inject` 显式放行并留痕）；收件方 inbox 解析失败时显式告知。"""
    if args.ack:
        if (args.message or getattr(args, "message_file", None)
                or args.agent or args.workspace or args.role
                or getattr(args, "force_inject", False)):
            raise DispatchError("--ack 只能单独使用（不发送、不解析目标）", 1)
        return cmd_notify_ack(args.ack, root)
    # 2.2.32/T76/B3：notify 同批收窄——--message 只接受文件路径（--ack 除外），
    # 不保留内联通道（否则 BUG-010 残留一条口子，与 Captain「不再手拼参数」矛盾）。
    message, receipt_required = _message_with_receipt(args)
    target, resolution, target_entry, agents, list_error = _notify_resolve_target(args)
    task = getattr(args, "task", None)
    # T236：notify 只拦执行派单（task/dedupe-key）；broadcast 跨项目通报放行。
    notify_kind = _resolve_dispatch_kind(args, task, default_broadcast=True)
    _repo_guard_notify(args, root, target, target_entry, notify_kind)
    decision = _precheck_dispatch(
        args, root, target, message, task, default_broadcast=True,
        receipt_required=receipt_required)
    if decision is not None and decision.action == "skip":
        _log_dispatch_skip(root, target, task, message, decision)
        return 0
    dispatch_id = decision.dispatch_id if decision is not None else None
    try:
        inbox_status, inbox_path, inbox_reason = _notify_write_inbox(
            root, target, target_entry, message, receipt_required, list_error)
        trace: dict = {}
        channel, prompt_skipped, focus_reason, notified, skip_reason = _notify_deliver(
            target, target_entry, agents, message, list_error, root=root,
            force_inject=bool(getattr(args, "force_inject", False)),
            receipt_required=receipt_required, trace=trace)
        rc = _notify_finish(
            args, root, target, resolution, channel, prompt_skipped, focus_reason,
            notified, receipt_required, inbox_status, inbox_path, inbox_reason,
            skip_reason, trace=trace)
    except DispatchError:
        if dispatch_id:
            dispatch_dedupe.mark(crew_dir(root), dispatch_id, "failed")
        raise
    if dispatch_id:
        dispatch_dedupe.mark(crew_dir(root), dispatch_id, "delivered")
    return rc



def _notify_resolve_target(args: argparse.Namespace):
    if args.agent:
        if args.workspace or args.role:
            raise DispatchError("--agent 与 --workspace/--role 不能同时使用", 1)
        target, resolution = args.agent, "literal"
        try:
            agents = herdr_agents()
        except DispatchError as exc:
            agents = []
            target_entry = None
            list_error = f"herdr agent list 不可用：{exc}"
        else:
            target_entry = resolve_agent_entry(agents, target)
            list_error = ""
    else:
        if not args.role:
            raise DispatchError("--workspace/--role 解析模式必须提供 --role", 1)
        agents = herdr_agents()
        target = resolve_notify_target(agents, args.workspace, args.role)
        resolution = "resolved"
        target_entry = resolve_agent_entry(agents, target)
        list_error = ""
    return target, resolution, target_entry, agents, list_error



def _notify_write_inbox(root: Path, target: str, target_entry: dict | None,  # noqa: PLR0913
                        message: str, receipt_required: bool,
                        list_error: str) -> tuple[str, Path | None, str]:
    # 文件真源先落盘（R1/P3）；解析失败不阻断 prompt，但必须在输出与日志显式说明。
    inbox, inbox_reason = resolve_peer_inbox(target_entry)
    if inbox is None and list_error:
        inbox_reason = list_error
    inbox_status, inbox_path = "skipped", None
    if inbox is not None:
        source_project = project_identity(root)
        from_agent = sender_agent_name()
        payload_file = {
            "kind": "notification",
            "notification_id": notification_id_for(
                f"{source_project}:{from_agent}", target, message, receipt_required),
            "from": f"{source_project}:{from_agent}",
            "from_project": source_project,
            "from_agent": from_agent,
            "from_root": str(root),
            "target": target,
            "target_project": str(target_entry.get("cwd")
                                  or target_entry.get("foreground_cwd") or ""),
            "target_inbox": str(inbox),
            "ts": utc_now(),
            "message": message,
            "receipt_required": receipt_required,
            "status": "pending",
        }
        try:
            inbox_status, inbox_path = write_peer_notification(inbox, payload_file)
        except OSError as exc:
            inbox_status, inbox_path = "skipped", None
            inbox_reason = f"收件方 inbox 写入失败：{exc}"
    return inbox_status, inbox_path, inbox_reason



def _notify_defer(target: str, prompt_skipped: str, skip_reason: str,
                  message: str, trace: dict):
    """硬门/不可注入：只落收件方 inbox + Herdr 通知（上方已落盘）。"""
    trace["decision"] = "inbox"
    notified = herdr_notify(
        "跨项目通知（未注入）",
        f"{target}：{skip_reason}。\n{message}",
    )
    return "inbox_fallback", prompt_skipped, notified



def _notify_engine_skip(target: str, decision, action: str, status: str,  # noqa: PLR0913
                        approvals: list[dict],
                        verdict: dict | None) -> tuple[str, str]:
    """引擎不注入时的 skip_reason 与 prompt_skipped 归因（保持旧文案口径）。"""
    if approvals:
        first = approvals[0]
        return (f"目标 {target} 未闭合审批（callId "
                f"{first.get('call_id') or '?'}，"
                f"tool={first.get('tool') or '?'}）（硬门）：不注入；"
                "已跳过注入，请查收件方 inbox", "approval")
    if status in _NOTIFY_HARD_STATUSES:
        return (f"目标状态 {status}（硬门）：只落收件方 inbox，不注入",
                status)
    if action == "escalate":
        return ("目标持续不可注入，已升级（inbox + ack 通知）", "escalate")
    state = str((verdict or {}).get("verdict") or "")
    reason = str((verdict or {}).get("reason") or "")
    if state == "content":
        return (f"输入区有可信草稿（{reason or 'content'}），保护草稿暂不注入",
                "content")
    if state in ("unknown", "degraded"):
        return (f"输入区不可信（{reason or state}），复核未通过，短退避后重试",
                state)
    code = decision.reason_code if decision is not None else "wait"
    return (f"本轮暂不注入（{code}），已留待下一轮/人工处理", "wait")



def _notify_settle(crew_wake_dispatch, result: dict, outcome: str,
                   root: Path, target: str) -> None:
    """settle 失败不阻断主流程，记引擎错误审计。"""
    try:
        crew_wake_dispatch.settle(result, outcome, time.time())
    except Exception as exc:  # noqa: BLE001
        crew_wake_dispatch.audit_error(
            crew_dir(root), result.get("event_id") or f"notify:{target}",
            exc, time.time())



def _notify_engine_audit(root: Path, target: str, verdict, action: str,  # noqa: PLR0913
                         focused, trace: dict, force_inject: bool) -> None:
    """notify 引擎注入审计（自 _notify_deliver_engine 拆出）。"""
    _audit_prompt_box(
        root, target,
        verdict or {"verdict": "unknown", "reason": "force-inject"},
        "inject" if action in ("inject", "force-inject") else "skip",
        extra={"focus": focused, "pane": trace.get("pane"),
               "force_inject": 1 if force_inject else 0,
               "decision": trace["decision"]})



def _notify_engine_recheck(target: str, crew: Path, adapter, verdict,  # noqa: PLR0913
                           *, injectable: bool, focused, trace: dict):
    """P0：recheck-clear 时清空一次并回填 clear_ok；硬门/检测器故障不碰。"""
    if not (injectable and focused is True
            and crew_prompt_adapters.clearable(verdict or {})):
        return verdict
    cleared, _meta = adapter.clear_input(target)
    verdict = {**(verdict or {}), "rechecked": True,
               "clear_ok": bool(cleared)}
    trace["verdict"] = verdict
    trace["clear_ok"] = bool(cleared)
    if not cleared:
        crew_prompt_adapters.record_inject_failure(
            crew, target, runtime=adapter.runtime, reason="clear-failed")
    return verdict



def _notify_engine_deliver(target: str, message: str, *, crew: Path, adapter,  # noqa: PLR0913
                           verdict, result: dict, trace: dict, root: Path,
                           focus_reason):
    """执行引擎已判定的注入；失败 fail-loud 并落 inbox。"""
    text = (crew_prompt_box.prefixed(message)
            if (verdict is not None or trace["forced"]) else message)
    try:
        run_herdr(["herdr", "agent", "prompt", target, text])
        trace["injected"] = True
    except Exception as exc:  # noqa: BLE001 - 不静默丢通知
        crew_prompt_adapters.record_inject_failure(
            crew, target, runtime=adapter.runtime, reason="inject-failed")
        _notify_settle(crew_wake_dispatch, result, "unknown", root, target)
        skip_reason = f"注入失败（{type(exc).__name__}）：只落收件方 inbox"
        channel, skipped, notified = _notify_defer(
            target, "inject-error", skip_reason, message, trace)
        return channel, skipped, focus_reason, notified, skip_reason
    crew_prompt_adapters.record_inject_success(crew, target)
    _notify_settle(crew_wake_dispatch, result, "delivered", root, target)
    return "herdr", None, focus_reason, False, ""



def _notify_deliver_engine(target: str, target_entry: dict | None,  # noqa: PLR0913
                           agents: list, message: str, *, root: Path,
                           receipt_required: bool, force_inject: bool,
                           focused, focus_reason, present: bool,
                           approvals: list[dict], trace: dict):
    """T233 M2：dispatch notify 的注入判定全部交给统一引擎。"""
    crew = crew_dir(root)
    status = str((target_entry or {}).get("agent_status")
                 or "").strip().lower()
    approval_open = bool(approvals)
    notification_id = notification_id_for(
        f"{project_identity(root)}:{sender_agent_name()}", target, message,
        receipt_required)
    verdict = None
    adapter = crew_prompt_adapters.adapter_for(
        target, crew_dir=crew,
        runtime=str((target_entry or {}).get("runtime") or ""))
    injectable = crew_prompt_box.focused_empty_enabled(root)
    sample = ((focused is True or (focused is None and present))
              and not force_inject)
    if (sample and not approval_open and status not in _NOTIFY_HARD_STATUSES
            and injectable):
        verdict = adapter.get_verdict(target)
        trace["verdict"] = verdict
    elif (focused in (True, None) and not injectable
          and not force_inject and not approval_open
          and status not in _NOTIFY_HARD_STATUSES):
        # P1-1：focusedEmptyInject=false 时聚焦/不可判定保守落 inbox。
        verdict = {"verdict": "unknown",
                   "reason": "focused_not_injectable（聚焦未开启空输入注入）"}
        trace["verdict"] = verdict

    def run(value, *, rechecked: bool = False):
        return crew_wake_dispatch.process(
            crew, target=target, notification_id=notification_id,
            status=status, approval_open=approval_open, verdict=value,
            focused=focused, force_inject=force_inject, now=time.time(),
            rechecked=rechecked)

    result = run(verdict)
    if result["action"] == "recheck-clear":
        # P0：适配器清空一次；成功则直接注入，失败按复核失败落 inbox。
        verdict = _notify_engine_recheck(
            target, crew, adapter, verdict, injectable=injectable,
            focused=focused, trace=trace)
        result = run(verdict, rechecked=True)
    action = result["action"]
    decision = result.get("decision")
    trace["decision"] = ("force" if action == "force-inject"
                         else "inject" if action == "inject" else "inbox")
    trace["forced"] = action == "force-inject"
    if decision is not None and (verdict is not None or trace["forced"]):
        _notify_engine_audit(root, target, verdict, action, focused, trace,
                             force_inject)
    if action == "escalate":
        crew_prompt_adapters.record_inject_failure(
            crew, target, runtime=adapter.runtime,
            reason="engine-escalate", force_escalate=True)
    if action in ("inject", "force-inject"):
        return _notify_engine_deliver(
            target, message, crew=crew, adapter=adapter, verdict=verdict,
            result=result, trace=trace, root=root, focus_reason=focus_reason)
    if decision is None and result.get("reason_code") == "already-delivered":
        return ("dedup", "dedup", focus_reason, False,
                "同一通知已投递（幂等跳过注入）")
    _notify_settle(crew_wake_dispatch, result, "not_delivered", root, target)
    skip_reason, code = _notify_engine_skip(
        target, decision, action, status, approvals, verdict)
    channel, prompt_skipped, notified = _notify_defer(
        target, code, skip_reason, message, trace)
    return channel, prompt_skipped, focus_reason, notified, skip_reason



def _notify_prompt_box_inject(target: str, message: str, *, focused,  # noqa: PLR0913
                              force_inject: bool, root: Path | None,
                              trace: dict):
    """聚焦/聚焦未知时的输入区判定；可注入则注入并返回 (True, "")。"""
    if root is None or not crew_prompt_box.focused_empty_enabled(root):
        trace["decision"] = "inbox"
        return False, ""
    crew = crew_dir(root)
    adapter = crew_prompt_adapters.adapter_for(target, crew_dir=crew)
    verdict = adapter.get_verdict(target)
    trace["verdict"] = verdict
    empty = verdict.get("verdict") == "empty"
    if (not empty and _verdict_untrusted(verdict)
            and crew_prompt_adapters.clearable(verdict)):
        # P0：结构不确定判定清空一次，成功后直接注入。
        cleared, _meta = adapter.clear_input(target)
        verdict = {**verdict, "rechecked": True, "clear_ok": bool(cleared)}
        trace["verdict"] = verdict
        trace["clear_ok"] = bool(cleared)
        empty = bool(cleared)
        if not cleared:
            crew_prompt_adapters.record_inject_failure(
                crew, target, runtime=adapter.runtime,
                reason="clear-failed")
    use_force = force_inject and not empty
    trace["decision"] = "inject" if empty else ("force" if use_force else "inbox")
    _audit_prompt_box(
        root, target, verdict,
        "inject" if (empty or use_force) else "skip",
        extra={"focus": focused, "pane": trace.get("pane"),
               "force_inject": 1 if use_force else 0,
               "decision": trace["decision"]})
    if empty or use_force:
        trace["forced"] = bool(use_force)
        try:
            run_herdr(["herdr", "agent", "prompt", target,
                       crew_prompt_box.prefixed(message)])
        except Exception:
            crew_prompt_adapters.record_inject_failure(
                crew, target, runtime=adapter.runtime,
                reason="inject-failed")
            raise
        crew_prompt_adapters.record_inject_success(crew, target)
        return True, ""
    return False, f"输入区不可注入（{verdict.get('reason')}）"



def _notify_deliver(target: str, target_entry: dict | None, agents: list,  # noqa: PLR0913
                    message: str, list_error: str, *, root: Path | None = None,
                    force_inject: bool = False, receipt_required: bool = False,
                    trace: dict | None = None):
    """T221：硬门只落 inbox；其余以输入区 verdict 为主，focused 仅审计。"""
    if trace is None:
        trace = {}
    focused, focus_reason, present = pane_focus_state(
        target, None if list_error else agents)
    trace["focus"] = focused
    trace["pane"] = str((target_entry or {}).get("pane_id") or "") or None
    target_status = str((target_entry or {}).get("agent_status") or "").strip().lower()
    approvals: list[dict] = []
    if (target_entry is not None and target_status not in _NOTIFY_HARD_STATUSES
            and target_status != "done"):
        approvals = pending_approval_for(target, entry=target_entry)
    # T233 M3b：dispatch-notify 引擎恒为唯一决策路径；异常只审计+告警，
    # 不注入、不回退旧路径。
    if target_status != "done":
        try:
            return _notify_deliver_engine(
                target, target_entry, agents, message, root=root,
                receipt_required=receipt_required, force_inject=force_inject,
                focused=focused, focus_reason=focus_reason, present=present,
                approvals=approvals, trace=trace)
        except Exception as exc:  # noqa: BLE001 - 审计+告警，不静默丢通知
            if trace.get("injected"):
                return ("herdr", None, focus_reason, False, "")
            now = time.time()
            try:
                notif_id = notification_id_for(
                    f"{project_identity(root)}:{sender_agent_name()}", target,
                    message, receipt_required)
                crew_wake_dispatch.audit_error(
                    crew_dir(root), f"notify:{notif_id}", exc, now)
                herdr_notify(
                    "dispatch-notify 引擎异常",
                    f"{target} 引擎异常（{type(exc).__name__}），本轮未注入")
            except Exception:  # noqa: BLE001, S110
                pass
            trace["decision"] = "engine-error"
            append_log(root, {
                "ts": utc_now(), "action": "notify-engine-error",
                "target": target, "error": type(exc).__name__,
                "result": "degraded"})
            return ("inbox", None, "引擎异常，本轮未注入", False, "")
    trace["decision"] = "inbox"
    trace["forced"] = False
    return ("inbox", "done", "目标已完成回合（agent_status=done）",
            False, "目标已完成回合：只落收件方 inbox，不注入")



def _notify_trace_fields(trace: dict) -> dict:
    """T221 审计字段：focused 原值、决策、pane、verdict/reason、forced。"""
    fields: dict = {"focus": trace.get("focus")}
    if trace.get("pane"):
        fields["pane"] = trace["pane"]
    if trace.get("decision"):
        fields["decision"] = trace["decision"]
    verdict = trace.get("verdict") or {}
    if verdict:
        fields["prompt_box"] = {"verdict": verdict.get("verdict"),
                                "reason": verdict.get("reason"),
                                "samples": verdict.get("samples")}
    if trace.get("forced"):
        fields["forced"] = True
    return fields



def _notify_finish(args: argparse.Namespace, root: Path, target: str,  # noqa: C901, PLR0912, PLR0913
                   resolution: str, channel: str, prompt_skipped: str | None,
                   focus_reason: str | None, notified: bool,
                   receipt_required: bool, inbox_status: str,
                   inbox_path: Path | None, inbox_reason: str,
                   skip_reason: str, trace: dict | None = None) -> int:
    result = "ok"
    if prompt_skipped and inbox_status not in ("written", "dedup"):
        result = "degraded"
    trace = trace or {}
    forced = bool(trace.get("forced"))
    row = {
        "ts": utc_now(),
        "action": "notify",
        "agent": target,
        "target": target,
        "delivery": channel,
        "target_resolution": resolution,
        "prompt_skipped": prompt_skipped,
        "focus_reason": focus_reason or None,
        "notified": notified,
        "receipt_required": receipt_required,
        "inbox_status": inbox_status,
        "inbox_path": str(inbox_path) if inbox_path else None,
        "inbox_reason": inbox_reason or None,
        "result": result,
    }
    row.update(_notify_trace_fields(trace))
    # T236：notify 台账补 senderRepo/targetRepo/targetCwd/targetWorkspace/repoGuard
    row.update(_repo_guard_log_fields(args))
    if args.role:
        row["role"] = args.role
    if skip_reason:
        row["skip_reason"] = skip_reason
    append_log(root, row)
    payload = {
        "agent": target,
        "target": target,
        "delivery": channel,
        "target_resolution": resolution,
        "prompt_skipped": prompt_skipped,
        "notified": notified,
        "receipt_required": receipt_required,
        "inbox": {
            "status": inbox_status,
            "path": str(inbox_path) if inbox_path else None,
            "reason": inbox_reason or None,
        },
        "result": result,
    }
    if args.role:
        payload["role"] = args.role
    if forced:
        payload["forced"] = True
    if skip_reason:
        payload["skip_reason"] = skip_reason
    if args.workspace:
        payload["workspace"] = args.workspace
    if args.json:
        print_json(payload)
    elif prompt_skipped:
        print(f"{skip_reason}：已跳过注入")
        if inbox_status in ("written", "dedup"):
            label = "已落" if inbox_status == "written" else "已存在（去重）"
            print(f"通知{label}收件方 inbox：{inbox_path}")
        else:
            print(f"未落收件方 inbox：{inbox_reason or '原因未知'}")
        print(f"Herdr 通知：{'已发送' if notified else '未发送（HERDR_ENV 未启用或失败）'}")
    else:
        print(f"已通知：{target}")
        if inbox_status in ("written", "dedup"):
            label = "已落" if inbox_status == "written" else "已存在（去重）"
            print(f"通知{label}收件方 inbox：{inbox_path}")
        else:
            print(f"未落收件方 inbox：{inbox_reason or '原因未知'}"
                  "（已降级为 pane prompt）")
    if result != "ok":
        print("通知未送达：请人工转达或检查收件方项目", file=sys.stderr)
    return 0 if result == "ok" else 2
