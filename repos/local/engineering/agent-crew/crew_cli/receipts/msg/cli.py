"""crew_cli.receipts.cli（T271 迁自 scripts/crew-msg.py）。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .common import (
    CHANGE_TYPES,
    COMPOSE_DEFAULT_DAYS,
    EVIDENCE_LEVELS,
    EVIDENCE_TYPES,
    EXIT_ERROR,
    INBOX_ARCHIVE_DEFAULT_DAYS,
    LOG_DEFAULT_KEEP_MB,
    LOG_DEFAULT_MAX_MB,
    SENDER_RUNTIMES,
    STATUSES,
    VIA_MODES,
    CrewMsgError,
    default_crew_dir,
)
from .compliance import _cmd_compliance
from .inbox import _cmd_ack, _cmd_digest, _cmd_ls, _cmd_push, _cmd_read, _cmd_todo
from .maintenance import _cmd_archive, _cmd_cleanup
from .write import _cmd_write


def _add_archive_cleanup_parsers(subparsers, common) -> None:
    archive = subparsers.add_parser(
        "archive", parents=[common],
        help="归档已读且超期的 done 回执（默认 dry-run；只移动，不删除）")
    archive.add_argument(
        "--older-than", type=int, default=INBOX_ARCHIVE_DEFAULT_DAYS,
        help=f"回执 ts 超过 N 天才归档（默认 {INBOX_ARCHIVE_DEFAULT_DAYS}）")
    archive.add_argument("--apply", action="store_true",
                         help="真实移动（默认 dry-run 零写入）")

    cleanup = subparsers.add_parser(
        "cleanup", parents=[common],
        help="清理 crew 运行目录：compose TTL + agent/dispatch 日志滑动窗口"
             "（默认 dry-run）")
    cleanup.add_argument(
        "--compose-days", type=int, default=COMPOSE_DEFAULT_DAYS,
        help=f"compose 目录 TTL 天数（默认 {COMPOSE_DEFAULT_DAYS}）")
    cleanup.add_argument(
        "--log-max-mb", type=int, default=LOG_DEFAULT_MAX_MB,
        help=f"日志触发轮转阈值 MB（默认 {LOG_DEFAULT_MAX_MB}）")
    cleanup.add_argument(
        "--log-keep-mb", type=int, default=LOG_DEFAULT_KEEP_MB,
        help=f"日志轮转后保留最新 MB（默认 {LOG_DEFAULT_KEEP_MB}）")
    cleanup.add_argument("--apply", action="store_true",
                         help="真实删除/轮转（默认 dry-run 零写入）")


def _common_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(
        "--crew-dir",
        help="crew 运行时目录（默认主仓 .crew/runtime）",
    )
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    return parser


_BUILD_PARSER_EPILOG = """\
回执字段：receipt_id / from / runtime / task / status(done|blocked|captain) / commit /
evidence[] / work_slot / findings[] / summary / ts；worktree / branch（可选，T242：worker
自行提交定位；旧回执 changed_files[] 仍可读）；to（可选，2.2.32/T76：
--to 落进回执留存，guard 兜底桶据此精确归属收件工位）；phase / decisions_needed[]
（可选，2.2.34：旧回执无该字段同样可读，供 plan-status --reports 派生）。
status=captain 表示 ⏸ 待 Captain。回执先原子落盘，推送失败不影响回执成立。
体积上限（T191）：单条回执落盘 JSON ≤4096 字节；超限拒收（rc=1，不静默截断），
提示按字段精简——summary 只写结论，长文/全量清单放报告文件并用 report:<path> 指针。
回执即报告（2.2.34）：status=done 默认不向目标 pane 注入（只落 inbox + Herdr 通知，
delivery=notification）；显式 --via herdr 保留注入；blocked/captain 维持注入。

推送边界（2.2.17；2.2.32/T76/B1 同项目放宽——任意 runtime 同项目 auto 默认
herdr 直推，结果 runtime=same-project/delivery_runtime=herdr-prompt）：
- qoder→qoder：默认 `herdr agent prompt <目标名>` 直推（非交互、无跨会话审批）；
  直推前查目标 pane 的 focused（T37）：聚焦或无法判定 → 不注入，回执落 inbox +
  Herdr 通知，结果记 delivery=inbox_fallback（`--via herdr` 同此口径）；
  显式 qoder 直推时目标不在本机 agent list 或 agent list 不可用 → 目标不可达，
  ok=false + 退出码 3；herdr 调用本身失败时回退 DELEGATE 并返回诊断错误；
  `--via sendmessage` 保留 DELEGATE（由调用方用 SendMessage 转发）并告警需接收方
  人工确认；
