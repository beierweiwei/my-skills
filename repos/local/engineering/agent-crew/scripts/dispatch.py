#!/usr/bin/env python3
"""dispatch.py — Agent 生命周期与工位变更的唯一入口（v2.1 切片 A）。

实现范围（arch-proposal-v1 §5.3/§7.4、role-path-contract §2.1/§4）：
  compose  组合 dry-run：读技能基类 + 项目角色文件 → 渲染 token → append-only 组合；
           输出 hash/标题/残留 token/gates 报告；只读，不写项目、不写 agent-log。
  start    启动角色：配置 → 描述符 → 继承/gates/frontmatter 校验 → compose →
           运行时使用 init/upgrade 安装的组合基础代理
           （Qoder `.qoder/agents/crew/<role>` / opencode `crew-<role>` /
           claude `.claude/agents/crew-<role>`）→ agent-log。
  prompt / notify / close / status / list / tab / pane  生命周期与工位操作（写 agent-log）。
  worktree create  worktree 创建唯一入口：调 `herdr worktree create`（保留
           workspace/tab 关联）→ 校验 base/分支挂载/目标路径 → 成功后写
           `<crew-dir>/worktrees.json` 登记（sidecar 读写复用 worktree-watch）。
  prompt   注入安全矩阵（2.2.21）：目标有未闭合 permission-ask → 拒绝注入（rc=2），
           agent-log 记 delivery=inbox_fallback，并推送 Herdr 通知。
  notify   跨项目通知：解析收件方 cwd/git common dir，先原子落盘收件方
           `<git-common-dir>/crew/inbox/`，再 `herdr agent prompt`；不查/不写 dispatch
           注册表，不动生命周期；`--workspace + --role` 按 workspace 与角色约定解析当前
           活跃代际，`--agent` 直发；`--ack <id>` 把收件方 inbox 通知标 processed。
           聚焦守卫（T37）：目标 pane 聚焦或聚焦状态无法判定（fail-safe）→ 不注入，
           保留 inbox 并推送 Herdr 通知，投递通道记 `inbox_fallback`。

继承组合规则：
- 角色 = 技能基类（<skillRoot>/templates/agents/<runtime>/<role>.md）+ 项目角色文件；
- append-only：base 先、项目后，固定分隔标记；不做 section 合并、不做同名替换；
- frontmatter/权限只取基类；项目文件出现 tools/disallowedTools/permission → 拒绝；
- token 组合时全部渲染为实际路径，残留任何 `{{...}}` → rc=1；
- 受保护标题（`## 引用` 及含规则指针的 H2–H6）与项目同名 → rc=1；
- gates = 基类 ∪ gatePolicy.appendGates 的项目追加项；项目列核心 gate → rc=1；
- 组合产物只落 <git-common-dir>/crew/compose/<run-id>/，不写项目发现目录。

退出码：0=成功；1=校验/授权拒绝；2=待人工；3=环境缺失（herdr/CLI/权限）。
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import socket as socket_module
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # spec 加载时保 crew_capacity 可导入
import crew_capacity  # noqa: E402  # 2.2.31 工单 07B：容量计数/配置共用
import crew_config  # noqa: E402  # T169：helm ctx 阈值默认/校验口径
import crew_gitops  # noqa: E402  # T236：仓库身份判定（repo_identity/same_repo）
import crew_taskstate  # noqa: E402  # T185：派单前任务状态查重
import crew_taskclass  # noqa: E402  # T237：同类单工位护栏（task_kind）
import crew_identity  # noqa: E402  # T202：复用候选角色推导
import herdr_cli  # noqa: E402  # herdr 调用/解析唯一实现
from template_include import IncludeError, expand_includes  # noqa: E402  # include 唯一实现（R4）
import crew_prompt_box  # noqa: E402  # 聚焦且输入区空才注入（唯一检测实现）
import crew_prompt_adapters  # noqa: E402  # P0：runtime 判定/清空/ctx 唯一接口
import dispatch_dedupe  # noqa: E402  # T176 A2：done 任务判定（排队项即时转换）

sys.dont_write_bytecode = True  # 不在项目 scripts/ 留 __pycache__
try:  # 2.2.21：prompt 注入前审批等待检测；模块缺失时保持旧行为（fail-soft）。
    from crew_approvals import pending_approvals
except Exception:  # noqa: BLE001
    pending_approvals = None
from crew_paths import CrewPathsError, crew_dir, peer_inbox  # noqa: E402
import crew_util  # noqa: E402  # ctx 解析 / 原子写唯一实现
import helm_agent_name  # noqa: E402  # T126：总舵 agent 名派生唯一实现
from crew_util import ANSI_RE, CTX_RE, parse_ctx_k  # noqa: E402,F401

ROLE_ID_RE = re.compile(r"^[a-z][a-z0-9-]*$")
INSTANCE_NAME_RE = re.compile(r"^[a-z0-9_-]+$")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
TOKEN_RE = re.compile(r"\{\{([a-z0-9_]+)\}\}")
RESIDUAL_TOKEN_RE = re.compile(r"\{\{[^{}\n]+\}\}")
DESCRIPTOR_RE = re.compile(r"<!--\s*crew-role\s*(\{.*?\})\s*-->", re.DOTALL)
OVERLAY_SEPARATOR = "\n\n<!-- agent-crew:project-overlay -->\n\n"

CAPABILITIES = {
    "read", "write-docs", "write-code", "run-commands", "report",
    "dispatch", "merge", "push",
}
FORBIDDEN_CUSTOM_CAPS = {"dispatch", "merge", "push"}
PERMISSION_FIELDS = {
    "tools", "disallowedTools", "allowedTools", "permission", "permissions",
}
QODER_BASE_FIELDS = {"name", "description", "disallowedTools"}
# T57：runtime 三栈（qoder/opencode/claude）；claude 交互工位沿 helm-9 过渡验证路径
# （herdr --kind claude + 首条消息注入 .claude/agents/crew-<role>.md）
RUNTIMES = ("qoder", "opencode", "claude")
PROJECT_FRONTMATTER_FIELDS = {
    "qoder": {"name", "description"},
    "opencode": {"description", "mode"},
    "claude": {"name", "description"},
}


def effective_runtime(info: object) -> str | None:
    """registry 记录的有效 runtime；R7 backwards：旧过渡记录（T57 前
    `runtime=qoder` + `actualRuntime=claude` 双轨）在新语义下读作 claude。

    actualRuntime 仅在此读取点兼容存量记录（close 后自然淘汰，doctor 提示
    清理）；新启动一律写如实 runtime，不再写 actualRuntime（双轨废除）。
    """
    if not isinstance(info, dict):
        return None
    actual = info.get("actualRuntime")
    if actual in RUNTIMES:
        return str(actual)
    runtime = info.get("runtime")
    return runtime if runtime in RUNTIMES else None

# 核心角色默认能力/gates/生命周期（arch-proposal-v1 §5.4）
CORE_ROLES: dict[str, dict] = {
    "helm": {
        "capabilities": ["read", "dispatch"],
        "gates": ["three-human-gates", "no-merge", "no-push"],
        "lifecycle": "persistent",
    },
    "firstmate": {
        "capabilities": ["read", "write-docs", "dispatch"],
        "gates": ["three-human-gates", "no-merge", "no-push"],
        "lifecycle": "persistent",
    },
    "builder": {
        "capabilities": ["read", "write-code", "run-commands"],
        "gates": ["three-human-gates", "review-required"],
        "lifecycle": "keep-until",
    },
    "planner": {
        "capabilities": ["read", "write-docs"],
        "gates": ["three-human-gates"],
        "lifecycle": "one-shot",
    },
    "reviewer": {
        "capabilities": ["read", "report"],
        "gates": ["three-human-gates", "report-only"],
        # T202：一次评审任务 = 同一 artefact 连续 rounds；r2/r3 复用同一工位。
        "lifecycle": "review-loop",
    },
    "runner": {
        "capabilities": ["read", "run-commands"],
        "gates": ["three-human-gates", "data-safety"],
        "lifecycle": "one-shot",
    },
    "scout": {
        "capabilities": ["read", "report"],
        "gates": ["three-human-gates", "report-only"],
        "lifecycle": "one-shot",
    },
}
CORE_GATE_IDS = {
    "three-human-gates", "no-merge", "no-push",
    "review-required", "report-only", "data-safety",
}
DESCRIPTOR_FIELDS = {
    "id", "runtime", "extends", "managed", "capabilities",
    "gates", "lifecycle", "prompt",
}


class DispatchError(Exception):
    """校验/契约错误；code 为进程退出码。"""

    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

utc_now = crew_util.utc_now


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def split_frontmatter(text: str) -> tuple[dict | None, str]:
    """返回 (frontmatter 解析结果, 正文)；无 frontmatter → (None, text)。

    只做 dispatch 需要的轻量解析：顶层 key + 原始行块；不引入 YAML 依赖。
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None, text
    end = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            end = index
            break
    if end is None:
        return None, text
    fields: dict[str, list[str]] = {}
    order: list[str] = []
    current: str | None = None
    for line in lines[1:end]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0] in " \t-":
            if current:
                fields[current].append(line)
            continue
        match = re.match(r"^([A-Za-z0-9_.-]+):\s*(.*)$", line)
        if match:
            current = match.group(1)
            fields[current] = [match.group(2)]
            order.append(current)
    parsed = {
        "fields": {key: values[0].strip() for key, values in fields.items()},
        "blocks": fields,
        "order": order,
        "raw": "\n".join(lines[1:end]),
    }
    return parsed, "\n".join(lines[end + 1:])


def scalar(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1]
    return value


def parse_list(frontmatter: dict, key: str) -> list[str]:
    """解析 `key: [A, B]` 或 `key:\n  - A` 形式的列表字段。"""
    fields = frontmatter.get("fields", {})
    if key not in fields:
        return []
    inline = scalar(fields[key])
    if inline.startswith("[") and inline.endswith("]"):
        body = inline[1:-1].strip()
        if not body:
            return []
        return [scalar(item) for item in body.split(",") if scalar(item)]
    if inline:
        return [inline]
    items: list[str] = []
    for line in frontmatter.get("blocks", {}).get(key, [])[1:]:
        stripped = line.strip()
        if stripped.startswith("-"):
            item = scalar(stripped[1:])
            if item:
                items.append(item)
    return items


def parse_headings(text: str) -> tuple[list[str], list[tuple[int, int, str]]]:
    """返回 (lines, [(行号, 级别, 标题)])；跳过代码围栏。"""
    lines = text.splitlines()
    headings: list[tuple[int, int, str]] = []
    in_fence = False
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = HEADING_RE.match(line)
        if match:
            headings.append((index, len(match.group(1)), match.group(2).strip()))
    return lines, headings


def render_tokens(text: str, values: dict[str, str]) -> str:
    def replace(match: re.Match) -> str:
        return values.get(match.group(1), match.group(0))

    return TOKEN_RE.sub(replace, text)


def write_json_atomic(path: Path, data: object) -> None:
    crew_util.atomic_write_json(path, data)


def load_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def resolve_caller(explicit: str | None) -> tuple[str, str]:
    """close 动作调用方归因（FB-061，2.2.31 工单 06）：--caller > 环境变量
    CREW_CALLER > 缺省 `dispatch`（CLI 直调）。值原样透传（未知值不拒绝）；
    推断任何一步失败都不报错，返回 (caller, caller_source)。"""
    if explicit and str(explicit).strip():
        return str(explicit).strip(), "flag"
    try:
        env = os.environ.get("CREW_CALLER", "").strip()
    except Exception:  # noqa: BLE001 - 环境读取异常按缺省处理
        env = ""
    if env:
        return env, "env"
    return "dispatch", "default"


def append_log(root: Path, row: dict) -> None:
    path = crew_dir(root) / "agent-log.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# 配置与 token
# ---------------------------------------------------------------------------

def load_config(root: Path) -> dict:
    path = root / ".planning/orchestration.json"
    if not path.is_file():
        raise DispatchError(f"缺少项目配置：{path}（先跑 init）")
    try:
        data = load_json(path)
    except (OSError, ValueError) as exc:
        raise DispatchError(f"配置读取失败：{path}：{exc}") from exc
    if not isinstance(data, dict):
        raise DispatchError(f"配置必须是 JSON 对象：{path}")
    return data


def resolve_skill_root(root: Path, config: dict) -> Path:
    raw = config.get("skillRoot")
    if not isinstance(raw, str) or not raw.strip():
        raise DispatchError("配置缺 skillRoot（普通技能安装路径）；先补配置再 dispatch")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = (root / path).resolve()
    if not path.is_dir():
        raise DispatchError(f"skillRoot 不存在或不可读：{path}")
    return path


def config_preflight_errors(root: Path, config: dict) -> list[str]:
    """start 前置校验：配置路径/hooks schema 不合法时 fail closed，不触碰 Herdr。"""
    errors: list[str] = []
    root_abs = root.resolve()
    hooks = config.get("hooks")
    if hooks is not None and not isinstance(hooks, dict):
        errors.append("hooks.schema: hooks 必须是对象")
        hooks = {}
    if isinstance(hooks, dict):
        allowed = {"paths", "roleExt", "customRoles", "gatePolicy", "projectScripts"}
        unknown = sorted(set(hooks) - allowed)
        if unknown:
            errors.append(f"hooks.schema: 未知 hooks 类 {unknown}")
        paths = hooks.get("paths")
        if paths is not None and not isinstance(paths, dict):
            errors.append("hooks.schema: hooks.paths 必须是对象")
            paths = {}
        if isinstance(paths, dict):
            extra = sorted(set(paths) - {"topology", "projectExt"})
            if extra:
                errors.append(f"hooks.schema: hooks.paths 未知键 {extra}")
            topology = paths.get("topology")
            if topology:
                target = (root / str(topology)).resolve()
                if not target.is_file():
                    errors.append(f"config.paths: paths.topology 不存在：{topology}")
                elif not target.is_relative_to(root_abs) or ".git" in target.parts:
                    errors.append(f"config.paths: paths.topology 越界：{topology}")
            ext = paths.get("projectExt")
            if ext and not (root / str(ext)).is_dir():
                errors.append(f"config.paths: paths.projectExt 不存在：{ext}")
        role_ext = hooks.get("roleExt")
        if isinstance(role_ext, dict):
            for role_id, rel in role_ext.items():
                if not (root / str(rel)).is_file():
                    errors.append(f"docs.pointers: roleExt 文件不存在：{rel}（{role_id}）")
    portfolio = root / str(config.get("portfolioDir") or ".planning/portfolio")
    if not portfolio.is_dir():
        errors.append(f"config.paths: portfolioDir 不存在：{portfolio.relative_to(root)}")
    board = _as_dict(config.get("board"))
    board_path = board.get("path")
    if board_path:
        target = (root / str(board_path)).resolve()
        if not target.is_relative_to(root_abs):
            errors.append(f"config.paths: board.path 越界：{board_path}")
        elif not target.parent.is_dir():
            errors.append(f"config.paths: board.path 父目录不存在：{target.parent}")
    agents = config.get("agents")
    if agents is not None and not isinstance(agents, dict):
        errors.append("agents.schema: agents 必须是对象")
    elif isinstance(agents, dict):
        mode = agents.get("permissionMode")
        if mode is not None and not isinstance(mode, str):
            errors.append("agents.permissionMode: 必须是字符串")
    return errors


def _as_dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def token_context(root: Path, config: dict, skill_root: Path | None = None) -> dict[str, str]:
    skill_root = skill_root or resolve_skill_root(root, config)
    doc = _as_dict(config.get("docNames"))
    board = _as_dict(config.get("board"))
    backlog = _as_dict(config.get("backlog"))
    helm = _as_dict(config.get("helm"))
    captain = config.get("captainDecisions")
    red_lines = config.get("redLines")
    values = {
        "skill_root": str(skill_root),
        "crew_rules": str(skill_root / "references" / "crew-rules.md"),
        "crew_acceptance": str(skill_root / "references" / "crew-acceptance.md"),
        "plan_discipline": str(skill_root / "references" / "plan-discipline.md"),
        "project_name": str(config.get("projectName") or root.name),
        "portfolio_dir": str(config.get("portfolioDir") or ".planning/portfolio"),
        "portfolio_match": str(config.get("portfolioMatch") or "*portfolio*"),
        "board_path": str(board.get("path") or "docs/进度追踪.md"),
        "board_title": str(board.get("title") or "进度追踪（派生看板）"),
        "board_archive": str(board.get("archive") or ""),
        "captain_prefix": str(backlog.get("captainPrefix") or "C"),
        "agent_prefix": str(backlog.get("agentPrefix") or "T"),
        "doc_req": str(doc.get("req") or "需求.md"),
        "doc_req_path": str(doc.get("reqPath") or "<需求文档路径>"),
        "doc_accept": str(doc.get("accept") or "验收.md"),
        "doc_context": str(doc.get("context") or "CONTEXT.md"),
        "data_dir": str(config.get("dataDir") or "data/raw/"),
        "helm_tab_label": str(helm.get("tabLabel") or "总舵"),
        "helm_expected_model": str(helm.get("expectedModel") or ""),
        "topic": str(config.get("topic") or "<topic>"),
    }
    # 列表 token 无配置值时 fail closed：不静默渲染为空、丢红线和决策清单
    if isinstance(captain, list) and captain:
        values["captain_decisions"] = "\n".join(f"- {item}" for item in captain)
    if isinstance(red_lines, list) and red_lines:
        values["red_lines"] = "\n".join(f"- {item}" for item in red_lines)
    return values


# ---------------------------------------------------------------------------
# 角色文件与描述符
# ---------------------------------------------------------------------------

def role_file_path(root: Path, runtime: str, role_id: str, custom: bool) -> Path:
    if runtime == "qoder":
        parts = [".qoder", "agents"] + (["custom"] if custom else []) + [f"{role_id}.md"]
    elif runtime == "claude":
        name = f"custom-{role_id}" if custom else role_id
        parts = [".claude", "agents", f"{name}.md"]
    else:
        name = f"custom-{role_id}" if custom else role_id
        parts = [".opencode", "agent", f"{name}.md"]
    return root.joinpath(*parts)


def core_role_path(root: Path, runtime: str, role_id: str) -> Path:
    return role_file_path(root, runtime, role_id, custom=False)


def custom_role_path(root: Path, runtime: str, role_id: str) -> Path:
    return role_file_path(root, runtime, role_id, custom=True)


def registry_runtime_resolution(root: Path, role_id: str) -> dict:
    """按托管注册表现役记录解析 role 的唯一 runtime。

    同 role 记录按 runtime 分组取各自最新 startedAt；整体最新唯一 → 解析，
    返回 {"runtime", "source": "registry"}；无记录、最新并列
    （多 runtime 无更晚可判定记录）或注册表损坏/不可读 → 返回 {"error": <原因>}，
    由调用方统一包装 --runtime 指引。
    """
    try:
        registry = load_registry(root)
    except DispatchError as exc:
        return {"error": f"注册表不可读/损坏：{exc}"}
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
        return {"error": f"dispatch-agents.json 无 role={role_id} 的现役启动记录"}
    top = max(stamp for stamp, _ in latest.values())
    winners = sorted(
        (candidate_runtime, agent)
        for candidate_runtime, (stamp, agent) in latest.items()
        if stamp == top
    )
    if len(winners) > 1:
        detail = "、".join(f"{item[0]}:{item[1]}" for item in winners)
        return {"error": f"同 role 多 runtime 最新记录并列，无法判定（{detail}）"}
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
    """定位项目角色文件；返回 (runtime, 是否自定义, 路径, runtimeResolvedFrom)。

    未显式 --runtime 时 runtime 解析顺序（2.2.34/S0）：配置
    `agents.roles.<role>.backend` > `agents.default.backend` > 托管注册表最新
    现役记录 > 单栈。registry 陈旧记录已不是第一依据；显式 --runtime 不读配置
    与注册表。配置指向的 runtime 无角色文件时拒绝并给出指引。
    """
    if not ROLE_ID_RE.match(role_id):
        raise DispatchError(f"非法角色 id：{role_id!r}（要求 {ROLE_ID_RE.pattern}）")
    candidates: list[tuple[str, bool, Path]] = []
    for candidate_runtime in (runtime,) if runtime else RUNTIMES:
        core = core_role_path(root, candidate_runtime, role_id)
        custom = custom_role_path(root, candidate_runtime, role_id)
        if role_id in CORE_ROLES:
            if custom.is_file():
                raise DispatchError(
                    f"自定义角色不得与核心角色同名：{custom.relative_to(root)}"
                )
            if core.is_file():
                candidates.append((candidate_runtime, False, core))
        else:
            if core.is_file():
                raise DispatchError(
                    f"角色落点不合法：{core.relative_to(root)}（自定义角色应落 "
                    f".qoder/agents/custom/、.opencode/agent/custom-<id>.md 或 "
                    f".claude/agents/custom-<id>.md）"
                )
            if custom.is_file():
                candidates.append((candidate_runtime, True, custom))
    if not candidates:
        where = runtime or "/".join(RUNTIMES)
        raise DispatchError(f"角色文件不存在：{role_id}（runtime={where}）；先由 init 生成 stub")
    if runtime is None:
        cfg = config if isinstance(config, dict) else load_config(root)
        configured_runtime, configured_source = resolve_runtime_from_config(cfg, role_id)
        if configured_runtime is not None:
            matched = [item for item in candidates
                       if item[0] == configured_runtime]
            if not matched:
                raise DispatchError(
                    f"配置指定角色 {role_id} 使用 runtime={configured_runtime}"
                    f"（{configured_source}），但项目无该 runtime 的角色文件；"
                    "先 init/迁移该 runtime 角色文件，或显式 --runtime 指定其他栈"
                )
            resolved_runtime, custom, path = matched[0]
            return resolved_runtime, custom, path, configured_source
    if len({item[0] for item in candidates}) > 1:
        resolution = registry_runtime_resolution(root, role_id)
        if "error" in resolution:
            raise DispatchError(
                f"角色 {role_id} 同时存在于多套 runtime；配置未指定 backend 且注册表"
                f"无法唯一判定现役 runtime：{resolution['error']}。先按现役总舵/该角色"
                "实际运行的 runtime 判定，或补配置 agents.roles.<role>.backend，"
                "再显式指定：--runtime qoder、--runtime opencode 或 --runtime claude"
            )
        candidates = [item for item in candidates if item[0] == resolution["runtime"]]
        if not candidates:
            raise DispatchError(
                f"注册表解析现役 runtime={resolution['runtime']}，但项目无该 runtime 的"
                f"角色文件 {role_id}；先 init/迁移该 runtime 角色文件，或显式 --runtime 指定其他栈"
            )
        resolved_from = "registry"
    else:
        resolved_from = "flag" if runtime else "single-runtime"
    resolved_runtime, custom, path = candidates[0]
    return resolved_runtime, custom, path, resolved_from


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
    errors: list[str] = []
    fields = parsed["frontmatter"]["fields"]
    allowed = PROJECT_FRONTMATTER_FIELDS[runtime]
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
    if runtime == "qoder":
        name = scalar(fields.get("name", ""))
        if name != role_id:
            errors.append(f"{parsed['rel_path']}: Qoder frontmatter name={name!r} 必须等于 id {role_id!r}")
        if not scalar(fields.get("description", "")):
            errors.append(f"{parsed['rel_path']}: Qoder frontmatter 缺 description")
    elif runtime == "claude":
        name = scalar(fields.get("name", ""))
        if name != role_id:
            errors.append(f"{parsed['rel_path']}: Claude frontmatter name={name!r} 必须等于 id {role_id!r}")
        if not scalar(fields.get("description", "")):
            errors.append(f"{parsed['rel_path']}: Claude frontmatter 缺 description")
    else:
        if not scalar(fields.get("description", "")):
            errors.append(f"{parsed['rel_path']}: opencode frontmatter 缺 description")
        mode = scalar(fields.get("mode", ""))
        if mode not in {"primary", "subagent"}:
            errors.append(f"{parsed['rel_path']}: opencode mode 必须是 primary/subagent（实际 {mode!r}）")
        elif not custom and mode != "primary":
            errors.append(f"{parsed['rel_path']}: 核心角色 opencode mode 必须是 primary")
    return errors


def descriptor_gate_ids(config: dict) -> list[str]:
    hooks = _as_dict(config.get("hooks"))
    policy = _as_dict(hooks.get("gatePolicy"))
    gates = policy.get("appendGates")
    if not isinstance(gates, list):
        return []
    return [gate["id"] for gate in gates if isinstance(gate, dict) and isinstance(gate.get("id"), str)]


def validate_descriptor(parsed: dict, config: dict, base_gates: list[str]) -> tuple[dict, list[str]]:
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


def _validate_descriptor_identity(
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
    expected_id = stem[len("custom-"):] if stem.startswith("custom-") else stem
    if not isinstance(role_id, str) or not ROLE_ID_RE.match(role_id):
        errors.append(f"{rel}: 描述符 id 非法：{role_id!r}")
    elif role_id != expected_id:
        errors.append(f"{rel}: 描述符 id={role_id!r} 必须等于文件角色名 {expected_id!r}")
    elif custom and role_id in CORE_ROLES:
        errors.append(f"{rel}: 自定义角色不得与核心角色同名：{role_id}")
    if descriptor.get("runtime") != runtime:
        errors.append(f"{rel}: 描述符 runtime={descriptor.get('runtime')!r} 与文件落点 {runtime} 不一致")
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


# ---------------------------------------------------------------------------
# 组合
# ---------------------------------------------------------------------------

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
    return skill_root / "templates" / "agents" / runtime / f"{base_role}.md"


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


def _compose_render_base(outcome: ComposeOutcome, config: dict, parsed: dict,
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
        base_text = base_path.read_text(encoding="utf-8")
        base_fm, base_body = split_frontmatter(base_text)
        if base_fm is None:
            _compose_fail(outcome, f"技能基类缺 frontmatter：{base_path}")
            return {}, True
        outcome.base_frontmatter = base_fm
        outcome.mode = scalar(base_fm["fields"].get("mode", ""))
        if resolved_runtime == "opencode" and not custom:
            if not outcome.mode:
                _compose_fail(outcome, f"opencode 基类缺 mode：{base_path}")
            elif outcome.project_mode != outcome.mode:
                _compose_fail(
                    outcome,
                    f"核心角色 opencode mode 必须等于基类 {outcome.mode!r}"
                    f"（项目为 {outcome.project_mode!r}）")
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
        _compose_fail(outcome, "基类规则指针缺失：渲染后的 base 未包含 crew_rules/crew_acceptance 实际路径")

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


# ---------------------------------------------------------------------------
# 运行时命令
# ---------------------------------------------------------------------------

def require_herdr() -> str:
    path = shutil.which("herdr")
    if not path:
        raise DispatchError("未找到 herdr；先安装 Herdr 并确认 PATH", 3)
    return path


def run_herdr(argv: list[str], timeout: int | None = None) -> str:
    """timeout：herdr 调用上界秒数（2.2.31 工单 07B 建议 9——持 registry.lock
    的调用必须带上界，防持锁卡死；None=不限，仅非持锁路径使用）。"""
    require_herdr()
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, check=False,
                              timeout=timeout)
    except OSError as exc:
        raise DispatchError(f"herdr 调用失败：{exc}", 3) from exc
    except subprocess.TimeoutExpired as exc:
        raise DispatchError(
            f"herdr 调用超时（>{exc.timeout}s）：{' '.join(argv)}", 3) from exc
    if proc.returncode != 0:
        raise DispatchError(
            f"herdr 命令失败（rc={proc.returncode}）：{' '.join(argv)}\n{proc.stderr.strip()}"
        )
    return proc.stdout


# ---------------------------------------------------------------------------
# worktree create（2.2.34 工单 09-B）
# ---------------------------------------------------------------------------

_WORKTREE_WATCH: object | None = None


def _worktree_watch():
    """复用 worktree-watch 的登记 sidecar 读写（与 --status/--cleanup 同一语义）。"""
    global _WORKTREE_WATCH
    if _WORKTREE_WATCH is not None:
        return _WORKTREE_WATCH
    path = Path(__file__).resolve().with_name("worktree-watch.py")
    spec = importlib.util.spec_from_file_location("worktree_watch_shared", path)
    if spec is None or spec.loader is None:  # pragma: no cover - 安装损坏才触发
        raise DispatchError(f"无法加载 worktree-watch.py：{path}", 3)
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("worktree_watch_shared", module)
    spec.loader.exec_module(module)
    _WORKTREE_WATCH = module
    return module


# T122：占用的自动回收与 crew-ticket 共用唯一实现（release --all 同语义）。
_CREW_TICKET: object | None = None


def _crew_ticket():
    global _CREW_TICKET
    if _CREW_TICKET is not None:
        return _CREW_TICKET
    path = Path(__file__).resolve().with_name("crew-ticket.py")
    spec = importlib.util.spec_from_file_location("crew_ticket_shared", path)
    if spec is None or spec.loader is None:  # pragma: no cover - 安装损坏才触发
        raise DispatchError(f"无法加载 crew-ticket.py：{path}", 3)
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("crew_ticket_shared", module)
    spec.loader.exec_module(module)
    _CREW_TICKET = module
    return module


def release_occupancy_owners(root: Path, owners) -> dict[str, list[str]]:
    """按 owner 释放占用（T122）：close/reaper/pane-audit 关闭工位后调用。

    单 owner 失败只告警不阻断关闭；返回 {owner: [被释放键]}（无释放为空 dict）。
    """
    names = sorted({str(owner).strip() for owner in owners if str(owner).strip()})
    if not names:
        return {}
    try:
        module = _crew_ticket()
        crew_path = crew_dir(root)
    except Exception as exc:  # noqa: BLE001 - 回收失败不得阻断关闭主流程
        print(f"dispatch: 警告：占用回收模块不可用：{exc}", file=sys.stderr)
        return {}
    released: dict[str, list[str]] = {}
    for name in names:
        try:
            keys = module.release_owner(crew_path, name)
        except Exception as exc:  # noqa: BLE001 - 单 owner 失败不中断其余
            print(f"dispatch: 警告：释放 {name} 的占用失败：{exc}", file=sys.stderr)
            continue
        if keys:
            released[name] = keys
    return released


def git_at(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args],
                          capture_output=True, text=True, check=False)


