#!/usr/bin/env python3
"""W2 任务协议单一实现：状态机扩展、事件校验、回填、guard 对账、影子报告。

ADR-001 r3（`.planning/token-optimization/adr-001-task-protocol.md`）：
- 真源 `<git-common-dir>/crew/events.jsonl`，只追加；状态由事件重放派生；
- 新任务状态链 ready -> dispatched -> running -> done_claimed -> accepted ->
  rejected（返工回 running）/ archived；旁路 blocked、stalled；任意 cancelled；
- 旧 `review` 只读映射为 `done_claimed`，新写入不产生 review；
- `heartbeat` / `meta` 为独立 kind，不参与任务状态派生，from/to 固定空串；
- 默认 `taskProtocol=on`：写状态事件、guard 对账生效；回执校验仍只 warn（P3 严格拒收未启用）；非法值回落 `off`。

本模块只依赖 stdlib 与 crew_paths/crew_util；CLI 入口见 crew-state.py。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import crew_paths
import crew_util

PROTOCOL_MODES = ("off", "shadow", "on")
DEFAULT_MODE = "on"
DEFAULT_LEASE_MINUTES = 45
LEASE_MINUTES_MAX = 60

TASK_FLOW = {
    "backlog": {"ready", "cancelled"},
    "ready": {"dispatched", "cancelled"},
    "dispatched": {"running", "stalled", "cancelled"},
    "running": {"done_claimed", "blocked", "stalled", "cancelled"},
    "blocked": {"running", "stalled", "cancelled"},
    "stalled": {"running", "blocked", "done_claimed", "cancelled"},
    "done_claimed": {"accepted", "rejected", "cancelled"},
    "accepted": {"archived", "cancelled"},
    "rejected": {"running", "cancelled"},
    "archived": {"cancelled"},
    "cancelled": set(),
}
SLOT_FLOW = {
    "starting": {"working"},
    "working": {"blocked", "done"},
    "blocked": {"working"},
    "done": {"closed"},
    "closed": set(),
}
TASK_STATES = set(TASK_FLOW)
SLOT_STATES = set(SLOT_FLOW)
STATE_ALIAS = {"review": "done_claimed"}
EVENT_KEYS = ("seq", "ts", "kind", "id", "action", "from", "to", "key", "rev")
HEARTBEAT_KINDS = ("heartbeat", "meta")

WORK_KINDS = {"work", "investigation", "design"}
REVIEW_KINDS = {"review", "ops"}
WORK_EVIDENCE_TYPES = {"unit", "integration", "e2e", "repro", "regression", "gate"}
REVIEW_EVIDENCE_TYPES = {"review", "real-run", "gate", "dry-run", "screenshot"}
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")

TASK_ID_RE = re.compile(r"^T\d+$")
T_SUFFIX_RE = re.compile(r"^(T\d+)-(.+)$")
FLOW_RE = re.compile(r"^flow:([^/]+)/(.+)$")
PREFIX_NUM_RE = re.compile(r"^([A-Za-z][A-Za-z0-9]*)-(\d+)-(.+)$")


def norm_state(value: str) -> str:
    return STATE_ALIAS.get(value, value)


def now_ts() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_from_epoch(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(value) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def crew_root(root: Path | str) -> Path:
    return crew_paths.crew_dir(Path(root).expanduser().resolve())


def events_path(crew_dir: Path) -> Path:
    return crew_dir / "events.jsonl"


def protocol_mode(root: Path | str) -> str:
    """读取 `.planning/orchestration.json` 的 taskProtocol；缺省=on，非法值回落 off。"""
    try:
        data = json.loads((Path(root) / ".planning" / "orchestration.json")
                          .read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return DEFAULT_MODE
    raw = data.get("taskProtocol")
    if raw is None:
        return DEFAULT_MODE
    mode = str(raw).strip().lower()
    return mode if mode in PROTOCOL_MODES else "off"


def lease_minutes(root: Path | str) -> int:
    try:
        data = json.loads((Path(root) / ".planning" / "orchestration.json")
                          .read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return DEFAULT_LEASE_MINUTES
    raw = data.get("taskLeaseMinutes", DEFAULT_LEASE_MINUTES)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_LEASE_MINUTES
    return max(1, min(LEASE_MINUTES_MAX, value))


def protocol_start_path(crew_dir: Path) -> Path:
    return crew_dir / "protocol-start.json"


def protocol_start(crew_dir: Path, create: bool = False, by: str = "") -> str | None:
    path = protocol_start_path(crew_dir)
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            value = str(data.get("protocolStart") or "").strip()
            if value:
                return value
        except (OSError, ValueError):
            pass
    if not create:
        return None
    value = now_ts()
    crew_dir.mkdir(parents=True, exist_ok=True)
    crew_util.atomic_write_json(path, {"protocolStart": value, "by": by})
    return value


def alias_path(crew_dir: Path) -> Path:
    return crew_dir / "task-alias.json"


def load_aliases(crew_dir: Path) -> dict[str, str]:
    path = alias_path(crew_dir)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def save_aliases(crew_dir: Path, aliases: dict[str, str]) -> None:
    if not aliases:
        return
    merged = load_aliases(crew_dir)
    merged.update({str(k): str(v) for k, v in aliases.items()})
    crew_util.atomic_write_json(alias_path(crew_dir), merged)


def _slug(text: str) -> str:
    slug = re.sub(r"[^0-9A-Za-z._-]+", "-", text).strip("-._").lower()
    if slug:
        return slug
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def normalize_task(task: str) -> tuple[str, str]:
    """按 ADR §2.2 归一化；返回 (task_id, alias)，alias 空串表示无需别名。"""
    text = str(task or "").strip()
    if not text:
        return "flow:legacy/unknown", text
    if TASK_ID_RE.match(text) or FLOW_RE.match(text):
        return text, ""
    match = T_SUFFIX_RE.match(text)
    if match:
        return match.group(1), match.group(2)
    match = PREFIX_NUM_RE.match(text)
    if match:
        return f"flow:{match.group(1)}-{match.group(2)}/{match.group(3)}", ""
    return f"flow:legacy/{_slug(text)}", text


def event_error(obj) -> str | None:
    if not isinstance(obj, dict):
        return "not an object"
    for key in EVENT_KEYS:
        if key not in obj:
            return f"missing {key}"
    kind = obj.get("kind")
    if kind not in ("task", "slot", *HEARTBEAT_KINDS):
        return "bad kind"
    if not isinstance(obj["seq"], int):
        return "bad seq"
    if kind in HEARTBEAT_KINDS:
        if obj.get("from") != "" or obj.get("to") != "":
            return "heartbeat/meta from/to must be empty"
        return None
    states = TASK_STATES if kind == "task" else SLOT_STATES
    if norm_state(str(obj.get("from"))) not in states:
        return "bad from state"
    if norm_state(str(obj.get("to"))) not in states:
        return "bad to state"
    return None


def scan_events(crew_dir: Path) -> tuple[list[dict], list[int], bool]:
    """宽容扫描：返回 (合法事件, 损坏行号, 是否有末尾半行)。"""
    path = events_path(crew_dir)
    if not path.exists():
        return [], [], False
    raw = path.read_bytes()
    if not raw:
        return [], [], False
    partial = not raw.endswith(b"\n")
    chunks = raw.split(b"\n")
    chunks.pop()
    events: list[dict] = []
    bad: list[int] = []
    for lineno, chunk in enumerate(chunks, 1):
        if not chunk.strip():
            bad.append(lineno)
            continue
        try:
            obj = json.loads(chunk.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            bad.append(lineno)
            continue
        if event_error(obj):
            bad.append(lineno)
            continue
        events.append(obj)
    return events, bad, partial


class CorruptEventLog(RuntimeError):
    """事件日志存在损坏行或末尾半行，需先 recover。"""


def read_events(crew_dir: Path) -> list[dict]:
    events, bad, partial = scan_events(crew_dir)
    if bad or partial:
        parts = []
        if bad:
            parts.append("corrupt line(s) " + ",".join(str(n) for n in bad))
        if partial:
            parts.append("partial trailing line")
        raise CorruptEventLog("; ".join(parts))
    return events


def _rev_value(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def derive_state(events: list[dict]) -> dict:
    """事件重放；heartbeat/meta 忽略，review 映射 done_claimed。"""
    tasks: dict[str, dict] = {}
    slots: dict[str, dict] = {}
    for ev in events:
        if ev.get("kind") in HEARTBEAT_KINDS:
            continue
        bucket = tasks if ev["kind"] == "task" else slots
        rec = bucket.setdefault(ev["id"], {
            "state": None, "updated": None, "last_key": None, "rev": None,
            "owner": None, "level": None, "evidence": None, "events": 0,
        })
        state = norm_state(str(ev.get("to")))
        rec["state"] = state
        rec["updated"] = ev["ts"]
        rec["last_key"] = ev["key"]
        rec["rev"] = _rev_value(ev.get("rev"))
        rec["events"] += 1
        if ev.get("owner"):
            rec["owner"] = ev["owner"]
        elif state == "dispatched" and ev.get("actor"):
            rec["owner"] = ev["actor"]
        if ev.get("level"):
            rec["level"] = ev["level"]
        if ev.get("evidence"):
            rec["evidence"] = ev["evidence"]
    return {"tasks": tasks, "slots": slots}


def next_revision(events: list[dict], ident: str, kind: str = "task") -> int:
    state = derive_state(events)
    bucket = state["tasks"] if kind == "task" else state["slots"]
    return _rev_value(bucket.get(ident, {}).get("rev")) + 1


def append_event(crew_dir: Path, event: dict) -> bool:
    """加锁读-判重-追加；同 key 已存在返回 False（no-op）。"""
    crew_dir.mkdir(parents=True, exist_ok=True)
    with crew_util.file_lock(crew_dir / "lock", exclusive=True):
        events = read_events(crew_dir)
        if any(ev.get("key") == event.get("key") for ev in events):
            return False
        event = dict(event)
        event["seq"] = max((ev.get("seq", 0) for ev in events), default=0) + 1
        if "ts" not in event:
            event["ts"] = now_ts()
        line = json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
        with open(events_path(crew_dir), "a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
    return True


# ---- 完成判据（ADR §1.3）------------------------------------------------

def receipt_kind(receipt: dict) -> str:
    value = str(receipt.get("kind") or "").strip()
    return value or "work"


# 角色 → 回执类型（工位名含标记即推断；显式 --kind 永远优先）。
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


def _evidence_type_from_item(item) -> str:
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


def derive_task_id(task: str, ticket: str = "", refs=None) -> str:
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


def compliance_issues(receipt: dict, *, ticket: str = "") -> list[str]:
    """新回执必填字段问题（先用派生探针补全）；写前校验与合规报告共用。"""
    probe = dict(receipt)
    derive_receipt_fields(probe, ticket=ticket,
                          role=str(probe.get("from") or ""))
    issues: list[str] = []
    status = str(probe.get("status") or "").strip().lower()
    kind = receipt_kind(probe)
    if not str(probe.get("task_id") or "").strip():
        issues.append("缺 task_id")
    if not [item for item in (probe.get("evidence") or [])
            if str(item).strip()]:
        issues.append("evidence 为空")
    evidence_type = derive_evidence_type(probe)
    changed = [item for item in (probe.get("changed_files") or [])
               if str(item).strip()]
    if kind in WORK_KINDS:
        if not evidence_type:
            issues.append("缺 evidence_type")
        elif evidence_type not in WORK_EVIDENCE_TYPES and not changed:
            issues.append(
                "work 需 changed_files 或 evidence_type∈unit/integration/"
                "e2e/repro/regression/gate")
    elif kind in REVIEW_KINDS:
        if evidence_type not in REVIEW_EVIDENCE_TYPES:
            issues.append(
                "review 需 evidence_type∈review/real-run/gate/dry-run/screenshot")
    if status == "done" and not str(probe.get("completion") or "").strip():
        issues.append("done 缺 completion")
    return issues


def done_judgement(receipt: dict, protocol_start_ts: str | None = None) -> dict:
    """按 ADR §1.3 判定一条 done 回执是否可生成 done_claimed。"""
    kind = receipt_kind(receipt)
    evidence = [str(item) for item in (receipt.get("evidence") or []) if str(item).strip()]
    changed = [str(item) for item in (receipt.get("changed_files") or []) if str(item).strip()]
    evidence_type = derive_evidence_type(receipt)
    window_legacy = bool(
        protocol_start_ts
        and (parse_ts(receipt.get("ts")) or 0) < (parse_ts(protocol_start_ts) or 0))
    result = {
        "ok": False, "reason": "", "kind": kind,
        "evidence_type": evidence_type, "changed_files": len(changed),
        "legacy_window": window_legacy,
    }
    if not evidence:
        result["reason"] = "missing evidence"
        return result
    if kind in REVIEW_KINDS:
        if evidence_type in REVIEW_EVIDENCE_TYPES:
            result["ok"] = True
            return result
        result["reason"] = "review/ops requires review|real-run|gate|dry-run|screenshot"
        return result
    # work/investigation/design，以及缺失 kind 按 work
    if changed:
        result["ok"] = True
        return result
    if evidence_type in WORK_EVIDENCE_TYPES:
        result["ok"] = True
        return result
    result["reason"] = "work requires changed_files or unit/integration/e2e/repro/regression/gate"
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


# ---- 存量回填（ADR §2.3）------------------------------------------------

def backfill(crew_dir: Path, receipts: list[dict], *, apply: bool,
             protocol_start_ts: str | None = None,
             by: str = "backfill") -> dict:
    """按 task 去重取最新且通过 §1.3 的 done 回执生成 done_claimed。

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
    for task_id, row in sorted(latest.items()):
        state = existing.get(task_id)
        if state and state.get("state") == "done_claimed":
            skipped += 1
            continue
        if state and state.get("state") not in (None, "backlog", "ready", "dispatched",
                                                "running", "blocked", "stalled", "rejected"):
            conflicts += 1
            continue
        if not apply:
            continue
        rev = _rev_value(state.get("rev") if state else 0) + 1
        event = {
            "ts": row["ts"] or now_ts(),
            "kind": "task", "id": task_id, "action": "done_claimed",
            "from": "running", "to": "done_claimed",
            "key": f"task:{task_id}:done_claimed:{rev}", "rev": rev,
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


# ---- guard 对账（ADR §3）------------------------------------------------

def _task_receipts(receipts: list[dict], task_id: str) -> list[dict]:
    matched = []
    for receipt in receipts:
        rid, _ = normalize_task(str(receipt.get("task") or ""))
        if rid == task_id:
            matched.append(receipt)
    return matched


def _last_signal_ts(state: dict, receipts: list[dict], signals: list[float],
                    dispatched_ts: float | None) -> tuple[float | None, bool]:
    """返回 (最后信号时间, 是否存在 dispatcher 之外的心跳信号)。"""
    values = [parse_ts(state.get("updated"))]
    values += [parse_ts(r.get("ts")) for r in receipts]
    values += list(signals)
    values = [value for value in values if value is not None]
    if dispatched_ts is not None:
        values = [value for value in values if value >= dispatched_ts]
    external = [value for value in values
                if dispatched_ts is None or value > dispatched_ts + 0.5]
    return (max(values) if values else dispatched_ts), bool(external)


def _in_current_cycle(events: list[dict], task_id: str, receipt_id: str) -> bool:
    cycle_start = 0
    rejected_open = False
    for index, ev in enumerate(events):
        if ev.get("kind") != "task" or ev.get("id") != task_id:
            continue
        state = norm_state(str(ev.get("to")))
        if state == "rejected":
            rejected_open = True
        elif rejected_open and state == "running":
            cycle_start = index
            rejected_open = False
    for ev in events[cycle_start:]:
        if (ev.get("kind") == "task" and ev.get("id") == task_id
                and norm_state(str(ev.get("to"))) == "done_claimed"
                and str(ev.get("evidence") or "") == receipt_id):
            return True
    return False


def _protocol_event(ident: str, action: str, frm: str, to: str, rev: int, *,
                    now: float, actor: str = "", evidence: str, note: str) -> dict:
    return {
        "ts": iso_from_epoch(now), "kind": "task", "id": ident, "action": action,
        "from": frm, "to": to, "key": f"task:{ident}:{to}:{rev}", "rev": rev,
        "actor": actor, "source": "guard", "evidence": evidence, "note": note,
    }


def _replay_done(events, receipts, ident, state, current, now):
    """凭已存在 owner done 回执按原键重放；同一周期同一 receipt 只一次。"""
    done = [r for r in receipts
            if str(r.get("status") or "").lower() == "done"
            and done_judgement(r)["ok"]]
    done.sort(key=lambda r: str(r.get("ts") or ""), reverse=True)
    if not done:
        return None
    receipt_id = str(done[0].get("receipt_id") or "")
    if not receipt_id or _in_current_cycle(events, ident, receipt_id):
        return None
    rev = _rev_value(state.get("rev")) + 1
    receipt_owner = str(done[0].get("work_slot") or "").strip()
    if not receipt_owner:
        return None
    owner = receipt_owner or state.get("owner") or ""
    return _protocol_event(
        ident, "done_claimed", current, "done_claimed", rev, now=now,
        actor=owner, evidence=receipt_id, note=f"guard replay {receipt_id}")


def _handle_stalled(ident, state, task_receipts, signals, dispatched_ts, now,
                    lease_seconds, guard_state, notify):
    """stalled 恢复/升级；返回 (event|None, notices)。"""
    notices: list[dict] = []
    rev = _rev_value(state.get("rev")) + 1
    last = _last_signal_ts(state, task_receipts, signals.get(ident, []),
                           dispatched_ts)[0]
    stalled_at = parse_ts(guard_state.get(ident, {}).get("stalled_at"))
    if last is not None and stalled_at is not None and last > stalled_at + 0.5:
        event = _protocol_event(
            ident, "running", "stalled", "running", rev, now=now,
            actor=state.get("owner") or "", evidence="heartbeat-resume",
            note="guard resume from stalled")
        guard_state.pop(ident, None)
        return event, notices
    entry = guard_state.setdefault(
        ident, {"stalled_at": state.get("updated") or iso_from_epoch(now),
                "wakes": 0, "escalated": False})
    stall_age = now - (stalled_at or now)
    if notify and stall_age > 2 * lease_seconds and entry.get("wakes", 0) < 2:
        entry["wakes"] = int(entry.get("wakes", 0)) + 1
        notices.append({"target": state.get("owner") or "helm", "kind": "wake",
                        "message": f"任务 {ident} stalled 超过 2×lease"})
    if notify and stall_age > 3 * lease_seconds and not entry.get("escalated"):
        entry["escalated"] = True
        notices.append({"target": "helm", "kind": "escalate",
                        "message": f"任务 {ident} stalled 超过 3×lease"})
    return None, notices


def _handle_active(ident, state, current, task_receipts, signals, dispatched_ts,
                   now, lease_seconds):
    """dispatched/running：补 running 声明或按 lease 标 stalled；返回事件列表。"""
    out: list[dict] = []
    rev = _rev_value(state.get("rev")) + 1
    last, external = _last_signal_ts(state, task_receipts, signals.get(ident, []),
                                     dispatched_ts)
    if current == "dispatched" and external:
        out.append(_protocol_event(
            ident, "running", "dispatched", "running", rev, now=now,
            actor=state.get("owner") or "", evidence="heartbeat",
            note="guard heartbeat declaration"))
        current = "running"
        rev += 1
    threshold = lease_seconds if external else 2 * lease_seconds
    base = last if last is not None else now
    if now - base > threshold:
        out.append(_protocol_event(
            ident, "stalled", current, "stalled", rev, now=now,
            actor=state.get("owner") or "", evidence="lease-expired",
            note=f"lease {int(lease_seconds)}s exceeded"))
    return out


def reconcile(events: list[dict], receipts: list[dict], *, now: float,
              lease_seconds: float, signals: dict[str, list[float]] | None = None,
              guard_state: dict | None = None,
              notify: bool = False) -> dict:
    """计算一轮 guard 对账结果（纯函数，不落盘，便于 tick 级测试）。

    - dispatched 且有 owner 心跳/回执 → running；
    - 有 owner done 回执 → 按原键重放 done_claimed（source=guard）；
    - lease 超时 → stalled；永不产生 accepted/rejected；
    - 返回 events（待追加）、notify（mode=on 时由调用方发送）。
    """
    signals = signals or {}
    guard_state = dict(guard_state or {})
    derived = derive_state(events)
    out_events: list[dict] = []
    notices: list[dict] = []
    for ident, state in sorted(derived["tasks"].items()):
        current = state.get("state")
        if current not in ("dispatched", "running", "blocked", "stalled"):
            continue
        task_events = [ev for ev in events if ev.get("kind") == "task"
                       and ev.get("id") == ident]
        dispatched_ts = None
        for ev in task_events:
            if norm_state(str(ev.get("to"))) == "dispatched":
                dispatched_ts = parse_ts(ev.get("ts"))
        task_receipts = _task_receipts(receipts, ident)
        if current == "blocked":
            # blocked 暂停 lease；恢复到 running 由 owner/helm 显式发起。
            continue
        replay = _replay_done(events, task_receipts, ident, state, current, now)
        if replay:
            out_events.append(replay)
            continue
        if current == "stalled":
            event, more = _handle_stalled(
                ident, state, task_receipts, signals, dispatched_ts, now,
                lease_seconds, guard_state, notify)
            if event:
                out_events.append(event)
            notices.extend(more)
            continue
        tasks_events = _handle_active(
            ident, state, current, task_receipts, signals, dispatched_ts, now,
            lease_seconds)
        out_events.extend(tasks_events)
        if any(ev["to"] == "stalled" for ev in tasks_events):
            guard_state[ident] = {"stalled_at": iso_from_epoch(now),
                                  "wakes": 0, "escalated": False}
    return {"events": out_events, "notify": notices, "state": guard_state}


# ---- 影子一致性（7 天窗口）--------------------------------------------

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
            state = "done_claimed" if status == "done" else "blocked"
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
