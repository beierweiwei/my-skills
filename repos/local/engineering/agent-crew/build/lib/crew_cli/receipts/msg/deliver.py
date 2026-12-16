"""crew_cli.receipts.deliver（T271 迁自 scripts/crew-msg.py）。"""

from __future__ import annotations

import json
import subprocess
import time
import urllib.error
import urllib.parse
from pathlib import Path

from ...core import prompt_adapters as crew_prompt_adapters
from ...core import prompt_box as crew_prompt_box
from ...core.paths import peer_inbox
from .common import (
    INJECT_HARD_STATUSES,
    QODER_APPROVAL_WARNING,
    RECEIPT_MAX_BYTES,
    VIA_MODES,
    CrewMsgError,
    RegistryError,
    inbox_dir,
)
from .notify import (
    UNROUTED_CODES,
    UNROUTED_NOT_AGENT_NAME,
    UNROUTED_NOT_IN_LIST,
    _herdr_target_name,
    _notify_result,
    _notify_throttled,
    format_message,
    herdr_prompt,
    http_post_json,
    pane_focus_state,
    pending_approval_block,
)
from .store import (
    _is_helm_target,
    _project_root_from_crew,
    atomic_write_json,
    load_registry,
    receipt_size_bytes,
    validate_receipt,
)


