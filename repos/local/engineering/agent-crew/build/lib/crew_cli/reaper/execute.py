"""crew-reaper 执行层：只经 dispatch 包关闭 pane/tab。"""

from __future__ import annotations

import contextlib
import io
import traceback
from pathlib import Path

from ..dispatch import cli as dispatch_cli
from .reconcile import Report


def run_dispatch(root: Path, argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = int(dispatch_cli.main(["--root", str(root), *argv]))
    except SystemExit as exc:
        code = exc.code
        rc = code if isinstance(code, int) else (0 if code is None else 1)
    except Exception:  # noqa: BLE001 - 与子进程非零退出等价
        err.write(traceback.format_exc())
        rc = 1
    return rc, out.getvalue(), err.getvalue()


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
