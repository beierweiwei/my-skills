#!/usr/bin/env python3
"""轻量编排状态机：任务/工位状态 + 事件日志（仅审计与恢复）。

任务（统一模型 2.2.98）："" -> ready -> running -> done；旁路 blocked；任意状态
      -> cancelled。验收是独立任务（type=verification，done 带 verdict PASS|FAIL）。
      旧状态（backlog/dispatched/review/done_claimed/accepted/archived/rejected/
      stalled）在 derive 层映射为新五状态，事件日志 append-only。
工位：starting -> working -> blocked/done -> closed；
      blocked <-> working；idle ≠ done；done 需回执；只有 closed 才删注册表记录。
真源：plan 仍是任务状态真源；本脚本只校验交付前置条件、追加事件、重放派生状态，不写 .planning。
事件：<git-common-dir>/crew/events.jsonl，一行一事件；应用状态可完全由日志重放重建。
幂等：幂等键 = <kind>:<id>:<目标状态>:<revision>；同键重复 transition 返回 0 且不追加事件。
并发：flock 排他锁 + 单次写入 + fsync；崩溃留下的末尾半行/损坏行由 recover 清理。
校验：工单/回执/占用/评审/抽验/归档工件由脚本检查；正常路径低输出。
退出码：0 成功（含幂等重复）；2 非法迁移或前置条件不满足；3 事件日志损坏（先 recover）。

工件约定（均在 <git-common-dir>/crew/，由 crew_paths.crew_dir 解析）：
  tickets/<id>.json   工单：goal|目标、acceptance|验收断言、boundary|边界规则（非空）
  inbox/*.json        回执：task、status(done|blocked|captain)、commit
                      （+可选 worktree/branch；旧 changed_files[] 可读）、
                      evidence[]、work_slot
  occupancy.json      文件占用：{<path>: <slot>} 或 {"files": {...}}
  registry.json       工位路由瘦表：{<slot>: {...}} 或 {"slots": {...}}

用法：
  python3 scripts/crew-state.py transition task T-1 ready --revision 1 \\
      --title 任务名 --priority 2 [--depends-on T-0]
  python3 scripts/crew-state.py transition task T-1 running --revision 1 --slot builder-1
  python3 scripts/crew-state.py transition task T-1 blocked --revision 1 \\
      --reason need:decision
  python3 scripts/crew-state.py transition task T-1 done --revision 1 \\
      --evidence cmd:"pytest -q" --owner builder-1
  python3 scripts/crew-state.py transition task V-1 done --revision 1 \\
      --type verification --verdict PASS --evidence report:review.md
  python3 scripts/crew-state.py transition task T-1 cancelled --revision 1 --note 原因
  python3 scripts/crew-state.py transition slot builder-1 working --revision 1
  python3 scripts/crew-state.py status|derive|history|validate|recover|ready|migrate
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from ..core import protocol as _core_protocol  # W2 任务协议单一实现
from ..core import util as crew_util  # flock / 原子写唯一实现
from ..core.paths import CrewPathsError, crew_dir
from ..receipts import protocol as _receipt_protocol


class _ProtocolProxy:
    """组合 core/receipts 协议：ops 域作为接口层可依赖下方域。"""

    def __getattr__(self, name):
        for mod in (_core_protocol, _receipt_protocol):
            if name in mod.__dict__:
                return mod.__dict__[name]
        raise AttributeError(name)


protocol = _ProtocolProxy()

TASK_FLOW = protocol.TASK_FLOW
SLOT_FLOW = protocol.SLOT_FLOW
TASK_STATES = protocol.TASK_STATES
SLOT_STATES = protocol.SLOT_STATES
EVENT_KEYS = protocol.EVENT_KEYS

EXIT_OK, EXIT_REJECT, EXIT_CORRUPT = 0, 2, 3


class Rejected(Exception):
    """非法迁移、前置条件不满足或工件缺失。"""


class Corrupt(Exception):
    """事件日志存在损坏行或末尾半行，需先 recover。"""


def now_ts() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def resolve_root(value: str | None) -> Path:
    if value:
        return Path(value).expanduser().resolve()
    cur = Path.cwd().resolve()
    for cand in (cur, *cur.parents):
        if (cand / ".git").exists():
            return cand
    return cur  # 非 git：crew_paths 回退 <root>/.crew


class Crew:
    def __init__(self, root: Path):
        self.root = root
        try:
            self.dir = crew_dir(root)
        except CrewPathsError as exc:
            raise SystemExit(f"crew-state: 运行时目录解析失败：{exc}") from exc
        self.log = self.dir / "events.jsonl"
        self.lock = self.dir / "lock"

    @contextmanager
    def locked(self, exclusive: bool):
        self.dir.mkdir(parents=True, exist_ok=True)
        with crew_util.file_lock(self.lock, exclusive=exclusive):
            yield


def event_error(obj) -> str | None:
    return protocol.event_error(obj)


def scan_events(crew: Crew) -> tuple[list[dict], list[int], bool]:
    """宽容扫描：返回 (合法事件, 损坏行号, 是否有末尾半行)。"""
    events, bad, partial = protocol.scan_events(crew.dir)
    return events, bad, partial


def read_events(crew: Crew) -> list[dict]:
    try:
        return protocol.read_events(crew.dir)
    except protocol.CorruptEventLog as exc:
        raise Corrupt(str(exc)) from exc


def derive_state(events: list[dict]) -> dict:
    return protocol.derive_state(events)


def append_event(crew: Crew, event: dict) -> None:
    line = json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
    with open(crew.log, "a", encoding="utf-8") as fh:
        fh.write(line)
        fh.flush()
        os.fsync(fh.fileno())


def rewrite_log(crew: Crew, events: list[dict]) -> None:
    crew.dir.mkdir(parents=True, exist_ok=True)
    text = "".join(
        json.dumps(ev, ensure_ascii=False, separators=(",", ":")) + "\n"
        for ev in events)
    crew_util.atomic_write_text(crew.log, text)


def write_json_atomic(path: Path, data) -> None:
    crew_util.atomic_write_json(path, data)


def load_json_map(path: Path, label: str, nested_key: str) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise Rejected(f"{label} unreadable: {exc}") from exc
    if not isinstance(data, dict):
        raise Rejected(f"{label} is not an object")
    inner = data.get(nested_key)
    return inner if isinstance(inner, dict) else data


def resolve_path(crew: Crew, value: str) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else crew.root / path


def require_file(crew: Crew, value: str | None, label: str) -> Path:
    if not value:
        raise Rejected(f"{label} is required")
    path = resolve_path(crew, value)
    if not path.is_file() or path.stat().st_size == 0:
        raise Rejected(f"{label} missing or empty: {path}")
    return path


def ticket_gate(crew: Crew, ident: str, ticket_file: str | None) -> None:
    path = (resolve_path(crew, ticket_file) if ticket_file
            else crew.dir / "tickets" / f"{ident}.json")
    if not path.is_file():
        raise Rejected(f"ticket missing: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise Rejected(f"ticket unreadable: {exc}") from exc
    if not isinstance(data, dict):
        raise Rejected("ticket is not an object")
    for keys, label in (
        (("goal", "目标"), "goal/目标"),
        (("acceptance", "验收断言"), "acceptance/验收断言"),
        (("boundary", "边界规则"), "boundary/边界规则"),
    ):
        value = next((data[k] for k in keys if k in data), None)
        if value is None or (isinstance(value, (str, list, dict)) and not value):
            raise Rejected(f"ticket missing {label}")


def candidate_receipts(crew: Crew, receipt: str | None) -> list[dict]:
    if receipt:
        path = resolve_path(crew, receipt)
        if not path.is_file():
            raise Rejected(f"receipt missing: {path}")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise Rejected(f"receipt unreadable: {exc}") from exc
        return [data] if isinstance(data, dict) else []
    inbox = crew.dir / "inbox"
    if not inbox.is_dir():
        return []
    receipts = []
    for path in sorted(inbox.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            receipts.append(data)
    return receipts


def find_receipt(  # noqa: PLR0913
    crew: Crew,
    receipt: str | None,
    *,
    task: str | None = None,
    slot: str | None = None,
    statuses: set[str] | None = None,
    require_done_payload: bool = False,
) -> bool:
    for data in candidate_receipts(crew, receipt):
        if task is not None and data.get("task") != task:
            continue
        if slot is not None and data.get("work_slot") != slot:
            continue
        if statuses is not None and data.get("status") not in statuses:
            continue
        if require_done_payload and not (
                (str(data.get("commit") or "").strip()
                 or data.get("changed_files")) and data.get("evidence")):
            continue
        return True
    return False


def split_files(values: list[str]) -> list[str]:
    files = []
    for chunk in values:
        files.extend(part.strip() for part in chunk.split(",") if part.strip())
    return files


def find_done_receipt(crew: Crew, receipt: str | None, ident: str) -> dict | None:
    """按 task 归一化匹配 done 回执，并按 ADR §1.3 kind 分支判定。"""
    target, _ = protocol.normalize_task(ident)
    for data in candidate_receipts(crew, receipt):
        task_id, _ = protocol.normalize_task(str(data.get("task") or ""))
        if task_id != target:
            continue
        if str(data.get("status") or "").lower() != "done":
            continue
        if protocol.done_judgement(data)["ok"]:
            return data
    return None


HELM_MARKERS = ("helm", "firstmate")


def _is_helm(actor: str) -> bool:
    ident = str(actor or "").lower()
    return any(marker in ident for marker in HELM_MARKERS)


def _implementation_owner(rec: dict, tasks: dict) -> str:
    """验收任务依赖的实现任务 owner（取首个有 owner 的依赖）。"""
    for dep in protocol.norm_deps(rec.get("depends_on")):
        owner = str((tasks.get(dep) or {}).get("owner") or "").strip()
        if owner:
            return owner
    return ""


def _permission_error(kind: str, ident: str, frm: str, to: str, args, rec: dict,  # noqa: C901, PLR0912, PLR0913
                      tasks: dict) -> str | None:
    """统一模型权限矩阵；off/shadow 只告警，on 拒绝。系统事件不受限。"""
    if kind != "task" or (args.source or "cli") == "backfill":
        return None
    source = args.source or "cli"
    actor = (args.actor or "").strip()
    owner = str(rec.get("owner") or "").strip()
    if source == "system":
        return None
    if to == "ready" and frm == protocol.TASK_INITIAL:
        return None if _is_helm(actor) else "创建任务只能由 helm/firstmate 发起"
    if to == "cancelled":
        if _is_helm(actor) or (owner and actor == owner):
            return None
        return "取消任务只能由 helm/firstmate（或 owner）发起"
    if (frm, to) == ("ready", "running"):
        if _is_helm(actor) or not owner or actor == owner:
            return None
        return "指派/开始只能由 helm/firstmate 或 owner 发起"
    if frm == to == "running":
        # T235：running owner 变更必须显式改派，不静默覆盖（owner 唯一性）。
        new_owner = (getattr(args, "owner", "") or "").strip() or (
            getattr(args, "slot", "") or "").strip()
        if owner and new_owner and new_owner != owner:
            if not _is_helm(actor):
                return "running owner 变更只能由 helm/firstmate 发起"
            if not getattr(args, "reassign", False):
                return (f"running->running 改 owner 需 --reassign --from {owner} "
                        "--reason <理由>（不允许静默覆盖）")
            from_owner = (getattr(args, "from_owner", "") or "").strip()
            if from_owner != owner:
                return (f"改派需 --from {owner}（收到 {from_owner or '空'}），"
                        "防止基于过期 owner 覆盖")
            if not str(getattr(args, "reason", "") or "").strip():
                return "改派需 --reason <理由>（--reassign 必填）"
        return None
    if (frm, to) == ("running", "done"):
        if source == "guard":
            return "guard 不得写 done"
        task_type = str(rec.get("type") or "")
        if task_type == "verification":
            impl_owner = _implementation_owner(rec, tasks)
            if impl_owner and actor == impl_owner:
                return "验收任务不得由实现任务 owner 标记 done"
            return None
        if source == "helm":
            if not (args.evidence or "").strip():
                return "helm 代标 done 需已有 owner 回执（--evidence receipt_id）"
            return None
        if owner and actor and actor != owner:
            return f"running->done 只能由 owner（{owner}）发起"
        return None
    if (frm, to) == ("running", "blocked"):
        if str(getattr(args, "reason", "") or "").startswith("need:stalled"):
            return None if source == "guard" else "need:stalled 只能由 guard 标记"
        if source == "guard":
            return None
        if _is_helm(actor) or not owner or actor == owner:
            return None
        return "blocked 只能由 owner 或 helm 发起"
    if frm == "blocked" and to in ("running", "ready"):
        if _is_helm(actor) or not owner or actor == owner:
            return None
        return "恢复任务只能由 owner 或 helm 发起"
    if frm == to == "blocked":
        return None if (source == "guard" or _is_helm(actor)) else \
            "更新 blocked 原因只能由 guard 或 helm 发起"
    if frm == to == "done":
        return None if _is_helm(actor) else "done 元数据更新只能由 helm/firstmate 发起"
    return None


def check_gate(crew: Crew, kind: str, ident: str, frm: str, to: str, args, state: dict) -> None:  # noqa: C901, PLR0912, PLR0913
    if kind != "task":
        if (frm, to) == ("working", "done"):
            if not find_receipt(crew, args.receipt, slot=ident, statuses={"done"}):
                raise Rejected("slot done requires done receipt with matching work_slot")
        return
    if to == "cancelled":
        return
    if frm == protocol.TASK_INITIAL and to == "ready":
        if getattr(args, "ticket_file", None):
            ticket_gate(crew, ident, args.ticket_file)
        return
    if frm == "ready" and to == "running":
        slot = (args.slot or "").strip()
        if slot and state["slots"].get(slot, {}).get("state") == "closed":
            raise Rejected(f"worker {slot} is closed")
        occupancy = load_json_map(crew.dir / "occupancy.json", "occupancy.json", "files")
        conflicts = [f for f in split_files(args.files)
                     if occupancy.get(f) not in (None, slot or None)]
        if conflicts:
            raise Rejected("occupancy conflict: " + ", ".join(conflicts))
        return
    if frm == "running" and to == "blocked":
        reason = str(getattr(args, "reason", "") or "").strip()
        if not reason:
            raise Rejected("running->blocked requires --reason (dependency:<id> 或 need:<missing>)")
        return
    if frm == "running" and to == "done":
        evidence = (args.evidence or "").strip()
        receipt = find_done_receipt(crew, args.receipt, ident)
        if not evidence and receipt:
            evidence = str(receipt.get("receipt_id") or "")
        if not evidence:
            raise Rejected("running->done requires evidence（--evidence 或 done 回执）")
        task_type = ""
        if getattr(args, "type", ""):
            task_type = args.type
        if task_type == "verification" and not (args.verdict or "").strip():
            raise Rejected("verification done requires --verdict PASS|FAIL")
        return


def drop_registry_entry(crew: Crew, ident: str) -> None:
    path = crew.dir / "registry.json"
    if not path.exists():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise Rejected(f"registry.json unreadable: {exc}") from exc
    if not isinstance(data, dict):
        raise Rejected("registry.json is not an object")
    container = data.get("slots") if isinstance(data.get("slots"), dict) else data
    if ident in container:
        del container[ident]
        write_json_atomic(path, data)


def _event_fields(args) -> dict:
    """transition 事件的可选实体字段（title/type/priority/verdict/reason/依赖等）。"""
    fields: dict = {}
    if (args.level or "").strip():
        fields["level"] = args.level.strip()
    for name in ("title", "type", "task_kind", "priority", "verdict", "reason",
                 "archived_at"):
        value = getattr(args, name, None)
        if value is not None and str(value).strip():
            fields[name] = str(value).strip()
    deps = protocol.norm_deps(getattr(args, "depends_on", None))
    if deps:
        fields["depends_on"] = deps
    if args.note:
        fields["note"] = args.note
    return fields


def cmd_transition(crew: Crew, args) -> int:  # noqa: C901, PLR0912, PLR0915
    kind, ident = args.kind, args.ident
    to = protocol.norm_state(args.to)
    flow = TASK_FLOW if kind == "task" else SLOT_FLOW
    if to not in flow:
        raise Rejected(f"unknown {kind} state: {args.to}")
    if args.to != to:
        print(f"note: {args.to} -> {to} (legacy alias)", file=sys.stderr)
    depends_on = protocol.norm_deps(getattr(args, "depends_on", None))
    with crew.locked(exclusive=True):
        events = read_events(crew)
        key = f"{kind}:{ident}:{to}:{args.revision}"
        if any(ev["key"] == key for ev in events):
            if kind == "slot" and to == "closed":
                drop_registry_entry(crew, ident)
            print(f"duplicate: {key} (no-op)")
            return EXIT_OK
        state = derive_state(events)
        if kind == "task":
            frm = state["tasks"].get(ident, {}).get("state") or protocol.TASK_INITIAL
        else:
            frm = state["slots"].get(ident, {}).get("state", "starting")
        frm = protocol.norm_state(frm)
        if args.expect and protocol.norm_state(args.expect) != frm:
            raise Rejected(f"expect {args.expect}, actual {frm}")
        if to not in flow.get(frm, set()):
            raise Rejected(f"illegal transition: {kind} {ident} {frm}->{to}")
        if kind == "task" and depends_on:
            graph = {tid: list(rec.get("depends_on") or [])
                     for tid, rec in state["tasks"].items()}
            graph[ident] = depends_on
            cycle = protocol.detect_cycle(graph)
            if cycle:
                raise Rejected("dependency cycle: " + " -> ".join(cycle))
        check_gate(crew, kind, ident, frm, to, args, state)
        if kind == "task":
            rec = state["tasks"].get(ident, {})
            permission = _permission_error(kind, ident, frm, to, args, rec,
                                           state["tasks"])
            if permission:
                mode = protocol.protocol_mode(crew.root)
                if mode == "on":
                    raise Rejected(permission)
                if mode == "shadow":
                    print(f"warning: {permission} (shadow)", file=sys.stderr)
        evidence = (args.evidence or "").strip()
        if to == "done" and not evidence:
            receipt = find_done_receipt(crew, args.receipt, ident)
            evidence = str((receipt or {}).get("receipt_id") or "")
        owner = (args.owner or "").strip()
        if not owner and kind == "task" and to == "running":
            owner = (args.slot or "").strip()
        event = {
            "seq": max((ev["seq"] for ev in events), default=0) + 1,
            "ts": now_ts(),
            "kind": kind,
            "id": ident,
            "action": to,
            "from": frm,
            "to": to,
            "key": key,
            "rev": args.revision,
            "actor": args.actor,
            "source": args.source,
            "evidence": evidence,
        }
        if owner:
            event["owner"] = owner
        old_owner = str(rec.get("owner") or "").strip() if kind == "task" else ""
        if (kind == "task" and frm == to == "running" and owner
                and old_owner and old_owner != owner):
            event["ownerFrom"] = old_owner
        event.update(_event_fields(args))
        append_event(crew, event)
        if kind == "slot" and to == "closed":
            drop_registry_entry(crew, ident)
    print(f"{kind} {ident}: {frm} -> {to}")
    return EXIT_OK


def cmd_status(crew: Crew, args) -> int:
    with crew.locked(exclusive=False):
        events = read_events(crew)
    state = derive_state(events)
    if args.json:
        payload = {**state, "events": len(events)}
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return EXIT_OK
    lines = []
    if state["tasks"]:
        lines.append("tasks:")
        for ident in sorted(state["tasks"]):
            rec = state["tasks"][ident]
            lines.append(f"  {ident}  {rec['state']}  {rec['updated']}")
    if state["slots"]:
        lines.append("slots:")
        for ident in sorted(state["slots"]):
            rec = state["slots"][ident]
            lines.append(f"  {ident}  {rec['state']}  {rec['updated']}")
    print("\n".join(lines) if lines else "no records")
    return EXIT_OK


def cmd_derive(crew: Crew, args) -> int:
    with crew.locked(exclusive=False):
        events = read_events(crew)
    payload = {**derive_state(events), "events": len(events)}
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return EXIT_OK


def cmd_history(crew: Crew, args) -> int:
    with crew.locked(exclusive=False):
        events = read_events(crew)
    if args.task:
        events = [ev for ev in events if ev["kind"] == "task" and ev["id"] == args.task]
    elif args.slot:
        events = [ev for ev in events if ev["kind"] == "slot" and ev["id"] == args.slot]
    if args.json:
        print(json.dumps(events, ensure_ascii=False, indent=2))
        return EXIT_OK
    for ev in events:
        note = f"  # {ev['note']}" if ev.get("note") else ""
        print(
            f"{ev['seq']}\t{ev['ts']}\t{ev['kind']}\t{ev['id']}\t"
            f"{ev['from']}->{ev['to']}\t{ev['key']}{note}"
        )
    if not events:
        print("no records")
    return EXIT_OK


def cmd_validate(crew: Crew, args) -> int:  # noqa: C901, PLR0912
    with crew.locked(exclusive=False):
        events = read_events(crew)
    issues = []
    seen_keys: set[str] = set()
    tasks: dict[str, str] = {}
    slots: dict[str, str] = {}
    dep_map: dict[str, list[str]] = {}
    for ev in events:
        key = ev["key"]
        if key in seen_keys:
            issues.append(f"seq {ev['seq']}: duplicate key {key}")
        seen_keys.add(key)
        if ev["kind"] in protocol.HEARTBEAT_KINDS:
            if ev.get("from") != "" or ev.get("to") != "":
                issues.append(f"seq {ev['seq']}: {ev['kind']} carries from/to")
            continue
        source = str(ev.get("source") or "")
        frm = protocol.norm_state(str(ev.get("from")))
        to = protocol.norm_state(str(ev.get("to")))
        is_task = ev["kind"] == "task"
        bucket = tasks if is_task else slots
        flow = TASK_FLOW if is_task else SLOT_FLOW
        current = bucket.get(ev["id"])
        if source == "backfill":
            if to != "done":
                issues.append(f"seq {ev['seq']}: backfill must target done")
        else:
            if current is not None and frm != current:
                issues.append(
                    f"seq {ev['seq']}: {ev['kind']} {ev['id']} from={frm} but state={current}"
                )
            if to not in flow.get(frm, set()):
                issues.append(
                    f"seq {ev['seq']}: illegal {ev['kind']} {ev['id']} {frm}->{to}"
                )
        if is_task:
            if ev.get("depends_on") is not None:
                dep_map[ev["id"]] = protocol.norm_deps(ev.get("depends_on"))
            raw_to = str(ev.get("to") or "").strip().lower()
            # 只校验新写入的 done/blocked；旧状态别名事件不强制新字段。
            if source and raw_to == "done" and not str(ev.get("evidence") or ""):
                issues.append(f"seq {ev['seq']}: done missing evidence")
            if source and raw_to == "blocked" and not str(ev.get("reason") or ""):
                issues.append(f"seq {ev['seq']}: blocked missing reason")
        bucket[ev["id"]] = to
    if dep_map:
        cycle = protocol.detect_cycle(dep_map)
        if cycle:
            issues.append("dependency cycle: " + " -> ".join(cycle))
    if issues:
        for issue in issues:
            print(f"invalid: {issue}", file=sys.stderr)
        return EXIT_CORRUPT
    print(f"ok: {len(events)} events, {len(tasks)} tasks, {len(slots)} slots")
    return EXIT_OK


def _priority_levels(root: Path) -> list[str]:
    path = Path(root) / ".crew" / "orchestration.json"
    if not path.is_file():
        path = Path(root) / ".planning" / "orchestration.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    levels = data.get("priorityLevels") if isinstance(data, dict) else None
    return [str(item) for item in levels] if isinstance(levels, list) else []


def cmd_ready(crew: Crew, args) -> int:
    """ready 队列按 priority（0 最高）+ created_at 排序。"""
    with crew.locked(exclusive=False):
        events = read_events(crew)
    tasks = derive_state(events)["tasks"]
    order = protocol.ready_order(tasks, _priority_levels(crew.root))
    if args.json:
        rows = [{"id": ident, "priority": tasks[ident].get("priority"),
                 "title": tasks[ident].get("title", ""),
                 "created": tasks[ident].get("created")} for ident in order]
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return EXIT_OK
    for ident in order:
        rec = tasks[ident]
        print(f"{ident}\t{rec.get('priority')}\t{rec.get('title', '')}")
    if not order:
        print("no ready tasks")
    return EXIT_OK


def cmd_migrate(crew: Crew, args) -> int:
    """旧状态迁移 dry-run：统计旧状态并给出映射，不写事件。"""
    with crew.locked(exclusive=False):
        events = read_events(crew)
    legacy: dict[str, int] = {}
    for ev in events:
        if ev.get("kind") != "task" or str(ev.get("to") or "").strip() == "":
            continue
        raw = str(ev.get("to") or "").strip().lower()
        if raw not in protocol.TASK_STATES:
            legacy[raw] = legacy.get(raw, 0) + 1
    mapping = {raw: protocol.norm_state(raw) for raw in legacy}
    tasks = derive_state(events)["tasks"]
    payload = {
        "dry_run": True,
        "legacy_states": legacy,
        "mapping": mapping,
        "tasks": len(tasks),
        "state_counts": {state: sum(1 for r in tasks.values()
                                    if r.get("state") == state)
                         for state in sorted(protocol.TASK_STATES)},
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"dry-run: {len(events)} events, {len(tasks)} tasks")
        for raw, count in sorted(legacy.items()):
            print(f"  {raw} -> {mapping[raw]} ({count})")
        for state, count in payload["state_counts"].items():
            print(f"  {state}: {count}")
    return EXIT_OK


def cmd_recover(crew: Crew, args) -> int:
    with crew.locked(exclusive=True):
        if not crew.log.exists():
            print("recover: no events log; nothing to do")
            return EXIT_OK
        events, bad, partial = scan_events(crew)
        if bad or partial:
            rewrite_log(crew, events)
        state = derive_state(events)
    parts = [f"recover: kept {len(events)} event(s)"]
    if bad:
        parts.append(f"dropped {len(bad)} corrupt line(s) at {','.join(map(str, bad))}")
    if partial:
        parts.append("truncated partial trailing line")
    if not bad and not partial:
        parts.append("no repairs needed")
    parts.append(f"tasks={len(state['tasks'])} slots={len(state['slots'])}")
    print("; ".join(parts))
    return EXIT_OK


def _inbox_receipts(crew: Crew) -> list[dict]:
    inbox = crew.dir / "inbox"
    if not inbox.is_dir():
        return []
    receipts = []
    for path in sorted(inbox.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            receipts.append(data)
    return receipts


def cmd_backfill(crew: Crew, args) -> int:
    start = args.protocol_start or protocol.protocol_start(crew.dir)
    report = protocol.backfill(
        crew.dir, _inbox_receipts(crew), apply=args.apply,
        protocol_start_ts=start, by=args.by)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(
            f"backfill {report['mode']}: receipts={report['total_receipts']} "
            f"done={report['done_receipts']} would_backfill={report['would_backfill']} "
            f"appended={report['appended']} skipped={report['skipped']} "
            f"conflicts={report['conflicts']} unclassified={report['unclassified']}")
        print("classes: " + ", ".join(
            f"{key}={value}" for key, value in sorted(report["classified"].items())))
        print("evidence: " + ", ".join(
            f"{key}={value}" for key, value in sorted(report["by_evidence_type"].items())))
    return EXIT_OK


def cmd_shadow(crew: Crew, args) -> int:
    report = protocol.shadow_report(read_events(crew), _inbox_receipts(crew))
    if args.write:
        protocol.crew_util.atomic_write_json(Path(args.write), report)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(
            f"shadow: events={report['tasks_with_events']} "
            f"receipts={report['tasks_with_receipts']} overlap={report['overlap']} "
            f"agree={report['agree']} disagree={report['disagree']} "
            f"ratio={report['agreement_ratio']}")
    return EXIT_OK


def _add_transition_args(transition) -> None:
    """transition 子命令参数（T235 的 --reassign/--from 也在此登记）。"""
    transition.add_argument("kind", choices=["task", "slot"])
    transition.add_argument("ident")
    transition.add_argument("to")
    transition.add_argument("--revision", required=True, help="幂等键的一部分")
    transition.add_argument("--expect", help="仅当当前状态匹配时才执行")
    transition.add_argument("--actor", default=os.environ.get("USER", ""))
    transition.add_argument("--source", default="cli",
                            choices=["cli", "guard", "backfill", "system", "helm"],
                            help="迁移来源（权限矩阵；guard 永不写 done）")
    transition.add_argument("--owner", default="", help="任务 owner（创建/指派时绑定）")
    transition.add_argument("--level", default="", help="L0/L1/L2（可选元数据）")
    transition.add_argument("--evidence", default="",
                            help="完成证据指针（done 必填，如 cmd:... / file:...）")
    transition.add_argument("--reason", default="",
                            help="blocked 原因：dependency:<id> 或 need:<missing>")
    transition.add_argument("--title", default="")
    transition.add_argument("--type", default="", help="work|verification（自由元数据）")
    transition.add_argument(
        "--task-kind", dest="task_kind", default="",
        help="事项类别（T237）：cleanup/ops/docs/feature/bugfix/investigation/review")
    transition.add_argument("--priority", default="", help="0-9（0 最高）或项目级别")
    transition.add_argument("--depends-on", action="append", default=[],
                            help="依赖任务 ID（可重复/逗号分隔；创建与变更都检环）")
    transition.add_argument("--verdict", default="", help="verification done：PASS|FAIL")
    transition.add_argument("--archived-at", default="", help="done 的归档时刻")
    transition.add_argument("--note", default="")
    transition.add_argument("--ticket-file", help="工单 JSON（创建时校验）")
    transition.add_argument("--slot", default="", help="指派/开始的工位名")
    transition.add_argument(
        "--reassign", action="store_true",
        help="改派 running 任务 owner（必须同时给 --from <旧owner> --reason <理由>）")
    transition.add_argument(
        "--from", dest="from_owner", default="",
        help="改派前的旧 owner（与任务当前 owner 不符即拒绝）")
    transition.add_argument("--files", action="append", default=[],
                            help="占用文件（可逗号分隔/重复）")
    transition.add_argument("--receipt", help="指定回执文件；默认扫描 inbox/*.json")
    transition.add_argument("--herdr-working", action="store_true",
                            help="Herdr 显示 working 的自证")
    transition.set_defaults(func=cmd_transition)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="crew-state.py", description="轻量编排状态机（任务/工位 + 事件日志）")
    parser.add_argument("--root", help="仓根（含 .git）；默认从 cwd 向上查找")
    sub = parser.add_subparsers(dest="command", required=True)
    transition = sub.add_parser("transition", help="执行一次合法迁移（幂等）")
    _add_transition_args(transition)

    status = sub.add_parser("status", help="一屏查看当前任务/工位状态")
    status.add_argument("--json", action="store_true")
    status.set_defaults(func=cmd_status)

    derive = sub.add_parser("derive", help="从事件日志重放并输出应用状态（JSON）")
    derive.set_defaults(func=cmd_derive)

    history = sub.add_parser("history", help="查看事件历史")
    filt = history.add_mutually_exclusive_group()
    filt.add_argument("--task")
    filt.add_argument("--slot")
    history.add_argument("--json", action="store_true")
    history.set_defaults(func=cmd_history)

    validate = sub.add_parser("validate", help="校验日志与迁移语义")
    validate.set_defaults(func=cmd_validate)

    recover = sub.add_parser("recover", help="清理末尾半行/损坏行并从日志重建状态")
    recover.set_defaults(func=cmd_recover)

    backfill = sub.add_parser("backfill", help="存量 done 回执回填 done（W2-1）")
    backfill.add_argument("--apply", action="store_true", help="真正追加事件（默认 dry-run）")
    backfill.add_argument("--dry-run", action="store_true", help="只统计，不写事件（默认）")
    backfill.add_argument("--protocol-start", help="存量边界时刻（缺省读 protocol-start.json）")
    backfill.add_argument("--by", default="backfill")
    backfill.add_argument("--json", action="store_true")
    backfill.set_defaults(func=cmd_backfill)

    shadow = sub.add_parser("shadow", help="事件 vs 回执一致性报告（7 天影子骨架）")
    shadow.add_argument("--json", action="store_true")
    shadow.add_argument("--write", help="报告落盘路径")
    shadow.set_defaults(func=cmd_shadow)

    ready = sub.add_parser("ready", help="ready 队列按 priority 排序")
    ready.add_argument("--json", action="store_true")
    ready.set_defaults(func=cmd_ready)

    migrate = sub.add_parser("migrate", help="旧状态迁移 dry-run（只报告，不写事件）")
    migrate.add_argument("--json", action="store_true")
    migrate.set_defaults(func=cmd_migrate)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    crew = Crew(resolve_root(args.root))
    try:
        return args.func(crew, args)
    except Rejected as exc:
        print(f"rejected: {exc}", file=sys.stderr)
        return EXIT_REJECT
    except Corrupt as exc:
        print(f"corrupt: {exc}; run recover", file=sys.stderr)
        return EXIT_CORRUPT


if __name__ == "__main__":
    sys.exit(main())
