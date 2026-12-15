#!/usr/bin/env python3
"""统一 `.crew/` 布局与运行时状态目录解析（唯一实现）。

契约（T249）：
- 项目根 `.crew/` 承载全部 crew 内容：
  - `.crew/orchestration.json`：唯一配置（旧 `.planning/orchestration.json` 只读兼容）；
  - `.crew/agents/<role>.md`：唯一角色源（runtime 无关，`managed:false`）；
  - `.crew/runtime/`：全部运行时状态（agent-log、dispatch-*、guard.*、inbox、ctx、runs 等），
    默认由 `.gitignore` 忽略、不入库。
- git 仓：运行时目录取主仓根 `.crew/runtime`（`git rev-parse --git-common-dir` 的父目录
  为 `.git` 时；linked worktree 共享主仓状态）；非 git 回退 `<root>/.crew/runtime`；
  其他失败（权限/损坏/超时）fail closed，不静默回退。
- 同模块还提供配置路径兼容解析、role 目录解析、peer inbox 解析，避免各处重复实现。
"""

from __future__ import annotations

import subprocess
from pathlib import Path

CREW_DIRNAME = ".crew"
CONFIG_REL = ".crew/orchestration.json"
LEGACY_CONFIG_REL = ".planning/orchestration.json"
AGENTS_REL = ".crew/agents"
RUNTIME_REL = ".crew/runtime"
RUNTIME_IGNORE_ENTRY = ".crew/runtime/"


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


def _main_root(root: Path, common: Path | None) -> Path:
    """主仓根：common dir 名为 .git 时取其父目录，否则用当前 root。"""
    if common is not None and common.name == ".git":
        return common.parent
    return root


def crew_root(root: Path | str) -> Path:
    """项目根 `.crew`（当前 checkout 根；配置与角色源落这里）。"""
    return Path(root).expanduser().resolve() / CREW_DIRNAME


def agents_dir(root: Path | str) -> Path:
    """项目角色单一真源目录 `.crew/agents`。"""
    return crew_root(root) / "agents"


def find_config(root: Path | str) -> tuple[Path, str]:
    """返回 (配置路径, 相对路径)：优先 `.crew/orchestration.json`，兼容旧路径只读。"""
    rootp = Path(root).expanduser().resolve()
    for rel in (CONFIG_REL, LEGACY_CONFIG_REL):
        path = rootp / rel
        if path.is_file():
            return path, rel
    return rootp / CONFIG_REL, CONFIG_REL


def config_path(root: Path | str) -> Path:
    return find_config(root)[0]


def config_rel(root: Path | str) -> str:
    return find_config(root)[1]


def legacy_config_path(root: Path | str) -> Path:
    return Path(root).expanduser().resolve() / LEGACY_CONFIG_REL


def crew_dir(root: Path | str) -> Path:
    rootp = Path(root).expanduser().resolve()
    common, rc, detail = _probe_common_dir(rootp)
    if common is not None:
        return _main_root(rootp, common) / CREW_DIRNAME / "runtime"
    if rc is None:
        raise CrewPathsError(f"git 不可用：{detail}")
    if "not a git repository" in detail.lower():
        return rootp / CREW_DIRNAME / "runtime"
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
    """任意 cwd → 收件方主仓根 `.crew/runtime/inbox`。

    返回 (inbox_dir, code, detail)；失败 inbox_dir=None，code ∈ not_git /
    git_failed，detail 供调用方拼显式降级原因。
    """
    common, code, detail = git_common_dir_reason(root, timeout=timeout)
    if common is None:
        return None, code, detail
    main = _main_root(Path(root).expanduser().resolve(), common)
    return main / CREW_DIRNAME / "runtime" / "inbox", "ok", ""


def ensure_runtime_ignored(root: Path | str) -> bool:
    """确保 `.gitignore` 含 `.crew/runtime/`（幂等）；返回是否新写入。"""
    rootp = Path(root).expanduser().resolve()
    ignore = rootp / ".gitignore"
    try:
        text = ignore.read_text(encoding="utf-8") if ignore.is_file() else ""
    except OSError:
        return False
    lines = text.splitlines()
    cleaned = [line for line in lines if line.strip() not in (".crew/", ".crew/*", ".crew")] if ".crew/agents" not in text else lines
    changed = cleaned != lines
    lines = cleaned
    if RUNTIME_IGNORE_ENTRY not in lines:
        lines.extend([
            "# T249: crew 运行时状态默认忽略（只追踪配置/角色源）",
            RUNTIME_IGNORE_ENTRY,
        ])
        changed = True
    if not changed:
        return False
    try:
        ignore.write_text("\n".join(lines).rstrip("\n") + "\n", encoding="utf-8")
    except OSError:
        return False
    return True
