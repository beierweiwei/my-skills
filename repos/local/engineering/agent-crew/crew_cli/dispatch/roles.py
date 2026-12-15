"""角色定位、runtime 解析与项目角色描述符校验。"""

from __future__ import annotations

import json
from pathlib import Path

from .base import (
    CAPABILITIES,
    CORE_GATE_IDS,
    CORE_ROLES,
    DESCRIPTOR_FIELDS,
    DESCRIPTOR_RE,
    FORBIDDEN_CUSTOM_CAPS,
    PERMISSION_FIELDS,
    REGISTRY_REPAIR_HINT,
    ROLE_DIR_REL,
    ROLE_ID_RE,
    RUNTIMES,
    DispatchError,
    _as_dict,
    effective_runtime,
    load_config,
    scalar,
    split_frontmatter,
)
from .state import load_registry, registry_path


def role_file_path(root: Path, runtime: str | None, role_id: str, custom: bool) -> Path:
    """T249：项目角色唯一真源 `.crew/agents/<role_id>.md`（runtime 无关）。"""
    _ = (runtime, custom)
    return root / ROLE_DIR_REL / f"{role_id}.md"



def core_role_path(root: Path, runtime: str, role_id: str) -> Path:
    return role_file_path(root, runtime, role_id, custom=False)



def custom_role_path(root: Path, runtime: str, role_id: str) -> Path:
    return role_file_path(root, runtime, role_id, custom=True)



def _registry_error(kind: str, message: str) -> dict:
    return {"error": f"{message}；{REGISTRY_REPAIR_HINT}", "errorKind": kind}



def registry_runtime_resolution(root: Path, role_id: str) -> dict:
    """按托管注册表现役记录解析 role 的唯一 runtime。

    同 role 记录按 runtime 分组取各自最新 startedAt；整体最新唯一 → 解析，
    返回 {"runtime", "source": "registry"}；无记录 → {"error", "errorKind":
    "no_records"}；注册表损坏/不可读 → errorKind="corrupt"；最新并列
    （多 runtime 无更晚可判定记录）→ errorKind="ambiguous"。后两类
    由 locate_role fail-closed 上报（不回落默认 runtime），文案含路径与修复指引。
    """
    path = registry_path(root)
    try:
        registry = load_registry(root)
    except DispatchError as exc:
        return _registry_error("corrupt", f"注册表不可读/损坏（{path}）：{exc}")
    latest: dict[str, tuple[str, str]] = {}
    for agent, info in registry.items():
        if not isinstance(info, dict) or info.get("role") != role_id:
            continue
        candidate_runtime = effective_runtime(info)
        if candidate_runtime not in RUNTIMES:
            continue
        started = info.get("startedAt")
        stamp = started if isinstance(started, str) else ""
        best = latest.get(candidate_runtime)
        if best is None or stamp > best[0]:
            latest[candidate_runtime] = (stamp, agent)
    if not latest:
        return {"error": f"dispatch-agents.json 无 role={role_id} 的现役启动记录"
                         f"（{path}）", "errorKind": "no_records"}
    top = max(stamp for stamp, _ in latest.values())
    winners = sorted(
        (candidate_runtime, agent)
        for candidate_runtime, (stamp, agent) in latest.items()
        if stamp == top
    )
    if len(winners) > 1:
        detail = "、".join(f"{item[0]}:{item[1]}" for item in winners)
        return _registry_error(
            "ambiguous",
            f"注册表并列/歧义：同 role={role_id} 多 runtime 最新记录并列，"
            f"无法判定（{detail}；文件 {path}）",
        )
    resolved_runtime, _agent = winners[0]
    return {"runtime": resolved_runtime, "source": "registry"}



def resolve_runtime_from_config(config: dict, role_id: str) -> tuple[str | None, str | None]:
    """按 agents 配置解析 role 的 backend（2.2.34/S0）：roles.<role> > default。

    返回 (runtime, source)；backend 缺失或不在 RUNTIMES 内视为无配置（返回
    None, None，回落 registry/单栈）。source 形如 `config:roles.builder` /
    `config:default`。
    """
    agents = config.get("agents")
    if not isinstance(agents, dict):
        return None, None
    roles = agents.get("roles")
    entry = roles.get(role_id) if isinstance(roles, dict) else None
    if isinstance(entry, dict):
        backend = entry.get("backend")
        if isinstance(backend, str) and backend.strip().lower() in RUNTIMES:
            return backend.strip().lower(), f"config:roles.{role_id}"
    default = agents.get("default")
    if isinstance(default, dict):
        backend = default.get("backend")
        if isinstance(backend, str) and backend.strip().lower() in RUNTIMES:
            return backend.strip().lower(), "config:default"
    return None, None



