"""组合输出与 runtime 投递（qoder/opencode/claude）及最小首注入。"""

from __future__ import annotations

import argparse
import unicodedata
from pathlib import Path

from ..core.paths import CrewPathsError, crew_dir
from .base import (
    CLAUDE_FIRST_INJECT_TEMPLATE,
    CLAUDE_PERMISSION_MODE_ALIASES,
    HERDR_LOCKED_TIMEOUT,
    QODER_INLINE_PROMPT_MAX_BYTES,
    DispatchError,
    append_log,
    composed_agent_rel,
    parse_list,
    print_json,
    utc_now,
)
from .compose import ComposeOutcome, build_compose
from .herdr import (
    pane_output_summary,
    run_herdr,
    sender_agent_name,
    wait_pane_ready,
)
from .prompt_queue import message_digest


def print_runtime_resolution_human(report: dict) -> None:
    source = report.get("runtimeResolvedFrom")
    if source == "flag":
        print("runtime 来源：--runtime 显式指定")
    elif source == "single-runtime":
        print("runtime 来源：仅一套 runtime 存在该角色（未指定 --runtime）")
    elif source == "registry":
        print("runtime 自动解析：registry（未指定 --runtime，配置未指定 backend，"
              "按注册表最新启动记录）")
    elif isinstance(source, str) and source.startswith("config:roles."):
        print(f"runtime 自动解析：{source}（未指定 --runtime，按 agents.roles 配置 backend）")
    elif source == "config:default":
        print("runtime 自动解析：config:default（未指定 --runtime，"
              "按 agents.default 配置 backend）")



def print_compose_human(report: dict) -> None:
    print(f"组合角色：{report['role']}（{report['runtime']}，delivery={report['delivery']}）")
    print_runtime_resolution_human(report)
    if report["baseSource"]:
        print(f"基类：{report['baseSource']} sha256={report['baseSha256']}")
    print(f"项目覆盖：{report['overlayPath']} sha256={report['overlaySha256']}")
    print(f"组合 sha256：{report['composedSha256']}")
    print(f"base 标题：{', '.join(report['baseHeadings'])}")
    print(f"追加标题：{', '.join(report['appendedHeadings'])}")
    print(f"组合 gates：{report['composedGates']}")
    if report["duplicateHeadings"]:
        print(f"重复标题（H2–H6）：{report['duplicateHeadings']}")
    for warning in report.get("warnings", []):
        print(f"[警告] {warning}")
    if report["protectedHeadingConflicts"]:
        print(f"受保护标题冲突：{report['protectedHeadingConflicts']}")
    for error in report["errors"]:
        print(f"[拒绝] {error}")



def cmd_compose(args: argparse.Namespace, root: Path) -> int:
    outcome = build_compose(root, args.role, args.runtime)
    if args.json:
        print_json(outcome.report)
    else:
        print_compose_human(outcome.report)
    return 0 if outcome.ok else 1



def _log_first_inject(root: Path, name: str, role_id: str, runtime: str,
                      digest: str | None = None) -> None:
    """T143：首注入标记行（guard 据此切新判据；claude 额外带 digest 对账）。"""
    row = {
        "ts": utc_now(),
        "action": "prompt",
        "agent": name,
        "role": role_id,
        "runtime": runtime,
        "delivery": "composed-agent",
        "focus": "first-inject",
        "kind": "first-report",
        "sender": sender_agent_name(),
        "task": None,
        "result": "ok",
    }
    if digest:
        row["message_digest"] = digest
    append_log(root, row)



def _append_system_prompt(outcome: ComposeOutcome) -> str:
    """qoder 内联角色提示：已装配的技能基类 + 项目扩展正文（不再指错文件）。"""
    return f"【角色定义（技能基类+项目扩展装配如下）】\n\n{outcome.composed_body}"



