#!/usr/bin/env python3
"""crew-reaper 对账编排层：workspace 收窄、pane/tab 安全判定与动作排序（T167）。

纯编排：给定 snapshot/registry/handoff，产出 `Report`（含 plan 的 actions），
不取数、不执行关闭。关闭动作最终由执行层经 dispatch.py 落地。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.dont_write_bytecode = True  # 不在项目 scripts/ 留 __pycache__
sys.path.insert(0, str(Path(__file__).resolve().parent))

from crew_reaper_common import pa  # noqa: E402
from crew_reaper_helm import (  # noqa: E402
    CurrentHelm, resolve_current_helm, stale_helm_names,
)


@dataclass
class HelmTabView:
    tab_id: str
    label: str
    pane_count: int
    agents: list[dict]
    decision: str = "report"  # keep / close / report / skip
    reason: str = ""


@dataclass
class OldHelmFinding:
    name: str
    pane: str
    tab: str
    agent_status: str
    decision: str = "report"  # keep / close / report / skip
    reason: str = ""


@dataclass
class Action:
    action: str  # "pane close" / "tab close"
    target: str
    reason: str
    tab: str = ""  # pane 动作所属 tab（tab 动作为空）
    status: str = "planned"  # would_close / closed / failed / skipped


@dataclass
class Report:
    current: CurrentHelm
    helm_tabs: list[HelmTabView] = field(default_factory=list)
    old_helm: list[OldHelmFinding] = field(default_factory=list)
    actions: list[Action] = field(default_factory=list)
    workspace_note: str = ""


def _tab_focused(tab: dict | None, tab_panes: list[dict]) -> bool:
    if (tab or {}).get("focused") is True:
        return True
    return any(pane.get("focused") is True for pane in tab_panes)


def _pane_closeable(
    pane: dict, agent: dict | None, probe,
) -> tuple[bool, str]:
    """单个 pane 是否可安全关闭：registry agent 只认 idle/done，空 pane 需探针确认。"""
    pane_id = str(pane.get("pane_id") or "")
    if agent is not None:
        name = str(agent.get("name") or "?")
        status = str(agent.get("agent_status") or "")
        if status in pa.IDLE_AGENT_STATUSES:
            return True, f"registry agent {name} {status}"
        return False, f"agent {name} 状态 {status or 'unknown'}"
    if pane.get("agent"):
        return False, "pane 内有未进 registry 的 TUI"
    status = str(pane.get("agent_status") or "")
    if status not in pa.EMPTY_PANE_STATUSES:
        return False, f"pane 状态 {status or 'unknown'}"
    if probe is None:
        return False, "无 registry pane 需 process-info 确认空闲 shell（当前未确认）"
    try:
        confirmed = probe(pane_id)
    except Exception as exc:  # noqa: BLE001 - 探针异常按无法确认（只报告）
        return False, f"process-info 探针异常（{type(exc).__name__}）"
    if confirmed is True:
        return True, "process-info 确认空闲交互 shell"
    if confirmed is False:
        return False, "process-info 显示前台非空闲 shell"
    return False, "process-info 无法确认空闲 shell"


def _pane_group_closeable(
    tab_panes: list[dict], agents_by_pane: dict[str, dict], probe,
) -> tuple[bool, list[str]]:
    problems: list[str] = []
    for pane in sorted(tab_panes, key=lambda item: str(item.get("pane_id") or "")):
        pane_id = str(pane.get("pane_id") or "")
        if not pane_id:
            problems.append("存在缺 pane_id 的 pane")
            continue
        ok, reason = _pane_closeable(pane, agents_by_pane.get(pane_id), probe)
        if not ok:
            problems.append(f"{pane_id}: {reason}")
    return not problems, problems


def _current_workspace(current: CurrentHelm, snapshot: dict) -> str:
    """现役总舵所在 workspace；解析不到返回空串（fixture/数据缺失时不做收窄）。"""
    tabs_by_id = {
        str(tab.get("tab_id")): tab for tab in snapshot.get("tabs") or []
        if tab.get("tab_id")
    }
    panes_by_id = {
        str(pane.get("pane_id")): pane for pane in snapshot.get("panes") or []
        if pane.get("pane_id")
    }
    agents_by_pane: dict[str, dict] = {}
    agents_by_name: dict[str, list[dict]] = {}
    for agent in snapshot.get("agents") or []:
        pane_id = str(agent.get("pane_id") or "")
        if pane_id and pane_id not in agents_by_pane:
            agents_by_pane[pane_id] = agent
        name = str(agent.get("name") or "")
        if name:
            agents_by_name.setdefault(name, []).append(agent)
    if current.tab:
        workspace = str((tabs_by_id.get(current.tab) or {}).get("workspace_id") or "")
        if workspace:
            return workspace
    if current.pane:
        workspace = str((panes_by_id.get(current.pane) or {}).get("workspace_id") or "")
        if workspace:
            return workspace
        workspace = str((agents_by_pane.get(current.pane) or {}).get("workspace_id") or "")
        if workspace:
            return workspace
    if current.agent:
        for agent in agents_by_name.get(current.agent, []):
            workspace = str(agent.get("workspace_id") or "")
            if workspace:
                return workspace
    return ""


def _filter_workspace(
    snapshot: dict,
    current: CurrentHelm,
) -> tuple[list[dict], list[dict], list[dict], str]:
    tabs = snapshot.get("tabs") or []
    panes = snapshot.get("panes") or []
    agents = snapshot.get("agents") or []
    # herdr 列表是全局的：能定位现役 workspace 时只对账该 workspace，绝不跨项目关窗口。
    # 定位不到 workspace（快照/字段缺失）时同样零关闭：无法证明哪些 tab 属于本项目。
    workspace = _current_workspace(current, snapshot)
    if workspace:
        tabs = [
            tab for tab in tabs
            if str(tab.get("workspace_id") or "") == workspace
        ]
        allowed_tab_ids = {str(tab.get("tab_id")) for tab in tabs if tab.get("tab_id")}
        panes = [
            pane for pane in panes
            if str(pane.get("tab_id") or "") in allowed_tab_ids
        ]
        allowed_pane_ids = {
            str(pane.get("pane_id")) for pane in panes if pane.get("pane_id")
        }
        agents = [
            agent for agent in agents
            if str(agent.get("tab_id") or "") in allowed_tab_ids
            or str(agent.get("pane_id") or "") in allowed_pane_ids
        ]
    return tabs, panes, agents, workspace


def _reconcile_indexes(
    tabs: list[dict], panes: list[dict], agents: list[dict],
) -> tuple[dict[str, dict], dict[str, dict], dict[str, list[dict]],
           dict[str, dict], dict[str, list[dict]]]:
    tab_by_id = {
        str(tab.get("tab_id")): tab for tab in tabs if tab.get("tab_id")
    }
    pane_by_id = {
        str(pane.get("pane_id")): pane for pane in panes if pane.get("pane_id")
    }
    panes_by_tab: dict[str, list[dict]] = {}
    for pane in panes:
        pane_id = str(pane.get("pane_id") or "")
        if pane_id:
            panes_by_tab.setdefault(str(pane.get("tab_id") or ""), []).append(pane)
    agents_by_pane: dict[str, dict] = {}
    agents_by_name: dict[str, list[dict]] = {}
    for agent in agents:
        pane_id = str(agent.get("pane_id") or "")
        if pane_id and pane_id not in agents_by_pane:
            agents_by_pane[pane_id] = agent
        name = str(agent.get("name") or "")
        if name:
            agents_by_name.setdefault(name, []).append(agent)
    return tab_by_id, pane_by_id, panes_by_tab, agents_by_pane, agents_by_name


def _reconcile_helm_tabs(
    report: Report,
    tabs: list[dict],
    tab_by_id: dict[str, dict],
    panes_by_tab: dict[str, list[dict]],
    agents_by_pane: dict[str, dict],
    current: CurrentHelm,
    unknown: bool,
    workspace: str,
    whitelist_prefixes: tuple[str, ...],
    helm_labels: tuple[str, ...],
    empty_probe,
    actions: list[Action],
    planned_panes: set[str],
) -> tuple[dict[str, str], dict[str, str]]:
    tab_candidates: dict[str, str] = {}
    protected_tabs: dict[str, str] = {}
    helm_tab_ids = sorted(
        str(tab.get("tab_id")) for tab in tabs
        if tab.get("tab_id") and pa.is_helm_tab(tab, helm_labels)
    )
    for tab_id in helm_tab_ids:
        tab = tab_by_id[tab_id]
        label = str(tab.get("label") or "").strip()
        tab_panes = panes_by_tab.get(tab_id, [])
        tab_pane_ids = [
            str(pane.get("pane_id")) for pane in tab_panes if pane.get("pane_id")
        ]
        view_agents = []
        for pane in tab_panes:
            pane_id = str(pane.get("pane_id") or "")
            agent = agents_by_pane.get(pane_id)
            if agent is not None:
                view_agents.append({
                    "name": str(agent.get("name") or ""),
                    "pane": pane_id,
                    "agent_status": str(agent.get("agent_status") or ""),
                })
        view = HelmTabView(tab_id, label or "-", len(tab_panes), view_agents)
        report.helm_tabs.append(view)

        if tab_id == current.tab or (current.pane and current.pane in tab_pane_ids):
            view.decision = "keep"
            view.reason = "现役总舵 tab（永不关闭）"
            protected_tabs[tab_id] = view.reason
            continue
        if label.startswith(whitelist_prefixes):
            view.decision = "skip"
            view.reason = "白名单前缀，整体跳过"
            protected_tabs[tab_id] = view.reason
            continue
        if unknown:
            # T204-B：unknown 不再整段跳过；tab 只报告，但已关闭（done/closed）
            # 的旧 helm agent 仍由 _reconcile_old_helm 按名字回收。
            view.reason = (f"现役总舵无法判定（{current.reason}），tab 只报告；"
                           "已关闭旧 helm 仍按名字回收")
            continue
        if not workspace:
            view.reason = "workspace=unknown（无法定位现役总舵 workspace），只报告"
            protected_tabs[tab_id] = view.reason
            continue
        if _tab_focused(tab, tab_panes):
            view.reason = "tab 当前聚焦，只报告"
            protected_tabs[tab_id] = view.reason
            continue
        ok, problems = _pane_group_closeable(tab_panes, agents_by_pane, empty_probe)
        if not ok:
            view.reason = "；".join(problems) + "（只报告）"
            protected_tabs[tab_id] = view.reason
            continue
        view.decision = "close"
        view.reason = "旧总舵 tab：无 working/blocked/聚焦/白名单，pane 均可安全关闭"
        for pane in sorted(tab_panes,
                           key=lambda item: str(item.get("pane_id") or "")):
            pane_id = str(pane.get("pane_id"))
            actions.append(Action("pane close", pane_id, view.reason, tab=tab_id))
            planned_panes.add(pane_id)
        tab_candidates[tab_id] = view.reason
    return tab_candidates, protected_tabs


def _reconcile_old_helm(
    report: Report,
    handoff: dict[str, str],
    registry: dict,
    current: CurrentHelm,
    agents_by_name: dict[str, list[dict]],
    pane_by_id: dict[str, dict],
    tab_by_id: dict[str, dict],
    panes_by_tab: dict[str, list[dict]],
    whitelist_prefixes: tuple[str, ...],
    protected_tabs: dict[str, str],
    planned_panes: set[str],
    tab_candidates: dict[str, str],
    actions: list[Action],
    *,
    allow_idle: bool = True,
) -> None:
    for name in sorted(stale_helm_names(handoff, registry, current.agent)):
        for agent in agents_by_name.get(name, []):
            pane_id = str(agent.get("pane_id") or "")
            status = str(agent.get("agent_status") or "")
            tab_id = str(agent.get("tab_id") or "") or str(
                pane_by_id.get(pane_id, {}).get("tab_id") or ""
            )
            finding = OldHelmFinding(
                name, pane_id or "-", tab_id or "-", status or "unknown",
            )
            report.old_helm.append(finding)
            if pane_id and pane_id == current.pane:
                finding.decision = "keep"
                finding.reason = "现役总舵 pane，永不关闭"
                continue
            if tab_id and tab_id == current.tab:
                finding.reason = "位于现役总舵 tab，保守只报告"
                continue
            if tab_id and tab_id in protected_tabs:
                finding.reason = (
                    f"所属 tab 未通过安全回收（{protected_tabs[tab_id]}），只报告"
                )
                continue
            tab_label = str((tab_by_id.get(tab_id) or {}).get("label") or "")
            if tab_label.startswith(whitelist_prefixes):
                finding.decision = "skip"
                finding.reason = "白名单前缀，整体跳过"
                continue
            if tab_id and _tab_focused(
                tab_by_id.get(tab_id), panes_by_tab.get(tab_id, []),
            ):
                finding.reason = "tab 当前聚焦，只报告"
                continue
            if not pane_id:
                finding.reason = "registry 缺 pane，无法关闭"
                continue
            if allow_idle:
                closeable_status = status in pa.IDLE_AGENT_STATUSES
            else:
                # T204-B：现役 unknown 时只回收已结束（done/closed）的工位，
                # idle 可能是真实现役，working/blocked 一律不动。
                closeable_status = status in ("done", "closed")
            if not closeable_status:
                finding.reason = f"agent 状态 {status or 'unknown'}，不自动关闭"
                continue
            if pane_id in planned_panes:
                finding.decision = "close"
                finding.reason = "已随旧总舵 tab 一并回收"
                continue
            finding.decision = "close"
            finding.reason = "旧 helm agent 残留且 idle/done，非现役"
            actions.append(Action("pane close", pane_id, finding.reason,
                                  tab=tab_id))
            planned_panes.add(pane_id)
            if tab_id:
                tab_candidates.setdefault(tab_id, "旧 helm 残留回收后 tab 为空")


def _plan_tab_closes(
    tab_candidates: dict[str, str],
    current: CurrentHelm,
    tab_by_id: dict[str, dict],
    panes_by_tab: dict[str, list[dict]],
    whitelist_prefixes: tuple[str, ...],
    planned_panes: set[str],
) -> list[Action]:
    actions: list[Action] = []
    for tab_id, reason in sorted(tab_candidates.items()):
        if tab_id == current.tab:
            continue
        tab = tab_by_id.get(tab_id) or {}
        label = str(tab.get("label") or "")
        if label.startswith(whitelist_prefixes):
            continue
        if _tab_focused(tab, panes_by_tab.get(tab_id, [])):
            continue
        remaining = [
            str(pane.get("pane_id"))
            for pane in panes_by_tab.get(tab_id, [])
            if str(pane.get("pane_id")) not in planned_panes
        ]
        if remaining:
            continue
        actions.append(Action("tab close", tab_id, reason))
    return actions


def reconcile(
    snapshot: dict,
    registry: dict,
    handoff: dict[str, str],
    *,
    whitelist_prefixes: tuple[str, ...],
    helm_labels: tuple[str, ...],
    empty_probe=None,
    assume: str = "",
) -> Report:
    current = resolve_current_helm(handoff, registry, snapshot, assume=assume)
    unknown = current.source == "unknown"
    report = Report(current=current)

    tabs, panes, agents, workspace = _filter_workspace(snapshot, current)
    if not workspace and not unknown:
        report.workspace_note = (
            "workspace=unknown（无法从 tab/pane/agent 定位现役总舵 workspace，"
            "不执行任何关闭，只报告）"
        )
    (tab_by_id, pane_by_id, panes_by_tab, agents_by_pane,
     agents_by_name) = _reconcile_indexes(tabs, panes, agents)

    actions: list[Action] = []
    planned_panes: set[str] = set()

    # ① 总舵 tab 对账
    tab_candidates, protected_tabs = _reconcile_helm_tabs(
        report, tabs, tab_by_id, panes_by_tab, agents_by_pane, current,
        unknown, workspace, whitelist_prefixes, helm_labels, empty_probe,
        actions, planned_panes,
    )

    # ② 旧 helm agent 残留。workspace 已定位时走完整口径；现役 unknown 时
    # 仍回收已结束（done/closed）的旧 helm，working/blocked/idle 不动（T204-B）。
    if (not unknown and workspace) or unknown:
        _reconcile_old_helm(
            report, handoff, registry, current, agents_by_name, pane_by_id,
            tab_by_id, panes_by_tab, whitelist_prefixes, protected_tabs,
            planned_panes, tab_candidates, actions,
            allow_idle=not unknown,
        )

    # ③ tab 关闭统一排到所有 pane 关闭之后（先 pane 后 tab）
    actions.extend(_plan_tab_closes(
        tab_candidates, current, tab_by_id, panes_by_tab,
        whitelist_prefixes, planned_panes,
    ))

    report.actions = actions
    return report
