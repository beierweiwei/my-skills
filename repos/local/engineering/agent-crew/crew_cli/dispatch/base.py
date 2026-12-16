"""dispatch 域基础：常量、错误、frontmatter/文件原语、配置与 token 上下文。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path

from ..core import util as crew_util
from ..core.paths import crew_dir

sys.dont_write_bytecode = True  # 不在项目 scripts/ 留 __pycache__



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



RUNTIMES = ("qoder", "opencode", "claude")



PROJECT_FRONTMATTER_FIELDS = {
    "qoder": {"name", "description"},
    "opencode": {"name", "description"},
    "claude": {"name", "description"},
}



ROLE_DIR_REL = ".crew/agents"



try:
    from ..core.approvals import pending_approvals
except Exception:  # noqa: BLE001 - 审批检测模块缺失时保持旧行为（fail-soft）
    pending_approvals = None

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
    "id", "extends", "managed", "capabilities",
    "gates", "lifecycle", "prompt",
}



class DispatchError(Exception):
    """校验/契约错误；code 为进程退出码。"""

    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code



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



def load_config(root: Path) -> dict:
    path = root / ".crew/orchestration.json"
    if not path.is_file() and (root / ".planning/orchestration.json").is_file():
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



def config_preflight_errors(root: Path, config: dict) -> list[str]:  # noqa: C901, PLR0912, PLR0915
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



REGISTRY_REPAIR_HINT = (
    "修复：先运行 `python3 scripts/doctor.py --only registry.runtime` 核对；"
    "清理/修正损坏或并列记录后重新 `python3 scripts/dispatch.py start --role <role>` "
    "重建注册表（角色/配置缺失先 `python3 scripts/init.py --yes`），"
    "或显式指定 `--runtime qoder|opencode|claude`"
)



HERDR_LOCKED_TIMEOUT = 15



RECEIPT_LINE = "完成后按角色规则回执（R2）。"



CLAIM_LINE = ("写前 `crew-ticket.py claim --owner <工位> <路径>`，写完 `release`；"
              "见 receipts.md O1/O3。")



CLAIM_REMINDER_SKIP_ROLES = frozenset({"helm", "firstmate", "reviewer", "scout"})



READ_BUDGET_LINE = (
    "【读取预算】禁整读>20KB；先 grep -n/Read offset+limit；"
    "开工前≤15次工具调用；ctx≥40%先 compact 并报进度；"
    "≥60%停手 partial/blocked；回执≤4KB")



READ_BUDGET_SKIP_ROLES = frozenset({"helm", "firstmate"})



READ_BUDGET_MARK_RE = re.compile(r"【读取预算】|读取预算[ \t]*[:：]")



GENERATION_RE = re.compile(r"-(\d+)$")



WORKER_CTX_COMPACT = 0.40



WORKER_CTX_REBUILD = 0.60



COMPACT_CHECKLIST = (
    "compact 保真清单（compact 前确保 plan/progress/findings 写全）：目标、"
    "当前 Phase、Next Step、Decisions、Deviation、在途任务三时间戳、待回执/"
    "待核收、证据路径、占用/工位、验收断言；compact 后先读回 plan/progress/"
    "findings 再继续。")



NOTIFY_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")



HELM_TAB_GUARD_BY_RESULT = {
    "blocked": "blocked", "override": "blocked",
    "unresolved": "unknown", "unknown-pane": "unknown",
    "warn": "warn",
}



def print_json(data: object) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))



CLAUDE_PERMISSION_MODE_ALIASES = {
    "bypass_permissions": "bypassPermissions",
    "accept_edits": "acceptEdits",
    "default": "default",
    "plan": "plan",
}



CLAUDE_FIRST_INJECT_TEMPLATE = (
    "你是{name}（{role}）。先读角色文件 `.crew/agents/{role}.md`；工单在本次注入消息中。"
)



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



CLAUDE_DIALOG_RULE = (
    "禁止使用交互式选择框、提问工具或「请确认后继续」式等待；"
    "需要人工决策、授权或权限时立即停止当前动作，按 blocked 回执"
    "（--missing 写清事实/授权/数据/环境）上报总舵，不在原地等待。"
)



CLAUDE_DIALOG_RULE_HELM = "确有不明确一次问清后按工单默认继续。"



FIRST_REPORT_QUEUE_SECONDS = 900



PROMPT_QUEUE_MAX_AGE_SECONDS = 3600



START_MESSAGE_READY_TIMEOUT_SECONDS = float(
    os.environ.get("CREW_START_MESSAGE_READY_TIMEOUT", "30"))



START_MESSAGE_POLL_SECONDS = 0.5



# T275/FB-157：compact 投递后等待 statusline ctx 刷新的有界上限（秒）；
# CREW_COMPACT_REFRESH_TIMEOUT 可覆盖（0=关闭等待）。拒派阈值不在本项调整。
COMPACT_REFRESH_TIMEOUT_SECONDS = 12.0



# T280：qoder 内联系统提示（herdr AGENT_ARG）UTF-8 字节上限。低于 Linux 单参数
# MAX_ARG_STRLEN≈128KiB；角色组合正文预算 ≤10KB，超限按配置/覆盖层异常 fail-loud。
QODER_INLINE_PROMPT_MAX_BYTES = 100_000



COMPACT_REFRESH_POLL_SECONDS = 0.5



START_MESSAGE_DEADLINE_SECONDS = FIRST_REPORT_QUEUE_SECONDS



PROMPT_DEDUPE_WINDOW_SECONDS = 600



PROMPT_INFLIGHT_LEASE_SECONDS = 300



TASK_CLASS_OVERRIDE_WINDOW_SECONDS = 3600



def composed_agent_rel(runtime: str, role_id: str) -> Path:
    """T249：组合在内存完成，返回唯一项目角色源相对路径。"""
    _ = runtime
    return Path(ROLE_DIR_REL) / f"{role_id}.md"



DISPATCH_KIND_RE = re.compile(
    r"^\s*kind\s*[:：]\s*(task|broadcast)\b", re.IGNORECASE)



REPO_GUARD_DEFAULTS = {
    "mode": "enforce", "unknownRepo": "warn", "forceActors": [],
    "forceLimitPerHour": 3, "doctor": "warn", "guardAlert": True, "allow": [],
}



REPO_GUARD_OVERRIDE_WINDOW_SECONDS = 3600



_NOTIFY_HARD_STATUSES = frozenset({"working", "blocked", "awaiting_approval"})



ONLINE_AGENT_STATUSES = ("working", "idle", "blocked", "pending")



HERDR_SOCKET_DEFAULT = Path.home() / ".config" / "herdr" / "herdr.sock"



REUSE_MAX_BYTES = 2 * 1024
