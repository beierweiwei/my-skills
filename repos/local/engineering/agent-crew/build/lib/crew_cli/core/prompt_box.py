#!/usr/bin/env python3
"""注入目标输入区检测（唯一实现）：聚焦且输入区空才允许注入（D7 2026-11-28）。

主判据 `herdr agent explain <target> --json`（结构化，约 5ms）：
  empty := state==idle
        and matched_rule.id==live_prompt_box
        and visible_blocker is False / visible_working is False
        and screen_detection_skipped is False / warning is None
        and live_prompt_box.matched is True
        and 去掉首个 `❯` 与 NBSP/空白后 region_preview 为空
        and region_bytes <= EMPTY_REGION_MAX_BYTES
        （manifest_version 不参与放行/拒绝，仅记录到审计）
`herdr pane read --source visible` 只做交叉校验（最后两条边框之间的 body），
不一致/不可解析一律 unknown（不注入）。任一异常/格式漂移 → unknown，不注入。

T210 兼容/降级：判定只看 agent 类型与 explain 结构，不看 manifest 版本——
claude（如 2026.10.11.1）explain 含 live_prompt_box 正常判定；qodercli
（如 2026.06.10.1）explain 无 live_prompt_box 规则，结构不可用；未知 agent
类型同样不信任 explain。结构可用（state/matched_rule 齐全且类型已知）即用；
结构缺失/类型不识别不再直接 unknown 阻塞，改走 `_degraded_state`——同一模块内
用 pane visible 的输入区做可验证判定（边框内 body 优先，其次尾部窗口
定位输入行）。降级读屏一律标记 `degraded=True`、视为**不可信**：不得当成
content 直接拒绝，由调用方走「清空 → 复核 empty → 注入」兜底；仍无法解析
→ unknown（reason=schema_unknown_degraded，可区分、不静默）。

判定只看输入区：调用方不再用 `herdr pane.focused` 决定是否检测/注入，
focused 仅作为审计字段记录。

T37：qoder 输入框上边框带会话标题，框外（标题上方）是历史输出/提示区。
可见屏内一旦出现该标题边框，只按框内 body 判空——下边框滚出可见区或
瞬时重绘帧未画出输入行时，不能把框外 chrome/输出误当草稿判 content。
skip 判定的审计附有界屏样（尾 2KB），下次误判可直接定因。

`focused_empty_inject` 做双采样（默认间隔 1.5s）+ agent 状态序号不变校验；
调用方在「配置开关开、审批等安全硬门已过」时调用，与 pane 是否聚焦无关。
仅本模块实现判定；crew-msg / crew-guard / dispatch 三入口共用。
"""

from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path

from . import config as crew_config

EXPECTED_MANIFEST_VERSION = "2026.10.11.1"  # 仅兼容导出；T210 起不参与判定
# T210：explain 结构/检测按 agent runtime 类型区分；manifest_version 只进审计。
KNOWN_AGENT_KINDS = frozenset({"claude", "qodercli"})
# 输入框占位文案（qoder 空输入框显示提示语，不能当作用户草稿）。
# 实测 qoder TUI：`输入消息或 @path/to/file`（"或"与"@"之间有空格）；
# 匹配前两侧都做空白归一（见 `_is_placeholder`），有无空格/NBSP 变体等价（FB-028）。
INPUT_PLACEHOLDER_PREFIXES = ("输入消息或@", "输入消息或 @", "type your message")
DEGRADED_UNKNOWN_REASON = "schema_unknown_degraded"
# 降级/交叉校验的尾部扫描窗口：qoder 状态栏在输入框下方，输入行不一定是末行。
TAIL_SCAN_LINES = 6
EMPTY_REGION_MAX_BYTES = 8
DOUBLE_SAMPLE_DELAY_SECONDS = 1.5
# T226：degraded/unknown 兜底用的输入区清空按键（与 T219 同口径）。
CLEAR_INPUT_KEYS = ("ctrl+a", "ctrl+k")
PROMPT_PREFIX = "[guard 叫醒]"
PROMPT_HINTS = ("esc to cancel", "enter to select", "tab/arrow keys",
                "↑/↓ to navigate")
