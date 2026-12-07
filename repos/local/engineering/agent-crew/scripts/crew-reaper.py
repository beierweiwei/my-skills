#!/usr/bin/env python3
"""窗口对账回收（crew-reaper）：默认 dry-run 只报告，--apply 才安全回收旧总舵/旧 helm。

对账三份数据：dispatch 注册表（`<crew-dir>/dispatch-agents.json`）、现役总舵
（`<crew-dir>/guard.handoff` 优先，registry 中 role=helm 的最新 startedAt 次选）、
herdr 的 tab/pane/agent 现状。多个「总舵」tab 只保留现役；其余仅在全部 pane
为空或 registry agent idle/done、无 working/blocked/unknown、tab 非聚焦、tab
非白名单时，先 `dispatch pane close` 再 `dispatch tab close`。旧 helm agent 残留
（handoff.old / registry 中非现役 helm）按同一安全口径回收；working/blocked/
unknown 永不关闭。无法判定现役（缺 handoff、registry 无 helm、多候选并列、
两源矛盾、字段不一致）→ 只报告，不执行任何关闭。

`--cleanup-queues` 切换到 T164/FB-105 的队列卫生模式：清理失效工位残留的
`<crew-dir>/prompt-queue/<agent>.json(.lock/.inflight-*)` 与失效 dispatch 登记。
默认 dry-run，`--apply` 才归档（`_stale-queue-<日期>/`）并追写审计日志；判定与
安全闸见 `scripts/crew_queue_cleanup.py` 与 `docs/evidence/t164/design.md`。

分工：本脚本只处理「总舵 tab」与「旧 helm agent 残留」；完成流 tab、一般空
pane / 空 tab 的巡检回收仍由 pane-audit 负责（working 永不关、聚焦/白名单跳过、
空 pane 用 process-info 确认空闲交互 shell）。本脚本与 guard/pane-audit 新增的
总舵/旧 helm 回收统一走 dispatch.py；pane-audit 既有的一般空 pane / 空 tab /
完成流 tab 回收仍直写 herdr（存量行为，不在本脚本范围）。

数据源：默认 `herdr tab list` + `pane list` + `agent list`（只读）；`--snapshot
FILE` 注入 fixture JSON（仅 dry-run，与 `--apply` 互斥；不调用 herdr，空 pane
一律按无法确认只报告）。`--apply` 的每个关闭动作都走 `python3 scripts/dispatch.py
--root <root> pane close` / `tab close`；dispatch 调用失败只记录并继续其余安全项，
最终退出码仍为 0。

best-effort 边界：回收基于本轮快照，关闭前不重新取数/二次复检——快照与关闭之间
被人工开始使用的 pane/tab 仍可能被关；workspace 无法定位（快照/字段缺失）时零关闭、
只报告；先跑 dry-run 核对再 --apply。

退出码：0 成功（含无可回收、无法判定现役）；1 参数/数据错误（snapshot/herdr/
registry/crew-dir 读取失败）；2 `--snapshot` 与 `--apply` 同时给出（互斥拒绝，
fixture 快照可能已过期）；参数解析错误也返回 1，不沿用 argparse 的 2。

T167 拆分：入口只保留 CLI 与路由；采集/判定/对账/呈报/执行分别见
`crew_reaper_sources.py` / `crew_reaper_helm.py` / `crew_reaper_reconcile.py` /
`crew_reaper_report.py` / `crew_reaper_execute.py`，公共基础在
`crew_reaper_common.py`。

用法：
  python3 scripts/crew-reaper.py                      # dry-run 只报告
  python3 scripts/crew-reaper.py --apply              # 安全回收旧总舵/旧 helm
  python3 scripts/crew-reaper.py --json --apply       # 机器可读（guard 周期调用）
  python3 scripts/crew-reaper.py --snapshot snap.json --crew-dir <crew-dir> --root .
"""

from __future__ import annotations

