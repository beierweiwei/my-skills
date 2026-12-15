"""crew CLI 顶层入口：域注册、统一错误与退出码框架（P2：dispatch/guard/reaper 已接线）。

命令映射依据 `.planning/cli-refactor/proposal.md` §4：旧 33 CLI + 3 壳脚本 →
`crew <域> <命令>`，参数/输出/退出码在 P2/P3 接线时原样保留。已接线：
`crew dispatch <旧 dispatch.py 全部参数/子命令>`、`crew claude`、`crew model`、
`crew guard [...]`、`crew handoff <子命令>`、`crew reaper`、`crew pane-audit`、
`crew worktree-watch`、`crew plan status|archive`；其余命令返回 rc=3「尚未接线」。
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from . import __version__

EXIT_OK = 0
EXIT_ERR = 1
EXIT_USAGE = 2
EXIT_ENV = 3

# 域 → 子命令占位（proposal §4 映射；P2/P3 接线时替换为真实实现）
GROUPS: dict[str, tuple[str, ...]] = {
    "dispatch": (
        "compose", "start", "prompt", "notify", "close", "status",
        "capacity", "list", "tab", "pane", "reuse", "worktree",
    ),
    "guard": ("night", "watch", "events", "watchdog"),
    "plan": ("status", "archive"),
    "msg": (
        "write", "ls", "read", "push", "ack", "todo", "digest",
        "compliance", "archive", "cleanup",
    ),
    "ops": ("agent", "task", "receipt", "handoff", "wait", "plan", "progress"),
    "handoff": ("write", "read", "check", "degraded", "observe"),
}

# 已接线命令：原始参数直接透传到域实现（参数/输出/退出码与旧入口等价）
WIRED_SIMPLE_COMMANDS = (
    "dispatch", "claude", "model", "reaper", "pane-audit", "worktree-watch",
)
WIRED_DISPATCH_COMMANDS = WIRED_SIMPLE_COMMANDS
WIRED_GROUPS = ("dispatch", "guard", "handoff", "plan")

# 单命令映射（新命令 → 旧入口脚本），未接线占位
SIMPLE_COMMANDS: dict[str, str] = {
    "reaper": "crew-reaper.py",
    "pane-audit": "pane-audit.py",
    "worktree-watch": "worktree-watch.py",
    "write": "crew-write.py",
    "report": "crew-report.py",
    "evidence": "crew-evidence.py",
    "ticket": "crew-ticket.py",
    "bug": "crew-bug.py",
    "state": "crew-state.py",
    "task": "crew-task.py",
    "workers": "crew-workers.py",
    "preflight": "crew-preflight.py",
    "read": "crew-read.py",
    "claude": "crew-claude.py",
    "model": "crew-model.py",
    "helm-name": "helm_agent_name.py",
    "init": "init.py",
    "upgrade": "upgrade.py",
    "doctor": "doctor.py",
    "release-check": "release-check.py",
    "skill-lint": "crew-lint.py",
    "lint-ratchet": "lint-ratchet.py",
    "start-agent": "start-agent.sh",
    "start-helm": "start-helm.sh",
}


def _add_placeholder_leaf(subparsers: argparse._SubParsersAction,
                          name: str, help_text: str, dest: str) -> None:
    """注册占位叶子命令：暴露占位 --help，其余旧参数透传到占位处理器（P2/P3 严格解析）。"""
    leaf = subparsers.add_parser(
        name, help=help_text, description=f"{dest}：P2/P3 接线后可用（P1 占位）。")
    leaf.add_argument("args", nargs=argparse.REMAINDER)
    leaf.set_defaults(handler=_not_wired, dest=dest)


def build_parser() -> argparse.ArgumentParser:
    """构建顶层 `crew` 解析器（域分组 + 占位命令）。"""
    parser = argparse.ArgumentParser(
        prog="crew",
        description=("agent-crew 单 CLI（P2：dispatch/guard/reaper/plan 域与 "
                     "claude/model/pane-audit 已接线，其余待 P2/P3）"),
        epilog="旧入口映射见技能 references/ 与 docs/architecture/cli-mapping.md（P4 落盘）。",
    )
    parser.add_argument("--version", action="version",
                        version=f"crew {__version__}")
    subparsers = parser.add_subparsers(dest="command", metavar="<domain|command>")

    for group, subs in GROUPS.items():
        wired_group = group in WIRED_GROUPS
        suffix = "已接线" if wired_group else "待接线"
        group_parser = subparsers.add_parser(
            group, help=f"{group} 域命令（{len(subs)} 个，{suffix}）")
        group_parser.set_defaults(handler=_not_wired, dest=f"crew {group}")
        group_subs = group_parser.add_subparsers(dest="subcommand", metavar="<command>")
        for sub in subs:
            _add_placeholder_leaf(group_subs, sub,
                                  f"crew {group} {sub}（{suffix}）",
                                  f"crew {group} {sub}")

    simple_sub = subparsers
    for command, legacy in SIMPLE_COMMANDS.items():
        wired = command in WIRED_SIMPLE_COMMANDS
        suffix = "已接线" if wired else "待接线"
        leaf = simple_sub.add_parser(
            command,
            help=f"{command}（对应旧 scripts/{legacy}，{suffix}）",
            description=f"crew {command}：对应旧 scripts/{legacy}（{suffix}）。")
        leaf.add_argument("args", nargs=argparse.REMAINDER)
        leaf.set_defaults(handler=_not_wired, dest=f"crew {command}")
    return parser


def _not_wired(args: argparse.Namespace) -> int:
    """P1 占位处理器：输出未接线提示并返回环境/未实现退出码 3。"""
    dest = getattr(args, "dest", None) or _dest_from_namespace(args)
    print(f"crew: {dest} 尚未接线（P1 仅包骨架；P2/P3 迁移后可用，当前请使用原 scripts/ 入口）",
          file=sys.stderr)
    return EXIT_ENV


def _dest_from_namespace(args: argparse.Namespace) -> str:
    command = getattr(args, "command", "") or ""
    sub = getattr(args, "subcommand", None)
    return f"crew {command} {sub}".strip() if sub else f"crew {command}".strip()


def _run_wired(command: str, rest: list[str]) -> int:
    """已接线命令透传：保持旧入口全部参数/输出/退出码等价。"""
    if command == "guard":
        from .guard import cli as guard_cli
        return int(guard_cli.main(rest))
    if command == "handoff":
        from .guard import handoff_cli
        return int(handoff_cli.main(rest))
    if command == "plan":
        from .plan import cli as plan_cli
        return int(plan_cli.main(rest))
    if command == "dispatch":
        from .dispatch import cli as dispatch_cli
        return int(dispatch_cli.main(rest))
    if command == "claude":
        from .dispatch import claude as claude_cli
        return int(claude_cli.main(rest))
    if command == "model":
        from .dispatch import model as model_cli
        return int(model_cli.main(rest))
    if command == "reaper":
        from .reaper import cli as reaper_cli
        return int(reaper_cli.main(rest))
    if command == "pane-audit":
        from .reaper.pane_audit import cli as pane_audit_cli
        return int(pane_audit_cli.main(rest))
    from .reaper.worktree import cli as worktree_cli
    return int(worktree_cli.main(rest))


def main(argv: Sequence[str] | None = None) -> int:
    """CLI 主函数：已接线命令透传；其余顶层解析 → 分发 handler（未接线 rc=3）。"""
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] in (*WIRED_SIMPLE_COMMANDS, "guard", "handoff", "plan"):
        return _run_wired(raw[0], raw[1:])
    parser = build_parser()
    args, unknown = parser.parse_known_args(raw)
    if not getattr(args, "command", None):
        if unknown:
            parser.error("unrecognized arguments: " + " ".join(unknown))
        parser.print_help()
        return EXIT_OK
    # P1 占位命令接受任意旧参数（P2/P3 接线后由各域解析器严格解析）
    handler = getattr(args, "handler", _not_wired)
    return int(handler(args))
