"""admin 域：release-check 的 git 工作区检查与 my-skills 仓定位（T302 拆分）。

`source.git-clean` 检查技能源与 my-skills 工作区：
- my-skills 定位顺序：环境变量 → 技能源 git-common-dir 宿主 → 同级目录；
  候选须确为 my-skills 仓（含技能源子树且不与项目仓同 repo）。
- monorepo 布局仅检查技能源子树，根级无关改动不误判。
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from ..core import paths as crew_paths

if TYPE_CHECKING:
    from .release_check import Context

MY_SKILLS_ENV = "CREW_MY_SKILLS_ROOT"
MY_SKILLS_SKILL_REL = Path("repos/local/engineering/agent-crew")


def git_status(ctx: Context, path: Path, scoped: bool,
               scope: str | None = None) -> tuple[str | None, str]:
    """`git status --porcelain` 输出；scope 优先于 scoped 限定子树。

    非 git 仓/git 不可用返回 (None, 原因)。
    """
    args = ["git", "-C", str(path), "status", "--porcelain"]
    if scope:
        args += ["--", scope]
    elif scoped:
        args += ["--", "."]
    try:
        proc = subprocess.run(args, capture_output=True, text=True, check=False,  # noqa: S603
                              timeout=ctx.timeout, encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"git 不可用：{exc}"
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip().splitlines()
        return None, f"非 git 工作区或 git 失败（rc={proc.returncode}）：{detail[0] if detail else ''}"  # noqa: E501
    return proc.stdout, ""


def _same_git_repo(ctx: Context, candidate: Path) -> bool:
    """候选与项目根是否同一 git 仓（含子目录/linked worktree）。"""
    try:
        if candidate.resolve() == ctx.root.resolve():
            return True
    except (OSError, RuntimeError):
        return True
    root_common = crew_paths.git_common_dir(ctx.root, timeout=ctx.timeout)
    if root_common is None:
        return False
    candidate_common = crew_paths.git_common_dir(candidate, timeout=ctx.timeout)
    return candidate_common is not None and candidate_common == root_common


def _is_my_skills_repo(ctx: Context, candidate: Path) -> bool:
    """候选确为 my-skills 仓：含技能源子树，且不与项目仓同一 repo。"""
    try:
        path = candidate.resolve()
    except (OSError, RuntimeError):
        return False
    if not path.is_dir() or not (path / ".git").exists():
        return False
    if not (path / MY_SKILLS_SKILL_REL).is_dir():
        return False
    return not _same_git_repo(ctx, path)


def resolve_my_skills(ctx: Context) -> tuple[Path | None, str]:  # noqa: C901
    """定位 my-skills 仓：环境变量 → 技能源 git-common-dir 宿主 → 同级目录。

    git-common-dir 宿主仅在确为 my-skills 仓（含技能源子树且非项目仓同 repo）
    时采用；否则继续按祖先同级 `my-skills` 目录查找并同样校验。
    """
    env = os.environ.get(MY_SKILLS_ENV)
    if env:
        path = Path(env).expanduser()
        if path.is_dir():
            return path, f"{MY_SKILLS_ENV}={path}"
        return None, f"{MY_SKILLS_ENV}={path} 不是目录"
    if ctx.source is not None:
        common = crew_paths.git_common_dir(ctx.source, timeout=ctx.timeout)
        if common is not None:
            host = common.parent
            try:
                same_as_source = host.resolve() == ctx.source.resolve()
            except (OSError, RuntimeError):
                same_as_source = True
            if not same_as_source and _is_my_skills_repo(ctx, host):
                return host, "技能源 git-common-dir 的宿主工作区（my-skills）"
    for base in (ctx.source, ctx.root):
        if base is None:
            continue
        for ancestor in [base, *base.parents][:8]:
            candidate = ancestor / "my-skills"
            if _is_my_skills_repo(ctx, candidate):
                return candidate, "同级 my-skills 目录"
    return None, f"无法定位 my-skills（可用 {MY_SKILLS_ENV} 指定）"


def my_skills_scope(ctx: Context, my_skills: Path) -> str | None:
    """my-skills 仓内待检查子树相对路径；非 monorepo 布局返回 None（整仓检查）。"""
    if ctx.source is not None:
        try:
            rel = ctx.source.resolve().relative_to(my_skills.resolve())
        except (OSError, RuntimeError, ValueError):
            rel = None
        if rel is not None and rel.as_posix() != ".":
            return rel.as_posix()
    if (my_skills / MY_SKILLS_SKILL_REL).is_dir():
        return MY_SKILLS_SKILL_REL.as_posix()
    return None
