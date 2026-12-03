#!/usr/bin/env python3
"""crew-reaper 执行层：只经 dispatch.py 关闭 pane/tab（T167 拆分）。

单条 dispatch 失败只记录并继续其余安全项；禁止裸 herdr 生命周期。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True  # 不在项目 scripts/ 留 __pycache__
sys.path.insert(0, str(Path(__file__).resolve().parent))

from crew_reaper_reconcile import Report  # noqa: E402

DISPATCH_PATH = Path(__file__).resolve().with_name("dispatch.py")


def run_dispatch(root: Path, argv: list[str]) -> tuple[int, str, str]:
    cmd = [sys.executable, str(DISPATCH_PATH), "--root", str(root), *argv]
    try:
        proc = subprocess.run(cmd, text=True, capture_output=True, check=False)
    except OSError as exc:
        return 1, "", f"无法执行 dispatch.py：{exc}"
    return proc.returncode, proc.stdout, proc.stderr


def _safe_dispatch(dispatch, argv: list[str]) -> tuple[int, str, str]:
    try:
        return dispatch(argv)
    except Exception as exc:  # noqa: BLE001 - 单条失败不中断其余安全项
        return 1, "", f"{type(exc).__name__}: {exc}"


def execute_actions(report: Report, dispatch) -> None:
    failed_tabs: set[str] = set()
    for action in report.actions:
        if action.action == "pane close":
            code, output, error = _safe_dispatch(
                dispatch, ["pane", "close", "--pane", action.target,
                "--caller", "crew-reaper"],
            )
            if code == 0:
                action.status = "closed"
            else:
                action.status = "failed"
                detail = (error or output).strip() or f"退出码 {code}"
                action.reason += f"；dispatch 失败：{detail}"
                if action.tab:
                    failed_tabs.add(action.tab)
            continue
        if action.target in failed_tabs:
            action.status = "skipped"
            action.reason += "；同 tab pane 关闭失败，跳过 tab 关闭"
            continue
        code, output, error = _safe_dispatch(
            dispatch, ["tab", "close", "--tab", action.target,
                "--caller", "crew-reaper"],
        )
        if code == 0:
            action.status = "closed"
        else:
            action.status = "failed"
            detail = (error or output).strip() or f"退出码 {code}"
            action.reason += f"；dispatch 失败：{detail}"
