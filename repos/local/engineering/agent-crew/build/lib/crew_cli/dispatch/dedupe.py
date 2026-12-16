#!/usr/bin/env python3
"""派单台账与查重（T235）：发送方单点判重真源。

台账 `<crew-dir>/dispatch-ledger.jsonl` append-only；查重与 `intent` 预留在同一把
`dispatch-ledger.lock` 内完成（检查即预留），投递后追加 `delivered`，失败追加
`failed`。状态：intent / delivered / failed / superseded / done / blocked / expired。

约定：
- 源正文归一化在角色装饰之前完成（去 CLAIM/回执行/读取预算行，统一换行/空白）；
- 身份重复（dedupe_key / task_norm 相同）与精确内容重复（归一化 SHA-256 相同）
  跨 target 默认 block；同 target 同内容视为幂等 skip；同 target 新正文为续派放行；
- 近似重复只 warn（3-gram Jaccard 或 SimHash 汉明，长期启发式）；
- broadcast 自带一对多语义，不做身份/精确 block，只做同文短窗口告警。

本模块同时保留 T176 的 `done_tasks` / `queue_item_is_done`（队列 flush 完成判定）。
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from ..core import util as crew_util  # noqa: E402

LEDGER_NAME = "dispatch-ledger.jsonl"
LOCK_NAME = "dispatch-ledger.lock"
# T238/P0-1：intent → queued（入队未消费）/ consumed（已注入）→ delivered
# （兼容旧值）；queued 超过 queueGraceSeconds 允许同文重投（attempts 留痕）。
ACTIVE_STATUSES = frozenset({"intent", "queued", "consumed", "delivered"})
TERMINAL_STATUSES = frozenset({"failed", "superseded", "expired", "done", "blocked"})

# 角色自动追加的装饰行（与 crew dispatch 常量同口径，避免反向 import 循环）。
_DECORATION_RES = (
    re.compile(r"^写项目文件前先 `python3 scripts/crew-ticket\.py claim"),
    # 2.2.109/P0：claim 提示压缩后的新形态
    re.compile(r"^写前 `crew-ticket\.py claim"),
    re.compile(r"^完成后按角色规则回执（R2）。$"),
    re.compile(r"^【读取预算】"),
    re.compile(r"^读取预算[ \t]*[:：]"),
)
SHINGLE_LIMIT = 1000
LEDGER_SCAN_LIMIT = 2000
FORCE_REASON_MESSAGE = (
    "派单已拦（force-reason）：`--force` 必须同时带 `--reason`。")

DEFAULT_DEDUPE = {
    "mode": "enforce",
    "exactBlock": True,
    "nearDuplicate": "warn",
    "nearJaccard": 0.90,
    "nearHamming": 3,
    "taskWindowMinutes": 1440,
    "digestWindowMinutes": 60,
    "intentTtlMinutes": 10,
    "queueGraceSeconds": 60,
    "requireDedupeKey": True,
    "requireTaskOwner": True,
    "maxSupersedesPerHour": 3,
}


def parse_ts(value: object) -> float | None:
    """ISO 时间（容忍 Z 结尾与无时区）→ epoch 秒；无法解析返回 None。"""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.timestamp()


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).isoformat().replace(
        "+00:00", "Z")


# —— 源正文归一化与内容摘要 ——

def normalize_source(text: str) -> str:
    """去角色装饰行、统一换行、去行尾空白、折叠连续空行。"""
    text = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    kept: list[str] = []
    for line in text.split("\n"):
        stripped = line.rstrip()
        if any(pattern.search(stripped) for pattern in _DECORATION_RES):
            continue
        kept.append(stripped)
    out: list[str] = []
    blank_before = False
    for line in kept:
        blank = not line.strip()
        if blank and blank_before:
            continue
        out.append(line)
        blank_before = blank
    return "\n".join(out).strip()


def content_sha256(text: str) -> str:
    """归一化源正文的 SHA-256（调用方传入原始或已归一化文本均可）。"""
    normalized = normalize_source(text)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _shingles(normalized: str) -> set[str]:
    if not normalized:
        return set()
    if len(normalized) <= 3:
        return {normalized}
    return {normalized[i:i + 3] for i in range(len(normalized) - 2)}


def _sample(values: list[str], limit: int = SHINGLE_LIMIT) -> list[str]:
    if len(values) <= limit:
        return values
    step = len(values) / float(limit)
    return [values[int(i * step)] for i in range(limit)]


def jaccard(left: set[str], right: set[str]) -> float:
    if not left and not right:
        return 1.0
    union = left | right
    return len(left & right) / float(len(union)) if union else 0.0


def simhash(normalized: str, bits: int = 64) -> int:
    tokens = _shingles(normalized)
    if not tokens:
        return 0
    weights = [0] * bits
    for token in tokens:
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        value = int.from_bytes(digest, "big")
        for bit in range(bits):
            weights[bit] += 1 if (value >> bit) & 1 else -1
    result = 0
    for bit in range(bits):
        if weights[bit] > 0:
            result |= 1 << bit
    return result


def hamming(left: int, right: int) -> int:
    return (left ^ right).bit_count()


# —— 台账读写 ——

def ledger_path(crew_dir: Path) -> Path:
    return Path(crew_dir) / LEDGER_NAME


def _load_rows(path: Path) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows: list[dict] = []
    for line in lines[-LEDGER_SCAN_LIMIT:]:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _append_row(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        handle.flush()


def _append_locked(path: Path, lock_path: Path, row: dict) -> None:
    with crew_util.file_lock(lock_path):
        _append_row(path, row)


def effective_rows(rows: list[dict], now: float,
                   intent_ttl_minutes: float = 10.0) -> list[dict]:
    """按 dispatch_id 合并最新状态；超 TTL 的 intent 视为 expired。"""
    merged: dict[str, dict] = {}
    for row in rows:
        ident = str(row.get("dispatch_id") or "")
        if not ident:
            continue
        if ident not in merged:
            merged[ident] = dict(row)
        else:
            merged[ident]["status"] = row.get("status") or merged[ident].get("status")
            # T238：时间戳随最新状态推进（queued 宽限从入队算，重投 intent 重置）
            merged[ident]["ts"] = row.get("ts") or merged[ident].get("ts")
    out: list[dict] = []
    ttl = max(1.0, float(intent_ttl_minutes)) * 60
    for row in merged.values():
        stamp = parse_ts(row.get("ts"))
        if stamp is None:
            continue
        status = str(row.get("status") or "intent")
        if status == "intent" and now - stamp > ttl:
            status = "expired"
        row["status"] = status
        row["_epoch"] = stamp
        out.append(row)
    return out


def dispatch_id_for(project: str, sender: str, kind: str, key: str,  # noqa: PLR0913
                    content_sha256: str, target: str) -> str:
    material = "\x1f".join([project, sender, kind, key, content_sha256, target])
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]


def mark(crew_dir: Path, dispatch_id: str, status: str, *,
         reason: str = "") -> None:
    """追加状态行（不改旧行）；重复 mark 幂等由调用方保证。"""
    if (not isinstance(dispatch_id, str) or not dispatch_id
            or status not in (ACTIVE_STATUSES | TERMINAL_STATUSES)):
        return
    row = {"dispatch_id": dispatch_id, "status": status, "ts": _iso(time.time())}
    if reason:
        row["reason"] = reason
    try:
        _append_locked(ledger_path(crew_dir), Path(crew_dir) / LOCK_NAME, row)
    except OSError:
        # 台账写失败不阻断已完成的投递；下次查重按缺行处理（fail-open）。
        return


def status_of(crew_dir: Path, dispatch_id: str) -> str | None:
    for row in effective_rows(_load_rows(ledger_path(crew_dir)), time.time()):
        if row.get("dispatch_id") == dispatch_id:
            return str(row.get("status") or "")
    return None


# —— 判定 ——

@dataclass
class Decision:
    action: str = "ok"          # ok | warn | skip | block
    code: str = ""
    message: str = ""
    dispatch_id: str = ""
    warnings: list[str] = field(default_factory=list)
    holder: dict | None = None
    superseded_owner: str = ""
    superseded_task: str = ""
    status: str = "intent"


def _cfg(config: dict | None) -> dict:
    merged = dict(DEFAULT_DEDUPE)
    if isinstance(config, dict):
        merged.update({k: v for k, v in config.items() if v is not None})
    return merged


def _block_message(code: str, holder: dict, target: str,
                   key: str) -> str:
    """固定三段：谁已持有 / 为何判重 / 如何放行。"""
    owner = str(holder.get("target") or "?")
    task = str(holder.get("task") or holder.get("dedupe_key") or key or "—")
    ident = str(holder.get("dispatch_id") or "—")
    if code == "identity":
        why = f"task/去重键 {task} 已由 {owner} 持有（dispatch {ident}）"
        how = ("续派请在正文追加新内容后重发；改派用 "
               f"`--supersedes {ident}`；确需多目标用 "
               "`--allow-multi-target --reason <理由>`")
    elif code == "exact":
        why = f"同一源正文已派给 {owner}（dispatch {ident}）"
        how = ("确需多目标用 `--allow-multi-target --reason <理由>`；"
               "广播用 `--kind broadcast`")
    elif code == "owner":
        why = f"任务 {task} 的 running owner 是 {owner}，不是 {target}"
        how = (f"转交用 `crew-task start {task} --owner {target} --reassign "
               f"--from {owner}` 后 `--supersedes {ident}`")
    elif code == "resource":
        why = f"文件已被 {owner} 占用（{holder.get('files')}）"
        how = "让旧 owner release 后再发，或换不冲突的文件范围"
    else:
        why = f"命中 {code}（持有者 {owner}）"
        how = "确需重发用 `--force --reason <理由>`"
    return f"派单已拦（{code}）：{why}。放行方式：{how}。"


def _find_owner_conflict(root: Path | None, task: str,
                         target: str) -> dict | None:
    if root is None or not task:
        return None
    try:
        from ..core import protocol as protocol
        events = protocol.read_events(protocol.crew_root(Path(root)))
        tasks = protocol.derive_state(events)["tasks"]
        rec = tasks.get(task)
        if rec is None:
            # 台账 task 可能已归一化（去轮次后缀/小写），按归一化键再匹配一次。
            wanted = _normalize_task(task)
            rec = next((value for key, value in tasks.items()
                        if _normalize_task(key) == wanted), None)
        rec = rec or {}
    except Exception:  # noqa: BLE001 - 任务系统不可读不阻断派单
        return None
    if str(rec.get("state") or "") == "running":
        owner = str(rec.get("owner") or "").strip()
        if owner and owner != target:
            return {"target": owner, "task": task, "dispatch_id": "task-system"}
    return None


def _occupancy_conflicts(root: Path | None, files, target: str) -> list[dict]:
    if root is None or not files:
        return []
    path = Path(root) / ".crew" / "runtime" / "occupancy.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    mapping = data.get("files") if isinstance(data, dict) else None
    if not isinstance(mapping, dict):
        mapping = data if isinstance(data, dict) else {}
    hits = []
    for name in files:
        holder = mapping.get(name)
        if holder and holder != target:
            hits.append({"target": holder, "files": name})
    return hits


def _apply_block(decision: Decision, code: str, message: str,
                 holder: dict | None, mode: str) -> bool:
    """命中 block：enforce 填 decision 并返回 True；warn 降级告警返回 False。"""
    if mode == "warn":
        decision.action = "warn"
        decision.code = code + "-warn"
        decision.warnings.append(message)
        decision.holder = holder
        return False
    decision.action, decision.code = "block", code
    decision.message = message
    decision.holder = holder
    return True


def _apply_supersedes(rows: list[dict], supersedes: str, cfg: dict,
                      current: float, decision: Decision
                      ) -> tuple[list[dict], bool]:
    """校验改派目标并限流；返回 (rows, rejected)。"""
    if not supersedes:
        return rows, False
    old = next((row for row in rows
                if row.get("dispatch_id") == supersedes), None)
    if old is None or str(old.get("status")) not in ACTIVE_STATUSES:
        decision.action, decision.code = "block", "supersedes"
        decision.message = (
            f"派单已拦（supersedes）：{supersedes} 不存在或已非 active。"
            "请核对台账后重发。")
        return rows, True
    hour_ago = current - 3600
    recent = [row for row in rows
              if row.get("supersedes") and row["_epoch"] >= hour_ago]
    if len(recent) >= int(cfg.get("maxSupersedesPerHour", 3)):
        decision.action, decision.code = "block", "supersedes-rate"
        decision.message = (
            "派单已拦（supersedes-rate）：近 1 小时改派已达上限 "
            f"{cfg.get('maxSupersedesPerHour', 3)} 次，请先收敛。")
        return rows, True
    decision.superseded_owner = str(old.get("target") or "")
    decision.superseded_task = str(old.get("task") or "")
    return [row for row in rows if row.get("dispatch_id") != supersedes], False


def _find_holder(rows: list[dict], *, key: str, target: str, sha: str,  # noqa: C901, PLR0912, PLR0913
                 current: float, task_window: float, digest_window: float,
                 exact_block: bool) -> tuple[dict | None, dict | None]:
    """身份/精确判定；返回 (holder, skip_row)；skip_row 非空即同 target 幂等。"""
    if key:
        for row in rows:
            if str(row.get("status")) not in ACTIVE_STATUSES:
                continue
            if current - row["_epoch"] > task_window:
                continue
            row_key = str(row.get("dedupe_key") or "") or _normalize_task(
                row.get("task"))
            if row_key != key:
                continue
            if row.get("target") == target:
                if row.get("content_sha256") == sha:
                    return None, row
                continue
            return row, None
    if exact_block:
        for row in rows:
            if str(row.get("status")) not in ACTIVE_STATUSES:
                continue
            if current - row["_epoch"] > digest_window:
                continue
            if row.get("content_sha256") != sha:
                continue
            if row.get("target") == target:
                return None, row
            return row, None
    return None, None


def _near_warnings(rows: list[dict], *, target: str, sha: str,  # noqa: PLR0913
                   current: float, digest_window: float,
                   shingles: set[str], sim: int, cfg: dict) -> list[dict]:
    """近似重复（仅跨 target）：Jaccard 或 SimHash 汉明命中即告警。"""
    if str(cfg.get("nearDuplicate", "warn")).lower() == "off":
        return []
    threshold = float(cfg.get("nearJaccard", 0.90))
    max_distance = int(cfg.get("nearHamming", 3))
    hits: list[dict] = []
    for row in rows:
        if str(row.get("status")) not in ACTIVE_STATUSES:
            continue
        if current - row["_epoch"] > digest_window:
            continue
        if row.get("target") == target or row.get("content_sha256") == sha:
            continue
        stored = {str(item) for item in (row.get("shingles") or [])}
        ratio = jaccard(shingles, stored)
        distance = hamming(sim, int(row.get("near_hash") or 0))
        if ratio >= threshold or distance <= max_distance:
            hits.append({"target": row.get("target"),
                         "jaccard": round(ratio, 3), "hamming": distance})
    return hits


def _conflict_block(decision: Decision, *, root, files, kind, task, target,  # noqa: PLR0913
                    cfg: dict, force: bool, reason: str, key: str,
                    mode: str) -> bool:
    """资源占用与 running owner 冲突；返回 True 表示已填 block。"""
    conflicts = _occupancy_conflicts(root, files, target)
    if conflicts:
        conflict = {"target": conflicts[0]["target"],
                    "files": conflicts[0]["files"],
                    "dispatch_id": "occupancy"}
        if not force and _apply_block(
                decision, "resource",
                _block_message("resource", conflict, target, key), conflict,
                mode):
            return True
        if force and not str(reason or "").strip():
            decision.action, decision.code = "block", "force-reason"
            decision.message = FORCE_REASON_MESSAGE
            return True
    if kind == "task" and task and bool(cfg.get("requireTaskOwner", True)):
        owner_hit = _find_owner_conflict(root, _normalize_task(task), target)
        if owner_hit:
            if not force and _apply_block(
                    decision, "owner",
                    _block_message("owner", owner_hit, target, key), owner_hit,
                    mode):
                return True
            if force and not str(reason or "").strip():
                decision.action, decision.code = "block", "force-reason"
                decision.message = FORCE_REASON_MESSAGE
                return True
    return False


def _required_key_block(decision: Decision, *, kind: str, key: str, cfg: dict,  # noqa: PLR0913
                        force: bool, reason: str, mode: str) -> bool:
    """执行派单无 key 默认 block（warn 模式降级）。"""
    if kind == "broadcast" or key or not bool(cfg.get("requireDedupeKey", True)):
        return False
    if force and str(reason or "").strip():
        return False
    return _apply_block(
        decision, "unclassified",
        "派单已拦（unclassified）：执行派单必须带 `--task` 或 "
        "`--dedupe-key`。广播用 `--kind broadcast`；确需无 key 执行派单用 "
        "`--force --reason <理由>`。", None, mode)


def _identity_block(decision: Decision, holder: dict | None, *, kind: str,  # noqa: PLR0913
                    bypass: bool, force: bool, reason: str, target: str,
                    key: str, mode: str) -> bool:
    """身份/精确重复的 block 或 force 放行；返回 True 表示已填 block。"""
    if holder is None or kind == "broadcast" or bypass:
        return False
    code = "identity" if holder.get("dedupe_key") or holder.get(
        "task") else "exact"
    if not force:
        return _apply_block(decision, code,
                            _block_message(code, holder, target, key),
                            holder, mode)
    if not str(reason or "").strip():
        decision.action, decision.code = "block", "force-reason"
        decision.message = FORCE_REASON_MESSAGE
        return True
    decision.warnings.append(f"force:{holder.get('dispatch_id')}")
    return False


def _apply_near(decision: Decision, hits: list[dict], kind: str) -> None:
    if not hits or kind == "broadcast":
        return
    decision.action = "warn"
    decision.code = "near-duplicate"
    decision.warnings.extend(
        f"近似重复 {hit['target']}（J={hit['jaccard']}, "
        f"H={hit['hamming']}）" for hit in hits)


def _broadcast_warn(decision: Decision, rows: list[dict], sha: str,
                    current: float, digest_window: float) -> None:
    same = [row for row in rows
            if row.get("content_sha256") == sha
            and current - row["_epoch"] <= digest_window
            and str(row.get("status")) in ACTIVE_STATUSES]
    if same:
        decision.action = "warn"
        decision.code = "broadcast-same-content"
        decision.warnings.extend(
            f"同文已广播给 {row.get('target')}" for row in same)


def _write_intent(ledger: Path, *, ident: str, current: float, project: str,  # noqa: PLR0913
                  sender: str, kind: str, target: str, task: str | None,
                  key: str, sha: str, sim: int, shingles: set[str],
                  message_digest: str, reason: str, supersedes: str,
                  bypass: bool, force: bool, source_repo: str = "",
                  target_repo: str = "", target_cwd: str = "",
                  target_workspace: str = "",
                  attempts: int = 0) -> None:
    row = {
        "dispatch_id": ident, "ts": _iso(current), "project": project,
        "from": sender, "kind": kind, "target": target, "task": task,
        "task_norm": _normalize_task(task), "dedupe_key": key,
        "content_sha256": sha, "near_hash": sim,
        "shingles": _sample(sorted(shingles)),
        "message_digest": message_digest, "targets": [target],
        "reason": reason if bypass or force else "",
        "supersedes": supersedes, "status": "intent",
        # T236：跨仓审计字段（不参与判重键）
        "sourceRepo": source_repo, "targetRepo": target_repo,
        "targetCwd": target_cwd, "targetWorkspace": target_workspace,
    }
    if attempts > 0:  # T238：queued 超宽限重投的尝试次数（审计）
        row["attempts"] = attempts
    if supersedes:
        _append_row(ledger, {"dispatch_id": supersedes,
                             "status": "superseded", "ts": _iso(current),
                             "reason": reason or "superseded"})
    _append_row(ledger, row)


def _reservation_inputs(cfg: dict, message: str, dedupe_key: str | None,
                        task: str | None, now: float | None,
                        ) -> tuple[str, str, str, str, float]:
    """查重输入归一化（T236 抽出，控制 precheck_and_reserve 函数长度）。"""
    mode = str(cfg.get("mode") or "enforce").lower()
    normalized = normalize_source(message)
    sha = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    key = str(dedupe_key or "").strip() or _normalize_task(task)
    current = time.time() if now is None else now
    return mode, normalized, sha, key, current


def _skip_or_retry(decision: Decision, skip_row: dict, *, ident: str,  # noqa: PLR0913
                   target: str, current: float, cfg: dict, rows: list[dict],
                   force: bool, reason: str) -> tuple[bool, int]:
    """queued 宽限判定：返回 (是否 skip, 重投 attempts)。"""
    grace = float(cfg.get("queueGraceSeconds", 60))
    age = current - float(skip_row.get("_epoch") or current)
    queued_stale = (str(skip_row.get("status")) == "queued" and age > grace)
    if not queued_stale and not (force and str(reason or "").strip()):
        decision.action, decision.code = "skip", "idempotent"
        decision.message = (
            f"同一正文已投递给 {target}（dispatch "
            f"{skip_row.get('dispatch_id')}，状态 "
            f"{skip_row.get('status')}），幂等跳过。未消费可等 "
            f"{int(grace)}s 宽限后同文重发，或显式 `--force --reason "
            "<理由>` / `--replay` 放行。")
        return True, 0
    attempts = sum(
        1 for row in rows
        if row.get("dispatch_id") == ident
        and str(row.get("status")) in ("queued", "intent"))
    reason_text = ("queued 超宽限未消费，允许重投（T238/P0-1）"
                   if queued_stale else "人工 --replay/--force 放行")
    decision.warnings.append(
        f"派单重投（{reason_text}；dispatch {ident}；attempts={attempts + 1}）")
    return False, attempts


def precheck_and_reserve(  # noqa: PLR0913
    crew_dir, *, project, sender, target, kind="task", task=None,
    dedupe_key=None, message="", message_digest="", config=None, root=None,
    files=None, allow_multi_target=False, reason="", supersedes="",
    force=False, now=None, source_repo="", target_repo="", target_cwd="",
    target_workspace="",
) -> Decision:
    """查重并预留 intent。检查与写在同一把 flock 内（检查即预留）。

    命中 block 时不写台账；skip 不重复写；放行时先写 intent 再返回。
    """
    cfg = _cfg(config)
    mode, normalized, sha, key, current = _reservation_inputs(
        cfg, message, dedupe_key, task, now)
    crew = Path(crew_dir)
    ledger = ledger_path(crew)
    ident = dispatch_id_for(project, sender, kind, key, sha, target)
    decision = Decision(dispatch_id=ident)
    if mode == "off":
        return decision
    bypass = allow_multi_target and bool(str(reason or "").strip())
    if allow_multi_target and not bypass:
        decision.action, decision.code = "block", "multi-target-reason"
        decision.message = (
            "派单已拦（multi-target-reason）：`--allow-multi-target` 必须同时带 "
            "`--reason <理由>`，台账会记录多目标放行依据。")
        return decision
    task_window = float(cfg.get("taskWindowMinutes", 1440)) * 60
    digest_window = float(cfg.get("digestWindowMinutes", 60)) * 60
    shingles = _shingles(normalized)
    sim = simhash(normalized)
    crew.mkdir(parents=True, exist_ok=True)
    lock = crew_util.file_lock(crew / LOCK_NAME)
    lock.__enter__()
    try:
        rows = effective_rows(_load_rows(ledger), current,
                              cfg.get("intentTtlMinutes", 10))
        rows, rejected = _apply_supersedes(rows, supersedes, cfg, current, decision)
        if rejected:
            return decision
        holder, skip_row = _find_holder(
            rows, key=key, target=target, sha=sha, current=current,
            task_window=task_window, digest_window=digest_window,
            exact_block=bool(cfg.get("exactBlock", True)))
        attempts = 0
        if skip_row is not None:
            skip, attempts = _skip_or_retry(
                decision, skip_row, ident=ident, target=target,
                current=current, cfg=cfg, rows=rows, force=force,
                reason=reason)
            if skip:
                return decision
        if _identity_block(decision, holder, kind=kind, bypass=bypass,
                           force=force, reason=reason, target=target, key=key,
                           mode=mode):
            return decision
        hits = _near_warnings(
            rows, target=target, sha=sha, current=current,
            digest_window=digest_window, shingles=shingles, sim=sim, cfg=cfg)
        _apply_near(decision, hits, kind)
        if _conflict_block(decision, root=root, files=files, kind=kind,
                           task=task, target=target, cfg=cfg, force=force,
                           reason=reason, key=key, mode=mode):
            return decision
        if _required_key_block(decision, kind=kind, key=key, cfg=cfg,
                               force=force, reason=reason, mode=mode):
            return decision
        if kind == "broadcast":
            _broadcast_warn(decision, rows, sha, current, digest_window)
        _write_intent(ledger, ident=ident, current=current, project=project,
                      sender=sender, kind=kind, target=target, task=task,
                      key=key, sha=sha, sim=sim, shingles=shingles,
                      message_digest=message_digest, reason=reason,
                      supersedes=supersedes, bypass=bypass, force=force,
                      source_repo=source_repo, target_repo=target_repo,
                      target_cwd=target_cwd, target_workspace=target_workspace,
                      attempts=attempts)
        return decision
    finally:
        lock.__exit__(None, None, None)


def _normalize_task(value: object) -> str:
    try:
        from ..core import taskstate as crew_taskstate
        return crew_taskstate.normalize_task(value)
    except Exception:  # noqa: BLE001 - 归一化失败按原值
        return str(value or "").strip().casefold()


# —— T176 兼容：队列 done 判定 ——

def done_tasks(crew_dir: Path) -> dict[str, float]:
    """inbox 中 status=done 的 task → 最新 done 回执 ts（epoch 秒）。"""
    inbox = Path(crew_dir) / "inbox"
    tasks: dict[str, float] = {}
    if not inbox.is_dir():
        return tasks
    for path in sorted(inbox.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("status") != "done":
            continue
        task = str(data.get("task") or "").strip()
        stamp = parse_ts(data.get("ts"))
        if not task or stamp is None:
            continue
        if stamp > tasks.get(task, float("-inf")):
            tasks[task] = stamp
    return tasks


def queue_item_is_done(item: object, done: dict[str, float]) -> bool:
    """排队项是否已被更晚（或同时）的 done 回执覆盖；缺 task/ts 保守返回 False。"""
    if not isinstance(item, dict):
        return False
    task = str(item.get("task") or "").strip()
    if not task or task not in done:
        return False
    item_ts = parse_ts(item.get("ts"))
    if item_ts is None:
        return False
    return done[task] >= item_ts
