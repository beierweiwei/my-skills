"""plan 结构 lint 与内容卫生检查入口（checks 为扫描唯一实现）。"""

from __future__ import annotations

import fnmatch
import re
import sys
from pathlib import Path

from ..docmodel import backlog_doc
from . import checks
from .checks import LintIssue
from .const import (
    PHASE_RE,
    PLAN_REF_RE,
    PROGRESS_ENTRY_RE,
    PROGRESS_NAME,
    PROGRESS_SECTION,
    STATUS_RE,
    TASK_PLAN_NAME,
)
from .model import Plan, _clip, load_config
from .progress import _portfolio_file
from .promises import _promise_done, _promise_id_re, _promise_receipt_text, _promise_rows
from .receipts import _report_receipts

HYGIENE_NEXT_STEP_MAX = checks.HYGIENE_NEXT_STEP_MAX  # 兼容既有调用方

def _lint_file(path: Path, root: Path, playbook: bool = False) -> list[LintIssue]:
    return checks.lint_file(path, root, playbook)


def lint_playbooks(target: Path) -> int:
    """剧本结构校验（复用 _lint_file 的 Phase/Status 解析；目录跳过 README.md）。"""
    if target.is_dir():
        root = target
        files = sorted(p for p in target.glob("*.md")
                       if p.is_file() and p.name.lower() != "readme.md")
    else:
        root = target.parent
        files = [target]
    issues: list[LintIssue] = []
    for path in files:
        issues.extend(_lint_file(path, root, playbook=True))
    if issues:
        for issue in issues:
            print(issue.format(), file=sys.stderr)
        print(f"剧本 lint 失败：{len(issues)} 处问题（{len(files)} 个剧本）。", file=sys.stderr)
        return 1
    print(f"剧本 lint ok：{len(files)} 个剧本结构合法。")
    return 0


def lint_plans(plans: list[Plan]) -> list[LintIssue]:
    issues: list[LintIssue] = []
    for plan in plans:
        issues.extend(_lint_file(plan.path, plan.root))
    return issues


EVIDENCE_HINT_RE = re.compile(r"`[^`]+`|\b[0-9a-f]{7,40}\b")


def _promise_lint_issues(root: Path, cfg: dict, plans: list[Plan]) -> list[LintIssue]:
    """承诺 lint（2.2.34 工单 08）：C 行标「已完成」但无证据/回执 → 结构失败。

    证据口径：C 行内出现「证据」/commit/反引号路径/哈希，或有关联回执
    （task/summary/findings/evidence 含该 C 编号）且 evidence 非空。
    行外签认记录不替代证据；不自动改状态。
    """
    pattern = cfg["portfolioMatch"]
    portfolio = next((p for p in plans if fnmatch.fnmatch(p.path.parent.name, pattern)), None)
    if portfolio is None:
        return []
    rows, _warnings = _promise_rows(portfolio, cfg["backlog"]["captainPrefix"])
    if not rows:
        return []
    receipts = _report_receipts(root)
    issues: list[LintIssue] = []
    for row in rows:
        if not _promise_done(row.cells):
            continue
        id_re = _promise_id_re(row.ident)
        row_evidence = any("证据" in cell_text or "commit" in cell_text.lower()
                           or EVIDENCE_HINT_RE.search(cell_text)
                           for cell_text in row.cells)
        receipt_evidence = any(
            id_re.search(_promise_receipt_text(receipt)) and receipt.get("evidence")
            for receipt in receipts)
        if row_evidence or receipt_evidence:
            continue
        issues.append(LintIssue(
            portfolio.rel, row.line, "承诺证据",
            f"C 行「{row.ident}」标已完成但无证据/回执（补证据/回执或改为搁置）"))
    return issues


_RELEASED_VERSION_RE = re.compile(r"^##\s+\[?v?(\d+\.\d+\.\d+)\]?")


def _changelog_released_sections(text: str) -> list[tuple[str, int, str]]:
    """CHANGELOG 已发布版本段：[(版本号, 标题行号, 正文)]；只认 `## N.N.N` 标题。"""
    sections: list[tuple[str, int, str]] = []
    version: str | None = None
    heading_line = 0
    body: list[str] = []
    for line_no, line in enumerate(text.splitlines(), 1):
        match = _RELEASED_VERSION_RE.match(line)
        if match:
            if version is not None:
                sections.append((version, heading_line, "\n".join(body)))
            version, heading_line, body = match.group(1), line_no, []
        elif line.startswith("## "):
            if version is not None:
                sections.append((version, heading_line, "\n".join(body)))
            version, body = None, []
        elif version is not None:
            body.append(line)
    if version is not None:
        sections.append((version, heading_line, "\n".join(body)))
    return sections


