"""guard 配置默认值、夹取与 load_config / helm 名派生。"""

from __future__ import annotations

import json
import re
from pathlib import Path

from ..core import helm_agent_name
from ..core.paths import CrewPathsError
from ..core.paths import crew_dir as resolve_crew_dir
from .constants import (
    APPROVAL_MAX_AGE_MAX,
    BLOCKED_MINUTES_MAX,
    BLOCKED_MINUTES_MIN,
    CONTENT_CLEAR_RETRIES_MAX,
    CONTENT_FALLBACK_ROUNDS_MAX,
    CONTENT_FALLBACK_ROUNDS_MIN,
    CONTENT_FALLBACK_SUPPORTED_AGENTS,
    CTX_ALERT_ARCHIVE_LINES_MAX,
    CTX_ALERT_ARCHIVE_LINES_MIN,
    DEFAULT_APPROVAL_GRACE_MINUTES,
    DEFAULT_APPROVAL_MAX_AGE_MINUTES,
    DEFAULT_APPROVAL_REPEAT_MINUTES,
    DEFAULT_APPROVAL_WAIT_MINUTES,
    DEFAULT_BLOCKED_GRACE_MINUTES,
    DEFAULT_BLOCKED_REPEAT_MINUTES,
    DEFAULT_CONTENT_CLEAR_RETRIES,
    DEFAULT_CONTENT_FALLBACK,
    DEFAULT_CONTENT_FALLBACK_ROUNDS,
    DEFAULT_CTX_ALERT_ARCHIVE_LINES,
    DEFAULT_CTX_HANDOFF,
    DEFAULT_CTX_WARN,
    DEFAULT_DEGRADED_BACKOFF_SECONDS,
    DEFAULT_FOCUSED_EMPTY_INJECT,
    DEFAULT_FORCE_INJECT_AFTER_SECONDS,
    DEFAULT_GUARD_LOG_KEEP_MB,
    DEFAULT_GUARD_LOG_MAX_MB,
    DEFAULT_HELM_MISSING_ROUNDS,
    DEFAULT_HELM_RECEIPT_WAKE_MINUTES,
    DEFAULT_IDLE_WAKE_ROUNDS,
    DEFAULT_PENDING_HEARTBEAT_MINUTES,
    DEFAULT_PRE_EDIT_CTX_WARN,
    DEFAULT_PROGRESS_PATROL_MINUTES,
    DEFAULT_PROGRESS_PATROL_NEAR_DUE_HOURS,
    DEFAULT_PROGRESS_PATROL_STALE_MINUTES,
    DEFAULT_RETRO_PERIOD_DAYS,
    DEFAULT_STATE_TTL_HOURS,
    DEFAULT_TAB_LABEL,
    DEFAULT_WAKE_COOLDOWN_MINUTES,
    DEFAULT_WAKE_DIGEST,
    DEFAULT_WAKE_DIGEST_MINUTES,
    DEFAULT_WAKE_MODE,
    DEGRADED_BACKOFF_MAX,
    DEGRADED_BACKOFF_MIN,
    FORCE_INJECT_AFTER_MAX,
    FORCE_INJECT_AFTER_MIN,
    GUARD_LOG_MB_MAX,
    GUARD_LOG_MB_MIN,
    HELM_MISSING_ROUNDS_MAX,
    HELM_MISSING_ROUNDS_MIN,
    HELM_NAME_MAX,
    HELM_RECEIPT_WAKE_MINUTES_MAX,
    HELM_RECEIPT_WAKE_MINUTES_MIN,
    HERDR_AGENT_NAME_RE,
    IDLE_WAKE_ROUNDS_MAX,
    LEGACY_HELM_SUFFIX_RE,
    PRE_EDIT_CTX_WARN_MAX,
    PRE_EDIT_CTX_WARN_MIN,
    PROGRESS_PATROL_MINUTES_MAX,
    PROGRESS_PATROL_MINUTES_MIN,
    PROGRESS_PATROL_NEAR_DUE_HOURS_MAX,
    PROGRESS_PATROL_NEAR_DUE_HOURS_MIN,
    PROGRESS_PATROL_STALE_MINUTES_MAX,
    PROGRESS_PATROL_STALE_MINUTES_MIN,
    STATE_TTL_HOURS_MAX,
    STATE_TTL_HOURS_MIN,
    WAKE_DIGEST_MINUTES_MAX,
    WAKE_DIGEST_MINUTES_MIN,
    WAKE_MODES,
)


