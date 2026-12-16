"""crew worktree-watch CLI：原 worktree-watch.py 参数/输出/退出码等价。"""

from __future__ import annotations

import argparse
import sys  # noqa: F401

from .cleanup import abandon, cleanup, squash
from .status import (
    check_merge,
    check_scope,
    env_diff,
    pre_merge,
    status,
    watch,
    whereami,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="worktree-watch.py")
    parser.add_argument("--interval", type=int, default=0, help="0=只跑一次；>0 循环秒数")
    parser.add_argument("--once", action="store_true", help="只跑一次（默认即一次）")
    parser.add_argument(
        "--base",
        help="合并目标分支（cleanup 缺省：配置 worktree.baseBranch > crew-v2 > master；"
             "其他命令缺省 master）")
    parser.add_argument("--no-notify", action="store_true")
    parser.add_argument("--state-file", help="通知去重状态文件")
    parser.add_argument("--whereami", action="store_true", help="校验当前 cwd 归属（WT2）")
    parser.add_argument(
        "--check-scope", action="store_true",
        help="linked worktree 越界写 .planning/ 检测（非空 rc=1，T93）")
    parser.add_argument("--expect-path", help="期望的 worktree 路径")
    parser.add_argument("--expect-branch", help="期望的当前分支")
    parser.add_argument("--check-merge", metavar="SOURCE", help="合并后三验（WT4）")
    parser.add_argument("--env-diff", action="store_true", help="本地配置/依赖差异（WT3）")
    parser.add_argument("--status", action="store_true", help="worktree 状态并集（只读）")
    parser.add_argument(
        "--pre-merge", action="store_true", help="未合并分支清单（非空 rc=1）"
    )
    parser.add_argument("--abandon", metavar="BRANCH", help="核销未合并分支（只改状态）")
    parser.add_argument("--squash", metavar="COMMIT", help="核销已 squash 的 commit")
    parser.add_argument("--cleanup", action="store_true", help="清理（配 --dry-run 或 --apply）")
    parser.add_argument("--dry-run", action="store_true", help="cleanup 只列将执行的动作")
    parser.add_argument(
        "--apply", action="store_true",
        help="执行清理：先关空闲 herdr 工作区，再删已合入 worktree/分支（非 force）")
    parser.add_argument(
        "--assume-no-herdr", action="store_true",
        help="确认无 herdr 工作区占用（herdr 未安装时允许继续删树；默认保守跳过）")
    parser.add_argument("--json", action="store_true", help="检查命令输出 JSON")
    args = parser.parse_args(argv)

    if args.whereami:
        return whereami(args)
    if args.check_scope:
        return check_scope(args)
    if args.check_merge:
        return check_merge(args)
    if args.env_diff:
        return env_diff(args)
    if args.status:
        return status(args)
    if args.pre_merge:
        return pre_merge(args)
    if args.abandon:
        return abandon(args)
    if args.squash:
        return squash(args)
    if args.cleanup:
        return cleanup(args)
    return watch(args)
