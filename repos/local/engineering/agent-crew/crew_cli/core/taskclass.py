#!/usr/bin/env python3
"""T237 同类单工位护栏：`task_kind` 解析、同类 active 判定、结构 lint（只读）。

边界（Captain 2026-12-14 口径）：工具只做「声明 + 同类新建硬门 + 只读清单」；
不做 work item 树、root/scope 权限或 children 判定。结构问题由 lint/doctor/
preflight 列出，交 helm/firstmate 用 reuse/prompt 复用处置，不自动 close。

`task_kind`（事项性质）≠ 协议 `type`（work/verification）≠ 工单「任务类型」
（决策/分析/执行/复核/其他）≠ T235 派单 `kind`（task/broadcast）。
"""

from __future__ import annotations

import difflib
import json
import re
from pathlib import Path

from . import protocol as crew_protocol

OPEN_STATES = ("running", "ready", "blocked")
DEFAULT_KINDS = ("cleanup", "ops", "docs", "feature", "bugfix",
                 "investigation", "review")
DEFAULT_SIMPLE_KINDS = ("cleanup", "ops", "docs")
DEFAULT_WARN_KEYWORDS = ("清理", "清扫", "cleanup", "one-off", "temp",
                         "scratch")
KIND_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
ROUND_RE = re.compile(
    r"(?:^|[^A-Za-z0-9])(?:r|round)\s*([1-9][0-9]?)(?![0-9])"
    r"|第\s*([1-9][0-9]?)\s*轮", re.IGNORECASE)
TITLE_STRIP_RE = re.compile(r"[^0-9a-z一-鿿]+")
ROUND_TOKEN_RE = re.compile(
    r"(?:^|[^A-Za-z0-9])(?:r|round)\s*[1-9][0-9]?(?![0-9])"
    r"|第\s*[1-9][0-9]?\s*轮", re.IGNORECASE)
SIMILAR_RATIO = 0.7

DEFAULT_CONFIG = {
    "mode": "enforce",
    "kinds": list(DEFAULT_KINDS),
    "simpleKinds": list(DEFAULT_SIMPLE_KINDS),
    "warnKeywords": list(DEFAULT_WARN_KEYWORDS),
    "requireTaskKind": True,
    "forceActors": [],
    "forceLimitPerHour": 3,
    "doctor": "warn",
    "guardAlert": True,
    "allowParallel": [],
}


def _clean_list(value, fallback: list[str]) -> list[str]:
    if not isinstance(value, list):
        return list(fallback)
    cleaned = [str(item).strip() for item in value if str(item).strip()]
    return cleaned or list(fallback)


def load_config(root: Path) -> dict:
    """`taskClassGuard` 热读；缺失/非法字段回落缺省（默认 enforce）。"""
    cfg = dict(DEFAULT_CONFIG)
    cfg["kinds"] = list(DEFAULT_KINDS)
    cfg["simpleKinds"] = list(DEFAULT_SIMPLE_KINDS)
    cfg["warnKeywords"] = list(DEFAULT_WARN_KEYWORDS)
    cfg["forceActors"] = []
    cfg["allowParallel"] = []
    try:
        cfg_path = Path(root) / ".crew" / "orchestration.json"
        if not cfg_path.is_file():
            cfg_path = Path(root) / ".planning" / "orchestration.json"
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return cfg
    section = data.get("taskClassGuard") if isinstance(data, dict) else None
    if not isinstance(section, dict):
        return cfg
    mode = str(section.get("mode") or cfg["mode"]).strip().lower()
    if mode in ("enforce", "warn", "off"):
        cfg["mode"] = mode
    cfg["kinds"] = _clean_list(section.get("kinds"), DEFAULT_KINDS)
    cfg["simpleKinds"] = _clean_list(
        section.get("simpleKinds"), DEFAULT_SIMPLE_KINDS)
    cfg["warnKeywords"] = _clean_list(
        section.get("warnKeywords"), DEFAULT_WARN_KEYWORDS)
    cfg["forceActors"] = _clean_list(section.get("forceActors"), [])
    cfg["allowParallel"] = (
        section.get("allowParallel")
        if isinstance(section.get("allowParallel"), list) else [])
    for key in ("requireTaskKind", "guardAlert"):
        if isinstance(section.get(key), bool):
            cfg[key] = section[key]
    try:
        cfg["forceLimitPerHour"] = max(
            0, int(section.get("forceLimitPerHour", cfg["forceLimitPerHour"])))
    except (TypeError, ValueError):
        pass
    doctor = str(section.get("doctor") or cfg["doctor"]).strip().lower()
    if doctor in ("warn", "fail"):
        cfg["doctor"] = doctor
    return cfg


