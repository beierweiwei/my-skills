"""doctor A/B：manifest 与 AGENTS 检查。"""

from __future__ import annotations

from pathlib import Path

from ...core import util as crew_util
from .. import init as init_lib
from .common import (
    AGENTS_BUDGET_MAX_BYTES,
    AGENTS_BUDGET_MAX_LINES,
    AGENTS_BUDGET_NEXT,
    AGENTS_BUDGET_OWNED_MIN_BYTES,
    AGENTS_BUDGET_OWNED_RATIO,
    BLOCK_LINE_LIMIT,
    MARK_START,
    ORCHESTRATION_REL,
    RESIDUAL_TOKEN_RE,
    Result,
    agents_block_pointer_problem,
    block_body,
    config_hash,
    has_agents_ref,
    headings,
    marker_info,
    normalize_line,
    read_text,
    same_hash,
    sha256_bytes,
    sha256_text_file,
)


class ManifestChecks:
    def check_manifest_schema(self) -> Result:  # noqa: C901, PLR0912
        manifest = self.manifest()
        if manifest is None:
            return Result("manifest.schema", "fail", self._manifest_error,
                          next="先跑 init/upgrade 生成 docs/crew/manifest.json")
        problems: list[str] = []
        if manifest.get("manifestVersion") != 1:
            problems.append(f"manifestVersion={manifest.get('manifestVersion')!r}（支持 1）")
        for key in ("skillVersion", "projectId"):
            if not isinstance(manifest.get(key), str) or not manifest.get(key):
                problems.append(f"缺 {key}")
        for key in ("cliVersion", "skillDir"):
            if key in manifest and (not isinstance(manifest.get(key), str) or not manifest.get(key)):  # noqa: E501
                problems.append(f"{key} 非法")
        entries = manifest.get("entries")
        if not isinstance(entries, list):
            problems.append("entries 必须是数组")
            entries = []
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict) or entry.get("kind") not in {"file", "block"}:
                problems.append(f"entries[{index}] kind 必须是 file/block")
                continue
            path = str(entry.get("path") or "")
            if Path(path).name in crew_util.COPY_BASENAMES:
                problems.append(f"entries[{index}] 登记了规则/验收副本：{path}")
            if entry["kind"] == "file":
                for key in ("path", "sha256"):
                    if not entry.get(key):
                        problems.append(f"entries[{index}] 缺 {key}")
            else:
                for key in ("path", "marker", "blockSha256", "renderVersion"):
                    if not entry.get(key):
                        problems.append(f"entries[{index}] 缺 {key}")
        if "assets" in manifest:
            assets = manifest.get("assets")
            if not isinstance(assets, list):
                problems.append("assets 必须是数组")
                assets = []
            for index, asset in enumerate(assets):
                if not isinstance(asset, dict) or not asset.get("path") or not asset.get("sha256"):
                    problems.append(f"assets[{index}] 缺 path/sha256")
                    continue
                rel = str(asset["path"])
                if rel.startswith("/") or ".." in Path(rel).parts:
                    problems.append(f"assets[{index}] path 越界：{rel}")
        role_stubs = manifest.get("roleStubs", [])
        if not isinstance(role_stubs, list):
            problems.append("roleStubs 必须是数组")
        if problems:
            return Result("manifest.schema", "fail", "；".join(problems),
                          evidence={"path": "docs/crew/manifest.json"})
        return Result("manifest.schema", "pass",
                      f"manifestVersion=1；entries={len(entries)}")

    def _legacy_hash_file(self) -> Result:
        entries = self.manifest_entries("file")
        problems: list[str] = []
        for entry in entries:
            rel = str(entry.get("path") or "")
            if not rel.startswith("scripts/") or not rel.endswith((".py", ".sh")):
                problems.append(f"{rel} 不是受管脚本（scripts/*.py|sh）")
                continue
            path = self.root / rel
            if not path.is_file():
                problems.append(f"{rel} 不存在")
                continue
            actual = sha256_text_file(path)
            if not same_hash(entry.get("sha256"), actual):
                problems.append(f"{rel} sha256 不一致（manifest={entry.get('sha256')} actual={actual}）")  # noqa: E501
        if problems:
            return Result("manifest.hash.file", "fail", "；".join(problems))
        return Result("manifest.hash.file", "pass", f"{len(entries)} 个受管脚本 hash 一致")

    def check_manifest_hash_file(self) -> Result:
        manifest = self.manifest()
        if manifest is None:
            return Result("manifest.hash.file", "fail", self._manifest_error)
        if "assets" not in manifest:
            return self._legacy_hash_file()
        assets = manifest.get("assets")
        if not isinstance(assets, list):
            return Result("manifest.hash.file", "fail", "manifest 缺 assets 数组")
        skill_dir = self.root / str(manifest.get("skillDir") or "")
        problems: list[str] = []
        for entry in assets:
            if not isinstance(entry, dict):
                problems.append("assets 条目非对象")
                continue
            rel = str(entry.get("path") or "")
            path = skill_dir / rel
            if not path.is_file():
                problems.append(f"技能资产缺失 {rel}")
                continue
            actual = sha256_bytes(path.read_bytes())
            if not same_hash(entry.get("sha256"), actual):
                problems.append(f"{rel} sha256 不一致（manifest={entry.get('sha256')} actual={actual}）")  # noqa: E501
        if problems:
            return Result("manifest.hash.file", "fail", "；".join(problems))
        return Result("manifest.hash.file", "pass", f"{len(assets)} 个技能资产 hash 一致")

    def check_manifest_hash_block(self) -> Result:
        if self.manifest() is None:
            return Result("manifest.hash.block", "fail", self._manifest_error)
        entries = self.manifest_entries("block")
        if not entries:
            return Result("manifest.hash.block", "fail",
                          "manifest 未登记编排文件 block 条目")
        problems: list[str] = []
        for entry in entries:
            rel = str(entry.get("path") or "")
            path = self.root / rel
            text = read_text(path)
            if text is None:
                problems.append(f"{rel} 不存在")
                continue
            body, errors = block_body(text)
            if errors:
                problems.append(f"{rel}: {'；'.join(errors)}")
                continue
            actual = sha256_bytes((body or "").encode("utf-8"))
            if not same_hash(entry.get("blockSha256"), actual):
                problems.append(f"{rel} blockSha256 不一致（manifest={entry.get('blockSha256')} actual={actual}）")  # noqa: E501
            if entry.get("sha256"):
                problems.append(f"{rel} 不得存整文件 sha256")
        if problems:
            return Result("manifest.hash.block", "fail", "；".join(problems))
        return Result("manifest.hash.block", "pass", f"{len(entries)} 个 block hash 一致")

    def check_manifest_config(self) -> Result:
        if self.manifest() is None:
            return Result("manifest.config", "fail", self._manifest_error)
        config = self.config()
        if config is None:
            return Result("manifest.config", "fail", self._config_error)
        stored = self.manifest().get("configHash")
        actual = config_hash(config)
        if not stored:
            return Result("manifest.config", "warn", "manifest 缺 configHash",
                          next="init --refresh-block --confirm 重算 manifest")
        if not same_hash(stored, actual):
            return Result(
                "manifest.config", "warn",
                f"configHash 不一致（manifest={stored} actual={actual}）",
                next="init --refresh-block --confirm（重算 manifest configHash，不改配置文件）",
            )
        return Result("manifest.config", "pass", "configHash 一致")

    def check_manifest_role_stubs(self) -> Result:  # noqa: C901, PLR0912
        if self.manifest() is None:
            return Result("manifest.roleStubs", "fail", self._manifest_error)
        stubs = self.manifest().get("roleStubs") or []
        entry_paths = {entry.get("path") for entry in self.manifest_entries("file")}
        problems: list[str] = []
        warns: list[str] = []
        expected_edits = 0
        for stub in stubs:
            if not isinstance(stub, dict):
                problems.append("roleStubs 条目必须是对象")
                continue
            rel = stub.get("path")
            if not rel:
                problems.append("roleStubs 条目缺 path")
                continue
            if rel in entry_paths:
                problems.append(f"{rel} 被列入受管 entries")
            path = self.root / rel
            if not path.is_file():
                problems.append(f"{rel} 不存在")
                continue
            if stub.get("managed") is not False:
                problems.append(f"{rel} managed 必须为 false")
            if stub.get("sha256") and not same_hash(stub.get("sha256"), sha256_bytes(path.read_bytes())):  # noqa: E501
                if stub.get("managed") is False:
                    expected_edits += 1
                else:
                    warns.append(f"{rel} 项目已编辑（project-modified）")
        if problems:
            return Result("manifest.roleStubs", "fail", "；".join(problems))
        if warns:
            return Result("manifest.roleStubs", "warn", "；".join(warns))
        detail = f"{len(stubs)} 条 stub 记录"
        if expected_edits:
            detail += (f"；{expected_edits} 个 managed:false 覆盖层有项目编辑（预期，"
                       "基线由 init/upgrade 刷新）")
        return Result("manifest.roleStubs", "pass", detail)

    def check_manifest_orphan(self) -> Result:  # noqa: C901
        if self.manifest() is None:
            return Result("manifest.orphan", "fail", self._manifest_error)
        missing = [str(entry.get("path")) for entry in self.manifest_entries("file")
                   if not (self.root / str(entry.get("path"))).is_file()]
        if missing:
            return Result("manifest.orphan", "fail", f"manifest 指向不存在文件：{missing}")
        registered = {str(entry.get("path")) for entry in self.manifest_entries("file")}
        config = self.config() or {}
        hooks = config.get("hooks") if isinstance(config.get("hooks"), dict) else {}
        project_scripts = hooks.get("projectScripts")
        if isinstance(project_scripts, list):
            for entry in project_scripts:
                if isinstance(entry, dict):
                    rel = entry.get("path")
                    if isinstance(rel, str) and rel:
                        registered.add(rel)
        scripts = self.root / "scripts"
        orphans: list[str] = []
        if scripts.is_dir():
            for path in sorted(scripts.rglob("*")):
                rel = path.relative_to(self.root).as_posix()
                if not path.is_file() or path.suffix not in (".py", ".sh"):
                    continue
                if rel.startswith("scripts/custom/") or "tests/" in rel or "__pycache__" in rel:
                    continue
                if rel not in registered:
                    orphans.append(rel)
        if orphans:
            return Result("manifest.orphan", "warn",
                          f"未登记脚本：{orphans}",
                          next="init/upgrade 纳入 manifest，或移到 scripts/custom/")
        return Result("manifest.orphan", "pass", "无孤儿受管脚本")

    # ================= B. AGENTS =================

    def check_agents_markers(self) -> Result:
        path = self.root / "AGENTS.md"
        text = read_text(path)
        if text is None:
            return Result("agents.markers", "fail", "AGENTS.md 不存在",
                          next="python3 scripts/init.py --yes")
        info = marker_info(text)
        if info["starts"] or info["ends"]:
            # 旧受管块（兼容）：可读但提示迁移到独立编排文件
            _, errors = block_body(text)
            if errors:
                return Result("agents.markers", "fail", "；".join(errors),
                              evidence={"lines": info["starts"] + info["ends"]},
                              next="python3 scripts/init.py --yes")
            return Result("agents.markers", "pass",
                          "旧受管块（兼容）；下次 init/upgrade 迁移为独立编排文件")
        if not has_agents_ref(text):
            return Result("agents.markers", "fail", "AGENTS.md 无编排引用",
                          next="python3 scripts/init.py --yes")
        orch_text = read_text(self.root / ORCHESTRATION_REL)
        if orch_text is None:
            return Result("agents.markers", "fail", f"缺 {ORCHESTRATION_REL}",
                          next="python3 scripts/init.py --yes")
        _, errors = block_body(orch_text)
        if errors:
            return Result("agents.markers", "fail",
                          "独立编排文件标记非法：" + "；".join(errors),
                          next="python3 scripts/init.py --refresh-block --confirm")
        return Result("agents.markers", "pass",
                      "AGENTS 引用行 + 独立编排文件标记合法")

    def check_agents_block(self) -> Result:  # noqa: C901, PLR0912
        agents_text = read_text(self.root / "AGENTS.md")
        if agents_text is None:
            return Result("agents.block", "fail", "AGENTS.md 不存在")
        if marker_info(agents_text)["starts"]:
            body, errors = block_body(agents_text)  # 旧受管块
            target = "AGENTS.md"
        else:
            orch_text = read_text(self.root / ORCHESTRATION_REL)
            if orch_text is None:
                return Result("agents.block", "fail", f"缺 {ORCHESTRATION_REL}",
                              next="python3 scripts/init.py --yes")
            body, errors = block_body(orch_text)
            target = ORCHESTRATION_REL
        if errors:
            return Result("agents.block", "fail", "；".join(errors))
        line_count = body.count("\n")
        problems: list[str] = []
        if not body.strip():
            problems.append("块体为空")
        if line_count > BLOCK_LINE_LIMIT:
            problems.append(f"块体 {line_count} 行 > {BLOCK_LINE_LIMIT}")
        if MARK_START in body:
            problems.append("块体内嵌套 start 标记")
        tokens = sorted(set(RESIDUAL_TOKEN_RE.findall(body)))
        if tokens:
            problems.append(f"块内未解析 token：{tokens}")
        config = self.config() or {}
        pointer_problem = agents_block_pointer_problem(
            body, self.skill_root(), config.get("skillRoot"))
        if pointer_problem:
            problems.append(pointer_problem)
        stored, _ = self._manifest_block_hash()
        actual = sha256_bytes(body.encode("utf-8"))
        if stored and not same_hash(stored, actual):
            problems.append(f"blockSha256 不一致（manifest={stored} actual={actual}）")
        if problems:
            next_step = "init --refresh-block --confirm" if any(
                key in "；".join(problems) for key in ("stale", "blockSha256")) else ""
            return Result("agents.block", "fail", "；".join(problems),
                          evidence={"lines": line_count}, next=next_step)
        if not stored:
            return Result("agents.block", "warn", "块体合法，但 manifest 未登记 block hash",
                          next="init --refresh-block --confirm")
        return Result("agents.block", "pass",
                      f"{target} 块体 {line_count} 行；blockSha256 一致")

    def check_agents_template_drift(self) -> Result:
        """T35：按当前技能模板渲染比对 AGENTS 受管块（模板升级/配置变更 → 过期）。"""
        if init_lib is None:
            return Result("agents.drift", "skip", "init 模块不可用，跳过模板渲染比对")
        skill_root = self.skill_root()
        if skill_root is None or not skill_root.is_dir():
            return Result("agents.drift", "skip", f"skillRoot 不可读：{skill_root}")
        templates = skill_root / "templates"
        template = templates / "AGENTS-编排节.md"
        if not template.is_file():
            return Result("agents.drift", "skip", f"技能模板不可读：{template}")
        text = read_text(self.root / "AGENTS.md")
        if text is None:
            return Result("agents.drift", "skip", "AGENTS.md 不存在（由 agents.block 负责）")
        if marker_info(text)["starts"]:
            target_text = text  # 旧受管块
        else:
            target_text = read_text(self.root / ORCHESTRATION_REL)
            if target_text is None:
                return Result("agents.drift", "skip",
                              "独立编排文件缺失（由 agents.markers 负责）")
        body, errors = block_body(target_text)
        if errors:
            return Result("agents.drift", "skip", "编排标记非法（由 agents.markers 负责）")
        try:
            cfg, _ = init_lib.load_config(self.root, templates)
            cfg = init_lib.prepare_config(
                self.root, cfg, None, init_lib.read_skill_version(skill_root),
                source_dir=skill_root)
            rendered = init_lib.marker_scan(init_lib.render_agents_section(
                templates, init_lib.render_context(cfg, self.root)))["body"]
        except Exception as exc:  # noqa: BLE001 - 配置/模板不可读按 skip，不误报
            return Result("agents.drift", "skip",
                          f"模板渲染不可用：{type(exc).__name__}: {exc}")
        if body != rendered:
            return Result(
                "agents.drift", "warn",
                "独立编排文件已过期：与当前技能模板渲染不一致"
                "（技能模板已升级或渲染配置已变更）",
                evidence={"blockSha256": sha256_bytes(body.encode("utf-8")),
                          "renderedSha256": sha256_bytes(rendered.encode("utf-8"))},
                next="python3 scripts/init.py --refresh-block --confirm",
            )
        return Result("agents.drift", "pass", "独立编排文件与当前技能模板渲染一致")

    def check_agents_budget(self) -> Result:
        path = self.root / "AGENTS.md"
        try:
            # S1：按磁盘字节口径读取（不用 read_text 的 universal newlines），
            # 保证 total_bytes / block_bytes / owned_bytes 与磁盘一致（含 CRLF）。
            text = path.read_bytes().decode("utf-8")
        except FileNotFoundError:
            return Result("agents.budget", "skip", "AGENTS.md 不存在（由 agents.markers 负责）")
        except OSError as exc:
            return Result("agents.budget", "skip", f"AGENTS.md 不可读：{exc}")
        except UnicodeDecodeError as exc:
            return Result("agents.budget", "skip", f"AGENTS.md 非 UTF-8：{exc}")
        info = marker_info(text)
        if len(info["starts"]) != 1 or len(info["ends"]) != 1:
            if not has_agents_ref(text):
                return Result("agents.budget", "skip",
                              "AGENTS.md 无编排引用/旧标记（由 agents.markers 负责）")
            total_bytes = len(text.encode("utf-8"))
            total_lines = len(text.splitlines())
            block_bytes = 0  # T189：正文已移出 AGENTS.md
        else:
            total_bytes = len(text.encode("utf-8"))
            total_lines = len(text.splitlines())
            start, end = info["starts"][0], info["ends"][0]
            # 保留行尾（CRLF 时每行 2B），与标记之间的磁盘原始切片逐字节一致
            lines = text.splitlines(keepends=True)
            block_bytes = len("".join(lines[start:end])[len(MARK_START):].encode("utf-8"))
        owned_bytes = total_bytes - block_bytes
        owned_ratio = owned_bytes / total_bytes if total_bytes else 0.0
        triggers: list[str] = []
        if total_bytes > AGENTS_BUDGET_MAX_BYTES:
            triggers.append(f"全文 >{AGENTS_BUDGET_MAX_BYTES} 字节")
        if total_lines > AGENTS_BUDGET_MAX_LINES:
            triggers.append(f"全文 >{AGENTS_BUDGET_MAX_LINES} 行")
        # 整数比较避免浮点误差：恰 65.0% 不应命中（要求严格大于）
        if (owned_bytes * 100 > total_bytes * int(AGENTS_BUDGET_OWNED_RATIO * 100)
                and total_bytes > AGENTS_BUDGET_OWNED_MIN_BYTES):
            triggers.append(
                f"项目自有段 >{AGENTS_BUDGET_OWNED_RATIO:.0%} 且全文 "
                f">{AGENTS_BUDGET_OWNED_MIN_BYTES} 字节")
        detail = (
            f"全文 {total_bytes} 字节 / {total_lines} 行；受管块 {block_bytes} 字节；"
            f"项目自有段 {owned_bytes} 字节（{owned_ratio:.1%}）；"
            f"阈值：>{AGENTS_BUDGET_MAX_BYTES} 字节 或 >{AGENTS_BUDGET_MAX_LINES} 行 或 "
            f"（自有段 >{AGENTS_BUDGET_OWNED_RATIO:.0%} 且全文 "
            f">{AGENTS_BUDGET_OWNED_MIN_BYTES} 字节）"
        )
        if triggers:
            return Result("agents.budget", "warn",
                          detail + "；触发：" + "、".join(triggers),
                          evidence={"bytes": total_bytes, "lines": total_lines,
                                    "blockBytes": block_bytes, "ownedRatio": round(owned_ratio, 4)},
                          next=AGENTS_BUDGET_NEXT)
        return Result("agents.budget", "pass", detail)

    def check_agents_duplicate(self) -> Result:
        text = read_text(self.root / "AGENTS.md")
        if text is None:
            return Result("agents.duplicate", "fail", "AGENTS.md 不存在")
        seen: dict[str, int] = {}
        duplicates: list[str] = []
        for line_no, _, title in headings(text):
            key = normalize_line(title)
            if key in seen:
                duplicates.append(f"{title}（行 {seen[key] + 1}/{line_no + 1}）")
            else:
                seen[key] = line_no
        if duplicates:
            return Result("agents.duplicate", "fail", "重复标题：" + "；".join(duplicates))
        return Result("agents.duplicate", "pass", "无重复标题")

    def check_agents_pending(self) -> Result:
        text = read_text(self.root / "AGENTS.md")
        if text is None:
            return Result("agents.pending", "fail", "AGENTS.md 不存在",
                          next="python3 scripts/init.py --yes")
        if has_agents_ref(text) and (self.root / ORCHESTRATION_REL).is_file():
            return Result("agents.pending", "pass", "AGENTS.md 已接入独立编排文件")
        if marker_info(text)["starts"]:
            return Result("agents.pending", "pass", "旧受管块（兼容）")
        return Result("agents.pending", "fail", "无编排引用且无旧受管块",
                      next="python3 scripts/init.py --yes")
