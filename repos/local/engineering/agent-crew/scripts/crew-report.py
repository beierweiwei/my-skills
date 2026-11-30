#!/usr/bin/env python3
"""复核/评审报告落盘通道（T135）。

背景：reviewer 角色无 Write/Edit，报告此前只能塞回执正文或依赖各栈私有通道，
审计无法复核原文。本脚本提供统一入口：把已有内容文件原子落盘到
`.planning/**` 或 `docs/**` 下，回执只带路径（`report:<相对路径>`）。

用法：
  python3 scripts/crew-report.py write --path <目标> --content-file <源> [--root 项目根]

边界：
- --path 必须落在项目根的 `.planning/` 或 `docs/` 下，非 `.git/`，非目录；
- --content-file 必须存在、非空、无 NUL、≤2MB；
- 目标父目录不存在时自动创建（同样受白名单约束）；
- 原子写（临时文件 + fsync + os.replace），失败不留下半份内容。

退出码：0 成功；1 内容/路径拒绝或写失败；2 用法错误；3 环境缺失。
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import crew_util  # noqa: E402  # 原子写唯一实现

EXIT_OK = 0
EXIT_REJECT = 1
EXIT_USAGE = 2
EXIT_ENV = 3

MAX_BYTES = 2 * 1024 * 1024
ALLOWED_TOP = (".planning", "docs")


class ReportError(Exception):
    """带退出码的失败；main 统一打印并返回。"""

    def __init__(self, message: str, rc: int) -> None:
        super().__init__(message)
        self.rc = rc


def usage_error(message: str) -> ReportError:
    return ReportError(message, EXIT_USAGE)


def reject(message: str) -> ReportError:
    return ReportError(message, EXIT_REJECT)


def env_error(message: str) -> ReportError:
    return ReportError(message, EXIT_ENV)


def resolve_within(path: str, root: Path, label: str) -> Path:
    """解析到 root 内且不在 .git/ 下的绝对路径；越界即拒绝。"""
    resolved = Path(path).expanduser()
    if not resolved.is_absolute():
        resolved = root / resolved
    resolved = resolved.resolve()
    root = root.resolve()
    if resolved != root and root not in resolved.parents:
        raise reject(f"{label} 越界：{resolved} 不在项目根 {root} 内")
    if ".git" in resolved.relative_to(root).parts:
        raise reject(f"{label} 位于 .git 内：{resolved}")
    return resolved


def resolve_target(path: str, root: Path) -> Path:
    target = resolve_within(path, root, "--path")
    parts = target.relative_to(root.resolve()).parts
    if not parts or parts[0] not in ALLOWED_TOP:
        raise reject(
            f"--path 只允许 {' 或 '.join(ALLOWED_TOP)}/ 下：{path}")
    if target.is_dir():
        raise reject(f"--path 是目录：{target}")
    return target


def read_content(source: str, root: Path) -> bytes:
    path = resolve_within(source, root, "--content-file")
    if not path.is_file():
        raise reject(f"--content-file 不存在：{path}")
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise reject(f"--content-file 不可读：{path}：{exc}") from exc
    if size == 0:
        raise reject("--content-file 为空")
    if size > MAX_BYTES:
        raise reject(
            f"--content-file {size} 字节超过上限 {MAX_BYTES}（2MB）")
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise reject(f"--content-file 不可读：{path}：{exc}") from exc
    if b"\x00" in data:
        raise reject("--content-file 含 NUL 字节")
    return data


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="crew-report.py",
        description="评审/复核报告落盘：仅 .planning/** 或 docs/**，原子写。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：python3 scripts/crew-report.py write "
            "--path .planning/<task>/evidence/review.md "
            "--content-file .scratch/review.md\n"
            "退出码：0 成功；1 内容/路径拒绝或写失败；2 用法错误；3 环境缺失。"
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)
    write = sub.add_parser("write", help="把内容文件原子落盘到报告目录")
    write.add_argument("--path", required=True, help="目标路径（.planning/** 或 docs/**）")
    write.add_argument("--content-file", required=True, help="内容源文件（项目根内）")
    write.add_argument("--root", metavar="DIR", help="项目根（默认当前目录）")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command != "write":
            raise usage_error(f"未知子命令：{args.command}")
        root = Path(args.root).expanduser() if args.root else Path.cwd()
        if not root.is_dir():
            raise env_error(f"项目根不可读：{root}")
        target = resolve_target(args.path, root)
        data = read_content(args.content_file, root)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            crew_util.atomic_write_bytes(target, data)
        except OSError as exc:
            print("crew-report: WRITE_FAILED", file=sys.stderr)
            print(f"crew-report: 写入失败：{exc}", file=sys.stderr)
            return EXIT_REJECT
        print(f"written: {target} ({len(data)} bytes)")
        return EXIT_OK
    except ReportError as exc:
        print(f"crew-report: {exc}", file=sys.stderr)
        return exc.rc


if __name__ == "__main__":
    raise SystemExit(main())
