"""crew-reaper 采集层：只读取得 herdr 快照、dispatch 注册表与 guard.handoff。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from ..core import herdr_cli
from ..docmodel import plan_doc
from .common import ReaperError, pa


def herdr_json(args: list[str]) -> dict:
    try:
        proc = subprocess.run(  # noqa: S603
            ["herdr", *args], text=True, capture_output=True, check=False, timeout=15,  # noqa: S607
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