import argparse
import json
import subprocess  # noqa: F401  # 兼容：测试 monkeypatch 入口的 subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True  # 不在项目 scripts/ 留 __pycache__
sys.path.insert(0, str(Path(__file__).resolve().parent))
import plan_doc  # noqa: E402,F401  # 兼容旧公共名；plan 解析唯一实现
import herdr_cli  # noqa: E402,F401  # 兼容旧公共名；herdr 解析唯一实现
import crew_queue_cleanup as queue_cleanup  # noqa: E402  # T164 队列卫生唯一实现
import crew_reaper_compose as compose_prune  # noqa: E402  # T176 compose 保留策略
from crew_paths import CrewPathsError, crew_dir as resolve_crew_dir  # noqa: E402
from crew_identity import RegistryHelm, pick_registry_helm  # noqa: E402,F401
from crew_reaper_common import (  # noqa: E402
    ReaperError, _load_pane_audit, pa,
)
from crew_reaper_sources import (  # noqa: E402,F401
    herdr_json, load_live_snapshot, load_registry, load_snapshot, read_handoff,
)
from crew_reaper_helm import (  # noqa: E402,F401
    CurrentHelm, resolve_current_helm, stale_helm_names,
)
from crew_reaper_reconcile import (  # noqa: E402,F401
    Action, HelmTabView, OldHelmFinding, Report, reconcile,
)
from crew_reaper_report import (  # noqa: E402
    DECISION_TEXT, print_report, report_payload,
)
from crew_reaper_execute import (  # noqa: E402
    DISPATCH_PATH, execute_actions, run_dispatch,
)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

class ReaperArgumentParser(argparse.ArgumentParser):
    """参数错误统一返回 1（不沿用 argparse 默认的 2）。"""

    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        print(f"error: {message}", file=sys.stderr, flush=True)
        raise ReaperError(message)


