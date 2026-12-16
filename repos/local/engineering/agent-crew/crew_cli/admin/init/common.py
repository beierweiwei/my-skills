"""init 公共层：常量、默认模板、数据类与基础工具（含技能目录定位）。"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from ...core import util as crew_util


def _origin_skill_dir() -> Path:
    raw = os.environ.get("CREW_LEGACY_SKILL_DIR")
    if raw:
        return Path(raw).resolve()
    return Path(__file__).resolve().parents[3]


SKILL_DIR = _origin_skill_dir()
TEMPLATES = SKILL_DIR / "templates"

MARK_START = "<!-- agent-crew:orchestration:start -->"
MARK_END = "<!-- agent-crew:orchestration:end -->"
MARK_PREFIX = "<!-- agent-crew:orchestration:"
SKILL_VERSION_FALLBACK = "2.2.115"

CONFIG_REL = Path(".crew/orchestration.json")
LEGACY_CONFIG_REL = Path(".planning/orchestration.json")
ROLE_DIR_REL = Path(".crew/agents")
MANIFEST_REL = Path("docs/crew/manifest.json")
INSTALL_LOG_REL = Path("docs/crew/install-log.jsonl")
PENDING_REL = Path("docs/crew/AGENTS-block.pending.md")
ORCHESTRATION_REL = Path("docs/crew/AGENTS-orchestration.md")
DEFAULT_TOPOLOGY_REL = Path("docs/orchestration/topology.md")
BLOCK_LINE_LIMIT = 150
# 同 action 备份保留份数（参照 crew-model BACKUP_KEEP 口径；FB-063/A2 写前备份）
BACKUP_KEEP = 5

ROLE_ORDER = ["helm", "firstmate", "builder", "planner", "reviewer", "runner", "scout"]
ROLE_TITLES = {
    "helm": "Helm（总舵）",
    "firstmate": "First Mate（大副）",
    "builder": "Builder",
    "planner": "Planner",
    "reviewer": "Reviewer",
    "runner": "Runner",
    "scout": "Scout",
}
FALLBACK_ROLES: dict[str, dict] = {
    "helm": {"capabilities": ["read", "dispatch"],
             "gates": ["three-human-gates", "no-merge", "no-push"], "lifecycle": "persistent"},
    "firstmate": {"capabilities": ["read", "write-docs", "dispatch"],
                  "gates": ["three-human-gates", "no-merge", "no-push"], "lifecycle": "persistent"},
    "builder": {"capabilities": ["read", "write-code", "run-commands"],
                "gates": ["three-human-gates", "review-required"], "lifecycle": "keep-until"},
    "planner": {"capabilities": ["read", "write-docs"],
                "gates": ["three-human-gates"], "lifecycle": "one-shot"},
    "reviewer": {"capabilities": ["read", "report"],
                 "gates": ["three-human-gates", "report-only"],
                 "lifecycle": "review-loop"},
    "runner": {"capabilities": ["read", "run-commands"],
               "gates": ["three-human-gates", "data-safety"], "lifecycle": "one-shot"},
    "scout": {"capabilities": ["read", "report"],
              "gates": ["three-human-gates", "report-only"], "lifecycle": "one-shot"},
}

# 受管脚本清单（不安装 crew-lint.py；不含 swap/rollback 历史脚本）
SCRIPT_MANIFEST = [
    "init.py",
    "dispatch.py",
    "dispatch_dedupe.py",  # T176 A2：done 任务判定（dispatch 依赖）
    "doctor.py",
    "upgrade.py",
    "crew_paths.py",
    "crew_util.py",  # 2.2.34/N：ctx 解析/原子写/flock 共用（多脚本 import 依赖）
    "template_include.py",  # B3/R4：模板 include 展开唯一实现（dispatch/crew-lint 共用）
    "crew_prompt_box.py",  # D7：总舵输入区检测（crew-msg/guard/dispatch 共用）
    "crew_prompt_adapters.py",  # P0：runtime 判定/清空/ctx/fail-loud 唯一接口
    "herdr_cli.py",  # 2.2.34/S10：herdr 调用/解析唯一实现
    "plan_doc.py",   # 2.2.34/S10：plan 文档解析唯一实现
    "backlog_doc.py",  # 2.2.35/W1：Backlog 状态词表/表解析/元数据块唯一实现
    "crew_identity.py",  # 2.2.35/W1：运行时身份解析底座（闸门特权命令共用）
    "receipt_gate.py",  # 2.2.35/W3：回执闸门观察（判定/证据/日志；crew-msg 依赖）
    "plan_checks.py",  # 2.2.34/S12a：plan 结构 lint / 内容卫生唯一实现
    "crew_config.py",  # 2.2.34/S10：配置默认值/重复常量
    "crew_protocol.py",  # 2.2.95/W2：任务协议（状态机/回填/对账）唯一实现
    "crew_taskclass.py",  # T237：同类单工位护栏（dispatch/doctor/preflight/lint 依赖）
    "guard_core.py",  # 2.2.34/S11a：guard 检测规则唯一实现
    "guard_wake_digest.py",  # T176 A1：叫醒聚合缓冲（crew-guard 依赖）
    "crew_wake.py",  # T233：唤醒引擎门面
    "crew_wake_core.py",  # T233：决策核心
    "crew_wake_store.py",  # T233：wake-state 状态仓
    "crew_wake_main.py",  # T233：主 wake 引擎
    "crew_wake_edge.py",  # T233：完成边沿引擎
    "crew_wake_content.py",  # T233：content 兜底引擎
    "crew_wake_unconsumed.py",  # T233：未消费回执引擎
    "crew_wake_stall.py",  # T233：停滞重投引擎
    "crew_wake_nightguard.py",  # T233：夜巡引擎
    "crew_wake_dispatch.py",  # T233：notify 引擎
    "crew_wake_crewmsg.py",  # T233：crew-msg 引擎
    "crew_workers.py",  # T130：在跑工位三源判定唯一实现（guard/CLI 共用）
    "plan_board.py",  # 2.2.34/S11b：看板渲染
    "plan_digest.py",  # 2.2.34/S11b：digest/摘要
    "crew_approvals.py",
    "crew_capacity.py",  # 2.2.31 工单 07B：容量计数/配置共用（dispatch 依赖）
    "start-agent.sh",
    "start-helm.sh",
    "helm_agent_name.py",
    "agent-watch.py",
    "worktree_common.py",  # T158：worktree-watch 拆分公共层（git/sidecar 原语）
    "worktree_herdr.py",   # T158：herdr 工作区/agent 现场定位
    "worktree_status.py",  # T158：worktree-watch 只读检查/状态/监控
    "worktree_cleanup.py",  # T158：worktree-watch 核销与清理执行
    "worktree-watch.py",
    "plan-status.py",
    "crew-state.py",
    "crew-task.py",  # 2.2.98：统一任务域薄 CLI（人/agent 共用）
    "crew-guard.py",
    "crew-guard-watchdog.sh",  # T227：外部 watchdog（self-check 失败拉起 guard）
    "crew-workers.py",  # T130：单一口径命令（默认 active，--all 全量）
    "crew-ops.py",  # 需求9：公共操作工具（只读查询 + handoff 整份读写）
    "crew_ops_ext.py",  # T243：crew-ops 扩展（agent show 详情/wait/receipt verify/plan/progress）
    "crew-ticket.py",
    "crew-bug.py",  # T83/T97：一键 FB→T 立项（feedback + Backlog 原子追加）
    "crew-msg.py", "crew_evidence.py", "crew_taskstate.py", "crew-read.py",  # T186/T185/T187：证据校验/任务状态/统一读入口  # noqa: E501
    # CTX-HANDOFF S1：快照模型 + 生成/首报读取唯一实现
    "crew_handoff.py", "crew_handoff_snapshot.py", "crew-handoff.py",
    "crew-write.py",
    "crew-report.py",  # T135：复核报告落盘通道（reviewer 无 Write）
    "crew-claude.py",
    "pane-audit.py",
    "crew-reaper.py",
    "crew_reaper_common.py",  # T167：reaper 拆分公共层（错误类型/pane-audit 加载）
    "crew_reaper_sources.py",  # T167：reaper 采集层（herdr/registry/handoff）
    "crew_reaper_helm.py",  # T167：reaper 现役总舵/旧 helm 判定
    "crew_reaper_reconcile.py",  # T167：reaper 对账编排与动作排序
    "crew_reaper_report.py",  # T167：reaper JSON/文本呈报
    "crew_reaper_execute.py",  # T167：reaper 经 dispatch 执行关闭
    "crew_reaper_compose.py",  # T176 D：compose 快照保留（crew-reaper 依赖）
    "crew_queue_cleanup.py",  # T164/FB-105：队列残留核销唯一实现（crew-reaper 依赖）
    "crew-evidence.py",
    "crew-preflight.py",
    "release-check.py",
    "crew-model.py",   # 2.2.32 补 2.2.30 缺口：受管清单漏登，项目 upgrade 漏装
    "plan-archive.py",  # 2.2.32 补 2.2.30 缺口：同上
    "crew_gitops.py",  # 2.2.33/A4：guard 破坏性 git 操作观测（guard import 依赖）
]
# T146：副本清单统一由 crew_util 定义（与 doctor skill.source 同口径）

DEFAULT_ROLES = {"enabled": list(ROLE_ORDER), "instances": {}}
# 角色→模型映射（I 切片）：配置唯一落 orchestration.json；派单时由 helm/firstmate
# 读取并透传给 dispatch start --model。adversary 为互检/对抗审查角色预留。
DEFAULT_AGENTS = {
    "default": {"backend": "qoder", "model": ""},
    "permissionMode": "bypass_permissions",
    "roles": {
        "builder": {"backend": "qoder", "model": ""},
        "planner": {"backend": "qoder", "model": ""},
        "reviewer": {"backend": "qoder", "model": ""},
        "adversary": {"backend": "qoder", "model": ""},
        "scout": {"backend": "qoder", "model": ""},
        "runner": {"backend": "qoder", "model": ""},
    },
    "playbooks": {},
}
DEFAULT_HOOKS = {
    "paths": {"topology": DEFAULT_TOPOLOGY_REL.as_posix()},
    "roleExt": {},
    "customRoles": [],
    "gatePolicy": {"appendGates": []},
    "projectScripts": [],
}

DEFAULT_CONFIG: dict = {
    "schemaVersion": 1,
    "taskProtocol": "on",
    "projectId": "",
    "projectName": "",
    "skillRoot": "",
    "skillVersion": "",
    "portfolioDir": ".planning/portfolio",
    "board": {"path": "docs/进度追踪.md", "title": "进度追踪（派生看板）", "archive": ""},
    "portfolioMatch": "*portfolio*",
    "backlog": {"captainPrefix": "C", "agentPrefix": "T", "captainBlocks": {}},
    "docNames": {"req": "需求.md", "reqPath": "", "accept": "验收.md", "context": "CONTEXT.md"},
    "captainDecisions": [
        "推送",
        "花钱采购",
        "客户数据与对接人",
        "法律合规与风险确认",
        "主数据/架构口径",
        "范围与验收口径变更",
    ],
    "redLines": [
        "原始数据不全量读取，只读必要列/行",
        "真实数据验收，模拟/夹具只用于开发测试，不伪造证据",
    ],
    "dataDir": "data/raw/",
    "occupancy": {"warnUnclaimed": True},
    "helm": {"tabLabel": "总舵", "expectedModel": "", "agentName": "",
             "ctxWarn": 0.55, "ctxHandoff": 0.6},
    "retro": {"enabled": True, "periodDays": 7},
    # T208：guard 叫醒统一 inject；wakeMode 仅接受 interrupt，notify/silent
    # 旧值按 interrupt 迁移。
    # 2.2.34/13：连续 N 轮找不到总舵即退出（夹取 1–60，缺省 3）。
    "guard": {"wakeMode": "interrupt", "wakeDigest": True, "helmMissingRounds": 3},
    # 工位容量硬检查（2.2.31 工单 07B，Captain 直令 7/10）：warn 警告、
    # hard 强制回收+拒建；夹取 warn≥1、hard≥warn；doctor >warn=warn >hard=fail
    "capacity": {"warn": 7, "hard": 10},
    # T236：跨仓工位护栏（热读）。enforce 默认；unknownRepo=warn 兜住不可观测
    # 环境；mode=warn|off 可即时回滚；allow 登记长期允许仓对（Captain 批）。
    "repoGuard": {
        "mode": "enforce", "unknownRepo": "warn", "forceActors": [],
        "forceLimitPerHour": 3, "doctor": "warn", "guardAlert": True,
        "allow": [],
    },
    # T237：同类单工位护栏（热读）。默认 enforce；requireTaskKind=true，
    # 新任务/新建工位未声明即 rc=2；mode=warn|off 仅故障回滚。
    "taskClassGuard": {
        "mode": "enforce",
        "kinds": ["cleanup", "ops", "docs", "feature", "bugfix",
                  "investigation", "review"],
        "simpleKinds": ["cleanup", "ops", "docs"],
        "warnKeywords": ["清理", "清扫", "cleanup", "one-off", "temp",
                         "scratch"],
        "requireTaskKind": True,
        "forceActors": [],
        "forceLimitPerHour": 3,
        "doctor": "warn",
        "guardAlert": True,
        "allowParallel": [],
    },
    "roles": DEFAULT_ROLES,
    "agents": DEFAULT_AGENTS,
    "hooks": DEFAULT_HOOKS,
}

PLACEHOLDERS: list[tuple[tuple[str, ...], str]] = [
    (("projectId",), "project_id"),
    (("projectName",), "project_name"),
    (("skillRoot",), "skill_root"),
    (("portfolioDir",), "portfolio_dir"),
    (("board", "path"), "board_path"),
    (("board", "title"), "board_title"),
    (("board", "archive"), "board_archive"),
    (("portfolioMatch",), "portfolio_match"),
    (("backlog", "captainPrefix"), "captain_prefix"),
    (("backlog", "agentPrefix"), "agent_prefix"),
    (("docNames", "req"), "doc_req"),
    (("docNames", "reqPath"), "doc_req_path"),
    (("docNames", "accept"), "doc_accept"),
    (("docNames", "context"), "doc_context"),
    (("captainDecisions",), "captain_decisions"),
    (("redLines",), "red_lines"),
    (("dataDir",), "data_dir"),
    (("helm", "tabLabel"), "helm_tab_label"),
    (("helm", "expectedModel"), "helm_expected_model"),
    (("topic",), "topic"),
]

EMPTY_FALLBACK: dict[str, str] = {
    "topic": "<topic>",
    "doc_req_path": "<需求文档路径>",
}

PORTFOLIO_PLAN_TEMPLATE = "plans/portfolio-task_plan.md"
FINDINGS_SKELETON = """# Findings

