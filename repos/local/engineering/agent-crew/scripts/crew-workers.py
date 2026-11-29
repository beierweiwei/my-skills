#!/usr/bin/env python3
"""在跑工位单一口径命令（T130）：同一时刻三源核对，回答「有没有工位在跑」。

唯一判定实现在 `crew_workers.py`；本脚本只做参数解析与输出，供总舵/大副在
汇报或响应 guard 叫醒前现场取证 —— 禁止凭早前一次采样推断。

用法：
  python3 scripts/crew-workers.py --active          # 只列在跑工位
  python3 scripts/crew-workers.py --json            # 全量 JSON（含 reasons/后台 shell）
  python3 scripts/crew-workers.py --crew-dir <crew> # 显式指定运行时目录

判定要点：
- 枚举 `<crew-dir>/dispatch-agents.json` 托管工位（role=helm 不计）；
- `working` 或在途（后台 shell 仍在跑 / 未消费回执 / 排队任务）即 active；
- 读不到的状态标 unknown（不默认 idle）；Herdr 不可用退出码 3，仍打印全量 unknown。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import crew_workers  # noqa: E402  # 在跑判定唯一实现

EXIT_OK, EXIT_UNKNOWN = 0, 3


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="在跑工位单一口径（Herdr 状态 + 后台 shell + 未消费回执/在途任务）")
    parser.add_argument("--root", help="仓根（含 .git）；默认从 cwd 向上查找")
    parser.add_argument("--crew-dir", help="crew 运行时目录（默认 <git-common-dir>/crew）")
    parser.add_argument("--active", action="store_true", help="只列 active 工位")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = crew_workers.collect(args.root, crew_dir=args.crew_dir)
    except Exception as exc:  # noqa: BLE001 - 取数失败给出可读错误
        print(f"crew-workers: 取数失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_UNKNOWN
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(crew_workers.format_text(result, active_only=args.active))
    return EXIT_OK if result.get("agents_ok", True) else EXIT_UNKNOWN


if __name__ == "__main__":
    sys.exit(main())