def _backlog_changelog_hygiene(root: Path, cfg: dict,
                               changelog: Path) -> list[LintIssue]:
    """T151/FB-098：Backlog 行未到终态但其 T-ID 已随版本发布 → 提示回填状态。

    只读、不阻断（计入卫生提醒）；Backlog 状态口径复用 backlog_doc 唯一实现。
    """
    try:
        rel = changelog.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        rel = changelog.resolve().as_posix()
    try:
        sections = _changelog_released_sections(changelog.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        return [LintIssue(rel, 1, "backlog-changelog",
                          f"CHANGELOG 不可读，跳过回填核对：{exc}")]
    path = _portfolio_file(root, cfg, TASK_PLAN_NAME)
    try:
        doc = backlog_doc.parse_backlog(path, prefix=cfg["backlog"]["agentPrefix"])
    except backlog_doc.BacklogParseError as exc:
        return [LintIssue(rel, 1, "backlog-changelog",
                          f"Backlog 不可读，跳过回填核对：{exc}")]
    issues: list[LintIssue] = []
    for item in doc.items:
        if item.status in backlog_doc.TERMINAL:
            continue
        pattern = re.compile(rf"(?<![A-Za-z0-9]){re.escape(item.id)}(?![0-9])")
        hit = next(((ver, line) for ver, line, body in sections
                    if pattern.search(body)), None)
        if hit is None:
            continue
        issues.append(LintIssue(
            rel, hit[1], "backlog-changelog",
            f"Backlog「{item.id}」标「{item.status_cell}」，但 CHANGELOG {hit[0]} "
            "已发布该 ID（回填：状态改 ✅ 并附版本/证据）"))
    return issues


def run_lint(plans: list[Plan], strict: bool = False,
             root: Path | None = None, cfg: dict | None = None,
             changelog: Path | None = None) -> int:
    """结构 lint（rc=1）+ 内容卫生提醒（默认 rc=0，--strict 才 rc=1）。

    root/cfg 提供时追加承诺 lint（C 行已完成须带证据，结构失败 rc=1）；
    changelog 提供时追加 Backlog 回填提醒（T151/FB-098，卫生提醒，不阻断）；
    缺省跳过以兼容既有内部调用。
    """
    issues = lint_plans(plans)
    if root is not None and cfg is not None:
        issues.extend(_promise_lint_issues(root, cfg, plans))
    hygiene = hygiene_issues(plans)
    if changelog is not None and root is not None and cfg is not None:
        hygiene.extend(_backlog_changelog_hygiene(root, cfg, changelog))
    for issue in issues:
        print(issue.format(), file=sys.stderr)
    for issue in hygiene:
        print(f"[提醒] {issue.format()}", file=sys.stderr)
    if issues:
        print(f"lint 失败：{len(issues)} 处问题（{len(plans)} 个 plan）。", file=sys.stderr)
        return 1
    if strict and hygiene:
        print(f"lint 严格模式失败：{len(hygiene)} 处卫生提醒（默认仅提醒，不阻断）。",
              file=sys.stderr)
        return 1
    suffix = (f"（另有 {len(hygiene)} 条卫生提醒，不阻断；--strict 可升为失败）"
              if hygiene else "")
    print(f"lint ok：{len(plans)} 个 plan 无结构问题{suffix}。")
    return 0


# —— 内容卫生 lint（2.2.16 T44）：实现见 checks.py（--lint 附带提醒，默认不改
# 退出码；--lint --strict 才阻断）。完成流整体豁免口径由 hygiene_issues 负责。

HYGIENE_NEXT_STEP_MAX = checks.HYGIENE_NEXT_STEP_MAX  # 兼容既有调用方


def _hygiene_file(path: Path, root: Path) -> list[LintIssue]:
    return checks.hygiene_file(path, root)


def hygiene_issues(plans: list[Plan]) -> list[LintIssue]:
    """各 plan 的内容卫生提醒（不阻断）；完成流整体豁免（含收口型 Next Step）。

    2.2.26 T62-c：另加 portfolio 层跨文件三类维护缺口探针（progress-date /
    plan-unregistered / phase-status-mismatch），不受完成流豁免影响（缺口探针的
    语义恰是状态对不上）。
    """
    issues: list[LintIssue] = []
    for plan in plans:
        if plan.phases and plan.complete >= plan.total:
            continue
        issues.extend(_hygiene_file(plan.path, plan.root))
    issues.extend(_portfolio_hygiene(plans))
    return issues


def _progress_hygiene(root: Path, cfg: dict) -> list[LintIssue]:
    """progress「自动驾驶里程」条目缺日期前缀提醒（T62-c1；应 `- YYYY-MM-DD …`）。"""
    pdir = str(cfg.get("portfolioDir") or ".planning/portfolio").rstrip("/")
    path = root / pdir / PROGRESS_NAME
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        rel = path.relative_to(root).as_posix()
    except OSError:
        return []
    issues: list[LintIssue] = []
    in_section = False
    for line_no, raw in enumerate(lines, 1):
        stripped = raw.strip()
        if stripped.startswith("## "):
            in_section = PROGRESS_SECTION in stripped
            continue
        if not in_section or not stripped.startswith("- "):
            continue
        if not PROGRESS_ENTRY_RE.match(stripped):
            issues.append(LintIssue(rel, line_no, "progress-date",
                f"progress 条目缺日期前缀（应 `- YYYY-MM-DD …`）：{_clip(stripped, 40)}"))
    return issues


def _portfolio_hygiene(plans: list[Plan]) -> list[LintIssue]:  # noqa: C901, PLR0912
    """portfolio 层跨文件卫生提醒（T62-c；CASE helm6332-board-hygiene-20261113-1）：

    - plan-unregistered：`.planning/*/task_plan.md` 存在但未登记 portfolio Phases
      （无 `- plan:` 行）——登记或归档。
    - phase-status-mismatch：portfolio Phase Status=complete 但引用 plan 内存在
      非 complete Phase——两侧状态对齐。
    """
    if not plans:
        return []
    root = plans[0].root
    cfg = load_config(root)
    issues = _progress_hygiene(root, cfg)
    pattern = cfg["portfolioMatch"]
    portfolio = next(
        (p for p in plans if fnmatch.fnmatch(p.path.parent.name, pattern)), None)
    if portfolio is None:
        return issues
    index = {p.rel: p for p in plans}
    registered: set[str] = set()
    for line in portfolio.sections.get("Phases", []):
        m = PLAN_REF_RE.match(line.strip())
        if m:
            registered.add(m.group(1).split("#")[0])
    for plan in plans:
        if plan is portfolio or plan.rel in registered:
            continue
        issues.append(LintIssue(plan.rel, 1, "plan-unregistered",
            f"plan 未登记 portfolio Phases（缺 `- plan: {plan.rel}` 行）；"
            "补登记或归档（移出 `.planning/*/task_plan.md` 扫描范围）"))
    # phase-status-mismatch：重扫 portfolio 文件关联 Phase 状态与 `- plan:` 引用
    #（`- plan:` 行通常先于 **Status:** 行出现，先收集再合成）
    phase_complete: dict[str, bool] = {}
    phase_ref: dict[str, tuple[int, str]] = {}
    current = None
    for line_no, raw in enumerate(portfolio.path.read_text(
            encoding="utf-8").splitlines(), 1):
        head = PHASE_RE.match(raw)
        if head:
            current = head.group(1)
            continue
        m = STATUS_RE.search(raw)
        if m and current:
            phase_complete[current] = m.group(1) == "complete"
            continue
        m = PLAN_REF_RE.match(raw.strip())
        if m and current:
            phase_ref[current] = (line_no, m.group(1).split("#")[0])
    for name, (line_no, ref) in phase_ref.items():
        target = index.get(ref)
        if not phase_complete.get(name) or target is None:
            continue
        unfinished = [pname for pname, st in target.phases if st != "complete"]
        if unfinished:
            issues.append(LintIssue(portfolio.rel, line_no, "phase-status-mismatch",
                f"portfolio Phase「{name}」complete 但引用 plan 内 Phase 未 "
                f"complete（{', '.join(unfinished[:3])}）；两侧状态对齐"))
    return issues
