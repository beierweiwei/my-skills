
import re
from pathlib import Path

from ...core import config as crew_config
from ...plan import checks as plan_checks
from ...receipts import gate as receipt_gate
from .common import (
    ACCEPTANCE_HEADING_RE,
    CHANGE_EMPTY_VALUES,
    CHANGE_FIELD,
    COMMIT_REF_RE,
    COST_FIELD_ALIASES,
    DETAIL_ITEMS_MAX,
    FEATURE_HINT_RE,
    GOAL_HEADING_RE,
    PARALLEL_FIELDS,
    PARALLEL_HEADING_RE,
    PARALLEL_HINT_RE,
    PARALLEL_VERDICTS,
    PLACEHOLDER_RE,
    READ_BUDGET_CMD_RE,
    READ_BUDGET_CTX_RE,
    READ_BUDGET_FILE_RE,
    READ_BUDGET_LINE_RE,
    READ_BUDGET_RANGE_RE,
    SLICE_HEADING_RE,
    STOP_FIELD_ALIASES,
    TASK_KIND_RE,
    TASK_KINDS,
    TASK_SCOPE_HEADING_RE,
    TASK_SCOPE_MODES,
    TASK_TYPES,
    TICKET_WORDING_DEFAULT_KEYWORDS,
    TICKET_WORDING_EXEMPT_RE,
    TICKET_WORDING_MODES,
    _check,
    _unavailable,
)


def _md_section(text: str, heading_re: re.Pattern) -> str | None:
    """按二级标题正则取节正文（至下一个 `## `）；缺失返回 None。"""
    heading = heading_re.search(text)
    if heading is None:
        return None
    start = heading.end()
    following = re.search(r"^##\s", text[start:], re.MULTILINE)
    end = start + following.start() if following else len(text)
    return text[start:end]


def _parallel_section(text: str) -> str | None:
    """取 `## 并行依赖分析` 节正文；缺失返回 None。"""
    return _md_section(text, PARALLEL_HEADING_RE)


def _field_value(section: str, field: str) -> str:
    # `[ \t]*` 而非 `\s*`：空值不得跨行吃掉下一条 bullet（P1-1）。
    match = re.search(rf"{re.escape(field)}[ \t]*[:：][ \t]*([^\n；;]*)", section)
    return match.group(1).strip() if match else ""


def _slice_section(text: str) -> str | None:
    return _md_section(text, SLICE_HEADING_RE)


def ticket_needs_parallel_analysis(text: str) -> bool:
    """结构/开关判定：有固定节、声明并行、或切片条目 ≥2 即需要依赖分析。"""
    if _parallel_section(text) is not None:
        return True
    if PARALLEL_HINT_RE.search(text):
        return True
    section = _slice_section(text)
    if section is not None and len(
            re.findall(r"^[ \t]*(?:[-*+]|\d+[.)])\s+", section, re.MULTILINE)) >= 2:
        return True
    # T106：按结构计数切片条目；单条目不触发。切片值只按分号拆列表
    # （`切片：A；B`），不按 `/` 拆——路径 `scripts/a.py` 不是两个切片。
    if len(re.findall(
            r"^[ \t]*(?:[-*+]|\d+[.)])\s+切片[^:：\n]*[:：]",
            text, re.MULTILINE)) >= 2:
        return True
    for match in re.finditer(
            r"^[ \t]*(?:[-*+]\s*)?切片[^:：\n]*[:：][ \t]*(.+)$",
            text, re.MULTILINE):
        parts = [part for part in re.split(r"[；;]", match.group(1))
                 if part.strip()]
        if len(parts) >= 2:
            return True
    return False


def _clean_verdict(value: str) -> str:
    return value.strip().strip("`*<>[]｜| ").strip()


def _collect_parallel_fields(section: str, errors: list[str]) -> dict[str, str]:
    values: dict[str, str] = {}
    for field in PARALLEL_FIELDS:
        raw = _field_value(section, field)
        values[field] = raw
        if not raw:
            errors.append(f"字段「{field}」缺失或为空")
    return values


def _check_parallel_verdict(values: dict[str, str], errors: list[str],
                            parallel_enabled: bool) -> None:
    verdict = _clean_verdict(values.get("判定", ""))
    values["判定"] = verdict
    if verdict and verdict not in PARALLEL_VERDICTS:
        errors.append(
            "判定须为 parallel/serial/interface-first，实际 "
            f"「{values.get('判定') or '空'}」")
    if not parallel_enabled and verdict == "parallel":
        errors.append("项目配置 parallel.enabled=false，判定不得为 parallel（改 serial）")