- opencode→opencode：POST /api/session/{id}/prompt，请求体 delivery=queue；
- claude / codex：本批仅校验路由并返回 placeholder，不真实投递；
- `--target-runtime auto`（默认）：先查 registry；无路由时，若 `--to` 是本机 herdr
  agent 且与发送方同一项目，按 qoder 直推（含聚焦守卫，回执到达即唤醒收件方，
  delivery=herdr）；跨项目 / 目标不可达 / 发送方非 qoder / 显式
  `--target-runtime herdr` 时只写文件 + Herdr 通知（delivery=notification，
  note 写明未注入）。auto 已判定同项目后，二次 `herdr agent list` 失败或目标从
  列表消失按 A-1 情形③处理（delegate ok=false + 退出码 3，note 写明原因）。
- 跨产品：只写文件 + Herdr 通知；`--via` 只作用于同 runtime=qoder 的推送。
- FB-053：`--to` 与已知 agent 名（本机 herdr agent list）和 registry 路由都不
  匹配 → delivery=unrouted、ok=false、rc=3，stderr 告警并提示可用目标；
  agent list 调用失败等环境问题无法断言名单时维持 notification 兜底（rc=0）。
- 审计：投递通道写回本地回执副本 delivery（herdr / inbox_fallback /
  sendmessage-delegate / notification / unrouted 等）。

已读游标：`<主仓根>/.crew/runtime/inbox-read-cursor.json`
（`{"version": 1, "read": {"<receipt_id>": "<标记时间>"}}`，flock + tmp/rename 原子写）。
`ls --unread` 只列未读；`ls --mark-read <receipt_id>...` / `ls --mark-read --all` 标记已读；
游标只记读取进度，不改回执状态、不删回执文件（inbox 文件仍是真源 R1）。
游标损坏/不可读 → `--unread` 按全量未读告警处理；游标不可写 → 标记失败 rc=1。