def build_parser() -> argparse.ArgumentParser:
    return ReaperArgumentParser(
        description="窗口对账回收：对账 dispatch 注册表 + 现役总舵（handoff/registry）"
                    "+ herdr pane/tab，默认 dry-run 只报告，--apply 才安全回收残留"
                    "旧总舵 tab / 旧 helm。",
        epilog=(
            "分工：本脚本只处理「总舵 tab」与「旧 helm agent 残留」；完成流 tab、一般空 "
            "pane / 空 tab 的巡检回收仍由 pane-audit 负责（working 永不关、聚焦/白名单"
            "跳过、空 pane 用 process-info 确认空闲交互 shell）。本脚本与 guard/pane-audit "
            "新增的总舵/旧 helm 回收统一走 dispatch.py；pane-audit 既有的一般空 pane / "
            "空 tab / 完成流 tab 回收仍直写 herdr（存量行为，不在本脚本范围）。\n"
            "安全边界：多个总舵 tab 只保留现役；其余仅在全部 pane 为空或 registry agent "
            "idle/done、无 working/blocked/unknown、tab 非聚焦、tab 非白名单时回收；"
            "旧 helm 残留同样只回收 idle/done 且非现役者；现役总舵 tab 永不关闭。\n"
            "跨 workspace：能定位现役总舵所在 workspace 时只对账该 workspace，"
            "其它项目的 tab/agent 一律不触碰（herdr 列表是全局的）；"
            "定位不到 workspace（快照/字段缺失）时零关闭、只报告。\n"
            "无法判定现役：缺 guard.handoff、handoff 上次交接失败（result=failed）、"
            "registry 无 role=helm、多候选并列、handoff/registry/pane 字段矛盾 → 只报告，"
            "不执行任何关闭（退出码仍为 0）。\n"
            "白名单：tab 标签前缀 Captain· / 流程优化· 整体跳过；可用 --whitelist-prefix "
            "追加。\n"
            "数据源：默认 herdr tab/pane/agent list（只读）；--snapshot 注入 fixture JSON"
            "（仅 dry-run，与 --apply 互斥；不调用 herdr，空 pane 一律按无法确认只报告）。\n"
            "关闭动作：统一走 dispatch.py（pane close / tab close），禁止裸 herdr 生命周期；"
            "dispatch 调用失败只记录并继续其余安全项，最终退出码仍为 0。\n"
            "best-effort 边界：回收基于本轮快照，关闭前不重新取数/二次复检——快照与"
            "关闭之间被人工开始使用的 pane/tab 仍可能被关；workspace 无法判定时"
            "零关闭只报告；先跑 dry-run 核对再 --apply。\n"
            "守卫接线：guard 周期调用由 crew-guard 负责（建议 --apply --json，失败只记日志）；"
            "人工一键用 `python3 scripts/crew-reaper.py --apply`。\n"
            "队列卫生（T164/FB-105）：`--cleanup-queues` 只清理失效工位的 "
            "prompt-queue 残留与失效 dispatch 登记；默认 dry-run，`--apply` 才归档到 "
            "_stale-queue-<日期>/ 并追写 queue-cleanup.log.jsonl；agent 仍存活 / pane "
            "仍存在 / helm / inflight 有存活 owner / 新鲜消息无"
            "「同工位、同 task 且回执 ts 不早于消息 ts」的回执一律不动。\n"
            "退出码：0 成功（含无可清理/无法判定现役；逐候选归档失败见 actions=failed）；"
            "1 参数/数据错误或受控 I/O 错误（registry 锁/读取、审计、队列目录准备失败）；"
            "2 --snapshot 与 --apply 互斥；3 --cleanup-queues 时 registry 锁忙（零动作）。\n"
            "示例：python3 scripts/crew-reaper.py --apply --json\n"
            "      python3 scripts/crew-reaper.py --snapshot snap.json --crew-dir <crew-dir>\n"
            "      python3 scripts/crew-reaper.py --cleanup-queues --apply --json"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )


def add_arguments(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    parser.add_argument(
        "--root", default=".",
        help="项目根（读取 .planning/orchestration.json 的 helm.tabLabel；默认 cwd）",
    )
    parser.add_argument(
        "--crew-dir",
        help="运行时状态目录（默认 crew_paths.crew_dir(--root)；读取 "
             "dispatch-agents.json 与 guard.handoff）",
    )
    parser.add_argument(
        "--snapshot",
        help="fixture JSON 数据源（仅 dry-run，与 --apply 互斥；不调用 herdr；接受 "
             "{tabs,panes,agents} 或 herdr result 包装）",
    )
    parser.add_argument(
        "--whitelist-prefix",
        action="append",
        default=[],
        help="额外的 tab 标签白名单前缀（可重复；默认已含 Captain· / 流程优化·）",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="执行安全回收（pane close / tab close）或队列清理归档；默认 dry-run "
             "只报告；与 --snapshot 互斥",
    )
    parser.add_argument(
        "--cleanup-queues",
        action="store_true",
        help="T164/FB-105：只清理失效工位的 prompt-queue 残留与失效 dispatch 登记；"
             "默认 dry-run，--apply 才归档并追写审计日志（不关闭 pane/tab）",
    )
    parser.add_argument(
        "--prune-compose",
        action="store_true",
        help="T176：compose 快照保留策略——保留最近 N 天与每角色最新 3 份，其余"
             "归档到 compose/_archive-<日期>/；默认 dry-run，--apply 才移动",
    )
    parser.add_argument(
        "--keep-days", type=int, default=compose_prune.DEFAULT_KEEP_DAYS,
        help="配合 --prune-compose：保留最近 N 天（默认 14）",
    )
    parser.add_argument(
        "--keep-per-role", type=int,
        default=compose_prune.DEFAULT_KEEP_PER_ROLE,
        help="配合 --prune-compose：每角色保留最新 N 份（默认 3）",
    )
    parser.add_argument(
        "--assume-current-helm", metavar="NAME", default="",
        help="T204：显式指定现役总舵（校验 NAME 在 registry/agent list；"
             "仅在 handoff/registry 冲突无法判定时使用，来源记为 assume:<name>）",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="输出机器可读 JSON（current_helm/source/findings/actions）",
    )
    return parser


def _run_prune_compose(args: argparse.Namespace, crew_dir: Path) -> int:
    """T176：compose 快照保留策略入口；默认 dry-run，--apply 才移动。"""
    try:
        payload = compose_prune.run(
            crew_dir, keep_days=args.keep_days,
            keep_per_role=args.keep_per_role, apply=args.apply)
    except compose_prune.PruneComposeError as exc:
        print(f"error: {exc}", file=sys.stderr, flush=True)
        return 1
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2), flush=True)
    else:
        print(compose_prune.format_report(payload))
    return 0


