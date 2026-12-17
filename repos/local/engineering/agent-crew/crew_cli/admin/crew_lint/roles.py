"""crew-lint 角色/模板类检查（admin.crew_lint.roles，T273 P2 迁入）。"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from ...core.template_include import expand_includes  # include 唯一实现（R4）
from .core import (
    ADVERSARIAL_PLAYBOOK,
    BUDGETS,
    LANDING_PATTERNS,
    LINK_RE,
    PHASE_FOCUS_CLAUSE_RE,
    PHASE_FOCUS_EXCEPTIONS,
    PHASE_FOCUS_FILES,
    PHASE_FOCUS_FORBIDDEN_RE,
    PHASE_FOCUS_TOKENS,
    REPORTING_SPLIT_FILES,
    REPORTING_SPLIT_REQUIRED,
    REVIEW_FILE,
    REVIEW_NEGATIVE_EXEMPT,
    REVIEW_NEGATIVES,
    REVIEW_SELF_CHECK,
    ROLE_DOC_ALLOWED,
    ROLE_REF_RE,
    ROLE_TOKEN_DOCS,
    RUNTIME_MARKER_RE,
    RUNTIME_SECTION_RE,
    SHARED_DIR,
    SHARED_RUNTIME_EXCEPTIONS,
    SHARED_RUNTIME_WORDS,
    TICKET_FILE,
    TICKET_FORBIDDEN,
    read_text,
    rel_posix,
)


def check_budget(root: Path, issues: list[tuple[str, int, str, str]]) -> None:
    for rel, limit in BUDGETS:
        path = root / rel
        if not path.is_file():
            issues.append((rel, 1, "budget", f"missing required file (limit {limit})"))
            continue
        count = len(read_text(path).splitlines())
        if count > limit:
            issues.append((rel, limit + 1, "budget", f"{count} lines > {limit}"))


ROLE_POINTER_STRICT = {"planner", "builder", "runner", "scout", "reviewer"}


SCRIPT_REF_RE = re.compile(r"scripts/([A-Za-z0-9_.-]+\.py)")
# 明确不随项目安装、仅供技能源自检的脚本（模板可引用）。
UNMANAGED_SCRIPTS = frozenset({"crew-lint.py"})


_MANIFEST_SOURCES = (
    "scripts/init.py",
    "crew_cli/admin/init/common.py",
)


def _init_script_manifest(root: Path) -> set[str] | None:  # noqa: C901
    for rel in _MANIFEST_SOURCES:
        path = root / rel
        if not path.is_file():
            continue
        try:
            tree = ast.parse(read_text(path))
        except SyntaxError:
            continue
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


def check_role_pointers(root: Path,  # noqa: C901, PLR0912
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


def check_role_parity(root: Path,  # noqa: C901, PLR0912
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
            for lineno, (one, other) in enumerate(zip(left, right, strict=False), 1):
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


def check_worker_status_weave(root: Path,  # noqa: C901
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
    manifest_sources = [root / rel for rel in _MANIFEST_SOURCES
                        if (root / rel).is_file()]
    if manifest_sources:
        init_text = "\n".join(read_text(path) for path in manifest_sources)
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


def check_triage_rule_weave(root: Path,  # noqa: C901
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


def check_review_scope(root: Path,  # noqa: C901, PLR0912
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
        for label in REVIEW_NEGATIVES:
            start = scope.find(label)
            while start >= 0:
                clause = _clause_at(scope, start, start + len(label))
                if not any(token in clause for token in REVIEW_NEGATIVE_EXEMPT):
                    issues.append((
                        REVIEW_FILE, scope_line,
                        "review-scope",
                        f"负例被列入对抗审查范围：{label}",
                    ))
                    break
                start = scope.find(label, start + 1)
    if excluded_info is None:
        issues.append((REVIEW_FILE, 1, "review-scope", "缺少「不进审查」节"))
    else:
        excluded, excluded_line = excluded_info
        for label in REVIEW_NEGATIVES:
            if label not in excluded:
                issues.append((
                    REVIEW_FILE, excluded_line, "review-scope",
                    f"负例未登记不进审查：{label}",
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
        for label in REVIEW_NEGATIVES:
            start = line.find(label)
            while start >= 0:
                clause = _clause_at(line, start, start + len(label))
                if not any(token in clause for token in REVIEW_NEGATIVE_EXEMPT):
                    issues.append((
                        ADVERSARIAL_PLAYBOOK, pb_line + offset, "review-scope",
                        f"负例被列入对抗审查范围：{label}",
                    ))
                    break
                start = line.find(label, start + 1)
