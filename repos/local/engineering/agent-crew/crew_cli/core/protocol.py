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
import re
from datetime import UTC, datetime
from pathlib import Path

from . import paths as crew_paths
from . import util as crew_util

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
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso_from_epoch(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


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
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]  # noqa: S324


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


def derive_state(events: list[dict]) -> dict:  # noqa: C901, PLR0912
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


