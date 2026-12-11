#!/usr/bin/env python3
"""crew_wake.py — T233 统一唤醒投递决策引擎入口（M0，不接线）。

纯决策见 `crew_wake_core.py`，状态仓见 `crew_wake_store.py`；本模块只做稳定导出。
`verdict` 接口：真实 `crew_prompt_box` 输出键为 `verdict`（兼容旧 `state`）；
第二趟清空复核由适配器传 `rechecked=True`（或 `clear_attempted=True`）标记。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

from crew_wake_core import (  # noqa: E402,F401
    ACTION_ESCALATE, ACTION_FORCE, ACTION_INBOX, ACTION_INJECT, ACTION_RECHECK,
    ACTION_WAIT, ACTIVE_PHASES, BUSY_STATUSES, CHANNEL_ALIASES,
    CHANNEL_POLICIES, DEFAULT_POLICY, STATE_VERSION, TERMINAL_PHASES,
    TRANSPORT_POLICY, VERDICT_STATES, ChannelPolicy, EdgeRef, PendingView,
    WakeConfig, WakeDecision, decide_wake, normalize_channel, owns_channel,
    policy_for, state_key, verdict_state,
)
from crew_wake_store import Lease, WakeItem, WakeStore  # noqa: E402,F401

__all__ = [
    "ACTION_ESCALATE", "ACTION_FORCE", "ACTION_INBOX", "ACTION_INJECT",
    "ACTION_RECHECK", "ACTION_WAIT", "ACTIVE_PHASES", "BUSY_STATUSES",
    "CHANNEL_ALIASES", "CHANNEL_POLICIES", "DEFAULT_POLICY", "STATE_VERSION",
    "TERMINAL_PHASES", "TRANSPORT_POLICY", "VERDICT_STATES", "ChannelPolicy",
    "EdgeRef", "PendingView", "WakeConfig", "WakeDecision", "decide_wake",
    "normalize_channel", "owns_channel", "policy_for", "state_key",
    "verdict_state", "Lease", "WakeItem", "WakeStore",
]
