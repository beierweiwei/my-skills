#!/usr/bin/env python3
"""crew-ops：所有角色共用的公共操作工具（只读查询 + handoff 整份读写）。

用法：
  crew ops                       # L0 地图（≤1KB）
  crew ops agent list [--all] [--cross-repo]
  crew ops agent show <name> [--json] [--full]
  crew ops task running|open|ready [--all] [--cross-repo]
  crew ops task show <id> [--file]
  crew ops receipt pending [--all] [--cross-repo]
      [--json] [--limit N] [--fields a,b]
  crew ops receipt show <id> [--file] [--json]
      [--fields a,b] [--verify]
  crew ops wait --for <unread-receipt|agent-idle|
      agent-done|task-change> [--target X] [--timeout N] [--interval S] [--json]
      # 仅脚本/CI/后台/测试用；编排会话（helm/firstmate）禁止前台调用
  crew ops plan show --flow F [--query KW] [--section H2] [--full]
  crew ops plan next-step --flow F (--append ENTRY |
      --remove MATCH | --set ENTRY [--set ENTRY ...])
  crew ops plan phase-status|decision|error --flow F ...  写 Phase/决策/错误
  crew ops plan chain-status|todo --flow F ...             业务链节点/todo/待 Captain
  crew ops backlog defer|accept --flow F ...              Backlog [待验] 登记/勾销
  crew ops feedback update --flow F --id FB-N ...         feedback 状态/去向流转
  crew ops progress tail --flow F [--lines N]
  crew ops handoff read [--flow F] [--all] [--file]
  crew ops handoff write --flow F [--file PATH]  # stdin 亦可
  crew ops handoff status [--flow F] [--json]  # 运行态短摘要

分层：L0 地图 ≤1KB；L1 列表/摘要 ≤2KB；L2 单条详情 ≤2KB；L3 只回 path。
默认 = 本仓 + active + 字节帽；--all 全状态、--cross-repo 跨仓、--full 解帽
三者独立。超帽落 .scratch/crew-ops/ 并只回指针。本工具不写任务/回执，
写入口分别是 crew task / crew msg；仅 handoff 允许整份覆写。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

from ..core import config as crew_config
from ..core import paths as crew_paths
from ..core import protocol as crew_protocol
from ..core import util as crew_util
from ..guard import handoff_truth as crew_handoff_truth
from ..guard import workers as crew_workers
from . import ops_ext as crew_ops_ext  # T243：扩展子命令（wait/plan/progress/receipt verify）
from . import plan_write as crew_plan_write  # T314：plan/backlog/feedback 统一写命令

crew_ops_ext.bind_ops(sys.modules.get(__package__) or sys.modules[__name__])

CAP_L0 = 1024
CAP_L1 = 2048
CAP_L2 = 2048
ACTIVE_TASK_STATES = ("running", "ready", "blocked")
TERMINAL_TASK_STATES = {"done", "cancelled", "done_claimed", "accepted", "archived"}
HANDOFF_SECTIONS = ("状态", "决策", "下一步", "阻塞", "指针")
HANDOFF_MAX_BYTES = 2048
FLOW_RE = re.compile(r"^[a-z0-9_-]+$")
FLOW_TASK_REF_RE = re.compile(r"\bT\d+\b|flow:[A-Za-z0-9_.-]+/[^\s，。；、`'\"()（）]+")
FLOW_PLAN_FILES = ("task_plan.md", "handoff-state.md", "handoff.md", "plan.md")
PENDING_PREVIEW = 20
SCRATCH_RETENTION_DAYS = 7


class OpsError(Exception):
    """可读错误：打印后以非零退出。"""


def _resolve_root(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    cur = Path.cwd().resolve()
    for candidate in [cur, *cur.parents]:
        if (candidate / ".planning").is_dir():
            return candidate
    return Path(__file__).resolve().parents[2]


def _load_cfg(root: Path) -> dict:
    try:
        data = json.loads(
            crew_config.resolve_config_path(root).read_text(encoding="utf-8"))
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


def _priority_key(value: object) -> tuple[int, float | str]:
    """P2-9：数值 priority 按数值排序，缺失/非数值排后。"""
    try:
        return (0, float(str(value)))
    except (TypeError, ValueError):
        return (1, str(value or ""))


def _fmt_task(row: dict) -> str:
    return (f"{row['id']} state={row.get('state')} "
            f"pri={row.get('priority') or '-'} "
            f"owner={row.get('owner') or '-'} "
            f"title={row.get('title') or '-'}")


def _scratch_write(root: Path, name: str, text: str) -> Path:
    folder = root / ".scratch" / "crew-ops"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}.txt"
    path.write_text(text, encoding="utf-8")
    return path


def _cleanup_scratch(root: Path, *, days: int = SCRATCH_RETENTION_DAYS) -> int:
    """P2-4：清理本工具 .scratch/crew-ops 下超过 7 天的文件，不碰其他文件。"""
    folder = root / ".scratch" / "crew-ops"
    if not folder.is_dir():
        return 0
    cutoff = time.time() - days * 86400
    removed = 0
    for path in folder.glob("*"):
        try:
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def _emit(text: str, cap: int, name: str, root: Path, *, full: bool = False) -> int:
    text = text.rstrip("\n") + "\n"
    size = len(text.encode("utf-8"))
    if full or size <= cap:
        sys.stdout.write(text)
        return 0
    path = _scratch_write(root, name, text)
    sys.stdout.write(
        f"{name}: 超帽 {size}B > {cap}B；全文 --full 或读 {path}\n")
    return 0


def _l0_map() -> str:
    return (
        "crew ops：公共操作（默认本仓+active+字节帽）\n"
        "agent   list|show          在跑/占用/待回执/ctx/compact 工位\n"
        "task    running|open|ready|show  任务\n"
        "receipt pending|show       未消费回执（--json/--fields/--verify）\n"
        "handoff read|write         整份交接 .planning/<flow>/handoff.md\n"
        "handoff status [--json]    运行态短摘要（活跃工位/待处置回执/通知）\n"
        "wait    --for unread-receipt|agent-idle|agent-done|task-change\n"
        "        （仅脚本/CI/后台/测试；编排禁前台）\n"
        "plan show / progress tail  --flow F 计划/进度摘录（≤2KB）\n"
        "plan next-step / phase-status / decision / error / chain-status / todo  写 plan\n"
        "backlog defer|accept / feedback update  待验登记/验收与反馈流转\n"
        "分层：L0 地图 ≤1KB｜L1/L2 ≤2KB｜L3 只回 path\n"
        "参数：--all 全状态｜--cross-repo 跨仓｜--full 解帽｜--json\n"
        "下一跳：crew ops task running｜crew ops receipt pending｜"
        "crew ops wait --help\n")


def _agent_rows(root: Path, *, include_all: bool,
                cross_repo: bool) -> tuple[list[dict], list[dict]]:
    result = crew_workers.collect(root)
    workers = result.get("workers") or []
    local = workers if include_all else [w for w in workers if w["active"]]
    cross: list[dict] = []
    if cross_repo:
        try:
            from ..core import herdr_cli  # 延迟导入：Herdr 不可用不影响本仓查询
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
            lines.append("无；下一跳 crew workers --all")
        return _emit("\n".join(lines), CAP_L1, "agent-list", root,
                     full=args.full)
    result = crew_workers.collect(root)
    worker = next((w for w in result.get("workers") or []
                   if str(w.get("name")) == args.target), None)
    if worker is None:
        raise OpsError(f"agent 不存在: {args.target}；下一跳 crew ops agent list --all")
    return crew_ops_ext.cmd_agent_show(worker, args, root)


def _evidence_path(root: Path, text: str) -> Path | None:
    """回执证据串转仓内现有路径；命令/检查/URL 等非路径证据返回 None。"""
    raw = text.strip()
    if not raw or raw.split(":", 1)[0] in {
            "cmd", "gate", "url", "run", "dry-run", "repro", "screenshot"}:
        return None
    raw = raw.split("=", 1)[0].strip().strip("`'\"")
    if not raw:
        return None
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    try:
        candidate = candidate.resolve()
        candidate.relative_to(root.resolve())
    except (OSError, ValueError):
        return None
    return candidate if candidate.exists() else None


def _task_files(root: Path, task_id: str, rec: dict) -> list[Path]:  # noqa: C901, PLR0912
    """任务专属文件/证据目录：流内 plan/handoff 引用 + 回执 changed_files/evidence。"""
    paths: list[Path] = []
    seen: set[Path] = set()

    def add(path: Path) -> None:
        try:
            resolved = path.resolve()
        except OSError:
            return
        if resolved not in seen:
            seen.add(resolved)
            paths.append(resolved)

    planning = root / ".planning"
    if planning.is_dir():
        pattern = re.compile(
            rf"(?<![A-Za-z0-9_]){re.escape(task_id)}(?![A-Za-z0-9_])")
        for name in ("task_plan.md", "handoff-state.md", "handoff.md"):
            for path in sorted(planning.glob(f"*/{name}")):
                try:
                    text = path.read_text(encoding="utf-8")
                except OSError:
                    continue
                if pattern.search(text):
                    add(path)
    evidence = rec.get("evidence") or []
    if isinstance(evidence, str):
        evidence = [evidence]
    for receipt_id in evidence:
        receipt_path = _crew_dir(root) / "inbox" / f"{receipt_id}.json"
        if not receipt_path.is_file():
            continue
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for key in ("changed_files", "evidence", "worktree"):
            for item in receipt.get(key) or []:
                if isinstance(item, str):
                    found = _evidence_path(root, item)
                    if found is not None:
                        add(found)
    return paths


def _cmd_task(name: str, args, root: Path) -> int:  # noqa: C901
    tasks = _tasks(root)
    if name == "show":
        rec = tasks.get(args.target)
        if rec is None:
            raise OpsError(f"task 不存在: {args.target}；下一跳 crew ops task running")
        if args.file:
            paths = _task_files(root, args.target, rec)
            if not paths:
                sys.stdout.write(f"task {args.target}: 无专属文件或证据目录\n")
                return 0
            lines = [f"task {args.target} 专属文件/证据目录 {len(paths)}"]
            lines.extend(f"path: {path}" for path in paths)
            return _emit("\n".join(lines), CAP_L2, "task-show-file", root,
                         full=args.full)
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
        rows.sort(key=lambda row: _priority_key(row.get("priority")))
    if args.all:
        rows = [{"id": ident, **rec} for ident, rec in sorted(tasks.items())]
    lines = [f"task {name}（{'全量' if args.all else 'active'}）{len(rows)}"]
    lines.extend(_fmt_task(row) for row in rows)
    if not rows:
        lines.append("无；下一跳 crew task list --all")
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


def _fmt_receipt(receipt: dict, *, summary_limit: int = 80) -> str:
    summary = " ".join(str(receipt.get("summary") or "").split())
    if len(summary) > summary_limit:
        summary = summary[:summary_limit - 3] + "..."
    return (f"{receipt.get('receipt_id')} status={receipt.get('status') or '-'} "
            f"kind={receipt.get('kind') or '-'} "
            f"from={receipt.get('from') or '-'} "
            f"task={receipt.get('task_id') or receipt.get('task') or '-'} "
            f"summary={summary or '-'}")


def _cmd_receipt(name: str, args, root: Path) -> int:
    return crew_ops_ext.cmd_receipt(name, args, root)

def _flow_dirs(root: Path) -> list[Path]:
    """候选流目录：认 task_plan.md / handoff-state.md / handoff.md，兼容 plan.md。"""
    planning = root / ".planning"
    if not planning.is_dir():
        return []
    markers = ("task_plan.md", "handoff-state.md", "plan.md")
    flows = []
    for child in sorted(planning.iterdir()):
        if not child.is_dir() or child.name.startswith("_"):
            continue
        if child.name in {"portfolio", "playbooks", "evidence"}:
            continue
        if (any((child / name).is_file() for name in markers)
                or (child / "handoff.md").is_file()):
            flows.append(child)
    return flows


def _flow_task_ids(flow_dir: Path, tasks: dict) -> list[str]:
    """流 → 任务记录：`flow:<flow>/...` 命名 + 流内 plan/handoff 引用的 T-ID。"""
    ids = {ident for ident in tasks
           if ident.startswith(f"flow:{flow_dir.name}/")}
    for name in FLOW_PLAN_FILES:
        path = flow_dir / name
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for token in FLOW_TASK_REF_RE.findall(text):
            if token in tasks:
                ids.add(token)
    return sorted(ids)


def _classify_flow(tasks: dict, ids: list[str]) -> str:
    """任务库判定：有未终态任务=active；全终态=history；无记录=unknown。"""
    if not ids:
        return "unknown"
    states = {str((tasks.get(ident) or {}).get("state") or "") for ident in ids}
    if states - TERMINAL_TASK_STATES:
        return "active"
    return "history"


def _flow_states(root: Path, tasks: dict) -> dict[str, dict]:
    """返回 {flow: {kind, path, exists, size, tasks}}；kind∈active/history/unknown。"""
    result: dict[str, dict] = {}
    for flow_dir in _flow_dirs(root):
        ids = _flow_task_ids(flow_dir, tasks)
        handoff = flow_dir / "handoff.md"
        size = (len(handoff.read_text(encoding="utf-8").encode("utf-8"))
                if handoff.is_file() else None)
        result[flow_dir.name] = {
            "kind": _classify_flow(tasks, ids),
            "path": handoff,
            "exists": size is not None,
            "size": size,
            "tasks": ids,
        }
    return result


def _validate_flow(flow: str) -> str:
    """P2-2：flow 只允许 [a-z0-9_-]+，拒绝绝对路径/穿越。"""
    if not flow or not FLOW_RE.fullmatch(flow):
        raise OpsError(
            f"非法 flow: {flow!r}；只允许小写字母/数字/下划线/连字符"
            "（示例：release-2240）")
    return flow


def _handoff_write(args, root: Path) -> int:
    if not args.flow:
        raise OpsError("handoff write 需要 --flow <flow>")
    flow_dir = root / ".planning" / _validate_flow(args.flow)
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
    missing = [title for title in HANDOFF_SECTIONS if title not in text]
    if missing:
        raise OpsError(
            "handoff 缺章节: " + "、".join(missing)
            + "（需状态/对话中的决策/下一步/阻塞/指针）")
    path = flow_dir / "handoff.md"
    crew_util.atomic_write_text(path, text.rstrip("\n") + "\n")
    sys.stdout.write(f"written: {path} ({size}B)\n")
    return 0


def _handoff_overview(states: dict[str, dict], groups: dict[str, dict],
                      missing_active: list[str], full: bool) -> str:
    lines = [f"handoff 流 active {len(groups['active'])} / "
             f"history {len(groups['history'])} / unknown {len(groups['unknown'])}"
             f"（active 缺 handoff {len(missing_active)}）"]
    lines.append("## active")
    if not groups["active"]:
        lines.append("无")
    for name in sorted(groups["active"]):
        rec = groups["active"][name]
        if rec["exists"]:
            lines.append(f"{name} {rec['size']}B {rec['path']}")
        else:
            lines.append(
                f"{name} 缺 handoff；写入口 crew-ops handoff write --flow {name}")
    for kind in ("history", "unknown"):
        names = sorted(groups[kind])
        if full and names:
            lines.append(f"## {kind} {len(names)}")
            lines.extend(names)
        else:
            lines.append(f"## {kind} {len(names)}（--full 列名）")
    lines.append("下一跳：crew ops handoff read --flow <flow>")
    return "\n".join(lines)


def _handoff_status_text(data: dict) -> str:
    counts = data.get("receipts_counts") or {}
    lines = [
        f"handoff status（{data.get('checked_at')}）：活跃工位 "
        f"{data.get('active_worker_count', 0)} / 待处置回执 "
        f"{counts.get('actionable', 0)}（近期 {len(data.get('pending_receipts') or [])}，"
        f"较早 {counts.get('older_actionable', 0)} 聚合）/ 待处置通知 "
        f"{data.get('notifications_total', 0)}（列 "
        f"{len(data.get('pending_notifications') or [])}）",
    ]
    lines.append("## 活跃工位")
    lines += [f"- {row}" for row in data.get("active_workers") or []] or ["- 无"]
    lines.append("## 近期待处置回执")
    lines += [f"- {row.get('id')} {row.get('status')} task={row.get('task') or '—'} "
              f"age={row.get('age_min')}m"
              for row in data.get("pending_receipts") or []] or ["- 无"]
    lines.append("## 近期待处置通知")
    lines += [f"- {row.get('id')} from={row.get('from') or '?'} "
              f"age={row.get('age_min')}m {row.get('preview') or ''}"
              for row in data.get("pending_notifications") or []] or ["- 无"]
    lines.append("## 快照")
    lines += [f"- {row.get('flow')} snapshot_at={row.get('snapshot_at')} "
              f"valid={'yes' if row.get('valid') else 'no'}"
              + (f" issues={','.join(row.get('issues') or [])}" if row.get("issues") else "")
              for row in data.get("snapshots") or []] or ["- 无"]
    lines.append("下一跳：crew handoff read --json --strict；补查只用本命令/receipt pending")
    return "\n".join(lines)


def _handoff_status(root: Path, args) -> int:
    data = crew_handoff_truth.status_summary(root, flow=args.flow)
    if args.json:
        sys.stdout.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        return 0
    return _emit(_handoff_status_text(data), CAP_L1, "handoff-status", root,
                 full=args.full)


def _cmd_handoff(name: str, args, root: Path) -> int:  # noqa: C901, PLR0912
    if name == "status":
        return _handoff_status(root, args)
    if name == "write":
        return _handoff_write(args, root)
    if args.flow:
        flow_dir = root / ".planning" / _validate_flow(args.flow)
        path = flow_dir / "handoff.md"
        if not path.is_file():
            raise OpsError(
                f"handoff 不存在: {path}；先 crew-ops handoff write --flow "
                f"{flow_dir.name}")
        if args.file:
            sys.stdout.write(f"path: {path}\n")
            return 0
        return _emit(path.read_text(encoding="utf-8"), CAP_L2,
                     "handoff-read", root, full=args.full)
    states = _flow_states(root, _tasks(root))
    groups = {kind: {name: rec for name, rec in states.items()
                     if rec["kind"] == kind}
              for kind in ("active", "history", "unknown")}
    missing_active = sorted(name for name, rec in groups["active"].items()
                            if not rec["exists"])
    if args.file:
        if not states:
            return _emit("handoff: 无；活跃流写入口 crew-ops handoff write --flow <flow>",
                         CAP_L1, "handoff-read", root, full=args.full)
        for name in sorted(states):
            if states[name]["exists"]:
                sys.stdout.write(f"path: {states[name]['path']}\n")
        if missing_active:
            sys.stdout.write("缺 handoff（active）："
                             + "、".join(missing_active) + "\n")
        if args.full:
            for kind in ("history", "unknown"):
                missing = sorted(name for name, rec in groups[kind].items()
                                 if not rec["exists"])
                if missing:
                    sys.stdout.write(f"缺 handoff（{kind}）："
                                     + "、".join(missing) + "\n")
        return 0
    if not states:
        return _emit("handoff: 无；活跃流写入口 crew-ops handoff write --flow <flow>",
                     CAP_L1, "handoff-read", root, full=args.full)
    lines = _handoff_overview(states, groups, missing_active, args.full)
    return _emit(lines, CAP_L1, "handoff-read", root, full=args.full)


def _add_flags(parser: argparse.ArgumentParser, *, file_ok: bool = False) -> None:
    parser.add_argument("--all", action="store_true", help="全状态（默认 active）")
    parser.add_argument("--cross-repo", action="store_true", help="含跨仓条目")
    parser.add_argument("--full", action="store_true", help="解除字节帽")
    if file_ok:
        parser.add_argument("--file", action="store_true", help="L3：只回 path")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="crew-ops.py",
        description="公共操作工具：只读查询 + handoff 整份读写（L0–L3 分层）",
        epilog=(
            "wait 仅脚本/CI/后台/测试用；编排会话（helm/firstmate）禁止前台调用"
            "（派完即返回，worker 完成自动回执，由 guard 完成边沿/未读回执叫醒核收）。"
        ))
    parser.add_argument("--root", help="仓根（默认从 cwd 向上找 .planning）")
    groups = parser.add_subparsers(dest="group")

    agent = groups.add_parser("agent", help="工位列表/详情")
    agent_sub = agent.add_subparsers(dest="action", required=True)
    agent_list = agent_sub.add_parser("list")
    _add_flags(agent_list)
    agent_show = agent_sub.add_parser("show")
    agent_show.add_argument("target")
    _add_flags(agent_show)
    agent_show.add_argument("--json", action="store_true", help="全字段 JSON")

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
    receipt_pending.add_argument("--json", action="store_true", help="JSON 输出")
    receipt_pending.add_argument("--limit", type=int, help="显示前 N 条")
    receipt_pending.add_argument("--fields", help="字段过滤 a,b")
    receipt_show = receipt_sub.add_parser("show")
    receipt_show.add_argument("target")
    _add_flags(receipt_show, file_ok=True)
    receipt_show.add_argument("--json", action="store_true", help="全字段 JSON")
    receipt_show.add_argument("--fields", help="字段过滤 a,b")
    receipt_show.add_argument("--verify", action="store_true",
                              help="校验文件名/JSON/体积/必填字段")

    handoff = groups.add_parser("handoff", help="交接整份读写/运行态短命令")
    handoff_sub = handoff.add_subparsers(dest="action", required=True)
    handoff_read = handoff_sub.add_parser("read")
    handoff_read.add_argument("--flow")
    _add_flags(handoff_read, file_ok=True)
    handoff_write = handoff_sub.add_parser("write")
    handoff_write.add_argument("--flow", required=True)
    handoff_write.add_argument("--file", help="从文件读入（默认 stdin）")
    handoff_status = handoff_sub.add_parser(
        "status", help="运行态短摘要（活跃工位/待处置回执通知/快照新鲜度）")
    handoff_status.add_argument("--flow")
    handoff_status.add_argument("--json", action="store_true", help="JSON 输出")
    handoff_status.add_argument("--full", action="store_true", help="解除字节帽")
    _add_ext_parsers(groups)
    return parser


def _add_ext_parsers(groups) -> None:
    wait = groups.add_parser(
        "wait",
        help="阻塞等待状态变化（超时 rc=124）［仅脚本/CI/后台/测试；编排禁前台］",
        description=(
            "阻塞等待状态变化（超时 rc=124）。仅脚本/CI/后台/测试用；"
            "编排会话（helm/firstmate）禁止前台调用——派完即返回，worker 完成"
            "自动写回执，由 guard 完成边沿/未读回执叫醒核收。"
        ))
    wait.add_argument("--for", dest="for_", required=True,
                      choices=crew_ops_ext.WAIT_TARGETS)
    wait.add_argument("--target", help="agent 名或任务 ID")
    wait.add_argument("--timeout", type=float, default=crew_ops_ext.WAIT_DEFAULT_TIMEOUT)
    wait.add_argument("--interval", type=float, default=crew_ops_ext.WAIT_DEFAULT_INTERVAL)
    wait.add_argument("--json", action="store_true", help="JSON 输出")
    plan = groups.add_parser("plan", help="计划摘录/写入")
    plan_sub = plan.add_subparsers(dest="action", required=True)
    plan_show = plan_sub.add_parser("show")
    plan_show.add_argument("--flow", required=True)
    plan_show.add_argument("--query", help="关键词（不区分大小写）")
    plan_show.add_argument("--section", help="H2 标题（可带 ##）")
    plan_show.add_argument("--full", action="store_true", help="解除摘录帽")
    plan_next = plan_sub.add_parser(
        "next-step", help="写 `## Next Step`（追加/移除/整体设置，原子写）")
    plan_next.add_argument("--flow", required=True)
    next_grp = plan_next.add_mutually_exclusive_group(required=True)
    next_grp.add_argument("--append", metavar="ENTRY",
                          help="追加一条单行 Next Step 条目")
    next_grp.add_argument("--remove", metavar="MATCH",
                          help="移除/勾销匹配的一条（整条或唯一子串）")
    next_grp.add_argument("--set", metavar="ENTRY", action="append",
                          help="整体替换 Next Step（可重复传多次）")
    _add_plan_write_parsers(plan_sub)
    _add_ledger_parsers(groups)
    progress = groups.add_parser("progress", help="进度摘录")
    progress_sub = progress.add_subparsers(dest="action", required=True)
    progress_tail = progress_sub.add_parser("tail")
    progress_tail.add_argument("--flow", required=True)
    progress_tail.add_argument("--lines", type=int,
                               default=crew_ops_ext.PROGRESS_DEFAULT_LINES)
    progress_append = progress_sub.add_parser("append", help="追加进度条目（统一写入口）")
    progress_append.add_argument("--flow", required=True)
    progress_append.add_argument("--entry", required=True,
                                 help="单行进度文本（自动补 '- ' 前缀，禁止换行）")
    progress_append.add_argument("--section", default=crew_ops_ext.PROGRESS_APPEND_DEFAULT_SECTION,
                                 help="目标章节（默认：自动驾驶里程）")
    config = groups.add_parser("config", help="编排设置一键查询（如 parallel.enabled/max）")
    ext_config = config.add_subparsers(dest="action")
    config_show = ext_config.add_parser("show", help="查看当前编排设置")
    config_show.add_argument("--json", action="store_true", help="JSON 输出")
    config.add_argument("--json", action="store_true", help="JSON 输出")


def _add_plan_write_parsers(plan_sub) -> None:
    plan_phase = plan_sub.add_parser(
        "phase-status", help="更新 Phase 唯一 `**Status:**`（原子写）")
    plan_phase.add_argument("--flow", required=True)
    plan_phase.add_argument("--phase", required=True,
                            help="Phase 序号（如 1）或完整名称")
    plan_phase.add_argument("--status", required=True,
                            help="pending|in_progress|complete")
    plan_decision = plan_sub.add_parser(
        "decision", help="追加 `## Decisions Made` 行（Decision/Rationale）")
    plan_decision.add_argument("--flow", required=True)
    plan_decision.add_argument("--decision", required=True, help="决策单行文本")
    plan_decision.add_argument("--rationale", required=True, help="理由单行文本")
    plan_decision.add_argument("--delegated", action="store_true",
                               help="代决项：Decision 自动标注「代决（可覆盖）」")
    plan_error = plan_sub.add_parser(
        "error", help="记录 `## Errors Encountered` 行或空表写「无」")
    plan_error.add_argument("--flow", required=True)
    plan_error.add_argument("--error", help="Error 单行文本")
    plan_error.add_argument("--resolution", help="Resolution 单行文本")
    plan_error.add_argument("--none", action="store_true",
                            help="空表写「无」（收口用，不得留「待记录」）")
    plan_chain = plan_sub.add_parser(
        "chain-status", help="更新 `## 业务链` 节点状态（[x]/[ ]/⏸）")
    plan_chain.add_argument("--flow", required=True)
    plan_chain.add_argument("--node", required=True, help="业务链表格节点名")
    plan_chain.add_argument("--status", required=True,
                            help="[x]|[ ]|⏸（或 done/todo/captain）")
    plan_todo = plan_sub.add_parser(
        "todo", help="业务链 todo 项勾选/待 Captain 标记（`- [x]`/`- [ ]`/⏸）")
    plan_todo.add_argument("--flow", required=True)
    plan_todo.add_argument("--node", help="限定 `### <节点名> todo` 小节")
    plan_todo.add_argument("--item", required=True, help="todo 匹配文本（唯一）")
    plan_todo.add_argument("--state", required=True,
                           help="todo|done|captain（captain 标待 Captain）")
    plan_extend = plan_sub.add_parser(
        "extend", help="延期：更新 Phase `- 在途:` 预计结束 + Decisions 延期留痕 + 刷新看板")
    plan_extend.add_argument("--flow", required=True)
    plan_extend.add_argument("--phase", required=True,
                             help="Phase 序号（如 1）或完整名称")
    plan_extend.add_argument("--eta", required=True,
                             help="新预计结束 MM-DD 或 MM-DD HH:MM")
    plan_extend.add_argument("--reason", default="Captain 决策延期",
                             help="延期原因（单行，默认 Captain 决策延期）")


def _add_ledger_parsers(groups) -> None:
    backlog = groups.add_parser("backlog", help="portfolio Backlog 待验登记/勾销")
    backlog_sub = backlog.add_subparsers(dest="action", required=True)
    backlog_defer = backlog_sub.add_parser(
        "defer", help="登记 `[待验]` T 行（注明来源，原子写）")
    backlog_defer.add_argument("--flow", required=True)
    backlog_defer.add_argument("--target", required=True, help="待验目标（自动加 [待验]）")
    backlog_defer.add_argument("--source", required=True, help="来源（如 T300/回执）")
    backlog_defer.add_argument("--id", help="显式 T ID（缺省自动取下一个）")
    backlog_defer.add_argument("--priority", default="P2", help="P0–P3（默认 P2）")
    backlog_defer.add_argument("--depends", default="-", help="依赖列（默认 -）")
    backlog_accept = backlog_sub.add_parser(
        "accept", help="在对应 [待验] 行末写 `已验收（YYYY-MM-DD）`")
    backlog_accept.add_argument("--flow", required=True)
    backlog_accept.add_argument("--id", required=True, help="Backlog T ID")
    backlog_accept.add_argument("--date", help="验收日期 YYYY-MM-DD（默认今天）")
    feedback = groups.add_parser("feedback", help="feedback.md 状态/去向流转")
    feedback_sub = feedback.add_subparsers(dest="action", required=True)
    feedback_update = feedback_sub.add_parser(
        "update", help="更新复盘信箱行的状态与/或去向（原子写）")
    feedback_update.add_argument("--flow", required=True)
    feedback_update.add_argument("--id", required=True, help="FB-xxx")
    feedback_update.add_argument("--status", help="待复盘|已批实施中|已闭环|已转出|已归档")
    feedback_update.add_argument("--target", help="去向五值之一（见 references/receipts.md R5）")


def main(argv: list[str] | None = None) -> int:  # noqa: C901, PLR0912
    crew_ops_ext.bind_ops(sys.modules[__package__])
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    started = time.monotonic()
    args = build_parser().parse_args(argv)
    root = _resolve_root(args.root)
    rc = 0
    try:
        _cleanup_scratch(root)
        if not args.group:
            rc = _emit(_l0_map(), CAP_L0, "map", root)
        else:
            # P2-1：单条详情/整份读取不接受 --all/--cross-repo（无作用，拒绝误用）。
            if ((args.group, getattr(args, "action", None)) in {
                    ("agent", "show"), ("task", "show"),
                    ("receipt", "show"), ("handoff", "read")}
                    and (getattr(args, "all", False)
                         or getattr(args, "cross_repo", False))):
                raise OpsError(
                    f"{args.group} {args.action} 不接受 --all/--cross-repo；"
                    "列表查询才使用这两个参数")
            if args.group == "agent":
                rc = _cmd_agent(args.action, args, root)
            elif args.group == "task":
                rc = _cmd_task(args.action, args, root)
            elif args.group == "receipt":
                rc = _cmd_receipt(args.action, args, root)
            elif args.group == "handoff":
                rc = _cmd_handoff(args.action, args, root)
            elif args.group == "wait":
                rc = crew_ops_ext.cmd_wait(args, root)
            elif args.group == "plan":
                rc = crew_ops_ext.cmd_plan(args, root)
            elif args.group == "backlog":
                rc = crew_plan_write.cmd_backlog(args, root)
            elif args.group == "feedback":
                rc = crew_plan_write.cmd_feedback(args, root)
            elif args.group == "progress" and getattr(args, "action", None) == "append":
                rc = crew_ops_ext.cmd_progress_append(args, root)
            elif args.group == "config":
                rc = crew_ops_ext.cmd_config(args, root)
            else:
                rc = crew_ops_ext.cmd_progress_tail(args, root)
    except (OpsError, crew_paths.CrewPathsError) as exc:
        print(f"crew-ops: {exc}", file=sys.stderr)
        rc = 1
    finally:
        crew_config.debug_event(root, "crew ops", raw_argv, rc=rc,
                                started=started)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