AUDIT_NAME = "prompt-box-audit.jsonl"
DRIFT_MARKER = "prompt-box-drift.json"
_BORDER_RE = re.compile(r"^\s*─{3,}\s*$")
# T210：qoder TUI 输入框上边框带标题（`──── helm-x ─`），区域边界按宽松边框识别。
_BORDERISH_RE = re.compile(r"^\s*─{3,}")
# 输入框提示标记：claude `❯`、qoder `*`，兼容 `>`。
_BORDER_OR_MARKER_RE = re.compile(r"^\s*([❯*>])(?=\s|$)")
_PANE_ID_RE = re.compile(r"^[A-Za-z0-9]+:p[A-Za-z0-9]+$")
# qoder 状态栏（输入框下方）：`[DeepSeek-Flash]  ctx 100k/1M  📦 …`。
_STATUS_BAR_RE = re.compile(r"^\s*\[[^\]]+\]\s+ctx\b", re.IGNORECASE)
# skip 审计保留的屏样上限（尾部截断，≤2KB，T37）。
SCREEN_SAMPLE_BYTES = 2048


def _utc_now() -> str:
    return (datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))


def focused_empty_enabled(root: Path) -> bool:
    """配置 `guard.focusedEmptyInject`（全局开关，默认 true，非法值 fail-closed
    按关闭；只认严格布尔 true）。"""
    try:
        guard = crew_config.load_config(Path(root)).get("guard") or {}
    except Exception:  # noqa: BLE001 - 配置不可读按关闭处理
        return False
    return guard.get("focusedEmptyInject") is True


def prefixed(message: str) -> str:
    """注入文本固定前缀（便于识别/截断损害）；已带前缀不重复。"""
    text = str(message or "")
    return text if text.startswith(PROMPT_PREFIX) else f"{PROMPT_PREFIX} {text}"


def _preview_summary(text: str, limit: int = 120) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[:limit] + "…"


def _screen_sample(text: str, limit: int = SCREEN_SAMPLE_BYTES) -> str:
    """skip 审计用有界屏样：保留尾部（输入区在屏幕底部），≤limit 字节。"""
    raw = str(text or "")
    data = raw.encode("utf-8", "replace")
    if len(data) <= limit:
        return raw
    return data[-limit:].decode("utf-8", "ignore")


def _normalize_region(text: str) -> str:
    """去掉行首输入标记（❯ / qoder `*` / `>`）、NBSP 与空白，用于判空。"""
    raw = str(text or "").replace(" ", " ")
    kept = [_BORDER_OR_MARKER_RE.sub("", line, count=1)
            for line in raw.splitlines() or [raw]]
    return "".join("".join(kept).split())


def _compact(text: str) -> str:
    """去掉全部空白（含 NBSP/全角空格）并 casefold，用于占位文案比对。"""
    return "".join(str(text or "").replace("\u00a0", " ").split()).casefold()


def _is_placeholder(normalized: str) -> bool:
    """归一化后的 region 是否为输入框占位文案（空输入的等价形态）。

    两侧都先做空白归一：`输入消息或 @path/to/file` 与 `输入消息或@...`
    等价，不因"或"与"@"间有无空格/NBSP 漏判（FB-028）。
    """
    folded = _compact(normalized)
    return any(folded.startswith(_compact(prefix))
               for prefix in INPUT_PLACEHOLDER_PREFIXES)


def _extract_rule(data: dict) -> dict | None:
    top = data.get("live_prompt_box")
    if isinstance(top, dict):
        return top
    rules = data.get("evaluated_rules")
    if isinstance(rules, list):
        for rule in rules:
            if isinstance(rule, dict) and rule.get("id") == "live_prompt_box":
                return rule
    return None


def _base_evidence(data: dict, rule: dict | None) -> dict:
    evidence = (rule or {}).get("evidence")
    evidence = evidence if isinstance(evidence, dict) else {}
    matched = data.get("matched_rule")
    matched = matched if isinstance(matched, dict) else {}
    return {
        "agent": str(data.get("agent") or ""),
        "manifest_version": str(data.get("manifest_version") or ""),
        "state": str(data.get("state") or ""),
        "matched_rule": str(matched.get("id") or ""),
        "rule_state": str((rule or {}).get("state") or ""),
        "rule_matched": bool((rule or {}).get("matched")),
        "region_bytes": evidence.get("region_bytes"),
        "preview": _preview_summary(evidence.get("region_preview")),
        "visible_blocker": data.get("visible_blocker"),
        "visible_working": data.get("visible_working"),
        "screen_detection_skipped": data.get("screen_detection_skipped"),
        "warning": data.get("warning"),
    }


