#!/usr/bin/env python3
"""crew-reaper 采集层：只读取得 herdr 快照、dispatch 注册表与 guard.handoff（T167）。

不写盘、不做判定；数据形状与拆分前一致，供对账层消费。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True  # 不在项目 scripts/ 留 __pycache__
sys.path.insert(0, str(Path(__file__).resolve().parent))

import herdr_cli  # noqa: E402  # herdr 解析唯一实现
import plan_doc  # noqa: E402  # plan 文档解析唯一实现
from crew_reaper_common import ReaperError, pa  # noqa: E402


def herdr_json(args: list[str]) -> dict:
    try:
        proc = subprocess.run(
            ["herdr", *args], text=True, capture_output=True, check=False, timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ReaperError(f"无法执行 herdr {' '.join(args)}：{exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip() or f"退出码 {proc.returncode}"
        raise ReaperError(f"herdr {' '.join(args)} 失败：{detail}")
    try:
        payload = json.loads(proc.stdout)
    except ValueError as exc:
        raise ReaperError(f"herdr {' '.join(args)} JSON 解析失败：{exc}") from exc
    if not isinstance(payload, dict):
        raise ReaperError(f"herdr {' '.join(args)} 返回非对象 JSON")
    return payload


def _result_entries(payload: dict, key: str) -> list[dict]:
    items = herdr_cli.entries(payload, key)
    if not items:
        raise ReaperError(f"herdr 返回缺少 result.{key}（{key} 应为数组）")
    return items


def load_live_snapshot() -> dict:
    tabs = _result_entries(herdr_json(["tab", "list"]), "tabs")
    panes = _result_entries(herdr_json(["pane", "list"]), "panes")
    agents = _result_entries(herdr_json(["agent", "list"]), "agents")
    try:
        return pa.normalize_snapshot({"tabs": tabs, "panes": panes, "agents": agents})
    except pa.AuditError as exc:
        raise ReaperError(f"herdr 数据格式非法：{exc}") from exc


def load_snapshot(path: str) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise ReaperError(f"无法读取 snapshot 文件 {path}：{exc}") from exc
    except ValueError as exc:
        raise ReaperError(f"snapshot JSON 解析失败 {path}：{exc}") from exc
    try:
        return pa.normalize_snapshot(data)
    except pa.AuditError as exc:
        raise ReaperError(f"snapshot 格式非法：{exc}") from exc


def read_handoff(crew_dir: Path) -> dict[str, str]:
    return plan_doc.parse_handoff(crew_dir / "guard.handoff")


def load_registry(crew_dir: Path) -> dict:
    path = crew_dir / "dispatch-agents.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ReaperError(f"dispatch 注册表读取/解析失败 {path}：{exc}") from exc
    if not isinstance(data, dict):
        raise ReaperError(f"dispatch 注册表格式非法（应为对象）：{path}")
    return {
        str(name): info for name, info in data.items() if isinstance(info, dict)
    }
