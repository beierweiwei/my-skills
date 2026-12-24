"""Guard 值守 mixin：loop 职责（自 crew-guard 迁入）。"""

from __future__ import annotations

import json
from pathlib import Path

from . import rules as guard_core
from .constants import (
    IDLE_HEARTBEAT_EVERY_ROUNDS,
    PROMPT_FLUSH_ESCALATE_FAILURES,
    PROMPT_FLUSH_ESCALATE_SECONDS,
    PROMPT_QUEUE_MAX_AGE_SECONDS,
)
from .helpers import (
    is_probe_agent,
    parse_iso_ts,
)
from .parsing import scan_todos
from .runtime import _flush_prompt_queue_one

COMPLETION_CONFIRM_ROUNDS = 2


class LoopMixin:
    def _collect_round(self, agents: list[dict], guard_cfg: dict, now: float) -> dict:
        """采集本轮 agent/待办/审批/未消费唤醒等事实到 ctx（不改叫醒判定）。"""
        self._ensure_ctx_read_restored()
        try:
            registry = self._dispatch_registry()
        except Exception as exc:  # noqa: BLE001 - 注册表不可读按既有 cwd 口径
            self.log(f"dispatch 注册表读取异常：{type(exc).__name__}: {exc}")
            registry = {}
        workers = [agent for agent in agents
                   if not self._excluded(agent) and self._in_scope(agent, registry)]
        active_workers = self._active_workers(registry, agents)
        running = [agent for agent in workers
                   if str(agent.get("agent_status")) == "working"]
        blocked = [agent for agent in workers
                   if str(agent.get("agent_status")) == "blocked"
                   and not is_probe_agent(agent)]
        self._track_agent_idle(workers, now)
        if not self.unconsumed_restored:
            self.unconsumed_restored = True
            self._restore_unconsumed()
        try:
            self._scan_unconsumed_wake(workers, now, all_agents=agents)
        except Exception as exc:  # noqa: BLE001
            self.log(f"未消费唤醒扫描异常：{type(exc).__name__}: {exc}")
        try:
            self._scan_stalled_workers(workers, registry, now)
        except Exception as exc:  # noqa: BLE001
            self.log(f"停滞检测异常：{type(exc).__name__}: {exc}")
        try:
            self._ctx_observe(agents, now)
        except Exception as exc:  # noqa: BLE001
            self.log(f"ctx 观测异常：{type(exc).__name__}: {exc}")
        try:
            self._capacity_check(now, agents)
        except Exception as exc:  # noqa: BLE001
            self.log(f"容量检查异常：{type(exc).__name__}: {exc}")
        try:
            self._repo_guard_audit(agents, registry, now)
        except Exception as exc:  # noqa: BLE001
            self.log(f"跨仓工位巡检异常：{type(exc).__name__}: {exc}")
        claude_runs = self._claude_runs()
        blocked_since = self._track_blocked(now, blocked)
        stuck = self._detect_stuck(workers, now)
        stuck, residual_approvals = self._suppress_finished_stuck(agents, stuck)
        residual_keys = {
            f"{self._approval_label(entry)}|{entry.get('call_id') or '?'}"
            for entry, _status in residual_approvals}
        self._log_residual_approvals(residual_approvals)
        self._note_abnormal_call_ids(stuck)
        self._track_approvals(stuck, extra_active=residual_keys)
        approval_due, approval_repeat_due = self._approval_due(now, stuck, guard_cfg)
        backlog_warnings: list[str] = []
        pending, residual, paused = scan_todos(
            self.root, note=self.log, warn=backlog_warnings.append)
        self._log_backlog_warnings(backlog_warnings)
        for todo in residual:
            self.log(f"已完成 Phase 残留 [ ]（仅记日志）：{todo.label}")
        return {
            "workers": workers, "running": running, "blocked": blocked,
            "claude_runs": claude_runs, "blocked_since": blocked_since,
            "blocked_wake_epochs": self._blocked_epochs(blocked, blocked_since),
            "stuck": stuck, "approval_due": approval_due,
            "approval_repeat_due": approval_repeat_due,
            "pending": pending, "residual": residual, "paused": paused,
            "active_workers": active_workers,
        }

    def _completion_epoch_next(self, key: str, floor: int, now: float) -> int:
        """T278/RC1：兜底单调完成序号（herdr 缺 completion_seq 时仍唯一、可比较）。"""
        base = max(int(self.completion_epoch or 0), int(now), int(floor or 0),
                   int(self.prev_completion_seq.get(key) or 0),
                   int(self.emitted_completion_seq.get(key) or 0))
        seq = base + 1
        self.completion_epoch = seq
        return seq

    def _completion_seq(self, key: str, observed: int | None, now: float) -> int:
        """T278/RC1：完成边沿序号——优先 herdr completion_seq，缺失/复用生成 epoch。"""
        last = self.emitted_completion_seq.get(key)
        rearmed = key in self.completion_rearmed
        if isinstance(observed, int) and not isinstance(observed, bool):
            if last is not None and observed == last and rearmed:
                return self._completion_epoch_next(key, observed, now)
            return observed
        if last is not None and not rearmed:
            return last
        return self._completion_epoch_next(key, 0, now)

    def _confirmed_finished(self, working_keys: set[str]) -> set[str]:
        """T278/RC3：连续 COMPLETION_CONFIRM_ROUNDS 轮非 working 才确认完成。

        工位在 working↔非 working 间抖动时（herdr 状态瞬态回落）不产生完成边沿；
        回到 working 即清除候选；确认后仍正常发边沿（最多慢一轮采样间隔）。
        """
        for key in working_keys:
            if key in self.emitted_completion_seq:
                self.completion_rearmed.add(key)
        candidates = self.completion_candidates
        for key in list(candidates):
            if key in working_keys:
                candidates.pop(key, None)
            else:
                candidates[key] = int(candidates[key]) + 1
        finished: set[str] = set()
        for key in (self.prev_working - working_keys):
            if key in candidates:
                continue
            candidates[key] = 1
        for key, rounds in list(candidates.items()):
            if rounds >= COMPLETION_CONFIRM_ROUNDS:
                finished.add(key)
                candidates.pop(key)
        return finished

    def _finished_completion_seqs(self, finished: set[str], seqs: dict[str, int],
                                  now: float) -> dict[str, int]:
        """T278/RC1：为确认完成生成稳定序号，并记账已发出序号/二次完成重臂。"""
        result: dict[str, int] = {}
        for key in finished:
            seq = self._completion_seq(key, seqs.get(key), now)
            result[key] = seq
            self.emitted_completion_seq[key] = seq
            self.completion_rearmed.discard(key)
        return result

    def _unobserved_completions(self, working_keys: set[str],
                                seqs: dict[str, int],
                                finished: set[str]) -> set[str]:
        """T332：轮询间隙完成的短任务（从未观测到 working）按 completion_seq 变化补边沿。"""
        missed: set[str] = set()
        for key, seq in seqs.items():
            if key in finished or key in working_keys or key in self.prev_working:
                continue
            prev = self.prev_completion_seq.get(key)
            if not isinstance(prev, int) or isinstance(prev, bool) or seq <= prev:
                continue
            if self._worker_task_starts({key}).get(key) is None:
                continue
            missed.add(key)
        return missed

    def _suppressed_completions(self, finished: set[str],
                                finished_seqs: dict[str, int]) -> set[str]:
        """T86 + T278/RC4：同序号已叫过且已消费/已关闭/跨通道已唤醒→不重复叫。"""
        suppressed = set()
        for key in finished:
            entry = self.woken_completion.get(key) or {}
            if entry.get("seq") != finished_seqs.get(key):
                continue
            if (self._edge_consumed_state({"worker": key, "queuedAt": 0}) is True
                    or self._worker_receipts_all_read(key)):
                suppressed.add(key)
        if suppressed:
            self.log(f"完成边沿已叫且回执已标读，跳过：{sorted(suppressed)}")
        return suppressed

    def _update_signals(self, ctx: dict, guard_cfg: dict, now: float) -> None:
        """更新完成边沿/连续轮数/安静期/状态指纹（原 run_once 中段逻辑）。"""
        pending, running = ctx["pending"], ctx["running"]
        claude_runs, blocked, stuck = ctx["claude_runs"], ctx["blocked"], ctx["stuck"]
        working_keys = self._working_keys(running, claude_runs)
        # T278/RC1：herdr working agent 无 completion_seq，完成序号在 done/idle 轮
        # 才可见；从全部本仓 workers 收集，claude runs 走兜底 epoch。
        seqs = {
            key: seq for agent in (ctx.get("workers") or running)
            if (key := self._blocked_key(agent))
            and isinstance(seq := agent.get("completion_seq"), int)
            and not isinstance(seq, bool)}
        finished = self._confirmed_finished(working_keys)
        finished |= self._unobserved_completions(working_keys, seqs, finished)
        finished_seqs = self._finished_completion_seqs(finished, seqs, now)
        suppressed = self._suppressed_completions(finished, finished_seqs)
        finished -= suppressed
        for key in suppressed:
            finished_seqs.pop(key, None)
        # 完成后再出现同一 seq 的边沿时仍需可比对：保留历史 seq（T176：聚合窗口
        # 会让叫醒轮与边沿轮错开，中间轮无 finished 时不得清掉去重依据）。
        carry = {key: value for key, value in self.prev_completion_seq.items()
                 if key not in seqs}
        self.prev_completion_seq = {**carry, **seqs}
        for key, seq in finished_seqs.items():
            self.prev_completion_seq.setdefault(key, seq)
        self.prev_working = working_keys
        active_extra = self._active_extra_workers(ctx, running, pending, claude_runs)
        condition = guard_core.wake_condition(
            bool(pending), running, claude_runs, active_extra)
        self.consecutive = guard_core.next_consecutive(self.consecutive, condition)
        pending_idle = condition and not blocked and not stuck
        idle_wake_cfg = guard_cfg["idleWakeRounds"]
        helm_agent = self._find_agent(ctx["agents"], self.helm)
        helm_status = str(helm_agent.get("agent_status") or "") if helm_agent else ""
        idle_quiet = (not pending and not running and not claude_runs
                      and not active_extra
                      and not blocked and not stuck
                      and helm_status in ("idle", "done"))
        if idle_quiet:
            self.idle_quiet_rounds += 1
            if (idle_wake_cfg == 0
                    and self.idle_quiet_rounds % IDLE_HEARTBEAT_EVERY_ROUNDS == 0):
                self.log(f"存活心跳：安静 {self.idle_quiet_rounds} 轮（约 "
                         f"{self.idle_quiet_rounds * self.interval // 60} 分钟），"
                         f"状态无变化，值守在线")
        else:
            self.idle_quiet_rounds = 0
        buckets = self._activity_buckets(pending, ctx["paused"], working_keys,
                                         blocked, stuck, now)
        idle_state = self._read_idle_state()
        pending_notify = None
        if idle_state is None:
            self._write_idle_state(buckets, None)
        elif idle_wake_cfg == 0:
            idle_changes = self._bucket_diff(idle_state.get("buckets") or {}, buckets)
            # T104：补发队列与当前快照对齐，已完成/旧状态增量不重复带出。
            pending_notify = self._reconcile_notify(
                idle_state.get("pendingNotify"), idle_changes, buckets)
            self._write_idle_state(buckets, pending_notify)
        else:
            self._write_idle_state(buckets, None)
        edge_facts = {"finished": set(finished),
                      "finished_seqs": {key: finished_seqs.get(key)
                                        for key in finished}}
        ctx.update({"working_keys": working_keys, "finished": finished,
                    "finished_seqs": {key: finished_seqs.get(key)
                                      for key in finished},
                    "fast_wake": False, "pending_idle": pending_idle,
                    "due_edges": [], "display_due_edges": [],
                    "edge_facts": edge_facts,
                    "active_extra": active_extra,
                    "idle_wake_cfg": idle_wake_cfg, "idle_quiet": idle_quiet,
                    "pending_notify": pending_notify, "buckets": buckets})

    def _active_extra_workers(self, ctx: dict, running: list[dict],
                              pending: list, claude_runs: list) -> list[dict]:
        """T130：非 working 但在途的工位（后台 shell/未消费回执/排队任务/unknown）。

        只参与空闲判定，不改完成边沿与快速叫醒；同一集合只记一次日志（防刷屏）。
        """
        running_names = {key for agent in running if (key := self._blocked_key(agent))}
        active_extra = [
            worker for worker in (ctx.get("active_workers") or {}).get("workers", [])
            if worker.get("active")
            and worker.get("name") not in running_names
            and worker.get("name") != self.helm
        ]
        if active_extra and pending and not running and not claude_runs:
            signature = tuple(sorted(
                (str(worker.get("name") or ""),
                 ",".join(worker.get("reasons") or []))
                for worker in active_extra))
            if signature not in self.active_block_logged:
                self.active_block_logged.add(signature)
                detail = "；".join(
                    f"{worker.get('name')}（{','.join(worker.get('reasons') or [])}）"
                    for worker in active_extra[:5])
                self.log(f"在跑口径：{len(active_extra)} 个工位非 working 但在途，"
                         f"不判空闲：{detail}")
        elif not active_extra:
            self.active_block_logged.clear()
        return active_extra

    def _queued_prompt_agents(self) -> set[str]:
        """主队列与中断残留 inflight 的 agent 名（T111 round-3）。"""
        try:
            paths = list((self.crew_dir / "prompt-queue").iterdir())
        except OSError:
            return set()
        names: set[str] = set()
        for path in paths:
            name = path.name
            if name.endswith(".json"):
                names.add(path.stem)
            elif ".json.inflight-" in name:
                names.add(name.split(".json.inflight-", 1)[0])
        return names

    def _prompt_queue_files(self, name: str) -> list[Path]:
        base = self.crew_dir / "prompt-queue" / f"{name}.json"
        try:
            inflights = sorted(base.parent.glob(base.name + ".inflight-*"))
        except OSError:
            inflights = []
        return ([base] if base.is_file() else []) + inflights

    def _prompt_queue_state(self, path: Path, now: float) -> str:
        """队列状态：fresh / stale / empty / corrupt（P2-2/P2-4 前置校验）。"""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return "corrupt"
        messages = data.get("messages") if isinstance(data, dict) else None
        if not isinstance(messages, list):
            return "empty"
        valid = [item for item in messages
                 if isinstance(item, dict) and item.get("message")]
        if not valid:
            return "empty"
        try:
            fallback = path.stat().st_mtime
        except OSError:
            fallback = now
        for item in valid:
            ts = parse_iso_ts(item.get("ts"))
            if ts is None:
                ts = fallback
            if now - ts <= PROMPT_QUEUE_MAX_AGE_SECONDS:
                return "fresh"
        return "stale"

    def _prompt_flush_fail_loud(self, name: str, signature: str, reason: str,  # noqa: PLR0913
                                now: float, *, kind: str,
                                escalate: bool = False) -> None:
        """P0/FB-032：排队首单 flush 失败必须通知，不得只 log「转人工」后静默。

        首次失败写 helm inbox（receipt_required=true）+ 横幅；连续 3 次或
        首次失败 >600s 再发「升级 Captain」通知。同签名只通知一次，成功后由
        `_flush_prompt_queues` 清空状态。
        """
        state = self.prompt_flush_failures.get(name)
        if not state or state.get("signature") != signature:
            state = {"signature": signature, "count": 0, "first": now,
                     "notified": False, "escalated": False}
        state["count"] += 1
        age = now - float(state["first"])
        self.prompt_flush_failures[name] = state
        queue_path = self.crew_dir / "prompt-queue" / f"{name}.json"
        base = (f"工位 {name} 排队首单未投递（reason={kind}）：{reason}；"
                f"连续 {state['count']} 次/已等待 {int(age)}s；队列 {queue_path}。"
                f"请人工确认后执行 `crew dispatch prompt --agent {name} --flush`。")
        if not state["notified"]:
            status, ident = self._write_notification(
                base, receipt_required=True)
            state["notified"] = True
            self.log(f"排队首单 fail-loud（{name}，reason={kind}）：{reason}；"
                     f"通知={status} id={ident}")
            if status == "written":
                self._notify_logged("排队首单未投递", base,
                                    "prompt-flush-fail-loud")
        should_escalate = (escalate
                           or state["count"] >= PROMPT_FLUSH_ESCALATE_FAILURES
                           or age >= PROMPT_FLUSH_ESCALATE_SECONDS)
        if should_escalate and not state["escalated"]:
            state["escalated"] = True
            message = (f"【升级 Captain】{base} 已达升级阈值"
                       f"（连续≥{PROMPT_FLUSH_ESCALATE_FAILURES} 次或 "
                       f">{PROMPT_FLUSH_ESCALATE_SECONDS}s），需 Captain/人工决策。")
            status, ident = self._write_notification(
                message, receipt_required=True)
            self.log(f"排队首单升级 Captain（{name}，reason={kind}）"
                     f"通知={status} id={ident}")
            self._notify_logged("排队首单升级 Captain", message,
                                "prompt-flush-escalate")

    def _flush_prompt_queues(self, agents: list[dict], finished: set[str],
                             now: float) -> None:
        """T111/FB-082 + P0/FB-032：排队派单重投。

        — `source=start-message`：agent idle 或 interactive_ready 且非
          working/blocked 即 flush（不依赖首报）；未就绪时持续巡检 deadline，
          到期 fail-loud（kind=not-ready，升级 Captain）。
        — `source=enqueue`：保持「首报完成 / idle」语义。
        — 过期/损坏队列在就绪判断之前 fail-loud，未就绪工位同样巡检。
        """
        queued = self._queued_prompt_agents()
        if not queued:
            return
        status_by_name = {
            str(agent.get("name") or ""):
                str(agent.get("agent_status") or "").strip().lower()
            for agent in agents if agent.get("name")}
        idle_done = {name for name, status in status_by_name.items()
                     if status in ("idle", "done")}
        start_ready = idle_done | {
            str(agent.get("name") or "") for agent in agents
            if bool(agent.get("interactive_ready"))
            and str(agent.get("agent_status") or "").strip().lower()
            not in ("working", "blocked")}
        finished_names = {str(key) for key in finished
                          if not str(key).startswith("claude:")}
        for name in sorted(queued):
            if not name or name == self.helm:
                continue
            files = self._prompt_queue_files(name)
            if not files:
                continue
            try:
                signature = "|".join(
                    f"{path.name}:{path.stat().st_mtime_ns}:{path.stat().st_size}"
                    for path in files)
            except OSError:
                continue
            if self.prompt_flush_manual.get(name) == signature:
                continue
            _flush_prompt_queue_one(
                self, name, files, signature, now, agents, idle_done,
                start_ready, finished_names)

    def _build_reason(self, ctx: dict, now: float) -> tuple[str, list[dict]]:  # noqa: C901
        """reason 与 worker ctx 告警（ctx 告警在 reason 定型后追加）。"""
        reason_parts: list[str] = []
        blocked, stuck = ctx["blocked"], ctx["stuck"]
        if blocked:
            def _blocked_label(agent: dict) -> str:
                label = str(agent.get("name") or agent.get("pane_id") or "?")
                since = ctx["blocked_since"].get(self._blocked_key(agent))
                if since is None:
                    return label
                return f"{label}（已 blocked {int(max(0, now - since) // 60)} 分钟）"
            names = ", ".join(_blocked_label(agent) for agent in blocked)
            reason_parts.append(f"worker 卡住（blocked）：{names}")
        if stuck:
            detail = ", ".join(
                f"{self._approval_label(item)}（callId {item.get('call_id') or '?'}，"
                f"{self._approval_age(item) // 60} 分钟）{self._call_id_note(item)}"
                for item in stuck)
            reason_parts.append(f"worker 等待审批（awaiting_approval）：{detail}")
        if not reason_parts:
            if ctx["fast_wake"]:
                # T86：有回执时只报计数，细节去 inbox 查；T111/FB-082：无回执
                # 时点名工位，总舵据此读 pane 催办（不能只看 inbox 判 stale）。
                finished = ctx.get("finished") or set()
                names = sorted(str(key) for key in finished
                               if not str(key).startswith("claude:"))
                starts = self._worker_task_starts(set(names))
                no_receipt = [
                    name for name in names
                    if not self._worker_has_current_receipt(
                        name, starts.get(name))]
                if no_receipt:
                    reason_parts.append(
                        f"worker 完成待核收（{len(finished)} 条，"
                        f"无回执：{'、'.join(no_receipt)}）")
                else:
                    reason_parts.append(
                        f"worker 完成待核收（{len(finished)} 条）")
            elif ctx["pending_idle"] and self.consecutive >= 2:
                reason_parts.append(
                    f"有待办 {len(ctx['pending'])} 条且无在跑 worker"
                    f"（连续 {self.consecutive} 轮）")
        ctx_alerts = self._scan_worker_ctx(ctx["workers"], now)
        if ctx_alerts:
            for role_key, label in (
                    ("firstmate", "firstmate ctx 超阈值"),
                    ("worker", "worker ctx 超阈值（开工前口径，按 ctx）")):
                parts = []
                for item in ctx_alerts:
                    if item.get("role") != role_key:
                        continue
                    pane = str(item.get("pane") or "")
                    suffix = (f"（pane {pane}）"
                              if role_key == "worker" and pane else "")
                    parts.append(f"{item['name']} {item['ratio']:.0%}{suffix}")
                if parts:
                    reason_parts.append(label + "：" + "；".join(parts))
        return "；".join(reason_parts), ctx_alerts

    def _build_result(self, ctx: dict, reason: str, rework: list,
                      promises: list, now: float) -> dict:
        pending = ctx["pending"]
        plan_path = pending[0].plan if pending else ""
        if plan_path and not Path(plan_path).is_absolute():
            plan_path = str((self.root / plan_path).resolve())
        return {
            "pending": len(pending), "residual": len(ctx["residual"]),
            "running": len(ctx["running"]), "blocked": len(ctx["blocked"]),
            "blockedAges": self._blocked_ages(now, ctx["blocked"], ctx["blocked_since"]),
            "stuck": self._stuck_payload(ctx["stuck"]),
            "consecutive": self.consecutive,
            "backlogPaused": len(ctx["paused"]),
            "idleQuietRounds": self.idle_quiet_rounds,
            "idleWake": False, "woke": False, "reason": reason,
            "planPath": plan_path, "rework": rework, "promises": promises,
            "workers": [{"name": str(agent.get("name") or ""),
                         "status": str(agent.get("agent_status") or "")}
                        for agent in ctx["workers"]],
            "claudeRuns": ctx["claude_runs"],
            "progressPatrol": ctx.get("progress_patrol") or {},
        }

    def _handoff_gate(self, result: dict, ctx: dict, agents: list[dict],
                      guard_cfg: dict) -> bool:
        """handoff 检测 + 总舵缺失退出；True=本轮已收口（调用方直接返回）。"""
        handoff_phase = self._read_handoff().get("phase", "")
        try:
            handoff = self._check_handoff(agents)
        except Exception as exc:  # noqa: BLE001 - 交接检测失败不终止值守
            self.log(f"交接检测异常：{type(exc).__name__}: {exc}")
            handoff = {"action": "none"}
        result["handoff"] = handoff
        if self._track_helm_missing(agents, handoff_phase, guard_cfg):
            self._content_reset("handoff")
            result["guardExit"] = True
            result["helmMissingRounds"] = self.helm_missing_rounds
            return True
        if handoff.get("action") in ("started", "wait", "done"):
            # P1-2：换舵是明确 episode 边界，旧 helm 的 content streak 必须清零。
            self._content_reset("handoff")
            result["reason"] = handoff.get("reason", "")
            return True
        return False
