"""pane-audit 流计划解析、空 pane 探针与完成流回收判定。"""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

from .common import (
    EMPTY_PANE_STATUSES,
    FLOW_PHASE_RE,
    FLOW_STATUS_LINE_RE,
    FLOW_STATUS_VALUE_RE,
    IDLE_AGENT_STATUSES,
    SHELL_PROCESS_NAMES,
    AuditError,
    Finding,
    _label,
    _result,
    herdr_json,
    is_helm_agent,
)


def match_flow(agent_name: str, flows: dict[str, bool]) -> str | None:
    """agent 名按最长前缀归属流 plan（与 guard `_plan_dir_for_task` 同口径）。"""
    if not agent_name:
        return None
    matches = [
        name for name in flows
        if agent_name == name
        or agent_name.startswith(name + "-")
        or agent_name.startswith(name + "/")
    ]
    return max(matches, key=len) if matches else None


def _strip_html_comments(lines: list[str]):
    """逐行产出非 HTML 注释行（与 crew-guard `_strip_comments` 同口径）。"""
    in_comment = False
    for raw in lines:
        line = raw.rstrip()
        if in_comment:
            if "-->" in line:
                in_comment = False
            continue
        if line.strip().startswith("<!--"):
            if "-->" not in line:
                in_comment = True
            continue
        yield line


def parse_flow_statuses(text: str) -> tuple[list[str], list[tuple[int, str]]]:
    """按 `### Phase` 分段解析 `**Status:**`（与 guard `_plan_phase_statuses` 同口径）。

    段内缺失 Status 默认 pending；取值以三值之一开头（允许尾随说明文字，与 guard
    `STATUS_RE` 同口径），非法值（含 `**Status:**` 后缺空格）记入 invalid 列表且该
    Phase 保持 pending；HTML 注释整段跳过。返回 (每段状态列表, [(行号, 原始值)])。
    """
    statuses: list[str] = []
    invalid: list[tuple[int, str]] = []
    in_phase = False
    for line_no, line in enumerate(_strip_html_comments(text.splitlines()), 1):
        if line.startswith("## "):
            in_phase = False
            continue
        if FLOW_PHASE_RE.match(line):
            statuses.append("pending")
            in_phase = True
            continue
        if not in_phase:
            continue
        match = FLOW_STATUS_LINE_RE.search(line)
        if not match:
            continue
        raw_value = match.group(1)
        value = raw_value.strip()
        token = FLOW_STATUS_VALUE_RE.match(value)
        if not raw_value.startswith((" ", "\t")) or token is None:
            invalid.append((line_no, value or "（空）"))
            continue
        normalized = token.group(1)
        statuses[-1] = "in_progress" if normalized.startswith("in") else normalized
    return statuses, invalid


def load_flow_plans(root: str | Path = ".") -> dict[str, bool]:
    """读取 `<root>/.planning/<流>/task_plan.md` 的 Phase Status。

    按 `### Phase` 分段（与 guard 同口径）；至少一个 Phase 且全部为 complete
    才算完成；非法 Status 行 → 该流记 False 并在 stderr 告警；目录缺失、读取
    失败、Status 缺失/损坏一律记 False（不自动回收，宁可不关）。
    """
    try:
        planning = Path(root).expanduser() / ".planning"
        directories = sorted(path for path in planning.iterdir() if path.is_dir())
    except (OSError, RuntimeError):
        return {}
    flows: dict[str, bool] = {}
    for directory in directories:
        plan = directory / "task_plan.md"
        if not plan.is_file():
            continue
        try:
            text = plan.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            flows[directory.name] = False
            continue
        statuses, invalid = parse_flow_statuses(text)
        if invalid:
            detail = "、".join(f"第 {line} 行「{value}」" for line, value in invalid)
            print(
                f"[告警] 流 {directory.name} 的 task_plan.md 存在非法 Status：{detail}；"
                "按未完成处理（不自动回收 tab）",
                file=sys.stderr, flush=True,
            )
        flows[directory.name] = (
            bool(statuses) and not invalid
            and all(status == "complete" for status in statuses)
        )
    return flows


