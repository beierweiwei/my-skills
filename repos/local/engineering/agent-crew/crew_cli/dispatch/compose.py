"""角色组合（compose）：基类 + 项目角色渲染、校验与 ComposeOutcome。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from ..core.template_include import IncludeError, expand_includes
from . import role_base  # noqa: F401  # 对外暴露单一真源模块
from .base import (
    CORE_ROLES,
    OVERLAY_SEPARATOR,
    QODER_BASE_FIELDS,
    RESIDUAL_TOKEN_RE,
    DispatchError,
    load_config,
    parse_headings,
    parse_list,
    render_tokens,
    resolve_skill_root,
    scalar,
    sha256_bytes,
    sha256_file,
    split_frontmatter,
    token_context,
)
from .role_base import OPENCODE_MODE, base_role_text  # noqa: F401  # 对外暴露单一真源常量
from .roles import (
    locate_role,
    parse_project_role,
    validate_descriptor,
    validate_project_frontmatter,
)


@dataclass
class ComposeOutcome:
    report: dict
    root: Path | None = None
    rendered_base_body: str = ""
    rendered_overlay_body: str = ""
    composed_body: str = ""
    base_frontmatter: dict | None = None
    role_path: Path | None = None
    base_path: Path | None = None
    skill_root: Path | None = None
    runtime: str | None = None
    custom: bool = False
    role_id: str = ""
    base_role: str | None = None
    capabilities: list[str] = field(default_factory=list)
    gates: list[str] = field(default_factory=list)
    disallowed_tools: list[str] = field(default_factory=list)
    mode: str = ""
    project_mode: str = ""
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def composed_body_bytes(self) -> int:
        """组合产物体积唯一口径：运行时注入正文（UTF-8，不含 frontmatter）。"""
        return len(self.composed_body.encode("utf-8"))



def base_template_path(skill_root: Path, runtime: str, base_role: str) -> Path:
    """角色基类正文唯一来源：`templates/agents/_shared/<role>.body.md`。"""
    _ = runtime
    return skill_root / "templates" / "agents" / "_shared" / f"{base_role}.body.md"



def _compose_report_template(role_id: str, runtime: str | None) -> dict:
    return {
        "role": role_id,
        "runtime": runtime,
        "runtimeResolvedFrom": None,
        "baseSource": None,
        "baseSha256": None,
        "overlayPath": None,
        "overlaySha256": None,
        "composedSha256": None,
        "baseHeadings": [],
        "appendedHeadings": [],
        "duplicateHeadings": [],
        "protectedHeadingConflicts": [],
        "unresolvedTokens": [],
        "residualSkillRootTokens": [],
        "basePointersPresent": False,
        "delivery": None,
        "gates": [],
        "composedGates": [],
        "capabilities": [],
        "policySource": "base",
        "warnings": [],
        "errors": [],
    }



def _compose_fail(outcome: ComposeOutcome, message: str) -> None:
    outcome.errors.append(message)
    outcome.report["errors"] = outcome.errors



def _compose_prepare(outcome: ComposeOutcome, root: Path, role_id: str,
                     runtime: str | None) -> tuple[dict, dict, dict]:
    """阶段 1：配置、角色定位、项目 frontmatter 与 descriptor 校验。"""
    report = outcome.report
    config = load_config(root)
    resolved_runtime, custom, path, resolved_from = locate_role(
        root, role_id, runtime, config)
    outcome.runtime = resolved_runtime
    outcome.custom = custom
    outcome.role_path = path
    report["runtime"] = resolved_runtime
    report["runtimeResolvedFrom"] = resolved_from
    report["overlayPath"] = path.relative_to(root).as_posix()
    report["overlaySha256"] = sha256_file(path)
    report["delivery"] = "composed-agent"

    parsed = parse_project_role(root, path, resolved_runtime, custom)
    outcome.project_mode = scalar(parsed["frontmatter"]["fields"].get("mode", ""))
    errors = validate_project_frontmatter(parsed, role_id, resolved_runtime, custom)
    descriptor = parsed["descriptor"]
    extends = descriptor.get("extends")
    base_role = extends[6:] if isinstance(extends, str) and extends.startswith("skill:") else None
    base_gates = CORE_ROLES.get(base_role or "", {}).get("gates", [])
    info, descriptor_errors = validate_descriptor(parsed, config, base_gates)
    errors.extend(descriptor_errors)
    for message in errors:
        _compose_fail(outcome, message)
    outcome.base_role = info["base_role"]
    outcome.capabilities = info["capabilities"]
    outcome.gates = info["gates"]
    report["capabilities"] = info["capabilities"]
    report["gates"] = list(base_gates)
    report["composedGates"] = info["gates"]
    return config, parsed, info



def _compose_render_base(outcome: ComposeOutcome, config: dict, parsed: dict,  # noqa: PLR0913
                        info: dict, root: Path,
                        skill_root: Path | None) -> tuple[dict, bool]:
    """阶段 2：基类模板加载/校验/token 渲染；返回 (tokens, 是否提前结束)。"""
    report = outcome.report
    resolved_runtime = outcome.runtime
    custom = outcome.custom
    if info["base_role"] and info["base_role"] in CORE_ROLES:
        outcome.skill_root = skill_root or resolve_skill_root(root, config)
        base_path = base_template_path(
            outcome.skill_root, resolved_runtime, info["base_role"])
        if not base_path.is_file():
            _compose_fail(
                outcome,
                f"技能基类缺失：{base_path}（runtime={resolved_runtime}, "
                f"role={info['base_role']}）")
            return {}, True
        outcome.base_path = base_path
        report["baseSource"] = base_path.relative_to(outcome.skill_root).as_posix()
        report["baseSha256"] = sha256_file(base_path)
        base_text = base_role_text(
            resolved_runtime, info["base_role"],
            CORE_ROLES[info["base_role"]],
            base_path.read_text(encoding="utf-8"))
        base_fm, base_body = split_frontmatter(base_text)
        if base_fm is None:
            _compose_fail(outcome, f"技能基类缺 frontmatter：{base_path}")
            return {}, True
        outcome.base_frontmatter = base_fm
        outcome.mode = scalar(base_fm["fields"].get("mode", ""))
        if resolved_runtime == "opencode" and not custom:
            if not outcome.mode:
                _compose_fail(outcome, f"opencode 基类缺 mode：{base_path}")
        if resolved_runtime == "qoder":
            unsupported = sorted(set(base_fm["order"]) - QODER_BASE_FIELDS)
            if unsupported:
                _compose_fail(
                    outcome,
                    f"Qoder 基类 frontmatter 无法表达：{unsupported}；"
                    "只支持 name/description/disallowedTools（不静默忽略）")
            outcome.disallowed_tools = parse_list(base_fm, "disallowedTools")
        try:
            base_body = expand_includes(base_body, outcome.skill_root)
        except IncludeError as exc:
            _compose_fail(outcome, str(exc))
            return {}, True
        tokens = token_context(root, config, outcome.skill_root)
        outcome.rendered_base_body = render_tokens(base_body, tokens)
        outcome.rendered_overlay_body = render_tokens(parsed["overlay_body"], tokens)
    else:
        tokens = token_context(root, config, outcome.skill_root)
        outcome.rendered_overlay_body = render_tokens(parsed["overlay_body"], tokens)
    return tokens, False



def _compose_assemble(outcome: ComposeOutcome) -> None:
    """阶段 3：base + overlay append-only 组合与 hash。"""
    if outcome.rendered_overlay_body.strip():
        composed = (
            outcome.rendered_base_body.rstrip("\n")
            + OVERLAY_SEPARATOR
            + outcome.rendered_overlay_body.strip("\n")
            + "\n"
        )
    else:
        composed = outcome.rendered_base_body
        if composed and not composed.endswith("\n"):
            composed += "\n"
    outcome.composed_body = composed
    outcome.report["composedSha256"] = sha256_bytes(composed.encode("utf-8"))



def _compose_analyze_headings(outcome: ComposeOutcome, tokens: dict) -> None:
    """阶段 4：标题统计、受保护标题冲突与重复标题告警。"""
    report = outcome.report
    base_lines, base_headings = parse_headings(outcome.rendered_base_body)
    _, overlay_headings = parse_headings(outcome.rendered_overlay_body)
    report["baseHeadings"] = [title for _, _, title in base_headings]
    report["appendedHeadings"] = [title for _, _, title in overlay_headings]
    base_h2 = {title for _, level, title in base_headings if level >= 2}
    overlay_h2: list[str] = []
    for _, level, title in overlay_headings:
        if level >= 2 and title in base_h2 and title not in overlay_h2:
            overlay_h2.append(title)
    report["duplicateHeadings"] = overlay_h2

    # 受保护标题：`## 引用` 及含规则指针的基类 H2–H6
    protected: set[str] = set()
    pointer_values = (
        tokens.get("crew_rules", ""),
        tokens.get("crew_acceptance", ""),
    )
    for index, (line_no, level, title) in enumerate(base_headings):
        if level < 2:
            continue
        end = base_headings[index + 1][0] if index + 1 < len(base_headings) else len(base_lines)
        section = "\n".join(base_lines[line_no:end])
        if (
            title == "引用"
            or "{{crew_rules}}" in section
            or "{{crew_acceptance}}" in section
            or "{{skill_root}}" in section
            or any(value and value in section for value in pointer_values)
        ):
            protected.add(title)
    report["protectedHeadingConflicts"] = [
        title for title in overlay_h2 if title in protected
    ]
    for title in report["protectedHeadingConflicts"]:
        _compose_fail(
            outcome,
            f"受保护标题冲突：项目覆盖出现与基类同名的 `{title}`；"
            "请改用项目独有标题（如 `## 项目补充`），base 规则指针不可覆盖")
    report["warnings"] = [
        f"项目覆盖与基类重复标题（非受保护，WARN）：{title}；建议改用项目独有标题"
        for title in overlay_h2 if title not in protected
    ]



def _compose_check_tokens(outcome: ComposeOutcome, tokens: dict) -> None:
    """阶段 5：基类规则指针存在性与残留 token 校验。"""
    report = outcome.report
    rules_path = tokens.get("crew_rules", "")
    acceptance_path = tokens.get("crew_acceptance", "")
    report["basePointersPresent"] = bool(
        rules_path and acceptance_path
        and rules_path in outcome.rendered_base_body
        and acceptance_path in outcome.rendered_base_body
    )
    if not report["basePointersPresent"]:
        _compose_fail(outcome, "基类规则指针缺失：渲染后的 base 未包含 crew_rules/crew_acceptance 实际路径")  # noqa: E501

    unresolved = sorted(set(RESIDUAL_TOKEN_RE.findall(outcome.composed_body)))
    report["unresolvedTokens"] = unresolved
    if unresolved:
        _compose_fail(outcome, f"组合文本存在未解析 token：{unresolved}")
    report["residualSkillRootTokens"] = sorted(
        set(re.findall(r"\{\{skill_root\}\}", outcome.composed_body))
    )
    if report["residualSkillRootTokens"]:
        _compose_fail(
            outcome,
            f"组合文本残留 {{{{skill_root}}}}：{report['residualSkillRootTokens']}")



def build_compose(root: Path, role_id: str, runtime: str | None,
                  skill_root: Path | None = None) -> ComposeOutcome:
    """组合 dry-run：分阶段执行（S12b 拆分），输出/错误与拆分前逐字一致。"""
    report = _compose_report_template(role_id, runtime)
    outcome = ComposeOutcome(report=report, root=root, role_id=role_id,
                             runtime=runtime)
    try:
        config, parsed, info = _compose_prepare(outcome, root, role_id, runtime)
        tokens, stopped = _compose_render_base(
            outcome, config, parsed, info, root, skill_root)
        if stopped:
            return outcome
        _compose_assemble(outcome)
        _compose_analyze_headings(outcome, tokens)
        _compose_check_tokens(outcome, tokens)
    except DispatchError as exc:
        _compose_fail(outcome, str(exc))
    except OSError as exc:
        _compose_fail(outcome, f"读取失败：{exc}")
    report["errors"] = outcome.errors
    return outcome