def _check_parallel_cap(values: dict[str, str], errors: list[str],
                        parallel_max: int) -> None:
    cap_raw = values.get("并行上限", "")
    cap_match = (
        re.fullmatch(rf"(\d+)\s*/\s*{parallel_max}", cap_raw.strip())
        if cap_raw else None)
    if cap_raw and not cap_match:
        errors.append(f"并行上限须写成 `N/{parallel_max}`，实际「{cap_raw}」")
    elif cap_match:
        value = int(cap_match.group(1))
        values["并行上限"] = f"{value}/{parallel_max}"
        if not 1 <= value <= parallel_max:
            errors.append(
                f"并行上限 {value}/{parallel_max} 超过配置上限 {parallel_max}")


def _check_parallel_conflict(values: dict[str, str], errors: list[str]) -> None:
    conflict_raw = values.get("冲突点", "")
    conflict = _clean_verdict(conflict_raw)
    values["冲突点"] = conflict
    # parallel 且无共享文件时写「无」合法；T103：TBD/TODO/待填/xxx 仍是未填占位符。
    if conflict_raw and (conflict in ("具体文件/安装根",)
                         or PLACEHOLDER_RE.fullmatch(conflict)
                         or any(ch in conflict_raw for ch in "<>｜|")):
        errors.append(f"冲突点格式非法（未填写完整）：{conflict_raw}")


def validate_parallel_section(text: str, *, parallel_enabled: bool = True,
                             parallel_max: int = 4) -> tuple[list[str], dict]:
    """校验工单并行依赖分析；返回 (错误清单, 解析结果)。

    单切片工单可省略该节（不适用，检查跳过）；多切片/含「并行」的工单缺失即拒绝。
    """
    section = _parallel_section(text)
    if section is None:
        if ticket_needs_parallel_analysis(text):
            return ["多切片/并行工单缺少固定节 `## 并行依赖分析`"], {}
        return [], {"applicable": False}
    errors: list[str] = []
    values = _collect_parallel_fields(section, errors)
    _check_parallel_verdict(values, errors, parallel_enabled)
    _check_parallel_cap(values, errors, parallel_max)
    _check_parallel_conflict(values, errors)
    return errors, values


def check_parallel_analysis(ticket: Path, root: Path | None = None) -> dict:
    """⑪ 工单并行依赖分析固定节校验（派单前置检查；仅 --ticket）。"""
    source = str(ticket)
    try:
        text = ticket.read_text(encoding="utf-8")
    except OSError as exc:
        return _unavailable("parallel", f"工单不可读：{exc}", source)
    enabled, max_parallel = crew_config.parallel_settings(
        crew_config.load_config(root) if root is not None else {})
    errors, values = validate_parallel_section(
        text, parallel_enabled=enabled, parallel_max=max_parallel)
    if values.get("applicable") is False:
        return _check("parallel", available=True, ok=True,
                      value="不适用（单切片工单未带并行依赖分析，检查跳过）",
                      source=source)
    if errors:
        return _check("parallel", available=True, ok=False,
                      value=f"不合法（{len(errors)} 项）：" + "；".join(errors),
                      source=source, detail="\n".join(errors))
    return _check(
        "parallel", available=True, ok=True,
        value=(f"通过（判定={values.get('判定')}；"
               f"并行上限={values.get('并行上限')}；"
               f"冲突点={values.get('冲突点')}）"),
        source=source)


# --- T170 B1：任务类型与固定输入（--ticket 第 12 项） ---


def _task_scope_section(text: str) -> str:
    """优先取 `## 边界` 节；无该节时退化为全文（兼容旧/自由格式工单）。"""
    return _md_section(text, TASK_SCOPE_HEADING_RE) or text


def _stop_value(section: str) -> str:
    for field in STOP_FIELD_ALIASES:
        value = _field_value(section, field)
        if value:
            return value
    return ""


def _cost_value(section: str) -> str:
    for field in COST_FIELD_ALIASES:
        value = _field_value(section, field)
        if value:
            return value
    return ""


