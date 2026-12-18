#!/usr/bin/env python3
"""配置读取与默认值（唯一实现）：orchestration.json 合并、重复常量收口。

只依赖 stdlib；默认值取各脚本的并集（缺键由调用方按需覆盖）。
"""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path

CONFIG_REL = ".crew/orchestration.json"
LEGACY_CONFIG_REL = ".planning/orchestration.json"

# 重复常量（唯一来源）
CAPACITY_WARN_DEFAULT = 7
CAPACITY_HARD_DEFAULT = 10
WAKE_TTL_SECONDS = 7200
HANDOFF_CTX_OBSERVE_MINUTES = 15
BLOCKED_REPEAT_MINUTES = 15
BLOCKED_GRACE_MINUTES = 30
WAKE_COOLDOWN_MINUTES = 10
PENDING_HEARTBEAT_MINUTES = 15
# T148/FB-096/T209/2.2.94：done 回执龄期阈值（分钟；blocked/captain 固定
# 1 分钟，不配置；无重复退避）。
HELM_RECEIPT_WAKE_MINUTES = 2
APPROVAL_WAIT_MINUTES = 15
APPROVAL_REPEAT_MINUTES = 30
APPROVAL_GRACE_MINUTES = 60
APPROVAL_MAX_AGE_MINUTES = 240
IDLE_WAKE_ROUNDS = 0
HELM_MISSING_ROUNDS = 3
CTX_WARN = 0.55
CTX_HANDOFF = 0.6
# CTX-HANDOFF S1：首报门限（S1 只观测；claude S2a 起硬门，qoder S3 后 40k）。
CTX_GATE = "on"
CTX_GATE_CLAUDE = 30000
CTX_GATE_QODER = 40000
CTX_GATE_QODER_INTERIM = 55000
CTX_GATE_MAX_COMMANDS = 2
CTX_GATE_MAX_READ_BYTES = 9728
CTX_GATE_MAX_READ_BYTES_SINGLE = 8704
HELM_TAB_LABEL = "总舵"  # 总舵 tab 默认标签；自定义 helm.tabLabel 时两者都算（T118）
# W2 任务租约：试点期默认 45min，上限 60min（ADR §3）。
DEFAULT_LEASE_MINUTES = 45
# T280：herdr agent start 前等待新 pane shell 就绪的默认上限（毫秒）；
# dispatch.paneReadyTimeoutMs / CREW_PANE_READY_TIMEOUT_MS 可覆盖（0=跳过等待）。
PANE_READY_TIMEOUT_MS = 10000
# 并行派单：是否允许并行 / 最大并行工位数（默认开、4；配置 parallel.enabled / parallel.max）
PARALLEL_ENABLED_DEFAULT = True
PARALLEL_MAX_DEFAULT = 4

