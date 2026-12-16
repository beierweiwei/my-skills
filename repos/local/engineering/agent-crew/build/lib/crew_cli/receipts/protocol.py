"""crew_cli.receipts.protocol（T271 迁自 scripts/crew_protocol.py 的 receipt/backfill 切片）。

generic 任务协议复用 crew_cli.core.protocol；本模块只补 receipt 派生、合规判定、回填与影子报告。"""

from __future__ import annotations

import re
from pathlib import Path

from ..core.protocol import (
    EVIDENCE_SCHEMES,
    FLOW_RE,
    IMAGE_SUFFIXES,
    TASK_ID_RE,
    _rev_value,
    _slug,
    append_event,
    derive_state,
    norm_deps,
    normalize_task,
    now_ts,
    parse_ts,
    priority_value,
    protocol_start,
    read_events,
    save_aliases,
)


def dependency_outcome(task_id: str, tasks: dict[str, dict]) -> str:
    """依赖终态：'satisfied' / 'failed' / 'pending'。

    满足 = 依赖 done 且 verdict != FAIL；失败 = 依赖 cancelled 或 verdict=FAIL。
    """
    rec = tasks.get(task_id) or {}
    for dep in norm_deps(rec.get("depends_on")):
        dep_rec = tasks.get(dep)
        if dep_rec is None:
            return "pending"
        state = dep_rec.get("state")
        verdict = str(dep_rec.get("verdict") or "").upper()
        if state == "cancelled" or verdict == "FAIL":
            return "failed"
        if state != "done":
            return "pending"
    return "satisfied"


def ready_order(tasks: dict[str, dict], levels=()) -> list[str]:
    """ready 队列排序：priority（0 最高）+ created_at + id，返回任务 ID。"""
    ready = [(ident, rec) for ident, rec in tasks.items()
             if rec.get("state") == "ready"]
    ready.sort(key=lambda item: (
        priority_value(item[1].get("priority"), levels),
        str(item[1].get("created") or ""),
        item[0]))
    return [ident for ident, _ in ready]


def next_revision(events: list[dict], ident: str, kind: str = "task") -> int:
    state = derive_state(events)
    bucket = state["tasks"] if kind == "task" else state["slots"]
    return _rev_value(bucket.get(ident, {}).get("rev")) + 1


def receipt_kind(receipt: dict) -> str:
    value = str(receipt.get("kind") or "").strip()
    return value or "work"


ROLE_KIND_HINTS = (
    ("reviewer", "review"),
    ("scout", "scout"),
    ("planner", "design"),
    ("runner", "ops"),
)


COMPLETION_VALUES = ("complete", "partial", "none")


def derive_kind(receipt: dict, role: str = "") -> str:
    """kind：显式 > 角色推断 > 默认 work；不静默编造具体类型。"""
    explicit = str(receipt.get("kind") or "").strip()
    if explicit:
        return explicit
    ident = str(role or receipt.get("from") or "").lower()
    for marker, kind in ROLE_KIND_HINTS:
        if marker in ident:
            return kind
    return "work"


def _evidence_type_from_item(item) -> str:  # noqa: C901
    text = str(item or "").strip()
    low = text.lower()
    if not low:
        return ""
    if low.startswith(("real-run:", "run:")):
        return "real-run"
    if low.startswith("dry-run:"):
        return "dry-run"
    if low.startswith(("review-commit:", "review:")):
        return "review"
    if low.startswith("unit/"):
        return "unit"
    if low.startswith("integration"):
        return "integration"
    if low.startswith(("e2e/", "e2e:")):
        return "e2e"
    if low.startswith(("repro:", "repro/")):
        return "repro"
    if low.startswith(("regression:", "regression/")):
        return "regression"
    if (low.startswith("gate:") or "doctor" in low or "audit" in low
            or "crew-lint" in low):
        return "gate"
    if low.endswith(IMAGE_SUFFIXES):
        return "screenshot"
    return ""


