#!/usr/bin/env python3
"""crew-ops：所有角色共用的公共操作工具（只读查询 + handoff 整份读写）。

用法：
  python3 scripts/crew-ops.py                       # L0 地图（≤1KB）
  python3 scripts/crew-ops.py agent list [--all] [--cross-repo]
  python3 scripts/crew-ops.py agent show <name>
  python3 scripts/crew-ops.py task running|open|ready [--all] [--cross-repo]
  python3 scripts/crew-ops.py task show <id> [--file]
  python3 scripts/crew-ops.py receipt pending [--all] [--cross-repo]
  python3 scripts/crew-ops.py receipt show <id> [--file]
  python3 scripts/crew-ops.py handoff read [--flow F] [--all] [--file]
  python3 scripts/crew-ops.py handoff write --flow F [--file PATH]  # stdin 亦可

分层：L0 地图 ≤1KB；L1 列表/摘要 ≤2KB；L2 单条详情 ≤2KB；L3 只回 path。
默认 = 本仓 + active + 字节帽；--all 全状态、--cross-repo 跨仓、--full 解帽
三者独立。超帽落 .scratch/crew-ops/ 并只回指针。本工具不写任务/回执，
写入口分别是 crew-task.py / crew-msg.py；仅 handoff 允许整份覆写。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import crew_paths  # noqa: E402
import crew_protocol  # noqa: E402
import crew_util  # noqa: E402
import crew_workers  # noqa: E402

CAP_L0 = 1024
CAP_L1 = 2048
CAP_L2 = 2048
ACTIVE_TASK_STATES = ("running", "ready", "blocked")
HANDOFF_SECTIONS = ("状态", "决策", "下一步", "阻塞", "指针")
HANDOFF_MAX_BYTES = 2048


class OpsError(Exception):
    """可读错误：打印后以非零退出。"""


def _resolve_root(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    cur = Path.cwd().resolve()
    for candidate in [cur, *cur.parents]:
        if (candidate / ".planning").is_dir():
            return candidate
    return Path(__file__).resolve().parent.parent


def _load_cfg(root: Path) -> dict:
    try:
        data = json.loads(
            (root / ".planning" / "orchestration.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _project_id(root: Path, cfg: dict) -> str:
    return str(cfg.get("projectId") or root.name)


def _crew_dir(root: Path) -> Path:
    return crew_paths.crew_dir(root)


def _tasks(root: Path) -> dict:
    return crew_protocol.derive_state(
        crew_protocol.read_events(crew_protocol.crew_root(root)))["tasks"]


def _task_rows(tasks: dict, states: tuple[str, ...]) -> list[dict]:
    rows = [{"id": ident, **rec} for ident, rec in sorted(tasks.items())
            if str(rec.get("state") or "") in states]
    return rows


def _fmt_task(row: dict) -> str:
    return (f"{row['id']} state={row.get('state')} "
            f"pri={row.get('priority') or '-'} "
            f"owner={row.get('owner') or '-'} "
            f"title={row.get('title') or '-'}")


def _emit(text: str, cap: int, name: str, root: Path, *, full: bool = False) -> int:
    text = text.rstrip("\n") + "\n"
    size = len(text.encode("utf-8"))
    if full or size <= cap:
        sys.stdout.write(text)
        return 0
    folder = root / ".scratch" / "crew-ops"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}.txt"
    path.write_text(text, encoding="utf-8")
    sys.stdout.write(
        f"{name}: 超帽 {size}B > {cap}B；全文 --full 或读 {path}\n")
    return 0


def _l0_map() -> str:
    return (
        "crew-ops：公共操作（默认本仓+active+字节帽）\n"
        "agent   list|show          在跑/占用/待回执工位\n"
        "task    running|open|ready|show  任务\n"
        "receipt pending|show       未消费回执\n"
        "handoff read|write         整份交接 .planning/<flow>/handoff.md\n"
        "分层：L0 地图 ≤1KB｜L1/L2 ≤2KB｜L3 只回 path\n"
        "参数：--all 全状态｜--cross-repo 跨仓｜--full 解帽\n"
        "下一跳：crew-ops task running｜crew-ops receipt pending｜"
        "crew-ops handoff read\n")


def _agent_rows(root: Path, *, include_all: bool,
                cross_repo: bool) -> tuple[list[dict], list[dict]]:
    result = crew_workers.collect(root)
    workers = result.get("workers") or []
    local = workers if include_all else [w for w in workers if w["active"]]
    cross: list[dict] = []
    if cross_repo:
        try:
            import herdr_cli  # 延迟导入：Herdr 不可用不影响本仓查询
            known = {str(w.get("name")) for w in workers}
            base = root.resolve()
            for agent in herdr_cli.agents():
                name = str(agent.get("name") or "").strip()
                if not name or name in known:
                    continue
                cwd = str(agent.get("cwd") or agent.get("foreground_cwd") or "")
                try:
                    inside = Path(cwd).resolve().is_relative_to(base)
                except (OSError, ValueError):
                    inside = False
                if cwd and inside:
                    continue
                cross.append({"name": name, "cwd": cwd or "?",
                              "status": agent.get("agent_status") or "?"})
        except Exception:  # noqa: BLE001 - 跨仓取数失败只降级为空
            cross = []
    return local, cross


def _cmd_agent(name: str, args, root: Path) -> int:
    if name == "list":
        rows, cross = _agent_rows(root, include_all=args.all,
                                  cross_repo=args.cross_repo)
        lines = ["agent 工位（默认 active）" if not args.all else "agent 工位（全量）"]
        for worker in rows:
            lines.append(
                f"{worker['name']} pane={worker['pane'] or '?'} "
                f"status={worker['agent_status']} "
                f"active={int(bool(worker['active']))} "
                f"reasons={','.join(worker['reasons']) or 'idle'}")
        if args.cross_repo:
            lines.append(f"跨仓工位 {len(cross)}")
            for item in cross:
                lines.append(
                    f"{item['name']} status={item['status']} cwd={item['cwd']}")
        if not rows and not cross:
            lines.append("无；下一跳 crew-workers.py --all")
        return _emit("\n".join(lines), CAP_L1, "agent-list", root,
                     full=args.full)
    result = crew_workers.collect(root)
    worker = next((w for w in result.get("workers") or []
                   if str(w.get("name")) == args.target), None)
    if worker is None:
        raise OpsError(f"agent 不存在: {args.target}；下一跳 crew-ops agent list --all")
    lines = [f"name={worker['name']}", f"pane={worker['pane'] or '?'}",
             f"role={worker['role']}", f"status={worker['agent_status']}",
             f"active={int(bool(worker['active']))}",
             f"reasons={','.join(worker['reasons']) or 'idle'}",
             f"receipt_pending={len(worker['receipt_pending'])}",
             f"in_flight={worker['in_flight']}",
             f"background={worker['background_shells']}"]
    return _emit("\n".join(lines), CAP_L2, "agent-show", root, full=args.full)


def _cmd_task(name: str, args, root: Path) -> int:
    tasks = _tasks(root)
    if name == "show":
        rec = tasks.get(args.target)
        if rec is None:
            raise OpsError(f"task 不存在: {args.target}；下一跳 crew-ops task running")
        if args.file:
            path = crew_protocol.crew_root(root) / "events.jsonl"
            sys.stdout.write(f"path: {path}\n")
            return 0
        lines = [f"id={args.target}"]
        for key in ("state", "owner", "priority", "title", "type", "depends_on",
                    "evidence", "verdict", "reason", "created", "updated"):
            lines.append(f"{key}={rec.get(key)}")
        return _emit("\n".join(lines), CAP_L2, "task-show", root, full=args.full)
    if name == "running":
        rows = _task_rows(tasks, ("running",))
    elif name == "open":
        rows = _task_rows(tasks, ACTIVE_TASK_STATES)
    else:
        rows = _task_rows(tasks, ("ready",))
        rows.sort(key=lambda row: str(row.get("priority") or "zzz"))
    if args.all:
        rows = [{"id": ident, **rec} for ident, rec in sorted(tasks.items())]
    lines = [f"task {name}（{'全量' if args.all else 'active'}）{len(rows)}"]
    lines.extend(_fmt_task(row) for row in rows)
    if not rows:
        lines.append("无；下一跳 crew-task.py list --all")
    if args.cross_repo:
        lines.append("跨仓：task 仅本仓（任务事件按仓库存放）")
    return _emit("\n".join(lines), CAP_L1, f"task-{name}", root,
                 full=args.full)


def _receipt_rows(root: Path, *, include_all: bool,
                  cross_repo: bool) -> list[dict]:
    crew = _crew_dir(root)
    receipts = crew_workers.load_receipts(crew)
    read_ids = crew_workers.read_read_ids(crew)
    project = _project_id(root, _load_cfg(root))
    rows: list[dict] = []
    for receipt in receipts:
        rid = str(receipt.get("receipt_id") or "")
        if not include_all and rid in read_ids:
            continue
        from_project = str(receipt.get("from_project") or "").strip()
        target_project = str(receipt.get("target_project") or "").strip()
        foreign = bool(
            (from_project and from_project != project)
            or (target_project and target_project != project))
        if foreign and not cross_repo:
            continue
        rows.append(receipt)
    return rows


def _fmt_receipt(receipt: dict) -> str:
    summary = " ".join(str(receipt.get("summary") or "").split())
    if len(summary) > 80:
        summary = summary[:77] + "..."
    return (f"{receipt.get('receipt_id')} status={receipt.get('status') or '-'} "
            f"kind={receipt.get('kind') or '-'} "
            f"from={receipt.get('from') or '-'} "
            f"task={receipt.get('task_id') or receipt.get('task') or '-'} "
            f"summary={summary or '-'}")


def _cmd_receipt(name: str, args, root: Path) -> int:
    crew = _crew_dir(root)
    if name == "show":
        path = crew / "inbox" / f"{args.target}.json"
        if not path.is_file():
            raise OpsError(f"receipt 不存在: {args.target}；下一跳 crew-ops receipt pending")
        if args.file:
            sys.stdout.write(f"path: {path}\n")
            return 0
        try:
            receipt = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise OpsError(f"receipt 不可读: {path}: {exc}") from exc
        lines = [f"path={path}"]
        for key in ("receipt_id", "status", "kind", "from", "to", "task_id",
                    "task", "ts", "summary", "evidence", "missing"):
            if key in receipt:
                lines.append(f"{key}={receipt.get(key)}")
        return _emit("\n".join(lines), CAP_L2, "receipt-show", root,
                     full=args.full)
    rows = _receipt_rows(root, include_all=args.all,
                         cross_repo=args.cross_repo)
    lines = [f"receipt pending（{'全量' if args.all else '未消费'}"
             f"{'+跨仓' if args.cross_repo else ''}）{len(rows)}"]
    for receipt in rows:
        lines.append(_fmt_receipt(receipt))
    if not rows:
        lines.append("无；下一跳 crew-msg.py ls --all")
    return _emit("\n".join(lines), CAP_L1, "receipt-pending", root,
                 full=args.full)


def _flow_dirs(root: Path) -> list[Path]:
    planning = root / ".planning"
    if not planning.is_dir():
        return []
    flows = []
    for child in sorted(planning.iterdir()):
        if not child.is_dir() or child.name.startswith("_"):
            continue
        if child.name in {"portfolio", "playbooks", "evidence"}:
            continue
        if (child / "plan.md").is_file() or (child / "handoff.md").is_file():
            flows.append(child)
    return flows


def _cmd_handoff(name: str, args, root: Path) -> int:
    if name == "write":
        if not args.flow:
            raise OpsError("handoff write 需要 --flow <flow>")
        flow_dir = root / ".planning" / args.flow
        flow_dir.mkdir(parents=True, exist_ok=True)
        if args.file:
            try:
                text = Path(args.file).read_text(encoding="utf-8")
            except OSError as exc:
                raise OpsError(f"读取交接稿失败: {args.file}: {exc}") from exc
        else:
            text = sys.stdin.read()
        size = len(text.encode("utf-8"))
        if size > HANDOFF_MAX_BYTES:
            raise OpsError(
                f"handoff {size}B > {HANDOFF_MAX_BYTES}B；请精简后重写")
        missing = [title for title in HANDOFF_SECTIONS
                   if title not in text]
        if missing:
            raise OpsError(
                "handoff 缺章节: " + "、".join(missing)
                + "（需状态/对话中的决策/下一步/阻塞/指针）")
        path = flow_dir / "handoff.md"
        crew_util.atomic_write_text(path, text.rstrip("\n") + "\n")
        sys.stdout.write(f"written: {path} ({size}B)\n")
        return 0
    flows = _flow_dirs(root)
    if args.flow:
        flows = [root / ".planning" / args.flow]
    rows = []
    for flow_dir in flows:
        path = flow_dir / "handoff.md"
        if path.is_file():
            rows.append((flow_dir.name, path,
                         len(path.read_text(encoding="utf-8").encode("utf-8"))))
        elif args.flow:
            raise OpsError(
                f"handoff 不存在: {path}；先 crew-ops handoff write --flow "
                f"{flow_dir.name}")
    if args.file:
        sys.stdout.write("path: " + (str(rows[0][1]) if len(rows) == 1
                                     else [str(r[1]) for r in rows]) + "\n")
        return 0
    if not rows:
        return _emit("handoff: 无；活跃流写入口 crew-ops handoff write --flow <flow>",
                     CAP_L1, "handoff-read", root, full=args.full)
    if args.flow and len(rows) == 1:
        return _emit(rows[0][1].read_text(encoding="utf-8"), CAP_L2,
                     "handoff-read", root, full=args.full)
    lines = [f"handoff 活跃流 {len(rows)}"]
    lines.extend(f"{flow} {size}B {path}" for flow, path, size in rows)
    lines.append("下一跳：crew-ops handoff read --flow <flow>")
    return _emit("\n".join(lines), CAP_L1, "handoff-read", root,
                 full=args.full)


def _add_flags(parser: argparse.ArgumentParser, *, file_ok: bool = False) -> None:
    parser.add_argument("--all", action="store_true", help="全状态（默认 active）")
    parser.add_argument("--cross-repo", action="store_true", help="含跨仓条目")
    parser.add_argument("--full", action="store_true", help="解除字节帽")
    if file_ok:
        parser.add_argument("--file", action="store_true", help="L3：只回 path")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="公共操作工具：只读查询 + handoff 整份读写（L0–L3 分层）")
    parser.add_argument("--root", help="仓根（默认从 cwd 向上找 .planning）")
    groups = parser.add_subparsers(dest="group")

    agent = groups.add_parser("agent", help="工位列表/详情")
    agent_sub = agent.add_subparsers(dest="action", required=True)
    agent_list = agent_sub.add_parser("list")
    _add_flags(agent_list)
    agent_show = agent_sub.add_parser("show")
    agent_show.add_argument("target")
    _add_flags(agent_show)

    task = groups.add_parser("task", help="任务查询")
    task_sub = task.add_subparsers(dest="action", required=True)
    for action in ("running", "open", "ready"):
        task_list = task_sub.add_parser(action)
        _add_flags(task_list)
    task_show = task_sub.add_parser("show")
    task_show.add_argument("target")
    _add_flags(task_show, file_ok=True)

    receipt = groups.add_parser("receipt", help="回执查询")
    receipt_sub = receipt.add_subparsers(dest="action", required=True)
    receipt_pending = receipt_sub.add_parser("pending")
    _add_flags(receipt_pending)
    receipt_show = receipt_sub.add_parser("show")
    receipt_show.add_argument("target")
    _add_flags(receipt_show, file_ok=True)

    handoff = groups.add_parser("handoff", help="交接整份读写")
    handoff_sub = handoff.add_subparsers(dest="action", required=True)
    handoff_read = handoff_sub.add_parser("read")
    handoff_read.add_argument("--flow")
    _add_flags(handoff_read, file_ok=True)
    handoff_write = handoff_sub.add_parser("write")
    handoff_write.add_argument("--flow", required=True)
    handoff_write.add_argument("--file", help="从文件读入（默认 stdin）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = _resolve_root(args.root)
    if not args.group:
        return _emit(_l0_map(), CAP_L0, "map", root)
    try:
        if args.group == "agent":
            return _cmd_agent(args.action, args, root)
        if args.group == "task":
            return _cmd_task(args.action, args, root)
        if args.group == "receipt":
            return _cmd_receipt(args.action, args, root)
        return _cmd_handoff(args.action, args, root)
    except (OpsError, crew_paths.CrewPathsError) as exc:
        print(f"crew-ops: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