def load_flow_incomplete(root: str | Path = ".") -> dict[str, int]:
    """流名 → 未完成 Phase 数（2.2.31 工单 06 活跃流保护）。

    复用 parse_flow_statuses 口径：Status 缺失/非法该 Phase 按 pending 计；
    无 `### Phase` 的目录不属流 plan、不进返回；读取失败按 1（宁可不关）。
    """
    try:
        planning = Path(root).expanduser() / ".planning"
        directories = sorted(path for path in planning.iterdir() if path.is_dir())
    except (OSError, RuntimeError):
        return {}
    result: dict[str, int] = {}
    for directory in directories:
        plan = directory / "task_plan.md"
        if not plan.is_file():
            continue
        try:
            text = plan.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            result[directory.name] = 1
            continue
        statuses, _invalid = parse_flow_statuses(text)
        if statuses:
            result[directory.name] = sum(1 for s in statuses if s != "complete")
    return result


def flow_active_finding(
    tab: dict,
    tab_id: str,
    tab_agents: list[dict],
    incomplete: dict[str, int],
) -> Finding | None:
    """活跃流保护（2.2.31 工单 06 / FB-061）：tab 归属未完成流 → 只报告不自动关闭。

    归属：tab label 与 tab 内 agent 名按最长前缀归属流（match_flow 同口径）；
    任一候选归属的流未完成 Phase 数 > 0 即命中——无论 agent idle/done、pane 是否
    为空，阻断 empty-tab / 完成流回收等全部自动关闭路径。完成流（未完成数 0）与
    无归属 tab → None（走既有口径）。
    """
    if not incomplete:
        return None
    candidates = [_label(tab)]
    candidates.extend(str(agent.get("name") or "") for agent in tab_agents)
    matched: dict[str, int] = {}
    for name in candidates:
        flow = match_flow(name, incomplete)
        if flow and incomplete[flow] > 0:
            matched[flow] = incomplete[flow]
    if not matched:
        return None
    detail = "、".join(
        f"{flow}（未完成 {count} Phase）" for flow, count in sorted(matched.items()))
    return Finding(
        "flow-active-tab", tab_id, _label(tab),
        f"归属活跃流：{detail}；只报告不自动关闭（FB-061）", None,
        "流收口（全部 Phase complete）后由 pane-audit 自动回收，"
        "或人工确认后关闭："
        f"`python3 scripts/dispatch.py tab close --tab {tab_id}`",
    )


def _argv_of(process: dict) -> list[str] | None:
    """取进程 argv（herdr 真实结构带 argv；缺失/非法返回 None）。"""
    argv = process.get("argv")
    if isinstance(argv, list) and argv:
        return [str(item) for item in argv]
    cmdline = process.get("cmdline")
    if isinstance(cmdline, str) and cmdline.strip():
        return cmdline.split()
    return None


def _shell_argv_interactive(process: dict) -> bool | None:
    """argv 判交互 shell：True=无可执行脚本/命令参数；False=在跑脚本/命令；
    None=argv 缺失无法确认（按不可判定处理，只报告）。"""
    argv = _argv_of(process)
    if not argv:
        return None
    for arg in argv[1:]:
        if not arg.startswith("-"):
            return False  # 脚本路径/命令参数：非空闲交互 shell
        if "c" in arg[1:]:
            return False  # -c/-lc 等命令字符串：非交互
    return True


def _process_pid(process: dict) -> int | None:
    try:
        return int(process.get("pid"))
    except (TypeError, ValueError):
        return None