def _herdr_safe_agent_arg(text: str) -> str:
    """T280：herdr 0.9.5 AGENT_ARG 拒绝控制字符（Unicode Cc：换行/CR/制表/
    C0/C1/DEL → invalid_agent_argument）；替换为空格折叠单行，其余内容原样保留。"""
    return "".join(
        " " if unicodedata.category(ch) == "Cc" else ch for ch in text)



def _qoder_agent_arg(outcome: ComposeOutcome) -> str:
    """T280：qoder 内联角色参数——单行化 + 非空/长度 fail-loud 校验。"""
    prompt = _herdr_safe_agent_arg(_append_system_prompt(outcome))
    if not prompt.strip():
        raise DispatchError(
            "qoder 内联角色提示为空（角色指针与组合正文均无有效内容）；"
            "先运行 init --yes 或检查 .crew/agents 角色文件后重试")
    size = len(prompt.encode("utf-8"))
    if size > QODER_INLINE_PROMPT_MAX_BYTES:
        raise DispatchError(
            f"qoder 内联角色提示过长（{size} 字节 > {QODER_INLINE_PROMPT_MAX_BYTES} 上限）；"
            "herdr AGENT_ARG 长度有限，请精简 .crew/agents/<role>.md 项目覆盖层"
            "或角色正文后重试")
    return prompt



def _pane_start_hint(pane: str) -> str:
    summary = pane_output_summary(pane)
    return (
        f"；pane 可见输出摘要：{summary or '（空/不可读）'}"
        "；下一步：若摘要为 shell 交互提示（如 oh-my-zsh 更新 [Y/n]）或认证提示，"
        "先人工处理提示/关闭 oh-my-zsh 自动更新，确认 shell 提示符就绪后重试；"
        "可调大 dispatch.paneReadyTimeoutMs 或 CREW_PANE_READY_TIMEOUT_MS；"
        "不要立即重复 start")


def _start_failure_error(name: str, pane: str, exc: DispatchError) -> DispatchError:
    """T337：agent start 超时/失败附 pane 可见输出摘要与可执行下一步。"""
    detail = str(exc)
    tail = detail.rsplit("\n", 1)[-1].strip()[:300]
    if ('"code":"timeout"' in detail
            or "timed out waiting for agent startup" in detail):
        head = f"{name} 启动超时（herdr agent start timeout）：pane shell/session 可能未就绪"
    else:
        head = f"{name} 启动失败（herdr agent start）"
    return DispatchError(
        f"{head}{_pane_start_hint(pane)}；herdr 返回：{tail}", exc.code)


def _qoder_start_error(name: str, exc: DispatchError,
                       pane: str = "") -> DispatchError:
    """T280/T337：herdr agent start 编码拒绝/启动超时 fail-loud 可执行提示。"""
    detail = str(exc)
    tail = detail.rsplit("\n", 1)[-1].strip()[:300]
    if "invalid_agent_argument" in detail:
        return DispatchError(
            f"{name} 启动被 herdr 拒绝内联角色参数（invalid_agent_argument）："
            "已做控制字符单行化仍失败；下一步：核对 `herdr --version`（需 ≥0.9.5），"
            "检查参数是否含新增不可编码字符或超长，记录 herdr 返回后反馈。"
            f"{_pane_start_hint(pane)}；herdr 返回：{tail}", exc.code)
    if ('"code":"timeout"' in detail
            or "timed out waiting for agent startup" in detail):
        return DispatchError(
            f"{name} 启动超时（herdr agent start timeout）：pane shell/session 可能未就绪；"
            f"下一步：确认 pane 可见 shell 已就绪{_pane_start_hint(pane)}；"
            f"herdr 返回：{tail}", exc.code)
    return _start_failure_error(name, pane, exc)



