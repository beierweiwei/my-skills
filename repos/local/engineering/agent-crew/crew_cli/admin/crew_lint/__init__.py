"""admin.crew_lint 域：技能资产静态校验（T273 P2 自 scripts/crew-lint*.py 迁入）。"""

from __future__ import annotations

from ...ops._facade import install_facade

install_facade(
    __name__,
    ("core", "docs", "roles", "cli"),
    {"main": "cli", "build_parser": "cli"},
)