def worktree_is_linked(root: Path, ww) -> bool:
    """当前 root 是否为 linked worktree（主 worktree = worktree list 首项）。"""
    top = git_at(root, "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        raise DispatchError(f"不在 git 工作树内：{root}")
    items = ww.parse_worktrees(root)
    main = items[0].get("worktree") if items else None
    if not main:
        return False
    return Path(main).resolve() != Path(top.stdout.strip()).resolve()


def worktree_toplevel(root: Path) -> Path:
    proc = git_at(root, "rev-parse", "--show-toplevel")
    if proc.returncode != 0 or not proc.stdout.strip():
        raise DispatchError(f"不在 git 工作树内：{root}")
    return Path(proc.stdout.strip()).resolve()


def worktree_remote(root: Path) -> str:
    """当前仓的 identity remote：优先 origin，否则唯一 remote；无 remote 返回空串。"""
    names = git_at(root, "remote").stdout.split()
    if not names:
        return ""
    name = "origin" if "origin" in names else names[0]
    proc = git_at(root, "remote", "get-url", name)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _worktree_config(root: Path) -> dict:
    """配置 `worktree` 节；缺失/非对象返回空 dict，读取失败按派单错误。"""
    config_path = root / ".planning/orchestration.json"
    if not config_path.is_file():
        return {}
    try:
        config = load_json(config_path)
    except (OSError, ValueError) as exc:
        raise DispatchError(f"配置读取失败：{config_path}：{exc}") from exc
    section = config.get("worktree") if isinstance(config, dict) else None
    return section if isinstance(section, dict) else {}


def _worktree_identity(args: argparse.Namespace, root: Path) -> dict:
    """建树前仓库身份硬校验（T93）：期望值优先 CLI，其次配置，不符即拒。"""
    config = _worktree_config(root)
    top = worktree_toplevel(root)
    expected_toplevel = str(
        args.expect_toplevel or config.get("expectedToplevel") or "").strip()
    if expected_toplevel:
        expected_path = Path(expected_toplevel).expanduser().resolve()
        if expected_path != top:
            raise DispatchError(
                f"拒绝建树：仓库根不符：实际 {top}，期望 {expected_path}")
    remote = worktree_remote(root)
    expected_remote = str(
        args.expect_remote or config.get("expectedRemote") or "").strip()
    if expected_remote and remote != expected_remote:
        raise DispatchError(
            f"拒绝建树：remote 不符：实际 {remote or '（无）'}，期望 {expected_remote}")
    return {"toplevel": str(top), "remote": remote}


def _worktree_base_commit(root: Path, base: str) -> str:
    """记录基线完整 commit sha；取不到即拒（WT2）。"""
    proc = git_at(root, "rev-parse", "--verify", f"{base}^{{commit}}")
    sha = proc.stdout.strip()
    if proc.returncode != 0 or not sha:
        raise DispatchError(f"拒绝建树：base commit 解析失败：{base}")
    return sha


def mounted_worktree_branches(root: Path, ww) -> dict[str, str]:
    mounted: dict[str, str] = {}
    for item in ww.parse_worktrees(root):
        name = ww.branch_name(item)
        if name != "(detached)":
            mounted[name] = item.get("worktree", "")
    return mounted


def herdr_worktrees_directory() -> Path:
    """herdr worktrees.directory：`[worktrees] directory`；缺省 ~/.herdr/worktrees。"""
    directory = "~/.herdr/worktrees"
    config_dir = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    try:
        lines = (config_dir / "herdr/config.toml").read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    section = ""
    for raw in lines:
        line = raw.split("#", 1)[0].strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip()
            continue
        key, sep, value = line.partition("=")
        if section == "worktrees" and sep and key.strip() == "directory":
            value = value.strip().strip('"').strip("'")
            if value:
                directory = value
    return Path(directory).expanduser()


def branch_path_slug(branch: str) -> str:
    """与 herdr src/worktree.rs `branch_to_path_slug` 同规则。"""
    slug: list[str] = []
    last_was_dash = False
    for char in branch:
        if char.isascii() and char.isalnum():
            slug.append(char.lower())
            last_was_dash = False
        elif not last_was_dash:
            slug.append("-")
            last_was_dash = True
    trimmed = "".join(slug).strip("-")
    return trimmed or "worktree"


def default_worktree_path(root: Path, branch: str) -> Path:
    """herdr 无 --path 时的默认落点：<worktrees.directory>/<repo>/<branch-slug>。"""
    top = git_at(root, "rev-parse", "--show-toplevel").stdout.strip()
    repo_name = Path(top).name if top else root.name
    return herdr_worktrees_directory() / repo_name / branch_path_slug(branch)


def resolve_worktree_base(root: Path, explicit: str | None,
                         config: dict | None = None) -> tuple[str, str]:
    """base 三级解析：--base > 配置 worktree.baseBranch > symbolic-ref。"""
    if explicit and explicit.strip():
        base, source = explicit.strip(), "flag"
    else:
        base, source = "", ""
        section = _worktree_config(root) if config is None else config
        configured = section.get("baseBranch") if isinstance(section, dict) else None
        if isinstance(configured, str) and configured.strip():
            base, source = configured.strip(), "config"
        if not base:
            proc = git_at(root, "symbolic-ref", "--short", "HEAD")
            base = proc.stdout.strip()
            if proc.returncode != 0 or not base:
                raise DispatchError(
                    "无法解析 base：当前仓库处于 detached HEAD，且未指定 --base "
                    "或配置 worktree.baseBranch")
            source = "symbolic-ref"
    verify = git_at(root, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}")
    if verify.returncode != 0:
        raise DispatchError(f"base ref 不存在：{base}（来源 {source}）")
    return base, source


def register_worktree(root: Path, entry: dict) -> tuple[str | None, list[str]]:
    """写登记 sidecar；失败只告警（worktree 已创建，不回滚）。"""
    ww = _worktree_watch()
    try:
        path = ww.sidecar_path(root)
        data, _ = ww.load_sidecar(path)
        key = ww.repo_key_of(root)
        refused = ww.cross_repo_error(data, key)
        if refused:
            return None, [refused]
        data.setdefault("repo_key", key)
        ww.prune_sidecar_entries(root, data)  # T110：登记前清理悬空条目
        entries = [item for item in ww.sidecar_entries(data)
                   if item.get("path") != entry["path"]]
        entries.append(entry)
        data["worktrees"] = entries
        ww.save_sidecar(path, data)
        return str(path), []
    except Exception as exc:  # noqa: BLE001 - 登记失败不得回滚已建 worktree
        return None, [f"登记 sidecar 写入失败：{exc}"]


HERDR_LOCKED_TIMEOUT = 15


def herdr_agents_locked() -> list[dict]:
    """持 registry.lock 期间的 herdr agent list（带上界 timeout，建议 9）。

    工单 08 B-3：剥 herdr `{"result":{"agents":[...]}}` 包装——与 herdr_agents
    同解析（真实输出带包装，漏剥会使拒建门恒数 0、从不拒建）。"""
    output = run_herdr(["herdr", "agent", "list"], timeout=HERDR_LOCKED_TIMEOUT)
    try:
        payload = json.loads(output)
    except ValueError as exc:
        raise DispatchError(f"herdr agent list 输出非 JSON：{exc}", 3) from exc
    result = payload.get("result") if isinstance(payload, dict) else None
    agents = (result.get("agents") if isinstance(result, dict)
              else payload.get("agents") if isinstance(payload, dict) else payload)
    return [item for item in agents or [] if isinstance(item, dict)]


@contextlib.contextmanager
def registry_lock(root: Path):
    """工位容量临界区锁（2.2.31 工单 07B B2）：`<crew-dir>/registry.lock`
    独立锁文件——禁止复用 guard.lock（guard 单实例锁）或 crew-state 锁；
    第三方持 guard.lock 不影响本锁。LOCK_NB 快速失败，锁忙错误与容量拒建
    可区分（rc=3 + 「锁忙」文案）。flock 随进程退出自动释放仅作兜底。"""
    path = crew_dir(root) / "registry.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("w")
    try:
        try:
            crew_util.flock(handle, blocking=False)
        except OSError as exc:
            raise DispatchError(
                "工位注册表锁忙（registry.lock 被其它 dispatch start/close 持有），"
                "请稍后重试；该错误与容量拒建无关", 3) from exc
        yield
    finally:
        handle.close()


def herdr_agents_detail() -> list[dict]:
    """S2：带状态的 herdr agent 明细（name + agent_status 原样）。"""
    return [
        {"name": agent["name"], "status": agent.get("agent_status")}
        for agent in herdr_agents()
        if isinstance(agent.get("name"), str)
    ]



def herdr_agent_names() -> list[str]:
    return [item["name"] for item in herdr_agents_detail()]


# 需求9 D1/2.2.103：默认不再追加回执行与读取预算；仅在显式
# `--require-receipt` / `--with-read-budget` 时追加，且不回执行不超过 60B。
RECEIPT_LINE = "完成后按角色规则回执（R2）。"
# T98/FB-076：已启动工位重载/派单时随发 O1 占用提示（写前 claim、写完 release）。
CLAIM_LINE = ("写前 `crew-ticket.py claim --owner <工位> <路径>`，写完 `release`；"
              "见 receipts.md O1/O3。")
CLAIM_REMINDER_SKIP_ROLES = frozenset({"helm", "firstmate", "reviewer", "scout"})
# T192/FB-124：worker 派单默认附读取预算（≤300B）；编排角色不附。
READ_BUDGET_LINE = (
    "【读取预算】禁整读>20KB；先 grep -n/Read offset+limit；"
    "开工前≤15次工具调用；ctx≥40%先 compact 并报进度；"
    "≥60%停手 partial/blocked；回执≤4KB")
READ_BUDGET_SKIP_ROLES = frozenset({"helm", "firstmate"})
# T192 返工 P2-1：工单自带预算（【读取预算】/读取预算：）即视为已有，不再追加默认块。
READ_BUDGET_MARK_RE = re.compile(r"【读取预算】|读取预算[ \t]*[:：]")
GENERATION_RE = re.compile(r"-(\d+)$")

# —— T69①：worker ctx 硬性限制（Captain 2026-11-13 口径：>40% compact、≥60% 关闭重建；
# helm 自身交接阈值走 guard，不进本门；firstmate 走本门但阈值读 helm.ctxWarn/
# helm.ctxHandoff（T169/FB-106，A 案），`>=` 语义、等值先判 handoff）——
WORKER_CTX_COMPACT = 0.40
WORKER_CTX_REBUILD = 0.60
COMPACT_CHECKLIST = (
    "compact 保真清单（compact 前确保 plan/progress/findings 写全）：目标、"
    "当前 Phase、Next Step、Decisions、Deviation、在途任务三时间戳、待回执/"
    "待核收、证据路径、占用/工位、验收断言；compact 后先读回 plan/progress/"
    "findings 再继续。")


def worker_ctx_ratio(name: str) -> tuple[float | None, str]:
    """目标 agent ctx 读数（pane read 80 行 + parse_ctx_k）；None=解析不出。

    pane read 命令异常（herdr 不可用等）归一为 (None, reason)——4b③：
    T223 起统一走未知放行分支，由调用方审计 ctx_unknown_allowed=1。
    P2-B：`herdr agent list` 本身不可用属环境错误（rc=3），不按 ctx 未知放行
    ——目标与投递通道都无法确认，提前 fail-fast 比误投更安全。
    """
    try:
        agents = herdr_agents()
    except DispatchError as exc:
        raise DispatchError(
            f"ctx 无法判定：herdr agent list 不可用（{exc}）——环境错误，"
            "不按 ctx 未知放行", 3) from exc
    entry = next((a for a in agents if a.get("name") == name), None)
    if entry is None:
        return None, f"目标 {name} 不在本机 herdr agent list"
    pane = str(entry.get("pane_id") or "").strip()
    if not pane:
        return None, f"目标 {name} 缺 pane_id"
    try:
        output = run_herdr(["herdr", "pane", "read", pane, "--lines", "80"])
    except DispatchError as exc:
        return None, f"目标 {name}（pane {pane}）pane read 调用失败：{exc}"
    ctx_k = parse_ctx_k(output)
    if ctx_k is None:
        return None, f"目标 {name}（pane {pane}）ctx 解析失败"
    return ctx_k / 1000.0, f"pane {pane}"


def _firstmate_ctx_thresholds(root: Path) -> tuple[float, float]:
    """firstmate ctx 阈值（A 案）：读 helm.ctxWarn/ctxHandoff。

    与 guard `_config_helm` 同口径校验（0 < v <= 1），非法/缺失回落
    crew_config 默认（0.40/0.60）；不用 dispatch.load_config 裸读原始 JSON。
    """
    helm = crew_config.load_config(root).get("helm")
    helm = helm if isinstance(helm, dict) else {}
    defaults = crew_config.DEFAULT_CONFIG["helm"]
    values: list[float] = []
    for key in ("ctxWarn", "ctxHandoff"):
        value = helm.get(key)
        if not (isinstance(value, (int, float)) and not isinstance(value, bool)
                and 0 < value <= 1):
            value = defaults[key]
        values.append(float(value))
    return values[0], values[1]


def check_worker_ctx(name: str, role: str | None,
                     allow_unknown: bool, compact: bool = False,
                     *, root: Path | None = None,
                     warn_threshold: float | None = None,
                     handoff_threshold: float | None = None
                     ) -> tuple[float | None, str]:
    """T69① worker ctx 阈值门；已知超阈时抛 DispatchError（rc=1）。

    T223/Captain 2026-12-10 口径：ctx 解析不出（None/`--`）一律放行（含 worker
    与 firstmate），由调用方审计 `ctx_unknown_allowed=1`；已知数值仍按阈值门
    判定，不放宽超限场景。`allow_unknown` 保留兼容（未知已默认放行）。
    helm 自身不进本门（交接阈值由 guard 管理）。firstmate 走本门，
    阈值读 helm.ctxWarn/helm.ctxHandoff（T169/FB-106，A 案）：`>=` 预警线拒派
    新切片、`>=` 交接线要求交接/换副舵。firstmate 阈值未显式传入时按 `root`
    直读配置（A 案），不静默回落 worker 40/60。通过时返回 (ratio, reason)
    供 log 记录。T144/FB-092：compact=True 表示这次投递的内容就是 /compact
    补救本身——超过预警线放行（否则硬性限制连补救命令也拒，压缩无入口），
    达交接线不豁免、仍拒派。
    """
    role_l = str(role or "").strip().lower()
    if role_l == "helm":
        return None, ("编排角色（helm）非切片 worker：ctx 归总舵交接机制，"
                      "跳过 worker 门")
    is_firstmate = role_l == "firstmate"
    warn = handoff = None
    if is_firstmate:
        # 阈值解析前移到读 ctx 之前：配置缺失/未给 root 直接显式拒绝，
        # 不触发 herdr 调用，也不静默回落 worker 40/60（P2-2/P2-1）。
        if warn_threshold is None or handoff_threshold is None:
            if root is None:
                raise DispatchError(
                    "firstmate ctx 阈值缺失且未提供 root：拒绝静默回落 worker "
                    "40/60（传 root 读 helm.ctxWarn/ctxHandoff）", 1)
            warn_threshold, handoff_threshold = _firstmate_ctx_thresholds(root)
        warn = float(warn_threshold)
        handoff = float(handoff_threshold)
    ratio, reason = worker_ctx_ratio(name)
    if is_firstmate:
        if ratio is None:
            return None, (f"ctx 未知（{reason}）——firstmate 编排角色放行+告警"
                          "（agent-log 留痕，请人工确认目标状态）")
        if ratio >= handoff:
            raise DispatchError(
                f"目标 firstmate {name} ctx {ratio:.0%} ≥{handoff:.0%} 交接线："
                "停止派新切片；请其完成当前切片后按交接通道移交"
                "（`crew-msg.py write --status done --to <helm> --via herdr`），"
                "并换副舵（启动新副舵接替）。", 1)
        if ratio >= warn:
            if compact:
                return ratio, f"ctx {ratio:.0%}（firstmate compact 投递放行）"
            raise DispatchError(
                f"目标 firstmate {name} ctx {ratio:.0%} ≥{warn:.0%} 预警线："
                "停止接新切片；请其完成当前切片后按交接通道移交"
                "（`crew-msg.py write --status done --to <helm> --via herdr`），"
                "或先降低上下文再续派。", 1)
        return ratio, f"ctx {ratio:.0%}"
    if ratio is None:
        # T223/Captain 口径：ctx 未知（None/`--`）一律放行，不再 fail-closed；
        # 调用方落审计 ctx_unknown_allowed=1（含 task/source/pane）。已知数值
        # 仍走下方阈值门，不放宽超限场景。--allow-unknown-ctx 保留兼容。
        return None, (f"ctx 未知（{reason}）——未知放行（T223；"
                      "审计 ctx_unknown_allowed=1）")
    if ratio >= WORKER_CTX_REBUILD:
        raise DispatchError(
            f"目标 {name} ctx {ratio:.0%} ≥60%：拒绝派活，请关闭该工位并重建"
            f"（冷启动新工位）后再派。" + COMPACT_CHECKLIST, 1)
    if ratio > WORKER_CTX_COMPACT:
        if compact:
            return ratio, f"ctx {ratio:.0%}（compact 投递放行）"
        raise DispatchError(
            f"目标 {name} ctx {ratio:.0%} >40%：拒绝派新切片，先让 worker "
            f"/compact（用 `dispatch.py prompt --agent {name} --compact` 投递，"
            "compact 前按保真清单写全 plan/progress/findings），"
            "compact 后重试。" + COMPACT_CHECKLIST, 1)
    return ratio, f"ctx {ratio:.0%}"


def herdr_agents() -> list[dict]:
    try:
        output = run_herdr(["herdr", "agent", "list"])
    except DispatchError as exc:
        raise DispatchError(f"herdr agent list 不可用：{exc}", exc.code) from exc
    return herdr_cli.parse_list(output, "agents")



def pane_focus_state(name: str, agents: list[dict] | None = None
                     ) -> tuple[bool | None, str, bool]:
    """目标 agent 的 pane 是否聚焦（T37）；None=无法判定，调用方按 fail-safe 不注入。

    返回 (focused, reason, present)：present=False 表示目标不在本机 herdr agent list
    （没有可被覆盖的 pane，调用方可按原路径投递）。解析链：`herdr agent list` 取
    pane_id → `herdr pane list` 取该 pane 的 focused；pane list 不可用、pane 缺失或
    focused 字段缺失一律返回 None + 原因。agents 传入时跳过重复的 agent list 调用。
    """
    if agents is None:
        try:
            agents = herdr_agents()
        except DispatchError as exc:
            return None, f"herdr agent list 不可用：{exc}", True
    entry = resolve_agent_entry(agents, name)
    if entry is None:
        return None, f"目标 {name} 不在本机 herdr agent list", False
    pane_id = str(entry.get("pane_id") or "").strip()
    if not pane_id:
        return None, f"agent list 缺 {name} 的 pane_id", True
    try:
        output = run_herdr(["herdr", "pane", "list"])
    except DispatchError as exc:
        return None, f"herdr pane list 不可用：{exc}", True
    panes = herdr_cli.parse_list(output, "panes")
    if not panes:
        return None, "herdr pane list 缺 panes", True
    pane = next((item for item in panes
                 if isinstance(item, dict) and str(item.get("pane_id") or "") == pane_id), None)
    if pane is None:
        return None, f"herdr pane list 未找到 pane {pane_id}", True
    focused = pane.get("focused")
    if not isinstance(focused, bool):
        return None, f"pane {pane_id} 缺 focused 字段", True
    return focused, "", True


def herdr_notify(title: str, body: str) -> bool:
    """best-effort Herdr 通知（T37：聚焦回退时告知 Captain）；失败不阻断。

    返回通知是否真实送达：`herdr notification show` 非 0 退出按失败返回 False，
    供审计字段记录真实结果（A-3）。
    """
    if os.environ.get("HERDR_ENV") != "1":
        return False
    try:
        proc = subprocess.run(
            ["herdr", "notification", "show", title, "--body", body],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def role_name_matches(name: str, role: str) -> bool:
    """角色命名约定：helm 名称含 helm；firstmate 含 firstmate 或以 -firstmate 结尾；
    其他角色等于 <role> 或以 -<role> 结尾（均大小写不敏感）。"""
    lowered, role_l = name.lower(), role.lower()
    if role_l == "helm":
        return "helm" in lowered
    if role_l == "firstmate":
        return lowered.endswith("-firstmate") or "firstmate" in lowered
    return lowered == role_l or lowered.endswith(f"-{role_l}")


def generation_of(name: str) -> int:
    """名称尾部 `-<整数>` 为代际；无数字后缀视为第 1 代。"""
    match = GENERATION_RE.search(name)
    return int(match.group(1)) if match else 1


def pending_approval_for(name: str, entry: dict | None = None) -> list[dict]:
    """目标 agent 的未闭合 permission-ask（2.2.21 注入安全矩阵）。

    `entry` 可传入已解析的 herdr agent 条目，避免调用方重复 `agent list`。
    检测器缺失/调用失败返回空列表（fail-soft，不改变旧投递行为）。
    """
    if pending_approvals is None:
        return []
    if entry is None:
        try:
            agents = herdr_agents()
        except DispatchError:
            return []
        entry = resolve_agent_entry(agents, name)
    if entry is None:
        return []
    try:
        return pending_approvals([entry], time.time())
    except Exception:  # noqa: BLE001 - 检测失败不阻断旧行为
        return []


def resolve_notify_target(agents: list[dict], workspace: str | None, role: str) -> str:
    """按 workspace + role 选当前活跃 helm/角色，返回 agent 名。

    helm 按名称尾部数字取最新代际（最新代际须唯一）；其他角色要求唯一匹配，多实例
    并存时用 --agent 显式指定。agent_status 归一化（strip+lower）后 idle/working/done
    均可选为目标（done=待命≠不可达，FB-052：投递侧跳过注入、落 inbox 兜底）；
    blocked 单独拒绝，缺失/空白/unknown/其他值一律 rc=1 拒绝。
    """
    candidates = [agent for agent in agents
                  if isinstance(agent.get("name"), str)
                  and role_name_matches(agent["name"], role)]
    workspaces = {str(agent.get("workspace_id") or "") for agent in candidates}
    if workspace:
        candidates = [agent for agent in candidates
                      if str(agent.get("workspace_id") or "") == workspace]
    elif len(workspaces) > 1:
        raise DispatchError(
            f"检测到多个 workspace 的 {role} 候选"
            f"（{', '.join(sorted(w or '?' for w in workspaces))}）；请用 --workspace 显式指定",
            1)
    if not candidates:
        scope = f"workspace={workspace} " if workspace else ""
        raise DispatchError(
            f"未找到匹配 {scope}role={role} 的 agent；用 herdr agent list 核实命名与活跃状态", 1)
    if role.lower() == "helm":
        latest_gen = max(generation_of(agent["name"]) for agent in candidates)
        latest = [agent for agent in candidates if generation_of(agent["name"]) == latest_gen]
        if len(latest) > 1:
            names = ", ".join(agent["name"] for agent in latest)
            raise DispatchError(
                f"最新代际（第 {latest_gen} 代）不唯一：{names}；"
                "用 herdr agent list 核实后清理重复 agent", 1)
        target = latest[0]
    else:
        if len(candidates) > 1:
            names = ", ".join(agent["name"] for agent in candidates)
            raise DispatchError(
                f"workspace={workspace or '?'} 匹配到多个 {role} agent：{names}；"
                "多流并存请用 --agent <名> 指定", 1)
        target = candidates[0]
    raw_status = target.get("agent_status")
    status = str(raw_status or "").strip().lower()
    if status == "blocked":
        raise DispatchError(
            f"目标处于 blocked（{target['name']}，agent_status=blocked），"
            "herdr 会拒绝投递；先处置 blocked 或改用 --agent", 1)
    if status not in ("idle", "working", "done"):
        if raw_status is None:
            shown = "缺失/None"
        else:
            shown = str(raw_status).strip() or "空白"
        raise DispatchError(
            f"目标不可用（{target['name']}，agent_status={shown}）；"
            "请先确认当前活跃 helm / 用 herdr agent list 核实", 1)
    return target["name"]


# —— 跨项目通知落收件方 inbox（T28）——
NOTIFY_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def project_identity(root: Path) -> str:
    """发送方项目标识：配置 projectId > 目录名（配置缺失不阻断 notify）。"""
    try:
        config = load_config(root)
    except DispatchError:
        return root.name
    project_id = str(config.get("projectId") or "").strip()
    return project_id or root.name


def sender_agent_name() -> str:
    return (os.environ.get("CREW_AGENT_NAME") or os.environ.get("INONE_AGENT_NAME")
            or "dispatch").strip() or "dispatch"


def resolve_agent_entry(agents: list[dict], name: str) -> dict | None:
    return next((agent for agent in agents if agent.get("name") == name), None)


def resolve_peer_inbox(entry: dict | None) -> tuple[Path | None, str]:
    """由 herdr agent 条目解析收件方 `<git-common-dir>/crew/inbox`。

    返回 (inbox_dir, reason)；失败时 inbox_dir=None，reason 供输出/日志显式降级告知。
    """
    if not isinstance(entry, dict):
        return None, "目标不在本机 herdr agent list"
    cwd = str(entry.get("cwd") or entry.get("foreground_cwd") or "").strip()
    if not cwd:
        return None, "herdr agent list 缺 cwd"
    if not Path(cwd).is_dir():
        return None, f"目标 cwd 不存在：{cwd}"
    inbox, code, detail = peer_inbox(cwd, timeout=10)
    if inbox is None:
        if code == "git_failed":
            return None, f"git 调用失败：{detail}"
        return None, f"目标不是 git 仓库（cwd={cwd}）"
    return inbox, ""


def notification_id_for(source: str, target: str, message: str,
                        receipt_required: bool) -> str:
    """内容寻址的通知 id：同来源/目标/正文/回执要求重复发送即幂等去重。"""
    material = "\x1f".join(
        [source, target, message, "1" if receipt_required else "0"])
    return "notify-" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]


def write_peer_notification(inbox: Path, payload: dict) -> tuple[str, Path]:
    path = inbox / f"{payload['notification_id']}.json"
    if path.exists():
        return "dedup", path
    write_json_atomic(path, payload)
    return "written", path


def cmd_notify_ack(ident: str, root: Path) -> int:
    """把收件方 inbox 中指定通知标记 processed（未处理口径的终结动作）。"""
    ident = ident.strip()
    if not ident or not NOTIFY_ID_RE.match(ident):
        raise DispatchError(f"非法通知 id：{ident!r}", 1)
    inbox = crew_dir(root) / "inbox"
    matches: list[tuple[Path, dict]] = []
    if inbox.is_dir():
        for path in sorted(inbox.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict) or data.get("kind") != "notification":
                continue
            if data.get("notification_id") == ident or path.stem == ident:
                matches.append((path, data))
    if not matches:
        raise DispatchError(f"收件方 inbox 未找到通知：{ident}（{inbox}）", 1)
    path, data = matches[0]
    if str(data.get("status") or "").strip().lower() == "processed":
        print(f"通知已处理（no-op）：{ident}")
        return 0
    data["status"] = "processed"
    data["processed_ts"] = utc_now()
    data["processed_by"] = sender_agent_name()
    write_json_atomic(path, data)
    append_log(root, {
        "ts": data["processed_ts"],
        "action": "notify-ack",
        "notification_id": data.get("notification_id"),
        "target": data.get("target"),
        "path": str(path),
        "result": "ok",
    })
    print(f"通知已标记 processed：{ident}（{path}）")
    return 0


def extract_pane_id(data: object, keys: tuple[str, ...] = ("pane_id", "paneId")) -> str | None:
    if isinstance(data, dict):
        for key in keys:
            value = data.get(key)
            if isinstance(value, str) and ":" in value:
                return value
        for value in data.values():
            found = extract_pane_id(value, keys)
            if found:
                return found
    elif isinstance(data, list):
        for value in data:
            found = extract_pane_id(value, keys)
            if found:
                return found
    return None


def parse_pane_id(output: str, action: str) -> str:
    try:
        data = json.loads(output)
    except ValueError as exc:
        raise DispatchError(f"{action} 输出非 JSON：{output.strip()!r}", 3) from exc
    # herdr 响应根 `id` 是命令标识（cli:pane:split），真实 pane 在 result.pane.pane_id；
    # 优先全树找 pane_id/paneId，找不到才退回 id 兼容旧格式。
    pane_id = extract_pane_id(data) or extract_pane_id(data, ("id",))
    if not pane_id:
        raise DispatchError(f"{action} 未返回 pane_id：{output.strip()!r}", 3)
    return pane_id


def extract_tab_id(data: object) -> str | None:
    """全树找 tab_id/tabId（herdr `tab create` 返回 result.tab.tab_id）。"""
    return extract_pane_id(data, ("tab_id", "tabId"))


def lookup_tab_id(pane_id: str | None) -> str | None:
    """herdr `tab create` 未返回 tab_id 时，按 pane_id 反查 `pane list` 兜底。"""
    if not pane_id:
        return None
    try:
        data = json.loads(run_herdr(["herdr", "pane", "list"]))
    except (DispatchError, ValueError):
        return None
    result = data.get("result") if isinstance(data, dict) else None
    panes = result.get("panes") if isinstance(result, dict) else None
    if not isinstance(panes, list):
        return None
    for pane in panes:
        if not isinstance(pane, dict) or pane.get("pane_id") != pane_id:
            continue
        tab_id = pane.get("tab_id")
        if isinstance(tab_id, str) and tab_id:
            return tab_id
    return None


# ---------------------------------------------------------------------------
# T118：worker 禁止占用总舵 tab（FB-087）
# ---------------------------------------------------------------------------

def _herdr_items(args: list[str], key: str) -> list[dict]:
    """herdr 只读列表；调用/解析失败抛 DispatchError/HerdrError（调用方 fail-open）。"""
    return herdr_cli.parse_list(run_herdr(["herdr", *args]), key)


def pane_tab_id(pane_id: str) -> str:
    """pane 所在 tab_id；pane 缺失或 herdr 不可读返回空串（无法判定）。"""
    pane_id = str(pane_id or "").strip()
    if not pane_id:
        return ""
    try:
        panes = _herdr_items(["pane", "list"], "panes")
    except (DispatchError, herdr_cli.HerdrError):
        return ""
    entry = next((item for item in panes
                  if str(item.get("pane_id") or "") == pane_id), None)
    return str((entry or {}).get("tab_id") or "")


def resolve_helm_tab(config: dict, root: Path | None = None) -> dict:
    """按总舵 agent 名找 herdr 实际 pane → 所在 tab。

    T126：名解析与巡检同口径——`helm.agentName` 为空时用
    `helm_agent_name.resolve_agent_name` 派生兜底（手工 dispatch start 不再空转）。
    返回 `{agent,pane,tab,label,workspace,reason}`；解析不到时 reason 非空，
    调用方按 fail-open 处理并记日志（不误伤普通工位）。
    """
    name = str((config.get("helm") or {}).get("agentName") or "").strip()
    if not name and root is not None:
        name = helm_agent_name.resolve_agent_name(root, config).strip()
    base = {"agent": name, "pane": "", "tab": "", "label": "",
            "workspace": "", "reason": ""}
    if not name:
        return {**base, "reason": "helm.agentName 为空"}
    try:
        agents = _herdr_items(["agent", "list"], "agents")
    except (DispatchError, herdr_cli.HerdrError) as exc:
        return {**base, "reason": f"herdr agent list 不可用：{exc}"}
    agent = next((item for item in agents
                  if str(item.get("name") or "") == name), None)
    if agent is None:
        return {**base, "reason": f"herdr agent list 未找到 helm {name}"}
    pane = str(agent.get("pane_id") or agent.get("pane") or "").strip()
    workspace = str(agent.get("workspace_id") or "").strip()
    if not pane:
        return {**base, "reason": f"helm {name} 缺 pane_id"}
    tab = str(agent.get("tab_id") or "").strip()
    if not tab:
        try:
            panes = _herdr_items(["pane", "list"], "panes")
        except (DispatchError, herdr_cli.HerdrError) as exc:
            return {**base, "pane": pane,
                    "reason": f"herdr pane list 不可用：{exc}"}
        entry = next((item for item in panes
                      if str(item.get("pane_id") or "") == pane), None)
        tab = str((entry or {}).get("tab_id") or "")
        workspace = workspace or str((entry or {}).get("workspace_id") or "")
    if not tab:
        return {**base, "pane": pane,
                "reason": f"helm {name}（pane {pane}）无法定位 tab"}
    label = ""
    try:
        tabs = _herdr_items(["tab", "list"], "tabs")
    except (DispatchError, herdr_cli.HerdrError):
        tabs = []
    tab_entry = next((item for item in tabs
                      if str(item.get("tab_id") or "") == tab), None)
    label = str((tab_entry or {}).get("label") or "").strip()
    workspace = workspace or str((tab_entry or {}).get("workspace_id") or "")
    return {"agent": name, "pane": pane, "tab": tab, "label": label,
            "workspace": workspace, "reason": ""}


HELM_TAB_GUARD_BY_RESULT = {
    "blocked": "blocked", "override": "blocked",
    "unresolved": "unknown", "unknown-pane": "unknown",
    "warn": "warn",
}


def _log_helm_tab(root: Path, op: str, info: dict, *, pane: str = "",
                  result: str = "ok", **extra) -> None:
    """T118/P1：工位门判定留痕（拒绝/override/解析降级/告警均可审计）。"""
    row = {
        "ts": utc_now(), "action": "helm-tab", "op": op,
        "agent": info.get("agent", ""), "helmPane": info.get("pane", ""),
        "tab": info.get("tab", ""), "label": info.get("label", ""),
        "targetPane": pane, "result": result,
        "source": extra.pop("source", ""),
        "helmTabGuard": extra.pop(
            "helmTabGuard", HELM_TAB_GUARD_BY_RESULT.get(result, "clean")),
        "helmTabOverride": extra.pop("helmTabOverride", result == "override"),
    }
    if info.get("reason"):
        row["reason"] = info["reason"]
    row.update(extra)
    append_log(root, row)


def _helm_tab_hint(root: Path, role: str, info: dict) -> str:
    """可复制的独立 tab 建工位指引。"""
    workspace = info.get("workspace") or "<ws>"
    return (
        "worker 请用独立 tab：\n"
        f"  python3 scripts/dispatch.py --root {root} tab create "
        f"--workspace {workspace} --label <流>·<角色> --cwd {root}\n"
        f"  python3 scripts/dispatch.py --root {root} start --role {role} "
        "--pane <新pane>")


def _start_helm_tab_gate(args: argparse.Namespace, root: Path,
                         config: dict) -> int | None:
    """start 硬门：非 helm 角色目标 pane 与当前 helm agent 同 tab → rc=2。

    helm 解析失败 fail-open 并记日志；--allow-helm-tab 放行并留痕 override。
    """
    if str(args.role).strip().lower() == "helm":
        return None  # 总舵换舵允许在总舵 tab 内启动
    pane = str(getattr(args, "pane", "") or "").strip()
    if not pane:
        return None
    info = resolve_helm_tab(config, root)
    if info["reason"]:
        _log_helm_tab(root, "start", info, pane=pane, result="unresolved")
        args._helm_tab_guard = "unknown"  # fail-open：解析不到不误伤但留痕
        return None
    target_tab = pane_tab_id(pane)
    if not target_tab:
        _log_helm_tab(root, "start", info, pane=pane, result="unknown-pane")
        args._helm_tab_guard = "unknown"
        return None
    if target_tab != info["tab"]:
        args._helm_tab_guard = "clean"
        return None
    if getattr(args, "allow_helm_tab", False):
        _log_helm_tab(root, "start", info, pane=pane, result="override",
                      before=target_tab)
        args._helm_tab_guard = "blocked"
        args._helm_tab_override = {"helmTab": info["tab"], "before": target_tab,
                                   "after": None}
        return None
    _log_helm_tab(root, "start", info, pane=pane, result="blocked")
    message = (
        f"目标 pane {pane} 与总舵 {info['agent']}（pane {info['pane']}）"
        f"同在 tab「{info['label'] or info['tab']}」。\n"
        + _helm_tab_hint(root, args.role, info))
    if args.json:
        print_json({"errors": [message]})
    print(f"[拒绝] {message}", file=sys.stderr)
    return 2


def _helm_tab_after(args: argparse.Namespace) -> None:
    """T118：override 启动后记录目标 pane 的落点 tab（前后状态留痕）。"""
    override = getattr(args, "_helm_tab_override", None)
    if not override:
        return
    after_tab = pane_tab_id(str(getattr(args, "pane", "") or ""))
    override["after"] = {"tab": after_tab,
                         "sameAsHelm": after_tab == override["helmTab"]}


def _warn_pane_split_helm_tab(root: Path, pane: str) -> None:
    """T118：split 源 pane 在总舵 tab 时告警不阻断（worker 应走独立 tab）。"""
    try:
        config = load_config(root)
    except DispatchError:
        return  # 非项目目录：保持 split 原行为
    info = resolve_helm_tab(config, root)
    if info["reason"]:
        _log_helm_tab(root, "split", info, pane=pane, result="unresolved",
                      source=pane)
        return
    target_tab = pane_tab_id(pane)
    if not target_tab or target_tab != info["tab"]:
        return
    print(
        "dispatch: 警告：源 pane "
        f"{pane} 在总舵 tab「{info['label'] or info['tab']}」——仅为临时操作，"
        "worker 请用独立 tab（dispatch.py tab create ...，见 dispatch.py start --help）。",
        file=sys.stderr)
    _log_helm_tab(root, "split", info, pane=pane, result="warn", source=pane)


# ---------------------------------------------------------------------------
# 注册表与 agent-log
# ---------------------------------------------------------------------------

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
    return data if isinstance(data, dict) else {}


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
        match = [entry for entry in entries if isinstance(entry, dict) and entry.get("id") == role_id] \
            if isinstance(entries, list) else []
        if not match:
            errors.append(f"自定义角色 {role_id} 未在 hooks.customRoles 登记（禁用）")
        elif not match[0].get("enabled"):
            errors.append(f"自定义角色 {role_id} 在 hooks.customRoles 中未启用")
    return errors


def run_id() -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + secrets.token_hex(3)


# ---------------------------------------------------------------------------
# 子命令
# ---------------------------------------------------------------------------

def print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def print_runtime_resolution_human(report: dict) -> None:
    source = report.get("runtimeResolvedFrom")
    if source == "flag":
        print("runtime 来源：--runtime 显式指定")
    elif source == "single-runtime":
        print("runtime 来源：仅一套 runtime 存在该角色（未指定 --runtime）")
    elif source == "registry":
        print("runtime 自动解析：registry（未指定 --runtime，配置未指定 backend，"
              "按注册表最新启动记录）")
    elif isinstance(source, str) and source.startswith("config:roles."):
        print(f"runtime 自动解析：{source}（未指定 --runtime，按 agents.roles 配置 backend）")
    elif source == "config:default":
        print("runtime 自动解析：config:default（未指定 --runtime，"
              "按 agents.default 配置 backend）")


def print_compose_human(report: dict) -> None:
    print(f"组合角色：{report['role']}（{report['runtime']}，delivery={report['delivery']}）")
    print_runtime_resolution_human(report)
    if report["baseSource"]:
        print(f"基类：{report['baseSource']} sha256={report['baseSha256']}")
    print(f"项目覆盖：{report['overlayPath']} sha256={report['overlaySha256']}")
    print(f"组合 sha256：{report['composedSha256']}")
    print(f"base 标题：{', '.join(report['baseHeadings'])}")
    print(f"追加标题：{', '.join(report['appendedHeadings'])}")
    print(f"组合 gates：{report['composedGates']}")
    if report["duplicateHeadings"]:
        print(f"重复标题（H2–H6）：{report['duplicateHeadings']}")
    for warning in report.get("warnings", []):
        print(f"[警告] {warning}")
    if report["protectedHeadingConflicts"]:
        print(f"受保护标题冲突：{report['protectedHeadingConflicts']}")
    for error in report["errors"]:
        print(f"[拒绝] {error}")


def cmd_compose(args: argparse.Namespace, root: Path) -> int:
    outcome = build_compose(root, args.role, args.runtime)
    if args.json:
        print_json(outcome.report)
    else:
        print_compose_human(outcome.report)
    return 0 if outcome.ok else 1


def _log_first_inject(root: Path, name: str, role_id: str, runtime: str,
                      digest: str | None = None) -> None:
    """T143：首注入标记行（guard 据此切新判据；claude 额外带 digest 对账）。"""
    row = {
        "ts": utc_now(),
        "action": "prompt",
        "agent": name,
        "role": role_id,
        "runtime": runtime,
        "delivery": "composed-agent",
        "focus": "first-inject",
        "kind": "first-report",
        "sender": sender_agent_name(),
        "task": None,
        "result": "ok",
    }
    if digest:
        row["message_digest"] = digest
    append_log(root, row)


def deliver_qoder(outcome: ComposeOutcome, name: str, pane: str,
                  run_dir: Path, permission_mode: str | None,
                  model: str | None = None) -> dict:
    run_dir.mkdir(parents=True, exist_ok=True)
    qoder_dir = run_dir / "qoder"
    qoder_dir.mkdir(parents=True, exist_ok=True)
    composed_path = run_dir / f"{outcome.role_id}.md"
    base_path = qoder_dir / "base.md"
    overlay_path = qoder_dir / "overlay.md"
    composed_path.write_text(outcome.composed_body, encoding="utf-8")
    base_path.write_text(outcome.rendered_base_body, encoding="utf-8")
    overlay_path.write_text(outcome.rendered_overlay_body, encoding="utf-8")
    agent_rel = composed_agent_rel("qoder", outcome.role_id)
    agent_path = outcome.root / agent_rel
    if not agent_path.is_file() or outcome.composed_body not in agent_path.read_text(encoding="utf-8"):
        raise DispatchError(
            f"组合基础代理缺失或过期：{agent_rel.as_posix()}；先运行 init --yes 或 upgrade --apply")
    argv = [
        "herdr", "agent", "start", name,
        "--kind", "qodercli",
        "--pane", pane,
        "--",
        "--agent", f"crew-{outcome.role_id}",
    ]
    for tool in outcome.disallowed_tools:
        argv.extend(["--disallowed-tools", tool])
    if model:
        argv.extend(["-m", model])
    if permission_mode:
        argv.extend(["--permission-mode", permission_mode])
    # Qoder 会话名对齐 Herdr/dispatch 启动名，保证 SendMessage/peer 可互认
    argv.extend(["--name", name])
    # 工单 08 建议 4：deliver 在 cmd_start 的 registry.lock 临界区内执行，
    # herdr 调用必须带上界（防持锁卡死；超时按 rc=3 报出，不静默）。
    run_herdr(argv, timeout=HERDR_LOCKED_TIMEOUT)
    _log_first_inject(outcome.root, name, outcome.role_id, "qoder")
    return {
        "delivery": "composed-agent",
        "composePath": str(run_dir),
        "promptPath": str(composed_path),
        "composedPath": str(agent_path),
        "agentFile": str(agent_path),
    }


def deliver_opencode(outcome: ComposeOutcome, name: str, pane: str, run_dir: Path,
                     model: str | None = None) -> dict:
    run_dir.mkdir(parents=True, exist_ok=True)
    composed_path = run_dir / f"{outcome.role_id}.md"
    composed_path.write_text(outcome.composed_body, encoding="utf-8")
    agent_rel = composed_agent_rel("opencode", outcome.role_id)
    agent_path = outcome.root / agent_rel
    if not agent_path.is_file() or outcome.composed_body not in agent_path.read_text(encoding="utf-8"):
        raise DispatchError(
            f"组合基础代理缺失或过期：{agent_rel.as_posix()}；先运行 init --yes 或 upgrade --apply")
    run_herdr([
        "herdr", "agent", "start", name,
        "--kind", "opencode",
        "--pane", pane,
        "--",
        "--agent", f"crew-{outcome.role_id}",
        *(["-m", model] if model else []),
    ], timeout=HERDR_LOCKED_TIMEOUT)  # 工单 08 建议 4：持锁上界
    _log_first_inject(outcome.root, name, outcome.role_id, "opencode")
    return {
        "delivery": "composed-agent",
        "composePath": str(run_dir),
        "promptPath": str(composed_path),
        "composedPath": str(agent_path),
        "agentFile": str(agent_path),
    }


# claude CLI permission-mode 枚举（snake → camel）；未知值原样透传
CLAUDE_PERMISSION_MODE_ALIASES = {
    "bypass_permissions": "bypassPermissions",
    "accept_edits": "acceptEdits",
    "default": "default",
    "plan": "plan",
}

# 首注入消息（沿 helm-9 过渡验证路径；与 handover-helm9.md 实录同口径）
# T111/FB-082：首报后必须执行已收工单——新工位派单会先入队，首报后由 guard
# 或总舵 `prompt --flush` 重投；角色不得把「首报前不接新活」延伸成「首报后等确认」。
# 2.2.108/P0：首注入只留身份与入口；首报/blocked/禁交互/读取纪律由角色文件
# 承担，模板不再复述（≤120B）。
CLAUDE_FIRST_INJECT_TEMPLATE = (
    "你是 {name}（{role}）。工单在本次注入消息中，按角色规则执行。"
)
# T187/T192：启动只注入脚本摘要（角色摘要 + 任务表），不注入完整角色/规则；
# 摘要注入失败时只读角色摘要，不整读角色文件。
CLAUDE_READ_ENTRY = (
    "启动摘要注入失败时，跑 `python3 scripts/crew-read.py role {role} --json` 只读角色摘要"
    "（≤2KB），再跑 `python3 scripts/crew-read.py task`（fallback）读任务三视图；"
    "常规任务查询用 `python3 scripts/crew-ops.py task running|open|ready`（详情 "
    "`task show <id>`）；不整读角色文件，摘要不足用 `crew-read.py rule <编号|关键词>` "
    "或定向读文件片段。"
)
CLAUDE_READ_ENTRY_INJECTED = "摘要不足用 crew-read.py 取段。\n"
FIRST_INJECT_SUMMARY_TIMEOUT = 10.0
FIRST_INJECT_SUMMARY_MAX_BYTES = 6 * 1024
# T154：非总舵角色禁用交互式选择框，遇阻一律 blocked 回执上报总舵；
# 总舵是 Captain 唯一对话入口，保留提问与选择能力。
CLAUDE_DIALOG_RULE = (
    "禁止使用交互式选择框、提问工具或「请确认后继续」式等待；"
    "需要人工决策、授权或权限时立即停止当前动作，按 blocked 回执"
    "（--missing 写清事实/授权/数据/环境）上报总舵，不在原地等待。"
)
CLAUDE_DIALOG_RULE_HELM = "确有不明确一次问清后按工单默认继续。"

# T111/FB-082：新工位首报窗口（start 后 N 秒内、尚无成功 prompt 的派单先入队，
# 避免与「读角色 + 首报」首轮并发注入被吞；首报后由 `prompt --flush` 重投）。
FIRST_REPORT_QUEUE_SECONDS = 900
# 排队派单最长自动重投年龄：超过即按旧工单处理（降级人工，不再自动投递）。
# 比首报窗口宽（1h），避免慢首报（读角色 + 上下文）被误判过期而重新停滞。
PROMPT_QUEUE_MAX_AGE_SECONDS = 3600
# P0/FB-032：start --message-file 就绪即投的等待上限（秒）；环境变量供测试置 0。
START_MESSAGE_READY_TIMEOUT_SECONDS = float(
    os.environ.get("CREW_START_MESSAGE_READY_TIMEOUT", "30"))
START_MESSAGE_POLL_SECONDS = 0.5
# 队列项 deadline 的默认时长：与首报窗口一致，超时由 guard fail-loud 升级。
START_MESSAGE_DEADLINE_SECONDS = FIRST_REPORT_QUEUE_SECONDS
# T135：队列 flush 去重窗口——同 task + 同 message 摘要在窗口内已投过则跳过，
# 修复「队列重投 + 人工重投」叠发（审计 6/22 重复投递）。
PROMPT_DEDUPE_WINDOW_SECONDS = 600


def message_digest(message: str) -> str:
    """派单正文摘要（前缀前计算，flush 与日志同口径）。"""
    return hashlib.sha256(str(message).encode("utf-8")).hexdigest()[:16]


def recent_prompt_digests(root: Path, agent: str,
                          now: float | None = None) -> dict[str, set[str]]:
    """窗口内该 agent 已到达工位的工单摘要 → 已投 task 集合。

    T139：去重键 = 正文摘要相同且（任一方 task 为空或 task 相同）。纯 digest
    会让不同 task 的同文派单（如多条「继续」）互相吞掉。
    T197/FB-129：只收实际送达记录；enqueue / start-message 及 delivery=queued
    的排队行不算已投，避免首报窗口内的工单被 flush 误跳过而丢单。
    """
    path = crew_dir(root) / "agent-log.jsonl"
    cutoff = (now if now is not None else time.time()) - PROMPT_DEDUPE_WINDOW_SECONDS
    found: dict[str, set[str]] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return found
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("agent") != agent:
            continue
        if row.get("action") != "prompt":
            continue
        if row.get("result") not in ("ok", "queued"):
            continue
        if row.get("source") in ("enqueue", "start-message"):
            continue
        delivery = str(row.get("delivery") or "").strip().lower()
        if delivery in ("queued", "none"):
            continue
        if row.get("result") == "queued" and not delivery:
            continue
        ts = parse_iso_ts(row.get("ts"))
        if ts is None:
            continue
        if ts < cutoff:
            break
        digest = row.get("message_digest")
        if digest:
            found.setdefault(str(digest), set()).add(
                str(row.get("task") or "").strip())
    return found


def _digest_task_match(sent_tasks: set[str] | None, task: str | None) -> bool:
    """T139：同摘要是否与本次 task 视为重复（任一方 task 空或 task 相同）。"""
    if sent_tasks is None:
        return False
    current = str(task or "").strip()
    if not current:
        return True
    return any(not sent_task or sent_task == current
               for sent_task in sent_tasks)


def _queue_contains(rows: list, item: dict) -> bool:
    """排队/未投集合是否已有等价条目（T139：正文摘要 + task 口径）。

    enqueue / recover_prompt_inflight / _restore_prompt_queue 共用：只吞
    「正文相同且任一方 task 空或 task 相同」的条目，同文不同 task 均保留。
    """
    message = str(item.get("message") or "")
    if not message:
        return False
    digest = message_digest(message)
    for row in rows:
        if not isinstance(row, dict):
            continue
        other = str(row.get("message") or "")
        if not other or message_digest(other) != digest:
            continue
        if _digest_task_match({str(row.get("task") or "").strip()},
                              item.get("task")):
            return True
    return False


def _log_prompt_dedupe_skip(root: Path, agent: str, task: str | None,
                            digest: str, info: dict) -> None:
    append_log(root, {
        "ts": utc_now(),
        "action": "prompt",
        "agent": agent,
        "role": info.get("role"),
        "runtime": info.get("runtime"),
        "delivery": "none",
        "focus": "dedupe-skip",
        "sender": sender_agent_name(),
        "task": task,
        "message_digest": digest,
        "result": "dedupe-skip",
        "reason": f"窗口内已投递相同 task+正文（≤{PROMPT_DEDUPE_WINDOW_SECONDS}s）",
    })


def _flush_deliver_one(args: argparse.Namespace, info: dict, ctx_note: str,
                       root: Path, item: dict, focused_empty: bool,
                       seen: dict[str, set[str]], compact: bool = False) -> bool:
    """flush 单条：窗口内已有同摘要且 task 相容的到达记录则跳过（T139）。

    T144/P2-2：compact 与 receipt_required 按队列项取，不按整批 flush 参数。
    """
    # T236：prompt 三处校验之三——flush 重投前复检；跨仓整批中止并保留队列。
    _repo_guard_prompt(args, root)
    message = str(item["message"])
    task = item.get("task")
    digest = message_digest(message)
    dedupe = item.get("dedupe") if isinstance(item.get("dedupe"), dict) else {}
    dispatch_id = str(dedupe.get("dispatch_id") or "")
    if dispatch_id:
        # T235/plan 3.7：队列 flush 按 dispatch_id 复核，已投/已改派丢弃。
        status = dispatch_dedupe.status_of(crew_dir(root), dispatch_id)
        if status in ("delivered", "superseded", "done"):
            _log_queue_dispatch_skip(root, args.agent, item, dispatch_id, status)
            return False
    matched = _digest_task_match(seen.get(digest), task)
    if matched and not getattr(args, "force", False):
        _log_prompt_dedupe_skip(root, args.agent, task, digest, info)
        print(f"跳过重复派单（窗口内已投）：{args.agent} task={task}",
              file=sys.stderr)
        return False
    if matched:
        append_log(root, {
            "ts": utc_now(), "action": "prompt", "agent": args.agent,
            "role": info.get("role"), "runtime": info.get("runtime"),
            "delivery": "none", "focus": "dedupe-force",
            "sender": sender_agent_name(), "task": task,
            "message_digest": digest, "result": "dedupe-force",
            "reason": "flush --force 显式放行窗口内同 task+正文",
        })
    receipt_required = bool(item.get("receipt_required", True))
    try:
        _prompt_deliver(args, info, ctx_note, receipt_required, root, message,
                        focused_empty=focused_empty, task=task,
                        queued_flush=True, compact=compact, source="flush",
                        dispatch_id=dispatch_id or None)
    except DispatchError:
        if dispatch_id:
            dispatch_dedupe.mark(crew_dir(root), dispatch_id, "failed")
        raise
    seen.setdefault(digest, set()).add(str(task or "").strip())
    return True


def _log_queue_dispatch_skip(root: Path, agent: str, item: dict,
                             dispatch_id: str, status: str) -> None:
    """T235：排队项对应派单已投递/已改派，丢弃重投并留审计。"""
    append_log(root, {
        "ts": utc_now(), "action": "prompt", "agent": agent,
        "task": item.get("task"), "delivery": "none",
        "result": "queue-dispatch-skip",
        "reason": f"dispatch {dispatch_id} 状态 {status}，丢弃排队重投",
    })


def prompt_queue_path(root: Path, agent: str) -> Path:
    return crew_dir(root) / "prompt-queue" / f"{agent}.json"


def prompt_queue_lock_path(root: Path, agent: str) -> Path:
    """enqueue / flush / restore 共用同一把 flock（按 agent 串行）。"""
    return prompt_queue_path(root, agent).with_suffix(".lock")


def parse_iso_ts(value: object) -> float | None:
    try:
        ts = datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return None
    return ts.replace(tzinfo=timezone.utc).timestamp()


def iso_after(seconds: float) -> str:
    """当前时刻 + seconds 的 UTC ISO（队列 deadline 用）。"""
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def prompt_queue_rows(root: Path, now: float | None = None) -> list[dict]:
    """P0/FB-032：排队消息只读快照（status/list 观测用，不改队列）。

    每条队列文件输出一个 agent 行：source/task/count/age/deadline/reason。
    损坏队列也显式可见，避免「文件在但没人知道」。
    """
    now = time.time() if now is None else now
    base = crew_dir(root) / "prompt-queue"
    try:
        paths = sorted([*base.glob("*.json"), *base.glob("*.json.inflight-*")])
    except OSError:
        return []
    rows: list[dict] = []
    for path in paths:
        inflight = ".json.inflight-" in path.name
        agent = (path.name.split(".json.inflight-", 1)[0]
                 if inflight else path.stem)
        try:
            data = load_json(path)
        except (OSError, ValueError) as exc:
            rows.append({
                "agent": agent, "source": "?", "task": None, "count": 0,
                "ageSeconds": None, "deadline": None,
                "file": path.name, "inflight": inflight,
                "reason": f"队列损坏：{exc}",
            })
            continue
        items = data.get("messages") if isinstance(data, dict) else None
        items = [item for item in (items or [])
                 if isinstance(item, dict) and item.get("message")]
        if not items:
            continue
        first = min(items, key=lambda item: (
            parse_iso_ts(item.get("ts")) or now))
        ts = parse_iso_ts(first.get("ts"))
        deadline = first.get("deadline")
        deadline_ts = parse_iso_ts(deadline) if deadline else None
        source = str(first.get("source") or "enqueue")
        if deadline_ts is not None and deadline_ts <= now:
            reason = "已过截止时间（待调用方升级/人工处置）"
        elif source == "start-message":
            reason = "首单待投（不依赖首报，agent 就绪即 flush）"
        else:
            reason = "首报窗口排队，待 flush"
        rows.append({
            "agent": agent,
            "source": source,
            "task": first.get("task"),
            "count": len(items),
            "ageSeconds": int(now - ts) if ts is not None else None,
            "deadline": deadline,
            "file": path.name,
            "inflight": inflight,
            "reason": reason,
        })
    return rows


def _prompt_is_first_report_pending(root: Path, agent: str, info: dict) -> bool:
    """目标是否处于「新工位首报未完成」窗口。

    判定只看 agent-log（dispatch 生命周期真源）：取最近一次 start 事件簇的
    首次出现时间（同一次 start 可能落多行，含末尾 baseRef 行，按 60s 时间簇
    归并），其后出现 result=ok 的 prompt 即视为首报完成。时钟/日志异常一律
    返回 False（回退既有直投行为，不阻塞派单）。
    """
    role = str((info or {}).get("role") or "").strip().lower()
    if role in ("helm", "firstmate"):
        return False
    path = crew_dir(root) / "agent-log.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    start_ts: list[float] = []
    last_ok_ts: float | None = None
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("agent") != agent:
            continue
        ts = parse_iso_ts(row.get("ts"))
        if ts is None:
            continue
        if row.get("action") == "start":
            start_ts.append(ts)
        elif row.get("action") == "prompt" and row.get("result") == "ok":
            last_ok_ts = ts if last_ok_ts is None else max(last_ok_ts, ts)
    if not start_ts:
        return False
    # 同一次 start 的中间行与末尾 baseRef 行可能被首报 prompt/ok 隔开；
    # 按时间簇归并，取最近一簇的首次出现时间作为窗口起点。
    start_ts.sort()
    episode_first = start_ts[0]
    previous = start_ts[0]
    for ts in start_ts[1:]:
        if ts - previous > 60:
            episode_first = ts
        previous = ts
    if last_ok_ts is not None and last_ok_ts >= episode_first:
        return False
    age = time.time() - episode_first
    return 0 <= age <= FIRST_REPORT_QUEUE_SECONDS


def enqueue_prompt(root: Path, agent: str, message: str, receipt_required: bool,
                   task: str | None, compact: bool = False,
                   source: str = "enqueue",
                   deadline: str | None = None,
                   meta: dict | None = None) -> Path:
    """把首报窗口内的派单原子追加到 `<crew-dir>/prompt-queue/<agent>.json`。

    P1-1：与 flush/restore 共用同一 flock，读改写串行；损坏 JSON 显式报错且
    不覆盖，结构空/非法则视为空队列重置（无可保留消息）。
    T144/P2-2：compact 语义随队列项落盘（flush 逐条生效，整批 --compact 被拒）。
    T223：`source` 随项落盘，ctx 未知放行时写入审计（task/source/pane）；
    `start-message` 标记 `start --message-file` 首单。"""
    path = prompt_queue_path(root, agent)
    lock_path = prompt_queue_lock_path(root, agent)
    path.parent.mkdir(parents=True, exist_ok=True)
    with crew_util.file_lock(lock_path):
        data = None
        if path.is_file():
            try:
                data = load_json(path)
            except (OSError, ValueError) as exc:
                raise DispatchError(
                    f"排队消息损坏，拒绝覆盖（{path}）：{exc}", 1) from exc
        if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
            data = {"agent": agent, "messages": []}
        if _queue_contains(data["messages"], {"message": message, "task": task}):
            return path
        item = {
            "message": message,
            "receipt_required": bool(receipt_required),
            "task": task,
            "sender": sender_agent_name(),
            "ts": utc_now(),
            "compact": bool(compact),
            "source": source,
        }
        if deadline:
            item["deadline"] = deadline
        if meta:
            item["dedupe"] = {key: value for key, value in meta.items()
                              if value not in (None, "")}
        data["messages"].append(item)
        write_json_atomic(path, data)
    return path


def load_prompt_queue(path: Path) -> list[dict]:
    """读取排队消息。

    - JSON 损坏 → DispatchError（显式报错，保留文件供人工处理，不静默清空）；
    - 结构非法/空队列 → unlink 并返回空（避免 guard 每 10 分钟空转）。
    """
    if not path.is_file():
        return []
    try:
        data = load_json(path)
    except (OSError, ValueError) as exc:
        raise DispatchError(f"排队消息损坏（{path}）：{exc}", 1) from exc
    messages = data.get("messages") if isinstance(data, dict) else None
    if not isinstance(messages, list):
        path.unlink(missing_ok=True)
        return []
    valid = [item for item in messages
             if isinstance(item, dict) and item.get("message")]
    if not valid:
        path.unlink(missing_ok=True)
    return valid


def prompt_queue_is_stale(messages: list[dict], path: Path) -> bool:
    """任一条排队消息超过自动重投窗口即视为旧工单（P2-4）。

    T111 round-3 Decisions：fresh/stale 混合队列不拆分，任一条超龄即整体
    转人工（保守，避免旧工单被自动重复投递）；行为正确，保持不拆。
    """
    now = time.time()
    for item in messages:
        ts = parse_iso_ts(item.get("ts"))
        if ts is None:
            try:
                ts = path.stat().st_mtime
            except OSError:
                ts = now
        if now - ts > PROMPT_QUEUE_MAX_AGE_SECONDS:
            return True
    return False


def prompt_queue_inflight_paths(root: Path, agent: str) -> list[Path]:
    base = prompt_queue_path(root, agent)
    try:
        return sorted(base.parent.glob(base.name + ".inflight-*"))
    except OSError:
        return []


# T116：inflight 认领租约。owner pid 存活且租约内视为「正在投递」，后到 flush
# 不得把它当孤儿恢复（否则同批重复投递）；pid 消失或租约过期才按中断恢复。
PROMPT_INFLIGHT_LEASE_SECONDS = 300


def _inflight_claimed(path: Path, now: float | None = None) -> bool:
    """inflight 是否仍由存活 owner 持有（文件名约定 `.inflight-<pid>-<time_ns>`）。"""
    _, sep, tag = str(path.name).rpartition(".inflight-")
    if not sep:
        return False
    pid_text, _, ns_text = tag.partition("-")
    try:
        pid = int(pid_text)
        created_ns = int(ns_text)
    except ValueError:
        return False
    if pid <= 0 or created_ns <= 0:
        return False
    current = time.time() if now is None else now
    age = current - created_ns / 1_000_000_000
    if age < 0 or age > PROMPT_INFLIGHT_LEASE_SECONDS:
        return False
    # pid 存活判定唯一实现（坏/超大 pid 由 pid_alive 吞掉，不抛 OverflowError）。
    return crew_util.pid_alive(pid)


def recover_prompt_inflight(root: Path, agent: str) -> int:
    """中断残留 .inflight 并回主队列（必须在 per-agent flock 内调用）。

    - 主队列缺失 → 以 inflight 重建；存在 → 合并去重（at-least-once）；
    - T116：owner pid 存活且租约内的在途 inflight 跳过（后到 flush 不重复投）；
    - inflight 损坏/格式非法 → DispatchError rc=2（保留文件转人工告警）；
    - 空 inflight → 清理。返回恢复的原始条数（供告警，可能含重复投递）。
    """
    base = prompt_queue_path(root, agent)
    inflights = prompt_queue_inflight_paths(root, agent)
    if not inflights:
        return 0
    # T116：只恢复 owner 已消失或租约过期的 inflight；在途认领保持原样。
    orphans = [path for path in inflights if not _inflight_claimed(path)]
    if not orphans:
        return 0
    recovered: list[dict] = []
    for path in orphans:
        try:
            data = load_json(path)
        except (OSError, ValueError) as exc:
            raise DispatchError(
                f"中断残留 inflight 损坏，转人工（{path}）：{exc}", 2) from exc
        messages = data.get("messages") if isinstance(data, dict) else None
        if not isinstance(messages, list):
            raise DispatchError(
                f"中断残留 inflight 格式非法，转人工（{path}）", 2)
        recovered.extend(
            item for item in messages
            if isinstance(item, dict) and item.get("message"))
    current = load_prompt_queue(base) if base.is_file() else []
    merged = list(current)
    for item in recovered:
        if not _queue_contains(merged, item):
            merged.append(item)
    if merged:
        write_json_atomic(base, {"agent": agent, "messages": merged})
    else:
        base.unlink(missing_ok=True)
    for path in orphans:
        path.unlink(missing_ok=True)
    return len(recovered)


def _restore_prompt_queue(path: Path, inflight: Path,
                          remaining: list[dict]) -> None:
    """flush 失败时把未投消息并回队列（锁内，不覆盖 flush 期间新入队消息）。"""
    if not remaining:
        inflight.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with crew_util.file_lock(path.with_suffix(".lock")):
        data = {"agent": path.stem, "messages": []}
        if path.is_file():
            try:
                current = load_json(path)
            except (OSError, ValueError) as exc:
                print(f"排队消息恢复失败（保留 {inflight}）：{exc}", file=sys.stderr)
                return
            if (isinstance(current, dict)
                    and isinstance(current.get("messages"), list)):
                data = current
        existing = data["messages"]
        for item in remaining:
            if not _queue_contains(existing, item):
                existing.append(item)
        write_json_atomic(path, data)
    inflight.unlink(missing_ok=True)


def first_inject_summary(root: Path, role: str, runtime: str = "claude") -> str:
    """T187：首注入前生成脚本摘要（角色摘要 + 任务表，≤6KB）；失败返回空串降级。"""
    script = root / "scripts" / "crew-read.py"
    if not script.is_file():
        return ""
    commands = (("role", role, "--runtime", runtime), ("task",))
    parts: list[str] = []
    for args in commands:
        try:
            proc = subprocess.run(
                [sys.executable, str(script), *args, "--root", str(root)],
                cwd=str(root), capture_output=True, text=True,
                timeout=FIRST_INJECT_SUMMARY_TIMEOUT, check=False)
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode == 0 and proc.stdout.strip():
            parts.append(proc.stdout.strip())
    data = "\n\n".join(parts).encode("utf-8")
    if len(data) > FIRST_INJECT_SUMMARY_MAX_BYTES:
        data = data[:FIRST_INJECT_SUMMARY_MAX_BYTES]
    return data.decode("utf-8", errors="ignore")


def deliver_claude(outcome: ComposeOutcome, name: str, pane: str,
                   run_dir: Path, permission_mode: str | None,
                   model: str | None = None) -> dict:
    """claude 交互工位交付：herdr `--kind claude` 短参数启动 + 首条消息注入
    `.claude/agents/crew-<role>.md` 角色装配（R5：沿 helm-9 过渡验证路径）。

    首注入不查聚焦/审批守卫：工位为 dispatch 刚创建的新 pane（不聚焦），
    新工位不存在审批对话框；注入失败不回滚启动（agent 已在运行），显式报错
    给出人工补注入命令（不静默）。"""
    run_dir.mkdir(parents=True, exist_ok=True)
    composed_path = run_dir / f"{outcome.role_id}.md"
    composed_path.write_text(outcome.composed_body, encoding="utf-8")
    agent_rel = composed_agent_rel("claude", outcome.role_id)
    agent_path = outcome.root / agent_rel
    if not agent_path.is_file() or outcome.composed_body not in agent_path.read_text(encoding="utf-8"):
        raise DispatchError(
            f"组合基础代理缺失或过期：{agent_rel.as_posix()}；先运行 init --yes 或 upgrade --apply")
    argv = [
        "herdr", "agent", "start", name,
        "--kind", "claude",
        "--pane", pane,
    ]
    tail: list[str] = []
    # T154 工具层：把角色 frontmatter 的 disallowedTools 真正下发到交互工位
    # （首注入只让 agent 读角色文件，frontmatter 本身不生效）。
    disallowed = parse_list(
        getattr(outcome, "base_frontmatter", None) or {}, "disallowedTools")
    # T154：非总舵角色工具层兜底——自定义角色即使未声明也禁用交互式选择框。
    if outcome.role_id != "helm" and "AskUserQuestion" not in disallowed:
        disallowed.append("AskUserQuestion")
    if disallowed:
        tail.extend(["--disallowedTools", *disallowed])
    mode = (permission_mode or "").strip()
    if mode:
        tail.extend(["--permission-mode",
                     CLAUDE_PERMISSION_MODE_ALIASES.get(mode, mode)])
    if model:
        tail.extend(["--model", model])
    if tail:
        argv.extend(["--"] + tail)
    run_herdr(argv, timeout=HERDR_LOCKED_TIMEOUT)  # 工单 08 建议 4：持锁上界
    # 2.2.108/P0：模板只留身份与入口；首报/blocked/禁交互/读取纪律由角色文件
    # 承担，避免首注入重复（≤120B）。
    summary = first_inject_summary(outcome.root, outcome.role_id)
    first_message = CLAUDE_FIRST_INJECT_TEMPLATE.format(
        name=name, role=outcome.role_id)
    if summary:
        first_message = f"【启动摘要（脚本生成，≤6KB）】\n{summary}\n\n{first_message}"
    try:
        run_herdr(["herdr", "agent", "prompt", name, first_message],
                  timeout=HERDR_LOCKED_TIMEOUT)
    except DispatchError:
        raise DispatchError(
            f"{name} 已启动但角色装配未注入（herdr prompt 失败）；人工补注入："
            f"herdr agent prompt {name} '先跑 python3 scripts/crew-read.py role "
            f"{outcome.role_id} --json 读角色摘要，再按其履职'")
    # T135/P2-3：首注入也记 digest，供队列 flush 跨渠道对账（不只认 _prompt_deliver）。
    # T143：kind=first-report 为首报识别标记（新旧判据切换）。
    _log_first_inject(outcome.root, name, outcome.role_id, "claude",
                      message_digest(first_message))
    # T139：排队工单一律等首报后由 guard `prompt --flush` 重投，不在启动路径
    # 直投——启动直投会绕过首报/聚焦/审批门，且无锁读改写会吞并发 enqueue。
    return {
        "delivery": "composed-agent",
        "composePath": str(run_dir),
        "promptPath": str(composed_path),
        "composedPath": str(agent_path),
        "agentFile": str(agent_path),
        "firstInject": agent_rel.as_posix(),
    }


def resolve_permission_mode(config: dict, explicit: str | None) -> tuple[str, str]:
    """qoder/claude 权限模式解析：显式 > 配置 agents.permissionMode > 空（通道默认）。

    2.2.32/T76/C2 起 dispatch start 拒绝手传 --permission-mode（cmd_start 入口
    rc=2），explicit 实参恒为 None——保留参数仅供既有调用方/测试直调。"""
    explicit = (explicit or "").strip()
    if explicit:
        return explicit, "explicit"
    agents = config.get("agents")
    if isinstance(agents, dict):
        configured = agents.get("permissionMode")
        if isinstance(configured, str) and configured.strip():
            return configured.strip(), "config-default"
    return "", ""


def resolve_model_from_config(config: dict, role: str) -> tuple[str, str]:
    """模型按 agents 配置级联解析（2.2.32/T76/C2；级联范式复用 crew-claude）：
    `agents.roles.<role>` > `agents.default`，三栈 backend 通用（backend 校验归
    compose/角色模板，此处不硬校验 backend==claude）。返回 (model, source)；
    model 空串合法（通道默认，不传 --model/-m）；无 agents 配置回落空串。"""
    agents = config.get("agents")
    if not isinstance(agents, dict):
        return "", "default"
    roles = agents.get("roles")
    entry = roles.get(role) if isinstance(roles, dict) else None
    if isinstance(entry, dict) and isinstance(entry.get("model"), str):
        model = entry["model"].strip()
        if model:
            return model, f"roles.{role}"
    default = agents.get("default")
    if isinstance(default, dict) and isinstance(default.get("model"), str):
        return default["model"].strip(), "default"
    return "", "default"


def _start_reject_lifecycle_args(args: argparse.Namespace) -> int | None:
    """2.2.32/T76/C2：生命周期参数只从配置解析，手传一律拒绝。"""
    if (args.model or "").strip():
        message = ("dispatch start 不再接受手传 --model：模型由配置解析"
                   "（orchestration.json agents.roles.<role> > agents.default）；"
                   "请改配置后重试。")
        if args.json:
            print_json({"errors": [message]})
        print(f"[拒绝] {message}", file=sys.stderr)
        return 2
    if (args.permission_mode or "").strip():
        message = (
            "dispatch start 不再接受手传 --permission-mode：权限模式由配置/模板解析"
            "（qoder/claude：orchestration.json agents.permissionMode；opencode：角色"
            "模板 frontmatter）；请改配置后重试。")
        if args.json:
            print_json({"errors": [message]})
        print(f"[拒绝] {message}", file=sys.stderr)
        return 2
    return None


def _start_load_config(args: argparse.Namespace,
                       root: Path) -> tuple[dict, int | None]:
    config = load_config(root)
    preflight = config_preflight_errors(root, config)
    if preflight:
        if args.json:
            print_json({"errors": preflight})
        for error in preflight:
            print(f"[拒绝] {error}", file=sys.stderr)
        return config, 1
    return config, None


def _start_capacity_guard(args: argparse.Namespace, root: Path,
                          config: dict) -> tuple[dict, int | None]:
    """2.2.31 工单 07B：工位容量硬检查（B1/B2）。

    registry.lock 临界区内取 live herdr 计数（timeout 上界）：>hard 拒建
    （rc=1，文案列计数+清单+--force 用法+勿先 tab create）；role=helm 豁免
    （换舵是替换、净工位不增，D7 B1）；--force 人工覆盖放行；锁忙（rc=3）与
    容量拒建（rc=1）可区分。拒建发生在组合之前（省组合开销）；capacity_row
    经 agent-log start 行留痕。
    """
    helm_name = str((config.get("helm") or {}).get("agentName") or "").strip()
    capacity_row: dict = {}
    with registry_lock(root):
        live_agents = herdr_agents_locked()
        cap = crew_capacity.count_crew_agents(live_agents, root, helm_name)
        capacity_cfg = crew_capacity.load_capacity_config(root)
        capacity_before = cap["total"]
        # T237：同类门复用本次计数，避免二次统计（不改返回结构，测试口径不变）
        args._capacity_before = capacity_before
        args._capacity_warn = capacity_cfg["warn"]
        args._live_agent_names = {
            str(agent.get("name") or "") for agent in live_agents
            if isinstance(agent, dict)}
        # T239：同角色复用提示复用本次 agent list，避免二次调用 herdr。
        args._live_agents = [agent for agent in live_agents
                             if isinstance(agent, dict)]
        is_helm_role = str(args.role).strip().lower() == "helm"
        if capacity_before >= capacity_cfg["hard"] and not is_helm_role:
            if not args.force:
                listing = "\n".join(f"  - {item}" for item in cap["names"][:20])
                message = (
                    f"容量拒建：本仓 crew 工位 {capacity_before} 个已超硬上限 "
                    f"{capacity_cfg['hard']}（warn={capacity_cfg['warn']}）。"
                    "\n必须关闭清单（按 pane-audit 安全规则回收，working/blocked "
                    "永不关；评审循环中的 reviewer 工位保留，先回收 one-shot "
                    "builder/runner）：\n" + listing
                    + "\n人工确认后可 --force 强制创建（留痕）："
                    "python3 scripts/dispatch.py start --role <role> --pane <pane> "
                    "--force\n提示：勿先 tab create（tab create 不在拒建范围，"
                    "空 tab 只会加重容量）。")
                if args.json:
                    print_json({"errors": [message], "capacity": cap})
                print(f"[拒绝] {message}", file=sys.stderr)
                return {}, 1
            capacity_row = {"capacityOverride": "force",
                            "capacityBefore": capacity_before,
                            "capacityHard": capacity_cfg["hard"]}
        elif is_helm_role and capacity_before >= capacity_cfg["hard"]:
            capacity_row = {"capacityOverride": "helm-handoff",
                            "capacityBefore": capacity_before,
                            "capacityHard": capacity_cfg["hard"]}
    return capacity_row, None


TASK_CLASS_OVERRIDE_WINDOW_SECONDS = 3600


def _task_class_override_count(root: Path, sender: str, kind: str) -> int:
    """近 1 小时同发送方/同 kind 的 override 次数（读 start 行）。"""
    path = crew_dir(root) / "agent-log.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-2000:]
    except OSError:
        return 0
    now = time.time()
    count = 0
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("taskClassGuard") != "override":
            continue
        detail = row.get("taskClassOverride")
        if not isinstance(detail, dict):
            continue
        if (str(detail.get("sender") or "") != sender
                or str(detail.get("taskKind") or "") != kind):
            continue
        stamp = parse_iso_ts(row.get("ts"))
        if stamp is not None and now - stamp <= TASK_CLASS_OVERRIDE_WINDOW_SECONDS:
            count += 1
    return count


def _task_class_force_check(root: Path, cfg: dict, kind: str,
                            args: argparse.Namespace) -> tuple[bool, str]:
    """同类门逃生口：资格 / 理由 / 3 次每小时（只对本次调用生效）。"""
    sender = sender_agent_name()
    role = crew_identity.derive_role(sender)
    reason = str(getattr(args, "reason", "") or "").strip()
    if len(reason) < 10:
        return False, (
            "同类单工位放行已拦（force-reason）：`--force` 必须同时带 "
            "`--reason <≥10 字理由>`。")
    actors = {str(item) for item in cfg.get("forceActors") or []}
    if not (sender == "dispatch" or role in ("helm", "firstmate")
            or sender in actors or (role and role in actors)):
        return False, (
            f"同类单工位放行已拦（force-actor）：{sender}（{role or '未知角色'}）"
            "无权使用 `--force`；仅 helm/firstmate/手工 CLI 或 "
            "taskClassGuard.forceActors 显式列名的工位可用。")
    limit = int(cfg.get("forceLimitPerHour", 3))
    used = _task_class_override_count(root, sender, kind)
    if used >= limit:
        return False, (
            f"同类单工位放行已拦（force-rate）：{sender} 近 1 小时对 "
            f"task_kind={kind} 已放行 {used} 次（上限 {limit}）；请收敛后转 "
            "Captain 决策，或在配置 taskClassGuard.allowParallel 登记长期允许。")
    return True, ""


def _task_class_allow_parallel(cfg: dict, kind: str) -> bool:
    """taskClassGuard.allowParallel 命中（taskKind 一致且未过期）。

    T237：必须显式 `expiresAt`（ISO8601）；缺失/非法/已过期一律不生效，
    防止一次性放行被当成长期许可（不再默认永久有效）。
    """
    now = time.time()
    invalid = False
    for item in cfg.get("allowParallel") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("taskKind") or "").strip().lower() != kind:
            continue
        expires = parse_iso_ts(item.get("expiresAt"))
        if expires is None:
            invalid = True
            continue
        if expires > now:
            return True
    if invalid:
        print("dispatch: 警告：taskClassGuard.allowParallel 存在缺/非法 "
              "expiresAt 的条目，已忽略（须写 ISO8601 到期时间，T237）。",
              file=sys.stderr)
    return False


