#!/usr/bin/env python3
"""只读监控 Git worktree，并提供 WT 规则的检查命令。

默认：监控未合并/未提交状态，状态变化时通过 Herdr 发通知；不执行合并、不删除。
检查：
  --whereami [--expect-path P] [--expect-branch B]   当前 cwd 归属校验（WT2）
  --check-scope                                       linked worktree 越界写 `.planning/` 检测（T93）
  --check-merge <source> [--base <target>]           合并后三验（WT4）
  --env-diff                                         主仓有、worktree 缺的本地配置/依赖 + 类型建议（WT3/T93）
  --status                                            git + 登记 sidecar 并集（只读）
  --pre-merge [--base <target>]                       未合并分支清单（非空 rc=1）
  --abandon <branch>                                  核销未合并分支（只改状态，不删除）
  --squash <commit>                                   核销已 squash 的 commit（只改状态）
  --cleanup --dry-run                                 列出将清理项与动作（不删除）
  --cleanup --apply                                   执行清理（T157：先关空闲 herdr 工作区，再删已合入 worktree/分支，非 force）

真源：git worktree list + git branch --no-merged；登记 sidecar
`<crew-dir>/worktrees.json` 可选，缺失只告警。跨仓（repo_key 不符）一律拒绝。

sidecar 结构（可手写，也可由 --abandon/--squash 递增）：
  {"repo_key": "<git-common-dir 真实路径>",
   "worktrees": [{"path": "...", "branch": "...", "owner": "...", "workspace": "..."}],
   "abandoned": ["task/old"], "squashed": ["<full-sha>"]}

用法：
  python3 scripts/worktree-watch.py --once
  python3 scripts/worktree-watch.py --interval 60
  python3 scripts/worktree-watch.py --whereami --expect-branch task/foo --json
  python3 scripts/worktree-watch.py --check-scope --json
  python3 scripts/worktree-watch.py --check-merge task/foo --base master
  python3 scripts/worktree-watch.py --env-diff
  python3 scripts/worktree-watch.py --status --json
  python3 scripts/worktree-watch.py --pre-merge --base master
  python3 scripts/worktree-watch.py --abandon task/old
  python3 scripts/worktree-watch.py --cleanup --dry-run
  python3 scripts/worktree-watch.py --cleanup --apply
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.dont_write_bytecode = True  # 不在技能 scripts/ 留 __pycache__
sys.path.insert(0, str(Path(__file__).resolve().parent))

# T158：CLI 薄壳。兼容再导出——dispatch.py 与测试按路径加载本模块后直接调用
# 这些 sidecar 符号（与拆分前同一模块属性语义），不要删。
from worktree_common import (  # noqa: F401
    branch_name,
    cross_repo_error,
    load_sidecar,
    parse_worktrees,
    prune_sidecar_entries,
    repo_key_of,
    save_sidecar,
    sidecar_entries,
    sidecar_path,
)
from worktree_status import (  # noqa: E402
    check_merge,
    check_scope,
    env_diff,
    pre_merge,
    status,
    watch,
    whereami,
)
from worktree_cleanup import abandon, cleanup, squash  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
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
    args = parser.parse_args()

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


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(0)
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)
