#!/usr/bin/env python3
"""crew-reaper 判定层：现役总舵解析与旧 helm 身份（T167 拆分）。

纯判定：输入 handoff/registry/snapshot，输出 `CurrentHelm`；不取数、不写盘。
handoff 优先、registry 次选；两源矛盾/字段不一致/多候选 → unknown（只报告）。
T230：failed 交接不再直接短路；registry 唯一最新且可三源定位时按 T204 权威继续。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

sys.dont_write_bytecode = True  # 不在项目 scripts/ 留 __pycache__
sys.path.insert(0, str(Path(__file__).resolve().parent))

from crew_identity import RegistryHelm, pick_registry_helm  # noqa: E402,F401  # 选主唯一实现


@dataclass(frozen=True)
class CurrentHelm:
    agent: str = ""
    pane: str = ""
    tab: str = ""
    # handoff:new / handoff:old / registry:<agent> / assume:<agent> / unknown
    source: str = "unknown"
    reason: str = ""  # 仅 unknown 时给出原因
    # T204：phase=done 且 registry 权威时，记录被判定为过期的 handoff.new
    handoff_stale: str = ""


def _is_failed_handoff(handoff: dict[str, str]) -> bool:
    return handoff.get("phase") == "done" and handoff.get("result") == "failed"


def _helm_index(
    snapshot: dict,
) -> tuple[dict[str, dict], set[str], dict[str, list[dict]]]:
    panes_by_id = {
        str(pane.get("pane_id")): pane
        for pane in snapshot.get("panes") or [] if pane.get("pane_id")
    }
    tab_ids = {
        str(tab.get("tab_id"))
        for tab in snapshot.get("tabs") or [] if tab.get("tab_id")
    }
    agents_by_name: dict[str, list[dict]] = {}
    for agent in snapshot.get("agents") or []:
        name = str(agent.get("name") or "")
        if name:
            agents_by_name.setdefault(name, []).append(agent)
    return panes_by_id, tab_ids, agents_by_name


def _handoff_candidate(
    handoff: dict[str, str], phase: str,
) -> tuple[str, str, str, str, CurrentHelm | None]:
    if phase not in ("started", "done", "warn"):
        return "", "", "", "", None
    name_key = "old" if phase == "warn" else "new"
    handoff_name = str(handoff.get(name_key) or "").strip()
    if not handoff_name:
        return "", "", "", "", CurrentHelm(
            source="unknown",
            reason=f"handoff phase={phase} 缺字段 {name_key}，无法判定现役",
        )
    pane_key = "oldPane" if phase == "warn" else "newPane"
    tab_key = "oldTab" if phase == "warn" else "newTab"
    pane = str(handoff.get(pane_key) or "").strip()
    tab = str(handoff.get(tab_key) or "").strip()
    source = "handoff:old" if phase == "warn" else "handoff:new"
    return handoff_name, pane, tab, source, None


def _resolve_from_handoff(
    handoff_name: str,
    pane: str,
    tab: str,
    source: str,
    registry_helm: RegistryHelm | None,
    agents_by_name: dict[str, list[dict]],
    panes_by_id: dict[str, dict],
    tab_ids: set[str],
) -> CurrentHelm:
    if registry_helm is not None and registry_helm.name != handoff_name:
        return CurrentHelm(
            source="unknown",
            reason=(f"handoff:{handoff_name} 与 registry 最新 helm:"
                    f"{registry_helm.name} 矛盾，无法判定现役"),
        )
    registry_pane = ""
    if registry_helm is not None and registry_helm.name == handoff_name:
        registry_pane = str(registry_helm.info.get("pane") or "").strip()
        if pane and registry_pane and pane != registry_pane:
            return CurrentHelm(
                source="unknown",
                reason=f"handoff pane {pane} 与 registry pane {registry_pane} 不一致",
            )
    matches = agents_by_name.get(handoff_name, [])
    if len(matches) > 1:
        return CurrentHelm(
            source="unknown",
            reason=f"agent list 中同名 helm {handoff_name} 多条，无法判定",
        )
    if matches:
        agent_pane = str(matches[0].get("pane_id") or "").strip()
        if pane and agent_pane and pane != agent_pane:
            return CurrentHelm(
                source="unknown",
                reason=f"handoff pane {pane} 与 agent list pane {agent_pane} 不一致",
            )
        pane = pane or agent_pane
        tab = tab or str(matches[0].get("tab_id") or "").strip()
    pane = pane or registry_pane
    if pane and pane in panes_by_id:
        pane_tab = str(panes_by_id[pane].get("tab_id") or "").strip()
        if tab and pane_tab and tab != pane_tab:
            return CurrentHelm(
                source="unknown",
                reason=f"handoff tab {tab} 与 pane list tab {pane_tab} 不一致",
            )
        tab = tab or pane_tab
    if not tab:
        return CurrentHelm(
            source="unknown",
            reason="无法定位现役总舵 tab（handoff/agent/pane 均缺失）",
        )
    if tab not in tab_ids:
        return CurrentHelm(
            source="unknown", reason=f"现役总舵 tab {tab} 不在 herdr tab list",
        )
    return CurrentHelm(handoff_name, pane, tab, source)


def _resolve_from_registry(
    registry_helm: RegistryHelm | None,
    registry_note: str,
    phase: str,
    handoff: dict[str, str],
    agents_by_name: dict[str, list[dict]],
    panes_by_id: dict[str, dict],
    tab_ids: set[str],
) -> CurrentHelm:
    if registry_helm is None:
        reasons = []
        if not phase:
            reasons.append("缺 guard.handoff")
        elif _is_failed_handoff(handoff):
            reasons.append("handoff 上次交接失败（result=failed）")
        else:
            reasons.append(f"handoff phase={phase} 无法识别")
        if registry_note:
            reasons.append(registry_note)
        return CurrentHelm(source="unknown", reason="；".join(reasons))

    name = registry_helm.name
    info = registry_helm.info
    pane = str(info.get("pane") or "").strip()
    tab = ""
    matches = agents_by_name.get(name, [])
    if len(matches) > 1:
        return CurrentHelm(
            source="unknown", reason=f"agent list 中同名 helm {name} 多条，无法判定",
        )
    if matches:
        agent_pane = str(matches[0].get("pane_id") or "").strip()
        if pane and agent_pane and pane != agent_pane:
            return CurrentHelm(
                source="unknown",
                reason=f"registry pane {pane} 与 agent list pane {agent_pane} 不一致",
            )
        pane = pane or agent_pane
        tab = str(matches[0].get("tab_id") or "").strip()
    if pane and pane in panes_by_id:
        pane_tab = str(panes_by_id[pane].get("tab_id") or "").strip()
        if tab and pane_tab and tab != pane_tab:
            return CurrentHelm(
                source="unknown",
                reason=f"agent tab {tab} 与 pane list tab {pane_tab} 不一致",
            )
        tab = tab or pane_tab
    if not tab:
        return CurrentHelm(
            source="unknown",
            reason=(f"registry 现役 helm {name} 无法定位 tab"
                    f"（pane {pane or '缺失'} 不在 pane list）"),
        )
    if tab not in tab_ids:
        return CurrentHelm(
            source="unknown", reason=f"现役总舵 tab {tab} 不在 herdr tab list",
        )
    return CurrentHelm(name, pane, tab, f"registry:{name}")


def _resolve_assumed(
    name: str,
    registry: dict,
    agents_by_name: dict[str, list[dict]],
    panes_by_id: dict[str, dict],
    tab_ids: set[str],
) -> CurrentHelm:
    """T204：`--assume-current-helm` 显式指定现役；校验在册且 role=helm。

    非法（不在 registry/agent list、registry role≠helm、多同名、定位不到 tab）
    一律 unknown，且 assume 分支本身不产生任何关闭动作（与 B 路径回收口径分离）。
    """
    name = name.strip()
    info = registry.get(name) if isinstance(registry.get(name), dict) else {}
    matches = agents_by_name.get(name, [])
    if not info and not matches:
        return CurrentHelm(
            source="unknown",
            reason=f"assume-current-helm {name or '(空)'} 不在 registry/agent list，拒绝",
        )
    if info and str(info.get("role") or "") != "helm":
        return CurrentHelm(
            source="unknown",
            reason=f"assume-current-helm {name} 的 registry role≠helm，拒绝",
        )
    if len(matches) > 1:
        return CurrentHelm(
            source="unknown",
            reason=f"agent list 中同名 helm {name} 多条，无法判定",
        )
    if matches and not str(info.get("pane") or "").strip():
        info = {**info, "pane": str(matches[0].get("pane_id") or "")}
    resolved = _resolve_from_registry(
        RegistryHelm(name, info), "", "done", {},
        agents_by_name, panes_by_id, tab_ids)
    if resolved.source == "unknown":
        return resolved
    return CurrentHelm(resolved.agent, resolved.pane, resolved.tab,
                       f"assume:{name}")


def resolve_current_helm(
    handoff: dict[str, str], registry: dict, snapshot: dict,
    assume: str = "",
) -> CurrentHelm:
    """handoff 优先、registry 次选；两源矛盾/字段不一致/多候选 → unknown。

    T204：phase=done 表示交接已完成，handoff 可能冻结在旧值；此时 registry
    的唯一最新 helm 为权威（source=registry:<name>），并记录 handoff_stale。
    phase=started/warn 表示交接进行中，冲突仍保守 unknown。
    `assume` 非空时跳过上述推断，按显式指定的现役判定。
    """
    panes_by_id, tab_ids, agents_by_name = _helm_index(snapshot)
    phase = str(handoff.get("phase") or "").strip()
    if assume:
        return _resolve_assumed(
            assume, registry, agents_by_name, panes_by_id, tab_ids)
    if _is_failed_handoff(handoff):
        # T230：failed 不再直接短路。registry 存在唯一最新且能在 agent/pane/tab
        # 三源定位的 helm 时，按 T204 phase=done 权威口径继续；否则保守 unknown。
        registry_helm, registry_note = pick_registry_helm(registry)
        resolved = _resolve_from_registry(
            registry_helm, registry_note, phase, handoff,
            agents_by_name, panes_by_id, tab_ids)
        if resolved.source != "unknown":
            return CurrentHelm(
                resolved.agent, resolved.pane, resolved.tab, resolved.source,
                handoff_stale=str(handoff.get("new") or "").strip(),
            )
        return CurrentHelm(
            source="unknown",
            reason=(f"{resolved.reason}；failed 交接无唯一可定位现役，只用报告"),
        )
    handoff_name, pane, tab, source, error = _handoff_candidate(handoff, phase)
    if error is not None:
        return error
    registry_helm, registry_note = pick_registry_helm(registry)
    if handoff_name:
        if phase == "done" and registry_helm is not None \
                and registry_helm.name != handoff_name:
            # T204-A：done 后 registry 已前进、handoff 仍旧 → registry 权威。
            resolved = _resolve_from_registry(
                registry_helm, "", phase, handoff,
                agents_by_name, panes_by_id, tab_ids)
            if resolved.source != "unknown":
                return CurrentHelm(
                    resolved.agent, resolved.pane, resolved.tab,
                    resolved.source, handoff_stale=handoff_name)
            return CurrentHelm(
                source="unknown",
                reason=(f"{resolved.reason}；handoff stale: {handoff_name}"
                        "（registry 权威但无法定位现役）"),
            )
        return _resolve_from_handoff(
            handoff_name, pane, tab, source, registry_helm,
            agents_by_name, panes_by_id, tab_ids)
    return _resolve_from_registry(
        registry_helm, registry_note, phase, handoff,
        agents_by_name, panes_by_id, tab_ids)


def stale_helm_names(
    handoff: dict[str, str], registry: dict, current_name: str,
) -> set[str]:
    """旧 helm 身份：handoff.old + registry 中非现役的 role=helm 记录。"""
    names: set[str] = set()
    phase = handoff.get("phase")
    if phase in ("started", "done", "warn") and not _is_failed_handoff(handoff):
        old = str(handoff.get("old") or "").strip()
        if old:
            names.add(old)
        # T204-B：done/started 时 handoff.new 可能是已被 registry 取代的旧 helm
        # （不再等于现役）；warn 时 new 是待继任，不能当旧 helm 回收。
        if phase in ("started", "done"):
            new = str(handoff.get("new") or "").strip()
            if new:
                names.add(new)
    for name, info in registry.items():
        if str(info.get("role") or "") == "helm":
            names.add(name)
    names.discard(current_name)
    return names