def _start_task_class_guard(args: argparse.Namespace, root: Path,
                            config: dict) -> None:
    """T237：task_kind 声明 + simple kind 单 owner 硬门 + 容量联动。

    `mode=off` 完全不拦；`mode=warn` 只告警放行；`mode=enforce`（默认）
    未声明/同类多工位 rc=2，`--force --reason` 人工兜底并留痕。
    """
    cfg = crew_taskclass.load_config(root)
    tasks = crew_taskclass.read_tasks(root)
    kind, source = crew_taskclass.resolve_task_kind(
        root, explicit=getattr(args, "task_kind", None),
        task=getattr(args, "task", None), tasks=tasks)
    args._task_kind = kind
    args._task_kind_source = source
    if cfg["mode"] == "off":
        return
    message_file = getattr(args, "message_file", None)
    text = ""
    if message_file:
        try:
            text = Path(str(message_file)).read_text(encoding="utf-8")
        except OSError:
            text = ""
    hits = crew_taskclass.keyword_hits(text or str(getattr(args, "task", "") or ""),
                                       cfg)
    args._task_class_keywords = hits
    if hits:
        print(f"dispatch: 警告：消息命中简单事项关键词 {hits}；"
              "task_kind 声明仍是硬要求（关键词不能替代声明，T237）。",
              file=sys.stderr)
    role = str(args.role).strip().lower()
    enforce = cfg["mode"] == "enforce"
    if not kind and cfg.get("requireTaskKind") and enforce and role != "helm":
        raise DispatchError(crew_taskclass.missing_kind_message(cfg), 2)
    if kind and not crew_taskclass.valid_kind(kind, cfg):
        if enforce:
            raise DispatchError(
                f"task_kind 非法：{kind!r}；可选 "
                + "/".join(cfg.get("kinds") or []) + "（T237）。", 2)
        print(f"dispatch: 警告：task_kind={kind!r} 不在配置枚举内。",
              file=sys.stderr)
    if not kind or not crew_taskclass.is_simple(kind, cfg):
        return
    live_names = getattr(args, "_live_agent_names", None)
    entries = crew_taskclass.active_same_class(
        root, kind, exclude_task=getattr(args, "task", None),
        exclude_agent=args.name, live_names=live_names)
    capacity_before = getattr(args, "_capacity_before", None)
    capacity_warn = getattr(args, "_capacity_warn", None)
    at_warn = (capacity_before is not None and capacity_warn is not None
               and capacity_before >= capacity_warn)
    if not entries and not at_warn:
        return
    if _task_class_allow_parallel(cfg, kind):
        print(f"dispatch: task_kind={kind} 命中 allowParallel，跳过同类硬门。",
              file=sys.stderr)
        return
    if cfg["mode"] == "warn":
        print(crew_taskclass.block_message(
            kind, entries, cfg, capacity_warn=at_warn and not entries),
            file=sys.stderr)
        args._task_class_warn = True
        return
    if args.force:
        ok, why = _task_class_force_check(root, cfg, kind, args)
        if not ok:
            raise DispatchError(why, 2)
        args._task_class_override = {
            "sender": sender_agent_name(), "taskKind": kind,
            "existing": [
                {"task": item["task"], "owner": item["owner"],
                 "agent": item["agent"]} for item in entries[:8]],
            "reason": str(getattr(args, "reason", "") or "").strip(),
        }
        return
    raise DispatchError(
        crew_taskclass.block_message(
            kind, entries, cfg, capacity_warn=at_warn and not entries), 2)