def derive_evidence_type(receipt: dict) -> str:
    """证据类型：显式 > kind=review 默认 review > 证据前缀/命令推导。

    推不出时返回空串（保持缺失），不再标 `legacy`；`legacy` 仅存量回填使用。
    """
    explicit = str(receipt.get("evidence_type") or "").strip()
    if explicit:
        return explicit
    kind = receipt_kind(receipt)
    if kind == "review":
        return "review"
    for item in receipt.get("evidence") or []:
        derived = _evidence_type_from_item(item)
        if derived:
            return derived
    if kind == "ops":
        return "real-run"
    return ""


def derive_task_id(task: str, ticket: str = "", refs=None) -> str:  # noqa: C901, PLR0912
    """任务 ID：T\\d+/flow: 直接用；否则从 ticket/plan 路径提取 T\\d+；
    再否则由路径推导 `flow:<flow>/<slug>`。原 task 保留为 alias。"""
    text = str(task or "").strip()
    if text:
        if TASK_ID_RE.match(text) or FLOW_RE.match(text):
            return text
        match = re.search(r"\bT\d+\b", text)
        if match:
            return match.group(0)
    candidates: list[str] = []
    if ticket:
        candidates.append(str(ticket))
    for ref in refs or []:
        if isinstance(ref, dict) and ref.get("kind") == "plan":
            path = str(ref.get("path") or "").strip()
            if path:
                candidates.append(path)
    for value in candidates:
        match = (re.search(r"\bT\d+\b", Path(value).name)
                 or re.search(r"\bT\d+\b", value))
        if match:
            return match.group(0)
    if candidates:
        path = Path(candidates[0])
        parts = path.parts
        flow = ""
        for index, part in enumerate(parts[:-1]):
            if part in (".planning", "planning"):
                flow = parts[index + 1] if index + 1 < len(parts) - 1 else ""
                break
        if path.stem:
            return f"flow:{flow or 'adhoc'}/{_slug(path.stem)}"
    if text:
        # 兜底沿用 ADR §2.2 归一化（flow:legacy/<slug>），仍是合法 task_id。
        normalized, _ = normalize_task(text)
        return normalized
    return ""


def derive_completion(receipt: dict) -> str:
    """完成度：done 无 remaining→complete，有→partial；blocked→partial/none。"""
    explicit = str(receipt.get("completion") or "").strip()
    if explicit in COMPLETION_VALUES:
        return explicit
    status = str(receipt.get("status") or "").strip().lower()
    remaining = [item for item in (receipt.get("remaining") or [])
                 if str(item).strip()]
    if status == "done":
        return "partial" if remaining else "complete"
    if status == "blocked":
        return "partial" if remaining else "none"
    return ""


def derive_receipt_fields(receipt: dict, *, ticket: str = "",
                          role: str = "") -> dict:
    """写前自动派生（显式字段优先）；返回本次补写的字段，不静默覆盖。"""
    derived: dict = {}
    if not str(receipt.get("task_id") or "").strip():
        task_id = derive_task_id(
            str(receipt.get("task") or ""), ticket=ticket,
            refs=receipt.get("task_refs"))
        if task_id:
            receipt["task_id"] = task_id
            derived["task_id"] = task_id
    if not str(receipt.get("kind") or "").strip():
        kind = derive_kind(receipt, role=role)
        receipt["kind"] = kind
        derived["kind"] = kind
    if not str(receipt.get("evidence_type") or "").strip():
        evidence_type = derive_evidence_type(receipt)
        if evidence_type:
            receipt["evidence_type"] = evidence_type
            derived["evidence_type"] = evidence_type
    if not str(receipt.get("completion") or "").strip():
        completion = derive_completion(receipt)
        if completion:
            receipt["completion"] = completion
            derived["completion"] = completion
    return derived


def evidence_issue(pointer: str, root: Path | None = None) -> str:
    """证据指针 scheme 校验；返回问题文本，空表示通过或未知 scheme 放行。

    仅供测试/下游显式调用：写前闸门已收敛为三条规则，不再校验证据指针。

    scheme：file:/report:/commit:/cmd:/url:；file/report 校验存在，commit 校验
    有对象，cmd 记录字符串，未知 scheme 只记录不拦。
    """
    text = str(pointer or "").strip()
    if not text or ":" not in text:
        return ""
    scheme, rest = text.split(":", 1)
    scheme = scheme.strip().lower()
    if scheme not in EVIDENCE_SCHEMES:
        return ""
    if scheme in ("file", "report") and root is not None:
        target = Path(rest.strip())
        if not target.is_absolute():
            target = Path(root) / target
        if not target.exists():
            return f"证据不存在: {text}"
    if scheme == "commit" and root is not None and not rest.strip():
        return f"commit 证据缺对象: {text}"
    return ""