def _config_defaults() -> dict:
    return {
        "portfolioDir": ".planning/portfolio",
        "backlog": {"agentPrefix": "T", "captainPrefix": "C"},
        "helm": {
            "ctxWarn": DEFAULT_CTX_WARN,
            "ctxHandoff": DEFAULT_CTX_HANDOFF,
            "tabLabel": DEFAULT_TAB_LABEL,
        },
        "retro": {"enabled": True, "periodDays": DEFAULT_RETRO_PERIOD_DAYS},
        "guard": {
            "blockedRepeatMinutes": DEFAULT_BLOCKED_REPEAT_MINUTES,
            "blockedGraceMinutes": DEFAULT_BLOCKED_GRACE_MINUTES,
            "approvalWaitMinutes": DEFAULT_APPROVAL_WAIT_MINUTES,
            "approvalRepeatMinutes": DEFAULT_APPROVAL_REPEAT_MINUTES,
            "approvalGraceMinutes": DEFAULT_APPROVAL_GRACE_MINUTES,
            "approvalMaxAgeMinutes": DEFAULT_APPROVAL_MAX_AGE_MINUTES,
            "wakeCooldownMinutes": DEFAULT_WAKE_COOLDOWN_MINUTES,
            "pendingHeartbeatMinutes": DEFAULT_PENDING_HEARTBEAT_MINUTES,
            "wakeDigestMinutes": DEFAULT_WAKE_DIGEST_MINUTES,
            "helmReceiptWakeMinutes": DEFAULT_HELM_RECEIPT_WAKE_MINUTES,
            "idleWakeRounds": DEFAULT_IDLE_WAKE_ROUNDS,
            "wakeMode": DEFAULT_WAKE_MODE,
            "wakeDigest": DEFAULT_WAKE_DIGEST,
            "focusedEmptyInject": DEFAULT_FOCUSED_EMPTY_INJECT,
            "helmMissingRounds": DEFAULT_HELM_MISSING_ROUNDS,
            "preEditCtxWarn": DEFAULT_PRE_EDIT_CTX_WARN,
            "focusedContentFallback": DEFAULT_CONTENT_FALLBACK,
            "focusedContentFallbackRounds": DEFAULT_CONTENT_FALLBACK_ROUNDS,
            "focusedContentFallbackAgents":
                list(CONTENT_FALLBACK_SUPPORTED_AGENTS),
            "focusedContentClearRetries": DEFAULT_CONTENT_CLEAR_RETRIES,
            "focusedContentFallbackDryRun": False,
            "forceInjectAfterSeconds": DEFAULT_FORCE_INJECT_AFTER_SECONDS,
            "degradedBackoffSeconds": DEFAULT_DEGRADED_BACKOFF_SECONDS,
            "logMaxMB": DEFAULT_GUARD_LOG_MAX_MB,
            "logKeepMB": DEFAULT_GUARD_LOG_KEEP_MB,
            "stateTtlHours": DEFAULT_STATE_TTL_HOURS,
            "ctxAlertArchiveMaxLines": DEFAULT_CTX_ALERT_ARCHIVE_LINES,
            "progressPatrolMinutes": DEFAULT_PROGRESS_PATROL_MINUTES,
            "progressPatrolStaleMinutes": DEFAULT_PROGRESS_PATROL_STALE_MINUTES,
            "progressPatrolNearDueHours": DEFAULT_PROGRESS_PATROL_NEAR_DUE_HOURS,
        },
    }

def _config_backlog(config: dict, backlog: dict) -> None:
    prefix = backlog.get("agentPrefix")
    if isinstance(prefix, str) and prefix:
        config["agentPrefix"] = prefix
    cap_prefix = backlog.get("captainPrefix")
    if isinstance(cap_prefix, str) and cap_prefix:
        config["captainPrefix"] = cap_prefix

