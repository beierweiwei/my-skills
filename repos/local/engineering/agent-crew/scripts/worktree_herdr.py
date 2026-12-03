"""worktree-watch 的 herdr 现场感知（T157 拆出，T158 归位）。

只负责读取 herdr 工作区/窗格/agent 状态并定位占用某棵树的 workspace；
不 import status/cleanup，避免循环依赖。
"""

from __future__ import annotations

import shutil
from pathlib import Path

import herdr_cli  # herdr 调用唯一封装


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return True


def herdr_state(warnings: list[str],
                assume_no_herdr: bool = False) -> tuple[list, list, list] | None:
    """读取 herdr 工作区/窗格/agent；读取失败返回 None（未知），由调用方保守跳过。

    herdr 未安装默认也返回 None（无法确认工作区占用）；仅在显式
    `--assume-no-herdr`（确认无 herdr 工作区）时按空状态继续。
    """
    if shutil.which("herdr") is None:
        if assume_no_herdr:
            warnings.append("herdr 未安装（--assume-no-herdr）：按无工作区占用处理")
            return [], [], []
        warnings.append("herdr 未安装：保守跳过所有删树动作"
                        "（确认无 herdr 工作区时显式 --assume-no-herdr）")
        return None
    try:
        return (
            herdr_cli.list_items("workspaces", ["workspace", "list"]),
            herdr_cli.panes(),
            herdr_cli.agents(),
        )
    except herdr_cli.HerdrError as exc:
        warnings.append(f"herdr 状态读取失败：{exc}（--apply 保守跳过候选）")
        return None


def workspace_for_path(path: Path, workspaces: list[dict],
                       panes: list[dict]) -> tuple[dict | None, str, dict | None]:
    """定位占用该 worktree 的工作区，返回 (workspace, match, source)。

    match ∈ bound / ambiguous / none：
    - bound：worktree.checkout_path 落在该树（工作区专属绑定，正常处置）；
    - ambiguous：仅 pane cwd 命中、无 checkout_path 专属绑定（共享工作区或
      未绑定），占用未知，调用方必须按 unknown 跳过，不得整区关闭
      （T159/FB-101）；source={"pane": <命中 pane>, "path": <命中的 cwd>}；
    - none：无命中。
    """
    for workspace in workspaces:
        tree = workspace.get("worktree")
        checkout = tree.get("checkout_path") if isinstance(tree, dict) else None
        if isinstance(checkout, str) and checkout and _is_within(Path(checkout), path):
            return workspace, "bound", None
    by_id = {str(item.get("workspace_id")): item for item in workspaces}
    for pane in panes:
        for key in ("cwd", "foreground_cwd"):
            raw = pane.get(key)
            if isinstance(raw, str) and raw and _is_within(Path(raw), path):
                workspace = by_id.get(str(pane.get("workspace_id") or ""))
                return workspace, "ambiguous", {"pane": pane, "path": raw}
    return None, "none", None


def close_workspace(ws_id: str) -> str | None:
    """关闭 herdr 工作区；成功返回 None，失败返回错误文本（由调用方保留树）。"""
    try:
        herdr_cli.run(["workspace", "close", str(ws_id)])
    except herdr_cli.HerdrError as exc:
        return str(exc)
    return None


def workspace_statuses(workspace: dict, agents: list[dict]) -> list[str]:
    """工作区内 agent 状态（含 workspace 聚合状态）；空表示无 agent。"""
    ws_id = str(workspace.get("workspace_id") or "")
    statuses = [
        str(agent.get("agent_status") or "").strip()
        for agent in agents
        if str(agent.get("workspace_id") or "") == ws_id
    ]
    aggregate = str(workspace.get("agent_status") or "").strip()
    if aggregate:
        statuses.append(aggregate)
    return [status for status in statuses if status]
