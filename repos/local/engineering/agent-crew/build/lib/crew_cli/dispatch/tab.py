"""tab 创建/关闭与 near-anchor 辅助（herdr socket）。"""

from __future__ import annotations

import argparse
import json
import os
import socket as socket_module
import sys
from pathlib import Path

from ..core import herdr_cli
from .base import (
    HERDR_LOCKED_TIMEOUT,
    HERDR_SOCKET_DEFAULT,
    DispatchError,
    append_log,
    print_json,
    resolve_caller,
    utc_now,
)
from .herdr import (
    extract_pane_id,
    extract_tab_id,
    herdr_agents,
    herdr_agents_locked,
    lookup_tab_id,
    registry_lock,
    run_herdr,
)
from .state import load_registry
from .worktree import release_occupancy_owners


def socket_call(method: str, params: dict, timeout: float = 5.0) -> dict:
    """herdr unix socket NDJSON 单次调用（报告 .scratch/herdr-tab-probe/报告.md §3.2）。

    请求 `{"id","method","params"}` + 换行；响应同帧；error 字段抛 DispatchError
    （rc=3）。端点：env HERDR_SOCKET_PATH > ~/.config/herdr/herdr.sock。
    """
    sock_path = os.environ.get("HERDR_SOCKET_PATH") or str(HERDR_SOCKET_DEFAULT)
    sock = socket_module.socket(socket_module.AF_UNIX, socket_module.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(sock_path)
        request = {"id": f"dispatch:{method}", "method": method, "params": params}
        sock.sendall((json.dumps(request) + "\n").encode("utf-8"))
        buf = b""
        while b"\n" not in buf:
            chunk = sock.recv(65536)
            if not chunk:
                break
            buf += chunk
    except (TimeoutError, OSError) as exc:
        raise DispatchError(f"herdr socket 调用失败（{method}）：{exc}", 3) from exc
    finally:
        sock.close()
    if not buf:
        raise DispatchError(f"herdr socket 无响应：{method}", 3)
    try:
        resp = json.loads(buf.split(b"\n", 1)[0])
    except ValueError as exc:
        raise DispatchError(f"herdr socket 响应非 JSON：{method}: {exc}", 3) from exc
    if isinstance(resp, dict) and resp.get("error"):
        err = resp["error"]
        raise DispatchError(
            f"herdr socket {method} 失败：{err.get('code')}: {err.get('message')}", 3)
    return resp



def tab_list(workspace: str) -> list[dict]:
    resp = socket_call("tab.list", {"workspace_id": workspace})
    result = resp.get("result") if isinstance(resp, dict) else None
    tabs = result.get("tabs") if isinstance(result, dict) else None
    return tabs if isinstance(tabs, list) else []



def create_tab_near(args: argparse.Namespace, root: Path) -> int:
    """`tab create --near <agent>`：新 tab 建在目标 agent 所在 tab 之后一位（T65）。

    步骤：agent list 定位锚 tab 与 workspace → tab.list 取锚下标 → tab.create
    （追加末尾）→ 重取 tab.list（防 create 并发漂移）→ tab.move 到锚后一位
    （insert_index 为「移动前前插索引」：新 tab 在末尾、source 恒在 insert
    右侧，最终位置=insert_index）。锚已在末尾时新 tab 天然就位、不调 move。
    """
    anchor_tab, workspace, anchor_idx = _tab_near_anchor(args)
    pane_id, new_tab = _tab_near_create(args, workspace)
    insert_index, final_idx = _tab_near_move(
        anchor_tab, workspace, anchor_idx, new_tab)
    _tab_near_report(root, args, new_tab, pane_id, anchor_tab,
                     insert_index, final_idx)
    return 0



def _tab_near_anchor(args: argparse.Namespace):
    agents = herdr_agents()
    entry = next((a for a in agents if a.get("name") == args.near), None)
    if entry is None:
        raise DispatchError(f"目标 agent 不在本机 herdr agent list：{args.near}", 1)
    anchor_tab = str(entry.get("tab_id") or "").strip()
    workspace = str(entry.get("workspace_id") or "").strip()
    if not anchor_tab or not workspace:
        raise DispatchError(
            f"目标 {args.near} 缺 tab_id/workspace_id（herdr agent list 字段缺失，"
            "无法定位锚 tab）", 3)
    if args.workspace and args.workspace != workspace:
        raise DispatchError(
            f"--workspace {args.workspace} 与目标 {args.near} 所在 workspace "
            f"{workspace} 不一致；--near 以目标所在 workspace 为准", 1)
    tabs = tab_list(workspace)
    try:
        anchor_idx = next(i for i, t in enumerate(tabs)
                          if t.get("tab_id") == anchor_tab)
    except StopIteration:
        raise DispatchError(
            f"锚 tab {anchor_tab} 不在 workspace {workspace} 的 tab list", 3) from None
    return anchor_tab, workspace, anchor_idx



def _tab_near_create(args: argparse.Namespace, workspace: str):
    argv = ["herdr", "tab", "create", "--workspace", workspace]
    if args.cwd:
        argv.extend(["--cwd", args.cwd])
    if args.label:
        argv.extend(["--label", args.label])
    if args.no_focus:
        argv.append("--no-focus")
    output = run_herdr(argv)
    data = json.loads(output)
    pane_id = extract_pane_id(data)
    new_tab = extract_tab_id(data) or lookup_tab_id(pane_id)
    if not new_tab:
        raise DispatchError(
            "herdr tab create 未返回 tab_id，无法定位新 tab 执行 move", 3)
    return pane_id, new_tab



def _tab_near_move(anchor_tab: str, workspace: str, anchor_idx: int,
                   new_tab: str):
    tabs_after = tab_list(workspace)
    # S-3（4b⑥ 同批）：锚下标按 create 后快照重取——create 与 move 之间第三
    # 方建/关 tab 会让 create 前快照的锚位漂移一位；锚消失时保持旧值（不放大
    # 失败面）。
    anchor_idx = next(
        (i for i, t in enumerate(tabs_after) if t.get("tab_id") == anchor_tab),
        anchor_idx)
    try:
        new_idx = next(i for i, t in enumerate(tabs_after)
                       if t.get("tab_id") == new_tab)
    except StopIteration:
        raise DispatchError(
            f"新 tab {new_tab} 不在 workspace {workspace} 的 tab list", 3) from None
    target_final = anchor_idx + 1
    insert_index: int | None = None
    if new_idx != target_final:
        # 新 tab 从末尾左移：source(new_idx) ≥ target_final 恒成立，
        # 最终位置 = insert_index（报告 §2.5 语义）。
        insert_index = target_final
        try:
            resp = socket_call("tab.move",
                               {"tab_id": new_tab, "insert_index": insert_index})
        except DispatchError as exc:
            # 4b⑥：move 失败消息附 new_tab id——新 tab 残留在末尾，便于清理。
            raise DispatchError(
                f"tab.move 失败：新 tab {new_tab} 未移动（残留在 workspace "
                f"{workspace} 末尾，可 `crew dispatch tab close --tab {new_tab}` "
                f"清理）：{exc}", 3) from exc
        result = resp.get("result") if isinstance(resp, dict) else None
        tabs_final = result.get("tabs") if isinstance(result, dict) else []
    else:
        tabs_final = tabs_after
    final_idx = next((i for i, t in enumerate(tabs_final)
                      if t.get("tab_id") == new_tab), new_idx)
    return insert_index, final_idx



def _tab_near_report(root: Path, args: argparse.Namespace, new_tab: str,  # noqa: PLR0913
                     pane_id: str | None, anchor_tab: str,
                     insert_index: int | None, final_idx: int) -> None:
    append_log(root, {
        "ts": utc_now(), "action": "tab", "op": "create",
        "tab": new_tab, "pane": pane_id, "label": args.label,
        "near": args.near, "anchorTab": anchor_tab,
        "insertIndex": insert_index, "finalIndex": final_idx,
        "result": "ok",
    })
    print_json({
        "tab": new_tab, "pane": pane_id, "near": args.near,
        "anchorTab": anchor_tab, "insertIndex": insert_index,
        "finalIndex": final_idx,
    })



def _owners_for_closed_target(root: Path, *, pane: str | None = None,
                              tab: str | None = None) -> list[str]:
    """关闭 pane/tab 前解析其中工位名（T122 占用回收的 owner）。"""
    try:
        registry = load_registry(root)
    except DispatchError:
        registry = {}
    try:
        agents = herdr_agents_locked()
    except Exception:  # noqa: BLE001 - agent list 不可用不阻断 close
        agents = []
    pane_ids: set[str] = set()
    if pane:
        pane_ids.add(str(pane))
    if tab:
        pane_ids |= _pane_ids_for_tab(str(tab))
        pane_ids |= {str(item.get("pane_id")) for item in agents
                     if str(item.get("tab_id") or "") == str(tab)
                     and item.get("pane_id")}
    names = set()
    for name, info in registry.items():
        if isinstance(info, dict) and str(info.get("pane") or "") in pane_ids:
            names.add(str(name))
    for item in agents:
        if (isinstance(item, dict) and item.get("name")
                and str(item.get("pane_id") or "") in pane_ids):
            names.add(str(item["name"]))
    return sorted(names)



def _pane_ids_for_tab(tab_id: str) -> set[str]:
    try:
        output = run_herdr(["herdr", "pane", "list"], timeout=HERDR_LOCKED_TIMEOUT)
        panes = herdr_cli.parse_list(output, "panes")
    except Exception:  # noqa: BLE001 - 不可判定时退回 agent list 的 tab_id
        return set()
    return {str(item.get("pane_id")) for item in panes
            if str(item.get("tab_id") or "") == tab_id and item.get("pane_id")}



def cmd_tab(args: argparse.Namespace, root: Path) -> int:
    if args.tab_command == "create":
        # S9：--cwd 缺省补 <root>（herdr tab create 不传 cwd 时 pane 初始
        # cwd 落 home——2026-11-14 Captain 报障实证）；显式值优先。
        cwd = args.cwd or str(root)
        if getattr(args, "near", None):
            args.cwd = cwd
            return create_tab_near(args, root)
        argv = ["herdr", "tab", "create", "--cwd", cwd]
        if args.workspace:
            argv.extend(["--workspace", args.workspace])
        if args.label:
            argv.extend(["--label", args.label])
        if args.no_focus:
            argv.append("--no-focus")
        output = run_herdr(argv)
        data = json.loads(output)
        pane_id = extract_pane_id(data)
        tab_id = extract_tab_id(data) or lookup_tab_id(pane_id)
        result = "ok"
        if not tab_id:
            result = "partial"
            print(
                "dispatch: 警告：herdr tab create 未返回 tab_id，agent-log 记 partial"
                "（guard 将 fail-closed）",
                file=sys.stderr,
            )
        append_log(root, {
            "ts": utc_now(), "action": "tab", "op": "create",
            "tab": tab_id, "pane": pane_id, "label": args.label,
            "cwd": cwd, "result": result,
        })
        print_json({"tab": tab_id, "pane": pane_id, "cwd": cwd})
        return 0
    # 工单 08 建议 5：close 与 start 同一 registry.lock 临界区（herdr 调用
    # 上界 + agent-log 原子），与 cmd_close 同口径。
    caller, caller_source = resolve_caller(getattr(args, "caller", None))
    with registry_lock(root):
        owners = _owners_for_closed_target(root, tab=args.tab)
        run_herdr(["herdr", "tab", "close", args.tab],
                  timeout=HERDR_LOCKED_TIMEOUT)
        released = release_occupancy_owners(root, owners)
        append_log(root, {"ts": utc_now(), "action": "tab", "op": "close",
                          "tab": args.tab, "caller": caller,
                          "callerSource": caller_source, "result": "ok",
                          "released": released})
    print(f"已关闭 tab：{args.tab}")
    for owner, keys in released.items():
        print(f"已释放占用：{owner} 的 {len(keys)} 个文件")
    return 0