def _verdict(verdict: str, reason: str, evidence: dict, **extra) -> dict:
    return {"verdict": verdict, "reason": reason, "evidence": evidence, **extra}


def is_degraded(verdict: dict) -> bool:
    """T226：该判决是否来自不可信读屏（降级路径）。

    降级路径的 content/empty 都不能直接当可信结论使用，调用方须走清空复核兜底。
    """
    if not isinstance(verdict, dict):
        return False
    if verdict.get("degraded") is True:
        return True
    return bool((verdict.get("evidence") or {}).get("degraded_from"))


def _degraded_verdict(verdict: str, reason: str, evidence: dict) -> dict:
    return _verdict(verdict, reason, evidence, degraded=True)


def _input_block(lines: list[str]) -> str | None:
    """尾部窗口内定位输入行（`❯`/qoder `*`/`>` 标记），返回可判空文本。

    qoder 输入框上边框带标题、下边框可能滚出可见区、状态栏在输入框下方，
    因此不能只按「最后两条边框之间」取 body：从尾部向上找第一条标记行
    （跳过边框与状态栏等无标记行，窗口 TAIL_SCAN_LINES），取其标记后内容
    加上直到下一条边框的输入续行。找不到返回 None（交回边框口径）。
    """
    scanned = 0
    for index in range(len(lines) - 1, -1, -1):
        line = lines[index]
        if not line.strip() or _BORDERISH_RE.match(line):
            continue
        match = _BORDER_OR_MARKER_RE.match(line)
        if match:
            block = [line[match.end():]]
            for follow in lines[index + 1:]:
                if _BORDERISH_RE.match(follow):
                    break
                block.append(follow)
            return "\n".join(block)
        scanned += 1
        if scanned >= TAIL_SCAN_LINES:
            break
    return None


def _is_titled_border(line: str) -> bool:
    """qoder 输入框上边框带会话标题（`──── title ─`）；纯 `─` 分隔线不算。"""
    if not _BORDERISH_RE.match(line):
        return False
    return bool(line.strip("─ \t"))


def _prompt_box_body(lines: list[str]) -> str | None:
    """可见屏内有 qoder 带标题输入框上边框时，返回框内 body（标题下方、
    下边框之上）；输入框不在可见屏内返回 None。

    T37：框外（标题上方）是历史输出/提示区（YOLO 提示、AGENTS.md 计数等），
    不属于输入内容。下边框滚出可见区或重绘帧输入行未画出时，旧口径会把
    框外内容当草稿误判 content；框内可见行为空即空输入。
    """
    header = None
    for index in range(len(lines) - 1, -1, -1):
        if _is_titled_border(lines[index]):
            header = index
            break
    if header is None:
        return None
    body: list[str] = []
    for line in lines[header + 1:]:
        if _BORDERISH_RE.match(line):
            break
        body.append(line)
    # 下边框缺失时状态栏可能先重绘出来，不属于输入内容。
    while body and (not body[-1].strip() or _STATUS_BAR_RE.match(body[-1])):
        body.pop()
    return "\n".join(body)


def _region_state(text: str) -> tuple[str, str]:
    """输入区文本判空：空/占位符 → empty，其余 → content。"""
    normalized = _normalize_region(text)
    if not normalized:
        return "empty", "cross_check_empty"
    if _is_placeholder(normalized):
        return "empty", "cross_check_placeholder"
    return "content", "cross_check_content"


def _visible_body_state(text: str) -> tuple[str, str]:
    """交叉校验：输入区判空；返回 (verdict, reason)。

    可见屏内有 qoder 带标题输入框时，只判框内 body（T37：框外输出/
    chrome 不是草稿）；否则按尾部窗口内的输入行判定（FB-028：qoder
    下边框滚出可见区时，「最后两条边框之间」会取到输入框上方的提示区
    而误判 content）；找不到输入行时退回既有边框 body 口径。
    """
    lines = str(text or "").splitlines()
    folded = str(text or "").casefold()
    for hint in PROMPT_HINTS:
        if hint in folded:
            return "unknown", f"cross_check_hint:{hint}"
    body = _prompt_box_body(lines)
    if body is not None:
        return _region_state(body)
    block = _input_block(lines)
    if block is not None:
        return _region_state(block)
    borders = [index for index, line in enumerate(lines)
               if _BORDERISH_RE.match(line)]
    if len(borders) < 2:
        return "unknown", "cross_check_borders_missing"
    return _region_state("\n".join(lines[borders[-2] + 1:borders[-1]]))


