"""crew_cli.receipts.store（T271 迁自 scripts/crew-msg.py）。"""

from __future__ import annotations

import json
import os
import sys
import urllib.parse
from pathlib import Path

from ...core import util as crew_util
from .. import gate as receipt_gate
from .. import protocol as crew_protocol
from .common import (
    CURSOR_FILENAME,
    CURSOR_LOCK_FILENAME,
    CURSOR_VERSION,
    RECEIPT_FIELDS,
    RECEIPT_MAX_BYTES,
    ROUTE_COMMON_KEYS,
    ROUTE_KEYS_BY_RUNTIME,
    SENDER_RUNTIMES,
    STATUSES,
    CrewMsgError,
    RegistryError,
    inbox_dir,
    make_receipt_id,
    registry_path,
    utc_now,
    validate_receipt_id,
)


def _optional_report_fields(
    decisions_needed: list[str] | None,
    phase: str,
    missing: list[str] | None,
    status: str,
) -> list[str]:
    # 2.2.34/工单10：可选上报字段（旧回执无该字段同样可读；缺失不报错）。
    if decisions_needed is not None:
        if not isinstance(decisions_needed, list) or any(
                not isinstance(item, str) for item in decisions_needed):
            raise CrewMsgError(
                f"--decisions-needed 须为字符串数组，收到: {decisions_needed!r}")
    if not isinstance(phase, str):
        raise CrewMsgError(f"--phase 须为字符串，收到: {phase!r}")
    # S8：blocked 回执必须写「缺什么」（事实/授权/数据/环境）；旧回执无该字段仍可读。
    missing_items = list(missing or [])
    if any(not isinstance(item, str) or not item.strip() for item in missing_items):
        raise CrewMsgError(f"--missing 须为非空字符串数组，收到: {missing!r}")
    if status == "blocked" and not missing_items:
        raise CrewMsgError(
            "status=blocked 必须用 --missing 写明缺什么（事实/授权/数据/环境）；"
            "未排查清楚的「不可行」不算 blocked 回执")
    return missing_items


def _validate_triage_list(flag: str, values: list[str] | None) -> list[str]:
    """T340：--out-of-scope/--needs-triage 非空字符串数组；非法拒绝不落文件。"""
    if values is None:
        return []
    if not isinstance(values, list) or any(
            not isinstance(item, str) or not item.strip() for item in values):
        raise CrewMsgError(f"--{flag} 须为非空字符串数组，收到: {values!r}")
    return [item.strip() for item in values]


def build_receipt(  # noqa: PLR0913
    *,
    from_: str,
    runtime: str,
    task: str,
    status: str,
    summary: str,
    commit: str = "",
    worktree: str = "",
    branch: str = "",
    changed_files: list[str] | None = None,  # 旧回执/夹具兼容；新流程不写
    evidence: list[str] | None = None,
    work_slot: str = "",
    findings: list[str] | None = None,
    receipt_id: str | None = None,
    ts: str | None = None,
    handoff_read_bytes: int | None = None,
    to: str = "",
    decisions_needed: list[str] | None = None,
    phase: str = "",
    missing: list[str] | None = None,
    task_refs: list[str] | None = None,
    completion: str | None = None,
    remaining: list[str] | None = None,
    kind: str | None = None,
    review_commit: str = "",
    change_type: str = "",
    evidence_type: str = "",
    evidence_level: str = "",
    out_of_scope: list[str] | None = None,
    needs_triage: list[str] | None = None,
) -> dict:
    if runtime not in SENDER_RUNTIMES:
        raise CrewMsgError(f"未知 runtime: {runtime!r}（可选: {', '.join(SENDER_RUNTIMES)}）")
    if status not in STATUSES:
        raise CrewMsgError(f"未知 status: {status!r}（可选: {', '.join(STATUSES)}）")
    for field, value in (("from", from_), ("task", task), ("summary", summary)):
        if not isinstance(value, str) or not value.strip():
            raise CrewMsgError(f"--{field} 不能为空")
    _validate_handoff_read_bytes(handoff_read_bytes)
    rid = receipt_id or make_receipt_id(from_)
    validate_receipt_id(rid)
    missing_items = _optional_report_fields(decisions_needed, phase, missing, status)
    triage_fields = {
        "out_of_scope": _validate_triage_list("out-of-scope", out_of_scope),
        "needs_triage": _validate_triage_list("needs-triage", needs_triage)}
    receipt = {
        "receipt_id": rid,
        "from": from_,
        "runtime": runtime,
        "task": task,
        "status": status,
        "commit": commit,
        "evidence": list(evidence or []),
        "work_slot": work_slot,
        "findings": list(findings or []),
        "summary": summary,
        "ts": ts or utc_now(),
    }
    _attach_optional_receipt_fields(receipt, {
        "worktree": worktree, "branch": branch,
        "changed_files": changed_files, "to": to,
        "handoff_read_bytes": handoff_read_bytes,
        "decisions_needed": decisions_needed, "phase": phase,
        "missing_items": missing_items, "review_commit": review_commit,
        **triage_fields})
    _attach_gate_fields(receipt, task_refs, completion, remaining, kind,
                        change_type, evidence_type, evidence_level)
    return receipt