def deliver_qoder(outcome: ComposeOutcome, name: str, pane: str,  # noqa: PLR0913
                  run_dir: Path, permission_mode: str | None,
                  model: str | None = None) -> dict:
    # T249：不再依赖 `.qoder/agents/crew*` 注册文件；角色基类+项目扩展经
    # --append-system-prompt 内联注入，首注入给最小入口（crew read role）。
    # T280：AGENT_ARG 安全单行化 + start 前 pane shell 就绪等待（herdr 0.9.5）。
    _ = run_dir
    agent_rel = composed_agent_rel("qoder", outcome.role_id)
    agent_path = outcome.root / agent_rel
    if not agent_path.is_file():
        raise DispatchError(
            f"角色文件缺失：{agent_rel.as_posix()}；先运行 init --yes 或 upgrade --apply")
    argv = [
        "herdr", "agent", "start", name,
        "--kind", "qodercli",
        "--pane", pane,
        "--",
        "--append-system-prompt", _qoder_agent_arg(outcome),
    ]
    for tool in outcome.disallowed_tools:
        argv.extend(["--disallowed-tools", tool])
    if model:
        argv.extend(["-m", model])
    if permission_mode:
        argv.extend(["--permission-mode", permission_mode])
    argv.extend(["--name", name])
    wait_pane_ready(pane, outcome.root)
    try:
        run_herdr(argv, timeout=HERDR_LOCKED_TIMEOUT)
    except DispatchError as exc:
        raise _qoder_start_error(name, exc, pane) from exc
    first_message = _build_first_message(outcome.root, name, outcome.role_id)
    try:
        run_herdr(["herdr", "agent", "prompt", name, first_message],
                  timeout=HERDR_LOCKED_TIMEOUT)
    except DispatchError as exc:
        raise DispatchError(
            f"{name} 已启动但首注入失败：{exc}；人工补注入：herdr agent prompt {name} "
            f"'先跑 crew read role {outcome.role_id} 取组合角色并按其履职'") from exc
    _log_first_inject(outcome.root, name, outcome.role_id, "qoder",
                      message_digest(first_message))
    return {
        "delivery": "inline-role",
        "roleFile": agent_rel.as_posix(),
        "composedPath": str(agent_path),
        "agentFile": str(agent_path),
        "firstInject": agent_rel.as_posix(),
    }



def deliver_opencode(outcome: ComposeOutcome, name: str, pane: str, run_dir: Path,
                     model: str | None = None) -> dict:
    # T249：不生成 `.opencode/agent/crew-*.md` 角色文件。opencode CLI 仍强制
    # 按名字发现 agent，边界：在 `.crew/runtime/opencode/agents/` 生成仅含指针
    # 的注册 shim（不复制角色正文），项目根 `.crew/agents/<role>.md` 唯一真源。
    _ = run_dir
    agent_rel = composed_agent_rel("opencode", outcome.role_id)
    agent_path = outcome.root / agent_rel
    if not agent_path.is_file():
        raise DispatchError(
            f"角色文件缺失：{agent_rel.as_posix()}；先运行 init --yes 或 upgrade --apply")
    try:
        runtime_root = crew_dir(outcome.root)
    except CrewPathsError as exc:
        raise DispatchError(f"运行时目录解析失败：{exc}", 3) from exc
    shim = runtime_root / "opencode" / "agents" / f"crew-{outcome.role_id}.md"
    shim.parent.mkdir(parents=True, exist_ok=True)
    shim_text = (
        "---\n"
        f"description: {outcome.role_id}（注册 shim；角色入口 `crew read role "
        f"{outcome.role_id} --runtime opencode`）\n"
        "mode: primary\n"
        "---\n"
        f"先跑 `crew read role {outcome.role_id} --runtime opencode` 取组合角色"
        "（基类+项目扩展）；工单随后续消息投递，收到后执行。\n"
    )
    shim.write_text(shim_text, encoding="utf-8")
    wait_pane_ready(pane, outcome.root)
    try:
        run_herdr([
            "herdr", "agent", "start", name,
            "--kind", "opencode",
            "--pane", pane,
            "--",
            "--agent", f"crew-{outcome.role_id}",
            *(["-m", model] if model else []),
        ], timeout=HERDR_LOCKED_TIMEOUT)  # 工单 08 建议 4：持锁上界
    except DispatchError as exc:
        raise _start_failure_error(name, pane, exc) from exc
    first_message = _build_first_message(outcome.root, name, outcome.role_id)
    try:
        run_herdr(["herdr", "agent", "prompt", name, first_message],
                  timeout=HERDR_LOCKED_TIMEOUT)
    except DispatchError as exc:
        raise DispatchError(
            f"{name} 已启动但首注入失败：{exc}；人工补注入：herdr agent prompt {name} "
            f"'先跑 crew read role {outcome.role_id} 取组合角色并按其履职'") from exc
    _log_first_inject(outcome.root, name, outcome.role_id, "opencode",
                      message_digest(first_message))
    return {
        "delivery": "single-role",
        "roleFile": agent_rel.as_posix(),
        "composedPath": str(agent_path),
        "agentFile": str(agent_path),
        "registrationShim": shim.relative_to(outcome.root).as_posix(),
    }



