#!/usr/bin/env python3
"""guard 检测规则（纯函数，唯一实现）：叫醒条件、handoff 相位、reclaim 窗口。

不依赖 herdr/文件，仅供 crew-guard 入口与单测使用；行为与原内联判断一致。
"""

from __future__ import annotations

HANDOFF_WINDOW_PHASES = ("warn", "started")
RECLAIM_ALLOWED_STATUSES = ("", "idle", "done", "unknown")


def wake_condition(has_pending: bool, running: list, claude_runs: list,
                   active_workers: list | None = None) -> bool:
    """有待办且无在跑 worker（含 claude run / 在途工位）才进入两轮 debounce。

    T130：`active_workers` 是 crew_workers 三源判定的非 working 在途工位
    （done+后台 shell / 未消费回执 / 排队任务 / unknown）；非空同样不算空闲。
    """
    return (bool(has_pending) and not running and not claude_runs
            and not active_workers)


def next_consecutive(previous: int, condition: bool) -> int:
    """连续满足轮数：满足 +1，否则清零。"""
    return previous + 1 if condition else 0


def is_handoff_window(phase: str | None) -> bool:
    """换舵窗口：phase=warn/started 时不累计退出/缺失。"""
    return str(phase or "") in HANDOFF_WINDOW_PHASES


def reclaim_status_allowed(status: str | None) -> bool:
    """旧 helm 可回收的状态：空/idle/done/unknown（working/blocked 永不回收）。"""
    return str(status or "") in RECLAIM_ALLOWED_STATUSES
