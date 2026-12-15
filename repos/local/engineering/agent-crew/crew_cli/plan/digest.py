"""digest/摘要（--digest/--brief/--handover）：helpers 由 plan CLI 绑定，输出不变。

注：本模块在运行期通过 bind 注入 helpers 全局（与旧单模块语义兼容），
故对动态注入名关闭 F821。
"""

# ruff: noqa: F821

from __future__ import annotations

import fnmatch
import re
import sys
from datetime import datetime
from pathlib import Path

from .const import (
    BOOT_MAX_BYTES,
    BRIEF_MAX_LINES,
    DIGEST_BRIEF_MAX_BYTES,
    DIGEST_CAPTAIN_DETAIL_MAX,
    DIGEST_CAPTAIN_LINE_MAX,
    DIGEST_CAPTAIN_MAX_BYTES,
    DIGEST_DECISION_MAX_BYTES,
    DIGEST_GUARD_MAX_BYTES,
    DIGEST_HANDOVER_MAX_BYTES,
    DIGEST_HANDOVER_STREAMS,
    DIGEST_MAX_BYTES,
    DIGEST_PROMISE_MAX_BYTES,
    DIGEST_RECEIPT_LINE_MAX,
    DIGEST_SHOW,
    DIGEST_TRUNCATED_MARK,
    DIGEST_UNREAD_MAX_BYTES,
    HANDOVER_GOAL_MAX_LINES,
    HANDOVER_MAX_BYTES,
    HANDOVER_MAX_LINES,
    HANDOVER_MAX_STREAMS,
    HANDOVER_PROGRESS_CLIP,
    HANDOVER_TRUNCATED_MARK,
)
from .handover import (
    _handover_budget,
    _handover_budget_lines,
    _handover_lines,
    _hard_truncate,
    _pending_notifications,
)
from .model import (
    _captain_lines,
    _clip,
    _digest_stream_names,
    _next_step_pick,
    _text_bytes,
    cell,
    current_phase,
)
from .promises import derive_promises
from .receipts import (
    HANDOVER_SHRINK_STEPS,
    _digest_cap,
    _drop_section,
    _guard_handoff_line,
    _unread_receipts,
)
from .status import _boot_runtime
from .streams import (
    _annotate_inflight,
    _freshness_warnings,
    _ordered_active_streams,
    _unsettled_decisions,
)
from .views import _render_brief

_HELPERS: tuple = ()


def bind(*modules) -> None:
    """绑定 helpers 模块（兼容旧单模块绑定；可传入多个模块按顺序合并）。"""
    global _HELPERS
    _HELPERS = tuple(modules)


_OWN_NAMES = {"_HELPERS", "bind", "_ensure", "_OWN_NAMES", "__name__",
              "__doc__", "__package__", "__loader__", "__spec__",
              "__file__", "__builtins__", "annotations",
              "handover", "digest", "brief", "_digest_brief_handover", "_digest_receipts_guard", "_digest_captain", "_digest_promises", "_digest_decisions", "_digest_emit", "_captain_id",  # noqa: E501
              "_digest_boot", "_boot_budget_lines", "_boot_stream_lines",
              "_boot_captain_lines", "_boot_receipt_lines", "_boot_runtime_lines",
              "_boot_notice_lines", "_boot_first_line", "_boot_sections", "_boot_fit",
              "_boot_cap", "BOOT_BUDGET_LINE", "BOOT_RECEIPT_SHOW",
              "_digest_process_index", "PROCESS_INDEX_MAX_BYTES", "PROCESS_INDEX_NAME",
              "BOOT_STREAM_NAME_MAX", "BOOT_STREAM_NEXT_MAX",
              "BOOT_CAPTAIN_LINE_MAX", "BOOT_WAKE_VALUE_MAX", "BOOT_ITEM_MAX",
              "BOOT_TRIM_MARK"}

# T107：读取预算唯一措辞。BOOT 行、交接提示词、start-helm 与接续剧本共用同一组条目。
BOOT_BUDGET_ITEMS = (
    "交接 ≤32KB；开工后单条命令输出 ≤8KB；状态查询每轮 ≤2 次；"
    "累计 >64KB 停手收口；首报前 ≤2 命令且不派新活")