def _build_first_message(root: Path, name: str, role: str) -> str:
    """T329：所有 runtime 共用的最小首注入（身份 + 角色入口 + 工单后续投递）。"""
    _ = root
    return CLAUDE_FIRST_INJECT_TEMPLATE.format(name=name, role=role)



def deliver_claude(outcome: ComposeOutcome, name: str, pane: str,  # noqa: PLR0913
                   run_dir: Path, permission_mode: str | None,
                   model: str | None = None) -> dict:
    """claude 交互工位交付：herdr `--kind claude` 启动 + 最小首注入
    （身份 + `crew read role <role>` 入口；工单随后续消息投递）。

    首注入不查聚焦/审批守卫：工位为 dispatch 刚创建的新 pane（不聚焦），
    新工位不存在审批对话框；注入失败不回滚启动（agent 已在运行），显式报错
    给出人工补注入命令（不静默）。"""
    # T242/T249：不写快照/runtime 组合产物；唯一角色源 `.crew/agents/<role>.md`。
    _ = run_dir
    agent_rel = composed_agent_rel("claude", outcome.role_id)
    agent_path = outcome.root / agent_rel
    if not agent_path.is_file():
        raise DispatchError(
            f"角色文件缺失：{agent_rel.as_posix()}；先运行 init --yes 或 upgrade --apply")
    argv = [
        "herdr", "agent", "start", name,
        "--kind", "claude",
        "--pane", pane,
    ]
    tail: list[str] = []
    # T154 工具层：把角色 frontmatter 的 disallowedTools 真正下发到交互工位
    # （首注入只给最小入口，frontmatter 本身不生效）。
    disallowed = parse_list(
        getattr(outcome, "base_frontmatter", None) or {}, "disallowedTools")
    # T154：非总舵角色工具层兜底——自定义角色即使未声明也禁用交互式选择框。
    if outcome.role_id != "helm" and "AskUserQuestion" not in disallowed:
        disallowed.append("AskUserQuestion")
    if disallowed:
        tail.extend(["--disallowedTools", *disallowed])
    mode = (permission_mode or "").strip()
    if mode:
        tail.extend(["--permission-mode",
                     CLAUDE_PERMISSION_MODE_ALIASES.get(mode, mode)])
    if model:
        tail.extend(["--model", model])
    if tail:
        argv.extend(["--"] + tail)
    wait_pane_ready(pane, outcome.root)
    try:
        run_herdr(argv, timeout=HERDR_LOCKED_TIMEOUT)  # 工单 08 建议 4：持锁上界
    except DispatchError as exc:
        raise _start_failure_error(name, pane, exc) from exc
    first_message = _build_first_message(outcome.root, name, outcome.role_id)
    try:
        run_herdr(["herdr", "agent", "prompt", name, first_message],
                  timeout=HERDR_LOCKED_TIMEOUT)
    except DispatchError:
        raise DispatchError(  # noqa: B904
            f"{name} 已启动但首注入失败（herdr prompt 失败）；人工补注入："
            f"herdr agent prompt {name} '先跑 crew read role "
            f"{outcome.role_id} 取组合角色并按其履职'")
    # T135/P2-3：首注入也记 digest，供队列 flush 跨渠道对账（不只认 _prompt_deliver）。
    # T143：kind=first-report 为首报识别标记（新旧判据切换）。
    _log_first_inject(outcome.root, name, outcome.role_id, "claude",
                      message_digest(first_message))
    # T139：排队工单一律等首报后由 guard `prompt --flush` 重投，不在启动路径
    # 直投——启动直投会绕过首报/聚焦/审批门，且无锁读改写会吞并发 enqueue。
    return {
        "delivery": "single-role",
        "roleFile": agent_rel.as_posix(),
        "composedPath": str(agent_path),
        "agentFile": str(agent_path),
        "firstInject": agent_rel.as_posix(),
    }