DEFAULT_CONFIG: dict = {
    # W2 任务协议：默认 on（状态事件 + guard 对账）；回执闸门默认 enforce。
    "taskProtocol": "on",
    "taskLeaseMinutes": DEFAULT_LEASE_MINUTES,
    "portfolioDir": ".planning/portfolio",
    "portfolioMatch": "*portfolio*",
    "board": {"path": "docs/进度追踪.md", "title": "进度追踪", "archive": ""},
    "backlog": {"agentPrefix": "T", "captainPrefix": "C", "captainBlocks": {}},
    "docNames": {"req": "需求.md", "reqPath": "", "accept": "验收.md",
                 "context": "CONTEXT.md"},
    "captainDecisions": [],
    "redLines": [],
    "dataDir": "data/raw/",
    "occupancy": {"warnUnclaimed": True},
    "helm": {"ctxWarn": CTX_WARN, "ctxHandoff": CTX_HANDOFF,
             "ctxGate": CTX_GATE, "ctxGateClaude": CTX_GATE_CLAUDE,
             "ctxGateQoder": CTX_GATE_QODER,
             "ctxGateQoderInterim": CTX_GATE_QODER_INTERIM,
             "ctxGateMaxCommands": CTX_GATE_MAX_COMMANDS,
             "ctxGateMaxReadBytes": CTX_GATE_MAX_READ_BYTES,
             "ctxGateMaxReadBytesSingle": CTX_GATE_MAX_READ_BYTES_SINGLE,
             "tabLabel": "总舵",
             "agentName": "", "expectedModel": ""},
    "retro": {"enabled": True, "periodDays": 7},
    "guard": {
        "blockedRepeatMinutes": BLOCKED_REPEAT_MINUTES,
        "blockedGraceMinutes": BLOCKED_GRACE_MINUTES,
        "approvalWaitMinutes": APPROVAL_WAIT_MINUTES,
        "approvalRepeatMinutes": APPROVAL_REPEAT_MINUTES,
        "approvalGraceMinutes": APPROVAL_GRACE_MINUTES,
        "approvalMaxAgeMinutes": APPROVAL_MAX_AGE_MINUTES,
        "wakeCooldownMinutes": WAKE_COOLDOWN_MINUTES,
        "pendingHeartbeatMinutes": PENDING_HEARTBEAT_MINUTES,
        "helmReceiptWakeMinutes": HELM_RECEIPT_WAKE_MINUTES,
        "idleWakeRounds": IDLE_WAKE_ROUNDS,
        "wakeMode": "interrupt",
        "wakeDigest": True,
        "focusedEmptyInject": True,
        "helmMissingRounds": HELM_MISSING_ROUNDS,
    },
    "capacity": {"warn": CAPACITY_WARN_DEFAULT, "hard": CAPACITY_HARD_DEFAULT},
    "parallel": {"enabled": True, "max": PARALLEL_MAX_DEFAULT},
    # T170 B1：preflight --ticket 任务范围校验模式（warn 只告警 / enforce 拒派）。
    "preflight": {"taskScope": {"mode": "warn"}},
    # T195：接手/新会话首报前历史感知检查（warn 不阻断，可关）。
    "history": {"pickupWarn": True},
    "agents": {},
    # T241：可开关 debug 调用日志（默认关；开启后落 <crew-dir>/debug.jsonl）。
    "debug": {"enabled": False, "logPath": ""},
    # T280：dispatch start 在 herdr agent start 前等待 pane shell 就绪（ms，0=跳过）。
    "dispatch": {"paneReadyTimeoutMs": PANE_READY_TIMEOUT_MS},
}


def deep_merge(base: dict, extra: dict) -> dict:
    """递归合并（extra 覆盖 base，dict 深合并，其它值整体替换）。"""
    out = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def resolve_config_path(root: Path, config_rel: str | None = None) -> Path:
    """配置路径唯一解析：显式 rel > `.crew/orchestration.json` > 旧 `.planning` 兼容。"""
    rootp = Path(root).expanduser()
    if config_rel:
        candidate = rootp / config_rel
        if candidate.is_file() or config_rel not in (CONFIG_REL, LEGACY_CONFIG_REL):
            return candidate
    for rel in (CONFIG_REL, LEGACY_CONFIG_REL):
        candidate = rootp / rel
        if candidate.is_file():
            return candidate
    return rootp / CONFIG_REL


