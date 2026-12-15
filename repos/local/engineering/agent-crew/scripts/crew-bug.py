#!/usr/bin/env python3
"""一键流程缺陷立项（T83/T97）：把一条 FB 原子写成 feedback 行 + portfolio Backlog T 行。

背景：流程问题视为 bug，登记 FB 后当轮转 T 工单（feedback 表头长期规则）；
手工改两张表易漏字段/撞 ID，本脚本一次写全并校验。
T180：重复/无意义/低收益派单=P0 级 bug（判例见 references/receipts.md R5），按 --priority P0 立项。

用法：
  python3 scripts/crew-bug.py add --title <标题> --evidence <证据/影响> \\
      --priority P1 [--target T105] [--reporter <工位>] [--suggestion <建议>] \\
      [--feedback-id FB-082] [--root <项目根>] [--dry-run]

校验（任一失败 rc=2，零写入）：
- title/evidence/priority 必填；priority ∈ P0–P3；reporter 缺省取 env 或 helm；
- --target / --feedback-id 若给出须形如 T105 / FB-082；
- 目标 ID 在 feedback 表与 Backlog 表内均须唯一（重复即拒）。

写入：feedback 行（状态=已转 <target>、去向=<target>）追加到
`## 流程反馈（复盘信箱）` 表尾；Backlog 行（`⏸ 待排期`）追加到 `## Backlog` 表尾。
两文件各原子写，第二个失败时回滚第一个（尽力而为，不静默半写）。

只依赖 stdlib 与同级共用模块（crew_paths/crew_config/crew_util/backlog_doc）。
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import date
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import backlog_doc  # noqa: E402  # Backlog/feedback 表解析唯一实现
import crew_config  # noqa: E402  # portfolioDir 默认值唯一来源
import crew_paths  # noqa: E402  # crew 运行时目录（锁文件落点）
import crew_util  # noqa: E402  # 原子写/flock 唯一实现

PRIORITY_RE = re.compile(r"^P[0-3]$")
TARGET_RE = re.compile(r"^T\d+$")
FEEDBACK_ID_RE = re.compile(r"^FB-\d+$")
LOCK_NAME = ".crew-bug.lock"


class BugError(ValueError):
    """校验或文档结构错误（rc=2，零写入）。"""


def find_root(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    current = Path.cwd().resolve()
    for candidate in [current, *current.parents]:
        if ((candidate / ".crew/orchestration.json").is_file()
                or (candidate / ".planning/orchestration.json").is_file()):
            return candidate
    return Path(__file__).resolve().parent.parent


def _cell(text: str) -> str:
    """表格单元格：去换行/竖线，避免破坏 Markdown 表。"""
    return " ".join(str(text).split()).replace("|", "／")


def _require(name: str, value: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise BugError(f"缺必填字段：{name}")
    return text


def _next_feedback_id(existing: set[str]) -> str:
    numbers = [int(re.sub(r"\D", "", item)) for item in existing]
    return f"FB-{max(numbers, default=0) + 1:03d}"


def _next_target(existing: set[str], prefix: str) -> str:
    numbers = [int(re.sub(r"\D", "", item)) for item in existing]
    return f"{prefix}{max(numbers, default=0) + 1}"


def _append_table_row(text: str, section: str, row: str) -> str:
    """把一行追加到 `## <section>` 下最后一条表格行之后；段/表缺失抛 BugError。"""
    lines = text.splitlines()
    heading = next((i for i, line in enumerate(lines)
                    if line.startswith("## ") and line[3:].strip() == section), None)
    if heading is None:
        raise BugError(f"文档缺 `## {section}` 段")
    end = next((i for i in range(heading + 1, len(lines))
                if lines[i].startswith("## ")), len(lines))
    last = max((i for i in range(heading + 1, end)
                if lines[i].strip().startswith("|")), default=None)
    if last is None:
        raise BugError(f"`## {section}` 段内未找到表格")
    return "\n".join(lines[:last + 1] + [row] + lines[last + 1:]) + "\n"


def _ids(text: str, parser, **kwargs) -> set[str]:
    result = parser(text, **kwargs)
    rows = getattr(result, "items", result)
    return {item.id for item in rows}


def build(args, root: Path) -> dict:
    """校验并计算两行新内容；不做写入（dry-run 与真实写入共用）。"""
    title = _cell(_require("--title", args.title))
    evidence = _cell(_require("--evidence", args.evidence))
    priority = _require("--priority", args.priority)
    if not PRIORITY_RE.match(priority):
        raise BugError(f"--priority 须为 P0–P3，实际：{priority}")
    reporter = _cell(str(args.reporter or os.environ.get("HERDR_AGENT_NAME")
                         or "helm").strip()) or "helm"
    suggestion = _cell(str(args.suggestion or f"见立项 T（{title}）"))
    config = crew_config.load_config(root)
    portfolio = root / str(config.get("portfolioDir") or ".planning/portfolio")
    feedback_path = portfolio / "feedback.md"
    backlog_path = portfolio / "task_plan.md"
    prefix = str(config.get("backlog", {}).get("agentPrefix") or "T")
    try:
        feedback_text = feedback_path.read_text(encoding="utf-8")
        backlog_text = backlog_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise BugError(f"台账不可读：{exc}") from exc

    feedback_ids = _ids(feedback_text, backlog_doc.parse_feedback_text)
    backlog_ids = _ids(backlog_text, backlog_doc.parse_backlog_text, prefix=prefix)

    feedback_id = str(args.feedback_id or "").strip()
    if feedback_id:
        if not FEEDBACK_ID_RE.match(feedback_id):
            raise BugError(f"--feedback-id 须形如 FB-082，实际：{feedback_id}")
        if feedback_id in feedback_ids:
            raise BugError(f"feedback ID 重复：{feedback_id}")
    else:
        feedback_id = _next_feedback_id(feedback_ids)

    target = str(args.target or "").strip()
    if target:
        if not TARGET_RE.match(target):
            raise BugError(f"--target 须形如 T105，实际：{target}")
        if target in backlog_ids or target in feedback_ids:
            raise BugError(f"目标 ID 重复：{target}")
    else:
        target = _next_target(backlog_ids, prefix)

    today = date.today().isoformat()
    feedback_row = (f"| {feedback_id} | {title} | {evidence} | {suggestion} | "
                    f"{target} | {reporter} | {today} | 已转 {target} | {target} |")
    backlog_row = (f"| {target} | {title}（{feedback_id}） | {priority} | - | "
                   f"⏸ 待排期（{feedback_id}） |")
    new_feedback = _append_table_row(
        feedback_text, backlog_doc.FEEDBACK_SECTION, feedback_row)
    new_backlog = _append_table_row(backlog_text, "Backlog", backlog_row)
    return {
        "root": root, "feedback_path": feedback_path,
        "backlog_path": backlog_path,
        "feedback_text": feedback_text, "backlog_text": backlog_text,
        "new_feedback": new_feedback, "new_backlog": new_backlog,
        "feedback_id": feedback_id, "target": target,
        "feedback_row": feedback_row, "backlog_row": backlog_row,
    }


def write_all(plan: dict) -> None:
    """持锁再校验一次后写两文件；第二写失败回滚第一写（尽力而为）。"""
    try:
        lock_dir = crew_paths.crew_dir(plan["root"])
    except crew_paths.CrewPathsError:
        lock_dir = plan["feedback_path"].parent
    lock_dir.mkdir(parents=True, exist_ok=True)
    with crew_util.file_lock(lock_dir / LOCK_NAME):
        feedback_text = plan["feedback_path"].read_text(encoding="utf-8")
        backlog_text = plan["backlog_path"].read_text(encoding="utf-8")
        if feedback_text != plan["feedback_text"] or backlog_text != plan["backlog_text"]:
            raise BugError("台账在生成后已被修改（CAS 冲突），请重跑")
        crew_util.atomic_write_text(plan["feedback_path"], plan["new_feedback"])
        try:
            crew_util.atomic_write_text(plan["backlog_path"], plan["new_backlog"])
        except Exception as exc:
            try:
                crew_util.atomic_write_text(plan["feedback_path"], feedback_text)
            except Exception as rollback_exc:
                raise BugError(
                    "Backlog 写入失败且 feedback 回滚失败（可能半写）："
                    f"{exc}；回滚错误：{rollback_exc}") from exc
            raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="crew-bug.py",
        description="一键流程缺陷立项：FB 行 + portfolio Backlog T 行原子追加。")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add", help="新增一条 FB 并转 T 工单")
    add.add_argument("--title", required=True, help="场景/问题标题")
    add.add_argument("--evidence", required=True, help="影响/证据")
    add.add_argument("--priority", required=True, help="优先级 P0–P3")
    add.add_argument("--target", help="目标 T ID（缺省自动取下一个）")
    add.add_argument("--reporter", help="上报者（缺省 HERDR_AGENT_NAME 或 helm）")
    add.add_argument("--suggestion", help="建议（文件+条目）")
    add.add_argument("--feedback-id", help="显式 FB ID（缺省自动取下一个）")
    add.add_argument("--root", help="项目根（缺省向上找 .crew/orchestration.json）")
    add.add_argument("--dry-run", action="store_true", help="只打印将写入的行")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = find_root(args.root)
    try:
        plan = build(args, root)
        if not args.dry_run:
            write_all(plan)
    except BugError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - IO/并发异常统一报错，不半写
        print(f"错误：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    prefix = "将写入" if args.dry_run else "已立项"
    print(f"{prefix}：{plan['feedback_id']} → {plan['target']}")
    print(f"- feedback：{plan['feedback_path']}")
    print(f"  {plan['feedback_row']}")
    print(f"- backlog：{plan['backlog_path']}")
    print(f"  {plan['backlog_row']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