def locate_role(root: Path, role_id: str,
                runtime: str | None,
                config: dict | None = None) -> tuple[str, bool, Path, str | None]:
    """定位 `.crew/agents/<role_id>.md` 并解析 runtime（基类选择）。

    runtime 解析顺序：显式 --runtime > 配置 agents.roles/default > 注册表现役记录 >
    无现役记录时回落 qoder（init 默认后端）。注册表损坏/不可读/并列直接报错
    （fail-closed，不回落默认 runtime）；显式 --runtime 不读注册表。
    项目角色文件不再按 runtime 分目录。
    """
    if not ROLE_ID_RE.match(role_id):
        raise DispatchError(f"非法角色 id：{role_id!r}（要求 {ROLE_ID_RE.pattern}）")
    path = role_file_path(root, None, role_id, role_id not in CORE_ROLES)
    if not path.is_file():
        legacy = _legacy_role_hint(root, role_id)
        hint = f"；检测到旧 runtime 角色文件 {legacy}，先运行 python3 scripts/init.py --yes 迁移到 {ROLE_DIR_REL}/" if legacy else f"；先运行 python3 scripts/init.py --yes 生成 {ROLE_DIR_REL}/{role_id}.md"  # noqa: E501
        raise DispatchError(
            f"角色文件不存在：{ROLE_DIR_REL}/{role_id}.md（单份角色源）{hint}")
    custom = role_id not in CORE_ROLES
    if runtime:
        return runtime, custom, path, "flag"
    cfg = config if isinstance(config, dict) else load_config(root)
    configured_runtime, configured_source = resolve_runtime_from_config(cfg, role_id)
    if configured_runtime is not None:
        return configured_runtime, custom, path, configured_source
    resolution = registry_runtime_resolution(root, role_id)
    if "runtime" in resolution:
        return str(resolution["runtime"]), custom, path, "registry"
    if resolution.get("errorKind") in ("corrupt", "ambiguous"):
        raise DispatchError(
            f"无法解析角色 {role_id} 的 runtime（fail-closed，不回落默认 backend）："
            f"{resolution['error']}")
    # 无现役记录（新项目/未启动）保持既有默认后端（init 默认 qoder）回落
    return "qoder", custom, path, "default"



def _legacy_role_hint(root: Path, role_id: str) -> str:
    for rel in (
        f".qoder/agents/crew/{role_id}.md",
        f".qoder/agents/{role_id}.md",
        f".claude/agents/crew-{role_id}.md",
        f".claude/agents/{role_id}.md",
        f".opencode/agent/crew-{role_id}.md",
        f".opencode/agent/{role_id}.md",
    ):
        if (root / rel).is_file():
            return rel
    return ""



def parse_project_role(root: Path, path: Path, runtime: str, custom: bool) -> dict:
    text = path.read_text(encoding="utf-8")
    frontmatter, body = split_frontmatter(text)
    if frontmatter is None:
        raise DispatchError(f"项目角色文件缺 frontmatter：{path.relative_to(root)}")
    matches = DESCRIPTOR_RE.findall(body)
    if len(matches) != 1:
        raise DispatchError(
            f"crew-role 描述符必须恰好一个（实际 {len(matches)}）：{path.relative_to(root)}"
        )
    try:
        descriptor = json.loads(matches[0])
    except ValueError as exc:
        raise DispatchError(f"crew-role 描述符 JSON 非法：{path.relative_to(root)}：{exc}") from exc
    if not isinstance(descriptor, dict):
        raise DispatchError(f"crew-role 描述符必须是 JSON 对象：{path.relative_to(root)}")
    overlay_body = DESCRIPTOR_RE.sub("", body, count=1).lstrip("\n")
    return {
        "frontmatter": frontmatter,
        "descriptor": descriptor,
        "overlay_body": overlay_body,
        "rel_path": path.relative_to(root).as_posix(),
        "custom": custom,
        "runtime": runtime,
    }



def validate_project_frontmatter(parsed: dict, role_id: str, runtime: str,
                                 custom: bool) -> list[str]:
    """T249：单份角色文件 frontmatter 只保留 runtime 无关发现字段。"""
    _ = (runtime, custom)
    errors: list[str] = []
    fields = parsed["frontmatter"]["fields"]
    allowed = {"name", "description"}
    for key in parsed["frontmatter"]["order"]:
        if key in PERMISSION_FIELDS:
            errors.append(
                f"{parsed['rel_path']}: frontmatter 出现权限/工具字段 {key}；"
                "权限只取技能基类（项目文件只保留发现字段）"
            )
        elif key not in allowed:
            errors.append(
                f"{parsed['rel_path']}: frontmatter 非发现字段 {key}（只允许 {sorted(allowed)}）"
            )
    name = scalar(fields.get("name", ""))
    if name != role_id:
        errors.append(f"{parsed['rel_path']}: frontmatter name={name!r} 必须等于 id {role_id!r}")
    if not scalar(fields.get("description", "")):
        errors.append(f"{parsed['rel_path']}: frontmatter 缺 description")
    return errors



def descriptor_gate_ids(config: dict) -> list[str]:
    hooks = _as_dict(config.get("hooks"))
    policy = _as_dict(hooks.get("gatePolicy"))
    gates = policy.get("appendGates")
    if not isinstance(gates, list):
        return []
    return [gate["id"] for gate in gates if isinstance(gate, dict) and isinstance(gate.get("id"), str)]  # noqa: E501



