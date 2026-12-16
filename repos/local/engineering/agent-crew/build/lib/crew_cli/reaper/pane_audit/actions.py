"""pane-audit 执行层：关闭动作、占用释放与 dispatch 归因。"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import traceback
from collections.abc import Callable
from datetime import UTC, datetime, timezone  # noqa: F401
from pathlib import Path

from ...core import occupancy
from ...dispatch import cli as dispatch_cli
from .common import (
    KIND_TEXT,
    AuditError,
    Finding,
    herdr_run,
)


def close_pane(pane_id: str) -> bool:
    return herdr_run(["pane", "close", pane_id]).returncode == 0


def close_tab(tab_id: str) -> bool:
    return herdr_run(["tab", "close", tab_id]).returncode == 0


def closed_owners(snapshot: dict, registry: dict,
                  closed_panes: list[str], closed_tabs: list[str]) -> list[str]:
    """关闭目标内的工位名（snapshot agent + dispatch registry 双源）。"""
    pane_ids = {str(item) for item in closed_panes}
    tab_ids = {str(item) for item in closed_tabs}
    for pane in snapshot.get("panes") or []:
        if str(pane.get("tab_id") or "") in tab_ids and pane.get("pane_id"):
            pane_ids.add(str(pane["pane_id"]))
    names = set()
    for agent in snapshot.get("agents") or []:
        if (agent.get("name")
                and str(agent.get("pane_id") or "") in pane_ids):
            names.add(str(agent["name"]))
    for name, entry in registry.items():
        if (isinstance(entry, dict)
                and str(entry.get("pane") or "") in pane_ids):
            names.add(str(name))
    return sorted(names)


def _append_agent_log(crew_dir: Path | None, row: dict) -> None:
    """T122：直接关闭路径的占用释放留痕；写失败只告警，不阻断巡检。"""
    if crew_dir is None:
        return
    try:
        path = Path(crew_dir) / "agent-log.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError as exc:
        print(f"[警告] agent-log 写入失败：{exc}", file=sys.stderr, flush=True)


def release_after_apply(crew_dir: Path | None, snapshot: dict, registry: dict,
                        closed_panes: list[str], closed_tabs: list[str]) -> None:
    """T122：直接关闭的 pane/tab 也按 owner 释放占用（dispatch 路径幂等重放）。

    T122 残余：直接关闭路径补 `released` agent-log（与 dispatch close 的
    `released` 字段同口径），便于事后核对占用是谁、何时释放。
    """
    released = release_station_owners(
        crew_dir, closed_owners(snapshot, registry, closed_panes, closed_tabs))
    for owner, keys in released.items():
        _append_agent_log(crew_dir, {
            "ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "action": "released",
            "agent": owner,
            "caller": "pane-audit",
            "released": {owner: keys},
            "result": "ok",
        })
        print(f"已释放占用：{owner} 的 {len(keys)} 个文件", flush=True)


def release_station_owners(crew_dir: Path | None,
                           owners: list[str]) -> dict[str, list[str]]:
    """T122：pane-audit 直接关闭 pane/tab 后按 owner 释放占用（幂等、失败告警）。"""
    names = sorted({str(owner).strip() for owner in owners if str(owner).strip()})
    if crew_dir is None or not names:
        return {}
    released: dict[str, list[str]] = {}
    for name in names:
        try:
            keys = occupancy.release_owner(Path(crew_dir), name)
        except Exception as exc:  # noqa: BLE001 - 单 owner 失败不中断其余
            print(f"[警告] 释放 {name} 的占用失败：{exc}", file=sys.stderr, flush=True)
            continue
        if keys:
            released[name] = keys
    return released


def make_dispatch_runner(root: str | Path,
                         caller: str = "") -> Callable[[str, str], bool]:
    """总舵/旧 helm 回收统一走 `crew dispatch pane|tab close`（禁止直写 herdr 生命周期）。

    caller：close 归因（FB-061）；缺省 pane-audit，guard 等调用方经
    `--caller` 传入自身名（工单 08 B-1：归因链穿透到最终 dispatch 记录）。"""
    caller = caller.strip() or "pane-audit"

    def runner(kind: str, target: str) -> bool:
        args = (["pane", "close", "--pane", target] if kind == "pane"
                else ["tab", "close", "--tab", target])
        args += ["--caller", caller]  # FB-061：close 归因（可由调用方覆盖）
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = int(dispatch_cli.main(["--root", str(root), *args]))
        except SystemExit as exc:
            code = exc.code
            rc = code if isinstance(code, int) else (0 if code is None else 1)
        except Exception:  # noqa: BLE001 - 等价子进程非零退出
            err.write(traceback.format_exc())
            print(f"[失败] dispatch {kind} close {target}：{err.getvalue().strip()}",
                  file=sys.stderr, flush=True)
            return False
        if rc != 0:
            detail = (err.getvalue() or out.getvalue()).strip()
            print(f"[失败] dispatch {kind} close {target}："
                  f"{detail or f'退出码 {rc}'}",
                  file=sys.stderr, flush=True)
            return False
        return True

    return runner


def apply_findings(
    findings: list[Finding],
    probe: Callable[[str], bool | None] | None = None,
    dispatch_runner: Callable[[str, str], bool] | None = None,
) -> tuple[list[str], list[str], list[Finding]]:
    """执行关闭动作；pane 关闭前用 probe 复检一次（S-2：缩小判定与关闭竞态）。

    复检结果不是明确的 True（空闲交互 shell）时不关闭，回到「仅报告」。
    `dispatch-pane` / `dispatch-tab`（总舵/旧 helm 回收）统一经 dispatch_runner；
    未注入时按失败记录（不静默回落裸 herdr）。
    """
    closed_panes: list[str] = []
    closed_tabs: list[str] = []
    failed: list[Finding] = []
    for finding in findings:
        if finding.action not in ("pane", "tab", "dispatch-pane", "dispatch-tab"):
            continue
        via_dispatch = finding.action.startswith("dispatch-")
        kind = finding.action.rsplit("-", 1)[-1] if via_dispatch else finding.action
        if kind == "pane" and not via_dispatch and probe is not None:
            try:
                confirmed = probe(finding.target)
            except Exception:  # noqa: BLE001 - 探针异常按无法确认（不关闭）
                confirmed = None
            if confirmed is not True:
                print(f"[跳过] pane {finding.target} 复检未确认空闲"
                      f"（{confirmed!r}），改为仅报告", flush=True)
                continue
        try:
            if via_dispatch:
                if dispatch_runner is None:
                    print(f"[失败] 回收 {finding.action} {finding.target}："
                          "未配置 dispatch runner", file=sys.stderr, flush=True)
                    failed.append(finding)
                    continue
                ok = bool(dispatch_runner(kind, finding.target))
            else:
                ok = (close_pane if kind == "pane" else close_tab)(finding.target)
        except AuditError as exc:
            print(f"[失败] 关闭 {kind} {finding.target}：{exc}",
                  file=sys.stderr, flush=True)
            failed.append(finding)
            continue
        if ok:
            (closed_panes if kind == "pane" else closed_tabs).append(finding.target)
            print(f"已关闭 {kind} {finding.target}（{KIND_TEXT[finding.kind]}："
                  f"{finding.label}）", flush=True)
        else:
            print(f"[失败] 关闭 {kind} {finding.target}：返回非零",
                  file=sys.stderr, flush=True)
            failed.append(finding)
    return closed_panes, closed_tabs, failed