def compliance_issues(receipt: dict, *, ticket: str = "",
                      root: Path | None = None) -> list[str]:
    """新回执必填规则（统一模型）：只校验 task_id、done 证据、blocked/captain reason。"""
    probe = dict(receipt)
    derive_receipt_fields(probe, ticket=ticket,
                          role=str(probe.get("from") or ""))
    status = str(probe.get("status") or "").strip().lower()
    issues: list[str] = []
    if not str(probe.get("task_id") or "").strip():
        issues.append("缺 task_id")
    evidence = [str(item) for item in (probe.get("evidence") or [])
                if str(item).strip()]
    reason = str(probe.get("reason") or "").strip()
    if not reason:
        reason = "; ".join(
            str(item).strip() for item in (probe.get("missing") or [])
            if str(item).strip())
    # captain 权威契约（receipts.md:127）：status=captain + summary 即合法；
    # 缺省 reason 自动派生 need:decision，不要求调用方另填。
    if status == "captain" and not reason:
        reason = "need:decision"
    if status == "done" and not evidence:
        issues.append("done 缺 evidence")
    elif status in ("blocked", "captain") and not reason:
        issues.append("blocked 缺 reason（dependency:<id> 或 need:<missing>）")
    return issues


def done_judgement(receipt: dict, protocol_start_ts: str | None = None) -> dict:
    """统一模型：done 回执有证据即可完成；kind/evidence_type 仅元数据。"""
    evidence = [str(item) for item in (receipt.get("evidence") or []) if str(item).strip()]
    changed = [str(item) for item in (receipt.get("changed_files") or []) if str(item).strip()]
    commit = str(receipt.get("commit") or "").strip()
    window_legacy = bool(
        protocol_start_ts
        and (parse_ts(receipt.get("ts")) or 0) < (parse_ts(protocol_start_ts) or 0))
    result = {
        "ok": False, "reason": "", "kind": receipt_kind(receipt),
        "evidence_type": derive_evidence_type(receipt), "changed_files": len(changed),
        "commit": commit,
        "legacy_window": window_legacy,
    }
    if not evidence:
        result["reason"] = "missing evidence"
        return result
    result["ok"] = True
    return result


def classify_receipt(receipt: dict, protocol_start_ts: str | None = None) -> dict:
    task_raw = str(receipt.get("task") or "").strip()
    task_id, alias = normalize_task(task_raw)
    status = str(receipt.get("status") or "").strip().lower()
    row = {
        "receipt_id": str(receipt.get("receipt_id") or ""),
        "task": task_raw,
        "task_id": task_id,
        "alias": alias,
        "status": status,
        "ts": str(receipt.get("ts") or ""),
        "kind": receipt_kind(receipt),
        "evidence_type": derive_evidence_type(receipt),
        "class": "other",
        "judgement": None,
    }
    if str(receipt.get("kind") or "") == "notification":
        # inbox 里的通知文件不是回执，不参与回填/一致性统计。
        row["class"] = "notification"
        return row
    if not task_raw:
        row["class"] = "unclassified"
        return row
    if status == "done":
        judgement = done_judgement(receipt, protocol_start_ts)
        row["judgement"] = judgement
        row["class"] = "done_pass" if judgement["ok"] else "done_fail"
    elif status in ("blocked", "captain"):
        row["class"] = "blocked"
    else:
        row["class"] = "other"
    return row


