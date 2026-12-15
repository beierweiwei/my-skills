#!/usr/bin/env python3
"""运行时身份解析底座（唯一实现，设计 v0.7 §3.5.2 N1）。

解析链（威胁模型＝非对抗性内部工位，不防同机恶意进程）：
1. `HERDR_PANE_ID`：herdr 注入的 pane 级标记，不是 CLI 可声明的 `--from/--by`。
2. `<git-common-dir>/crew/dispatch-agents.json`：按 pane 精确匹配登记条目；
   0 条＝未登记、多条＝歧义，均不可解析。
3. `herdr_cli.agents()` 交叉校验：该 agent 存在且 pane 一致。
4. env `CREW_AGENT_NAME` / `CREW_ROLE` 只作 claim：存在时必须与解析结果一致。
5. 任一步失败 → 不可解析（特权操作拒绝、普通回执 unchecked，由调用方决定）。

role 缺失时按 agent 名推导（`crew-builder-*` → builder）；推导不出＝role-missing。
本模块只做解析，不提供特权命令（accept/backfill/decision 由后续切片接入）。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # noqa: E402

import herdr_cli  # noqa: E402  # herdr 调用/解析唯一实现
from herdr_cli import HerdrError  # noqa: E402,F401  # 供调用方捕获同一异常

ROLES = ("helm", "firstmate", "builder", "planner", "reviewer", "runner",
         "scout")
REGISTRY_REL = ("crew", "dispatch-agents.json")
CLAIM_AGENT_ENV = "CREW_AGENT_NAME"
CLAIM_ROLE_ENV = "CREW_ROLE"
PANE_ENV = "HERDR_PANE_ID"
SOURCE = "pane+dispatch-agents+herdr"


@dataclass(frozen=True)
class Identity:
    agent: str
    role: str
    pane: str
    runtime: str
    source: str = SOURCE


@dataclass(frozen=True)
class IdentityResult:
    ok: bool
    reason: str
    identity: Identity | None = None
    detail: str = ""

    def __bool__(self) -> bool:
        return self.ok


@dataclass(frozen=True)
class RegistryHelm:
    """registry 中一条 role=helm 记录。"""

    name: str
    info: dict


def pick_registry_helm(registry: dict) -> tuple[RegistryHelm | None, str]:
    """按 role=helm 的最新 startedAt 选主（doctor/preflight/reaper/release 共用）。

    单条 helm 记录直接选中（缺 startedAt 也成立）；多条要求 startedAt 齐全且
    最新唯一；无记录/缺时间/并列 → (None, 原因)。不按名字兜底，避免静默错选。
    """
    entries = [
        (str(name), info) for name, info in registry.items()
        if isinstance(info, dict) and str(info.get("role") or "") == "helm"
    ]
    if not entries:
        return None, "registry 无 role=helm 记录"
    if len(entries) == 1:
        name, info = entries[0]
        return RegistryHelm(name, info), ""
    timestamps = [
        (str(info.get("startedAt") or "").strip(), name, info)
        for name, info in entries
    ]
    if any(not stamp for stamp, _name, _info in timestamps):
        return None, "registry 多个 helm 且 startedAt 缺失，无法排序"
    latest = max(stamp for stamp, _name, _info in timestamps)
    latest_entries = [(name, info) for stamp, name, info in timestamps
                      if stamp == latest]
    if len(latest_entries) > 1:
        return None, f"registry 多个 helm 最新 startedAt 并列（{latest}），无法判定"
    name, info = latest_entries[0]
    return RegistryHelm(name, info), ""


def derive_role(agent_name: str) -> str:
    """按 agent 名推导角色（登记条目缺 role 时的兼容映射）。"""
    lowered = str(agent_name).lower()
    for role in ROLES:
        if role in lowered:
            return role
    return ""


GENERIC_RECIPIENT_ROLES = frozenset({"helm", "firstmate"})


def resolve_recipient_names(root: Path | None, recipient: str,
                            registry: dict | None = None) -> set[str]:
    """T199：收件人解析唯一实现（ls 未读范围与 guard 归属共用）。

    具体实例名原样返回；泛化 `helm`/`firstmate` 解析为当前实例集合
    （配置 `helm.agentName` + dispatch 注册表同 role 条目）。解析不到返回空集。
    """
    name = str(recipient or "").strip()
    if not name:
        return set()
    if name not in GENERIC_RECIPIENT_ROLES:
        return {name}
    base = Path(root) if root is not None else Path.cwd()
    if registry is None:
        loaded, _error = _load_registry_cached(default_registry_path(base))
        registry = loaded or {}
    names: set[str] = set()
    if isinstance(registry, dict):
        for key, info in registry.items():
            if not isinstance(info, dict):
                continue
            stored = str(info.get("role") or "").strip().lower()
            # P2-2：registry 缺 role 时按名字推导（firstmate 无 config 回退，
            # 只认 role 字段会静默漏读）。
            if (stored or derive_role(str(key))) == name:
                names.add(str(key))
    if name == "helm":
        try:
            cfg_path = base / ".crew" / "orchestration.json"
            if not cfg_path.is_file():
                cfg_path = base / ".planning" / "orchestration.json"
            config = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            config = {}
        helm = config.get("helm") if isinstance(config, dict) else None
        configured = str((helm or {}).get("agentName") or "").strip()
        if configured:
            names.add(configured)
    if not names:
        _warn_missing_recipient(name)
    return names


@lru_cache(maxsize=64)
def _default_registry_path_cached(root_key: str) -> str:
    root = Path(root_key)
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--git-common-dir"],
            text=True, capture_output=True, check=False, timeout=5)
    except (OSError, subprocess.SubprocessError):
        proc = None
    if proc is not None and proc.returncode == 0 and proc.stdout.strip():
        common = Path(proc.stdout.strip())
        if not common.is_absolute():
            common = root / common
        return str(common.joinpath(*REGISTRY_REL))
    return str(root.joinpath(".git", *REGISTRY_REL))


def default_registry_path(root: Path) -> Path:
    """`<git-common-dir>/crew/dispatch-agents.json`；非 git 回退 `<root>/.git/...`。

    P2-4：同一进程内按仓根缓存 `git rev-parse` 结果，避免每条泛化回执重起
    子进程；注册表内容变化由 `_load_registry_cached` 按 mtime/size 失效。
    """
    return Path(_default_registry_path_cached(str(Path(root))))


def _fail(reason: str, detail: str = "") -> IdentityResult:
    return IdentityResult(ok=False, reason=reason, detail=detail)


@lru_cache(maxsize=32)
def _registry_snapshot(path_key: str, mtime_ns: int, size: int):
    return _load_registry(Path(path_key))


def _load_registry_cached(path: Path) -> tuple[dict | None, str]:
    """按 (path, mtime_ns, size) 缓存注册表读取（P2-4）；文件一变即失效。"""
    try:
        stat = Path(path).stat()
    except OSError:
        return _load_registry(path)
    return _registry_snapshot(str(path), stat.st_mtime_ns, stat.st_size)


_WARNED_MISSING: set[str] = set()


def _warn_missing_recipient(name: str) -> None:
    """P2-2：泛化收件人解析为空时显式告警一次，不静默漏读（仍 fail-closed）。"""
    if name in _WARNED_MISSING:
        return
    _WARNED_MISSING.add(name)
    print(f"warning: 收件人泛化 {name} 未解析到实例（registry 无 role={name}）；"
          "按 fail-closed 处理", file=sys.stderr)


def _load_registry(path: Path) -> tuple[dict | None, str]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"登记表不可读：{exc}"
    if not isinstance(data, dict):
        return None, "登记表不是 JSON 对象"
    return data, ""


def _herdr_names(entries: list[dict], pane: str, agent: str) -> str:
    """pane 交叉校验：返回空串=通过，否则失败原因。"""
    matched = [item for item in entries
               if str(item.get("pane_id", "")).strip() == pane]
    if not matched:
        return "herdr 中该 pane 无 agent"
    for item in matched:
        name = str(item.get("name") or item.get("agent") or "").strip()
        if name and name != agent:
            return f"herdr 中该 pane 属 {name}，与登记 {agent} 不一致"
    return ""


def resolve_identity(root: Path | None = None, *, pane: str | None = None,
                     registry_path: Path | None = None, agents_fn=None,
                     environ: dict | None = None) -> IdentityResult:
    """按解析链得出运行时身份；失败返回 reason（不抛异常）。"""
    environ = os.environ if environ is None else environ
    if pane is None:
        pane = str(environ.get(PANE_ENV, "")).strip()
    pane = str(pane).strip()
    if not pane:
        return _fail("no-pane", f"缺 {PANE_ENV}")
    root = Path(root) if root is not None else Path.cwd()
    path = Path(registry_path) if registry_path is not None else (
        default_registry_path(root))
    registry, error = _load_registry(path)
    if registry is None:
        return _fail("registry-unavailable", error)
    matches = [(name, data) for name, data in registry.items()
               if isinstance(data, dict)
               and str(data.get("pane", "")).strip() == pane]
    if not matches:
        return _fail("unregistered", f"pane {pane} 无登记条目")
    if len(matches) > 1:
        return _fail("ambiguous", f"pane {pane} 对应 {len(matches)} 条登记")
    agent, data = matches[0]
    agent = str(data.get("agent") or agent).strip()
    role = str(data.get("role") or "").strip() or derive_role(agent)
    if not role:
        return _fail("role-missing", f"{agent} 登记缺 role 且名字无法推导")
    try:
        listed = (agents_fn or herdr_cli.agents)()
    except (HerdrError, OSError) as exc:
        return _fail("herdr-unavailable", str(exc))
    mismatch = _herdr_names(listed, pane, agent)
    if mismatch:
        return _fail("herdr-mismatch", mismatch)
    claim_agent = str(environ.get(CLAIM_AGENT_ENV, "")).strip()
    claim_role = str(environ.get(CLAIM_ROLE_ENV, "")).strip()
    if claim_agent and claim_agent != agent:
        return _fail("claim-mismatch",
                     f"{CLAIM_AGENT_ENV}={claim_agent} ≠ {agent}")
    if claim_role and claim_role != role:
        return _fail("claim-mismatch", f"{CLAIM_ROLE_ENV}={claim_role} ≠ {role}")
    identity = Identity(
        agent=agent, role=role, pane=pane,
        runtime=str(data.get("runtime") or "").strip() or "unknown")
    return IdentityResult(ok=True, reason="ok", identity=identity)
