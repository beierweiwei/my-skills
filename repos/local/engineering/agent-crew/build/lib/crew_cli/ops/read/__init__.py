"""read 域：统一读入口（T272 P2，迁自 scripts/crew-read.py）。

按职责拆分 cli（角色/规则/回执/证据/agents/task/handoff）与 history（历史感知）；
本文件为 facade，兼容旧单模块属性读写/打桩语义。
"""

from __future__ import annotations

from .._facade import install_facade

install_facade(
    __name__,
    ("common", "cli", "history"),
    {"main": "cli", "build_parser": "cli"},
)