BOOT_BUDGET_LINE = f"- 本会话读取预算：{BOOT_BUDGET_ITEMS}"

BOOT_STREAM_NAME_MAX = 40
BOOT_STREAM_NEXT_MAX = 160
BOOT_CAPTAIN_LINE_MAX = 80
BOOT_WAKE_VALUE_MAX = 80
BOOT_ITEM_MAX = 120
BOOT_RECEIPT_SHOW = 5
BOOT_TRIM_MARK = "- 〔已裁：详见 --handover / grep plan〕"

# T201：既有流程索引固定段（项目层可覆盖；超限只给指针）。
PROCESS_INDEX_MAX_BYTES = 2 * 1024
PROCESS_INDEX_NAME = "process-index.md"


def _ensure() -> None:
    """注入 helpers（每次调用刷新，测试 monkeypatch 可透传）。"""
    for module in _HELPERS:
        for key in set(vars(module)) | set(dir(module)):
            if key in _OWN_NAMES or key.startswith("__"):
                continue
            try:
                value = getattr(module, key)
            except AttributeError:
                continue
            globals()[key] = value


def handover(root: Path, cfg: dict, plans: list[Plan]) -> int:
    _ensure()
    """≤HANDOVER_MAX_LINES 行、≤HANDOVER_MAX_BYTES 字节交接摘要到 stdout；只读 .planning
    与 crew inbox，不写任何文件。末尾附「交接必读预算」（V2/D-2 + S-1：摘要不含活跃流行 +
    brief 一屏 + 活跃流整行 + feedback 待复盘命中 + handoff，整看板/整 plan 不计入），
    必读总量硬 ≤32KB、输出自身硬 ≤8KB（A1：超限封顶并标注，其余按需 grep；B-1：封顶/超预算时
    同时输出封顶前原值，不让报告数字低于真实必读）；输出超硬上限按 HANDOVER_SHRINK_STEPS
    确定性截断并标注「已截断，详情见 plan」。"""
    pattern = cfg["portfolioMatch"]
    portfolio = next((p for p in plans if fnmatch.fnmatch(p.path.parent.name, pattern)), None)
    pdir = str(cfg.get("portfolioDir") or ".planning/portfolio").rstrip("/")

    out: list[str] = []
    for index, overrides in enumerate(HANDOVER_SHRINK_STEPS):
        params = {
            "max_streams": HANDOVER_MAX_STREAMS,
            "drop_recent_done": False,
            "progress_clip": None,
            "include_next_step": True,
            "goal_lines_count": HANDOVER_GOAL_MAX_LINES,
        }
        params.update(overrides)
        lines, stream_start, stream_count = _handover_lines(
            root, cfg, plans, portfolio, pdir, **params)
        summary_bytes = sum(
            len(line.encode("utf-8")) + 1
            for position, line in enumerate(lines)
            if not stream_start <= position < stream_start + stream_count)
        stream_bytes = sum(
            len(line.encode("utf-8")) + 1
            for line in lines[stream_start:stream_start + stream_count])
        budget = _handover_budget(root, cfg, pdir, stream_bytes, summary_bytes, plans)
        out = lines + _handover_budget_lines(budget)
        if index > 0:
            out.append(HANDOVER_TRUNCATED_MARK)
        # S4：输出自身硬 ≤8KB 即收（预算封顶已由 _handover_budget 按 32KB 完成）。
        if _text_bytes(out) <= HANDOVER_MAX_BYTES:
            break
    else:
        out = _hard_truncate(out, HANDOVER_TRUNCATED_MARK, HANDOVER_MAX_BYTES)

    # 结构上限已保证 ≤HANDOVER_MAX_LINES（见常量注释）；防御性兜底不静默丢块。
    assert len(out) <= HANDOVER_MAX_LINES, f"交接摘要超行数上限：{len(out)}"  # noqa: S101
    text = "\n".join(out) + "\n"
    if len(text.encode("utf-8")) > HANDOVER_MAX_BYTES:  # 硬上限兜底（正常路径不可达）
        text = "\n".join(_hard_truncate(out, HANDOVER_TRUNCATED_MARK,
                                        HANDOVER_MAX_BYTES)) + "\n"
    sys.stdout.write(text)
    return 0




