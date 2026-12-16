"""pane-audit 现役总舵解析与总舵/旧 helm 回收判定。"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ...core.config import is_helm_tab
from ...core.paths import crew_dir as resolve_crew_dir
from .common import (
    EMPTY_PANE_STATUSES,
    HELM_TAB_PREFIX,  # noqa: F401
    OLD_HELM_CLOSEABLE_STATUSES,
    Finding,
    _label,
)


@dataclass(frozen=True)
class HelmContext:
    """现役总舵上下文；current 为空表示无法判定（只报告）。"""

    current: str = ""
    current_pane: str = ""
    current_tab: str = ""
    source: str = "unknown"
    old: str = ""
    old_pane: str = ""
    old_tab: str = ""
    reason: str = ""


def read_handoff(crew_dir: Path | None) -> dict[str, str]:
    """读取 `<crew-dir>/guard.handoff`；缺失/损坏 fail-soft 返回 {}。"""
    if crew_dir is None:
        return {}
    try:
        text = (Path(crew_dir) / "guard.handoff").read_text(encoding="utf-8")
    except OSError:
        return {}
    fields: dict[str, str] = {}
    for line in text.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key:
            fields[key] = value.strip()
    return fields if fields.get("phase") else {}


def load_helm_registry(crew_dir: Path | None) -> list[tuple[str, str, str]]:
    """registry 中 role=helm 条目 → [(startedAt, name, pane)]；损坏 fail-soft。"""
    if crew_dir is None:
        return []
    try:
        data = json.loads(
            (Path(crew_dir) / "dispatch-agents.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    entries: list[tuple[str, str, str]] = []
    for name, info in data.items():
        if not isinstance(info, dict) or info.get("role") != "helm":
            continue
        pane = info.get("pane") or info.get("pane_id") or ""
        entries.append((str(info.get("startedAt") or ""), str(name), str(pane)))
    return entries


def resolve_helm_context(root: str | Path, crew_dir: Path | None = None) -> HelmContext:
    """现役总舵解析优先级：handoff（started/done 的 new；warn 的 old）→ registry
    最新 startedAt → unknown。无法判定时 current 为空（调用方只报告）。"""
    if crew_dir is None:
        try:
            crew_dir = resolve_crew_dir(root)
        except (RuntimeError, OSError):
            crew_dir = None
    handoff = read_handoff(crew_dir)
    phase = handoff.get("phase", "")
    old = handoff.get("old", "")
    old_pane = handoff.get("oldPane", "")
    old_tab = handoff.get("oldTab", "")
    new = handoff.get("new", "")
    result = handoff.get("result", "")
    if phase in ("started", "done") and result == "failed":
        # B-1 / §5.12：失败继任可能已 dispatch start 进 registry，绝不能回退 registry
        # 把它当现役（会把真实现役旧舵 tab 误判为可回收）。现役 unknown，只报告。
        return HelmContext(
            source="unknown",
            old=old, old_pane=old_pane, old_tab=old_tab,
            reason="handoff 上次交接失败（result=failed），现役不确定，只报告",
        )
    if phase in ("started", "done") and new:
        return HelmContext(
            current=new,
            current_pane=handoff.get("newPane", ""),
            current_tab=handoff.get("newTab", ""),
            source="handoff:new",
            old=old, old_pane=old_pane, old_tab=old_tab,
        )
    if phase == "warn" and old:
        return HelmContext(
            current=old,
            current_pane=old_pane,
            current_tab=old_tab,
            source="handoff:old",
            old=old, old_pane=old_pane, old_tab=old_tab,
        )
    entries = load_helm_registry(crew_dir)
    if entries:
        entries.sort(reverse=True)
        latest_started = entries[0][0]
        if sum(1 for entry in entries if entry[0] == latest_started) == 1:
            _started, name, pane = entries[0]
            return HelmContext(
                current=name,
                current_pane=pane,
                source=f"registry:{name}",
                old=old, old_pane=old_pane, old_tab=old_tab,
            )
    return HelmContext(old=old, old_pane=old_pane, old_tab=old_tab)


def _pane_descriptor(pane: dict, agent: dict | None) -> str:
    pane_id = str(pane.get("pane_id") or "?")
    status = str(pane.get("agent_status") or "unknown")
    if agent is not None:
        return (f"{pane_id}[{agent.get('name') or '?'} "
                f"status={agent.get('agent_status') or 'unknown'}]")
    return f"{pane_id}[无 registry status={status}]"


def _helm_tab_summary(
    tab_id: str,
    tab: dict,
    panes_by_tab: dict[str, list[dict]],
    agents_by_pane: dict[str, dict],
) -> str:
    panes = panes_by_tab.get(tab_id, [])
    descriptors = ", ".join(
        _pane_descriptor(pane, agents_by_pane.get(str(pane.get("pane_id") or "")))
        for pane in panes
    ) or "无 pane"
    focused = tab.get("focused")
    focus_text = ("聚焦" if focused is True
                  else "非聚焦" if focused is False else "聚焦未知")
    return f"{tab_id}（{_label(tab)}，{focus_text}）：{descriptors}"


def _helm_tab_reclaimable(  # noqa: C901, PLR0912, PLR0913
    tab_id: str,
    tab: dict,
    panes_by_tab: dict[str, list[dict]],
    agents_by_pane: dict[str, dict],
    whitelist_prefixes: tuple[str, ...],
    probe: Callable[[str], bool | None],
    current_name: str,
    current_workspace: str,
) -> tuple[bool, str]:
    """总舵 tab 回收安全判定（保守）：任一不确定即不关。

    S-3：能定位现役 workspace 时，tab/pane/agent 的 `workspace_id` 必须显式一致；
    缺失即视为无法确认归属，只报告不回收。定位不到 workspace 时零动作。
    """
    if not current_workspace:
        return False, "无法定位现役 workspace"
    if str(tab.get("workspace_id") or "") != current_workspace:
        return False, "tab workspace 缺失或与现役不一致"
    label = str(tab.get("label") or "").strip()
    if label.startswith(whitelist_prefixes):
        return False, "白名单 tab"
    if tab.get("focused") is True:
        return False, "tab 当前聚焦"
    panes = panes_by_tab.get(tab_id, [])
    if not panes:
        if tab.get("focused") is not False:
            return False, "空 tab 聚焦无法判定"
        return True, "空 tab"
    for pane in panes:
        pane_id = str(pane.get("pane_id") or "")
        if not pane_id:
            return False, "pane id 缺失"
        if str(pane.get("workspace_id") or "") != current_workspace:
            return False, f"pane {pane_id} workspace 缺失或与现役不一致"
        focused = pane.get("focused")
        if focused is True:
            return False, f"pane {pane_id} 聚焦"
        if not isinstance(focused, bool) and not isinstance(tab.get("focused"), bool):
            return False, f"pane {pane_id} 聚焦无法判定"
        agent = agents_by_pane.get(pane_id)
        if agent is not None:
            name = str(agent.get("name") or "")
            status = str(agent.get("agent_status") or "")
            if str(agent.get("workspace_id") or "") != current_workspace:
                return False, f"agent {name or pane_id} workspace 缺失或与现役不一致"
            if name and name == current_name:
                return False, f"pane {pane_id} 是现役总舵 {name}"
            # T292：done 是「回合结束未查看」不是进程退出，只报告不回收。
            if status not in OLD_HELM_CLOSEABLE_STATUSES:
                hint = "（done 只报告）" if status == "done" else ""
                return False, f"agent {name or pane_id} 状态 {status or 'unknown'}{hint}"
            continue
        status = str(pane.get("agent_status") or "unknown")
        if status not in EMPTY_PANE_STATUSES:
            return False, f"pane {pane_id} 状态 {status}"
        if pane.get("agent"):
            return False, f"pane {pane_id} 有未进 registry 的 TUI"
        if probe(pane_id) is not True:
            return False, f"pane {pane_id} 空 pane 无法确认"
    return True, ""


def _helm_reclaim_state(
    tab_by_id: dict[str, dict],
    agents: list[dict],
    pane_by_id: dict[str, dict],
    helm_context: HelmContext | None,
) -> tuple[HelmContext, dict[str, dict], str, str, str, str]:
    """解析现役总舵上下文（handoff/registry 字段交叉校正）。"""
    context = helm_context or HelmContext()
    agent_by_name = {
        str(agent.get("name") or ""): agent
        for agent in agents if agent.get("name")
    }
    current_name = context.current
    # 无法判定现役总舵（current 为空）时，pane/tab 字段一律不可信 → 只报告。
    current_pane = context.current_pane if current_name else ""
    current_tab = context.current_tab if current_name else ""
    current_agent = agent_by_name.get(current_name) if current_name else None
    if current_agent is not None:
        current_pane = (str(current_agent.get("pane_id") or current_agent.get("pane")
                            or "") or current_pane)
        tab_from_agent = str(current_agent.get("tab_id") or "")
        if not tab_from_agent and current_pane:
            tab_from_agent = str(
                pane_by_id.get(current_pane, {}).get("tab_id") or "")
        if tab_from_agent:
            current_tab = tab_from_agent
    if current_pane and not current_tab:
        current_tab = str(pane_by_id.get(current_pane, {}).get("tab_id") or "")
    if current_tab and current_tab not in tab_by_id:
        current_tab = ""  # handoff/registry 的 tab 已不存在：以快照为准
    # 跨 workspace 保护（S-3）：能定位现役总舵 workspace 时，只对账显式同
    # workspace 的 tab/pane/agent；缺 workspace_id 的条目只报告、不回收；
    # 定位不到 workspace 时总舵/旧 helm 回收零动作、只报告。显式其它 workspace
    # 的 tab 不报告也不触碰（herdr 列表是全局的，别的项目「总舵」不归本仓处置）。
    current_workspace = ""
    if current_agent is not None:
        current_workspace = str(current_agent.get("workspace_id") or "")
    if not current_workspace and current_pane:
        current_workspace = str(
            pane_by_id.get(current_pane, {}).get("workspace_id") or "")
    if not current_workspace and current_tab:
        current_workspace = str(
            tab_by_id.get(current_tab, {}).get("workspace_id") or "")
    return (context, agent_by_name, current_name, current_pane, current_tab,
            current_workspace)


def _workspace_state(item: dict, current_workspace: str) -> str:
    if not current_workspace:
        return "unknown"
    workspace = str(item.get("workspace_id") or "")
    if not workspace:
        return "missing"
    return "match" if workspace == current_workspace else "other"


def _multiple_helm_tab_findings(  # noqa: PLR0913
    tab_by_id: dict[str, dict],
    panes_by_tab: dict[str, list[dict]],
    agents_by_pane: dict[str, dict],
    helm_labels: tuple[str, ...],
    whitelist_prefixes: tuple[str, ...],
    probe: Callable[[str], bool | None],
    context: HelmContext,
    current_name: str,
    current_tab: str,
    current_workspace: str,
) -> list[Finding]:
    helm_tabs = {
        tab_id: tab for tab_id, tab in tab_by_id.items()
        if is_helm_tab(tab, helm_labels)
        and _workspace_state(tab, current_workspace) != "other"
    }
    findings: list[Finding] = []
    if len(helm_tabs) >= 2:
        summaries = "；".join(
            _helm_tab_summary(tab_id, tab, panes_by_tab, agents_by_pane)
            for tab_id, tab in sorted(helm_tabs.items())
        )
        current_tab_ready = bool(
            current_tab and current_tab in helm_tabs
            and _workspace_state(helm_tabs[current_tab], current_workspace) == "match")
        if current_tab_ready:
            current_summary = _helm_tab_summary(
                current_tab, helm_tabs[current_tab], panes_by_tab, agents_by_pane)
            for tab_id, tab in sorted(helm_tabs.items()):
                if tab_id == current_tab:
                    continue
                state = _workspace_state(tab, current_workspace)
                if state == "missing":
                    safe, reason = False, "tab 缺 workspace_id（无法确认归属）"
                elif state != "match":
                    safe, reason = False, "无法定位现役 workspace"
                else:
                    safe, reason = _helm_tab_reclaimable(
                        tab_id, tab, panes_by_tab, agents_by_pane,
                        whitelist_prefixes, probe, current_name, current_workspace,
                    )
                detail = (f"现役总舵 {current_name or '?'}（{context.source}）在 "
                          f"{current_summary}；本 tab 非现役。全部总舵 tab：{summaries}")
                if safe:
                    findings.append(Finding(
                        "multiple-helm-tabs", tab_id, _label(tab),
                        f"{detail}；判定：可回收（{reason}）", "dispatch-tab",
                        "执行 `python3 scripts/pane-audit.py --apply` 经 dispatch "
                        "关闭旧总舵 tab（保留现役）",
                    ))
                else:
                    findings.append(Finding(
                        "multiple-helm-tabs", tab_id, _label(tab),
                        f"{detail}；判定：仅报告（{reason or '无法确认'}）", None,
                        f"人工确认后关闭：`python3 scripts/dispatch.py tab close "
                        f"--tab {tab_id}`（现役总舵 tab {current_tab} 永不关）",
                    ))
        else:
            findings.append(Finding(
                "multiple-helm-tabs", "helm-tabs", "总舵",
                f"检测到 {len(helm_tabs)} 个总舵 tab，无法确认现役总舵 tab"
                f"（来源 {context.source}"
                f"{'：' + context.reason if context.reason else ''}）；{summaries}",
                None,
                "人工确认现役总舵后关闭旧 tab（`python3 scripts/dispatch.py tab "
                "close --tab <旧tab>`）；handoff/registry 缺失或矛盾时本项只报告",
            ))
    return findings


def _residual_old_helm_finding(  # noqa: C901, PLR0912, PLR0913
    context: HelmContext,
    agent_by_name: dict[str, dict],
    pane_by_id: dict[str, dict],
    tab_by_id: dict[str, dict],
    whitelist_prefixes: tuple[str, ...],
    current_name: str,
    current_pane: str,
    current_tab: str,
    current_workspace: str,
    findings: list[Finding],
) -> Finding | None:
    if not (context.old and context.old != current_name and context.old in agent_by_name):
        return None
    old_agent = agent_by_name[context.old]
    old_pane = (str(old_agent.get("pane_id") or old_agent.get("pane") or "")
                or context.old_pane)
    old_status = str(old_agent.get("agent_status") or "")
    old_pane_entry = pane_by_id.get(old_pane)
    old_tab = (str(old_agent.get("tab_id") or "")
               or str((old_pane_entry or {}).get("tab_id") or "")
               or context.old_tab)
    old_tab_entry = tab_by_id.get(old_tab)
    label = _label(old_tab_entry)
    detail = (f"handoff old={context.old} 仍存在（status="
              f"{old_status or 'unknown'}，pane={old_pane or '未知'}，"
              f"tab={old_tab or '未知'}（{label}））；现役 {current_name or '未知'}")
    covered = any(
        finding.kind == "multiple-helm-tabs" and finding.target == old_tab
        for finding in findings
    )
    if covered:
        return Finding(
            "residual-old-helm", old_pane or context.old, label,
            f"{detail}；由「多个总舵 tab」回收覆盖", None,
            "随旧总舵 tab 一并回收（见上一条告警）",
        )
    safe = True
    reason = ""
    if not current_name:
        safe, reason = False, "无法判定现役总舵"
    elif not current_workspace:
        safe, reason = False, "无法定位现役 workspace（零动作）"
    elif old_status not in OLD_HELM_CLOSEABLE_STATUSES:
        hint = "（done 只报告）" if old_status == "done" else ""
        safe, reason = False, f"agent 状态 {old_status or 'unknown'}{hint}"
    elif not old_pane or not old_pane_entry:
        safe, reason = False, "pane 缺失或无法确认"
    elif old_pane == current_pane:
        safe, reason = False, "pane 是现役总舵"
    elif old_tab and old_tab == current_tab:
        safe, reason = False, "tab 是现役总舵"
    elif old_pane_entry.get("focused") is not False:
        safe, reason = False, "pane 聚焦或聚焦无法判定"
    elif old_tab_entry is None:
        safe, reason = False, "tab 无法确认（白名单/聚焦未知）"
    elif str(old_agent.get("workspace_id") or "") != current_workspace \
            or str(old_pane_entry.get("workspace_id") or "") != current_workspace:
        safe, reason = False, "旧 helm agent/pane workspace 缺失或与现役不一致"
    elif str(old_tab_entry.get("workspace_id") or "") != current_workspace:
        safe, reason = False, "旧 helm tab workspace 缺失或与现役不一致"
    elif str(old_tab_entry.get("label") or "").strip().startswith(
            whitelist_prefixes):
        safe, reason = False, "白名单 tab"
    elif old_tab_entry.get("focused") is True:
        safe, reason = False, "tab 当前聚焦"
    action = "dispatch-pane" if safe else None
    verdict = "可回收" if safe else f"仅报告（{reason or '无法确认'}）"
    next_step = (
        "执行 `python3 scripts/pane-audit.py --apply` 经 dispatch 关闭旧 helm pane"
        if safe else
        "人工确认后关闭：`python3 scripts/dispatch.py pane close --pane "
        f"{old_pane}`（working/blocked/聚焦/白名单不自动关）"
    )
    return Finding(
        "residual-old-helm", old_pane or context.old, label,
        f"{detail}；判定：{verdict}", action, next_step,
    )


def helm_reclaim_findings(  # noqa: PLR0913
    tab_by_id: dict[str, dict],
    panes_by_tab: dict[str, list[dict]],
    agents: list[dict],
    agents_by_pane: dict[str, dict],
    helm_labels: tuple[str, ...],
    whitelist_prefixes: tuple[str, ...],
    probe: Callable[[str], bool | None],
    helm_context: HelmContext | None,
    pane_by_id: dict[str, dict],
) -> list[Finding]:
    """「多个总舵 tab」与「旧 helm 残留」发现（FB-045）。

    - 现役总舵 tab 永不关；无法判定现役 → 全部只报告；
    - 旧总舵 tab 仅在 tab 非聚焦、非白名单、pane 全为空或 registry agent
      idle/closed 时提议 `--apply` 经 dispatch 回收（action=dispatch-tab）；
      done 是回合结束未查看不是进程退出，默认只报告（T292）；
    - 旧 helm agent 残留：仅 idle/closed、非现役 pane/tab、非聚焦、非白名单时
      提议 dispatch pane close（action=dispatch-pane）；done 只报告。
    """
    (context, agent_by_name, current_name, current_pane, current_tab,
     current_workspace) = _helm_reclaim_state(
        tab_by_id, agents, pane_by_id, helm_context)
    findings = _multiple_helm_tab_findings(
        tab_by_id, panes_by_tab, agents_by_pane, helm_labels,
        whitelist_prefixes, probe, context, current_name, current_tab,
        current_workspace)
    residual = _residual_old_helm_finding(
        context, agent_by_name, pane_by_id, tab_by_id, whitelist_prefixes,
        current_name, current_pane, current_tab, current_workspace, findings)
    if residual is not None:
        findings.append(residual)
    return findings
