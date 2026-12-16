
import argparse
import json
import sys
import time
from pathlib import Path

from ...core import config as crew_config
from .common import DEFAULT_WAKE_TTL_SECONDS, SCRIPT_ROOT, utc_now
from .render import collect_checks, render_text


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="crew-preflight.py",
        description="轮次预检：一次输出 guard.wake/guard.ctxalert/未读回执/agent+ctx/"
                    "总舵 tab 工位/看板新鲜度/guard pid/容量/会话读量/占用声明/"
                    "helm 名一致性（默认十二项）；--ticket 追加并行依赖分析、"
                    "任务范围与工单措辞校验（至十五项）。",
    )
    parser.add_argument(
        "--root", help="目标仓根（默认脚本所在仓，即 scripts/ 的上一级）")
    parser.add_argument("--json", action="store_true", help="输出 JSON（同检查项结构）")
    parser.add_argument(
        "--strict", action="store_true",
        help="任一检查不可用或不健康时退出码 1（默认检查器语义恒为 0）")
    parser.add_argument(
        "--wake-ttl", type=int, default=DEFAULT_WAKE_TTL_SECONDS,
        help=f"guard.wake 过期阈值秒数（默认 {DEFAULT_WAKE_TTL_SECONDS}）")
    parser.add_argument(
        "--full", action="store_true",
        help="展开 inbox 未读全量明细（默认只展示前 3 条并折叠计数）")
    parser.add_argument(
        "--summary", action="store_true",
        help="T204-E：只输出失败项+计数（≤2KB）；2.2.109 起默认即 summary")
    # 注：`--full` 已有（inbox 展开）；2.2.109 起同时表示逐项全量输出。
    parser.add_argument(
        "--ticket", metavar="工单",
        help="派单前置检查：校验 `## 并行依赖分析`、任务类型/固定输入/"
             "停手与执行类工单措辞（并行不合法恒 rc=1；任务范围/措辞"
             "默认 warn，任务范围可切 enforce，措辞可关）")
    return parser


SUMMARY_MAX_BYTES = 2048


def render_summary(checks: list[dict], crew_error: str | None) -> str:
    """T204-E：preflight 摘要，只列失败项+计数，硬封顶 2KB。"""
    failed = [item for item in checks
              if not item.get("available") or not item.get("ok")]
    lines = [f"# preflight 摘要：{len(checks)} 项，失败 {len(failed)}"]
    lines.append(
        "- 查询入口：crew-ops.py task running|open|ready|show｜"
        "crew-ops.py handoff read|write｜crew-ops.py receipt pending"
        "（见 references/orchestration-core.md）")
    if crew_error:
        lines.append(f"- crew-dir：{str(crew_error)[:160]}")
    for item in failed[:8]:
        detail = str(item.get("detail") or "不可用").replace("\n", " ")[:140]
        hint = str(item.get("hint") or "").replace("\n", " ")[:100]
        source = str(item.get("source") or "").replace("\n", " ")[:60]
        text = detail + (f"；修复：{hint}" if hint else "")
        lines.append(f"- {item.get('id')}：{text}" + (
            f"（来源：{source}）" if source else ""))
    if len(failed) > 8:
        lines.append(f"…另有 {len(failed) - 8} 项失败（--json 看全量）")
    healthy = len(checks) - len(failed)
    lines.append(f"- 健康 {healthy} 项（告警 {len(failed)}；--full 看逐项）"
                 if failed else "- 全部通过")
    text = "\n".join(lines) + "\n"
    suffix = "\n〔已截断〕\n"
    budget = SUMMARY_MAX_BYTES - len(suffix.encode("utf-8"))
    if len(text.encode("utf-8")) > SUMMARY_MAX_BYTES:
        # P2-1：截断后缀计入 2KB 预算，先预留后缀再切正文。
        text = text.encode("utf-8")[:budget].decode("utf-8", "ignore") + suffix
    return text


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    started = time.monotonic()
    args = build_parser().parse_args(argv)
    root = Path(args.root).expanduser().resolve() if args.root else SCRIPT_ROOT
    ticket = Path(args.ticket).expanduser().resolve() if args.ticket else None
    checks, crew, crew_error = collect_checks(
        root, args.wake_ttl, full=args.full, ticket=ticket)
    # 附项（capacity/session/claim/helmname）只展示，不改变退出码语义
    # （07B / T96 / T98 / T102 warn 不阻断）
    # task_scope：warn 只告警；enforce 下只有拒派项（enforce_block）才让
    # 顶层 ok=False / --strict / --ticket rc 生效（旧工单缺失类型不拒派）。
    scope_item = next((item for item in checks
                       if item.get("id") == "task_scope"), None)
    scope_blocked = bool(scope_item is not None
                         and scope_item.get("mode") == "enforce"
                         and scope_item.get("enforce_block"))
    healthy = (all(item["available"] and item["ok"] for item in checks
                   if item.get("id") not in ("capacity", "session", "claim",
                                             "helmname", "task_scope",
                                             "ticket_wording", "taskclass",
                                             "closecheck"))
               and not scope_blocked)
    if args.summary or (not args.json and not args.full):
        sys.stdout.write(render_summary(checks, crew_error))
    elif args.json:
        payload = {
            "generated_at": utc_now(),
            "root": str(root),
            "crew_dir": str(crew) if crew is not None else None,
            "crew_error": crew_error,
            "strict": args.strict,
            "ok": healthy,
            "checks": checks,
            "task_scope": ({key: scope_item.get(key) for key in (
                "mode", "ok", "applicable", "enforce_block", "errors",
                "hint", "task_type", "task_kind", "change_type",
                "has_read_budget")}
                if scope_item is not None else None),
            "ticket_wording": ({
                key: next((item for item in checks
                           if item.get("id") == "ticket_wording"), {}).get(key)
                for key in ("mode", "ok", "applicable", "value", "detail")}
                if ticket is not None else None),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(render_text(root, crew, crew_error, checks))
    rc = 0
    if args.strict and not healthy:
        rc = 1
    if ticket is not None:
        parallel = next(item for item in checks if item.get("id") == "parallel")
        if not parallel["ok"]:
            rc = 1
        scope = next(item for item in checks if item.get("id") == "task_scope")
        if scope.get("mode") == "enforce" and scope.get("enforce_block"):
            rc = 1
    crew_config.debug_event(root, "crew-preflight.py", raw_argv, rc=rc,
                            started=started)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
