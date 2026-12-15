"""prompt 队列、去重摘要、in-flight 租约与启动首报辅助。"""

from __future__ import annotations

import hashlib
import json
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ..core import util as crew_util
from ..core.paths import crew_dir
from .base import (
    FIRST_REPORT_QUEUE_SECONDS,
    PROMPT_DEDUPE_WINDOW_SECONDS,
    PROMPT_INFLIGHT_LEASE_SECONDS,
    PROMPT_QUEUE_MAX_AGE_SECONDS,
    DispatchError,
    append_log,
    load_json,
    utc_now,
    write_json_atomic,
)
from .herdr import sender_agent_name


def message_digest(message: str) -> str:
    """派单正文摘要（前缀前计算，flush 与日志同口径）。"""
    return hashlib.sha256(str(message).encode("utf-8")).hexdigest()[:16]



def recent_prompt_digests(root: Path, agent: str,  # noqa: C901
                          now: float | None = None) -> dict[str, set[str]]:
    """窗口内该 agent 已到达工位的工单摘要 → 已投 task 集合。

    T139：去重键 = 正文摘要相同且（任一方 task 为空或 task 相同）。纯 digest
    会让不同 task 的同文派单（如多条「继续」）互相吞掉。
    T197/FB-129：只收实际送达记录；enqueue / start-message 及 delivery=queued
    的排队行不算已投，避免首报窗口内的工单被 flush 误跳过而丢单。
    """
    path = crew_dir(root) / "agent-log.jsonl"
    cutoff = (now if now is not None else time.time()) - PROMPT_DEDUPE_WINDOW_SECONDS
    found: dict[str, set[str]] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return found
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("agent") != agent:
            continue
        if row.get("action") != "prompt":
            continue
        if row.get("result") not in ("ok", "queued"):
            continue
        if row.get("source") in ("enqueue", "start-message"):
            continue
        delivery = str(row.get("delivery") or "").strip().lower()
        if delivery in ("queued", "none"):
            continue
        if row.get("result") == "queued" and not delivery:
            continue
        ts = parse_iso_ts(row.get("ts"))
        if ts is None:
            continue
        if ts < cutoff:
            break
        digest = row.get("message_digest")
        if digest:
            found.setdefault(str(digest), set()).add(
                str(row.get("task") or "").strip())
    return found



def _digest_task_match(sent_tasks: set[str] | None, task: str | None) -> bool:
    """T139：同摘要是否与本次 task 视为重复（任一方 task 空或 task 相同）。"""
    if sent_tasks is None:
        return False
    current = str(task or "").strip()
    if not current:
        return True
    return any(not sent_task or sent_task == current
               for sent_task in sent_tasks)



def _queue_contains(rows: list, item: dict) -> bool:
    """排队/未投集合是否已有等价条目（T139：正文摘要 + task 口径）。

    enqueue / recover_prompt_inflight / _restore_prompt_queue 共用：只吞
    「正文相同且任一方 task 空或 task 相同」的条目，同文不同 task 均保留。
    """
    message = str(item.get("message") or "")
    if not message:
        return False
    digest = message_digest(message)
    for row in rows:
        if not isinstance(row, dict):
            continue
        other = str(row.get("message") or "")
        if not other or message_digest(other) != digest:
            continue
        if _digest_task_match({str(row.get("task") or "").strip()},
                              item.get("task")):
            return True
    return False



def _log_prompt_dedupe_skip(root: Path, agent: str, task: str | None,
                            digest: str, info: dict) -> None:
    append_log(root, {
        "ts": utc_now(),
        "action": "prompt",
        "agent": agent,
        "role": info.get("role"),
        "runtime": info.get("runtime"),
        "delivery": "none",
        "focus": "dedupe-skip",
        "sender": sender_agent_name(),
        "task": task,
        "message_digest": digest,
        "result": "dedupe-skip",
        "reason": f"窗口内已投递相同 task+正文（≤{PROMPT_DEDUPE_WINDOW_SECONDS}s）",
    })



