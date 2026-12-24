"""Guard 值守 mixin：wake_gate 职责（自 crew-guard 迁入）。"""

from __future__ import annotations

import hashlib
import time
from datetime import datetime

from . import wake_content as crew_wake_content
from . import wake_digest as guard_wake_digest
from . import wake_edge as crew_wake_edge
from . import wake_main as crew_wake_main
from .config import load_config
from .constants import (
    DEFAULT_PRE_EDIT_CTX_WARN,
    DEFAULT_WAKE_DIGEST_MINUTES,
)


class WakeGateMixin:
    def _retro_gate(self, result: dict, ctx: dict, agents: list[dict],
                    now: float) -> bool:
        if ctx["blocked"] or ctx["stuck"]:
            return False
        retro_reason = self._retro_due(ctx["running"], result["handoff"])
        if not retro_reason:
            return False
        result["reason"] = retro_reason
        result["retro"] = True
        date = datetime.fromtimestamp(now).date().isoformat()
        event_id = f"retro:{date}"
        if "；" in retro_reason or "\n" in retro_reason:
            # 同日多类复盘：同类批次同键，类别变化才新 event。
            event_id += ":" + hashlib.sha256(
                retro_reason.encode("utf-8")).hexdigest()[:8]
        engine_result = self._active_engine_wake(
            event_id=event_id, reason="retro-due", message=retro_reason,
            agents=agents, now=now)
        outcome = str(engine_result.get("outcome") or "error")
        if outcome != "error":
            self._mark_retro_wake()
            self.last_wake_at = now
            result["woke"] = True
        return True

    def _idle_quiet_epoch(self, ctx: dict, now: float) -> int:
        """T233 M3：同一安静期稳定 epoch（持久化 guard.state.json，送达后清空）。"""
        state = self._read_idle_state() or {}
        epoch = state.get("idleQuietEpoch")
        if isinstance(epoch, (int, float)) and epoch > 0:
            return int(epoch)
        epoch = int(now)
        # P2-2：沿用持久化 pendingNotify，禁止用 None 覆盖未落盘增量。
        self._write_idle_state(
            ctx.get("buckets") or {}, state.get("pendingNotify"),
            idle_quiet_epoch=epoch)
        return epoch

    def _idle_fallback_gate(self, result: dict, ctx: dict, agents: list[dict],
                            guard_cfg: dict, now: float) -> bool:
        if not (ctx["idle_wake_cfg"] > 0
                and self.idle_quiet_rounds >= ctx["idle_wake_cfg"]):
            return False
        backlog_rows = list(ctx["pending"]) + list(ctx["paused"])
        lines = [f"guard 空闲兜底：无待办且无在跑 worker，安静期已连续 "
                 f"{self.idle_quiet_rounds} 轮（约 "
                 f"{self.idle_quiet_rounds * self.interval // 60} 分钟），报平安。"]
        if backlog_rows:
            lines.append("Backlog 清单（不含已完成，前 20 条）：")
            lines.extend(f"- {todo.text}" for todo in backlog_rows[:20])
            if len(backlog_rows) > 20:
                lines.append(f"- …等 {len(backlog_rows)} 条")
        else:
            lines.append("Backlog 清单：无条目。")
        lines.append("如 Backlog 有可派/排队条目，请评估续派；否则无需动作。")
        freshness = self._freshness_note()
        if freshness:
            lines.append(freshness)
        lines.append("请接手编排。")
        epoch = self._idle_quiet_epoch(ctx, now)
        engine_result = self._active_engine_wake(
            event_id=f"idle-quiet:{epoch}", reason="idle-quiet",
            message="\n".join(lines), agents=agents, now=now)
        outcome = str(engine_result.get("outcome") or "error")
        if outcome != "error":
            prev = self._read_idle_state() or {}
            self._write_idle_state(
                ctx.get("buckets") or {}, prev.get("pendingNotify"),
                idle_quiet_epoch=None)
            self.last_wake_at = now
            self.idle_quiet_rounds = 0
            result["woke"] = True
            result["idleWake"] = True
            result["idleQuietRounds"] = 0
        return True

    def _idle_change_gate(self, result: dict, ctx: dict, agents: list[dict],
                          guard_cfg: dict, now: float) -> bool:
        if not (ctx["idle_wake_cfg"] == 0 and ctx["idle_quiet"]):
            return False
        pending = ctx["pending_notify"]
        if pending and not isinstance(pending.get("epoch"), (int, float)):
            # T233 M3：同一批增量稳定 epoch；旧状态首见补写。
            pending["epoch"] = int(now)
            self._write_idle_state(ctx["buckets"], pending)
        message = self._idle_change_wake(
            agents, now, guard_cfg["wakeCooldownMinutes"] * 60,
            ctx["pending_notify"])
        if message is None:
            return False
        self._write_idle_state(ctx["buckets"], None)
        result["woke"] = True
        result["idleChangeWake"] = True
        return True

    def _main_engine_step(self, ctx: dict, agents: list, message: str,  # noqa: PLR0913
                          reason: str, now: float, state: dict) -> str:
        pass
        return crew_wake_main.process(
            self, ctx=ctx, agents=agents, message=message, reason=reason,
            now=now, state=state)

    def _active_engine_wake(self, *, event_id: str, reason: str,
                            message: str, agents: list, now: float) -> dict:
        """T233 M3b：4 处主动唤醒统一入口；引擎恒为唯一决策路径。

        引擎异常只写 `wake-engine-error` 审计 + receipt_required 告警，
        不注入、不回退旧 `_wake`。
        """
        state: dict = {}
        try:
            pass
            return crew_wake_main.process_active(
                self, event_id=event_id, reason=reason, message=message,
                agents=agents, now=now, state=state)
        except Exception as exc:  # noqa: BLE001 - 审计+告警，不回退
            if state.get("injected"):
                return {"action": "inject", "outcome": "prompt",
                        "injected": 1}
            self._main_engine_error(exc, now)
            return {"action": "inbox", "outcome": "error", "injected": 0}

    def _main_engine_error(self, exc: Exception, now: float) -> None:
        """异常审计+告警；不注入、不回退旧路径。"""
        self.log(f"主 wake 引擎异常：{type(exc).__name__}: {exc}")
        try:
            pass
            crew_wake_main.audit_error(self.crew_dir, exc, now)
            message = (f"主 wake 引擎异常（{type(exc).__name__}），"
                       "本轮未注入，待下轮重试")
            self._write_notification(message, receipt_required=True)
            self._notify_logged("guard 主 wake 引擎异常", message,
                                "main-engine-error")
        except Exception:  # noqa: BLE001, S110
            pass

    def _content_engine_eligible(self, agent: dict) -> bool:
        """P1-3：复算 content 引擎本轮是否真会接管该目标（同 process 入口门）。

        仅凭配置 ≠ 本轮已处置；config 开关、目标身份、kind、status、pane
        任一不满足时，unconsumed 必须按原口径注入，不得被全局短路。
        """
        if str(agent.get("name") or "").strip() != self.helm:
            return False
        guard_cfg = self.content_guard_cfg
        if guard_cfg is None:
            try:
                guard_cfg = load_config(self.root)["guard"]
            except Exception:  # noqa: BLE001 - 配置不可读按未接管
                return False
        if not (guard_cfg.get("focusedContentFallback")
                and self.focused_empty_inject):
            return False
        kind = str(agent.get("agent") or "").strip().lower()
        if kind not in (guard_cfg.get("focusedContentFallbackAgents") or ()):
            return False
        if str(agent.get("agent_status") or "") not in ("idle", "done"):
            return False
        # P2-1（content 复审）：本轮确有 helm 回执 due 才延后 unconsumed，
        # 避免两通道数据源短暂不一致时被全局短路。
        return bool(self._agent_pane(agent)) and self._content_receipt_due()

    def _content_receipt_due(self) -> bool:
        """content 引擎本轮是否有 helm 回执待叫醒（与 `_helm_wake_due` 同源）。"""
        try:
            registry = self._dispatch_registry()
            unread = [receipt for receipt in self._unread_inbox_receipts()
                      if str(receipt.get("kind") or "receipt")
                      != "notification"]
            receipts, _keys = self._helm_target_receipts(unread, registry)
            return bool(self._helm_wake_due(
                receipts, self.clock(), self._helm_wake_settings()))
        except Exception:  # noqa: BLE001 - 读失败按可接管（保守延后）
            return True

    def _content_engine_step(self, ctx: dict, guard_cfg: dict,  # noqa: PLR0913
                             agents: list, reason: str,
                             ctx_alerts: list, now: float) -> bool:
        """引擎单轮处置；异常审计+ack 告警并视为已处置（不回退旧注入）。"""
        try:
            pass
            result = crew_wake_content.process(
                self, ctx=ctx, agents=agents, reason=reason,
                ctx_alerts=ctx_alerts, now=now, guard_cfg=guard_cfg)
            return bool(result.get("handled"))
        except Exception as exc:  # noqa: BLE001 - 不得静默丢 content 兜底
            self.log(f"content 引擎异常：{type(exc).__name__}: {exc}")
            message = (f"content-fallback 引擎异常（{type(exc).__name__}），"
                       "本轮未处置，下轮重试")
            try:
                pass
                crew_wake_edge.audit_event(self.crew_dir, {
                    "ts": now, "kind": "wake-engine-error",
                    "channel": "guard-content-fallback",
                    "event_id": "content-episode",
                    "error": type(exc).__name__})
                self._write_notification(message, receipt_required=True)
                self._notify_logged("guard content 引擎异常", message,
                                    "content-engine-error")
            except Exception:  # noqa: BLE001, S110
                pass
            return True

    def _edge_engine_step(self, ctx: dict, guard_cfg: dict,
                          agents: list, now: float) -> dict:
        """T233 M3b：edge 引擎每轮一次，恒为唯一决策路径。"""
        try:
            pass
            return crew_wake_edge.process(self, ctx.get("edge_facts") or {},
                                          now, agents, guard_cfg) or {}
        except Exception as exc:  # noqa: BLE001 - 引擎异常不得静默丢边沿
            self._edge_engine_error(exc, ctx)
            return {}

    def _edge_engine_error(self, exc: Exception, ctx: dict) -> None:
        """异常：写 wake-engine-error 审计 + receipt_required 告警；不回退旧路径。"""
        self.log(f"edge 引擎异常：{type(exc).__name__}: {exc}")
        event_id = "edge-episode"
        try:
            seqs = ((ctx.get("edge_facts") or {}).get("finished_seqs") or {})
            if seqs:
                worker, seq = next(iter(seqs.items()))
                event_id = f"edge:{worker}|{seq}"
        except Exception:  # noqa: BLE001, S110
            pass
        record = {"ts": time.time(), "kind": "wake-engine-error",
                  "channel": "edge", "event_id": event_id,
                  "error": type(exc).__name__}
        try:
            pass
            crew_wake_edge.audit_event(self.crew_dir, record)
        except Exception:  # noqa: BLE001, S110
            pass
        message = (f"edge 引擎异常（{type(exc).__name__}），"
                   "边沿保留待重试")
        try:
            self._write_notification(message, receipt_required=True)
            self._notify_logged("guard 边沿引擎异常", message,
                                "edge-engine-error")
        except Exception:  # noqa: BLE001, S110
            pass

    def _pending_digest_due(self, now: float, guard_cfg: dict) -> bool:
        """T332：聚合缓冲非空且窗口已满（无新 reason 时也要补发，不能静默吞掉）。"""
        window = int(guard_cfg.get(
            "wakeDigestMinutes", DEFAULT_WAKE_DIGEST_MINUTES))
        if window <= 0:
            return False
        return guard_wake_digest.due(self.crew_dir, now, window * 60)

    def _flush_pending_digest(self, result: dict, ctx: dict, agents: list[dict],
                              guard_cfg: dict, now: float) -> dict:
        """T332：本轮无新 reason 时补发已到期聚合缓冲。"""
        if not self._pending_digest_due(now, guard_cfg):
            return result
        return self._wake_or_skip(
            result, ctx, "guard 叫醒聚合窗口到期", [], guard_cfg,
            agents, now, digest_due=True)

    def _wake_or_skip(self, result: dict, ctx: dict, reason: str,  # noqa: C901, PLR0912, PLR0913
                      ctx_alerts: list[dict], guard_cfg: dict,
                      agents: list[dict], now: float, *,
                      digest_due: bool = False) -> dict:
        """T233 M3b-4：决策归引擎；保留全局冷却/心跳/到期门作为传输限流。"""
        blocked = ctx["blocked"]
        cooldown = guard_cfg["wakeCooldownMinutes"] * 60
        blocked_due: list[dict] = []
        blocked_repeat_due = False
        if blocked or ctx["approval_due"]:
            if blocked:
                blocked_due, blocked_repeat_due = self._blocked_due(
                    now, blocked, guard_cfg["blockedRepeatMinutes"] * 60)
            if not blocked_due and not ctx["approval_due"]:
                self.log(f"卡住未到重复叫醒间隔，跳过叫醒：{reason}")
                return result
            if (not blocked_repeat_due and not ctx["approval_repeat_due"]
                    and self.last_wake_at is not None
                    and now - self.last_wake_at < cooldown):
                self.log(f"冷却中，跳过叫醒：{reason}")
                return result
        else:
            due_edges = ctx.get("due_edges") or []
            if digest_due and getattr(self, "round_wake_owner", None):
                return result  # 本轮已由其它引擎注入，缓冲留到下轮
            if not (digest_due or ctx["pending_idle"] or ctx["fast_wake"]
                    or due_edges or ctx_alerts):
                return result
            if self.last_wake_at is not None and now - self.last_wake_at < cooldown:
                if not ctx["fast_wake"]:
                    self.log(f"冷却中，跳过叫醒：{reason}")
                return result
            heartbeat = guard_cfg["pendingHeartbeatMinutes"] * 60
            if (not digest_due and not (ctx["fast_wake"] or due_edges or ctx_alerts)
                    and self.last_pending_wake_at is not None
                    and now - self.last_pending_wake_at < heartbeat):
                self.log(f"pending 心跳未到间隔，跳过叫醒：{reason}")
                return result
        if digest_due:
            window = int(guard_cfg.get(
                "wakeDigestMinutes", DEFAULT_WAKE_DIGEST_MINUTES))
            message = guard_wake_digest.hold(
                self.crew_dir, [], now, window * 60)
        else:
            message = self._select_wake_message(
                ctx, reason, ctx_alerts, guard_cfg, bool(blocked), now)
        if message is None:
            return result
        state = {"injected": False}
        try:
            self._main_engine_step(
                ctx, agents, message, reason, now, state)
        except Exception as exc:  # noqa: BLE001
            if not state.get("injected"):
                self._main_engine_error(exc, now)
            woke_ok = False
        else:
            # T233 M3b-5：只有真实注入才报 woke；inbox/wait 不推进冷却。
            woke_ok = bool(state.get("injected"))
        if woke_ok:
            # P2：异常路径不推进冷却、不报 woke。
            self.last_wake_at = now
            for agent in blocked_due:
                key = self._blocked_key(agent)
                if key:
                    self.blocked_last_wake[key] = now
            for agent in blocked:
                key = self._blocked_key(agent)
                if key:
                    self.blocked_wake_epoch[key] = (
                        int(self.blocked_wake_epoch.get(key, 0) or 0) + 1)
            for entry in ctx["approval_due"]:
                self.approval_last_wake[self._approval_key(entry)] = now
            if not blocked and not ctx["approval_due"]:
                self.last_pending_wake_at = now
            result["woke"] = True
        return result

    def _select_wake_message(self, ctx: dict, reason: str, ctx_alerts: list,  # noqa: PLR0913
                             guard_cfg: dict, blocked: bool,
                             now: float) -> str | None:
        """T176 A1：选择叫醒正文；普通事件窗口未满返回 None（本轮暂不叫）。"""
        if blocked or ctx["approval_due"]:
            cleared = guard_wake_digest.clear(self.crew_dir, "urgent 叫醒优先")
            if cleared:
                self.log(f"urgent 叫醒优先，清空聚合缓冲 {cleared} 条")
            return self._wake_message(ctx, reason, ctx_alerts, now)
        window = int(guard_cfg.get(
            "wakeDigestMinutes", DEFAULT_WAKE_DIGEST_MINUTES))
        if window <= 0:
            return self._wake_message(ctx, reason, ctx_alerts, now)
        digest = self._digest_hold(ctx, reason, ctx_alerts, now, guard_cfg)
        if digest is None:
            self.log(f"叫醒聚合窗口内，暂不叫：{reason}")
        return digest

    def _round_wake_events(self, reason: str,
                           ctx_alerts: list[dict]) -> list[tuple[str, str]]:
        """T242 P1 wake merge：同一轮多条 wake 事件拆项保留（不丢关键项）。

        reason 以「；」分隔多因（blocked/stuck/fast_wake/ctx 告警等），逐项
        入聚合缓冲；ctx 告警正文未出现在 reason 时补入。同轮同 key 去重。
        """
        events: list[tuple[str, str]] = []
        parts = [part.strip() for part in str(reason or "").split("；")
                 if part.strip()] or [str(reason or "").strip()]
        for part in parts:
            events.append((f"reason:{part[:60]}", part))
        for alert in ctx_alerts or []:
            name = str(alert.get("name") or "")
            role = str(alert.get("role") or "worker")
            ratio = float(alert.get("ratio") or 0)
            line = f"{role} ctx 告警：{name} {ratio:.0%}"
            if not any(line in text for _key, text in events):
                events.append((f"ctx:{role}:{name}", line))
        merged, _ = guard_wake_digest.merge_events(events)
        return merged

    def _digest_hold(self, ctx: dict, reason: str, ctx_alerts: list[dict],
                     now: float, guard_cfg: dict) -> str | None:
        """T176 A1 + T242：普通叫醒入聚合缓冲；同轮多条事件合并为一条摘要。

        窗口未满返回 None，满返回 digest 正文；窗口内各轮的 finished_seqs
        累积到 digest_finished_seqs，flush 时回写 woken_completion。
        """
        window = int(guard_cfg.get(
            "wakeDigestMinutes", DEFAULT_WAKE_DIGEST_MINUTES)) * 60
        for key, seq in (ctx.get("finished_seqs") or {}).items():
            if isinstance(seq, int):
                self.digest_finished_seqs[key] = seq
        events = self._round_wake_events(reason, ctx_alerts)
        digest = guard_wake_digest.hold(self.crew_dir, events, now, window)
        if digest is not None:
            self._digest_consume_seqs = dict(self.digest_finished_seqs)
            self.digest_finished_seqs.clear()
        return digest

    def _wake_guidance(self, reason: str,
                       ctx_alerts: list[dict]) -> list[str]:
        """T242：叫醒文案给现状/口径/动作/命令，避免总舵翻源码确认阈值。"""
        lines: list[str] = []
        roles = {str(item.get("role") or "") for item in ctx_alerts or []}
        try:
            pre_edit = float(load_config(self.root)["guard"]["preEditCtxWarn"])
        except Exception:  # noqa: BLE001 - 配置不可读用默认口径
            pre_edit = DEFAULT_PRE_EDIT_CTX_WARN
        if "worker" in roles:
            lines.append(
                f"口径：worker ctx 告警是开工前预警线 {pre_edit:.0%}（按 ctx 占比），"
                "不是总舵交接线；该做什么：视需要让该工位 /compact 或继续，"
                "无需交接/翻源码。")
        if "firstmate" in roles:
            try:
                helm_cfg = load_config(self.root)["helm"]
                warn, handoff = helm_cfg["ctxWarn"], helm_cfg["ctxHandoff"]
            except Exception:  # noqa: BLE001
                warn, handoff = 0.55, 0.60
            lines.append(
                f"口径：firstmate 预警线 {warn:.0%} / 交接线 {handoff:.0%}；"
                "该做什么：达预警线停止接新切片并准备 compact/交接，达交接线"
                "执行 `crew ops handoff write --flow <flow>` "
                "后换副舵；无需翻源码。")
        if "blocked" in reason or "卡住" in reason or "审批" in reason:
            lines.append(
                "该做什么：按 blocked/审批项处置（`crew ops "
                "task show <id>` / pane read），处置后回报；处置前不派新活。")
        elif "完成待核收" in reason or "完成边沿" in reason:
            lines.append(
                "该做什么：按 inbox 回执核收（`crew msg read "
                "<id>` 后标读），核产物/commit；无需翻源码或进度文件。")
        else:
            lines.append(
                "该做什么：按 plan Next Step / `crew ops task "
                "open` 推进；无待办则无需动作；无需翻源码或进度文件。")
        lines.append(
            "命令：`crew preflight`；"
            "`crew ops task running|open|ready`")
        return lines

    def _wake_message(self, ctx: dict, reason: str,
                      ctx_alerts: list[dict], now: float) -> str:
        """T242：首行保留 `guard 叫醒：<原因>`，后附现状/口径/动作/命令。

        原因行聚合全部当轮事件（不丢关键项）；说明行让总舵无需翻源码确认阈值。
        """
        lines = [f"guard 叫醒：{reason}"]
        lines.extend(self._wake_guidance(reason, ctx_alerts))
        return "\n".join(lines)

    def run_once(self) -> dict:
        now = self.clock()
        self.wake_prompt_this_round = False
        self.wake_input_verdict = None
        self.round_wake_owner = None
        self._round_wake_file_parts = []
        guard_cfg, rework, promises, agents, error = self._round_prelude(now)
        if error is not None:
            return error
        self.content_guard_cfg = guard_cfg
        try:
            self._scan_task_protocol(now)
        except Exception as exc:  # noqa: BLE001 - W2 shadow 不阻断值守
            self.log(f"任务协议对账异常：{type(exc).__name__}: {exc}")
        self._check_feedback_aging()
        ctx = self._collect_round(agents, guard_cfg, now)
        ctx["agents"] = agents
        ctx["guard_cfg"] = guard_cfg
        ctx["progress_patrol"] = self._progress_patrol_step(guard_cfg, now)
        # T117：先归档过期/失联 pane 的告警，再进入本轮交接/扫描（本轮的活跃
        # pane 不会被误清；旧单文件在此迁移到结构化文件）。
        self._prune_ctx_alerts({
            self._agent_pane(agent) for agent in agents
            if self._agent_pane(agent)})
        self._update_signals(ctx, guard_cfg, now)
        self._flush_prompt_queues(agents, ctx["finished"], now)
        reason, ctx_alerts = self._build_reason(ctx, now)
        result = self._build_result(ctx, reason, rework, promises, now)
        if self._handoff_gate(result, ctx, agents, guard_cfg):
            # T278：交接轮不产生完成边沿（含新总舵替换）；清空本轮候选，避免
            # 交接态稳定后被下一轮误当作 worker 完成叫醒。
            self.completion_candidates.clear()
            return result
        if self._retro_gate(result, ctx, agents, now):
            return result
        if self._idle_fallback_gate(result, ctx, agents, guard_cfg, now):
            return result
        # T233 M3b-1：edge 引擎依赖 `_update_signals` 的 edge_facts，且须在
        # 早退门（handoff/retro/idle）之后注入，避免交接轮越权叫醒。
        edge_result = self._edge_engine_step(ctx, guard_cfg, agents, now)
        if edge_result.get("injected"):
            result["woke"] = True
        # T219：早退门之后、普通叫醒之前，每轮一次 content 采样/兜底。
        # 命中触发轮直接返回，避免同轮再走 _wake_or_skip 造成双注入。
        handled = self._content_engine_step(
            ctx, guard_cfg, agents, reason, ctx_alerts, now)
        if handled:
            result["contentFallback"] = True
            return result
        if not reason:
            if self._idle_change_gate(result, ctx, agents, guard_cfg, now):
                return result
            return self._flush_pending_digest(result, ctx, agents,
                                              guard_cfg, now)
        return self._wake_or_skip(result, ctx, reason, ctx_alerts,
                                  guard_cfg, agents, now)

    def run_forever(self) -> None:
        while True:
            try:
                result = self.run_once()
            except Exception as exc:  # noqa: BLE001 - 单轮异常不终止值守
                self.log(f"轮次异常：{type(exc).__name__}: {exc}")
            else:
                # 2.2.34/13：连续找不到总舵达上限 → 正常返回（rc=0，
                # main 的 finally 释放 guard.lock）。
                if result.get("guardExit"):
                    return
            time.sleep(self.interval)
