"""admin.init 域：安装/初始化（T273 P2 自 scripts/init.py 迁入）。

按职责拆分为 common/backup/roles/check/write/cli 子模块；本文件为包 facade，
保证旧单模块属性读写与打桩语义兼容（薄委托 scripts/init.py 依赖）。
"""

from __future__ import annotations

from ...ops._facade import install_facade

install_facade(
    __name__,
    ("common", "backup", "roles", "check", "write", "cli"),
    {"main": "cli", "run": "cli", "build_parser": "cli"},
)