注册表 .crew/runtime/registry.json 只存 Herdr 不知道的路由，默认不创建；非法路由明确报错。
退出码：0 成功；1 参数/注册表/回执错误；3 回执成立但投递失败。
"""


def _add_work_fields_args(write) -> None:
    """T171/T242：工单补全/改动类型/证据类型/证据层级 + 提交定位参数。"""
    write.add_argument(
        "--worktree", default="", help="可选：worktree 路径（可省略）"
    )
    write.add_argument(
        "--branch", default="", help="可选：分支名（可省略或写主线）"
    )
    write.add_argument(
        "--ticket", default=None, metavar="PATH",
        help="T176：从工单 JSON 补齐 task；summary 缺省写占位，"
             "不臆造结论")
    write.add_argument(
        "--change-type", default="", choices=CHANGE_TYPES or None,
        help="T171：改动类型（feature 新功能/bugfix 修 Bug/refactor 重构/"
             "removal 删功能/config-ops 配置运维/ui UI/exploration 探索/"
             "docs-rules 文档规则/data-migration 数据迁移/security 安全修复/"
             "other 其他；只收英文 ID；kind=work 必填；warn→enforce 见 "
             "receiptGate.workFields）")
    write.add_argument(
        "--evidence-type", default="", choices=EVIDENCE_TYPES or None,
        help="T171：证据类型（kind=work 必填）")
    write.add_argument(
        "--evidence-level", default="", choices=EVIDENCE_LEVELS or None,
        help="T171：证据层级（VR1 三档：模拟/单点/全量用户路径；kind=work 必填）")


def _add_triage_args(write) -> None:
    """T340：范围外发现/待分诊结构化字段（可选，可重复；旧回执兼容）。"""
    write.add_argument(
        "--out-of-scope", action="append", default=None, metavar="TEXT",
        help="可选：范围外发现（只报不修，可重复；落盘 out_of_scope[]；"
             "总舵收口当轮分诊）")
    write.add_argument(
        "--needs-triage", action="append", default=None, metavar="TEXT",
        help="可选：待分诊项（可重复；落盘 needs_triage[]；总舵收口当轮分诊）")


def _add_write_parser(subparsers, common) -> None:
    write = subparsers.add_parser(
        "write", parents=[common], help="原子写回执，并按需推送（同 id 幂等）"
    )
    write.add_argument("--from", dest="from_", required=True, help="发送方 agent 名")
    write.add_argument("--runtime", required=True, choices=SENDER_RUNTIMES)
    write.add_argument("--task", default="", help="任务/工单标识（--ticket 可补齐）")
    write.add_argument(
        "--status", required=True, choices=STATUSES, help="captain 表示 ⏸ 待 Captain"
    )
    write.add_argument("--summary", default="", help="一句话结论（--ticket 未给时写占位）")
    write.add_argument("--commit", default="", help="commit hash（可空）")
    write.add_argument(
        "--evidence", action="append", default=[], metavar="REF", help="证据指针（可重复）"
    )
    write.add_argument("--work-slot", default="", help="工位标识")
    write.add_argument(
        "--finding", action="append", default=[], metavar="TEXT", help="发现清单（可重复；无则留空）"  # noqa: E501
    )
    _add_triage_args(write)
    write.add_argument(
        "--missing", action="append", default=None, metavar="TEXT",
        help="缺什么（可重复；status=blocked 必填：事实/授权/数据/环境）",
    )
    write.add_argument("--receipt-id", help="默认按时间+发送方自动生成")
    write.add_argument(
        "--phase", default="", help="可选：当前阶段（字符串；缺失不报错）")
    write.add_argument(
        "--decisions-needed",
        action="append",
        default=None,
        metavar="TEXT",
        help="可选：待 Captain 决策项（可重复；缺失不报错；供 --reports 派生）",
    )
    write.add_argument(
        "--handoff-read-bytes",
        type=int,
        default=None,
        metavar="N",
        help="可选：本次接手实际读取的交接字节数（非负 int；非法拒绝且不落文件）",
    )
    write.add_argument(
        "--ref", action="append", default=None, metavar="REF",
        help="完成任务引用（可重复）：backlog:<ID> / plan:<路径>#<Phase>[#<item>] / "
             "cross:<项目>:<ID>（闸门字段；W3 只记录）")
    write.add_argument(
        "--completion", choices=("complete", "partial", "none"), default=None,
        help="任务完成度（status=done 必填；闸门字段；W3 只记录）")
    write.add_argument(
        "--remaining", action="append", default=None, metavar="TEXT",
        help="partial 的剩余项（可重复）")
    write.add_argument(
        "--kind", choices=("work", "investigation", "ops", "design", "review",
                           "scout", "audit"), default=None,
        help="回执类型（默认 work；闸门字段；W3 只记录）")
    write.add_argument(
        "--review-commit", default="",
        help="可选：评审对象固定 commit（kind=review 用；缺失由闸门只记录）")
    _add_work_fields_args(write)
    write.add_argument(
        "--to",
        help="推送目标 peer；不填只落文件（收件方默认记为 helm 供 guard 叫醒，不推送）")
    write.add_argument(
        "--target-runtime",
        choices=("auto",) + SENDER_RUNTIMES + ("herdr",),
        default="auto",
        help="auto=查注册表；无路由时同项目 herdr 目标直推、其余只写文件+通知",
    )
    write.add_argument("--no-push", action="store_true", help="只落文件，不推送")
    write.add_argument(
        "--via",
        choices=VIA_MODES,
        default="auto",
        help="推送方式：auto=qoder 默认 herdr（status=done 只通知不注入）；herdr 强制注入；"
             "sendmessage 保留 DELEGATE 并告警",
    )
    write.add_argument("--timeout", type=float, default=10.0, help="HTTP/herdr 推送超时秒数")


def _add_compliance_parser(subparsers, common) -> None:
    compliance = subparsers.add_parser(
        "compliance", parents=[common],
        help="回执字段合规率报告（--gate 达标 rc=0，否则 1）；含待分诊发现统计与未承接提醒")
    compliance.add_argument(
        "--days", type=float, default=None, metavar="N",
        help="只统计最近 N 天（缺省按 protocolStart 起）")
    compliance.add_argument(
        "--last", type=int, default=20, metavar="M",
        help="只统计最近 M 张（默认 20）")
    compliance.add_argument(
        "--gate", action="store_true", help="合规率 ≥95%% 返回 0，否则 1")


def _add_ls_parser(subparsers, common) -> None:
    ls = subparsers.add_parser(
        "ls", parents=[common],
        help="列回执（默认本工位+未读+近 1 天摘要）；--all 全量，--mark-read 标记已读",
    )
    ls.add_argument("--status", choices=STATUSES, help="按状态过滤")
    ls.add_argument("--unread", action="store_true", help="只列未读回执（按已读游标）")
    ls.add_argument(
        "--since", metavar="24h",
        help="默认摘要的时间窗（默认 24h；24h/7d/30m 或 ISO 时间）",
    )
    ls.add_argument(
        "--mark-read",
        action="store_true",
        help="把 receipt_id（位置参数）或 --all 标记为已读；只写游标，不改回执",
    )
    ls.add_argument(
        "--all",
        action="store_true",
        help="全量模式：列出全部回执（短字段 + 每页 50 条直 ≤8KB）；"
             "配合 --mark-read 时标记 --status 范围内全部回执",
    )
    ls.add_argument(
        "--offset", type=int, default=0,
        help="配合 --all 的分页偏移（默认 0；输出末尾给下一页偏移）",
    )
    ls.add_argument(
        "--verbose",
        action="store_true",
        help="配合 --mark-read：展开标记的 receipt_id 列表（默认只回计数与游标路径）",
    )
    ls.add_argument(
        "--quiet",
        action="store_true",
        help="配合 --mark-read：只标读、不打印任何摘要（供已注入回执批量核收用）",
    )
    ls.add_argument(
        "receipt_ids",
        nargs="*",
        metavar="RECEIPT_ID",
        help="配合 --mark-read 的回执 id（可多个）",
    )


def _add_todo_parser(subparsers, common) -> None:
    todo = subparsers.add_parser(
        "todo", parents=[common],
        help="总舵待处置摘要（未读+blocked/captain，≤10 条/≤2KB）")
    todo.add_argument("--status", choices=STATUSES, help="按状态过滤")
    todo.set_defaults(func=_cmd_todo)


def _add_digest_parser(subparsers, common) -> None:
    digest = subparsers.add_parser(
        "digest", parents=[common],
        help="批量核收/汇总（done 自动标读；≤10 条/≤2KB；blocked/captain 留人工确认）")
    digest.add_argument(
        "--no-ack", action="store_true",
        help="只汇总、不自动标读 done 回执（默认自动核收 done）")
    digest.set_defaults(func=_cmd_digest)


def _add_read_push_parsers(subparsers, common) -> None:
    read = subparsers.add_parser(
        "read", parents=[common],
        help="读取单条回执（JSON）；--mark-read 顺手标读（默认只读不标）")
    read.add_argument("receipt_id")
    read.add_argument(
        "--mark-read",
        action="store_true",
        help="读取成功后把该回执标记为已读（核收「读→判→标读」一步完成；默认只读不标）",
    )

    ack = subparsers.add_parser(
        "ack", parents=[common],
        help="核收确认：done 自动标读；blocked/captain 需 --confirm 人工确认")
    ack.add_argument("receipt_id")
    ack.add_argument(
        "--confirm", action="store_true",
        help="人工确认后标读 blocked/captain 回执（done 无需该参数）")

    push = subparsers.add_parser("push", parents=[common], help="重试/显式推送已有回执")
    push.add_argument("receipt_id")
    push.add_argument("--to", required=True, help="推送目标 peer")
    push.add_argument(
        "--target-runtime",
        choices=("auto",) + SENDER_RUNTIMES + ("herdr",),
        default="auto",
        help="auto=查注册表；无路由时同项目 herdr 目标直推、其余只写文件+通知",
    )
    push.add_argument(
        "--via",
        choices=VIA_MODES,
        default="auto",
        help="推送方式：auto=qoder 默认 herdr（status=done 只通知不注入）；herdr 强制注入；"
             "sendmessage 保留 DELEGATE 并告警",
    )
    push.add_argument("--timeout", type=float, default=10.0, help="HTTP/herdr 推送超时秒数")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="crew-msg.py",
        description="编排回执通道：文件为真源，推送只是可选投递。",
        epilog=_BUILD_PARSER_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    common = _common_parser()
    _add_write_parser(subparsers, common)
    _add_ls_parser(subparsers, common)
    _add_compliance_parser(subparsers, common)
    _add_todo_parser(subparsers, common)
    _add_digest_parser(subparsers, common)
    _add_read_push_parsers(subparsers, common)
    _add_archive_cleanup_parsers(subparsers, common)
    return parser


def main(argv: list[str] | None = None) -> int:  # noqa: C901
    parser = build_parser()
    args = parser.parse_args(argv)
    crew_dir = Path(args.crew_dir) if args.crew_dir else default_crew_dir()
    try:
        if args.command == "write":
            return _cmd_write(args, crew_dir)
        if args.command == "ls":
            return _cmd_ls(args, crew_dir)
        if args.command == "compliance":
            return _cmd_compliance(args, crew_dir)
        if args.command == "todo":
            return _cmd_todo(args, crew_dir)
        if args.command == "digest":
            return _cmd_digest(args, crew_dir)
        if args.command == "read":
            return _cmd_read(args, crew_dir)
        if args.command == "ack":
            return _cmd_ack(args, crew_dir)
        if args.command == "push":
            return _cmd_push(args, crew_dir)
        if args.command == "archive":
            return _cmd_archive(args, crew_dir)
        if args.command == "cleanup":
            return _cmd_cleanup(args, crew_dir)
    except CrewMsgError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    parser.error(f"未知命令: {args.command}")
    return EXIT_ERROR