def resolve_permission_mode(config: dict, explicit: str | None) -> tuple[str, str]:
    """qoder/claude 权限模式解析：显式 > 配置 agents.permissionMode > 空（通道默认）。

    2.2.32/T76/C2 起 dispatch start 拒绝手传 --permission-mode（cmd_start 入口
    rc=2），explicit 实参恒为 None——保留参数仅供既有调用方/测试直调。"""
    explicit = (explicit or "").strip()
    if explicit:
        return explicit, "explicit"
    agents = config.get("agents")
    if isinstance(agents, dict):
        configured = agents.get("permissionMode")
        if isinstance(configured, str) and configured.strip():
            return configured.strip(), "config-default"
    return "", ""



def _model_entry_backend(entry: dict) -> str:
    backend = entry.get("backend") if isinstance(entry, dict) else None
    return backend.strip().lower() if isinstance(backend, str) else ""


def _model_entry_applicable(entry: dict, runtime: str | None) -> bool:
    """T275/FB-158：显式/实际 runtime 与条目声明 backend 不一致则不适用。"""
    if not runtime:
        return True
    backend = _model_entry_backend(entry)
    return not backend or backend == runtime.strip().lower()


def _resolve_model_candidate(entry: object, source: str,
                             runtime: str | None,
                             skipped: list[str]) -> tuple[str, str] | None:
    """取单个候选条目的 model；backend 与 runtime 不符时记 skipped 返回 None。"""
    if not isinstance(entry, dict) or not isinstance(entry.get("model"), str):
        return None
    model = entry["model"].strip()
    if not model:
        return None
    if _model_entry_applicable(entry, runtime):
        return model, source
    skipped.append(f"{source}:{_model_entry_backend(entry)}!={runtime}")
    return None


def resolve_model_from_config(config: dict, role: str,
                              runtime: str | None = None,
                              explicit: str | None = None) -> tuple[str, str]:
    """模型按 agents 配置级联解析并感知 runtime/backend 兼容（T275/FB-158）。

    优先级：显式 model（若给） > `agents.roles.<role>` > `agents.default`；
    候选条目的 backend 若显式声明且与 runtime 不一致则跳过（不下发另一
    backend 的模型），无适用模型返回空串（通道默认，不传 --model/-m）。
    `modelSource` 明确标注 `explicit` / `roles.<role>` / `default` /
    `backend-mismatch(...)` / 回落来源。未传 runtime 时保持旧级联口径。
    """
    explicit_model = explicit.strip() if isinstance(explicit, str) else ""
    if explicit_model:
        return explicit_model, "explicit"
    agents = config.get("agents")
    if not isinstance(agents, dict):
        return "", "default"
    skipped: list[str] = []
    roles = agents.get("roles")
    entry = roles.get(role) if isinstance(roles, dict) else None
    hit = _resolve_model_candidate(entry, f"roles.{role}", runtime, skipped)
    if hit is not None:
        return hit
    hit = _resolve_model_candidate(
        agents.get("default"), "default", runtime, skipped)
    if hit is not None:
        model, source = hit
        if skipped:
            source += f"(skip {','.join(skipped)})"
        return model, source
    if skipped:
        return "", f"backend-mismatch({','.join(skipped)})"
    return "", "default"