def backfill(crew_dir: Path, receipts: list[dict], *, apply: bool,  # noqa: C901, PLR0912
             protocol_start_ts: str | None = None,
             by: str = "backfill") -> dict:
    """按 task 去重取最新且通过 §1.3 的 done 回执生成 done。

    dry-run 只统计；apply 追加事件并写 task_alias 映射，重复执行 no-op。
    """
    rows = [classify_receipt(r, protocol_start_ts) for r in receipts]
    done_rows = [row for row in rows if row["class"] in ("done_pass", "done_fail")]
    pass_rows = [row for row in done_rows if row["class"] == "done_pass"]
    latest: dict[str, dict] = {}
    for row in pass_rows:
        key = row["task_id"]
        current = latest.get(key)
        if current is None or (row["ts"], row["receipt_id"]) > (
                current["ts"], current["receipt_id"]):
            latest[key] = row
    aliases = {row["task_id"]: row["alias"] for row in rows if row["alias"]}
    events = read_events(crew_dir) if apply else []
    existing = derive_state(events)["tasks"] if apply else {}
    appended = 0
    skipped = 0
    conflicts = 0
    allowed = (None, "ready", "running", "blocked")
    for task_id, row in sorted(latest.items()):
        state = existing.get(task_id)
        if state and state.get("state") == "done":
            skipped += 1
            continue
        if state and state.get("state") not in allowed:
            conflicts += 1
            continue
        if not apply:
            continue
        rev = _rev_value(state.get("rev") if state else 0) + 1
        event = {
            "ts": row["ts"] or now_ts(),
            "kind": "task", "id": task_id, "action": "done",
            "from": "running", "to": "done",
            "key": f"task:{task_id}:done:{rev}", "rev": rev,
            "actor": row["receipt_id"], "source": "backfill",
            "evidence": row["receipt_id"],
            "note": f"backfill from {row['receipt_id']}",
        }
        if append_event(crew_dir, event):
            appended += 1
        else:
            skipped += 1
    if apply:
        save_aliases(crew_dir, aliases)
        if protocol_start_ts is None:
            protocol_start(crew_dir, create=True, by=by)
    summary: dict[str, int] = {}
    for row in rows:
        summary[row["class"]] = summary.get(row["class"], 0) + 1
    kinds: dict[str, int] = {}
    for row in done_rows:
        kinds[row["kind"]] = kinds.get(row["kind"], 0) + 1
    evidence_types: dict[str, int] = {}
    for row in done_rows:
        evidence_types[row["evidence_type"]] = evidence_types.get(
            row["evidence_type"], 0) + 1
    unclassified = sum(1 for row in rows if row["class"] == "unclassified")
    return {
        "mode": "apply" if apply else "dry-run",
        "total_receipts": len(rows),
        "done_receipts": len(done_rows),
        "classified": summary,
        "by_kind": kinds,
        "by_evidence_type": evidence_types,
        "alias_count": len(aliases),
        "unclassified": unclassified,
        "would_backfill": len(latest),
        "appended": appended,
        "skipped": skipped,
        "conflicts": conflicts,
        "protocol_start": protocol_start_ts or (
            protocol_start(crew_dir) if apply else None),
        "sample_aliases": dict(list(sorted(aliases.items()))[:10]),
    }


def shadow_report(events: list[dict], receipts: list[dict]) -> dict:
    """事件派生状态 vs 回执事实的逐任务一致性骨架。"""
    derived = derive_state(events)["tasks"]
    receipt_state: dict[str, str] = {}
    for receipt in sorted(receipts, key=lambda r: str(r.get("ts") or "")):
        task_id, _ = normalize_task(str(receipt.get("task") or ""))
        status = str(receipt.get("status") or "").lower()
        if status == "captain":
            status = "blocked"
        if status in ("done", "blocked"):
            state = "done" if status == "done" else "blocked"
            receipt_state[task_id] = state
    both = sorted(set(derived) & set(receipt_state))
    agree = [task for task in both if derived[task].get("state") == receipt_state[task]]
    disagree = [task for task in both if task not in agree]
    return {
        "tasks_with_events": len(derived),
        "tasks_with_receipts": len(receipt_state),
        "overlap": len(both),
        "agree": len(agree),
        "disagree": len(disagree),
        "agreement_ratio": round(len(agree) / len(both), 4) if both else None,
        "missing_events": sorted(set(receipt_state) - set(derived)),
        "extra_events": sorted(set(derived) - set(receipt_state)),
        "disagreements": [
            {"task": task, "events": derived[task].get("state"),
             "receipt": receipt_state[task]} for task in disagree
        ],
        "generated_at": now_ts(),
    }