def _config_helm(config: dict, helm: dict) -> None:
    for key in ("ctxWarn", "ctxHandoff"):
        value = helm.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value <= 1:
            config[key] = float(value)
    label = helm.get("tabLabel")
    if isinstance(label, str) and label.strip():
        config["tabLabel"] = label.strip()

def _config_retro(config: dict, retro: dict) -> None:
    enabled = retro.get("enabled")
    if isinstance(enabled, bool):
        config["enabled"] = enabled
    period = retro.get("periodDays")
    if isinstance(period, int) and not isinstance(period, bool):
        config["periodDays"] = max(1, min(30, period))

def _config_content_fallback(config: dict, guard: dict) -> None:
    """T219：破坏性兜底的开关只认严格布尔（非法值 fail-closed）；白名单只收窄。"""
    fallback = guard.get("focusedContentFallback")
    if isinstance(fallback, bool):
        config["focusedContentFallback"] = fallback
    elif "focusedContentFallback" in guard:
        config["focusedContentFallback"] = False
        config["focusedContentFallbackInvalid"] = fallback
    dry_run = guard.get("focusedContentFallbackDryRun")
    if isinstance(dry_run, bool):
        config["focusedContentFallbackDryRun"] = dry_run
    elif "focusedContentFallbackDryRun" in guard:
        config["focusedContentFallbackDryRun"] = True
        config["focusedContentFallbackDryRunInvalid"] = dry_run
    # 首版仅 qodercli；配置可缩小但不能放宽（claude/opencode 待 E2E 后再开）。
    agents_cfg = guard.get("focusedContentFallbackAgents")
    if isinstance(agents_cfg, list):
        names = {
            str(item).strip().lower() for item in agents_cfg
            if isinstance(item, str) and str(item).strip()}
        config["focusedContentFallbackAgents"] = sorted(
            names & set(CONTENT_FALLBACK_SUPPORTED_AGENTS))
    elif "focusedContentFallbackAgents" in guard:
        config["focusedContentFallbackAgents"] = []

