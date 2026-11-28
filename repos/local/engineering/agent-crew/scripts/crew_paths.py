#!/usr/bin/env python3
"""运行时状态目录解析（唯一实现）：crew_dir(root) = <git-common-dir>/crew。

契约（arch-proposal-v1 §9.1）：
- git 仓：`git rev-parse --git-common-dir` → `<common>/crew`；linked worktree 共享主仓状态；
- 非 git（git 明确报 not a git repository）：回退 `<root>/.crew`；
- 其他失败（权限/损坏/超时）：fail closed，不静默回退。

同模块还提供其他脚本共用的 git common-dir / 收件方 peer inbox 解析，避免各处
重复实现（peer inbox 只此一份）。
"""

from __future__ import annotations

import subprocess
from pathlib import Path


class CrewPathsError(RuntimeError):
    """运行时目录解析失败；调用方按环境错误处理（退出码 3）。"""


def _probe_common_dir(root: Path | str, *,
                      timeout: float | None = None) -> tuple[Path | None, int | None, str]:
    """跑 `git rev-parse --git-common-dir`，返回 (common_dir, rc, detail)。

    - 成功：common_dir 为绝对路径（相对路径按 root 解析），rc=返回码；
    - git 不可用（OSError/超时）：common_dir=None，rc=None，detail=异常文本；
    - 非 git / 其他失败：common_dir=None，rc=返回码，detail=stderr。
    """
    root = Path(root).expanduser().resolve()
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--git-common-dir"],
            capture_output=True, text=True, check=False, timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, None, str(exc)
    if proc.returncode != 0 or not proc.stdout.strip():
        return None, proc.returncode, proc.stderr or ""
    common = Path(proc.stdout.strip())
    if not common.is_absolute():
        common = (root / common).resolve()
    return common, proc.returncode, proc.stderr or ""


def crew_dir(root: Path | str) -> Path:
    root = Path(root).expanduser().resolve()
    common, rc, detail = _probe_common_dir(root)
    if common is not None:
        return common / "crew"
    if rc is None:
        raise CrewPathsError(f"git 不可用：{detail}")
    if "not a git repository" in detail.lower():
        return root / ".crew"
    raise CrewPathsError(
        f"无法解析 git common dir（rc={rc}）：{detail.strip()}"
    )


def git_common_dir(root: Path | str, *, timeout: float | None = None) -> Path | None:
    """git common dir（绝对化）；非 git / git 不可用 / 失败返回 None。"""
    return _probe_common_dir(root, timeout=timeout)[0]


def git_common_dir_reason(root: Path | str, *, timeout: float | None = None
                          ) -> tuple[Path | None, str, str]:
    """返回 (common_dir, code, detail)；code ∈ ok / not_git / git_failed。"""
    common, rc, detail = _probe_common_dir(root, timeout=timeout)
    if common is not None:
        return common, "ok", ""
    if rc is None:
        return None, "git_failed", detail
    return None, "not_git", detail


def peer_inbox(root: Path | str, *, timeout: float | None = None
               ) -> tuple[Path | None, str, str]:
    """任意 cwd → 收件方 `<git-common-dir>/crew/inbox`。

    返回 (inbox_dir, code, detail)；失败 inbox_dir=None，code ∈ not_git /
    git_failed，detail 供调用方拼显式降级原因。
    """
    common, code, detail = git_common_dir_reason(root, timeout=timeout)
    if common is None:
        return None, code, detail
    return common / "crew" / "inbox", "ok", ""