def _digest_brief_handover(root, cfg, plans, portfolio, pdir, now, out) -> list:  # noqa: PLR0913
    brief_lines, _exceeded = _render_brief(root, cfg, plans)
    brief_lines = [line for line in brief_lines if not line.startswith("# 进度速览")]
    brief_lines = _drop_section(brief_lines, "## 待 Captain")
    out += _digest_cap(["## 1. 速览（--brief）"] + brief_lines,
                       DIGEST_BRIEF_MAX_BYTES)
    handover_lines, _start, _count = _handover_lines(
        root, cfg, plans, portfolio, pdir,
        max_streams=DIGEST_HANDOVER_STREAMS, drop_recent_done=False,
        progress_clip=HANDOVER_PROGRESS_CLIP, include_next_step=True,
        goal_lines_count=1)
    handover_lines = _drop_section(handover_lines, "## 待 Captain")
    ordered_streams = _ordered_active_streams(plans, portfolio, now=now)
    warnings = _freshness_warnings(ordered_streams, portfolio, now=now)
    if warnings:
        handover_lines = ["- 新鲜度告警："] + warnings + [""] + handover_lines
    out += _digest_cap(["## 2. 交接摘要（--handover 口径）"] + handover_lines,
                       DIGEST_HANDOVER_MAX_BYTES)
    return ordered_streams


def _digest_receipts_guard(root, out) -> None:
    unread, note, total = _unread_receipts(root)
    receipt_lines = ["## 3. 未读回执",
                     f"- {len(unread)} 条未读（inbox 回执共 {total} 条；{note}）"]
    for item in unread[:DIGEST_SHOW]:
        receipt_lines.append(
            f"- {item['receipt_id']} status={item['status']} from={item['from']} "
            f"task={item['task']}")
    if len(unread) > DIGEST_SHOW:
        receipt_lines.append(
            f"- …另有 {len(unread) - DIGEST_SHOW} 条（`crew-msg.py ls --unread`）")
    elif not unread:
        receipt_lines.append("- 无")
    receipt_lines = [_clip(line, DIGEST_RECEIPT_LINE_MAX) for line in receipt_lines]
    out += _digest_cap(receipt_lines, DIGEST_UNREAD_MAX_BYTES)
    out += _digest_cap(["## 4. guard.handoff", f"- {_guard_handoff_line(root)}"],
                       DIGEST_GUARD_MAX_BYTES)


def _captain_id(line: str) -> str:
    """待 Captain 行编号：取首个 `**...**`（C 行/链节点）；无则退回原行。"""
    match = re.search(r"\*\*(.+?)\*\*", line)
    return match.group(1).strip() if match else line.strip()