def probe_empty_pane(pane_id: str) -> bool | None:  # noqa: C901, PLR0912
    """用 `herdr pane process-info` 判定 pane 是否空闲交互 shell。

    True=前台进程组组长是 shell 且 argv 无脚本/命令参数（明确空）；
    False=前台是其它进程或在跑脚本的 shell（非空）；
    None=取数/解析失败或无法确认（只报告，不关闭）。
    """
    try:
        payload = herdr_json(["pane", "process-info", "--pane", pane_id])
    except AuditError:
        return None
    info = _result(payload).get("process_info")
    if not isinstance(info, dict):
        return None
    processes = info.get("foreground_processes")
    if not isinstance(processes, list) or not processes:
        return None
    parsed: list[tuple[dict, int | None, str]] = []
    for process in processes:
        if not isinstance(process, dict):
            return None
        name = Path(str(process.get("name") or "")).name.lower()
        parsed.append((process, _process_pid(process), name))
    if not any(name in SHELL_PROCESS_NAMES for _proc, _pid, name in parsed):
        return False  # 前台无 shell：明确非空
    pgid_raw = info.get("foreground_process_group_id")
    shell_pid = info.get("shell_pid")
    target: dict | None = None
    if pgid_raw is not None:
        try:
            pgid = int(pgid_raw)
        except (TypeError, ValueError):
            return None
        leader = next((proc for proc, pid, _name in parsed if pid == pgid), None)
        if leader is None:
            return None  # 进程组组长不在前台列表：无法确认
        name = Path(str(leader.get("name") or "")).name.lower()
        if name not in SHELL_PROCESS_NAMES:
            return False  # 前台组长是非 shell 进程：明确非空
        target = leader
    elif shell_pid is not None:
        try:
            shell_pid_int = int(shell_pid)
        except (TypeError, ValueError):
            return None
        target = next((proc for proc, pid, _name in parsed if pid == shell_pid_int), None)
        if target is None:
            return None
    else:
        # 无进程组信息：只有前台唯一进程是 shell 时才继续判 argv
        if len(parsed) != 1:
            return None
        target = parsed[0][0]
    return _shell_argv_interactive(target)


def flow_reclaim_finding(  # noqa: C901, PLR0913
    tab: dict,
    tab_id: str,
    tab_panes: list[dict],
    tab_agents: list[dict],
    agents_by_pane: dict[str, dict],
    flows: dict[str, bool],
    probe: Callable[[str], bool | None],
) -> Finding | None:
    """完成流回收：全部 Phase complete 且 tab 内 agent 全 idle/done、无其它活物。

    保守口径：无 agent、agent 无法归属流、任一归属流未完成、存在 working/blocked/
    无法确认的 pane、helm agent —— 任一命中即不回收（返回 None）。
    当前聚焦 tab 只报告（action=None），避免把 Captain 正在看的窗口关掉。
    """
    if not flows or not tab_agents or not tab_panes:
        return None
    if any(is_helm_agent(agent) for agent in tab_agents):
        return None
    if any(str(agent.get("agent_status") or "") not in IDLE_AGENT_STATUSES
           for agent in tab_agents):
        return None
    matched: set[str] = set()
    for agent in tab_agents:
        flow = match_flow(str(agent.get("name") or ""), flows)
        if flow is None:
            return None  # 有工位无法归属流：不确定，不回收
        matched.add(flow)
    if any(not flows[flow] for flow in matched):
        return None
    for pane in tab_panes:
        pane_id = str(pane.get("pane_id") or "")
        if pane_id in agents_by_pane:
            continue
        if str(pane.get("agent_status") or "unknown") not in EMPTY_PANE_STATUSES:
            return None  # working/blocked/其他状态：可能有活物，不回收
        if pane.get("agent"):
            return None  # 未进 registry 的 TUI：不确定，不回收
        if probe(pane_id) is not True:
            return None  # 非明确空 pane：不回收
    label = _label(tab)
    detail = (f"流 plan 全部 Phase complete（{', '.join(sorted(matched))}），"
              f"{len(tab_agents)} 个 agent 均 idle/done")
    if tab.get("focused") is True:
        return Finding(
            "flow-complete-tab", tab_id, label, f"{detail}；tab 当前聚焦，仅报告",
            None,
            "确认无在看在用后关闭："
            f"`python3 scripts/dispatch.py tab close --tab {tab_id}`",
        )
    return Finding(
        "flow-complete-tab", tab_id, label, detail, "tab",
        "执行 `python3 scripts/pane-audit.py --apply` 自动回收该 tab",
    )
