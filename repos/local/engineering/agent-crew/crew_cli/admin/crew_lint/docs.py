"""crew-lint 文档类检查（admin.crew_lint.docs，T273 P2 迁入）。"""

from __future__ import annotations

import ast
import re
import unicodedata
from pathlib import Path

from .core import (
    A_BOLD_RE,
    A_HEADING_RE,
    ACCEPTANCE_FILE,
    AGENTS_ABS_TOKEN_RE,
    AGENTS_TEMPLATE,
    BARE_POINTER_RE,
    BOLD_ID_RE,
    CREW_MSG_FILE,
    DANGLING_SCAN_DIRS,
    DEF_HEADING_RE,
    EXTRA_DOCS,
    INDEX_DOC_RE,
    PLANNED_DOCS,
    PLANNED_IDS,
    PRIORITY_IGNORES,
    RANGE_RE,
    RECEIPT_EXTRA_FIELDS,
    RECEIPTS_FILE,
    REDLINES_FILE,
    RULES_FILE,
    SINGLE_RE,
    SKILL_ROOT_ANCHORS,
    TABLE_ROW_RE,
    TEMPLATE_FILES,
    VR_BOLD_RE,
    VR_HEADING_RE,
    Failure,
    expand_range,
    is_role,
    read_text,
    rel_posix,
)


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


def check_rule_refs(  # noqa: C901, PLR0913, PLR0912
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


def parse_index(root: Path) -> tuple[dict[str, str], list[tuple[str, str]], list[str]]:  # noqa: C901, PLR0912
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


def check_rule_id_unique(root: Path,  # noqa: C901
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
    # P2 迁移后 RECEIPT_FIELDS 真源在 crew_cli.receipts.msg.common；旧布局回落脚本。
    candidates = [root / "crew_cli/receipts/msg/common.py", root / CREW_MSG_FILE]
    path = next((cand for cand in candidates if cand.is_file()), candidates[-1])
    if not path.is_file():
        raise Failure(f"missing {candidates[0]} / {candidates[-1]}")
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
    raise Failure(f"{path.relative_to(root)} 缺少 RECEIPT_FIELDS")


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


def check_pointers(root: Path, issues: list[tuple[str, int, str, str]]) -> None:  # noqa: C901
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
                            ".crew/orchestration.json + skillRoot in AGENTS block",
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


def check_composed_duplicates(skill_root: Path, project: Path | None,  # noqa: C901, PLR0912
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


LEGACY_PROJECT_ROLE_PATTERNS = (
    ".qoder/agents/crew/*.md",
    ".qoder/agents/*.md",
    ".qoder/agents/custom/*.md",
    ".opencode/agent/crew-*.md",
    ".opencode/agent/*.md",
    ".claude/agents/crew-*.md",
    ".claude/agents/*.md",
)


def check_project_layout(skill_root: Path, project: Path | None,  # noqa: C901, PLR0912
                         issues: list[tuple[str, int, str, str]]) -> None:
    """T249：项目布局门禁——旧 runtime 角色文件/旧配置/旧 .git/crew/忽略规则。"""
    if project is None:
        return
    legacy_roles: list[str] = []
    for pattern in LEGACY_PROJECT_ROLE_PATTERNS:
        for path in project.glob(pattern):
            if path.is_file():
                legacy_roles.append(path.relative_to(project).as_posix())
    if legacy_roles:
        issues.append((
            ".crew/agents", 1, "legacy-layout",
            f"旧 runtime 角色文件残留 {len(legacy_roles)} 个（如 {legacy_roles[0]}）；"
            "迁移：python3 scripts/init.py --yes",
        ))
    if (project / ".planning/orchestration.json").is_file():
        issues.append((
            ".planning/orchestration.json", 1, "legacy-layout",
            "配置仍在旧路径；迁移到 .crew/orchestration.json（python3 scripts/init.py --yes）",
        ))
    if not (project / ".crew/orchestration.json").is_file() and (project / ".planning").is_dir():
        issues.append((
            ".crew/orchestration.json", 1, "legacy-layout",
            "缺少新布局配置 .crew/orchestration.json；先运行 python3 scripts/init.py --yes",
        ))
    if (project / ".git/crew").exists():
        issues.append((
            ".git/crew", 1, "legacy-layout",
            "旧运行状态目录残留；迁移到 .crew/runtime（python3 scripts/upgrade.py --apply --confirm）",  # noqa: E501
        ))
    ignore = project / ".gitignore"
    if (project / ".crew").is_dir() and ignore.is_file():
        text = ignore.read_text(encoding="utf-8")
        if ".crew/runtime/" not in text.splitlines():
            issues.append((
                ".gitignore", 1, "legacy-layout",
                "缺少运行时忽略规则 .crew/runtime/（只追踪配置/角色源）",
            ))
    role_dir = project / ".crew/agents"
    if role_dir.is_dir():
        pattern = re.compile(
            r"(?:\b(?:Read|Edit|grep|sed|cat|head|tail)\b[^\n`]{0,60}progress\.md)")
        for path in sorted(role_dir.glob("*.md")):
            rel = path.relative_to(project).as_posix()
            for lineno, line in enumerate(read_text(path).splitlines(), 1):
                if "禁止" in line:
                    continue
                if pattern.search(line):
                    issues.append((
                        rel, lineno, "progress-guard",
                        "角色文件不得教直接读写 progress.md；改走 crew-ops.py progress tail/append",
                    ))
