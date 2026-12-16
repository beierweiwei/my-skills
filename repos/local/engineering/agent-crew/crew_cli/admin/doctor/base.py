"""doctor 基础检查状态与配置/manifest 缓存访问。"""

from __future__ import annotations

import json
from pathlib import Path

from ... import dispatch as dispatch_lib
from ...core import util as crew_util
from ...core.paths import CrewPathsError, ProjectSkillRootError, crew_dir, discover_skill_root
from .. import init as init_lib
from .. import upgrade as upgrade_lib
from .common import (
    ARCHIVED_DOCS_PREFIX,
    CORE_IDS,
    ORCHESTRATION_REL,
    read_text,
    resolve_under,
)


class DoctorBase:
    def __init__(self, root: Path, profile: str, strict: bool,
                 check_source: str | None = None):
        self.root = root
        self.profile = profile
        self.strict = strict
        self.check_source = check_source
        self._config: dict | None = None
        self._config_error = ""
        self._config_loaded = False
        self._manifest: dict | None = None
        self._manifest_error = ""
        self._manifest_loaded = False
        self._crew: Path | None = None
        self._crew_error = ""

    # ---------- 缓存加载 ----------

    def config(self) -> dict | None:
        if not self._config_loaded:
            self._config_loaded = True
            path = self.root / ".crew/orchestration.json"
            if not path.is_file():
                legacy = self.root / ".planning/orchestration.json"
                if legacy.is_file():
                    path = legacy
            text = read_text(path)
            if text is None:
                self._config_error = f"缺少配置：{path}"
            else:
                try:
                    data = json.loads(text)
                except ValueError as exc:
                    self._config_error = f"配置 JSON 非法：{exc}"
                else:
                    if isinstance(data, dict):
                        self._config = data
                    else:
                        self._config_error = "配置必须是 JSON 对象"
        return self._config

    def manifest(self) -> dict | None:
        if not self._manifest_loaded:
            self._manifest_loaded = True
            self._manifest_error = ""
            path = self.root / "docs/crew/manifest.json"
            text = read_text(path)
            if text is None:
                self._manifest_error = f"缺少 manifest：{path}"
            else:
                try:
                    data = json.loads(text)
                except ValueError as exc:
                    self._manifest_error = f"manifest JSON 非法：{exc}"
                else:
                    if isinstance(data, dict):
                        self._manifest = data
                    else:
                        self._manifest_error = "manifest 必须是 JSON 对象"
        return self._manifest

    def crew(self) -> Path | None:
        if self._crew is None and not self._crew_error:
            try:
                self._crew = crew_dir(self.root)
            except CrewPathsError as exc:
                self._crew_error = str(exc)
        return self._crew

    def project_skill_dir(self) -> Path | None:
        try:
            return discover_skill_root(self.root)
        except ProjectSkillRootError:
            return None

    def config_skill_root(self) -> Path | None:
        config = self.config()
        if not config:
            return None
        raw = config.get("skillRoot")
        if not isinstance(raw, str) or not raw.strip():
            return None
        return resolve_under(self.root, raw)

    def skill_root(self) -> Path | None:
        project = self.project_skill_dir()
        if project is not None:
            return project
        return self.config_skill_root()

    def source_root(self) -> Path | None:
        if self.check_source:
            return Path(self.check_source).expanduser().resolve()
        return self.skill_root()

    def manifest_entries(self, kind: str) -> list[dict]:
        manifest = self.manifest() or {}
        entries = manifest.get("entries")
        if not isinstance(entries, list):
            return []
        return [entry for entry in entries
                if isinstance(entry, dict) and entry.get("kind") == kind]

    def managed_script_names(self, source: Path) -> list[str]:
        """受管脚本覆盖集=源 AST 清单 ∪ manifest entries ∪ 本进程 init 清单。

        项目内安装的 init 清单可能滞后一代（首升中间态）；源新增脚本只有读源侧
        AST 清单才可见，否则会漏报「项目缺失 scripts/<新脚本>」。upgrade 缺失或
        读取失败时回退本进程清单（不劣于旧行为）。
        """
        names: list[str] = []
        reader = getattr(upgrade_lib, "source_script_manifest", None)
        if callable(reader):
            names.extend(reader(source))
        names.extend(init_lib.SCRIPT_MANIFEST)
        for entry in self.manifest_entries("file"):
            rel = str(entry.get("path") or "")
            if rel.startswith("scripts/") and rel.endswith((".py", ".sh")):
                names.append(Path(rel).name)
        return list(dict.fromkeys(name for name in names if name))

    def role_entries(self) -> list[dict]:
        """T249：项目角色源唯一目录 `.crew/agents/*.md`（runtime 无关）。"""
        entries: list[dict] = []
        directory = self.root / ".crew/agents"
        if directory.is_dir():
            for path in sorted(directory.glob("*.md")):
                role_id = path.stem
                entries.append({
                    "path": path,
                    "runtime": None,
                    "custom": role_id not in CORE_IDS,
                    "id": role_id,
                })
        return entries

    def legacy_role_files(self) -> list[str]:
        """旧 runtime 目录角色文件残留（排除无角色 md 的 runtime 配置）。"""
        found: set[str] = set()
        self.root_legacy_patterns = (
            ".qoder/agents/crew/*.md",
            ".qoder/agents/*.md",
            ".qoder/agents/custom/*.md",
            ".opencode/agent/crew-*.md",
            ".opencode/agent/*.md",
            ".claude/agents/crew-*.md",
            ".claude/agents/*.md",
        )
        for pattern in self.root_legacy_patterns:
            for path in self.root.glob(pattern):
                if path.is_file():
                    found.add(path.relative_to(self.root).as_posix())
        return sorted(found)

    def nested_role_files(self) -> list[Path]:
        """`.crew/agents` 下单份角色文件之外不应有嵌套角色文件。"""
        directory = self.root / ".crew/agents"
        if not directory.is_dir():
            return []
        return sorted(path for path in directory.rglob("*.md")
                      if path.parent != directory)

    # ---------- 通用 ----------

    def _parse_role(self, entry: dict) -> tuple[dict | None, str]:
        try:
            parsed = dispatch_lib.parse_project_role(
                self.root, entry["path"], entry.get("runtime") or "", entry["custom"]
            )
            return parsed, ""
        except dispatch_lib.DispatchError as exc:
            return None, str(exc)

    def _descriptor_errors(self, parsed: dict) -> list[str]:
        descriptor = parsed.get("descriptor") or {}
        extends = descriptor.get("extends")
        base_role = extends[6:] if isinstance(extends, str) and extends.startswith("skill:") else None  # noqa: E501
        base_gates = dispatch_lib.CORE_ROLES.get(base_role or "", {}).get("gates", [])
        config = self.config() or {}
        _, errors = dispatch_lib.validate_descriptor(parsed, config, base_gates)
        return errors

    def _manifest_block_hash(self) -> tuple[str | None, str | None]:
        for entry in self.manifest_entries("block"):
            if entry.get("path") in {ORCHESTRATION_REL, "AGENTS.md"}:
                return entry.get("blockSha256"), entry.get("renderVersion")
        return None, None

    def _skip_scan_path(self, path: Path, archived: bool = False) -> bool:
        rel = path.relative_to(self.root).as_posix()
        if any(part in crew_util.THIRD_PARTY_DIRS for part in Path(rel).parts):
            return True
        return archived and rel.startswith(ARCHIVED_DOCS_PREFIX)

    def _is_git_ignored(self, rel: str) -> bool:
        """git 仓内被忽略的路径不算项目内容；非 git/无 git 时按未忽略处理。"""
        rc, _, _ = self._run_cli(
            ["git", "-C", str(self.root), "check-ignore", "-q", "--", rel])
        return rc == 0