def validate_descriptor(parsed: dict, config: dict, base_gates: list[str]) -> tuple[dict, list[str]]:  # noqa: E501
    errors: list[str] = []
    descriptor = parsed["descriptor"]
    rel = parsed["rel_path"]
    runtime = parsed["runtime"]
    custom = parsed["custom"]
    base_role = _validate_descriptor_identity(
        descriptor, rel, runtime, custom, errors)
    _validate_descriptor_capabilities(descriptor, rel, base_role, custom, errors)
    composed_gates = _validate_descriptor_gates(
        descriptor, rel, config, base_gates, errors)
    return {
        "id": descriptor.get("id"),
        "base_role": base_role,
        "capabilities": list(CORE_ROLES.get(base_role or "", {}).get("capabilities", [])),
        "gates": composed_gates,
    }, errors



def _validate_descriptor_identity(  # noqa: C901
        descriptor: dict, rel: str, runtime: str, custom: bool,
        errors: list[str]) -> str | None:
    unknown = sorted(set(descriptor) - DESCRIPTOR_FIELDS)
    if unknown:
        errors.append(f"{rel}: 描述符未知字段 {unknown}（schema 固定）")
    missing = sorted(DESCRIPTOR_FIELDS - set(descriptor))
    if missing:
        errors.append(f"{rel}: 描述符缺字段 {missing}")
    role_id = descriptor.get("id")
    stem = Path(rel).stem
    if not isinstance(role_id, str) or not ROLE_ID_RE.match(role_id):
        errors.append(f"{rel}: 描述符 id 非法：{role_id!r}")
    elif role_id != stem:
        errors.append(f"{rel}: 描述符 id={role_id!r} 必须等于文件名角色名 {stem!r}")
    elif custom and role_id in CORE_ROLES:
        errors.append(f"{rel}: 自定义角色不得与核心角色同名：{role_id}")
    if "runtime" in descriptor:
        errors.append(
            f"{rel}: 旧描述符含 runtime 字段（T249 单份角色文件 runtime 无关）；"
            "删掉 runtime 并运行 python3 scripts/init.py --yes 迁移")
    extends = descriptor.get("extends")
    base_role = extends[6:] if isinstance(extends, str) and extends.startswith("skill:") else None
    if base_role is None:
        errors.append(f"{rel}: extends 必须是 'skill:<roleId>'（实际 {extends!r}）")
    elif base_role not in CORE_ROLES:
        errors.append(f"{rel}: extends 基类不存在：{base_role}")
    if descriptor.get("managed") is not False:
        errors.append(f"{rel}: managed 必须为 false（项目角色文件归项目，永不受管）")
    if descriptor.get("prompt") != rel:
        errors.append(f"{rel}: 描述符 prompt={descriptor.get('prompt')!r} 必须等于文件路径 {rel!r}")
    if descriptor.get("lifecycle") != CORE_ROLES.get(base_role or "", {}).get("lifecycle"):
        errors.append(
            f"{rel}: lifecycle 必须取基类 {CORE_ROLES.get(base_role or '', {}).get('lifecycle')!r}"
        )
    return base_role



def _validate_descriptor_capabilities(
        descriptor: dict, rel: str, base_role: str | None, custom: bool,
        errors: list[str]) -> None:
    caps = descriptor.get("capabilities")
    if not isinstance(caps, list) or not caps or not all(isinstance(item, str) for item in caps):
        errors.append(f"{rel}: capabilities 必须是非空字符串数组")
        caps = []
    unknown_caps = sorted(set(caps) - CAPABILITIES)
    if unknown_caps:
        errors.append(f"{rel}: 未知 capabilities {unknown_caps}")
    if base_role:
        base_caps = CORE_ROLES[base_role]["capabilities"]
        if custom:
            extra = sorted(set(caps) - set(base_caps))
            if extra:
                errors.append(f"{rel}: 自定义角色 capabilities 超出基类 {base_role}：{extra}")
            forbidden = sorted(set(caps) & FORBIDDEN_CUSTOM_CAPS)
            if forbidden:
                errors.append(
                    f"{rel}: 自定义角色不得声明 {forbidden}（不能成为第二派单入口）"
                )
        elif sorted(set(caps)) != sorted(set(base_caps)):
            errors.append(
                f"{rel}: 核心角色 capabilities 必须等于基类 {base_role}：{base_caps}"
            )



def _validate_descriptor_gates(
        descriptor: dict, rel: str, config: dict, base_gates: list[str],
        errors: list[str]) -> list[str]:
    gates = descriptor.get("gates")
    if not isinstance(gates, list) or not all(isinstance(item, str) for item in gates):
        errors.append(f"{rel}: gates 必须是字符串数组")
        gates = []
    append_ids = descriptor_gate_ids(config)
    composed_gates = list(base_gates)
    for gate in gates:
        if gate in CORE_GATE_IDS:
            errors.append(f"{rel}: 项目不得列核心 gate {gate}（核心门不可删除/改写）")
        elif gate not in append_ids:
            errors.append(
                f"{rel}: gate {gate} 未在 hooks.gatePolicy.appendGates 声明（只能追加已声明项目门）"
            )
        elif gate not in composed_gates:
            composed_gates.append(gate)
    return composed_gates