def _log_queue_dispatch_skip(root: Path, agent: str, item: dict,
                             dispatch_id: str, status: str) -> None:
    """T235：排队项对应派单已投递/已改派，丢弃重投并留审计。"""
    append_log(root, {
        "ts": utc_now(), "action": "prompt", "agent": agent,
        "task": item.get("task"), "delivery": "none",
        "result": "queue-dispatch-skip",
        "reason": f"dispatch {dispatch_id} 状态 {status}，丢弃排队重投",
    })



def prompt_queue_path(root: Path, agent: str) -> Path:
    return crew_dir(root) / "prompt-queue" / f"{agent}.json"



def prompt_queue_lock_path(root: Path, agent: str) -> Path:
    """enqueue / flush / restore 共用同一把 flock（按 agent 串行）。"""
    return prompt_queue_path(root, agent).with_suffix(".lock")



def parse_iso_ts(value: object) -> float | None:
    try:
        ts = datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return None
    return ts.replace(tzinfo=UTC).timestamp()



def iso_after(seconds: float) -> str:
    """当前时刻 + seconds 的 UTC ISO（队列 deadline 用）。"""
    return (datetime.now(UTC) + timedelta(seconds=seconds)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")



def prompt_queue_rows(root: Path, now: float | None = None) -> list[dict]:
    """P0/FB-032：排队消息只读快照（status/list 观测用，不改队列）。

    每条队列文件输出一个 agent 行：source/task/count/age/deadline/reason。
    损坏队列也显式可见，避免「文件在但没人知道」。
    """
    now = time.time() if now is None else now
    base = crew_dir(root) / "prompt-queue"
    try:
        paths = sorted([*base.glob("*.json"), *base.glob("*.json.inflight-*")])
    except OSError:
        return []
    rows: list[dict] = []
    for path in paths:
        inflight = ".json.inflight-" in path.name
        agent = (path.name.split(".json.inflight-", 1)[0]
                 if inflight else path.stem)
        try:
            data = load_json(path)
        except (OSError, ValueError) as exc:
            rows.append({
                "agent": agent, "source": "?", "task": None, "count": 0,
                "ageSeconds": None, "deadline": None,
                "file": path.name, "inflight": inflight,
                "reason": f"队列损坏：{exc}",
            })
            continue
        items = data.get("messages") if isinstance(data, dict) else None
        items = [item for item in (items or [])
                 if isinstance(item, dict) and item.get("message")]
        if not items:
            continue
        first = min(items, key=lambda item: (
            parse_iso_ts(item.get("ts")) or now))
        ts = parse_iso_ts(first.get("ts"))
        deadline = first.get("deadline")
        deadline_ts = parse_iso_ts(deadline) if deadline else None
        source = str(first.get("source") or "enqueue")
        if deadline_ts is not None and deadline_ts <= now:
            reason = "已过截止时间（待调用方升级/人工处置）"
        elif source == "start-message":
            reason = "首单待投（不依赖首报，agent 就绪即 flush）"
        else:
            reason = "首报窗口排队，待 flush"
        rows.append({
            "agent": agent,
            "source": source,
            "task": first.get("task"),
            "count": len(items),
            "ageSeconds": int(now - ts) if ts is not None else None,
            "deadline": deadline,
            "file": path.name,
            "inflight": inflight,
            "reason": reason,
        })
    return rows



def _prompt_is_first_report_pending(root: Path, agent: str, info: dict) -> bool:  # noqa: C901
    """目标是否处于「新工位首报未完成」窗口。

    判定只看 agent-log（dispatch 生命周期真源）：取最近一次 start 事件簇的
    首次出现时间（同一次 start 可能落多行，含末尾 baseRef 行，按 60s 时间簇
    归并），其后出现 result=ok 的 prompt 即视为首报完成。时钟/日志异常一律
    返回 False（回退既有直投行为，不阻塞派单）。
    """
    role = str((info or {}).get("role") or "").strip().lower()
    if role in ("helm", "firstmate"):
        return False
    path = crew_dir(root) / "agent-log.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    start_ts: list[float] = []
    last_ok_ts: float | None = None
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("agent") != agent:
            continue
        ts = parse_iso_ts(row.get("ts"))
        if ts is None:
            continue
        if row.get("action") == "start":
            start_ts.append(ts)
        elif row.get("action") == "prompt" and row.get("result") == "ok":
            last_ok_ts = ts if last_ok_ts is None else max(last_ok_ts, ts)
    if not start_ts:
        return False
    # 同一次 start 的中间行与末尾 baseRef 行可能被首报 prompt/ok 隔开；
    # 按时间簇归并，取最近一簇的首次出现时间作为窗口起点。
    start_ts.sort()
    episode_first = start_ts[0]
    previous = start_ts[0]
    for ts in start_ts[1:]:
        if ts - previous > 60:
            episode_first = ts
        previous = ts
    if last_ok_ts is not None and last_ok_ts >= episode_first:
        return False
    age = time.time() - episode_first
    return 0 <= age <= FIRST_REPORT_QUEUE_SECONDS



def enqueue_prompt(root: Path, agent: str, message: str, receipt_required: bool,  # noqa: PLR0913
                   task: str | None, compact: bool = False,
                   source: str = "enqueue",
                   deadline: str | None = None,
                   meta: dict | None = None) -> Path:
    """把首报窗口内的派单原子追加到 `<crew-dir>/prompt-queue/<agent>.json`。

    P1-1：与 flush/restore 共用同一 flock，读改写串行；损坏 JSON 显式报错且
    不覆盖，结构空/非法则视为空队列重置（无可保留消息）。
    T144/P2-2：compact 语义随队列项落盘（flush 逐条生效，整批 --compact 被拒）。
    T223：`source` 随项落盘，ctx 未知放行时写入审计（task/source/pane）；
    `start-message` 标记 `start --message-file` 首单。"""
    path = prompt_queue_path(root, agent)
    lock_path = prompt_queue_lock_path(root, agent)
    path.parent.mkdir(parents=True, exist_ok=True)
    with crew_util.file_lock(lock_path):
        data = None
        if path.is_file():
            try:
                data = load_json(path)
            except (OSError, ValueError) as exc:
                raise DispatchError(
                    f"排队消息损坏，拒绝覆盖（{path}）：{exc}", 1) from exc
        if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
            data = {"agent": agent, "messages": []}
        if _queue_contains(data["messages"], {"message": message, "task": task}):
            return path
        item = {
            "message": message,
            "receipt_required": bool(receipt_required),
            "task": task,
            "sender": sender_agent_name(),
            "ts": utc_now(),
            "compact": bool(compact),
            "source": source,
        }
        if deadline:
            item["deadline"] = deadline
        if meta:
            item["dedupe"] = {key: value for key, value in meta.items()
                              if value not in (None, "")}
        data["messages"].append(item)
        write_json_atomic(path, data)
    return path



def load_prompt_queue(path: Path) -> list[dict]:
    """读取排队消息。

    - JSON 损坏 → DispatchError（显式报错，保留文件供人工处理，不静默清空）；
    - 结构非法/空队列 → unlink 并返回空（避免 guard 每 10 分钟空转）。
    """
    if not path.is_file():
        return []
    try:
        data = load_json(path)
    except (OSError, ValueError) as exc:
        raise DispatchError(f"排队消息损坏（{path}）：{exc}", 1) from exc
    messages = data.get("messages") if isinstance(data, dict) else None
    if not isinstance(messages, list):
        path.unlink(missing_ok=True)
        return []
    valid = [item for item in messages
             if isinstance(item, dict) and item.get("message")]
    if not valid:
        path.unlink(missing_ok=True)
    return valid



def prompt_queue_is_stale(messages: list[dict], path: Path) -> bool:
    """任一条排队消息超过自动重投窗口即视为旧工单（P2-4）。

    T111 round-3 Decisions：fresh/stale 混合队列不拆分，任一条超龄即整体
    转人工（保守，避免旧工单被自动重复投递）；行为正确，保持不拆。
    """
    now = time.time()
    for item in messages:
        ts = parse_iso_ts(item.get("ts"))
        if ts is None:
            try:
                ts = path.stat().st_mtime
            except OSError:
                ts = now
        if now - ts > PROMPT_QUEUE_MAX_AGE_SECONDS:
            return True
    return False



def prompt_queue_inflight_paths(root: Path, agent: str) -> list[Path]:
    base = prompt_queue_path(root, agent)
    try:
        return sorted(base.parent.glob(base.name + ".inflight-*"))
    except OSError:
        return []



def _inflight_claimed(path: Path, now: float | None = None) -> bool:
    """inflight 是否仍由存活 owner 持有（文件名约定 `.inflight-<pid>-<time_ns>`）。"""
    _, sep, tag = str(path.name).rpartition(".inflight-")
    if not sep:
        return False
    pid_text, _, ns_text = tag.partition("-")
    try:
        pid = int(pid_text)
        created_ns = int(ns_text)
    except ValueError:
        return False
    if pid <= 0 or created_ns <= 0:
        return False
    current = time.time() if now is None else now
    age = current - created_ns / 1_000_000_000
    if age < 0 or age > PROMPT_INFLIGHT_LEASE_SECONDS:
        return False
    # pid 存活判定唯一实现（坏/超大 pid 由 pid_alive 吞掉，不抛 OverflowError）。
    return crew_util.pid_alive(pid)



def recover_prompt_inflight(root: Path, agent: str) -> int:
    """中断残留 .inflight 并回主队列（必须在 per-agent flock 内调用）。

    - 主队列缺失 → 以 inflight 重建；存在 → 合并去重（at-least-once）；
    - T116：owner pid 存活且租约内的在途 inflight 跳过（后到 flush 不重复投）；
    - inflight 损坏/格式非法 → DispatchError rc=2（保留文件转人工告警）；
    - 空 inflight → 清理。返回恢复的原始条数（供告警，可能含重复投递）。
    """
    base = prompt_queue_path(root, agent)
    inflights = prompt_queue_inflight_paths(root, agent)
    if not inflights:
        return 0
    # T116：只恢复 owner 已消失或租约过期的 inflight；在途认领保持原样。
    orphans = [path for path in inflights if not _inflight_claimed(path)]
    if not orphans:
        return 0
    recovered: list[dict] = []
    for path in orphans:
        try:
            data = load_json(path)
        except (OSError, ValueError) as exc:
            raise DispatchError(
                f"中断残留 inflight 损坏，转人工（{path}）：{exc}", 2) from exc
        messages = data.get("messages") if isinstance(data, dict) else None
        if not isinstance(messages, list):
            raise DispatchError(
                f"中断残留 inflight 格式非法，转人工（{path}）", 2)
        recovered.extend(
            item for item in messages
            if isinstance(item, dict) and item.get("message"))
    current = load_prompt_queue(base) if base.is_file() else []
    merged = list(current)
    for item in recovered:
        if not _queue_contains(merged, item):
            merged.append(item)
    if merged:
        write_json_atomic(base, {"agent": agent, "messages": merged})
    else:
        base.unlink(missing_ok=True)
    for path in orphans:
        path.unlink(missing_ok=True)
    return len(recovered)



def _restore_prompt_queue(path: Path, inflight: Path,
                          remaining: list[dict]) -> None:
    """flush 失败时把未投消息并回队列（锁内，不覆盖 flush 期间新入队消息）。"""
    if not remaining:
        inflight.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with crew_util.file_lock(path.with_suffix(".lock")):
        data = {"agent": path.stem, "messages": []}
        if path.is_file():
            try:
                current = load_json(path)
            except (OSError, ValueError) as exc:
                print(f"排队消息恢复失败（保留 {inflight}）：{exc}", file=sys.stderr)
                return
            if (isinstance(current, dict)
                    and isinstance(current.get("messages"), list)):
                data = current
        existing = data["messages"]
        for item in remaining:
            if not _queue_contains(existing, item):
                existing.append(item)
        write_json_atomic(path, data)
    inflight.unlink(missing_ok=True)
