#!/usr/bin/env python3
"""crew_wake_shadow_msg.py — T233 M1 crew-msg 回执推送影子适配（只审计）。

在 `_guard_injection` 返回后采集事实；旧硬门、inbox 兜底与注入路径不改。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import crew_wake_shadow as shadow  # noqa: E402


def receipt(crew_dir, *, target: str, receipt_id: str,
            receipt_status: str | None, agent_status: str,
            focused: bool | None, legacy_action: str | None,
            pane: str | None = None, settings_obj=None):
    return shadow.record(
        None, crew_dir, channel="crew-msg", target=target,
        reason="crew-msg-receipt", event_id=f"receipt:{receipt_id}",
        legacy_action=legacy_action, receipt_status=receipt_status,
        agent_status=agent_status, focused=focused, pane=pane,
        settings_obj=settings_obj)