def normalize_kind(value) -> str:
    return str(value or "").strip().lower()


def valid_kind(kind: str, cfg: dict) -> bool:
    return bool(KIND_RE.match(kind or "")) and kind in (cfg.get("kinds") or [])


def is_simple(kind: str, cfg: dict) -> bool:
    return kind in (cfg.get("simpleKinds") or [])


def read_tasks(root: Path) -> dict:
    try:
        events = crew_protocol.read_events(crew_protocol.crew_root(root))
        return crew_protocol.derive_state(events)["tasks"]
    except Exception:  # noqa: BLE001 - 任务日志不可读按空集合，待 doctor 报告
        return {}


def load_registry(root: Path) -> dict:
    try:
        path = crew_protocol.crew_root(root) / "dispatch-agents.json"
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def resolve_task_kind(root: Path, *, explicit: str | None = None,
                      task: str | None = None,
                      tasks: dict | None = None) -> tuple[str, str]:
    """显式参数优先，其次任务协议记录；返回 (kind, source)。"""
    kind = normalize_kind(explicit)
    if kind:
        return kind, "explicit"
    task = str(task or "").strip()
    if not task:
        return "", ""
    rec = (tasks if tasks is not None else read_tasks(root)).get(task) or {}
    kind = normalize_kind(rec.get("task_kind"))
    return (kind, "protocol") if kind else ("", "")


def keyword_hits(text: str, cfg: dict) -> list[str]:
    low = str(text or "").lower()
    hits: list[str] = []
    for word in cfg.get("warnKeywords") or []:
        token = str(word).strip()
        if token and token.lower() in low and token not in hits:
            hits.append(token)
    return hits


def _registry_kind(info: dict, tasks: dict) -> str:
    kind = normalize_kind(info.get("taskKind"))
    if kind:
        return kind
    task = str(info.get("task") or "").strip()
    if task:
        return normalize_kind((tasks.get(task) or {}).get("task_kind"))
    return ""


def station_records(root: Path, *, live_names: set[str] | None = None,
                    tasks: dict | None = None) -> list[dict]:
    """dispatch 托管工位（registry）；给出 live 名单时只保留在线工位。"""
    tasks = tasks if tasks is not None else read_tasks(root)
    out: list[dict] = []
    for name, info in load_registry(root).items():
        if not isinstance(info, dict):
            continue
        if live_names is not None and str(name) not in live_names:
            continue
        task = str(info.get("task") or "").strip()
        owner = str(info.get("owner") or name).strip()
        if task:
            owner = str((tasks.get(task) or {}).get("owner") or owner).strip()
        out.append({
            "agent": str(name), "owner": owner,
            "role": str(info.get("role") or "").strip().lower(),
            "task": task, "taskKind": _registry_kind(info, tasks),
            "startedAt": str(info.get("startedAt") or ""),
        })
    return out


def active_same_class(root: Path, kind: str, *, exclude_task: str | None = None,
                      exclude_agent: str | None = None,
                      live_names: set[str] | None = None) -> list[dict]:
    """本仓同 kind 的 open 任务 owner + 在线托管工位（去重）。"""
    tasks = read_tasks(root)
    entries: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for ident, rec in tasks.items():
        if str(rec.get("state") or "") not in OPEN_STATES:
            continue
        if normalize_kind(rec.get("task_kind")) != kind:
            continue
        owner = str(rec.get("owner") or "").strip()
        if ident == exclude_task or (exclude_agent and owner == exclude_agent):
            continue
        key = (ident, owner or "-")
        if key in seen:
            continue
        seen.add(key)
        entries.append({"source": "task", "task": ident, "owner": owner,
                        "agent": owner or "-", "state": rec.get("state"),
                        "title": str(rec.get("title") or "")})
    for station in station_records(root, live_names=live_names, tasks=tasks):
        if station["taskKind"] != kind:
            continue
        if station["task"] == exclude_task or station["agent"] == exclude_agent:
            continue
        key = (station["task"], station["owner"] or station["agent"])
        if key in seen:
            continue
        seen.add(key)
        entries.append({"source": "station", "task": station["task"],
                        "owner": station["owner"], "agent": station["agent"],
                        "state": "live", "title": ""})
    return entries


