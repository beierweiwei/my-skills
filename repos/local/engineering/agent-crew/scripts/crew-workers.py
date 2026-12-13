#!/usr/bin/env python3
"""在跑工位单一口径命令（T130/T133）：同一时刻三源核对，回答「有没有在跑」。

唯一判定实现在 `crew_workers.py`；本脚本只做参数解析与输出，供总舵/大副在
汇报或响应 guard 叫醒前现场取证 —— 禁止凭早前一次采样推断。

用法：
  python3 scripts/crew-workers.py                   # 默认只列 active 工位
  python3 scripts/crew-workers.py --all             # 全量（含 idle/missing/历史）
  python3 scripts/crew-workers.py --json            # JSON（含 claudeRuns/后台 shell）
  python3 scripts/crew-workers.py --crew-dir <crew> # 显式指定运行时目录

判定要点（与 G4 三源一致）：
- Herdr `agent_status=working`；
- `<crew-dir>/runs/` 存活注册（headless `crew-claude.py run`，存活 pid + cmdline 校验）；
- 后台 shell 仍在跑 / 未消费回执 / 排队任务；
- 计数去重：活跃工位 pane 前台进程 pid 与 runs 注册 pid 相同 → 同一物理 run 只计
  一次（优先算工位，明细标「已并入工位」）；拿不到 pid 时各源相加、不去重；
- 读不到的状态标 unknown（不默认 idle）；Herdr 不可用或 runs 注册不可读退出码 3，
  仍打印已取得的明细。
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
        description="在跑工位单一口径（Herdr 状态 + `crew-claude.py run` 存活注册"
                    " + 后台 shell + 未消费回执/在途任务）")
    parser.add_argument("--root", help="仓根（含 .git）；默认从 cwd 向上查找")
    parser.add_argument("--crew-dir", help="crew 运行时目录（默认 <git-common-dir>/crew）")
    parser.add_argument("--all", action="store_true", help="全量（默认只看 active）")
    parser.add_argument("--active", action="store_true",
                        help="兼容旧参数：只列 active（现为默认）")
    parser.add_argument("--json", action="store_true",
                        help="输出 JSON（含 claudeRuns 明细与 runs_unknown）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = crew_workers.collect(args.root, crew_dir=args.crew_dir)
    except Exception as exc:  # noqa: BLE001 - 取数失败给出可读错误
        print(f"crew-workers: 取数失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_UNKNOWN
    if args.json:
        # P1-3：JSON 与文本同一 active 默认；--all 才输出全量。
        if not args.all:
            result = dict(result)
            result["workers"] = [worker for worker in result.get("workers") or []
                                 if worker.get("active")]
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(crew_workers.format_text(result, active_only=not args.all))
    ok = result.get("agents_ok", True) and not result.get("runs_unknown")
    return EXIT_OK if ok else EXIT_UNKNOWN


if __name__ == "__main__":
    sys.exit(main())
