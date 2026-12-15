#!/usr/bin/env python3
"""CTX-HANDOFF S1 CLI：快照生成 / 首报读取 / 校验 / degraded 观测（原 crew-handoff.py）。

用法：
  python3 scripts/crew-handoff.py write [--flow F ...] [--json]
  python3 scripts/crew-handoff.py read [--runtime claude|qoder|opencode] [--ctx N] [--json] [--strict]
  python3 scripts/crew-handoff.py check [--json]
  python3 scripts/crew-handoff.py degraded [--json]
  python3 scripts/crew-handoff.py observe --ctx N [--dispatch N] [--calls N] [--json]
"""  # noqa: E501

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..core import paths as crew_paths
from . import handoff_model as crew_handoff


def _resolve_root(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).resolve()
    cur = Path.cwd().resolve()
    for candidate in [cur, *cur.parents]:
        if (candidate / ".planning").is_dir():
            return candidate
    return Path(__file__).resolve().parents[2]


def _cmd_write(args, root: Path) -> int:
    result = crew_handoff.write_all(root, only=args.flow)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"snapshots: {', '.join(result.get('flows') or []) or '无'}")
        if result.get("portfolio"):
            print(f"portfolio: {result['portfolio']}")
        for error in result.get("errors") or []:
            print(f"error: {error}", file=sys.stderr)
    return 0 if result.get("ok", True) else 1


def _cmd_read(args, root: Path) -> int:
    result = crew_handoff.read_pickup(
        root, runtime=args.runtime, ctx=args.ctx, strict=args.strict)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(crew_handoff.render_pickup_text(result))
    return 0 if not result["degraded"].get("block") else 2


def _cmd_check(args, root: Path) -> int:
    result = crew_handoff.check_snapshots(root)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"snapshots: {'ok' if result['ok'] else 'invalid'}")
        for flow, issues in result["flows"].items():
            print(f"- {flow}: {', '.join(issues) or 'ok'}")
    return 0 if result["ok"] else 1


def _cmd_degraded(args, root: Path) -> int:
    path = crew_handoff.resolve_crew_dir(root) / crew_handoff.DEGRADED_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    if args.json:
        print(json.dumps({"path": str(path), "rows": data},
                         ensure_ascii=False, indent=2))
    else:
        print(f"path: {path}")
        for flow, row in data.items():
            print(f"- {flow}: count={row.get('count')} "
                  f"first_at={row.get('first_at')} last_at={row.get('last_at')}")
    return 0


def _cmd_observe(args, root: Path) -> int:
    row = {
        "kind": "post-report-15m", "ctx": args.ctx,
        "dispatch": args.dispatch, "calls": args.calls,
    }
    crew_handoff.record_observation(root, row)
    if args.json:
        print(json.dumps({"ok": True, **row}, ensure_ascii=False, indent=2))
    else:
        print("observed")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="crew-handoff.py",
        description="CTX-HANDOFF S1：交接快照与首报读取（只读聚合 + 原子写）")
    parser.add_argument("--root", help="目标仓根（默认 cwd 向上找 .planning）")
    sub = parser.add_subparsers(dest="command", required=True)

    write = sub.add_parser("write", help="生成活跃流 handoff-state.md 与 portfolio 索引")
    write.add_argument("--flow", action="append", help="限定流（可重复；默认全部活跃流）")
    write.add_argument("--json", action="store_true")
    write.set_defaults(func=_cmd_write)

    read = sub.add_parser("read", help="首报最小读取：单流不读 portfolio；≤2 命令")
    read.add_argument("--runtime", choices=("claude", "qoder", "opencode"),
                      default="claude")
    read.add_argument("--ctx", type=int, help="首报当前上下文 token（观测）")
    read.add_argument("--strict", action="store_true",
                      help="degraded 连续 2 次时返回 block=true（S1 默认只观测）")
    read.add_argument("--json", action="store_true")
    read.set_defaults(func=_cmd_read)

    check = sub.add_parser("check", help="校验快照必填/上限/TTL（不写文件）")
    check.add_argument("--json", action="store_true")
    check.set_defaults(func=_cmd_check)

    degraded = sub.add_parser("degraded", help="查看 handoff-degraded.json")
    degraded.add_argument("--json", action="store_true")
    degraded.set_defaults(func=_cmd_degraded)

    observe = sub.add_parser("observe", help="记录首报后 15 分钟指标")
    observe.add_argument("--ctx", type=int)
    observe.add_argument("--dispatch", type=int, default=0)
    observe.add_argument("--calls", type=int, default=0)
    observe.add_argument("--json", action="store_true")
    observe.set_defaults(func=_cmd_observe)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = _resolve_root(args.root)
    try:
        return args.func(args, root)
    except crew_paths.CrewPathsError as exc:
        print(f"crew 路径解析失败：{exc}", file=sys.stderr)
        return 1
    except crew_handoff.HandoffStateError as exc:
        print(f"快照校验失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
