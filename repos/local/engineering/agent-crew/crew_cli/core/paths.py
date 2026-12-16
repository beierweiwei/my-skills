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

import re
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
        proc = subprocess.run(  # noqa: S603 - git 由 PATH 解析，参数固定
            ["git", "-C", str(root), "rev-parse", "--git-common-dir"],  # noqa: S607
            capture_output=True, text=True, check=False, timeout=timeout,  # noqa: S603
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
    cleaned = lines
    if ".crew/agents" not in text:
        cleaned = [line for line in lines
                   if line.strip() not in (".crew/", ".crew/*", ".crew")]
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


# --- 项目技能目录发现（proposal §5.3；P1 仅提供默认发现框架，旧 skillRoot 迁移属 P4） ---

SKILL_DIR_CANDIDATES = (
    ".qoder/skills/agent-crew",
    ".claude/skills/agent-crew",
    ".opencode/skills/agent-crew",
)
PROJECT_SKILL_REL = SKILL_DIR_CANDIDATES[0]
_SKILL_VERSION_RE = re.compile(r"^version:\s*(\S+)\s*$")


class ProjectSkillRootError(RuntimeError):
    """项目技能目录缺失、版本不一致或不可读；调用方按环境错误处理（退出码 3）。"""


def _skill_dir_valid(path: Path) -> bool:
    """技能目录有效性：含 SKILL.md 文件与 references/ 目录。"""
    return (path / "SKILL.md").is_file() and (path / "references").is_dir()


def read_skill_version(skill_root: Path | str) -> str:
    """读取 SKILL.md frontmatter 的 version；缺失或非法抛 ProjectSkillRootError。"""
    root = Path(skill_root)
    skill_md = root / "SKILL.md"
    try:
        text = skill_md.read_text(encoding="utf-8")
    except OSError as exc:
        raise ProjectSkillRootError(f"无法读取技能版本文件 {skill_md}：{exc}") from exc
    if not text.startswith("---"):
        raise ProjectSkillRootError(f"技能版本文件缺少 frontmatter：{skill_md}")
    for line in text.splitlines()[1:]:
        if line.strip() == "---":
            break
        match = _SKILL_VERSION_RE.match(line.strip())
        if match:
            return match.group(1).strip().strip("\"'")
    raise ProjectSkillRootError(f"技能版本文件缺少 version 字段：{skill_md}")


def discover_skill_root(project_root: Path | str) -> Path:
    """在项目内自动发现技能目录（.qoder > .claude > .opencode）。

    取首个含 SKILL.md + references/ 的候选；多命中且版本不一致 fail 并列出候选；
    无命中 fail 并给 `crew init` 指引。
    """
    rootp = Path(project_root).expanduser().resolve()
    hits: list[tuple[str, Path, str]] = []
    for rel in SKILL_DIR_CANDIDATES:
        candidate = rootp / rel
        if not _skill_dir_valid(candidate):
            continue
        try:
            version = read_skill_version(candidate)
        except ProjectSkillRootError:
            version = ""
        hits.append((rel, candidate, version))
    if not hits:
        searched = "、".join(SKILL_DIR_CANDIDATES)
        raise ProjectSkillRootError(
            f"未找到项目技能目录（查找：{searched}；需含 SKILL.md 与 references/）；"
            "请先运行 `crew init` 物化项目技能目录。")
    if len(hits) > 1:
        versions = {version for _, _, version in hits}
        if len(versions) > 1 or "" in versions:
            listing = "、".join(
                f"{rel}（版本 {version or '未知/不合法'}）" for rel, _, version in hits)
            raise ProjectSkillRootError(
                f"发现多个版本不一致的项目技能目录：{listing}；"
                "请统一版本（`crew upgrade`）或仅保留一个后重试。")
    return hits[0][1]


def legacy_skill_root(root: Path | str, config: dict | None) -> Path | None:
    """旧配置 `skillRoot`（仅用于迁移前兼容读取与迁移检测）；无则 None。"""
    raw = (config or {}).get("skillRoot") if isinstance(config, dict) else None
    if not isinstance(raw, str) or not raw.strip():
        return None
    path = Path(raw).expanduser()
    return path if path.is_absolute() else (Path(root).expanduser().resolve() / path)


def resolve_skill_root(root: Path | str, config: dict | None = None) -> Path:
    """统一技能根解析：项目技能目录优先；仅无项目技能目录时兼容旧 skillRoot。

    - 存在有效项目技能目录：返回它（多命中版本不一致时抛错，不静默降级）；
    - 否则若旧配置 skillRoot 存在且可读：返回旧目录（迁移前业务不中断）；
    - 否则冒泡 discover 的 `crew init` 指引错误。
    """
    try:
        return discover_skill_root(root)
    except ProjectSkillRootError:
        legacy = legacy_skill_root(root, config)
        if legacy is not None and legacy.is_dir():
            return legacy
        raise


def skill_dir_display(root: Path | str, skill_root: Path | str | None = None) -> str:
    """技能目录相对路径展示（项目内相对 posix；项目外回退原路径）。"""
    rootp = Path(root).expanduser().resolve()
    if skill_root is None:
        try:
            skill_path = discover_skill_root(rootp)
        except ProjectSkillRootError:
            return PROJECT_SKILL_REL
    else:
        skill_path = Path(skill_root).expanduser().resolve()
    try:
        return skill_path.relative_to(rootp).as_posix()
    except ValueError:
        return str(skill_path)

