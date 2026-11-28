#!/usr/bin/env python3
"""digest/摘要（--digest/--brief/--handover）：helpers 由 plan-status 绑定，输出不变。"""

from __future__ import annotations

import re

_HELPERS = None


def bind(module) -> None:
    global _HELPERS
    _HELPERS = module


_OWN_NAMES = {"_HELPERS", "bind", "_ensure", "_OWN_NAMES", "__name__",
              "__doc__", "__package__", "__loader__", "__spec__",
              "__file__", "__builtins__", "annotations",
              "handover", "digest", "brief", "_digest_brief_handover", "_digest_receipts_guard", "_digest_captain", "_digest_promises", "_digest_decisions", "_digest_emit", "_captain_id"}


def _ensure() -> None:
    """注入 helpers（每次调用刷新，测试 monkeypatch 可透传）。"""
    if _HELPERS is not None:
        globals().update({key: value for key, value in vars(_HELPERS).items()
                          if key not in _OWN_NAMES and not key.startswith("__")})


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
    assert len(out) <= HANDOVER_MAX_LINES, f"交接摘要超行数上限：{len(out)}"
    text = "\n".join(out) + "\n"
    if len(text.encode("utf-8")) > HANDOVER_MAX_BYTES:  # 硬上限兜底（正常路径不可达）
        text = "\n".join(_hard_truncate(out, HANDOVER_TRUNCATED_MARK,
                                        HANDOVER_MAX_BYTES)) + "\n"
    sys.stdout.write(text)
    return 0




def _digest_brief_handover(root, cfg, plans, portfolio, pdir, now, out) -> list:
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


def digest(root: Path, cfg: dict, plans: list[Plan]) -> int:
    _ensure()
    """交接 digest 到 stdout（七部分，硬 ≤DIGEST_MAX_BYTES 字节）；只读，不写文件。"""
    now = datetime.now()
    pattern = cfg["portfolioMatch"]
    portfolio = next((p for p in plans
                      if fnmatch.fnmatch(p.path.parent.name, pattern)), None)
    pdir = str(cfg.get("portfolioDir") or ".planning/portfolio").rstrip("/")
    out = [f"# 交接 digest（{now.strftime('%Y-%m-%d %H:%M')}）"]
    ordered_streams = _digest_brief_handover(
        root, cfg, plans, portfolio, pdir, now, out)
    _digest_receipts_guard(root, out)
    _digest_captain(plans, cfg, portfolio, pdir, out)
    _digest_promises(root, cfg, plans, out)
    _digest_decisions(ordered_streams, out)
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


