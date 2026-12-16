"""crew CLI 顶层入口：域注册、统一错误与退出码框架（P2：dispatch/guard/reaper 已接线）。

命令映射依据 `.planning/cli-refactor/proposal.md` §4：旧 33 CLI + 3 壳脚本 →
`crew <域> <命令>`，参数/输出/退出码在 P2/P3 接线时原样保留。已接线：
`crew dispatch <旧 dispatch.py 全部参数/子命令>`、`crew claude`、`crew model`、
`crew guard [...]`、`crew handoff <子命令>`、`crew reaper`、`crew pane-audit`、
`crew worktree-watch`、`crew plan status|archive`、`crew msg [...]`、
`crew write|report|evidence|ticket|bug`、`crew ops [...]`、`crew state|task|
workers|preflight|read`；其余命令返回 rc=3「尚未接线」。
"""

from __future__ import annotations

import argparse
import importlib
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
    "write", "report", "evidence", "ticket", "bug",
    "ops", "state", "task", "workers", "preflight", "read",
    "init", "upgrade", "doctor", "release-check", "skill-lint", "lint-ratchet",
    "helm-name",
)
WIRED_DISPATCH_COMMANDS = WIRED_SIMPLE_COMMANDS
WIRED_GROUPS = ("dispatch", "guard", "handoff", "msg", "plan", "ops")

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
        description=("agent-crew 单 CLI（P2：dispatch/guard/reaper/plan/msg/ops 域与 "
                     "claude/model/pane-audit/write/report/evidence/ticket/bug/"
                     "state/task/workers/preflight/read 与 admin 域 init/upgrade/doctor/release-check/skill-lint/lint-ratchet 已接线）"),  # noqa: E501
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


_WIRED_MODULES: dict[str, str] = {
    "guard": "crew_cli.guard.cli",
    "handoff": "crew_cli.guard.handoff_cli",
    "plan": "crew_cli.plan.cli",
    "dispatch": "crew_cli.dispatch.cli",
    "claude": "crew_cli.dispatch.claude",
    "model": "crew_cli.dispatch.model",
    "reaper": "crew_cli.reaper.cli",
    "pane-audit": "crew_cli.reaper.pane_audit.cli",
    "worktree-watch": "crew_cli.reaper.worktree.cli",
    "msg": "crew_cli.receipts.msg",
    "write": "crew_cli.receipts.write",
    "report": "crew_cli.receipts.report",
    "evidence": "crew_cli.receipts.evidence",
    "ticket": "crew_cli.receipts.ticket",
    "bug": "crew_cli.receipts.bug",
    "ops": "crew_cli.ops",
    "state": "crew_cli.ops.state",
    "task": "crew_cli.ops.task",
    "workers": "crew_cli.ops.workers",
    "preflight": "crew_cli.ops.preflight",
    "read": "crew_cli.ops.read",
    "init": "crew_cli.admin.init",
    "upgrade": "crew_cli.admin.upgrade",
    "doctor": "crew_cli.admin.doctor",
    "release-check": "crew_cli.admin.release_check",
    "skill-lint": "crew_cli.admin.crew_lint",
    "lint-ratchet": "crew_cli.admin.lint_ratchet",
    "helm-name": "crew_cli.core.helm_agent_name",
}


# 旧入口 main(argv) 接收含程序名的完整 argv（其余域统一收 rest 透传）
_PROG_ARG_COMMANDS = {"helm-name": "helm_agent_name.py"}


def _run_wired(command: str, rest: list[str]) -> int:
    """已接线命令透传：保持旧入口全部参数/输出/退出码等价。"""
    target = _WIRED_MODULES.get(command, "crew_cli.reaper.worktree.cli")
    argv = rest
    if command in _PROG_ARG_COMMANDS:
        argv = [_PROG_ARG_COMMANDS[command], *rest]
    return int(importlib.import_module(target).main(argv))


def main(argv: Sequence[str] | None = None) -> int:
    """CLI 主函数：已接线命令透传；其余顶层解析 → 分发 handler（未接线 rc=3）。"""
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] in (*WIRED_SIMPLE_COMMANDS, "guard", "handoff", "msg", "plan"):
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
