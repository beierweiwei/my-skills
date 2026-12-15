#!/usr/bin/env python3
"""技能资产静态校验：行数预算 / 悬空编号 / 三栈角色一致 / 指针写法 / 跨文档重复句 / 纯净度。

检查只做关键词/结构防漂移，不校验语义（T113 评审 P2-2）。

检查项：
  1. budget    行数预算：
               templates/AGENTS-编排节.md ≤150；qoder/opencode helm/firstmate ≤80；
               qoder/opencode worker（builder/planner/reviewer/runner/scout）≤50。
  2. rule-ref  references/ 与 templates/ 下出现的规则编号（D/R/W/WT/O/F/P/G/S/X、
               A1–A5、VR1–VR6）必须能在 crew-rules 索引或正文（crew-acceptance /
               verification-redlines）中解析；区间（如 D2–D6、A1–A5、VR1–VR6）
               逐号校验，含端点与中间号；悬空编号聚合为一条输出（前 5 项 + 计数）。
  3. role-parity  qoder 与 claude 同一角色：展开 include 后、运行时补充段之前的正文
               逐行必须相同（该段及其后动作清单标注含运行时差异，不参与比对）；
               opencode 独立正文，但不得出现 Qoder/Decline 字样。
               `templates/agents/_shared/*.body.md`（三栈共享）不得出现运行时专属词
               （qoder/opencode/claude/Decline/审批；按文件白名单例外）。聚合输出。
  4. pointer   角色模板（templates/agents/**）禁止裸写 references/crew-rules.md /
               crew-acceptance.md，必须使用 {{crew_rules}} / {{crew_acceptance}} token；
               AGENTS 受管块模板相反：只写技能根相对名，禁止
               {{skill_root}} / {{crew_rules}} / {{crew_acceptance}} 等绝对路径 token，
               且必须含技能根锚点 .crew/orchestration.json + skillRoot（防回退）。
  5. duplicate 跨文档按归一化整行比对，≥30 字的重复行报出；
               排除标题、表格分隔、代码块（含围栏与围栏内内容）。
               角色文件之间共用同构骨架（qoder/opencode 镜像与公共段落）不互比；
               角色/模板与文档正文之间的重复仍报出。
  6. purity    --purity：templates/、references/、scripts/ 零绝对路径
               （家目录与 Windows 盘符）；项目名/业务词来自维护者本地未跟踪
               denylist `<root>/purity.denylist`（每行一个词，# 注释），
               denylist 不随技能发布。scripts/tests/ 与 __pycache__ 不扫描。
  7. index     crew-rules.md 必须覆盖全部计划编号与 §0 两条入口指针、目标在计划文档
               清单内、无重复路由；索引页不得出现编号正文定义。缺号/野号 → fail。
  8. rule-id   除 crew-rules.md 外，同一编号只允许一处定义（标题或 **编号 开头）；
               S4.3 按独立编号匹配，父项 S4 不吞子项。重复 → fail。
  9. receipt-fields  receipts.md 字段表必须覆盖 crew-msg.py 基础字段 + 闸门/派生
               字段（task_refs/completion/remaining/kind/missing/...）。缺失 → fail。
 10. role-pointer  角色模板 references/ 指针必须在该角色矩阵白名单内；builder/
               planner/runner/scout 出现 dispatch/parallel-worktree/orchestration-core
               → fail；reviewer 允许 review.md。
 11. link      references/ 内相对 .md 链接目标不存在 → 默认 pending warn（计划内文档
               未落地不阻断）；`--strict-links` 时 fail（S3 终检用）。
 12. warn-only ticket.slim（工单基础正文 ≤15 行、含并行节 ≤19 行；出现回执字段规范词
               → warn）与 role.landing-pointer（角色/工单出现落点细节 → warn）。
 13. reporting-split  helm/firstmate 模板按 include 展开后的正文必须承接汇报分流
               （日常三句 / 进度三块 / A5.6 反向边界），缺失即 fail。
 14. phase-focus 阶段口径文件（发布/验收剧本、工单、review/acceptance/
               orchestration-core、helm/firstmate 角色面）同一分句内出现
               全量/测试套件/静态检查或 pytest|unittest 命令即报；仅同分句否定
               或合并点/定稿点/代码有变例外（T134）。
 15. review-scope  review.md 必须有派单前五类自检与负例回归清单；负例（T113/T132/T118）
               不得出现在对抗审查范围内（T136）。

输出：每个违规一行 `<文件>:<行号>: <规则>: <说明>`；全绿只输出一行摘要。
退出码：0 全绿；1 有违规；3 根目录/规则正文缺失或 SKILL.md 无法解析。
--version 打印 SKILL.md frontmatter 的 version 后退出。

用法：
  python3 scripts/crew-lint.py                 # 校验技能根（脚本所在目录的上一级）
  python3 scripts/crew-lint.py --root <技能根>
  python3 scripts/crew-lint.py --root . --purity   # 只跑纯净度检查
  python3 scripts/crew-lint.py --version       # 输出 SKILL.md 版本
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # 兄弟模块（含 spec 加载）

from crew_lint_core import (  # noqa: F401,E402  # 入口与测试共用
    BUDGETS,
    EXTRA_DOCS,
    Failure,
    PLANNED_DOCS,
    PLANNED_IDS,
    SCRIPT_ROOT,
    TEMPLATE_FILES,
    check_purity,
    parse_defined_ids,
    purity_files,
    skill_version,
)
from crew_lint_docs import (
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
from crew_lint_roles import (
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
from template_include import expand_includes  # noqa: F401  # 测试断言同实现
import crew_taskclass  # noqa: E402  # T237：运行时结构 lint（--runtime）


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="技能资产静态校验：行数预算/规则编号/指针写法/跨文档重复句/纯净度"
    )
    parser.add_argument("--root", help="技能根目录；默认脚本所在目录的上一级")
    parser.add_argument("--project", help="项目根（默认从 cwd/技能根向上找 .planning + manifest；找不到跳过组合产物检查）")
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


def main(argv: list[str] | None = None) -> int:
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