def load_config(root: Path, *, defaults: dict | None = None,
                config_rel: str | None = None) -> dict:
    """读取并合并配置；文件缺失/损坏返回默认值（调用方可自行打印警告）。"""
    base = deep_merge(DEFAULT_CONFIG, defaults or {})
    try:
        data = json.loads(resolve_config_path(Path(root), config_rel).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return base
    if not isinstance(data, dict):
        return base
    return deep_merge(base, data)


# --- T241 debugger 调用日志（默认关，fail-soft，不污染输出） ---

def parallel_settings(config: dict) -> tuple[bool, int]:
    """并行设置：(enabled, max)。默认 (True, 4)；max 非法回默认，最小 1。"""
    section = config.get("parallel") if isinstance(config, dict) else None
    if not isinstance(section, dict):
        return PARALLEL_ENABLED_DEFAULT, PARALLEL_MAX_DEFAULT
    enabled_raw = section.get("enabled", PARALLEL_ENABLED_DEFAULT)
    enabled = enabled_raw if isinstance(enabled_raw, bool) else PARALLEL_ENABLED_DEFAULT
    max_raw = section.get("max", PARALLEL_MAX_DEFAULT)
    try:
        if isinstance(max_raw, bool):
            raise ValueError
        max_v = int(max_raw)
    except (TypeError, ValueError):
        max_v = PARALLEL_MAX_DEFAULT
    if max_v < 1:
        max_v = 1
    return enabled, max_v


def debug_enabled(config: dict) -> bool:
    """debug.enabled 为严格 true 才开启；缺省/非法按关闭处理。"""
    section = config.get("debug") if isinstance(config, dict) else None
    return isinstance(section, dict) and section.get("enabled") is True


def debug_log_path(root: Path, config: dict) -> Path:
    """日志路径：debug.logPath（相对仓根）缺省 <crew-dir>/debug.jsonl。"""
    section = config.get("debug") if isinstance(config, dict) else None
    raw = section.get("logPath") if isinstance(section, dict) else None
    if isinstance(raw, str) and raw.strip():
        path = Path(raw.strip()).expanduser()
        return path if path.is_absolute() else Path(root) / path
    try:
        from .paths import crew_dir  # 延迟导入避免循环依赖
        return crew_dir(Path(root)) / "debug.jsonl"
    except Exception:  # noqa: BLE001 - 日志降级不得影响主流程
        return Path(root) / ".crew" / "runtime" / "debug.jsonl"


def debug_event(root: Path, script: str, argv: list[str], *, rc: int = 0,
                started: float | None = None) -> None:
    """debug.enabled=true 时追加一条 JSONL 调用记录；关闭/失败静默不写。"""
    try:
        config = load_config(Path(root))
        if not debug_enabled(config):
            return
        event = {
            "ts": datetime.now(UTC).replace(microsecond=0)
            .isoformat().replace("+00:00", "Z"),
            "script": script,
            "argv": [str(item) for item in argv],
            "rc": int(rc),
            "cwd": os.getcwd(),
            "pid": os.getpid(),
            "duration_ms": round((time.monotonic() - started) * 1000, 1)
            if started is not None else 0,
        }
        path = debug_log_path(Path(root), config)
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n"
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line)
    except OSError:
        return


# --- O1 占用覆盖检测豁免（T98） ---
CLAIM_EXEMPT_PREFIX = ".planning/"


def claim_exempt_paths(root: str | Path = ".") -> tuple[str, ...]:
    """占用覆盖检测的编排自写豁免路径：`.planning/**` 与派生看板（board.path/archive）。

    这些路径由 plan/看板工具生成或维护，不走 worker 的 O1 claim；口径见
    `references/receipts.md` O1。配置缺失/损坏按默认看板路径处理。
    """
    paths = [CLAIM_EXEMPT_PREFIX]
    config = load_config(Path(root))
    board = config.get("board")
    if isinstance(board, dict):
        for key in ("path", "archive"):
            value = board.get(key)
            if isinstance(value, str) and value.strip():
                paths.append(value.strip().lstrip("./"))
    return tuple(dict.fromkeys(item for item in paths if item))


# --- 总舵 tab 识别（dispatch fail-closed / preflight / doctor / pane-audit 共用） ---

def load_helm_labels(root: str | Path = ".",
                     config_rel: str | None = None) -> tuple[str, ...]:
    """总舵 tab 标签集合：默认「总舵」+ 自定义 `helm.tabLabel`（非默认时追加）。

    配置缺失/损坏/标签非法一律回落 `(HELM_TAB_LABEL,)`；`~user` 无法展开同口径。
    """
    try:
        base = Path(root).expanduser()
    except RuntimeError:
        return (HELM_TAB_LABEL,)
    helm = load_config(base, config_rel=config_rel).get("helm")
    label = helm.get("tabLabel") if isinstance(helm, dict) else None
    if not isinstance(label, str) or not label.strip():
        return (HELM_TAB_LABEL,)
    label = label.strip()
    return (HELM_TAB_LABEL,) if label == HELM_TAB_LABEL else (HELM_TAB_LABEL, label)