def _tail_state(text: str) -> tuple[str, str]:
    """降级兜底：尾部窗口内定位输入行/占位行判空（边框缺失时用）。

    FB-028：qoder 状态栏位于输入框下方，原「只看末行」在末行是状态栏时
    永远 degraded_no_prompt_mark（死锁）。改为从下往上在 TAIL_SCAN_LINES
    窗口内找输入行（标记行）或其上方占位行；找不到仍 unknown（保持不注入）。
    """
    lines = [line for line in str(text or "").splitlines()]
    if not any(line.strip() for line in lines):
        return "unknown", "degraded_no_visible"
    scanned = 0
    for index in range(len(lines) - 1, -1, -1):
        line = lines[index]
        if not line.strip() or _BORDERISH_RE.match(line):
            continue
        scanned += 1
        match = _BORDER_OR_MARKER_RE.match(line)
        raw = line[match.end():] if match else line
        if _is_placeholder(_normalize_region(raw)):
            return "empty", "degraded_placeholder_empty"
        if match:
            block = [raw]
            for follow in lines[index + 1:]:
                if _BORDERISH_RE.match(follow):
                    break
                block.append(follow)
            if not _normalize_region("\n".join(block)):
                return "empty", "degraded_last_line_empty"
            return "content", "degraded_last_line_content"
        if scanned >= TAIL_SCAN_LINES:
            break
    return "unknown", "degraded_no_prompt_mark"


def _degraded_state(target: str, degraded_from: str, evidence: dict, *,
                    agents_fn, pane_read_fn) -> dict:
    """manifest 未知/schema 缺失时的唯一降级判定（T210）。

    降级路径同样执行 state/visible 硬门（T210 返工）：explain 明示非 idle 或
    blocker/working 为真时一律 defer，不读屏、不得判 empty。读屏时有边框按
    边框内 body 判空（与正常交叉校验同口径）；仅「无边框 + state 明确 idle +
    无菜单/审批提示」时才允许尾部窗口定位输入行兜底；仍不可解析 →
    unknown(schema_unknown_degraded)。所有返回一律标记 degraded=True（T226）：
    降级读屏不可信，不得被调用方当成 content 直接拒绝。
    """
    evidence = dict(evidence)
    evidence["degraded_from"] = degraded_from
    state = str(evidence.get("state") or "")
    if state and state != "idle":
        return _degraded_verdict("unknown", f"state_{state}", evidence)
    if (evidence.get("visible_blocker") is True
            or evidence.get("visible_working") is True):
        return _degraded_verdict("unknown", "visible_gate", evidence)
    pane = _resolve_pane(target, agents_fn=agents_fn)
    if not pane:
        return _degraded_verdict("unknown", DEGRADED_UNKNOWN_REASON, evidence)
    try:
        visible = pane_read_fn(pane)
    except Exception:  # noqa: BLE001 - 读屏失败按无法判定处理
        return _degraded_verdict("unknown", DEGRADED_UNKNOWN_REASON, evidence)
    verdict, reason = _visible_body_state(visible)
    evidence["cross_check"] = f"degraded:{reason}"
    folded = str(visible).casefold()
    if (verdict == "unknown" and reason == "cross_check_borders_missing"
            and state == "idle"
            and not any(hint in folded for hint in PROMPT_HINTS)):
        verdict, reason = _tail_state(visible)
        evidence["cross_check"] = f"degraded:{reason}"
    _note_cross_check(evidence, verdict, visible)
    if verdict in ("content", "empty"):
        return _degraded_verdict(verdict, reason, evidence)
    return _degraded_verdict("unknown", DEGRADED_UNKNOWN_REASON, evidence)


def _note_cross_check(evidence: dict, verdict: str, visible: str) -> None:
    """skip 判定记录有界屏样（T37）；empty 不记，避免审计冗余。"""
    if verdict != "empty":
        evidence["screen_sample"] = _screen_sample(visible)


def _resolve_pane(target: str, *, agents_fn) -> str:
    if _PANE_ID_RE.match(target):
        return target
    try:
        agents = agents_fn()
    except Exception:  # noqa: BLE001
        return ""
    for agent in agents or []:
        if isinstance(agent, dict) and str(agent.get("name") or "") == target:
            return str(agent.get("pane_id") or "")
    return ""


