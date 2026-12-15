"""dispatch 注册表/panes 状态文件读写与 agent 名派生。"""

from __future__ import annotations

import re
import secrets
import time
from pathlib import Path

from ..core.paths import crew_dir
from .base import (
    INSTANCE_NAME_RE,
    ROLE_ID_RE,
    DispatchError,
    _as_dict,
    load_json,
    write_json_atomic,
)


def registry_path(root: Path) -> Path:
    return crew_dir(root) / "dispatch-agents.json"



def panes_path(root: Path) -> Path:
    return crew_dir(root) / "dispatch-panes.json"



def load_registry(root: Path) -> dict:
    path = registry_path(root)
    if not path.is_file():
        return {}
    try:
        data = load_json(path)
    except (OSError, ValueError) as exc:
        raise DispatchError(f"托管注册表损坏：{path}：{exc}") from exc
    if not isinstance(data, dict):
        raise DispatchError(
            f"托管注册表损坏：{path}：顶层必须是 JSON 对象（实际 {type(data).__name__}）")
    return data



def save_registry(root: Path, registry: dict) -> None:
    write_json_atomic(registry_path(root), registry)



def load_panes(root: Path) -> dict:
    path = panes_path(root)
    if not path.is_file():
        return {}
    try:
        data = load_json(path)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}



def save_panes(root: Path, panes: dict) -> None:
    write_json_atomic(panes_path(root), panes)



def project_id(config: dict, root: Path) -> str:
    raw = config.get("projectId")
    if not raw:
        source = str(config.get("projectName") or root.name).strip().lower()
        raw = re.sub(r"[^a-z0-9-]+", "-", source).strip("-")
        if raw and not raw[0].isalpha():
            raw = f"p-{raw}"
    if not isinstance(raw, str) or not ROLE_ID_RE.match(raw):
        raise DispatchError(f"projectId 非法：{raw!r}（要求 {ROLE_ID_RE.pattern}）")
    return raw



def custom_alias(config: dict, role_id: str) -> str:
    hooks = _as_dict(config.get("hooks"))
    entries = hooks.get("customRoles")
    if not isinstance(entries, list):
        return role_id
    for entry in entries:
        if isinstance(entry, dict) and entry.get("id") == role_id:
            alias = entry.get("alias")
            if isinstance(alias, str) and alias:
                return alias
    return role_id



def agent_name_for(config: dict, role_id: str, custom: bool, instance: int | None,
                   root: Path) -> str:
    helm = _as_dict(config.get("helm"))
    if role_id == "helm" and helm.get("agentName"):
        name = str(helm.get("agentName"))
        if not INSTANCE_NAME_RE.match(name):
            raise DispatchError(f"helm.agentName 非法：{name!r}（要求 {INSTANCE_NAME_RE.pattern}）")
        return name
    suffix = custom_alias(config, role_id) if custom else role_id
    name = f"{project_id(config, root)}-{suffix}"
    if instance is not None:
        if instance < 1:
            raise DispatchError("--instance 必须是正整数")
        name += f"-{instance}"
    return name



def ensure_role_enabled(config: dict, role_id: str, custom: bool) -> list[str]:
    errors: list[str] = []
    roles = _as_dict(config.get("roles"))
    enabled = roles.get("enabled")
    if isinstance(enabled, list) and enabled and role_id not in enabled:
        errors.append(f"角色 {role_id} 不在 roles.enabled 中；先改配置再启动")
    if custom:
        hooks = _as_dict(config.get("hooks"))
        entries = hooks.get("customRoles")
        match = ([entry for entry in entries
                  if isinstance(entry, dict) and entry.get("id") == role_id]
                 if isinstance(entries, list) else [])
        if not match:
            errors.append(f"自定义角色 {role_id} 未在 hooks.customRoles 登记（禁用）")
        elif not match[0].get("enabled"):
            errors.append(f"自定义角色 {role_id} 在 hooks.customRoles 中未启用")
    return errors



def run_id() -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + secrets.token_hex(3)
