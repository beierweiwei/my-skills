#!/usr/bin/env python3
"""叫醒聚合缓冲（T176 A1）：普通叫醒按窗口聚合成一条 digest。

- 事件按 key 去重（同 key 保留首次文本），窗口从首事件起算；
- 窗口未满 → 返回 None（本轮不叫）；满 → 返回合并正文并清空缓冲；
- 合并正文首行带本次叫醒时间（本地时区），事件行不带时间；
- urgent 叫醒（blocked/审批）调用 clear()，避免后续重复提及；
- 状态文件损坏按空缓冲处理（fail-safe，不阻断 guard）。

只做缓冲读写；叫醒通道与安全矩阵仍由 crew-guard 的 `_wake` 承担。
"""

from __future__ import annotations

import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.dont_write_bytecode = True  # 不在项目 scripts/ 留 __pycache__

DIGEST_FILE = "guard.wake_digest.json"


def _path(crew_dir: Path) -> Path:
    return Path(crew_dir) / DIGEST_FILE


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def _parse(ts: object) -> float | None:
    if not isinstance(ts, str) or not ts.strip():
        return None
    try:
        return datetime.strptime(
            ts.strip(), "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=UTC).timestamp()
    except ValueError:
        return None


def load(crew_dir: Path) -> dict:
    """读取缓冲；缺失/损坏/格式非法一律返回空缓冲（fail-safe）。"""
    try:
        data = json.loads(_path(crew_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    events = data.get("events")
    if not isinstance(events, list):
        events = []
    clean = [
        {"key": str(item.get("key")), "text": str(item.get("text"))}
        for item in events
        if isinstance(item, dict) and item.get("key") and item.get("text")
    ]
    started = data.get("startedAt")
    return {"startedAt": started if isinstance(started, str) else "",
            "events": clean}


def save(crew_dir: Path, state: dict) -> None:
    path = _path(crew_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)


def clear(crew_dir: Path, reason: str = "") -> int:
    """清空缓冲（urgent 叫醒前调用），返回被清事件数。"""
    count = len(load(crew_dir).get("events") or [])
    try:
        _path(crew_dir).unlink()
    except FileNotFoundError:
        pass
    return count


def _format(merged: dict[str, str], window_seconds: int, now: float) -> str:
    minutes = max(1, int(window_seconds // 60))
    stamp = datetime.fromtimestamp(now).strftime("%m-%d %H:%M")
    lines = [f"guard 叫醒：{stamp} · {minutes} 分钟聚合 {len(merged)} 条事件"]
    lines.extend(f"- {text}" for text in merged.values())
    return "\n".join(lines)


def hold(crew_dir: Path, events: list[tuple[str, str]], now: float,
         window_seconds: int) -> str | None:
    """加入事件；窗口未满返回 None，满则返回聚合正文并清空。

    events: [(key, text)]，同 key 去重（保留首次文本）。
    """
    state = load(crew_dir)
    merged: dict[str, str] = {
        item["key"]: item["text"] for item in state.get("events") or []}
    for key, text in events:
        if key and text and key not in merged:
            merged[key] = text
    if not merged:
        return None
    started = _parse(state.get("startedAt"))
    if started is None:
        started = now
    if now - started < max(0, window_seconds):
        save(crew_dir, {
            "startedAt": _iso(started),
            "events": [{"key": key, "text": text}
                       for key, text in merged.items()],
        })
        return None
    digest = _format(merged, window_seconds, now)
    try:
        _path(crew_dir).unlink()
    except FileNotFoundError:
        pass
    return digest

def due(crew_dir: Path, now: float, window_seconds: int) -> bool:
    """T332：缓冲非空且窗口已满（只读探测；flush 仍由 hold([], ...) 执行）。"""
    state = load(crew_dir)
    if not state.get("events"):
        return False
    started = _parse(state.get("startedAt"))
    return started is not None and now - started >= max(0, window_seconds)


def merge(messages: list[str]) -> str:
    """T242：同轮多条 wake 合并为一条摘要（去重、不丢关键项）。

    单条原样返回；多条生成统一首行 + 每条依次缩进保留全部行。
    """
    unique: list[str] = []
    for message in messages:
        text = str(message or "").strip()
        if text and text not in unique:
            unique.append(text)
    if not unique:
        return ""
    if len(unique) == 1:
        return unique[0]
    lines = [f"guard 叫醒（本轮合并 {len(unique)} 条）："]
    for text in unique:
        for index, line in enumerate(text.splitlines()):
            lines.append(f"- {line}" if index == 0 else f"  {line}")
    return "\n".join(lines)


def merge_events(events: list[tuple[str, str]]) -> tuple[list[tuple[str, str]], bool]:
    """同轮事件去重（同 key 保留首次；空文本丢弃）→ (合并列表, 是否发生合并)。"""
    merged: dict[str, str] = {}
    for key, text in events:
        key_text = str(key or "").strip()
        body = str(text or "").strip()
        if key_text and body and key_text not in merged:
            merged[key_text] = body
    return list(merged.items()), len(merged) > 1
