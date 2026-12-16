"""worktree-watch 公共基础：git 读取原语、worktree 清单与登记 sidecar。

T158：从 worktree-watch.py 拆出的公共层，供 status/cleanup 与 CLI 复用。
外部只依赖标准库与 `crew_paths`/`crew_util`，不 import 任何 worktree 域模块。
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from . import util as crew_util  # 原子写唯一实现
from .paths import crew_dir, git_common_dir

SIDECAR_NAME = "worktrees.json"


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603
        ["git", *args], text=True, capture_output=True, check=check  # noqa: S607
    )


def rev_parse(*args: str) -> str:
    return git("rev-parse", *args).stdout.strip()


def parse_worktrees(at: Path | None = None) -> list[dict[str, str]]:
    """worktree 清单；at 指定时按该仓解析（dispatch worktree create 复用）。"""
    out = (git("-C", str(at), "worktree", "list", "--porcelain") if at
           else git("worktree", "list", "--porcelain")).stdout
    items: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in out.splitlines():
        if not line.strip():
            if current:
                items.append(current)
                current = {}
            continue
        key, _, value = line.partition(" ")
        current[key] = value
    if current:
        items.append(current)
    return items


def branch_name(wt: dict[str, str]) -> str:
    branch = wt.get("branch", "")
    if branch.startswith("refs/heads/"):
        branch = branch[len("refs/heads/"):]
    return branch or "(detached)"


def inspect(path: Path, branch: str, base: str) -> tuple[str, bool, bool]:
    if not path.exists():
        return "STALE", False, False
    dirty = bool(git("-C", str(path), "status", "--porcelain", check=False).stdout.strip())
    merged = (
        git("-C", str(path), "merge-base", "--is-ancestor", "HEAD", base, check=False).returncode
        == 0
    )
    if branch == "(detached)":
        if dirty:
            return "DIRTY+DETACHED", dirty, merged
        return ("DETACHED" if merged else "DETACHED+UNMERGED"), dirty, merged
    if dirty and not merged:
        return "DIRTY+UNMERGED", dirty, merged
    if dirty:
        return "DIRTY", dirty, merged
    return ("MERGED" if merged else "UNMERGED"), dirty, merged


def notify(title: str, body: str) -> None:
    if os.environ.get("HERDR_ENV") != "1":
        return
    subprocess.run(  # noqa: S603
        ["herdr", "notification", "show", title, "--body", body],  # noqa: S607
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


# ---------- 仓库标识 / 登记 sidecar（status、pre-merge、cleanup 共用） ----------

def repo_key_of(path: Path) -> str | None:
    """worktree/目录所属仓库的真实 common-dir；非 git 返回 None。"""
    common = git_common_dir(path)
    return str(common.resolve()) if common is not None else None


def is_merged(at: Path, ref: str, base: str) -> bool:
    return (
        git("-C", str(at), "merge-base", "--is-ancestor", ref, base, check=False).returncode
        == 0
    )


def branch_exists(root: Path, branch: str) -> bool:
    return (
        git(
            "-C", str(root), "rev-parse", "--verify", "--quiet",
            f"refs/heads/{branch}", check=False,
        ).returncode
        == 0
    )


def sidecar_path(root: Path) -> Path:
    return crew_dir(root) / SIDECAR_NAME


def load_sidecar(path: Path, strict: bool = False) -> tuple[dict, list[str]]:
    if not path.is_file():
        return {}, [f"未找到登记 sidecar {path}（可选，按无登记处理）"]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        if strict:
            raise ValueError(f"登记 sidecar 无法解析：{path}：{exc}") from exc
        return {}, [f"登记 sidecar 无法解析：{exc}（按无登记处理）"]
    if not isinstance(data, dict):
        if strict:
            raise ValueError(f"登记 sidecar 顶层必须是对象：{path}")
        return {}, [f"登记 sidecar 顶层不是对象（按无登记处理）：{path}"]
    return data, []


def save_sidecar(path: Path, data: dict) -> None:
    """原子写（P3）：半份 sidecar 不会被读者看到。"""
    crew_util.atomic_write_json(path, data)


def sidecar_entries(data: dict) -> list[dict]:
    raw = data.get("worktrees")
    return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []


def string_list(data: dict, key: str) -> list[str]:
    raw = data.get(key)
    return [item for item in raw if isinstance(item, str)] if isinstance(raw, list) else []


def prune_sidecar_entries(root: Path, data: dict) -> list[str]:
    """删除指向已不存在/已非本仓 worktree 的登记条目（T110）。

    调用方：dispatch worktree create 登记前、`--cleanup` 报告前。只清理
    sidecar 元数据，不触碰任何 worktree/分支（cleanup 仍为 dry-run）。
    """
    mounted = {
        Path(str(wt.get("worktree") or "")).resolve()
        for wt in parse_worktrees(root) if wt.get("worktree")
    }
    kept: list[dict] = []
    removed: list[str] = []
    for entry in sidecar_entries(data):
        raw = str(entry.get("path") or "").strip()
        target: Path | None = None
        if raw:
            candidate = Path(raw).expanduser()
            if not candidate.is_absolute():
                candidate = root / candidate
            try:
                target = candidate.resolve()
            except (OSError, RuntimeError):
                target = None
        if target is not None and target.exists() and target in mounted:
            kept.append(entry)
        else:
            removed.append(raw or "<empty>")
    data["worktrees"] = kept
    return removed


def cross_repo_error(data: dict, key: str | None) -> str | None:
    """sidecar 声明的 repo_key 或登记的 worktree 路径与当前仓不符时返回拒绝原因。"""
    declared = data.get("repo_key")
    if declared:
        actual = str(Path(str(declared)).resolve())
        if actual != key:
            return f"跨仓拒绝：sidecar repo_key={actual} 与实际 repo_key={key} 不符"
    for entry in sidecar_entries(data):
        raw = entry.get("path")
        if not raw:
            continue
        path = Path(str(raw))
        if not path.exists():
            continue
        actual = repo_key_of(path)
        if actual is not None and actual != key:
            return f"跨仓拒绝：{path} 属于 {actual}，与本仓 repo_key={key} 不符"
    return None


def squash_waived(tip: str, squashed: list[str]) -> bool:
    return bool(tip) and any(
        tip == sha or tip.startswith(sha) or sha.startswith(tip) for sha in squashed
    )