def _start_station_reuse_warn(args: argparse.Namespace, root: Path) -> None:
    """T239：新建同角色工位前提示同仓 idle 同角色工位（只提示，不阻断）。"""
    role = str(getattr(args, "role", "") or "").strip().lower()
    if not role or role == "helm":
        return
    try:
        agents = getattr(args, "_live_agents", None)
        if agents is None:
            agents = herdr_agents()
        registry = load_registry(root)
    except Exception:  # noqa: BLE001 - 提示项，查询失败不阻断启动
        return
    idle: list[str] = []
    for agent in agents:
        name = str(agent.get("name") or "").strip()
        if not name:
            continue
        status = str(agent.get("agent_status")
                     or agent.get("status") or "").strip().lower()
        if status != "idle":
            continue
        info = registry.get(name) if isinstance(registry, dict) else None
        info = info if isinstance(info, dict) else {}
        agent_role = (str(info.get("role") or "").strip().lower()
                      or crew_identity.derive_role(name))
        if agent_role != role:
            continue
        cwd = str(agent.get("cwd") or agent.get("foreground_cwd") or "").strip()
        if not cwd or crew_gitops.same_repo(cwd, root) is not True:
            continue
        idle.append(name)
    if not idle:
        return
    task = str(getattr(args, "task", "") or "").strip()
    flow_arg = f" --flow {task}" if task else ""
    print(f"dispatch: 提示：同仓已有 idle 同角色工位 {'、'.join(idle[:5])}；"
          f"新建前先复用 `python3 scripts/dispatch.py reuse --role {role}"
          f"{flow_arg}`（只提示，不阻断，T239）。", file=sys.stderr)


def _start_compose_and_role_check(
        args: argparse.Namespace, root: Path,
        config: dict) -> tuple[ComposeOutcome, str, int | None]:
    outcome = build_compose(root, args.role, args.runtime)
    if not outcome.ok:
        if args.json:
            print_json(outcome.report)
        else:
            print_compose_human(outcome.report)
        return outcome, "", 1
    runtime = outcome.runtime
    assert runtime is not None
    errors = ensure_role_enabled(config, args.role, outcome.custom)
    if runtime == "opencode":
        mode = outcome.project_mode
        if mode == "subagent":
            errors.append("opencode subagent 不允许 dispatch 直接启动；由 primary 通过 Task 派生")
    if errors:
        if args.json:
            print_json({"errors": errors, "compose": outcome.report})
        for error in errors:
            print(f"[拒绝] {error}", file=sys.stderr)
        return outcome, runtime, 1
    return outcome, runtime, None


def _start_resolve_target(args: argparse.Namespace, config: dict, root: Path,
                          outcome: ComposeOutcome,
                          runtime: str) -> tuple[str, str, str]:
    if runtime == "opencode":
        permission_mode, permission_source = "template", "template"
    else:
        permission_mode, permission_source = resolve_permission_mode(config, None)
    if not args.pane:
        if runtime == "opencode":
            hint = "split 源 pane（dispatch 负责创建带 OPENCODE_CONFIG_DIR 的 pane）"
        else:
            hint = "目标 pane"
        raise DispatchError(f"{runtime} start 需要 --pane（{hint}）")

    name = args.name
    if name is not None:
        if not INSTANCE_NAME_RE.match(name):
            raise DispatchError(f"--name 非法：{name!r}（要求 {INSTANCE_NAME_RE.pattern}）")
    else:
        name = agent_name_for(config, args.role, outcome.custom, args.instance, root)
    if name in herdr_agent_names():
        raise DispatchError(
            f"Herdr 实例名 {name} 已存在。三个可执行选项：①关闭旧 agent；"
            "②改 projectId；③改自定义角色 alias（仅自定义）。dispatch 不自动改名/杀进程"
        )
    return permission_mode, permission_source, name


def _start_deliver(runtime: str, outcome: ComposeOutcome, name: str,
                   args: argparse.Namespace, run_dir: Path,
                   permission_mode: str, model: str) -> dict:
    if runtime == "qoder":
        return deliver_qoder(outcome, name, args.pane, run_dir,
                             permission_mode, model)
    if runtime == "claude":
        return deliver_claude(outcome, name, args.pane, run_dir,
                              permission_mode, model)
    return deliver_opencode(outcome, name, args.pane, run_dir, model)


def _start_save_registry(root: Path, args: argparse.Namespace,
                         outcome: ComposeOutcome, runtime: str, name: str,
                         delivery: dict, model: str, model_source: str,
                         permission_mode: str, permission_source: str) -> None:
    registry = load_registry(root)
    registry[name] = {
        "role": args.role,
        "runtime": runtime,
        "runtimeSource": outcome.report.get("runtimeResolvedFrom"),
        "agent": name,
        "pane": delivery.get("pane", args.pane),
        "composePath": delivery["composePath"],
        "composedSha256": outcome.report["composedSha256"],
        "model": model,
        "modelSource": model_source,
        "permissionMode": permission_mode,
        "permissionModeSource": permission_source,
        "task": getattr(args, "task", None) or "",
        "taskKind": getattr(args, "_task_kind", "") or "",
        "owner": name,
        "startedAt": utc_now(),
    }
    save_registry(root, registry)


def _start_log_row(args: argparse.Namespace, outcome: ComposeOutcome,
                   runtime: str, name: str, delivery: dict, model: str,
                   model_source: str, permission_mode: str,
                   permission_source: str, config: dict,
                   capacity_row: dict) -> dict:
    skill_root = outcome.skill_root
    base_rel = outcome.base_path.relative_to(skill_root).as_posix() if outcome.base_path else ""
    skill_version = str(config.get("skillVersion") or "")
    row = {
        "ts": utc_now(),
        "action": "start",
        "role": args.role,
        "runtime": runtime,
        "runtimeSource": outcome.report.get("runtimeResolvedFrom"),
        "agent": name,
        "model": model,
        "modelSource": model_source,
        "permissionMode": permission_mode,
        "permissionModeSource": permission_source,
        "delivery": delivery["delivery"],
        "policySource": "base",
        "baseRef": f"{skill_version or 'unknown'}:{base_rel}",
        "baseSource": outcome.report["baseSource"],
        "baseSha256": outcome.report["baseSha256"],
        "overlayPath": outcome.report["overlayPath"],
        "overlaySha256": outcome.report["overlaySha256"],
        "composedSha256": outcome.report["composedSha256"],
        "composePath": delivery["composePath"],
        "promptPath": delivery.get("promptPath"),
        "composedPath": delivery.get("composedPath"),
        "agentFile": delivery.get("agentFile"),
        "capabilities": outcome.capabilities,
        "gates": outcome.gates,
        "result": "ok",
    }
    row.update(capacity_row)  # 2.2.31 工单 07B：helm 豁免/--force 覆盖留痕
    # T236：跨仓护栏审计（workspace/repoRoot/repoCommon/repoMatch/repoGuard）
    row.update(_repo_guard_start_fields(args))
    # T237：事项类别与同类门审计（task/taskKind/taskClassGuard/override）
    row["task"] = getattr(args, "task", None) or ""
    row["taskKind"] = getattr(args, "_task_kind", "") or ""
    task_class_override = getattr(args, "_task_class_override", None)
    if task_class_override:
        row["taskClassGuard"] = "override"
        row["taskClassOverride"] = task_class_override
    elif getattr(args, "_task_class_warn", False):
        row["taskClassGuard"] = "warn"
    elif row["taskKind"]:
        row["taskClassGuard"] = "ok"
    else:
        row["taskClassGuard"] = "unknown"
    if getattr(args, "_task_class_keywords", None):
        row["taskClassKeywords"] = args._task_class_keywords
    override = getattr(args, "_helm_tab_override", None)
    # T118/P1：每行显式标注守卫结论（clean/blocked/unknown），异常放行不得与正常行无差别
    row["helmTabGuard"] = getattr(args, "_helm_tab_guard", "clean")
    row["helmTabOverride"] = bool(override)
    if override:  # --allow-helm-tab 覆盖与前后 tab 留痕
        row["helmTab"] = override.get("helmTab")
        row["helmTabBefore"] = override.get("before")
        row["helmTabAfter"] = override.get("after")
    return row


def composed_agent_rel(runtime: str, role_id: str) -> Path:
    """组合角色产物在运行时发现目录中的相对路径（init/deliver 同一口径）。"""
    if runtime == "qoder":
        return Path(".qoder/agents/crew") / f"{role_id}.md"
    if runtime == "claude":
        return Path(".claude/agents") / f"crew-{role_id}.md"
    return Path(".opencode/agent") / f"crew-{role_id}.md"


def _same_path(left: str, right: str) -> bool:
    try:
        return Path(left).resolve() == Path(right).resolve()
    except OSError:
        return os.path.abspath(left) == os.path.abspath(right)


def _pane_info(pane: str) -> dict:
    """目标 pane 的 cwd/workspace（herdr pane list）；不可判定返回空字段 + reason。"""
    try:
        output = run_herdr(["herdr", "pane", "list"], timeout=HERDR_LOCKED_TIMEOUT)
        panes = herdr_cli.parse_list(output, "panes")
    except Exception as exc:  # noqa: BLE001 - 不可判定不阻断启动（启动后校验兜底）
        return {"cwd": "", "workspace": "", "reason": f"herdr pane list 不可用：{exc}"}
    entry = next((item for item in panes
                  if str(item.get("pane_id") or "") == pane), None)
    if entry is None:
        return {"cwd": "", "workspace": "", "reason": f"herdr pane list 未找到 {pane}"}
    cwd = str(entry.get("cwd") or entry.get("foreground_cwd") or "").strip()
    workspace = str(entry.get("workspace_id") or entry.get("workspace") or "").strip()
    return {"cwd": cwd, "workspace": workspace,
            "reason": "" if cwd else f"pane {pane} 缺 cwd 字段"}


def _pane_cwd(pane: str) -> tuple[str, str]:
    """目标 pane 的 cwd（herdr pane list）；不可判定返回 ("", 原因)。"""
    info = _pane_info(pane)
    return info["cwd"], info["reason"]


def _ignore_pattern(rel: Path) -> str:
    name = "crew-*.md" if rel.name.startswith("crew-") else "*.md"
    parent = rel.parent.as_posix()
    return name if parent == "." else f"{parent}/{name}"


def _ensure_cwd_sync_ignored(station_cwd: Path, rel: Path) -> None:
    """把同步副本加入工位仓本地 `info/exclude`（幂等；非 git/失败只告警）。

    副本是 dispatch 生成物；不忽略会让 builder 的 `crew-ticket stage` 把它当
    清单外改动拒绝。只写工位仓本地 exclude，不动任何入库文件。

    T137 残余：exclude 对已跟踪文件无效。写前用 `git ls-files` 检测，命中则
    跳过并告警（该路径属工位仓版本管理，同步内容会以普通改动出现在 git
    status；是否入库或改回项目根启动由工位/派单方决定）。
    """
    try:
        proc = subprocess.run(
            ["git", "-C", str(station_cwd), "ls-files", "--error-unmatch",
             "--", rel.as_posix()], capture_output=True, text=True, check=False)
        if proc.returncode == 0:
            print(f"dispatch: 警告：{rel.as_posix()} 已被工位仓跟踪，"
                  "info/exclude 对其不生效（跳过写入）；同步内容会出现在 git "
                  "status，请人工决定是否纳入版本管理或改在项目根启动",
                  file=sys.stderr)
            return
        proc = subprocess.run(
            ["git", "-C", str(station_cwd), "rev-parse", "--git-path",
             "info/exclude"], capture_output=True, text=True, check=False)
        if proc.returncode != 0 or not proc.stdout.strip():
            return
        exclude = Path(proc.stdout.strip())
        if not exclude.is_absolute():
            exclude = station_cwd / exclude
        pattern = _ignore_pattern(rel)
        text = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
        if pattern in text.splitlines():
            return
        exclude.parent.mkdir(parents=True, exist_ok=True)
        prefix = "" if not text or text.endswith("\n") else "\n"
        with exclude.open("a", encoding="utf-8") as handle:
            handle.write(f"{prefix}# agent-crew T137: dispatch 同步的工位角色副本\n"
                         f"{pattern}\n")
    except OSError as exc:
        print(f"dispatch: 警告：工位 cwd 忽略规则写入失败（{station_cwd}）：{exc}",
              file=sys.stderr)


def sync_composed_agent(outcome: ComposeOutcome, runtime: str,
                        dest_root: Path) -> dict:
    """把项目根组合角色产物同步到工位 cwd（T137）。

    工位 cwd 与项目根不同仓库/目录时，`--agent crew-<role>` 与首动作读取按
    相对路径失效；这里复制同一份产物（含 frontmatter/描述符），内容一致即
    幂等跳过（status=in-sync），写入失败抛 DispatchError 由 start 拒启。
    """
    rel = composed_agent_rel(runtime, outcome.role_id)
    source = outcome.root / rel
    if not source.is_file():
        raise DispatchError(
            f"组合基础代理缺失或过期：{rel.as_posix()}；先运行 init --yes 或 upgrade --apply")
    try:
        text = source.read_text(encoding="utf-8")
    except OSError as exc:
        raise DispatchError(f"组合基础代理不可读（{source}）：{exc}") from exc
    if outcome.composed_body not in text:
        raise DispatchError(
            f"组合基础代理缺失或过期：{rel.as_posix()}；先运行 init --yes 或 upgrade --apply")
    dest = Path(dest_root) / rel
    if dest.is_file():
        try:
            if dest.read_text(encoding="utf-8") == text:
                _ensure_cwd_sync_ignored(Path(dest_root), rel)
                return {"status": "in-sync", "path": str(dest),
                        "rel": rel.as_posix()}
        except OSError as exc:
            raise DispatchError(f"工位角色文件不可读（{dest}）：{exc}") from exc
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        crew_util.atomic_write_text(dest, text)
    except OSError as exc:
        raise DispatchError(
            f"角色文件同步到工位 cwd 失败（{dest}）：{exc}；请确认工位 cwd 可写后"
            " close 并重新 start，或改在项目根启动") from exc
    _ensure_cwd_sync_ignored(Path(dest_root), rel)
    return {"status": "synced", "path": str(dest), "rel": rel.as_posix()}


def _start_sync_role_for_station(args: argparse.Namespace,
                                 outcome: ComposeOutcome, runtime: str) -> dict:
    """T137：start 前按目标 pane 的 cwd 预同步角色产物。

    cwd 可判定且 ≠ 项目根 → 同步（失败拒启）；cwd 与项目根一致 → not-needed；
    cwd 不可判定 → unknown，交由启动后校验兜底重试同步。
    """
    cwd, reason = _pane_cwd(args.pane)
    if not cwd:
        return {"status": "unknown", "cwd": "", "reason": reason}
    if _same_path(cwd, str(outcome.root)):
        return {"status": "not-needed", "cwd": cwd}
    info = sync_composed_agent(outcome, runtime, Path(cwd))
    info["cwd"] = cwd
    return info


def _start_verify_cwd(root: Path, name: str, row: dict,
                      sync: dict | None = None, resync=None) -> None:
    """S9+T137：启动后校验工位 cwd==项目根。

    cwd 不符且角色产物已同步 → log 记 `cwdMismatch=synced`（result 保持 ok）；
    未同步时用 resync 兜底补同步，失败或不可补时仍记 `result=cwdMismatch`
    并给 close 重跑/工位内 cd 的显式处置。
    """
    cwd_expected = str(root)
    cwd_actual = ""
    try:
        agents = herdr_agents()
        entry = next((a for a in agents if a.get("name") == name), None)
        cwd_actual = str((entry or {}).get("cwd")
                         or (entry or {}).get("foreground_cwd") or "").strip()
    except Exception as exc:  # noqa: BLE001 - 校验失败不阻断启动结果
        cwd_actual = ""
        print(f"dispatch: 警告：启动后 cwd 校验失败（herdr agent list 不可用）：{exc}",
              file=sys.stderr)
    cwd_mismatch = bool(cwd_actual) and not _same_path(cwd_actual, cwd_expected)
    row["cwd"] = cwd_actual or "unknown"
    row["cwdExpected"] = cwd_expected
    # T236：同仓不同目录（linked worktree/子目录）与跨仓区分；后者才是护栏事故。
    repo_match = (crew_gitops.same_repo(cwd_actual, cwd_expected)
                  if cwd_actual else None)
    row["repoMatch"] = repo_match
    info = sync if isinstance(sync, dict) else {}
    if not cwd_mismatch:
        if cwd_actual and info.get("status") in ("synced", "in-sync"):
            row["cwdSync"] = "not-needed"
        if not cwd_actual:
            row["cwd"] = "unknown"
            print(
                f"dispatch: 警告：无法确认工位 {name} 的 cwd（agent list 缺字段）",
                file=sys.stderr)
        return
    if info.get("status") in ("synced", "in-sync") and _same_path(
            cwd_actual, str(info.get("cwd") or "")):
        row["cwdMismatch"] = "same-repo" if repo_match is True else "synced"
        print(f"dispatch: 工位 {name} cwd={cwd_actual} ≠ 项目根 {cwd_expected}；"
              f"已同步角色产物到 {info.get('path')}"
              f"（cwdMismatch={row['cwdMismatch']}）")
        return
    if resync is not None:
        try:
            info = resync(cwd_actual)
            row["cwdMismatch"] = "same-repo" if repo_match is True else "synced"
            row["cwdSync"] = info.get("status", "synced")
            print(f"dispatch: 工位 {name} cwd={cwd_actual} ≠ 项目根 {cwd_expected}；"
                  f"已补同步角色产物到 {info.get('path')}"
                  f"（cwdMismatch={row['cwdMismatch']}）")
            return
        except DispatchError as exc:
            row["result"] = "cwdMismatch"
            row["cwdSync"] = "failed"
            print(f"dispatch: 警告：{exc}；角色文件未落地，--agent/首动作会失效："
                  f"请 close {name} 后重新 start（或先 cd 到项目根）",
                  file=sys.stderr)
            return
    row["result"] = "cwdMismatch"
    print(
        f"dispatch: 警告：工位 {name} cwd={cwd_actual} ≠ 项目根 {cwd_expected}"
        "（cwdMismatch）：建议 close 后在项目根重新 start；工位内 cd 到项目根"
        "可临时纠正",
        file=sys.stderr)


def _start_print_result(args: argparse.Namespace, name: str, runtime: str,
                        outcome: ComposeOutcome, delivery: dict, model: str,
                        model_source: str,
                        first_message: str | None = None) -> None:
    payload = {
        "agent": name,
        "role": args.role,
        "runtime": runtime,
        "runtimeResolvedFrom": outcome.report.get("runtimeResolvedFrom"),
        "model": model,
        "modelSource": model_source,
        "delivery": delivery["delivery"],
        "firstMessage": first_message,
        "composedSha256": outcome.report["composedSha256"],
        "composePath": delivery["composePath"],
        "gates": outcome.gates,
    }
    if args.json:
        print_json(payload)
    else:
        print(f"已启动 {name}（{runtime}，delivery={delivery['delivery']}）")
        print_runtime_resolution_human(outcome.report)
        print(f"组合产物：{delivery['composePath']}")


def _wait_agent_ready(name: str,
                      timeout: float | None = None) -> tuple[bool, str]:
    """P0/FB-032：等待新工位 `interactive_ready=true` 且 `agent_status=idle`。

    上限 timeout 秒；herdr list 不可用立即返回未就绪（交由队列 + guard 兜底）。
    """
    limit = START_MESSAGE_READY_TIMEOUT_SECONDS if timeout is None else timeout
    deadline = time.time() + max(0.0, limit)
    last = "目标尚未出现在 herdr agent list"
    while True:
        try:
            agents = herdr_agents()
        except DispatchError as exc:
            return False, f"herdr agent list 不可用：{exc}"
        entry = next((item for item in agents
                      if item.get("name") == name), None)
        if entry is not None:
            status = str(entry.get("agent_status") or "").strip().lower()
            ready = bool(entry.get("interactive_ready"))
            if ready and status == "idle":
                return True, "interactive_ready+idle"
            last = (f"interactive_ready={ready}，"
                    f"agent_status={status or '未知'}")
        if time.time() >= deadline:
            return False, last
        time.sleep(START_MESSAGE_POLL_SECONDS)


def _start_deliver_first_message(args: argparse.Namespace, root: Path,
                                 info: dict, name: str, message: str,
                                 receipt_required: bool,
                                 task: str | None,
                                 dispatch_id: str | None = None) -> tuple[bool, str]:
    """P0：start 就绪后直投首单；走与 prompt 相同的 ctx/聚焦/审批/投递门。"""
    # 复用 prompt 参数口径（agent/task/compact），但不污染 start --json 输出。
    deliver_args = argparse.Namespace(**vars(args))
    deliver_args.agent = name
    deliver_args.task = task
    deliver_args.compact = False
    try:
        ctx_note = _prompt_check_ctx(
            deliver_args, info, root, task=task, source="start-message")
        focused_empty = _prompt_check_focus(
            deliver_args, info, ctx_note, receipt_required, root)
        _prompt_check_approvals(
            deliver_args, info, ctx_note, receipt_required, root)
        _prompt_deliver(
            deliver_args, info, ctx_note, receipt_required, root, message,
            focused_empty=focused_empty, task=task, source="start-message",
            quiet=True, dispatch_id=dispatch_id)
    except DispatchError as exc:
        return False, str(exc)
    except Exception as exc:  # noqa: BLE001 - 首单不丢：异常也回退入队
        return False, f"{type(exc).__name__}: {exc}"
    return True, ctx_note


def _start_handle_first_message(args: argparse.Namespace, root: Path,
                                name: str, runtime: str, message: str,
                                receipt_required: bool,
                                dispatch_id: str | None = None) -> str:
    """P0：首单就绪即投，否则入队并记录 deadline；返回 start 行 firstMessage。"""
    registry_info = load_registry(root).get(name)
    info = (registry_info if isinstance(registry_info, dict)
            else {"role": args.role, "runtime": runtime})
    ready, ready_note = _wait_agent_ready(name)
    delivered = False
    why = ready_note
    if ready:
        delivered, why = _start_deliver_first_message(
            args, root, info, name, message, receipt_required,
            getattr(args, "task", None), dispatch_id=dispatch_id)
    if delivered:
        # 投递行由 _prompt_deliver 记 source=start-message/result=ok。
        return "herdr"
    deadline = iso_after(START_MESSAGE_DEADLINE_SECONDS)
    try:
        enqueue_prompt(root, name, message, receipt_required,
                       getattr(args, "task", None), source="start-message",
                       deadline=deadline,
                       meta={"dispatch_id": dispatch_id,
                             "kind": _resolve_dispatch_kind(args, getattr(args, "task", None))})
        if dispatch_id:
            # T238/P0-1：入队不等于消费；queued 超宽限才允许同文重投。
            dispatch_dedupe.mark(crew_dir(root), dispatch_id, "queued")
    except DispatchError as exc:
        # P2-3：队列损坏先隔离再重投，避免 prompt 再次命中同一损坏队列。
        queue_path = prompt_queue_path(root, name)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        recovery = (f"mv {queue_path} {queue_path}.corrupt-{stamp} && "
                    f"python3 scripts/dispatch.py prompt --agent {name} "
                    f"--message-file {getattr(args, 'message_file', '<file>')}")
        append_log(root, {
            "ts": utc_now(), "action": "prompt", "agent": name,
            "role": args.role, "runtime": runtime, "delivery": "none",
            "focus": "start-message-queue-error",
            "sender": sender_agent_name(),
            "task": getattr(args, "task", None),
            "source": "start-message", "result": "queue-error",
            "reason": str(exc)[:200], "recovery": recovery,
        })
        print(f"首单入队失败（工位已启动）：{exc}\n"
              f"恢复命令：{recovery}", file=sys.stderr)
        return "queue-error"
    # ctx 未知按 T223 默认放行；未就绪/门拒绝都给出可执行原因。
    print(f"首单已入队（start-message）：{why}；deadline={deadline}，"
          "agent 就绪（idle）即由 guard flush，不依赖首报；"
          "ctx 未知将放行并审计 ctx_unknown_allowed=1。", file=sys.stderr)
    append_log(root, {
        "ts": utc_now(), "action": "prompt", "agent": name,
        "role": args.role, "runtime": runtime, "delivery": "queued",
        "focus": "deferred-start-message", "sender": sender_agent_name(),
        "task": getattr(args, "task", None), "ctx": None,
        "receipt_required": receipt_required,
        "message_digest": message_digest(message),
        "source": "start-message", "result": "queued",
        "reason": why[:200], "deadline": deadline,
    })
    return "queued"