def _flow_of(task_id: str) -> str:
    match = re.match(r"^flow:([^/]+)/", str(task_id or ""))
    return match.group(1) if match else "本仓"


def _round_number(value: str) -> int:
    match = ROUND_RE.search(str(value or ""))
    if not match:
        return 0
    try:
        return int(match.group(1) or match.group(2) or 0)
    except (TypeError, ValueError):
        return 0


def _norm_title(value: str, *, strip_round: bool = True) -> str:
    text = str(value or "")
    if strip_round:
        text = ROUND_TOKEN_RE.sub(" ", text)
    return TITLE_STRIP_RE.sub("", text.lower())


def _related(deps_a: list, deps_b: list, ident_a: str, ident_b: str) -> bool:
    return ident_b in deps_a or ident_a in deps_b


def _open_tasks(tasks: dict) -> dict:
    return {ident: rec for ident, rec in tasks.items()
            if str(rec.get("state") or "") in OPEN_STATES}


def _same_class_groups(open_tasks: dict, stations: list[dict]) -> list[dict]:
    groups: dict[tuple[str, str], list[dict]] = {}
    seen: set[tuple[str, str]] = set()
    for ident, rec in open_tasks.items():
        kind = normalize_kind(rec.get("task_kind"))
        if not kind:
            continue
        owner = str(rec.get("owner") or "-")
        key = (_flow_of(ident), kind)
        if (ident, owner) in seen:
            continue
        seen.add((ident, owner))
        groups.setdefault(key, []).append(
            {"task": ident, "owner": owner, "title": str(rec.get("title") or "")})
    for station in stations:
        if not station["taskKind"]:
            continue
        key = (_flow_of(station["task"]), station["taskKind"])
        ident = station["task"] or station["agent"]
        owner = station["owner"] or station["agent"]
        if (ident, owner) in seen:
            continue
        seen.add((ident, owner))
        groups.setdefault(key, []).append(
            {"task": ident, "owner": owner, "title": ""})
    findings: list[dict] = []
    for (flow, kind), members in sorted(groups.items()):
        owners = {item["owner"] for item in members if item["owner"] not in ("", "-")}
        if len(owners) < 2:
            continue
        findings.append({
            "flow": flow, "kind": kind, "members": members,
            "suggestion": "保留单 owner，其余用 dispatch prompt --agent <owner> "
                          "复用；确需并行加 --force --reason",
        })
    return findings


def _station_reuse_findings(stations: list[dict]) -> list[dict]:
    """T239：同一 flow 多个同角色工位（helm 除外，只读列出）。"""
    groups: dict[tuple[str, str], list[dict]] = {}
    for station in stations:
        role = str(station.get("role") or "").strip().lower()
        if not role or role == "helm":
            continue
        flow = _flow_of(station.get("task") or station["agent"])
        groups.setdefault((flow, role), []).append(station)
    findings: list[dict] = []
    for (flow, role), members in sorted(groups.items()):
        if len({member["agent"] for member in members}) < 2:
            continue
        findings.append({
            "flow": flow, "role": role, "members": members,
            "suggestion": "同一 flow 同角色保留一个工位；复审/下一版用 "
                          "dispatch prompt --agent <同一工位> 复用，新开前先 "
                          "dispatch reuse --role <role> --flow <flow>",
        })
    return findings


def _review_round_findings(open_tasks: dict) -> list[dict]:
    findings: list[dict] = []
    for ident, rec in sorted(open_tasks.items()):
        title = str(rec.get("title") or "")
        round_no = _round_number(title) or _round_number(ident)
        if round_no < 2:
            continue
        base = _norm_title(title)
        siblings = [
            other for other, other_rec in open_tasks.items()
            if other != ident and _norm_title(str(other_rec.get("title") or "")) == base
        ]
        if not siblings:
            continue
        owners = {str(rec.get("owner") or "-")}
        owners.update(str(open_tasks[other].get("owner") or "-") for other in siblings)
        if len(owners - {"-", ""}) < 2:
            continue
        findings.append({
            "task": ident, "round": round_no,
            "siblings": sorted(siblings),
            "suggestion": "复审用 dispatch prompt --agent <同一 reviewer> 复用同一"
                          "工位（review.md/T193），不新开评审工位",
        })
    return findings


