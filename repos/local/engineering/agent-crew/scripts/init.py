#!/usr/bin/env python3
"""init.py — agent-crew v2.2 安装 / bootstrap / 受管块刷新（幂等）。

行为契约（arch-proposal-v1 §7/§8、role-path-contract、impl-plan slice C）：
- 只安装必要脚本、AGENTS 编排引用行、独立编排文件、配置、项目角色 stub、
  portfolio/CONTEXT/topology 骨架；
  不复制规则/验收/机制/plan 纪律，不安装 crew-lint，不安装第二份角色文件。
- 项目角色 stub 仅在文件缺失时生成（发现字段 + crew-role 描述符 + 最小正文）；
  已存在文件永不覆盖，`--force` 对角色一律拒绝（rc=1、零写入、零新备份）。
- 编排正文（T189）落 `docs/crew/AGENTS-orchestration.md`；AGENTS.md 只维护一行
  引用。无引用自动追加，旧受管块原位替换为引用行（幂等、保留块外字节）；
  旧标记非法：fail closed（rc=1、零写入）。
- manifest（docs/crew/manifest.json）只登记 kind:file 受管脚本
  + kind:block 独立编排文件 + roleStubs + configHash；install-log.jsonl append-only。
- 锁：<common>/crew/init.lock（crew_paths.crew_dir）；并发第二个实例 rc=2 并记 locked。
- 原子写：同目录 temp + fsync + rename；覆盖受管脚本前备份到
  <common>/crew/backups/<UTC>/ + backup-manifest.json。
- 写前备份（FB-063/A2）：常规 init 与 --refresh-block --confirm 在覆盖既有
  orchestration.json/manifest.json 前先备份（action=init-write/refresh-block，
  同 action 保留最近 5 份）；无写入路径零备份；备份失败 rc=1 中止写入不静默。
  人工回滚：`cp <crew-dir>/backups/<id>/<相对路径> <项目>/<相对路径>`
  （orchestration.json 亦可用 `upgrade.py --rollback <id>`；upgrade 不还原
  manifest；backup id 见运行输出「写前备份 →」行）。
- `--refresh-block [--confirm]` 只重渲染独立编排文件并确保 AGENTS 引用行
  （不重生项目角色；组合角色重生用 `init --yes` 或 `upgrade`）；无 --confirm rc=2
  且零写入；--confirm 后 AGENTS 块外与 orchestration.json 字节不变，
  manifest 更新 blockSha256/renderVersion/configHash。
- `--repair-agents`：剥除 AGENTS.md 残缺/重复标记后确保一行引用（非法标记的单条修复）；
  保留原文件换行风格（CRLF 不归一化）。

退出码：0 成功；1 校验/拒绝；2 待人工（pending/冲突/锁）；3 环境缺失。
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True  # 不在项目 scripts/ 留 __pycache__（doctor runtime.worktree）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from crew_paths import (CrewPathsError, crew_dir, agents_dir,  # noqa: E402
                        ensure_runtime_ignored, git_common_dir_reason)
import crew_util  # noqa: E402  # 原子写 / flock 唯一实现

try:  # dispatch 与 init 同目录安装；缺失时用内置角色表兜底
    import dispatch as dispatch_lib  # noqa: E402
except Exception:  # noqa: BLE001
    dispatch_lib = None  # type: ignore[assignment]

SKILL_DIR = Path(__file__).resolve().parent.parent
TEMPLATES = SKILL_DIR / "templates"

MARK_START = "<!-- agent-crew:orchestration:start -->"
MARK_END = "<!-- agent-crew:orchestration:end -->"
MARK_PREFIX = "<!-- agent-crew:orchestration:"
SKILL_VERSION_FALLBACK = "2.2.114"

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
    "crew-msg.py", "crew_evidence.py", "crew_taskstate.py", "crew-read.py",  # T186/T185/T187：证据校验/任务状态/统一读入口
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


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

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


def marker_scan(text: str) -> dict:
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
    own = Path(__file__).resolve().parent.parent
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
# ---------------------------------------------------------------------------

def _crew_dir(root: Path) -> Path:
    try:
        return crew_dir(root)
    except CrewPathsError as exc:
        raise InitError(f"运行时目录解析失败：{exc}") from exc


_pid_alive = crew_util.pid_alive

_lock_text_pid = crew_util.lock_text_pid

GUARD_START_HINT = (
    "提示：未检测到值守 guard（guard.lock 缺失或 pid 不活）；自动叫醒不会发生。"
    "启动：python3 scripts/crew-guard.py"
)


def guard_absent_hint(root: Path) -> str | None:
    """值守不在跑时返回提示行（FB-028）；存活/未安装/非 git 返回 None。"""
    if read_manifest(root) is None or not existing_config_path(root).is_file():
        return None
    common, _code, _detail = git_common_dir_reason(root)
    if common is None:
        return None  # 非 git 回落目录：静默
    try:
        crew = crew_dir(root)
    except CrewPathsError:
        return None
    try:
        text = (crew / "guard.lock").read_text(encoding="utf-8")
    except OSError:
        text = ""
    if text:
        pid = _lock_text_pid(text)
        if pid is not None and pid > 0 and _pid_alive(pid):
            return None
    return GUARD_START_HINT


def acquire_owner(root: Path) -> Path | None:
    """整个 init/refresh 期间的并发属主（pid 文件）；存活则拒绝，崩溃遗留可回收。"""
    crew = _crew_dir(root)
    crew.mkdir(parents=True, exist_ok=True)
    path = crew / "init.owner.json"
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            pid = None
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                pid = int(data.get("pid"))
            except (OSError, ValueError, TypeError):
                pid = None
            if pid and pid != os.getpid() and _pid_alive(pid):
                return None
            try:
                path.unlink()
            except OSError:
                return None
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"pid": os.getpid(), "startedAt": utc_now()}) + "\n")
        return path
    return None


def release_owner(path: Path | None) -> None:
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


@contextmanager
def init_lock(root: Path):
    crew = _crew_dir(root)
    crew.mkdir(parents=True, exist_ok=True)
    lock_path = crew / "init.lock"
    handle = lock_path.open("a+", encoding="utf-8")
    try:
        try:
            crew_util.flock(handle, blocking=False)
        except OSError as exc:
            raise InitLocked(str(exc)) from exc
        yield
    finally:
        if handle.closed is False:
            try:
                lock_path.unlink(missing_ok=True)  # 持锁删除：其他实例非阻塞退出
            except OSError:
                pass
        handle.close()


def append_install_log(root: Path, entry: dict) -> None:
    path = root / INSTALL_LOG_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line)
        handle.flush()
        os.fsync(handle.fileno())


def create_backup(root: Path, action: str, paths: list[Path],
                  extra: dict | None = None, keep: int = BACKUP_KEEP) -> str | None:
    existing = [path for path in paths if path.is_file()]
    if not existing:
        return None
    crew = _crew_dir(root)
    base = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_id = base
    counter = 1
    while (crew / "backups" / backup_id).exists():
        backup_id = f"{base}-{counter}"
        counter += 1
    directory = crew / "backups" / backup_id
    files: list[dict] = []
    for path in existing:
        rel = path.relative_to(root).as_posix()
        target = directory / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(path.read_bytes())
        files.append({"path": rel, "sha256": sha256_file_raw(path),
                      "size": path.stat().st_size})
    payload = {
        "schemaVersion": 1,
        "backupId": backup_id,
        "action": action,
        "createdAt": utc_now(),
        "root": str(root),
        "files": files,
    }
    if extra:
        payload.update(extra)
    atomic_write_text(directory / "backup-manifest.json",
                      json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    _prune_backups(crew, action, keep)
    return backup_id


def _prune_backups(crew: Path, action: str, keep: int) -> list[str]:
    """清理同 action 旧备份（按 backup-manifest.json 的 action 过滤），保留最近 keep 份。

    目录名含 UTC 时间戳 + 同秒 counter，字典序即时间序；无 manifest 的残留目录
    （写入中断）优先清理。keep<=0 不清理。返回被删除的 backup id。
    """
    if keep <= 0:
        return []
    base = crew / "backups"
    if not base.is_dir():
        return []
    same: list[tuple[str, bool]] = []  # (backup_id, has_manifest)
    for directory in base.iterdir():
        if not directory.is_dir():
            continue
        manifest = directory / "backup-manifest.json"
        if not manifest.is_file():
            same.append((directory.name, False))
            continue
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            same.append((directory.name, False))
            continue
        if data.get("action") == action:
            same.append((directory.name, True))
    same.sort(key=lambda item: item[0])
    removed = [backup_id for backup_id, _ in same[:-keep]] if len(same) > keep else []
    for backup_id in removed:
        shutil.rmtree(base / backup_id, ignore_errors=True)
    return removed


def read_manifest(root: Path) -> dict | None:
    path = root / MANIFEST_REL
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _backup_before_write(root: Path, action: str, paths: list[Path]) -> str | None:
    """写前备份（FB-063/A2）：IO 失败抛 OSError（调用方中止写入，不静默）。

    备份落 `<crew-dir>/backups/<UTC>/`（含 sha256 清单），同 action 保留最近
    BACKUP_KEEP 份；无既有文件（全新写入）返回 None。
    人工回滚：`cp <crew-dir>/backups/<id>/<相对路径> <项目>/<相对路径>`；
    orchestration.json 类备份亦可用 `python3 scripts/upgrade.py --rollback <id>`
    （upgrade 只还原 scripts/ 与 orchestration.json，不含 manifest）。
    """
    backup_id = create_backup(root, action, paths)
    if backup_id is not None:
        crew = _crew_dir(root)
        first_rel = next(
            (path.relative_to(root) for path in paths if path.is_file()), None)
        hint = (f"（回滚：cp {crew / 'backups' / backup_id / first_rel} "
                f"{root / first_rel}）" if first_rel is not None else "")
        print(f"{action}: 写前备份 → {backup_id}{hint}")
    return backup_id


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

def load_config(root: Path, templates: Path | None = None) -> tuple[dict, dict | None]:
    """返回合并后的配置与磁盘原值；损坏时抛 InitError（不静默覆盖）。"""
    defaults = load_defaults(templates)
    path = existing_config_path(root)
    if not path.exists():
        return defaults, None
    try:
        existing = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InitError(f"配置损坏（{path}）：{exc}；先修复或删除后重跑") from exc
    if not isinstance(existing, dict):
        raise InitError(f"配置必须是 JSON 对象：{path}")
    merged = _deep_merge(defaults, existing)
    return merged, existing


def prepare_config(root: Path, cfg: dict, existing: dict | None, skill_version: str,
                   source_dir: Path | None = None) -> dict:
    cfg = json.loads(json.dumps(cfg))
    cfg["projectName"] = cfg.get("projectName") or root.name
    cfg["projectId"] = cfg.get("projectId") or project_slug(cfg["projectName"])
    cfg["skillRoot"] = cfg.get("skillRoot") or _script_relative_root(
        root, source_dir or SKILL_DIR)
    cfg["skillVersion"] = skill_version
    roles = cfg.get("roles")
    if not isinstance(roles, dict) or not isinstance(roles.get("enabled"), list) \
            or not roles.get("enabled"):
        cfg["roles"] = json.loads(json.dumps(DEFAULT_ROLES))
    _scrub_hooks(cfg)
    return cfg


# ---------------------------------------------------------------------------
# 角色 stub / 脚本 / AGENTS
# ---------------------------------------------------------------------------

def role_spec(role: str) -> dict:
    if dispatch_lib is not None:
        spec = dispatch_lib.CORE_ROLES.get(role)
        if spec:
            return spec
    return FALLBACK_ROLES[role]


def role_stub_path(runtime: str, role: str) -> Path:
    """T249：角色文件唯一落点 `.crew/agents/<role>.md`（runtime 参数保留兼容）。"""
    _ = runtime
    return ROLE_DIR_REL / f"{role}.md"


def composed_agent_path(runtime: str, role: str) -> Path:
    """T249：不再生成 runtime 组合产物；返回旧口径路径仅供迁移/诊断引用。"""
    if runtime == "qoder":
        return Path(".qoder/agents/crew") / f"{role}.md"
    if runtime == "claude":
        return Path(".claude/agents") / f"crew-{role}.md"
    return Path(".opencode/agent") / f"crew-{role}.md"


def composed_agent_text(root: Path, runtime: str, role: str,
                        skill_root: Path | None = None) -> str:
    if dispatch_lib is None:
        raise InitError("dispatch 模块不可用，无法生成组合基础代理")
    try:
        outcome = dispatch_lib.build_compose(root, role, runtime, skill_root=skill_root)
    except Exception as exc:  # noqa: BLE001
        raise InitError(f"组合基础代理失败（{runtime}/{role}）：{exc}") from exc
    if not outcome.ok:
        raise InitError(f"组合基础代理失败（{runtime}/{role}）：{outcome.errors}")
    description = dispatch_lib.scalar(
        outcome.base_frontmatter["fields"].get("description", "")) or role
    if runtime in ("qoder", "claude"):
        descriptor = {
            "id": f"crew-{role}",
            "runtime": runtime,
            "composed": True,
            "managed": True,
            "source": outcome.report.get("baseSource"),
            "override": outcome.role_path.relative_to(root).as_posix(),
        }
        fm_lines = [
            f"name: crew-{role}",
            f"description: {json.dumps(description, ensure_ascii=False)}",
        ]
        if runtime == "claude":
            tools = dispatch_lib.parse_list(outcome.base_frontmatter, "disallowedTools")
            if tools:
                fm_lines.append(f"disallowedTools: [{', '.join(tools)}]")
        return (
            "---\n" + "\n".join(fm_lines) + "\n"
            "---\n"
            "<!-- crew-role\n"
            f"{json.dumps(descriptor, ensure_ascii=False)}\n"
            "-->\n"
            f"{outcome.composed_body}"
        )
    raw = outcome.base_frontmatter["raw"].strip()
    return f"---\n{raw}\n---\n{outcome.composed_body}"


def regenerate_composed_agents(root: Path, skill_root: Path | None = None) -> list[dict]:
    """T249：角色组合改在 dispatch 内存完成，不再写 runtime 目录组合产物。"""
    _ = (root, skill_root)
    return []


LEGACY_ROLE_GLOBS = (
    ".qoder/agents/crew/*.md",
    ".qoder/agents/*.md",
    ".qoder/agents/custom/*.md",
    ".opencode/agent/crew-*.md",
    ".opencode/agent/*.md",
    ".claude/agents/crew-*.md",
    ".claude/agents/*.md",
)


def legacy_role_files(root: Path) -> list[str]:
    """旧布局 runtime 目录角色文件（`.qoder/agents` 等）相对路径清单。"""
    found: set[str] = set()
    for pattern in LEGACY_ROLE_GLOBS:
        for path in root.glob(pattern):
            if path.is_file():
                found.add(path.relative_to(root).as_posix())
    return sorted(found)


def _legacy_overlay_body(root: Path, role: str) -> str:
    """从旧 runtime stub 提取项目扩展正文（迁移到 `.crew/agents` 时不丢项目增量）。"""
    candidates = (
        Path(".claude/agents") / f"{role}.md",
        Path(".qoder/agents") / f"{role}.md",
        Path(".opencode/agent") / f"{role}.md",
    )
    for rel in candidates:
        path = root / rel
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if "-->" not in text:
            continue
        body = text.split("-->\n", 1)[1].strip() if "-->\n" in text else ""
        if not body:
            continue
        lines = []
        for line in body.splitlines():
            stripped = line.strip()
            if stripped.startswith("# "):
                continue
            if "只在此追加项目自有指令" in stripped:
                continue
            lines.append(line)
        cleaned = "\n".join(lines).strip()
        if cleaned:
            return cleaned + "\n"
    return ""


def migrate_legacy_roles(root: Path) -> list[str]:
    """T249：补齐/迁移 `.crew/agents/<role>.md` 并清理旧 runtime 角色文件。

    返回清理掉的旧角色文件相对路径（调用方写日志/证据）。不删除 runtime 非角色配置。
    """
    removed: list[str] = []
    for role in ROLE_ORDER:
        target = root / role_stub_path("", role)
        if not target.is_file():
            overlay = _legacy_overlay_body(root, role)
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(target, role_stub_content("", role, overlay=overlay))
    for rel in legacy_role_files(root):
        path = root / rel
        try:
            path.unlink()
            removed.append(rel)
        except OSError:
            pass
    for directory in (Path(".qoder/agents/crew"), Path(".qoder/agents/custom"),
                      Path(".qoder/agents"), Path(".claude/agents"),
                      Path(".opencode/agent")):
        path = root / directory
        try:
            if path.is_dir() and not any(path.iterdir()):
                path.rmdir()
        except OSError:
            pass
    return removed


def migrate_legacy_runtime(root: Path) -> list[str]:
    """旧 `<git-common-dir>/crew` → `.crew/runtime`（保留 runtime 非角色数据）。"""
    import shutil
    old = root / ".git" / "crew"
    if not old.is_dir():
        return []
    try:
        new = crew_dir(root)
    except CrewPathsError:
        return []
    if old.resolve() == new.resolve():
        return []
    moved: list[str] = []
    new.mkdir(parents=True, exist_ok=True)
    for item in sorted(old.iterdir()):
        dest = new / item.name
        if dest.exists():
            continue
        try:
            shutil.move(str(item), str(dest))
            moved.append(item.name)
        except OSError:
            continue
    try:
        if old.is_dir() and not any(old.iterdir()):
            old.rmdir()
    except OSError:
        pass
    return moved


def migrate_legacy_config(root: Path) -> bool:
    """旧 `.planning/orchestration.json` → `.crew/orchestration.json`（成功后删旧文件）。"""
    legacy = root / LEGACY_CONFIG_REL
    new = root / CONFIG_REL
    if not legacy.is_file() or new.is_file():
        return False
    new.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(new, legacy.read_text(encoding="utf-8"))
    try:
        legacy.unlink()
    except OSError:
        pass
    return True

def sync_orchestration(root: Path, source_dir: Path,
                       skill_version: str) -> list[Item]:
    """upgrade 已持锁时调用：刷新独立编排文件并确保 AGENTS 引用行（T189）。"""
    templates = source_dir / "templates"
    cfg, existing = load_config(root, templates)
    cfg = prepare_config(root, cfg, existing, skill_version, source_dir=source_dir)
    ctx = render_context(cfg, root)
    section = render_agents_section(templates, ctx)
    agents_path = root / "AGENTS.md"
    current = (read_text_raw(agents_path)
               if agents_path.is_file() else None)
    scan = marker_scan(current) if current is not None else {
        "state": "missing", "body": "", "errors": []}
    if scan["state"] == "invalid":
        raise InitError("AGENTS.md 标记非法，拒绝写入：" + "；".join(scan["errors"])
                        + "；单条修复：python3 scripts/init.py --repair-agents")
    items: list[Item] = []
    target = root / ORCHESTRATION_REL
    text = orchestration_text(section)
    if not target.is_file() or target.read_text(encoding="utf-8") != text:
        items.append(Item(ORCHESTRATION_REL, "新建" if not target.is_file() else "覆盖",
                          "受管编排文件"))
        atomic_write_text(target, text, mode=0o644)
    new_agents = agents_sync_text(current, scan)
    if new_agents != current:
        items.append(Item(Path("AGENTS.md"),
                          "新建" if current is None else "覆盖", "编排引用行"))
        atomic_write_text(agents_path, new_agents)
    try:
        (root / PENDING_REL).unlink(missing_ok=True)
    except OSError:
        pass
    return items


def role_stub_content(runtime: str, role: str, overlay: str = "") -> str:
    """生成 `.crew/agents/<role>.md` 唯一项目角色文件（runtime 无关）。"""
    _ = runtime
    spec = role_spec(role)
    title = ROLE_TITLES[role]
    rel = role_stub_path("", role).as_posix()
    descriptor = {
        "id": role,
        "extends": f"skill:{role}",
        "managed": False,
        "capabilities": list(spec["capabilities"]),
        "gates": [],
        "lifecycle": spec["lifecycle"],
        "prompt": rel,
    }
    description = (
        f"{title}（项目角色 {role}：技能基类 + 项目扩展，正文只写项目增量）"
    )
    frontmatter = (
        "---\n"
        f"name: {role}\n"
        f"description: {description}\n"
        "---\n"
    )
    body = (
        "<!-- crew-role\n"
        + json.dumps(descriptor, ensure_ascii=False)
        + "\n-->\n"
        f"# {title}\n\n"
        "项目角色唯一真源 `.crew/agents/<role>.md`：只在此追加项目增量；"
        "基类与扩展规范见技能 `references/role-extension.md`，"
        "完整角色装配用 `python3 scripts/crew-read.py role "
        f"{role}`（基类 + 本扩展）。\n"
    )
    if overlay.strip():
        body += "\n" + overlay.strip() + "\n"
    return frontmatter + body

def script_source(name: str, source_dir: Path | None = None) -> Path:
    return (source_dir or SKILL_DIR) / "scripts" / name


def script_source_mismatch_details(root: Path, source_dir: Path) -> list[dict]:
    """受管脚本磁盘内容与安装源不一致的明细（T211：漂移必须可定位）。

    每项含 path / expected（源 sha256_text）/ actual（项目 sha256_text），
    供 init --check 直接输出修复所需证据；比较口径与 manifest 一致
    （sha256_text：CRLF 归一化 + 补尾换行），仅换行差异不误报。
    """
    rows: list[dict] = []
    for name in SCRIPT_MANIFEST:
        rel = Path("scripts") / name
        project = root / rel
        source = (source_dir or SKILL_DIR) / rel
        if not project.is_file() or not source.is_file():
            continue
        try:
            project_text = project.read_text(encoding="utf-8")
            source_text = source.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        actual = sha256_text(project_text)
        expected = sha256_text(source_text)
        if actual != expected:
            rows.append({"path": rel.as_posix(),
                         "expected": "sha256:" + expected,
                         "actual": "sha256:" + actual})
    return rows


def script_source_mismatches(root: Path, source_dir: Path) -> list[str]:
    """受管脚本磁盘内容与安装源不一致的相对路径（T33 假绿防护）。

    只比较两侧都存在的受管脚本：项目缺失（init 会新建）或源缺失（不可判定）
    不计入；upgrade 复制后复核复用本函数。
    """
    return [row["path"] for row in script_source_mismatch_details(root, source_dir)]


def source_mismatch_problem(details: list[dict], manifest_version: str,
                            skill_version: str) -> str:
    """init --check 的漂移失败消息：path/期望/实际 hash + 单条修复命令。"""
    shown = "；".join(
        f"{row['path']} 期望 {row['expected']} 实际 {row['actual']}"
        for row in details[:10])
    more = f"；另有 {len(details) - 10} 项" if len(details) > 10 else ""
    version_note = (
        f"manifest 版本 {manifest_version}→{skill_version}；"
        if manifest_version != skill_version else "")
    return (
        f"受管脚本与安装源不一致（{len(details)} 项）：{shown}{more}；"
        f"{version_note}"
        "修复：python3 scripts/upgrade.py --apply --confirm，"
        "再重跑 python3 scripts/init.py --check")


def render_agents_section(templates: Path, ctx: dict) -> str:
    path = templates / "AGENTS-编排节.md"
    if not path.exists():
        raise InitError(f"未找到模板 {path}")
    raw = apply_template(path.read_text(encoding="utf-8"), ctx)
    body = strip_marker_lines(raw).strip("\n")
    if not body:
        raise InitError("AGENTS 编排节渲染为空")
    section = f"{MARK_START}\n{body}\n{MARK_END}"
    return section


def rendered_agents_block_body(root: Path, templates: Path, skill_version: str,
                               source_dir: Path) -> str | None:
    """按当前技能模板 + 项目配置渲染 AGENTS 受管块体（T35 模板漂移检查）。

    返回 None 表示不可判定（配置/技能源/模板不可读、skillRoot 无法解析）：
    调用方按 skip 处理，不误报。渲染口径与 --refresh-block 一致。
    """
    try:
        cfg, _ = load_config(root, templates)
        cfg = prepare_config(root, cfg, None, skill_version, source_dir=source_dir)
        raw_root = cfg.get("skillRoot")
        if not isinstance(raw_root, str) or not raw_root.strip():
            return None
        skill_path = Path(raw_root).expanduser()
        if not skill_path.is_absolute():
            skill_path = (root / skill_path).resolve()
        render_templates = skill_path / "templates"
        if not (render_templates / "AGENTS-编排节.md").is_file():
            return None
        scan = marker_scan(render_agents_section(render_templates, render_context(cfg, root)))
        return scan["body"] if scan["state"] == "ok" else None
    except (InitError, OSError, RuntimeError, UnicodeDecodeError):
        return None


def agents_ref_hint() -> str:
    """引用缺失/待迁移时给单条可执行命令（T189 零手动）。"""
    return (
        "AGENTS.md 未接入编排引用。单条修复：python3 scripts/init.py --yes"
        f"（自动追加引用行，编排正文落到 {ORCHESTRATION_REL.as_posix()}）"
    )


def repair_agents(root: Path) -> int:
    """T189 P1-1：剥除残缺/重复 marker，再确保一行编排引用（单条命令）。"""
    agents_path = root / "AGENTS.md"
    if not agents_path.is_file():
        print("repair-agents: AGENTS.md 不存在；先跑 init", file=sys.stderr)
        return 2
    try:
        with init_lock(root):
            raw = read_text_raw(agents_path)
            stripped = "".join(
                line for line in raw.splitlines(keepends=True)
                if not line.strip().startswith(MARK_PREFIX))
            scan = marker_scan(stripped)
            if scan["state"] == "invalid":
                print("repair-agents: 剥除 marker 后仍非法："
                      + "；".join(scan["errors"]), file=sys.stderr)
                return 1
            new_text = agents_sync_text(stripped, scan)
            if new_text == raw:
                print("repair-agents: 无需修复（无残缺/重复标记且引用已就绪）")
                return 0
            backup_id = _backup_before_write(root, "repair-agents", [agents_path])
            atomic_write_text(agents_path, new_text)
            append_install_log(root, {
                "ts": utc_now(), "action": "repair-agents",
                "operator": os.environ.get("USER") or "unknown",
                "root": str(root), "backupId": backup_id, "result": "ok",
                "files": [{"path": "AGENTS.md", "status": "repaired"}],
            })
    except InitLocked:
        print("repair-agents: 另一个 init/upgrade 正在运行（locked）", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"repair-agents: 写前备份失败，中止写入：{exc}", file=sys.stderr)
        return 1
    print("repair-agents: 已剥除非法标记并确保编排引用行")
    return 0


# ---------------------------------------------------------------------------
# 检测
# ---------------------------------------------------------------------------

def detect(root: Path, report: Report) -> None:
    if sys.version_info < (3, 10):
        report.warnings.append("python3 版本过低：需要 ≥3.10。")
    probe = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], cwd=root,
        capture_output=True, text=True, check=False,
    )
    if probe.returncode != 0:
        report.warnings.append(
            "非 git 仓：运行时状态落 <root>/.crew；worktree-watch/agent-watch 监听不可用。"
        )


def git_ignored_path(root: Path, rel: str) -> bool:
    """rel 被 .gitignore 忽略时为 True；非 git 仓/无 git 可用时按未忽略处理。"""
    try:
        probe = subprocess.run(
            ["git", "-C", str(root), "check-ignore", "-q", "--", rel],
            capture_output=True, timeout=30, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return probe.returncode == 0


def forbidden_copies(root: Path, skill_root: str) -> list[str]:
    skill_path = Path(skill_root)
    if not skill_path.is_absolute():
        skill_path = (root / skill_path).resolve()
    copies: list[str] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if rel.startswith((".git/", ".planning/")):
            continue
        if rel.startswith(crew_util.PROJECT_SKILLS_PREFIXES):
            continue  # 项目级 skills 由安装器管理，不判技能源副本（与 doctor 同口径）
        if any(part in crew_util.THIRD_PARTY_DIRS for part in Path(rel).parts):
            continue
        try:
            path.resolve().relative_to(skill_path)
            continue
        except ValueError:
            pass
        if path.name in crew_util.SOURCE_COPY_BASENAMES and not git_ignored_path(root, rel):
            copies.append(rel)
    return sorted(set(copies))


# ---------------------------------------------------------------------------
# --refresh-block
# ---------------------------------------------------------------------------

def _refresh_block_hash_only(root: Path, manifest: dict, actual_hash: str,
                            skill_version: str) -> int:
    try:
        with init_lock(root):
            backup_id = _backup_before_write(root, "refresh-block",
                                             [root / MANIFEST_REL])
            manifest["configHash"] = actual_hash
            atomic_write_text(root / MANIFEST_REL,
                              json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        append_install_log(root, {
            "ts": utc_now(),
            "action": "refresh-block",
            "operator": os.environ.get("USER") or "unknown",
            "projectId": manifest.get("projectId"),
            "skillVersion": skill_version,
            "configHash": actual_hash,
            "backupId": backup_id,
            "root": str(root),
            "result": "ok",
            "files": [],
            "conflicts": [],
            "next": "",
        })
    except InitLocked:
        print("refresh-block: 另一个 init/upgrade 正在运行（locked）", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"refresh-block: 写前备份失败，中止写入：{exc}", file=sys.stderr)
        return 1
    print("refresh-block: 编排文件与引用已是最新；已重算 manifest configHash")
    return 0


def _refresh_block_write(root: Path, manifest: dict, section: str,
                         skill_version: str) -> int:
    orchestration = orchestration_text(section)
    agents_path = root / "AGENTS.md"
    try:
        with init_lock(root):
            current = read_text_raw(agents_path)
            scan = marker_scan(current)
            if scan["state"] == "invalid":
                print("refresh-block: 锁内复检 AGENTS 标记失败", file=sys.stderr)
                return 1
            backup_id = _backup_before_write(
                root, "refresh-block",
                [root / MANIFEST_REL, root / ORCHESTRATION_REL, agents_path])
            atomic_write_text(root / ORCHESTRATION_REL, orchestration, mode=0o644)
            new_agents = agents_sync_text(current, scan)
            if new_agents != current:
                atomic_write_text(agents_path, new_agents)
            body = marker_scan(orchestration)["body"]
            config_on_disk = json.loads(existing_config_path(root).read_text(encoding="utf-8"))
            entries = [entry for entry in manifest.get("entries", [])
                       if isinstance(entry, dict)]
            entries = [entry for entry in entries
                       if not (entry.get("kind") == "block"
                               and entry.get("path") == "AGENTS.md")]
            block_entries = [entry for entry in entries if entry.get("kind") == "block"]
            payload = {
                "kind": "block", "path": ORCHESTRATION_REL.as_posix(),
                "marker": "agent-crew:orchestration",
                "blockSha256": sha256_text(body),
                "renderVersion": skill_version,
            }
            if block_entries:
                block_entries[0].update(payload)
            else:
                entries.append(payload)
            manifest["entries"] = entries
            manifest["configHash"] = config_hash(config_on_disk)
            manifest["skillVersion"] = skill_version
            atomic_write_text(root / MANIFEST_REL,
                              json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
            append_install_log(root, {
                "ts": utc_now(),
                "action": "refresh-block",
                "operator": os.environ.get("USER") or "unknown",
                "projectId": manifest.get("projectId"),
                "skillVersion": skill_version,
                "configHash": manifest["configHash"],
                "backupId": backup_id,
                "root": str(root),
                "result": "ok",
                "files": [{
                    "path": ORCHESTRATION_REL.as_posix(), "kind": "block",
                    "status": "refreshed",
                    "beforeSha": sha256_text(scan["body"]) if scan["body"] else "",
                    "afterSha": sha256_bytes(body.encode("utf-8")),
                }],
                "conflicts": [],
                "next": "",
            })
    except InitLocked:
        print("refresh-block: 另一个 init/upgrade 正在运行（locked）", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"refresh-block: 写前备份失败，中止写入：{exc}", file=sys.stderr)
        return 1
    print("refresh-block: 已重渲染独立编排文件并确保 AGENTS 引用行")
    return 0


def _render_refresh_section(root: Path, templates: Path,
                            skill_version: str) -> str:
    cfg, _ = load_config(root, templates)
    cfg = prepare_config(root, cfg, None, skill_version,
                         source_dir=resolve_source(root))
    if not cfg.get("skillRoot"):
        raise InitError("配置缺 skillRoot")
    return render_agents_section(templates, render_context(cfg, root))


def refresh_block(root: Path, templates: Path, skill_version: str, confirm: bool) -> int:
    agents_path = root / "AGENTS.md"
    if not agents_path.is_file():
        print("refresh-block: AGENTS.md 不存在；先跑 init", file=sys.stderr)
        return 2
    manifest = read_manifest(root)
    if manifest is None:
        print("refresh-block: 缺少 manifest；先跑 init", file=sys.stderr)
        return 1
    current = read_text_raw(agents_path)
    scan = marker_scan(current)
    if scan["state"] == "invalid":
        print("refresh-block: 标记非法，拒绝写入：" + "；".join(scan["errors"])
              + "；单条修复：python3 scripts/init.py --repair-agents", file=sys.stderr)
        return 1
    try:
        section = _render_refresh_section(root, templates, skill_version)
    except InitError as exc:
        print(f"refresh-block: {exc}", file=sys.stderr)
        return 1
    new_body = marker_scan(section)["body"]
    rendered = orchestration_text(section)
    orch_path = root / ORCHESTRATION_REL
    old_text = orch_path.read_text(encoding="utf-8") if orch_path.is_file() else ""
    old_scan = marker_scan(old_text) if old_text else {"state": "missing", "body": ""}
    if old_scan["state"] == "invalid":
        print("refresh-block: 编排文件标记非法，拒绝写入："
              + "；".join(old_scan["errors"]), file=sys.stderr)
        return 1
    needs_ref = not has_agents_ref(current)
    needs_migrate = scan["state"] == "ok"
    file_changed = old_text != rendered
    if not (file_changed or needs_ref or needs_migrate):
        # 未变仍重算 manifest configHash（FB-048）
        config_on_disk = json.loads(existing_config_path(root).read_text(encoding="utf-8"))
        actual_hash = config_hash(config_on_disk)
        if manifest.get("configHash") == actual_hash:
            print("refresh-block: 编排文件与引用已是最新，无需重渲染")
            return 0
        return _refresh_block_hash_only(root, manifest, actual_hash, skill_version)
    if not confirm:
        print("refresh-block: 检测到编排文件/引用变化（未写入）。"
              "确认后重跑 --refresh-block --confirm。")
        if old_scan["state"] == "ok":
            import difflib
            diff = difflib.unified_diff(
                old_scan["body"].splitlines(), new_body.splitlines(),
                fromfile=f"{ORCHESTRATION_REL.as_posix()}#current",
                tofile=f"{ORCHESTRATION_REL.as_posix()}#rendered", lineterm="",
            )
            for line in list(diff)[:80]:
                print(line)
        return 2
    # T33 假绿防护：旧脚本 + 新技能源时拒绝改 manifest 版本（写入前判定）
    source_mismatches = script_source_mismatches(root, resolve_source(root))
    manifest_version = str(manifest.get("skillVersion") or "")
    if source_mismatches and manifest_version != skill_version:
        print(
            "错误：refresh-block 拒绝写入：受管脚本与安装源不一致"
            f"（{len(source_mismatches)} 项，如 {'、'.join(source_mismatches[:3])}）；"
            f"manifest 版本 {manifest_version}→{skill_version}。"
            "请先运行 python3 scripts/upgrade.py --apply --confirm，再重跑 --refresh-block。"
            "本次零写入。",
            file=sys.stderr,
        )
        return 1
    if source_mismatches:
        print("[警告] 受管脚本与安装源存在本地差异"
              f"（{len(source_mismatches)} 项，如 {'、'.join(source_mismatches[:3])}）；"
              "请确认是否需要 upgrade 对齐")
    return _refresh_block_write(root, manifest, section, skill_version)

def _check_manifest_entries(root: Path, manifest: dict,
                            expected_block_body: str | None) -> dict:
    problems: list[str] = []
    stale: list[str] = []
    ok = 0
    template_drift = False
    pending_state = False

    def check_file_entry(entry: dict) -> None:
        nonlocal ok
        rel = str(entry.get("path") or "")
        path = root / rel
        if not path.is_file():
            problems.append(f"缺失 {rel}")
            return
        if sha256_text_file_matches(path, entry.get("sha256")):
            ok += 1
        else:
            stale.append(rel)

    entries = manifest.get("entries")
    if not isinstance(entries, list):
        problems.append("manifest entries 非法")
        entries = []
    for entry in entries:
        if not isinstance(entry, dict):
            problems.append("manifest entry 非对象")
            continue
        if entry.get("kind") == "file":
            check_file_entry(entry)
        elif entry.get("kind") == "block":
            rel = str(entry.get("path") or "AGENTS.md")
            path = root / rel
            text = path.read_text(encoding="utf-8") if path.is_file() else ""
            scan = marker_scan(text) if text else {"state": "pending", "body": ""}
            if scan["state"] == "pending":
                pending_state = True
            elif scan["state"] == "invalid":
                problems.append("AGENTS.md 标记非法：" + "；".join(scan["errors"]))
            elif sha256_text(scan["body"]) != str(
                    entry.get("blockSha256") or "").removeprefix("sha256:"):
                stale.append(f"{rel}#block")
            elif expected_block_body is not None and scan["body"] != expected_block_body:
                stale.append(f"{rel}#block(template-drift)")
                template_drift = True
            else:
                ok += 1
    return {"problems": problems, "stale": stale, "ok": ok,
            "template_drift": template_drift, "pending_state": pending_state}


def _check_agents_ref(root: Path) -> dict:
    """T189：只看 AGENTS.md 引用行 + 独立编排文件是否已接/合法。"""
    agents_path = root / "AGENTS.md"
    if not agents_path.is_file():
        return {"pending_state": True}
    text = read_text_raw(agents_path)
    scan = marker_scan(text)
    if scan["state"] == "invalid":
        return {"problems": ["AGENTS.md 标记非法：" + "；".join(scan["errors"])]}
    if not has_agents_ref(text):
        # 旧受管块兼容：仍在 AGENTS.md 时视为已接入；下次 init/upgrade 迁移
        if scan["state"] == "ok":
            return {}
        return {"pending_state": True}
    orch = root / ORCHESTRATION_REL
    if not orch.is_file():
        return {"pending_state": True}
    oscan = marker_scan(orch.read_text(encoding="utf-8"))
    if oscan["state"] == "invalid":
        return {"problems": ["编排文件标记非法：" + "；".join(oscan["errors"])]}
    if oscan["state"] != "ok":
        return {"pending_state": True}
    return {}


def _check_config_state(root: Path, config_path: Path, manifest: dict,
                        skill_version: str) -> tuple[list[str], list[str], dict]:
    problems: list[str] = []
    stale: list[str] = []
    try:
        config_on_disk = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        problems.append(f"配置损坏：{exc}")
        config_on_disk = {}
    config_hash_stored = manifest.get("configHash")
    if config_hash_stored and config_hash(config_on_disk) != str(
            config_hash_stored).removeprefix("sha256:"):
        stale.append(f"{CONFIG_REL.as_posix()}#configHash")
    config_version = config_on_disk.get("skillVersion")
    if config_version != skill_version:
        stale.append(f"{CONFIG_REL.as_posix()}#skillVersion({config_version}→{skill_version})")
    return problems, stale, config_on_disk


def _check_hints(root: Path, config_on_disk: dict, template_drift: bool) -> list[str]:
    hints: list[str] = []
    if template_drift:
        hints.append(
            "独立编排文件与当前技能模板渲染不一致（技能模板已升级或渲染配置已变更）；"
            "下一步：python3 scripts/init.py --refresh-block --confirm 重渲染编排文件")
    skill_root_raw = config_on_disk.get("skillRoot")
    if isinstance(skill_root_raw, str) and skill_root_raw.strip():
        try:
            skill_root_path: Path | None = Path(skill_root_raw).expanduser()
        except RuntimeError:
            skill_root_path = None  # 无法展开 ~user：跳过该提示，其余检查照常
        if skill_root_path is not None:
            if not skill_root_path.is_absolute():
                skill_root_path = root / skill_root_path
            if not skill_root_path.is_dir():
                hints.append(
                    f"skillRoot 不存在或不可读：{skill_root_path}；"
                    "下一步：修正 .crew/orchestration.json 的 skillRoot "
                    "指向实际存在的技能目录（绝对路径或项目相对路径）")
            else:
                worktree = linked_worktree_root(skill_root_path)
                if worktree is not None and not is_inside(skill_root_path, root):
                    hints.append(
                        f"skillRoot 指向开发 worktree：{worktree}"
                        "（源随开发分支漂移，安装版本易失配）；"
                        "下一步：将 skillRoot 改指稳定分发副本（如 skills/engineering/agent-crew "
                        "指向 repos/local 实体）")
    return hints


def _check_role_stubs(root: Path, manifest: dict) -> tuple[list[str], list[str], int]:
    problems: list[str] = []
    modified: list[str] = []
    ok = 0
    stubs = (manifest.get("roleStubs")
             if isinstance(manifest.get("roleStubs"), list) else [])
    for stub in stubs:
        if not isinstance(stub, dict) or not stub.get("path"):
            continue
        path = root / str(stub["path"])
        if not path.is_file():
            problems.append(f"缺失 {stub['path']}")
        elif stub.get("sha256") and sha256_file_raw(path) != str(
                stub["sha256"]).removeprefix("sha256:"):
            modified.append(str(stub["path"]))
        else:
            ok += 1
    return problems, modified, ok


def _check_composed_agents(root: Path, manifest: dict) -> tuple[list[str], list[str], int]:
    problems: list[str] = []
    stale: list[str] = []
    ok = 0
    items = (manifest.get("composedAgents")
             if isinstance(manifest.get("composedAgents"), list) else [])
    for item in items:
        if not isinstance(item, dict) or not item.get("path"):
            continue
        rel = str(item["path"])
        path = root / rel
        if not path.is_file():
            problems.append(f"缺失组合基础代理 {rel}")
            continue
        if item.get("sha256") and sha256_text(
                path.read_text(encoding="utf-8")) != str(
                    item["sha256"]).removeprefix("sha256:"):
            stale.append(rel)
            continue
        try:
            expected = composed_agent_text(root, str(item.get("runtime") or ""),
                                           str(item.get("role") or ""))
        except InitError as exc:
            problems.append(str(exc))
            continue
        if sha256_text(expected) != sha256_text(path.read_text(encoding="utf-8")):
            stale.append(f"{rel}#composedStale")
        else:
            ok += 1
    return problems, stale, ok


def _check_forbidden_copies(root: Path, templates: Path, source_dir: Path,
                            skill_version: str) -> list[str]:
    try:
        cfg, _ = load_config(root, templates)
        cfg = prepare_config(root, cfg, None, skill_version, source_dir=source_dir)
        copies = forbidden_copies(root, str(cfg.get("skillRoot") or ""))
        if copies:
            return ["项目内出现规则/技能源副本：" + ", ".join(copies)]
    except InitError as exc:
        return [str(exc)]
    return []


def _print_check_results(problems: list[str], stale: list[str],
                         modified: list[str], hints: list[str], ok: int) -> None:
    for rel in sorted(set(problems)):
        print(f"[缺失/失败] {rel}")
    for rel in sorted(set(stale)):
        print(f"[过期] {rel}")
    for rel in sorted(set(modified)):
        print(f"[项目修改] {rel}（不判漂移）")
    for hint in hints:
        print(f"[风险提示] {hint}")
    print(f"检查结果：{ok} 项一致，{len(set(problems))} 项失败，"
          f"{len(set(stale))} 项过期，{len(set(modified))} 项项目修改。")


def run_check(root: Path, templates: Path, skill_version: str) -> int:
    config_path = existing_config_path(root)
    agents_path = root / "AGENTS.md"
    if not config_path.is_file():
        state = "pending" if agents_path.is_file() else "missing"
        print(f"未安装（{state}）：缺少 {CONFIG_REL.as_posix()}")
        return 2
    manifest = read_manifest(root)
    if manifest is None:
        print(f"未安装：缺少 {MANIFEST_REL.as_posix()}")
        return 2
    source_dir = resolve_source(root)
    source_mismatches = script_source_mismatches(root, source_dir)
    expected_block_body = rendered_agents_block_body(
        root, templates, skill_version, source_dir)
    manifest_version = str(manifest.get("skillVersion") or "")
    problems: list[str] = []
    stale: list[str] = []
    modified: list[str] = []
    # T211：漂移不再只是风险提示——版本号一致也必须判失败（版本一致 ≠ 文件一致）
    if source_mismatches:
        problems.append(source_mismatch_problem(
            script_source_mismatch_details(root, source_dir),
            manifest_version, skill_version))
    entries_state = _check_manifest_entries(root, manifest, expected_block_body)
    problems.extend(entries_state["problems"])
    stale.extend(entries_state["stale"])
    ok = entries_state["ok"]
    template_drift = entries_state["template_drift"]
    pending_state = entries_state["pending_state"]
    marker = _check_agents_ref(root)
    pending_state = pending_state or marker.get("pending_state", False)
    problems.extend(marker.get("problems", []))
    cfg_problems, cfg_stale, config_on_disk = _check_config_state(
        root, config_path, manifest, skill_version)
    problems.extend(cfg_problems)
    stale.extend(cfg_stale)
    hints = _check_hints(root, config_on_disk, template_drift)
    stub_problems, stub_modified, stub_ok = _check_role_stubs(root, manifest)
    problems.extend(stub_problems)
    modified.extend(stub_modified)
    ok += stub_ok
    comp_problems, comp_stale, comp_ok = _check_composed_agents(root, manifest)
    problems.extend(comp_problems)
    stale.extend(comp_stale)
    ok += comp_ok
    problems.extend(_check_forbidden_copies(root, templates, source_dir, skill_version))
    legacy_roles = legacy_role_files(root)
    if legacy_roles:
        problems.append(
            "旧 runtime 角色文件残留（T249 单一真源）："
            + "、".join(legacy_roles[:5])
            + f"（共 {len(legacy_roles)} 个）；迁移：python3 scripts/init.py --yes"
        )
    if (root / LEGACY_CONFIG_REL).is_file():
        hints.append(
            f"配置仍在旧路径 {LEGACY_CONFIG_REL.as_posix()}；"
            f"迁移：python3 scripts/init.py --yes（写入 {CONFIG_REL.as_posix()} 并移除旧文件）"
        )
    _print_check_results(problems, stale, modified, hints, ok)
    hint = guard_absent_hint(root)
    if hint:
        print(hint)
    # 优先级：真实校验问题 > AGENTS pending > 仅漂移 > 一致。
    if problems:
        return 1
    if pending_state:
        print(agents_ref_hint())
        return 2
    if stale:
        return 1
    return 0

def sha256_text_file_matches(path: Path, stored: str | None) -> bool:
    if not stored:
        return False
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return False
    return sha256_text(text) == str(stored).removeprefix("sha256:")


# ---------------------------------------------------------------------------
# --only-failed 记录
# ---------------------------------------------------------------------------

def init_report_path(root: Path) -> Path:
    try:
        return _crew_dir(root) / "init-report.json"
    except InitError:
        return root / ".planning" / ".agent-crew-init.json"


def read_init_report(root: Path) -> list[str] | None:
    path = init_report_path(root)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InitError(f"上次 init 记录损坏：{exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("failed"), list):
        raise InitError(f"上次 init 记录损坏：{path}")
    return [entry if isinstance(entry, str) else entry.get("path")
            for entry in data["failed"]
            if isinstance(entry, str) or isinstance(entry, dict)]


def write_init_report(root: Path, failed: list[Item]) -> None:
    path = init_report_path(root)
    payload = [{"path": item.target.as_posix(), "status": item.status, "note": item.note}
               for item in failed]
    if not payload:
        if path.exists():
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps({"version": 1, "updatedAt": utc_now(),
                                        "failed": payload}, ensure_ascii=False, indent=2) + "\n")


# ---------------------------------------------------------------------------
# init 主流程
# ---------------------------------------------------------------------------

def _portfolio_rel(root: Path, cfg: dict) -> Path:
    configured = Path(str(cfg.get("portfolioDir") or ".planning/portfolio"))
    pattern = str(cfg.get("portfolioMatch") or "*portfolio*")
    planning = root / ".planning"
    if planning.is_dir():
        matches = sorted(p for p in planning.iterdir()
                         if p.is_dir() and fnmatch.fnmatch(p.name, pattern))
        if matches and configured not in [p.relative_to(root) for p in matches]:
            return matches[0].relative_to(root)
    return configured


def _generate_skeletons(root: Path, templates: Path, cfg: dict, ctx: dict) -> dict[Path, str]:
    products: dict[Path, str] = {}
    portfolio = _portfolio_rel(root, cfg)
    plan_tpl = templates / PORTFOLIO_PLAN_TEMPLATE
    if plan_tpl.exists():
        products[portfolio / "task_plan.md"] = apply_template(
            plan_tpl.read_text(encoding="utf-8"), ctx)
    products[portfolio / "findings.md"] = FINDINGS_SKELETON
    products[portfolio / "progress.md"] = PROGRESS_SKELETON
    feedback_tpl = templates / "project" / "portfolio-feedback.md"
    if feedback_tpl.exists():
        products[portfolio / "feedback.md"] = feedback_tpl.read_text(encoding="utf-8")
    process_index_tpl = templates / "project" / "process-index.md"
    if process_index_tpl.exists():
        products[portfolio / "process-index.md"] = apply_template(
            process_index_tpl.read_text(encoding="utf-8"), ctx)
    context_tpl = templates / "CONTEXT-骨架.md"
    if context_tpl.exists():
        products[Path("CONTEXT.md")] = apply_template(
            context_tpl.read_text(encoding="utf-8"), ctx)
    topology_rel = Path(str((cfg.get("hooks") or {}).get("paths", {}).get("topology")
                            or DEFAULT_TOPOLOGY_REL))
    topology_tpl = templates / "project" / "topology.md"
    if topology_tpl.exists():
        # 红线与授权唯一落点是独立编排文件；topology 只留指针，避免跨文档重复句
        topology_ctx = dict(ctx)
        topology_ctx["red_lines"] = (
            "项目红线与授权以 `docs/crew/AGENTS-orchestration.md` 为准（唯一落点）。")
        products[topology_rel] = apply_template(
            topology_tpl.read_text(encoding="utf-8"), topology_ctx)
    playbooks_readme = templates / "project" / "playbooks-README.md"
    if playbooks_readme.exists():
        products[Path(".planning/playbooks/README.md")] = apply_template(
            playbooks_readme.read_text(encoding="utf-8"), ctx)
    project_ext_rel = Path(str((cfg.get("hooks") or {}).get("paths", {}).get("projectExt")
                              or "docs/crew/project-ext"))
    project_ext_tpl = templates / "project" / "project-ext.md"
    if project_ext_tpl.exists():
        products[project_ext_rel / "project-ext.md"] = apply_template(
            project_ext_tpl.read_text(encoding="utf-8"), ctx)
    return products


def run_apply(root: Path, source_dir: Path, templates: Path, skill_version: str,
              force: bool, only: set[Path] | None, dry_run: bool) -> int:
    owner = None if dry_run else acquire_owner(root)
    if not dry_run and owner is None:
        try:
            append_install_log(root, {
                "ts": utc_now(), "action": "init", "result": "locked",
                "operator": os.environ.get("USER") or "unknown",
                "skillVersion": skill_version, "root": str(root),
            })
        except OSError:
            pass
        print("错误：另一个 init/upgrade 正在运行（locked）", file=sys.stderr)
        return 2
    try:
        return _run_apply_locked(root, source_dir, templates, skill_version, force,
                                 only, dry_run)
    finally:
        release_owner(owner)


def _prepare_apply(root: Path, source_dir: Path, templates: Path,
                   skill_version: str, force: bool, dry_run: bool,
                   report: Report) -> tuple[dict | None, int]:
    try:
        cfg, existing = load_config(root, templates)
        cfg = prepare_config(root, cfg, existing, skill_version, source_dir=source_dir)
    except InitError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return None, 1
    ctx = render_context(cfg, root)
    # 预检 AGENTS 标记
    agents_path = root / "AGENTS.md"
    current_agents = read_text_raw(agents_path) if agents_path.is_file() else None
    scan = marker_scan(current_agents) if current_agents is not None else {
        "state": "missing", "body": "", "errors": []
    }
    if scan["state"] == "invalid":
        print("错误：AGENTS.md 标记非法，fail closed（零写入）：" + "；".join(scan["errors"])
              + "；单条修复：python3 scripts/init.py --repair-agents", file=sys.stderr)
        return None, 1
    try:
        section = render_agents_section(templates, ctx)
    except InitError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return None, 1
    rendered_body = marker_scan(section)["body"]
    # --force 拒绝项目自有漂移（AGENTS 块 / 项目角色）
    manifest_before = read_manifest(root)
    # T33 假绿防护：旧脚本 + 新技能源时拒绝把 manifest 打成新版本（写入前判定）
    source_mismatches = script_source_mismatches(root, source_dir)
    if manifest_before is not None:
        manifest_version = str(manifest_before.get("skillVersion") or "")
        if source_mismatches and manifest_version != skill_version:
            message = (
                "受管脚本与安装源不一致"
                f"（{len(source_mismatches)} 项，如 {'、'.join(source_mismatches[:3])}）；"
                f"manifest 版本 {manifest_version}→{skill_version}。"
                "请先运行 python3 scripts/upgrade.py --apply --confirm，再重跑 init"
            )
            if dry_run:
                report.warnings.append(message)
            else:
                print(f"错误：{message}。本次零写入。", file=sys.stderr)
                return None, 1
        elif source_mismatches:
            report.warnings.append(
                "受管脚本与安装源存在本地差异"
                f"（{len(source_mismatches)} 项，如 {'、'.join(source_mismatches[:3])}）；"
                "请确认是否需要 upgrade 对齐")
    known_stubs = {
        str(stub.get("path")): str(stub.get("sha256") or "").removeprefix("sha256:")
        for stub in (manifest_before or {}).get("roleStubs", [])
        if isinstance(stub, dict)
    }
    if force:
        for role in ROLE_ORDER:
            rel = role_stub_path("", role)
            path = root / rel
            if path.is_file() and known_stubs.get(rel.as_posix()) \
                    and sha256_file_raw(path) != known_stubs[rel.as_posix()]:
                print(f"错误：--force 不覆盖项目角色文件：{rel.as_posix()}（项目自有）",
                      file=sys.stderr)
                return None, 1
    return {
        "cfg": cfg,
        "ctx": ctx,
        "agents_path": agents_path,
        "scan": scan,
        "section": section,
        "rendered_body": rendered_body,
        "agents_new_text": agents_sync_text(current_agents, scan),
        "orchestration_text": orchestration_text(section),
        "legacy_block": scan["state"] == "ok",
        "manifest_before": manifest_before,
        "known_stubs": known_stubs,
    }, 0


def _plan_write(root: Path, actions: list, rel: Path, content: str, note: str,
                force: bool, only: set[Path] | None) -> None:
    if only is not None and rel not in only:
        return
    target = root / rel
    if target.exists():
        try:
            same = target.read_text(encoding="utf-8") == content
        except OSError:
            same = False
        if same:
            actions.append((rel, "跳过", note, None))
        elif rel.suffix in {".py", ".sh"}:
            actions.append((rel, "覆盖" if force else "冲突", note, content))
        else:
            actions.append((rel, "跳过", note + "（已存在，不重建）", None))
    else:
        actions.append((rel, "新建", note, content))


def _plan_scripts_and_roles(root: Path, source_dir: Path, actions: list,
                            force: bool, only: set[Path] | None,
                            report: Report) -> None:
    for name in SCRIPT_MANIFEST:
        src = script_source(name, source_dir)
        if not src.exists():
            report.warnings.append(f"技能脚本缺失：scripts/{name}")
            continue
        _plan_write(root, actions, Path("scripts") / name,
                    src.read_text(encoding="utf-8"), f"脚本 {name}", force, only)
    for role in ROLE_ORDER:
        rel = role_stub_path("", role)
        if only is not None and rel not in only:
            continue
        target = root / rel
        if target.exists():
            actions.append((rel, "跳过", "项目角色（已存在，永不覆盖）", None))
        else:
            actions.append((rel, "新建", f"项目角色 [{role}]（.crew/agents 单份）",
                            role_stub_content("", role)))


def _plan_config_and_skeletons(root: Path, templates: Path, actions: list,
                               cfg: dict, ctx: dict, only: set[Path] | None) -> None:
    config_text = json.dumps(cfg, ensure_ascii=False, indent=2) + "\n"
    config_path = root / CONFIG_REL
    if not config_path.exists() and (root / LEGACY_CONFIG_REL).is_file():
        config_path = root / LEGACY_CONFIG_REL
    if config_path.exists():
        try:
            same = config_path.read_text(encoding="utf-8") == config_text
        except OSError:
            same = False
        actions.append((CONFIG_REL, "跳过" if same else "新建",
                        "配置（保留用户值；更新 skillVersion/补齐新键）" if not same else "配置",
                        None if same else config_text))
    else:
        actions.append((CONFIG_REL, "新建", "配置", config_text))
    for rel, content in _generate_skeletons(root, templates, cfg, ctx).items():
        if only is not None and rel not in only:
            continue
        target = root / rel
        actions.append((rel, "跳过" if target.exists() else "新建",
                        "骨架（已存在不重建）" if target.exists() else "骨架",
                        None if target.exists() else content))


def _plan_orchestration_actions(actions: list, root: Path, state: dict,
                                only: set[Path] | None) -> None:
    """T189：正文写独立编排文件；AGENTS.md 只维护一行引用。"""
    if only is None or ORCHESTRATION_REL in only:
        target = root / ORCHESTRATION_REL
        content = state["orchestration_text"]
        if target.is_file():
            try:
                same = target.read_text(encoding="utf-8") == content
            except OSError:
                same = False
            actions.append((ORCHESTRATION_REL, "跳过" if same else "覆盖",
                            "受管编排文件一致" if same else "受管编排文件（刷新正文）",
                            None if same else content))
        else:
            actions.append((ORCHESTRATION_REL, "新建", "受管编排文件", content))
    if only is not None and Path("AGENTS.md") not in only:
        return
    agents_path = root / "AGENTS.md"
    if not agents_path.is_file():
        actions.append((Path("AGENTS.md"), "新建", "AGENTS.md（骨架+编排引用）",
                        state["agents_new_text"]))
        return
    current = read_text_raw(agents_path)
    if current == state["agents_new_text"]:
        actions.append((Path("AGENTS.md"), "跳过", "AGENTS 编排引用已就绪", None))
        return
    note = ("AGENTS.md 迁移旧受管块为引用行" if state["legacy_block"]
            else "AGENTS.md 追加编排引用行")
    actions.append((Path("AGENTS.md"), "覆盖", note, state["agents_new_text"]))


def _build_apply_actions(root: Path, source_dir: Path, templates: Path,
                         state: dict, force: bool, only: set[Path] | None,
                         report: Report) -> tuple[list, bool]:
    cfg = state["cfg"]
    ctx = state["ctx"]
    actions: list[tuple[Path, str, str, str | None]] = []
    _plan_scripts_and_roles(root, source_dir, actions, force, only, report)
    _plan_config_and_skeletons(root, templates, actions, cfg, ctx, only)
    _plan_orchestration_actions(actions, root, state, only)
    return actions, False


def _print_apply_dry_run(root: Path, skill_version: str, actions: list,
                         warnings: list[str]) -> None:
    print(f"=== agent-crew init --dry-run（{root}；技能版本 {skill_version}） ===")
    for rel, status, note, _content in actions:
        print(f"[{status}] {rel.as_posix()}" + (f"（{note}）" if note else ""))
    for warning in warnings:
        print(f"[警告] {warning}")
    print("dry-run：零写入。")


def _apply_write_actions(root: Path, actions: list, force: bool,
                         report: Report) -> str | None:
    files = [root / rel for rel, status, _note, _content in actions
             if status in {"新建", "覆盖"} and _content is not None
             and (root / rel).is_file()]
    backup_id = None
    if force and any(action[1] == "覆盖" for action in actions):
        backup_id = create_backup(root, "init-force", files)
    else:
        # 常规 init 写前备份（FB-063/A2）：配置类 + 被改写的 AGENTS/编排文件
        config_targets = [path for path in files
                          if path.name in ("orchestration.json", "manifest.json")
                          or path == root / "AGENTS.md"
                          or path == root / ORCHESTRATION_REL]
        if config_targets:
            backup_id = _backup_before_write(root, "init-write", config_targets)
    for rel, status, note, content in actions:
        target = root / rel
        if status == "新建" or status == "覆盖":
            if content is None:
                continue
            mode = (0o755 if rel.suffix == ".sh"
                    else 0o644 if rel == ORCHESTRATION_REL else None)
            atomic_write_text(target, content, mode=mode)
            report.add(Item(rel, status, note))
        elif status == "跳过":
            report.add(Item(rel, "跳过", note))
        else:
            report.add(Item(rel, "冲突", note))
    # T189：成功接入引用后清理旧 pending 文件（不再需要人工插入）
    try:
        (root / PENDING_REL).unlink(missing_ok=True)
    except OSError:
        pass
    # T120：安装后清理项目 scripts 副本内的 Python/测试缓存（只动副本目录）。
    crew_util.clean_cache_dirs(root / "scripts")
    return backup_id


def _scan_agents(agents_path: Path) -> dict:
    current_agents = read_text_raw(agents_path) if agents_path.is_file() else None
    return marker_scan(current_agents) if current_agents is not None else {
        "state": "missing", "body": "", "errors": []
    }


def _build_apply_manifest(root: Path, final_scan: dict, cfg_on_disk: dict,
                          source_dir: Path, skill_version: str) -> dict:
    entries: list[dict] = []
    for name in SCRIPT_MANIFEST:
        rel = Path("scripts") / name
        target = root / rel
        if target.is_file():
            entries.append({"kind": "file", "path": rel.as_posix(),
                            "sha256": sha256_text(target.read_text(encoding="utf-8"))})
    if final_scan["state"] == "ok":
        entries.append({
            "kind": "block", "path": ORCHESTRATION_REL.as_posix(),
            "marker": "agent-crew:orchestration",
            "blockSha256": sha256_text(final_scan["body"]),
            "renderVersion": skill_version,
        })
    role_stubs: list[dict] = []
    for role in ROLE_ORDER:
        rel = role_stub_path("", role)
        target = root / rel
        if target.is_file():
            role_stubs.append({"path": rel.as_posix(), "managed": False,
                               "sha256": sha256_file_raw(target)})
    composed_agents = []
    return {
        "manifestVersion": 1,
        "skillVersion": skill_version,
        "projectId": cfg_on_disk.get("projectId"),
        "configHash": config_hash(cfg_on_disk),
        "entries": entries,
        "roleStubs": role_stubs,
        "composedAgents": composed_agents,
    }


def _append_init_log(root: Path, cfg_on_disk: dict, skill_version: str,
                     backup_id: str | None, manifest: dict, pending: bool,
                     report: Report) -> None:
    result = "pending" if pending else ("conflict" if report.conflicts else "ok")
    append_install_log(root, {
        "ts": utc_now(),
        "action": "init",
        "operator": os.environ.get("USER") or "unknown",
        "projectId": cfg_on_disk.get("projectId"),
        "skillVersion": skill_version,
        "configHash": manifest["configHash"],
        "root": str(root),
        "backupId": backup_id,
        "files": [{"path": item.target.as_posix(), "status": item.status}
                  for item in report.items],
        "conflicts": [item.target.as_posix() for item in report.conflicts],
        "result": result,
        "next": "",
    })


def _apply_with_lock(root: Path, actions: list,
                     source_dir: Path, skill_version: str, force: bool,
                     pending: bool, report: Report) -> int:
    try:
        with init_lock(root):
            backup_id = _apply_write_actions(root, actions, force, report)
            migrate_legacy_config(root)
            migrate_legacy_roles(root)
            ensure_runtime_ignored(root)
            final_scan = _scan_agents(root / ORCHESTRATION_REL)
            cfg_on_disk = json.loads((root / CONFIG_REL).read_text(encoding="utf-8"))
            manifest = _build_apply_manifest(root, final_scan, cfg_on_disk,
                                             source_dir, skill_version)
            atomic_write_text(root / MANIFEST_REL,
                              json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
            _append_init_log(root, cfg_on_disk, skill_version, backup_id,
                             manifest, pending, report)
            write_init_report(root, report.conflicts)
    except InitLocked:
        try:
            append_install_log(root, {
                "ts": utc_now(), "action": "init", "result": "locked",
                "operator": os.environ.get("USER") or "unknown",
                "skillVersion": skill_version, "root": str(root),
            })
        except OSError:
            pass
        print("错误：另一个 init/upgrade 正在运行（locked）", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"错误：init 写前备份失败，中止写入：{exc}", file=sys.stderr)
        return 1
    except InitError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    return 0


def _print_apply_summary(root: Path, skill_version: str, report: Report,
                         pending: bool) -> None:
    print(f"\n=== agent-crew init 核对清单（{root}；技能版本 {skill_version}） ===")
    for item in report.items:
        print(f"[{item.status}] {item.target.as_posix()}"
              + (f"（{item.note}）" if item.note else ""))
    for warning in report.warnings:
        print(f"[警告] {warning}")
    if report.conflicts:
        print("\n冲突清单（默认不覆盖）：")
        for item in report.conflicts:
            print(f"  - {item.target.as_posix()}（{item.note}）")
    hint = guard_absent_hint(root)
    if hint:
        print(hint)
    if pending:
        print(f"\n{agents_ref_hint()}")


def _run_apply_locked(root: Path, source_dir: Path, templates: Path, skill_version: str,
                      force: bool, only: set[Path] | None, dry_run: bool) -> int:
    report = Report()
    detect(root, report)
    state, code = _prepare_apply(root, source_dir, templates, skill_version,
                                 force, dry_run, report)
    if state is None:
        return code
    actions, pending = _build_apply_actions(
        root, source_dir, templates, state, force, only, report)
    if dry_run:
        _print_apply_dry_run(root, skill_version, actions, report.warnings)
        return 0
    code = _apply_with_lock(root, actions, source_dir,
                            skill_version, force, pending, report)
    if code:
        return code
    _print_apply_summary(root, skill_version, report, pending)
    return 2 if (pending or report.conflicts) else 0

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="agent-crew 编排体系初始化（v2.2 幂等）")
    parser.add_argument("--root", help="目标项目仓根（默认 cwd）")
    parser.add_argument("--templates", help=f"模板目录覆盖（默认 {TEMPLATES}）")
    parser.add_argument("--yes", action="store_true", help="零交互（兼容参数）")
    parser.add_argument("--force", action="store_true",
                        help="覆盖 kind:file 受管脚本（项目角色永不覆盖）")
    parser.add_argument("--dry-run", action="store_true", help="只打印计划，零写入")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="只读校验安装状态与漂移")
    mode.add_argument("--only-failed", action="store_true", help="只重跑上次冲突/失败项")
    mode.add_argument("--refresh-block", action="store_true",
                      help="只重渲染独立编排文件并确保 AGENTS 引用行，不重生角色"
                           "（组合角色重生用 init --yes 或 upgrade；需 --confirm 才写）")
    mode.add_argument("--repair-agents", action="store_true",
                      help="剥除 AGENTS.md 残缺/重复编排标记后确保一行引用（单条修复）")
    parser.add_argument("--confirm", action="store_true", help="配合 --refresh-block 确认写入")
    return parser


def run(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.root).resolve() if args.root else Path.cwd().resolve()
    source_dir = resolve_source(root) if root.is_dir() else SKILL_DIR
    templates = Path(args.templates).resolve() if args.templates else source_dir / "templates"
    skill_version = read_skill_version(source_dir)
    if not root.is_dir():
        print(f"错误：目标目录不存在：{root}", file=sys.stderr)
        return 1
    if args.check:
        return run_check(root, templates, skill_version)
    if args.refresh_block:
        return refresh_block(root, templates, skill_version, args.confirm)
    if args.repair_agents:
        return repair_agents(root)
    only: set[Path] | None = None
    if args.only_failed:
        try:
            failed = read_init_report(root)
        except InitError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 1
        if failed is None:
            print("未找到上次 init 冲突记录；先正常运行 init。")
            return 0
        if not failed:
            print("上次 init 无冲突/失败项。")
            return 0
        only = {Path(path) for path in failed if path}
    return run_apply(root, source_dir, templates, skill_version,
                     args.force, only, args.dry_run)


def main(argv: list[str] | None = None) -> int:
    try:
        return run(argv)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