def cmd_start(args: argparse.Namespace, root: Path) -> int:
    # —— 2.2.32/T76/C2：生命周期参数只从配置解析，手传一律拒绝（防漂移与
    # BUG-010 同型事故；改 orchestration.json 后重启工位生效）。参数校验先于
    # load_config/预检/compose/容量——配置缺失或损坏时也先给参数指引。 ——
    code = _start_reject_lifecycle_args(args)
    if code is not None:
        return code
    config, code = _start_load_config(args, root)
    if code is not None:
        return code
    capacity_row, code = _start_capacity_guard(args, root, config)
    if code is not None:
        return code
    # T237：同类单工位硬门（在组合/投递之前拒启；容量计数已由上一门取得）。
    _start_task_class_guard(args, root, config)
    # T239：同角色工位复用提示（只提示，不阻断）。
    _start_station_reuse_warn(args, root)
    outcome, runtime, code = _start_compose_and_role_check(args, root, config)
    if code is not None:
        return code
    permission_mode, permission_source, name = _start_resolve_target(
        args, config, root, outcome, runtime)
    # T236：跨仓硬门——目标 pane 属另一仓库即 rc=2；无法判定按 unknownRepo
    # 告警放行并留痕（repoGuard=unknown）。位置在组合/名称校验之后、首报排队与
    # 投递之前：拒启不写台账、不入队、不触碰目标工位。
    _repo_guard_start(args, root, config)
    # T194：--message-file 在启动前读完并查重；启动成功后原子入首报队列
    first_message: str | None = None
    first_message_text: str | None = None
    first_receipt_required = False
    first_dispatch_id: str | None = None
    if getattr(args, "message_file", None):
        first_message_text, first_receipt_required = _start_first_message(
            args, args.role, root)
        first_decision = _precheck_dispatch(
            args, root, name, first_message_text, getattr(args, "task", None),
            default_broadcast=False)
        if first_decision is not None and first_decision.action == "skip":
            _log_dispatch_skip(root, name, getattr(args, "task", None),
                               first_message_text, first_decision)
            first_message_text = None
        elif first_decision is not None:
            first_dispatch_id = first_decision.dispatch_id
    code = _start_helm_tab_gate(args, root, config)  # T118：worker 不得落总舵 tab
    if code is not None:
        return code
    # T137：外部 worktree 工位 cwd 没有项目根的 .claude/.qoder/.opencode 角色
    # 产物，先按目标 pane cwd 同步；写失败在此拒启（工位尚未创建）。
    sync_info = _start_sync_role_for_station(args, outcome, runtime)
    run_dir = crew_dir(root) / "compose" / run_id()
    # 2.2.32/T76/C2：模型按配置级联解析（roles.<role> > default；三栈通用），
    # registry/agent-log 记 modelSource 保审计链（手传已在上方拒绝）。
    model, model_source = resolve_model_from_config(config, args.role)
    delivery = _start_deliver(runtime, outcome, name, args, run_dir,
                              permission_mode, model)
    _start_save_registry(root, args, outcome, runtime, name, delivery, model,
                         model_source, permission_mode, permission_source)
    if first_message_text is not None:
        first_message = _start_handle_first_message(
            args, root, name, runtime, first_message_text,
            first_receipt_required, dispatch_id=first_dispatch_id)
    _helm_tab_after(args)  # T118：override 启动后记录落点 tab（前后状态留痕）
    row = _start_log_row(args, outcome, runtime, name, delivery, model,
                         model_source, permission_mode, permission_source,
                         config, capacity_row)
    row["firstMessage"] = first_message
    row["cwdSync"] = sync_info.get("status", "unknown")
    if sync_info.get("path"):
        row["cwdSyncPath"] = sync_info["path"]
    _start_verify_cwd(
        root, name, row, sync=sync_info,
        resync=lambda cwd: sync_composed_agent(outcome, runtime, Path(cwd)))
    append_log(root, row)
    _start_print_result(args, name, runtime, outcome, delivery, model,
                        model_source, first_message)
    return 0

def read_message_argument(args: argparse.Namespace) -> str:
    """--message-file / --message 统一读取（2.2.32/T76/B3，BUG-010 收口）：
    只接受已存在文件路径；内联文本拒绝并给指引；读失败 rc=1 未注入（失败侧安全）。"""
    raw = getattr(args, "message_file", None) or getattr(args, "message", None)
    flag = "--message-file" if getattr(args, "message_file", None) else "--message"
    if not raw:
        raise DispatchError("缺少 --message-file <文件路径>（内联文本不再接受）", 1)
    path = Path(raw).expanduser()
    if not path.is_file():
        raise DispatchError(
            f"{flag} 只接受已存在的文件路径（收到: {raw!r}；内联文本不再接受）。"
            "请先把消息写入临时文件再传路径，例如：printf '%s\\n' '...' > /tmp/msg.md"
            " && dispatch.py prompt --message-file /tmp/msg.md", 1)
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DispatchError(f"消息文件不可读（{path}）：{exc}", 1) from exc


def _message_with_receipt(args: argparse.Namespace) -> tuple[str, bool]:
    """读消息文件；默认不追加回执行（需求9 D1）。

    显式 `--require-receipt` 才追加一行 ≤60B；`--no-require-receipt`
    保留兼容并优先生效。消息体只从文件读（--message-file / --message
    路径形态），内联文本拒绝（BUG-010 收口）。
    T235：装饰前的源正文存 `args._source_message`，派单摘要按源正文计算。
    """
    receipt_required = bool(getattr(args, "require_receipt", False)) and not bool(
        getattr(args, "no_require_receipt", False))
    message = read_message_argument(args)
    args._source_message = message
    if receipt_required and not message.rstrip("\n").endswith(RECEIPT_LINE):
        message = message.rstrip("\n") + "\n" + RECEIPT_LINE
    return message, receipt_required


def _claim_reminder_applies(info: dict | None) -> bool:
    """T98：只给会写项目文件的切片角色加 claim 提示（编排/只读角色不加）。"""
    role = str((info or {}).get("role") or "").strip().lower()
    return bool(role) and role not in CLAIM_REMINDER_SKIP_ROLES


def _with_claim_line(message: str, receipt_required: bool) -> str:
    """在回执行之前插入 CLAIM_LINE（已含则不重复；回执行保持末行）。"""
    if CLAIM_LINE in message:
        return message
    body = message.rstrip("\n")
    if receipt_required and body.endswith(RECEIPT_LINE):
        body = body[:-len(RECEIPT_LINE)].rstrip("\n")
        return f"{body}\n{CLAIM_LINE}\n{RECEIPT_LINE}"
    return f"{body}\n{CLAIM_LINE}"


def _read_budget_applies(info: dict | None) -> bool:
    """T192：worker 角色默认附读取预算；helm/firstmate 不附。"""
    role = str((info or {}).get("role") or "").strip().lower()
    return bool(role) and role not in READ_BUDGET_SKIP_ROLES


def _read_budget_enabled(root: Path, args: argparse.Namespace) -> bool:
    """需求9 D1：读取预算默认关闭，仅显式 `--with-read-budget` 开启。

    `--no-read-budget` 保留兼容并优先生效；读取规则以角色文件与
    `references/receipts.md` 为准，不再随派单复述。
    """
    if getattr(args, "no_read_budget", False):
        return False
    return bool(getattr(args, "with_read_budget", False))


def _with_read_budget(message: str, receipt_required: bool) -> str:
    """在回执行之前插入读取预算块（已含则不重复；回执行保持末行）。"""
    if READ_BUDGET_MARK_RE.search(message):
        return message
    body = message.rstrip("\n")
    if receipt_required and body.endswith(RECEIPT_LINE):
        body = body[:-len(RECEIPT_LINE)].rstrip("\n")
        return f"{body}\n{READ_BUDGET_LINE}\n{RECEIPT_LINE}"
    return f"{body}\n{READ_BUDGET_LINE}"


def _prompt_message(args: argparse.Namespace,
                    info: dict | None = None,
                    root: Path | None = None) -> tuple[str, bool]:
    """返回 (message, receipt_required)。

    T144/FB-092：`--compact` 固定投递裸 /compact（补救命令不能带回执行，
    否则会被当成命令参数）；与 --message/--message-file 互斥。
    T98/FB-076：切片角色默认追加 CLAIM_LINE（O1 占用提示）。
    需求9 D1：读取预算与回执行默认不追加；仅 --with-read-budget /
    --require-receipt 显式开启，规则以角色文件与 receipts.md 为准。
    """
    if getattr(args, "compact", False):
        if args.message or getattr(args, "message_file", None):
            raise DispatchError(
                "--compact 与 --message/--message-file 互斥：compact 投递固定为 /compact", 1)
        return "/compact", False
    message, receipt_required = _message_with_receipt(args)
    if _claim_reminder_applies(info):
        message = _with_claim_line(message, receipt_required)
    if (root is not None and _read_budget_applies(info)
            and _read_budget_enabled(root, args)):
        message = _with_read_budget(message, receipt_required)
    return message, receipt_required


def _start_first_message(args: argparse.Namespace, role: str,
                         root: Path) -> tuple[str, bool]:
    """T194：start --message-file 入队前按角色补 claim/读取预算。

    与 prompt 路径共用 `_prompt_message`，保证 start/flush 语义一致；
    flush 重投已入队原文，不会重复补（T192/batch-190-194 P1-1）。
    """
    return _prompt_message(args, {"role": role}, root)


DISPATCH_KIND_RE = re.compile(
    r"^\s*kind\s*[:：]\s*(task|broadcast)\b", re.IGNORECASE)


def _resolve_dispatch_kind(args: argparse.Namespace, task: str | None,
                           default_broadcast: bool = False) -> str:
    """T235：先分类再判重。CLI `--kind` 优先，其次消息首行 `kind:`，最后按
    是否带 task/key 推断；notify 无 key 默认 broadcast，prompt/start 为
    unclassified（执行派单无 key 默认 block）。"""
    explicit = str(getattr(args, "kind", "") or "").strip().lower()
    if explicit in ("task", "broadcast"):
        return explicit
    if task or getattr(args, "dedupe_key", None):
        return "task"
    source = str(getattr(args, "_source_message", "") or "")
    match = DISPATCH_KIND_RE.match(source)
    if match:
        return match.group(1).lower()
    return "broadcast" if default_broadcast else "unclassified"


# —— T236 跨仓工位护栏（2.2.106） ——
REPO_GUARD_DEFAULTS = {
    "mode": "enforce", "unknownRepo": "warn", "forceActors": [],
    "forceLimitPerHour": 3, "doctor": "warn", "guardAlert": True, "allow": [],
}
REPO_GUARD_OVERRIDE_WINDOW_SECONDS = 3600


def _repo_guard_config(root: Path, config: dict | None = None) -> dict:
    """repoGuard 配置（热读；非法值回退缺省，mode 仅 enforce/warn/off）。"""
    source = config
    if source is None:
        try:
            source = load_config(root)
        except (DispatchError, OSError):
            source = {}
    section = source.get("repoGuard") if isinstance(source, dict) else None
    merged = dict(REPO_GUARD_DEFAULTS)
    if isinstance(section, dict):
        merged.update({key: value for key, value in section.items()
                       if value is not None})
    mode = str(merged.get("mode") or "enforce").strip().lower()
    merged["mode"] = mode if mode in ("enforce", "warn", "off") else "enforce"
    unknown = str(merged.get("unknownRepo") or "warn").strip().lower()
    merged["unknownRepo"] = "block" if unknown == "block" else "warn"
    actors = merged.get("forceActors")
    merged["forceActors"] = ([str(item) for item in actors]
                             if isinstance(actors, list) else [])
    allow = merged.get("allow")
    merged["allow"] = ([item for item in allow if isinstance(item, dict)]
                       if isinstance(allow, list) else [])
    try:
        merged["forceLimitPerHour"] = max(
            1, int(merged.get("forceLimitPerHour", 3)))
    except (TypeError, ValueError):
        merged["forceLimitPerHour"] = 3
    return merged


def _agent_target_info(name: str) -> dict:
    """目标 agent 的 cwd/workspace（herdr agent list）；不可判定返回原因。"""
    try:
        agents = herdr_agents()
    except Exception as exc:  # noqa: BLE001 - herdr 不可用/输出异常按 unknown 放行
        return {"cwd": "", "workspace": "",
                "reason": f"herdr agent list 不可用：{exc}"}
    entry = resolve_agent_entry(agents, name)
    if entry is None:
        return {"cwd": "", "workspace": "",
                "reason": f"目标 {name} 不在本机 herdr agent list"}
    cwd = str(entry.get("cwd") or entry.get("foreground_cwd") or "").strip()
    workspace = str(entry.get("workspace_id") or entry.get("workspace") or "").strip()
    return {"cwd": cwd, "workspace": workspace,
            "reason": "" if cwd else f"agent {name} 缺 cwd 字段"}


def _repo_guard_target(root: Path, target_cwd: str,
                       target_workspace: str = "") -> dict:
    """组装跨仓判定事实（不改策略）：from/to 仓、是否同仓。"""
    source = crew_gitops.repo_identity(root)
    text = str(target_cwd or "").strip()
    target = (crew_gitops.repo_identity(text) if text
              else {"root": "", "common": "", "status": "unknown"})
    match = None
    if source["status"] == "known" and target["status"] == "known" and text:
        match = source["common"] == target["common"]
    return {
        "fromRepo": source["common"] or str(root),
        "fromRoot": source["root"] or str(root),
        "toRepo": target["common"],
        "toRoot": target["root"],
        "targetCwd": text,
        "targetWorkspace": str(target_workspace or "").strip(),
        "repoMatch": match,
        "status": "unknown" if match is None else ("ok" if match else "cross"),
    }


def _repo_value_matches(value: object, root: str, common: str) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    try:
        resolved = str(Path(text).expanduser().resolve())
    except (OSError, RuntimeError, ValueError):
        resolved = text
    return resolved in (root, common)


def _repo_guard_allow_hit(cfg: dict, info: dict) -> bool:
    """repoGuard.allow 命中（fromRepo/toRepo 对，expiresAt 过期即失效）。"""
    now = time.time()
    for entry in cfg.get("allow") or []:
        expires = parse_iso_ts(entry.get("expiresAt"))
        if expires is not None and expires <= now:
            continue
        if (_repo_value_matches(entry.get("fromRepo"), info["fromRoot"],
                                info["fromRepo"])
                and _repo_value_matches(entry.get("toRepo"), info["toRoot"],
                                        info["toRepo"])):
            return True
    return False


def _repo_guard_override_count(root: Path, sender: str, from_repo: str,
                               to_repo: str) -> int:
    """近 1 小时同发送方/同仓对的 override 次数（读 agent-log 尾部）。"""
    path = crew_dir(root) / "agent-log.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-2000:]
    except OSError:
        return 0
    now = time.time()
    count = 0
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("repoGuard") != "override":
            continue
        detail = row.get("repoGuardOverride")
        if not isinstance(detail, dict):
            continue
        if (str(detail.get("sender") or "") != sender
                or str(detail.get("fromRepo") or "") != from_repo
                or str(detail.get("toRepo") or "") != to_repo):
            continue
        stamp = parse_iso_ts(row.get("ts"))
        if stamp is not None and now - stamp <= REPO_GUARD_OVERRIDE_WINDOW_SECONDS:
            count += 1
    return count


def _repo_guard_force_check(root: Path, cfg: dict, info: dict,
                            args: argparse.Namespace) -> tuple[bool, str]:
    """逃生口资格/理由/限流；返回 (ok, 拒绝文案)。"""
    sender = sender_agent_name()
    role = crew_identity.derive_role(sender)
    reason = str(getattr(args, "reason", "") or "").strip()
    if len(reason) < 10:
        return False, (
            "跨仓放行已拦（force-reason）：`--force-cross-repo` 必须同时带 "
            "`--reason <≥10 字理由>`。")
    actors = {str(item) for item in cfg.get("forceActors") or []}
    if not (sender == "dispatch" or role in ("helm", "firstmate")
            or sender in actors or (role and role in actors)):
        return False, (
            f"跨仓放行已拦（force-actor）：{sender}（{role or '未知角色'}）无权使用 "
            "`--force-cross-repo`；仅 helm/firstmate/手工 CLI 或 "
            "repoGuard.forceActors 显式列名的工位可用。")
    limit = int(cfg.get("forceLimitPerHour", 3))
    used = _repo_guard_override_count(
        root, sender, info["fromRepo"], info["toRepo"])
    if used >= limit:
        return False, (
            f"跨仓放行已拦（force-rate）：{sender} 近 1 小时对该仓对已放行 "
            f"{used} 次（上限 {limit}）；请收敛后转 Captain 决策，或在配置 "
            "repoGuard.allow 登记长期允许。")
    return True, ""


def _repo_guard_block_message(action: str, info: dict, role: str = "",
                              detail: str = "") -> str:
    target_root = info.get("toRoot") or info.get("targetCwd") or "<目标仓>"
    if detail:
        return (
            f"跨仓护栏：无法判定目标 {info.get('target') or ''} 的仓库归属"
            f"（{detail}）。按 repoGuard.unknownRepo=block 拒绝；"
            "确认目标 cwd 后重试。")
    if action == "start":
        workspace = info.get("targetWorkspace") or "<ws>"
        role_text = role or "<角色>"
        return (
            f"跨仓护栏：目标 pane 的 cwd={info.get('targetCwd')} 属于另一仓库"
            f"（{target_root}），与项目根 {info.get('fromRoot')} 不同仓。\n"
            "请在目标仓建独立 tab 后启动：\n"
            f"  python3 scripts/dispatch.py --root {target_root} tab create "
            f"--workspace {workspace} --label <流>·{role_text} --cwd {target_root}\n"
            f"  python3 scripts/dispatch.py --root {target_root} start --role "
            f"{role_text} --pane <新pane>\n"
            "确需在此启动：helm/firstmate/手工 CLI 加 "
            "`--force-cross-repo --reason <≥10 字理由>`。")
    if action == "notify":
        return (
            "跨仓护栏：notify 的执行派单（task/dedupe-key）目标在另一仓库"
            f"（{target_root}），与发送方 {info.get('fromRoot')} 不同仓。"
            "notify 只做跨项目通报；执行任务请在目标仓派单（start/prompt），"
            "或改为 `--kind broadcast` 纯通报。")
    return (
        f"跨仓护栏：目标 {info.get('target') or ''} 在另一仓库"
        f"（{target_root}），与项目根 {info.get('fromRoot')} 不同仓。"
        "请到目标仓起工位后派单，或改用 notify 发通报。"
        "确需跨仓：helm/firstmate/手工 CLI 加 "
        "`--force-cross-repo --reason <≥10 字理由>`。")


def _log_repo_guard_override(root: Path, info: dict) -> None:
    payload = {
        "sender": info.get("sender") or sender_agent_name(),
        "fromRepo": info.get("fromRepo"),
        "toRepo": info.get("toRepo"),
        "reason": info.get("reason") or "",
    }
    info["repoGuardOverride"] = payload
    append_log(root, {
        "ts": utc_now(), "action": info.get("action") or "repo-guard",
        "agent": info.get("target"), "sender": payload["sender"],
        "repoGuard": "override", "repoGuardOverride": payload,
        "result": "override",
    })


def _repo_guard_decision(root: Path, args: argparse.Namespace, *,
                         action: str, target: str, target_cwd: str,
                         target_workspace: str = "", role: str = "",
                         target_reason: str = "",
                         config: dict | None = None) -> dict:
    """T236 跨仓门：同仓/不可观测/allow/warn 放行，enforce 跨仓 rc=2。

    判定结果挂到 `args._repo_guard` 供 agent-log/台账复用；override 立即写
    agent-log（`repoGuardOverride`），限流按同发送方/同仓对近 1 小时计数。
    """
    cfg = _repo_guard_config(root, config)
    info = _repo_guard_target(root, target_cwd, target_workspace)
    info.update({"action": action, "target": target, "mode": cfg["mode"],
                 "role": role,
                 "reason": str(getattr(args, "reason", "") or "").strip()})
    args._repo_guard = info
    if cfg["mode"] == "off":
        info["status"] = "off"
        return info
    if info["status"] == "unknown":
        if cfg["unknownRepo"] == "block":
            raise DispatchError(
                _repo_guard_block_message(action, info, role,
                                          detail=target_reason), 2)
        return info
    if info["status"] == "ok":
        return info
    if _repo_guard_allow_hit(cfg, info):
        info["status"] = "allow"
        return info
    if getattr(args, "force_cross_repo", False):
        ok, why = _repo_guard_force_check(root, cfg, info, args)
        if not ok:
            raise DispatchError(why, 2)
        info["status"] = "override"
        info["sender"] = sender_agent_name()
        _log_repo_guard_override(root, info)
        return info
    if cfg["mode"] == "warn":
        info["status"] = "warn"
        print(f"dispatch: 警告：{target} 在另一仓库"
              f"（{info['toRoot'] or target_cwd}），repoGuard=warn 放行"
              "（mode=enforce 将拒绝）", file=sys.stderr)
        return info
    raise DispatchError(_repo_guard_block_message(action, info, role), 2)


def _repo_guard_start(args: argparse.Namespace, root: Path,
                      config: dict | None = None) -> dict | None:
    """start --pane 门：目标 pane cwd known 且契约仓不同 → rc=2。"""
    pane = str(getattr(args, "pane", "") or "").strip()
    if not pane:
        return None
    info = _pane_info(pane)
    return _repo_guard_decision(
        root, args, action="start", target=pane, target_cwd=info["cwd"],
        target_workspace=info["workspace"], role=str(args.role),
        target_reason=info["reason"], config=config)


def _repo_guard_prompt(args: argparse.Namespace, root: Path) -> dict | None:
    """prompt --agent 门：目标 agent cwd known 且跨仓 → rc=2。"""
    info = _agent_target_info(args.agent)
    return _repo_guard_decision(
        root, args, action="prompt", target=args.agent, target_cwd=info["cwd"],
        target_workspace=info["workspace"], target_reason=info["reason"])


def _repo_guard_notify(args: argparse.Namespace, root: Path, target: str,
                       target_entry: dict | None, kind: str) -> dict | None:
    """notify 门：仅 task 类拦截；broadcast 跨项目通报放行但保留审计字段。"""
    entry = target_entry if isinstance(target_entry, dict) else {}
    cwd = str(entry.get("cwd") or entry.get("foreground_cwd") or "").strip()
    workspace = str(entry.get("workspace_id") or "").strip()
    if kind != "task":
        info = _repo_guard_target(root, cwd, workspace)
        info.update({"action": "notify", "target": target, "role": "",
                     "reason": "",
                     "mode": _repo_guard_config(root)["mode"]})
        args._repo_guard = info
        return None
    reason = "" if cwd else "目标不在本机 herdr agent list 或缺 cwd"
    return _repo_guard_decision(
        root, args, action="notify", target=target, target_cwd=cwd,
        target_workspace=workspace, target_reason=reason)


def _repo_guard_log_fields(args: argparse.Namespace) -> dict:
    """prompt/notify 台账字段（方案 4）。"""
    info = getattr(args, "_repo_guard", None)
    if not isinstance(info, dict):
        return {}
    fields = {
        "senderRepo": info.get("fromRepo"),
        "targetRepo": info.get("toRepo") or None,
        "targetCwd": info.get("targetCwd") or None,
        "targetWorkspace": info.get("targetWorkspace") or None,
        "repoGuard": info.get("status"),
    }
    if isinstance(info.get("repoGuardOverride"), dict):
        fields["repoGuardOverride"] = info["repoGuardOverride"]
    return fields


def _repo_guard_start_fields(args: argparse.Namespace) -> dict:
    """start 台账字段（方案 4：workspace/repoRoot/repoCommon/repoMatch）。"""
    info = getattr(args, "_repo_guard", None)
    if not isinstance(info, dict):
        return {}
    return {
        "workspace": info.get("targetWorkspace") or None,
        "repoRoot": info.get("toRoot") or None,
        "repoCommon": info.get("toRepo") or None,
        "repoMatch": info.get("repoMatch"),
        "repoGuard": info.get("status"),
    }


def _dispatch_dedupe_config(root: Path) -> dict:
    try:
        config = load_config(root)
    except (DispatchError, OSError):
        return {}
    value = config.get("dispatchDedupe")
    return value if isinstance(value, dict) else {}


def _dispatch_stop_notice(root: Path, owner: str, task: str | None,
                          new_target: str, old_id: str) -> None:
    """改派后向旧 owner 发 `[stop]`（幂等键由台账 superseded 承担）。"""
    if not owner:
        return
    text = (f"[stop] 派单 {old_id} 已改派给 {new_target}"
            f"（task={task or '—'}）。请停止该任务范围内的工作，保留现有证据。")
    result = "ok"
    try:
        run_herdr(["herdr", "agent", "prompt", owner, text])
    except DispatchError as exc:
        result = "failed"
        print(f"warning: [stop] 通知旧 owner {owner} 失败：{exc}", file=sys.stderr)
    append_log(root, {
        "ts": utc_now(), "action": "dispatch-stop", "agent": owner,
        "sender": sender_agent_name(), "task": task, "result": result,
        "reason": f"superseded by {new_target}（dispatch {old_id}）",
    })


def _precheck_dispatch(args: argparse.Namespace, root: Path, target: str,
                       message: str, task: str | None,
                       *, default_broadcast: bool = False,
                       receipt_required: bool = False):
    """T235：发送前统一查重并预留 intent；block 直接拒发。

    身份/精确/owner/资源冲突默认 block；近似重复只 warn；显式 broadcast 按类型
    放行。`--force --reason` 仅人工兜底；`--allow-multi-target --reason` 放行
    跨目标重复并留痕。
    """
    kind = _resolve_dispatch_kind(args, task, default_broadcast)
    key = getattr(args, "dedupe_key", None) or task
    if kind == "unclassified" and bool(
            _dispatch_dedupe_config(root).get("requireDedupeKey", True)):
        raise DispatchError(
            "派单已拦（unclassified）：执行派单必须带 `--task` 或 "
            "`--dedupe-key`；广播用 `--kind broadcast`；确需无 key 执行派单用 "
            "`--force --reason <理由>`。", 2)
    if (default_broadcast and receipt_required and not key
            and kind != "task"):
        raise DispatchError(
            "notify 已拦：`--require-receipt` 意味着存在执行 owner，"
            "必须带 `--task` 或 `--dedupe-key`；纯通报去掉回执要求或用 "
            "`--kind broadcast`。", 2)
    source = str(getattr(args, "_source_message", "") or message)
    replay = bool(getattr(args, "replay", False))
    force = bool(getattr(args, "force", False)) or replay
    reason = str(getattr(args, "reason", "") or "")
    if replay and not reason:
        reason = f"replay {getattr(args, 'task', None) or ''}".strip()
    repo_info = getattr(args, "_repo_guard", None)
    repo_info = repo_info if isinstance(repo_info, dict) else {}
    source_identity = crew_gitops.repo_identity(root)
    try:
        decision = dispatch_dedupe.precheck_and_reserve(
            crew_dir(root),
            project=project_identity(root),
            sender=sender_agent_name(),
            target=target,
            kind=kind,
            task=task,
            dedupe_key=key,
            message=source,
            message_digest=message_digest(message),
            config=_dispatch_dedupe_config(root),
            root=root,
            files=getattr(args, "files", None) or [],
            allow_multi_target=bool(getattr(args, "allow_multi_target", False)),
            reason=reason,
            supersedes=str(getattr(args, "supersedes", "") or ""),
            force=force,
            # T236：台账补仓信息（判重键不变，仅审计字段）
            source_repo=(source_identity["common"] or str(root)),
            target_repo=str(repo_info.get("toRepo") or ""),
            target_cwd=str(repo_info.get("targetCwd") or ""),
            target_workspace=str(repo_info.get("targetWorkspace") or ""),
        )
    except (CrewPathsError, OSError) as exc:
        # 台账不可读：fail-open 放行，但显式告警（plan 4：回退不硬拦）。
        print(f"warning: 派单台账不可用，已放行（{exc}）", file=sys.stderr)
        return None
    if decision.action == "block":
        raise DispatchError(decision.message, 2)
    for warning in decision.warnings:
        print(f"warning: 派单查重 {warning}", file=sys.stderr)
        append_log(root, {
            "ts": utc_now(), "action": "dispatch-dup-warn", "agent": target,
            "sender": sender_agent_name(), "task": task,
            "message_digest": message_digest(message),
            "result": "warn", "reason": warning,
        })
    if decision.superseded_owner:
        _dispatch_stop_notice(root, decision.superseded_owner,
                              decision.superseded_task, target,
                              str(getattr(args, "supersedes", "")))
    return decision


def _log_dispatch_skip(root: Path, target: str, task: str | None,
                       message: str, decision, info: dict | None = None) -> None:
    """T235：同 target 同源正文幂等跳过，留审计行（不投递）。"""
    append_log(root, {
        "ts": utc_now(), "action": "prompt", "agent": target,
        "role": (info or {}).get("role"),
        "runtime": (info or {}).get("runtime"),
        "delivery": "none", "focus": "dispatch-idempotent-skip",
        "sender": sender_agent_name(), "task": task,
        "message_digest": message_digest(message),
        "result": "dispatch-skip",
        "reason": decision.message or "同一源正文已投递给该目标",
    })
    print(f"dispatch: 跳过投递：{decision.message}", file=sys.stderr)


def cmd_prompt(args: argparse.Namespace, root: Path) -> int:
    # T236：prompt 三处校验之一——入口（首报入队/直达统一先判定目标仓库）。
    _repo_guard_prompt(args, root)
    registry = load_registry(root)
    info = registry.get(args.agent)
    if not isinstance(info, dict):
        raise DispatchError(f"{args.agent} 不是 dispatch 托管的 agent；不能用 prompt 直发")
    if getattr(args, "flush", False):
        if getattr(args, "compact", False):
            raise DispatchError(
                "--flush 与 --compact 互斥：compact 语义随队列项逐条生效，"
                "不接受对整批排队消息套用豁免", 1)
        return _prompt_flush(args, root, info)
    if _prompt_is_first_report_pending(root, args.agent, info):
        message, receipt_required = _prompt_message(args, info, root)
        decision = None
        if not getattr(args, "compact", False):
            decision = _precheck_dispatch(
                args, root, args.agent, message, args.task,
                default_broadcast=False)
            if decision is not None and decision.action == "skip":
                _log_dispatch_skip(root, args.agent, args.task, message,
                                   decision, info)
                return 0
        meta = None
        if decision is not None:
            meta = {"dispatch_id": decision.dispatch_id,
                    "kind": _resolve_dispatch_kind(args, args.task)}
        enqueue_prompt(root, args.agent, message, receipt_required, args.task,
                       compact=bool(getattr(args, "compact", False)),
                       meta=meta)
        if decision is not None:
            # T238/P0-1：入队未消费；queued 超宽限允许同文重投（attempts 留痕）。
            dispatch_dedupe.mark(crew_dir(root), decision.dispatch_id, "queued")
        append_log(root, {
            "ts": utc_now(),
            "action": "prompt",
            "agent": args.agent,
            "role": info.get("role"),
            "runtime": info.get("runtime"),
            "delivery": "queued",
            "focus": "deferred-first-report",
            "sender": sender_agent_name(),
            "task": args.task,
            "ctx": None,
            "receipt_required": receipt_required,
            "message_digest": message_digest(message),
            "source": "enqueue",
            "result": "queued",
            **_repo_guard_log_fields(args),
        })
        if getattr(args, "json", False):
            print_json({"agent": args.agent, "queued": 1})
        else:
            print(f"已排队（首报后重投）：{args.agent}")
        return 0
    ctx_note = _prompt_check_ctx(args, info, root)
    message, receipt_required = _prompt_message(args, info, root)
    decision = None
    if not getattr(args, "compact", False):
        decision = _precheck_dispatch(
            args, root, args.agent, message, args.task, default_broadcast=False)
        if decision is not None and decision.action == "skip":
            _log_dispatch_skip(root, args.agent, args.task, message,
                               decision, info)
            return 0
    focused_empty = _prompt_check_focus(
        args, info, ctx_note, receipt_required, root)
    _prompt_check_approvals(args, info, ctx_note, receipt_required, root)
    dispatch_id = decision.dispatch_id if decision is not None else None
    try:
        _prompt_deliver(args, info, ctx_note, receipt_required, root, message,
                        focused_empty=focused_empty, dispatch_id=dispatch_id)
    except DispatchError:
        if dispatch_id:
            dispatch_dedupe.mark(crew_dir(root), dispatch_id, "failed")
        raise
    return 0


def _notify_stale_prompt_queue(root: Path, agent: str, queued: list[dict],
                               path: Path) -> None:
    """T223：排队消息过期转人工时主动通知 **sender**（inbox + Herdr）。

    P1-A：收件人是队列项 `sender`（谁派的活通知谁），不是滞留工位 agent。
    P1-B：notification_id 用稳定材料（项目/工位/sender/task/消息时间与摘要）
    哈希，不含 aging 秒数；同一队列重复 flush 只落一条 inbox、只弹一次 Herdr。
    写失败只告警，不改变 rc=2 的转人工语义。
    """
    now = time.time()
    ages: list[float] = []
    for item in queued:
        ts = parse_iso_ts(item.get("ts"))
        if ts is None:
            try:
                ts = path.stat().st_mtime
            except OSError:
                ts = now
        ages.append(now - ts)
    oldest = int(max(ages or [0]))
    tasks = sorted({str(item.get("task") or "—") for item in queued})
    senders = sorted({str(item.get("sender") or "").strip()
                      or sender_agent_name() for item in queued})
    message = (
        f"工位 {agent} 的排队消息超过 {PROMPT_QUEUE_MAX_AGE_SECONDS}s 未投递"
        f"（最旧 {oldest}s），已降级人工确认：{path}；共 {len(queued)} 条，"
        f"task={','.join(tasks)}。请确认该工位状态后执行 "
        f"`dispatch.py prompt --agent {agent} --flush`。")
    source_project = project_identity(root)
    from_agent = sender_agent_name()
    # 稳定幂等材料：aging 秒数每次 flush 都变，不能进 id。
    stable = "\x1f".join([
        source_project, agent, ",".join(senders), ",".join(tasks),
        ",".join(sorted(str(item.get("ts") or "") for item in queued)),
        ",".join(sorted(message_digest(str(item.get("message") or ""))
                        for item in queued)),
    ])
    base_id = "notify-" + hashlib.sha256(
        stable.encode("utf-8")).hexdigest()[:16]
    inbox = crew_dir(root) / "inbox"
    statuses: list[str] = []
    notified = False
    try:
        inbox.mkdir(parents=True, exist_ok=True)
        for target in senders:
            payload = {
                "kind": "notification",
                "notification_id": f"{base_id}-{target}",
                "from": f"{source_project}:{from_agent}",
                "from_project": source_project,
                "from_agent": from_agent,
                "from_root": str(root),
                "target": target,
                "ts": utc_now(),
                "message": message,
                "receipt_required": False,
                "status": "pending",
            }
            status, _inbox_path = write_peer_notification(inbox, payload)
            statuses.append(f"{target}:{status}")
            if status == "written" and not notified:
                notified = herdr_notify("排队派单过期待人工", message)
    except OSError as exc:
        print(f"排队过期通知落 inbox 失败（{inbox}）：{exc}", file=sys.stderr)
    append_log(root, {
        "ts": utc_now(), "action": "prompt", "agent": agent,
        "delivery": "none", "result": "queue-stale-notify",
        "inbox": ",".join(statuses) or "skipped",
        "targets": ",".join(senders),
        "herdr_notified": notified,
        "reason": message[:200],
    })


