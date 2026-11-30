#!/usr/bin/env python3
"""技能资产静态校验：行数预算 / 悬空编号 / 三栈角色一致 / 指针写法 / 跨文档重复句 / 纯净度。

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
               且必须含技能根锚点 .planning/orchestration.json + skillRoot（防回退）。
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
import ast
import re
import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # 兄弟模块 template_include
from template_include import expand_includes  # noqa: E402  # include 唯一实现（R4）

SCRIPT_ROOT = Path(__file__).resolve().parent.parent
ROLE_PREFIX = "templates/agents/"

BUDGETS: tuple[tuple[str, int], ...] = (
    ("templates/AGENTS-编排节.md", 150),
    ("templates/agents/qoder/helm.md", 80),
    ("templates/agents/qoder/firstmate.md", 80),
    ("templates/agents/qoder/builder.md", 50),
    ("templates/agents/qoder/planner.md", 50),
    ("templates/agents/qoder/reviewer.md", 50),
    ("templates/agents/qoder/runner.md", 50),
    ("templates/agents/qoder/scout.md", 50),
    ("templates/agents/opencode/helm.md", 80),
    ("templates/agents/opencode/firstmate.md", 80),
    ("templates/agents/opencode/builder.md", 50),
    ("templates/agents/opencode/planner.md", 50),
    ("templates/agents/opencode/reviewer.md", 50),
    ("templates/agents/opencode/runner.md", 50),
    ("templates/agents/opencode/scout.md", 50),
    ("templates/agents/_shared/helm.body.md", 80),
    ("templates/agents/_shared/firstmate.body.md", 80),
    ("templates/agents/_shared/builder.body.md", 50),
    ("templates/agents/_shared/planner.body.md", 50),
    ("templates/agents/_shared/reviewer.body.md", 50),
    ("templates/agents/_shared/runner.body.md", 50),
    ("templates/agents/_shared/scout.body.md", 50),
)
# 工单模板按「基础正文 ≤15 行、含并行节 ≤19 行」单独检查（ticket.slim），不进 budget。
EXTRA_TEMPLATES = ("templates/_templates/ticket.md",)
TEMPLATE_FILES = tuple(rel for rel, _ in BUDGETS) + EXTRA_TEMPLATES
EXTRA_DOCS = ("references/crew-rules.md", "references/receipts.md",
              "references/reporting.md", "references/crew-acceptance.md",
              "references/verification-redlines.md", "SKILL.md")
RULES_FILE = "references/crew-rules.md"
ACCEPTANCE_FILE = "references/crew-acceptance.md"
REDLINES_FILE = "references/verification-redlines.md"
TICKET_FILE = "templates/_templates/ticket.md"
RECEIPTS_FILE = "references/receipts.md"
CREW_MSG_FILE = "scripts/crew-msg.py"

# S1 索引计划：编号 → 允许的唯一正文文档（设计 §4 路由表 + §3.1 文件树）。
PLANNED_DOCS = {
    "orchestration-core.md",
    "dispatch.md",
    "parallel-worktree.md",
    "review.md",
    "receipts.md",
    "reporting.md",
    "crew-acceptance.md",
    "verification-redlines.md",
}
PLANNED_IDS = (
    {f"D{i}" for i in range(1, 10)}
    | {f"R{i}" for i in range(1, 7)}
    | {f"W{i}" for i in range(1, 6)}
    | {f"WT{i}" for i in range(1, 6)}
    | {f"O{i}" for i in range(1, 4)}
    | {f"F{i}" for i in range(1, 17)}
    | {f"P{i}" for i in range(1, 4)}
    | {f"G{i}" for i in range(1, 8)}
    | {"S1", "S2", "S3", "S4"}
    | {f"S4.{i}" for i in range(1, 9)}
    | {"X1", "X2"}
    | {f"A{i}" for i in range(1, 6)}
    | {f"VR{i}" for i in range(1, 7)}
)
INDEX_DOC_RE = re.compile(r"`([A-Za-z0-9._-]+\.md)`")
TABLE_ROW_RE = re.compile(r"^\s*\|")
DEF_HEADING_RE = re.compile(
    r"^#{1,6}\s+((?:WT|D|R|W|O|F|P|G|S|X)\d+(?:\.\d+)?)\s", re.MULTILINE)
LINK_RE = re.compile(r"\[[^\]]*\]\(([^)#\s]+\.md)\)")
# 角色 → 允许引用的 references 文档（设计 §3.3 矩阵 + 兼容索引页）。
ROLE_DOC_ALLOWED = {
    "helm": {"orchestration-core.md", "dispatch.md", "parallel-worktree.md",
             "review.md", "plan-discipline.md", "herdr-cheatsheet.md",
             "crew-acceptance.md", "receipts.md", "reporting.md",
             "crew-rules.md"},
    "firstmate": {"orchestration-core.md", "dispatch.md", "parallel-worktree.md",
                  "review.md", "plan-discipline.md", "herdr-cheatsheet.md",
                  "crew-acceptance.md", "receipts.md", "reporting.md",
                  "crew-rules.md"},
    "planner": {"receipts.md", "crew-acceptance.md", "crew-rules.md"},
    "builder": {"receipts.md", "verification-redlines.md",
                "crew-acceptance.md", "crew-rules.md"},
    "reviewer": {"receipts.md", "review.md", "verification-redlines.md",
                 "crew-acceptance.md", "crew-rules.md"},
    "runner": {"receipts.md", "verification-redlines.md",
               "crew-acceptance.md", "herdr-cheatsheet.md", "crew-rules.md"},
    "scout": {"receipts.md", "crew-acceptance.md", "crew-rules.md"},
}
ROLE_TOKEN_DOCS = {"{{crew_rules}}": "crew-rules.md",
                   "{{crew_acceptance}}": "crew-acceptance.md"}
ROLE_REF_RE = re.compile(r"references/([A-Za-z0-9._-]+\.md)")
TICKET_FORBIDDEN = ("status=", "changed_files", "evidence[]", "work_slot",
                    "R1–R6", "回执四要素", "工位处置")
LANDING_PATTERNS = (
    re.compile(r"\.planning/[^\s`]*evidence"),
    re.compile(r"crew/inbox"),
    re.compile(r"docs/evidence"),
    re.compile(r"YYYYMMDD"),
    re.compile(r"脱敏"),
)
RECEIPT_EXTRA_FIELDS = {"missing", "task_refs", "completion", "remaining",
                        "kind", "decisions_needed", "phase", "to",
                        "handoff_read_bytes", "gate"}

REF_PREFIXES = r"WT|VR|D|R|W|O|F|P|G|S|X|A"
RANGE_RE = re.compile(
    rf"({REF_PREFIXES})(\d+)(?:\.(\d+))?\s*[–—\-]\s*"
    rf"((?:{REF_PREFIXES}))?(\d+)(?:\.(\d+))?"
)
SINGLE_RE = re.compile(
    rf"(?<![A-Za-z0-9\[])({REF_PREFIXES})(\d+)(?:\.(\d+))?(?![A-Za-z0-9])"
)
DANGLING_SCAN_DIRS = ("references", "templates")
# [P0] 等优先级标记不是规则编号（规则并发编号从 P1 起）
PRIORITY_IGNORES = {"P0"}
BARE_POINTER_RE = re.compile(r"references/crew-(?:rules|acceptance)\.md")
AGENTS_TEMPLATE = "templates/AGENTS-编排节.md"
AGENTS_ABS_TOKEN_RE = re.compile(r"\{\{(?:skill_root|crew_rules|crew_acceptance)\}\}")
SKILL_ROOT_ANCHORS = (".planning/orchestration.json", "skillRoot")
BOLD_ID_RE = re.compile(
    r"^\s*(?:[-*+]\s+)?\*\*((?:WT|D|R|W|O|F|P|G|S|X)\d+(?:\.\d+)?)\s", re.MULTILINE)
A_HEADING_RE = re.compile(r"^#{1,6}\s+(A\d+(?:\.\d+)?)\s", re.MULTILINE)
# 验收子项在行内以 **A1.5 ...** 定义，不能只看行首
A_BOLD_RE = re.compile(r"\*\*(A\d+(?:\.\d+)?)\s")
VR_HEADING_RE = re.compile(r"^#{1,6}\s+(VR\d+(?:\.\d+)?)\s", re.MULTILINE)
VR_BOLD_RE = re.compile(r"\*\*(VR\d+(?:\.\d+)?)\s")
RUNTIME_SECTION_RE = re.compile(r"^##\s+运行时补充")
RUNTIME_MARKER_RE = re.compile(r"\s*·\s*(?:qoder|claude)\s*")
SHARED_DIR = "templates/agents/_shared"
# 共享正文不得出现运行时专属词；例外按文件列白名单（先列例外再收紧）。
SHARED_RUNTIME_WORDS = ("qoder", "opencode", "claude", "decline", "审批")
SHARED_RUNTIME_EXCEPTIONS = {
    "templates/agents/_shared/runner.body.md": (
        "crew-claude.py", "backend=claude", "claude flag"),
}
# 汇报分流：日常三句与进度三块名称近似，helm/firstmate 常读面必须显式分流。
REPORTING_SPLIT_FILES = (
    "templates/agents/_shared/helm.body.md",
    "templates/agents/_shared/firstmate.body.md",
    "templates/agents/claude/helm.md",
    "templates/agents/claude/firstmate.md",
    "templates/agents/qoder/helm.md",
    "templates/agents/qoder/firstmate.md",
    "templates/agents/opencode/helm.md",
    "templates/agents/opencode/firstmate.md",
)
REPORTING_SPLIT_REQUIRED = (
    ("三句", "日常三句"),
    ("三块", "进度三块"),
    ("汇报", "汇报触发词"),
    ("到哪一步", "到哪一步触发词"),
    ("对应节", "对应节映射"),
    ("reporting.md", "reporting.md 指针"),
    ("A5.6", "A5.6 完成口径"),
    ("不得用于进度", "A5.6 反向边界"),
)
# 阶段唯一重点（T134）：阶段口径相关文件不得出现跑全量/测试套件/静态检查/
# pytest|unittest 命令；例外只认同一分句的否定或合并点/定稿点/代码有变。
REVIEW_FILE = "references/review.md"
ADVERSARIAL_PLAYBOOK = "templates/playbooks/adversarial-review.md"
ORCHESTRATION_CORE_FILE = "references/orchestration-core.md"
PHASE_FOCUS_FILES = (
    "templates/playbooks/release.md",
    "templates/playbooks/real-action-verification.md",
    TICKET_FILE,
    REVIEW_FILE,
    ACCEPTANCE_FILE,
    ORCHESTRATION_CORE_FILE,
    *REPORTING_SPLIT_FILES,
)
PHASE_FOCUS_TOKENS = (
    "跑全量", "复跑全量", "执行全量", "重跑全量", "全量测试", "全量回归",
    "测试套件", "静态套件", "静态测试", "静态检查",
)
# pytest/unittest 用词边界，避免 `.pytest_cache` 等缓存噪声误报。
PHASE_FOCUS_FORBIDDEN_RE = (
    (re.compile(r"(?<![\w.])pytest\b"), "pytest"),
    (re.compile(r"(?<![\w.])unittest\b"), "unittest"),
)
PHASE_FOCUS_EXCEPTIONS = (
    "不得", "不再", "禁止", "无需", "不跑", "不执行", "不重复", "勿",
    "合并点", "定稿点", "代码有变",
)
PHASE_FOCUS_CLAUSE_RE = re.compile(r"[，,；;。!?！？]")
# 对抗审查执行自检（T136）：review.md 必须给五类自检与不再犯的负例回归。
REVIEW_SELF_CHECK = (
    ("派单前自检", "派单前自检"),
    ("五类", "五类"),
    ("常规交付", "常规交付"),
    ("定向检查", "定向检查"),
    ("不得把实现细节", "实现细节禁入"),
)
REVIEW_NEGATIVES = (
    ("T113", "汇报文案"),
    ("T132", "聚焦注入"),
    ("T118", "页签判定"),
)


class Failure(Exception):
    """根目录或规则正文不可用。"""


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise Failure(f"cannot read {path}: {exc}") from exc


def rel_posix(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def is_role(rel: str) -> bool:
    return rel.startswith(ROLE_PREFIX)


def parse_defined_ids(root: Path) -> tuple[set[str], set[str], set[str]]:
    rules_path = root / RULES_FILE
    acceptance_path = root / ACCEPTANCE_FILE
    if not rules_path.is_file() or not acceptance_path.is_file():
        missing = [str(p) for p in (rules_path, acceptance_path) if not p.is_file()]
        raise Failure("missing rule source: " + ", ".join(missing))
    rules = set(BOLD_ID_RE.findall(read_text(rules_path)))
    acceptance_text = read_text(acceptance_path)
    acceptance = set(A_HEADING_RE.findall(acceptance_text))
    acceptance.update(A_BOLD_RE.findall(acceptance_text))
    redlines: set[str] = set()
    redlines_path = root / REDLINES_FILE
    if redlines_path.is_file():
        redlines_text = read_text(redlines_path)
        redlines.update(VR_HEADING_RE.findall(redlines_text))
        redlines.update(VR_BOLD_RE.findall(redlines_text))
    return rules, acceptance, redlines


def check_budget(root: Path, issues: list[tuple[str, int, str, str]]) -> None:
    for rel, limit in BUDGETS:
        path = root / rel
        if not path.is_file():
            issues.append((rel, 1, "budget", f"missing required file (limit {limit})"))
            continue
        count = len(read_text(path).splitlines())
        if count > limit:
            issues.append((rel, limit + 1, "budget", f"{count} lines > {limit}"))


def expand_range(match: re.Match) -> tuple[list[str], str | None]:
    prefix, start_num, start_sub, end_prefix, end_num, end_sub = match.groups()
    if end_prefix and end_prefix != prefix:
        return [], f"range prefix mismatch: {prefix} vs {end_prefix}"
    start = int(start_num)
    end = int(end_num)
    start_s = int(start_sub) if start_sub else None
    end_s = int(end_sub) if end_sub else start_s
    if start_s is not None and end_s is not None and start == end:
        if end_s < start_s:
            return [], f"descending range {prefix}{start}.{start_s}-{prefix}{end}.{end_s}"
        return [f"{prefix}{start}.{i}" for i in range(start_s, end_s + 1)], None
    if start_s is None and end_s is None:
        if end < start:
            return [], f"descending range {prefix}{start}-{prefix}{end}"
        return [f"{prefix}{i}" for i in range(start, end + 1)], None
    # 跨基数/混合子号：只校验端点
    first = f"{prefix}{start}" + (f".{start_s}" if start_s is not None else "")
    last = f"{prefix}{end}" + (f".{end_s}" if end_s is not None else "")
    return [first, last], None


def _pool_for(ident: str, rules: set[str], acceptance: set[str],
              redlines: set[str]) -> tuple[set[str], str]:
    if ident.startswith("VR"):
        return redlines, REDLINES_FILE
    if ident.startswith("A"):
        return acceptance, ACCEPTANCE_FILE
    return rules, RULES_FILE


def _scan_docs(root: Path) -> list[Path]:
    docs: list[Path] = []
    for name in DANGLING_SCAN_DIRS:
        base = root / name
        if base.is_dir():
            docs.extend(sorted(base.rglob("*.md")))
    return docs


def check_rule_refs(
    root: Path,
    index_ids: set[str],
    rules: set[str],
    acceptance: set[str],
    redlines: set[str],
    issues: list[tuple[str, int, str, str]],
) -> None:
    """references/ 与 templates/ 内引用的编号必须能被索引或正文解析；聚合输出。"""
    dangling: list[str] = []
    for path in _scan_docs(root):
        rel = rel_posix(path, root)
        in_code = False
        for lineno, line in enumerate(read_text(path).splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("```") or stripped.startswith("~~~"):
                in_code = not in_code
                continue
            if in_code:
                continue
            referenced: dict[str, str] = {}
            for match in RANGE_RE.finditer(line):
                ids, error = expand_range(match)
                if error:
                    dangling.append(f"{rel}:{lineno} {error}")
                    continue
                for ident in ids:
                    referenced.setdefault(ident, match.group(0).strip())
            for match in SINGLE_RE.finditer(line):
                ident = match.group(1) + match.group(2)
                if match.group(3):
                    ident += "." + match.group(3)
                referenced.setdefault(ident, ident)
            for ident in sorted(referenced):
                if ident in PRIORITY_IGNORES:
                    continue
                pool, source = _pool_for(ident, rules, acceptance, redlines)
                if ident in pool or ident in index_ids:
                    continue
                dangling.append(
                    f"{rel}:{lineno} {ident} not indexed/defined in {source}")
    if dangling:
        shown = "；".join(dangling[:5])
        more = f"；另 {len(dangling) - 5} 处" if len(dangling) > 5 else ""
        issues.append((
            "references/templates", 1, "rule-ref",
            f"{len(dangling)} 处悬空编号：{shown}{more}",
        ))


def _table_cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def parse_index(root: Path) -> tuple[dict[str, str], list[tuple[str, str]], list[str]]:
    """解析 crew-rules 索引表：返回 (编号→文档, §0 入口行, 问题)。"""
    mapping: dict[str, str] = {}
    entries: list[tuple[str, str]] = []
    problems: list[str] = []
    for lineno, line in enumerate(read_text(root / RULES_FILE).splitlines(), 1):
        if not TABLE_ROW_RE.match(line):
            continue
        cells = _table_cells(line)
        if len(cells) < 3 or set(cells[0]) <= set("-: "):
            continue
        if cells[0] in ("入口", "编号") or cells[1] == "唯一正文":
            continue  # 表头
        first = cells[0]
        target_match = INDEX_DOC_RE.search(cells[1])
        if not target_match:
            problems.append(f"{RULES_FILE}:{lineno} 路由行缺目标文档")
            continue
        target = target_match.group(1)
        if "§0" in first or "入口与角色继承" in first or "角色→模型选择" in first:
            entries.append((first, target))
            continue
        ids: set[str] = set()
        for match in RANGE_RE.finditer(first):
            expanded, error = expand_range(match)
            if error:
                problems.append(f"{RULES_FILE}:{lineno} {error}")
                continue
            ids.update(expanded)
        for match in SINGLE_RE.finditer(first):
            ident = match.group(1) + match.group(2)
            if match.group(3):
                ident += "." + match.group(3)
            ids.add(ident)
        if not ids:
            problems.append(f"{RULES_FILE}:{lineno} 路由行无编号")
            continue
        for ident in ids:
            if ident in mapping:
                problems.append(f"{RULES_FILE}:{lineno} 编号 {ident} 重复路由")
            mapping[ident] = target
    return mapping, entries, problems


def check_index(root: Path, mapping: dict[str, str], entries: list[tuple[str, str]],
                problems: list[str], issues: list[tuple[str, int, str, str]]) -> set[str]:
    """索引完整/无野号/目标在计划清单/§0 两条入口/索引无正文；返回索引编号集合。"""
    for problem in problems:
        issues.append((RULES_FILE, 1, "index", problem))
    required_entries = {
        "入口与角色继承": "orchestration-core.md",
        "角色→模型选择": "dispatch.md",
    }
    for keyword, expected in required_entries.items():
        targets = [target for label, target in entries if keyword in label]
        if not targets:
            issues.append((RULES_FILE, 1, "index", f"缺 §0 入口指针：{keyword}"))
        elif expected not in targets:
            issues.append((RULES_FILE, 1, "index",
                           f"§0 入口 {keyword} 应指向 {expected}，实际 {targets}"))
    missing = sorted(PLANNED_IDS - set(mapping))
    extra = sorted(set(mapping) - PLANNED_IDS)
    if missing:
        issues.append((RULES_FILE, 1, "index", "索引缺号：" + ", ".join(missing)))
    if extra:
        issues.append((RULES_FILE, 1, "index", "索引野号：" + ", ".join(extra)))
    for ident, target in sorted(mapping.items()):
        if target not in PLANNED_DOCS:
            issues.append((RULES_FILE, 1, "index",
                           f"{ident} 目标 {target} 不在计划文档清单"))
    text = read_text(root / RULES_FILE)
    bodies = sorted(set(DEF_HEADING_RE.findall(text)) | set(BOLD_ID_RE.findall(text)))
    if bodies:
        issues.append((RULES_FILE, 1, "index",
                       "索引页含编号正文定义：" + ", ".join(bodies[:5])))
    return set(mapping)


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def check_rule_id_unique(root: Path,
                         issues: list[tuple[str, int, str, str]]) -> None:
    """除索引页外，同一编号只允许一处定义（标题或 **编号 开头）。"""
    seen: dict[str, list[str]] = {}
    references = root / "references"
    if not references.is_dir():
        return
    for path in sorted(references.glob("*.md")):
        if path.name == "crew-rules.md":
            continue
        rel = rel_posix(path, root)
        text = read_text(path)
        found: list[tuple[str, int]] = []
        for pattern in (DEF_HEADING_RE, A_HEADING_RE, VR_HEADING_RE):
            for match in pattern.finditer(text):
                ident = match.group(1)
                if ident:
                    found.append((ident, _line_of(text, match.start())))
        for lineno, line in enumerate(text.splitlines(), 1):
            for ident in (BOLD_ID_RE.findall(line) + A_BOLD_RE.findall(line)
                          + VR_BOLD_RE.findall(line)):
                found.append((ident, lineno))
        for ident, lineno in found:
            seen.setdefault(ident, []).append(f"{rel}:{lineno}")
    for ident in sorted(seen):
        locations = seen[ident]
        if len(locations) > 1:
            rel, lineno = locations[0].rsplit(":", 1)
            issues.append((rel, int(lineno), "rule-id",
                           f"{ident} 定义了 {len(locations)} 次："
                           + ", ".join(locations[:5])))


def _code_receipt_fields(root: Path) -> set[str]:
    path = root / CREW_MSG_FILE
    if not path.is_file():
        raise Failure(f"missing {path}")
    try:
        tree = ast.parse(read_text(path))
    except SyntaxError as exc:
        raise Failure(f"cannot parse {path}: {exc}") from exc
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        names = [target.id for target in node.targets if isinstance(target, ast.Name)]
        if "RECEIPT_FIELDS" not in names:
            continue
        if isinstance(node.value, (ast.Tuple, ast.List)):
            return {elt.value for elt in node.value.elts
                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str)}
    raise Failure("crew-msg.py 缺少 RECEIPT_FIELDS")


def check_receipt_fields(root: Path, code_fields: set[str],
                         issues: list[tuple[str, int, str, str]]) -> None:
    """receipts.md 字段表必须覆盖代码基础字段 + 闸门/派生字段。"""
    required = code_fields | RECEIPT_EXTRA_FIELDS
    text = read_text(root / RECEIPTS_FILE)
    found = {match.group(1) for match in re.finditer(r"`([a-z_]+)(?:\[\])?`", text)}
    missing = sorted(required - found)
    if missing:
        issues.append((RECEIPTS_FILE, 1, "receipt-fields",
                       "字段表缺字段：" + ", ".join(missing)))


ROLE_POINTER_STRICT = {"planner", "builder", "runner", "scout", "reviewer"}


SCRIPT_REF_RE = re.compile(r"scripts/([A-Za-z0-9_.-]+\.py)")
# 明确不随项目安装、仅供技能源自检的脚本（模板可引用）。
UNMANAGED_SCRIPTS = frozenset({"crew-lint.py"})


def _init_script_manifest(root: Path) -> set[str] | None:
    path = root / "scripts/init.py"
    if not path.is_file():
        return None
    try:
        tree = ast.parse(read_text(path))
    except SyntaxError:
        return None
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        if "SCRIPT_MANIFEST" not in names:
            continue
        try:
            value = ast.literal_eval(node.value)
        except (ValueError, SyntaxError):
            return None
        if isinstance(value, list) and all(isinstance(x, str) for x in value):
            return set(value)
    return None


def check_script_manifest_refs(root: Path,
                               issues: list[tuple[str, int, str, str]]) -> None:
    """T135：模板引用的受管脚本必须已在 SCRIPT_MANIFEST（防再犯漏装）。"""
    manifest = _init_script_manifest(root)
    if manifest is None:
        return
    seen: dict[str, str] = {}
    templates = root / "templates"
    if not templates.is_dir():
        return
    for path in sorted(templates.rglob("*.md")):
        rel = path.relative_to(root).as_posix()
        for match in SCRIPT_REF_RE.finditer(read_text(path)):
            seen.setdefault(match.group(1), rel)
    for name, rel in sorted(seen.items()):
        if name in UNMANAGED_SCRIPTS or name in manifest:
            continue
        if not (root / "scripts" / name).is_file():
            continue
        issues.append((
            rel, 1, "script-manifest",
            f"模板引用受管脚本 scripts/{name} 未登记 SCRIPT_MANIFEST（安装后缺失）"))


def check_role_pointers(root: Path,
                        issues: list[tuple[str, int, str, str]],
                        warnings: list[tuple[str, int, str, str]]) -> None:
    """角色模板只能引用矩阵允许的 references 文档；S1 角色越界即 fail，编排者（S2）记 warn。"""
    agents = root / "templates/agents"
    if not agents.is_dir():
        return
    for runtime in ("qoder", "claude", "opencode"):
        directory = agents / runtime
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.md")):
            allowed = ROLE_DOC_ALLOWED.get(path.stem)
            if allowed is None:
                continue
            rel = rel_posix(path, root)
            try:
                text = expand_includes(read_text(path), root)
            except ValueError as exc:
                issues.append((rel, 1, "role-pointer", f"include 展开失败：{exc}"))
                continue
            for lineno, line in enumerate(text.splitlines(), 1):
                docs = set(ROLE_REF_RE.findall(line))
                for token, doc in ROLE_TOKEN_DOCS.items():
                    if token in line:
                        docs.add(doc)
                for doc in sorted(docs):
                    if doc in allowed:
                        continue
                    message = f"{path.stem} 引用了矩阵不允许的文档 {doc}"
                    if path.stem in ROLE_POINTER_STRICT:
                        issues.append((rel, lineno, "role-pointer", message))
                    else:
                        warnings.append((rel, lineno, "role-pointer-pending", message))


def check_links(root: Path, strict: bool,
                issues: list[tuple[str, int, str, str]],
                warnings: list[tuple[str, int, str, str]]) -> None:
    """references/ 内相对 .md 链接目标必须存在；未落地默认 pending warn。"""
    references = root / "references"
    if not references.is_dir():
        return
    for path in sorted(references.glob("*.md")):
        rel = rel_posix(path, root)
        for lineno, line in enumerate(read_text(path).splitlines(), 1):
            for target in LINK_RE.findall(line):
                if target.startswith(("http://", "https://")):
                    continue
                if (path.parent / target).resolve().is_file():
                    continue
                message = f"链接目标不存在：{target}"
                if strict:
                    issues.append((rel, lineno, "link", message))
                else:
                    warnings.append((rel, lineno, "link-pending",
                                     message + "（计划内未落地，不阻断）"))


def check_ticket_slim(root: Path,
                      issues: list[tuple[str, int, str, str]],
                      warnings: list[tuple[str, int, str, str]]) -> None:
    """工单模板瘦身：基础正文 ≤15 行、含并行节 ≤19 行；规范词只 warn。"""
    path = root / TICKET_FILE
    if not path.is_file():
        issues.append((TICKET_FILE, 1, "ticket.slim", "missing ticket template"))
        return
    lines = read_text(path).splitlines()
    total = len(lines)
    while total and not lines[total - 1].strip():
        total -= 1
    parallel_at = next((i for i, line in enumerate(lines)
                        if line.strip().startswith("## 并行依赖分析")), total)
    base = len(lines[:parallel_at])
    while base and not lines[base - 1].strip():
        base -= 1
    if base > 15:
        warnings.append((TICKET_FILE, 1, "ticket.slim",
                         f"基础正文 {base} 行 > 15，拆单或引用"))
    if total > 19:
        warnings.append((TICKET_FILE, 1, "ticket.slim",
                         f"全文 {total} 行 > 19（含并行节），拆单或引用"))
    text = "\n".join(lines)
    for word in TICKET_FORBIDDEN:
        if word in text:
            lineno = next(i for i, line in enumerate(lines, 1) if word in line)
            warnings.append((TICKET_FILE, lineno, "ticket.slim",
                             f"出现回执/角色规范词「{word}」，改引用 receipts.md"))


def check_landing_pointer(root: Path,
                          warnings: list[tuple[str, int, str, str]]) -> None:
    """角色文档/工单出现证据落点细节（非一行指针）→ warn。"""
    paths = sorted((root / "templates/agents").rglob("*.md"))
    ticket = root / TICKET_FILE
    if ticket.is_file():
        paths.append(ticket)
    for path in paths:
        if not path.is_file():
            continue
        rel = rel_posix(path, root)
        for lineno, line in enumerate(read_text(path).splitlines(), 1):
            for pattern in LANDING_PATTERNS:
                if pattern.search(line):
                    warnings.append(
                        (rel, lineno, "landing-pointer",
                         "证据落点细节，改引用 receipts.md『回执与证据落点』"))
                    break


def _role_body(path: Path, root: Path) -> list[str]:
    """展开 include 后、运行时补充段之前的正文（运行时差异段不参与比对）。"""
    text = expand_includes(read_text(path), root)
    if "-->\n" in text:
        text = text.split("-->\n", 1)[1]
    lines: list[str] = []
    for line in text.splitlines():
        if RUNTIME_SECTION_RE.match(line):
            break
        lines.append(RUNTIME_MARKER_RE.sub("", line).rstrip())
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return lines


def check_role_parity(root: Path,
                      issues: list[tuple[str, int, str, str]]) -> None:
    """qoder 与 claude 同角色正文一致；opencode 不得含 Qoder/Decline 字样。"""
    qoder = root / "templates/agents/qoder"
    claude = root / "templates/agents/claude"
    if qoder.is_dir() and claude.is_dir():
        roles = sorted({path.stem for path in qoder.glob("*.md")}
                       & {path.stem for path in claude.glob("*.md")})
        diffs: list[str] = []
        for role in roles:
            try:
                left = _role_body(qoder / f"{role}.md", root)
                right = _role_body(claude / f"{role}.md", root)
            except ValueError as exc:
                diffs.append(f"{role}: {exc}")
                continue
            if left == right:
                continue
            for lineno, (one, other) in enumerate(zip(left, right), 1):
                if one != other:
                    diffs.append(
                        f"{role}:{lineno} qoder={one!r} claude={other!r}")
                    break
            else:
                longer = left if len(left) > len(right) else right
                extra = next(
                    (line for line in longer[min(len(left), len(right)):] if line),
                    "")
                diffs.append(
                    f"{role}: 行数不同 qoder={len(left)} claude={len(right)}；"
                    f"首个多出行={extra!r}")
        if diffs:
            shown = "；".join(diffs[:5])
            more = f"；另 {len(diffs) - 5} 个角色" if len(diffs) > 5 else ""
            issues.append((
                "templates/agents", 1, "role-parity",
                f"{len(diffs)} 个角色 qoder/claude 不一致：{shown}{more}",
            ))
    opencode = root / "templates/agents/opencode"
    if opencode.is_dir():
        hits: list[str] = []
        for path in sorted(opencode.glob("*.md")):
            text = read_text(path)
            for word in ("Qoder", "Decline"):
                if word in text:
                    hits.append(f"{path.name}:{word}")
        if hits:
            shown = "；".join(hits[:5])
            more = f"；另 {len(hits) - 5} 处" if len(hits) > 5 else ""
            issues.append((
                "templates/agents/opencode", 1, "role-parity",
                f"{len(hits)} 处 opencode 运行时字样：{shown}{more}",
            ))


def check_shared_runtime_words(root: Path,
                               issues: list[tuple[str, int, str, str]]) -> None:
    """共享正文（`_shared/*.body.md`）不得含运行时专属词（R3）。

    共享正文被三栈同时展开，出现 qoder/opencode/claude/Decline/审批 即说明运行时
    差异漏进了公共段；确属跨栈通用脚本名的按文件列白名单（如 crew-claude.py）。
    """
    directory = root / SHARED_DIR
    if not directory.is_dir():
        return
    hits: list[str] = []
    for path in sorted(directory.glob("*.body.md")):
        rel = rel_posix(path, root)
        text = read_text(path)
        for allowed in SHARED_RUNTIME_EXCEPTIONS.get(rel, ()):
            text = text.replace(allowed, "")
        folded = text.casefold()
        for word in SHARED_RUNTIME_WORDS:
            if word.casefold() in folded:
                hits.append(f"{path.name}:{word}")
    if hits:
        shown = "；".join(hits[:5])
        more = f"；另 {len(hits) - 5} 处" if len(hits) > 5 else ""
        issues.append((
            SHARED_DIR, 1, "role-parity",
            f"{len(hits)} 处共享正文运行时专属词：{shown}{more}",
        ))


def check_reporting_split(root: Path,
                          issues: list[tuple[str, int, str, str]]) -> None:
    """helm/firstmate 模板（include 展开后）必须承接汇报分流与 A5.6 反向边界。

    日常三句（对话）与进度三块（进度答问）名称近似，分流句必须出现在角色常读面。
    按渲染正文校验：共享正文经 include 进入各运行时面，独立正文面也须自带关键词。
    """
    for rel in REPORTING_SPLIT_FILES:
        path = root / rel
        if not path.is_file():
            continue
        try:
            text = expand_includes(read_text(path), root)
        except ValueError as exc:
            issues.append((rel, 1, "reporting-split", f"include 展开失败：{exc}"))
            continue
        missing = [label for keyword, label in REPORTING_SPLIT_REQUIRED
                   if keyword not in text]
        if missing:
            issues.append((
                rel, 1, "reporting-split",
                "汇报分流缺失：" + "、".join(missing),
            ))


WORKER_STATUS_ROLE_FILES = (
    "templates/agents/claude/helm.md",
    "templates/agents/qoder/helm.md",
    "templates/agents/opencode/helm.md",
    "templates/agents/claude/firstmate.md",
    "templates/agents/qoder/firstmate.md",
    "templates/agents/opencode/firstmate.md",
)


def check_worker_status_weave(root: Path,
                              issues: list[tuple[str, int, str, str]]) -> None:
    """T130 编织检查：「在跑」只有一个判据，脚本/清单/规则/角色四处不得漂移。

    同一状态模型分散在 guard、单一口径命令与角色文案，任何一处漏改都会重现
    「guard 说没人、总舵说在跑」的分裂（FB-088/FB-089）。最小防线：
    - 唯一实现 `crew_workers.py` 与 CLI `crew-workers.py` 必须存在；
    - init SCRIPT_MANIFEST 必须安装两者（否则项目侧命令缺失）；
    - orchestration-core G4 与全部 helm/firstmate 动作清单必须提到 CLI。
    """
    # 最小夹具（无 guard、无判定模块）不强制；真实技能源两者至少其一存在即校验。
    if not ((root / "scripts/crew_workers.py").is_file()
            or (root / "scripts/crew-guard.py").is_file()):
        return
    for rel in ("scripts/crew_workers.py", "scripts/crew-workers.py"):
        if not (root / rel).is_file():
            issues.append((rel, 1, "worker-status", f"缺少在跑判定文件：{rel}"))
    init_path = root / "scripts/init.py"
    if init_path.is_file():
        init_text = read_text(init_path)
        for name in ("crew_workers.py", "crew-workers.py"):
            if name not in init_text:
                issues.append((
                    "scripts/init.py", 1, "worker-status",
                    f"SCRIPT_MANIFEST 未登记 {name}（安装后命令缺失）"))
    core = root / "references/orchestration-core.md"
    if core.is_file() and "crew-workers.py" not in read_text(core):
        issues.append((
            "references/orchestration-core.md", 1, "worker-status",
            "G4 在跑口径未指向单一口径命令 crew-workers.py"))
    guard = root / "scripts/crew-guard.py"
    if guard.is_file() and "crew_workers" not in read_text(guard):
        issues.append((
            "scripts/crew-guard.py", 1, "worker-status",
            "guard 未复用 crew_workers 唯一判定"))
    for rel in WORKER_STATUS_ROLE_FILES:
        path = root / rel
        if path.is_file() and "crew-workers.py" not in read_text(path):
            issues.append((
                rel, 1, "worker-status",
                "动作清单未指向 crew-workers.py --active（在跑口径漂移）"))


def check_triage_rule_weave(root: Path,
                            issues: list[tuple[str, int, str, str]]) -> None:
    """T131 编织检查：流程问题必须按 bug 闭环，规则/回执/角色三面不得漂移。

    最小防线（不判断语义、不猜 backlog 重复）：
    - orchestration-core 有「反馈分诊」节，含禁止「下次注意」、举一反三、归因去向、总舵自纠；
    - receipts.md R5 是规则真源，同样含四类硬词；
    - 全部 helm/firstmate 角色面（含共享正文展开）必须点到「下次注意」与「举一反三」。
    """
    core = root / "references/orchestration-core.md"
    if not core.is_file():
        return
    core_text = read_text(core)
    for phrase, label in (
            ("反馈分诊", "分诊节"),
            ("下次注意", "禁止只记录不修复"),
            ("举一反三", "举一反三"),
            ("同源合并", "归因去向"),
            ("自身判断错误", "总舵自纠")):
        if phrase not in core_text:
            issues.append((
                "references/orchestration-core.md", 1, "triage-rule",
                f"反馈分诊缺少：{label}（{phrase}）"))
    receipts = root / "references/receipts.md"
    if receipts.is_file():
        receipts_text = read_text(receipts)
        for phrase in ("下次注意", "举一反三", "同源合并", "自身判断错误"):
            if phrase not in receipts_text:
                issues.append((
                    "references/receipts.md", 1, "triage-rule",
                    f"R5 缺少硬规则关键词：{phrase}"))
    for rel in WORKER_STATUS_ROLE_FILES:
        path = root / rel
        if not path.is_file():
            continue
        try:
            text = expand_includes(read_text(path), root)
        except ValueError as exc:
            issues.append((rel, 1, "triage-rule", f"include 展开失败：{exc}"))
            continue
        for phrase in ("下次注意", "举一反三"):
            if phrase not in text:
                issues.append((
                    rel, 1, "triage-rule",
                    f"动作清单缺少流程问题 bug 化硬规则：{phrase}"))
        # P1-1 写权一致：副舵不得直写 portfolio，crew-bug.py 只能由总舵立项。
        if "firstmate" in rel and "crew-bug.py" in text and "交总舵" not in text:
            issues.append((
                rel, 1, "triage-rule",
                "副舵流程问题须「交总舵 crew-bug.py 立项」，不得直写 portfolio"))


def _clause_at(text: str, start: int, end: int) -> str:
    """返回 start 所在分句：按逗号/分号/句号切分，顿号与冒号不拆。"""
    left = 0
    for match in PHASE_FOCUS_CLAUSE_RE.finditer(text, 0, start):
        left = match.end()
    tail = PHASE_FOCUS_CLAUSE_RE.search(text, end)
    right = tail.start() if tail else len(text)
    return text[left:right]


def _phase_focus_hits(line: str) -> list[str]:
    """同分句内出现全量/套件/静态检查或 pytest|unittest 即命中；
    例外只认同分句否定或合并点/定稿点/代码有变。"""
    hits: list[str] = []
    for token in PHASE_FOCUS_TOKENS:
        start = line.find(token)
        while start >= 0:
            clause = _clause_at(line, start, start + len(token))
            if not any(exc in clause for exc in PHASE_FOCUS_EXCEPTIONS):
                hits.append(token)
                break
            start = line.find(token, start + 1)
    for pattern, label in PHASE_FOCUS_FORBIDDEN_RE:
        for match in pattern.finditer(line):
            clause = _clause_at(line, match.start(), match.end())
            if not any(exc in clause for exc in PHASE_FOCUS_EXCEPTIONS):
                hits.append(label)
                break
    return hits


def check_phase_focus(root: Path,
                      issues: list[tuple[str, int, str, str]]) -> None:
    """T134：阶段口径文件不得重复跑全量/测试套件/静态检查（同分句例外）。"""
    for rel in PHASE_FOCUS_FILES:
        path = root / rel
        if not path.is_file():
            continue
        for lineno, line in enumerate(read_text(path).splitlines(), 1):
            hits = _phase_focus_hits(line)
            if hits:
                issues.append((
                    rel, lineno, "phase-focus",
                    "阶段口径文件同分句重复全量测试字样：" + "、".join(hits)
                    + "（全量只在合并点跑一次）",
                ))


def _section_by_prefix(text: str, prefix: str) -> tuple[str, int] | None:
    """返回（节正文，节标题文件真实行号）。"""
    match = re.search(rf"^##\s+{re.escape(prefix)}.*$", text, re.MULTILINE)
    if not match:
        return None
    start = match.end()
    if start < len(text) and text[start] == "\n":
        start += 1
    rest = text[start:]
    nxt = re.search(r"^##\s+", rest, re.MULTILINE)
    body = rest[:nxt.start()] if nxt else rest
    heading_line = text.count("\n", 0, match.start()) + 1
    return body, heading_line


def _first_line_with(body: str, heading_line: int, needle: str) -> int | None:
    for offset, line in enumerate(body.splitlines(), 1):
        if needle in line:
            return heading_line + offset
    return None


def check_review_scope(root: Path,
                       issues: list[tuple[str, int, str, str]]) -> None:
    """T136：派单前五类自检必在 review.md；负例不得进入对抗审查范围。"""
    path = root / REVIEW_FILE
    if not path.is_file():
        return
    text = read_text(path)
    scope_info = _section_by_prefix(text, "适用范围")
    excluded_info = _section_by_prefix(text, "不进审查")
    if scope_info is None:
        issues.append((REVIEW_FILE, 1, "review-scope", "缺少「适用范围」节"))
    else:
        scope, scope_line = scope_info
        for keyword, label in REVIEW_SELF_CHECK:
            if keyword not in scope:
                issues.append((
                    REVIEW_FILE, scope_line, "review-scope",
                    f"派单前自检缺少：{label}（{keyword}）",
                ))
        for task_id, _label in REVIEW_NEGATIVES:
            hit_line = _first_line_with(scope, scope_line, task_id)
            if hit_line is not None:
                issues.append((
                    REVIEW_FILE, hit_line, "review-scope",
                    f"负例被列入对抗审查范围：{task_id}",
                ))
    if excluded_info is None:
        issues.append((REVIEW_FILE, 1, "review-scope", "缺少「不进审查」节"))
    else:
        excluded, excluded_line = excluded_info
        for task_id, label in REVIEW_NEGATIVES:
            if task_id not in excluded or label not in excluded:
                issues.append((
                    REVIEW_FILE, excluded_line, "review-scope",
                    f"负例未登记不进审查：{task_id} {label}",
                ))
    playbook = root / ADVERSARIAL_PLAYBOOK
    if not playbook.is_file():
        return
    pb_text = read_text(playbook)
    pb_info = _section_by_prefix(pb_text, "适用与退出条件")
    if pb_info is None:
        issues.append((
            ADVERSARIAL_PLAYBOOK, 1, "review-scope",
            "缺少「适用与退出条件」节",
        ))
        return
    pb_scope, pb_line = pb_info
    for offset, line in enumerate(pb_scope.splitlines(), 1):
        for task_id, label in REVIEW_NEGATIVES:
            start = line.find(task_id)
            while start >= 0:
                clause = _clause_at(line, start, start + len(task_id))
                if not any(token in clause for token in
                           ("负例", "不进", "不审", "不得", "禁止", "无需")):
                    issues.append((
                        ADVERSARIAL_PLAYBOOK, pb_line + offset, "review-scope",
                        f"负例被列入对抗审查范围：{task_id} {label}",
                    ))
                    break
                start = line.find(task_id, start + 1)


def check_pointers(root: Path, issues: list[tuple[str, int, str, str]]) -> None:
    for rel in TEMPLATE_FILES:
        path = root / rel
        if not path.is_file():
            continue
        text = read_text(path)
        for lineno, line in enumerate(text.splitlines(), 1):
            if is_role(rel):
                if BARE_POINTER_RE.search(line):
                    issues.append(
                        (
                            rel,
                            lineno,
                            "pointer",
                            "bare references path in role template; "
                            "use {{crew_rules}} / {{crew_acceptance}}",
                        )
                    )
            elif rel == AGENTS_TEMPLATE:
                match = AGENTS_ABS_TOKEN_RE.search(line)
                if match:
                    issues.append(
                        (
                            rel,
                            lineno,
                            "pointer",
                            f"absolute skill token {match.group(0)} in AGENTS block; "
                            "use skill-root-relative names",
                        )
                    )
        if rel == AGENTS_TEMPLATE:
            for anchor in SKILL_ROOT_ANCHORS:
                if anchor not in text:
                    issues.append(
                        (
                            rel,
                            1,
                            "pointer",
                            f"missing skill root anchor {anchor}; keep "
                            ".planning/orchestration.json + skillRoot in AGENTS block",
                        )
                    )


def normalize_line(line: str) -> str:
    text = unicodedata.normalize("NFKC", line.strip())
    text = re.sub(r"^(?:[-*+]\s+|\d+[.)]\s+|>\s+)+", "", text)
    return re.sub(r"\s+", " ", text).strip()


def check_duplicates(root: Path, issues: list[tuple[str, int, str, str]]) -> None:
    docs = [rel for rel in (*TEMPLATE_FILES, *EXTRA_DOCS) if (root / rel).is_file()]
    occurrences: dict[str, list[tuple[str, int]]] = {}
    for rel in docs:
        in_code = False
        for lineno, line in enumerate(read_text(root / rel).splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("```") or stripped.startswith("~~~"):
                in_code = not in_code
                continue
            if in_code or not stripped or stripped.startswith("#"):
                continue
            if re.fullmatch(r"\|?[\s:|-]+\|?", stripped):
                continue  # 表格分隔线
            normalized = normalize_line(line)
            if len(normalized) < 30:
                continue
            occurrences.setdefault(normalized, []).append((rel, lineno))
    for locations in occurrences.values():
        files = {rel for rel, _ in locations}
        if len(files) < 2:
            continue
        if all(is_role(rel) for rel in files):
            continue  # 角色文件之间共用同构骨架，不互比
        anchor_rel, anchor_line = locations[-1]
        others = ", ".join(
            f"{rel}:{lineno}" for rel, lineno in locations[:-1][:5]
        )
        issues.append(
            (
                anchor_rel,
                anchor_line,
                "duplicate",
                f"identical line (>=30 chars) also at {others}",
            )
        )


ROLE_DIRS = {
    ".qoder/agents": "qoder",
    ".opencode/agent": "opencode",
    ".claude/agents": "claude",
}


def _body_lines(path: Path) -> list[tuple[int, str]]:
    """角色文件描述符之后的正文行（行号, 归一化文本）；跳过 frontmatter/描述符/标题。"""
    text = read_text(path)
    body = text.split("-->\n", 1)[1] if "-->\n" in text else text
    offset = len(text.split("-->\n", 1)[0].splitlines()) if "-->\n" in text else 0
    out: list[tuple[int, str]] = []
    for lineno, line in enumerate(body.splitlines(), offset + 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("<!--"):
            continue
        normalized = normalize_line(line)
        if len(normalized) >= 30:
            out.append((lineno, normalized))
    return out


def find_project_root(skill_root: Path, explicit: str | None) -> Path | None:
    """项目根：--project > 从 cwd/技能根向上找 .planning + manifest；找不到返回 None。"""
    if explicit:
        candidate = Path(explicit).expanduser().resolve()
        return candidate if (candidate / ".planning").is_dir() else None
    for base in (Path.cwd().resolve(), skill_root.resolve(), *skill_root.resolve().parents):
        if (base / ".planning").is_dir() and (base / "docs/crew/manifest.json").is_file():
            return base
    return None


def check_composed_duplicates(skill_root: Path, project: Path | None,
                              issues: list[tuple[str, int, str, str]]) -> None:
    """组合产物/覆盖层 vs 基类、覆盖层 vs role-ext 的归一化整行重复（S9-A）。

    - 覆盖层正文与对应技能基类同句 → fail（覆盖层不应复述基类）。
    - 覆盖层正文与 role-ext.md 同句 → fail（项目独有内容应只在扩展文件）。
    - 组合产物中同一基类句出现 >1 次 → fail（base + overlay 复述）。
    三栈同构不判（只与基类/扩展文件比，不与其它栈比）。
    """
    if project is None:
        return
    role_ext = project / "docs/crew/project-ext/role-ext.md"
    ext_norm = {normalize_line(line) for line in read_text(role_ext).splitlines()
                if normalize_line(line)} if role_ext.is_file() else set()
    for rel_dir, runtime in ROLE_DIRS.items():
        directory = project / rel_dir
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.md")):
            if path.name.startswith("crew-"):
                continue  # 组合产物单独检查
            role = path.stem
            base = skill_root / "templates/agents" / runtime / f"{role}.md"
            if not base.is_file():
                continue
            base_norm = {normalize_line(line) for line in read_text(base).splitlines()
                         if normalize_line(line)}
            for lineno, normalized in _body_lines(path):
                rel = path.relative_to(project).as_posix()
                if normalized in base_norm:
                    issues.append((rel, lineno, "duplicate",
                                   "覆盖层复述技能基类原句；应只留指针"))
                elif normalized in ext_norm:
                    issues.append((rel, lineno, "duplicate",
                                   "覆盖层复述 role-ext.md；项目独有内容应只写在扩展文件"))
    # 组合产物：同一基类行出现 >1 次（base + overlay 重复）
    composed_globs = (".qoder/agents/crew/*.md", ".opencode/agent/crew-*.md",
                      ".claude/agents/crew-*.md")
    for pattern in composed_globs:
        for path in sorted(project.glob(pattern)):
            rel_path = path.relative_to(project).as_posix()
            runtime = ("qoder" if rel_path.startswith(".qoder/")
                       else "opencode" if rel_path.startswith(".opencode/")
                       else "claude")
            role = path.stem.removeprefix("crew-") if path.stem.startswith("crew-") else path.stem
            base = skill_root / "templates/agents" / runtime / f"{role}.md"
            if not base.is_file():
                continue
            base_norm = {normalize_line(line) for line in read_text(base).splitlines()
                         if normalize_line(line)}
            body = path.read_text(encoding="utf-8").split("-->\n", 1)[-1]
            counts: dict[str, int] = {}
            for line in body.splitlines():
                normalized = normalize_line(line)
                if len(normalized) >= 30 and normalized in base_norm:
                    counts[normalized] = counts.get(normalized, 0) + 1
            duplicates = [line for line, count in counts.items() if count > 1]
            if duplicates:
                issues.append((
                    path.relative_to(project).as_posix(), 1, "duplicate",
                    f"组合产物重复基类原句 {len(duplicates)} 句（base+overlay）："
                    f"{duplicates[0][:60]}…"))


def skill_version(root: Path) -> str:
    path = root / "SKILL.md"
    if not path.is_file():
        raise Failure(f"missing {path}")
    lines = read_text(path).splitlines()
    if not lines or lines[0].strip() != "---":
        raise Failure("SKILL.md missing frontmatter")
    for line in lines[1:]:
        if line.strip() == "---":
            break
        match = re.match(r"version:\s*([^\s#]+)", line)
        if match:
            return match.group(1)
    raise Failure("SKILL.md frontmatter missing version")


PURITY_DIRS = ("templates", "references", "scripts")
PURITY_SKIP = {"__pycache__", "tests"}
PURITY_SUFFIXES = {".md", ".py", ".sh", ".json", ".txt"}
_HOME_SEGMENTS = ("home", "Users", "root")
ABS_HOME_RE = re.compile(
    r"(?<![\w.-])/(?:" + "|".join(_HOME_SEGMENTS) + r")/[A-Za-z0-9._-]+"
)
ABS_DRIVE_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/][^\s\"'`)]*")
DENYLIST_NAME = "purity.denylist"


def purity_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for name in PURITY_DIRS:
        base = root / name
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or path.suffix not in PURITY_SUFFIXES:
                continue
            parts = path.relative_to(root).parts
            if any(part in PURITY_SKIP for part in parts):
                continue
            files.append(path)
    return files


def load_denylist(root: Path) -> list[str]:
    path = root / DENYLIST_NAME
    if not path.is_file():
        return []
    terms: list[str] = []
    for line in read_text(path).splitlines():
        term = line.strip()
        if term and not term.startswith("#"):
            terms.append(term)
    return terms


def check_purity(root: Path) -> list[tuple[str, int, str, str]]:
    issues: list[tuple[str, int, str, str]] = []
    terms = [(term, term.casefold()) for term in load_denylist(root)]
    for path in purity_files(root):
        rel = rel_posix(path, root)
        for lineno, line in enumerate(read_text(path).splitlines(), 1):
            if ABS_HOME_RE.search(line) or ABS_DRIVE_RE.search(line):
                issues.append((rel, lineno, "purity", "absolute path in skill asset"))
            for term, folded in terms:
                if folded in line.casefold():
                    issues.append(
                        (rel, lineno, "purity", f"forbidden term {term!r} (denylist)")
                    )
    return issues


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