def _resolve_peer_inbox(to: str | None,
                        timeout: float = 10.0) -> tuple[Path | None, str,
                                                        list[str], str]:
    """目标 agent → 收件方 `<git-common-dir>/crew/inbox`（T28）。

    返回 (inbox_dir, reason, agent_names, code)；解析失败时 inbox_dir=None，
    reason 显式告知未落盘；code 为结构化原因码（4b②：unrouted 判定优先用
    code，reason 子串匹配降级兜底）；agent_names 是本机 herdr agent 名单
    （解析中断时为空表），供 unrouted 时提示可用目标。
    """
    name = _herdr_target_name(to)
    if not name:
        return (None, "目标不是 herdr agent 名，无法定位收件方项目", [],
                UNROUTED_NOT_AGENT_NAME)
    try:
        proc = subprocess.run(
            ["herdr", "agent", "list"],  # noqa: S607
            text=True, capture_output=True, check=False, timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"herdr agent list 调用失败：{exc}", [], "list_failed"
    if proc.returncode != 0:
        return None, f"herdr agent list 退出码 {proc.returncode}", [], "list_failed"
    try:
        data = json.loads(proc.stdout)
    except ValueError as exc:
        return None, f"herdr agent list 输出非 JSON：{exc}", [], "list_failed"
    result = data.get("result") if isinstance(data, dict) else None
    agents = result.get("agents") if isinstance(result, dict) else None
    if not isinstance(agents, list):
        agents = []
    names = [str(agent.get("name")) for agent in agents
             if isinstance(agent, dict) and agent.get("name")]
    entry = next((agent for agent in agents
                  if isinstance(agent, dict) and agent.get("name") == name), None)
    if entry is None:
        return (None, f"目标 {name} 不在本机 herdr agent list", names,
                UNROUTED_NOT_IN_LIST)
    cwd = str(entry.get("cwd") or entry.get("foreground_cwd") or "").strip()
    if not cwd or not Path(cwd).is_dir():
        return None, f"目标 {name} 缺可用 cwd", names, "no_cwd"
    inbox, code, detail = peer_inbox(cwd, timeout=timeout)
    if inbox is None:
        if code == "git_failed":
            return None, f"git 调用失败：{detail}", names, "git_failed"
        return None, f"目标 {name} 不是 git 仓库（cwd={cwd}）", names, "not_git"
    return inbox, "", names, "ok"


def mirror_receipt_to_peer_inbox(
    receipt: dict,
    crew_dir: Path,
    *,
    to: str | None,
    timeout: float = 10.0,
) -> dict:
    """把回执副本原子写入收件方 inbox（跨项目）；失败只报不抛，不阻断推送。

    FB-053：skipped 时携带本机 agent 名单（agent_names），供 deliver_receipt
    判定 unrouted 并提示可用目标。
    """
    inbox, reason, agent_names, code = _resolve_peer_inbox(to, timeout=timeout)
    if inbox is None:
        return {"status": "skipped", "path": None, "reason": reason,
                "agent_names": agent_names, "unrouted_code": code}
    try:
        if inbox.resolve() == inbox_dir(crew_dir).resolve():
            return {"status": "same", "path": str(inbox), "reason": None}
    except OSError:
        pass
    path = inbox / f"{receipt['receipt_id']}.json"
    if path.exists():
        return {"status": "dedup", "path": str(path), "reason": None}
    try:
        atomic_write_json(path, receipt)
    except OSError as exc:
        return {"status": "skipped", "path": None,
                "reason": f"收件方 inbox 写入失败：{exc}"}
    return {"status": "written", "path": str(path), "reason": None}


def _delegate_qoder(  # noqa: PLR0913
    receipt: dict,
    to: str | None,
    *,
    note: str,
    ok: bool = True,
    warning: str = "",
    error: str | None = None,
) -> dict:
    result = {
        "target": to,
        "runtime": "qoder",
        "delivery": "delegate",
        "ok": ok,
        "message": format_message(receipt),
        "note": note,
    }
    if warning:
        result["warning"] = warning
    if error:
        result["error"] = error
    return result


def _inbox_fallback_result(  # noqa: PLR0913
    receipt: dict,
    crew_dir: Path,
    target: str,
    *,
    focused: bool | None,
    reason: str,
    peer_inbox: dict | None = None,
    notify_reason: str | None = None,
) -> dict:
    """跳过注入：回执落 inbox；默认静默，仅异常情形通知并合并（T225）。

    notify_reason 由硬门/异常路径显式传入（审批拦截、判定异常）；此外 inbox
    副本写入失败也通知。预期的忙/聚焦/草稿兜底不传，只留 note 与审计。
    """
    path = inbox_dir(crew_dir) / f"{receipt['receipt_id']}.json"
    inbox_failed = bool(
        peer_inbox
        and peer_inbox.get("status") == "skipped"
        and "写入失败" in str(peer_inbox.get("reason") or ""))
    reason_key = notify_reason or (
        "inbox_write_failed" if inbox_failed else None)
    sent = False
    if reason_key:
        sent = _notify_throttled(
            crew_dir, target, reason_key,
            f"回执 {receipt['status']}: {receipt['receipt_id']}（未注入）",
            f"{reason}\n{receipt['summary']}\n{path}",
        )
    note = f"{reason}；已跳过 herdr 注入，回执已落 inbox"
    if sent:
        note += "（异常已推送 Herdr 通知）"
    elif reason_key:
        note += "（同类通知窗口内已发过，本条静默）"
    return {
        "target": target,
        "runtime": "qoder",
        "delivery": "inbox_fallback",
        "ok": True,
        "focused": focused,
        "notified": sent,
        "note": note,
    }


def _prompt_box_applies(crew_dir: Path) -> bool:
    """是否走「聚焦且输入区空才注入」：配置开关开（T132 起对所有目标生效）。"""
    return crew_prompt_box.focused_empty_enabled(
        _project_root_from_crew(crew_dir))


def _target_role(crew_dir: Path, name: str) -> str:
    """dispatch 注册表中的目标角色（未注册/不可读返回空串）。"""
    try:
        registry = json.loads((Path(crew_dir) / "dispatch-agents.json")
                              .read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    info = registry.get(name) if isinstance(registry, dict) else None
    return str((info or {}).get("role") or "") if isinstance(info, dict) else ""


def _engine_settle(module, result: dict, outcome: str,
                   crew_dir: Path) -> None:
    try:
        module.settle(result, outcome, time.time())
    except Exception as exc:  # noqa: BLE001
        module.audit_error(crew_dir, result.get("event_id") or "", exc,
                           time.time())


def _engine_inbox_reason(decision, action: str, status: str,  # noqa: PLR0913
                         approval_blocked: bool, approval_reason: str,
                         verdict: dict | None) -> tuple[str, str | None]:
    """引擎不注入时的 reason 与通知归因（保持旧文案口径）。"""
    if status in INJECT_HARD_STATUSES:
        return f"目标状态 {status}（硬门）：只写 inbox，不注入", None
    if approval_blocked:
        return (f"{approval_reason}；按安全矩阵跳过 herdr 注入"
                "（注入可能被审批对话框消费为批准）", "approval")
    if decision is None:
        return "同一回执投递中/退避中，跳过本次注入", None
    if action == "escalate":
        return "回执持续不可注入，已升级（inbox + ack 通知）", "escalate"
    state = str((verdict or {}).get("verdict") or "")
    reason = str((verdict or {}).get("reason") or state)
    if state in ("content", "unknown", "degraded"):
        return f"输入区不可注入（{reason}），按输入区守卫跳过注入", None
    return f"本轮暂不注入（{decision.reason_code}）", None


def _qoder_verdict(target: str, crew_dir: Path, focused: bool | None,  # noqa: PLR0913
                   status: str, approval_blocked: bool,
                   timeout: float) -> dict | None:
    """按 focus/approval/状态计算输入区 verdict（自 _deliver_qoder_engine 拆出）。"""
    injectable = _prompt_box_applies(crew_dir)
    if focused is None:
        # 聚焦状态不可判定：fail-safe 不注入（仅 inbox）。
        return {"verdict": "unknown",
                "reason": "focus_unknown（fail-safe：聚焦不可判定）"}
    if focused is True and not injectable:
        # P1-1：focusedEmptyInject=false 时聚焦目标保守落 inbox。
        return {"verdict": "unknown",
                "reason": "focused_not_injectable（聚焦未开启空输入注入）"}
    if (not approval_blocked and status not in INJECT_HARD_STATUSES
            and focused is True and injectable):
        try:
            adapter = crew_prompt_adapters.adapter_for(
                target, crew_dir=crew_dir)
            return adapter.get_verdict(target, timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - 判定异常按 unknown
            return {"verdict": "unknown",
                    "reason": f"verdict_error:{type(exc).__name__}"}
    return None


def _qoder_inject(receipt: dict, *, target: str, crew_dir: Path,  # noqa: PLR0913
                  verdict: dict | None, state: dict, timeout: float,
                  result: dict) -> dict:
    """执行 herdr 注入或回退 DELEGATE（自 _deliver_qoder_engine 拆出）。"""
    from ...guard import wake_crewmsg as crew_wake_crewmsg
    message = format_message(receipt)
    if verdict is not None:
        message = crew_prompt_box.prefixed(message)
    ok, error = herdr_prompt(target, message, timeout=timeout)
    if ok:
        state["injected"] = True
    _engine_settle(crew_wake_crewmsg, result,
                   "delivered" if ok else "unknown", crew_dir)
    if ok:
        return {
            "target": target,
            "runtime": "qoder",
            "delivery": "herdr",
            "ok": True,
            "note": "herdr agent prompt 直推（非交互、无跨会话审批）",
        }
    return _delegate_qoder(
        receipt,
        target,
        ok=False,
        note="herdr prompt 失败，已回退 DELEGATE；inbox 为真源，"
             "请调用方转发 message",
        warning=QODER_APPROVAL_WARNING,
        error=error,
    )


def _crewmsg_recheck(target: str, crew_dir: Path, adapter, verdict,
                     *, focused) -> dict:
    """P0：recheck-clear 时清空一次并回填 clear_ok；硬门不碰。"""
    if not (focused is True and _prompt_box_applies(crew_dir)
            and crew_prompt_adapters.clearable(verdict or {})):
        return verdict
    cleared, _meta = adapter.clear_input(target)
    verdict = {**(verdict or {}), "rechecked": True,
               "clear_ok": bool(cleared)}
    if not cleared:
        crew_prompt_adapters.record_inject_failure(
            crew_dir, target, runtime=adapter.runtime, reason="clear-failed")
    return verdict


def _crewmsg_inject(receipt: dict, *, target: str, crew_dir: Path, adapter,  # noqa: PLR0913
                    verdict, state: dict, timeout: float, result: dict) -> dict:
    """执行引擎已判定的注入，并按真实结果记 fail-loud/清零。"""
    injected = _qoder_inject(
        receipt, target=target, crew_dir=crew_dir, verdict=verdict,
        state=state, timeout=timeout, result=result)
    if injected.get("ok"):
        crew_prompt_adapters.record_inject_success(crew_dir, target)
    else:
        crew_prompt_adapters.record_inject_failure(
            crew_dir, target, runtime=adapter.runtime, reason="inject-failed")
    return injected


def _deliver_qoder_engine(  # noqa: PLR0913
    receipt: dict,
    *,
    target: str,
    crew_dir: Path,
    focused: bool | None,
    agent_status: str,
    peer_inbox: dict | None,
    timeout: float,
    state: dict,
) -> dict:
    """T233 M3b：crew-msg 注入判定整体交给引擎（唯一路径）。"""
    from ...guard import wake_crewmsg as crew_wake_crewmsg
    rid = str(receipt.get("receipt_id") or receipt.get("id") or "")
    status = str(agent_status or "").strip().lower()
    if status in INJECT_HARD_STATUSES:
        crew_prompt_box.audit(
            crew_dir, target,
            {"verdict": "unknown", "reason": f"hard_status_{status}"},
            "skip", {"entry": "crew-msg",
                     "role": _target_role(crew_dir, target),
                     "agent_status": status})
        approval_blocked, approval_reason = False, ""
    else:
        approval_blocked, approval_reason = pending_approval_block(
            target, timeout=timeout)
    verdict = _qoder_verdict(target, crew_dir, focused, status,
                             approval_blocked, timeout)
    adapter = crew_prompt_adapters.adapter_for(target, crew_dir=crew_dir)
    audit_extra = {"entry": "crew-msg", "role": _target_role(crew_dir, target)}

    def run(value, *, rechecked: bool = False):
        return crew_wake_crewmsg.process(
            crew_dir, target=target, receipt_id=rid, status=status,
            receipt_status=str(receipt.get("status") or "") or None,
            approval_open=approval_blocked, verdict=value, focused=focused,
            now=time.time(), rechecked=rechecked)

    result = run(verdict)
    if result["action"] == "recheck-clear":
        verdict = _crewmsg_recheck(
            target, crew_dir, adapter, verdict, focused=focused)
        result = run(verdict, rechecked=True)
    action = result["action"]
    decision = result.get("decision")
    if verdict is not None:
        crew_prompt_box.audit(
            crew_dir, target, verdict,
            "inject" if action in ("inject", "force-inject") else "skip",
            audit_extra)
    if action == "escalate":
        crew_prompt_adapters.record_inject_failure(
            crew_dir, target, runtime=adapter.runtime,
            reason="engine-escalate", force_escalate=True)
    if action in ("inject", "force-inject"):
        return _crewmsg_inject(
            receipt, target=target, crew_dir=crew_dir, adapter=adapter,
            verdict=verdict, state=state, timeout=timeout, result=result)
    if decision is None and result.get("reason_code") == "already-delivered":
        return {
            "target": target,
            "runtime": "qoder",
            "delivery": "herdr",
            "ok": True,
            "note": "同一回执已注入（幂等跳过）",
        }
    _engine_settle(crew_wake_crewmsg, result, "not_delivered", crew_dir)
    reason, notify_reason = _engine_inbox_reason(
        decision, action, status, approval_blocked, approval_reason, verdict)
    return _inbox_fallback_result(
        receipt, crew_dir, target, focused=focused, reason=reason,
        peer_inbox=peer_inbox, notify_reason=notify_reason)


def deliver_qoder(  # noqa: PLR0913
    receipt: dict,
    *,
    to: str | None,
    via: str,
    crew_dir: Path,
    timeout: float = 10.0,
    peer_inbox: dict | None = None,
) -> dict:
    if via == "sendmessage":
        return _delegate_qoder(
            receipt,
            to,
            note="--via sendmessage：由调用方 Agent 用 SendMessage 转发 message",
            warning=QODER_APPROVAL_WARNING,
        )
    target = _herdr_target_name(to)
    if not target:
        if via == "herdr":
            return _delegate_qoder(
                receipt,
                to,
                ok=False,
                note="已回退 DELEGATE；请调用方 Agent 用 SendMessage 转发 message",
                warning=QODER_APPROVAL_WARNING,
                error="无可用 herdr 名，无法执行 --via herdr",
            )
        return _delegate_qoder(
            receipt,
            to,
            note="无可用 herdr 名，回退 DELEGATE（兼容行为）",
            warning=QODER_APPROVAL_WARNING,
        )
    focused, focus_reason, present, agent_status = pane_focus_state(
        target, timeout=timeout)
    if not present:
        return _delegate_qoder(
            receipt,
            target,
            ok=False,
            note=(
                "目标不可达：未执行 herdr 注入；回执已落发送方 inbox（R1），"
                "请核对目标名/在线状态后重推，或用 SendMessage 转发 message"
            ),
            warning=QODER_APPROVAL_WARNING,
            error=f"目标不可达：{focus_reason}",
        )
    # T233 M3b：crew-msg 引擎恒为唯一决策路径；异常只审计+告警，
    # 不注入、不回退旧投递路径。
    engine_state: dict = {}
    try:
        return _deliver_qoder_engine(
            receipt, target=target, crew_dir=crew_dir, focused=focused,
            agent_status=agent_status, peer_inbox=peer_inbox,
            timeout=timeout, state=engine_state)
    except Exception as exc:  # noqa: BLE001 - 审计+告警，不回退
        if engine_state.get("injected"):
            return {
                "target": target,
                "runtime": "qoder",
                "delivery": "herdr",
                "ok": True,
                "note": "引擎已注入（异常发生前已送达，不回退）",
            }
        rid = str(receipt.get("receipt_id") or receipt.get("id") or "")
        try:
            from ...guard import wake_crewmsg as crew_wake_crewmsg
            crew_wake_crewmsg.audit_error(
                crew_dir, f"receipt:{rid}", exc, time.time())
            _notify_throttled(
                crew_dir, target, "engine_error",
                f"crew-msg 引擎异常：{rid}",
                f"{type(exc).__name__}: {exc}\n本轮未注入，不回退旧路径")
        except Exception:  # noqa: BLE001, S110
            pass
        return _inbox_fallback_result(
            receipt, crew_dir, target, focused=focused,
            reason=f"引擎异常（{type(exc).__name__}）：本轮未注入",
            peer_inbox=peer_inbox)


def _unrouted_reason(peer_inbox: dict) -> str | None:
    """FB-053：明确「目标不存在」时返回原因；环境问题返回 None（不误伤）。

    4b②：优先用结构化原因码（UNROUTED_CODES），reason 子串匹配降级兜底
    （兼容无 code 的旧调用方）。agent list 调用失败、缺 cwd 等环境原因无法
    断言名单，维持 notification 兜底。
    """
    if peer_inbox.get("status") != "skipped":
        return None
    if peer_inbox.get("unrouted_code") in UNROUTED_CODES:
        return str(peer_inbox.get("reason") or "")
    reason = str(peer_inbox.get("reason") or "")
    if "不在本机 herdr agent list" in reason or "不是 herdr agent 名" in reason:
        return reason
    return None


def _resolve_delivery_runtime(
    route: dict | None,
    to: str,
    peer_inbox: dict,
    target_runtime: str | None,
) -> str:
    # FB-039 + 2.2.32/T76/B1：auto + 同项目 herdr 目标默认直推，叫醒已结束回合的
    # 收件方。status=="same" 本身已逐步验证「to 是合法 herdr agent 名 → 在本机
    # agent list → 目标 crew inbox 与发送方同一目录」（_resolve_peer_inbox），
    # 故发送方 runtime 不再限制——claude 发送方同项目回执同样注入，消灭
    # 「送达不唤醒」notification 大分支（CASE 实测 173+/202 条）；聚焦/审批/
    # 不可达守卫由 deliver_qoder 承担（herdr agent prompt 是运行时无关通道）。
    auto_same_project = (
        route is None
        and peer_inbox.get("status") == "same"
    )
    if target_runtime in (None, "auto"):
        if route:
            return route["runtime"]
        if auto_same_project:
            return "inject"  # B1：同项目直连注入链（运行时无关）
        return "herdr"
    runtime = target_runtime
    if route is not None and route["runtime"] != runtime:
        raise RegistryError(
            f'目标 "{to}" 在注册表中的 runtime={route["runtime"]}，'
            f"与 --target-runtime={runtime} 冲突"
        )
    return runtime


def _deliver_herdr(
    receipt: dict,
    crew_dir: Path,
    to: str,
    peer_inbox: dict,
    target_runtime: str | None,
) -> dict:
    # FB-053：目标与已知 agent 名/registry 路由都不匹配 → 明确拒绝，
    # 不再静默「通知成功」（done/idle 之外的不可达才走这里）。
    unrouted = _unrouted_reason(peer_inbox)
    if unrouted:
        available = [str(name) for name in (peer_inbox.get("agent_names") or [])]
        hint = (
            f"可用目标: {', '.join(available[:8])}"
            + (" 等" if len(available) > 8 else "")
        ) if available else "本机 agent list 为空或不可用"
        return {
            "target": to,
            "runtime": "herdr",
            "delivery": "unrouted",
            "ok": False,
            "unrouted_code": peer_inbox.get("unrouted_code") or "unmatched",
            "error": f"目标 {to} 无法路由（{unrouted}）；{hint}",
        }
    if target_runtime == "herdr":
        note = "Herdr 目标（显式 --target-runtime herdr）：只写文件 + 通知"
    elif peer_inbox.get("status") in ("written", "dedup"):
        note = "跨项目目标：未注入，只写文件 + Herdr 通知"
    else:
        note = (
            f"未注入（{peer_inbox.get('reason') or '无法确认同项目'}）："
            "只写文件 + Herdr 通知"
        )
    result = _notify_result(receipt, crew_dir, "herdr", note)
    result["target"] = to
    return result


def _deliver_opencode(
    route: dict,
    receipt: dict,
    to: str,
    timeout: float,
) -> dict:
    server = route["server"].rstrip("/")
    url = (
        f"{server}/api/session/"
        f"{urllib.parse.quote(route['session'], safe='')}/prompt"
    )
    payload = {
        "parts": [{"type": "text", "text": format_message(receipt)}],
        "delivery": "queue",
    }
    try:
        status_code, body = http_post_json(url, payload, timeout=timeout)
    except urllib.error.HTTPError as exc:
        return {
            "target": to,
            "runtime": "opencode",
            "delivery": "http",
            "ok": False,
            "http_status": exc.code,
            "url": url,
            "error": f"HTTP {exc.code}: {exc.reason}",
        }
    except Exception as exc:  # noqa: BLE001 - 推送失败是数据，不是崩溃
        return {
            "target": to,
            "runtime": "opencode",
            "delivery": "http",
            "ok": False,
            "url": url,
            "error": f"{type(exc).__name__}: {exc}",
        }
    ok = 200 <= status_code < 300
    return {
        "target": to,
        "runtime": "opencode",
        "delivery": "http",
        "ok": ok,
        "http_status": status_code,
        "url": url,
        "error": None if ok else f"HTTP {status_code}: {body[:200]!r}",
    }


def _done_inject_gate(  # noqa: PLR0913
    receipt: dict,
    crew_dir: Path,
    to: str,
    runtime: str,
    via: str,
    target_runtime: str | None,
) -> dict | None:
    # 2.2.34/工单10：回执即报告——status=done 默认不向目标 pane 注入（任务完成不应
    # 打断对方对话），只落 inbox + Herdr 通知（delivery=notification）。闸门只拦
    # pane 注入链（同项目直推 inject / qoder 直推），opencode 队列、跨产品与占位通道
    # 语义不变。显式 --via herdr / --via sendmessage 或显式 --target-runtime 保留
    # 原有投递行为；blocked/captain 维持注入，不静默重要事项。
    if (receipt.get("status") == "done" and via == "auto"
            and target_runtime in (None, "auto")
            and runtime in ("inject", "qoder")):
        if _is_helm_target(crew_dir, to):
            # P0-1：收件方是总舵时豁免 done 闸门，恢复 T76 同项目直推；
            # 聚焦守卫（T37）与审批安全矩阵在 deliver_qoder 原样保留。
            return None
        result = _notify_result(
            receipt, crew_dir, runtime,
            "status=done 默认不注入（回执即报告）：只落 inbox + Herdr 通知；"
            "需注入用 --via herdr")
        result["target"] = to
        return result
    return None


def deliver_receipt(  # noqa: C901, PLR0913
    receipt: dict,
    crew_dir: Path,
    *,
    to: str | None = None,
    target_runtime: str | None = None,
    via: str = "auto",
    timeout: float = 10.0,
    gate_root: Path | None = None,
) -> dict:
    validate_receipt(receipt)
    if via not in VIA_MODES:
        raise CrewMsgError(f"未知 via: {via!r}（可选: {', '.join(VIA_MODES)}）")
    registry = load_registry(crew_dir)
    routes = registry.get("routes", {})
    if not to:
        return {"target": None, "runtime": None, "delivery": "none", "ok": True}

    # R1 跨项目真源：回执副本先落收件方 inbox（失败不阻断推送，但必须显式告知）。
    peer_inbox = mirror_receipt_to_peer_inbox(
        receipt, crew_dir, to=to, timeout=timeout)

    def finish(result: dict) -> dict:
        result["peer_inbox"] = peer_inbox
        return result

    route = routes.get(to)
    runtime = _resolve_delivery_runtime(route, to, peer_inbox, target_runtime)

    gated = _done_inject_gate(receipt, crew_dir, to, runtime, via, target_runtime)
    if gated is not None:
        return finish(gated)

    if runtime == "inject":
        # B1：同项目回执到达即注入。显式跳过下方跨产品 runtime 检查（仅同项目
        # 目标；显式 --target-runtime 的跨产品/跨项目请求仍走 notification，安全
        # 矩阵不放松）。runtime 字段改写为 same-project + delivery_runtime 标注注入
        # 通道（S7），避免「runtime=qoder 通道注入 claude 工位」在 agent-log 误读。
        result = deliver_qoder(
            receipt, to=to, via=via, crew_dir=crew_dir, timeout=timeout,
            peer_inbox=peer_inbox)
        result["runtime"] = "same-project"
        result["delivery_runtime"] = "herdr-prompt"
        return finish(result)

    if runtime == "herdr":
        return finish(_deliver_herdr(
            receipt, crew_dir, to, peer_inbox, target_runtime))

    if runtime != receipt.get("runtime"):
        result = _notify_result(
            receipt,
            crew_dir,
            runtime,
            f"跨产品（{receipt.get('runtime')}→{runtime}）：只写文件 + 通知",
        )
        result["target"] = to
        return finish(result)

    if runtime == "qoder":
        return finish(deliver_qoder(
            receipt, to=to, via=via, crew_dir=crew_dir, timeout=timeout,
            peer_inbox=peer_inbox))

    if route is None:
        raise RegistryError(f'目标 "{to}" 缺少 {runtime} 路由（registry.json）')

    if runtime == "opencode":
        return finish(_deliver_opencode(route, receipt, to, timeout))

    return finish({
        "target": to,
        "runtime": runtime,
        "delivery": "placeholder",
        "ok": True,
        "note": f"{runtime} 本期只留路由与接口占位，未真实投递（回执已落文件）",
    })


def record_delivery(crew_dir: Path, receipt_id: str, delivery: str,
                    notified: bool | None = None) -> tuple[bool, str]:
    """把投递通道写回本地回执副本供事后审计（T37）；失败不阻断推送。

    P2：通知通道附带 `delivery_notified`（横幅是否真实发出），事后可核验。
    """
    path = inbox_dir(crew_dir) / f"{receipt_id}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, f"回执不可读：{exc}"
    if not isinstance(data, dict):
        return False, "回执不是 JSON 对象"
    data["delivery"] = delivery
    if notified is not None:
        data["delivery_notified"] = bool(notified)
    # T191：审计字段不得把回执推过上限；超限则不写回，回执本体仍有效。
    if receipt_size_bytes(data) > RECEIPT_MAX_BYTES:
        return False, (
            f"附加投递审计字段后超过 {RECEIPT_MAX_BYTES} 字节上限，"
            "未写回 delivery（回执本体仍有效）")
    try:
        atomic_write_json(path, data)
    except OSError as exc:
        return False, f"回执写入失败：{exc}"
    return True, ""


def audit_delivery(result: dict, via: str) -> str:
    """投递结果 → 审计通道：显式 sendmessage 的 delegate 记为 sendmessage-delegate。"""
    delivery = str(result.get("delivery") or "none")
    if delivery == "delegate" and via == "sendmessage":
        return "sendmessage-delegate"
    return delivery
