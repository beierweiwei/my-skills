#!/usr/bin/env python3
"""Herdr CLI 统一封装（唯一实现）：调用、剥 result.* 包装、常用读取动作。

只依赖 stdlib；各脚本的调用点改为本模块后，Herdr 输出格式变化只改这一处。
- `run(args)`：执行 `herdr ...` 返回 stdout；失败抛 HerdrError。
- `list_items(key, args)`：解析 `{"result": {key: [...]}}` 或顶层 `{key: [...]}`，
  两种包装均兼容（A3）。
- `agents()/panes()/tabs()/prompt()/notify()/pane_read()`：常用动作薄封装。
"""

from __future__ import annotations

import json
import os
import subprocess

HERDR_TIMEOUT = 15


class HerdrError(RuntimeError):
    """herdr 调用失败（不可用/非零退出/输出非 JSON）。"""


def run(args: list[str], *, timeout: float = HERDR_TIMEOUT,
        env: dict | None = None) -> str:
    """执行 herdr 子命令；非零退出/OSError 抛 HerdrError。"""
    try:
        proc = subprocess.run(
            ["herdr", *args], text=True, capture_output=True, check=False,
            timeout=timeout,
            env={**os.environ, "HERDR_ENV": "1", **(env or {})},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise HerdrError(f"herdr {' '.join(args)} 调用失败：{exc}") from exc
    if proc.returncode != 0:
        stderr = proc.stderr if isinstance(proc.stderr, str) else ""
        stdout = proc.stdout if isinstance(proc.stdout, str) else ""
        detail = (stderr or stdout).strip().splitlines()
        raise HerdrError(
            f"herdr {' '.join(args)} 退出码 {proc.returncode}"
            + (f"：{detail[0]}" if detail else ""))
    return proc.stdout


def _payload(output: str) -> object:
    try:
        return json.loads(output)
    except ValueError as exc:
        raise HerdrError(f"herdr 输出非 JSON：{exc}") from exc


def entries(payload: object, key: str) -> list[dict]:
    """从已解析 payload 取 `result.<key>` / 顶层 `<key>` / 裸列表（A3）。"""
    data = payload
    if isinstance(data, dict) and isinstance(data.get("result"), dict):
        items = data["result"].get(key)
    elif isinstance(data, dict):
        items = data.get(key)
    else:
        items = data if isinstance(data, list) else None
    return [item for item in items or [] if isinstance(item, dict)]


def parse_list(output: str, key: str) -> list[dict]:
    return entries(_payload(output), key)


def list_items(key: str, args: list[str], *, timeout: float = HERDR_TIMEOUT) -> list[dict]:
    return parse_list(run(args, timeout=timeout), key)


def agents() -> list[dict]:
    return list_items("agents", ["agent", "list"])


def panes() -> list[dict]:
    return list_items("panes", ["pane", "list"])


def tabs(workspace: str | None = None) -> list[dict]:
    args = ["tab", "list"] + (["--workspace", workspace] if workspace else [])
    return list_items("tabs", args)


def prompt(name: str, message: str, *, timeout: float = HERDR_TIMEOUT) -> None:
    run(["agent", "prompt", name, message], timeout=timeout)


def notify(title: str, body: str, *, timeout: float = HERDR_TIMEOUT) -> None:
    run(["notification", "show", title, "--body", body], timeout=timeout)


def pane_read(pane: str, lines: int = 80, *, timeout: float = HERDR_TIMEOUT) -> str:
    return run(["pane", "read", pane, "--lines", str(lines)], timeout=timeout)


def pane_read_visible(pane: str, lines: int = 40,
                      *, timeout: float = HERDR_TIMEOUT) -> str:
    """可见屏读取（prompt box 交叉校验；不含滚动历史）。"""
    return run(["pane", "read", pane, "--source", "visible",
                "--lines", str(lines)], timeout=timeout)


def pane_read_detection(pane: str, lines: int = 80,
                        *, timeout: float = HERDR_TIMEOUT) -> str:
    """T114：检测管线快照读取（ctx 多源回退第三档，走 herdr 检测源）。"""
    return run(["pane", "read", pane, "--source", "detection",
                "--lines", str(lines)], timeout=timeout)


def agent_explain(target: str, *, timeout: float = HERDR_TIMEOUT) -> dict:
    """`herdr agent explain <target> --json` → dict（结构化检测状态）。"""
    data = _payload(run(["agent", "explain", target, "--json"], timeout=timeout))
    if not isinstance(data, dict):
        raise HerdrError("herdr agent explain 输出不是 JSON 对象")
    return data


def pane_process_info(pane: str, *, timeout: float = HERDR_TIMEOUT) -> dict:
    """`herdr pane process-info` → process_info dict（T130 在跑判定）。

    输出结构随 herdr 版本变化，只保证返回 `result.process_info` 对象；
    调用方按 `foreground_processes` 判空/在跑，缺字段按解析失败处理。
    """
    payload = _payload(run(["pane", "process-info", "--pane", pane],
                           timeout=timeout))
    data = payload if isinstance(payload, dict) else {}
    if isinstance(data.get("result"), dict):
        data = data["result"]
    info = data.get("process_info") if isinstance(data, dict) else None
    if not isinstance(info, dict):
        raise HerdrError("herdr pane process-info 输出缺少 process_info")
    return info
