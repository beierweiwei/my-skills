"""plan 结构 lint 与内容卫生检查唯一实现（供 crew plan status --lint/--playbooks 调用）。

只依赖 stdlib 与 plan_doc（Phase/Status 解析、共享正则、todo/clip 原语）。
口径与拆分前逐字一致：输出 `rel:line: [rule] message`，问题顺序即扫描顺序。

结构 lint（--lint）：### Phase N: 标题格式 / 每 Phase 恰一行 **Status:** /
Next Step ≤10 条 / Phase 项格式 / 禁止裸编号；HTML 注释整段跳过。

内容卫生（默认只提醒，--strict 才阻断）：
  ① NextStep 超长：Next Step 单行 > HYGIENE_NEXT_STEP_MAX 字符。
  ② NextStep 完成标记：Next Step 行含 ✅ / [x] / [X]。
  ③ 🟡 无 owner：未完成 Phase（pending/in_progress）含 `- [ ]` 项且整段无 `- owner:`。
  ④ 样板残留：Phase 标题 / Phase 项 / Next Step 以「示例|样例|占位|待填|TODO|TBD」
    开头或整体为 `<...>` 占位（≤40 字符），且未标 ⏸。
  ⑤ 在途预计结束格式：`- 在途:` 行含「预计结束」但不是 `MM-DD`（容忍 `MM-DD HH:MM`）。
完成流（有 Phase 且全部 complete）整体豁免由 plan-status.hygiene_issues 负责。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from ..docmodel.plan_doc import (
    ETA_FIELD_RE,
    PHASE_RE,
    STATUS_MARK_RE,
    STATUS_RE,
    STRUCT_ONGOING_RE,
    clip,
    todo_body,
)

CHECKBOX_RE = re.compile(r"^-\s*\[( |x|X|⏸)\]\s*(.*)$")
BARE_ID_RE = re.compile(r"^(?:[A-Za-z]{1,3}\d+|\d+(?:[.\-]\d+)*)[：:。，,.]?$")
HYGIENE_NEXT_STEP_MAX = 200
PLACEHOLDER_RE = re.compile(
    r"^(?:示例|样例|占位|待填|TODO(?:\s|[:：]|$)|TBD(?:\s|[:：]|$)|<[^>]{1,40}>$)")
PHASE_ANY_RE = re.compile(r"^###\s+[Pp]hase")
OWNER_LINE_RE = re.compile(r"^-\s*owner:\s*\S")


@dataclass
class LintIssue:
    rel: str
    line: int
    rule: str
    message: str

    def format(self) -> str:
        return f"{self.rel}:{self.line}: [{self.rule}] {self.message}"


@dataclass
class _LintState:
    section: str | None = None
    section_line: int = 0
    phase: tuple[str, int] | None = None
    phase_status: list[int] = field(default_factory=list)
    phase_count: int = 0
    phases_section_line: int = 0
    phases_in_section: int = 0
    next_step: list[int] = field(default_factory=list)
    in_comment: bool = False


@dataclass
class _HygieneState:
    section: str | None = None
    phase: dict | None = None
    in_comment: bool = False
    in_fence: bool = False


def lint_file(path: Path, root: Path, playbook: bool = False) -> list[LintIssue]:
    rel = path.relative_to(root).as_posix()
    lines = path.read_text(encoding="utf-8").splitlines()
    return _lint_scan(lines, rel, playbook)


def hygiene_file(path: Path, root: Path) -> list[LintIssue]:
    rel = path.relative_to(root).as_posix()
    lines = path.read_text(encoding="utf-8").splitlines()
    return _hygiene_scan(lines, rel)


def _lint_scan(lines: list[str], rel: str, playbook: bool) -> list[LintIssue]:
    issues: list[LintIssue] = []

    def add(line_no: int, rule: str, message: str) -> None:
        issues.append(LintIssue(rel, line_no, rule, message))

    state = _LintState()

    def close_phase() -> None:
        _lint_close_phase(state, add)

    def close_next_step() -> None:
        _lint_close_next_step(state, add)

    for line_no, raw in enumerate(lines, 1):
        _lint_line(line_no, raw, state, add, close_phase, close_next_step, playbook)
    close_phase()
    _lint_finish(state, add, playbook)
    return issues


def _lint_line(line_no: int, raw: str, st: _LintState, add, close_phase,  # noqa: C901, PLR0912, PLR0913
               close_next_step, playbook: bool) -> None:
    stripped = raw.strip()
    if st.in_comment:
        if "-->" in stripped:
            st.in_comment = False
        return
    if stripped.startswith("<!--"):
        if "-->" not in stripped:
            st.in_comment = True
        return
    if stripped.startswith("## "):
        close_phase()
        if st.section == "Next Step":
            close_next_step()
        st.section, st.section_line = stripped[3:].strip(), line_no
        if playbook and st.section == "Phases" and not st.phases_section_line:
            st.phases_section_line = line_no
        return
    if re.match(r"^###\s+[Pp]hase", stripped):
        close_phase()
        m = PHASE_RE.match(stripped)
        if not m:
            add(line_no, "Phase 标题",
                f"Phase 标题格式应为「### Phase N: 名称」，实际：{stripped}")
            return
        st.phase, st.phase_status = (m.group(1), line_no), []
        st.phase_count += 1
        if playbook:
            if st.section == "Phases":
                st.phases_in_section += 1
            else:
                add(line_no, "Phase 位置",
                    f"Phase「{m.group(1)}」必须位于 `## Phases` 节内"
                    f"（当前节：{st.section or '无'}）")
        return
    if not stripped:
        return
    if st.section == "Next Step":
        st.next_step.append(line_no)
        body = todo_body(stripped)
        if BARE_ID_RE.match(body):
            add(line_no, "裸编号", f"编号后必须跟任务描述：{body}")
        return
    if st.phase is None:
        return
    if STATUS_MARK_RE.search(stripped):
        st.phase_status.append(line_no)
        if playbook and not STATUS_RE.search(stripped):
            add(line_no, "Status 行",
                f"Status 值应为 pending|in_progress|complete，实际：{stripped}")
        return
    if stripped.startswith("-"):
        if re.match(r"^-\s*\[(?:x|X| )\]\s*\S", stripped):
            body = todo_body(stripped)
            if BARE_ID_RE.match(body):
                add(line_no, "裸编号", f"编号后必须跟任务描述：{body}")
            return
        if re.match(r"^-\s*(?:plan|owner|依赖|在途):\s*\S", stripped):
            return
        add(line_no, "Phase 项格式",
            f"Phase 项须为「- [ ]」/「- [x]」/「- owner:」/「- plan:」/"
            f"「- 依赖:」/「- 在途:」形式，实际：{stripped}")
    elif playbook:
        add(line_no, "Phase 项格式",
            f"Phase 项须为「- [ ]」/「- [x]」/「- owner:」/「- plan:」/"
            f"「- 依赖:」/「- 在途:」形式，实际：{stripped}")


def _lint_close_phase(st: _LintState, add) -> None:
    if st.phase is None:
        return
    name, head_line = st.phase
    if not st.phase_status:
        add(head_line, "Status 行", f"Phase「{name}」缺少 **Status:** 行（应恰好 1 个）")
    elif len(st.phase_status) > 1:
        for line_no in st.phase_status[1:]:
            add(line_no, "Status 行",
                f"Phase「{name}」出现 {len(st.phase_status)} 个 **Status:** 行（应恰好 1 个）")
    st.phase, st.phase_status = None, []


def _lint_close_next_step(st: _LintState, add) -> None:
    if len(st.next_step) > 10:
        add(st.section_line, "Next Step 条数",
            f"Next Step 共 {len(st.next_step)} 条（上限 10 条），第 11 条在第 {st.next_step[10]} 行")  # noqa: E501
    st.next_step = []


def _lint_finish(st: _LintState, add, playbook: bool) -> None:
    if playbook:
        if st.phases_section_line == 0:
            add(1, "Phases 节", "缺少 `## Phases` 节（### Phase N: 必须位于其下）")
        elif not st.phases_in_section:
            add(st.phases_section_line, "Phases 节", "`## Phases` 节内没有 `### Phase N:` 阶段")
        if st.phase_count == 0:
            add(1, "Phase 缺失", "剧本至少需要 1 个「### Phase N: 名称」阶段")
    if st.section == "Next Step":
        _lint_close_next_step(st, add)


def _hygiene_scan(lines: list[str], rel: str) -> list[LintIssue]:
    issues: list[LintIssue] = []

    def add(line_no: int, rule: str, message: str) -> None:
        issues.append(LintIssue(rel, line_no, rule, message))

    state = _HygieneState()
    for line_no, raw in enumerate(lines, 1):
        _hygiene_line(line_no, raw, state, add)
    _hygiene_close_phase(state, add)
    return issues


def _hygiene_line(line_no: int, raw: str, st: _HygieneState, add) -> None:  # noqa: C901
    stripped = raw.strip()
    if st.in_fence:
        if stripped.startswith("```"):
            st.in_fence = False
        return
    if stripped.startswith("```"):
        st.in_fence = True
        return
    if st.in_comment:
        if "-->" in stripped:
            st.in_comment = False
        return
    if stripped.startswith("<!--"):
        if "-->" not in stripped:
            st.in_comment = True
        return
    if stripped.startswith("## "):
        _hygiene_close_phase(st, add)
        st.section = stripped[3:].strip()
        return
    if PHASE_ANY_RE.match(stripped):
        _hygiene_close_phase(st, add)
        _hygiene_start_phase(line_no, stripped, st, add)
        return
    if not stripped:
        return
    if st.section == "Next Step":
        _hygiene_next_step(line_no, stripped, add)
        return
    if st.phase is None:
        return
    _hygiene_phase_body(line_no, stripped, st, add)


def _hygiene_close_phase(st: _HygieneState, add) -> None:
    phase = st.phase
    if phase is None:
        return
    if (phase["status"] in ("pending", "in_progress")
            and phase["items"] and not phase["owner"]):
        add(phase["line"], "🟡 无 owner",
            f"未完成阶段「{phase['name']}」有未勾选项但缺少 `- owner:` 行；"
            "补 owner 或标 ⏸（待 Captain）")
    st.phase = None


def _hygiene_start_phase(line_no: int, stripped: str, st: _HygieneState, add) -> None:
    head = PHASE_RE.match(stripped)
    if not head:
        return
    st.phase = {"name": head.group(1), "line": line_no, "status": None,
                "owner": False, "items": False}
    if PLACEHOLDER_RE.match(head.group(1)):
        add(line_no, "样板残留",
            f"阶段标题疑似样板占位「{clip(head.group(1), 30)}」；删除或改真实阶段名")


def _hygiene_next_step(line_no: int, stripped: str, add) -> None:
    body = todo_body(stripped)
    if "✅" in stripped or re.search(r"\[[xX]\]", stripped):
        add(line_no, "NextStep 完成标记",
            "Next Step 混入完成标记（✅/[x]）；完成项迁入「最近完成」，"
            "Next Step 只留未做动作")
    if len(body) > HYGIENE_NEXT_STEP_MAX:
        add(line_no, "NextStep 超长",
            f"Next Step 单行 {len(body)} 字符（阈值 {HYGIENE_NEXT_STEP_MAX}）；"
            "压成一行可执行动作")
    if PLACEHOLDER_RE.match(body):
        add(line_no, "样板残留",
            f"Next Step 疑似样板占位「{clip(body, 30)}」；未标 ⏸ 或应替换为真实动作")


def _hygiene_phase_body(line_no: int, stripped: str, st: _HygieneState, add) -> None:
    status = STATUS_RE.search(stripped)
    if status:
        st.phase["status"] = status.group(1)
        return
    if OWNER_LINE_RE.match(stripped):
        st.phase["owner"] = True
        return
    if STRUCT_ONGOING_RE.match(stripped):
        # 2.2.31 board-align 规则⑤：`- 在途:` 行带「预计结束」但不是
        # MM-DD（容忍 MM-DD HH:MM）→ 卫生提醒（默认不阻断，--strict 才 rc=1）。
        body = STRUCT_ONGOING_RE.match(stripped).group(1)
        if "预计结束" in body and not ETA_FIELD_RE.search(body):
            add(line_no, "在途预计结束格式",
                "「- 在途:」行的预计结束应为 `预计结束 MM-DD`"
                "（容忍 `MM-DD HH:MM`）；异常时看板列显示「—」")
        return
    box = CHECKBOX_RE.match(stripped)
    if box:
        if box.group(1) == " ":
            st.phase["items"] = True
        body = box.group(2).strip()
        if PLACEHOLDER_RE.match(body):
            add(line_no, "样板残留",
                f"Phase 项疑似样板占位「{clip(body, 30)}」；删除或改 "
                "`- [ ] ⏸ …（待 Captain）`")


# --- T201：plan 写入边界扫描（规则正文不写进 plan） ---
DEFAULT_PLAN_RULE_KEYWORDS = ("规则", "规范", "SOP", "流程模板")
# T203：阶段标题（`### Phase 8: 规则补强`）是结构行，不按规则正文告警。
PHASE_HEADING_RE = re.compile(r"^###\s*Phase\s+\d+\b", re.IGNORECASE)


def rule_sections(root: Path, keywords=None) -> list[str]:
    """扫描活跃 plan 中「规则/规范/SOP/流程模板」类标题，返回 `rel:line: 标题`。

    plan 只写状态/决策/待办/证据指针；规则正文落技能源 references/templates
    或项目 AGENTS.md（T201）。空列表＝无命中。
    """
    words = tuple(keywords or DEFAULT_PLAN_RULE_KEYWORDS)
    if not words:
        return []
    # 只认标题开头附近的规则词（如「## 规则」「## 派单规则」），避免把
    # 「### Phase 8: …规则补强」这类阶段标题误报。
    pattern = re.compile(
        r"^#{2,6}\s*[^#\n]{0,12}(?:"
        + "|".join(re.escape(word) for word in words) + ")")
    root = Path(root)
    planning = root / ".planning"
    if not planning.is_dir():
        return []
    issues: list[str] = []
    for path in sorted(planning.glob("*/task_plan.md")):
        if "_archive" in path.parts:
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        rel = path.relative_to(root).as_posix()
        for number, line in enumerate(lines, 1):
            heading = line.strip()
            if PHASE_HEADING_RE.match(heading):
                continue
            if pattern.match(heading):
                issues.append(f"{rel}:{number}: {heading}")
    return issues
