"""dispatch ctx 读源与阈值门（statusline 快照/最后已知回退/compact 刷新）。"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from ..core import config as crew_config
from ..core import util as crew_util
from ..core.paths import CrewPathsError, crew_dir
from .base import (
    COMPACT_CHECKLIST,
    COMPACT_REFRESH_POLL_SECONDS,
    COMPACT_REFRESH_TIMEOUT_SECONDS,
    WORKER_CTX_COMPACT,
    WORKER_CTX_REBUILD,
    DispatchError,
)


def worker_ctx_ratio(name: str, root: Path | None = None) -> tuple[float | None, str]:
    """目标 agent ctx 读数（statusline 文件唯一源，缺失回退最后已知水位）。

    按 session/pane 精确匹配 + TTL，复用 `crew_util.read_ctx_file`；不读屏。
    无新鲜 statusline 时用既有真源回退该 agent/pane 最后已知 ctx
    （`read_ctx_last_known`：guard.state.json → ctx 快照 → guard.ctxalert.json），
    note 以「最后已知 ctx」标记供阈值门识别来源；确无记录返回 None（未知）。
    环境错误（herdr agent list 不可用）仍 fail-fast rc=3。
    """
    from .herdr import herdr_agents

    try:
        agents = herdr_agents()
    except DispatchError as exc:
        raise DispatchError(
            f"ctx 无法判定：herdr agent list 不可用（{exc}）——环境错误，"
            "不按 ctx 未知放行", 3) from exc
    entry = next((a for a in agents if a.get("name") == name), None)
    if entry is None:
        return None, f"目标 {name} 不在本机 herdr agent list"
    pane, cwd, session = crew_util.agent_ctx_keys(entry)
    if not pane and not session:
        return None, f"目标 {name} 缺 pane_id/session"
    if root is None:
        return None, f"目标 {name} 缺 root，无法定位 statusline ctx 文件"
    crew = crew_dir(root)
    ctx_k, note = crew_util.read_ctx_file(
        crew, pane=pane, cwd=cwd, session=session)
    if ctx_k is not None:
        return ctx_k / 1000.0, note
    last_k, last_note = crew_util.read_ctx_last_known(
        crew, pane=pane, session=session)
    if last_k is not None:
        ratio = last_k / 1000.0
        return ratio, (
            f"目标 {name}（pane {pane}）ctx 未知：{note}；最后已知 ctx "
            f"{last_k:g}k/1M（{last_note}）；last_known={ratio:.0%}")
    where = f"pane {pane}" if pane else f"session {session}"
    return None, f"目标 {name}（{where}）ctx 未知：{note}；last_known=无"


def _format_ctx_ratio(ratio: float | None) -> str:
    return "未知" if ratio is None else f"{ratio:.0%}"


def _ctx_snapshot_from_keys(keys: tuple[str, str, str],
                            root: Path) -> dict:
    """按 (pane, cwd, session) 读一次 statusline ctx 快照（不读屏）。"""
    pane, cwd, session = keys
    snapshot: dict = {"ratio": None, "ts": None, "file": None, "note": ""}
    if not pane and not session:
        snapshot["note"] = "缺 pane_id/session"
        return snapshot
    try:
        crew = crew_dir(root)
    except CrewPathsError as exc:
        snapshot["note"] = f"运行时目录不可用：{exc}"
        return snapshot
    ctx_k, note = crew_util.read_ctx_file(
        crew, pane=pane, cwd=cwd, session=session)
    snapshot["note"] = note
    if note.startswith("statusline 文件 "):
        name = note[len("statusline 文件 "):].strip()
        snapshot["file"] = name
        try:
            record = json.loads(
                (crew / crew_util.CTX_DIR_NAME / name).read_text(
                    encoding="utf-8"))
            snapshot["ts"] = crew_util.parse_iso_epoch(record.get("ts"))
        except (OSError, ValueError, AttributeError):
            snapshot["ts"] = None
    if ctx_k is not None:
        snapshot["ratio"] = ctx_k / 1000.0
    return snapshot


def worker_ctx_snapshot(name: str, root: Path) -> dict:
    """目标 agent 的 statusline ctx 快照（ratio/file/ts/keys）；不读屏。

    compact 投递前捕获基线、投递后按同一 keys 轮询刷新。herdr agent list
    不可用/目标缺失时返回 ratio=None 与 note（等待侧按未刷新处理）。
    """
    from .herdr import herdr_agents

    try:
        agents = herdr_agents()
    except DispatchError as exc:
        return {"ratio": None, "ts": None, "file": None, "keys": None,
                "note": f"herdr agent list 不可用：{exc}"}
    entry = next((a for a in agents if a.get("name") == name), None)
    if entry is None:
        return {"ratio": None, "ts": None, "file": None, "keys": None,
                "note": f"目标 {name} 不在本机 herdr agent list"}
    keys = crew_util.agent_ctx_keys(entry)
    snapshot = _ctx_snapshot_from_keys(keys, root)
    snapshot["keys"] = keys
    return snapshot


def compact_refresh_timeout() -> float:
    """compact 刷新等待上限（秒）：env 覆盖 > 默认常量；0=跳过等待。"""
    raw = os.environ.get("CREW_COMPACT_REFRESH_TIMEOUT")
    if raw is not None and str(raw).strip():
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    return COMPACT_REFRESH_TIMEOUT_SECONDS


def _ctx_refreshed(baseline: dict, current: dict) -> bool:
    """statusline 是否已刷新：未知→已知，或 used_percentage 相对基线变化。"""
    ratio = current.get("ratio")
    if ratio is None:
        return False
    base_ratio = baseline.get("ratio")
    if base_ratio is None:
        return True
    return ratio != base_ratio


def wait_compact_ctx_refresh(agent: str, root: Path, baseline: dict,
                             timeout: float | None = None,
                             poll: float | None = None) -> dict:
    """compact 投递后有界等待 statusline ctx 刷新（T275/FB-157）。

    返回 {status: refreshed|timeout|skipped, before, after, waitedSeconds,
    timeoutSeconds, reason}；超时不无限挂，也不改变投递成功语义。
    """
    _ = agent
    limit = compact_refresh_timeout() if timeout is None else max(
        0.0, float(timeout))
    interval = (COMPACT_REFRESH_POLL_SECONDS if poll is None
                else max(0.01, float(poll)))
    before = baseline.get("ratio")
    started = time.monotonic()
    result = {
        "status": "skipped",
        "before": before,
        "beforeCtx": _format_ctx_ratio(before),
        "after": None,
        "afterCtx": None,
        "waitedSeconds": 0.0,
        "timeoutSeconds": limit,
    }
    if limit <= 0:
        result["reason"] = "compact 刷新等待已关闭（CREW_COMPACT_REFRESH_TIMEOUT=0）"
        return result
    keys = baseline.get("keys")
    if not isinstance(keys, tuple) or (not keys[0] and not keys[2]):
        result.update(status="timeout",
                      reason=baseline.get("note") or "缺 pane/session，无法匹配状态行")
        return result
    deadline = started + limit
    current = _ctx_snapshot_from_keys(keys, root)
    while True:
        if _ctx_refreshed(baseline, current):
            result.update(
                status="refreshed", after=current.get("ratio"),
                afterCtx=_format_ctx_ratio(current.get("ratio")),
                waitedSeconds=round(time.monotonic() - started, 3),
                file=current.get("file"))
            return result
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(interval, remaining))
        current = _ctx_snapshot_from_keys(keys, root)
    result.update(
        status="timeout", after=current.get("ratio"),
        afterCtx=_format_ctx_ratio(current.get("ratio")),
        waitedSeconds=round(time.monotonic() - started, 3),
        file=current.get("file"),
        reason=current.get("note") or "状态行未刷新")
    return result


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


def _ctx_label(ratio: float | None, fallback: bool) -> str:
    if ratio is None:
        return "ctx 未知"
    if fallback:
        return f"最后已知 ctx {ratio:.0%}"
    return f"ctx {ratio:.0%}"


def _firstmate_ctx_gate(  # noqa: PLR0913
        name: str, ratio: float | None, reason: str,
        label: str, *, fallback: bool, warn: float,
        handoff: float, compact: bool) -> tuple[float | None, str]:
    if ratio is None:
        return None, (f"ctx 未知（{reason}）——firstmate 编排角色未知放行+告警"
                      "（agent-log 留痕，请人工确认目标状态；last_known=无）")
    if ratio >= handoff:
        raise DispatchError(
            f"目标 firstmate {name} {label} ≥{handoff:.0%} 交接线："
            "停止派新切片；请其完成当前切片后按交接通道移交"
            "（`crew msg write --status done --to <helm> --via herdr`），"
            "并换副舵（启动新副舵接替）。", 1)
    if ratio >= warn:
        if compact:
            return ratio, (
                f"{label}（firstmate compact 投递放行；{reason}；"
                f"last_known={ratio:.0%}）")
        raise DispatchError(
            f"目标 firstmate {name} {label} ≥{warn:.0%} 预警线："
            "停止接新切片；请其完成当前切片后按交接通道移交"
            "（`crew msg write --status done --to <helm> --via herdr`），"
            "或先降低上下文再续派。", 1)
    if fallback:
        return ratio, (
            f"{reason}——firstmate 编排角色未知放行+告警（agent-log 留痕，"
            f"请人工确认目标状态；last_known={ratio:.0%}）")
    return ratio, f"ctx {ratio:.0%}"


def _worker_ctx_gate(  # noqa: PLR0913
        name: str, ratio: float | None, reason: str,
        label: str, *, fallback: bool,
        compact: bool) -> tuple[float | None, str]:
    if ratio is None:
        return None, (f"ctx 未知（{reason}）——未知放行（T223；"
                      "审计 ctx_unknown_allowed=1，last_known=无）")
    fallback_note = "（statusline 未知，按最后已知水位判定）" if fallback else ""
    if ratio >= WORKER_CTX_REBUILD:
        raise DispatchError(
            f"目标 {name} {label} ≥60%：拒绝派活，请关闭该工位并重建"
            f"（冷启动新工位）后再派{fallback_note}。" + COMPACT_CHECKLIST, 1)
    if ratio > WORKER_CTX_COMPACT:
        if compact:
            if fallback:
                return ratio, (
                    f"{label}（compact 投递放行；{reason}；"
                    f"last_known={ratio:.0%}）")
            return ratio, f"ctx {ratio:.0%}（compact 投递放行）"
        raise DispatchError(
            f"目标 {name} {label} >40%：拒绝派新切片，先让 worker "
            f"/compact（用 `crew dispatch prompt --agent {name} --compact` 投递，"
            "compact 前按保真清单写全 plan/progress/findings），"
            f"compact 后重试{fallback_note}。" + COMPACT_CHECKLIST, 1)
    if fallback:
        return ratio, (f"{reason}——未知放行（T223；审计 ctx_unknown_allowed=1，"
                       f"last_known={ratio:.0%}）")
    return ratio, f"ctx {ratio:.0%}"


def check_worker_ctx(name: str, role: str | None,  # noqa: PLR0913
                     allow_unknown: bool, compact: bool = False,
                     *, root: Path | None = None,
                     warn_threshold: float | None = None,
                     handoff_threshold: float | None = None
                     ) -> tuple[float | None, str]:
    """T69① worker ctx 阈值门；超阈时抛 DispatchError（rc=1）。

    T223/T334：无新鲜 statusline 时回退目标 (pane, session) 最后已知水位并走
    同一阈值门；确无记录才未知放行（调用方审计 ctx_unknown_allowed=1）。
    firstmate 阈值读 helm.ctxWarn/ctxHandoff；compact 超预警线放行、达交接线不豁免。
    """
    role_l = str(role or "").strip().lower()
    if role_l == "helm":
        return None, ("编排角色（helm）非切片 worker：ctx 归总舵交接机制，"
                      "跳过 worker 门")
    is_firstmate = role_l == "firstmate"
    warn = handoff = None
    if is_firstmate:
        if warn_threshold is None or handoff_threshold is None:
            if root is None:
                raise DispatchError(
                    "firstmate ctx 阈值缺失且未提供 root：拒绝静默回落 worker "
                    "40/60（传 root 读 helm.ctxWarn/ctxHandoff）", 1)
            warn_threshold, handoff_threshold = _firstmate_ctx_thresholds(root)
        warn, handoff = float(warn_threshold), float(handoff_threshold)
    ratio, reason = worker_ctx_ratio(name, root=root)
    fallback = "最后已知 ctx" in reason
    label = _ctx_label(ratio, fallback)
    if is_firstmate:
        return _firstmate_ctx_gate(
            name, ratio, reason, label, fallback=fallback,
            warn=warn, handoff=handoff, compact=compact)
    return _worker_ctx_gate(
        name, ratio, reason, label, fallback=fallback, compact=compact)