def _execution_scope_issues(fixed: str, stop: str,
                            cost: str) -> tuple[list[str], list[str], bool]:
    """执行类固定输入/停手/成本上限；返回 (errors, hints, enforce_block)。"""
    errors: list[str] = []
    hints: list[str] = []
    block = False
    if _is_placeholder(fixed):
        errors.append(
            "执行类缺固定输入（名单/ID/路径/字段/命令/期望值）或仍是未填占位符")
        hints.append(
            "先列全外部事实；列不全则改标分析类并路由 Scout/调查或 "
            "helm/planner，不得硬标执行")
        block = True
    if _is_placeholder(stop):
        errors.append(
            "执行类缺停手条件（时间上限；ctx 引用 "
            "helm.ctxWarn/helm.ctxHandoff）")
        hints.append("补时间上限与 ctx 引用，超限按 blocked 回执，不硬跑")
        block = True
    if _is_placeholder(cost):
        errors.append(
            "执行类缺成本上限（轮次 ≤3/时长/工位数/token 可观测时）")
        hints.append("补成本上限；到限即停并回执，禁止无上限投入（T181）")
        block = True
    elif not any(key in cost.lower() for key in ("轮次", "时长", "工位", "token")):
        errors.append("成本上限需含轮次/时长/工位数/token 至少一项（轮次 ≤3）")
        block = True
    return errors, hints, block


def _clean_task_type(raw: str) -> str:
    value = _clean_verdict(raw)
    if value.endswith("类"):
        value = value[:-1]
    return value if value in TASK_TYPES else ""


def _change_type_value(text: str) -> str:
    """读取改动类型：验收断言优先、边界次之；空值不遮蔽（T179/P2-1）。"""
    for pattern in (ACCEPTANCE_HEADING_RE, TASK_SCOPE_HEADING_RE):
        section = _md_section(text, pattern) or ""
        value = _clean_verdict(_field_value(section, CHANGE_FIELD)).rstrip("。.")
        if (value and not _is_placeholder(value)
                and value not in CHANGE_EMPTY_VALUES and not value.startswith("不适用")):
            return value
    return ""


def _is_placeholder(value: str) -> bool:
    """空值、尖括号占位、TBD/TODO/待填/x 一律视为未填。"""
    raw = (value or "").strip()
    if not raw:
        return True
    if "<" in raw or ">" in raw:
        return True
    return bool(PLACEHOLDER_RE.fullmatch(raw.strip("`*[]｜| ")))


def _has_commit_ref(value: str) -> bool:
    """复核类固定输入须为评审对象 commit：含 commit 字样或 7-40 位 sha。"""
    raw = (value or "").strip()
    if not raw or _is_placeholder(raw):
        return False
    if "commit" in raw.lower():
        return True
    return bool(COMMIT_REF_RE.search(raw))


def _read_budget_is_placeholder(value: str) -> bool:
    """读取预算占位：空、TBD/TODO/待填/x、或整值被单个 `<...>` 模板包裹。

    与 `_is_placeholder` 的区别：预算值天然含 `>`/`<`（「禁整读>20KB」
    「ctx<=40%」），不能见尖括号即判占位（T192 返工 P1-1）。只有整值恰好
    为单个尖括号模板（内部不再含尖括号）才算占位，`<=`/`>=` 开头的合法
    预算不受影响（T192 r3）。
    """
    raw = (value or "").strip()
    if not raw:
        return True
    stripped = raw.strip("`*[]｜| ")
    if PLACEHOLDER_RE.fullmatch(stripped):
        return True
    return (stripped.startswith("<") and stripped.endswith(">")
            and stripped.count("<") == 1 and stripped.count(">") == 1)


def _read_budget_issues(text: str, task_type: str
                        ) -> tuple[list[str], list[str], bool]:
    """T192：执行/复核工单的读取预算校验；返回 (errors, hints, enforce_block)。"""
    if task_type not in ("执行", "复核"):
        return [], [], False
    section = _task_scope_section(text)
    match = READ_BUDGET_LINE_RE.search(section)
    value = match.group(1).strip() if match else ""
    missing: list[str] = []
    if _read_budget_is_placeholder(value):
        missing.append("读取预算")
    else:
        if not (READ_BUDGET_FILE_RE.search(value)
                or READ_BUDGET_RANGE_RE.search(value)):
            missing.append("文件数")
        if not READ_BUDGET_CMD_RE.search(value):
            missing.append("命令数")
        if not READ_BUDGET_CTX_RE.search(value):
            missing.append("开工前 ctx 阈值")
    if not missing:
        return [], [], False
    errors = ["缺读取预算要素（" + "、".join(missing) + "）"]
    hints = [
        "在 ## 边界 补「读取预算：≤N 个文件；≤N 次工具调用；"
        "开工前 ctx≤40%，达 60% 停手」"]
    return errors, hints, True


