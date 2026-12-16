"""crew_cli.receipts.compliance（T271 迁自 scripts/crew-msg.py）。"""

from __future__ import annotations

import json
import time
from pathlib import Path

from .. import protocol as crew_protocol
from .common import EXIT_ERROR, EXIT_OK
from .store import list_receipts


def _compliance_sample(crew_dir: Path, *, days: float | None,
                       last: int) -> list[dict]:
    """2.2.96 后新回执（按 protocolStart），默认最近 `last` 张。"""
    receipts = [
        data for data in list_receipts(crew_dir)
        if str(data.get("kind") or "") != "notification"
        and str(data.get("status") or "") != "invalid"
    ]
    start_ts = crew_protocol.parse_ts(crew_protocol.protocol_start(crew_dir))
    if start_ts is not None:
        receipts = [data for data in receipts
                    if (crew_protocol.parse_ts(data.get("ts")) or 0) >= start_ts]
    if days:
        cutoff = time.time() - days * 86400
        receipts = [data for data in receipts
                    if (crew_protocol.parse_ts(data.get("ts")) or 0) >= cutoff]
    receipts.sort(key=lambda data: (str(data.get("ts") or ""),
                                    str(data.get("receipt_id") or "")))
    if last and last > 0:
        receipts = receipts[-last:]
    return receipts


def _protocol_metrics(crew_dir: Path) -> dict:
    """协议运行指标：guard 写 done / 同周期重复完成 / 无证据 done。"""
    try:
        events = crew_protocol.read_events(crew_dir)
    except Exception:  # noqa: BLE001  事件日志损坏不影响合规报告
        events = []
    guard_done: list[str] = []
    duplicate_done: list[str] = []
    done_without_evidence: list[str] = []
    cycles: dict[str, int] = {}
    for event in events:
        if str(event.get("kind") or "") != "task":
            continue
        action = str(event.get("action") or "")
        ident = crew_protocol.normalize_task(str(event.get("id") or ""))[0]
        if action == "done":
            cycles[ident] = cycles.get(ident, 0) + 1
            if cycles[ident] > 1:
                duplicate_done.append(ident)
            if str(event.get("source") or "") == "guard":
                guard_done.append(ident)
            if not str(event.get("evidence") or "").strip():
                done_without_evidence.append(ident)
        elif action in ("cancelled", "blocked"):
            cycles[ident] = 0
    return {
        "guardDone": sorted(set(guard_done)),
        "duplicateDone": sorted(set(duplicate_done)),
        "doneWithoutEvidence": sorted(set(done_without_evidence)),
    }


def _compliance_report(receipts: list[dict]) -> dict:
    rows = []
    kind_stats: dict[str, dict[str, int]] = {}
    issue_counts: dict[str, int] = {}
    for data in receipts:
        probe = dict(data)
        crew_protocol.derive_receipt_fields(
            probe, role=str(probe.get("from") or ""))
        kind = crew_protocol.receipt_kind(probe)
        issues = crew_protocol.compliance_issues(data)
        stats = kind_stats.setdefault(kind, {"ok": 0, "total": 0})
        stats["total"] += 1
        if not issues:
            stats["ok"] += 1
        for issue in issues:
            issue_counts[issue] = issue_counts.get(issue, 0) + 1
        rows.append({
            "receipt_id": str(data.get("receipt_id") or ""),
            "task": str(data.get("task") or ""),
            "kind": kind,
            "ok": not issues,
            "issues": issues,
        })
    total = len(rows)
    compliant = sum(1 for row in rows if row["ok"])
    rate = (compliant / total) if total else 0.0
    return {
        "total": total,
        "compliant": compliant,
        "rate": rate,
        "kinds": kind_stats,
        "issues": dict(sorted(issue_counts.items(),
                              key=lambda item: (-item[1], item[0]))),
        "rows": rows,
    }


def _cmd_compliance(args, crew_dir: Path) -> int:
    """合规报告：最近新回执字段合规率；--gate 达标返回 0，否则 1。"""
    receipts = _compliance_sample(crew_dir, days=args.days, last=args.last)
    report = _compliance_report(receipts)
    metrics = _protocol_metrics(crew_dir)
    total = report["total"]
    rate = report["rate"]
    approved = total > 0 and rate >= 0.95
    if args.json:
        payload = dict(report)
        payload["gate"] = {"threshold": 0.95, "ok": approved}
        payload["metrics"] = metrics
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"回执合规报告：最近 {total} 张（2.2.96 后新回执）")
        print(f"合规率 {rate:.1%}（{report['compliant']}/{total}）"
              f"｜门限 95%：{'达标' if approved else '未达标'}")
        kinds = "、".join(
            f"{kind} {stats['ok']}/{stats['total']}"
            for kind, stats in sorted(report["kinds"].items()))
        if kinds:
            print(f"按 kind：{kinds}")
        if report["issues"]:
            top = "；".join(f"{issue} ×{count}"
                            for issue, count in list(report["issues"].items())[:5])
            print(f"top 缺失：{top}")
            print("修复示例：--evidence-type unit 或 evidence:unit:<path>；"
                  "--completion complete；--task T123")
        if approved:
            print("下一步：合规率已达标，可显式设置 "
                  "receiptGate.mode=enforce（.crew/orchestration.json）")
        else:
            print("下一步：先按上述修复示例补齐写入；达标后再显式开启 "
                  "receiptGate.mode=enforce")
        print("协议指标："
              f"guard 写 done {len(metrics['guardDone'])}；"
              f"同周期重复完成 {len(metrics['duplicateDone'])}；"
              f"无证据 done {len(metrics['doneWithoutEvidence'])}")
        for label, key in (("guard 写 done", "guardDone"),
                           ("同周期重复完成", "duplicateDone"),
                           ("无证据 done", "doneWithoutEvidence")):
            if metrics[key]:
                print(f"  - {label}：{', '.join(metrics[key])}")
    if args.gate:
        return EXIT_OK if approved else EXIT_ERROR
    return EXIT_OK