def _run_queue_cleanup(args: argparse.Namespace, crew_dir: Path) -> int:
    """T164/FB-105 队列卫生入口；仅经 crew_queue_cleanup 判定/执行。"""
    try:
        snapshot = (
            load_snapshot(args.snapshot) if args.snapshot else load_live_snapshot()
        )
        registry = load_registry(crew_dir)
        payload = queue_cleanup.run(
            crew_dir, snapshot, registry, apply=args.apply)
    except queue_cleanup.QueueCleanupBusy as exc:
        print(f"error: {exc}", file=sys.stderr, flush=True)
        return 3
    except queue_cleanup.QueueCleanupError as exc:
        print(f"error: {exc}", file=sys.stderr, flush=True)
        return 1
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2), flush=True)
    else:
        print(queue_cleanup.format_report(payload))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = add_arguments(build_parser())
    try:
        args = parser.parse_args(argv)
    except ReaperError:
        return 1
    if args.apply and args.snapshot:
        # S-1：fixture 快照可能已过期，禁止据此执行真实动作（与 pane-audit 同口径）。
        print(
            "error: --apply 与 --snapshot 互斥：fixture 快照可能已过期，"
            "禁止据此执行真实动作；请去掉 --snapshot 基于 live 数据重跑，"
            "或先 dry-run 只报告。",
            file=sys.stderr, flush=True,
        )
        return 2
    try:
        root = Path(args.root).expanduser().resolve()
        if not root.is_dir():
            raise ReaperError(f"--root 不存在或不是目录：{root}")
        try:
            crew_dir = (
                Path(args.crew_dir).expanduser()
                if args.crew_dir else resolve_crew_dir(root)
            )
        except (CrewPathsError, OSError, RuntimeError) as exc:
            raise ReaperError(f"无法解析 crew-dir：{exc}") from exc
        if args.cleanup_queues:
            return _run_queue_cleanup(args, crew_dir)
        if args.prune_compose:
            return _run_prune_compose(args, crew_dir)
        snapshot = (
            load_snapshot(args.snapshot) if args.snapshot else load_live_snapshot()
        )
        registry = load_registry(crew_dir)
        handoff = read_handoff(crew_dir)
        helm_labels = pa.load_helm_labels(root)
    except ReaperError as exc:
        print(f"error: {exc}", file=sys.stderr, flush=True)
        return 1

    prefixes = tuple(pa.DEFAULT_WHITELIST_PREFIXES) + tuple(args.whitelist_prefix)
    # snapshot 模式按契约不调用 herdr：空 pane 没有 process-info 证据，只能只报告。
    empty_probe = None if args.snapshot else pa.probe_empty_pane
    report = reconcile(
        snapshot, registry, handoff,
        whitelist_prefixes=prefixes,
        helm_labels=helm_labels,
        empty_probe=empty_probe,
        assume=args.assume_current_helm,
    )
    if args.apply:
        execute_actions(report, lambda command: run_dispatch(root, command))
    else:
        for action in report.actions:
            action.status = "would_close"

    if args.json:
        print(json.dumps(report_payload(report, applied=args.apply),
                         ensure_ascii=False, indent=2), flush=True)
    else:
        print_report(report, applied=args.apply)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(0)
    except ReaperError as exc:
        print(f"error: {exc}", file=sys.stderr, flush=True)
        raise SystemExit(1)