def _similar_root_findings(open_tasks: dict, simple_kinds: list[str]) -> tuple:
    cleanup: list[dict] = []
    similar: list[dict] = []
    items = [(ident, rec) for ident, rec in sorted(open_tasks.items())
             if str(rec.get("title") or "").strip()
             and not _round_number(str(rec.get("title") or ""))]
    for index, (ident_a, rec_a) in enumerate(items):
        for ident_b, rec_b in items[index + 1:]:
            kind_a = normalize_kind(rec_a.get("task_kind"))
            kind_b = normalize_kind(rec_b.get("task_kind"))
            if not kind_a or kind_a != kind_b:
                continue
            title_a = _norm_title(str(rec_a.get("title") or ""))
            title_b = _norm_title(str(rec_b.get("title") or ""))
            if not title_a or not title_b:
                continue
            ratio = difflib.SequenceMatcher(None, title_a, title_b).ratio()
            if ratio < SIMILAR_RATIO:
                continue
            deps_a = list(rec_a.get("depends_on") or [])
            deps_b = list(rec_b.get("depends_on") or [])
            if _related(deps_a, deps_b, ident_a, ident_b):
                continue
            item = {
                "kind": kind_a, "members": [
                    {"task": ident_a, "owner": str(rec_a.get("owner") or "-")},
                    {"task": ident_b, "owner": str(rec_b.get("owner") or "-")},
                ],
                "ratio": round(ratio, 2),
                "parents": [",".join(map(str, deps_a)) or "-",
                            ",".join(map(str, deps_b)) or "-"],
                "suggestion": "同一意图建一个 work item，轮次/目标建 children"
                              "（depends_on）后复用，不另起独立根",
            }
            if kind_a == "cleanup" and kind_a in simple_kinds:
                item["reason"] = "清理目标疑似被当成独立根"
                cleanup.append(item)
            else:
                item["reason"] = "标题高度相似的重复根"
                similar.append(item)
    return cleanup, similar


def lint_work_items(root: Path, *, live_names: set[str] | None = None,
                    config: dict | None = None) -> dict:
    """只读结构清单：待补录 / 同 flow 同类多工位 / 轮次新开 / 清理独立根。"""
    cfg = config or load_config(root)
    tasks = read_tasks(root)
    open_tasks = _open_tasks(tasks)
    stations = station_records(root, live_names=live_names, tasks=tasks)
    findings = {
        "unrecorded": [], "same_class": [], "review_round": [],
        "station_reuse": [], "cleanup_root": [], "similar_roots": [],
    }
    for ident, rec in sorted(open_tasks.items()):
        if normalize_kind(rec.get("task_kind")):
            continue
        findings["unrecorded"].append({
            "type": "task", "id": ident,
            "owner": str(rec.get("owner") or "-"), "task": ident,
            "suggestion": f"python3 scripts/crew-task.py kind {ident} <task-kind>",
        })
    for station in stations:
        if station["taskKind"] or station["role"] == "helm":
            continue
        findings["unrecorded"].append({
            "type": "station", "id": station["agent"],
            "owner": station["owner"], "task": station["task"] or "-",
            "suggestion": "dispatch start --task-kind <kind> 重建工位或补录 registry",
        })
    findings["same_class"] = _same_class_groups(open_tasks, stations)
    findings["station_reuse"] = _station_reuse_findings(stations)
    findings["review_round"] = _review_round_findings(open_tasks)
    cleanup, similar = _similar_root_findings(open_tasks, cfg["simpleKinds"])
    findings["cleanup_root"] = cleanup
    findings["similar_roots"] = similar
    return findings


def has_findings(findings: dict) -> bool:
    return any(bool(value) for value in findings.values())


