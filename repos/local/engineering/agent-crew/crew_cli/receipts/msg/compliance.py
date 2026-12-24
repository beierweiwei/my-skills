"""crew_cli.receipts.compliance（T271 迁自 scripts/crew-msg.py）。"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from ...core import triage as crew_triage
from .. import protocol as crew_protocol
from .common import EXIT_ERROR, EXIT_OK
from .store import _project_root_from_crew, list_receipts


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


def _task_keys(receipt: dict) -> list[str]:
    """承接匹配所用的任务/回执标识（>=3 字符，去重）。"""
    keys: list[str] = []
    for raw in (str(receipt.get("task") or "").strip(),
                str(receipt.get("task_id") or "").strip(),
                str(receipt.get("receipt_id") or "").strip()):
        if len(raw) >= 3 and raw not in keys:
            keys.append(raw)
    task = str(receipt.get("task") or "").strip()
    if task:
        norm, _ = crew_protocol.normalize_task(task)
        if norm and not norm.startswith("flow:legacy/") and norm not in keys:
            keys.append(norm)
    return keys


def _mentions(text: str, token: str) -> bool:
    """标识出现判定：ASCII 标识按词边界，防 T1 命中 T10。"""
    if not token or token not in text:
        return False
    if token.isascii() and token[0].isalnum() and token[-1].isalnum():
        pattern = rf"(?<![A-Za-z0-9_]){re.escape(token)}(?![A-Za-z0-9_])"
        return re.search(pattern, text) is not None
    return True


def _receipt_text(receipt: dict) -> str:
    parts = [str(receipt.get(key) or "") for key in ("task", "summary", "phase")]
    for key in ("findings", "evidence", "decisions_needed", "remaining",
                "out_of_scope", "needs_triage", "task_refs"):
        value = receipt.get(key)
        if isinstance(value, list):
            parts += [str(item) for item in value]
    return "\n".join(parts)


def _plan_texts(root: Path) -> list[tuple[str, str]]:
    """只读 plan/progress 文本（≤512KB/文件；跳过归档）用于承接判据。"""
    base = root / ".planning"
    if not base.is_dir():
        return []
    paths = sorted(list(base.rglob("task_plan.md"))
                   + list(base.rglob("progress.md")))
    texts: list[tuple[str, str]] = []
    for path in paths:
        if "_archive" in path.parts:
            continue
        try:
            if path.stat().st_size > 512 * 1024:
                continue
            texts.append((path.relative_to(root).as_posix(),
                          path.read_text(encoding="utf-8", errors="ignore")))
        except OSError:
            continue
    return texts


def _norm_task(receipt: dict) -> str:
    raw = str(receipt.get("task") or "").strip()
    if not raw:
        return ""
    return crew_protocol.normalize_task(raw)[0]


def _followup_evidence(receipt: dict, receipts: list[dict],
                       plan_texts: list[tuple[str, str]]) -> list[str]:
    """判定待分诊回执的承接迹象：同 task 后续回执 / 回执引用 / plan 记录。"""
    rid = str(receipt.get("receipt_id") or "")
    ts = str(receipt.get("ts") or "")
    norm = _norm_task(receipt)
    keys = _task_keys(receipt)
    reasons: list[str] = []
    for other in receipts:
        orid = str(other.get("receipt_id") or "")
        if (orid == rid or str(other.get("kind") or "") == "notification"
                or str(other.get("status") or "") == "invalid"):
            continue
        if norm and _norm_task(other) == norm:
            if str(other.get("ts") or "") >= ts:
                reasons.append(f"后续回执 {orid}（同 task）")
            continue
        other_text = _receipt_text(other)
        if any(_mentions(other_text, key) for key in keys):
            reasons.append(f"回执 {orid} 提及本回执标识")
        if len(reasons) >= 2:
            break
    if not reasons:
        for rel, text in plan_texts:
            if any(_mentions(text, key) for key in keys):
                reasons.append(f"plan 记录 {rel}")
                break
    return reasons[:3]


def _triage_report(crew_dir: Path, sample: list[dict]) -> dict:
    """合规报告：含待分诊发现的回执统计 + 未见承接迹象提醒（warn 不阻断）。"""
    all_receipts = [item for item in list_receipts(crew_dir)
                    if str(item.get("kind") or "") != "notification"
                    and str(item.get("status") or "") != "invalid"]
    plan_texts = _plan_texts(_project_root_from_crew(crew_dir))
    rows = []
    for data in sample:
        triage = crew_triage.receipt_triage(data)
        if not triage["count"]:
            continue
        reasons = _followup_evidence(data, all_receipts, plan_texts)
        rows.append({
            "receipt_id": str(data.get("receipt_id") or ""),
            "task": str(data.get("task") or ""),
            "count": triage["count"],
            "handled": bool(reasons),
            "evidence": reasons,
        })
    unhandled = [row for row in rows if not row["handled"]]
    return {
        "receipts": len(rows),
        "findings": sum(row["count"] for row in rows),
        "handled": len(rows) - len(unhandled),
        "unhandled": unhandled,
        "rows": rows,
    }


def _print_triage(triage: dict) -> None:
    print(f"待分诊提醒：含待分诊发现回执 {triage['receipts']} 条"
          f"（发现 {triage['findings']} 条）；未承接 {len(triage['unhandled'])} 条")
    for row in triage["unhandled"][:5]:
        print(f"  - {row['receipt_id']}（task={row['task'] or '—'}，"
              f"{row['count']} 条）未见承接迹象")
    if triage["receipts"] and not triage["unhandled"]:
        print("  均已见承接迹象（同 task 后续回执/新增回执引用/plan 记录）")
    elif triage["unhandled"]:
        print("  下一步：总舵当轮逐条分诊（可修派修/开 task、需 Captain 上报、"
              "无效/重复记理由关闭）并落盘留痕；判据/限制见 "
              "references/receipts.md R2 与 orchestration-core.md 收口")


def _cmd_compliance(args, crew_dir: Path) -> int:
    """合规报告：最近新回执字段合规率；--gate 达标返回 0，否则 1。"""
    receipts = _compliance_sample(crew_dir, days=args.days, last=args.last)
    report = _compliance_report(receipts)
    metrics = _protocol_metrics(crew_dir)
    triage = _triage_report(crew_dir, receipts)
    total = report["total"]
    rate = report["rate"]
    approved = total > 0 and rate >= 0.95
    if args.json:
        payload = dict(report)
        payload["gate"] = {"threshold": 0.95, "ok": approved}
        payload["metrics"] = metrics
        payload["triage"] = triage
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
        _print_triage(triage)
    if args.gate:
        return EXIT_OK if approved else EXIT_ERROR
    return EXIT_OK