def _config_guard(config: dict, guard: dict) -> None:  # noqa: C901
    for key, low, high in (
        ("blockedRepeatMinutes", BLOCKED_MINUTES_MIN, BLOCKED_MINUTES_MAX),
        ("blockedGraceMinutes", BLOCKED_MINUTES_MIN, BLOCKED_MINUTES_MAX),
        ("approvalWaitMinutes", BLOCKED_MINUTES_MIN, BLOCKED_MINUTES_MAX),
        ("approvalRepeatMinutes", BLOCKED_MINUTES_MIN, BLOCKED_MINUTES_MAX),
        ("approvalGraceMinutes", BLOCKED_MINUTES_MIN, BLOCKED_MINUTES_MAX),
        ("approvalMaxAgeMinutes", BLOCKED_MINUTES_MIN, APPROVAL_MAX_AGE_MAX),
        ("wakeCooldownMinutes", BLOCKED_MINUTES_MIN, BLOCKED_MINUTES_MAX),
        ("pendingHeartbeatMinutes", BLOCKED_MINUTES_MIN, BLOCKED_MINUTES_MAX),
        ("wakeDigestMinutes", WAKE_DIGEST_MINUTES_MIN, WAKE_DIGEST_MINUTES_MAX),
        ("helmReceiptWakeMinutes", HELM_RECEIPT_WAKE_MINUTES_MIN,
         HELM_RECEIPT_WAKE_MINUTES_MAX),
        ("idleWakeRounds", 0, IDLE_WAKE_ROUNDS_MAX),
        ("helmMissingRounds", HELM_MISSING_ROUNDS_MIN, HELM_MISSING_ROUNDS_MAX),
        ("focusedContentFallbackRounds", 0, CONTENT_FALLBACK_ROUNDS_MAX),
        ("focusedContentClearRetries", 0, CONTENT_CLEAR_RETRIES_MAX),
        ("forceInjectAfterSeconds", FORCE_INJECT_AFTER_MIN,
         FORCE_INJECT_AFTER_MAX),
        ("degradedBackoffSeconds", DEGRADED_BACKOFF_MIN,
         DEGRADED_BACKOFF_MAX),
        ("logMaxMB", GUARD_LOG_MB_MIN, GUARD_LOG_MB_MAX),
        ("logKeepMB", GUARD_LOG_MB_MIN, GUARD_LOG_MB_MAX),
        ("stateTtlHours", STATE_TTL_HOURS_MIN, STATE_TTL_HOURS_MAX),
        ("ctxAlertArchiveMaxLines", CTX_ALERT_ARCHIVE_LINES_MIN,
         CTX_ALERT_ARCHIVE_LINES_MAX),
        ("progressPatrolMinutes", PROGRESS_PATROL_MINUTES_MIN,
         PROGRESS_PATROL_MINUTES_MAX),
        ("progressPatrolStaleMinutes", PROGRESS_PATROL_STALE_MINUTES_MIN,
         PROGRESS_PATROL_STALE_MINUTES_MAX),
        ("progressPatrolNearDueHours", PROGRESS_PATROL_NEAR_DUE_HOURS_MIN,
         PROGRESS_PATROL_NEAR_DUE_HOURS_MAX),
    ):
        value = guard.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            config[key] = max(low, min(high, value))
    # T227：保留量不得超过触发阈值，否则轮转后仍会立即再次触发。
    config["logKeepMB"] = min(config["logKeepMB"], config["logMaxMB"])
    # T226：0 = 关闭旧轮次提前清空；显式 1–2 仍按旧下限 3 夹取。
    rounds = config.get("focusedContentFallbackRounds")
    if (isinstance(rounds, int) and 0 < rounds < CONTENT_FALLBACK_ROUNDS_MIN):
        config["focusedContentFallbackRounds"] = CONTENT_FALLBACK_ROUNDS_MIN
    # T192/FB-124：preEditCtxWarn 浮点夹取；非法值回落默认 0.40。
    pre_edit = guard.get("preEditCtxWarn")
    if (isinstance(pre_edit, (int, float)) and not isinstance(pre_edit, bool)
            and 0 < pre_edit <= 1):
        config["preEditCtxWarn"] = max(
            PRE_EDIT_CTX_WARN_MIN, min(PRE_EDIT_CTX_WARN_MAX, float(pre_edit)))
    # wakeMode（T208）：只接受 interrupt；notify/silent 旧值与非法值均按
    # interrupt 执行，原值留给 guard 首见记一次迁移告警（不静默吞配置错误）。
    mode = guard.get("wakeMode")
    if isinstance(mode, str) and mode.strip().lower() in WAKE_MODES:
        config["wakeMode"] = mode.strip().lower()
    elif "wakeMode" in guard:
        config["wakeModeInvalid"] = mode
    # T209：wakeDigest 严格布尔；缺失/非法回落默认开（只关不误伤）。
    digest = guard.get("wakeDigest")
    if isinstance(digest, bool):
        config["wakeDigest"] = digest
    elif "wakeDigest" in guard:
        config["wakeDigest"] = DEFAULT_WAKE_DIGEST
    # P0（D7 2026-11-28 / T132）：聚焦且输入区空才注入的全局开关；只认严格布尔，
    # 缺失默认开。非法值 fail-closed 按关闭处理（与 crew_prompt_box 一致），并留
    # 标记供 guard 首见记一次日志（不静默吞配置错误）。
    flag = guard.get("focusedEmptyInject")
    if isinstance(flag, bool):
        config["focusedEmptyInject"] = flag
    elif "focusedEmptyInject" in guard:
        config["focusedEmptyInject"] = False
        config["focusedEmptyInjectInvalid"] = flag
    # T219：content 连续兜底开关/白名单。
    _config_content_fallback(config, guard)
    # helmMissingRounds（2.2.34/13）：整数夹取；非整数非法值 fail-safe 到
    # 默认 3，原值留给 guard 首见记一次日志（不静默吞配置错误）。
    rounds = guard.get("helmMissingRounds")
    if not (isinstance(rounds, int) and not isinstance(rounds, bool)):
        if "helmMissingRounds" in guard:
            config["helmMissingRoundsInvalid"] = rounds