RESEARCH_TICKET_RE = re.compile(r"调研|评估")
PROCESS_INDEX_FIELD = "已查既有流程"


def _has_process_index_field(text: str) -> bool:
    return not _is_placeholder(_field_value(text, PROCESS_INDEX_FIELD))


def _process_index_issue(text: str, task_type: str) -> tuple[str, str]:
    """T201：调研/评估类缺「已查既有流程」时返回 (error, hint)。"""
    if (task_type in ("", "分析") and RESEARCH_TICKET_RE.search(text)
            and not _has_process_index_field(text)):
        return (
            "调研/评估类缺「已查既有流程：<指针/无命中>」",
            "先查 `.planning/portfolio/process-index.md`（digest「既有流程索引」段）；"
            "已有流程直接派执行，不派调研")
    return "", ""


def _task_kind_issues(raw_kind: str) -> tuple[list[str], list[str], bool, str]:
    """T237：事项类别必填/合法性；返回 (errors, hints, enforce_block, kind)。"""
    cleaned = _clean_verdict(raw_kind).lower()
    task_kind = cleaned if TASK_KIND_RE.match(cleaned) else ""
    if _is_placeholder(cleaned):
        return (
            ["缺「事项类别」（T237：cleanup/ops/docs/feature/bugfix/"
             "investigation/review；旧工单迁移同此）"],
            ["在 ## 边界 补「事项类别：<kind>」；新建工位/新任务未声明 "
             "dispatch start 直接 rc=2"],
            True, "",
        )
    if not task_kind:
        return (
            ["「事项类别」非法（须为小写英文 ID：" + "/".join(TASK_KINDS) + "）"],
            [], True, "",
        )
    return [], [], False, task_kind


def _change_type_issues(change_type: str,
                        text: str) -> tuple[list[str], list[str], bool]:
    """改动类型缺失/非法/feature 误标（T179）；返回 (errors, hints, block)。"""
    errors: list[str] = []
    hints: list[str] = []
    if not change_type:
        errors.append(
            "缺「改动类型」（旧工单迁移：验收断言/边界补 feature/bugfix/...；"
            "缺失只告警，不拒派）")
    elif change_type not in receipt_gate.CHANGE_TYPES:
        errors.append(
            "「改动类型」非法（须为英文 ID："
            + "/".join(receipt_gate.CHANGE_TYPES) + "）")
    elif (change_type != "feature" and FEATURE_HINT_RE.search(
            _md_section(text, GOAL_HEADING_RE) or "")):
        errors.append(
            "改动类型标为小改，但目标含新增功能/模块迹象：请复核或改标 "
            "feature，由 reviewer 按 diff 判定")
        hints.append(
            "新增对外能力/接口/数据模型/跨模块流程必须按 feature 走四项设计；"
            "误标按 F5 阻断")
    return errors, hints, False