def _validate_handoff_read_bytes(value: int | None) -> None:
    """S6：可选字段，非负 int；bool 是 int 子类需显式排除；非法即拒绝、不落文件。"""
    if value is not None and (
        isinstance(value, bool) or not isinstance(value, int) or value < 0
    ):
        raise CrewMsgError(
            f"--handoff-read-bytes 须为非负整数，收到: {value!r}")


def _attach_optional_receipt_fields(receipt: dict, fields: dict) -> None:
    """可选字段落盘：worktree/branch、兼容 changed_files、to/派生字段/评审对象。"""
    for key in ("worktree", "branch", "to", "phase", "review_commit"):
        value = fields.get(key)
        if isinstance(value, str) and value.strip():
            receipt[key] = value.strip()
    if fields.get("changed_files") is not None:
        receipt["changed_files"] = list(fields["changed_files"])
    if fields.get("handoff_read_bytes") is not None:
        receipt["handoff_read_bytes"] = fields["handoff_read_bytes"]
    if fields.get("decisions_needed") is not None:
        receipt["decisions_needed"] = list(fields["decisions_needed"])
    if fields.get("missing_items"):
        receipt["missing"] = fields["missing_items"]
    for key in ("out_of_scope", "needs_triage"):
        if fields.get(key):
            receipt[key] = list(fields[key])


def _attach_gate_fields(receipt: dict, task_refs, completion, remaining,  # noqa: PLR0913
                        kind, change_type="", evidence_type="",
                        evidence_level="") -> None:
    """闸门新字段（W3：只解析留存，校验结果由 receipt_gate 记录；旧回执可不带）。"""
    if task_refs is not None:
        receipt["task_refs"] = (
            receipt_gate.parse_refs(task_refs) if receipt_gate is not None
            else list(task_refs))
    if completion is not None:
        receipt["completion"] = completion
    if remaining:
        receipt["remaining"] = list(remaining)
    if kind is not None:
        receipt["kind"] = kind
    # T171：kind=work 的改动类型/证据类型/证据层级（缺省不写 = legacy）。
    for name, value in (("change_type", change_type),
                        ("evidence_type", evidence_type),
                        ("evidence_level", evidence_level)):
        if isinstance(value, str) and value.strip():
            receipt[name] = value.strip()


