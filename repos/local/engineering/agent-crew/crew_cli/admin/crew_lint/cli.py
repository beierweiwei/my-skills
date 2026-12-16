"""crew-lint 入口（admin.crew_lint.cli，T273 P2 迁入）。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ...core import taskclass as crew_taskclass
from ...core.template_include import expand_includes  # noqa: F401  # 测试断言同实现
from .core import (
    BUDGETS,
    EXTRA_DOCS,
    PLANNED_DOCS,
    PLANNED_IDS,
    SCRIPT_ROOT,
    TEMPLATE_FILES,
    Failure,
    check_purity,
    parse_defined_ids,
    purity_files,
    skill_version,
)
from .docs import (
    _code_receipt_fields,
    check_composed_duplicates,
    check_duplicates,
    check_index,
    check_pointers,
    check_project_layout,
    check_receipt_fields,
    check_rule_id_unique,
    check_rule_refs,
    find_project_root,
    parse_index,
)
from .roles import (
    check_budget,
    check_landing_pointer,
    check_links,
    check_phase_focus,
    check_reporting_split,
    check_review_scope,
    check_role_parity,
    check_role_pointers,
    check_script_manifest_refs,
    check_shared_runtime_words,
    check_ticket_slim,
    check_triage_rule_weave,
    check_worker_status_weave,
)

__all__ = [
    "BUDGETS",
    "EXTRA_DOCS",
    "Failure",
    "PLANNED_DOCS",
    "PLANNED_IDS",
    "SCRIPT_ROOT",
    "TEMPLATE_FILES",
    "check_purity",
    "parse_defined_ids",
    "purity_files",
    "skill_version",
    "_code_receipt_fields",
    "check_composed_duplicates",
    "check_duplicates",
    "check_index",
    "check_pointers",
    "check_project_layout",
    "check_receipt_fields",
    "check_rule_id_unique",
    "check_rule_refs",
    "find_project_root",
    "parse_index",
    "check_budget",
    "check_landing_pointer",
    "check_links",
    "check_phase_focus",
    "check_reporting_split",
    "check_review_scope",
    "check_role_parity",
    "check_role_pointers",
    "check_script_manifest_refs",
    "check_shared_runtime_words",
    "check_ticket_slim",
    "check_triage_rule_weave",
    "check_worker_status_weave",
    "expand_includes",
    "crew_taskclass",
    "build_parser",
    "main",
]

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="crew-lint.py",
        description="技能资产静态校验：行数预算/规则编号/指针写法/跨文档重复句/纯净度",
    )
    parser.add_argument("--root", help="技能根目录；默认脚本所在目录的上一级")
    parser.add_argument("--project", help="项目根（默认从 cwd/技能根向上找 .planning + manifest；找不到跳过组合产物检查）")  # noqa: E501
    parser.add_argument("--version", action="store_true", help="打印 SKILL.md frontmatter 版本")
    parser.add_argument(
        "--purity",
        action="store_true",
        help="只跑纯净度检查（绝对路径 + <root>/purity.denylist 本地词表）",
    )
    parser.add_argument(
        "--strict-links",
        action="store_true",
        help="references 相对链接缺失即失败（S3 终检；默认记 pending warn）",
    )
    parser.add_argument(
        "--runtime",
        metavar="项目根",
        help="T237：只跑运行时结构清单（task_kind 待补录/同类多工位/轮次新开/"
             "清理独立根），有发现 rc=1；不改任务/工位",
    )
    return parser


def main(argv: list[str] | None = None) -> int:  # noqa: C901, PLR0915
    args = build_parser().parse_args(argv)
    root = Path(args.root).expanduser().resolve() if args.root else SCRIPT_ROOT
    try:
        if args.version:
            print(skill_version(root))
            return 0
        if args.purity:
            purity_issues = check_purity(root)
            if purity_issues:
                for rel, lineno, rule, message in sorted(purity_issues):
                    print(f"{rel}:{lineno}: {rule}: {message}")
                print(f"crew-lint: {len(purity_issues)} purity issue(s)")
                return 1
            print(f"crew-lint: purity ok ({len(purity_files(root))} files)")
            return 0
        if args.runtime:
            project_root = Path(args.runtime).expanduser().resolve()
            findings = crew_taskclass.lint_work_items(project_root)
            lines = crew_taskclass.lint_lines(findings)
            if not lines:
                print("crew-lint: runtime ok（无待补录/同类多工位/轮次新开/"
                      "清理独立根）")
                return 0
            for line in lines:
                print(line)
            print(f"crew-lint: runtime {crew_taskclass.summary(findings)}")
            return 1
        rules, acceptance, redlines = parse_defined_ids(root)
        index_map, entries, index_problems = parse_index(root)
        receipt_fields = _code_receipt_fields(root)
    except Failure as exc:
        print(f"crew-lint: {exc}", file=sys.stderr)
        return 3

    issues: list[tuple[str, int, str, str]] = []
    warnings: list[tuple[str, int, str, str]] = []
    check_budget(root, issues)
    index_ids = check_index(root, index_map, entries, index_problems, issues)
    check_rule_refs(root, index_ids, rules, acceptance, redlines, issues)
    check_rule_id_unique(root, issues)
    check_receipt_fields(root, receipt_fields, issues)
    check_role_pointers(root, issues, warnings)
    check_script_manifest_refs(root, issues)
    check_links(root, args.strict_links, issues, warnings)
    check_ticket_slim(root, issues, warnings)
    check_landing_pointer(root, warnings)
    check_role_parity(root, issues)
    check_shared_runtime_words(root, issues)
    check_reporting_split(root, issues)
    check_worker_status_weave(root, issues)
    check_triage_rule_weave(root, issues)
    check_phase_focus(root, issues)
    check_review_scope(root, issues)
    check_pointers(root, issues)
    check_duplicates(root, issues)
    project_root = find_project_root(root, args.project)
    check_composed_duplicates(root, project_root, issues)
    check_project_layout(root, project_root, issues)

    if issues:
        for rel, lineno, rule, message in sorted(issues):
            print(f"{rel}:{lineno}: {rule}: {message}")
        print(f"crew-lint: {len(issues)} issue(s)")
        return 1

    for rel, lineno, rule, message in sorted(warnings):
        print(f"{rel}:{lineno}: warn({rule}): {message}")
    checked = {
        rel for rel in (*TEMPLATE_FILES, *EXTRA_DOCS) if (root / rel).is_file()
    }
    summary = f"crew-lint: ok ({len(checked)} files)"
    if warnings:
        summary += f"; {len(warnings)} warning(s)"
    print(summary)
    return 0

if __name__ == "__main__":
    sys.exit(main())
