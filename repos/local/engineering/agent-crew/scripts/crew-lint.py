#!/usr/bin/env python3
"""技能资产静态校验：行数预算 / 悬空编号 / 三栈角色一致 / 指针写法 / 跨文档重复句 / 纯净度。

检查项：
  1. budget    行数预算：
               templates/AGENTS-编排节.md ≤150；qoder/opencode helm/firstmate ≤80；
               qoder/opencode worker（builder/planner/reviewer/runner/scout）≤50；
               工单模板 ≤15。
  2. rule-ref  references/ 与 templates/ 下出现的规则编号（D/R/W/WT/O/F/P/G/S/X、
               A1–A5、VR1–VR6）必须在对应正文（crew-rules / crew-acceptance /
               verification-redlines）中有定义；区间（如 D2–D6、A1–A5、VR1–VR6）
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
    ("templates/_templates/ticket.md", 15),
)
TEMPLATE_FILES = tuple(rel for rel, _ in BUDGETS)
EXTRA_DOCS = ("references/crew-rules.md", "references/crew-acceptance.md",
              "references/verification-redlines.md", "SKILL.md")
RULES_FILE = "references/crew-rules.md"
ACCEPTANCE_FILE = "references/crew-acceptance.md"
REDLINES_FILE = "references/verification-redlines.md"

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
    rules: set[str],
    acceptance: set[str],
    redlines: set[str],
    issues: list[tuple[str, int, str, str]],
) -> None:
    """references/ 与 templates/ 内引用的编号必须在对应规则正文中有定义；聚合输出。"""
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
                if ident not in pool:
                    dangling.append(f"{rel}:{lineno} {ident} not defined in {source}")
    if dangling:
        shown = "；".join(dangling[:5])
        more = f"；另 {len(dangling) - 5} 处" if len(dangling) > 5 else ""
        issues.append((
            "references/templates", 1, "rule-ref",
            f"{len(dangling)} 处悬空编号：{shown}{more}",
        ))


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
    except Failure as exc:
        print(f"crew-lint: {exc}", file=sys.stderr)
        return 3

    issues: list[tuple[str, int, str, str]] = []
    check_budget(root, issues)
    check_rule_refs(root, rules, acceptance, redlines, issues)
    check_role_parity(root, issues)
    check_shared_runtime_words(root, issues)
    check_pointers(root, issues)
    check_duplicates(root, issues)
    project_root = find_project_root(root, args.project)
    check_composed_duplicates(root, project_root, issues)

    if issues:
        for rel, lineno, rule, message in sorted(issues):
            print(f"{rel}:{lineno}: {rule}: {message}")
        print(f"crew-lint: {len(issues)} issue(s)")
        return 1

    checked = {
        rel for rel in (*TEMPLATE_FILES, *EXTRA_DOCS) if (root / rel).is_file()
    }
    print(f"crew-lint: ok ({len(checked)} files)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
