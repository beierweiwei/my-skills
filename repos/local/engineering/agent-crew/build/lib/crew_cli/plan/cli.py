"""crew plan CLI：`crew plan status` / `crew plan archive` 域路由。"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

SUBCOMMANDS = ("status", "archive")


def _group_help() -> str:
    return (
        "usage: crew plan <command> [args...]\n\n"
        "plan 域命令：\n"
        "  status    派生进度看板/摘要（对应旧 scripts/plan-status.py）\n"
        "  archive   plan 段级归档（对应旧 scripts/plan-archive.py）\n"
        "\n"
        "查看子命令帮助：crew plan status --help / crew plan archive --help\n"
    )


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help"):
        sys.stdout.write(_group_help())
        return 0
    command, rest = args[0], args[1:]
    if command == "status":
        from . import status as status_cli
        return int(status_cli.main(rest))
    if command == "archive":
        from . import archive as archive_cli
        return int(archive_cli.main(rest))
    parser = argparse.ArgumentParser(prog="crew plan", add_help=False)
    parser.error(f"未知 plan 子命令：{command}（可选：{' | '.join(SUBCOMMANDS)}）")
    return 2  # pragma: no cover - argparse.error exits
