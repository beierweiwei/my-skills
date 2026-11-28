#!/usr/bin/env python3
"""配置读取与默认值（唯一实现）：orchestration.json 合并、重复常量收口。

只依赖 stdlib；默认值取各脚本的并集（缺键由调用方按需覆盖）。
"""

from __future__ import annotations

import json
from pathlib import Path

CONFIG_REL = ".planning/orchestration.json"

# 重复常量（唯一来源）
CAPACITY_WARN_DEFAULT = 7
CAPACITY_HARD_DEFAULT = 10
WAKE_TTL_SECONDS = 7200
HANDOFF_CTX_OBSERVE_MINUTES = 15
BLOCKED_REPEAT_MINUTES = 15
BLOCKED_GRACE_MINUTES = 30
WAKE_COOLDOWN_MINUTES = 10
PENDING_HEARTBEAT_MINUTES = 15
APPROVAL_WAIT_MINUTES = 15
APPROVAL_REPEAT_MINUTES = 30
APPROVAL_GRACE_MINUTES = 60
APPROVAL_MAX_AGE_MINUTES = 240
IDLE_WAKE_ROUNDS = 0
HELM_MISSING_ROUNDS = 3
CTX_WARN = 0.4
CTX_HANDOFF = 0.6

DEFAULT_CONFIG: dict = {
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
    "helm": {"ctxWarn": CTX_WARN, "ctxHandoff": CTX_HANDOFF, "tabLabel": "总舵",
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
        "idleWakeRounds": IDLE_WAKE_ROUNDS,
        "wakeMode": "notify",
        "focusedEmptyInject": False,
        "helmMissingRounds": HELM_MISSING_ROUNDS,
    },
    "capacity": {"warn": CAPACITY_WARN_DEFAULT, "hard": CAPACITY_HARD_DEFAULT},
    "agents": {},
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


def load_config(root: Path, *, defaults: dict | None = None,
                config_rel: str = CONFIG_REL) -> dict:
    """读取并合并配置；文件缺失/损坏返回默认值（调用方可自行打印警告）。"""
    base = deep_merge(DEFAULT_CONFIG, defaults or {})
    try:
        data = json.loads((Path(root) / config_rel).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return base
    if not isinstance(data, dict):
        return base
    return deep_merge(base, data)
