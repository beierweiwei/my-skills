"""Guard 值守 mixin：worker_signals 职责（自 crew-guard 迁入）。"""

from __future__ import annotations

import json
import re
from pathlib import Path

from ..core import protocol as crew_protocol
from ..core import util as crew_util
from . import wake_edge as crew_wake_edge
from . import wake_stall as crew_wake_stall
from .constants import (
    STALL_MIN_SECONDS,
    utc_now,
)
from .helpers import (
    is_probe_agent,
    parse_iso_ts,
)
from .runtime import herdr_notify


class WorkerSignalsMixin:
    def _track_agent_idle(self, agents: list[dict], now: float) -> None:
        """维护工位 idle/done 起始时间表；状态回 working/blocked 或工位消失时清除。
        重启后从重启时刻保守起算（多等一个观察窗，不误叫正常回合间隙）。"""
        seen: set[str] = set()
        for agent in agents:
            name = str(agent.get("name") or "")
            if not name:
                continue
            seen.add(name)
            if str(agent.get("agent_status") or "") in ("idle", "done"):
                self.agent_idle_since.setdefault(name, now)
            else:
                self.agent_idle_since.pop(name, None)
        for name in list(self.agent_idle_since):
            if name not in seen:
                del self.agent_idle_since[name]

    def _read_cursor_ids(self) -> set[str]:
        """已读游标 id 集合；缺失/损坏按全量未读处理（fail-safe，与 crew-msg 同口径）。"""
        try:
            cursor = json.loads(
                (self.crew_dir / "inbox-read-cursor.json").read_text(encoding="utf-8"))
            return {str(k) for k in (cursor.get("read") or {})}
        except (OSError, ValueError, AttributeError):
            return set()

    def _inbox_receipts(self) -> list[dict]:
        try:
            paths = sorted((self.crew_dir / "inbox").glob("*.json"))
        except OSError:
            return []
        out: list[dict] = []
        for path in paths:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                out.append(data)
        return out

    def _unread_inbox_receipts(self) -> list[dict]:
        """本 crew inbox 未消费回执（按 crew-msg 只读游标判定；guard 不代标读）。"""
        read_ids = self._read_cursor_ids()
        return [data for data in self._inbox_receipts()
                if str(data.get("receipt_id") or "") not in read_ids]

    @staticmethod
    def _is_task_start_row(row: dict) -> bool:
        """T141/T332：start 或非队列重投/非 compact 的成功派单行才算任务起点。"""
        if row.get("action") == "start":
            return True
        return (row.get("action") == "prompt"
                and row.get("result") in ("ok", "queued")
                and not row.get("queuedFlush")
                and not row.get("compact"))

    def _worker_task_starts(self, names: set[str]) -> dict[str, float]:
        """各 worker 当前任务起点（agent-log 最近一次 start / 成功派单 ts）。

        T141 残余：队列重投（`queuedFlush`）不推进任务起点——它只是把首报窗口
        内已派单的同一工单补投，若算新起点会把已完成回执挤到起点之前而误催。
        T332：`/compact` 投递不是新任务，同样不推进起点（防已完成回执被挤出窗口）。
        新工单的起点仍由入队行（result=queued）或正常派单行给出。
        """
        wanted = {name for name in names if name}
        found: dict[str, float] = {}
        if not wanted:
            return found
        try:
            lines = (self.crew_dir / "agent-log.jsonl").read_text(
                encoding="utf-8").splitlines()
        except OSError:
            return found
        for line in reversed(lines):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            name = str(row.get("agent") or "")
            if name not in wanted or name in found:
                continue
            if not self._is_task_start_row(row):
                continue
            ts = parse_iso_ts(row.get("ts"))
            if ts is not None:
                found[name] = ts
            if len(found) == len(wanted):
                break
        return found

    def _worker_has_current_receipt(self, name: str,
                                    since: float | None) -> bool:
        """该 worker 对本轮任务是否有回执（T111/P1-2）。

        判定：任一未读回执，或 ts ≥ 本轮任务起点（start/成功派单）的回执。
        历史已读回执不算，避免复用工位的旧回执掩盖本次无回执。
        """
        read_ids = self._read_cursor_ids()
        for data in self._inbox_receipts():
            if str(data.get("from") or "") != name:
                continue
            receipt_id = str(data.get("receipt_id") or "")
            if receipt_id and receipt_id not in read_ids:
                return True
            if since is not None:
                ts = parse_iso_ts(data.get("ts"))
                if ts is not None and ts >= since:
                    return True
        return False

    @staticmethod
    def _is_evidence_path(path: str) -> bool:
        """T143：证据落点路径（任一 `evidence/` 目录段）不是交付改动。

        覆盖 receipts.md 的证据落点：`.planning/**/evidence/**`、
        `docs/evidence/**`；首报常把首报文件列进 changed_files。
        """
        parts = str(path or "").strip().replace("\\", "/").split("/")
        return "evidence" in [part for part in parts if part]

    @staticmethod
    def _receipt_is_done(receipt: dict) -> bool:
        return str(receipt.get("status") or "") == "done"

    def _evidence_file_exists(self, ref: object,
                              cwd: str | None = None) -> bool:
        """T143/P2-1：报告类 evidence 须指向项目内 `docs/`/`.planning/` 文件。

        支持 `report:<路径>` 前缀与「（N 行 / M 字节）」注记；按项目根与工位
        cwd 解析并 resolve，穿越后越出允许目录（或目录不存在）不算交付。
        收窄自证面：任意路径/常量串不能算报告交付。
        """
        text = str(ref or "").strip()
        for prefix in ("report:", "evidence:", "commit:", "receipt:",
                       "changelog:"):
            if text.startswith(prefix):
                text = text[len(prefix):].strip()
                break
        text = re.split(r"[\s（(]", text, maxsplit=1)[0]
        if not text:
            return False
        path = Path(text)
        bases = [self.root] + ([Path(cwd)] if cwd else [])
        for base in bases:
            try:
                base = base.resolve()
                candidate = (path if path.is_absolute()
                             else base / path).resolve()
            except (OSError, RuntimeError):
                continue
            if not candidate.is_file():
                continue
            for allowed in self.EVIDENCE_ALLOWED_DIRS:
                allowed_root = (base / allowed).resolve()
                if (candidate == allowed_root
                        or allowed_root in candidate.parents):
                    return True
        return False

    def _is_first_report_review_delivery(self, receipt: dict) -> bool:
        """T172/FB-109：首条 review 完工回执——completion=complete 且有固定评审 commit。

        只收 review；ops/audit/scout/investigation 首报仍按首报（T143）。无
        review_commit/commit 的 review 首报同样按首报，避免把「刚就位」当交付。
        """
        return (str(receipt.get("kind") or "") == "review"
                and str(receipt.get("completion") or "") == "complete"
                and bool(str(receipt.get("review_commit") or "").strip()
                         or str(receipt.get("commit") or "").strip()))

    def _is_first_report_delivery(self, receipt: dict) -> bool:
        """T143/P1-1/T242：首注入后第一条回执＝首报，只认 commit（新回执口径）。

        新回执 worker 自行提交，commit 为主判据；旧回执无 commit 时兼容读
        非证据 changed_files。仅 evidence 路径（含报告类 kind）不能让首报计
        交付——真实首报常把首报文件写进证据目录且 evidence 指向它。报告类
        交付只在首报之后成立。
        """
        if not self._receipt_is_done(receipt):
            return False
        if str(receipt.get("commit") or "").strip():
            return True
        for path in receipt.get("changed_files") or []:
            text = str(path).strip()
            if text and not self._is_evidence_path(text):
                return True
        return False

    def _is_work_receipt(self, receipt: dict,
                         cwd: str | None = None) -> bool:
        """T143/T242 新派单判据：status=done 且（commit，或旧回执非证据 changed_files）。

        `evidence[]` 与 `evidence/` 目录段路径不算交付（p2 两工位首报带证据
        路径被当成已交付、停住后不催）。报告类回执（review/audit/scout/
        investigation/ops）的交付物就是报告本身，evidence 指向存在的文件时
        计交付；work/design 仍须 commit（T242 新回执）或旧 changed_files。
        """
        if not self._receipt_is_done(receipt):
            return False
        if str(receipt.get("commit") or "").strip():
            return True
        for path in receipt.get("changed_files") or []:
            text = str(path).strip()
            if text and not self._is_evidence_path(text):
                return True
        if str(receipt.get("kind") or "") in self.REPORT_RECEIPT_KINDS:
            return any(self._evidence_file_exists(ref, cwd)
                       for ref in receipt.get("evidence") or [])
        return False

    @classmethod
    def _is_legacy_work_receipt(cls, receipt: dict) -> bool:
        """T143 兼容：无首注入标记的旧派单沿用证据优先（不误催已完成）。

        兼容路径只覆盖 qoder/opencode 旧派单与更早日志——claude 自 2.2.44
        起首注入即记 `focus=first-inject`，旧 claude 工位同样走收紧判据。
        """
        if not cls._receipt_is_done(receipt):
            return False
        if receipt.get("changed_files"):
            return True
        if str(receipt.get("commit") or "").strip():
            return True
        return bool(receipt.get("evidence"))

    def _latest_first_inject_ts(self, name: str) -> float | None:
        """T143/P1-1：该工位最近一次派单首注入时间（无标记返回 None）。

        首注入行由 dispatch 写 agent-log（focus=first-inject；T143 起带
        kind=first-report，兼容 task=first-report）。用它锁定首注入后的
        第一条回执＝首报，不做时间窗口丢弃（完工回执可能早于首条实际投递）。
        """
        try:
            lines = (self.crew_dir / "agent-log.jsonl").read_text(
                encoding="utf-8").splitlines()
        except OSError:
            return None
        for line in reversed(lines):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or row.get("agent") != name:
                continue
            if row.get("action") != "prompt":
                continue
            if not (str(row.get("focus") or "") == "first-inject"
                    or str(row.get("kind") or "") == "first-report"
                    or str(row.get("task") or "") == "first-report"):
                continue
            ts = parse_iso_ts(row.get("ts"))
            if ts is not None:
                return ts
        return None

    def _latest_task_dispatch(self, name: str) -> tuple[float | None, str]:  # noqa: C901
        """T145：该工位最近一次「直投」任务级派单标记（ts, task）。

        dispatch 实际投递带 task 的提示后落 `action=task-marker`/
        `focus=task-inject`/`kind=task-dispatch` 行；复用工位（同名重派、不重新
        start）没有新的 first-inject，用该行作为任务级首报窗口起点。

        P1-1：flush/queuedFlush 是首报窗口内重投，不构成任务级起点（与
        `_worker_task_starts` 排除 queuedFlush 同口径）。dispatch 已不在 flush
        路径落新标记；对修复前落盘或外部合成的「与 queuedFlush 投递同刻
        （≤2s、同 task）」标记，同样跳过——否则窗口会被推到重投时刻，已完工
        报告类工位的完工回执会被误判为首报。
        """
        try:
            lines = (self.crew_dir / "agent-log.jsonl").read_text(
                encoding="utf-8").splitlines()
        except OSError:
            return None, ""
        flush_rows: list[tuple[float, str]] = []
        markers: list[tuple[float, str]] = []
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or row.get("agent") != name:
                continue
            ts = parse_iso_ts(row.get("ts"))
            if ts is None:
                continue
            task = str(row.get("task") or "").strip()
            if row.get("action") == "prompt" and row.get("queuedFlush"):
                flush_rows.append((ts, task))
            elif (row.get("action") == "task-marker"
                    and str(row.get("focus") or "") == "task-inject"):
                markers.append((ts, task))
        for ts, task in reversed(markers):
            if not task:
                continue
            if any(
                    abs(ts - flush_ts) <= self.TASK_MARKER_FLUSH_TOLERANCE
                    and (not flush_task or flush_task == task
                         or self._receipt_task_matches(task, flush_task)
                         or self._receipt_task_matches(flush_task, task))
                    for flush_ts, flush_task in flush_rows):
                continue
            return ts, task
        return None, ""

    @staticmethod
    def _receipt_task_matches(receipt_task: str, task_id: str) -> bool:
        """回执 task 是否归属当前任务（等值或带分隔后缀，避免 T1 误配 T145）。"""
        text = str(receipt_task or "").strip()
        task = str(task_id or "").strip()
        if not text or not task:
            return False
        if text == task:
            return True
        if not text.startswith(task):
            return False
        rest = text[len(task):len(task) + 1]
        return bool(rest) and not rest.isalnum()

    @staticmethod
    def _first_report_fingerprint(receipt: dict) -> tuple[str, tuple[str, ...]]:
        """T145/P2-2：回执内容指纹（summary + evidence 集合），用于确认重复投递。

        evidence 容错归一：数组按元素、字符串按单条、None/缺失为空集合
        （T150/P2-3：旧码对字符串逐字符迭代，指纹失真）。
        """
        summary = str(receipt.get("summary") or "").strip()
        raw = receipt.get("evidence")
        if isinstance(raw, str):
            items = [raw]
        elif isinstance(raw, (list, tuple)):
            items = list(raw)
        elif raw is None:
            items = []
        else:
            items = [raw]
        evidence = tuple(sorted(str(item).strip() for item in items))
        return summary, evidence

    def _is_duplicate_first_report(self, receipt: dict, first_report: dict | None,
                                   task_id: str) -> bool:
        """T145/P2-2：仅当与窗口首报内容一致时判为重复投递（不计交付）。

        评审第 2 轮指出：按 summary 含「首报」文本单向判定会反向误伤
        report-kind 完工回执（无 commit、仅带有效 evidence）。改为内容关联：
        同 task、同 summary、同 evidence 且双方都无 commit/非证据路径
        changed_files 才排除；report-kind 完工回执即使 summary 含「首报」
        也优先按交付（`_is_work_receipt`）。
        """
        if not task_id or not isinstance(first_report, dict):
            return False
        if not self._receipt_task_matches(
                str(receipt.get("task") or ""), task_id):
            return False
        if (self._is_first_report_delivery(receipt)
                or self._is_first_report_delivery(first_report)):
            return False
        return (self._first_report_fingerprint(receipt)
                == self._first_report_fingerprint(first_report))

    def _worker_receipt_state(self, name: str, since: float | None,  # noqa: C901, PLR0912
                              cwd: str | None = None) -> tuple[bool, bool]:
        """T143/T145：一次扫描返回（本任务有工作回执, 最近回执 blocked/captain）。

        首报窗口起点＝工位首注入与「直投」任务级派单标记（`focus=task-inject`，
        flush 重投不算，见 `_latest_task_dispatch`）的较晚者；有任务级标记时
        首报候选须归属当前 task（P2-2）。窗口内第一条回执＝首报：只认 commit/
        非证据 changed_files，报告类 evidence 不在首报生效（真实首报会把首报
        文件写进证据目录）。首报之后的回执按收紧判据（`_is_work_receipt`，含
        报告类 evidence），仅当与窗口首报内容一致（同 task/summary/evidence）
        时才按重复投递排除（`_is_duplicate_first_report`，report-kind 完工
        回执即使 summary 含「首报」也按交付）；首条 review 完工回执（显式
        completion=complete 且带 review_commit/commit）即使位于首报位也按
        工作回执认报告交付（T172）；其余报告类/无 commit 首报维持首报语义。
        无标记的旧派单（qoder/opencode）沿用证据优先。P2-3：最近一条回执（本任务起点后）为
        blocked/captain 的工位不再收停滞催办。
        """
        if since is None:
            return False, False
        task_inject_at, task_id = self._latest_task_dispatch(name)
        inject_marks = [ts for ts in (self._latest_first_inject_ts(name),
                                      task_inject_at) if ts is not None]
        inject_at = max(inject_marks) if inject_marks else None
        receipts = [data for data in self._inbox_receipts()
                    if str(data.get("from") or "") == name]
        first_report_rid = ""
        first_report: dict | None = None
        if inject_at is not None:
            candidates = []
            for index, data in enumerate(receipts):
                # P2-2：有任务级标记时首报候选须归属当前 task；否则并行多任务
                # 时旧任务回执会占住「首报位」，把新任务首报误当工作回执。
                if task_id and not self._receipt_task_matches(
                        str(data.get("task") or ""), task_id):
                    continue
                ts = parse_iso_ts(data.get("ts"))
                if ts is not None and ts >= inject_at:
                    candidates.append((ts, index, data))
            if candidates:
                _, _, first = min(candidates, key=lambda item: item[:2])
                first_report_rid = str(first.get("receipt_id") or "")
                first_report = first
        has_work = False
        latest_ts = None
        latest_status = ""
        for data in receipts:
            ts = parse_iso_ts(data.get("ts"))
            if ts is None:
                continue
            if latest_ts is None or ts > latest_ts:
                latest_ts, latest_status = ts, str(data.get("status") or "")
            if ts < since:
                continue
            if inject_at is None:
                matched = self._is_legacy_work_receipt(data)
            elif (first_report_rid
                    and str(data.get("receipt_id") or "") == first_report_rid):
                # T172/FB-109：仅 review 完工回执（显式 completion=complete
                # 且带 review_commit/commit）在任务窗口首条也按工作回执认交付；
                # 其余报告类首报（ops/audit/scout/investigation）与无 commit 的
                # review 首报维持首报语义，停摆仍催（T143）。
                if self._is_first_report_review_delivery(data):
                    matched = self._is_work_receipt(data, cwd)
                else:
                    matched = self._is_first_report_delivery(data)
            else:
                matched = self._is_work_receipt(data, cwd)
                if matched and self._is_duplicate_first_report(
                        data, first_report, task_id):
                    matched = False
            if matched:
                has_work = True
        blocked = (latest_ts is not None and latest_ts >= since
                   and latest_status in ("blocked", "captain"))
        return has_work, blocked

    def _audit_agent_log(self, action: str, name: str, **fields) -> None:
        """T141：停滞判定审计行落 agent-log（stall-detect/skip/inject/escalate）。"""
        row = {"ts": utc_now(), "action": action, "agent": name,
               "caller": "guard", **fields}
        try:
            path = self.crew_dir / "agent-log.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError as exc:
            self.log(f"agent-log 审计写入失败（{action}/{name}）：{exc}")

    def _worker_output_fingerprint(self, agent: dict) -> str | None:
        """T141：输出指纹优先 herdr completion_seq；无 seq 返回 None 不重投。

        不用 pane 文本：提示框/时钟等易变内容会让指纹每轮变化，导致永不触发
        或误触发；无 seq 时保守放弃（少催无害）。
        """
        seq = agent.get("completion_seq")
        if isinstance(seq, int):
            return f"seq:{seq}"
        return None

    def _task_signals(self, tasks: dict, guard_state: dict) -> dict[str, list[float]]:  # noqa: C901, PLR0912
        """W2 heartbeat 五源归并：agent-log / registry lastSeen / completion_seq。

        回执 ts 与状态迁移 ts 由 crew_protocol.reconcile 直接读取；此处只补齐
        guard 侧可观测的运行时信号。registry 的 lastSeen 兼作 pane 存活代理
        （pane mtime 在 herdr 内部，guard 不直读）。
        """
        owner_to_task = {
            str(rec.get("owner")): task_id for task_id, rec in tasks.items()
            if rec.get("owner")}
        if not owner_to_task:
            return {}
        raw: dict[str, list[float]] = {}
        log_path = self.crew_dir / "agent-log.jsonl"
        if log_path.is_file():
            try:
                size = log_path.stat().st_size
                with open(log_path, "rb") as fh:
                    fh.seek(max(0, size - 262144))
                    chunk = fh.read().decode("utf-8", errors="replace")
                for line in chunk.splitlines():
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    agent = str(row.get("agent") or "")
                    if agent not in owner_to_task:
                        continue
                    ts = crew_protocol.parse_ts(row.get("ts"))
                    if ts is not None:
                        raw.setdefault(agent, []).append(ts)
            except OSError:
                pass
        registry_path = self.crew_dir / "registry.json"
        if registry_path.is_file():
            try:
                data = json.loads(registry_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            entries = data.get("slots") if isinstance(data.get("slots"), dict) else data
            for slot in owner_to_task:
                entry = entries.get(slot)
                if not isinstance(entry, dict):
                    continue
                for key in ("lastSeen", "last_seen", "heartbeatAt", "updated"):
                    ts = crew_protocol.parse_ts(entry.get(key))
                    if ts is not None:
                        raw.setdefault(slot, []).append(ts)
                        break
                seq = entry.get("completionSeq", entry.get("completion_seq"))
                if seq is None:
                    continue
                stored = (guard_state.get("_completion") or {}).get(slot)
                if stored is None:
                    guard_state.setdefault("_completion", {})[slot] = str(seq)
                elif str(seq) != str(stored):
                    guard_state["_completion"][slot] = str(seq)
                    raw.setdefault(slot, []).append(self.clock())
        return {task_id: raw.get(owner, [])
                for owner, task_id in owner_to_task.items()}

    def _scan_task_protocol(self, now: float) -> None:
        """W2 shadow 双写：lease/心跳/对账事件；永不写 accepted/rejected。"""
        try:
            events = crew_protocol.read_events(self.crew_dir)
        except crew_protocol.CorruptEventLog as exc:
            self.log(f"任务协议跳过：事件日志损坏（{exc}）")
            return
        tasks = crew_protocol.derive_state(events)["tasks"]
        if not tasks:
            return
        mode = crew_protocol.protocol_mode(self.root)
        receipts = self._inbox_receipts()
        state_path = self.crew_dir / "task-protocol-guard.json"
        try:
            guard_state = (json.loads(state_path.read_text(encoding="utf-8"))
                           if state_path.is_file() else {})
        except (OSError, ValueError):
            guard_state = {}
        signals = self._task_signals(tasks, guard_state)
        result = crew_protocol.reconcile(
            events, receipts, now=now,
            lease_seconds=crew_protocol.lease_minutes(self.root) * 60,
            signals=signals, guard_state=guard_state, notify=(mode == "on"))
        appended = 0
        for event in result["events"]:
            if crew_protocol.append_event(self.crew_dir, event):
                appended += 1
        if appended or result["notify"]:
            crew_util.atomic_write_json(state_path, result["state"])
            self.log(
                f"task-protocol[{mode}]: +{appended} event(s), "
                f"{len(result['notify'])} notice(s)")
        for notice in result["notify"]:
            self.log(f"task-protocol 告警：{notice['target']} {notice['message']}")
            herdr_notify("任务协议", notice["message"])

    def _worker_has_prompt_since(self, name: str, since: float) -> bool:
        """T327：该工位自任务起点以来有成功投递的 prompt（idle 勿误催刚就位工位）。"""
        try:
            lines = (self.crew_dir / "agent-log.jsonl").read_text(
                encoding="utf-8").splitlines()
        except OSError:
            return False
        for line in reversed(lines):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or str(row.get("agent") or "") != name:
                continue
            ts = parse_iso_ts(row.get("ts"))
            if ts is not None and ts < since:
                continue
            if (row.get("action") == "prompt"
                    and row.get("result") in ("ok", "queued")
                    and not row.get("compact")):
                return True
        return False

    def _stalled_candidate(self, agent: dict, registry: dict,
                           queued: set[str]) -> bool:
        """T141/T327 停滞候选门：done/idle + 本任务无工作回执 + 安全边界豁免。"""
        name = str(agent.get("name") or "").strip()
        if not name or name in queued:
            return False
        status = str(agent.get("agent_status") or "")
        if status not in ("done", "idle"):
            return False
        info = registry.get(name) if isinstance(registry, dict) else None
        role = (str(info.get("role") or "").strip().lower()
                if isinstance(info, dict) else "")
        if role in ("helm", "firstmate") or is_probe_agent(agent):
            return False
        start = self._worker_task_starts({name}).get(name)
        if start is None:
            return False
        # T143：首报不算交付，停住仍要催；工作回执按收紧判据免催。
        # P2-3：最近回执 blocked/captain 的工位不再收提醒/升级。
        has_work, receipt_blocked = (
            self._worker_receipt_state(name, start, agent.get("cwd")))
        if receipt_blocked or has_work:
            return False
        return not (status == "idle"
                    and not self._worker_has_prompt_since(name, start))

    def _scan_stalled_workers(self, workers: list[dict], registry: dict,
                              now: float) -> None:
        """T141/T327：done|idle 且本任务无工作回执、输出未变 ≥ 阈值 → 限次提醒/升级。

        判定顺序：done/idle → 非探针、非编排角色 → 有任务起点（idle 另须有成功
        派单 prompt，避免刚就位工位误催）→ 本任务无工作回执（首报不计）→
        completion_seq 连续未变。到点后先复用未消费唤醒的聚焦/审批 defer 门：
        被延后只审计、不注入、不耗重试。重投间隔同为 STALL_MIN_SECONDS，最多
        STALL_RETRY_MAX 次；仍未响应 notify 升级一次。
        """
        queued = self._queued_prompt_agents()
        for agent in workers:
            name = str(agent.get("name") or "").strip()
            if not name:
                continue
            if not self._stalled_candidate(agent, registry, queued):
                self.stall_watch.pop(name, None)
                continue
            fingerprint = self._worker_output_fingerprint(agent)
            if fingerprint is None:
                continue
            entry = self.stall_watch.get(name)
            if entry is None or entry.get("fingerprint") != fingerprint:
                # 新输出或首次观察：静默重置计时（不逐轮记日志，避免回合间隙刷屏）。
                self.stall_watch[name] = {
                    "fingerprint": fingerprint, "since": now, "last_at": now,
                    "retries": 0, "escalated": False,
                    "detected": False, "skipReason": ""}
                continue
            self._advance_stalled_worker(agent, name, entry, fingerprint, now)
        seen = {str(agent.get("name") or "").strip() for agent in workers}
        for name in list(self.stall_watch):
            if name not in seen:
                self.stall_watch.pop(name, None)

    def _stall_engine_step(self, agent: dict, name: str, entry: dict,  # noqa: PLR0913
                           fingerprint: str, defer_reason: str | None,
                           now: float) -> None:
        """旧动作完全让位；引擎每工位至多一次注入。异常审计+告警。"""
        try:
            pass
            crew_wake_stall.process(
                self, name=name, agent=agent, entry=entry,
                fingerprint=fingerprint, defer_reason=defer_reason, now=now)
            self._stall_error_streak = 0
            return
        except Exception as exc:  # noqa: BLE001 - 不得静默丢停滞重投
            self._stall_error_streak = int(
                getattr(self, "_stall_error_streak", 0)) + 1
            self.log(f"stall 引擎异常：{type(exc).__name__}: {exc}")
            message = (f"stall 引擎异常（{type(exc).__name__}），"
                       f"{name} 停滞重投本轮跳过")
            try:
                pass
                crew_wake_edge.audit_event(self.crew_dir, {
                    "ts": now, "kind": "wake-engine-error",
                    "channel": "stall-reinject", "event_id":
                    f"stall:{name}|{fingerprint}", "error": type(exc).__name__})
                self._write_notification(message, receipt_required=True)
                self._notify_logged("guard 停滞引擎异常", message,
                                    "stall-engine-error")
            except Exception:  # noqa: BLE001, S110
                pass

    def _advance_stalled_worker(self, agent: dict, name: str, entry: dict,
                                fingerprint: str, now: float) -> None:
        """T141：单个停滞工位到点处置（defer 安全门 → 限次重投 → 升级）。"""
        if entry.get("escalated"):
            return
        due_at = max(float(entry.get("since") or now),
                     float(entry.get("last_at") or 0.0)) + STALL_MIN_SECONDS
        if now < due_at:
            return
        retries = int(entry.get("retries") or 0)
        if not entry.get("detected"):
            entry["detected"] = True
            self._audit_agent_log(
                "stall-detect", name, fingerprint=fingerprint, retries=retries,
                elapsed=int(now - float(entry.get("since") or now)))
        # P1-1/T228：复用未消费唤醒的审批/输入区安全门；被延后不注入、不耗重试。
        defer_reason = self._unconsumed_defer_reason(agent, now)
        # T233 M3b：stall 引擎恒为唯一决策路径。
        self._stall_engine_step(
            agent, name, entry, fingerprint, defer_reason, now)
        return

    def _log_backlog_warnings(self, warnings: list[str]) -> None:
        """T104：同一告警文本只记一次；消失后复发再记（状态变化重新告警）。"""
        current = set(warnings)
        for message in warnings:
            if message not in self.backlog_warnings_logged:
                self.log(message)
        self.backlog_warnings_logged = current

    REPORT_RECEIPT_KINDS = ("review", "audit", "scout", "investigation", "ops")

    EVIDENCE_ALLOWED_DIRS = ("docs", ".planning")

    # T145/P1-1：flush 投递行与其（修复前落盘/合成）标记行的秒级偏差容忍。
    TASK_MARKER_FLUSH_TOLERANCE = 2.0