def clear_input(target: str, *, agents_fn=None, timeout: float = 5.0) -> bool:
    """T226：清空目标输入区（degraded/unknown 兜底）。

    pane 不可解析或按键失败返回 False，由调用方 fail-closed 进入短退避与升级通知。
    """
    if agents_fn is None:
        from . import herdr_cli
        agents_fn = herdr_cli.agents
    pane = _resolve_pane(target, agents_fn=agents_fn)
    if not pane:
        return False
    try:
        from . import herdr_cli
        herdr_cli.run(["pane", "send-keys", pane, *CLEAR_INPUT_KEYS],
                      timeout=timeout)
    except Exception:  # noqa: BLE001 - 清空失败由调用方兜底
        return False
    return True


def prompt_box_state(target: str, timeout: float = 5.0, *,  # noqa: C901, PLR0912
                     explain_fn=None, agents_fn=None,
                     pane_read_fn=None) -> dict:
    """单次判定：{verdict: empty|content|unknown, reason, evidence}。"""
    if explain_fn is None or agents_fn is None or pane_read_fn is None:
        from . import herdr_cli
        explain_fn = explain_fn or (lambda name: herdr_cli.agent_explain(
            name, timeout=timeout))
        agents_fn = agents_fn or (lambda: herdr_cli.agents())
        pane_read_fn = pane_read_fn or (lambda pane: herdr_cli.pane_read_visible(
            pane, timeout=timeout))
    try:
        data = explain_fn(target)
    except Exception as exc:  # noqa: BLE001 - 任一异常回退不注入
        return _verdict("unknown", f"explain_error:{type(exc).__name__}", {})
    if not isinstance(data, dict):
        return _verdict("unknown", "schema_not_object", {})
    rule = _extract_rule(data)
    evidence = _base_evidence(data, rule)
    if not evidence["state"] or not evidence["matched_rule"]:
        return _degraded_state(target, "schema_missing", evidence,
                               agents_fn=agents_fn,
                               pane_read_fn=pane_read_fn)
    agent_kind = evidence["agent"]
    if agent_kind and agent_kind not in KNOWN_AGENT_KINDS:
        return _degraded_state(target, f"agent_unknown:{agent_kind}", evidence,
                               agents_fn=agents_fn,
                               pane_read_fn=pane_read_fn)
    if evidence["state"] != "idle":
        return _verdict("unknown", f"state_{evidence['state']}", evidence)
    if evidence["matched_rule"] != "live_prompt_box":
        return _verdict("unknown",
                        f"rule_{evidence['matched_rule']}", evidence)
    if (evidence["visible_blocker"] is not False
            or evidence["visible_working"] is not False
            or evidence["screen_detection_skipped"] is not False
            or evidence["warning"] is not None):
        return _verdict("unknown", "visible_gate", evidence)
    if rule is None or not evidence["rule_matched"]:
        return _verdict("unknown", "live_prompt_box_not_matched", evidence)
    raw = str((rule.get("evidence") or {}).get("region_preview") or "")
    folded = raw.casefold()
    for hint in PROMPT_HINTS:
        if hint in folded:
            return _verdict("unknown", f"preview_hint:{hint}", evidence)
    if _normalize_region(raw):
        return _verdict("content", "preview_non_empty", evidence)
    region_bytes = evidence["region_bytes"]
    if not isinstance(region_bytes, int) or isinstance(region_bytes, bool):
        return _verdict("unknown", "region_bytes_missing", evidence)
    if region_bytes > EMPTY_REGION_MAX_BYTES:
        return _verdict("content", "region_bytes_over", evidence)
    pane = _resolve_pane(target, agents_fn=agents_fn)
    if not pane:
        return _verdict("unknown", "pane_unresolved", evidence)
    try:
        visible = pane_read_fn(pane)
    except Exception as exc:  # noqa: BLE001
        return _verdict("unknown", f"cross_check_error:{type(exc).__name__}",
                        evidence)
    cross_verdict, cross_reason = _visible_body_state(visible)
    evidence["cross_check"] = cross_reason
    _note_cross_check(evidence, cross_verdict, visible)
    if cross_verdict == "content":
        return _verdict("content", "cross_check_content", evidence)
    if cross_verdict != "empty":
        return _verdict("unknown", cross_reason, evidence)
    return _verdict("empty", "empty_input", evidence)


