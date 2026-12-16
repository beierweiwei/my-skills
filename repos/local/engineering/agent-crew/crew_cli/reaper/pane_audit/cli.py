"""crew pane-audit CLI：原 pane-audit.py 参数/输出/退出码等价。"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone  # noqa: F401
from pathlib import Path

from ...core.capacity import DEFAULT_WHITELIST_PREFIXES
from ...core.config import load_helm_labels
from .actions import apply_findings, make_dispatch_runner, release_after_apply
from .checks import (
    audit,
    collect_qoder_cmdlines,
    load_dispatch_registry,
    opencode_permission_missing_entries,
)
from .common import (
    DEFAULT_BLOCKED_GRACE_MINUTES,
    AuditError,
    Finding,
    ProjectScope,
    filter_workspace,
    format_finding,
    load_fixture,
    load_live_snapshot,
    load_receipts,
    resolve_crew_dir,
    resolve_project_scope,
)
from .flows import (
    load_flow_incomplete,
    load_flow_plans,
    probe_empty_pane,
)
from .helm import resolve_helm_context


def build_parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        prog="pane-audit.py",
        description="工位/tab 巡检：默认 dry-run 只报告，--apply 才关闭安全项。"
                    "自检默认动作：pane-audit --apply。",
        epilog=(
            "自检默认：角色「定时自检」每轮跑 `pane-audit --apply`；自动动作只限"
            "「非白名单、非 working、明确空 pane / 空 tab / 完成流 tab」。\n"
            "巡检口径：单 tab ≤6 pane（含 root）；总舵 tab（标签含「总舵」或配置 helm.tabLabel）"
            "只允许 1 个 pane，多 pane 报告；总舵 tab 内多余空 pane 自动关（保留总舵 pane，"
            "FB-038：交接 tab create 后多出的空 shell pane）；pane 无 registry / "
            "registry 无 pane / "
            "空 tab（非总舵）告警；working 永不关闭。\n"
            "空 pane：无 registry、无 agent 字段、状态 idle/unknown，且 `herdr pane process-info` "
            "确认前台是空闲交互 shell（进程组组长是 shell 且 argv 无脚本/命令参数），所在 tab "
            "仍有有名 crew 工位（registry agent 名非空或 --helm-pane）时才自动关；跑脚本的 "
            "shell（bash build.sh、等 read 的向导等）与空闲 shell 靠进程组/argv 区分，"
            "process-info 不可用、argv 无法确认、前台非 shell、无工位 tab（含个人 TUI tab）"
            "一律只报告。\n"
            "竞态窗口：pane 关闭前会用 process-info 复检一次（复检不通过则跳过关闭）；tab 回收"
            "基于本轮快照，关闭前不重新取数——快照与关闭之间被人工开始使用的 tab 仍可能被关，"
            "此为已知残余窗口。\n"
            "数据源互斥（S-1）：--snapshot 与 --apply 不可同用（rc=2）；fixture 可能过期，"
            "禁止据此执行真实关闭，apply 请基于 live 数据重跑。\n"
            "总舵回收 best-effort（S-7）：workspace 缺失/不一致、聚焦未知、空 pane 无法确认"
            "等任一不确定即不关；dispatch 关闭前不做二次复检（tab 基于本轮快照，与既有 tab"
            "回收同一残余竞态窗口）。\n"
            "总舵回收（FB-045）：多个总舵 tab / 旧 helm 残留默认只报告；现役总舵按 "
            "guard.handoff（started/done 的 new、warn 的 old）→ dispatch registry 最新 "
            "role=helm startedAt 解析；done/started result=failed 一律 unknown、不回退 "
            "registry；无法判定只报告。现役总舵 tab 永不关；旧总舵 tab 仅在非聚焦、"
            "非白名单、workspace 显式一致、pane 全空或 agent idle/closed 时 --apply 经 "
            "dispatch 回收（done 是回合结束未查看不是进程退出，默认只报告）；旧 helm "
            "agent 残留仅 idle/closed 且非现役/非聚焦/非白名单/同 workspace 时经 "
            "dispatch 关 pane；working/blocked/无法确认一律不关。\n"
            "项目归属 scope（T292）：未显式 --workspace 时按快照条目 cwd 归属 --root "
            "项目根（或唯一 workspace）收窄；跨 workspace、归属不明或混合 workspace "
            "的可关闭项一律降级为只报告，不自动关闭（herdr 列表是全局的）；确需跨 "
            "workspace 处置用 `--workspace <id>` 显式授权。\n"
            "完成流回收：flow plan（<root>/.planning/<流>/task_plan.md）按 `### Phase` 分段解析 "
            "`**Status:**`，段内缺失/非法默认 pending（非法行在 stderr 告警，该流按未完成处理）；"
            "全部 Phase complete 且 tab 内 agent 全 idle/done、"
            "名称可归属流时提议关闭 tab，"
            "--apply 关闭；当前聚焦 tab、helm tab、含 blocked/working/"
            "无法确认 pane 的 tab 不回收。\n"
            "白名单默认：tab 标签前缀 Captain· / 流程优化· 整体跳过"
            "（不自动关任何 pane/tab）；"
            "总舵识别优先于这两个前缀（标签同时命中时按总舵 tab 处理）；agent 名 helm*；"
            "可用 --whitelist-prefix / --helm-pane 追加。\n"
            "blocked 巡检：读取 <crew-dir>/inbox 回执，blocked agent 取最新回执（ts 最大），"
            "仍 blocked 且年龄 > --blocked-grace（默认 30 分钟）时告警 blocked-overdue，"
            "按 R6 处置（re-task / close / escalate）；仅报告，--apply 不关闭。\n"
            "YOLO 巡检：pgrep qoderclicn 读 /proc cmdline，工位缺 "
            "--permission-mode bypass_permissions 时告警 yolo-missing（D8）；仅报告。"
            "opencode 工位：按 registry 组合产物 frontmatter 校验 permission 块"
            "（静态，不查进程），缺失告警 opencode-permission-missing。\n"
            "后台 job 语义：pane 内后台 job（& / nohup 等）在 --apply 关闭 pane 时仍可能"
            "收到 SIGHUP；本工具只按前台进程组/进程信息判定，不保证后台 job 安全。\n"
            "示例：python3 scripts/pane-audit.py --snapshot snapshot.json\n"
            "      python3 scripts/pane-audit.py --apply\n"
            "      python3 scripts/pane-audit.py --blocked-grace 45 "
            "--crew-dir <git-common-dir>/crew"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )


def add_arguments(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    parser.add_argument(
        "--root",
        default=".",
        help="项目根（读取 .crew/orchestration.json 的 helm.tabLabel；默认 cwd）",
    )
    parser.add_argument(
        "--snapshot",
        help="fixture JSON 数据源（不调用 herdr；接受 {tabs,panes,agents} 或 herdr result 包装）",
    )
    parser.add_argument("--workspace", help="只巡检指定 workspace_id（缺 workspace_id 的条目保留）")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="关闭白名单外的安全项（空 tab / 多余空 pane / 完成流 tab；"
             "working 永不关闭，白名单跳过）",
    )
    parser.add_argument(
        "--caller",
        default="",
        help="close 归因 caller（默认 pane-audit；guard 等调用方传入自身名，工单 08 B-1）",
    )
    parser.add_argument(
        "--whitelist-prefix",
        action="append",
        default=[],
        help="额外的 tab 标签白名单前缀（可重复；默认已含 Captain· / 流程优化·）",
    )
    parser.add_argument(
        "--helm-pane",
        action="append",
        default=[],
        help="总舵本 pane_id（可重复；默认按 agent 名 helm* 或 tab 标签含「总舵」/"
             "配置 helm.tabLabel 识别）",
    )
    parser.add_argument(
        "--blocked-grace",
        type=int,
        default=DEFAULT_BLOCKED_GRACE_MINUTES,
        metavar="MIN",
        help="blocked 最新回执年龄上限（分钟，默认 30；严格大于才告警，≤0 报参数错误）",
    )
    parser.add_argument(
        "--crew-dir",
        help="运行时状态目录（默认 crew_paths.crew_dir(--root)；读取其 inbox/*.json 回执）",
    )
    parser.add_argument(
        "--summary", action="store_true",
        help="T204-E：只输出计数+前 5 条+指针（≤2KB，不改变 --apply 行为）",
    )
    parser.add_argument(
        "--max-findings", type=int, default=0, metavar="N",
        help="逐条输出最多 N 条（0=全部；不影响判定与 --apply）",
    )
    return parser


def resolve_crew_dir_arg(root: str, explicit: str | None) -> Path | None:
    """--crew-dir 或 crew_paths.crew_dir(root)；缺失/解析失败 fail-soft 返回 None。"""
    try:
        if explicit:
            return Path(explicit).expanduser()
        return resolve_crew_dir(root)
    except (RuntimeError, OSError):  # CrewPathsError / ~ 展开失败：不报错，跳过 blocked 巡检
        return None


AUDIT_SUMMARY_MAX_BYTES = 2048


def render_audit_summary(findings: list[Finding], snapshot: dict) -> str:
    """T204-E：pane-audit 摘要，计数+前 5 条，硬封顶 2KB。"""
    closable = sum(1 for finding in findings if finding.action)
    kinds: dict[str, int] = {}
    for finding in findings:
        kinds[finding.kind] = kinds.get(finding.kind, 0) + 1
    lines = [
        f"# pane-audit 摘要：{len(findings)} 项告警，可自动关闭 {closable}"
    ]
    for kind, count in sorted(kinds.items()):
        lines.append(f"- {kind}: {count}")
    for finding in findings[:5]:
        lines.append(f"- {format_finding(finding).splitlines()[0][:180]}")
    if len(findings) > 5:
        lines.append(f"…另有 {len(findings) - 5} 项（--json 或去掉 --summary 看全量）")
    text = "\n".join(lines) + "\n"
    suffix = "\n〔已截断〕\n"
    budget = AUDIT_SUMMARY_MAX_BYTES - len(suffix.encode("utf-8"))
    if len(text.encode("utf-8")) > AUDIT_SUMMARY_MAX_BYTES:
        # P2-1：截断后缀计入 2KB 预算，先预留后缀再切正文。
        text = text.encode("utf-8")[:budget].decode("utf-8", "ignore") + suffix
    return text


def _emit_findings(findings: list[Finding], args) -> None:
    """T204-E：逐条/摘要输出；--summary 与 --max-findings 只影响展示。"""
    if args.summary:
        sys.stdout.write(render_audit_summary(findings, {}))
        return
    max_findings = args.max_findings if args.max_findings > 0 else None
    shown = findings[:max_findings]
    for finding in shown:
        print(format_finding(finding), flush=True)
    rest = len(findings) - len(shown)
    if rest > 0:
        print(f"…另有 {rest} 项（--summary 或去掉 --max-findings 看全量）",
              flush=True)


def _resolve_scope(args, snapshot: dict) -> ProjectScope:
    """T292：未显式 --workspace 时按 cwd/workspace 收窄本项目 scope。"""
    if args.workspace:
        return ProjectScope(False, frozenset(), "显式 --workspace 授权")
    return resolve_project_scope(snapshot, args.root)


def main(argv: list[str] | None = None) -> int:
    parser = add_arguments(build_parser())
    args = parser.parse_args(argv)
    if args.apply and args.snapshot:
        # S-1：fixture 快照可能已过期，禁止据此执行真实关闭（退化为「看陈旧数据关窗口」）。
        print(
            "error: --apply 与 --snapshot 互斥：fixture 快照可能已过期，"
            "禁止据此执行真实关闭；请去掉 --snapshot 基于 live 数据重跑，"
            "或先 dry-run 只报告。",
            file=sys.stderr, flush=True,
        )
        return 2
    if args.blocked_grace <= 0:
        print("error: --blocked-grace 必须为正整数（分钟）", file=sys.stderr, flush=True)
        return 2
    try:
        snapshot = load_fixture(args.snapshot) if args.snapshot else load_live_snapshot()
    except AuditError as exc:
        print(f"error: {exc}", file=sys.stderr, flush=True)
        return 1
    audit_scope = _resolve_scope(args, snapshot)
    for key in ("tabs", "panes", "agents"):
        snapshot[key] = filter_workspace(snapshot[key], args.workspace)

    prefixes = tuple(DEFAULT_WHITELIST_PREFIXES) + tuple(args.whitelist_prefix)
    helm_labels = load_helm_labels(args.root)
    flows = load_flow_plans(args.root)
    incomplete = load_flow_incomplete(args.root)
    crew_dir = resolve_crew_dir_arg(args.root, args.crew_dir)
    blocked_receipts = load_receipts(crew_dir)
    helm_context = resolve_helm_context(args.root, crew_dir)
    opencode_registry = load_dispatch_registry(crew_dir)
    findings = audit(
        snapshot, prefixes, frozenset(args.helm_pane), helm_labels,
        flows=flows,
        incomplete=incomplete,
        empty_probe=probe_empty_pane,
        blocked_receipts=blocked_receipts,
        blocked_grace_minutes=args.blocked_grace,
        helm_context=helm_context,
        yolo_entries=collect_qoder_cmdlines(),
        opencode_entries=opencode_permission_missing_entries(
            opencode_registry, args.root),
        scope=audit_scope,
    )
    if not findings:
        print(
            f"pane 巡检通过：{len(snapshot['tabs'])} 个 tab / {len(snapshot['panes'])} 个 pane / "
            f"{len(snapshot['agents'])} 条 registry，无告警。",
            flush=True,
        )
        return 0

    _emit_findings(findings, args)

    closable = [finding for finding in findings if finding.action]
    if not args.apply:
        print(
            f"\ndry-run：共 {len(findings)} 项告警，其中可安全自动关闭 {len(closable)} 项"
            f"（空 tab / 多余空 pane / 完成流 tab / 旧总舵与旧 helm 回收）；"
            "确认后加 --apply。",
            flush=True,
        )
        return 0

    closed_panes, closed_tabs, failed = apply_findings(
        findings,
        probe=probe_empty_pane,
        dispatch_runner=make_dispatch_runner(args.root, getattr(args, "caller", "")),
    )
    # T122：直接关闭的 pane/tab 也按 owner 释放占用（dispatch 路径幂等重放）。
    release_after_apply(crew_dir, snapshot, opencode_registry,
                        closed_panes, closed_tabs)
    reported = len(findings) - len(closed_panes) - len(closed_tabs) - len(failed)
    print(
        f"\n已关闭：{len(closed_panes)} 个 pane、{len(closed_tabs)} 个 tab；"
        f"失败 {len(failed)} 项；其余 {reported} 项仅报告。",
        flush=True,
    )
    return 1 if failed else 0