def _apply_task_protocol(receipt: dict, crew_dir: Path, root: Path) -> None:
    """W2-3：派生后校验；receiptGate.mode=enforce 时硬拒，否则 warn。

    `legacy` 仅派生、不得写入新回执；receipt_id 幂等由 write_receipt 负责，
    这里不做内容去重。错误信息固定给一行可执行修复，不靠 warning 提醒格式。
    """
    if str(receipt.get("evidence_type") or "") == "legacy":
        raise CrewMsgError("evidence_type=legacy 仅用于存量派生，新回执不得标 legacy")
    kind = crew_protocol.receipt_kind(receipt)
    if kind == "review" and not str(receipt.get("phase") or "").strip():
        target, _ = crew_protocol.normalize_task(str(receipt.get("task") or ""))
        reviewer = str(receipt.get("from") or "").strip()
        count = 0
        for data in list_receipts(crew_dir):
            peer_id, _ = crew_protocol.normalize_task(str(data.get("task") or ""))
            if (peer_id == target and crew_protocol.receipt_kind(data) == "review"
                    and str(data.get("status") or "").lower() == "done"
                    and str(data.get("from") or "").strip() == reviewer):
                count += 1
        receipt["phase"] = f"R{count + 1}"
    issues = crew_protocol.compliance_issues(receipt, root=root)
    if not issues:
        return
    message = "回执任务协议校验：" + "；".join(issues)
    fix = _receipt_fix_hint(issues, str(receipt.get("status") or ""))
    mode = "enforce"
    if receipt_gate is not None:
        try:
            mode = str(receipt_gate.load_gate_config(root).get("mode") or "enforce")
        except Exception:  # noqa: BLE001  配置不可读按默认 enforce 处理
            mode = "enforce"
    if mode == "enforce":
        raise CrewMsgError(f"{message}。修复：{fix}")
    print(f"warning: {message}；修复：{fix}（mode=warn，仅告警）", file=sys.stderr)


def _receipt_fix_hint(issues: list[str], status: str = "") -> str:
    """按缺失字段给一行可执行修复示例（优先级：task→completion→reason→evidence）。"""
    joined = " ".join(issues)
    if "task_id" in joined:
        return "--task T123 或 --ticket <工单路径>"
    if "completion" in joined:
        return "--completion complete（或 --completion partial --remaining <项>）"
    if "reason" in joined:
        if str(status or "").strip().lower() == "captain":
            return "--reason need:decision（captain 缺省自动派生）"
        return "--missing <缺什么>（或 --reason dependency:<id>）"
    if "evidence" in joined:
        return "--evidence \"cmd:<命令>\" 或 \"file:<路径>\""
    return "--task T123 --evidence \"cmd:<命令>\""


def validate_receipt(receipt: dict) -> None:
    if not isinstance(receipt, dict):
        raise CrewMsgError("回执必须是 JSON 对象")
    missing = [field for field in RECEIPT_FIELDS if field not in receipt]
    if missing:
        raise CrewMsgError(f"回执缺少字段: {', '.join(missing)}")
    validate_receipt_id(receipt["receipt_id"])
    if receipt["status"] not in STATUSES:
        raise CrewMsgError(f"回执 status 非法: {receipt['status']!r}")


def receipt_size_bytes(receipt: dict) -> int:
    """回执按落盘格式（indent=2 + 末尾换行）计算 UTF-8 字节数（T191）。"""
    text = json.dumps(receipt, ensure_ascii=False, indent=2) + "\n"
    return len(text.encode("utf-8"))


def _receipt_field_bytes(receipt: dict) -> str:
    """超限提示用：列出主要字段（含闸门 gate）的 JSON 字节占用。"""
    parts = []
    for key in ("summary", "findings", "evidence",
                "missing", "remaining", "out_of_scope", "needs_triage", "gate"):
        value = receipt.get(key)
        if value is None:
            continue
        text = value if isinstance(value, str) else json.dumps(
            value, ensure_ascii=False)
        parts.append(f"{key}={len(text.encode('utf-8'))}")
    return " ".join(parts)


def _enforce_receipt_size(receipt: dict) -> None:
    """T191：单条回执 >4096 字节即拒收，给出可执行精简建议。"""
    size = receipt_size_bytes(receipt)
    if size <= RECEIPT_MAX_BYTES:
        return
    raise CrewMsgError(
        f"回执体积 {size} 字节 > 上限 {RECEIPT_MAX_BYTES} 字节（T191），未写入。\n"
        "精简：summary 只写结论/下一步；长文与命令原始输出放报告"
        "文件，evidence 用 report:<path> / commit:<sha> 指针；提交定位只写 "
        "commit（可选 worktree/branch）。\n"
        f"字段占用（字节）：{_receipt_field_bytes(receipt)}")


def atomic_write_json(path: Path, data: dict) -> None:
    crew_util.atomic_write_json(path, data)


