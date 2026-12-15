"""Guard 值守 mixin：observe 职责（自 crew-guard 迁入）。"""

from __future__ import annotations

import json
import re
from datetime import datetime

from ..core import util as crew_util
from ..docmodel import backlog_doc
from .config import load_config
from .constants import (
    CTX_OBSERVE_FILE,
    FEEDBACK_STALE_DAYS,
    GUARD_LOG_LOCK_FILE,
    HANDOFF_CTX_OBSERVE_MINUTES,
    PROMISE_DRIFT_CAPTAIN,
    PROMISE_DRIFT_STALE,
    PROMISE_ID_RE,
    PROMISE_STALE_HOURS,
    REWORK_RECEIPT_THRESHOLD,
    STATUS_RE,
    _promise_row_done,
    _promise_row_paused,
    utc_now,
)
from .parsing import (
    _plan_phase_statuses,
    _promise_cell_rows,
    _promise_day_stamp,
    _promise_receipt_text,
    _promise_stamp,
    _section_lines,
)
from .runtime import (
    _clip_log_message,
    read_handoff_state,
)


class ObserveMixin:
    def log(self, message: str) -> None:
        if self.log_fn is not None:
            self.log_fn(message)
            return
        line = f"{utc_now()} {_clip_log_message(message)}\n"
        path = self.crew_dir / "guard.log"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                # T227：与轮转共用一把锁；轮转期间等待，避免写旧 inode 丢行。
                with crew_util.file_lock(self.crew_dir / GUARD_LOG_LOCK_FILE,
                                         blocking=True):
                    with path.open("a", encoding="utf-8") as handle:
                        handle.write(line)
                return
            except OSError:
                pass
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line)
        except OSError:
            pass

    def _read_handoff(self) -> dict[str, str]:
        return read_handoff_state(self.crew_dir)

    def _check_feedback_aging(self) -> None:
        """T83：`待复盘` 且无去向超阈值仍挂着的 FB 记 warn（每进程每 ID 一次）。

        只写 guard.log，不叫醒/不通知；立项动作由总舵用 crew-bug.py 完成。
        """
        try:
            config = load_config(self.root)
            path = (self.root
                    / str(config.get("portfolioDir") or ".planning/portfolio")
                    / "feedback.md")
            text = path.read_text(encoding="utf-8")
            stale = backlog_doc.stale_feedback(
                backlog_doc.parse_feedback_text(text), FEEDBACK_STALE_DAYS)
        except Exception:  # noqa: BLE001 - 提醒失败不影响值守
            return
        for row in stale:
            if row.id in self.feedback_stale_logged:
                continue
            self.feedback_stale_logged.add(row.id)
            self.log(f"反馈老化：{row.id} 待复盘 {row.age_days} 天未转 T"
                     f"（用 python3 scripts/crew-bug.py add 立项）")

    def _ctx_observe(self, agents: list[dict], now: float) -> None:
        """2.2.32/T79/D：继任 helm 接手窗口 ctx 观测（只观测不叫醒）。

        guard.handoff phase=done（result=ok，继任实际接手）且带 doneAt 时，对
        继任（handoff new）在 doneAt 起 HANDOFF_CTX_OBSERVE_MINUTES 分钟内每轮
        采样一次 statusline ctx 文件（T253：不读屏），追加
        <crew>/guard.ctxobserve.jsonl（最小字段 ts/helm/ctx_k/phase，不加推测
        字段——S6）+ guard.log 一行摘要。本批不设阈值/不分类/不告警；
        不 wake/不通知/不阻断/不改 ctxWarn/ctxHandoff 既有行为。窗口外/缺
        doneAt（旧文件升级残留）/继任不在册/ctx 未知 → 静默跳过本轮。
        重启按 doneAt 续窗不重采（JSONL append-only 时间序列，幂等天然成立）。"""
        state = self._read_handoff()
        if (state.get("phase") != "done" or state.get("result") != "ok"
                or not state.get("new") or not state.get("doneAt")):
            return
        try:
            done_at = datetime.fromisoformat(
                str(state["doneAt"]).replace("Z", "+00:00"))
        except ValueError:
            return
        elapsed = now - done_at.timestamp()
        window = HANDOFF_CTX_OBSERVE_MINUTES * 60
        if elapsed < 0 or elapsed > window:
            return
        successor = str(state["new"])
        agent = next((a for a in agents
                      if isinstance(a, dict)
                      and str(a.get("name") or "") == successor), None)
        if agent is None:
            return
        pane, cwd, session = crew_util.agent_ctx_keys(agent)
        if not pane and not session:
            return
        ctx_k, _note = crew_util.read_ctx_file(
            self.crew_dir, pane=pane, cwd=cwd, session=session, now=now)
        if ctx_k is None:
            return
        sample = {"ts": utc_now(), "helm": successor,
                  "ctx_k": ctx_k, "phase": state.get("phase", "")}
        try:
            with open(self.crew_dir / CTX_OBSERVE_FILE, "a",
                      encoding="utf-8") as handle:
                handle.write(json.dumps(sample, ensure_ascii=False) + "\n")
        except OSError as exc:
            self.log(f"ctx 观测写入失败：{type(exc).__name__}: {exc}")
            return
        self.log(f"继任 helm 接手 ctx={ctx_k:g}k"
                 f"（+{int(elapsed // 60)} 分钟，观测窗 {HANDOFF_CTX_OBSERVE_MINUTES} 分钟内）")

    @staticmethod
    def _valid_task_key(task: str) -> bool:
        """task 作为 plan 目录前缀匹配键：拒绝空、NUL、绝对路径与 `..` 段。"""
        if not task or "\x00" in task:
            return False
        if task.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", task):
            return False
        return ".." not in re.split(r"[\\/]", task)

    def _plan_dir_for_task(self, task: str) -> str | None:
        """最长前缀匹配流 plan 目录：task == dir 或 task.startswith(dir + "-" / "/")。
        本仓回执用切片式 task（如 patch-2213-code），需映射回流目录（patch-2213）。"""
        planning = self.root / ".planning"
        try:
            candidates = [path.name for path in planning.iterdir()
                          if path.is_dir() and (path / "task_plan.md").is_file()]
        except OSError:
            return None
        matches = [name for name in candidates
                   if task == name or task.startswith(name + "-")
                   or task.startswith(name + "/")]
        return max(matches, key=len) if matches else None

    def _log_rework_skip(self, task: str, reason: str) -> None:
        if task in self.rework_skipped:
            return
        self.rework_skipped.add(task)
        display = task.replace("\x00", "\\0")
        self.log(f"返工提醒跳过：task={display}（{reason}）")

    def _rework_task_active(self, task: str) -> bool:
        """仅有活跃流 plan 的 task 才做返工提醒：task 按最长前缀映射到
        `.planning/<流>/task_plan.md`，plan 的 Phase 状态未全部 complete 才算活跃。
        无匹配 plan、已收口 plan、非法 task 名与坏 plan 文件都不提醒（S3/A-S5 降噪；
        非法/坏输入记日志一次并跳过，不拖垮整轮）。"""
        if not self._valid_task_key(task):
            self._log_rework_skip(task, "非法 task 名（绝对路径 / .. / NUL）")
            return False
        plan_dir = self._plan_dir_for_task(task)
        if plan_dir is None:
            return False
        plan = self.root / ".planning" / plan_dir / "task_plan.md"
        try:
            text = plan.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            self._log_rework_skip(task, f"plan 读取失败：{type(exc).__name__}: {exc}")
            return False
        statuses = _plan_phase_statuses(text)
        return not statuses or any(status != "complete" for status in statuses)

    def _scan_rework(self) -> list[dict]:
        """统计 <crew-dir>/inbox/*.json 的回执 task；同一活跃 task ≥3 条写一次提醒。
        回执按 receipt_id 去重（缺失回退文件名，R3）；只读回执，不叫醒、不改 plan、
        不删文件；同一 guard 进程内每个 task 只记一次日志。task 按最长前缀映射到
        `.planning/<流>/task_plan.md`；无匹配或 plan 已全部 complete 的 task 不计数
        （历史噪声过滤，S3/A-S5）。"""
        counts: dict[str, int] = {}
        seen: set[str] = set()
        try:
            paths = sorted((self.crew_dir / "inbox").glob("*.json"))
        except OSError:
            paths = []
        for path in paths:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            receipt_id = data.get("receipt_id")
            receipt_key = (receipt_id.strip()
                           if isinstance(receipt_id, str) and receipt_id.strip() else path.name)
            if receipt_key in seen:
                continue
            seen.add(receipt_key)
            task = data.get("task")
            if isinstance(task, str) and task.strip():
                task_key = task.strip()
                counts[task_key] = counts.get(task_key, 0) + 1
        rework = [{"task": task, "receipts": count}
                  for task, count in sorted(counts.items())
                  if count >= REWORK_RECEIPT_THRESHOLD
                  and self._rework_task_active(task)]
        for row in rework:
            if row["task"] in self.rework_logged:
                continue
            self.rework_logged.add(row["task"])
            self.log(f"返工提醒：task={row['task']} 回执 {row['receipts']} 条，"
                     "建议评估是否触发 rework-reset（需人签）")
        return rework

    def _promise_receipts(self) -> list[tuple[str, dict]]:
        """inbox 回执全量（文件真源，已读不回执状态，不进游标）。"""
        out: list[tuple[str, dict]] = []
        try:
            paths = sorted((self.crew_dir / "inbox").glob("*.json"))
        except OSError:
            return out
        for path in paths:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if (isinstance(data, dict)
                    and str(data.get("kind") or "receipt") != "notification"):
                out.append((path.name, data))
        return out

    def _promise_tickets(self) -> list[dict]:
        """`.scratch/<topic>/issues/*.md` 工单文件（C 行↔ticket 的「工单文件」来源）。"""
        tickets: list[dict] = []
        try:
            paths = sorted((self.root / ".scratch").glob("*/issues/*.md"))
        except OSError:
            return tickets
        for path in paths:
            try:
                text = path.read_text(encoding="utf-8")
                stamp = path.stat().st_mtime
            except (OSError, UnicodeDecodeError):
                continue
            tickets.append({
                "rel": path.relative_to(self.root).as_posix(),
                "topic": path.parent.parent.name,
                "text": text,
                "time": stamp,
            })
        return tickets

    def _promise_registry(self) -> list[dict]:
        try:
            data = json.loads((self.crew_dir / "dispatch-agents.json")
                              .read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if isinstance(data, dict):
            entries = list(data.values())
        elif isinstance(data, list):
            entries = data
        else:
            return []
        return [entry for entry in entries if isinstance(entry, dict)]

    def _promise_in_progress_phases(self) -> list[tuple[str, float]]:
        """所有 plan 中 Status=in_progress 的 Phase 块正文 + plan mtime（相关 Phase 证据）。"""
        phases: list[tuple[str, float]] = []
        try:
            paths = sorted((self.root / ".planning").glob("*/task_plan.md"))
        except OSError:
            return phases
        for path in paths:
            try:
                text = path.read_text(encoding="utf-8")
                mtime = path.stat().st_mtime
            except (OSError, UnicodeDecodeError):
                continue
            for chunk in re.split(r"(?m)^###\s+[Pp]hase\s+\d+", text)[1:]:
                status = STATUS_RE.search(chunk)
                if status and status.group(1) in ("in_progress", "in progress"):
                    phases.append((chunk, mtime))
        return phases

    def _promise_last_activity(self, ident: str, cells: list[str],  # noqa: C901, PLR0912, PLR0913
                               tickets: list[dict],
                               receipts: list[tuple[str, dict]],
                               t_rows: list[list[str]],
                               registry: list[dict],
                               phases: list[tuple[str, float]]) -> float | None:
        """C 行最近活动时间（epoch）：行内日期 / 关联 ticket mtime / 关联回执 ts /
        引用该 C 编号的 T 行日期 / 关联 topic 的现役工位 startedAt / 相关
        in_progress Phase 的 plan mtime；全无返回 None。"""
        id_re = re.compile(rf"(?<![A-Za-z0-9]){re.escape(ident)}(?![A-Za-z0-9])")
        stamps: list[float] = []
        for cell_text in cells:
            stamp = _promise_day_stamp(cell_text)
            if stamp is not None:
                stamps.append(stamp)
                break
        for body, mtime in phases:
            if id_re.search(body):
                stamps.append(mtime)
        topics: set[str] = set()
        for ticket in tickets:
            if id_re.search(ticket["rel"]) or id_re.search(ticket["text"]):
                stamps.append(ticket["time"])
                topics.add(ticket["topic"])
        for _name, data in receipts:
            if id_re.search(_promise_receipt_text(data)):
                stamp = _promise_stamp(str(data.get("ts") or ""))
                if stamp is not None:
                    stamps.append(stamp)
        for row in t_rows:
            if any(id_re.search(cell_text) for cell_text in row):
                for cell_text in row:
                    stamp = _promise_day_stamp(cell_text)
                    if stamp is not None:
                        stamps.append(stamp)
                        break
        for entry in registry:
            name = str(entry.get("agent") or entry.get("name") or "")
            if not name:
                continue
            if id_re.search(name) or any(topic and topic in name for topic in topics):
                stamp = _promise_stamp(str(entry.get("startedAt") or ""))
                if stamp is not None:
                    stamps.append(stamp)
        return max(stamps) if stamps else None

    def _scan_promise_drifts(self, now: float) -> list[dict]:  # noqa: C901
        """只报两类承诺漂移（不自动改 C 行、不叫醒、不进 reason）：

        ① `status=captain` 回执引用的 C 编号在 portfolio Backlog 无对应 C 行；
           未引用 C 编号也报（无法核对登记）；
        ② 未完成且未搁置的 C 行 48h 无 ticket/无状态变化（行内日期、ticket mtime、
           关联回执 ts、现役工位 startedAt 全无或均超窗）。

        同一进程每项只记一次 guard.log；返回结构进 `--once --json` 的 `promiseDrifts`。
        """
        config = load_config(self.root)
        cap_prefix = config["backlog"]["captainPrefix"]
        agent_prefix = config["backlog"]["agentPrefix"]
        portfolio = (self.root / config["portfolioDir"] / "task_plan.md").resolve()
        try:
            backlog_lines = _section_lines(portfolio, "Backlog")
        except (OSError, UnicodeDecodeError, ValueError):
            return []
        rows = _promise_cell_rows(backlog_lines, cap_prefix)
        if not rows:
            return []
        by_id = {cells[0]: cells for cells in rows}
        receipts = self._promise_receipts()
        tickets = self._promise_tickets()
        t_rows = _promise_cell_rows(backlog_lines, agent_prefix)
        registry = self._promise_registry()
        phases = self._promise_in_progress_phases()
        drifts: list[dict] = []
        for path_name, data in receipts:
            if str(data.get("status")) != "captain":
                continue
            ids = sorted(set(PROMISE_ID_RE.findall(_promise_receipt_text(data))))
            if ids and all(ident in by_id for ident in ids):
                continue
            receipt_id = str(data.get("receipt_id") or path_name)
            drifts.append({
                "kind": PROMISE_DRIFT_CAPTAIN,
                "receipt": receipt_id,
                "promises": ids,
                "detail": (f"回执 {receipt_id}（status=captain）引用 C 编号无对应 C 行："
                           + "/".join(ids)) if ids else
                          (f"回执 {receipt_id}（status=captain）未引用 C 编号，无法核对登记"),
            })
        for ident, cells in by_id.items():
            if _promise_row_done(cells) or _promise_row_paused(cells):
                continue
            last = self._promise_last_activity(
                ident, cells, tickets, receipts, t_rows, registry, phases)
            if last is not None and now - last <= PROMISE_STALE_HOURS * 3600:
                continue
            if last is None:
                detail = f"C 行 {ident} 48h 无 ticket/无状态变化（无任何活动记录）"
            else:
                hours = max(1, int((now - last) / 3600))
                detail = f"C 行 {ident} 48h 无 ticket/无状态变化（最近 {hours}h 前）"
            drifts.append({
                "kind": PROMISE_DRIFT_STALE,
                "id": ident,
                "hours": None if last is None else max(1, int((now - last) / 3600)),
                "detail": detail,
            })
        for drift in drifts:
            key = f"{drift['kind']}|{drift.get('receipt') or drift.get('id')}"
            if key in self.promise_logged:
                continue
            self.promise_logged.add(key)
            self.log(f"承诺漂移：{drift['detail']}")
        return drifts
