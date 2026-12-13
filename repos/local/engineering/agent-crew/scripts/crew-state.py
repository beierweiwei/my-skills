#!/usr/bin/env python3
"""轻量编排状态机：任务/工位状态 + 事件日志（仅审计与恢复）。

任务：backlog -> ready -> dispatched -> running -> done_claimed -> accepted ->
      archived；旁路 blocked/stalled；done_claimed -> rejected（返工回 running）；
      任意状态 -> cancelled。旧 review 只读映射 done_claimed（W2，ADR-001 r3）。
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
  inbox/*.json        回执：task、status(done|blocked|captain)、changed_files[]、
                      evidence[]、work_slot
  occupancy.json      文件占用：{<path>: <slot>} 或 {"files": {...}}
  registry.json       工位路由瘦表：{<slot>: {...}} 或 {"slots": {...}}

用法：
  python3 scripts/crew-state.py transition task T-1 ready --revision 1
  python3 scripts/crew-state.py transition task T-1 dispatched --revision 1 --slot builder-1
  python3 scripts/crew-state.py transition task T-1 running --revision 1 [--herdr-working]
  python3 scripts/crew-state.py transition task T-1 blocked --revision 1
  python3 scripts/crew-state.py transition task T-1 review --revision 1
  python3 scripts/crew-state.py transition task T-1 accepted --revision 1 \\
      --review review.md --spot-check spot.md --plan-updated
  python3 scripts/crew-state.py transition task T-1 archived --revision 1 \\
      --evidence-archive archive.md --plan-closed
  python3 scripts/crew-state.py transition task T-1 cancelled --revision 1 --note 原因
  python3 scripts/crew-state.py transition slot builder-1 working --revision 1
  python3 scripts/crew-state.py transition slot builder-1 done --revision 1
  python3 scripts/crew-state.py transition slot builder-1 closed --revision 1
  python3 scripts/crew-state.py status|derive|history|validate|recover
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True  # 不在项目 scripts/ 留 __pycache__
sys.path.insert(0, str(Path(__file__).resolve().parent))
from crew_paths import CrewPathsError, crew_dir  # noqa: E402
import crew_util  # noqa: E402  # flock / 原子写唯一实现
import crew_protocol as protocol  # noqa: E402  # W2 任务协议单一实现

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
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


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
    path = resolve_path(crew, ticket_file) if ticket_file else crew.dir / "tickets" / f"{ident}.json"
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


def find_receipt(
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
        if require_done_payload and not (data.get("changed_files") and data.get("evidence")):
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


def _permission_error(kind: str, ident: str, frm: str, to: str, args, rec: dict) -> str | None:
    """ADR §1.4 迁移权限矩阵；off/shadow 只告警，on 拒绝。"""
    if kind != "task" or (args.source or "cli") == "backfill":
        return None
    source = args.source or "cli"
    actor = (args.actor or "").strip()
    owner = str(rec.get("owner") or "").strip()
    if to == "stalled" and source != "guard":
        return "stalled 只能由 guard 标记"
    if to == "done_claimed":
        if source == "guard":
            if not (args.evidence or "").strip():
                return "guard 重放 done_claimed 必须带 --evidence <receipt_id>"
        elif owner and actor and actor != owner:
            return f"done_claimed 只能由 owner（{owner}）发起"
    if to in ("accepted", "rejected") and owner and actor == owner:
        return "accepted/rejected 必须由非 owner（helm/firstmate）发起"
    if (frm, to) == ("dispatched", "running") and source != "guard" and owner and actor and actor != owner:
        return f"dispatched->running 只能由 owner（{owner}）或 guard 发起"
    return None


def check_gate(crew: Crew, kind: str, ident: str, frm: str, to: str, args, state: dict) -> None:
    if kind == "task":
        if to == "cancelled":
            return
        if (frm, to) == ("backlog", "ready"):
            ticket_gate(crew, ident, args.ticket_file)
        elif (frm, to) == ("ready", "dispatched"):
            slot = (args.slot or "").strip()
            if not slot:
                raise Rejected("ready->dispatched requires --slot (registered worker)")
            if state["slots"].get(slot, {}).get("state") == "closed":
                raise Rejected(f"worker {slot} is closed")
            occupancy = load_json_map(crew.dir / "occupancy.json", "occupancy.json", "files")
            conflicts = [
                f for f in split_files(args.files)
                if occupancy.get(f) not in (None, slot)
            ]
            if conflicts:
                raise Rejected("occupancy conflict: " + ", ".join(conflicts))
        elif (frm, to) == ("dispatched", "running"):
            if not args.herdr_working and not find_receipt(crew, args.receipt, task=ident):
                raise Rejected("dispatched->running requires receipt or --herdr-working")
        elif (frm, to) == ("running", "blocked"):
            if not find_receipt(
                crew, args.receipt, task=ident, statuses={"blocked", "captain"}
            ):
                raise Rejected("running->blocked requires blocked/captain receipt")
        elif to == "done_claimed":
            if not find_done_receipt(crew, args.receipt, ident):
                raise Rejected(
                    "running->done_claimed requires done receipt satisfying kind branch "
                    "(evidence + changed_files 或可复算证据类型)")
        elif to == "accepted":
            review = require_file(crew, args.review, "--review (reviewer PASS)")
            if "PASS" not in review.read_text(encoding="utf-8", errors="replace"):
                raise Rejected("--review does not contain PASS")
            require_file(crew, args.spot_check, "--spot-check (逐节点抽验记录)")
            if not args.plan_updated:
                raise Rejected("done_claimed->accepted requires --plan-updated")
        elif to == "rejected":
            if not (args.note or "").strip():
                raise Rejected("rejected requires --note (失败断言)")
        elif to == "stalled":
            if (args.source or "cli") != "guard":
                raise Rejected("stalled 只能由 guard 标记（--source guard）")
        elif (frm, to) == ("accepted", "archived"):
            require_file(crew, args.evidence_archive, "--evidence-archive")
            if not args.plan_closed:
                raise Rejected("accepted->archived requires --plan-closed")
    else:
        if (frm, to) == ("working", "done"):
            if not find_receipt(crew, args.receipt, slot=ident, statuses={"done"}):
                raise Rejected("slot done requires done receipt with matching work_slot")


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


def cmd_transition(crew: Crew, args) -> int:
    kind, ident = args.kind, args.ident
    to = protocol.norm_state(args.to)
    flow = TASK_FLOW if kind == "task" else SLOT_FLOW
    if to not in flow:
        raise Rejected(f"unknown {kind} state: {args.to}")
    if args.to != to:
        # 旧 review 只读兼容：新写入统一 done_claimed。
        print(f"note: {args.to} -> {to} (legacy alias)", file=sys.stderr)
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
            frm = state["tasks"].get(ident, {}).get("state", "backlog")
        else:
            frm = state["slots"].get(ident, {}).get("state", "starting")
        frm = protocol.norm_state(frm)
        if args.expect and protocol.norm_state(args.expect) != frm:
            raise Rejected(f"expect {args.expect}, actual {frm}")
        if to not in flow.get(frm, set()):
            raise Rejected(f"illegal transition: {kind} {ident} {frm}->{to}")
        check_gate(crew, kind, ident, frm, to, args, state)
        if kind == "task":
            rec = state["tasks"].get(ident, {})
            permission = _permission_error(kind, ident, frm, to, args, rec)
            if permission:
                mode = protocol.protocol_mode(crew.root)
                if mode == "on":
                    raise Rejected(permission)
                if mode == "shadow":
                    print(f"warning: {permission} (shadow)", file=sys.stderr)
        evidence = (args.evidence or "").strip()
        if to == "done_claimed" and not evidence:
            receipt = find_done_receipt(crew, args.receipt, ident)
            evidence = str((receipt or {}).get("receipt_id") or "")
        owner = (args.owner or "").strip()
        if not owner and kind == "task" and to == "dispatched":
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
        if (args.level or "").strip():
            event["level"] = args.level.strip()
        if args.note:
            event["note"] = args.note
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


def cmd_validate(crew: Crew, args) -> int:
    with crew.locked(exclusive=False):
        events = read_events(crew)
    issues = []
    seen_keys: set[str] = set()
    tasks: dict[str, str] = {}
    slots: dict[str, str] = {}
    owners: dict[str, str] = {}
    cycle_seen: dict[str, set[str]] = {}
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
        bucket = tasks if ev["kind"] == "task" else slots
        flow = TASK_FLOW if ev["kind"] == "task" else SLOT_FLOW
        initial = "backlog" if ev["kind"] == "task" else "starting"
        current = bucket.get(ev["id"], initial)
        if source == "backfill":
            if to != "done_claimed":
                issues.append(f"seq {ev['seq']}: backfill must target done_claimed")
        else:
            if frm != current:
                issues.append(
                    f"seq {ev['seq']}: {ev['kind']} {ev['id']} from={frm} but state={current}"
                )
            if to not in flow.get(frm, set()):
                issues.append(
                    f"seq {ev['seq']}: illegal {ev['kind']} {ev['id']} {frm}->{to}"
                )
        if ev.get("owner"):
            owners[ev["id"]] = ev["owner"]
        elif ev["kind"] == "task" and to == "dispatched" and ev.get("actor"):
            owners.setdefault(ev["id"], ev["actor"])
        if ev["kind"] == "task":
            if to == "stalled" and source != "guard":
                issues.append(f"seq {ev['seq']}: stalled only by guard")
            if to == "done_claimed":
                evidence = str(ev.get("evidence") or "")
                # 旧事件无 source（只读兼容）不强制 evidence；新写入必须带。
                if not evidence and source:
                    issues.append(f"seq {ev['seq']}: done_claimed missing evidence")
                seen = cycle_seen.setdefault(ev["id"], set())
                if evidence and evidence in seen:
                    issues.append(
                        f"seq {ev['seq']}: duplicate done_claimed in same cycle: {evidence}"
                    )
                seen.add(evidence)
                if source == "guard" and not str(ev.get("actor") or ""):
                    issues.append(f"seq {ev['seq']}: guard replay missing actor=owner")
            if to == "rejected":
                cycle_seen[ev["id"]] = set()
            if to in ("accepted", "rejected"):
                owner = owners.get(ev["id"], "")
                if owner and ev.get("actor") == owner:
                    issues.append(
                        f"seq {ev['seq']}: {to} must be non-owner, actor={owner}"
                    )
        bucket[ev["id"]] = to
    if issues:
        for issue in issues:
            print(f"invalid: {issue}", file=sys.stderr)
        return EXIT_CORRUPT
    print(f"ok: {len(events)} events, {len(tasks)} tasks, {len(slots)} slots")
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="轻量编排状态机（任务/工位 + 事件日志）")
    parser.add_argument("--root", help="仓根（含 .git）；默认从 cwd 向上查找")
    sub = parser.add_subparsers(dest="command", required=True)

    transition = sub.add_parser("transition", help="执行一次合法迁移（幂等）")
    transition.add_argument("kind", choices=["task", "slot"])
    transition.add_argument("ident")
    transition.add_argument("to")
    transition.add_argument("--revision", required=True, help="幂等键的一部分")
    transition.add_argument("--expect", help="仅当当前状态匹配时才执行")
    transition.add_argument("--actor", default=os.environ.get("USER", ""))
    transition.add_argument("--source", default="cli",
                            choices=["cli", "guard", "backfill"],
                            help="迁移来源（权限矩阵；guard 重放需 --evidence）")
    transition.add_argument("--owner", default="", help="任务 owner（dispatched 时绑定）")
    transition.add_argument("--level", default="", help="L0/L1/L2（dispatch 时写入）")
    transition.add_argument("--evidence", default="", help="迁移证据 ID（done_claimed 用 receipt_id）")
    transition.add_argument("--note", default="")
    transition.add_argument("--ticket-file", help="工单 JSON（默认 tickets/<id>.json）")
    transition.add_argument("--slot", default="", help="ready->dispatched 的工位名")
    transition.add_argument("--files", action="append", default=[], help="占用文件（可逗号分隔/重复）")
    transition.add_argument("--receipt", help="指定回执文件；默认扫描 inbox/*.json")
    transition.add_argument("--herdr-working", action="store_true", help="Herdr 显示 working 的自证")
    transition.add_argument("--review", help="review->accepted：reviewer PASS 文件")
    transition.add_argument("--spot-check", help="review->accepted：逐节点抽验记录")
    transition.add_argument("--plan-updated", action="store_true", help="review->accepted：plan 已更新")
    transition.add_argument("--evidence-archive", help="accepted->archived：证据归档文件")
    transition.add_argument("--plan-closed", action="store_true", help="accepted->archived：plan 已收口")
    transition.set_defaults(func=cmd_transition)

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

    backfill = sub.add_parser("backfill", help="存量 done 回执回填 done_claimed（W2-1）")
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
