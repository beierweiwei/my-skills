"""技能资产打包源与项目技能目录物化（init/upgrade/doctor 共用，唯一实现）。

- 包内 `crew_cli/resources/` 是 init/upgrade 落地的离线资源源（同一 commit 同步）；
- 运行时唯一读取点是项目技能目录（`.qoder/skills/agent-crew/` 等）；
- 本模块只做资源遍历、哈希、物化与冲突判定，不读写配置。
"""

from __future__ import annotations

import hashlib
import importlib.resources as importlib_resources
import os
from pathlib import Path

import crew_cli

from ..core import paths as crew_paths
from ..core import util as crew_util

ASSET_ITEMS = ("SKILL.md", "references", "templates")
_NON_ASSETS = {"README.md", "__init__.py"}


def cli_version() -> str:
    return getattr(crew_cli, "__version__", "unknown")


def resources_dir() -> Path:
    """落地资源源目录：包内 resources/；开发/夹具可用 CREW_LEGACY_SKILL_DIR 覆盖。"""
    override = os.environ.get("CREW_LEGACY_SKILL_DIR")
    if override:
        cand = Path(override).expanduser().resolve()
        if (cand / "SKILL.md").is_file():
            return cand
    files = importlib_resources.files("crew_cli.resources")
    return Path(str(files)).resolve()


def resource_assets(source_dir: Path | None = None) -> list[tuple[str, Path]]:
    """资源资产清单：[(相对路径 posix, 源文件路径)]；按路径排序稳定。"""
    base = Path(source_dir or resources_dir()).resolve()
    pairs: list[tuple[str, Path]] = []
    for item in ASSET_ITEMS:
        origin = base / item
        if not origin.exists():
            continue
        if origin.is_file():
            pairs.append((item, origin))
            continue
        for path in sorted(origin.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
                continue
            rel = path.relative_to(base).as_posix()
            if rel in _NON_ASSETS:
                continue
            pairs.append((rel, path))
    return pairs


def asset_hashes(base: Path) -> list[dict]:
    """目录内技能资产哈希清单（相对 base 的 posix 路径 + 原始字节 sha256）。"""
    entries: list[dict] = []
    root = Path(base)
    for rel, path in resource_assets(root):
        entries.append({"path": rel,
                        "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    return entries


def resources_hashes(source_dir: Path | None = None) -> list[dict]:
    """资源源（默认包内 resources/）的资产哈希清单。"""
    base = Path(source_dir or resources_dir()).resolve()
    entries: list[dict] = []
    for rel, path in resource_assets(base):
        entries.append({"path": rel,
                        "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    return entries


def skill_version(source_dir: Path | None = None) -> str:
    """读取资源源 SKILL.md 的版本（失败抛 ProjectSkillRootError）。"""
    return crew_paths.read_skill_version(Path(source_dir or resources_dir()))


def target_skill_rel(project_root: Path) -> str:
    """项目技能目录目标：已有有效目录复用；否则默认 `.qoder/skills/agent-crew`。"""
    try:
        return crew_paths.skill_dir_display(project_root,
                                            crew_paths.discover_skill_root(project_root))
    except crew_paths.ProjectSkillRootError:
        return crew_paths.PROJECT_SKILL_REL


def asset_bytes_map(source_dir: Path | None = None) -> dict[str, bytes]:
    base = Path(source_dir or resources_dir()).resolve()
    return {rel: path.read_bytes() for rel, path in resource_assets(base)}


def materialize(project_root: Path, target_rel: str | None = None, *,  # noqa: PLR0913
                source_dir: Path | None = None, force: bool = False,
                overwrite: bool = False) -> dict:
    """把资源资产物化到项目技能目录。

    - 文件缺失：写入（written）；
    - 内容一致：跳过（skipped）；
    - 内容不同：overwrite/force 时写入，否则记冲突且不覆盖（conflicts）。
    返回 {"skillDir": 相对路径, "written": [...], "skipped": [...], "conflicts": [...]}。
    """
    root = Path(project_root).expanduser().resolve()
    rel_dir = target_rel or target_skill_rel(root)
    source = Path(source_dir or resources_dir()).resolve()
    written: list[str] = []
    skipped: list[str] = []
    conflicts: list[str] = []
    for rel, origin in resource_assets(source):
        target = root / rel_dir / rel
        data = origin.read_bytes()
        if target.is_file():
            try:
                same = target.read_bytes() == data
            except OSError:
                same = False
            if same:
                skipped.append(rel)
                continue
            if not (overwrite or force):
                conflicts.append(rel)
                continue
        crew_util.atomic_write_bytes(target, data, mode=0o644)
        written.append(rel)
    if not (root / rel_dir / "references").is_dir():
        (root / rel_dir / "references").mkdir(parents=True, exist_ok=True)
    return {"skillDir": rel_dir, "written": written, "skipped": skipped,
            "conflicts": conflicts}


def asset_problems(skill_root: Path, source_dir: Path | None = None) -> list[str]:
    """校验项目技能目录资产与资源源一致（缺失/被改/多出受管资产）。"""
    root = Path(skill_root)
    expected = asset_bytes_map(source_dir)
    problems: list[str] = []
    for rel, data in expected.items():
        target = root / rel
        if not target.is_file():
            problems.append(f"缺失资产 {rel}")
        elif target.read_bytes() != data:
            problems.append(f"资产与 CLI 资源不一致 {rel}")
    return problems
