"""admin.doctor 域：只读体检（T273 P2 自 scripts/doctor.py 迁入）。

检查按 A–H 域拆 mixin 子模块，cli 组合 Doctor；本文件为包 facade，保证旧单模块
属性读写与打桩语义兼容（薄委托 scripts/doctor.py 依赖）。
"""

from __future__ import annotations

from ...ops._facade import install_facade

install_facade(
    __name__,
    ("common", "schema", "base", "manifest", "docs", "role", "runtime", "ops",
     "install", "cli"),
    {"main": "cli", "build_parser": "cli", "Doctor": "cli"},
)
