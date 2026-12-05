#!/usr/bin/env python3
"""投递去重辅助（T176 A2）：done 任务判定与排队项即时转换。

只读 inbox 回执派生「task → 最新 done 回执 ts」；dispatch 的 flush 仅在
「同 task 且 done ts >= 排队项 ts」时丢弃排队项（旧 done 不得吞掉后续新派单，
缺 ts 保守投递）。不写回执、不改任务状态。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path


def parse_ts(value: object) -> float | None:
    """ISO 时间（容忍 Z 结尾与无时区）→ epoch 秒；无法解析返回 None。"""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.timestamp()


def done_tasks(crew_dir: Path) -> dict[str, float]:
    """inbox 中 status=done 的 task → 最新 done 回执 ts（epoch 秒）。

    缺失 ts 的旧回执不纳入（无法与排队项比较，保守投递）；坏文件跳过。
    """
    inbox = Path(crew_dir) / "inbox"
    tasks: dict[str, float] = {}
    if not inbox.is_dir():
        return tasks
    for path in sorted(inbox.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("status") != "done":
            continue
        task = str(data.get("task") or "").strip()
        stamp = parse_ts(data.get("ts"))
        if not task or stamp is None:
            continue
        if stamp > tasks.get(task, float("-inf")):
            tasks[task] = stamp
    return tasks


def queue_item_is_done(item: object, done: dict[str, float]) -> bool:
    """排队项是否已被更晚（或同时）的 done 回执覆盖；缺 task/ts 保守返回 False。"""
    if not isinstance(item, dict):
        return False
    task = str(item.get("task") or "").strip()
    if not task or task not in done:
        return False
    item_ts = parse_ts(item.get("ts"))
    if item_ts is None:
        return False
    return done[task] >= item_ts
