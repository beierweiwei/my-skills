"""pane split/close 入口。"""

from __future__ import annotations

import argparse
from pathlib import Path

from .base import HERDR_LOCKED_TIMEOUT, append_log, print_json, resolve_caller, utc_now
from .herdr import _warn_pane_split_helm_tab, parse_pane_id, registry_lock, run_herdr
from .state import load_panes, save_panes
from .tab import _owners_for_closed_target
from .worktree import release_occupancy_owners


def cmd_pane(args: argparse.Namespace, root: Path) -> int:
    if args.pane_command == "split":
        # T118：源 pane 在总舵 tab 仅告警不阻断（临时操作；worker 应走独立 tab）。
        _warn_pane_split_helm_tab(root, args.pane)
        # S9：--cwd 缺省补 <root>（与 cmd_tab 同根因：不传时新 pane 落 home）。
        cwd = args.cwd or str(root)
        argv = ["herdr", "pane", "split", args.pane]
        if args.direction:
            argv.extend(["--direction", args.direction])
        argv.extend(["--cwd", cwd])
        if args.no_focus:
            argv.append("--no-focus")
        for item in args.env or []:
            argv.extend(["--env", item])
        output = run_herdr(argv)
        new_pane = parse_pane_id(output, "herdr pane split")
        panes = load_panes(root)
        panes[new_pane] = {"env": list(args.env or []),
                           "cwd": cwd, "createdAt": utc_now()}
        save_panes(root, panes)
        append_log(root, {
            "ts": utc_now(), "action": "pane", "op": "split",
            "pane": new_pane, "source": args.pane, "cwd": cwd, "result": "ok",
        })
        print_json({"pane": new_pane, "cwd": cwd})
        return 0
    # 工单 08 建议 5：panes.json 读改写纳入 registry.lock 临界区（防并发
    # close/split 丢条目；herdr 调用上界，与 cmd_close 同口径）。
    caller, caller_source = resolve_caller(getattr(args, "caller", None))
    with registry_lock(root):
        owners = _owners_for_closed_target(root, pane=args.pane)
        run_herdr(["herdr", "pane", "close", args.pane],
                  timeout=HERDR_LOCKED_TIMEOUT)
        panes = load_panes(root)
        panes.pop(args.pane, None)
        save_panes(root, panes)
        released = release_occupancy_owners(root, owners)
        append_log(root, {
            "ts": utc_now(), "action": "pane", "op": "close",
            "pane": args.pane, "caller": caller, "callerSource": caller_source,
            "result": "ok", "released": released,
        })
    print(f"已关闭 pane：{args.pane}")
    for owner, keys in released.items():
        print(f"已释放占用：{owner} 的 {len(keys)} 个文件")
    return 0