def _prompt_flush(args: argparse.Namespace, root: Path, info: dict) -> int:
    """首报后重投：把 `prompt-queue/<agent>.json` 的消息逐条注入并清队列。

    P1-1：flock 只保护「恢复残留 + 读 + 认领（rename 为 .inflight）」临界区；
    herdr 长调用不持锁。flush 期间新入队写回原 `<agent>.json`，不会被本次
    unlink 删除。ctx/聚焦/审批安全门与普通 prompt 同口径；任一条失败把未投
    消息并回队列，下次重试不重复。P2-4：排队消息过期（> 窗口）拒绝自动投递，
    降级人工 rc=2。

    T111 round-3：认领后每投一条原子重写 inflight 为剩余未投（journal）；进程
    在 claim/投递中被 kill（guard run_dispatch 120s、herdr 无超时）时，下一次
    flush 入口按 inflight 恢复并重投（at-least-once）；损坏 inflight 转人工。
    """
    path = prompt_queue_path(root, args.agent)
    lock_path = prompt_queue_lock_path(root, args.agent)
    if not path.is_file() and not prompt_queue_inflight_paths(root, args.agent):
        _print_flush_result(args, 0)
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        lock = crew_util.file_lock(lock_path)
    except OSError as exc:
        raise DispatchError(f"排队消息加锁失败（{lock_path}）：{exc}", 3) from exc
    with lock:
        restored = recover_prompt_inflight(root, args.agent)
        if restored:
            print(
                f"检测到中断残留 inflight，已恢复 {restored} 条"
                f"（at-least-once，可能重复投递）：{args.agent}",
                file=sys.stderr)
        queued = load_prompt_queue(path)
        if not queued:
            _print_flush_result(args, 0)
            return 0
        if prompt_queue_is_stale(queued, path):
            # T223：过期转人工时主动通知 sender，不等人工下一次 flush 才看见。
            _notify_stale_prompt_queue(root, args.agent, queued, path)
            raise DispatchError(
                f"排队消息已过期（> {PROMPT_QUEUE_MAX_AGE_SECONDS}s，"
                f"降级人工确认后重投；已主动通知 sender）：{path}", 2)
        inflight = path.with_name(
            f"{path.name}.inflight-{os.getpid()}-{time.time_ns()}")
        os.replace(path, inflight)
    delivered, deferred = _flush_deliver_queue(
        args, info, root, queued, inflight, path)
    deferred_items = [item for item, _reason in deferred]
    _restore_prompt_queue(path, inflight, deferred_items)
    details = "；".join(
        f"task={item.get('task')}：{reason}" for item, reason in deferred)
    if deferred:
        # T223：已知高 ctx 被拒（含混合队列部分被拒）必须非 0 并逐条给原因；
        # 未知 ctx 已默认放行，不再产生 needs_allow_unknown_ctx。
        if delivered:
            head = (f"已重投 {delivered} 条，但仍有 {len(deferred)} 条被 ctx "
                    "门拒绝（已保留排队）")
        else:
            head = "排队消息均被 ctx 门拒绝（已保留排队）"
        raise DispatchError(f"{head}：{args.agent}；{details}", 1)
    _print_flush_result(args, delivered)
    return 0


def _flush_deliver_queue(args: argparse.Namespace, info: dict, root: Path,
                         queued: list[dict], inflight: Path,
                         path: Path) -> tuple[int, list[tuple[dict, str]]]:
    """逐条投递认领队列；单项 ctx 被拒保留排队，异常并回。

    T223：返回 (投递数, [(暂缓项, 拒绝原因)])；任何队列项 ctx 未知一律放行并
    审计 ctx_unknown_allowed=1，已知数值仍按阈值门判定。
    """
    delivered = 0
    handled = 0
    # 单项 ctx 被拒、保留排队的消息 + 原因（按原顺序）
    deferred: list[tuple[dict, str]] = []
    focused_empty: bool | None = None
    try:
        # T135：窗口内已投过的同 task+正文跳过，防队列重投与人工重投叠发。
        seen = recent_prompt_digests(root, args.agent)
        # T176 A2：该 task 已有 done 回执 → 排队项即时转换，不再重投叫醒。
        done = dispatch_dedupe.done_tasks(crew_dir(root))
        for index, item in enumerate(queued):
            item_compact = bool(item.get("compact"))
            # T144/P2-2：ctx 门按队列项逐条判定——compact 项豁免、普通项照常拒，
            # 不再用整批 flush 参数（否则 --flush --compact 会把豁免套给普通消息）。
            # T223/Captain 口径：任何队列项 ctx 未知一律放行并审计（source 随
            # 队列项落盘供审计）；已知数值仍走阈值门。
            item_source = str(item.get("source") or "enqueue")
            try:
                ctx_note = _prompt_check_ctx(
                    args, info, root, compact=item_compact,
                    task=item.get("task"), source=item_source)
            except DispatchError as exc:
                # P2-B：环境错误（herdr agent list 不可用等，rc=3）立即中止整批，
                # 不当作单项 ctx 拒绝——投递通道本身不可用，继续只会误判。
                if exc.code == 3:
                    raise
                # T144/P2-1：单项被 ctx 拒不再中止整批——保留排队、继续投后面的项，
                # 否则 [普通, compact] 里 compact 永远投不出去（混合队列饿死）。
                deferred.append((item, str(exc)))
                print(
                    f"跳过被 ctx 门拒绝的排队消息（保留排队）：{args.agent} "
                    f"task={item.get('task')}：{exc}", file=sys.stderr)
            else:
                if focused_empty is None:
                    # P2-3：聚焦/审批拒绝行复用逐项判定的实际 ctx 读数，不再用占位串。
                    focused_empty = _prompt_check_focus(args, info, ctx_note, True, root)
                    _prompt_check_approvals(args, info, ctx_note, True, root)
                if dispatch_dedupe.queue_item_is_done(item, done):
                    _log_queue_done_skip(root, args.agent, item)
                elif _flush_deliver_one(args, info, ctx_note, root, item,
                                        focused_empty, seen,
                                        compact=item_compact):
                    delivered += 1
            handled = index + 1
            pending = [entry for entry, _reason in deferred] + queued[handled:]
            if pending:
                # journal：每处理一条后原子收缩 inflight；中断后按剩余恢复。
                write_json_atomic(
                    inflight, {"agent": args.agent, "messages": pending})
            else:
                inflight.unlink(missing_ok=True)
    except (DispatchError, OSError) as exc:
        _restore_prompt_queue(
            path, inflight,
            [entry for entry, _reason in deferred] + queued[handled:])
        if isinstance(exc, OSError):
            raise DispatchError(
                f"排队 journal 写入失败，已并回队列：{exc}", 1) from exc
        raise
    return delivered, deferred


def _log_queue_done_skip(root: Path, agent: str, item: dict) -> None:
    """T176 A2：排队项因该 task 已有 done 回执被丢弃，留审计行。"""
    append_log(root, {
        "ts": utc_now(), "action": "prompt", "agent": agent,
        "task": item.get("task"), "delivery": "none",
        "result": "queue-done-skip",
        "reason": "该 task 已有 done 回执，丢弃排队重投（不再重复叫醒）",
    })


def _print_flush_result(args: argparse.Namespace, delivered: int) -> None:
    if getattr(args, "json", False):
        print_json({"agent": args.agent, "flushed": delivered})
    elif delivered:
        print(f"已重投排队消息 {delivered} 条：{args.agent}")
    else:
        print(f"无排队消息：{args.agent}")


def _audit_ctx_unknown_allowed(root: Path, agent: str, info: dict,
                               task: str | None, source: str,
                               ctx_note: str) -> None:
    """T223：ctx 未知放行的审计行（含 task/source/pane），供事后核查。"""
    append_log(root, {
        "ts": utc_now(),
        "action": "prompt",
        "agent": agent,
        "role": info.get("role"),
        "runtime": info.get("runtime"),
        "delivery": "none",
        "focus": "ctx-unknown-allowed",
        "sender": sender_agent_name(),
        "task": task,
        "source": source,
        "pane": info.get("pane") or "—",
        "ctx": "unknown",
        "ctx_unknown_allowed": 1,
        "result": "ctx-unknown-allowed",
        "reason": ctx_note[:200],
    })


def _prompt_check_ctx(args: argparse.Namespace, info: dict, root: Path,
                      *, compact: bool | None = None,
                      task: str | None = None,
                      source: str = "prompt") -> str:
    # T69①：worker ctx 阈值门（已知 >40% 拒新切片、≥60% 拒派关闭重建；helm
    # 豁免；firstmate 读 helm.ctxWarn/ctxHandoff 判定）。
    # 安全门（聚焦/审批）在其后照常。
    # S-4：已知超阈拒派必须落 agent-log（result=refused-ctx），事后可查。
    # T144/P2-2：flush 逐条传 compact/task（队列项语义），普通 prompt 缺省取 args。
    # T223/Captain 口径：ctx 未知一律放行并审计 ctx_unknown_allowed=1；已知
    # 数值仍走阈值门，不放宽超限场景。
    if compact is None:
        compact = bool(getattr(args, "compact", False))
    if task is None:
        task = getattr(args, "task", None)
    role_l = str(info.get("role") or "").strip().lower()
    try:
        _ctx_ratio, ctx_note = check_worker_ctx(
            args.agent, info.get("role"),
            bool(getattr(args, "allow_unknown_ctx", False)), compact=compact,
            root=root)
        if _ctx_ratio is None and "ctx 未知" in ctx_note:
            _audit_ctx_unknown_allowed(
                root, args.agent, info, task, source, ctx_note)
        if role_l == "firstmate" and "ctx 未知" in ctx_note:
            print(f"dispatch: warning: {args.agent} {ctx_note}", file=sys.stderr)
    except DispatchError as exc:
        # P2-B：环境错误（如 herdr agent list 不可用，rc=3）不是 ctx 拒绝，
        # 单独留痕，避免误记 refused-ctx。
        env_error = exc.code == 3
        row = {
            "ts": utc_now(),
            "action": "prompt",
            "agent": args.agent,
            "role": info.get("role"),
            "runtime": info.get("runtime"),
            "delivery": "none",
            "focus": "ctx-env-error" if env_error else "unchecked",
            "sender": sender_agent_name(),
            "task": task,
            "ctx": "env-error" if env_error else "refused-ctx",
            "receipt_required": None,
            "result": "ctx-env-error" if env_error else "refused-ctx",
            "reason": str(exc)[:200],
        }
        if compact:
            row["compact"] = 1
        append_log(root, row)
        raise
    return ctx_note


def _target_role(root: Path, target: str) -> str:
    """dispatch 注册表中的目标角色（未注册/不可读返回空串）。"""
    try:
        info = load_registry(root).get(target)
    except DispatchError:
        return ""
    return str((info or {}).get("role") or "") if isinstance(info, dict) else ""


def _audit_prompt_box(root: Path, target: str, verdict: dict, action: str,
                      role: str | None = None,
                      extra: dict | None = None) -> None:
    try:
        crew = crew_dir(root)
    except CrewPathsError:
        return
    if role is None:
        role = _target_role(root, target)
    fields = {"entry": "dispatch", "role": str(role or "")}
    if extra:
        fields.update(extra)
    crew_prompt_box.audit(crew, target, verdict, action, fields)
    warning = crew_prompt_box.drift_warning(crew, verdict)
    if warning:
        print(warning, file=sys.stderr)


def _verdict_untrusted(verdict: dict) -> bool:
    """unknown/degraded/降级读屏：不可信，清空一次后可直接注入。"""
    if crew_prompt_box.is_degraded(verdict):
        return True
    return str(verdict.get("verdict") or "") in ("unknown", "degraded")


def _prompt_check_focus(args: argparse.Namespace, info: dict, ctx_note: str,
                        receipt_required: bool, root: Path) -> bool:
    """聚焦守卫；返回 True 表示「聚焦+输入区空（双采样）」放行并加醒目前缀。

    T132：开关 `guard.focusedEmptyInject` 对所有目标生效（不再限 helm）。
    """
    focused, focus_reason, _present = pane_focus_state(args.agent)
    if focused is True and crew_prompt_box.focused_empty_enabled(root):
        if pending_approval_for(args.agent):
            return False  # 审批硬门交给 _prompt_check_approvals 拒绝
        adapter = crew_prompt_adapters.adapter_for(
            args.agent, root=root,
            runtime=str(info.get("runtime") or ""))
        verdict = adapter.get_verdict(args.agent)
        empty = verdict.get("verdict") == "empty"
        if (not empty and _verdict_untrusted(verdict)
                and crew_prompt_adapters.clearable(verdict)):
            # P0：结构不确定（schema/交叉校验）清空一次后直接注入；硬门不碰。
            cleared, _meta = adapter.clear_input(args.agent)
            verdict = {**verdict, "rechecked": True,
                       "clear_ok": bool(cleared)}
            empty = bool(cleared)
            if not cleared:
                crew_prompt_adapters.record_inject_failure(
                    crew_dir(root), args.agent, runtime=adapter.runtime,
                    reason="clear-failed")
        _audit_prompt_box(root, args.agent, verdict,
                          "inject" if empty else "skip",
                          role=str(info.get("role") or ""))
        if empty:
            return True
        append_log(root, {
            "ts": utc_now(),
            "action": "prompt",
            "agent": args.agent,
            "role": info.get("role"),
            "runtime": info.get("runtime"),
            "delivery": "none",
            "focus": "focused",
            "focus_reason": verdict.get("reason"),
            "sender": sender_agent_name(),
            "task": getattr(args, "task", None),
            "ctx": ctx_note,
            "receipt_required": receipt_required,
            "result": "refused",
            "promptBox": {"verdict": verdict.get("verdict"), "action": "skip"},
        })
        raise DispatchError(
            f"目标 {args.agent} 的 pane 聚焦且输入区不可注入"
            f"（{verdict.get('reason')}）：已拒绝注入，避免并入 Captain 正在写的内容。"
            "请让 Captain 清空输入区或切走焦点后重试，"
            "或改用 crew-msg.py write 落 inbox + 通知。", 2)
    if focused is not False:
        append_log(root, {
            "ts": utc_now(),
            "action": "prompt",
            "agent": args.agent,
            "role": info.get("role"),
            "runtime": info.get("runtime"),
            "delivery": "none",
            "focus": "focused" if focused else "unknown",
            "focus_reason": focus_reason or None,
            "sender": sender_agent_name(),
            "task": getattr(args, "task", None),
            "ctx": ctx_note,
            "receipt_required": receipt_required,
            "result": "refused",
        })
        if focused:
            raise DispatchError(
                f"目标 {args.agent} 的 pane 当前聚焦（Captain 正在使用）：已拒绝注入，"
                "避免覆盖输入。请让 Captain 切走焦点后重试，"
                "或改用 crew-msg.py write 落 inbox + 通知。", 2)
        raise DispatchError(
            f"无法判定目标 {args.agent} 的 pane 聚焦状态（{focus_reason}）："
            "按 fail-safe 拒绝注入。先检查 `herdr pane list`，恢复后重试。", 2)
    return False


def _prompt_check_approvals(args: argparse.Namespace, info: dict, ctx_note: str,
                            receipt_required: bool, root: Path) -> None:
    approvals = pending_approval_for(args.agent)
    if not approvals:
        return
    first = approvals[0]
    age_minutes = int(first.get("age_seconds") or 0) // 60
    reason = (
        f"目标有未闭合审批（{args.agent}，callId {first.get('call_id') or '?'}，"
        f"tool={first.get('tool') or '?'}，等待 {age_minutes} 分钟）："
        "已拒绝注入，避免注入被审批对话框消费为批准。"
        "请先人工处置对话框，或改用 crew-msg.py write 落 inbox + 通知。")
    append_log(root, {
        "ts": utc_now(),
        "action": "prompt",
        "agent": args.agent,
        "role": info.get("role"),
        "runtime": info.get("runtime"),
        "delivery": "inbox_fallback",
        "focus": "unfocused",
        "sender": sender_agent_name(),
        "task": getattr(args, "task", None),
        "ctx": ctx_note,
        "receipt_required": receipt_required,
        "result": "refused",
        "approvalPending": {
            "callId": first.get("call_id"),
            "tool": first.get("tool"),
            "ageSeconds": first.get("age_seconds"),
        },
    })
    herdr_notify("dispatch prompt 未注入", reason)
    raise DispatchError(reason, 2)


def _prompt_deliver(args: argparse.Namespace, info: dict, ctx_note: str,
                    receipt_required: bool, root: Path, message: str,
                    *, focused_empty: bool = False, task: str | None = None,
                    queued_flush: bool = False,
                    compact: bool | None = None,
                    source: str = "prompt",
                    quiet: bool = False,
                    dispatch_id: str | None = None) -> None:
    # T236：prompt 三处校验之二——herdr 注入前复检（普通投递与 flush 共用）。
    _repo_guard_prompt(args, root)
    digest = message_digest(message)  # 前缀前计算，与队列 flush 去重同口径
    if compact is None:
        compact = bool(getattr(args, "compact", False))
    if focused_empty and not compact:
        # T144：/compact 必须整条以斜杠开头才能被识别为命令，聚焦空输入也
        # 不能加叫醒前缀（否则会当成普通文本，压缩不执行）。
        message = crew_prompt_box.prefixed(message)
    run_herdr(["herdr", "agent", "prompt", args.agent, message])
    task_value = task if task is not None else getattr(args, "task", None)
    row = {
        "ts": utc_now(),
        "action": "prompt",
        "agent": args.agent,
        "role": info.get("role"),
        "runtime": info.get("runtime"),
        "delivery": "herdr",
        "focus": "focused-empty" if focused_empty else "unfocused",
        "sender": sender_agent_name(),
        "task": task_value,
        "ctx": ctx_note,
        "receipt_required": receipt_required,
        "message_digest": digest,
        "source": source,
        "result": "ok",
        **_repo_guard_log_fields(args),
    }
    if queued_flush:
        row["queuedFlush"] = True
    if compact:
        row["compact"] = 1
    append_log(root, row)
    if dispatch_id:
        dispatch_dedupe.mark(crew_dir(root), dispatch_id, "delivered")
    # T145：任务级派单标记——guard 以「当前任务最近一次标记」为首报窗口起点，
    # 复用工位不重新 start 也能识别新任务首报；无 task 的提示（如 /compact）不落。
    # P1-1（评审第 1 轮）：flush/queuedFlush 是首报窗口内的重投，不构成任务级
    # 起点（与 `_worker_task_starts` 排除 queuedFlush 同口径）——否则标记会把
    # 首报窗口推到重投时刻，已完工报告类工位的完工回执会被误判为首报。
    if str(task_value or "").strip() and not queued_flush:
        append_log(root, {
            "ts": utc_now(),
            "action": "task-marker",
            "agent": args.agent,
            "role": info.get("role"),
            "runtime": info.get("runtime"),
            "delivery": "task-marker",
            "focus": "task-inject",
            "kind": "task-dispatch",
            "sender": sender_agent_name(),
            "task": task_value,
            "result": "ok",
        })
    if quiet:
        return
    print(f"已发送提示：{args.agent}" if not args.json else json.dumps(
        {"agent": args.agent, "result": "ok", "delivery": "herdr"}, ensure_ascii=False))


def cmd_notify(args: argparse.Namespace, root: Path) -> int:
    """跨项目通知：先落收件方 inbox，再 herdr agent prompt；不查/不写注册表，
    不 start/close/碰 pane/tab。T221：done/working/blocked/审批中硬门不注入；
    其余以输入区 verdict 为主（empty 注入，content/unknown 默认 inbox，
    `--force-inject` 显式放行并留痕）；收件方 inbox 解析失败时显式告知。"""
    if args.ack:
        if (args.message or getattr(args, "message_file", None)
                or args.agent or args.workspace or args.role
                or getattr(args, "force_inject", False)):
            raise DispatchError("--ack 只能单独使用（不发送、不解析目标）", 1)
        return cmd_notify_ack(args.ack, root)
    # 2.2.32/T76/B3：notify 同批收窄——--message 只接受文件路径（--ack 除外），
    # 不保留内联通道（否则 BUG-010 残留一条口子，与 Captain「不再手拼参数」矛盾）。
    message, receipt_required = _message_with_receipt(args)
    target, resolution, target_entry, agents, list_error = _notify_resolve_target(args)
    task = getattr(args, "task", None)
    # T236：notify 只拦执行派单（task/dedupe-key）；broadcast 跨项目通报放行。
    notify_kind = _resolve_dispatch_kind(args, task, default_broadcast=True)
    _repo_guard_notify(args, root, target, target_entry, notify_kind)
    decision = _precheck_dispatch(
        args, root, target, message, task, default_broadcast=True,
        receipt_required=receipt_required)
    if decision is not None and decision.action == "skip":
        _log_dispatch_skip(root, target, task, message, decision)
        return 0
    dispatch_id = decision.dispatch_id if decision is not None else None
    try:
        inbox_status, inbox_path, inbox_reason = _notify_write_inbox(
            root, target, target_entry, message, receipt_required, list_error)
        trace: dict = {}
        channel, prompt_skipped, focus_reason, notified, skip_reason = _notify_deliver(
            target, target_entry, agents, message, list_error, root=root,
            force_inject=bool(getattr(args, "force_inject", False)),
            receipt_required=receipt_required, trace=trace)
        rc = _notify_finish(
            args, root, target, resolution, channel, prompt_skipped, focus_reason,
            notified, receipt_required, inbox_status, inbox_path, inbox_reason,
            skip_reason, trace=trace)
    except DispatchError:
        if dispatch_id:
            dispatch_dedupe.mark(crew_dir(root), dispatch_id, "failed")
        raise
    if dispatch_id:
        dispatch_dedupe.mark(crew_dir(root), dispatch_id, "delivered")
    return rc


def _notify_resolve_target(args: argparse.Namespace):
    if args.agent:
        if args.workspace or args.role:
            raise DispatchError("--agent 与 --workspace/--role 不能同时使用", 1)
        target, resolution = args.agent, "literal"
        try:
            agents = herdr_agents()
        except DispatchError as exc:
            agents = []
            target_entry = None
            list_error = f"herdr agent list 不可用：{exc}"
        else:
            target_entry = resolve_agent_entry(agents, target)
            list_error = ""
    else:
        if not args.role:
            raise DispatchError("--workspace/--role 解析模式必须提供 --role", 1)
        agents = herdr_agents()
        target = resolve_notify_target(agents, args.workspace, args.role)
        resolution = "resolved"
        target_entry = resolve_agent_entry(agents, target)
        list_error = ""
    return target, resolution, target_entry, agents, list_error


def _notify_write_inbox(root: Path, target: str, target_entry: dict | None,
                        message: str, receipt_required: bool,
                        list_error: str) -> tuple[str, Path | None, str]:
    # 文件真源先落盘（R1/P3）；解析失败不阻断 prompt，但必须在输出与日志显式说明。
    inbox, inbox_reason = resolve_peer_inbox(target_entry)
    if inbox is None and list_error:
        inbox_reason = list_error
    inbox_status, inbox_path = "skipped", None
    if inbox is not None:
        source_project = project_identity(root)
        from_agent = sender_agent_name()
        payload_file = {
            "kind": "notification",
            "notification_id": notification_id_for(
                f"{source_project}:{from_agent}", target, message, receipt_required),
            "from": f"{source_project}:{from_agent}",
            "from_project": source_project,
            "from_agent": from_agent,
            "from_root": str(root),
            "target": target,
            "target_project": str(target_entry.get("cwd")
                                  or target_entry.get("foreground_cwd") or ""),
            "target_inbox": str(inbox),
            "ts": utc_now(),
            "message": message,
            "receipt_required": receipt_required,
            "status": "pending",
        }
        try:
            inbox_status, inbox_path = write_peer_notification(inbox, payload_file)
        except OSError as exc:
            inbox_status, inbox_path = "skipped", None
            inbox_reason = f"收件方 inbox 写入失败：{exc}"
    return inbox_status, inbox_path, inbox_reason


_NOTIFY_HARD_STATUSES = frozenset({"working", "blocked", "awaiting_approval"})


def _notify_defer(target: str, prompt_skipped: str, skip_reason: str,
                  message: str, trace: dict):
    """硬门/不可注入：只落收件方 inbox + Herdr 通知（上方已落盘）。"""
    trace["decision"] = "inbox"
    notified = herdr_notify(
        "跨项目通知（未注入）",
        f"{target}：{skip_reason}。\n{message}",
    )
    return "inbox_fallback", prompt_skipped, notified


def _notify_engine_skip(target: str, decision, action: str, status: str,
                        approvals: list[dict],
                        verdict: dict | None) -> tuple[str, str]:
    """引擎不注入时的 skip_reason 与 prompt_skipped 归因（保持旧文案口径）。"""
    if approvals:
        first = approvals[0]
        return (f"目标 {target} 未闭合审批（callId "
                f"{first.get('call_id') or '?'}，"
                f"tool={first.get('tool') or '?'}）（硬门）：不注入；"
                "已跳过注入，请查收件方 inbox", "approval")
    if status in _NOTIFY_HARD_STATUSES:
        return (f"目标状态 {status}（硬门）：只落收件方 inbox，不注入",
                status)
    if action == "escalate":
        return ("目标持续不可注入，已升级（inbox + ack 通知）", "escalate")
    state = str((verdict or {}).get("verdict") or "")
    reason = str((verdict or {}).get("reason") or "")
    if state == "content":
        return (f"输入区有可信草稿（{reason or 'content'}），保护草稿暂不注入",
                "content")
    if state in ("unknown", "degraded"):
        return (f"输入区不可信（{reason or state}），复核未通过，短退避后重试",
                state)
    code = decision.reason_code if decision is not None else "wait"
    return (f"本轮暂不注入（{code}），已留待下一轮/人工处理", "wait")


def _notify_settle(crew_wake_dispatch, result: dict, outcome: str,
                   root: Path, target: str) -> None:
    """settle 失败不阻断主流程，记引擎错误审计。"""
    try:
        crew_wake_dispatch.settle(result, outcome, time.time())
    except Exception as exc:  # noqa: BLE001
        crew_wake_dispatch.audit_error(
            crew_dir(root), result.get("event_id") or f"notify:{target}",
            exc, time.time())


def _notify_engine_audit(root: Path, target: str, verdict, action: str,
                         focused, trace: dict, force_inject: bool) -> None:
    """notify 引擎注入审计（自 _notify_deliver_engine 拆出）。"""
    _audit_prompt_box(
        root, target,
        verdict or {"verdict": "unknown", "reason": "force-inject"},
        "inject" if action in ("inject", "force-inject") else "skip",
        extra={"focus": focused, "pane": trace.get("pane"),
               "force_inject": 1 if force_inject else 0,
               "decision": trace["decision"]})


def _notify_engine_recheck(target: str, crew: Path, adapter, verdict,
                           *, injectable: bool, focused, trace: dict):
    """P0：recheck-clear 时清空一次并回填 clear_ok；硬门/检测器故障不碰。"""
    if not (injectable and focused is True
            and crew_prompt_adapters.clearable(verdict or {})):
        return verdict
    cleared, _meta = adapter.clear_input(target)
    verdict = {**(verdict or {}), "rechecked": True,
               "clear_ok": bool(cleared)}
    trace["verdict"] = verdict
    trace["clear_ok"] = bool(cleared)
    if not cleared:
        crew_prompt_adapters.record_inject_failure(
            crew, target, runtime=adapter.runtime, reason="clear-failed")
    return verdict


def _notify_engine_deliver(target: str, message: str, *, crew: Path, adapter,
                           verdict, result: dict, trace: dict, root: Path,
                           focus_reason):
    """执行引擎已判定的注入；失败 fail-loud 并落 inbox。"""
    import crew_wake_dispatch
    text = (crew_prompt_box.prefixed(message)
            if (verdict is not None or trace["forced"]) else message)
    try:
        run_herdr(["herdr", "agent", "prompt", target, text])
        trace["injected"] = True
    except Exception as exc:  # noqa: BLE001 - 不静默丢通知
        crew_prompt_adapters.record_inject_failure(
            crew, target, runtime=adapter.runtime, reason="inject-failed")
        _notify_settle(crew_wake_dispatch, result, "unknown", root, target)
        skip_reason = f"注入失败（{type(exc).__name__}）：只落收件方 inbox"
        channel, skipped, notified = _notify_defer(
            target, "inject-error", skip_reason, message, trace)
        return channel, skipped, focus_reason, notified, skip_reason
    crew_prompt_adapters.record_inject_success(crew, target)
    _notify_settle(crew_wake_dispatch, result, "delivered", root, target)
    return "herdr", None, focus_reason, False, ""


def _notify_deliver_engine(target: str, target_entry: dict | None,
                           agents: list, message: str, *, root: Path,
                           receipt_required: bool, force_inject: bool,
                           focused, focus_reason, present: bool,
                           approvals: list[dict], trace: dict):
    """T233 M2：dispatch notify 的注入判定全部交给统一引擎。"""
    import crew_wake_dispatch
    crew = crew_dir(root)
    status = str((target_entry or {}).get("agent_status")
                 or "").strip().lower()
    approval_open = bool(approvals)
    notification_id = notification_id_for(
        f"{project_identity(root)}:{sender_agent_name()}", target, message,
        receipt_required)
    verdict = None
    adapter = crew_prompt_adapters.adapter_for(
        target, crew_dir=crew,
        runtime=str((target_entry or {}).get("runtime") or ""))
    injectable = crew_prompt_box.focused_empty_enabled(root)
    sample = ((focused is True or (focused is None and present))
              and not force_inject)
    if (sample and not approval_open and status not in _NOTIFY_HARD_STATUSES
            and injectable):
        verdict = adapter.get_verdict(target)
        trace["verdict"] = verdict
    elif (focused in (True, None) and not injectable
          and not force_inject and not approval_open
          and status not in _NOTIFY_HARD_STATUSES):
        # P1-1：focusedEmptyInject=false 时聚焦/不可判定保守落 inbox。
        verdict = {"verdict": "unknown",
                   "reason": "focused_not_injectable（聚焦未开启空输入注入）"}
        trace["verdict"] = verdict

    def run(value, *, rechecked: bool = False):
        return crew_wake_dispatch.process(
            crew, target=target, notification_id=notification_id,
            status=status, approval_open=approval_open, verdict=value,
            focused=focused, force_inject=force_inject, now=time.time(),
            rechecked=rechecked)

    result = run(verdict)
    if result["action"] == "recheck-clear":
        # P0：适配器清空一次；成功则直接注入，失败按复核失败落 inbox。
        verdict = _notify_engine_recheck(
            target, crew, adapter, verdict, injectable=injectable,
            focused=focused, trace=trace)
        result = run(verdict, rechecked=True)
    action = result["action"]
    decision = result.get("decision")
    trace["decision"] = ("force" if action == "force-inject"
                         else "inject" if action == "inject" else "inbox")
    trace["forced"] = action == "force-inject"
    if decision is not None and (verdict is not None or trace["forced"]):
        _notify_engine_audit(root, target, verdict, action, focused, trace,
                             force_inject)
    if action == "escalate":
        crew_prompt_adapters.record_inject_failure(
            crew, target, runtime=adapter.runtime,
            reason="engine-escalate", force_escalate=True)
    if action in ("inject", "force-inject"):
        return _notify_engine_deliver(
            target, message, crew=crew, adapter=adapter, verdict=verdict,
            result=result, trace=trace, root=root, focus_reason=focus_reason)
    if decision is None and result.get("reason_code") == "already-delivered":
        return ("dedup", "dedup", focus_reason, False,
                "同一通知已投递（幂等跳过注入）")
    _notify_settle(crew_wake_dispatch, result, "not_delivered", root, target)
    skip_reason, code = _notify_engine_skip(
        target, decision, action, status, approvals, verdict)
    channel, prompt_skipped, notified = _notify_defer(
        target, code, skip_reason, message, trace)
    return channel, prompt_skipped, focus_reason, notified, skip_reason


def _notify_prompt_box_inject(target: str, message: str, *, focused,
                              force_inject: bool, root: Path | None,
                              trace: dict):
    """聚焦/聚焦未知时的输入区判定；可注入则注入并返回 (True, "")。"""
    if root is None or not crew_prompt_box.focused_empty_enabled(root):
        trace["decision"] = "inbox"
        return False, ""
    crew = crew_dir(root)
    adapter = crew_prompt_adapters.adapter_for(target, crew_dir=crew)
    verdict = adapter.get_verdict(target)
    trace["verdict"] = verdict
    empty = verdict.get("verdict") == "empty"
    if (not empty and _verdict_untrusted(verdict)
            and crew_prompt_adapters.clearable(verdict)):
        # P0：结构不确定判定清空一次，成功后直接注入。
        cleared, _meta = adapter.clear_input(target)
        verdict = {**verdict, "rechecked": True, "clear_ok": bool(cleared)}
        trace["verdict"] = verdict
        trace["clear_ok"] = bool(cleared)
        empty = bool(cleared)
        if not cleared:
            crew_prompt_adapters.record_inject_failure(
                crew, target, runtime=adapter.runtime,
                reason="clear-failed")
    use_force = force_inject and not empty
    trace["decision"] = "inject" if empty else ("force" if use_force else "inbox")
    _audit_prompt_box(
        root, target, verdict,
        "inject" if (empty or use_force) else "skip",
        extra={"focus": focused, "pane": trace.get("pane"),
               "force_inject": 1 if use_force else 0,
               "decision": trace["decision"]})
    if empty or use_force:
        trace["forced"] = bool(use_force)
        try:
            run_herdr(["herdr", "agent", "prompt", target,
                       crew_prompt_box.prefixed(message)])
        except Exception:
            crew_prompt_adapters.record_inject_failure(
                crew, target, runtime=adapter.runtime,
                reason="inject-failed")
            raise
        crew_prompt_adapters.record_inject_success(crew, target)
        return True, ""
    return False, f"输入区不可注入（{verdict.get('reason')}）"