def validate_task_scope(text: str) -> tuple[list[str], dict, list[str]]:
    """校验任务类型/固定输入/停手；返回 (错误清单, 解析结果, 修复提示)。

    只做机械判定，不判断派给谁，也不回显固定输入原值（数据安全）。
    `enforce_block` 区分拒派项与迁移告警：缺失任务类型（旧工单）只告警，
    非法类型/执行类缺项/复核缺 commit 才在 enforce 下拒派。
    """
    section = _task_scope_section(text)
    raw_type = _field_value(section, "任务类型")
    task_type = _clean_task_type(raw_type)
    fixed = _field_value(section, "固定输入")
    stop = _stop_value(section)
    cost = _cost_value(section)
    change_type = _change_type_value(text)
    kind_errors, kind_hints, kind_block, task_kind = _task_kind_issues(
        _field_value(section, "事项类别"))
    change_errors, change_hints, change_block = _change_type_issues(
        change_type, text)
    errors: list[str] = [*kind_errors, *change_errors]
    hints: list[str] = [*kind_hints, *change_hints]
    enforce_block = kind_block or change_block
    if not raw_type.strip():
        errors.append(
            "缺「任务类型」（旧工单迁移：按 D10 补 决策/分析/执行/复核/其他；"
            "缺失只告警，不拒派）")
    elif not task_type:
        errors.append("「任务类型」非法（须为 决策/分析/执行/复核/其他）")
        enforce_block = True
    elif task_type == "执行":
        scope_errors, scope_hints, scope_block = _execution_scope_issues(
            fixed, stop, cost)
        errors.extend(scope_errors)
        hints.extend(scope_hints)
        enforce_block = enforce_block or scope_block
    elif task_type == "分析":
        hints.append(
            "分析类（取证/调研/诊断）→ Scout/runner 诊断任务；"
            "worker 自检项同此路由；内部业务判断 → helm/planner，不派执行位")
    elif task_type == "决策":
        hints.append("决策类 → helm/planner 拍板，不派执行位")
    elif task_type == "复核":
        if not _has_commit_ref(fixed):
            errors.append(
                "复核类固定输入须为评审对象 commit（7-40 位 sha 或含 commit "
                "字样，不能为空/占位/「无」）")
            enforce_block = True
        hints.append("复核类固定评审对象 commit，只做定向检查")
    else:  # 其他
        hints.append("按验收断言给证据类型，不硬性要求固定输入")
    process_error, process_hint = _process_index_issue(text, task_type)
    if process_error:
        errors.append(process_error)
        hints.append(process_hint)
        enforce_block = True
    read_errors, read_hints, read_block = _read_budget_issues(text, task_type)
    errors.extend(read_errors)
    hints.extend(read_hints)
    enforce_block = enforce_block or read_block
    values = {
        "task_type": task_type,
        "task_kind": task_kind,
        "change_type": change_type,
        "applicable": bool(task_type),
        "has_fixed_input": not _is_placeholder(fixed),
        "has_stop": not _is_placeholder(stop),
        "has_cost_cap": not _is_placeholder(cost),
        "has_read_budget": not read_errors,
        "enforce_block": enforce_block,
    }
    return errors, values, hints


def _plan_boundary_settings(root: Path) -> tuple[str, tuple[str, ...] | None]:
    """`preflight.planBoundary.mode`（warn|off）与关键词；非法回落 warn。"""
    try:
        preflight = crew_config.load_config(root).get("preflight") or {}
        section = preflight.get("planBoundary") if isinstance(preflight, dict) else None
    except (OSError, TypeError, ValueError):
        return "warn", None
    if not isinstance(section, dict):
        return "warn", None
    mode = str(section.get("mode") or "warn").strip().lower()
    if mode not in ("warn", "off"):
        mode = "warn"
    raw = section.get("keywords")
    keywords = None
    if isinstance(raw, list):
        cleaned = tuple(str(item).strip() for item in raw if str(item).strip())
        keywords = cleaned or None
    return mode, keywords


def check_plan_boundary(root: Path) -> dict:
    """T201：plan 中规则类段落 warn（可配置 `preflight.planBoundary`）。"""
    source = f"{root}/.planning/*/task_plan.md"
    mode, keywords = _plan_boundary_settings(root)
    if mode == "off":
        return _check("plan_boundary", available=True, ok=True,
                      value="关闭（preflight.planBoundary.mode=off）", source=source)
    issues = plan_checks.rule_sections(root, keywords)
    if not issues:
        return _check("plan_boundary", available=True, ok=True,
                      value="通过（plan 无规则类段落）", source=source)
    return _check(
        "plan_boundary", available=True, ok=False,
        value=f"{len(issues)} 处规则类段落（plan 只写状态/决策/待办）",
        source=source, detail="\n".join(issues[:20]))


def _task_scope_mode(root: Path) -> str:
    """`preflight.taskScope.mode`（warn|enforce）；缺失/非法回落 warn。"""
    try:
        preflight = crew_config.load_config(root).get("preflight")
        scope = preflight.get("taskScope") if isinstance(preflight, dict) else None
        mode = str(scope.get("mode") or "warn") if isinstance(scope, dict) else "warn"
    except (OSError, TypeError, ValueError):
        return "warn"
    return mode if mode in TASK_SCOPE_MODES else "warn"