def summary(findings: dict) -> str:
    return (f"待补录 {len(findings['unrecorded'])}；"
            f"同类多工位 {len(findings['same_class'])}；"
            f"同角色多工位 {len(findings['station_reuse'])}；"
            f"轮次新开 {len(findings['review_round'])}；"
            f"清理独立根 {len(findings['cleanup_root'])}；"
            f"相似重复根 {len(findings['similar_roots'])}")


def lint_lines(findings: dict) -> list[str]:
    """「工位/任务/父任务/建议动作」清单（doctor/preflight/crew-lint 共用）。"""
    lines: list[str] = []
    for item in findings["unrecorded"]:
        lines.append(
            f"- [{item['type']}] {item['id']} 父任务={item['task']} "
            f"owner={item['owner']} 缺 task_kind；建议：{item['suggestion']}")
    for item in findings["same_class"]:
        members = "、".join(
            f"{member['task']}（{member['owner']}）" for member in item["members"])
        lines.append(
            f"- [同 flow 同类] flow={item['flow']} kind={item['kind']} "
            f"工位/任务={members}；建议：{item['suggestion']}")
    for item in findings["station_reuse"]:
        members = "、".join(
            f"{member['agent']}（{member['task'] or '-'}）"
            for member in item["members"])
        lines.append(
            f"- [同 flow 同角色] flow={item['flow']} role={item['role']} "
            f"工位={members}；建议：{item['suggestion']}")
    for item in findings["review_round"]:
        lines.append(
            f"- [轮次新开] {item['task']} R{item['round']} "
            f"父任务={','.join(item['siblings'])}；建议：{item['suggestion']}")
    for key, label in (("cleanup_root", "清理独立根"),
                       ("similar_roots", "相似重复根")):
        for item in findings[key]:
            parents = " / ".join(item["parents"])
            members = "、".join(member["task"] for member in item["members"])
            lines.append(
                f"- [{label}] {members} 父任务={parents} "
                f"相似度={item['ratio']}；建议：{item['suggestion']}")
    return lines


def missing_kind_message(cfg: dict) -> str:
    kinds = "/".join(cfg.get("kinds") or [])
    return (
        f"同类单工位护栏：新建工位/新任务必须声明事项类别 task_kind"
        f"（{kinds}）。命令：dispatch.py start ... --task-kind <kind>；"
        f"已有任务补录：python3 scripts/crew-task.py kind <T-ID> <kind>"
        "（配置 taskClassGuard.requireTaskKind=true，T237；helm 启动豁免此门）。")


def block_message(kind: str, entries: list[dict], cfg: dict,
                  *, capacity_warn: bool = False) -> str:
    """同类新建拒建文案：列已有工位/任务，给 reuse/prompt 与逃生口。"""
    lines = []
    if capacity_warn:
        lines.append(
            f"容量告警：活跃工位已达 warn，task_kind={kind}（简单同类）"
            "新建一律先复用/回收，不新增工位。")
    else:
        lines.append(
            f"同类单工位护栏：task_kind={kind}（简单同类）本仓已有 active "
            "工位/任务，禁止再开同类新工位：")
    for item in entries[:8]:
        lines.append(
            f"  - agent={item['agent']} task={item['task'] or '-'} "
            f"owner={item['owner'] or '-'} 来源={item['source']}")
    first = entries[0] if entries else {"task": "<T-ID>", "owner": "<owner>"}
    lines.append(
        f"复用查询：python3 scripts/dispatch.py reuse --task "
        f"{first['task'] or '<T-ID>'} --task-kind {kind}")
    lines.append(
        f"派活复用：python3 scripts/dispatch.py prompt --agent "
        f"{first['owner'] or '<owner>'} --message-file <工单文件> --task "
        f"{first['task'] or '<T-ID>'}")
    lines.append(
        "确需并行：--force --reason \"<≥10 字理由>\"（helm/firstmate/手工 CLI"
        "或 taskClassGuard.forceActors；3 次/小时，留痕）。")
    return "\n".join(lines)


def registry_entry(task_kind: str, task: str | None, owner: str,
                   role: str) -> dict:
    """start 写 registry 的统一字段（避免 dispatch 里重复拼装）。"""
    return {"task": task or "", "taskKind": normalize_kind(task_kind),
            "owner": owner, "role": role}
