#!/usr/bin/env python3
"""统一任务域薄 CLI：人和 agent 共用。

只做参数映射与查询展示；写操作复用 `crew-state.py transition`（内部即
`crew_protocol` 事件），不复制状态机/权限/依赖逻辑。默认输出人类表格，
`--json` 供自动化。
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import subprocess
import sys
from pathlib import Path

from ..core import protocol as _core_protocol
from ..core import taskclass as taskclass
from ..receipts import protocol as _receipt_protocol


class _ProtocolProxy:
    """组合 core/receipts 协议：ready_order 来自 receipts，其余来自 core。"""

    def __getattr__(self, name):
        for mod in (_core_protocol, _receipt_protocol):
            if name in mod.__dict__:
                return mod.__dict__[name]
        raise AttributeError(name)


protocol = _ProtocolProxy()


def _call_state(argv: list[str]) -> tuple[int, str, str]:
    """包内调用 crew-state 实现（替代子进程调兄弟脚本，输出/退出码等价）。"""
    from . import state as state_cli

    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = state_cli.main(argv)
    except SystemExit as exc:
        code = exc.code
        rc = code if isinstance(code, int) else (0 if code is None else 2)
    return int(rc or 0), out.getvalue(), err.getvalue()


def _root(value: str | None) -> Path:
    if value:
        return Path(value).resolve()
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"],  # noqa: S607
                             capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return Path.cwd()
    return Path(top.strip()).resolve()


def _tasks(root: Path) -> dict:
    events = protocol.read_events(protocol.crew_root(root))
    return protocol.derive_state(events)["tasks"]


def _next_rev(rec: dict) -> str:
    try:
        return str(int(rec.get("rev") or 0) + 1)
    except (TypeError, ValueError):
        return "1"


def _run(root: Path, ident: str, to: str, *, actor: str, source: str = "cli",  # noqa: PLR0913
         revision: str | None = None, **opts) -> None:
    tasks = _tasks(root)
    revision = revision or _next_rev(tasks.get(ident, {}))
    args = ["--root", str(root), "transition",
            "task", ident, to, "--actor", actor, "--source", source,
            "--revision", revision]
    for name, value in opts.items():
        if value is None or value == "" or value == []:
            continue
        flag = "--from" if name == "from_owner" else "--" + name.replace("_", "-")
        if isinstance(value, bool):
            if value:
                args.append(flag)
        elif isinstance(value, (list, tuple)):
            for item in value:
                args.extend([flag, str(item)])
        else:
            args.extend([flag, str(value)])
    rc, stdout, stderr = _call_state(args)
    if rc != 0:
        sys.stderr.write(stderr or stdout)
        raise SystemExit(rc)
    print(stdout.strip())


def _owner(tasks: dict, ident: str, fallback: str = "") -> str:
    return str((tasks.get(ident) or {}).get("owner") or fallback).strip()


def _rows(tasks: dict, ids) -> list[list[str]]:
    return [[ident, str(tasks[ident].get("state") or ""),
             str(tasks[ident].get("task_kind") or "-"),
             str(tasks[ident].get("priority", "")),
             str(tasks[ident].get("owner") or ""),
             str(tasks[ident].get("title") or ""),
             ",".join(tasks[ident].get("depends_on") or [])] for ident in ids]


def _table(header: list[str], rows: list[list[str]]) -> None:
    print("\t".join(header))
    for row in rows:
        print("\t".join(row))


OPEN_STATES = ("running", "ready", "blocked")


def _filter(tasks: dict, args) -> list[str]:
    ids = []
    for ident, rec in sorted(tasks.items()):
        state = rec.get("state")
        if args.status:
            if state not in args.status:
                continue
        elif not getattr(args, "all", False) and state not in OPEN_STATES:
            continue
        if args.owner and str(rec.get("owner") or "") != args.owner:
            continue
        ids.append(ident)
    return ids


def _taskclass_config(root: Path) -> dict:
    return taskclass.load_config(root)


def _require_kind(root: Path, kind: str) -> str:
    """T237：`requireTaskKind=true` 时新建任务必须声明合法 task_kind。"""
    cfg = _taskclass_config(root)
    cleaned = taskclass.normalize_kind(kind)
    if not cleaned and cfg.get("requireTaskKind"):
        sys.stderr.write(taskclass.missing_kind_message(cfg) + "\n")
        raise SystemExit(2)
    if cleaned and not taskclass.valid_kind(cleaned, cfg):
        sys.stderr.write(
            f"task_kind 非法：{cleaned!r}；可选 "
            + "/".join(cfg.get("kinds") or []) + "\n")
        raise SystemExit(2)
    return cleaned


def cmd_create(args, root):
    kind = _require_kind(root, args.task_kind)
    _run(root, args.id, "ready", actor=args.actor, revision="create",
         title=args.title, priority=args.priority, depends_on=args.depends_on,
         type=args.type, task_kind=kind, owner=args.owner)


def cmd_list(args, root):
    tasks = _tasks(root)
    ids = _filter(tasks, args)
    if args.json:
        print(json.dumps([{"id": i, **{k: tasks[i].get(k) for k in
                         ("state", "task_kind", "owner", "priority", "title",
                          "depends_on", "verdict", "reason")}} for i in ids],
                         ensure_ascii=False, indent=2))
        return
    _table(["ID", "STATE", "KIND", "PRI", "OWNER", "TITLE", "DEPENDS"],
           _rows(tasks, ids))


def cmd_show(args, root):
    tasks = _tasks(root)
    rec = tasks.get(args.id)
    if rec is None:
        raise SystemExit(f"task not found: {args.id}")
    if args.json:
        print(json.dumps({"id": args.id, **rec}, ensure_ascii=False, indent=2))
        return
    for key in ("state", "owner", "priority", "title", "type", "task_kind",
                "depends_on", "evidence", "verdict", "reason", "created",
                "updated"):
        print(f"{key}\t{rec.get(key)}")


def cmd_ready(args, root):
    tasks = _tasks(root)
    levels = _priority_levels(root)
    order = protocol.ready_order(tasks, levels)
    if args.json:
        print(json.dumps([{"id": i, "priority": tasks[i].get("priority"),
                           "title": tasks[i].get("title", "")} for i in order],
                         ensure_ascii=False, indent=2))
        return
    _table(["ID", "PRI", "TITLE"],
           [[i, str(tasks[i].get("priority")), str(tasks[i].get("title") or "")]
            for i in order])


def _priority_levels(root: Path) -> list[str]:
    try:
        cfg_path = root / ".crew" / "orchestration.json"
        if not cfg_path.is_file():
            cfg_path = root / ".planning" / "orchestration.json"
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    levels = data.get("priorityLevels") if isinstance(data, dict) else None
    return [str(item) for item in levels] if isinstance(levels, list) else []


def cmd_start(args, root):
    opts = {"owner": args.owner, "slot": args.owner}
    reassign = bool(getattr(args, "reassign", False))
    # 普通 start 由 owner 自己开始；改派由 helm/firstmate 发起（可用 --actor 覆盖）。
    actor = str(getattr(args, "actor", "") or "").strip() or (
        "helm" if reassign else args.owner)
    if reassign:
        # T235：改派 running owner 必须显式 --from --reason，禁止静默覆盖。
        if not str(getattr(args, "from_owner", "") or "").strip():
            raise SystemExit("--reassign 必须同时给 --from <旧 owner>")
        if not str(getattr(args, "reason", "") or "").strip():
            raise SystemExit("--reassign 必须同时给 --reason <理由>")
        opts.update({"reassign": True,
                     "from_owner": args.from_owner,
                     "reason": args.reason})
    _run(root, args.id, "running", actor=actor, **opts)


def cmd_done(args, root):
    tasks = _tasks(root)
    owner = _owner(tasks, args.id, args.owner)
    source = "cli" if owner and args.actor == owner else "helm"
    actor = args.actor or owner or "helm"
    _run(root, args.id, "done", actor=actor, source=source,
         evidence=args.evidence, verdict=args.verdict)


def cmd_block(args, root):
    tasks = _tasks(root)
    actor = args.actor or _owner(tasks, args.id) or "helm"
    _run(root, args.id, "blocked", actor=actor, reason=args.reason)


def cmd_unblock(args, root):
    tasks = _tasks(root)
    actor = args.actor or _owner(tasks, args.id) or "helm"
    _run(root, args.id, "running", actor=actor)


def cmd_cancel(args, root):
    _run(root, args.id, "cancelled", actor=args.actor or "helm",
         note=args.reason)


def cmd_kind(args, root):
    """T237：给存量任务补录事项类别（不改变状态）。"""
    tasks = _tasks(root)
    rec = tasks.get(args.id)
    if rec is None:
        raise SystemExit(f"task not found: {args.id}")
    kind = _require_kind(root, args.kind)
    _run(root, args.id, rec.get("state") or "ready", actor=args.actor,
         revision=_next_rev(rec), task_kind=kind)


def cmd_dep(args, root):
    tasks = _tasks(root)
    if args.action == "graph":
        for ident in sorted(tasks):
            deps = tasks[ident].get("depends_on") or []
            if deps:
                print(f"{ident} -> {', '.join(deps)}")
        return
    rec = tasks.get(args.id)
    if rec is None:
        raise SystemExit(f"task not found: {args.id}")
    deps = list(rec.get("depends_on") or [])
    if args.action == "add" and args.dep not in deps:
        deps.append(args.dep)
    elif args.action == "remove" and args.dep in deps:
        deps.remove(args.dep)
    else:
        print(f"no change: {args.id} {args.action} {args.dep}")
        return
    _run(root, args.id, rec.get("state") or "ready", actor="helm-1",
         depends_on=deps)


def cmd_priority(args, root):
    tasks = _tasks(root)
    rec = tasks.get(args.id)
    if rec is None:
        raise SystemExit(f"task not found: {args.id}")
    _run(root, args.id, rec.get("state") or "ready", actor="helm-1",
         priority=args.value)


def cmd_verify(args, root):
    tasks = _tasks(root)
    rec = tasks.get(args.id) or {}
    if str(rec.get("type") or "") != "verification":
        raise SystemExit(f"{args.id} 不是 verification 任务（--type verification）")
    owner = _owner(tasks, args.id, args.owner)
    _run(root, args.id, "done", actor=args.actor or owner or "helm",
         evidence=args.evidence, verdict=args.verdict)


def cmd_migrate(args, root):
    mode = "migrate" if args.dry_run else "backfill"
    cmd = ["--root", str(root), mode]
    if not args.dry_run:
        cmd.append("--apply")
    rc, stdout, stderr = _call_state(cmd)
    sys.stdout.write(stdout)
    sys.stderr.write(stderr)
    raise SystemExit(rc)


def _add_task_parsers(sub) -> None:  # noqa: PLR0915
    create = sub.add_parser("create", help="创建任务（ready）")
    create.add_argument("id")
    create.add_argument("--title", default="")
    create.add_argument("--priority", default="")
    create.add_argument("--depends-on", action="append", default=[])
    create.add_argument("--type", default="")
    create.add_argument("--task-kind", dest="task_kind", default="",
                        help="事项类别（T237）：cleanup/ops/docs/feature/"
                             "bugfix/investigation/review")
    create.add_argument("--owner", default="")
    create.add_argument("--actor", default="helm-1")
    create.set_defaults(func=cmd_create)

    listing = sub.add_parser("list", help="列出任务（默认未关闭）")
    listing.add_argument("--status", action="append", default=[])
    listing.add_argument("--owner", default="")
    listing.add_argument("--all", action="store_true", help="含 done/cancelled")
    listing.add_argument("--json", action="store_true")
    listing.set_defaults(func=cmd_list)

    show = sub.add_parser("show", help="查看任务")
    show.add_argument("id")
    show.add_argument("--json", action="store_true")
    show.set_defaults(func=cmd_show)

    ready = sub.add_parser("ready", help="ready 队列（priority 排序）")
    ready.add_argument("--sort", default="priority")
    ready.add_argument("--json", action="store_true")
    ready.set_defaults(func=cmd_ready)

    start = sub.add_parser("start", help="开始任务（owner）")
    start.add_argument("id")
    start.add_argument("--owner", required=True)
    start.add_argument(
        "--reassign", action="store_true",
        help="改派 running 任务 owner（必须给 --from <旧owner> --reason <理由>）")
    start.add_argument("--from", dest="from_owner", default="",
                       help="改派前的旧 owner")
    start.add_argument("--reason", default="", help="改派原因")
    start.add_argument("--actor", default="",
                       help="发起者（默认普通 start=owner，改派=helm）")
    start.set_defaults(func=cmd_start)

    done = sub.add_parser("done", help="完成任务（owner 带证据）")
    done.add_argument("id")
    done.add_argument("--evidence", action="append", default=[])
    done.add_argument("--verdict", default="")
    done.add_argument("--owner", default="")
    done.add_argument("--actor", default="")
    done.set_defaults(func=cmd_done)

    block = sub.add_parser("block", help="阻塞任务")
    block.add_argument("id")
    block.add_argument("--reason", required=True)
    block.add_argument("--actor", default="")
    block.set_defaults(func=cmd_block)

    unblock = sub.add_parser("unblock", help="解除阻塞")
    unblock.add_argument("id")
    unblock.add_argument("--actor", default="")
    unblock.set_defaults(func=cmd_unblock)

    cancel = sub.add_parser("cancel", help="取消任务")
    cancel.add_argument("id")
    cancel.add_argument("--reason", default="")
    cancel.add_argument("--actor", default="helm-1")
    cancel.set_defaults(func=cmd_cancel)

    kind = sub.add_parser("kind", help="补录事项类别（T237，不改状态）")
    kind.add_argument("id")
    kind.add_argument("kind")
    kind.add_argument("--actor", default="helm-1")
    kind.set_defaults(func=cmd_kind)


def _add_admin_parsers(sub) -> None:
    dep = sub.add_parser("dep", help="依赖增删/图")
    dep.add_argument("action", choices=["add", "remove", "graph"])
    dep.add_argument("id", nargs="?")
    dep.add_argument("dep", nargs="?")
    dep.set_defaults(func=cmd_dep)

    priority = sub.add_parser("priority", help="设置优先级")
    priority.add_argument("id")
    priority.add_argument("value")
    priority.set_defaults(func=cmd_priority)

    verify = sub.add_parser("verify", help="验收任务 done（verdict）")
    verify.add_argument("id")
    verify.add_argument("--verdict", required=True, choices=["PASS", "FAIL"])
    verify.add_argument("--evidence", action="append", default=[])
    verify.add_argument("--owner", default="")
    verify.add_argument("--actor", default="")
    verify.set_defaults(func=cmd_verify)

    migrate = sub.add_parser("migrate", help="旧状态迁移")
    grp = migrate.add_mutually_exclusive_group(required=True)
    grp.add_argument("--dry-run", action="store_true")
    grp.add_argument("--apply", action="store_true")
    migrate.set_defaults(func=cmd_migrate)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="crew-task.py", description="统一任务域薄 CLI（人/agent 共用）")
    parser.add_argument("--root", help="仓根；默认从 cwd 向上找 git")
    sub = parser.add_subparsers(dest="command", required=True)
    _add_task_parsers(sub)
    _add_admin_parsers(sub)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = _root(args.root)
    try:
        args.func(args, root)
    except SystemExit:
        raise
    except protocol.CorruptEventLog as exc:
        print(f"corrupt: {exc}; run crew-state.py recover", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
