"""doctor E：角色定义与组合检查。"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

from ... import dispatch as dispatch_lib
from .common import (
    AGENT_BACKENDS,
    AGENTS_BLOCK_MAX_BYTES,
    AGENTS_COMMAND_NEXT,
    AGENTS_CONFIG_NEXT,
    BACKEND_COMMANDS,
    CONTEXT_BASELINE_MAX_BYTES,
    CONTEXT_BASELINE_NEXT,
    CONTEXT_DOC_MAX_BYTES,
    CORE_IDS,
    ROLE_COMPOSED_HEADROOM_BYTES,
    ROLE_COMPOSED_HELM_FIRSTMATE_MAX,
    ROLE_COMPOSED_MAX_BYTES,
    ROLE_OVERLAY_HELM_FIRSTMATE_MAX,
    ROLE_OVERLAY_OTHER_MAX,
    Result,
    _run_plan_status,
    block_body,
    is_inside,
    read_text,
    same_hash,
    sha256_bytes,
)
from .schema import (
    _agents_playbooks_problems,
    _agents_roles_problems,
    _agents_used_backends,
)


class RoleChecks:
    @staticmethod
    def _agents_entry_problems(prefix: str, entry: dict) -> list[str]:
        problems: list[str] = []
        backend = entry.get("backend")
        if backend not in AGENT_BACKENDS:
            problems.append(
                f"agents.{prefix}.backend 非法：{backend!r}"
                f"（应为 {'/'.join(AGENT_BACKENDS)}）")
        model = entry.get("model")
        if not isinstance(model, str):
            problems.append(f"agents.{prefix}.model 必须是字符串：{model!r}")
        elif model != "" and not model.strip():
            problems.append(f"agents.{prefix}.model 不得为空白字符串")
        return problems

    def check_agents_config(self) -> Result:  # noqa: C901, PLR0912
        """I：agents 角色→模型映射结构 + backend 命令存在性（命令缺失仅 warn）。"""
        config = self.config()
        if config is None:
            return Result("agents.config", "fail", self._config_error)
        agents = config.get("agents")
        if agents is None:
            return Result("agents.config", "skip",
                          "配置无 agents（存量项目按 init 默认回落；重跑 init --yes 可补齐）")
        if not isinstance(agents, dict):
            return Result("agents.config", "fail",
                          f"agents 必须是对象：{agents!r}", next=AGENTS_CONFIG_NEXT)
        problems: list[str] = []
        default = agents.get("default")
        roles = agents.get("roles")
        playbooks = agents.get("playbooks")
        if not isinstance(default, dict):
            problems.append("缺 agents.default 或不是对象")
            default = {}
        else:
            problems.extend(self._agents_entry_problems("default", default))
        if not isinstance(roles, dict):
            problems.append("缺 agents.roles 或不是对象")
            roles = {}
        else:
            problems.extend(_agents_roles_problems(roles, self._agents_entry_problems))
        if not isinstance(playbooks, dict):
            problems.append("缺 agents.playbooks 或不是对象")
            playbooks = {}
        else:
            problems.extend(_agents_playbooks_problems(
                playbooks, roles, self._agents_entry_problems))
        used_backends = _agents_used_backends(default, roles, playbooks)
        missing = sorted(
            f"{backend}（{BACKEND_COMMANDS[backend]}）"
            for backend in used_backends
            if shutil.which(BACKEND_COMMANDS[backend]) is None)
        if problems:
            detail = "；".join(problems[:20])
            if missing:
                detail += "；另缺命令：" + "、".join(missing)
            return Result("agents.config", "fail", detail, next=AGENTS_CONFIG_NEXT)
        summary = (f"default={default.get('backend')}；"
                   f"roles={len(roles)}；playbooks={len(playbooks)}")
        # 2.2.32/T76/S5：编排角色完备性——helm/firstmate 缺 roles 条目时起舵/大副
        # 静默落 default 模型（#88 同型配置事故）；warn 不阻断（与 start 硬拒手传
        # 同批交付，存量项目可显式接受 default 回落）。
        orchestration_missing = [
            role for role in ("helm", "firstmate") if role not in roles]
        if missing:
            return Result("agents.config", "warn",
                          summary + "；缺命令：" + "、".join(missing),
                          next=AGENTS_COMMAND_NEXT)
        if orchestration_missing:
            return Result("agents.config", "warn",
                          summary + "；编排角色缺 roles 条目："
                          + "、".join(orchestration_missing)
                          + "（将回落 agents.default；补 agents.roles.<role> 显式声明）")
        return Result("agents.config", "pass", summary)

    def check_role_frontmatter(self) -> Result:
        problems: list[str] = []
        entries = self.role_entries()
        for entry in entries:
            text = read_text(entry["path"])
            if text is None:
                problems.append(f"{entry['path'].name}: 不可读")
                continue
            frontmatter, _ = dispatch_lib.split_frontmatter(text)
            rel = entry["path"].relative_to(self.root).as_posix()
            if frontmatter is None:
                problems.append(f"{rel}: 缺 frontmatter")
                continue
            parsed = {"frontmatter": frontmatter, "rel_path": rel}
            problems.extend(dispatch_lib.validate_project_frontmatter(
                parsed, entry["id"], entry["runtime"], entry["custom"]))
            if entry["runtime"] == "opencode" and not entry["custom"]:
                parsed_full, error = self._parse_role(entry)
                if not error and self.skill_root():
                    descriptor = parsed_full.get("descriptor") or {}
                    extends = descriptor.get("extends")
                    base_role = extends[6:] if isinstance(extends, str) and extends.startswith("skill:") else None  # noqa: E501
                    base_path = (self.skill_root() / "templates/agents/opencode"
                                 / f"{base_role}.md")
                    base_text = read_text(base_path) if base_role else None
                    base_fm, _ = dispatch_lib.split_frontmatter(base_text or "")
                    base_mode = dispatch_lib.scalar(
                        (base_fm or {}).get("fields", {}).get("mode", ""))
                    mode = dispatch_lib.scalar(frontmatter["fields"].get("mode", ""))
                    if base_mode and mode and mode != base_mode:
                        problems.append(
                            f"{rel}: mode={mode!r} 必须等于基类 {base_mode!r}")
        if problems:
            return Result("role.frontmatter", "fail", "；".join(problems[:20]),
                          evidence={"roles": len(entries)})
        return Result("role.frontmatter", "pass", f"{len(entries)} 个项目角色 frontmatter 合法")

    def check_role_descriptor(self) -> Result:
        problems: list[str] = []
        entries = self.role_entries()
        for entry in entries:
            parsed, error = self._parse_role(entry)
            if error:
                problems.append(error)
                continue
            problems.extend(self._descriptor_errors(parsed))
        if problems:
            return Result("role.descriptor", "fail", "；".join(problems[:20]))
        return Result("role.descriptor", "pass", f"{len(entries)} 个描述符合法")

    def _filter_errors(self, errors: list[str], keywords: tuple[str, ...]) -> list[str]:
        return [error for error in errors if any(key in error for key in keywords)]

    def check_role_capability(self) -> Result:
        errors: list[str] = []
        for entry in self.role_entries():
            parsed, error = self._parse_role(entry)
            if error:
                continue
            errors.extend(self._filter_errors(self._descriptor_errors(parsed),
                                              ("capabilities", "capability")))
        if errors:
            return Result("role.capability", "fail", "；".join(errors[:20]))
        return Result("role.capability", "pass", "能力边界合法")

    def check_role_gates(self) -> Result:
        errors: list[str] = []
        for entry in self.role_entries():
            parsed, error = self._parse_role(entry)
            if error:
                continue
            errors.extend(self._filter_errors(
                self._descriptor_errors(parsed),
                ("gate", "第二派单入口"),
            ))
        if errors:
            return Result("role.gates", "fail", "；".join(errors[:20]))
        return Result("role.gates", "pass", "gates 声明合法（兼容 id；base ∪ appendGates）")

    def check_role_inherit(self) -> Result:
        problems: list[str] = []
        warns: list[str] = []
        expected_edits = 0
        seen: dict[tuple[str, str], str] = {}
        manifest_entries = {entry.get("path") for entry in self.manifest_entries("file")}
        stubs = {stub.get("path"): stub for stub in (self.manifest() or {}).get("roleStubs", [])
                 if isinstance(stub, dict)}
        for entry in self.role_entries():
            rel = entry["path"].relative_to(self.root).as_posix()
            key = (entry.get("runtime") or "any", entry["id"])
            if (entry["id"]) in {k[1] for k in seen}:
                prior = next(v for k, v in seen.items() if k[1] == entry["id"])
                problems.append(f"{rel} 与 {prior} 重复同一逻辑角色 {entry['id']}")
            seen[key] = rel
            if rel in manifest_entries:
                problems.append(f"{rel} 被列入受管 entries")
            parsed, error = self._parse_role(entry)
            if error:
                problems.append(error)
                continue
            errors = self._filter_errors(self._descriptor_errors(parsed),
                                         ("extends", "managed", "基类"))
            problems.extend(errors)
            stub = stubs.get(rel)
            if stub and stub.get("sha256") and not same_hash(
                    stub.get("sha256"), sha256_bytes(entry["path"].read_bytes())):
                if stub.get("managed") is False:
                    expected_edits += 1
                else:
                    warns.append(f"{rel} 项目已编辑（project-modified）")
        if problems:
            return Result("role.inherit", "fail", "；".join(problems[:20]))
        if warns:
            return Result("role.inherit", "warn", "；".join(warns))
        detail = f"{len(seen)} 个角色继承关系合法"
        if expected_edits:
            detail += (f"；{expected_edits} 个 managed:false 覆盖层有项目编辑（预期）")
        return Result("role.inherit", "pass", detail)

    def check_role_compose(self) -> Result:  # noqa: C901
        problems: list[str] = []
        entries = self.role_entries()
        for entry in entries:
            parsed, error = self._parse_role(entry)
            if error:
                problems.append(error)
                continue
            descriptor = parsed.get("descriptor") or {}
            role_id = descriptor.get("id") or entry["id"]
            for runtime in ("qoder", "opencode", "claude"):
                outcome = dispatch_lib.build_compose(self.root, str(role_id), runtime)
                report = outcome.report
                if not outcome.ok:
                    problems.extend(f"{role_id}/{runtime}: {item}" for item in outcome.errors)
                    continue
                if report["unresolvedTokens"]:
                    problems.append(f"{role_id}/{runtime}: unresolvedTokens={report['unresolvedTokens']}")  # noqa: E501
                if report["residualSkillRootTokens"]:
                    problems.append(f"{role_id}/{runtime}: residualSkillRootTokens={report['residualSkillRootTokens']}")  # noqa: E501
                if report["protectedHeadingConflicts"]:
                    problems.append(f"{role_id}/{runtime}: 受保护标题冲突 {report['protectedHeadingConflicts']}")  # noqa: E501
                if not report["basePointersPresent"]:
                    problems.append(f"{role_id}/{runtime}: basePointersPresent=false")
                if not report["composedSha256"]:
                    problems.append(f"{role_id}/{runtime}: 缺 composedSha256")

        if problems:
            return Result("role.compose", "fail", "；".join(problems[:20]),
                          evidence={"roles": len(entries)})
        return Result("role.compose", "pass", f"{len(entries)} 个角色组合通过（append-only，无残留 token）")  # noqa: E501

    # ---------- H2/H3 上下文预算（非阻断 warn） ----------

    def _qoder_overlay_entries(self) -> list[dict]:
        return list(self.role_entries())

    def _composed_role_sizes(
            self, entries: list[dict]) -> tuple[list[tuple[str, int]], list[str]]:
        sizes: list[tuple[str, int]] = []
        errors: list[str] = []
        for entry in entries:
            parsed, error = self._parse_role(entry)
            if error:
                errors.append(f"{entry['id']}: {error}")
                continue
            descriptor = parsed.get("descriptor") or {}
            role_id = str(descriptor.get("id") or entry["id"])
            best: int | None = None
            for runtime in ("qoder", "opencode", "claude"):
                outcome = dispatch_lib.build_compose(self.root, role_id, runtime)
                if not outcome.ok:
                    continue
                size = outcome.composed_body_bytes
                best = size if best is None else max(best, size)
            if best is None:
                errors.append(f"{role_id}: 组合失败")
                continue
            sizes.append((role_id, best))
        return sizes, errors

    def check_role_overlay_budget(self) -> Result:
        """H2（S8/S9/T182/T265）：覆盖层超限或组合产物超线 → warn，提示瘦身。

        阈值：helm/firstmate 覆盖层 1.5KB、其他 1KB；组合产物 10KB（helm/firstmate
        另留 100B 余量 → 10140B）；三栈同规则。
        覆盖层只写增量，规则正文留技能源 `references/`。
        """
        entries = self.role_entries()
        if not entries:
            return Result("role.overlay_budget", "skip", "无项目角色覆盖层")
        overlays: list[tuple[str, str, int, int]] = []
        for entry in entries:
            rel = entry["path"].relative_to(self.root).as_posix()
            # T252：单份角色源 runtime 为 None，标签按 runtime 无关显示 any。
            runtime = entry.get("runtime") or "any"
            role = str(entry["id"])
            limit = (ROLE_OVERLAY_HELM_FIRSTMATE_MAX
                     if role in ("helm", "firstmate") else ROLE_OVERLAY_OTHER_MAX)
            overlays.append((rel, f"{runtime}/{role}", entry["path"].stat().st_size, limit))
        composed, compose_errors = self._composed_role_sizes(entries)

        def composed_limit(role: str) -> int:
            if role in ("helm", "firstmate"):
                return ROLE_COMPOSED_HELM_FIRSTMATE_MAX
            return ROLE_COMPOSED_MAX_BYTES

        triggers = [f"{rel} {size}B > {limit}B（{label}）"
                    for rel, label, size, limit in overlays if size > limit]
        triggers += [f"组合产物 {role} {size}B > {composed_limit(role)}B"
                     for role, size in composed if size > composed_limit(role)]
        detail = (
            "覆盖层：" + "、".join(f"{rel} {size}B" for rel, _, size, _ in overlays)
            + "；组合产物：" + ("、".join(f"{role} {size}B" for role, size in composed)
                                or "不可用")
            + f"；阈值：helm/firstmate {ROLE_OVERLAY_HELM_FIRSTMATE_MAX}B、"
              f"其他 {ROLE_OVERLAY_OTHER_MAX}B、组合产物 {ROLE_COMPOSED_MAX_BYTES}B"
              f"（helm/firstmate ≤{ROLE_COMPOSED_HELM_FIRSTMATE_MAX}B，"
              f"留 {ROLE_COMPOSED_HEADROOM_BYTES}B 余量）"
              f"（口径＝组合正文，不含 frontmatter）"
        )
        if compose_errors:
            detail += "；组合异常：" + "；".join(compose_errors[:5]) + "（由 role.compose 负责）"
        if triggers:
            return Result("role.overlay_budget", "warn",
                          detail + "；触发：" + "、".join(triggers),
                          evidence={"overlays": {rel: size for rel, _, size, _ in overlays},
                                    "composed": dict(composed),
                                    "metric": "composed_body_utf8"},
                          next="覆盖层只保留项目增量（规则正文留技能源 references/），"
                               "迁移按 `templates/playbooks/role-context-slimming.md`；"
                               "项目独有扩展迁入 docs/crew/project-ext/role-ext.md")
        return Result("role.overlay_budget", "pass", detail)

    def _handover_required_bytes(self) -> tuple[int | None, str]:
        """跑技能自带 plan-status.py --handover，解析「本次必读字节」；不可用返回 None+原因。
        portfolio 目录按配置 portfolioDir（缺省 .planning/portfolio），不硬编码。"""
        config = self.config() or {}
        pdir = str(config.get("portfolioDir") or ".planning/portfolio").rstrip("/")
        if not (self.root / pdir).is_dir():
            return None, f"无 {pdir}"
        rc, stdout, stderr = _run_plan_status(
            ["--handover", "--root", str(self.root)], timeout=60)
        if rc != 0:
            return None, f"plan-status --handover 失败 rc={rc}：{stderr.strip()[:120]}"
        match = re.search(r"本次必读字节：(\d+)", stdout)
        if not match:
            return None, "plan-status --handover 输出无「本次必读字节」字段"
        return int(match.group(1)), ""

    def check_context_baseline(self) -> Result:
        """H3：角色组合（取最大）+ AGENTS + CONTEXT + 交接必读估算 >60KB → warn。"""
        overlays = self._qoder_overlay_entries()
        composed, compose_errors = self._composed_role_sizes(overlays)
        top_role, composed_bytes = max(composed, key=lambda item: item[1]) if composed else ("", 0)

        agents_path = self.root / "AGENTS.md"
        agents_bytes = agents_path.stat().st_size if agents_path.is_file() else 0
        block_text, block_errors = block_body(read_text(agents_path) or ""); block_bytes = len(block_text.encode("utf-8")) if block_text is not None and not block_errors else 0  # noqa: E702, E501
        config = self.config() or {}
        doc_names = config.get("docNames") if isinstance(config.get("docNames"), dict) else {}
        context_rel = str(doc_names.get("context") or "CONTEXT.md")
        context_path = self.root / context_rel
        context_bytes = context_path.stat().st_size if context_path.is_file() else 0

        handover_bytes, handover_note = self._handover_required_bytes()
        if not any((composed_bytes, agents_bytes, context_bytes)) and handover_bytes is None:
            return Result("context.baseline", "skip",
                          "无 AGENTS/CONTEXT/角色组合/portfolio，无法估算基线")
        handover_part = handover_bytes or 0
        total = composed_bytes + agents_bytes + context_bytes + handover_part
        detail = (f"角色组合 {composed_bytes}B（{top_role or '不可用'}）/ AGENTS {agents_bytes}B（受管块 {block_bytes}B）/ "  # noqa: E501
                  f"CONTEXT {context_bytes}B / 交接必读 {handover_part}B{'（不可用）' if handover_bytes is None else ''}；"  # noqa: E501
                  f"合计 {total}B；阈值 >{CONTEXT_BASELINE_MAX_BYTES}B")
        if handover_note:
            detail += f"；交接必读说明：{handover_note}"
        if compose_errors:
            detail += "；组合异常：" + "；".join(compose_errors[:5]) + "（由 role.compose 负责）"
        triggers = [msg for flag, msg in ((context_bytes > CONTEXT_DOC_MAX_BYTES, f"CONTEXT {context_bytes}B > {CONTEXT_DOC_MAX_BYTES}B"), (block_bytes > AGENTS_BLOCK_MAX_BYTES, f"AGENTS 受管块 {block_bytes}B > {AGENTS_BLOCK_MAX_BYTES}B"), (total > CONTEXT_BASELINE_MAX_BYTES, f"合计 {total}B > {CONTEXT_BASELINE_MAX_BYTES}B")) if flag]  # noqa: E501
        evidence = {"composedBytes": composed_bytes, "composedRole": top_role, "agentsBytes": agents_bytes, "agentsBlockBytes": block_bytes, "contextBytes": context_bytes, "handoverBytes": handover_part, "totalBytes": total}  # noqa: E501
        if triggers:
            return Result("context.baseline", "warn", detail + "；触发：" + "、".join(triggers),
                          evidence=evidence, next=CONTEXT_BASELINE_NEXT)
        return Result("context.baseline", "pass", detail, evidence=evidence)

    def check_role_composed(self) -> Result:
        """T249：不生成 runtime 目录组合产物；校验 `.crew/agents` 单份角色与旧残留。"""
        legacy = self.legacy_role_files()
        if legacy:
            return Result(
                "role.composed", "fail",
                "旧 runtime 角色文件残留：" + "、".join(legacy[:8])
                + f"（共 {len(legacy)} 个）；迁移：python3 scripts/init.py --yes",
            )
        entries = self.role_entries()
        return Result(
            "role.composed", "pass",
            f"{len(entries)} 个单份角色源（.crew/agents，无 runtime 目录组合产物）",
        )

    def check_role_delivery(self) -> Result:  # noqa: C901, PLR0912, PLR0915
        crew = self.crew()
        if crew is None:
            return Result("role.delivery", "env", self._crew_error)
        log = crew / "agent-log.jsonl"
        if not log.is_file():
            return Result("role.delivery", "skip", "无 start 记录（agent-log 不存在）")
        rows: list[dict] = []
        for line_no, line in enumerate((read_text(log) or "").splitlines(), 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                return Result("role.delivery", "fail", f"agent-log:{line_no} JSON 非法")
            if isinstance(row, dict):
                rows.append(row)
        starts = [row for row in rows if row.get("action") == "start"]
        if not starts:
            return Result("role.delivery", "skip", "无 start 记录")
        row = starts[-1]
        problems: list[str] = []
        if row.get("delivery") not in ("composed-agent", "single-role", "inline-role"):
            problems.append(f"delivery 非法：{row.get('delivery')!r}")
        if not row.get("composedSha256"):
            problems.append("缺 composedSha256")
        # T242：启动不再写 <crew>/compose/<run-id>/ 快照；新记录无 composePath
        # 属正常。历史记录若带 composePath/promptPath 也不再要求其仍存在
        # （清理/归档后不得误报）；仅当历史 composePath 显式指向错误位置时才报。
        compose_path = row.get("composePath")
        if compose_path:
            path = Path(str(compose_path))
            compose_root = crew / "compose"
            if not is_inside(path, compose_root):
                problems.append(f"composePath 不在 {compose_root}：{compose_path}")
        if row.get("delivery") in ("composed-agent", "single-role", "inline-role"):
            composed = row.get("composedPath") or row.get("roleFile")
            if not composed:
                problems.append("缺角色文件路径（composedPath/roleFile）")
            else:
                composed_path = Path(str(composed))
                if not composed_path.is_absolute():
                    composed_path = self.root / composed_path
                allowed = (is_inside(composed_path, self.root / ".crew/agents")
                           or is_inside(composed_path, crew / "compose")
                           or is_inside(composed_path, self.root / ".qoder/agents/crew")
                           or is_inside(composed_path, self.root / ".opencode/agent")
                           or is_inside(composed_path, self.root / ".claude/agents"))
                if not allowed:
                    problems.append(f"角色文件路径位置非法：{composed}")
                elif row.get("delivery") != "composed-agent" and not composed_path.is_file():
                    problems.append(f"角色文件不存在：{composed}")
        role_id, runtime = row.get("role"), row.get("runtime")
        if role_id and runtime and row.get("delivery") in ("single-role", "inline-role"):
            outcome = dispatch_lib.build_compose(self.root, str(role_id), str(runtime))
            if outcome.ok and row.get("composedSha256") != outcome.report["composedSha256"]:
                # T249：升级/角色扩展示意更新后，历史 start 记录 hash 自然过期；
                # 仅当基类/项目角色文件不晚于该次启动时才判异常（下次启动生效）。
                stale_after_upgrade = False
                try:
                    from datetime import datetime
                    started = datetime.fromisoformat(
                        str(row.get("ts") or "").replace("Z", "+00:00")).timestamp()
                    mtimes = [p.stat().st_mtime for p in (outcome.base_path, outcome.role_path)
                              if p is not None and Path(p).is_file()]
                    stale_after_upgrade = bool(mtimes) and max(mtimes) > started
                except (ValueError, OSError):
                    stale_after_upgrade = False
                if not stale_after_upgrade:
                    problems.append(
                        "agent-log composedSha256 与当前 compose 报告不一致 "
                        f"({row.get('composedSha256')} vs {outcome.report['composedSha256']})"
                    )
        if problems:
            return Result("role.delivery", "fail", "；".join(problems[:20]),
                          evidence={"agentLog": str(log)})
        return Result("role.delivery", "pass",
                      f"最近 start({row.get('agent')}) 交付可复核")

    def check_role_names(self) -> Result:
        problems: list[str] = []
        seen: dict[str, str] = {}
        for entry in self.role_entries():
            rel = entry["path"].relative_to(self.root).as_posix()
            role_id = entry["id"]
            if role_id in seen:
                problems.append(f"重复逻辑 id {role_id}（{seen[role_id]} / {rel}）")
            seen[role_id] = rel
            if entry["custom"] and role_id in CORE_IDS:
                problems.append(f"自定义角色与核心角色同名：{rel}")
        if problems:
            return Result("role.names", "fail", "；".join(problems[:20]))
        return Result("role.names", "pass", "角色 id 唯一（.crew/agents 单份）")

    def _run_cli(self, argv: list[str], timeout: int = 30) -> tuple[int, str, str]:
        try:
            proc = subprocess.run(argv, capture_output=True, text=True,  # noqa: S603
                                  cwd=str(self.root), timeout=timeout, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 127, "", str(exc)
        return proc.returncode, proc.stdout, proc.stderr

    def check_role_discovery_qoder(self) -> Result:
        nested = self.nested_role_files()
        if nested:
            return Result("role.discovery.qoder", "fail",
                          f"非规范落点：{[p.relative_to(self.root).as_posix() for p in nested]}")
        legacy = [rel for rel in self.legacy_role_files() if rel.startswith(".qoder/")]
        if legacy:
            return Result("role.discovery.qoder", "fail",
                          "旧 Qoder 角色文件残留：" + "、".join(legacy[:5])
                          + "；迁移：python3 scripts/init.py --yes")
        return Result("role.discovery.qoder", "pass",
                      "角色源统一在 .crew/agents，不依赖 Qoder 注册文件")

    def check_role_discovery_opencode(self) -> Result:
        nested = self.nested_role_files()
        if nested:
            return Result("role.discovery.opencode", "fail",
                          "非规范落点："
                          f"{[p.relative_to(self.root).as_posix() for p in nested]}")
        legacy = [rel for rel in self.legacy_role_files() if rel.startswith(".opencode/")]
        if legacy:
            return Result("role.discovery.opencode", "fail",
                          "旧 opencode 角色文件残留：" + "、".join(legacy[:5])
                          + "；迁移：python3 scripts/init.py --yes")
        return Result("role.discovery.opencode", "pass",
                      "角色源统一在 .crew/agents；opencode 仅运行时注册 shim（.crew/runtime）")

    def check_role_discovery_claude(self) -> Result:
        """claude 栈不再使用 `.claude/agents` 角色文件。"""
        nested = self.nested_role_files()
        if nested:
            return Result("role.discovery.claude", "fail",
                          "非规范落点："
                          f"{[p.relative_to(self.root).as_posix() for p in nested]}")
        legacy = [rel for rel in self.legacy_role_files() if rel.startswith(".claude/")]
        if legacy:
            return Result("role.discovery.claude", "fail",
                          "旧 claude 角色文件残留：" + "、".join(legacy[:5])
                          + "；迁移：python3 scripts/init.py --yes")
        return Result("role.discovery.claude", "pass",
                      "角色源统一在 .crew/agents，不依赖 .claude/agents 角色文件")

    def check_role_progress_guard(self) -> Result:
        """T249 补充：角色文件不得教 agent 用 Read/Edit/grep/sed 直接读写 progress.md。"""
        pattern = re.compile(
            r"(?:\b(?:Read|Edit|grep|sed|cat|head|tail)\b[^\n`]{0,60}progress\.md)"
            r"|(?:(?:直接|手工)(?:读|写|编辑)[^\n`]{0,12}progress\.md)")
        hits: list[str] = []
        for entry in self.role_entries():
            rel = entry["path"].relative_to(self.root).as_posix()
            text = read_text(entry["path"]) or ""
            for lineno, line in enumerate(text.splitlines(), 1):
                if "禁止" in line or "禁" in line.split("progress.md")[0][-20:]:
                    continue
                if pattern.search(line):
                    hits.append(f"{rel}:{lineno}")
        if hits:
            return Result(
                "role.progress_guard", "fail",
                f"{len(hits)} 处直接读写 progress.md 指引：{'、'.join(hits[:8])}",
                next=("progress 是 Captain 面：读取走 crew-ops.py progress tail / "
                      "plan-status.py --brief，写入走 crew-ops.py progress append；"
                      "见 references/role-extension.md"),
            )
        return Result("role.progress_guard", "pass", "角色文件无直接读写 progress.md 指引")

    def check_role_legacy_layout(self) -> Result:
        """T249：检查旧 `.git/crew`、旧 `.planning/orchestration.json`、runtime 角色文件残留。"""
        problems: list[str] = []
        legacy_roles = self.legacy_role_files()
        if legacy_roles:
            problems.append(
                f"旧 runtime 角色文件 {len(legacy_roles)} 个（如 {legacy_roles[0]}）")
        legacy_cfg = self.root / ".planning/orchestration.json"
        new_cfg = self.root / ".crew/orchestration.json"
        if legacy_cfg.is_file():
            problems.append("配置仍在旧路径 .planning/orchestration.json")
        if not new_cfg.is_file():
            problems.append("缺少新配置路径 .crew/orchestration.json")
        legacy_runtime = self.root / ".git/crew"
        if legacy_runtime.exists():
            problems.append("旧运行状态目录 .git/crew 残留（应迁移到 .crew/runtime）")
        if problems:
            return Result(
                "role.legacy_layout", "fail",
                "；".join(problems[:10]),
                next=("迁移：python3 scripts/upgrade.py --apply --confirm "
                      "（或 python3 scripts/init.py --yes）；旧 .git/crew → .crew/runtime，"
                      "旧 runtime 角色文件清理；说明见 references/role-extension.md"),
            )
        return Result("role.legacy_layout", "pass", "无旧布局残留（.crew 统一布局）")
