#!/usr/bin/env python3
"""测试专用 CLI 入口：子进程执行 ``crew_cli``（不依赖 cwd / PYTHONPATH）。

用法等价：``python3 tests/_crew_entry.py <命令与参数...>``；
``--module crew_cli.x.y`` 运行内部模块 ``__main__``（历史人工抽查入口）。
"""

from __future__ import annotations

import sys
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))


def main() -> int:
    argv = sys.argv[1:]
    if argv and argv[0].startswith("__crew_skill_root__="):
        import os  # noqa: PLC0415

        os.environ["CREW_LEGACY_SKILL_DIR"] = argv[0].split("=", 1)[1]
        argv = argv[1:]
    if argv and argv[0] == "--module":
        from _support import module_entry  # noqa: PLC0415

        return module_entry(argv[1:])
    from crew_cli.cli import main as cli_main  # noqa: PLC0415

    return int(cli_main(argv))


if __name__ == "__main__":
    raise SystemExit(main())
