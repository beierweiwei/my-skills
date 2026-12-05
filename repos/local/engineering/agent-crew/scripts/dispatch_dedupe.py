#!/usr/bin/env python3
"""投递去重辅助（T176 A2）：done 任务判定与排队项即时转换。

只读 inbox 回执派生出「已有 done 回执的 task」集合；dispatch 的 flush 在投递
排队项前据此丢弃同 task 的待投消息（不再重复叫醒）。不写回执、不改任务状态。
"""

from __future__ import annotations

import json
from pathlib import Path


def done_tasks(crew_dir: Path) -> set[str]:
    """inbox 中 status=done 的 task 集合；缺失/坏文件跳过（fail-safe）。"""
    inbox = Path(crew_dir) / "inbox"
    tasks: set[str] = set()
    if not inbox.is_dir():
        return tasks
    for path in sorted(inbox.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("status") == "done":
            task = str(data.get("task") or "").strip()
            if task:
                tasks.add(task)
    return tasks


def queue_item_is_done(item: object, done: set[str]) -> bool:
    """排队项 task 是否已有 done 回执（task 为空视为未命中）。"""
    if not isinstance(item, dict):
        return False
    task = str(item.get("task") or "").strip()
    return bool(task and task in done)