> 调研与中间结论记录；只增不改，过时内容标注「历史（截至日期）」。

## 发现

（空）
"""
PROGRESS_SKELETON = """# Progress（编排台账）

> 里程碑 / 进展 / 自动驾驶里程记录（时间、事项、决定、证据、待 Captain 项）。

## 里程

（空）
"""
AGENT_SKELETON_HEADER = "# AGENTS\n"


class InitLocked(Exception):
    """另一个 init 持有锁。"""


class InitError(Exception):
    """输入/状态错误，按 rc=1 退出。"""


@dataclass
class Item:
    target: Path
    status: str = "新建"   # 新建/覆盖/跳过/冲突/待插入/拒绝
    note: str = ""


@dataclass
class Report:
    items: list[Item] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    conflicts: list[Item] = field(default_factory=list)

    def add(self, item: Item) -> None:
        self.items.append(item)
        if item.status == "冲突":
            self.conflicts.append(item)
utc_now = crew_util.utc_now

def read_skill_version(skill_dir: Path | None = None) -> str:
    path = (skill_dir or SKILL_DIR) / "SKILL.md"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return SKILL_VERSION_FALLBACK
    if not text.startswith("---"):
        return SKILL_VERSION_FALLBACK
    end = text.find("\n---", 3)
    if end == -1:
        return SKILL_VERSION_FALLBACK
    match = re.search(r"^version:\s*(.+?)\s*$", text[3:end], re.MULTILINE)
    if not match:
        return SKILL_VERSION_FALLBACK
    return match.group(1).strip().strip("'\"") or SKILL_VERSION_FALLBACK


def is_inside(path: Path, base: Path) -> bool:
    try:
        path.resolve().relative_to(base.resolve())
        return True
    except ValueError:
        return False


def linked_worktree_root(path: Path) -> Path | None:
    """path 位于 linked worktree 时返回该 worktree 根。

    仅认 `git worktree add` 形态：祖先 `.git` 是文件且其 `gitdir:` 目标解析后
    父目录名为 `worktrees`（即 `<common>/worktrees/<name>`）。submodule（`modules/`）、
    `--separate-git-dir`、外部 gitdir 与其他形态返回 None；读取/解析失败 fail-soft。
    """
    resolved = path.resolve()
    for parent in (resolved, *resolved.parents):
        git = parent / ".git"
        if git.is_dir():
            return None
        if not git.is_file():
            continue
        try:
            text = git.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return None
        prefix = "gitdir:"
        if not text.lower().startswith(prefix):
            return None
        target = text[len(prefix):].strip()
        if not target:
            return None
        target_path = Path(target)
        if not target_path.is_absolute():
            target_path = parent / target_path
        try:
            target_path = target_path.resolve()
        except (OSError, RuntimeError):
            return None
        return parent if target_path.parent.name == "worktrees" else None
    return None


def atomic_write(path: Path, data: bytes, mode: int | None = None) -> None:
    crew_util.atomic_write_bytes(path, data, mode=mode)


def atomic_write_text(path: Path, text: str, mode: int | None = None) -> None:
    atomic_write(path, text.encode("utf-8"), mode=mode)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    normalized = text.replace("\r\n", "\n")
    if not normalized.endswith("\n"):
        normalized += "\n"
    return sha256_bytes(normalized.encode("utf-8"))


def sha256_file_raw(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def existing_config_path(root: Path) -> Path:
    """配置读取路径：优先 `.crew`，兼容旧 `.planning` 只读。"""
    new = root / CONFIG_REL
    if new.is_file():
        return new
    legacy = root / LEGACY_CONFIG_REL
    if legacy.is_file():
        return legacy
    return new


def config_hash(config: dict) -> str:
    data = {key: value for key, value in config.items()
            if not key.startswith("_") and key != "skillVersion"}
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256_bytes(payload.encode("utf-8"))


def project_slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "project"


def strip_marker_lines(text: str) -> str:
    kept = [line for line in text.split("\n")
            if not line.strip().startswith(MARK_PREFIX)]
    return "\n".join(kept)


def marker_scan(text: str) -> dict:  # noqa: C901, PLR0912
    """返回 {'state': missing|pending|ok|invalid, 'body', 'errors', 'lines'}。"""
    lines = text.splitlines()
    in_fence = False
    starts: list[int] = []
    ends: list[int] = []
    others: list[tuple[int, str]] = []
    fenced: list[int] = []
    indented: list[int] = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        if not stripped.startswith(MARK_PREFIX):
            continue
        if stripped == MARK_START:
            starts.append(index)
        elif stripped == MARK_END:
            ends.append(index)
        else:
            others.append((index + 1, stripped))
            continue
        if in_fence:
            fenced.append(index + 1)
        if line != stripped:
            indented.append(index + 1)
    if not starts and not ends and not others:
        return {"state": "pending", "body": "", "errors": [], "starts": [], "ends": []}
    errors: list[str] = []
    if len(starts) != 1 or len(ends) != 1:
        errors.append(f"标记必须恰好一对（start={len(starts)}, end={len(ends)}）")
    elif starts[0] >= ends[0]:
        errors.append("start 必须在 end 之前")
    if others:
        errors.append(f"出现其他 agent-crew:orchestration 标记行：{others}")
    if fenced:
        errors.append(f"标记位于代码围栏内：{fenced}")
    if indented:
        errors.append(f"标记前有缩进：{indented}")
    if errors:
        return {"state": "invalid", "body": "", "errors": errors,
                "starts": starts, "ends": ends}
    start, end = starts[0], ends[0]
    body_lines = [line.rstrip() for line in lines[start + 1:end]]
    while body_lines and not body_lines[0]:
        body_lines.pop(0)
    while body_lines and not body_lines[-1]:
        body_lines.pop()
    if not body_lines:
        return {"state": "invalid", "body": "", "errors": ["块体为空"],
                "starts": starts, "ends": ends}
    return {"state": "ok", "body": "\n".join(body_lines) + "\n", "errors": [],
            "starts": starts, "ends": ends}


def agents_ref_line(rel: Path = ORCHESTRATION_REL) -> str:
    """AGENTS.md 中唯一一行编排引用（`@` 导入；T189 正文落独立文件）。"""
    return f"@{rel.as_posix()}"


def has_agents_ref(text: str | None) -> bool:
    if not text:
        return False
    target = agents_ref_line()
    return any(line.strip() == target for line in text.splitlines())


def orchestration_text(section: str) -> str:
    return section.rstrip("\n") + "\n"


def read_text_raw(path: Path) -> str:
    """按磁盘字节解码，不做 newline 归一化（T189 P2-2：保留 CRLF）。"""
    return path.read_bytes().decode("utf-8")


def detect_newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def agents_sync_text(current: str | None, scan: dict,
                     ref: str | None = None) -> str:
    """确保 AGENTS.md 只含一行编排引用；旧受管块原位替换，其余字节保留。"""
    line = ref or agents_ref_line()
    if current is None:
        return AGENT_SKELETON_HEADER + "\n" + line + "\n"
    nl = detect_newline(current)
    if has_agents_ref(current):
        # T189 P2-1：重复引用行收敛为第一处，保留各自行尾
        kept: list[str] = []
        seen = False
        for raw in current.splitlines(keepends=True):
            if raw.strip() == line:
                if seen:
                    continue
                seen = True
            kept.append(raw)
        return "".join(kept)
    if scan.get("state") == "ok":
        pre = current.split(MARK_START, 1)[0]
        post = current.split(MARK_END, 1)[1]
        result = pre + line
        if not post.startswith(("\n", "\r")):
            result += nl
        return result + post
    body = current.rstrip("\r\n")
    return body + (nl + nl if body else "") + line + nl


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def load_defaults(templates: Path | None = None) -> dict:
    path = (templates or TEMPLATES) / "project.config.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        data = {key: value for key, value in data.items() if not key.startswith("_")}
        return _deep_merge(DEFAULT_CONFIG, data)
    except (OSError, ValueError):
        return json.loads(json.dumps(DEFAULT_CONFIG))


def _scrub_hooks(cfg: dict) -> None:
    hooks = cfg.get("hooks")
    if not isinstance(hooks, dict):
        cfg["hooks"] = json.loads(json.dumps(DEFAULT_HOOKS))
        return
    paths = hooks.get("paths")
    if not isinstance(paths, dict):
        paths = {}
    paths = {key: value for key, value in paths.items()
             if key in {"topology", "projectExt"}}
    paths.setdefault("topology", DEFAULT_TOPOLOGY_REL.as_posix())
    hooks["paths"] = paths
    for key, default in (("roleExt", {}), ("customRoles", []),
                         ("gatePolicy", {"appendGates": []}), ("projectScripts", [])):
        hooks.setdefault(key, json.loads(json.dumps(default)))


def _script_relative_root(root: Path, source_dir: Path | None = None) -> str:
    source = (source_dir or SKILL_DIR).resolve()
    try:
        rel = source.relative_to(root.resolve())
    except ValueError:
        return str(source)
    return rel.as_posix()


def resolve_source(root: Path) -> Path:
    """源解析：外部技能副本优先自身目录；安装副本（项目 scripts/）用配置 skillRoot。"""
    own = SKILL_DIR
    if own != root.resolve() and (own / "SKILL.md").is_file() and (own / "scripts").is_dir():
        return own
    path = existing_config_path(root)
    if path.is_file():
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            config = {}
        raw = config.get("skillRoot") if isinstance(config, dict) else None
        if isinstance(raw, str) and raw.strip():
            candidate = Path(raw).expanduser()
            if not candidate.is_absolute():
                candidate = (root / candidate).resolve()
            if candidate.is_dir():
                return candidate
    return SKILL_DIR


def render_context(cfg: dict, root: Path | None = None) -> dict:
    ctx: dict[str, str] = {}
    for keys, name in PLACEHOLDERS:
        value: object = cfg
        for key in keys:
            value = value.get(key) if isinstance(value, dict) else None
        if name in EMPTY_FALLBACK and (value is None or value == ""):
            ctx[name] = EMPTY_FALLBACK[name]
            continue
        if isinstance(value, list):
            ctx[name] = "\n".join(f"- {item}" for item in value)
        else:
            ctx[name] = "" if value is None else str(value)
    skill_root = ctx.get("skill_root", "").rstrip("/")
    ctx["skill_root"] = skill_root
    ctx["crew_rules"] = f"{skill_root}/references/crew-rules.md" if skill_root else ""
    ctx["crew_acceptance"] = (
        f"{skill_root}/references/crew-acceptance.md" if skill_root else ""
    )
    return ctx


_SENTENCE_PUNCT = set("。；，、！？")


def _splice_list_token(text: str, token: str, value: str) -> str:
    parts: list[str] = []
    idx = 0
    for match in re.finditer(re.escape(token), text):
        line_start = text.rfind("\n", 0, match.start()) + 1
        before = text[line_start:match.start()]
        newline = text.find("\n", match.end())
        line_end = newline if newline != -1 else len(text)
        tail = text[match.end():line_end].strip()
        pre = "\n" if before.strip() else ""
        if tail and all(ch in _SENTENCE_PUNCT for ch in tail):
            post = tail
        elif tail:
            post = "\n" + tail
        else:
            post = ""
        parts.append(text[idx:match.start()])
        parts.append(pre + value + post)
        idx = line_end
    parts.append(text[idx:])
    return "".join(parts)


def apply_template(text: str, ctx: dict) -> str:
    for name, value in ctx.items():
        token = "{{" + name + "}}"
        if token not in text:
            continue
        rendered = str(value)
        if "\n" in rendered:
            text = _splice_list_token(text, token, rendered)
        else:
            text = text.replace(token, rendered)
    return text


# ---------------------------------------------------------------------------
# 锁 / 日志 / 备份
