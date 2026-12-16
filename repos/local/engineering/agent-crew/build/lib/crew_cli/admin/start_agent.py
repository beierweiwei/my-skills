"""crew start-agent：原 scripts/start-agent.sh 逻辑并入（P3）。

用法：
  crew start-agent [--root DIR] <role> [pane-id] [--instance N] [...]

薄包装：所有 Agent 生命周期只走 `crew dispatch start`（不手拼 scripts/ 路径）；
参数/输出/退出码与旧壳透传到 dispatch start 等价。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ..dispatch import cli as dispatch_cli


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="crew start-agent",
        description=("薄包装：所有 Agent 生命周期只走 crew dispatch start"
                     "（runtime/权限模式由配置解析，不手传 --runtime/--permission-mode）。"),
        epilog=("示例：crew start-agent builder wX:p40；"
                "crew start-agent reviewer wX:p41 --instance 2"),
    )
    parser.add_argument("--root", default=".", help="项目根（默认 cwd）")
    parser.add_argument("role", help="角色名（或角色文件）")
    parser.add_argument("rest", nargs=argparse.REMAINDER,
                        help="可选 pane-id，其后全部参数原样透传 dispatch start")
    return parser


def _dispatch_argv(args: argparse.Namespace) -> list[str]:
    rest = list(args.rest)
    argv = ["start", "--role", args.role]
    if rest and not rest[0].startswith("-"):
        argv.extend(["--pane", rest[0]])
        rest = rest[1:]
    return argv + rest


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(raw)
    root = Path(args.root).expanduser().resolve()
    try:
        return int(dispatch_cli.main(["--root", str(root), *_dispatch_argv(args)]))
    except SystemExit as exc:
        return int(exc.code or 0)
