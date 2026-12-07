#!/usr/bin/env python3
"""crew-reaper 呈报层：JSON payload 与人类可读文本（T167 拆分）。

只读 `Report`，不取数、不判定、不执行；输出字段与拆分前一致。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True  # 不在项目 scripts/ 留 __pycache__
sys.path.insert(0, str(Path(__file__).resolve().parent))

from crew_reaper_reconcile import Report  # noqa: E402

DECISION_TEXT = {
    "keep": "保留",
    "close": "回收",
    "report": "只报告",
    "skip": "跳过",
}


def report_payload(report: Report, applied: bool) -> dict:
    findings: list[dict] = []
    if report.current.source == "unknown":
        findings.append({
            "kind": "current-helm-unknown",
            "target": "current",
            "decision": "report",
            "reason": report.current.reason or "现役总舵无法判定",
        })
    if report.current.handoff_stale:
        findings.append({
            "kind": "handoff-stale",
            "target": "current",
            "decision": "report",
            "reason": (f"handoff.new={report.current.handoff_stale} 已过期；"
                       f"registry 权威现役={report.current.agent}"),
        })
    if report.workspace_note:
        findings.append({
            "kind": "workspace-unknown",
            "target": "current",
            "decision": "report",
            "reason": report.workspace_note,
        })
    for view in sorted(report.helm_tabs, key=lambda item: item.tab_id):
        findings.append({
            "kind": "helm-tab",
            "target": view.tab_id,
            "label": view.label,
            "panes": view.pane_count,
            "agents": view.agents,
            "decision": view.decision,
            "reason": view.reason,
        })
    for old in sorted(report.old_helm, key=lambda item: (item.name, item.pane)):
        findings.append({
            "kind": "old-helm",
            "target": old.name,
            "pane": old.pane,
            "tab": old.tab,
            "agent_status": old.agent_status,
            "decision": old.decision,
            "reason": old.reason,
        })
    current_payload = {
        "agent": report.current.agent,
        "pane": report.current.pane,
        "tab": report.current.tab,
        "source": report.current.source,
    }
    if report.current.reason:
        current_payload["reason"] = report.current.reason
    if report.current.handoff_stale:
        current_payload["handoff_stale"] = report.current.handoff_stale
    return {
        "current_helm": current_payload,
        "source": report.current.source,
        "applied": applied,
        "findings": findings,
        "actions": [
            {
                "action": action.action,
                "target": action.target,
                "tab": action.tab,
                "status": action.status,
                "reason": action.reason,
            }
            for action in report.actions
        ],
    }


def print_report(report: Report, applied: bool) -> None:
    current = report.current
    if current.source == "unknown":
        print(f"现役总舵：无法判定（{current.reason or '未知'}）——只报告，不执行关闭",
              flush=True)
    else:
        print(f"现役总舵：{current.agent}（pane {current.pane or '-'}，"
              f"tab {current.tab or '-'}；来源 {current.source}）", flush=True)
    if current.handoff_stale:
        print(f"[只报告] handoff.new={current.handoff_stale} 已过期；"
              f"registry 权威现役={current.agent}", flush=True)
    if report.workspace_note:
        print(f"[只报告] {report.workspace_note}", flush=True)
    if report.helm_tabs:
        print("总舵 tab 对账：", flush=True)
        for view in sorted(report.helm_tabs, key=lambda item: item.tab_id):
            agents = "、".join(
                f"{item['name'] or '?'}:{item['agent_status'] or 'unknown'}"
                for item in view.agents
            ) or "无 agent"
            print(f"  - {view.tab_id}「{view.label}」panes={view.pane_count} "
                  f"agents=[{agents}] → {DECISION_TEXT[view.decision]}"
                  f"（{view.reason}）", flush=True)
    if report.old_helm:
        print("旧 helm 残留：", flush=True)
        for old in sorted(report.old_helm, key=lambda item: (item.name, item.pane)):
            print(f"  - {old.name}（pane {old.pane}，tab {old.tab}，"
                  f"{old.agent_status}）→ {DECISION_TEXT[old.decision]}"
                  f"（{old.reason}）", flush=True)
    if not report.actions:
        print("无回收动作。", flush=True)
        return
    print("动作：" if applied else "动作（dry-run）：", flush=True)
    for action in report.actions:
        print(f"  [{action.status}] {action.action} {action.target}"
              f" — {action.reason}", flush=True)
    if applied:
        closed = sum(1 for action in report.actions if action.status == "closed")
        failed = sum(1 for action in report.actions if action.status == "failed")
        skipped = sum(1 for action in report.actions if action.status == "skipped")
        print(f"已关闭 {closed} 项，失败 {failed} 项，跳过 {skipped} 项；"
              "dispatch 失败不阻断其余安全项。", flush=True)
    else:
        print(f"dry-run：共 {len(report.actions)} 项 would_close，"
              "确认后加 --apply。", flush=True)
