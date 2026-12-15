"""占用声明的释放原语（T122；从 crew-ticket.py 迁入的唯一实现）。

供 dispatch close/pane 关闭工位时释放 owner 占用；行为、锁与文件格式不变。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from . import util as crew_util


class Failure(Exception):
    """占用文件损坏等无法继续的失败。"""


def write_json_atomic(path: Path, data) -> None:
    crew_util.atomic_write_json(path, data)


def _json_container(data: dict) -> dict:
    return data["files"] if isinstance(data.get("files"), dict) else data


def load_occupancy_at(path: Path) -> tuple[dict, dict]:
    if not path.exists():
        empty: dict = {}
        return empty, empty
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise Failure(f"occupancy.json unreadable: {exc}") from exc
    if not isinstance(data, dict):
        raise Failure("occupancy.json is not an object")
    return data, _json_container(data)


def load_heartbeat_at(path: Path) -> tuple[dict, dict]:
    """心跳是辅助数据：缺失/损坏按「无心跳」处理（不阻断 claim/回收）。"""
    if not path.exists():
        empty: dict = {}
        return empty, empty
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[警告] occupancy-heartbeat.json 不可读，按无心跳处理：{exc}",
              file=sys.stderr)
        empty: dict = {}
        return empty, empty
    if not isinstance(data, dict):
        print("[警告] occupancy-heartbeat.json 非对象，按无心跳处理",
              file=sys.stderr)
        empty = {}
        return empty, empty
    return data, _json_container(data)


def release_owner(crew_dir: Path, owner: str) -> list[str]:
    """释放 owner 的全部占用（T122：工位 close/reaper/pane-audit 自动回收）。

    与 `release --all` 同一语义；供 dispatch/pane-audit 经 importlib 复用。
    返回被释放的占用键；无占用为空列表（幂等，不创建 heartbeat 文件）。
    """
    owner = (owner or "").strip()
    if not owner:
        return []
    crew_dir = Path(crew_dir)
    occupancy_path = crew_dir / "occupancy.json"
    heartbeat_path = crew_dir / "occupancy-heartbeat.json"
    if not occupancy_path.is_file():
        return []
    crew_dir.mkdir(parents=True, exist_ok=True)
    with crew_util.file_lock(crew_dir / "occupancy.lock"):
        raw, occupancy = load_occupancy_at(occupancy_path)
        removed = sorted(key for key, holder in occupancy.items() if holder == owner)
        if not removed:
            return []
        hb_raw, heartbeat = load_heartbeat_at(heartbeat_path)
        for key in removed:
            del occupancy[key]
            heartbeat.pop(key, None)
        write_json_atomic(occupancy_path, raw)
        write_json_atomic(heartbeat_path, hb_raw)
    return removed