def check_task_scope(ticket: Path, mode: str = "warn") -> dict:
    """⑫ 任务类型/固定输入/停手校验（仅 --ticket；warn 只告警，enforce 拒派）。"""
    source = str(ticket)
    try:
        text = ticket.read_text(encoding="utf-8")
    except OSError as exc:
        return _unavailable("task_scope", f"工单不可读：{exc}", source)
    errors, values, hints = validate_task_scope(text)
    ok = not errors
    if ok:
        value = (f"通过（任务类型={values['task_type']}；"
                 f"改动类型={values['change_type']}）")
        if hints:
            value += "；" + "；".join(hints)
        detail = "\n".join(hints)
    else:
        prefix = ("enforce 模式拒绝派出"
                  if mode == "enforce" and values["enforce_block"] else
                  ("warn 模式只告警" if mode == "warn"
                   else "enforce 模式仅告警（非拒派项）"))
        value = f"{prefix}（{len(errors)} 项）：" + "；".join(errors)
        # P2-1：默认（不带 --json）也要看得到修复提示，并入 value 一行。
        if hints:
            value += "；修复：" + "；".join(hints)
        detail = "\n".join([*errors, *hints])
    item = _check("task_scope", available=True, ok=ok, value=value,
                  source=source, detail=detail)
    item.update({
        "mode": mode,
        "applicable": values["applicable"],
        "enforce_block": values["enforce_block"],
        "errors": errors,
        "hint": hints,
        "task_type": values["task_type"],
        "change_type": values["change_type"],
        "has_read_budget": values["has_read_budget"],
    })
    return item


def _ticket_wording_settings(root: Path) -> tuple[str, tuple[str, ...]]:
    """`preflight.ticketWording`（warn|off + keywords）；缺失/非法回落默认。"""
    section = None
    try:
        preflight = crew_config.load_config(root).get("preflight") or {}
        section = preflight.get("ticketWording") if isinstance(preflight, dict) else None
    except (OSError, TypeError, ValueError):
        section = None
    if not isinstance(section, dict):
        return "warn", TICKET_WORDING_DEFAULT_KEYWORDS
    mode = str(section.get("mode") or "warn").strip().lower()
    if mode not in TICKET_WORDING_MODES:
        mode = "warn"
    raw = section.get("keywords")
    keywords = TICKET_WORDING_DEFAULT_KEYWORDS
    if isinstance(raw, list):
        cleaned = tuple(str(item).strip() for item in raw if str(item).strip())
        if cleaned:
            keywords = cleaned
    return mode, keywords


def _ticket_wording_scan(text: str,
                         keywords: tuple[str, ...]) -> tuple[bool, list[str]]:
    """执行类工单的实现式措辞扫描；返回 (是否适用, 命中行)。

    排除验收断言节（避免误伤正常断言）、代码块与禁止/反例语境行。
    """
    section = _task_scope_section(text)
    if _clean_task_type(_field_value(section, "任务类型")) != "执行":
        return False, []
    hits: list[str] = []
    in_fence = False
    in_acceptance = False
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if stripped.startswith("## "):
            in_acceptance = bool(ACCEPTANCE_HEADING_RE.match(stripped))
            continue
        if in_acceptance or not stripped or TICKET_WORDING_EXEMPT_RE.search(stripped):
            continue
        found = [kw for kw in keywords if kw in stripped]
        if found:
            hits.append(f"L{lineno} 命中「{'/'.join(found)}」：{stripped[:80]}")
    return True, hits


def check_ticket_wording(ticket: Path, root: Path) -> dict:
    """⑬ 执行类工单实现式措辞（仅 --ticket；warn 只告警，可配关）。"""
    source = str(ticket)
    mode, keywords = _ticket_wording_settings(root)
    if mode == "off":
        item = _check("ticket_wording", available=True, ok=True,
                      value="关闭（preflight.ticketWording.mode=off）",
                      source=source)
        item.update({"mode": mode, "applicable": True})
        return item
    try:
        text = ticket.read_text(encoding="utf-8")
    except OSError as exc:
        return _unavailable("ticket_wording", f"工单不可读：{exc}", source)
    applicable, hits = _ticket_wording_scan(text, keywords)
    if not applicable:
        item = _check("ticket_wording", available=True, ok=True,
                      value="不适用（非执行类）", source=source)
    elif not hits:
        item = _check("ticket_wording", available=True, ok=True,
                      value="通过（执行类工单无实现式措辞）", source=source)
    else:
        item = _check(
            "ticket_wording", available=True, ok=False,
            value=f"{len(hits)} 处实现式措辞（改为目标+真源指针，D2）",
            source=source, detail="\n".join(hits[:DETAIL_ITEMS_MAX]))
    item.update({"mode": mode, "applicable": applicable})
    return item