def _state_seq(target: str, *, agents_fn=None, timeout: float = 5.0):
    """agent 的 (revision, state_change_seq)；不可用返回 None（双采样硬门用）。"""
    if agents_fn is None:
        from . import herdr_cli
        agents_fn = herdr_cli.agents
    try:
        agents = agents_fn()
    except Exception:  # noqa: BLE001
        return None
    for agent in agents or []:
        if not isinstance(agent, dict):
            continue
        if (str(agent.get("name") or "") == target
                or str(agent.get("pane_id") or "") == target):
            revision = agent.get("revision")
            seq = agent.get("state_change_seq")
            if revision is None or seq is None:
                return None
            return (revision, seq)
    return None


def focused_empty_inject(target: str, *, timeout: float = 5.0,  # noqa: PLR0913
                         delay: float = DOUBLE_SAMPLE_DELAY_SECONDS,
                         sleep=time.sleep, explain_fn=None, agents_fn=None,
                         pane_read_fn=None) -> dict:
    """双采样判定（间隔 delay，状态序号不变）——两采均空才返回 empty。"""
    first = prompt_box_state(
        target, timeout, explain_fn=explain_fn, agents_fn=agents_fn,
        pane_read_fn=pane_read_fn)
    if first["verdict"] != "empty":
        return {**first, "samples": 1}
    seq_first = _state_seq(target, agents_fn=agents_fn, timeout=timeout)
    sleep(delay)
    second = prompt_box_state(
        target, timeout, explain_fn=explain_fn, agents_fn=agents_fn,
        pane_read_fn=pane_read_fn)
    if second["verdict"] != "empty":
        return {**second, "samples": 2}
    seq_second = _state_seq(target, agents_fn=agents_fn, timeout=timeout)
    if seq_first is None or seq_second is None:
        return _verdict("unknown", "state_seq_unavailable",
                        second.get("evidence") or {}, samples=2)
    if seq_first != seq_second:
        return _verdict("unknown", "state_changed", second.get("evidence") or {},
                        samples=2)
    return {**second, "samples": 2}


def audit(crew_dir: Path, target: str, result: dict, action: str,
          extra: dict | None = None) -> None:
    """每次判定落审计（JSONL）；写入失败不阻断业务。"""
    evidence = result.get("evidence") or {}
    row = {
        "ts": _utc_now(),
        "target": target,
        "action": action,
        "verdict": result.get("verdict"),
        "reason": result.get("reason"),
        "samples": result.get("samples"),
        "degraded": bool(evidence.get("degraded_from")
                         or result.get("degraded")),
        "manifest_version": evidence.get("manifest_version"),
        "agent": evidence.get("agent"),
        "degraded_from": evidence.get("degraded_from"),
        "state": evidence.get("state"),
        "matched_rule": evidence.get("matched_rule"),
        "region_bytes": evidence.get("region_bytes"),
        "preview": evidence.get("preview"),
        "cross_check": evidence.get("cross_check"),
    }
    sample = evidence.get("screen_sample")
    if sample:
        row["screen_sample"] = sample
    if extra:
        row.update(extra)
    try:
        path = Path(crew_dir) / AUDIT_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def drift_warning(crew_dir: Path, result: dict) -> str | None:
    """格式漂移/版本变化一次性告警（落 <crew>/prompt-box-drift.json 去重）。"""
    if result.get("verdict") != "unknown":
        return None
    reason = str(result.get("reason") or "")
    if not reason.startswith(("explain_error", "schema_", "cross_check_",
                              "manifest_version_changed", "pane_unresolved",
                              "state_seq_unavailable")):
        return None
    marker = Path(crew_dir) / DRIFT_MARKER
    key = f"{reason}|{(result.get('evidence') or {}).get('manifest_version')}"
    seen: dict = {}
    try:
        seen = json.loads(marker.read_text(encoding="utf-8"))
        if not isinstance(seen, dict):
            seen = {}
    except (OSError, ValueError):
        seen = {}
    if key in seen:
        return None
    seen[key] = _utc_now()
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps(seen, ensure_ascii=False, indent=1) + "\n",
                          encoding="utf-8")
    except OSError:
        pass
    return (f"prompt-box 检测告警：{reason}（manifest="
            f"{(result.get('evidence') or {}).get('manifest_version') or '?'}），"
            "本次按不注入处理")
