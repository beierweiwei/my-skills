"""ops 域：接口/公共操作（L6，可依赖下方各域；T272 P2）。

旧入口 crew-ops / crew_ops_ext 迁入本包：ops_core（只读查询 + handoff 读写 +
L0 地图）与 ops_ext（wait/plan/progress/receipt verify/agent show）；本文件为
facade，按名查找并兼容旧单模块属性读写/打桩语义。
"""

from __future__ import annotations

from ._facade import install_facade

install_facade(
    __name__,
    ("ops_core", "ops_ext"),
    {"main": "ops_core", "build_parser": "ops_core"},
)
