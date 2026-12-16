"""crew-lint 共用常量与基础读取（admin.crew_lint.core，T273 P2 迁入）。"""

from __future__ import annotations

import os
import re
from pathlib import Path


def _origin_skill_dir() -> Path:
    raw = os.environ.get("CREW_LEGACY_SKILL_DIR")
    if raw:
        return Path(raw).resolve()
    return Path(__file__).resolve().parents[3]


SCRIPT_ROOT = _origin_skill_dir()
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
    {f"D{i}" for i in range(1, 11)}
    | {f"R{i}" for i in range(1, 7)}
    | {f"W{i}" for i in range(1, 6)}
    | {f"WT{i}" for i in range(1, 6)}
    | {f"O{i}" for i in range(1, 4)}
    | {f"F{i}" for i in range(1, 18)}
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
             "crew-rules.md", "role-details.md", "role-extension.md"},
    "firstmate": {"orchestration-core.md", "dispatch.md", "parallel-worktree.md",
                  "review.md", "plan-discipline.md", "herdr-cheatsheet.md",
                  "crew-acceptance.md", "receipts.md", "reporting.md",
                  "crew-rules.md", "role-details.md", "role-extension.md"},
    "planner": {"receipts.md", "crew-acceptance.md", "crew-rules.md",
                "orchestration-core.md", "role-details.md", "role-extension.md"},
    "builder": {"receipts.md", "verification-redlines.md",
                "crew-acceptance.md", "crew-rules.md",
                "orchestration-core.md", "plan-discipline.md", "role-details.md", "role-extension.md"},  # noqa: E501
    "reviewer": {"receipts.md", "review.md", "verification-redlines.md",
                 "crew-acceptance.md", "crew-rules.md", "orchestration-core.md", "role-details.md", "role-extension.md"},  # noqa: E501
    "runner": {"receipts.md", "verification-redlines.md",
               "crew-acceptance.md", "herdr-cheatsheet.md", "crew-rules.md",
               "orchestration-core.md", "role-details.md", "role-extension.md"},
    "scout": {"receipts.md", "crew-acceptance.md", "crew-rules.md",
              "orchestration-core.md", "role-details.md", "role-extension.md"},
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
SKILL_ROOT_ANCHORS = (".crew/orchestration.json", "skillRoot")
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
    "templates/agents/_shared/builder.body.md": (
        "crew-claude.py",),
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
    ("问是否完成", "完成询问边界"),
    ("`date`", "时间取 date 口径"),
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
