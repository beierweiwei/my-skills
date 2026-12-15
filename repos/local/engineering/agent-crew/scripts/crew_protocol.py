#!/usr/bin/env python3
"""W2 任务协议单一实现：统一任务域模型、事件校验、回填、guard 对账、影子报告。

统一任务域模型（2.2.98；取代 ADR-001 的 done_claimed/accepted 双阶段）：
- 一个 Task 实体，五状态 `ready / running / done / blocked / cancelled`；
- 真源 `<git-common-dir>/crew/events.jsonl`，只追加；状态由事件重放派生；
- 验收是独立任务（type=verification，done 带 verdict PASS|FAIL），不是原任务状态；
- 依赖为 DAG；满足 = 依赖 done 且 verdict≠FAIL；失败 = 依赖 cancelled 或 verdict=FAIL；
- blocked 以 reason 区分：dependency:<id>（不叫醒）/ need:<missing>（叫醒）；
- 旧状态（backlog/dispatched/review/done_claimed/accepted/archived/rejected/stalled）
  在 derive 层幂等映射为新五状态，事件日志 append-only、不重写；
- `heartbeat` / `meta` 为独立 kind，不参与任务状态派生，from/to 固定空串；
- 默认 `taskProtocol=on`：写状态事件、guard 对账生效；回执校验仍只 warn。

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

# 统一任务域模型（2.2.98）：一个 Task 实体、五状态、验收是独立任务。
# 状态迁移允许自循环，用于同一状态下更新 reason/verdict/archived_at 等字段。
TASK_FLOW = {
    "": {"ready"},
    "ready": {"ready", "running", "blocked", "cancelled"},
    "running": {"running", "done", "blocked", "cancelled"},
    "blocked": {"blocked", "running", "ready", "cancelled"},
    "done": {"done"},
    "cancelled": {"cancelled"},
}
SLOT_FLOW = {
    "starting": {"working"},
    "working": {"blocked", "done"},
    "blocked": {"working"},
    "done": {"closed"},
    "closed": set(),
}
TASK_STATES = {"ready", "running", "done", "blocked", "cancelled"}
TASK_INITIAL = ""
SLOT_STATES = set(SLOT_FLOW)
# 旧事件状态 → 新状态别名（derive 层幂等映射；事件日志 append-only）。
STATE_ALIAS = {
    "backlog": "ready",
    "dispatched": "running",
    "review": "done",
    "done_claimed": "done",
    "accepted": "done",
    "archived": "done",
    "rejected": "blocked",
    "stalled": "blocked",
}
BLOCKED_REASON_ALIAS = {"rejected": "need:rejected", "stalled": "need:stalled"}
TASK_TYPES = ("work", "verification")
VERDICTS = ("PASS", "FAIL")
EVIDENCE_SCHEMES = ("file", "report", "commit", "cmd", "url")
EVENT_KEYS = ("seq", "ts", "kind", "id", "action", "from", "to", "key", "rev")
HEARTBEAT_KINDS = ("heartbeat", "meta")
# 实体字段（事件可选携带，derive 累积）。
TASK_FIELDS = ("title", "type", "task_kind", "priority", "depends_on",
               "reason", "verdict", "archived_at")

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
    """旧状态别名映射为新状态；未知值原样返回。"""
    value = str(value or "").strip().lower()
    return STATE_ALIAS.get(value, value)


def norm_deps(value) -> list[str]:
    """依赖归一化：接受 list 或逗号/空白分隔字符串，去空去重保序。"""
    if value is None:
        return []
    items = value if isinstance(value, (list, tuple, set)) else str(value).split(",")
    out: list[str] = []
    for item in items:
        text = str(item).strip()
        if text and text not in out:
            out.append(text)
    return out


def priority_value(value, levels=()) -> int:
    """优先级归一化：数值直接用；有序级别表按位置（表首最高）；缺省 5。"""
    if value is None or str(value).strip() == "":
        return 5
    text = str(value).strip()
    try:
        return max(0, min(9, int(text)))
    except (TypeError, ValueError):
        pass
    ordered = [str(item) for item in levels]
    if text in ordered:
        # 有序表按比例映射到 0-9，表首最高优先。
        span = max(len(ordered) - 1, 1)
        return round(ordered.index(text) * 9 / span)
    return 5


def detect_cycle(deps: dict[str, list[str]]) -> list[str]:
    """返回参与依赖环的任务 ID（空表示无环）。只检查图内已知节点。"""
    graph = {node: [d for d in norm_deps(edges) if d in deps]
             for node, edges in deps.items()}
    visiting: set[str] = set()
    done: set[str] = set()
    cycle: list[str] = []

    def visit(node: str, path: list[str]) -> None:
        if node in done or cycle:
            return
        if node in visiting:
            cycle.extend(path[path.index(node):] if node in path else [node])
            return
        visiting.add(node)
        path.append(node)
        for dep in graph.get(node, []):
            visit(dep, path)
        path.pop()
        visiting.discard(node)
        done.add(node)

    for node in graph:
        visit(node, [])
        if cycle:
            break
    return cycle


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
    """读取 `.crew/orchestration.json`（旧 `.planning` 兼容）的 taskProtocol。"""
    try:
        cfg_path = Path(root) / ".crew" / "orchestration.json"
        if not cfg_path.is_file():
            cfg_path = Path(root) / ".planning" / "orchestration.json"
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return DEFAULT_MODE
    raw = data.get("taskProtocol")
    if raw is None:
        return DEFAULT_MODE
    mode = str(raw).strip().lower()
    return mode if mode in PROTOCOL_MODES else "off"


def lease_minutes(root: Path | str) -> int:
    try:
        cfg_path = Path(root) / ".crew" / "orchestration.json"
        if not cfg_path.is_file():
            cfg_path = Path(root) / ".planning" / "orchestration.json"
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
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
    frm = norm_state(str(obj.get("from")))
    if frm not in states and not (kind == "task" and frm == TASK_INITIAL):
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


def _task_record() -> dict:
    return {
        "title": "", "type": "", "task_kind": "", "status": None, "state": None,
        "owner": None, "priority": 5, "depends_on": [], "evidence": [],
        "reason": "", "verdict": None, "archived_at": None,
        "created": None, "updated": None, "last_key": None, "rev": None,
        "events": 0, "level": None,
    }


def _reason_for(ev: dict, raw_to: str) -> str:
    reason = str(ev.get("reason") or "").strip()
    if reason:
        return reason
    return BLOCKED_REASON_ALIAS.get(raw_to, "")


def derive_state(events: list[dict]) -> dict:
    """事件重放；heartbeat/meta 忽略；旧任务状态在 derive 层映射为新五状态。"""
    tasks: dict[str, dict] = {}
    slots: dict[str, dict] = {}
    for ev in events:
        if ev.get("kind") in HEARTBEAT_KINDS:
            continue
        if ev["kind"] == "task":
            rec = tasks.setdefault(ev["id"], _task_record())
        else:
            rec = slots.setdefault(ev["id"], {
                "state": None, "updated": None, "last_key": None, "rev": None,
                "owner": None, "level": None, "evidence": None, "events": 0,
            })
        raw_to = str(ev.get("to") or "").strip().lower()
        state = norm_state(raw_to)
        rec["state"] = state
        rec["updated"] = ev["ts"]
        rec["last_key"] = ev["key"]
        rec["rev"] = _rev_value(ev.get("rev"))
        rec["events"] += 1
        if ev["kind"] == "task":
            rec["status"] = state
            if rec["events"] == 1:
                rec["created"] = ev["ts"]
        if ev.get("owner"):
            rec["owner"] = ev["owner"]
        elif state == "running" and ev.get("actor"):
            rec["owner"] = ev["actor"]
        if ev.get("level"):
            rec["level"] = ev["level"]
        if ev.get("evidence"):
            for item in norm_deps(ev.get("evidence")):
                if item not in rec["evidence"]:
                    rec["evidence"].append(item)
        if ev["kind"] != "task":
            continue
        for field in ("title", "type", "task_kind", "archived_at"):
            if str(ev.get(field) or "").strip():
                rec[field] = str(ev[field]).strip()
        if ev.get("priority") is not None:
            rec["priority"] = priority_value(ev.get("priority"))
        if ev.get("depends_on") is not None:
            rec["depends_on"] = norm_deps(ev.get("depends_on"))
        if state == "blocked":
            rec["reason"] = _reason_for(ev, raw_to)
        elif raw_to not in BLOCKED_REASON_ALIAS:
            rec["reason"] = ""
        if state == "done" and ev.get("verdict"):
            rec["verdict"] = str(ev["verdict"]).strip().upper()
    return {"tasks": tasks, "slots": slots}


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


# ---- 存量回填（ADR §2.3）------------------------------------------------

def backfill(crew_dir: Path, receipts: list[dict], *, apply: bool,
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


def _protocol_event(ident: str, action: str, frm: str, to: str, rev: int, *,
                    now: float, actor: str = "", evidence: str = "", note: str = "",
                    source: str = "guard", **extra) -> dict:
    event = {
        "ts": iso_from_epoch(now), "kind": "task", "id": ident, "action": action,
        "from": frm, "to": to, "key": f"task:{ident}:{to}:{rev}", "rev": rev,
        "actor": actor, "source": source, "evidence": evidence, "note": note,
    }
    event.update(extra)
    return event


def _failed_deps(ident: str, tasks: dict) -> list[str]:
    """返回 ident 的失败依赖 ID（依赖 cancelled 或 verdict=FAIL）。"""
    failed = []
    for dep in norm_deps((tasks.get(ident) or {}).get("depends_on")):
        rec = tasks.get(dep) or {}
        if (rec.get("state") == "cancelled"
                or str(rec.get("verdict") or "").upper() == "FAIL"):
            failed.append(dep)
    return failed


def _pending_dep(ident: str, tasks: dict) -> str:
    """返回 ident 的首个未完成依赖 ID（空表示无；FAIL 由 _failed_deps 处理）。"""
    for dep in norm_deps((tasks.get(ident) or {}).get("depends_on")):
        rec = tasks.get(dep)
        if rec is None or rec.get("state") != "done":
            return dep
    return ""


def _stall_notices(ident, state, now, lease_seconds, guard_state, notify):
    """blocked(need:stalled) 的限次叫醒/升级；返回 notices。"""
    notices: list[dict] = []
    entry = guard_state.setdefault(ident, {
        "blocked_at": state.get("updated") or iso_from_epoch(now),
        "wakes": 0, "escalated": False})
    stalled_at = (parse_ts(entry.get("blocked_at"))
                  or parse_ts(state.get("updated")) or now)
    age = now - stalled_at
    if notify and age > 2 * lease_seconds and int(entry.get("wakes", 0)) < 2:
        entry["wakes"] = int(entry.get("wakes", 0)) + 1
        notices.append({"target": state.get("owner") or "helm", "kind": "wake",
                        "message": f"任务 {ident} stalled 超过 2×lease"})
    if notify and age > 3 * lease_seconds and not entry.get("escalated"):
        entry["escalated"] = True
        notices.append({"target": "helm", "kind": "escalate",
                        "message": f"任务 {ident} stalled 超过 3×lease"})
    return notices


def reconcile(events: list[dict], receipts: list[dict], *, now: float,
              lease_seconds: float, signals: dict[str, list[float]] | None = None,
              guard_state: dict | None = None,
              notify: bool = False) -> dict:
    """统一模型 guard 对账（纯函数，不落盘）。

    - 依赖 pending：ready → blocked(dependency:<id>)，不叫醒；
    - 依赖 failed：ready/running/blocked → blocked(need:dependency-failed) 且叫醒；
    - 依赖 satisfied：blocked(dependency) → ready；
    - running lease 超时 → blocked(need:stalled)；
    - 永不写 done（完成必须由 owner 带证据发起）。
    """
    signals = signals or {}
    guard_state = dict(guard_state or {})
    tasks = derive_state(events)["tasks"]
    out_events: list[dict] = []
    notices: list[dict] = []
    for ident, state in sorted(tasks.items()):
        current = state.get("state")
        if current not in ("ready", "running", "blocked"):
            continue
        rev = _rev_value(state.get("rev")) + 1
        deps = norm_deps(state.get("depends_on"))
        if deps:
            failed = _failed_deps(ident, tasks)
            if failed:
                if not (current == "blocked"
                        and str(state.get("reason") or "").startswith("need:dependency-failed")):
                    event = _protocol_event(
                        ident, "blocked", current, "blocked", rev, now=now,
                        actor="system", evidence="dependency-failed",
                        note=f"dependency failed: {', '.join(failed)}",
                        source="system", reason="need:dependency-failed")
                    out_events.append(event)
                if notify:
                    notices.append({
                        "target": "helm", "kind": "wake",
                        "message": f"任务 {ident} 依赖失败，需决定返工/改依赖/取消"})
                continue
            pending = _pending_dep(ident, tasks)
            if pending:
                if current == "ready":
                    event = _protocol_event(
                        ident, "blocked", current, "blocked", rev, now=now,
                        actor="system", evidence=f"dependency:{pending}",
                        note=f"waiting dependency {pending}",
                        source="system", reason=f"dependency:{pending}")
                    out_events.append(event)
                continue
            if current == "blocked" and str(state.get("reason") or "").startswith("dependency"):
                event = _protocol_event(
                    ident, "ready", current, "ready", rev, now=now,
                    actor="system", evidence="dependency-satisfied",
                    note="dependencies satisfied", source="system")
                out_events.append(event)
                guard_state.pop(ident, None)
                continue
        if current == "blocked":
            reason = str(state.get("reason") or "")
            if reason == "need:stalled":
                notices.extend(_stall_notices(
                    ident, state, now, lease_seconds, guard_state, notify))
            # 其他 blocked 由 owner/helm 显式恢复，guard 不动。
            continue
        if current == "running":
            last, external = _last_signal_ts(
                state, _task_receipts(receipts, ident), signals.get(ident, []), None)
            threshold = lease_seconds if external else 2 * lease_seconds
            base = last if last is not None else now
            if now - base > threshold:
                event = _protocol_event(
                    ident, "blocked", "running", "blocked", rev, now=now,
                    actor=state.get("owner") or "", evidence="lease-expired",
                    note=f"lease {int(lease_seconds)}s exceeded",
                    reason="need:stalled")
                out_events.append(event)
                guard_state[ident] = {"blocked_at": iso_from_epoch(now),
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
