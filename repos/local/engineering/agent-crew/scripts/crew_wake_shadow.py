#!/usr/bin/env python3
"""crew_wake_shadow.py — T233 M1 影子采集公共层（只审计，不接线执行）。

- `shadow_mode(root)` 只读 `.planning/orchestration.json` 的 `wakeEngine.mode`；
  默认 `off`，仅 `shadow` 采集（`on` 归 M2，不在本层执行）。
- `record(...)` 调 `decide_wake` 并把审计追加到 `<crew-dir>/wake-decisions.jsonl`；
  任何异常吞掉并尽力记 `wake-shadow-error`，绝不影响旧路径。
- 不接收消息正文/屏幕原文，只接收短 reason 标签；不执行注入。
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from crew_wake import (  # noqa: E402
    PendingView, WakeConfig, decide_wake,
)
from crew_wake_core import verdict_state  # noqa: E402

AUDIT_NAME = "wake-decisions.jsonl"
SHADOW_MODES = ("shadow",)


def sha16(text: str) -> str:
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class ShadowSettings:
    """每事件只读一次配置的判定结果。"""

    mode: str = "off"
    helm_targets: tuple[str, ...] = ()

    @property
    def enabled(self) -> bool:
        return self.mode in SHADOW_MODES


def settings(root: str | Path | None = None) -> ShadowSettings:
    """读配置；任何失败按 `off`（关配置即停）。每事件调用一次即可复用。"""
    base = Path(root) if root else Path.cwd()
    try:
        data = json.loads((base / ".planning" / "orchestration.json")
                          .read_text(encoding="utf-8"))
        engine = data.get("wakeEngine") if isinstance(data, dict) else None
        mode = str((engine or {}).get("mode") or "off").strip().lower()
        helm = str((data.get("helm") or {}).get("agentName") or "")
    except (OSError, ValueError, AttributeError):
        return ShadowSettings()
    if mode not in ("off", "shadow", "on"):
        mode = "off"
    return ShadowSettings(mode=mode,
                          helm_targets=(helm,) if helm else ())


def shadow_mode(root: str | Path | None = None) -> str:
    return settings(root).mode


def enabled(root: str | Path | None = None) -> bool:
    return settings(root).enabled


def episode_event_id(*, edges=(), receipt_ids=(), blocked=(), approval=()) -> str:
    material = sorted(
        [f"edge:{item}" for item in edges]
        + [f"receipt:{item}" for item in receipt_ids]
        + [f"blocked:{item}" for item in blocked]
        + [f"approval:{item}" for item in approval])
    return "episode:" + sha16("|".join(material))


def _append(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(line)
        handle.flush()  # 不逐条 fsync：旧动作已完成，审计不得回压主循环


def record(root: str | Path | None, crew_dir: str | Path, *,
           channel: str, target: str, reason: str, event_id: str,
           legacy_action: str | None = None, verdict: dict | None = None,
           agent_status: str = "unknown", receipt_status: str | None = None,
           approval_open: bool = False, pending: PendingView | None = None,
           edges=(), focused: bool | None = None, ctx: int | None = None,
           web_client: bool | None = None, pane: str | None = None,
           cfg: WakeConfig | None = None, now: float | None = None,
           settings_obj: ShadowSettings | None = None,
           audit_extra: dict | None = None) -> dict | None:
    """采集一次影子决策；失败静默（最多记错误审计），返回落盘记录或 None。"""
    if root is None:
        candidate = Path(crew_dir).resolve()
        root = Path.cwd()
        for _ in range(3):
            candidate = candidate.parent
            if (candidate / ".planning" / "orchestration.json").is_file():
                root = candidate
                break
    state = settings_obj or settings(root)
    if not state.enabled:
        return None
    if cfg is None:
        cfg = WakeConfig(helm_targets=state.helm_targets)
    path = Path(crew_dir) / AUDIT_NAME
    try:
        decision = decide_wake(
            target, reason, channel=channel, event_id=event_id,
            agent_status=agent_status, receipt_status=receipt_status,
            approval_open=approval_open, pending=pending, verdict=verdict,
            focused=focused, ctx=ctx, web_client=web_client,
            cfg=cfg, now=time.time() if now is None else float(now))
        item = decision.audit_record()
        item.update({
            "shadow": True,
            "legacy_action": legacy_action,
            "event_id": event_id,
            "pane": pane,
            "verdict_state": verdict_state(verdict),
        })
        if audit_extra:
            item.update(audit_extra)
        _append(path, item)
        return item
    except Exception as exc:  # noqa: BLE001 - 影子异常绝不影响旧路径
        try:
            _append(path, {
                "ts": time.time(), "kind": "wake-shadow-error",
                "channel": channel, "target": target,
                "reason_code": "shadow-error",
                "error": type(exc).__name__,
            })
        except OSError:
            pass
        return None


def compare(records: list[dict]) -> dict:
    """按 reason_code 分类统计新旧差异；`legacy_action` 为空记 uncompared。"""
    stats: dict[str, dict] = {}
    for record in records:
        if record.get("kind") or record.get("shadow") is False:
            continue
        code = str(record.get("reason_code") or "unknown")
        bucket = stats.setdefault(code, {
            "count": 0, "agree": 0, "mismatch": 0, "uncompared": 0,
            "pairs": {},
        })
        bucket["count"] += 1
        legacy = record.get("legacy_action")
        decision = record.get("decision")
        if not legacy:
            bucket["uncompared"] += 1
        elif str(legacy) == str(decision):
            bucket["agree"] += 1
        else:
            bucket["mismatch"] += 1
            pair = f"{legacy}->{decision}"
            bucket["pairs"][pair] = bucket["pairs"].get(pair, 0) + 1
    return stats