def _digest_captain(plans, cfg, portfolio, pdir, out) -> None:
    pointer_line = (
        f"- 指针：`{pdir}/task_plan.md` Backlog 与 `.planning/*/task_plan.md`"
        "（grep 编号 / `⏸` / 待 Captain）")
    if portfolio is None:
        captain_lines = ["## 5. 待 Captain（0 条）",
                         "- 未找到 portfolio plan，无法汇总待 Captain 条目"]
    else:
        all_captain = _captain_lines(
            plans, portfolio, cfg["backlog"]["captainPrefix"],
            _digest_stream_names(portfolio, plans))
        captain_lines = [f"## 5. 待 Captain（{len(all_captain)} 条）"]
        if all_captain:
            # B4：列全部编号；详情各一句（≤60 字）。超过 8 条只列前 8 条详情，
            # 其余编号单列一行——不让未决事项因折叠而整条消失。详情按剩余字节预算
            # 收紧（60 是上限），保证「其余编号」行不被段封顶吃掉。
            shown = all_captain[:DIGEST_CAPTAIN_DETAIL_MAX]
            rest = all_captain[DIGEST_CAPTAIN_DETAIL_MAX:]
            rest_line = ("- 其余编号："
                         + "、".join(_captain_id(line) for line in rest)
                         if rest else "")
            reserved = len(("\n".join([captain_lines[0], rest_line, pointer_line])
                            + "\n").encode("utf-8"))
            detail_budget = max(16, DIGEST_CAPTAIN_MAX_BYTES - reserved - len(shown))
            per_detail = max(16, detail_budget // max(1, len(shown)))
            for line in shown:
                clipped = _clip(line, DIGEST_CAPTAIN_LINE_MAX)
                raw = clipped.encode("utf-8")
                if len(raw) > per_detail:
                    clipped = raw[:per_detail].decode("utf-8", errors="ignore")
                captain_lines.append(clipped)
            if rest_line:
                captain_lines.append(rest_line)
        else:
            captain_lines.append("- 无")
    captain_lines.append(pointer_line)
    out += _digest_cap(captain_lines, DIGEST_CAPTAIN_MAX_BYTES)


def _digest_promises(root, cfg, plans, out) -> None:
    promise_items, _promise_warnings = derive_promises(root, cfg, plans)
    dated = sorted((item for item in promise_items if item["last_update"] != "—"),
                   key=lambda item: item["last_update"], reverse=True)
    ordered = dated + [item for item in promise_items if item["last_update"] == "—"]
    promise_lines = [f"## 6. 承诺（{len(promise_items)} 条）"]
    if promise_items:
        shown = "；".join(
            f"{item['id']} {item['state']}"
            + (f"（{item['last_update']}）" if item["last_update"] != "—" else "")
            for item in ordered[:DIGEST_SHOW])
        promise_lines.append(f"- 最近：{shown}")
        hidden_promises = len(promise_items) - DIGEST_SHOW
        if hidden_promises > 0:
            promise_lines.append(f"- …另有 {hidden_promises} 条")
    else:
        promise_lines.append("- 无登记（portfolio Backlog C 行）")
    promise_lines.append("- 指针：`python3 scripts/plan-status.py --promises`")
    promise_lines = [_clip(line, DIGEST_RECEIPT_LINE_MAX) for line in promise_lines]
    out += _digest_cap(promise_lines, DIGEST_PROMISE_MAX_BYTES)


def _digest_decisions(ordered_streams, out) -> None:
    unsettled = _unsettled_decisions(ordered_streams)
    decision_lines = [f"## 7. 未落盘决策（{len(unsettled)} 条）"]
    decision_lines += [_clip(item, DIGEST_RECEIPT_LINE_MAX)
                       for item in unsettled[:DIGEST_SHOW]] or ["- 无"]
    hidden_decisions = len(unsettled) - DIGEST_SHOW
    if hidden_decisions > 0:
        decision_lines.append(f"- …另有 {hidden_decisions} 条（grep plan Decisions/Deviation）")
    decision_lines.append("- 指针：各活跃流 plan 的 `## Decisions` / `## Deviation`")
    out += _digest_cap(decision_lines, DIGEST_DECISION_MAX_BYTES)


def _boot_first_line(text: str, limit: int = BOOT_ITEM_MAX) -> str:
    """取 detail 首行并按字符上限截断；空正文返回空串。"""
    line = text.splitlines()[0].strip() if text else ""
    return _clip(line, limit) if line else ""


def _boot_stream_lines(streams) -> list[str]:
    """① 活跃流：一行一流（流名/当前阶段/未完成 Next Step 首条）。"""
    if not streams:
        return ["- 活跃流：无"]
    lines = [f"- 活跃流 {len(streams)}："]
    for name, plan in streams:
        # T203/P2-6：先 clip 再标注，避免长 Next Step 把「凭据待识别」截掉。
        next_step = _clip(_next_step_pick(plan), BOOT_STREAM_NEXT_MAX)
        lines.append(
            f"  - {_clip(cell(name), BOOT_STREAM_NAME_MAX)}（`{plan.rel}`）"
            f"阶段={_clip(cell(current_phase(plan)), BOOT_STREAM_NAME_MAX)}；"
            f"Next Step={_annotate_inflight(next_step)}")
    return lines


def _digest_process_index(root, cfg, out: list) -> None:
    """T201：固定「既有流程索引」段（≤2KB；超限只给指针）。"""
    pdir = str(cfg.get("portfolioDir") or ".planning/portfolio").rstrip("/")
    header = "## 既有流程索引"
    path = Path(root) / pdir / PROCESS_INDEX_NAME
    try:
        data = path.read_text(encoding="utf-8")
    except OSError:
        out += [header,
                f"- 未配置：`{pdir}/{PROCESS_INDEX_NAME}`（列发版/部署/重启/风控/"
                "打包等脚本与文档指针；≤2KB）"]
        return
    size = len(data.encode("utf-8"))
    if size > PROCESS_INDEX_MAX_BYTES:
        out += [header, f"- 超 {PROCESS_INDEX_MAX_BYTES}B（{size}B），只给指针："
                        f"`{pdir}/{PROCESS_INDEX_NAME}`"]
        return
    lines = [line.rstrip() for line in data.splitlines()]
    while lines and not lines[0].strip():
        lines.pop(0)
    # 不走 `##` 标题，避免把固定段拆成多个 digest 段。
    body = [line for line in lines
            if line.strip() and not line.lstrip().startswith(("#", ">"))]
    out += [header, f"- 来源：`{pdir}/{PROCESS_INDEX_NAME}`", *(body or ["- （空）"])]


def _boot_captain_lines(cfg, plans, portfolio, streams) -> list[str]:
    """② 待 Captain：列全部编号，每条一句；超量时前 8 条详情 + 其余编号一行。"""
    if portfolio is None:
        return ["- 待 Captain：未找到 portfolio plan，无法汇总"]
    captain = _captain_lines(
        plans, portfolio, cfg["backlog"]["captainPrefix"],
        _digest_stream_names(portfolio, plans))
    if not captain:
        return ["- 待 Captain：无"]
    lines = [f"- 待 Captain {len(captain)}："]
    shown = captain[:DIGEST_CAPTAIN_DETAIL_MAX]
    for line in shown:
        body = re.sub(r"^-\s*\[\s*\]\s*⏸\s*", "", line.strip())
        lines.append(f"  - {_clip(body, BOOT_CAPTAIN_LINE_MAX)}")
    rest = captain[DIGEST_CAPTAIN_DETAIL_MAX:]
    if rest:
        lines.append("  - 其余编号："
                     + "、".join(f"**{_captain_id(line)}**" for line in rest))
    return lines


def _boot_receipt_lines(root) -> list[str]:
    """③ 未读回执：id + status；超量折叠为前 5 条 + 指针。"""
    unread, _note, total = _unread_receipts(root)
    if not unread:
        return ["- 未读回执：无"]
    lines = [f"- 未读回执 {len(unread)}（inbox 共 {total}）："]
    lines.extend(f"  - {item['receipt_id']} status={item['status']}"
                 for item in unread[:BOOT_RECEIPT_SHOW])
    if len(unread) > BOOT_RECEIPT_SHOW:
        lines.append(f"  - …另有 {len(unread) - BOOT_RECEIPT_SHOW} 条"
                     "（`crew-msg.py ls --unread`）")
    return lines


def _boot_runtime_lines(root, cfg) -> list[str]:
    """④ guard.wake/guard.ctxalert 状态与正文首行 + guard phase/pid；⑤ 超阈 agent。"""
    runtime = _boot_runtime(root, cfg)
    lines: list[str] = []
    if runtime.get("available"):
        wake = runtime.get("wake") or {}
        value = str(wake.get("value") or "")
        if value.startswith("缺失"):
            lines.append("- guard.wake：无待处理叫醒")
        else:
            state = "待处理" if wake.get("ok") else "过期/需关注"
            # T205：过期 wake 不再展示旧正文，只标注状态与生成时间。
            body = (_boot_first_line(wake.get("detail") or "")
                    if wake.get("ok") else "")
            suffix = f"；正文首行：{body}" if body else ""
            lines.append(
                f"- guard.wake：{state}（{_clip(value, BOOT_WAKE_VALUE_MAX)}）{suffix}")
        # T114 round-2：ctx 告警独立文件；无告警时不加行，保持旧格式兼容。
        alert = runtime.get("ctxalert") or {}
        alert_value = str(alert.get("value") or "")
        if alert and not alert_value.startswith("缺失"):
            state = "待处理" if alert.get("ok") else "过期/需关注"
            # T117：过期条目已不阻断 strict（ok=True），但状态行仍要标出来。
            if alert_value.startswith("过期"):
                state = "过期（待归档）"
            body = _boot_first_line(alert.get("detail") or "")
            suffix = f"；正文首行：{body}" if body else ""
            lines.append(
                f"- guard.ctxalert：{state}"
                f"（{_clip(alert_value, BOOT_WAKE_VALUE_MAX)}）{suffix}")
    else:
        lines.append("- guard.wake：不可用（预检检查器加载失败）")
    lines.append(f"- guard：{_guard_handoff_line(root)}")
    if runtime.get("available"):
        warn = runtime.get("ctxWarn", 0.55)
        over = runtime.get("over") or []
        lines.append(f"- 超阈 agent（ctxWarn={warn:g}）："
                     + ("；".join(over) if over else "无"))
    else:
        lines.append("- 超阈 agent：不可用（预检检查器加载失败）")
    return lines


def _boot_budget_lines() -> list[str]:
    """首屏读取预算（FB-074/FB-075）：放在 BOOT 段首，字节裁剪时最后被去掉。"""
    return [BOOT_BUDGET_LINE]


def _boot_notice_lines(root, streams) -> list[str]:
    """⑥ 未处理通知 / 未落盘决策（无则写「无」；超量只留计数 + 指针）。"""
    notifications = _pending_notifications(root)
    if notifications:
        items = "；".join(
            f"{data.get('notification_id') or path.stem}"
            f" from={data.get('from') or '?'}"
            for path, data in notifications[:3])
        suffix = "…" if len(notifications) > 3 else ""
        notice = (f"- 未处理通知 {len(notifications)}：{items}{suffix}"
                  "（`dispatch.py notify --ack <id>`）")
    else:
        notice = "- 未处理通知：无"
    unsettled = _unsettled_decisions(streams)
    if unsettled:
        decisions = (f"- 未落盘决策 {len(unsettled)}："
                     + "；".join(_clip(item, BOOT_ITEM_MAX) for item in unsettled[:2])
                     + ("…" if len(unsettled) > 2 else "")
                     + "（grep plan Decisions/Deviation）")
    else:
        decisions = "- 未落盘决策：无"
    return [notice, decisions]


def _digest_boot(root, cfg, plans, portfolio, streams) -> list[str]:
    """`## 0. BOOT` 段正文（不含段头）：六类首报信息，逐类可降级；段首为读取预算行。"""
    return [
        *_boot_budget_lines(),
        *_boot_stream_lines(streams),
        *_boot_captain_lines(cfg, plans, portfolio, streams),
        *_boot_receipt_lines(root),
        *_boot_runtime_lines(root, cfg),
        *_boot_notice_lines(root, streams),
    ]


def _boot_sections(lines: list[str]) -> list[list[str]]:
    """按 `## ` 段头切块；首块为 digest 标题行，第二块为 BOOT。"""
    chunks: list[list[str]] = [[]]
    for line in lines:
        if line.startswith("## ") and chunks[-1]:
            chunks.append([line])
        else:
            chunks[-1].append(line)
    return chunks


def _boot_fit(lines: list[str], budget: int) -> list[str]:
    """BOOT 字节优先：超预算从末尾业务段逐行裁剪，首次裁剪在段首标「已裁」。"""
    chunks = _boot_sections(lines)
    marked: set[int] = set()

    def total() -> int:
        return _text_bytes([line for chunk in chunks for line in chunk])

    while total() > budget:
        target = None
        for index in range(len(chunks) - 1, 1, -1):
            if index in marked:
                if len(chunks[index]) > 2:
                    target = index
                    break
            elif len(chunks[index]) >= 2:
                target = index
                break
        if target is None:
            break
        chunks[target].pop()
        if target not in marked:
            chunks[target].insert(1, BOOT_TRIM_MARK)
            marked.add(target)
    return [line for chunk in chunks for line in chunk]


def _boot_cap(lines: list[str], budget: int) -> list[str]:
    """BOOT 独立预算（T182）：超限时从末尾裁可选行，保留编号/guard/回执锚点。"""
    if _text_bytes(lines) <= budget:
        return lines
    protected = ("**C", "guard.wake", "guard：", "未读回执")
    kept = list(lines)
    while len(kept) > 2 and _text_bytes(kept) > budget:
        target = next((index for index in range(len(kept) - 1, 1, -1)
                       if not any(key in kept[index] for key in protected)), None)
        if target is None:
            break
        kept.pop(target)
    if _text_bytes(kept) > budget:
        while len(kept) > 2 and _text_bytes(kept) > budget:
            kept.pop()
    if len(kept) < len(lines):
        marker = "- 〔BOOT 超预算，已裁可选行；详见 --handover / grep plan〕"
        kept.insert(1 if kept and kept[0].startswith("## ") else 0, marker)
    return kept


def _digest_emit(out: list) -> None:
    if _text_bytes(out) > DIGEST_MAX_BYTES - 40:
        out = _hard_truncate(out, DIGEST_TRUNCATED_MARK, DIGEST_MAX_BYTES - 40)
    body = "\n".join(out) + "\n"
    marker = ""
    for _ in range(4):
        total = len((body + marker).encode("utf-8"))
        candidate = f"<!-- digest_bytes={total} -->\n"
        if candidate == marker:
            break
        marker = candidate
    sys.stdout.write(body + marker)


def digest(root: Path, cfg: dict, plans: list[Plan], boot: bool = False) -> int:
    _ensure()
    """交接 digest 到 stdout（七部分，硬 ≤DIGEST_MAX_BYTES 字节）；只读，不写文件。

    boot=True 时在最前加 `## 0. BOOT`（六类首报信息，字节优先），其余段超预算
    由末尾向前裁剪并在段首标「已裁」。
    """
    now = datetime.now()
    pattern = cfg["portfolioMatch"]
    portfolio = next((p for p in plans
                      if fnmatch.fnmatch(p.path.parent.name, pattern)), None)
    pdir = str(cfg.get("portfolioDir") or ".planning/portfolio").rstrip("/")
    out = [f"# 交接 digest（{now.strftime('%Y-%m-%d %H:%M')}）"]
    _digest_process_index(root, cfg, out)
    ordered_streams = _digest_brief_handover(
        root, cfg, plans, portfolio, pdir, now, out)
    _digest_receipts_guard(root, out)
    _digest_captain(plans, cfg, portfolio, pdir, out)
    _digest_promises(root, cfg, plans, out)
    _digest_decisions(ordered_streams, out)
    if boot:
        boot_lines = ["## 0. BOOT"] + _digest_boot(
            root, cfg, plans, portfolio, ordered_streams)
        boot_lines = _boot_cap(boot_lines, BOOT_MAX_BYTES)
        out = [out[0], *boot_lines, *out[1:]]
        out = _boot_fit(out, DIGEST_MAX_BYTES - 40)
    _digest_emit(out)
    return 0


def brief(root: Path, cfg: dict, plans: list[Plan]) -> int:
    _ensure()
    """一屏摘要到 stdout（≤BRIEF_MAX_LINES 行，渲染口径见 _render_brief）。"""
    out, exceeded = _render_brief(root, cfg, plans)
    if exceeded:
        print(
            f"warning: --brief 输出 {exceeded} 行，超过 {BRIEF_MAX_LINES} 行上限，"
            "已截断；完整内容见看板 / --handover",
            file=sys.stderr,
        )
    sys.stdout.write("\n".join(out) + "\n")
    return 0