HELM_TAB_SEPARATORS = ("·", "-", "_", " ", "（", "(", "）", ")", "：", ":")
# T127：整段精确匹配后的常见装饰写法兼容（仍不做子串包含判断）。
HELM_TAB_BRACKETS = "【】[]{}「」『』《》"
HELM_TAB_PREFIXES = ("crew",)


def _normalize_helm_segment(part: str) -> str:
    """去掉包裹括号与 `crew` 前缀；「非总舵」「总舵手」保持原样，不误判。"""
    text = part.strip()
    while (len(text) >= 2 and text[0] in HELM_TAB_BRACKETS
           and text[-1] in HELM_TAB_BRACKETS):
        text = text[1:-1].strip()
    folded = text.casefold()
    for prefix in HELM_TAB_PREFIXES:
        if folded.startswith(prefix):
            text = text[len(prefix):].lstrip("-_· ")
            break
    return text


def _label_segments(label: str) -> list[str]:
    """按显式分隔符切分标签（不做子串包含判断）。"""
    for sep in HELM_TAB_SEPARATORS:
        label = label.replace(sep, " ")
    return [part for part in label.split() if part]


def is_helm_tab(tab: dict, helm_labels: tuple[str, ...] = (HELM_TAB_LABEL,)) -> bool:
    """tab 是否总舵 tab：按分隔符切成整段后与总舵标签精确相等。

    不用子串匹配，避免「非总舵」「总舵手」误判；「总舵·继任3」「Captain·总舵」
    「实验·总舵」等带分隔符的标签按整段命中。T127：兼容 `【总舵】`、`crew总舵`
    等装饰写法（去包裹括号/crew 前缀后再整段比较）。
    """
    label = str(tab.get("label") or "").strip()
    if not label:
        return False
    segments = {_normalize_helm_segment(part) for part in _label_segments(label)}
    names = {_normalize_helm_segment(str(name or "").strip())
             for name in helm_labels if str(name or "").strip()}
    return any(name in segments for name in names)


def helm_agents_from(config: dict, registry: dict | None = None) -> set[str]:
    """总舵 agent 名集合：配置 `helm.agentName` + dispatch registry 的 role=helm。

    按角色/配置判定，不按名字子串，避免自定义名（如 `captain`）被误判为工人。
    """
    names = {
        str(((config or {}).get("helm") or {}).get("agentName") or "").strip()
    }
    names.discard("")
    for name, info in (registry or {}).items():
        if (isinstance(info, dict)
                and str(info.get("role") or "").strip().lower() == "helm"):
            names.add(str(name))
    return names


def agents_in_helm_tabs(agents: list[dict], panes: list[dict],
                        tabs: list[dict],
                        helm_labels: tuple[str, ...] = (HELM_TAB_LABEL,)
                        ) -> list[dict]:
    """返回位于总舵 tab 的 agent（纯数据判定，调用方负责预筛项目/角色）。

    tab 归属优先取 agent 自带 `tab_id`，缺失时按 `pane_id` 从 pane list 反查；
    两处都判定不出的 agent 跳过（未知不冒充违规）。
    """
    helm_tab_ids = {
        str(tab.get("tab_id")) for tab in tabs or []
        if isinstance(tab, dict) and tab.get("tab_id") and is_helm_tab(tab, helm_labels)
    }
    pane_tab = {
        str(pane.get("pane_id")): str(pane.get("tab_id") or "")
        for pane in panes or []
        if isinstance(pane, dict) and pane.get("pane_id")
    }
    offenders: list[dict] = []
    for agent in agents or []:
        if not isinstance(agent, dict):
            continue
        tab_id = str(agent.get("tab_id") or "")
        if not tab_id:
            pane = str(agent.get("pane_id") or agent.get("pane") or "")
            tab_id = pane_tab.get(pane, "")
        if tab_id and tab_id in helm_tab_ids:
            offenders.append(agent)
    return offenders