def _notify_deliver(target: str, target_entry: dict | None, agents: list,
                    message: str, list_error: str, *, root: Path | None = None,
                    force_inject: bool = False, receipt_required: bool = False,
                    trace: dict | None = None):
    """T221：硬门只落 inbox；其余以输入区 verdict 为主，focused 仅审计。"""
    if trace is None:
        trace = {}
    focused, focus_reason, present = pane_focus_state(
        target, None if list_error else agents)
    trace["focus"] = focused
    trace["pane"] = str((target_entry or {}).get("pane_id") or "") or None
    target_status = str((target_entry or {}).get("agent_status") or "").strip().lower()
    approvals: list[dict] = []
    if (target_entry is not None and target_status not in _NOTIFY_HARD_STATUSES
            and target_status != "done"):
        approvals = pending_approval_for(target, entry=target_entry)
    # T233 M3b：dispatch-notify 引擎恒为唯一决策路径；异常只审计+告警，
    # 不注入、不回退旧路径。
    if target_status != "done":
        try:
            return _notify_deliver_engine(
                target, target_entry, agents, message, root=root,
                receipt_required=receipt_required, force_inject=force_inject,
                focused=focused, focus_reason=focus_reason, present=present,
                approvals=approvals, trace=trace)
        except Exception as exc:  # noqa: BLE001 - 审计+告警，不静默丢通知
            if trace.get("injected"):
                return ("herdr", None, focus_reason, False, "")
            now = time.time()
            try:
                notif_id = notification_id_for(
                    f"{project_identity(root)}:{sender_agent_name()}", target,
                    message, receipt_required)
                import crew_wake_dispatch
                crew_wake_dispatch.audit_error(
                    crew_dir(root), f"notify:{notif_id}", exc, now)
                herdr_notify(
                    "dispatch-notify 引擎异常",
                    f"{target} 引擎异常（{type(exc).__name__}），本轮未注入")
            except Exception:  # noqa: BLE001
                pass
            trace["decision"] = "engine-error"
            append_log(root, {
                "ts": utc_now(), "action": "notify-engine-error",
                "target": target, "error": type(exc).__name__,
                "result": "degraded"})
            return ("inbox", None, "引擎异常，本轮未注入", False, "")
    trace["decision"] = "inbox"
    trace["forced"] = False
    return ("inbox", "done", "目标已完成回合（agent_status=done）",
            False, "目标已完成回合：只落收件方 inbox，不注入")


def _notify_trace_fields(trace: dict) -> dict:
    """T221 审计字段：focused 原值、决策、pane、verdict/reason、forced。"""
    fields: dict = {"focus": trace.get("focus")}
    if trace.get("pane"):
        fields["pane"] = trace["pane"]
    if trace.get("decision"):
        fields["decision"] = trace["decision"]
    verdict = trace.get("verdict") or {}
    if verdict:
        fields["prompt_box"] = {"verdict": verdict.get("verdict"),
                                "reason": verdict.get("reason"),
                                "samples": verdict.get("samples")}
    if trace.get("forced"):
        fields["forced"] = True
    return fields


def _notify_finish(args: argparse.Namespace, root: Path, target: str,
                   resolution: str, channel: str, prompt_skipped: str | None,
                   focus_reason: str | None, notified: bool,
                   receipt_required: bool, inbox_status: str,
                   inbox_path: Path | None, inbox_reason: str,
                   skip_reason: str, trace: dict | None = None) -> int:
    result = "ok"
    if prompt_skipped and inbox_status not in ("written", "dedup"):
        result = "degraded"
    trace = trace or {}
    forced = bool(trace.get("forced"))
    row = {
        "ts": utc_now(),
        "action": "notify",
        "agent": target,
        "target": target,
        "delivery": channel,
        "target_resolution": resolution,
        "prompt_skipped": prompt_skipped,
        "focus_reason": focus_reason or None,
        "notified": notified,
        "receipt_required": receipt_required,
        "inbox_status": inbox_status,
        "inbox_path": str(inbox_path) if inbox_path else None,
        "inbox_reason": inbox_reason or None,
        "result": result,
    }
    row.update(_notify_trace_fields(trace))
    # T236：notify 台账补 senderRepo/targetRepo/targetCwd/targetWorkspace/repoGuard
    row.update(_repo_guard_log_fields(args))
    if args.role:
        row["role"] = args.role
    if skip_reason:
        row["skip_reason"] = skip_reason
    append_log(root, row)
    payload = {
        "agent": target,
        "target": target,
        "delivery": channel,
        "target_resolution": resolution,
        "prompt_skipped": prompt_skipped,
        "notified": notified,
        "receipt_required": receipt_required,
        "inbox": {
            "status": inbox_status,
            "path": str(inbox_path) if inbox_path else None,
            "reason": inbox_reason or None,
        },
        "result": result,
    }
    if args.role:
        payload["role"] = args.role
    if forced:
        payload["forced"] = True
    if skip_reason:
        payload["skip_reason"] = skip_reason
    if args.workspace:
        payload["workspace"] = args.workspace
    if args.json:
        print_json(payload)
    elif prompt_skipped:
        print(f"{skip_reason}：已跳过注入")
        if inbox_status in ("written", "dedup"):
            label = "已落" if inbox_status == "written" else "已存在（去重）"
            print(f"通知{label}收件方 inbox：{inbox_path}")
        else:
            print(f"未落收件方 inbox：{inbox_reason or '原因未知'}")
        print(f"Herdr 通知：{'已发送' if notified else '未发送（HERDR_ENV 未启用或失败）'}")
    else:
        print(f"已通知：{target}")
        if inbox_status in ("written", "dedup"):
            label = "已落" if inbox_status == "written" else "已存在（去重）"
            print(f"通知{label}收件方 inbox：{inbox_path}")
        else:
            print(f"未落收件方 inbox：{inbox_reason or '原因未知'}"
                  "（已降级为 pane prompt）")
    if result != "ok":
        print("通知未送达：请人工转达或检查收件方项目", file=sys.stderr)
    return 0 if result == "ok" else 2


def _close_actor_guard(args: argparse.Namespace) -> tuple[str, str, bool]:
    """T238/P0-2：关闭是编排动作；worker 需 --by-owner --reason 才可自关。"""
    sender = sender_agent_name()
    sender_role = crew_identity.derive_role(sender)
    by_owner = bool(getattr(args, "by_owner", False))
    close_reason = str(getattr(args, "reason", "") or "").strip()
    worker_roles = {"builder", "runner", "reviewer", "scout", "planner"}
    if (sender != "dispatch" and sender_role in worker_roles
            and not (by_owner and close_reason)):
        raise DispatchError(
            f"close 已拦（worker-self-close）：{sender}"
            f"（{sender_role or '未知角色'}）不得自行关闭工位；回执只写"
            "「工位处置建议：关/留至 HH:MM」，由总舵/大副执行。确需自关请用 "
            "`--by-owner --reason <理由>`（留痕，P0-2/T238）。", 2)
    return sender, sender_role, by_owner


def cmd_close(args: argparse.Namespace, root: Path) -> int:
    # 2.2.31 工单 07B B2：close 与 start 同一 registry.lock 临界区（registry
    # 读改写 + herdr close 上界 timeout），防并发丢条目。
    # 2.2.32/T76/C2：关闭前对账在跑状态（真源=herdr agent list；缺失按注册表
    # 放行）——working/blocked 拒关（--force --reason 人工留痕放行）、
    # awaiting_approval 恒拒；agent-log close 行补 sender/reason/status；最后
    # prompt 后无 close/无回执给提示级警告（不阻断）。
    with registry_lock(root):
        registry = load_registry(root)
        info = registry.get(args.agent)
        if not isinstance(info, dict):
            raise DispatchError(f"{args.agent} 不是 dispatch 托管的 agent；不能用 close 直关")
        # T238/P0-2：worker 只写建议，确需自关须 --by-owner --reason 留痕。
        sender, sender_role, by_owner = _close_actor_guard(args)
        pane = info.get("pane")
        if not pane:
            raise DispatchError(f"注册表缺 pane：{args.agent}；先核对 herdr agent list")
        agent_status = ""
        try:
            agents = herdr_agents_locked()
        except Exception:  # noqa: BLE001 - agent list 不可用不阻断 close（注册表口径）
            agents = []
        entry = next((a for a in agents
                      if isinstance(a, dict)
                      and str(a.get("name") or "") == args.agent), None)
        if entry is not None:
            agent_status = str(entry.get("agent_status") or "").strip()
        if agent_status == "awaiting_approval":
            message = (
                f"拒绝关闭：{args.agent} 正在等待权限审批（awaiting_approval）。"
                "注入可能被审批对话框消费为「批准」；请先人工处置对话框再关闭。")
            print(f"[拒绝] {message}", file=sys.stderr)
            append_log(root, {
                "ts": utc_now(), "action": "close", "agent": args.agent,
                "role": info.get("role"), "runtime": info.get("runtime"),
                "pane": pane, "delivery": "none", "status": agent_status,
                "sender": sender_agent_name(), "result": "refused",
                "reason": "awaiting_approval"})
            return 2
        if agent_status in ("working", "blocked") and not (
                args.force and (args.reason or "").strip()):
            message = (
                f"拒绝关闭：{args.agent} 当前 {agent_status}（在跑任务/阻塞中）。"
                "确认要关请用：dispatch.py close --agent <名> --force"
                " --reason '<原因>'（留痕）；或等其转 idle/done 再关。")
            print(f"[拒绝] {message}", file=sys.stderr)
            append_log(root, {
                "ts": utc_now(), "action": "close", "agent": args.agent,
                "role": info.get("role"), "runtime": info.get("runtime"),
                "pane": pane, "delivery": "none", "status": agent_status,
                "sender": sender_agent_name(), "result": "refused",
                "reason": agent_status})
            return 2
        warnings = _close_orphan_warnings(root, args.agent)
        run_herdr(["herdr", "pane", "close", str(pane)], timeout=HERDR_LOCKED_TIMEOUT)
        registry.pop(args.agent, None)
        save_registry(root, registry)
        # T122：工位关闭即按 owner 释放占用，避免陈旧键让后续切片 O2 卡死。
        released = release_occupancy_owners(root, [args.agent])
        append_log(root, {
            "ts": utc_now(),
            "action": "close",
            "agent": args.agent,
            "role": info.get("role"),
            "runtime": info.get("runtime"),
            "pane": pane,
            "status": agent_status or "unknown",
            "sender": sender_agent_name(),
            "senderRole": sender_role,
            "reason": (args.reason or "").strip() or None,
            "byOwner": by_owner,
            "result": "ok",
            "released": released,
        })
    print(f"已关闭：{args.agent}（pane {pane}）")
    for owner, keys in released.items():
        print(f"已释放占用：{owner} 的 {len(keys)} 个文件")
    for warning in warnings:
        print(f"[警告] {warning}", file=sys.stderr)
    return 0


def _close_orphan_warnings(root: Path, agent: str) -> list[str]:
    """S4 提示级警告：目标 agent 最后一条 prompt 后无 close/无回执（提示不阻断，
    真源=agent-log 与 <crew>/inbox 只读扫描）。"""
    warnings: list[str] = []
    try:
        log_path = crew_dir(root) / "agent-log.jsonl"
        lines = log_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return warnings
    rows: list[dict] = []
    for line in lines[-200:]:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("agent") == agent:
            rows.append(row)
    last_prompt = next((r for r in reversed(rows) if r.get("action") == "prompt"
                        and r.get("result") != "refused"), None)
    if last_prompt is None:
        return warnings
    has_receipt = bool(_receipts_since(root, str(last_prompt.get("ts") or "")))
    has_close = any(r.get("action") == "close" and r.get("result") == "ok"
                    for r in rows[rows.index(last_prompt):])
    if not has_receipt and not has_close:
        warnings.append(
            f"{agent} 最后一次 prompt（{last_prompt.get('ts')}）后无回执无 close，"
            "本次关闭可能吞掉在途任务；建议先核收其回执。")
    return warnings


def _receipts_since(root: Path, ts: str) -> list[str]:
    """ts（ISO 字符串）之后落盘的回执 id（ISO 字符串可字典序比较；坏数据跳过）。"""
    ids: list[str] = []
    try:
        paths = sorted((crew_dir(root) / "inbox").glob("*.json"))
    except OSError:
        return ids
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        receipt_ts = str(data.get("ts") or "") if isinstance(data, dict) else ""
        if receipt_ts and (not ts or receipt_ts >= ts):
            ids.append(str(data.get("receipt_id") or path.stem))
    return ids


ONLINE_AGENT_STATUSES = ("working", "idle", "blocked", "pending")


def _render_status_lines(detail: list[dict], registry: dict,
                         show_all: bool) -> list[str]:
    """S2：默认只列在线（working/idle/blocked/pending），历史/done 折叠计数。"""
    online = [item["name"] for item in detail
              if item["status"] in ONLINE_AGENT_STATUSES]
    retired = [item["name"] for item in detail
               if item["status"] not in ONLINE_AGENT_STATUSES]
    names = online + retired if show_all else online
    lines = [f"Herdr agents：{', '.join(names) or '（无）'}"]
    if not show_all and retired:
        lines.append(f"历史/done {len(retired)} 个（--all 展开）")
    lines.append(f"dispatch 托管：{', '.join(sorted(registry)) or '（无）'}")
    return lines


def cmd_capacity(args: argparse.Namespace, root: Path) -> int:
    """本仓 crew 工位计数（2.2.31 工单 07B）。

    口径（与 crew-preflight/crew-guard 调用同一函数、数字可对账；pane-audit
    复用白名单常量做排除判定、无计数出口——工单 08 建议 7 对齐表述）：
    herdr agent 满足——cwd 在本仓或 linked worktree（跨项目不误计；cwd 缺失
    沿用包含）、name 非空（个人 TUI 自然排除）、非总舵（helm 名/Captain 前缀）、
    非白名单工位（Captain·/流程优化· 按名前缀；tab label 不作为判定——可伪造）。
    headless crew-claude.py run 不占 pane 不计入。
    """
    config = load_config(root)
    helm_name = str((config.get("helm") or {}).get("agentName") or "").strip()
    agents = herdr_agents()
    cap = crew_capacity.count_crew_agents(agents, root, helm_name)
    cfg = crew_capacity.load_capacity_config(root)
    level = ("ok" if cap["total"] <= cfg["warn"]
             else "warn" if cap["total"] < cfg["hard"] else "hard")
    if args.json:
        print_json({"capacity": cap, "config": cfg, "level": level})
    else:
        print(f"crew 工位 {cap['total']}（warn={cfg['warn']} hard={cfg['hard']} "
              f"level={level}）")
        print(f"工位清单：{', '.join(cap['names']) or '（无）'}")
        if cap["excludedHelm"]:
            print(f"排除总舵：{', '.join(cap['excludedHelm'])}")
        if cap["excludedWhitelist"]:
            print(f"排除白名单：{', '.join(cap['excludedWhitelist'])}")
        if cap["excludedExternal"]:
            print(f"排除外部项目 agent：{cap['excludedExternal']} 个")
    return 0


def cmd_worktree(args: argparse.Namespace, root: Path) -> int:
    """worktree create：校验 → herdr worktree create → 成功才写登记 sidecar。"""
    if args.worktree_command != "create":
        raise DispatchError(f"未知 worktree 子命令：{args.worktree_command}")
    ww = _worktree_watch()
    identity = _worktree_identity(args, root)
    target, base, base_source = _worktree_validate(args, root, ww)
    base_commit = _worktree_base_commit(root, base)
    path, workspace_id, pane_id = _worktree_create(args, root, target, base)
    entry, sidecar, warnings = _worktree_register(
        root, args, path, workspace_id, pane_id, base, base_source,
        base_commit, identity)
    _worktree_report(args, path, base, base_source, base_commit, identity,
                     workspace_id, pane_id, entry, sidecar, warnings)
    return 0


def _worktree_validate(args: argparse.Namespace, root: Path, ww):
    if worktree_is_linked(root, ww):
        raise DispatchError(
            "拒绝建树：当前根是 linked worktree；只在主仓根创建 worktree（WT1）")
    mounted = mounted_worktree_branches(root, ww)
    if args.branch in mounted:
        raise DispatchError(
            f"拒绝建树：分支 {args.branch} 已挂载于 {mounted[args.branch] or '其它 worktree'}")
    target = (Path(args.path).expanduser().resolve() if args.path
              else default_worktree_path(root, args.branch))
    if target.exists():
        raise DispatchError(f"拒绝建树：目标路径已存在：{target}")
    config = _worktree_config(root)
    base, base_source = resolve_worktree_base(root, args.base, config)
    expected_base = str(
        getattr(args, "expect_base", None) or config.get("expectedBase") or "").strip()
    if expected_base:
        base_commit = _worktree_base_commit(root, base)
        expected_commit = _worktree_base_commit(root, expected_base)
        if base_commit != expected_commit:
            raise DispatchError(
                f"拒绝建树：base {base}（{base_commit[:12]}）与预期主分支 "
                f"{expected_base}（{expected_commit[:12]}）不一致"
                f"（来源 {base_source}；显式 --base 也须与预期主分支同 commit）")
    return target, base, base_source


def _worktree_create(args: argparse.Namespace, root: Path, target: Path,
                     base: str):
    argv = ["herdr", "worktree", "create", "--cwd", str(root),
            "--branch", args.branch, "--base", base]
    if args.path:
        argv.extend(["--path", str(target)])
    if args.label:
        argv.extend(["--label", args.label])
    output = run_herdr(argv)
    try:
        payload = json.loads(output)
    except ValueError as exc:
        raise DispatchError(
            f"herdr worktree create 输出非 JSON：{output.strip()!r}", 3) from exc
    result = payload.get("result") if isinstance(payload, dict) else None
    if not isinstance(result, dict) or result.get("type") != "worktree_created":
        raise DispatchError(
            f"herdr worktree create 未返回 worktree_created：{output.strip()!r}", 3)
    worktree = result.get("worktree")
    worktree = worktree if isinstance(worktree, dict) else {}
    workspace = result.get("workspace")
    workspace = workspace if isinstance(workspace, dict) else {}
    pane = result.get("root_pane")
    pane = pane if isinstance(pane, dict) else {}
    path = str(worktree.get("path") or "")
    if not path:
        raise DispatchError(
            f"herdr worktree create 未返回 worktree.path：{output.strip()!r}", 3)
    workspace_id = str(workspace.get("workspace_id") or "")
    pane_id = str(pane.get("pane_id") or "")
    return path, workspace_id, pane_id


def _worktree_register(root: Path, args: argparse.Namespace, path: str,
                       workspace_id: str, pane_id: str, base: str,
                       base_source: str, base_commit: str, identity: dict):
    entry = {
        "path": path,
        "branch": args.branch,
        "stream": args.stream,
        "base": base,
        "base_commit": base_commit,
        "remote": identity["remote"],
        "toplevel": identity["toplevel"],
        "owner": (args.owner or sender_agent_name()),
        "workspace": workspace_id,
        "pane": pane_id,
        "created_at": utc_now(),
    }
    sidecar, warnings = register_worktree(root, entry)
    try:
        append_log(root, {
            "ts": utc_now(), "action": "worktree", "op": "create",
            "stream": args.stream, "branch": args.branch, "base": base,
            "baseSource": base_source, "baseCommit": base_commit,
            "remote": identity["remote"], "toplevel": identity["toplevel"],
            "path": path, "workspace": workspace_id, "pane": pane_id,
            "owner": entry["owner"], "result": "ok" if sidecar else "partial",
        })
    except OSError as exc:
        warnings.append(f"agent-log 写入失败：{exc}")
    return entry, sidecar, warnings


def _worktree_report(args: argparse.Namespace, path: str, base: str,
                     base_source: str, base_commit: str, identity: dict,
                     workspace_id: str, pane_id: str, entry: dict, sidecar,
                     warnings: list[str]) -> None:
    for warning in warnings:
        print(f"dispatch: warning: {warning}", file=sys.stderr)
    report = {
        "ok": True, "path": path, "branch": args.branch, "base": base,
        "baseSource": base_source, "baseCommit": base_commit,
        "remote": identity["remote"], "toplevel": identity["toplevel"],
        "stream": args.stream, "owner": entry["owner"],
        "workspace": workspace_id, "pane": pane_id,
        "sidecar": sidecar, "warnings": warnings,
    }
    if args.json:
        print_json(report)
    else:
        print(f"worktree 已创建：{path}（分支 {args.branch}，base {base}"
              f"（{base_source}）@{base_commit[:12]}，workspace {workspace_id or '-'}，"
              f"pane {pane_id or '-'}）")


def cmd_status(args: argparse.Namespace, root: Path) -> int:
    try:
        state_dir = crew_dir(root)
    except CrewPathsError as exc:
        raise DispatchError(str(exc), 3) from exc
    detail = herdr_agents_detail()
    registry = load_registry(root)
    queues = prompt_queue_rows(root)
    payload = {
        "crewDir": str(state_dir),
        "agents": [item["name"] for item in detail],
        "managed": registry,
        "agentsDetail": detail,
        "promptQueues": queues,
    }
    if args.json:
        print_json(payload)
    else:
        print(f"crewDir：{state_dir}")
        for line in _render_status_lines(detail, registry, getattr(args, "all", False)):
            print(line)
        for line in _render_prompt_queue_lines(queues):
            print(line)
    return 0


def _render_prompt_queue_lines(rows: list[dict]) -> list[str]:
    """P0/FB-032：status/list 共用的排队首单可读行。"""
    lines = []
    for row in rows:
        age = ("—" if row.get("ageSeconds") is None
               else f"{row['ageSeconds']}s")
        inflight = "  inflight=1" if row.get("inflight") else ""
        lines.append(
            f"排队 {row['agent']}  source={row.get('source') or '?'}  "
            f"task={row.get('task') or '—'}  count={row.get('count')}  "
            f"age={age}  deadline={row.get('deadline') or '—'}  "
            f"reason={row.get('reason')}{inflight}")
    return lines


def discover_roles(root: Path) -> list[dict]:
    entries: list[dict] = []
    patterns = [
        ("qoder", False, ".qoder/agents/*.md"),
        ("qoder", True, ".qoder/agents/custom/*.md"),
        ("opencode", False, ".opencode/agent/*.md"),
        ("opencode", True, ".opencode/agent/custom-*.md"),
        ("claude", False, ".claude/agents/*.md"),
        ("claude", True, ".claude/agents/custom-*.md"),
    ]
    for runtime, custom, pattern in patterns:
        for path in sorted(root.glob(pattern)):
            if runtime in ("opencode", "claude") and custom is False \
                    and path.name.startswith("custom-"):
                continue
            text = path.read_text(encoding="utf-8")
            _, body = split_frontmatter(text)
            matches = DESCRIPTOR_RE.findall(body)
            entry = {
                "path": path.relative_to(root).as_posix(),
                "runtime": runtime,
                "core": not custom,
                "id": None,
                "extends": None,
                "enabled": True,
                "errors": [],
            }
            if len(matches) != 1:
                entry["errors"].append(f"描述符数量={len(matches)}（必须恰好一个）")
                entries.append(entry)
                continue
            try:
                descriptor = json.loads(matches[0])
            except ValueError as exc:
                entry["errors"].append(f"描述符 JSON 非法：{exc}")
                entries.append(entry)
                continue
            if isinstance(descriptor, dict):
                entry["id"] = descriptor.get("id")
                entry["extends"] = descriptor.get("extends")
            entries.append(entry)
    return entries


def herdr_pane_ids() -> set[str]:
    """当前 herdr pane id 集合（pane list 权威）；不可用/非 JSON 抛 DispatchError rc=3。"""
    output = run_herdr(["herdr", "pane", "list"])
    try:
        data = json.loads(output)
    except ValueError as exc:
        raise DispatchError(f"herdr pane list 输出非 JSON：{exc}", 3) from exc
    result = data.get("result") if isinstance(data, dict) else None
    panes = result.get("panes") if isinstance(result, dict) else None
    if not isinstance(panes, list):
        return set()
    return {str(pane.get("pane_id")) for pane in panes
            if isinstance(pane, dict) and pane.get("pane_id")}


def stale_registry_records(root: Path) -> list[dict]:
    """只读标死记录：agent 不在 herdr agent list 且记录 pane 不在 pane list。

    不删除任何记录；供人工确认后重新 start 或手工清理。
    """
    registry = load_registry(root)
    try:
        agents = herdr_agents()
        pane_ids = herdr_pane_ids()
    except DispatchError:
        raise
    names = {str(agent.get("name") or "") for agent in agents if isinstance(agent, dict)}
    stale: list[dict] = []
    for name, info in sorted(registry.items()):
        if not isinstance(info, dict):
            continue
        pane = str(info.get("pane") or "")
        if name in names:
            continue
        if pane and pane in pane_ids:
            continue
        stale.append({
            "agent": name,
            "role": info.get("role"),
            "runtime": info.get("runtime"),
            "runtimeSource": info.get("runtimeSource"),
            "pane": pane or "—",
            "startedAt": info.get("startedAt") or "—",
            "reason": "agent 不在 herdr agent list 且 pane 不存在",
        })
    return stale


def cmd_list(args: argparse.Namespace, root: Path) -> int:
    if getattr(args, "queues", False):
        rows = prompt_queue_rows(root)
        if args.json:
            print_json({"count": len(rows), "promptQueues": rows})
            return 0
        if not rows:
            print("prompt-queue 无排队消息。")
            return 0
        for line in _render_prompt_queue_lines(rows):
            print(line)
        return 0
    if args.stale:
        try:
            stale = stale_registry_records(root)
        except DispatchError as exc:
            raise DispatchError(f"无法判定 registry 死记录：{exc}", exc.code) from exc
        if args.json:
            print_json({"count": len(stale), "stale": stale})
            return 0
        if not stale:
            print("registry 无死记录（agent 与 pane 均不可达的组合）。")
            return 0
        print(f"registry 死记录 {len(stale)} 条（只读标记，不删除）：")
        for row in stale:
            print(f"- {row['agent']}  role={row['role'] or '?'}  "
                  f"runtime={row['runtime'] or '?'}  pane={row['pane']}  "
                  f"startedAt={row['startedAt']}")
        print("处置：人工确认后重新 dispatch start 或手工删除对应记录；本命令不改 registry。")
        return 0
    entries = discover_roles(root)
    if args.json:
        print_json({"roles": entries})
    else:
        for entry in entries:
            problems = f"  [{'; '.join(entry['errors'])}]" if entry["errors"] else ""
            print(f"{entry['runtime']:8} {str(entry['id'] or '?'):24} "
                  f"{entry['path']}{problems}")
    return 0


# —— T65：herdr socket API（tab.list / tab.move，CLI 无 tab 重排命令）——
HERDR_SOCKET_DEFAULT = Path.home() / ".config" / "herdr" / "herdr.sock"


