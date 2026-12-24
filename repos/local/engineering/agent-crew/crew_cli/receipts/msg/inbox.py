"""crew_cli.receipts.inbox（T271 迁自 scripts/crew-msg.py）。"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

from ...core import identity as crew_identity
from ...core import triage as crew_triage
from .common import (
    DIGEST_MAX_BYTES,
    DIGEST_MAX_LINES,
    EXIT_OK,
    EXIT_PUSH_FAILED,
    LS_ALL_MAX_BYTES,
    LS_ALL_MAX_LINES,
    LS_DEFAULT_SINCE_SECONDS,
    LS_SUMMARY_CLIP,
    LS_SUMMARY_MAX_BYTES,
    LS_SUMMARY_MAX_LINES,
    TODO_MAX_BYTES,
    TODO_MAX_LINES,
    CrewMsgError,
)
from .deliver import audit_delivery, deliver_receipt, record_delivery
from .store import (
    _project_root_from_crew,
    list_receipts,
    load_read_cursor,
    mark_receipts_read,
    read_receipt,
)
from .write import _print_push


def _ls_mark_read(args, crew_dir: Path, warnings: list[str]) -> dict:
    """执行 `ls --mark-read` 的 id 解析与标读；跳过/游标告警并入 warnings。"""
    if args.all and args.receipt_ids:
        raise CrewMsgError("--mark-read 的 --all 与显式 receipt_id 不能同时使用")
    skip_missing = False
    if args.all:
        ids = [item["receipt_id"]
               for item in list_receipts(crew_dir, status=args.status)]
        skip_missing = True
    elif args.receipt_ids:
        ids = list(args.receipt_ids)
    else:
        raise CrewMsgError(
            "ls --mark-read 需要 receipt_id 或 --all"
            "（例：ls --mark-read r-1 / ls --mark-read --all）"
        )
    mark_result = mark_receipts_read(crew_dir, ids, skip_missing=skip_missing)
    if mark_result["skipped"]:
        preview = ", ".join(mark_result["skipped"][:3])
        more = " 等" if len(mark_result["skipped"]) > 3 else ""
        warnings.append(
            f"ls --mark-read --all 跳过 {len(mark_result['skipped'])} 条"
            f"文件名与 receipt_id 均未命中的回执（{preview}{more}）："
            "未标记（inbox 文件仍是真源）"
        )
    if mark_result["warning"]:
        warnings.append(mark_result["warning"])
    return mark_result


def _ls_scope(crew_dir: Path) -> tuple[str, str]:
    """本工位身份 (agent, pane)：优先运行身份解析，失败回落 env claim。"""
    pane = str(os.environ.get("HERDR_PANE_ID", "")).strip()
    agent = ""
    if pane:
        try:
            result = crew_identity.resolve_identity(_project_root_from_crew(crew_dir))
            if result.ok and result.identity is not None:
                agent = result.identity.agent
        except Exception:  # noqa: BLE001 - 身份解析失败按未解析处理
            agent = ""
    if not agent:
        agent = str(os.environ.get("CREW_AGENT_NAME", "")).strip()
    return agent, pane


def _receipt_ts_value(receipt: dict) -> float | None:
    try:
        return datetime.fromisoformat(
            str(receipt.get("ts") or "").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _ls_since_cutoff(value: str | None) -> float | None:
    if value is None:
        return time.time() - LS_DEFAULT_SINCE_SECONDS
    text = value.strip()
    match = re.fullmatch(r"(\d+)([smhd])", text)
    if match:
        amount = int(match.group(1))
        unit = {"s": 1, "m": 60, "h": 3600, "d": 86400}[match.group(2)]
        return time.time() - amount * unit
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError as exc:
        raise CrewMsgError(f"--since 只收 24h/7d/30m 或 ISO 时间：{value}") from exc


def _receipt_relevant(receipt: dict, agent: str, pane: str,
                      crew_dir: Path) -> bool:
    """本工位相关＝发给我的（to）或路由到我 pane 的（work_slot），不含自己发出的回执。

    T199：`to=helm/firstmate` 泛化名经 `crew_identity.resolve_recipient_names`
    解析为当前实例，与 guard 归属同源。
    """
    to = str(receipt.get("to") or "").strip()
    if to:
        if to == agent:
            return True
        return agent in crew_identity.resolve_recipient_names(
            _project_root_from_crew(crew_dir), to)
    work_slot = str(receipt.get("work_slot") or "").strip()
    return bool(work_slot and pane and work_slot == pane)


LS_FIELD_CLIPS = {
    "receipt_id": 64,
    "ts": 32,
    "status": 16,
    "from": 64,
    "task": 120,
}


def _short_receipt(receipt: dict) -> dict:
    """短回执字段；所有字段限宽，畸形超长 task/receipt_id 不会撑爆输出。"""
    data = {
        key: _clip_text(str(receipt.get(key) or ""), limit)
        for key, limit in LS_FIELD_CLIPS.items()
    }
    data["summary"] = _clip_text(str(receipt.get("summary") or ""), LS_SUMMARY_CLIP)
    triage = crew_triage.receipt_triage(receipt)
    if triage["count"]:
        data["triage_count"] = triage["count"]
        data["triage_hint"] = crew_triage.triage_hint(triage["count"])
    return data


def _emit_json(payload: dict, max_bytes: int, pointer: str = "",
               next_pointer: bool = False) -> None:
    """JSON 输出也按字节封顶：超限从尾部丢回执并置 truncated + 原文指针（T187 P1-1）。"""
    def _mark_truncated() -> None:
        payload["truncated"] = True
        next_offset = payload.get("next_offset") if next_pointer else None
        if next_offset is not None:
            payload["pointer"] = f"下一页 --offset {next_offset}"
        elif pointer:
            payload["pointer"] = pointer

    if payload.get("truncated"):
        _mark_truncated()
    while True:
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        if len(text.encode("utf-8")) <= max_bytes:
            break
        kept = payload.get("receipts")
        if not isinstance(kept, list) or not kept:
            break
        kept.pop()
        if "next_offset" in payload:
            next_offset = int(payload.get("offset") or 0) + len(kept)
            payload["next_offset"] = (
                next_offset if next_offset < int(payload.get("count") or 0) else None)
        _mark_truncated()
    print(text)


def _clip_text(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"


def _short_line(receipt: dict) -> str:
    data = _short_receipt(receipt)
    line = (f"{data['receipt_id']}\t{data['status']}\t{data['from']}\t"
            f"{data['task']}\t{data['summary']}")
    if data.get("triage_count"):
        line += f" ｜{data['triage_hint']}"
    return line


def _digest_line(receipt: dict) -> str:
    """digest 行：正文按 48 字符截断，待分诊提示保留在截断之外。"""
    data = _short_receipt(receipt)
    base = (f"{data['receipt_id']} {data['status']} {data['from']} "
            f"{data['task']} {data['summary']}")
    line = _clip_text(base, 48)
    if data.get("triage_count"):
        line += f" ｜{data['triage_hint']}"
    return line


def _cap_lines(lines: list[str], max_bytes: int, max_lines: int,
               pointer: str) -> tuple[list[str], bool]:
    kept: list[str] = []
    used = 0
    truncated = False
    for line in lines:
        cost = len(line.encode("utf-8")) + 1
        if len(kept) >= max_lines or used + cost > max_bytes - len(pointer) - 1:
            truncated = True
            break
        kept.append(line)
        used += cost
    if truncated and pointer:
        kept.append(pointer)
    return kept, truncated


def _filter_default_ls(receipts: list[dict], crew_dir: Path,
                       args, warnings: list[str]) -> tuple[list[dict], dict]:
    """默认摘要口径：本工位 + 未读或近 N 天；--all/身份不可解析时不过滤（仍限长）。"""
    agent, pane = _ls_scope(crew_dir)
    read_map, cursor_warning = load_read_cursor(crew_dir)
    if cursor_warning and cursor_warning not in warnings:
        warnings.append(cursor_warning)
    cutoff = _ls_since_cutoff(getattr(args, "since", None))
    scoped = bool(agent) and not getattr(args, "all", False)
    result: list[dict] = []
    for receipt in receipts:
        unread = receipt.get("receipt_id") not in read_map
        if getattr(args, "unread", False) and not unread:
            continue
        if not getattr(args, "all", False):
            if scoped and not _receipt_relevant(receipt, agent, pane, crew_dir):
                continue
            stamp = _receipt_ts_value(receipt)
            if scoped and not unread and stamp is not None and cutoff is not None \
                    and stamp < cutoff:
                continue
        result.append(receipt)
    return result, {"scoped": scoped, "agent": agent, "pane": pane}


def _ls_json_output(args, scope: dict, receipts: list[dict], mark_result) -> None:
    """ls --json 输出：短字段 + 字节封顶（默认 2KB、--all 8KB/页）。"""
    if mark_result is not None:
        payload = dict(mark_result)
        payload["receipts"] = [_short_receipt(item) for item in receipts]
        _emit_json(payload, LS_ALL_MAX_BYTES,
                   pointer="完整：crew msg ls --all --json")
        return
    offset = max(0, int(getattr(args, "offset", 0) or 0))
    page = (receipts[offset:offset + LS_ALL_MAX_LINES] if args.all
            else receipts[:LS_SUMMARY_MAX_LINES])
    payload = {
        "scope": scope,
        "count": len(receipts),
        "offset": offset,
        "next_offset": offset + len(page) if offset + len(page) < len(receipts) else None,
        "receipts": [_short_receipt(item) for item in page],
        "truncated": offset + len(page) < len(receipts),
    }
    _emit_json(payload, LS_ALL_MAX_BYTES if args.all else LS_SUMMARY_MAX_BYTES,
               pointer="全量：crew msg ls --all（分页）",
               next_pointer=bool(args.all))


def _cmd_ls(args, crew_dir: Path) -> int:  # noqa: C901, PLR0912
    warnings: list[str] = []
    mark_result = None
    if getattr(args, "quiet", False) and not args.mark_read:
        raise CrewMsgError("--quiet 只配合 --mark-read 使用（例：ls --mark-read --quiet r-1）")
    if args.mark_read:
        mark_result = _ls_mark_read(args, crew_dir, warnings)
    elif args.receipt_ids:
        raise CrewMsgError(
            "receipt_id 只配合 --mark-read 使用（例：ls --mark-read r-1）")

    receipts = list_receipts(crew_dir, status=args.status)
    receipts, scope = _filter_default_ls(receipts, crew_dir, args, warnings)
    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)

    if mark_result is not None and getattr(args, "quiet", False):
        # T84：--quiet 只标读，不打印摘要/游标行（供已注入回执核收）
        return EXIT_OK

    if args.json:
        _ls_json_output(args, scope, receipts, mark_result)
        return EXIT_OK
    if mark_result is not None:
        # S1：默认只回计数与游标路径（200+ 条回显约 17KB 噪声）；--verbose 保留旧展开能力。
        line = f"已读游标：标记 {len(mark_result['marked'])} 条"
        if args.verbose and mark_result["marked"]:
            line += f"（{', '.join(mark_result['marked'])}）"
        line += (
            f"，此前已读 {len(mark_result['already_read'])} 条；"
            f"游标 {mark_result['cursor']}"
        )
        print(line)
        if not args.verbose:
            print("（标记明细用 --verbose 展开；结构化用 --json）")
            return EXIT_OK
    if not receipts:
        print("(无未读回执)" if args.unread else "(无回执)")
        return EXIT_OK
    if args.all:
        offset = max(0, int(getattr(args, "offset", 0) or 0))
        window = receipts[offset:offset + LS_ALL_MAX_LINES]
        lines = [_short_line(item) for item in window if "error" not in item]
        next_offset = offset + len(window)
        pointer = (f"…另有 {max(0, len(receipts) - next_offset)} 条"
                   f"（--all --offset {next_offset}）"
                   if next_offset < len(receipts) else "")
        lines, truncated = _cap_lines(lines, LS_ALL_MAX_BYTES,
                                      LS_ALL_MAX_LINES, pointer)
        if pointer and not truncated:
            lines.append(pointer)
        elif pointer and not lines[-1].startswith("…"):
            lines[-1] = pointer
        print("\n".join(lines))
        return EXIT_OK
    lines = [_short_line(item) for item in receipts if "error" not in item]
    lines, truncated = _cap_lines(lines, LS_SUMMARY_MAX_BYTES,
                                  LS_SUMMARY_MAX_LINES, "…")
    if truncated:
        hidden = len(receipts) - (len(lines) - 1)
        lines[-1] = f"…另有 {max(0, hidden)} 条（全量用 --all）"
    print("\n".join(lines))
    return EXIT_OK


def _cmd_todo(args, crew_dir: Path) -> int:
    """T187 追加：总舵 todo 摘要（未读 + 待处置回执，≤10 条 / ≤2KB）。"""
    receipts = list_receipts(crew_dir, status=args.status)
    read_map, _warning = load_read_cursor(crew_dir)
    actionable = [
        item for item in receipts
        if item.get("receipt_id") not in read_map
        or item.get("status") in ("blocked", "captain")
    ]
    actionable.sort(key=lambda item: str(item.get("ts", "")), reverse=True)
    counts: dict[str, int] = {}
    for item in actionable:
        key = str(item.get("status"))
        counts[key] = counts.get(key, 0) + 1
    if args.json:
        _emit_json({
            "count": len(actionable),
            "status_counts": counts,
            "receipts": [_short_receipt(item) for item in actionable[:TODO_MAX_LINES]],
            "truncated": len(actionable) > TODO_MAX_LINES,
        }, TODO_MAX_BYTES, pointer="完整列表：crew msg ls --unread --json")
        return EXIT_OK
    head = (f"# 待处置回执（{len(actionable)} 条；"
            + " ".join(f"{key}={value}" for key, value in sorted(counts.items())) + "）")
    pointer = f"…另有 {max(0, len(actionable) - TODO_MAX_LINES)} 条（crew msg ls --unread --json）"  # noqa: E501
    lines, _truncated = _cap_lines(
        [_clip_text(_short_line(item), 40) for item in actionable],
        TODO_MAX_BYTES, TODO_MAX_LINES, pointer)
    print("\n".join([head, *lines]))
    return EXIT_OK


def _cmd_digest(args, crew_dir: Path) -> int:
    """T184：批量核收/汇总——done 未读自动标读，blocked/captain 留人工确认。"""
    receipts = list_receipts(crew_dir)
    read_map, _warning = load_read_cursor(crew_dir)
    actionable = [
        item for item in receipts
        if item.get("receipt_id") not in read_map
        or item.get("status") in ("blocked", "captain")
    ]
    processed: list[str] = []
    if not args.no_ack:
        to_ack = [str(item.get("receipt_id")) for item in actionable
                  if item.get("status") == "done"
                  and item.get("receipt_id") not in read_map]
        if to_ack:
            mark_receipts_read(crew_dir, to_ack)
            processed = to_ack
    actionable = [item for item in actionable
                  if item.get("receipt_id") not in processed]
    actionable.sort(key=lambda item: str(item.get("ts", "")), reverse=True)
    counts: dict[str, int] = {}
    kinds: dict[str, int] = {}
    triage_receipts = triage_findings = 0
    for item in actionable:
        counts[str(item.get("status"))] = counts.get(str(item.get("status")), 0) + 1
        kind = str(item.get("kind") or "work")
        kinds[kind] = kinds.get(kind, 0) + 1
        triage = crew_triage.receipt_triage(item)
        if triage["count"]:
            triage_receipts += 1
            triage_findings += triage["count"]
    if args.json:
        _emit_json({
            "count": len(actionable),
            "processed": len(processed),
            "status_counts": counts,
            "kind_counts": kinds,
            "triage_receipts": triage_receipts,
            "triage_findings": triage_findings,
            "receipts": [_short_receipt(item) for item in actionable[:DIGEST_MAX_LINES]],
            "truncated": len(actionable) > DIGEST_MAX_LINES,
        }, DIGEST_MAX_BYTES, pointer="完整列表：crew msg ls --unread --json")
        return EXIT_OK
    head = (f"# 回执汇总（待处置 {len(actionable)} 条；已核收 {len(processed)} 条；"
            + " ".join(f"{key}={value}" for key, value in sorted(counts.items()))
            + (f"；含待分诊回执 {triage_receipts} 条（发现 {triage_findings} 条）"
               if triage_receipts else "")
            + "）")
    pointer = f"…另有 {max(0, len(actionable) - DIGEST_MAX_LINES)} 条（crew msg ls --unread --json）"  # noqa: E501
    lines, _truncated = _cap_lines(
        [_digest_line(item) for item in actionable],
        DIGEST_MAX_BYTES, DIGEST_MAX_LINES, pointer)
    print("\n".join([head, *lines]))
    if processed:
        print(f"已自动核收 {len(processed)} 条 done 回执（blocked/captain 用 "
              f"`crew msg ack <id> --confirm`）", file=sys.stderr)
    return EXIT_OK


def _cmd_read(args, crew_dir: Path) -> int:
    receipt = read_receipt(crew_dir, args.receipt_id)
    payload = dict(receipt)
    triage = crew_triage.receipt_triage(receipt)
    if triage["count"]:
        payload["triage_count"] = triage["count"]
        payload["triage_hint"] = crew_triage.triage_hint(triage["count"])
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if args.mark_read:
        # T84/FB-067：读→判→标读一步完成；标读失败按错误返回，绝不静默。
        result = mark_receipts_read(crew_dir, [args.receipt_id])
        print(f"已标读：{', '.join(result['marked']) or args.receipt_id}", file=sys.stderr)
    return EXIT_OK


def _cmd_ack(args, crew_dir: Path) -> int:
    """T176 A3：核收确认——done 自动标读；blocked/captain 需 --confirm。"""
    receipt = read_receipt(crew_dir, args.receipt_id)
    status = str(receipt.get("status") or "")
    marked = status == "done" or bool(getattr(args, "confirm", False))
    marked_ids: list[str] = []
    if marked:
        result = mark_receipts_read(crew_dir, [args.receipt_id])
        marked_ids = result["marked"] or [args.receipt_id]
    if getattr(args, "json", False):
        print(json.dumps({
            "receipt_id": receipt.get("receipt_id") or args.receipt_id,
            "status": status, "marked": marked, "marked_ids": marked_ids,
        }, ensure_ascii=False, indent=2))
        return EXIT_OK
    if marked:
        print(f"已确认 {args.receipt_id}（status={status}，已标读）")
    else:
        print(f"已读取 {args.receipt_id}（status={status}，未标读）")
        print(
            f"blocked/captain 需人工确认后加 --confirm 再标读："
            f"crew msg ack {args.receipt_id} --confirm", file=sys.stderr)
    return EXIT_OK


def _cmd_push(args, crew_dir: Path) -> int:
    receipt = read_receipt(crew_dir, args.receipt_id)
    result = deliver_receipt(
        receipt,
        crew_dir,
        to=args.to,
        target_runtime=args.target_runtime,
        via=args.via,
        timeout=args.timeout,
    )
    recorded, record_error = record_delivery(
        crew_dir, receipt["receipt_id"], audit_delivery(result, args.via))
    if not recorded:
        print(f"warning: 回执未记录投递通道：{record_error}", file=sys.stderr)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_push(result)
    if not result.get("ok") and result.get("error"):
        print(f"error: 推送失败（回执仍成立）: {result['error']}", file=sys.stderr)
    return EXIT_OK if result.get("ok") else EXIT_PUSH_FAILED
