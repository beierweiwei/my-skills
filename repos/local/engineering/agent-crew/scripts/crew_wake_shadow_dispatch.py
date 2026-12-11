#!/usr/bin/env python3
"""crew_wake_shadow_dispatch.py — T233 M1 dispatch notify 影子适配（只审计）。

在 `_notify_deliver` 返回后采集事实；旧硬门与注入路径不改。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import crew_wake_shadow as shadow  # noqa: E402
from crew_paths import crew_dir  # noqa: E402


def notify(root, *, target: str, notification_ref: str,
           agent_status: str, approval_open: bool, focused: bool | None,
           legacy_action: str | None, pane: str | None = None,
           settings_obj=None):
    event_id = "notify:" + shadow.sha16(notification_ref)
    return shadow.record(
        root, crew_dir(root), channel="dispatch-notify",
        target=target, reason="dispatch-notify", event_id=event_id,
        legacy_action=legacy_action, agent_status=agent_status,
        approval_open=approval_open, focused=focused, pane=pane,
        settings_obj=settings_obj)
