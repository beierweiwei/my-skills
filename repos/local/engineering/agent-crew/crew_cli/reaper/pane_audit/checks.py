"""pane-audit 巡检规则与 audit() 聚合。"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timezone  # noqa: F401
from pathlib import Path

from ...core.capacity import DEFAULT_WHITELIST_PREFIXES
from ...core.config import HELM_TAB_LABEL, is_helm_tab  # noqa: F401
from .common import (
    DEFAULT_BLOCKED_GRACE_MINUTES,
    EMPTY_PANE_STATUSES,
    HELM_TAB_PREFIX,
    IDLE_AGENT_STATUSES,  # noqa: F401
    KIND_TEXT,  # noqa: F401
    MAX_PANES_PER_TAB,
    AuditError,  # noqa: F401
    Finding,
    ProjectScope,
    _label,
    is_helm_agent,
    is_whitelisted_tab,
    item_workspace,
    latest_receipt_for,
    resolve_project_scope,
)
from .flows import flow_active_finding, flow_reclaim_finding
from .helm import HelmContext, helm_reclaim_findings


def collect_qoder_cmdlines() -> list[tuple[str, str]]:
    """采集在跑 qodercli 工位 (agent 名, cmdline)；无法采集返回空表（仅 Linux /proc）。"""
    try:
        proc = subprocess.run(
            ["pgrep", "-f", "qoderclicn"], capture_output=True, text=True, timeout=10)  # noqa: S607
    except (OSError, subprocess.SubprocessError):
        return []
    entries: list[tuple[str, str]] = []
    for pid in proc.stdout.split():
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            continue
        parts = [chunk.decode("utf-8", "replace")
                 for chunk in raw.split(b"\0") if chunk]
        name = ""
        for index, part in enumerate(parts):
            if part == "--name" and index + 1 < len(parts):
                name = parts[index + 1]
        if name:
            entries.append((name, " ".join(parts)))
    return entries


def yolo_missing_entries(
        entries: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """返回缺 `--permission-mode bypass_permissions` 的 (agent 名, cmdline)。"""
    return [
        (name, cmdline) for name, cmdline in entries
        if "--permission-mode" not in cmdline
        or "bypass_permissions" not in cmdline
    ]


def split_frontmatter(text: str) -> str | None:
    """返回 `---` 包裹的 frontmatter 文本块；缺失/未闭合返回 None。"""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            return "\n".join(lines[1:index])
    return None


def opencode_permission_missing_entries(
        registry: dict | None, root: str | Path = ".") -> list[tuple[str, str]]:
    """opencode 工位静态校验：组合产物 frontmatter 须含 permission 块。

    opencode 的 YOLO 真身是角色模板 frontmatter `permission:`（不经 CLI 旗标），
    因此按 registry 的 composedPath 读组合产物校验，不做进程级判定。
    """
    if not isinstance(registry, dict):
        return []
    try:
        base = Path(root).expanduser()
    except (RuntimeError, OSError):
        return []
    missing: list[tuple[str, str]] = []
    for name, entry in sorted(registry.items()):
        if not isinstance(entry, dict) or entry.get("runtime") != "opencode":
            continue
        composed = str(entry.get("composedPath") or "").strip()
        try:
            path = Path(composed).expanduser() if composed else None
        except (RuntimeError, OSError):
            path = None
        if path is not None and not path.is_absolute():
            path = base / path
        if path is None:
            missing.append((str(name), ""))
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            missing.append((str(name), str(path)))
            continue
        frontmatter = split_frontmatter(text)
        if frontmatter is None or not re.search(
                r"^permission:", frontmatter, re.MULTILINE):
            missing.append((str(name), str(path)))
    return missing


def load_dispatch_registry(crew_dir: Path | None) -> dict:
    """读取 `<crew-dir>/dispatch-agents.json`；缺失/损坏 fail-soft 返回 {}。"""
    if crew_dir is None:
        return {}
    try:
        data = json.loads(
            (Path(crew_dir) / "dispatch-agents.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _index_audit_snapshot(
    snapshot: dict,
) -> tuple[list[dict], list[dict], list[dict], dict[str, dict], dict[str, dict],
           dict[str, list[dict]], dict[str, list[dict]], set[str], dict[str, dict]]:
    tabs = snapshot.get("tabs") or []
    panes = snapshot.get("panes") or []
    agents = snapshot.get("agents") or []
    tab_by_id = {str(tab["tab_id"]): tab for tab in tabs if tab.get("tab_id")}
    agents_by_pane = {
        str(agent["pane_id"]): agent for agent in agents if agent.get("pane_id")
    }
    panes_by_tab: dict[str, list[dict]] = {}
    agents_by_tab: dict[str, list[dict]] = {}
    pane_ids: set[str] = set()
    pane_by_id: dict[str, dict] = {}
    for pane in panes:
        pane_id = pane.get("pane_id")
        if not pane_id:
            continue
        pane_ids.add(str(pane_id))
        pane_by_id[str(pane_id)] = pane
        panes_by_tab.setdefault(str(pane.get("tab_id")), []).append(pane)
    for agent in agents:
        tab_id = agent.get("tab_id")
        if tab_id:
            agents_by_tab.setdefault(str(tab_id), []).append(agent)
    return (tabs, panes, agents, tab_by_id, agents_by_pane, panes_by_tab,
            agents_by_tab, pane_ids, pane_by_id)


def _tab_audit_findings(  # noqa: PLR0913
    tab_by_id: dict[str, dict],
    panes_by_tab: dict[str, list[dict]],
    agents_by_tab: dict[str, list[dict]],
    helm_labels: tuple[str, ...],
    whitelist_prefixes: tuple[str, ...],
    incomplete: dict[str, int] | None,
    flows: dict[str, bool] | None,
    agents_by_pane: dict[str, dict],
    probe: Callable[[str], bool | None],
) -> list[Finding]:
    findings: list[Finding] = []
    for tab_id, tab in tab_by_id.items():
        label = _label(tab)
        child_panes = panes_by_tab.get(tab_id, [])
        tab_agents = agents_by_tab.get(tab_id, [])
        if is_helm_tab(tab, helm_labels):
            if not child_panes:
                findings.append(Finding(
                    "empty-tab", tab_id, label, "无 pane（总舵 tab 仅报告，不自动关）",
                    None,
                    "确认总舵已迁出后手动关闭："
                    f"`python3 scripts/dispatch.py tab close --tab {tab_id}`",
                ))
            elif len(child_panes) > 1:
                findings.append(Finding(
                    "helm-tab-multi-pane", tab_id, label,
                    f"{len(child_panes)} 个 pane（总舵 tab 只保留 1 个 pane，含 root）", None,
                    "多余空 pane 由 `--apply` 自动关闭（保留总舵 pane）；"
                    f"非空 pane 人工确认（`herdr pane list --tab {tab_id}`）",
                ))
            continue
        if is_whitelisted_tab(tab, whitelist_prefixes, helm_labels):
            continue
        active = flow_active_finding(tab, tab_id, tab_agents, incomplete or {})
        if active is not None:
            findings.append(active)
            continue
        if not child_panes:
            findings.append(Finding(
                "empty-tab", tab_id, label, "无 pane", "tab",
                "执行 `python3 scripts/pane-audit.py --apply` 自动关闭该空 tab",
            ))
            continue
        if len(child_panes) > MAX_PANES_PER_TAB:
            findings.append(Finding(
                "tab-overflow", tab_id, label,
                f"{len(child_panes)} 个 pane（上限 {MAX_PANES_PER_TAB}，含 root）", None,
                f"人工确认后关闭多余 pane（`herdr pane list --tab {tab_id}`），或拆到新 tab",
            ))
        reclaim = flow_reclaim_finding(
            tab, tab_id, child_panes, tab_agents, agents_by_pane,
            flows or {}, probe,
        )
        if reclaim is not None:
            findings.append(reclaim)
    return findings


def _pane_audit_findings(  # noqa: C901, PLR0913
    panes: list[dict],
    tab_by_id: dict[str, dict],
    whitelist_prefixes: tuple[str, ...],
    helm_labels: tuple[str, ...],
    helm_panes: frozenset[str],
    agents_by_pane: dict[str, dict],
    panes_by_tab: dict[str, list[dict]],
    probe: Callable[[str], bool | None],
    empty_probe: Callable[[str], bool | None] | None,
) -> list[Finding]:
    findings: list[Finding] = []
    for pane in panes:
        pane_id = pane.get("pane_id")
        if not pane_id:
            continue
        pane_id = str(pane_id)
        tab = tab_by_id.get(str(pane.get("tab_id")))
        if tab and is_whitelisted_tab(tab, whitelist_prefixes, helm_labels) \
                and not is_helm_tab(tab, helm_labels):
            continue
        if pane_id in helm_panes:
            continue
        agent = agents_by_pane.get(pane_id)
        if agent is not None:  # 有 registry 的 pane 归 registry 侧巡检
            continue
        status = str(pane.get("agent_status") or "unknown")
        tab_panes = panes_by_tab.get(str(pane.get("tab_id")), [])
        tab_pane_ids = {str(item.get("pane_id")) for item in tab_panes if item.get("pane_id")}
        # 只接管「有名 crew 工位」所在 tab（含 --helm-pane）；个人 tab 里的
        # 无名 runtime TUI（claude/qodercli 等）不算工位，空 pane 一律只报告。
        sibling_ok = any(
            pid in helm_panes
            or str(agents_by_pane.get(pid, {}).get("name") or "").strip()
            for pid in tab_pane_ids
        )
        # 只在「明确空」候选上探针：无 agent 字段、状态 idle/unknown
        probed = not pane.get("agent") and status in EMPTY_PANE_STATUSES
        probe_result = probe(pane_id) if probed else None
        if probe_result is True and sibling_ok:
            findings.append(Finding(
                "empty-pane", pane_id, _label(tab),
                "无 registry 且 process-info 确认前台为空闲 shell（进程组/argv 无脚本参数；"
                "working 永不关；保留同 tab 的工位 pane / 总舵 pane）",
                "pane",
                "执行 `python3 scripts/pane-audit.py --apply` 自动关闭该空 pane",
            ))
            continue
        note = "；working 不关闭" if status == "working" else ""
        if status == "blocked":
            note = "；blocked 不自动关"
        if probed and probe_result is False:
            note += "；前台进程非空闲 shell，不自动关"
        elif probed and probe_result is None and empty_probe is not None:
            note += "；process-info 无法确认，仅报告"
        if probe_result is True and not sibling_ok:
            note += "；tab 内无可识别工位，仅报告"
        findings.append(Finding(
            "orphan-pane", pane_id, _label(tab), f"无 registry 记录（状态 {status}{note}）",
            None,
            f"确认 pane 用途后手动关闭：`herdr pane close {pane_id}`（人工终端请保留）",
        ))
    return findings


def _orphan_registry_findings(
    agents: list[dict],
    pane_ids: set[str],
    whitelist_prefixes: tuple[str, ...],
    helm_labels: tuple[str, ...],
    tab_by_id: dict[str, dict],
) -> list[Finding]:
    findings: list[Finding] = []
    for agent in agents:
        pane_id = str(agent.get("pane_id") or "")
        if pane_id and pane_id in pane_ids:
            continue
        if is_helm_agent(agent):
            continue
        tab = tab_by_id.get(str(agent.get("tab_id") or ""))
        if tab and is_whitelisted_tab(tab, whitelist_prefixes, helm_labels):
            continue
        name = str(agent.get("name") or pane_id or "?")
        findings.append(Finding(
            "orphan-registry", name, _label(tab),
            f"registry 指向的 pane {pane_id or '缺失'} 不存在", None,
            "核对 registry：`herdr agent list`，清理或重启对应工位",
        ))
    return findings


def _blocked_overdue_findings(  # noqa: PLR0913
    agents: list[dict],
    blocked_receipts: list[dict] | None,
    now: datetime | None,
    blocked_grace_minutes: int,
    tab_by_id: dict[str, dict],
    whitelist_prefixes: tuple[str, ...],
    helm_labels: tuple[str, ...],
) -> list[Finding]:
    findings: list[Finding] = []
    if not blocked_receipts:
        return findings
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    current = current.astimezone(UTC)
    for agent in agents:
        if str(agent.get("agent_status") or "") != "blocked":
            continue
        if is_helm_agent(agent):
            continue
        tab = tab_by_id.get(str(agent.get("tab_id") or ""))
        if tab and is_whitelisted_tab(tab, whitelist_prefixes, helm_labels):
            continue
        latest = latest_receipt_for(agent, blocked_receipts)
        if latest is None:
            continue
        receipt, ts = latest
        if str(receipt.get("status") or "") != "blocked":
            continue  # 最新回执已 done/captain：旧 blocked 不重复告警
        age_minutes = (current - ts).total_seconds() / 60
        if age_minutes <= blocked_grace_minutes:
            continue  # 严格大于 grace 才告警（age == grace 不报）
        pane_id = str(agent.get("pane_id") or agent.get("name") or "?")
        name = str(agent.get("name") or pane_id)
        receipt_id = str(receipt.get("receipt_id") or "?")
        findings.append(Finding(
            "blocked-overdue", pane_id, _label(tab),
            f"{name} 最新回执 {receipt_id} 仍为 blocked，已 {int(age_minutes)} 分钟"
            f"（grace {blocked_grace_minutes} 分钟）",
            None,
            "按 R6 回写原工位并处置：re-task / close / escalate；"
            "blocked 工位不适用 2 小时保留窗",
        ))
    return findings


def _explicit_entry_findings(
    yolo_entries: list[tuple[str, str]] | None,
    opencode_entries: list[tuple[str, str]] | None,
) -> list[Finding]:
    findings: list[Finding] = []
    if yolo_entries is None:
        yolo_entries = []
    for name, _cmdline in yolo_missing_entries(yolo_entries):
        findings.append(Finding(
            "yolo-missing", name, "（进程）",
            f"{name} 的 qodercli 进程缺 --permission-mode bypass_permissions"
            "（D8 YOLO 派单；自动驾驶会卡权限确认）",
            None,
            "dispatch.py close 后按 D8 重启：start 显式带 "
            "--permission-mode bypass_permissions",
        ))
    for name, path in opencode_entries or []:
        findings.append(Finding(
            "opencode-permission-missing", name, "（组合产物）",
            f"{name} 的组合产物缺 frontmatter permission 块"
            "（opencode YOLO 由角色模板承担）",
            None,
            "重跑 init --yes 或 dispatch start 重建组合产物，"
            f"确认模板 permission 块进入 frontmatter（{path or '路径未知'}）",
        ))
    return findings


def _finding_workspace(
    finding: Finding,
    tab_by_id: dict[str, dict],
    pane_by_id: dict[str, dict],
    agents_by_pane: dict[str, dict],
) -> str:
    target = finding.target
    if target in tab_by_id:
        return item_workspace(tab_by_id[target])
    if target in pane_by_id:
        pane = pane_by_id[target]
        workspace = item_workspace(pane)
        if workspace:
            return workspace
        tab = tab_by_id.get(str(pane.get("tab_id") or ""))
        return item_workspace(tab) if tab else ""
    for agent in agents_by_pane.values():
        if str(agent.get("name") or "") != target:
            continue
        workspace = item_workspace(agent)
        if workspace:
            return workspace
        pane = pane_by_id.get(str(agent.get("pane_id") or ""))
        return item_workspace(pane) if pane else ""
    return ""


def _demote_out_of_scope(finding: Finding, scope: ProjectScope) -> Finding:
    allowed = ",".join(sorted(scope.workspaces)) or "无"
    base = finding.detail.replace(
        "；判定：可回收（）", "；判定：仅报告（scope 外）")
    base = base.replace(
        "；判定：可回收", "；判定：仅报告（scope 外）")
    detail = (f"{base}；跨 workspace 或归属不在本项目 scope"
              f"（允许 workspace={allowed}；{scope.reason}），只报告不自动关闭")
    next_step = ("人工确认归属后处置；确需跨 workspace 时用 "
                 "`--workspace <id>` 显式指定")
    return replace(finding, detail=detail, action=None, next_step=next_step)


def _apply_project_scope(  # noqa: PLR0913
    findings: list[Finding],
    scope: ProjectScope | None,
    tab_by_id: dict[str, dict],
    pane_by_id: dict[str, dict],
    agents_by_pane: dict[str, dict],
) -> list[Finding]:
    """T292：scope 外或归属不明的可关闭项降级为只报告（跨 workspace 零误关）。"""
    if scope is None or not scope.active:
        return findings
    scoped: list[Finding] = []
    for finding in findings:
        if finding.action is None:
            scoped.append(finding)
            continue
        workspace = _finding_workspace(
            finding, tab_by_id, pane_by_id, agents_by_pane)
        if scope.allows(workspace):
            scoped.append(finding)
        else:
            scoped.append(_demote_out_of_scope(finding, scope))
    return scoped


def audit(  # noqa: PLR0913
    snapshot: dict,
    whitelist_prefixes: tuple[str, ...] = DEFAULT_WHITELIST_PREFIXES,
    helm_panes: frozenset[str] = frozenset(),
    helm_labels: tuple[str, ...] = (HELM_TAB_PREFIX,),
    *,
    flows: dict[str, bool] | None = None,
    incomplete: dict[str, int] | None = None,
    empty_probe: Callable[[str], bool | None] | None = None,
    blocked_receipts: list[dict] | None = None,
    now: datetime | None = None,
    blocked_grace_minutes: int = DEFAULT_BLOCKED_GRACE_MINUTES,
    helm_context: HelmContext | None = None,
    yolo_entries: list[tuple[str, str]] | None = None,
    opencode_entries: list[tuple[str, str]] | None = None,
    scope: ProjectScope | None = None,
) -> list[Finding]:
    if scope is None:
        scope = resolve_project_scope(snapshot)
    (_tabs, panes, agents, tab_by_id, agents_by_pane, panes_by_tab,
     agents_by_tab, pane_ids, pane_by_id) = _index_audit_snapshot(snapshot)

    def probe(pane_id: str) -> bool | None:
        if empty_probe is None:
            return None
        try:
            return empty_probe(pane_id)
        except Exception:  # noqa: BLE001 - 探针异常按无法判定（只报告）
            return None

    findings: list[Finding] = []
    if helm_context is not None:
        findings.extend(helm_reclaim_findings(
            tab_by_id, panes_by_tab, agents, agents_by_pane, helm_labels,
            whitelist_prefixes, probe, helm_context, pane_by_id,
        ))
    findings.extend(_tab_audit_findings(
        tab_by_id, panes_by_tab, agents_by_tab, helm_labels,
        whitelist_prefixes, incomplete, flows, agents_by_pane, probe,
    ))
    findings.extend(_pane_audit_findings(
        panes, tab_by_id, whitelist_prefixes, helm_labels, helm_panes,
        agents_by_pane, panes_by_tab, probe, empty_probe,
    ))
    findings.extend(_orphan_registry_findings(
        agents, pane_ids, whitelist_prefixes, helm_labels, tab_by_id,
    ))
    findings.extend(_blocked_overdue_findings(
        agents, blocked_receipts, now, blocked_grace_minutes,
        tab_by_id, whitelist_prefixes, helm_labels,
    ))
    findings.extend(_explicit_entry_findings(yolo_entries, opencode_entries))
    findings = _apply_project_scope(
        findings, scope, tab_by_id, pane_by_id, agents_by_pane)
    findings.sort(key=lambda finding: (finding.target, finding.kind))
    return findings