def socket_call(method: str, params: dict, timeout: float = 5.0) -> dict:
    """herdr unix socket NDJSON 单次调用（报告 .scratch/herdr-tab-probe/报告.md §3.2）。

    请求 `{"id","method","params"}` + 换行；响应同帧；error 字段抛 DispatchError
    （rc=3）。端点：env HERDR_SOCKET_PATH > ~/.config/herdr/herdr.sock。
    """
    sock_path = os.environ.get("HERDR_SOCKET_PATH") or str(HERDR_SOCKET_DEFAULT)
    sock = socket_module.socket(socket_module.AF_UNIX, socket_module.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(sock_path)
        request = {"id": f"dispatch:{method}", "method": method, "params": params}
        sock.sendall((json.dumps(request) + "\n").encode("utf-8"))
        buf = b""
        while b"\n" not in buf:
            chunk = sock.recv(65536)
            if not chunk:
                break
            buf += chunk
    except (OSError, socket_module.timeout) as exc:
        raise DispatchError(f"herdr socket 调用失败（{method}）：{exc}", 3) from exc
    finally:
        sock.close()
    if not buf:
        raise DispatchError(f"herdr socket 无响应：{method}", 3)
    try:
        resp = json.loads(buf.split(b"\n", 1)[0])
    except ValueError as exc:
        raise DispatchError(f"herdr socket 响应非 JSON：{method}: {exc}", 3) from exc
    if isinstance(resp, dict) and resp.get("error"):
        err = resp["error"]
        raise DispatchError(
            f"herdr socket {method} 失败：{err.get('code')}: {err.get('message')}", 3)
    return resp


def tab_list(workspace: str) -> list[dict]:
    resp = socket_call("tab.list", {"workspace_id": workspace})
    result = resp.get("result") if isinstance(resp, dict) else None
    tabs = result.get("tabs") if isinstance(result, dict) else None
    return tabs if isinstance(tabs, list) else []


def create_tab_near(args: argparse.Namespace, root: Path) -> int:
    """`tab create --near <agent>`：新 tab 建在目标 agent 所在 tab 之后一位（T65）。

    步骤：agent list 定位锚 tab 与 workspace → tab.list 取锚下标 → tab.create
    （追加末尾）→ 重取 tab.list（防 create 并发漂移）→ tab.move 到锚后一位
    （insert_index 为「移动前前插索引」：新 tab 在末尾、source 恒在 insert
    右侧，最终位置=insert_index）。锚已在末尾时新 tab 天然就位、不调 move。
    """
    anchor_tab, workspace, anchor_idx = _tab_near_anchor(args)
    pane_id, new_tab = _tab_near_create(args, workspace)
    insert_index, final_idx = _tab_near_move(
        anchor_tab, workspace, anchor_idx, new_tab)
    _tab_near_report(root, args, new_tab, pane_id, anchor_tab,
                     insert_index, final_idx)
    return 0


def _tab_near_anchor(args: argparse.Namespace):
    agents = herdr_agents()
    entry = next((a for a in agents if a.get("name") == args.near), None)
    if entry is None:
        raise DispatchError(f"目标 agent 不在本机 herdr agent list：{args.near}", 1)
    anchor_tab = str(entry.get("tab_id") or "").strip()
    workspace = str(entry.get("workspace_id") or "").strip()
    if not anchor_tab or not workspace:
        raise DispatchError(
            f"目标 {args.near} 缺 tab_id/workspace_id（herdr agent list 字段缺失，"
            "无法定位锚 tab）", 3)
    if args.workspace and args.workspace != workspace:
        raise DispatchError(
            f"--workspace {args.workspace} 与目标 {args.near} 所在 workspace "
            f"{workspace} 不一致；--near 以目标所在 workspace 为准", 1)
    tabs = tab_list(workspace)
    try:
        anchor_idx = next(i for i, t in enumerate(tabs)
                          if t.get("tab_id") == anchor_tab)
    except StopIteration:
        raise DispatchError(
            f"锚 tab {anchor_tab} 不在 workspace {workspace} 的 tab list", 3) from None
    return anchor_tab, workspace, anchor_idx


def _tab_near_create(args: argparse.Namespace, workspace: str):
    argv = ["herdr", "tab", "create", "--workspace", workspace]
    if args.cwd:
        argv.extend(["--cwd", args.cwd])
    if args.label:
        argv.extend(["--label", args.label])
    if args.no_focus:
        argv.append("--no-focus")
    output = run_herdr(argv)
    data = json.loads(output)
    pane_id = extract_pane_id(data)
    new_tab = extract_tab_id(data) or lookup_tab_id(pane_id)
    if not new_tab:
        raise DispatchError(
            "herdr tab create 未返回 tab_id，无法定位新 tab 执行 move", 3)
    return pane_id, new_tab


def _tab_near_move(anchor_tab: str, workspace: str, anchor_idx: int,
                   new_tab: str):
    tabs_after = tab_list(workspace)
    # S-3（4b⑥ 同批）：锚下标按 create 后快照重取——create 与 move 之间第三
    # 方建/关 tab 会让 create 前快照的锚位漂移一位；锚消失时保持旧值（不放大
    # 失败面）。
    anchor_idx = next(
        (i for i, t in enumerate(tabs_after) if t.get("tab_id") == anchor_tab),
        anchor_idx)
    try:
        new_idx = next(i for i, t in enumerate(tabs_after)
                       if t.get("tab_id") == new_tab)
    except StopIteration:
        raise DispatchError(
            f"新 tab {new_tab} 不在 workspace {workspace} 的 tab list", 3) from None
    target_final = anchor_idx + 1
    insert_index: int | None = None
    if new_idx != target_final:
        # 新 tab 从末尾左移：source(new_idx) ≥ target_final 恒成立，
        # 最终位置 = insert_index（报告 §2.5 语义）。
        insert_index = target_final
        try:
            resp = socket_call("tab.move",
                               {"tab_id": new_tab, "insert_index": insert_index})
        except DispatchError as exc:
            # 4b⑥：move 失败消息附 new_tab id——新 tab 残留在末尾，便于清理。
            raise DispatchError(
                f"tab.move 失败：新 tab {new_tab} 未移动（残留在 workspace "
                f"{workspace} 末尾，可 `dispatch.py tab close --tab {new_tab}` "
                f"清理）：{exc}", 3) from exc
        result = resp.get("result") if isinstance(resp, dict) else None
        tabs_final = result.get("tabs") if isinstance(result, dict) else []
    else:
        tabs_final = tabs_after
    final_idx = next((i for i, t in enumerate(tabs_final)
                      if t.get("tab_id") == new_tab), new_idx)
    return insert_index, final_idx


def _tab_near_report(root: Path, args: argparse.Namespace, new_tab: str,
                     pane_id: str | None, anchor_tab: str,
                     insert_index: int | None, final_idx: int) -> None:
    append_log(root, {
        "ts": utc_now(), "action": "tab", "op": "create",
        "tab": new_tab, "pane": pane_id, "label": args.label,
        "near": args.near, "anchorTab": anchor_tab,
        "insertIndex": insert_index, "finalIndex": final_idx,
        "result": "ok",
    })
    print_json({
        "tab": new_tab, "pane": pane_id, "near": args.near,
        "anchorTab": anchor_tab, "insertIndex": insert_index,
        "finalIndex": final_idx,
    })


def _owners_for_closed_target(root: Path, *, pane: str | None = None,
                              tab: str | None = None) -> list[str]:
    """关闭 pane/tab 前解析其中工位名（T122 占用回收的 owner）。"""
    try:
        registry = load_registry(root)
    except DispatchError:
        registry = {}
    try:
        agents = herdr_agents_locked()
    except Exception:  # noqa: BLE001 - agent list 不可用不阻断 close
        agents = []
    pane_ids: set[str] = set()
    if pane:
        pane_ids.add(str(pane))
    if tab:
        pane_ids |= _pane_ids_for_tab(str(tab))
        pane_ids |= {str(item.get("pane_id")) for item in agents
                     if str(item.get("tab_id") or "") == str(tab)
                     and item.get("pane_id")}
    names = set()
    for name, info in registry.items():
        if isinstance(info, dict) and str(info.get("pane") or "") in pane_ids:
            names.add(str(name))
    for item in agents:
        if (isinstance(item, dict) and item.get("name")
                and str(item.get("pane_id") or "") in pane_ids):
            names.add(str(item["name"]))
    return sorted(names)


def _pane_ids_for_tab(tab_id: str) -> set[str]:
    try:
        output = run_herdr(["herdr", "pane", "list"], timeout=HERDR_LOCKED_TIMEOUT)
        panes = herdr_cli.parse_list(output, "panes")
    except Exception:  # noqa: BLE001 - 不可判定时退回 agent list 的 tab_id
        return set()
    return {str(item.get("pane_id")) for item in panes
            if str(item.get("tab_id") or "") == tab_id and item.get("pane_id")}


def cmd_tab(args: argparse.Namespace, root: Path) -> int:
    if args.tab_command == "create":
        # S9：--cwd 缺省补 <root>（herdr tab create 不传 cwd 时 pane 初始
        # cwd 落 home——2026-11-14 Captain 报障实证）；显式值优先。
        cwd = args.cwd or str(root)
        if getattr(args, "near", None):
            args.cwd = cwd
            return create_tab_near(args, root)
        argv = ["herdr", "tab", "create", "--cwd", cwd]
        if args.workspace:
            argv.extend(["--workspace", args.workspace])
        if args.label:
            argv.extend(["--label", args.label])
        if args.no_focus:
            argv.append("--no-focus")
        output = run_herdr(argv)
        data = json.loads(output)
        pane_id = extract_pane_id(data)
        tab_id = extract_tab_id(data) or lookup_tab_id(pane_id)
        result = "ok"
        if not tab_id:
            result = "partial"
            print(
                "dispatch: 警告：herdr tab create 未返回 tab_id，agent-log 记 partial"
                "（guard 将 fail-closed）",
                file=sys.stderr,
            )
        append_log(root, {
            "ts": utc_now(), "action": "tab", "op": "create",
            "tab": tab_id, "pane": pane_id, "label": args.label,
            "cwd": cwd, "result": result,
        })
        print_json({"tab": tab_id, "pane": pane_id, "cwd": cwd})
        return 0
    # 工单 08 建议 5：close 与 start 同一 registry.lock 临界区（herdr 调用
    # 上界 + agent-log 原子），与 cmd_close 同口径。
    caller, caller_source = resolve_caller(getattr(args, "caller", None))
    with registry_lock(root):
        owners = _owners_for_closed_target(root, tab=args.tab)
        run_herdr(["herdr", "tab", "close", args.tab],
                  timeout=HERDR_LOCKED_TIMEOUT)
        released = release_occupancy_owners(root, owners)
        append_log(root, {"ts": utc_now(), "action": "tab", "op": "close",
                          "tab": args.tab, "caller": caller,
                          "callerSource": caller_source, "result": "ok",
                          "released": released})
    print(f"已关闭 tab：{args.tab}")
    for owner, keys in released.items():
        print(f"已释放占用：{owner} 的 {len(keys)} 个文件")
    return 0


def cmd_pane(args: argparse.Namespace, root: Path) -> int:
    if args.pane_command == "split":
        # T118：源 pane 在总舵 tab 仅告警不阻断（临时操作；worker 应走独立 tab）。
        _warn_pane_split_helm_tab(root, args.pane)
        # S9：--cwd 缺省补 <root>（与 cmd_tab 同根因：不传时新 pane 落 home）。
        cwd = args.cwd or str(root)
        argv = ["herdr", "pane", "split", args.pane]
        if args.direction:
            argv.extend(["--direction", args.direction])
        argv.extend(["--cwd", cwd])
        if args.no_focus:
            argv.append("--no-focus")
        for item in args.env or []:
            argv.extend(["--env", item])
        output = run_herdr(argv)
        new_pane = parse_pane_id(output, "herdr pane split")
        panes = load_panes(root)
        panes[new_pane] = {"env": list(args.env or []),
                           "cwd": cwd, "createdAt": utc_now()}
        save_panes(root, panes)
        append_log(root, {
            "ts": utc_now(), "action": "pane", "op": "split",
            "pane": new_pane, "source": args.pane, "cwd": cwd, "result": "ok",
        })
        print_json({"pane": new_pane, "cwd": cwd})
        return 0
    # 工单 08 建议 5：panes.json 读改写纳入 registry.lock 临界区（防并发
    # close/split 丢条目；herdr 调用上界，与 cmd_close 同口径）。
    caller, caller_source = resolve_caller(getattr(args, "caller", None))
    with registry_lock(root):
        owners = _owners_for_closed_target(root, pane=args.pane)
        run_herdr(["herdr", "pane", "close", args.pane],
                  timeout=HERDR_LOCKED_TIMEOUT)
        panes = load_panes(root)
        panes.pop(args.pane, None)
        save_panes(root, panes)
        released = release_occupancy_owners(root, owners)
        append_log(root, {
            "ts": utc_now(), "action": "pane", "op": "close",
            "pane": args.pane, "caller": caller, "callerSource": caller_source,
            "result": "ok", "released": released,
        })
    print(f"已关闭 pane：{args.pane}")
    for owner, keys in released.items():
        print(f"已释放占用：{owner} 的 {len(keys)} 个文件")
    return 0


# ---------------------------------------------------------------------------
# T202：复用已完成工位查询（只提示，不自动发送）
# ---------------------------------------------------------------------------

REUSE_MAX_BYTES = 2 * 1024


def _reuse_latest_receipt(receipts: list[dict], agent: str,
                          task: str) -> dict | None:
    latest = None
    for receipt in receipts:
        if str(receipt.get("from") or "") != agent:
            continue
        if str(receipt.get("status") or "") != "done":
            continue
        if not crew_taskstate.task_matches(receipt.get("task"), task):
            continue
        if latest is None or str(receipt.get("ts") or "") > str(latest.get("ts") or ""):
            latest = receipt
    return latest


def _reuse_latest_any_receipt(receipts: list[dict], agent: str) -> dict | None:
    """T239：同角色复用不受 task 限制时，取最近一条完成回执。"""
    latest = None
    for receipt in receipts:
        if str(receipt.get("from") or "") != agent:
            continue
        if str(receipt.get("status") or "") != "done":
            continue
        if latest is None or str(receipt.get("ts") or "") > str(latest.get("ts") or ""):
            latest = receipt
    return latest


def _reuse_flow_of(task: object) -> str:
    text = str(task or "").strip()
    match = re.match(r"^flow:([^/]+)/", text)
    if match:
        return match.group(1).strip().lower()
    return crew_taskstate.normalize_task(text)


def _reuse_flow_matches(task: object, flow: str) -> bool:
    if not flow:
        return True
    return (_reuse_flow_of(task) == flow
            or crew_taskstate.task_matches(task, flow))


def _reuse_ctx(crew: Path, pane: str) -> float | None:
    try:
        state = json.loads((crew / "guard.state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    section = state.get("ctxRead") if isinstance(state, dict) else None
    record = section.get(pane) if isinstance(section, dict) else None
    if not isinstance(record, dict):
        return None
    try:
        return float(record.get("lastKnownCtx")) / 1000.0
    except (TypeError, ValueError):
        return None


def _reuse_occupancy(crew: Path) -> set[str]:
    try:
        raw = json.loads((crew / "occupancy.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    files = raw.get("files") if isinstance(raw, dict) and isinstance(raw.get("files"), dict) else raw
    if not isinstance(files, dict):
        return set()
    return {str(owner) for owner in files.values() if isinstance(owner, str)}


def _reuse_busy(crew: Path) -> set[str]:
    try:
        rows = crew_taskstate.in_flight(crew)
    except Exception as exc:  # noqa: BLE001 - 查询失败按无在途，但必须留痕
        # T203：异常不静默；状态/占用仍兜底，提示用户结果可能不完整。
        print(f"dispatch: 警告：reuse 在途查询失败（按无在途继续）："
              f"{type(exc).__name__}: {exc}", file=sys.stderr)
        rows = []
    return {str(row.get("agent") or "") for row in rows if row.get("agent")}


def _reuse_kind_filter(info: dict, tasks: dict,
                       wanted_kind: str) -> tuple[str, str | None]:
    """T237：解析候选 task_kind；不匹配时返回排除原因。"""
    candidate_kind = crew_taskclass.normalize_kind(info.get("taskKind"))
    if not candidate_kind:
        info_task = str(info.get("task") or "").strip()
        if info_task:
            candidate_kind = crew_taskclass.normalize_kind(
                (tasks.get(info_task) or {}).get("task_kind"))
    if wanted_kind and candidate_kind != wanted_kind:
        reason = (f"task_kind={candidate_kind}，与 {wanted_kind} 不符"
                  if candidate_kind else "task_kind 未知（先补录或新建时声明）")
        return candidate_kind, reason
    return candidate_kind, None


def _reuse_agent_candidate(agent: dict, *, root: Path, crew: Path,
                           receipts: list[dict], registry: dict, tasks: dict,
                           busy: set[str], wanted: str, wanted_task: str,
                           wanted_kind: str, wanted_flow: str,
                           warn: float) -> tuple[dict | None, dict | None]:
    """T239：评估单个工位；返回 (candidate, excluded)，二者至多一个非空。"""
    name = str(agent.get("name") or "").strip()
    if not name:
        return None, None
    status = str(agent.get("agent_status")
                 or agent.get("status") or "").strip().lower()
    if status not in ("idle", "done"):
        return None, None
    info = registry.get(name) if isinstance(registry, dict) else None
    info = info if isinstance(info, dict) else {}
    agent_role = (str(info.get("role") or "").strip().lower()
                  or crew_identity.derive_role(name))
    if wanted and agent_role != wanted:
        return None, None
    # T237：--task-kind 只列同 kind；缺声明排除并给补录提示。
    candidate_kind, kind_reason = _reuse_kind_filter(info, tasks, wanted_kind)
    if kind_reason:
        return None, {"agent": name, "reason": kind_reason}
    # T236：候选只列同仓（common dir 相等）；缺 cwd/非 git 排除并给原因，
    # 不再沿用「缺 cwd 视为包含」的容量口径（复用必须证明同仓）。
    cwd = str(agent.get("cwd") or agent.get("foreground_cwd") or "").strip()
    repo_match = crew_gitops.same_repo(cwd, root) if cwd else None
    if repo_match is not True:
        if not cwd:
            reason = "缺 cwd（无法确认同仓）"
        elif repo_match is None:
            reason = f"cwd 非 git 或不可判定（{cwd}）"
        else:
            reason = f"跨仓（{cwd}）"
        return None, {"agent": name, "reason": reason}
    if name in busy:
        return None, {"agent": name, "reason": "在途或有占用"}
    # T239：同 task 优先；给了 --role 时再列同角色 idle（不同 task），
    # 只提示、不自动发送。
    receipt = (_reuse_latest_receipt(receipts, name, wanted_task)
               if wanted_task else None)
    cross_task = False
    if receipt is None:
        if not wanted:
            return None, None
        receipt = _reuse_latest_any_receipt(receipts, name)
        if receipt is None:
            return None, None
        cross_task = not wanted_task or not crew_taskstate.task_matches(
            receipt.get("task"), wanted_task)
    candidate_task = str(receipt.get("task") or "").strip()
    if wanted_flow and not _reuse_flow_matches(candidate_task, wanted_flow):
        return None, {
            "agent": name,
            "reason": f"flow 不符（{_reuse_flow_of(candidate_task) or '-'}）"}
    pane = str(agent.get("pane_id") or info.get("pane") or "")
    ratio = _reuse_ctx(crew, pane) if pane else None
    if ratio is not None and ratio >= warn:
        return None, {"agent": name,
                      "reason": f"ctx {ratio:.0%} ≥ {warn:.0%}"}
    task_arg = f" --task {wanted_task}" if wanted_task else ""
    return {
        "agent": name,
        "pane": pane,
        "role": agent_role,
        "task_kind": candidate_kind or "-",
        "repo": crew_gitops.repo_identity(cwd)["root"],
        "workspace": str(agent.get("workspace_id") or ""),
        "last_receipt": str(receipt.get("ts") or ""),
        "receipt_task": candidate_task,
        "flow": _reuse_flow_of(candidate_task),
        "cross_task": cross_task,
        "ctx": "未知" if ratio is None else f"{ratio:.0%}",
        # T203/T223：ctx 未知不排除，prompt 门默认放行并审计
        # ctx_unknown_allowed=1，无需再带 --allow-unknown-ctx。
        "ctx_unknown": ratio is None,
        "suggestion": (f"python3 scripts/dispatch.py prompt --agent {name} "
                       f"--message-file <工单文件>{task_arg} --force"),
    }, None


def _reuse_candidates(root: Path, task: str | None, role: str | None,
                      task_kind: str | None = None,
                      flow: str | None = None) -> dict:
    cfg = load_config(root)
    warn = float((cfg.get("helm") or {}).get("ctxWarn", crew_config.CTX_WARN))
    crew = crew_dir(root)
    registry = load_registry(root)
    receipts = crew_taskstate.receipts(crew)
    tasks = crew_taskclass.read_tasks(root)
    busy = _reuse_busy(crew) | _reuse_occupancy(crew)
    wanted_task = str(task or "").strip()
    wanted = (role or "").strip().lower()
    wanted_kind = crew_taskclass.normalize_kind(task_kind)
    wanted_flow = str(flow or "").strip().lower()
    candidates: list[dict] = []
    excluded: list[dict] = []
    for agent in herdr_agents():
        candidate, excluded_row = _reuse_agent_candidate(
            agent, root=root, crew=crew, receipts=receipts,
            registry=registry, tasks=tasks, busy=busy, wanted=wanted,
            wanted_task=wanted_task, wanted_kind=wanted_kind,
            wanted_flow=wanted_flow, warn=warn)
        if excluded_row:
            excluded.append(excluded_row)
        if candidate:
            candidates.append(candidate)
    candidates.sort(key=lambda item: item["last_receipt"], reverse=True)
    # 同 task 候选优先展示；组内仍按最近回执倒序（稳定排序）。
    candidates.sort(key=lambda item: item["cross_task"])
    return {"task": wanted_task, "normalized": crew_taskstate.normalize_task(
                wanted_task), "role": wanted or None,
            "task_kind": wanted_kind or None, "flow": wanted_flow or None,
            "candidates": candidates, "excluded": excluded}


def _reuse_text(data: dict) -> str:
    candidates = data["candidates"]
    task_label = data["task"] or "不限（同角色）"
    flow_label = f"，flow={data['flow']}" if data.get("flow") else ""
    lines = [f"可复用工位（task={task_label}，归一={data['normalized'] or '-'}，"
             f"role={data['role'] or '不限'}，task_kind={data.get('task_kind') or '不限'}"
             f"{flow_label}）：{len(candidates)}"]
    if not candidates:
        lines.append("- 无候选：先 `dispatch.py start` 新建，或确认目标 idle/done、"
                     "无在途/占用、ctx 未超阈；可只给 --role 重查同角色工位")
    for item in candidates[:6]:
        label = "（可复用，不同 task）" if item.get("cross_task") else ""
        lines.append(
            f"- agent={item['agent']}{label} role={item['role']} "
            f"task_kind={item.get('task_kind') or '-'} pane={item['pane']} "
            f"repo={item.get('repo') or '?'} ws={item.get('workspace') or '?'} "
            f"最近回执={item['last_receipt']} ctx={item['ctx']}")
        lines.append(f"  建议：{item['suggestion']}")
    if data["excluded"]:
        names = "；".join(f"{item['agent']}（{item['reason']}）"
                          for item in data["excluded"][:3])
        lines.append(f"- 已排除 {len(data['excluded'])}：{names}")
    if any(item.get("ctx_unknown") for item in candidates):
        lines.append("- 注意：存在 ctx 未知候选；prompt 门将放行并审计 "
                     "ctx_unknown_allowed=1（已知超阈仍拒）")
    lines.append("- 仅提示不自动发送；确认后人工执行建议命令")
    out: list[str] = []
    size = 0
    for line in lines:
        length = len(line.encode("utf-8")) + 1
        if size + length > REUSE_MAX_BYTES:
            out.append("- …（超出 2KB，用 --json 查看全量）")
            break
        out.append(line)
        size += length
    return "\n".join(out) + "\n"


def cmd_reuse(args: argparse.Namespace, root: Path) -> int:
    task = str(getattr(args, "task", "") or "").strip()
    role = str(getattr(args, "role", "") or "").strip()
    flow = str(getattr(args, "flow", "") or "").strip()
    if not task and not role:
        print("dispatch: reuse 需要 --task 或 --role；查同角色工位用 "
              "`reuse --role <role> [--flow <flow>]`（T239）。",
              file=sys.stderr)
        return 2
    data = _reuse_candidates(root, task or None, role or None,
                             getattr(args, "task_kind", None), flow or None)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(_reuse_text(data))
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _add_compose_parser(sub) -> None:
    compose_p = sub.add_parser("compose", help="组合 dry-run（不启动、不写项目）")
    compose_p.add_argument("--role", required=True)
    compose_p.add_argument("--runtime", choices=list(RUNTIMES))
    compose_p.add_argument("--json", action="store_true")
    compose_p.set_defaults(func=cmd_compose)


def _add_dedupe_parser(parser, *, notify: bool = False) -> None:
    """T235：派单类型/去重键/改派/多目标/资源占位参数。"""
    parser.add_argument(
        "--kind", choices=["task", "broadcast"],
        help="派单类型：task 有执行 owner 且期待回执；broadcast 通报一对多。"
             "缺省按 --task/--dedupe-key 推断，消息首行 `kind: task|broadcast` 次之")
    parser.add_argument(
        "--dedupe-key",
        help="显式去重键（优先于 task 归一化）；执行派单无 task/key 默认 block")
    parser.add_argument(
        "--force-cross-repo", dest="force_cross_repo", action="store_true",
        help="T236：跨仓工位护栏人工逃生口；必须同时给 --reason（≥10 字），"
             "仅 helm/firstmate/手工 CLI 或 repoGuard.forceActors 可用，"
             "3 次/小时/发送方/仓对")
    parser.add_argument(
        "--allow-multi-target", dest="allow_multi_target", action="store_true",
        help="显式允许同一正文发多个目标；必须同时给 --reason，台账留痕")
    parser.add_argument(
        "--reason", default="",
        help="放行/改派/强制重发的原因（--force / --allow-multi-target / --supersedes 必填）")
    parser.add_argument(
        "--replay", action="store_true",
        help="T238：幂等跳过人工重投（等价 --force；自动留痕 reason=replay），"
             "用于 queued 未消费或确认需同文重发")
    parser.add_argument(
        "--supersedes", metavar="DISPATCH_ID",
        help="改派：把旧派单标 superseded 并向旧 owner 发 [stop]（每小时 ≤3 次）")
    parser.add_argument(
        "--files", action="append", default=None,
        help="本派单预计改动的仓库相对路径（可重复）；被其他 owner 占用时默认 block")
    if notify:
        parser.add_argument(
            "--task", default=None,
            help="单 owner 通知的任务标识；带 task/key 的 notify 按 task 类型查重")


def _add_start_parser(sub) -> None:
    start_p = sub.add_parser(
        "start", help="启动角色（组合 + 运行时交付）",
        description="启动角色（组合 + 运行时交付）。worker 必须先用 "
                    "`dispatch.py tab create --workspace <ws> --label <流>·<角色> "
                    "--cwd <项目根>` 建独立 tab，再对该 tab 的 pane start；"
                    "在总舵 agent 所在 tab 启动会被拒绝（rc=2，仅 "
                    "--allow-helm-tab 显式放行并留痕，T118/FB-087）。")
    start_p.add_argument("--role", required=True)
    start_p.add_argument("--runtime", choices=list(RUNTIMES))
    start_p.add_argument("--pane", help="Qoder/claude 目标 pane；opencode 为 split 源 pane")
    start_p.add_argument("--name", help="显式 Herdr/dispatch 实例名（默认 helm 用配置 helm.agentName，其余派生）")
    start_p.add_argument("--instance", type=int, help="同角色多实例编号（Herdr 名后缀）")
    start_p.add_argument("--permission-mode",
                         help="透传 qoder/claude --permission-mode（claude 侧归一化 "
                              "bypassPermissions 等形态）；缺省取配置 agents.permissionMode；"
                              "opencode 由角色模板承担（传即拒绝 rc=2）")
    start_p.add_argument("--model", help="透传运行时模型（qoder/opencode：-m <model>；claude：--model <model>；空不传）")
    start_p.add_argument(
        "--allow-helm-tab", action="store_true",
        help="显式允许目标 pane 与总舵 agent 同 tab 启动；默认 rc=2 拒绝，"
             "agent-log 记 helmTabOverride 与前后 tab（T118/FB-087）")
    start_p.add_argument(
        "--force", action="store_true",
        help="容量超限人工覆盖（07B）：>hard 拒建时显式放行，agent-log 记 "
             "capacityOverride=force 与前后计数；helm 角色天然豁免（换舵净工位不增）")
    start_p.add_argument(
        "--message-file", dest="message_file", default=None,
        help="启动成功后原子排队首条工单（文件路径；首报窗口入队，首报后自动重投）")
    start_p.add_argument("--task", default=None,
                         help="配合 --message-file 的任务标识（查重/日志）")
    start_p.add_argument(
        "--task-kind",
        help="T237：事项类别（cleanup/ops/docs/feature/bugfix/investigation/"
             "review）；新工位/新任务未声明 rc=2（helm 启动豁免）。有 --task "
             "时可从任务协议读取，显式参数优先")
    start_p.add_argument("--require-receipt", action="store_true",
                         help="配合 --message-file：显式追加 ≤60B 回执提醒")
    start_p.add_argument("--no-require-receipt", action="store_true",
                         help="兼容旧参数：不追加回执要求行（现为默认）")
    start_p.add_argument("--with-read-budget", action="store_true",
                         help="显式追加读取预算块（默认不追加）")
    start_p.add_argument("--no-read-budget", action="store_true",
                         help="兼容旧参数：不追加读取预算块（现为默认）")
    _add_dedupe_parser(start_p)
    start_p.add_argument("--json", action="store_true")
    start_p.set_defaults(func=cmd_start)


def _add_prompt_parser(sub) -> None:
    prompt_p = sub.add_parser(
        "prompt",
        help="向 dispatch 托管的 agent 发提示（目标 pane 聚焦/无法判定时拒绝注入，rc=2）")
    prompt_p.add_argument("--agent", required=True)
    prompt_p.add_argument("--message", default=None,
                          help="消息文件路径（2.2.32/T76/B3：只接受已存在文件；"
                               "内联文本拒绝 rc=1；与 --message-file 等价，二选一）")
    prompt_p.add_argument("--message-file", dest="message_file", default=None,
                          help="消息文件路径（推荐形态；与 --message 等价，二选一）")
    prompt_p.add_argument("--task", help="任务/工单标识（agent-log 归因用）")
    prompt_p.add_argument(
        "--allow-unknown-ctx", action="store_true",
        help="保留兼容：ctx 未知已默认放行（T223），无需再指定")
    prompt_p.add_argument(
        "--compact", action="store_true",
        help="投递裸 /compact 压缩命令（T144/FB-092）：worker ctx >40%% 时仍放行"
             "并落 agent-log compact=1；≥60%% 不豁免；与 --message/--message-file 互斥")
    prompt_p.add_argument("--require-receipt", action="store_true",
                          help="显式追加 ≤60B 回执提醒（默认不追加）")
    prompt_p.add_argument("--no-require-receipt", action="store_true",
                          help="兼容旧参数：不追加回执要求行（现为默认）")
    prompt_p.add_argument("--with-read-budget", action="store_true",
                          help="显式追加读取预算块（默认不追加）")
    prompt_p.add_argument("--no-read-budget", action="store_true",
                          help="兼容旧参数：不追加读取预算块（现为默认）")
    prompt_p.add_argument(
        "--flush", action="store_true",
        help="首报后重投：注入 prompt-queue 中该 agent 的排队消息并清队列（"
             "T111/FB-082；无排队消息为 no-op）")
    prompt_p.add_argument(
        "--force", action="store_true",
        help="T235：派单查重命中时人工兜底放行，必须同时给 --reason")
    _add_dedupe_parser(prompt_p)
    prompt_p.add_argument("--json", action="store_true")
    prompt_p.set_defaults(func=cmd_prompt)


def _add_notify_parser(sub) -> None:
    notify_p = sub.add_parser(
        "notify",
        help="跨项目通知：先落收件方 inbox，再 herdr agent prompt（输入区不可注入"
             "或硬门命中则只落 inbox + 通知，delivery=inbox_fallback）；"
             "--workspace+--role 解析活跃代际，--agent 直发，--ack 标记已处理")
    notify_p.add_argument("--agent", help="外部 agent 名（旧用法，直发）")
    notify_p.add_argument("--workspace", help="workspace_id（与 --role 同用）")
    notify_p.add_argument("--role",
                          help="角色名（与 --workspace 同用）；helm 按代际解析，"
                               "其他角色要求唯一匹配，多实例用 --agent")
    notify_p.add_argument("--message",
                          help="通知正文文件路径（2.2.32/T76/B3：只接受已存在文件；"
                               "内联文本拒绝；--ack 时不需要）")
    notify_p.add_argument("--message-file", dest="message_file", default=None,
                          help="通知正文文件路径（推荐形态；与 --message 等价，二选一）")
    notify_p.add_argument("--ack", metavar="ID",
                          help="把收件方 inbox 中的通知标记 processed（终结未处理口径）")
    notify_p.add_argument("--require-receipt", action="store_true",
                          help="显式追加 ≤60B 回执提醒（默认不追加）")
    notify_p.add_argument("--no-require-receipt", action="store_true",
                          help="兼容旧参数：不追加回执要求行（现为默认）")
    notify_p.add_argument(
        "--force", action="store_true",
        help="T235：派单查重命中时人工兜底放行，必须同时给 --reason")
    notify_p.add_argument(
        "--force-inject", dest="force_inject", action="store_true",
        help="T221：输入区 verdict=content/unknown 时仍显式注入并留痕；"
             "不绕过 done/working/blocked/审批硬门")
    _add_dedupe_parser(notify_p, notify=True)
    notify_p.add_argument("--json", action="store_true")
    notify_p.set_defaults(func=cmd_notify)


def _add_close_parser(sub) -> None:
    close_p = sub.add_parser("close", help="关闭 dispatch 托管的 agent")
    close_p.add_argument("--agent", required=True)
    close_p.add_argument("--force", action="store_true",
                         help="目标 working/blocked 时人工确认关闭（必须同时给 --reason）")
    close_p.add_argument("--reason", default="",
                         help="--force 的关闭原因（留痕 agent-log；awaiting_approval 恒拒）")
    close_p.add_argument(
        "--by-owner", dest="by_owner", action="store_true",
        help="T238：worker 自关工位必须显式声明并同时给 --reason（留痕）；"
             "helm/firstmate/手工 CLI 不需要")
    close_p.add_argument("--json", action="store_true")
    close_p.set_defaults(func=cmd_close)


def _add_status_parser(sub) -> None:
    status_p = sub.add_parser("status", help="角色/agent/工位状态")
    status_p.add_argument("--json", action="store_true")
    status_p.add_argument(
        "--all",
        action="store_true",
        help="展开历史/done agent 全量名（默认只列在线并折叠计数）",
    )
    status_p.set_defaults(func=cmd_status)


def _add_capacity_parser(sub) -> None:
    cap_p = sub.add_parser(
        "capacity",
        help="本仓 crew 工位计数（07B）：含 firstmate/worker pane；排除总舵、"
             "Captain·/流程优化· 白名单工位、无 name 个人 TUI；跨 workspace 不误计；"
             "headless crew-claude.py run 不占 pane 不计入；与 preflight/guard/"
             "pane-audit 同口径")
    cap_p.add_argument("--json", action="store_true")
    cap_p.set_defaults(func=cmd_capacity)


def _add_list_parser(sub) -> None:
    list_p = sub.add_parser("list", help="列出角色文件与可发现性")
    list_p.add_argument("--stale", action="store_true",
                        help="只读列出 registry 死记录（agent 不在 herdr 且 pane 不存在；不删除）")
    list_p.add_argument("--queues", action="store_true",
                        help="只读列出 prompt-queue 排队首单（agent/source/age/原因）")
    list_p.add_argument("--json", action="store_true")
    list_p.set_defaults(func=cmd_list)


def _add_tab_parser(sub) -> None:
    tab_p = sub.add_parser("tab", help="建/关 tab")
    tab_sub = tab_p.add_subparsers(dest="tab_command", required=True)
    tab_create = tab_sub.add_parser("create")
    tab_create.add_argument("--workspace")
    tab_create.add_argument("--cwd")
    tab_create.add_argument("--label")
    tab_create.add_argument("--no-focus", action="store_true")
    tab_create.add_argument(
        "--near", metavar="AGENT",
        help="就近建 tab：以目标 agent 所在 tab 为锚，新 tab 建在其后一位"
             "（socket tab.move；锚在末尾时不移动）")
    tab_create.add_argument("--json", action="store_true")
    tab_create.set_defaults(func=cmd_tab)
    tab_close = tab_sub.add_parser("close")
    tab_close.add_argument("--tab", required=True)
    tab_close.add_argument(
        "--caller",
        help="关闭方归因（FB-061）：dispatch|pane-audit|crew-reaper|guard 等，"
             "原样透传进 agent-log；缺省按环境变量 CREW_CALLER，再缺省记 dispatch")
    tab_close.set_defaults(func=cmd_tab)


def _add_pane_parser(sub) -> None:
    pane_p = sub.add_parser("pane", help="split/close pane")
    pane_sub = pane_p.add_subparsers(dest="pane_command", required=True)
    pane_split = pane_sub.add_parser(
        "split",
        description="临时拆 pane。worker 请勿用 split 建工位：先用 "
                    "`dispatch.py tab create --workspace <ws> --label <流>·<角色> "
                    "--cwd <项目根>`；源 pane 在总舵 tab 时仅告警不阻断"
                    "（T118/FB-087）。")
    pane_split.add_argument("--pane", required=True)
    pane_split.add_argument("--direction", choices=["right", "down"])
    pane_split.add_argument("--cwd")
    pane_split.add_argument("--env", action="append")
    pane_split.add_argument("--no-focus", action="store_true")
    pane_split.set_defaults(func=cmd_pane)
    pane_close = pane_sub.add_parser("close")
    pane_close.add_argument("--pane", required=True)
    pane_close.add_argument(
        "--caller",
        help="关闭方归因（FB-061）：dispatch|pane-audit|crew-reaper|guard 等，"
             "原样透传进 agent-log；缺省按环境变量 CREW_CALLER，再缺省记 dispatch")
    pane_close.set_defaults(func=cmd_pane)


def _add_reuse_parser(sub) -> None:
    reuse_p = sub.add_parser(
        "reuse", help="查询可复用的已完成工位（只提示，不自动发送，T202）")
    reuse_p.add_argument(
        "--task", help="任务 ID；省略时须给 --role（查同角色 idle 工位，T239）")
    reuse_p.add_argument("--role")
    reuse_p.add_argument(
        "--flow", help="T239：只列该 flow 的工位（flow:<name>/ 前缀或归一后同名）")
    reuse_p.add_argument(
        "--task-kind",
        help="T237：只列同类事项工位（cleanup/ops/docs/feature/bugfix/"
             "investigation/review；缺声明工位排除并给补录提示）")
    reuse_p.add_argument("--json", action="store_true")
    reuse_p.set_defaults(func=cmd_reuse)


def _add_worktree_parser(sub) -> None:
    wt_p = sub.add_parser(
        "worktree",
        help="worktree 创建唯一入口（herdr worktree create + 登记 sidecar）")
    wt_sub = wt_p.add_subparsers(dest="worktree_command", required=True)
    wt_create = wt_sub.add_parser("create")
    wt_create.add_argument("--stream", required=True, help="所属流（登记字段）")
    wt_create.add_argument("--branch", required=True)
    wt_create.add_argument("--base", help="基线 ref（缺省取配置 worktree.baseBranch > symbolic-ref）")
    wt_create.add_argument("--path", help="目标 checkout 路径（缺省按 herdr 规则 <worktrees.directory>/<repo>/<branch-slug>）")
    wt_create.add_argument("--label", help="Herdr workspace 标签（透传 herdr）")
    wt_create.add_argument("--owner", help="登记 owner（缺省取当前 agent 名）")
    wt_create.add_argument(
        "--expect-toplevel",
        help="期望主仓根（与配置 worktree.expectedToplevel 同义；不符即拒）")
    wt_create.add_argument(
        "--expect-remote",
        help="期望 remote URL（与配置 worktree.expectedRemote 同义；不符即拒）")
    wt_create.add_argument(
        "--expect-base",
        help="期望主分支（与配置 worktree.expectedBase 同义；解析后的 base 不符即拒）")
    wt_create.add_argument("--json", action="store_true")
    wt_create.set_defaults(func=cmd_worktree)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dispatch.py",
        description="唯一派单入口：compose/start/prompt/close/notify/status/list/tab/pane/reuse/worktree",
    )
    parser.add_argument("--root", default=".", help="项目仓根（默认 cwd）")
    sub = parser.add_subparsers(dest="command", required=True)
    _add_compose_parser(sub)
    _add_start_parser(sub)
    _add_prompt_parser(sub)
    _add_notify_parser(sub)
    _add_close_parser(sub)
    _add_status_parser(sub)
    _add_capacity_parser(sub)
    _add_list_parser(sub)
    _add_tab_parser(sub)
    _add_pane_parser(sub)
    _add_reuse_parser(sub)
    _add_worktree_parser(sub)
    return parser


def _warn_legacy_read_budget(root: Path) -> None:
    """需求9 P2：`dispatch.readBudget` 旧配置已失效，仅 `--with-read-budget` 生效。"""
    try:
        config = load_config(root)
    except DispatchError:
        return
    dispatch_cfg = config.get("dispatch")
    if isinstance(dispatch_cfg, dict) and dispatch_cfg.get("readBudget"):
        print("dispatch: 配置 dispatch.readBudget 已失效（默认关闭）；"
              "改用 --with-read-budget", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    started = time.monotonic()
    args = build_parser().parse_args(argv)
    root = Path(args.root).expanduser().resolve()
    if not root.is_dir():
        print(f"dispatch: 项目根不存在：{root}", file=sys.stderr)
        return 1
    _warn_legacy_read_budget(root)
    try:
        rc = args.func(args, root)
    except DispatchError as exc:
        print(f"dispatch: {exc}", file=sys.stderr)
        rc = exc.code
    except CrewPathsError as exc:
        print(f"dispatch: {exc}", file=sys.stderr)
        rc = 3
    except KeyboardInterrupt:
        rc = 130
    crew_config.debug_event(root, "dispatch.py", raw_argv, rc=rc,
                            started=started)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