def read_receipt(crew_dir: Path, receipt_id: str) -> dict:
    validate_receipt_id(receipt_id)
    path = inbox_dir(crew_dir) / f"{receipt_id}.json"
    if not path.exists():
        raise CrewMsgError(f"回执不存在: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CrewMsgError(f"回执不是合法 JSON: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise CrewMsgError(f"回执不是 JSON 对象: {path}")
    return data


def list_receipts(crew_dir: Path, status: str | None = None) -> list[dict]:
    folder = inbox_dir(crew_dir)
    if not folder.is_dir():
        return []
    receipts: list[dict] = []
    for path in sorted(folder.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("不是 JSON 对象")
            data.setdefault("receipt_id", path.stem)
        except (OSError, ValueError) as exc:
            data = {"receipt_id": path.stem, "status": "invalid", "error": str(exc)}
        if status and data.get("status") != status:
            continue
        receipts.append(data)
    receipts.sort(key=lambda item: (str(item.get("ts", "")), str(item.get("receipt_id", ""))))
    return receipts


def inbox_receipt_index(crew_dir: Path) -> tuple[dict[str, str], dict[str, str],
                                                 list[str]]:
    """inbox 两键索引（FB-051）：stem 表与内容 id 表分表返回。

    返回 (content_map, stem_map, conflicts)：
    - content_map：{内容 receipt_id → 自身}（canonical 键，--unread 过滤键同源）；
    - stem_map：{文件名 stem → 内容 receipt_id}；
    - conflicts：键碰撞告警（4b①：某文件 stem 恰是另一文件内容 id 且 canonical
      不同——旧单值 dict 后写覆盖先写会标错对象，分表后内容 id 优先解析，
      冲突进 warning 提示）。

    损坏文件按 stem 兜底（与 list_receipts 的退化口径相同）。
    """
    folder = inbox_dir(crew_dir)
    content_map: dict[str, str] = {}
    stem_map: dict[str, str] = {}
    conflicts: list[str] = []
    if not folder.is_dir():
        return content_map, stem_map, conflicts
    for path in sorted(folder.glob("*.json")):
        receipt_id = path.stem
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and str(data.get("receipt_id") or "").strip():
                receipt_id = str(data["receipt_id"]).strip()
        except (OSError, ValueError):
            pass
        if path.stem in content_map and content_map[path.stem] != receipt_id:
            conflicts.append(
                f"键 {path.stem} 同时是内容 id（canonical "
                f"{content_map[path.stem]}）与文件 {path.stem}.json 的 stem"
                f"（内容 {receipt_id}）；按内容 id 优先解析")
        stem_map[path.stem] = receipt_id
        content_map[receipt_id] = receipt_id
    return content_map, stem_map, conflicts


def read_cursor_path(crew_dir: Path) -> Path:
    return Path(crew_dir) / CURSOR_FILENAME


def load_read_cursor(crew_dir: Path) -> tuple[dict[str, str], str | None]:
    """已读游标 → {receipt_id: 标记时间}；缺失/损坏/不可读一律 fail-safe。

    返回 (read_map, warning)。游标只是读取便利、不是真源：损坏或不可读时按
    「全量未读」处理并返回诊断（宁可重复列，不误漏读），不崩、不阻塞 ls。
    保留既有 id 的历史标记时间，供 mark_receipts_read 增量补键（S3）。
    """
    path = read_cursor_path(crew_dir)
    if not path.exists():
        if Path(crew_dir).is_dir() and not os.access(crew_dir, os.W_OK):
            return {}, (
                f"已读游标目录不可写（{crew_dir}）：--unread 退化为全量列出，"
                "可能重复显示已读回执；修复权限后可重新标记"
            )
        return {}, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, f"已读游标损坏或不可读（{path}）：{exc}；--unread 按全量未读处理"
    read = data.get("read") if isinstance(data, dict) else None
    if not isinstance(read, dict):
        return {}, f"已读游标格式非法（{path}）：缺 read 对象；--unread 按全量未读处理"
    return {str(key): str(value) for key, value in read.items()}, None


def mark_receipts_read(crew_dir: Path, receipt_ids: list[str],  # noqa: C901
                       skip_missing: bool = False) -> dict:
    """把 receipt_id 标记为已读；只写游标，不改回执文件与状态（R1 文件仍为真源）。

    显式 id 中两键（文件名 stem / 内容 receipt_id）都不存在的回执时整体拒绝、
    不标任何一条。`skip_missing=True`（`ls --mark-read --all`）时跳过两键均未
    命中的条目，跳过项计入返回值 skipped，不整体失败（FB-051 后仅理论兜底：
    --all 的 id 来自 list_receipts，正常全部命中）。任一键命中即按 canonical
    （内容 receipt_id）标记，游标键与 `--unread` 过滤键一致，带时间戳前缀
    文件名的回执不再永久未读（FB-051）。游标损坏时按空游标重建并在返回值
    warning 中说明。重写游标时保留既有 id 的历史标记时间，只补新增键（S3）。
    flock 串行化读改写，tmp+rename 原子替换（P2/P3）。
    """
    crew = Path(crew_dir)
    ids = list(dict.fromkeys(receipt_ids))
    for receipt_id in ids:
        validate_receipt_id(receipt_id)
    # FB-051：stem 与内容 receipt_id 任一命中即可标读；游标写 canonical 内容 id。
    # 4b①：content_map 优先解析（stem 碰撞时不标错对象），冲突进 warning。
    content_map, stem_map, conflicts = inbox_receipt_index(crew)

    def _lookup(rid: str) -> str | None:
        if rid in content_map:
            return content_map[rid]
        return stem_map.get(rid)

    missing = [rid for rid in ids if _lookup(rid) is None]
    skipped: list[str] = []
    if missing:
        if not skip_missing:
            raise CrewMsgError("回执不存在，未标记任何回执: " + ", ".join(missing))
        skipped = missing
        missing_set = set(missing)
        ids = [rid for rid in ids if rid not in missing_set]
        if not ids:
            return {
                "marked": [], "already_read": [], "skipped": skipped,
                "cursor": str(read_cursor_path(crew)), "warning": None,
            }
    cursor = read_cursor_path(crew)
    result: dict = {"marked": [], "already_read": [], "skipped": skipped,
                    "cursor": str(cursor),
                    "warning": "；".join(conflicts) if conflicts else None}
    if not ids:
        return result
    canonical = {rid: _lookup(rid) for rid in ids}
    marked_ids = list(dict.fromkeys(canonical.values()))
    crew.mkdir(parents=True, exist_ok=True)
    try:
        with crew_util.file_lock(crew / CURSOR_LOCK_FILENAME):
            current, warning = load_read_cursor(crew)
            if warning:
                # 游标诊断不覆盖键冲突告警（4b①）；两者都非空时拼接。
                result["warning"] = (
                    f"{result['warning']}；{warning}"
                    if result.get("warning") else warning)
            result["marked"] = [rid for rid in marked_ids if rid not in current]
            result["already_read"] = [rid for rid in marked_ids if rid in current]
            if result["marked"]:
                now = utc_now()
                for receipt_id in result["marked"]:
                    current.setdefault(receipt_id, now)
                atomic_write_json(
                    cursor,
                    {
                        "version": CURSOR_VERSION,
                        "read": {rid: current[rid] for rid in sorted(current)},
                    },
                )
    except OSError as exc:
        raise CrewMsgError(
            f"已读游标不可写（{cursor}）：{exc}；本次未标记任何回执"
        ) from exc
    return result


def _route_error(path: Path, errors: list[str]) -> RegistryError:
    return RegistryError(f"注册表不合法（{path}）: " + "；".join(errors))


def validate_registry(data: dict, path: Path | None = None) -> None:  # noqa: C901, PLR0912
    where = path or Path("registry.json")
    if not isinstance(data, dict):
        raise _route_error(where, ["顶层必须是 JSON 对象"])
    errors: list[str] = []
    extra_top = sorted(set(data) - {"version", "routes"})
    if extra_top:
        errors.append(f"未知顶层字段: {', '.join(extra_top)}")
    if "version" in data and data["version"] != 1:
        errors.append(f"不支持 version={data['version']!r}（期望 1）")
    routes = data.get("routes")
    if not isinstance(routes, dict):
        errors.append("routes 必须是对象")
        routes = {}
    for name, route in routes.items():
        prefix = f'路由 "{name}"'
        if not isinstance(name, str) or not name.strip():
            errors.append("路由名必须是非空字符串")
            continue
        if not isinstance(route, dict):
            errors.append(f"{prefix} 必须是对象")
            continue
        runtime = route.get("runtime")
        if runtime not in ROUTE_KEYS_BY_RUNTIME:
            errors.append(
                f"{prefix} 的 runtime={runtime!r} 不支持"
                f"（可选: {', '.join(ROUTE_KEYS_BY_RUNTIME)}）"
            )
            continue
        allowed = ROUTE_COMMON_KEYS | ROUTE_KEYS_BY_RUNTIME[runtime]
        extra = sorted(set(route) - allowed)
        if extra:
            errors.append(f"{prefix} 含未知字段: {', '.join(extra)}")
        plan = route.get("plan")
        if plan is not None and (not isinstance(plan, str) or not plan.strip()):
            errors.append(f"{prefix} 的 plan 必须是非空字符串")
        if runtime == "codex":
            if not any(
                isinstance(route.get(field), str) and route.get(field, "").strip()
                for field in ("thread", "socket")
            ):
                errors.append(f"{prefix} 至少需要 thread 或 socket")
            for field in ("thread", "socket"):
                if field in route and (
                    not isinstance(route[field], str) or not route[field].strip()
                ):
                    errors.append(f"{prefix} 的 {field} 必须是非空字符串")
        else:
            for field in ROUTE_KEYS_BY_RUNTIME[runtime]:
                value = route.get(field)
                if not isinstance(value, str) or not value.strip():
                    errors.append(f"{prefix} 缺少非空字段 {field}")
        if runtime == "opencode":
            server = route.get("server")
            if isinstance(server, str) and server.strip():
                parsed = urllib.parse.urlsplit(server)
                if parsed.scheme not in ("http", "https") or not parsed.netloc:
                    errors.append(f"{prefix} 的 server 必须是 http(s) URL")
    if errors:
        raise _route_error(where, errors)


def load_registry(crew_dir: Path) -> dict:
    path = registry_path(crew_dir)
    if not path.exists():
        return {"version": 1, "routes": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RegistryError(f"注册表不是合法 JSON: {path}: {exc}") from exc
    validate_registry(data, path)
    return data


def _project_root_from_crew(crew_dir: Path) -> Path:
    """`<git-common-dir>/crew` / `<root>/.crew/runtime` → 主仓根；`<root>/.crew` → root。"""
    path = Path(crew_dir)
    if path.name == "runtime" and path.parent.name == ".crew":
        return path.parent.parent
    parent = path.parent
    return parent.parent if parent.name == ".git" else parent


def _helm_target_names(crew_dir: Path) -> set[str]:
    """总舵名集合：配置 `helm.agentName` + dispatch 注册表 role=helm。"""
    names: set[str] = set()
    root = _project_root_from_crew(crew_dir)
    try:
        cfg_path = root / ".crew" / "orchestration.json"
        if not cfg_path.is_file():
            cfg_path = root / ".planning" / "orchestration.json"
        config = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        config = {}
    helm = config.get("helm") if isinstance(config, dict) else None
    name = str((helm or {}).get("agentName") or "").strip()
    if name:
        names.add(name)
    try:
        registry = json.loads((Path(crew_dir) / "dispatch-agents.json")
                              .read_text(encoding="utf-8"))
    except (OSError, ValueError):
        registry = {}
    if isinstance(registry, dict):
        for key, info in registry.items():
            if (isinstance(info, dict)
                    and str(info.get("role") or "").strip().lower() == "helm"):
                names.add(str(key))
    return names


def _is_helm_target(crew_dir: Path, to: str) -> bool:
    """收件方是否总舵（P0-1：done 闸门对总舵豁免）。"""
    name = str(to or "").strip()
    return bool(name) and name in _helm_target_names(crew_dir)
