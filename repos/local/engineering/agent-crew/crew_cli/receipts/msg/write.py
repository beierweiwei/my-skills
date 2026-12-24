"""crew_cli.receipts.write（T271 迁自 scripts/crew-msg.py）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from .. import evidence_validate as crew_evidence
from .. import gate as receipt_gate
from .. import protocol as crew_protocol
from .common import EXIT_ERROR, EXIT_OK, EXIT_PUSH_FAILED, CrewMsgError, RegistryError, inbox_dir
from .deliver import audit_delivery, deliver_receipt, record_delivery
from .store import (
    _apply_task_protocol,
    _enforce_receipt_size,
    _project_root_from_crew,
    atomic_write_json,
    build_receipt,
    validate_receipt,
)


def write_receipt(  # noqa: PLR0913
    crew_dir: Path,
    receipt: dict,
    *,
    push: bool = True,
    to: str | None = None,
    target_runtime: str | None = None,
    via: str = "auto",
    timeout: float = 10.0,
    gate_root: Path | None = None,
) -> dict:
    validate_receipt(receipt)
    path = inbox_dir(crew_dir) / f"{receipt['receipt_id']}.json"
    if path.exists():
        return {
            "receipt_id": receipt["receipt_id"],
            "path": str(path),
            "duplicate": True,
            "push": None,
            "delivery_record": None,
        }
    # T191：先按最终落盘字节判上限（闸门字段附加后再复核一次），超限不落文件。
    _enforce_receipt_size(receipt)
    # W3：闸门只观测——附 gate 字段 + 写 gate.log；任何异常都不得改变 rc/拒绝写入
    if receipt_gate is not None:
        try:
            receipt_gate.attach_gate(
                receipt, crew_dir=crew_dir, gate_root=gate_root, to=to)
        except Exception:  # noqa: BLE001, S110
            pass
        _enforce_receipt_size(receipt)
    atomic_write_json(path, receipt)
    result = None
    delivery_record = None
    if push and to:
        result = deliver_receipt(
            receipt,
            crew_dir,
            to=to,
            target_runtime=target_runtime,
            via=via,
            timeout=timeout,
        )
        recorded, record_error = record_delivery(
            crew_dir, receipt["receipt_id"], audit_delivery(result, via),
            result.get("notified"))
        delivery_record = {"ok": recorded, "error": record_error or None}
    return {
        "receipt_id": receipt["receipt_id"],
        "path": str(path),
        "duplicate": False,
        "push": result,
        "delivery_record": delivery_record,
    }


def _print_push(result: dict) -> None:
    line = (
        f"推送：{result.get('delivery')} runtime={result.get('runtime') or '-'} "
        f"ok={'true' if result.get('ok') else 'false'}"
    )
    if "notified" in result:
        line += f" notified={'true' if result['notified'] else 'false'}"
    if result.get("http_status") is not None:
        line += f" http={result['http_status']}"
    if result.get("error"):
        line += f" error={result['error']}"
    print(line)
    peer = result.get("peer_inbox") or {}
    if peer:
        if peer.get("status") in ("written", "dedup"):
            print(f"收件方 inbox：{peer['status']} {peer.get('path')}")
        elif peer.get("status") == "same":
            print("收件方 inbox：同一项目（本地回执即收件方真源）")
        else:
            print(f"未落收件方 inbox：{peer.get('reason') or '原因未知'}")
    if result.get("warning"):
        print(f"warning: {result['warning']}")
    if result.get("note"):
        print(f"说明：{result['note']}")
    if result.get("delivery") == "delegate":
        print("DELEGATE（由调用方 Agent 用 SendMessage 发送以下内容）：")
        print(result.get("message", ""))


def _load_ticket(value: str) -> dict:
    """T176 B2：读取工单 JSON（files/changed_files/改动文件）。"""
    path = Path(value).expanduser()
    if not path.is_file():
        raise CrewMsgError(f"工单不存在：{path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CrewMsgError(f"工单不可读：{path}（{exc}）") from exc
    if not isinstance(data, dict):
        raise CrewMsgError(f"工单不是 JSON 对象：{path}")
    return data


def _ticket_fields(value: str | None) -> tuple[str, list[str]]:
    """从工单派生 (task, files)；无 --ticket 返回空。"""
    if not value:
        return "", []
    data = _load_ticket(value)
    task = str(data.get("task") or data.get("id") or Path(value).stem).strip()
    files: list[str] = []
    for key in ("files", "changed_files", "改动文件"):
        items = data.get(key)
        if isinstance(items, list):
            files = [str(item) for item in items
                     if isinstance(item, str) and item.strip()]
            break
    return task, files


def _cmd_write(args, crew_dir: Path) -> int:  # noqa: C901
    ticket_task, ticket_files = _ticket_fields(getattr(args, "ticket", None))
    task = args.task or ticket_task
    summary = args.summary or ("<待填写>" if getattr(args, "ticket", None) else "")
    if not task:
        raise CrewMsgError("缺少 --task（或 --ticket 内 task）")
    if not summary:
        raise CrewMsgError("缺少 --summary")
    _ = ticket_files  # T242：回执不再写 changed_files；--ticket 只补 task
    evidence = validate_evidence_refs(list(args.evidence), Path.cwd(), crew_dir)
    receipt = build_receipt(
        from_=args.from_,
        runtime=args.runtime,
        task=task,
        status=args.status,
        summary=summary,
        commit=args.commit,
        worktree=getattr(args, "worktree", "") or "",
        branch=getattr(args, "branch", "") or "",
        evidence=evidence,
        work_slot=args.work_slot,
        findings=args.finding,
        receipt_id=args.receipt_id,
        handoff_read_bytes=args.handoff_read_bytes,
        to=(args.to or "helm"),
        decisions_needed=args.decisions_needed,
        phase=args.phase or "",
        missing=args.missing,
        task_refs=args.ref,
        completion=args.completion,
        remaining=args.remaining,
        kind=args.kind,
        review_commit=getattr(args, "review_commit", ""),
        change_type=getattr(args, "change_type", ""),
        evidence_type=getattr(args, "evidence_type", ""),
        evidence_level=getattr(args, "evidence_level", ""),
        out_of_scope=getattr(args, "out_of_scope", None),
        needs_triage=getattr(args, "needs_triage", None),
    )
    # 默认合规：显式参数优先，缺省字段按工单/角色/证据自动派生（不静默编造）。
    crew_protocol.derive_receipt_fields(
        receipt, ticket=getattr(args, "ticket", "") or "",
        role=str(getattr(args, "from_", "") or ""))
    # P1-1：receipt_id 幂等先于 enforce 闸门——存量回执重试直接短路 duplicate，
    # 不得被新规则回溯拒收（write_receipt 对已存在 id 原样返回）。
    existing = inbox_dir(crew_dir) / f"{receipt['receipt_id']}.json"
    if not existing.exists():
        _apply_task_protocol(receipt, crew_dir, _project_root_from_crew(crew_dir))
    try:
        result = write_receipt(
            crew_dir,
            receipt,
            push=not args.no_push,
            to=args.to,
            target_runtime=args.target_runtime,
            via=args.via,
            timeout=args.timeout,
        )
    except RegistryError as exc:
        print(f"error: 回执已写入但推送路由无效：{exc}", file=sys.stderr)
        return EXIT_ERROR

    return _finish_write(args, result)


def _finish_write(args, result: dict) -> int:
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"回执 {result['receipt_id']} -> {result['path']}")
        if result["duplicate"]:
            print("已存在同 id 回执：未重写、未重复推送")
        push_result = result.get("push")
        if push_result:
            _print_push(push_result)
        elif not args.no_push and not args.to:
            print("未指定 --to：只落文件，不推送")
        record = result.get("delivery_record")
        if record and not record.get("ok"):
            print(f"warning: 回执未记录投递通道：{record.get('error')}", file=sys.stderr)

    push_result = result.get("push")
    if push_result and not push_result.get("ok"):
        print(f"error: 推送失败（回执仍成立）: {push_result.get('error')}", file=sys.stderr)
        return EXIT_PUSH_FAILED
    return EXIT_OK


def validate_evidence_refs(evidence: list[str], root: Path | None,
                           crew_dir: Path | None) -> list[str]:
    try:
        return crew_evidence.validate_evidence_refs(evidence, root, crew_dir)
    except crew_evidence.EvidenceError as exc:
        raise CrewMsgError(str(exc)) from exc
