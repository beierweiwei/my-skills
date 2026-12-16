"""list 入口：角色发现与 stale 记录视图。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .base import (
    CORE_ROLES,
    DESCRIPTOR_RE,
    ROLE_DIR_REL,
    DispatchError,
    print_json,
    split_frontmatter,
)
from .herdr import herdr_agents, run_herdr
from .prompt_queue import prompt_queue_rows
from .state import load_registry
from .status import _render_prompt_queue_lines


def discover_roles(root: Path) -> list[dict]:
    """T249：扫描 `.crew/agents/*.md` 单份角色源。"""
    entries: list[dict] = []
    directory = root / ROLE_DIR_REL
    paths = sorted(directory.glob("*.md")) if directory.is_dir() else []
    for path in paths:
        text = path.read_text(encoding="utf-8")
        _, body = split_frontmatter(text)
        matches = DESCRIPTOR_RE.findall(body)
        stem = path.stem
        entry = {
            "path": path.relative_to(root).as_posix(),
            "runtime": None,
            "core": stem in CORE_ROLES,
            "id": stem,
            "extends": None,
            "enabled": True,
            "errors": [],
        }
        if len(matches) != 1:
            entry["errors"].append(f"描述符数量={len(matches)}（必须恰好一个）")
            entries.append(entry)
            continue
        try:
            descriptor = json.loads(matches[0])
        except ValueError as exc:
            entry["errors"].append(f"描述符 JSON 非法：{exc}")
            entries.append(entry)
            continue
        if isinstance(descriptor, dict):
            entry["id"] = descriptor.get("id")
            entry["extends"] = descriptor.get("extends")
        entries.append(entry)
    return entries



def herdr_pane_ids() -> set[str]:
    """当前 herdr pane id 集合（pane list 权威）；不可用/非 JSON 抛 DispatchError rc=3。"""
    output = run_herdr(["herdr", "pane", "list"])
    try:
        data = json.loads(output)
    except ValueError as exc:
        raise DispatchError(f"herdr pane list 输出非 JSON：{exc}", 3) from exc
    result = data.get("result") if isinstance(data, dict) else None
    panes = result.get("panes") if isinstance(result, dict) else None
    if not isinstance(panes, list):
        return set()
    return {str(pane.get("pane_id")) for pane in panes
            if isinstance(pane, dict) and pane.get("pane_id")}



def stale_registry_records(root: Path) -> list[dict]:
    """只读标死记录：agent 不在 herdr agent list 且记录 pane 不在 pane list。

    不删除任何记录；供人工确认后重新 start 或手工清理。
    """
    registry = load_registry(root)
    try:
        agents = herdr_agents()
        pane_ids = herdr_pane_ids()
    except DispatchError:
        raise
    names = {str(agent.get("name") or "") for agent in agents if isinstance(agent, dict)}
    stale: list[dict] = []
    for name, info in sorted(registry.items()):
        if not isinstance(info, dict):
            continue
        pane = str(info.get("pane") or "")
        if name in names:
            continue
        if pane and pane in pane_ids:
            continue
        stale.append({
            "agent": name,
            "role": info.get("role"),
            "runtime": info.get("runtime"),
            "runtimeSource": info.get("runtimeSource"),
            "pane": pane or "—",
            "startedAt": info.get("startedAt") or "—",
            "reason": "agent 不在 herdr agent list 且 pane 不存在",
        })
    return stale



def cmd_list(args: argparse.Namespace, root: Path) -> int:  # noqa: C901
    if getattr(args, "queues", False):
        rows = prompt_queue_rows(root)
        if args.json:
            print_json({"count": len(rows), "promptQueues": rows})
            return 0
        if not rows:
            print("prompt-queue 无排队消息。")
            return 0
        for line in _render_prompt_queue_lines(rows):
            print(line)
        return 0
    if args.stale:
        try:
            stale = stale_registry_records(root)
        except DispatchError as exc:
            raise DispatchError(f"无法判定 registry 死记录：{exc}", exc.code) from exc
        if args.json:
            print_json({"count": len(stale), "stale": stale})
            return 0
        if not stale:
            print("registry 无死记录（agent 与 pane 均不可达的组合）。")
            return 0
        print(f"registry 死记录 {len(stale)} 条（只读标记，不删除）：")
        for row in stale:
            print(f"- {row['agent']}  role={row['role'] or '?'}  "
                  f"runtime={row['runtime'] or '?'}  pane={row['pane']}  "
                  f"startedAt={row['startedAt']}")
        print("处置：人工确认后重新 dispatch start 或手工删除对应记录；本命令不改 registry。")
        return 0
    entries = discover_roles(root)
    if args.json:
        print_json({"roles": entries})
    else:
        for entry in entries:
            problems = f"  [{'; '.join(entry['errors'])}]" if entry["errors"] else ""
            # T252：`.crew/agents` 单份角色源与 runtime 无关，文本列显示 `-`；
            # `--json` 仍保留 runtime: null 结构不变。
            runtime = entry["runtime"] or "-"
            print(f"{runtime:8} {str(entry['id'] or '?'):24} "
                  f"{entry['path']}{problems}")
    return 0
