"""init CLI 参数解析与入口。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .check import (
    refresh_block,
    run_check,
)
from .common import (
    SKILL_DIR,
    TEMPLATES,
    InitError,
    read_skill_version,
    resolve_source,
)
from .roles import (
    repair_agents,
)
from .write import (
    read_init_report,
    run_apply,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="init.py", description="agent-crew 编排体系初始化（v2.2 幂等）")  # noqa: E501
    parser.add_argument("--root", help="目标项目仓根（默认 cwd）")
    parser.add_argument("--templates", help=f"模板目录覆盖（默认 {TEMPLATES}）")
    parser.add_argument("--yes", action="store_true", help="零交互（兼容参数）")
    parser.add_argument("--force", action="store_true",
                        help="覆盖 kind:file 受管脚本（项目角色永不覆盖）")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划，零写入")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="只读校验安装状态与漂移")
    mode.add_argument("--only-failed", action="store_true", help="只重跑上次冲突/失败项")
    mode.add_argument("--refresh-block", action="store_true",
                      help="只重渲染独立编排文件并确保 AGENTS 引用行，不重生角色"
                           "（组合角色重生用 init --yes 或 upgrade；需 --confirm 才写）")
    mode.add_argument("--repair-agents", action="store_true",
                      help="剥除 AGENTS.md 残缺/重复编排标记后确保一行引用（单条修复）")
    parser.add_argument("--confirm", action="store_true", help="配合 --refresh-block 确认写入")
    return parser


def run(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.root).resolve() if args.root else Path.cwd().resolve()
    source_dir = resolve_source(root) if root.is_dir() else SKILL_DIR
    templates = Path(args.templates).resolve() if args.templates else source_dir / "templates"
    skill_version = read_skill_version(source_dir)
    if not root.is_dir():
        print(f"错误：目标目录不存在：{root}", file=sys.stderr)
        return 1
    if args.check:
        return run_check(root, templates, skill_version)
    if args.refresh_block:
        return refresh_block(root, templates, skill_version, args.confirm)
    if args.repair_agents:
        return repair_agents(root)
    only: set[Path] | None = None
    if args.only_failed:
        try:
            failed = read_init_report(root)
        except InitError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 1
        if failed is None:
            print("未找到上次 init 冲突记录；先正常运行 init。")
            return 0
        if not failed:
            print("上次 init 无冲突/失败项。")
            return 0
        only = {Path(path) for path in failed if path}
    return run_apply(root, source_dir, templates, skill_version,
                     args.force, only, args.dry_run)


def main(argv: list[str] | None = None) -> int:
    try:
        return run(argv)
    except KeyboardInterrupt:
        return 130
