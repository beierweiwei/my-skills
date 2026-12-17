"""doctor C/D：docs/config 检查。"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from ... import dispatch as dispatch_lib
from ...core import paths as crew_paths
from ...core import util as crew_util
from ...receipts import gate as receipt_gate
from .. import skill_store
from .common import (
    CORE_IDS,
    CORE_TOP_KEYS,
    DATE_FORMAT_RE,
    DEFAULT_PROJECT_EXT,
    EVIDENCE_FILE_WARN_BYTES,
    EVIDENCE_FORMAT_NEXT,
    GUARD_SCRIPT,
    HISTORY_RECEIPT_WINDOW_SECONDS,
    HISTORY_REF_RE,
    LINK_RE,
    ORCH_DOC_NAME_RE,
    ORCHESTRATION_REL,
    PARSER_SCRIPT,
    RECEIPT_GATE_MODES,
    RECEIPT_DOC_FIELDS,
    RECEIPT_DOC_FILE,
    RECEIPT_TEMPLATE_FIELDS,
    RESIDUAL_TOKEN_RE,
    ROLE_FILE_PREFIXES,
    VERSION_FORMAT_RE,
    Result,
    _schema_debug_problems,
    agents_block_pointer_problem,
    block_body,
    is_inside,
    linked_worktree_root,
    marker_info,
    normalize_line,
    read_text,
    resolve_under,
)
from .schema import (
    _schema_capacity_problems,
    _schema_dispatch_dedupe_problems,
    _schema_guard_problems,
    _schema_guard_warnings,
    _schema_occupancy_problems,
    _schema_retro_problems,
    _schema_roles_problems,
)


class DocsChecks:
    def check_docs_pointers(self) -> Result:  # noqa: C901, PLR0912
        problems: list[str] = []
        files: list[Path] = []
        config = self.config() or {}
        agents = self.root / "AGENTS.md"
        if agents.is_file():
            files.append(agents)
        orchestration = self.root / ORCHESTRATION_REL
        if orchestration.is_file():
            files.append(orchestration)
        files.extend(entry["path"] for entry in self.role_entries())
        for path in files:
            text = read_text(path) or ""
            rel = path.relative_to(self.root).as_posix()
            for line_no, line in enumerate(text.splitlines(), 1):
                for token in RESIDUAL_TOKEN_RE.findall(line):
                    problems.append(f"{rel}:{line_no} 残留 {token}")
        agents_text = read_text(agents) if agents.is_file() else None
        if agents_text:
            if marker_info(agents_text)["starts"]:
                block_text = agents_text
            else:
                block_text = read_text(orchestration) or ""
            body, _ = block_body(block_text) if block_text else (None, None)
            pointer_problem = agents_block_pointer_problem(
                body or "", self.skill_root(), config.get("skillRoot"))
            if pointer_problem:
                problems.append("AGENTS.md " + pointer_problem)
        # project-ext 以配置 paths.projectExt 为唯一真源：目录必须存在（init 负责创建）；
        # 受管块由模板渲染，自定义 projectExt 时块内默认字面量不算断链。
        hooks = config.get("hooks") if isinstance(config.get("hooks"), dict) else {}
        paths = hooks.get("paths") if isinstance(hooks.get("paths"), dict) else {}
        project_ext = str(paths.get("projectExt") or DEFAULT_PROJECT_EXT).strip().rstrip("/")
        if not (self.root / project_ext).is_dir():
            problems.append(f"paths.projectExt 目录不存在：{project_ext}/")
        # 角色文件正文由项目自维护：引用配置路径或默认 project-ext 路径都要求目录存在
        ext_tokens = sorted({f"{project_ext}/", f"{DEFAULT_PROJECT_EXT}/"})
        for entry in self.role_entries():
            text = read_text(entry["path"]) or ""
            rel = entry["path"].relative_to(self.root).as_posix()
            for token in ext_tokens:
                if token in text and not (self.root / token).is_dir():
                    problems.append(f"{rel} 正文引用 {token}，但目录不存在")
        role_ext = ((config.get("hooks") or {}).get("roleExt")
                    if isinstance(config.get("hooks"), dict) else None)
        if isinstance(role_ext, dict):
            known = CORE_IDS | {entry["id"] for entry in self.role_entries()}
            for role_id, rel in role_ext.items():
                if role_id not in known and role_id != "_common":
                    problems.append(f"roleExt 未知角色：{role_id}")
                    continue
                if not (self.root / str(rel)).is_file():
                    problems.append(f"roleExt 文件不存在：{rel}")
        if problems:
            next_steps: list[str] = []
            if any("stale" in item for item in problems):
                next_steps.append("init --refresh-block --confirm")
            if any("正文引用" in item for item in problems):
                next_steps.append("修正指针或运行 crew init --yes")
            elif any("目录不存在" in item for item in problems):
                next_steps.append("crew init --yes")
            return Result("docs.pointers", "fail", "；".join(problems[:20]),
                          evidence={"count": len(problems)}, next="；".join(next_steps))
        return Result("docs.pointers", "pass", f"扫描 {len(files)} 个项目文件，无残留 token/断链")

    def check_docs_duplicate(self) -> Result:  # noqa: C901
        config = self.config() or {}
        hooks = config.get("hooks") if isinstance(config.get("hooks"), dict) else {}
        paths = hooks.get("paths") if isinstance(hooks.get("paths"), dict) else {}
        files: list[Path] = []
        if (self.root / "AGENTS.md").is_file():
            files.append(self.root / "AGENTS.md")
        topology = paths.get("topology")
        if topology and (self.root / str(topology)).is_file():
            files.append(self.root / str(topology))
        ext_dir = paths.get("projectExt")
        if ext_dir and (self.root / str(ext_dir)).is_dir():
            files.extend(sorted((self.root / str(ext_dir)).glob("*.md")))
        files.extend(entry["path"] for entry in self.role_entries())
        docs_dir = self.root / "docs"
        if docs_dir.is_dir():
            for path in sorted(docs_dir.rglob("*.md")):
                if ORCH_DOC_NAME_RE.search(path.name) and path not in files:
                    files.append(path)
        occurrences: dict[str, list[str]] = {}
        for path in files:
            rel = path.relative_to(self.root).as_posix()
            in_fence = False
            for line_no, line in enumerate((read_text(path) or "").splitlines(), 1):
                stripped = line.strip()
                if stripped.startswith("```") or stripped.startswith("~~~"):
                    in_fence = not in_fence
                    continue
                if in_fence or not stripped or stripped.startswith("#"):
                    continue
                normalized = normalize_line(line)
                if len(normalized) < 30:
                    continue
                occurrences.setdefault(normalized, []).append(f"{rel}:{line_no}")
        def _role_only(locations: list[str]) -> bool:
            """三栈角色文件互比不判重复（角色文件本就同构；与 crew-lint is_role 同口径）。"""
            paths = {loc.rsplit(":", 1)[0] for loc in locations}
            return all(path.startswith(ROLE_FILE_PREFIXES) for path in paths)

        duplicates = [
            f"{locations[0]} 与 {locations[1]} 重复同一规则句"
            for locations in occurrences.values()
            if len({loc.rsplit(":", 1)[0] for loc in locations}) >= 2
            and not _role_only(locations)
        ]
        if duplicates:
            return Result("docs.duplicate", "fail", "；".join(duplicates[:10]),
                          evidence={"count": len(duplicates)})
        return Result("docs.duplicate", "pass", f"扫描 {len(files)} 个项目文件，无跨文档重复规则句")

    def _check_legacy_skill_source(self, raw: str) -> Result:  # noqa: C901, PLR0912
        skill_root = resolve_under(self.root, raw) if False else (
            Path(raw).expanduser() if Path(raw).is_absolute() else self.root / raw)
        if not skill_root.is_dir():
            return Result("skill.source", "fail", f"skillRoot 不存在或不可读：{skill_root}")
        problems: list[str] = []
        warns: list[str] = []
        worktree = None
        if not is_inside(skill_root, self.root):
            worktree = linked_worktree_root(skill_root)
            if worktree is not None:
                warns.append(f"skillRoot 指向开发 worktree：{worktree}（源随开发分支漂移，安装版本易失配）")  # noqa: E501
        if Path(raw).is_absolute():
            warns.append("skillRoot 是绝对路径（不可移植）；旧配置 skillRoot 未迁移：crew upgrade --apply --confirm")  # noqa: E501
        elif is_inside(skill_root, self.root):
            rel = skill_root.resolve().relative_to(self.root.resolve()).as_posix()
            if not (rel.startswith(".qoder/skills/") or rel.startswith(".opencode/skills/")):
                problems.append(f"skillRoot 位置非法：{rel}（只允许 .qoder/skills/ 或 .opencode/skills/）")  # noqa: E501
        copies: list[str] = []
        source_names = set(crew_util.SOURCE_COPY_BASENAMES)
        for path in self.root.rglob("*"):
            relpath = path.relative_to(self.root).as_posix()
            if not path.is_file() or relpath.startswith(".git/") or relpath.startswith(".planning/"):  # noqa: E501
                continue
            if self._skip_scan_path(path):
                continue
            if relpath.startswith(crew_util.PROJECT_SKILLS_PREFIXES):
                continue
            if path.name in source_names and not is_inside(path, skill_root):
                if self._is_git_ignored(relpath):
                    continue
                copies.append(relpath)
        if copies:
            problems.append(f"项目内出现技能源/规则副本：{sorted(set(copies))}")
        if problems:
            return Result("skill.source", "fail", "；".join(problems))
        if warns:
            next_step = ("将 skillRoot 改指稳定分发副本（如 skills/engineering/agent-crew 指向 repos/local 实体），避免依赖开发 worktree 造成版本漂移"  # noqa: E501
                         if worktree is not None else "可移植时改用项目相对路径 .qoder/skills/agent-crew")  # noqa: E501
            return Result("skill.source", "warn", "；".join(warns), next=next_step)
        return Result("skill.source", "pass", f"skillRoot 合法：{skill_root}")

    def check_skill_source(self) -> Result:  # noqa: C901, PLR0912
        config = self.config()
        if config is None:
            return Result("skill.source", "fail", self._config_error)
        raw_legacy = config.get("skillRoot")
        if isinstance(raw_legacy, str) and raw_legacy.strip():
            return self._check_legacy_skill_source(raw_legacy)
        project = self.project_skill_dir()
        if project is None:
            return Result("skill.source", "fail",
                          "未找到项目技能目录（查找："
                          + "、".join(crew_paths.SKILL_DIR_CANDIDATES)
                          + "；需含 SKILL.md 与 references/）；请先运行 crew init",
                          next="crew init")
        problems: list[str] = []
        warns: list[str] = []
        rel = crew_paths.skill_dir_display(self.root, project)
        if not is_inside(project, self.root):
            problems.append(f"项目技能目录不在项目内：{project}")
        if rel not in crew_paths.SKILL_DIR_CANDIDATES:
            problems.append(f"项目技能目录位置非法：{rel}（允许：" + " / ".join(crew_paths.SKILL_DIR_CANDIDATES) + "）")  # noqa: E501
        try:
            version = crew_paths.read_skill_version(project)
        except crew_paths.ProjectSkillRootError as exc:
            problems.append(str(exc))
            version = ""
        manifest = self.manifest() or {}
        is_new = "cliVersion" in manifest or "assets" in manifest
        cli_v = skill_store.cli_version()
        if is_new and version and version != cli_v:
            problems.append(f"项目技能目录版本 {version} != CLI 版本 {cli_v}")
        if is_new:
            for problem in skill_store.asset_problems(project):
                problems.append(problem)
        copies: list[str] = []
        source_names = set(crew_util.SOURCE_COPY_BASENAMES)
        for path in self.root.rglob("*"):
            relpath = path.relative_to(self.root).as_posix()
            if not path.is_file() or relpath.startswith(".git/") or relpath.startswith(".planning/"):  # noqa: E501
                continue
            if self._skip_scan_path(path):
                continue
            if relpath.startswith(crew_util.PROJECT_SKILLS_PREFIXES):
                continue
            if path.name in source_names and not is_inside(path, project):
                if self._is_git_ignored(relpath):
                    continue
                copies.append(relpath)
        if copies:
            problems.append(f"项目内出现技能源/规则副本：{sorted(set(copies))}")
        if problems:
            return Result("skill.source", "fail", "；".join(problems),
                          next="crew upgrade --apply --confirm")
        detail = f"项目技能目录合法：{rel}；版本 {version} 与 CLI 一致；资产完整"
        if warns:
            return Result("skill.source", "warn", detail + "；" + "；".join(warns),
                          next="可清理旧用户目录技能副本")
        return Result("skill.source", "pass", detail)

    def check_docs_links(self) -> Result:
        files: list[Path] = []
        if (self.root / "AGENTS.md").is_file():
            files.append(self.root / "AGENTS.md")
        docs = self.root / "docs"
        if docs.is_dir():
            files.extend(sorted(path for path in docs.rglob("*.md")
                                if not self._skip_scan_path(path, archived=True)))
        files.extend(entry["path"] for entry in self.role_entries()
                     if not self._skip_scan_path(entry["path"]))
        broken: list[str] = []
        for path in files:
            text = read_text(path) or ""
            rel = path.relative_to(self.root).as_posix()
            for line_no, line in enumerate(text.splitlines(), 1):
                for target in LINK_RE.findall(line):
                    if target.startswith(("http://", "https://", "mailto:", "#")):
                        continue
                    clean = target.split("#", 1)[0]
                    if not clean:
                        continue
                    resolved = Path(clean) if Path(clean).is_absolute() else path.parent / clean
                    if not resolved.exists():
                        broken.append(f"{rel}:{line_no} -> {target}")
        if broken:
            return Result("docs.links", "warn", "断链：" + "；".join(broken[:10]),
                          evidence={"count": len(broken)})
        return Result("docs.links", "pass", f"扫描 {len(files)} 个 Markdown 相对链接")

    # ================= D. config =================

    def check_config_schema(self) -> Result:  # noqa: C901, PLR0912
        config = self.config()
        if config is None:
            return Result("config.schema", "fail", self._config_error)
        problems: list[str] = []
        warnings: list[str] = []
        unknown = sorted(key for key in config
                         if not key.startswith("_") and key not in CORE_TOP_KEYS)
        # 旧项目遗留的未知键：空值只 warn（删行即清零），非空仍 fail。
        empty_unknown = [key for key in unknown
                         if config.get(key) in (None, "", [], {})]
        hard_unknown = [key for key in unknown if key not in empty_unknown]
        if empty_unknown:
            warnings.append(f"未知配置键（空值，已忽略）：{empty_unknown}")
        if hard_unknown:
            problems.append(f"未知配置键：{hard_unknown}")
        capacity = config.get("capacity")
        if capacity is not None:
            problems.extend(_schema_capacity_problems(capacity))
        project_id = config.get("projectId")
        if not isinstance(project_id, str) or not dispatch_lib.ROLE_ID_RE.match(project_id):
            problems.append(f"projectId 非法：{project_id!r}")
        if not isinstance(config.get("skillVersion"), str) or not config.get("skillVersion"):
            problems.append("缺 skillVersion")
        occupancy = config.get("occupancy")
        if occupancy is not None:
            problems.extend(_schema_occupancy_problems(occupancy))
        retro = config.get("retro")
        if retro is not None:
            problems.extend(_schema_retro_problems(retro))
        debug = config.get("debug")
        if debug is not None:
            problems.extend(_schema_debug_problems(debug))
        guard = config.get("guard")
        if guard is not None:
            problems.extend(_schema_guard_problems(guard))
        warnings.extend(_schema_guard_warnings(guard))
        dedupe = config.get("dispatchDedupe")
        if dedupe is not None:
            problems.extend(_schema_dispatch_dedupe_problems(dedupe))
        problems.extend(_schema_roles_problems(config.get("roles"), self.role_entries))
        if problems:
            return Result("config.schema", "fail", "；".join(problems),
                          evidence={"path": ".crew/orchestration.json"})
        if warnings:
            if empty_unknown:
                next_step = ("确认后删除空值未知键：" + "、".join(empty_unknown)
                             + "；非空未知键必须改为已知键")
            else:
                next_step = "把 guard.helmMissingRounds 改为 1–60 的整数"
            return Result("config.schema", "warn", "；".join(warnings),
                          evidence={"path": ".crew/orchestration.json"},
                          next=next_step)
        return Result("config.schema", "pass", "配置 schema 合法")

    def check_verify_version(self) -> Result:  # noqa: C901
        """S9-C：verify-crew 各篇「适用版本」与配置 skillVersion 不符 → warn（聚合）。"""
        config = self.config() or {}
        version = str(config.get("skillVersion") or "").strip()
        if not version:
            return Result("verify.version", "skip", "配置缺 skillVersion")
        dirs = [self.root / ".qoder/skills/verify-crew/features",
                self.root / ".opencode/skills/verify-crew/features"]
        features: list[Path] = []
        for directory in dirs:
            if directory.is_dir():
                features.extend(sorted(directory.glob("*.md")))
        features = [path for path in features if path.name != "README.md"]
        if not features:
            return Result("verify.version", "skip", "未找到 verify-crew features")
        mismatched: list[str] = []
        missing: list[str] = []
        for path in features:
            text = read_text(path) or ""
            match = re.search(r"适用版本：\s*([0-9.]+)", text)
            if not match:
                missing.append(path.name)
            elif match.group(1) != version:
                mismatched.append(f"{path.name}({match.group(1)})")
        if mismatched or missing:
            detail = (f"verify-crew {len(features)} 篇：版本不符 {len(mismatched)} 篇，"
                      f"缺适用版本 {len(missing)} 篇（当前 {version}）")
            if mismatched:
                detail += "；不符样例：" + "、".join(mismatched[:5])
            if missing:
                detail += "；缺版本样例：" + "、".join(missing[:5])
            return Result("verify.version", "warn", detail,
                          next="把这些篇的「适用版本」改为当前 skillVersion（或补版本头）")
        return Result("verify.version", "pass",
                      f"{len(features)} 篇 verify-crew 适用版本均为 {version}")

    def check_history_pickup(self) -> Result:
        """T195：72h 内最新接手首报（带 handoff_read_bytes）须引用历史查询。"""
        config = self.config() or {}
        policy = config.get("history")
        if isinstance(policy, dict) and policy.get("pickupWarn") is False:
            return Result("history.pickup", "skip",
                          "已配置关闭（history.pickupWarn=false）")
        crew = self.crew()
        if crew is None:
            return Result("history.pickup", "skip", "crew 运行时目录不可用")
        inbox = crew / "inbox"
        if not inbox.is_dir():
            return Result("history.pickup", "pass", "无回执目录，跳过首报历史检查")
        handoffs: list[tuple[float, Path, dict]] = []
        for path in inbox.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                mtime = path.stat().st_mtime
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and "handoff_read_bytes" in data:
                handoffs.append((mtime, path, data))
        if not handoffs:
            return Result("history.pickup", "pass", "无接手首报回执，跳过")
        mtime, path, data = max(handoffs, key=lambda item: item[0])
        if time.time() - mtime > HISTORY_RECEIPT_WINDOW_SECONDS:
            return Result("history.pickup", "pass",
                          f"最近接手首报已超 72h（{path.name}），不回溯告警")
        text = " ".join(
            json.dumps(data.get(key, ""), ensure_ascii=False)
            for key in ("summary", "findings", "evidence"))
        if HISTORY_REF_RE.search(text):
            return Result("history.pickup", "pass",
                          f"接手首报已引用历史（{path.name}）")
        return Result(
            "history.pickup", "warn",
            f"接手首报未见历史引用（{path.name}）",
            next="先跑 `crew read history <关键词>`，"
                 "把 commit/工单/回执指针写进首报；不需要时配置 "
                 "history.pickupWarn=false")

    def check_evidence_budget(self) -> Result:
        """S9-E：`.planning/**/evidence/` 下单文件 >64KB → warn（聚合一条）。"""
        planning = self.root / ".planning"
        if not planning.is_dir():
            return Result("evidence.budget", "skip", "无 .planning")
        offenders: list[tuple[str, int]] = []
        for evidence_dir in planning.rglob("evidence"):
            if not evidence_dir.is_dir():
                continue
            for path in evidence_dir.rglob("*"):
                if not path.is_file():
                    continue
                size = path.stat().st_size
                if size > EVIDENCE_FILE_WARN_BYTES:
                    offenders.append((path.relative_to(self.root).as_posix(), size))
        if offenders:
            offenders.sort(key=lambda item: -item[1])
            sample = "、".join(f"{rel} {size // 1024}KB" for rel, size in offenders[:3])
            return Result("evidence.budget", "warn",
                          f"{len(offenders)} 个 evidence 文件 >64KB：{sample}"
                          + ("…" if len(offenders) > 3 else ""),
                          next="历史大日志建议摘要化/归档；新切片按 S3 口径不强制落盘")
        return Result("evidence.budget", "pass", "evidence 单文件均 ≤64KB")

    def check_evidence_format(self) -> Result:
        """W2：`.planning/**/evidence/*.{md,txt}` 缺结论头四段 → warn（不阻断）。"""
        planning = self.root / ".planning"
        if not planning.is_dir():
            return Result("evidence.format", "skip", "无 .planning")
        files: list[Path] = []
        for evidence_dir in planning.rglob("evidence"):
            if not evidence_dir.is_dir():
                continue
            files.extend(path for path in evidence_dir.rglob("*")
                         if path.is_file() and path.suffix in (".md", ".txt"))
        if not files:
            return Result("evidence.format", "pass", "无证据文件")
        offenders: list[str] = []
        for path in sorted(files):
            missing = receipt_gate.evidence_header_missing(read_text(path) or "")
            if missing:
                offenders.append(
                    f"{path.relative_to(self.root).as_posix()} 缺 {'/'.join(missing)}")
        if offenders:
            shown = "；".join(offenders[:3])
            return Result("evidence.format", "warn",
                          f"{len(offenders)} 个证据文件缺结论头：{shown}"
                          + ("…" if len(offenders) > 3 else ""),
                          evidence={"count": len(offenders)},
                          next=EVIDENCE_FORMAT_NEXT)
        return Result("evidence.format", "pass",
                      f"{len(files)} 个证据文件头部齐全")

    def check_receipt_gate(self) -> Result:  # noqa: C901, PLR0912
        """W2：receiptGate 可识别 + 模板含新字段 + guard/parser 同版本安装。"""
        config = self.config() or {}
        gate = config.get("receiptGate")
        if not isinstance(gate, dict):
            return Result(
                "receipt.gate", "skip", "未配置 receiptGate",
                next="按设计 v0.7 §3.10 在 .crew/orchestration.json 补 receiptGate")
        problems: list[str] = []
        warnings: list[str] = []
        mode = gate.get("mode")
        if mode is not None and mode not in RECEIPT_GATE_MODES:
            problems.append(f"receiptGate.mode 非法：{mode!r}")
        version = gate.get("templateVersion")
        if version is not None and not (
                isinstance(version, str) and VERSION_FORMAT_RE.match(version)):
            problems.append(f"templateVersion 非法：{version!r}")
        started = gate.get("warnStartedAt")
        if started is not None and not (
                isinstance(started, str) and DATE_FORMAT_RE.match(started)):
            problems.append(f"warnStartedAt 非法：{started!r}")
        skill_root = self.skill_root()
        templates = skill_root / "templates/agents" if skill_root else None
        markers = False
        if templates is not None and templates.is_dir():
            for path in templates.rglob("*.md"):
                text = read_text(path) or ""
                if all(field in text for field in RECEIPT_TEMPLATE_FIELDS):
                    markers = True
                    break
        if not markers and skill_root is not None:
            doc = skill_root / RECEIPT_DOC_FILE
            text = read_text(doc) if doc.is_file() else ""
            markers = all(field in text for field in RECEIPT_DOC_FIELDS)
        if mode in ("warn", "enforce") and not markers:
            warnings.append(
                "回执字段文档缺失（templates/agents 无 --ref/--completion/--kind"
                f" 且 {RECEIPT_DOC_FILE} 未含 {'/'.join(RECEIPT_DOC_FIELDS)}）")
        guard_text = read_text(self.root / GUARD_SCRIPT) or ""
        if "import backlog_doc" in guard_text:
            registered = {str(entry.get("path"))
                          for entry in self.manifest_entries("file")}
            if not (self.root / PARSER_SCRIPT).is_file():
                problems.append(f"guard 依赖解析器但缺 {PARSER_SCRIPT}")
            if GUARD_SCRIPT not in registered:
                problems.append(f"manifest 未登记 {GUARD_SCRIPT}")
            if PARSER_SCRIPT not in registered:
                problems.append(f"manifest 未登记 {PARSER_SCRIPT}")
        if problems:
            return Result("receipt.gate", "fail", "；".join(problems),
                          next="guard 与 backlog_doc 必须同版本安装并登记 manifest"
                               "（设计 v0.7 §9）；模板未同步时先升级模板再启用闸门")
        if warnings:
            return Result("receipt.gate", "warn", "；".join(warnings),
                          next="升级角色模板到 templateVersion 后再启用闸门")
        return Result("receipt.gate", "pass",
                      f"receiptGate 可识别（mode={mode or '未设'}，"
                      f"templateVersion={version or '未设'}）；guard/parser 已同装")

    def check_config_paths(self) -> Result:  # noqa: C901, PLR0912
        config = self.config()
        if config is None:
            return Result("config.paths", "fail", self._config_error)
        problems: list[str] = []
        warns: list[str] = []
        skill_root = self.skill_root()
        if not skill_root or not skill_root.is_dir():
            problems.append(f"项目技能目录不存在：{skill_root}（运行 crew init/upgrade）")
        hooks = config.get("hooks") if isinstance(config.get("hooks"), dict) else {}
        paths = hooks.get("paths") if isinstance(hooks.get("paths"), dict) else {}
        topology = paths.get("topology") or "docs/orchestration/topology.md"
        topology_path = self.root / str(topology)
        if not topology_path.is_file():
            if paths.get("topology"):
                problems.append(f"paths.topology 不存在：{topology}")
            else:
                warns.append(f"默认 topology 不存在：{topology}")
        elif not is_inside(topology_path, self.root) or ".git" in topology_path.parts:
            problems.append(f"paths.topology 越界：{topology}")
        ext = paths.get("projectExt")
        if ext:
            ext_path = self.root / str(ext)
            if not ext_path.is_dir():
                problems.append(f"paths.projectExt 不存在：{ext}")
        portfolio = self.root / str(config.get("portfolioDir") or ".planning/portfolio")
        if not portfolio.is_dir():
            problems.append(f"portfolioDir 不存在：{portfolio}")
        board = config.get("board") if isinstance(config.get("board"), dict) else {}
        board_path = board.get("path")
        if board_path:
            target = self.root / str(board_path)
            if not is_inside(target, self.root):
                problems.append(f"board.path 越界：{board_path}")
            elif not target.parent.is_dir():
                problems.append(f"board.path 父目录不存在：{target.parent}")
        data_dir = self.root / str(config.get("dataDir") or "data/raw/")
        if not data_dir.is_dir():
            warns.append(f"dataDir 不存在：{data_dir}")
        if problems:
            return Result("config.paths", "fail", "；".join(problems))
        if warns:
            return Result("config.paths", "warn", "；".join(warns))
        return Result("config.paths", "pass", "配置路径合法")

    def check_config_identity(self) -> Result:
        config = self.config()
        if config is None:
            return Result("config.identity", "fail", self._config_error)
        problems: list[str] = []
        warns: list[str] = []
        project_id = config.get("projectId")
        manifest = self.manifest() or {}
        if manifest.get("projectId") and manifest.get("projectId") != project_id:
            problems.append(f"projectId 与 manifest 不一致：{project_id} vs {manifest.get('projectId')}")  # noqa: E501
        helm = config.get("helm") if isinstance(config.get("helm"), dict) else {}
        name = helm.get("agentName")
        if name:
            if not dispatch_lib.INSTANCE_NAME_RE.match(str(name)):
                problems.append(f"helm.agentName 非法：{name!r}")
            elif not str(name).startswith(f"{project_id}-"):
                warns.append(f"helm.agentName 未命名空间化：{name}")
        if problems:
            return Result("config.identity", "fail", "；".join(problems))
        if warns:
            return Result("config.identity", "warn", "；".join(warns))
        return Result("config.identity", "pass", f"projectId={project_id}")

    def check_config_git_clean(self) -> Result:
        """编排配置未提交告警（FB-063）：只提醒不阻断，发布判定以 fail=0 为准。

        `orchestration.json`/`docs/crew/manifest.json` 有未提交/未跟踪改动 → warn
        （未提交配置暴露在破坏性 git 操作下的丢失风险）；干净 → pass；非 git 仓
        或 git 不可用 → skip。`--strict` 下 warn 仍按既有语义计入 rc=1。
        """
        watched = (".crew/orchestration.json", "docs/crew/manifest.json")
        rc, stdout, stderr = self._run_cli(
            ["git", "-C", str(self.root), "status", "--porcelain", "--", *watched])
        if rc != 0:
            return Result("config.git_clean", "skip",
                          f"非 git 项目或 git 不可用（rc={rc}）：{stderr.strip()[:120]}")
        dirty = [line.strip() for line in stdout.splitlines() if line.strip()]
        if dirty:
            summary = "；".join(dirty[:6]) + ("…" if len(dirty) > 6 else "")
            return Result(
                "config.git_clean", "warn",
                f"编排配置未提交 {len(dirty)} 项：{summary}",
                next=f"git add {' '.join(watched)} && git commit（或先跑 "
                     "release-check --snapshot-dir 固定快照再处置）")
        return Result("config.git_clean", "pass",
                      f"{len(watched)} 项编排配置无未提交改动（{'、'.join(watched)}）")