def load_config(root: Path) -> dict:
    config = _config_defaults()
    path = root / ".crew" / "orchestration.json"
    if not path.is_file():
        path = root / ".planning" / "orchestration.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return config
    if not isinstance(data, dict):
        return config
    portfolio = data.get("portfolioDir")
    if isinstance(portfolio, str) and portfolio.strip():
        config["portfolioDir"] = portfolio
    backlog = data.get("backlog")
    if isinstance(backlog, dict):
        _config_backlog(config["backlog"], backlog)
    helm = data.get("helm")
    if isinstance(helm, dict):
        _config_helm(config["helm"], helm)
    retro = data.get("retro")
    if isinstance(retro, dict):
        _config_retro(config["retro"], retro)
    guard = data.get("guard")
    if isinstance(guard, dict):
        _config_guard(config["guard"], guard)
    return config

def resolve_root(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).resolve()
    current = Path.cwd().resolve()
    for candidate in [current, *current.parents]:
        if (candidate / ".planning").is_dir():
            return candidate
    return Path(__file__).resolve().parents[2]

def default_crew_dir(root: Path) -> Path:
    try:
        return resolve_crew_dir(root)
    except CrewPathsError as exc:
        raise SystemExit(f"crew-guard: 运行时目录解析失败：{exc}") from exc

def resolve_helm_name(root: Path, explicit: str | None) -> str:
    if explicit:
        return explicit
    configured = ""
    try:
        cfg_path = root / ".crew" / "orchestration.json"
        if not cfg_path.is_file():
            cfg_path = root / ".planning" / "orchestration.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(cfg, dict) and isinstance(cfg.get("helm"), dict):
            configured = str(cfg["helm"].get("agentName") or "").strip()
    except (OSError, ValueError):
        pass
    if configured:
        return configured
    slug = re.sub(r"[^a-z0-9_-]+", "-", root.name.strip().lower()).strip("-")
    return f"helm-{slug or 'project'}"

def helm_name_base(name: str, project_name: str = "") -> str:
    """T230：继任名前缀基准。配置 projectName 优先，否则剥离旧代名尾部代际段。"""
    slug = helm_agent_name.slugify(project_name or "")
    if slug:
        return f"helm-{slug}"
    stripped = LEGACY_HELM_SUFFIX_RE.sub("", str(name or "").strip().lower())
    stripped = stripped.strip("-_")
    if stripped:
        return stripped
    return "helm-project"

def fit_helm_name(base: str, seq: int) -> str:
    """T230：生成 `base-r<seq>`，按 herdr 32 字符上限截 base 并校验合法性。"""
    suffix = f"-r{seq}"
    base = str(base or "").strip().lower()
    if not base:
        base = "helm"
    if not ("a" <= base[0] <= "z"):
        base = f"helm-{base}"
    max_base = HELM_NAME_MAX - len(suffix)
    if max_base < 1:
        return f"helm-r{seq}"[:HELM_NAME_MAX]
    candidate = base[:max_base].rstrip("-_") or "helm"
    if not ("a" <= candidate[0] <= "z"):
        candidate = "helm"
    candidate = (candidate + suffix)[:HELM_NAME_MAX]
    if not HERDR_AGENT_NAME_RE.match(candidate):
        candidate = f"helm-r{seq}"[:HELM_NAME_MAX]
    return candidate

def parse_helm_seq(name: str) -> int:
    """T230：从 `…-r<seq>` 解析持久序号；旧名/无序号返回 0。"""
    match = re.search(r"-r(\d+)$", str(name or ""))
    return int(match.group(1)) if match else 0

def _strip_comments(lines: list[str]):
    """逐行产出非 HTML 注释行（与 crew plan status 同口径）。"""
    in_comment = False
    for raw in lines:
        line = raw.rstrip()
        if in_comment:
            if "-->" in line:
                in_comment = False
            continue
        if line.strip().startswith("<!--"):
            if "-->" not in line:
                in_comment = True
            continue
        yield line
