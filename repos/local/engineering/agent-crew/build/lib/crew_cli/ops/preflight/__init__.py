"""preflight 域：轮次预检（T272 P2，迁自 scripts/crew-preflight.py）。

按职责拆分 common（常量/wake/ctxalert/inbox）/checks（运行时检查）/
ticket（--ticket 工单校验）/render（聚合与渲染）/cli（参数与入口）；本文件为
facade，兼容旧单模块属性读写/打桩语义。
"""

from __future__ import annotations

from .._facade import install_facade

install_facade(
    __name__,
    ("common", "checks", "ticket", "render", "cli"),
    {"main": "cli", "build_parser": "cli", "render_summary": "cli",
     "render_text": "render", "collect_checks": "render"},
)
