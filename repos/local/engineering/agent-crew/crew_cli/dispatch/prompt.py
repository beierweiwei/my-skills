"""prompt 入口、队列 flush、focus/ctx/approval 检查与投递。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

from ..core import prompt_adapters as crew_prompt_adapters
from ..core import prompt_box as crew_prompt_box
from ..core import util as crew_util
from ..core.paths import CrewPathsError, crew_dir
from . import dedupe as dispatch_dedupe
from .base import (
    CLAIM_LINE,
    CLAIM_REMINDER_SKIP_ROLES,
    PROMPT_QUEUE_MAX_AGE_SECONDS,
    READ_BUDGET_LINE,
    READ_BUDGET_MARK_RE,
    READ_BUDGET_SKIP_ROLES,
    RECEIPT_LINE,
    WORKER_CTX_COMPACT,
    DispatchError,
    append_log,
    print_json,
    utc_now,
    write_json_atomic,
)
from .guards import (
    _log_dispatch_skip,
    _precheck_dispatch,
    _repo_guard_log_fields,
    _repo_guard_prompt,
    _resolve_dispatch_kind,
)
from .herdr import (
    check_worker_ctx,
    herdr_notify,
    pane_focus_state,
    pending_approval_for,
    project_identity,
    run_herdr,
    sender_agent_name,
    wait_compact_ctx_refresh,
    worker_ctx_snapshot,
    write_peer_notification,
)
from .prompt_queue import (
    _digest_task_match,
    _log_prompt_dedupe_skip,
    _log_queue_dispatch_skip,
    _prompt_is_first_report_pending,
    _restore_prompt_queue,
    enqueue_prompt,
    load_prompt_queue,
    message_digest,
    parse_iso_ts,
    prompt_queue_inflight_paths,
    prompt_queue_is_stale,
    prompt_queue_lock_path,
    prompt_queue_path,
    recent_prompt_digests,
    recover_prompt_inflight,
)
from .state import load_registry


def _flush_deliver_one(args: argparse.Namespace, info: dict, ctx_note: str,  # noqa: PLR0913
                       root: Path, item: dict, focused_empty: bool,
                       seen: dict[str, set[str]], compact: bool = False) -> bool:
    """flush 单条：窗口内已有同摘要且 task 相容的到达记录则跳过（T139）。

    T144/P2-2：compact 与 receipt_required 按队列项取，不按整批 flush 参数。
    """
    # T236：prompt 三处校验之三——flush 重投前复检；跨仓整批中止并保留队列。
    _repo_guard_prompt(args, root)
    message = str(item["message"])
    task = item.get("task")
    digest = message_digest(message)
    dedupe = item.get("dedupe") if isinstance(item.get("dedupe"), dict) else {}
    dispatch_id = str(dedupe.get("dispatch_id") or "")
    if dispatch_id:
        # T235/plan 3.7：队列 flush 按 dispatch_id 复核，已投/已改派丢弃。
        status = dispatch_dedupe.status_of(crew_dir(root), dispatch_id)
        if status in ("delivered", "superseded", "done"):
            _log_queue_dispatch_skip(root, args.agent, item, dispatch_id, status)
            return False
    matched = _digest_task_match(seen.get(digest), task)
    if matched and not getattr(args, "force", False):
        _log_prompt_dedupe_skip(root, args.agent, task, digest, info)
        print(f"跳过重复派单（窗口内已投）：{args.agent} task={task}",
              file=sys.stderr)
        return False
    if matched:
        append_log(root, {
            "ts": utc_now(), "action": "prompt", "agent": args.agent,
            "role": info.get("role"), "runtime": info.get("runtime"),
            "delivery": "none", "focus": "dedupe-force",
            "sender": sender_agent_name(), "task": task,
            "message_digest": digest, "result": "dedupe-force",
            "reason": "flush --force 显式放行窗口内同 task+正文",
        })
    receipt_required = bool(item.get("receipt_required", True))
    try:
        _prompt_deliver(args, info, ctx_note, receipt_required, root, message,
                        focused_empty=focused_empty, task=task,
                        queued_flush=True, compact=compact, source="flush",
                        dispatch_id=dispatch_id or None)
    except DispatchError:
        if dispatch_id:
            dispatch_dedupe.mark(crew_dir(root), dispatch_id, "failed")
        raise
    seen.setdefault(digest, set()).add(str(task or "").strip())
    return True



def read_message_argument(args: argparse.Namespace) -> str:
    """--message-file / --message 统一读取（2.2.32/T76/B3，BUG-010 收口）：
    只接受已存在文件路径；内联文本拒绝并给指引；读失败 rc=1 未注入（失败侧安全）。"""
    raw = getattr(args, "message_file", None) or getattr(args, "message", None)
    flag = "--message-file" if getattr(args, "message_file", None) else "--message"
    if not raw:
        raise DispatchError("缺少 --message-file <文件路径>（内联文本不再接受）", 1)
    path = Path(raw).expanduser()
    if not path.is_file():
        raise DispatchError(
            f"{flag} 只接受已存在的文件路径（收到: {raw!r}；内联文本不再接受）。"
            "请先把消息写入临时文件再传路径，例如：printf '%s\\n' '...' > /tmp/msg.md"
            " && crew dispatch prompt --message-file /tmp/msg.md", 1)
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DispatchError(f"消息文件不可读（{path}）：{exc}", 1) from exc



RECEIPT_REMINDER_SKIP_ROLES = frozenset({"helm", "firstmate"})


def _receipt_reminder_applies(info: dict | None) -> bool:
    """T327：worker 角色派单默认附短回执提醒；编排角色（helm/firstmate）不附。"""
    role = str((info or {}).get("role") or "").strip().lower()
    return bool(role) and role not in RECEIPT_REMINDER_SKIP_ROLES


def _message_with_receipt(args: argparse.Namespace,
                          info: dict | None = None) -> tuple[str, bool]:
    """读消息文件；worker 默认追加 ≤60B 回执行，`--no-require-receipt` 可关。

    T327：worker 角色默认附一行 ≤60B「完成后按角色规则回执（R2）」；
    显式 `--require-receipt` 强制追加（notify/无角色路径 opt-in）；
    `--no-require-receipt` 优先生效关闭。消息体只从文件读（--message-file /
    --message 路径形态），内联文本拒绝（BUG-010 收口）。
    T235：装饰前的源正文存 `args._source_message`，派单摘要按源正文计算。
    """
    if getattr(args, "no_require_receipt", False):
        receipt_required = False
    elif getattr(args, "require_receipt", False):
        receipt_required = True
    else:
        receipt_required = _receipt_reminder_applies(info)
    message = read_message_argument(args)
    args._source_message = message
    if receipt_required and not message.rstrip("\n").endswith(RECEIPT_LINE):
        message = message.rstrip("\n") + "\n" + RECEIPT_LINE
    return message, receipt_required



def _claim_reminder_applies(info: dict | None) -> bool:
    """T98：只给会写项目文件的切片角色加 claim 提示（编排/只读角色不加）。"""
    role = str((info or {}).get("role") or "").strip().lower()
    return bool(role) and role not in CLAIM_REMINDER_SKIP_ROLES



def _with_claim_line(message: str, receipt_required: bool) -> str:
    """在回执行之前插入 CLAIM_LINE（已含则不重复；回执行保持末行）。"""
    if CLAIM_LINE in message:
        return message
    body = message.rstrip("\n")
    if receipt_required and body.endswith(RECEIPT_LINE):
        body = body[:-len(RECEIPT_LINE)].rstrip("\n")
        return f"{body}\n{CLAIM_LINE}\n{RECEIPT_LINE}"
    return f"{body}\n{CLAIM_LINE}"



def _read_budget_applies(info: dict | None) -> bool:
    """T192：worker 角色默认附读取预算；helm/firstmate 不附。"""
    role = str((info or {}).get("role") or "").strip().lower()
    return bool(role) and role not in READ_BUDGET_SKIP_ROLES



def _read_budget_enabled(root: Path, args: argparse.Namespace) -> bool:
    """需求9 D1：读取预算默认关闭，仅显式 `--with-read-budget` 开启。

    `--no-read-budget` 保留兼容并优先生效；读取规则以角色文件与
    `references/receipts.md` 为准，不再随派单复述。
    """
    if getattr(args, "no_read_budget", False):
        return False
    return bool(getattr(args, "with_read_budget", False))



def _with_read_budget(message: str, receipt_required: bool) -> str:
    """在回执行之前插入读取预算块（已含则不重复；回执行保持末行）。"""
    if READ_BUDGET_MARK_RE.search(message):
        return message
    body = message.rstrip("\n")
    if receipt_required and body.endswith(RECEIPT_LINE):
        body = body[:-len(RECEIPT_LINE)].rstrip("\n")
        return f"{body}\n{READ_BUDGET_LINE}\n{RECEIPT_LINE}"
    return f"{body}\n{READ_BUDGET_LINE}"



def _prompt_message(args: argparse.Namespace,
                    info: dict | None = None,
                    root: Path | None = None) -> tuple[str, bool]:
    """返回 (message, receipt_required)。

    T144/FB-092：`--compact` 固定投递裸 /compact（补救命令不能带回执行，
    否则会被当成命令参数）；与 --message/--message-file 互斥。
    T98/FB-076：切片角色默认追加 CLAIM_LINE（O1 占用提示）。
    T327：worker 角色默认追加短回执行（≤60B），`--no-require-receipt` 可关；
    读取预算默认不追加，仅 --with-read-budget 显式开启，规则以角色文件与
    receipts.md 为准。
    """
    if getattr(args, "compact", False):
        if args.message or getattr(args, "message_file", None):
            raise DispatchError(
                "--compact 与 --message/--message-file 互斥：compact 投递固定为 /compact", 1)
        return "/compact", False
    message, receipt_required = _message_with_receipt(args, info)
    if _claim_reminder_applies(info):
        message = _with_claim_line(message, receipt_required)
    if (root is not None and _read_budget_applies(info)
            and _read_budget_enabled(root, args)):
        message = _with_read_budget(message, receipt_required)
    return message, receipt_required



def _start_first_message(args: argparse.Namespace, role: str,
                         root: Path) -> tuple[str, bool]:
    """T194：start --message-file 入队前按角色补 claim/读取预算。

    与 prompt 路径共用 `_prompt_message`，保证 start/flush 语义一致；
    flush 重投已入队原文，不会重复补（T192/batch-190-194 P1-1）。
    """
    return _prompt_message(args, {"role": role}, root)



def cmd_prompt(args: argparse.Namespace, root: Path) -> int:  # noqa: C901, PLR0912
    # T236：prompt 三处校验之一——入口（首报入队/直达统一先判定目标仓库）。
    _repo_guard_prompt(args, root)
    registry = load_registry(root)
    info = registry.get(args.agent)
    if not isinstance(info, dict):
        raise DispatchError(f"{args.agent} 不是 dispatch 托管的 agent；不能用 prompt 直发")
    if getattr(args, "flush", False):
        if getattr(args, "compact", False):
            raise DispatchError(
                "--flush 与 --compact 互斥：compact 语义随队列项逐条生效，"
                "不接受对整批排队消息套用豁免", 1)
        return _prompt_flush(args, root, info)
    if _prompt_is_first_report_pending(root, args.agent, info):
        message, receipt_required = _prompt_message(args, info, root)
        decision = None
        if not getattr(args, "compact", False):
            decision = _precheck_dispatch(
                args, root, args.agent, message, args.task,
                default_broadcast=False)
            if decision is not None and decision.action == "skip":
                _log_dispatch_skip(root, args.agent, args.task, message,
                                   decision, info)
                return 0
        meta = None
        if decision is not None:
            meta = {"dispatch_id": decision.dispatch_id,
                    "kind": _resolve_dispatch_kind(args, args.task)}
        enqueue_prompt(root, args.agent, message, receipt_required, args.task,
                       compact=bool(getattr(args, "compact", False)),
                       meta=meta)
        if decision is not None:
            # T238/P0-1：入队未消费；queued 超宽限允许同文重投（attempts 留痕）。
            dispatch_dedupe.mark(crew_dir(root), decision.dispatch_id, "queued")
        append_log(root, {
            "ts": utc_now(),
            "action": "prompt",
            "agent": args.agent,
            "role": info.get("role"),
            "runtime": info.get("runtime"),
            "delivery": "queued",
            "focus": "deferred-first-report",
            "sender": sender_agent_name(),
            "task": args.task,
            "ctx": None,
            "receipt_required": receipt_required,
            "message_digest": message_digest(message),
            "source": "enqueue",
            "result": "queued",
            **_repo_guard_log_fields(args),
        })
        if getattr(args, "json", False):
            print_json({"agent": args.agent, "queued": 1})
        else:
            print(f"已排队（首报后重投）：{args.agent}")
        return 0
    ctx_note = _prompt_check_ctx(args, info, root)
    message, receipt_required = _prompt_message(args, info, root)
    decision = None
    if not getattr(args, "compact", False):
        decision = _precheck_dispatch(
            args, root, args.agent, message, args.task, default_broadcast=False)
        if decision is not None and decision.action == "skip":
            _log_dispatch_skip(root, args.agent, args.task, message,
                               decision, info)
            return 0
    focused_empty = _prompt_check_focus(
        args, info, ctx_note, receipt_required, root)
    _prompt_check_approvals(args, info, ctx_note, receipt_required, root)
    dispatch_id = decision.dispatch_id if decision is not None else None
    try:
        _prompt_deliver(args, info, ctx_note, receipt_required, root, message,
                        focused_empty=focused_empty, dispatch_id=dispatch_id)
    except DispatchError:
        if dispatch_id:
            dispatch_dedupe.mark(crew_dir(root), dispatch_id, "failed")
        raise
    return 0



def _notify_stale_prompt_queue(root: Path, agent: str, queued: list[dict],
                               path: Path) -> None:
    """T223：排队消息过期转人工时主动通知 **sender**（inbox + Herdr）。

    P1-A：收件人是队列项 `sender`（谁派的活通知谁），不是滞留工位 agent。
    P1-B：notification_id 用稳定材料（项目/工位/sender/task/消息时间与摘要）
    哈希，不含 aging 秒数；同一队列重复 flush 只落一条 inbox、只弹一次 Herdr。
    写失败只告警，不改变 rc=2 的转人工语义。
    """
    now = time.time()
    ages: list[float] = []
    for item in queued:
        ts = parse_iso_ts(item.get("ts"))
        if ts is None:
            try:
                ts = path.stat().st_mtime
            except OSError:
                ts = now
        ages.append(now - ts)
    oldest = int(max(ages or [0]))
    tasks = sorted({str(item.get("task") or "—") for item in queued})
    senders = sorted({str(item.get("sender") or "").strip()
                      or sender_agent_name() for item in queued})
    message = (
        f"工位 {agent} 的排队消息超过 {PROMPT_QUEUE_MAX_AGE_SECONDS}s 未投递"
        f"（最旧 {oldest}s），已降级人工确认：{path}；共 {len(queued)} 条，"
        f"task={','.join(tasks)}。请确认该工位状态后执行 "
        f"`crew dispatch prompt --agent {agent} --flush`。")
    source_project = project_identity(root)
    from_agent = sender_agent_name()
    # 稳定幂等材料：aging 秒数每次 flush 都变，不能进 id。
    stable = "\x1f".join([
        source_project, agent, ",".join(senders), ",".join(tasks),
        ",".join(sorted(str(item.get("ts") or "") for item in queued)),
        ",".join(sorted(message_digest(str(item.get("message") or ""))
                        for item in queued)),
    ])
    base_id = "notify-" + hashlib.sha256(
        stable.encode("utf-8")).hexdigest()[:16]
    inbox = crew_dir(root) / "inbox"
    statuses: list[str] = []
    notified = False
    try:
        inbox.mkdir(parents=True, exist_ok=True)
        for target in senders:
            payload = {
                "kind": "notification",
                "notification_id": f"{base_id}-{target}",
                "from": f"{source_project}:{from_agent}",
                "from_project": source_project,
                "from_agent": from_agent,
                "from_root": str(root),
                "target": target,
                "ts": utc_now(),
                "message": message,
                "receipt_required": False,
                "status": "pending",
            }
            status, _inbox_path = write_peer_notification(inbox, payload)
            statuses.append(f"{target}:{status}")
            if status == "written" and not notified:
                notified = herdr_notify("排队派单过期待人工", message)
    except OSError as exc:
        print(f"排队过期通知落 inbox 失败（{inbox}）：{exc}", file=sys.stderr)
    append_log(root, {
        "ts": utc_now(), "action": "prompt", "agent": agent,
        "delivery": "none", "result": "queue-stale-notify",
        "inbox": ",".join(statuses) or "skipped",
        "targets": ",".join(senders),
        "herdr_notified": notified,
        "reason": message[:200],
    })



def _prompt_flush(args: argparse.Namespace, root: Path, info: dict) -> int:
    """首报后重投：把 `prompt-queue/<agent>.json` 的消息逐条注入并清队列。

    P1-1：flock 只保护「恢复残留 + 读 + 认领（rename 为 .inflight）」临界区；
    herdr 长调用不持锁。flush 期间新入队写回原 `<agent>.json`，不会被本次
    unlink 删除。ctx/聚焦/审批安全门与普通 prompt 同口径；任一条失败把未投
    消息并回队列，下次重试不重复。P2-4：排队消息过期（> 窗口）拒绝自动投递，
    降级人工 rc=2。

    T111 round-3：认领后每投一条原子重写 inflight 为剩余未投（journal）；进程
    在 claim/投递中被 kill（guard run_dispatch 120s、herdr 无超时）时，下一次
    flush 入口按 inflight 恢复并重投（at-least-once）；损坏 inflight 转人工。
    """
    path = prompt_queue_path(root, args.agent)
    lock_path = prompt_queue_lock_path(root, args.agent)
    if not path.is_file() and not prompt_queue_inflight_paths(root, args.agent):
        _print_flush_result(args, 0)
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        lock = crew_util.file_lock(lock_path)
    except OSError as exc:
        raise DispatchError(f"排队消息加锁失败（{lock_path}）：{exc}", 3) from exc
    with lock:
        restored = recover_prompt_inflight(root, args.agent)
        if restored:
            print(
                f"检测到中断残留 inflight，已恢复 {restored} 条"
                f"（at-least-once，可能重复投递）：{args.agent}",
                file=sys.stderr)
        queued = load_prompt_queue(path)
        if not queued:
            _print_flush_result(args, 0)
            return 0
        if prompt_queue_is_stale(queued, path):
            # T223：过期转人工时主动通知 sender，不等人工下一次 flush 才看见。
            _notify_stale_prompt_queue(root, args.agent, queued, path)
            raise DispatchError(
                f"排队消息已过期（> {PROMPT_QUEUE_MAX_AGE_SECONDS}s，"
                f"降级人工确认后重投；已主动通知 sender）：{path}", 2)
        inflight = path.with_name(
            f"{path.name}.inflight-{os.getpid()}-{time.time_ns()}")
        os.replace(path, inflight)
    delivered, deferred = _flush_deliver_queue(
        args, info, root, queued, inflight, path)
    deferred_items = [item for item, _reason in deferred]
    _restore_prompt_queue(path, inflight, deferred_items)
    details = "；".join(
        f"task={item.get('task')}：{reason}" for item, reason in deferred)
    if deferred:
        # T223/T334：已知/最后已知高 ctx 被拒（含混合队列部分被拒）必须非 0
        # 并逐条给原因；仅最后已知 <40% 或确无记录才按未知放行并审计。
        if delivered:
            head = (f"已重投 {delivered} 条，但仍有 {len(deferred)} 条被 ctx "
                    "门拒绝（已保留排队）")
        else:
            head = "排队消息均被 ctx 门拒绝（已保留排队）"
        raise DispatchError(f"{head}：{args.agent}；{details}", 1)
    _print_flush_result(args, delivered)
    return 0



def _flush_deliver_queue(args: argparse.Namespace, info: dict, root: Path,  # noqa: C901, PLR0913
                         queued: list[dict], inflight: Path,
                         path: Path) -> tuple[int, list[tuple[dict, str]]]:
    """逐条投递认领队列；单项 ctx 被拒保留排队，异常并回。

    T223/T334：返回 (投递数, [(暂缓项, 拒绝原因)])；队列项 ctx 无新鲜读数时
    先按最后已知水位过阈值门，未达线/无记录才放行并审计 ctx_unknown_allowed=1。
    """
    delivered = 0
    handled = 0
    # 单项 ctx 被拒、保留排队的消息 + 原因（按原顺序）
    deferred: list[tuple[dict, str]] = []
    focused_empty: bool | None = None
    try:
        # T135：窗口内已投过的同 task+正文跳过，防队列重投与人工重投叠发。
        seen = recent_prompt_digests(root, args.agent)
        # T176 A2：该 task 已有 done 回执 → 排队项即时转换，不再重投叫醒。
        done = dispatch_dedupe.done_tasks(crew_dir(root))
        for index, item in enumerate(queued):
            item_compact = bool(item.get("compact"))
            # T144/P2-2：ctx 门按队列项逐条判定——compact 项豁免、普通项照常拒，
            # 不再用整批 flush 参数（否则 --flush --compact 会把豁免套给普通消息）。
            # T223/T334 口径：队列项 ctx 无新鲜读数时先按最后已知水位过阈值门，
            # 未达线/无记录才放行并审计（source 随队列项落盘）；已知数值仍走阈值门。
            item_source = str(item.get("source") or "enqueue")
            try:
                ctx_note = _prompt_check_ctx(
                    args, info, root, compact=item_compact,
                    task=item.get("task"), source=item_source)
            except DispatchError as exc:
                # P2-B：环境错误（herdr agent list 不可用等，rc=3）立即中止整批，
                # 不当作单项 ctx 拒绝——投递通道本身不可用，继续只会误判。
                if exc.code == 3:
                    raise
                # T144/P2-1：单项被 ctx 拒不再中止整批——保留排队、继续投后面的项，
                # 否则 [普通, compact] 里 compact 永远投不出去（混合队列饿死）。
                deferred.append((item, str(exc)))
                print(
                    f"跳过被 ctx 门拒绝的排队消息（保留排队）：{args.agent} "
                    f"task={item.get('task')}：{exc}", file=sys.stderr)
            else:
                if focused_empty is None:
                    # P2-3：聚焦/审批拒绝行复用逐项判定的实际 ctx 读数，不再用占位串。
                    focused_empty = _prompt_check_focus(args, info, ctx_note, True, root)
                    _prompt_check_approvals(args, info, ctx_note, True, root)
                if dispatch_dedupe.queue_item_is_done(item, done):
                    _log_queue_done_skip(root, args.agent, item)
                elif _flush_deliver_one(args, info, ctx_note, root, item,
                                        focused_empty, seen,
                                        compact=item_compact):
                    delivered += 1
            handled = index + 1
            pending = [entry for entry, _reason in deferred] + queued[handled:]
            if pending:
                # journal：每处理一条后原子收缩 inflight；中断后按剩余恢复。
                write_json_atomic(
                    inflight, {"agent": args.agent, "messages": pending})
            else:
                inflight.unlink(missing_ok=True)
    except (DispatchError, OSError) as exc:
        _restore_prompt_queue(
            path, inflight,
            [entry for entry, _reason in deferred] + queued[handled:])
        if isinstance(exc, OSError):
            raise DispatchError(
                f"排队 journal 写入失败，已并回队列：{exc}", 1) from exc
        raise
    return delivered, deferred



def _log_queue_done_skip(root: Path, agent: str, item: dict) -> None:
    """T176 A2：排队项因该 task 已有 done 回执被丢弃，留审计行。"""
    append_log(root, {
        "ts": utc_now(), "action": "prompt", "agent": agent,
        "task": item.get("task"), "delivery": "none",
        "result": "queue-done-skip",
        "reason": "该 task 已有 done 回执，丢弃排队重投（不再重复叫醒）",
    })



def _print_flush_result(args: argparse.Namespace, delivered: int) -> None:
    if getattr(args, "json", False):
        print_json({"agent": args.agent, "flushed": delivered})
    elif delivered:
        print(f"已重投排队消息 {delivered} 条：{args.agent}")
    else:
        print(f"无排队消息：{args.agent}")



def _last_known_from_note(ctx_note: str) -> str:
    """从 ctx note 提取 last_known 标签（`73%` / `无`）。"""
    match = re.search(r"last_known=([^；;）)\s—（(]+)", str(ctx_note or ""))
    return match.group(1) if match else "无"


def _ctx_unknown_allowed(ctx_note: str) -> bool:
    return "未知放行" in str(ctx_note or "")


def _ctx_unknown_warning(agent: str, ctx_note: str) -> str:
    return (f"{agent} ctx 未知放行（last_known={_last_known_from_note(ctx_note)}），"
            "可能高水位，建议开工前确认")


def _audit_ctx_unknown_allowed(root: Path, agent: str, info: dict,  # noqa: PLR0913
                               task: str | None, source: str,
                               ctx_note: str) -> None:
    """T223/T334：ctx 未知放行的审计行（含 task/source/pane/last_known）。"""
    append_log(root, {
        "ts": utc_now(),
        "action": "prompt",
        "agent": agent,
        "role": info.get("role"),
        "runtime": info.get("runtime"),
        "delivery": "none",
        "focus": "ctx-unknown-allowed",
        "sender": sender_agent_name(),
        "task": task,
        "source": source,
        "pane": info.get("pane") or "—",
        "ctx": "unknown",
        "ctx_unknown_allowed": 1,
        "last_known": _last_known_from_note(ctx_note),
        "result": "ctx-unknown-allowed",
        "reason": ctx_note[:200],
    })



def _prompt_check_ctx(args: argparse.Namespace, info: dict, root: Path,  # noqa: PLR0913
                      *, compact: bool | None = None,
                      task: str | None = None,
                      source: str = "prompt") -> str:
    # T69①：worker ctx 阈值门（已知 >40% 拒新切片、≥60% 拒派关闭重建；helm
    # 豁免；firstmate 读 helm.ctxWarn/ctxHandoff 判定）。
    # 安全门（聚焦/审批）在其后照常。
    # S-4：超阈拒派必须落 agent-log（result=refused-ctx），事后可查。
    # T144/P2-2：flush 逐条传 compact/task（队列项语义），普通 prompt 缺省取 args。
    # T223/T334 口径：无新鲜 statusline 时先按最后已知水位过阈值门；未达线或
    # 确无记录才按未知放行并审计 ctx_unknown_allowed=1 + last_known 提醒。
    if compact is None:
        compact = bool(getattr(args, "compact", False))
    if task is None:
        task = getattr(args, "task", None)
    try:
        _ctx_ratio, ctx_note = check_worker_ctx(
            args.agent, info.get("role"),
            bool(getattr(args, "allow_unknown_ctx", False)), compact=compact,
            root=root)
        if _ctx_unknown_allowed(ctx_note):
            _audit_ctx_unknown_allowed(
                root, args.agent, info, task, source, ctx_note)
            print(f"dispatch: warning: {_ctx_unknown_warning(args.agent, ctx_note)}",
                  file=sys.stderr)
    except DispatchError as exc:
        # P2-B：环境错误（如 herdr agent list 不可用，rc=3）不是 ctx 拒绝，
        # 单独留痕，避免误记 refused-ctx。
        env_error = exc.code == 3
        row = {
            "ts": utc_now(),
            "action": "prompt",
            "agent": args.agent,
            "role": info.get("role"),
            "runtime": info.get("runtime"),
            "delivery": "none",
            "focus": "ctx-env-error" if env_error else "unchecked",
            "sender": sender_agent_name(),
            "task": task,
            "ctx": "env-error" if env_error else "refused-ctx",
            "receipt_required": None,
            "result": "ctx-env-error" if env_error else "refused-ctx",
            "reason": str(exc)[:200],
        }
        if compact:
            row["compact"] = 1
        append_log(root, row)
        raise
    return ctx_note



def _target_role(root: Path, target: str) -> str:
    """dispatch 注册表中的目标角色（未注册/不可读返回空串）。"""
    try:
        info = load_registry(root).get(target)
    except DispatchError:
        return ""
    return str((info or {}).get("role") or "") if isinstance(info, dict) else ""



def _audit_prompt_box(root: Path, target: str, verdict: dict, action: str,  # noqa: PLR0913
                      role: str | None = None,
                      extra: dict | None = None) -> None:
    try:
        crew = crew_dir(root)
    except CrewPathsError:
        return
    if role is None:
        role = _target_role(root, target)
    fields = {"entry": "dispatch", "role": str(role or "")}
    if extra:
        fields.update(extra)
    crew_prompt_box.audit(crew, target, verdict, action, fields)
    warning = crew_prompt_box.drift_warning(crew, verdict)
    if warning:
        print(warning, file=sys.stderr)



def _verdict_untrusted(verdict: dict) -> bool:
    """unknown/degraded/降级读屏：不可信，清空一次后可直接注入。"""
    if crew_prompt_box.is_degraded(verdict):
        return True
    return str(verdict.get("verdict") or "") in ("unknown", "degraded")



def _prompt_check_focus(args: argparse.Namespace, info: dict, ctx_note: str,
                        receipt_required: bool, root: Path) -> bool:
    """聚焦守卫；返回 True 表示「聚焦+输入区空（双采样）」放行并加醒目前缀。

    T132：开关 `guard.focusedEmptyInject` 对所有目标生效（不再限 helm）。
    """
    focused, focus_reason, _present = pane_focus_state(args.agent)
    if focused is True and crew_prompt_box.focused_empty_enabled(root):
        if pending_approval_for(args.agent):
            return False  # 审批硬门交给 _prompt_check_approvals 拒绝
        adapter = crew_prompt_adapters.adapter_for(
            args.agent, root=root,
            runtime=str(info.get("runtime") or ""))
        verdict = adapter.get_verdict(args.agent)
        empty = verdict.get("verdict") == "empty"
        if (not empty and _verdict_untrusted(verdict)
                and crew_prompt_adapters.clearable(verdict)):
            # P0：结构不确定（schema/交叉校验）清空一次后直接注入；硬门不碰。
            cleared, _meta = adapter.clear_input(args.agent)
            verdict = {**verdict, "rechecked": True,
                       "clear_ok": bool(cleared)}
            empty = bool(cleared)
            if not cleared:
                crew_prompt_adapters.record_inject_failure(
                    crew_dir(root), args.agent, runtime=adapter.runtime,
                    reason="clear-failed")
        _audit_prompt_box(root, args.agent, verdict,
                          "inject" if empty else "skip",
                          role=str(info.get("role") or ""))
        if empty:
            return True
        append_log(root, {
            "ts": utc_now(),
            "action": "prompt",
            "agent": args.agent,
            "role": info.get("role"),
            "runtime": info.get("runtime"),
            "delivery": "none",
            "focus": "focused",
            "focus_reason": verdict.get("reason"),
            "sender": sender_agent_name(),
            "task": getattr(args, "task", None),
            "ctx": ctx_note,
            "receipt_required": receipt_required,
            "result": "refused",
            "promptBox": {"verdict": verdict.get("verdict"), "action": "skip"},
        })
        raise DispatchError(
            f"目标 {args.agent} 的 pane 聚焦且输入区不可注入"
            f"（{verdict.get('reason')}）：已拒绝注入，避免并入 Captain 正在写的内容。"
            "请让 Captain 清空输入区或切走焦点后重试，"
            "或改用 crew msg write 落 inbox + 通知。", 2)
    if focused is not False:
        append_log(root, {
            "ts": utc_now(),
            "action": "prompt",
            "agent": args.agent,
            "role": info.get("role"),
            "runtime": info.get("runtime"),
            "delivery": "none",
            "focus": "focused" if focused else "unknown",
            "focus_reason": focus_reason or None,
            "sender": sender_agent_name(),
            "task": getattr(args, "task", None),
            "ctx": ctx_note,
            "receipt_required": receipt_required,
            "result": "refused",
        })
        if focused:
            raise DispatchError(
                f"目标 {args.agent} 的 pane 当前聚焦（Captain 正在使用）：已拒绝注入，"
                "避免覆盖输入。请让 Captain 切走焦点后重试，"
                "或改用 crew msg write 落 inbox + 通知。", 2)
        raise DispatchError(
            f"无法判定目标 {args.agent} 的 pane 聚焦状态（{focus_reason}）："
            "按 fail-safe 拒绝注入。先检查 `herdr pane list`，恢复后重试。", 2)
    return False



def _prompt_check_approvals(args: argparse.Namespace, info: dict, ctx_note: str,
                            receipt_required: bool, root: Path) -> None:
    approvals = pending_approval_for(args.agent)
    if not approvals:
        return
    first = approvals[0]
    age_minutes = int(first.get("age_seconds") or 0) // 60
    reason = (
        f"目标有未闭合审批（{args.agent}，callId {first.get('call_id') or '?'}，"
        f"tool={first.get('tool') or '?'}，等待 {age_minutes} 分钟）："
        "已拒绝注入，避免注入被审批对话框消费为批准。"
        "请先人工处置对话框，或改用 crew msg write 落 inbox + 通知。")
    append_log(root, {
        "ts": utc_now(),
        "action": "prompt",
        "agent": args.agent,
        "role": info.get("role"),
        "runtime": info.get("runtime"),
        "delivery": "inbox_fallback",
        "focus": "unfocused",
        "sender": sender_agent_name(),
        "task": getattr(args, "task", None),
        "ctx": ctx_note,
        "receipt_required": receipt_required,
        "result": "refused",
        "approvalPending": {
            "callId": first.get("call_id"),
            "tool": first.get("tool"),
            "ageSeconds": first.get("age_seconds"),
        },
    })
    herdr_notify("dispatch prompt 未注入", reason)
    raise DispatchError(reason, 2)



def _compact_refresh_log_fields(refresh: dict) -> dict:
    """T275/FB-157：compact 刷新等待结果的 agent-log 审计字段。"""
    fields: dict = {
        "compactRefresh": refresh.get("status"),
        "compactRefreshSeconds": refresh.get("waitedSeconds"),
    }
    if refresh.get("before") is not None:
        fields["compactCtxBefore"] = refresh["before"]
    if refresh.get("after") is not None:
        fields["compactCtxAfter"] = refresh["after"]
    if refresh.get("reason"):
        fields["compactRefreshNote"] = str(refresh["reason"])[:200]
    return fields



def _compact_refresh_hint(agent: str, refresh: dict) -> str:
    """T275/FB-157：刷新结果的下一步提示（空串=正常刷新）。"""
    status = refresh.get("status")
    before = refresh.get("beforeCtx") or "未知"
    after = refresh.get("afterCtx") or "未知"
    if status == "refreshed":
        after_ratio = refresh.get("after")
        if isinstance(after_ratio, (int, float)) and after_ratio > WORKER_CTX_COMPACT:
            return (f"刷新后 ctx 仍 {after}（>{WORKER_CTX_COMPACT:.0%}），普通派单仍会被拒；"
                    "请确认压缩是否生效或再次 compact。")
        return ""
    if status == "skipped":
        reason = refresh.get("reason") or "compact 刷新等待已关闭"
        return (f"compact 已投递但未确认状态行刷新（{reason}）；"
                "如需确认请稍后检查 statusline 或重投 --compact。")
    limit = refresh.get("timeoutSeconds", 0.0)
    return (
        f"compact 已投递但 ctx 状态行在 {limit:g}s 内未刷新"
        f"（当前 {after}，基线 {before}；{refresh.get('reason') or '未刷新'}）。"
        "请勿立即重试普通派单（仍会被 ctx 门拒绝）：等待约 5–10s 后重试派单，"
        f"或再次执行 `crew dispatch prompt --agent {agent} --compact` "
        "确认状态行（最多重试 2 次）；仍不刷新请检查 statusline/工位状态。")


def _print_compact_refresh(agent: str, refresh: dict, *, json_mode: bool) -> None:
    """T275/FB-157：compact 投递后刷新结果的明确输出/超时提示。"""
    status = refresh.get("status")
    hint = refresh.get("next") or _compact_refresh_hint(agent, refresh)
    if status == "refreshed":
        if not json_mode:
            before = refresh.get("beforeCtx") or "未知"
            after = refresh.get("afterCtx") or "未知"
            waited = refresh.get("waitedSeconds", 0.0)
            print(f"compact 已投递：{agent} ctx 状态行已刷新（{before} → {after}，"
                  f"等待 {waited}s）")
        if hint:
            print(f"dispatch: 警告：{agent} {hint}", file=sys.stderr)
        return
    print(f"dispatch: {agent}：{hint}", file=sys.stderr)



def _deliver_with_compact_refresh(args: argparse.Namespace, root: Path,
                                  message: str, focused_empty: bool,
                                  compact: bool) -> dict | None:
    """投递 herdr prompt；compact 模式先捕获 statusline 基线、投递后有界等待。"""
    if focused_empty and not compact:
        # T144：/compact 必须整条以斜杠开头才能被识别为命令，聚焦空输入也
        # 不能加叫醒前缀（否则会当成普通文本，压缩不执行）。
        message = crew_prompt_box.prefixed(message)
    baseline = worker_ctx_snapshot(args.agent, root) if compact else None
    run_herdr(["herdr", "agent", "prompt", args.agent, message])
    if not compact:
        return None
    return wait_compact_ctx_refresh(args.agent, root, baseline)


def _emit_prompt_result(args: argparse.Namespace,
                        compact_refresh: dict | None,
                        ctx_note: str = "") -> None:
    """普通提示/compact 刷新结果输出（JSON 与 human 口径）。"""
    if compact_refresh is not None:
        hint = _compact_refresh_hint(args.agent, compact_refresh)
        if hint:
            compact_refresh["next"] = hint
    unknown_warning = (_ctx_unknown_warning(args.agent, ctx_note)
                       if _ctx_unknown_allowed(ctx_note) else "")
    if args.json:
        payload = {"agent": args.agent, "result": "ok", "delivery": "herdr"}
        if compact_refresh is not None:
            payload["compactRefresh"] = compact_refresh
        if unknown_warning:
            payload["ctx_unknown_allowed"] = 1
            payload["last_known"] = _last_known_from_note(ctx_note)
            payload["ctx_warning"] = unknown_warning
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(f"已发送提示：{args.agent}")
        if unknown_warning:
            print(f"警告：{unknown_warning}")
    if compact_refresh is not None:
        _print_compact_refresh(args.agent, compact_refresh, json_mode=args.json)


def _prompt_deliver(args: argparse.Namespace, info: dict, ctx_note: str,  # noqa: PLR0913
                    receipt_required: bool, root: Path, message: str,
                    *, focused_empty: bool = False, task: str | None = None,
                    queued_flush: bool = False,
                    compact: bool | None = None,
                    source: str = "prompt",
                    quiet: bool = False,
                    dispatch_id: str | None = None) -> dict | None:
    # T236：prompt 三处校验之二——herdr 注入前复检（普通投递与 flush 共用）。
    _repo_guard_prompt(args, root)
    digest = message_digest(message)  # 前缀前计算，与队列 flush 去重同口径
    if compact is None:
        compact = bool(getattr(args, "compact", False))
    compact_refresh = _deliver_with_compact_refresh(
        args, root, message, focused_empty, compact)
    task_value = task if task is not None else getattr(args, "task", None)
    row = {
        "ts": utc_now(),
        "action": "prompt",
        "agent": args.agent,
        "role": info.get("role"),
        "runtime": info.get("runtime"),
        "delivery": "herdr",
        "focus": "focused-empty" if focused_empty else "unfocused",
        "sender": sender_agent_name(),
        "task": task_value,
        "ctx": ctx_note,
        "receipt_required": receipt_required,
        "message_digest": digest,
        "source": source,
        "result": "ok",
        **_repo_guard_log_fields(args),
    }
    if queued_flush:
        row["queuedFlush"] = True
    if compact:
        row["compact"] = 1
        if compact_refresh is not None:
            row.update(_compact_refresh_log_fields(compact_refresh))
    append_log(root, row)
    if dispatch_id:
        dispatch_dedupe.mark(crew_dir(root), dispatch_id, "delivered")
    # T145：任务级派单标记——guard 以「当前任务最近一次标记」为首报窗口起点，
    # 复用工位不重新 start 也能识别新任务首报；无 task 的提示（如 /compact）不落。
    # P1-1（评审第 1 轮）：flush/queuedFlush 是首报窗口内的重投，不构成任务级
    # 起点（与 `_worker_task_starts` 排除 queuedFlush 同口径）——否则标记会把
    # 首报窗口推到重投时刻，已完工报告类工位的完工回执会被误判为首报。
    if str(task_value or "").strip() and not queued_flush:
        append_log(root, {
            "ts": utc_now(),
            "action": "task-marker",
            "agent": args.agent,
            "role": info.get("role"),
            "runtime": info.get("runtime"),
            "delivery": "task-marker",
            "focus": "task-inject",
            "kind": "task-dispatch",
            "sender": sender_agent_name(),
            "task": task_value,
            "result": "ok",
        })
    if quiet:
        return compact_refresh
    _emit_prompt_result(args, compact_refresh, ctx_note=ctx_note)
    return compact_refresh
