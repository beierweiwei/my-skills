"""herdr 调用、agent/pane 查询、锁、通知解析与幂等投递辅助。"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from ..core import config as crew_config
from ..core import helm_agent_name, herdr_cli
from ..core import util as crew_util
from ..core.paths import crew_dir, peer_inbox
from .base import (
    GENERATION_RE,
    HELM_TAB_GUARD_BY_RESULT,
    HERDR_LOCKED_TIMEOUT,
    NOTIFY_ID_RE,
    DispatchError,
    append_log,
    load_config,
    pending_approvals,
    print_json,
    utc_now,
    write_json_atomic,
)
from .ctx import (  # noqa: F401 - 兼容既有 from .herdr 导入路径
    _ctx_refreshed,
    _ctx_snapshot_from_keys,
    _firstmate_ctx_thresholds,
    _format_ctx_ratio,
    check_worker_ctx,
    compact_refresh_timeout,
    wait_compact_ctx_refresh,
    worker_ctx_ratio,
    worker_ctx_snapshot,
)


def require_herdr() -> str:
    path = shutil.which("herdr")
    if not path:
        raise DispatchError("未找到 herdr；先安装 Herdr 并确认 PATH", 3)
    return path



def run_herdr(argv: list[str], timeout: int | None = None) -> str:
    """timeout：herdr 调用上界秒数（2.2.31 工单 07B 建议 9——持 registry.lock
    的调用必须带上界，防持锁卡死；None=不限，仅非持锁路径使用）。"""
    require_herdr()
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, check=False,  # noqa: S603
                              timeout=timeout)
    except OSError as exc:
        raise DispatchError(f"herdr 调用失败：{exc}", 3) from exc
    except subprocess.TimeoutExpired as exc:
        raise DispatchError(
            f"herdr 调用超时（>{exc.timeout}s）：{' '.join(argv)}", 3) from exc
    if proc.returncode != 0:
        raise DispatchError(
            f"herdr 命令失败（rc={proc.returncode}）：{' '.join(argv)}\n{proc.stderr.strip()}"
        )
    return proc.stdout



PANE_READY_LINES = 30
PANE_READY_POLL_SECONDS = 0.25
_ANSI_SEQUENCE_RE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\)|[@-_])")
_OH_MY_ZSH_UPDATE_RE = re.compile(
    r"oh[- ]my[- ]zsh.*(?:would you like to update|\[y/n\])", re.I)
_INTERACTIVE_PROMPT_RE = re.compile(
    r"(?i)(?:\[(?:y/n|yes/no)\]|\((?:y/n)\)|"
    r"would you like to (?:update|continue|proceed)|are you sure\b|do you want to\b|"
    r"press (?:any key|enter) to continue|continue\?|"
    r"(?:\[sudo\]\s*)?password(?:\s+for\s+[^:\n]+)?\s*:|enter passphrase|"
    r"passphrase\s+for|username\s*:|login\s*:|verification code|"
    r"one[- ]time (?:code|password)|\botp\b|\b2fa\b|two[- ]factor|"
    r"type 'yes' to continue)")
_SHELL_PROMPT_HEAD_RE = re.compile(r"^\s*[➜❯]")
_SHELL_PROMPT_TAIL_RE = re.compile(r"(?:[➜❯]|[$#%])\s*$")


def _pane_clean_text(text: str) -> str:
    return _ANSI_SEQUENCE_RE.sub("", str(text or "")).replace("\r", "\n")


def _pane_tail_lines(text: str) -> list[str]:
    clean = _pane_clean_text(text)
    return [line.rstrip() for line in clean.splitlines() if line.strip()]


def classify_pane_readiness(text: str) -> tuple[str, str]:
    """判断 pane 可见输出状态：ready / oh_my_zsh_update / interactive_blocked / waiting。"""
    lines = _pane_tail_lines(text)
    if not lines:
        return "waiting", "可见输出为空"
    tail = lines[-5:]
    folded = " ".join(line.strip() for line in tail)
    if _OH_MY_ZSH_UPDATE_RE.search(folded):
        return "oh_my_zsh_update", folded[-160:]
    if _INTERACTIVE_PROMPT_RE.search(folded):
        return "interactive_blocked", folded[-160:]
    last = lines[-1].strip()
    if _SHELL_PROMPT_HEAD_RE.search(last) or _SHELL_PROMPT_TAIL_RE.search(last):
        return "ready", last[-100:]
    return "waiting", last[-120:]


def _pane_summary(text: str, limit: int = 240) -> str:
    lines = [line.strip() for line in _pane_clean_text(text).splitlines() if line.strip()]
    joined = " | ".join(lines[-6:])
    return joined[-limit:]


def _pane_visible_text(pane: str, lines: int = PANE_READY_LINES,
                       timeout: float = 5.0) -> str:
    return run_herdr(
        ["herdr", "pane", "read", pane, "--source", "visible",
         "--lines", str(lines), "--format", "text"],
        timeout=timeout) or ""


def pane_output_summary(pane: str, lines: int = 10) -> str:
    """错误信息用：读取 pane 可见输出摘要（失败 fail-soft 返回空串）。"""
    try:
        return _pane_summary(_pane_visible_text(pane, lines=lines))
    except DispatchError:
        return ""


def _decline_pane_prompt(pane: str) -> None:
    """已知安全交互提示（oh-my-zsh 更新提示）自动回 n + Enter。"""
    run_herdr(["herdr", "pane", "send-text", pane, "n"], timeout=5.0)
    run_herdr(["herdr", "pane", "send-keys", pane, "Enter"], timeout=5.0)


def _pane_ready_failure(pane: str, limit: int, detail: str,
                        output: str, code: int) -> DispatchError:
    summary = _pane_summary(output) or "（空）"
    if "pane_not_found" in detail:
        reason = f"目标 pane 不存在或已关闭：{pane}"
    else:
        reason = f"目标 pane {pane} 的 shell 未在 {limit}ms 内就绪"
    tail = detail.rsplit("\n", 1)[-1].strip()[:300]
    return DispatchError(
        f"{reason}；可见输出摘要：{summary}；下一步：检查 pane 是否被 shell 交互提示"
        "（如 oh-my-zsh 更新 [Y/n]）或认证提示阻塞，先人工处理提示（或关闭 oh-my-zsh "
        "自动更新提示）后重试；可调大 .crew/orchestration.json 的 "
        "dispatch.paneReadyTimeoutMs（或 CREW_PANE_READY_TIMEOUT_MS，0=跳过等待），"
        "检查 pane 状态或确认 herdr ≥0.9.5 支持 pane read；不要立即重试 "
        f"agent start。herdr 返回：{tail}", code)


def _pane_blocked_error(pane: str, state: str, detail: str,
                        output: str) -> DispatchError:
    summary = _pane_summary(output) or "（空）"
    if state == "oh_my_zsh_update":
        reason = "oh-my-zsh 更新提示自动回 n 后仍未消失"
        next_step = ("请人工在 pane 处理该提示（确认 oh-my-zsh 更新提示已关闭或配置 "
                     "DISABLE_AUTO_UPDATE=true）后重试")
    else:
        reason = f"被交互/认证提示阻塞（{detail}）"
        next_step = ("请人工在 pane 处理该提示（确认/认证/shell 启动提示）后再重试；"
                     "已拒绝注入 agent start 以避免命令被提示截字")
    return DispatchError(
        f"目标 pane {pane} {reason}；可见输出摘要：{summary}；下一步：{next_step}。", 1)


def pane_ready_timeout_ms(root: Path | None = None) -> int:
    """T280：pane 就绪等待上限（毫秒）：env > 配置 > 默认（非法值回落默认）。"""
    raw_env = os.environ.get("CREW_PANE_READY_TIMEOUT_MS")
    if raw_env is not None and raw_env.strip():
        try:
            return max(0, int(raw_env.strip()))
        except ValueError:
            pass
    if root is not None:
        cfg = crew_config.load_config(Path(root))
        section = cfg.get("dispatch") if isinstance(cfg, dict) else None
        raw = section.get("paneReadyTimeoutMs") if isinstance(section, dict) else None
        if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
            return raw
    return crew_config.PANE_READY_TIMEOUT_MS


def wait_pane_ready(pane: str, root: Path | None = None,  # noqa: C901
                    timeout_ms: int | None = None,
                    poll_seconds: float | None = None) -> None:
    """T280/T337：agent start 前等待目标 pane 出现真正 shell 提示符。

    轮询 `herdr pane read --source visible` 并分类：普通 shell 提示符（zsh/bash
    常见样式）才就绪；oh-my-zsh 更新提示自动回 n 后继续等待；Password/确认等
    其它交互认证提示 fail-loud 拒绝注入；超时/失败附可见输出摘要与下一步。
    等待有界可配（CREW_PANE_READY_TIMEOUT_MS > dispatch.paneReadyTimeoutMs > 默认；
    0=跳过等待）。
    """
    limit = (pane_ready_timeout_ms(root) if timeout_ms is None
             else max(0, int(timeout_ms)))
    if limit <= 0:
        return
    poll = (PANE_READY_POLL_SECONDS if poll_seconds is None
            else max(0.0, float(poll_seconds)))
    deadline = time.monotonic() + limit / 1000.0
    answered_update = False
    update_grace = 0
    last_output = ""
    while True:
        try:
            last_output = _pane_visible_text(pane)
        except DispatchError as exc:
            raise _pane_ready_failure(pane, limit, str(exc), last_output,
                                      exc.code) from exc
        state, detail = classify_pane_readiness(last_output)
        if state == "ready":
            return
        if state == "oh_my_zsh_update":
            if answered_update:
                if update_grace >= 2:
                    raise _pane_blocked_error(pane, state, detail, last_output)
                update_grace += 1
            else:
                answered_update = True
                try:
                    _decline_pane_prompt(pane)
                except DispatchError as exc:
                    raise _pane_blocked_error(
                        pane, "interactive_blocked", f"自动回 n 失败：{exc}",
                        last_output) from exc
        elif state == "interactive_blocked":
            raise _pane_blocked_error(pane, state, detail, last_output)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _pane_ready_failure(
                pane, limit, "pane read 未等到 shell 提示符", last_output, 1)
        if poll > 0:
            time.sleep(min(poll, remaining))


def herdr_agents_locked() -> list[dict]:
    """持 registry.lock 期间的 herdr agent list（带上界 timeout，建议 9）。

    工单 08 B-3：剥 herdr `{"result":{"agents":[...]}}` 包装——与 herdr_agents
    同解析（真实输出带包装，漏剥会使拒建门恒数 0、从不拒建）。"""
    output = run_herdr(["herdr", "agent", "list"], timeout=HERDR_LOCKED_TIMEOUT)
    try:
        payload = json.loads(output)
    except ValueError as exc:
        raise DispatchError(f"herdr agent list 输出非 JSON：{exc}", 3) from exc
    result = payload.get("result") if isinstance(payload, dict) else None
    agents = (result.get("agents") if isinstance(result, dict)
              else payload.get("agents") if isinstance(payload, dict) else payload)
    return [item for item in agents or [] if isinstance(item, dict)]



@contextlib.contextmanager
def registry_lock(root: Path):
    """工位容量临界区锁（2.2.31 工单 07B B2）：`<crew-dir>/registry.lock`
    独立锁文件——禁止复用 guard.lock（guard 单实例锁）或 crew-state 锁；
    第三方持 guard.lock 不影响本锁。LOCK_NB 快速失败，锁忙错误与容量拒建
    可区分（rc=3 + 「锁忙」文案）。flock 随进程退出自动释放仅作兜底。"""
    path = crew_dir(root) / "registry.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("w")
    try:
        try:
            crew_util.flock(handle, blocking=False)
        except OSError as exc:
            raise DispatchError(
                "工位注册表锁忙（registry.lock 被其它 dispatch start/close 持有），"
                "请稍后重试；该错误与容量拒建无关", 3) from exc
        yield
    finally:
        handle.close()



def herdr_agents_detail() -> list[dict]:
    """S2：带状态的 herdr agent 明细（name + agent_status 原样）。"""
    return [
        {"name": agent["name"], "status": agent.get("agent_status")}
        for agent in herdr_agents()
        if isinstance(agent.get("name"), str)
    ]



def herdr_agent_names() -> list[str]:
    return [item["name"] for item in herdr_agents_detail()]



def herdr_agents() -> list[dict]:
    try:
        output = run_herdr(["herdr", "agent", "list"])
    except DispatchError as exc:
        raise DispatchError(f"herdr agent list 不可用：{exc}", exc.code) from exc
    return herdr_cli.parse_list(output, "agents")



def pane_focus_state(name: str, agents: list[dict] | None = None
                     ) -> tuple[bool | None, str, bool]:
    """目标 agent 的 pane 是否聚焦（T37）；None=无法判定，调用方按 fail-safe 不注入。

    返回 (focused, reason, present)：present=False 表示目标不在本机 herdr agent list
    （没有可被覆盖的 pane，调用方可按原路径投递）。解析链：`herdr agent list` 取
    pane_id → `herdr pane list` 取该 pane 的 focused；pane list 不可用、pane 缺失或
    focused 字段缺失一律返回 None + 原因。agents 传入时跳过重复的 agent list 调用。
    """
    if agents is None:
        try:
            agents = herdr_agents()
        except DispatchError as exc:
            return None, f"herdr agent list 不可用：{exc}", True
    entry = resolve_agent_entry(agents, name)
    if entry is None:
        return None, f"目标 {name} 不在本机 herdr agent list", False
    pane_id = str(entry.get("pane_id") or "").strip()
    if not pane_id:
        return None, f"agent list 缺 {name} 的 pane_id", True
    try:
        output = run_herdr(["herdr", "pane", "list"])
    except DispatchError as exc:
        return None, f"herdr pane list 不可用：{exc}", True
    panes = herdr_cli.parse_list(output, "panes")
    if not panes:
        return None, "herdr pane list 缺 panes", True
    pane = next((item for item in panes
                 if isinstance(item, dict) and str(item.get("pane_id") or "") == pane_id), None)
    if pane is None:
        return None, f"herdr pane list 未找到 pane {pane_id}", True
    focused = pane.get("focused")
    if not isinstance(focused, bool):
        return None, f"pane {pane_id} 缺 focused 字段", True
    return focused, "", True



def herdr_notify(title: str, body: str) -> bool:
    """best-effort Herdr 通知（T37：聚焦回退时告知 Captain）；失败不阻断。

    返回通知是否真实送达：`herdr notification show` 非 0 退出按失败返回 False，
    供审计字段记录真实结果（A-3）。
    """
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



def role_name_matches(name: str, role: str) -> bool:
    """角色命名约定：helm 名称含 helm；firstmate 含 firstmate 或以 -firstmate 结尾；
    其他角色等于 <role> 或以 -<role> 结尾（均大小写不敏感）。"""
    lowered, role_l = name.lower(), role.lower()
    if role_l == "helm":
        return "helm" in lowered
    if role_l == "firstmate":
        return lowered.endswith("-firstmate") or "firstmate" in lowered
    return lowered == role_l or lowered.endswith(f"-{role_l}")



def generation_of(name: str) -> int:
    """名称尾部 `-<整数>` 为代际；无数字后缀视为第 1 代。"""
    match = GENERATION_RE.search(name)
    return int(match.group(1)) if match else 1



def pending_approval_for(name: str, entry: dict | None = None) -> list[dict]:
    """目标 agent 的未闭合 permission-ask（2.2.21 注入安全矩阵）。

    `entry` 可传入已解析的 herdr agent 条目，避免调用方重复 `agent list`。
    检测器缺失/调用失败返回空列表（fail-soft，不改变旧投递行为）。
    """
    if pending_approvals is None:
        return []
    if entry is None:
        try:
            agents = herdr_agents()
        except DispatchError:
            return []
        entry = resolve_agent_entry(agents, name)
    if entry is None:
        return []
    try:
        return pending_approvals([entry], time.time())
    except Exception:  # noqa: BLE001 - 检测失败不阻断旧行为
        return []



def resolve_notify_target(agents: list[dict], workspace: str | None, role: str) -> str:
    """按 workspace + role 选当前活跃 helm/角色，返回 agent 名。

    helm 按名称尾部数字取最新代际（最新代际须唯一）；其他角色要求唯一匹配，多实例
    并存时用 --agent 显式指定。agent_status 归一化（strip+lower）后 idle/working/done
    均可选为目标（done=待命≠不可达，FB-052：投递侧跳过注入、落 inbox 兜底）；
    blocked 单独拒绝，缺失/空白/unknown/其他值一律 rc=1 拒绝。
    """
    candidates = [agent for agent in agents
                  if isinstance(agent.get("name"), str)
                  and role_name_matches(agent["name"], role)]
    workspaces = {str(agent.get("workspace_id") or "") for agent in candidates}
    if workspace:
        candidates = [agent for agent in candidates
                      if str(agent.get("workspace_id") or "") == workspace]
    elif len(workspaces) > 1:
        raise DispatchError(
            f"检测到多个 workspace 的 {role} 候选"
            f"（{', '.join(sorted(w or '?' for w in workspaces))}）；请用 --workspace 显式指定",
            1)
    if not candidates:
        scope = f"workspace={workspace} " if workspace else ""
        raise DispatchError(
            f"未找到匹配 {scope}role={role} 的 agent；用 herdr agent list 核实命名与活跃状态", 1)
    if role.lower() == "helm":
        latest_gen = max(generation_of(agent["name"]) for agent in candidates)
        latest = [agent for agent in candidates if generation_of(agent["name"]) == latest_gen]
        if len(latest) > 1:
            names = ", ".join(agent["name"] for agent in latest)
            raise DispatchError(
                f"最新代际（第 {latest_gen} 代）不唯一：{names}；"
                "用 herdr agent list 核实后清理重复 agent", 1)
        target = latest[0]
    else:
        if len(candidates) > 1:
            names = ", ".join(agent["name"] for agent in candidates)
            raise DispatchError(
                f"workspace={workspace or '?'} 匹配到多个 {role} agent：{names}；"
                "多流并存请用 --agent <名> 指定", 1)
        target = candidates[0]
    raw_status = target.get("agent_status")
    status = str(raw_status or "").strip().lower()
    if status == "blocked":
        raise DispatchError(
            f"目标处于 blocked（{target['name']}，agent_status=blocked），"
            "herdr 会拒绝投递；先处置 blocked 或改用 --agent", 1)
    if status not in ("idle", "working", "done"):
        if raw_status is None:
            shown = "缺失/None"
        else:
            shown = str(raw_status).strip() or "空白"
        raise DispatchError(
            f"目标不可用（{target['name']}，agent_status={shown}）；"
            "请先确认当前活跃 helm / 用 herdr agent list 核实", 1)
    return target["name"]



def project_identity(root: Path) -> str:
    """发送方项目标识：配置 projectId > 目录名（配置缺失不阻断 notify）。"""
    try:
        config = load_config(root)
    except DispatchError:
        return root.name
    project_id = str(config.get("projectId") or "").strip()
    return project_id or root.name



def sender_agent_name() -> str:
    return (os.environ.get("CREW_AGENT_NAME") or os.environ.get("INONE_AGENT_NAME")
            or "dispatch").strip() or "dispatch"



def resolve_agent_entry(agents: list[dict], name: str) -> dict | None:
    return next((agent for agent in agents if agent.get("name") == name), None)



def resolve_peer_inbox(entry: dict | None) -> tuple[Path | None, str]:
    """由 herdr agent 条目解析收件方主仓根 `.crew/runtime/inbox`。

    返回 (inbox_dir, reason)；失败时 inbox_dir=None，reason 供输出/日志显式降级告知。
    """
    if not isinstance(entry, dict):
        return None, "目标不在本机 herdr agent list"
    cwd = str(entry.get("cwd") or entry.get("foreground_cwd") or "").strip()
    if not cwd:
        return None, "herdr agent list 缺 cwd"
    if not Path(cwd).is_dir():
        return None, f"目标 cwd 不存在：{cwd}"
    inbox, code, detail = peer_inbox(cwd, timeout=10)
    if inbox is None:
        if code == "git_failed":
            return None, f"git 调用失败：{detail}"
        return None, f"目标不是 git 仓库（cwd={cwd}）"
    return inbox, ""



def notification_id_for(source: str, target: str, message: str,
                        receipt_required: bool) -> str:
    """内容寻址的通知 id：同来源/目标/正文/回执要求重复发送即幂等去重。"""
    material = "\x1f".join(
        [source, target, message, "1" if receipt_required else "0"])
    return "notify-" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]



def write_peer_notification(inbox: Path, payload: dict) -> tuple[str, Path]:
    path = inbox / f"{payload['notification_id']}.json"
    if path.exists():
        return "dedup", path
    write_json_atomic(path, payload)
    return "written", path



def cmd_notify_ack(ident: str, root: Path) -> int:
    """把收件方 inbox 中指定通知标记 processed（未处理口径的终结动作）。"""
    ident = ident.strip()
    if not ident or not NOTIFY_ID_RE.match(ident):
        raise DispatchError(f"非法通知 id：{ident!r}", 1)
    inbox = crew_dir(root) / "inbox"
    matches: list[tuple[Path, dict]] = []
    if inbox.is_dir():
        for path in sorted(inbox.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict) or data.get("kind") != "notification":
                continue
            if data.get("notification_id") == ident or path.stem == ident:
                matches.append((path, data))
    if not matches:
        raise DispatchError(f"收件方 inbox 未找到通知：{ident}（{inbox}）", 1)
    path, data = matches[0]
    if str(data.get("status") or "").strip().lower() == "processed":
        print(f"通知已处理（no-op）：{ident}")
        return 0
    data["status"] = "processed"
    data["processed_ts"] = utc_now()
    data["processed_by"] = sender_agent_name()
    write_json_atomic(path, data)
    append_log(root, {
        "ts": data["processed_ts"],
        "action": "notify-ack",
        "notification_id": data.get("notification_id"),
        "target": data.get("target"),
        "path": str(path),
        "result": "ok",
    })
    print(f"通知已标记 processed：{ident}（{path}）")
    return 0



def extract_pane_id(data: object, keys: tuple[str, ...] = ("pane_id", "paneId")) -> str | None:
    if isinstance(data, dict):
        for key in keys:
            value = data.get(key)
            if isinstance(value, str) and ":" in value:
                return value
        for value in data.values():
            found = extract_pane_id(value, keys)
            if found:
                return found
    elif isinstance(data, list):
        for value in data:
            found = extract_pane_id(value, keys)
            if found:
                return found
    return None



def parse_pane_id(output: str, action: str) -> str:
    try:
        data = json.loads(output)
    except ValueError as exc:
        raise DispatchError(f"{action} 输出非 JSON：{output.strip()!r}", 3) from exc
    # herdr 响应根 `id` 是命令标识（cli:pane:split），真实 pane 在 result.pane.pane_id；
    # 优先全树找 pane_id/paneId，找不到才退回 id 兼容旧格式。
    pane_id = extract_pane_id(data) or extract_pane_id(data, ("id",))
    if not pane_id:
        raise DispatchError(f"{action} 未返回 pane_id：{output.strip()!r}", 3)
    return pane_id



def extract_tab_id(data: object) -> str | None:
    """全树找 tab_id/tabId（herdr `tab create` 返回 result.tab.tab_id）。"""
    return extract_pane_id(data, ("tab_id", "tabId"))



def lookup_tab_id(pane_id: str | None) -> str | None:
    """herdr `tab create` 未返回 tab_id 时，按 pane_id 反查 `pane list` 兜底。"""
    if not pane_id:
        return None
    try:
        data = json.loads(run_herdr(["herdr", "pane", "list"]))
    except (DispatchError, ValueError):
        return None
    result = data.get("result") if isinstance(data, dict) else None
    panes = result.get("panes") if isinstance(result, dict) else None
    if not isinstance(panes, list):
        return None
    for pane in panes:
        if not isinstance(pane, dict) or pane.get("pane_id") != pane_id:
            continue
        tab_id = pane.get("tab_id")
        if isinstance(tab_id, str) and tab_id:
            return tab_id
    return None



def _herdr_items(args: list[str], key: str) -> list[dict]:
    """herdr 只读列表；调用/解析失败抛 DispatchError/HerdrError（调用方 fail-open）。"""
    return herdr_cli.parse_list(run_herdr(["herdr", *args]), key)



def pane_tab_id(pane_id: str) -> str:
    """pane 所在 tab_id；pane 缺失或 herdr 不可读返回空串（无法判定）。"""
    pane_id = str(pane_id or "").strip()
    if not pane_id:
        return ""
    try:
        panes = _herdr_items(["pane", "list"], "panes")
    except (DispatchError, herdr_cli.HerdrError):
        return ""
    entry = next((item for item in panes
                  if str(item.get("pane_id") or "") == pane_id), None)
    return str((entry or {}).get("tab_id") or "")



def resolve_helm_tab(config: dict, root: Path | None = None) -> dict:
    """按总舵 agent 名找 herdr 实际 pane → 所在 tab。

    T126：名解析与巡检同口径——`helm.agentName` 为空时用
    `helm_agent_name.resolve_agent_name` 派生兜底（手工 dispatch start 不再空转）。
    返回 `{agent,pane,tab,label,workspace,reason}`；解析不到时 reason 非空，
    调用方按 fail-open 处理并记日志（不误伤普通工位）。
    """
    name = str((config.get("helm") or {}).get("agentName") or "").strip()
    if not name and root is not None:
        name = helm_agent_name.resolve_agent_name(root, config).strip()
    base = {"agent": name, "pane": "", "tab": "", "label": "",
            "workspace": "", "reason": ""}
    if not name:
        return {**base, "reason": "helm.agentName 为空"}
    try:
        agents = _herdr_items(["agent", "list"], "agents")
    except (DispatchError, herdr_cli.HerdrError) as exc:
        return {**base, "reason": f"herdr agent list 不可用：{exc}"}
    agent = next((item for item in agents
                  if str(item.get("name") or "") == name), None)
    if agent is None:
        return {**base, "reason": f"herdr agent list 未找到 helm {name}"}
    pane = str(agent.get("pane_id") or agent.get("pane") or "").strip()
    workspace = str(agent.get("workspace_id") or "").strip()
    if not pane:
        return {**base, "reason": f"helm {name} 缺 pane_id"}
    tab = str(agent.get("tab_id") or "").strip()
    if not tab:
        try:
            panes = _herdr_items(["pane", "list"], "panes")
        except (DispatchError, herdr_cli.HerdrError) as exc:
            return {**base, "pane": pane,
                    "reason": f"herdr pane list 不可用：{exc}"}
        entry = next((item for item in panes
                      if str(item.get("pane_id") or "") == pane), None)
        tab = str((entry or {}).get("tab_id") or "")
        workspace = workspace or str((entry or {}).get("workspace_id") or "")
    if not tab:
        return {**base, "pane": pane,
                "reason": f"helm {name}（pane {pane}）无法定位 tab"}
    label = ""
    try:
        tabs = _herdr_items(["tab", "list"], "tabs")
    except (DispatchError, herdr_cli.HerdrError):
        tabs = []
    tab_entry = next((item for item in tabs
                      if str(item.get("tab_id") or "") == tab), None)
    label = str((tab_entry or {}).get("label") or "").strip()
    workspace = workspace or str((tab_entry or {}).get("workspace_id") or "")
    return {"agent": name, "pane": pane, "tab": tab, "label": label,
            "workspace": workspace, "reason": ""}



def _log_helm_tab(root: Path, op: str, info: dict, *, pane: str = "",
                  result: str = "ok", **extra) -> None:
    """T118/P1：工位门判定留痕（拒绝/override/解析降级/告警均可审计）。"""
    row = {
        "ts": utc_now(), "action": "helm-tab", "op": op,
        "agent": info.get("agent", ""), "helmPane": info.get("pane", ""),
        "tab": info.get("tab", ""), "label": info.get("label", ""),
        "targetPane": pane, "result": result,
        "source": extra.pop("source", ""),
        "helmTabGuard": extra.pop(
            "helmTabGuard", HELM_TAB_GUARD_BY_RESULT.get(result, "clean")),
        "helmTabOverride": extra.pop("helmTabOverride", result == "override"),
    }
    if info.get("reason"):
        row["reason"] = info["reason"]
    row.update(extra)
    append_log(root, row)



def _helm_tab_hint(root: Path, role: str, info: dict) -> str:
    """可复制的独立 tab 建工位指引。"""
    workspace = info.get("workspace") or "<ws>"
    return (
        "worker 请用独立 tab：\n"
        f"  crew dispatch --root {root} tab create "
        f"--workspace {workspace} --label <流>·<角色> --cwd {root}\n"
        f"  crew dispatch --root {root} start --role {role} "
        "--pane <新pane>")



def _start_helm_tab_gate(args: argparse.Namespace, root: Path,
                         config: dict) -> int | None:
    """start 硬门：非 helm 角色目标 pane 与当前 helm agent 同 tab → rc=2。

    helm 解析失败 fail-open 并记日志；--allow-helm-tab 放行并留痕 override。
    """
    if str(args.role).strip().lower() == "helm":
        return None  # 总舵换舵允许在总舵 tab 内启动
    pane = str(getattr(args, "pane", "") or "").strip()
    if not pane:
        return None
    info = resolve_helm_tab(config, root)
    if info["reason"]:
        _log_helm_tab(root, "start", info, pane=pane, result="unresolved")
        args._helm_tab_guard = "unknown"  # fail-open：解析不到不误伤但留痕
        return None
    target_tab = pane_tab_id(pane)
    if not target_tab:
        _log_helm_tab(root, "start", info, pane=pane, result="unknown-pane")
        args._helm_tab_guard = "unknown"
        return None
    if target_tab != info["tab"]:
        args._helm_tab_guard = "clean"
        return None
    if getattr(args, "allow_helm_tab", False):
        _log_helm_tab(root, "start", info, pane=pane, result="override",
                      before=target_tab)
        args._helm_tab_guard = "blocked"
        args._helm_tab_override = {"helmTab": info["tab"], "before": target_tab,
                                   "after": None}
        return None
    _log_helm_tab(root, "start", info, pane=pane, result="blocked")
    message = (
        f"目标 pane {pane} 与总舵 {info['agent']}（pane {info['pane']}）"
        f"同在 tab「{info['label'] or info['tab']}」。\n"
        + _helm_tab_hint(root, args.role, info))
    if args.json:
        print_json({"errors": [message]})
    print(f"[拒绝] {message}", file=sys.stderr)
    return 2



def _helm_tab_after(args: argparse.Namespace) -> None:
    """T118：override 启动后记录目标 pane 的落点 tab（前后状态留痕）。"""
    override = getattr(args, "_helm_tab_override", None)
    if not override:
        return
    after_tab = pane_tab_id(str(getattr(args, "pane", "") or ""))
    override["after"] = {"tab": after_tab,
                         "sameAsHelm": after_tab == override["helmTab"]}



def _warn_pane_split_helm_tab(root: Path, pane: str) -> None:
    """T118：split 源 pane 在总舵 tab 时告警不阻断（worker 应走独立 tab）。"""
    try:
        config = load_config(root)
    except DispatchError:
        return  # 非项目目录：保持 split 原行为
    info = resolve_helm_tab(config, root)
    if info["reason"]:
        _log_helm_tab(root, "split", info, pane=pane, result="unresolved",
                      source=pane)
        return
    target_tab = pane_tab_id(pane)
    if not target_tab or target_tab != info["tab"]:
        return
    print(
        "dispatch: 警告：源 pane "
        f"{pane} 在总舵 tab「{info['label'] or info['tab']}」——仅为临时操作，"
        "worker 请用独立 tab（crew dispatch tab create ...，见 crew dispatch start --help）。",
        file=sys.stderr)
    _log_helm_tab(root, "split", info, pane=pane, result="warn", source=pane)



def _pane_info(pane: str) -> dict:
    """目标 pane 的 cwd/workspace（herdr pane list）；不可判定返回空字段 + reason。"""
    try:
        output = run_herdr(["herdr", "pane", "list"], timeout=HERDR_LOCKED_TIMEOUT)
        panes = herdr_cli.parse_list(output, "panes")
    except Exception as exc:  # noqa: BLE001 - 不可判定不阻断启动（启动后校验兜底）
        return {"cwd": "", "workspace": "", "reason": f"herdr pane list 不可用：{exc}"}
    entry = next((item for item in panes
                  if str(item.get("pane_id") or "") == pane), None)
    if entry is None:
        return {"cwd": "", "workspace": "", "reason": f"herdr pane list 未找到 {pane}"}
    cwd = str(entry.get("cwd") or entry.get("foreground_cwd") or "").strip()
    workspace = str(entry.get("workspace_id") or entry.get("workspace") or "").strip()
    return {"cwd": cwd, "workspace": workspace,
            "reason": "" if cwd else f"pane {pane} 缺 cwd 字段"}



def _pane_cwd(pane: str) -> tuple[str, str]:
    """目标 pane 的 cwd（herdr pane list）；不可判定返回 ("", 原因)。"""
    info = _pane_info(pane)
    return info["cwd"], info["reason"]
