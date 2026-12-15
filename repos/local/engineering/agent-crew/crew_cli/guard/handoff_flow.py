"""Guard 值守 mixin：handoff_flow 职责（自 crew-guard 迁入）。"""

from __future__ import annotations

from ..core import helm_agent_name
from ..core import identity as crew_identity
from ..core import util as crew_util
from . import handoff_model as crew_handoff
from .config import load_config
from .constants import (
    CTX_WARN_REMIND_SECONDS,
    CTX_WARN_REMIND_STEP_K,
    HANDOFF_IDLE_REMIND_ROUNDS,
    HANDOFF_MAX_RETRIES,
    HANDOFF_STALL_ROUNDS,
    SELF_HEAL_HEALTHY_STATUSES,
    utc_now,
)
from .parsing import (
    _float_or_none,
    _int_or_zero,
)
from .runtime import validate_handoff_fields


class HandoffFlowMixin:
    def _continue_handoff_wait(
            self, fields: dict[str, str],
            agents: list[dict]) -> tuple[dict | None, dict | None]:
        successor = fields.get("new", "")
        old_pane = fields.get("oldPane", "")
        if not successor:
            return None, self._handoff_fail("state", "guard.handoff 缺 new", fields)
        # 旧舵身份一律取 handoff old：guard 重启后 self.helm 可能已是继任。
        old_name = fields.get("old") or self.helm
        base = {
            "old": old_name,
            "oldPane": old_pane,
            "oldTab": fields.get("oldTab", ""),
            "new": successor,
            "newPane": fields.get("newPane", ""),
            "newTab": fields.get("newTab", ""),
            # T163：旧格式无 startedAt；失败会改写 time，此处补齐交接起始基准。
            "startedAt": fields.get("startedAt") or fields.get("time", ""),
            "time": utc_now(),
            "reason": fields.get("reason", ""),
        }

        agent = self._find_agent(agents, successor)
        status = str(agent.get("agent_status") or "") if agent else ""
        if status == "working" and fields.get("successorWasWorking") != "1":
            self._write_handoff(successorWasWorking="1")
            fields["successorWasWorking"] = "1"
            self.log(f"继任 {successor} 正在接手")
        # FB-104：继任已产出首报/回执即视为接手成功——交互式继任可能在做完首报
        # 后立即回到 idle，采样永远等不到 working（successorWasWorking 未置 1）。
        # P2-3：blocked 继任不能靠回执直接关旧舵（唯一总舵可能 blocked），
        # 继续按 blocked 走有界等待，旧舵保留并最终失败通知。
        since = fields.get("startedAt") or fields.get("time", "")
        report_at = ""
        if status != "blocked":
            report_at = self._successor_first_report_at(successor, since)
        reported = bool(report_at)
        if reported:
            self._record_first_report(
                successor, fields, report_at, reason="receipt")
            if fields.get("successorWasWorking") != "1":
                self._write_handoff(successorWasWorking="1")
                fields["successorWasWorking"] = "1"
                self.log(f"继任 {successor} 已有首报回执，视为已接手")
        ready = status == "done" or (
            status == "idle" and fields.get("successorWasWorking") == "1"
        ) or reported
        if ready and not fields.get("firstReportAt"):
            # T230：无回执但状态已 done/idle 接手，按“首轮处理完成”记录一次。
            self._record_first_report(
                successor, fields, utc_now(), reason=f"status={status or 'unknown'}")
        if not ready:
            outcome = self._handoff_wait_round(successor, agent, status, base)
            if outcome is not None:
                return None, outcome
            return None, {"action": "wait", "reason": f"等待继任 {successor} 首报"}
        return {"base": base, "successor": successor,
                "old_pane": old_pane, "old_name": old_name}, None

    def _handoff_wait_round(
            self, successor: str, agent: dict | None, status: str,
            base: dict[str, str]) -> dict | None:
        """未就绪的一轮等待（FB-104/P2-4）：返回 None=继续等待，dict=本轮结论。

        - 缺失/blocked/unknown：连续 HANDOFF_STALL_ROUNDS 轮 → failed；
        - idle 等可达状态：不累计失败轮次；idle 无首报长窗提醒人工一次。
        """
        stalled = agent is None or status in ("blocked", "unknown")
        state_text = "不存在" if agent is None else (status or "未知")
        if stalled:
            self.handoff_wait_rounds += 1
            self.handoff_wait_note = state_text
            if self.handoff_wait_rounds >= HANDOFF_STALL_ROUNDS:
                return self._handoff_fail(
                    "首报等待",
                    f"继任 {successor} {state_text}"
                    f"（连续 {self.handoff_wait_rounds} 轮）",
                    base,
                )
            self.log(
                f"继任 {successor} {state_text}，等待首报"
                f"（{self.handoff_wait_rounds}/{HANDOFF_STALL_ROUNDS} 轮）"
            )
            return None
        if status == "idle":
            self.handoff_idle_rounds += 1
        if self.handoff_wait_note != state_text:
            self.handoff_wait_note = state_text
            self.log(
                f"继任 {successor} {state_text}"
                "（可达，不累计失败轮次），等待首报"
            )
        if (status == "idle"
                and self.handoff_idle_rounds >= HANDOFF_IDLE_REMIND_ROUNDS
                and not self.handoff_idle_notified):
            self.handoff_idle_notified = True
            self._notify_handoff(
                "guard 交接等待",
                f"继任 {successor} 连续 {self.handoff_idle_rounds} 轮空闲且无首报；"
                "交接仍在等待、旧舵保留。请人工核查继任是否收到交接 prompt。",
            )
            self.log(
                f"继任 {successor} 空闲无首报 "
                f"{self.handoff_idle_rounds} 轮，已提醒人工核查"
            )
        return None

    def _successor_first_report_at(self, successor: str, since: str = "") -> str:
        """继任首报回执的 ts；未找到返回空串（FB-104/T230）。

        只认 from=继任 且（status=done 或带 `handoff_read_bytes`）的回执；handoff
        带起始时间时要求回执 ts 不早于该时间，避免旧任务回执误判。状态口径与
        runtime 无关（qoder/opencode/claude 共用 inbox 真源）。
        """
        since_epoch = crew_util.parse_iso_epoch(since)
        for receipt in self._inbox_receipts():
            if str(receipt.get("from") or "") != successor:
                continue
            receipt_status = receipt.get("status")
            # P2-3：blocked 回执不算接手成功（唯一总舵可能 blocked，须保留旧舵）。
            if receipt_status == "blocked":
                continue
            if receipt_status != "done" and "handoff_read_bytes" not in receipt:
                continue
            receipt_ts = str(receipt.get("ts") or "").strip()
            if since_epoch is not None:
                ts_epoch = crew_util.parse_iso_epoch(receipt_ts)
                if ts_epoch is None or ts_epoch < since_epoch:
                    continue
            return receipt_ts or utc_now()
        return ""

    def _successor_first_report(self, successor: str, since: str = "") -> bool:
        return bool(self._successor_first_report_at(successor, since))

    def _record_first_report(self, successor: str, fields: dict[str, str],
                             report_at: str = "", reason: str = "") -> str:
        """T230：记录新舵首报时间/耗时（幂等），并写 agent-log 事件。"""
        existing = str(fields.get("firstReportAt") or "").strip()
        if existing:
            return existing
        first_at = report_at or utc_now()
        started_at = str(fields.get("startedAt") or fields.get("time") or "")
        start_epoch = crew_util.parse_iso_epoch(started_at)
        end_epoch = crew_util.parse_iso_epoch(first_at)
        duration = ""
        if start_epoch is not None and end_epoch is not None:
            duration = str(max(0, round(end_epoch - start_epoch)))
        self._write_handoff(
            firstReportAt=first_at, firstReportSec=duration,
            successorWasWorking="1",
        )
        fields["firstReportAt"] = first_at
        fields["firstReportSec"] = duration
        fields["successorWasWorking"] = "1"
        self._audit_agent_log(
            "handoff-first-report", successor,
            startedAt=started_at, firstReportAt=first_at,
            durationSec=duration, source=reason or "receipt",
        )
        # CTX-HANDOFF S1：guard 是 handoff-degraded.json 的唯一写入者；快照有效即清零。
        try:
            crew_handoff.record_degraded_for_current_state(self.root)
        except Exception as exc:  # noqa: BLE001 - degraded 记账不影响首报判定
            self.log(f"handoff degraded 记账失败：{type(exc).__name__}: {exc}")
        self.log(
            f"继任 {successor} 首报完成：{first_at}"
            f"（startedAt={started_at or '缺失'}，耗时={duration or '未知'}s）"
        )
        return first_at

    def _self_heal_target_healthy(
            self, agent: dict, agents: list[dict], pane: str) -> bool:
        """P1-1：自愈目标必须 idle/working、在册且非审批中；blocked/unknown 拒绝。"""
        if str(agent.get("agent_status") or "").strip() \
                not in SELF_HEAL_HEALTHY_STATUSES:
            return False
        try:
            pending = self._detect_stuck(agents, self.clock())
        except Exception:  # noqa: BLE001 - 审批状态无法确认时保守不自愈
            return False
        name = str(agent.get("name") or "")
        for item in pending or []:
            if (str(item.get("agent") or "") == name
                    or (pane and str(item.get("pane") or "") == pane)):
                return False
        return True

    def _registry_live_helm(  # noqa: C901
            self, agents: list[dict]) -> tuple[str, str, str] | None:
        """T230：registry 唯一最新 helm 且在 agent list 可唯一定位 → (name,pane,tab)。

        P1-1：只接受健康继任（idle/working、在册唯一、非审批中）；blocked/unknown
        或无可用状态一律返回 None，保持 failed，不得关闭旧舵 pane/tab。
        """
        try:
            registry = self._dispatch_registry()
        except Exception:  # noqa: BLE001 - 注册表不可读时不自愈
            return None
        registry_helm, note = crew_identity.pick_registry_helm(registry)
        if registry_helm is None and note.startswith("registry 无 role=helm"):
            # T230：registry 无 helm 记录时回退配置 helm.agentName（唯一现役口径）。
            configured = ""
            try:
                raw_cfg = helm_agent_name.load_config(self.root)
                helm_cfg = raw_cfg.get("helm") if isinstance(raw_cfg, dict) else None
                if isinstance(helm_cfg, dict):
                    configured = str(helm_cfg.get("agentName") or "").strip()
            except (OSError, ValueError):
                configured = ""
            if configured:
                registry_helm = crew_identity.RegistryHelm(configured, {})
        if registry_helm is None:
            return None
        matches = [
            agent for agent in agents
            if str(agent.get("name") or "") == registry_helm.name
        ]
        if len(matches) != 1:
            return None
        pane = str(matches[0].get("pane_id") or "").strip()
        tab = str(matches[0].get("tab_id") or "").strip()
        registry_pane = str(registry_helm.info.get("pane") or "").strip()
        if not pane or not tab:
            return None
        if registry_pane and registry_pane != pane:
            return None
        if not self._self_heal_target_healthy(matches[0], agents, pane):
            # blocked/unknown/审批中：保持 failed，等人工或下次成功交接。
            return None
        return registry_helm.name, pane, tab

    def _reset_failed_handoff(self, fields: dict[str, str]) -> dict:
        """T230：显式 reset 清除失败状态（人工写 reset=1 到 guard.handoff）。"""
        self._write_handoff(
            phase="done", result="ok", error="", reset="",
            recoveredAt=utc_now(), recoveredFrom="explicit-reset",
            successorWasWorking=fields.get("successorWasWorking", "0"),
        )
        self.log("handoff 失败状态已按显式 reset 清除")
        return {"action": "none"}

    def _recover_failed_handoff_via_registry(
            self, fields: dict[str, str], agents: list[dict]) -> bool:
        """T230：failed 时按 registry 唯一现役自愈（与 T204 phase=done 权威一致）。"""
        target = self._registry_live_helm(agents)
        if target is None:
            return False
        name, pane, tab = target
        self._write_handoff(
            phase="done", result="ok", new=name, newPane=pane, newTab=tab,
            successorWasWorking="1", doneAt=utc_now(), recoveredAt=utc_now(),
            recoveredFrom="failed", error="", reclaim="", reset="",
        )
        self.helm = name
        name_note = self._sync_helm_agent_name(name)
        self.handoff_failed_noted = False
        self.handoff_attempted = False
        self.handoff_wait_rounds = 0
        self.handoff_close_rounds = 0
        self.handoff_wait_note = ""
        self.handoff_idle_rounds = 0
        self.handoff_idle_notified = False
        self._notify_handoff(
            "guard 交接",
            f"交接失败已按 registry 唯一现役自愈：{name}"
            f"（pane {pane}，tab {tab}）；请 Captain 知悉{name_note}。",
        )
        self.log(
            f"交接失败自愈（registry 唯一现役）：{fields.get('new') or '(空)'}"
            f" → {name}（pane {pane}，tab {tab}）{name_note}")
        return True

    def _recover_failed_handoff(self, fields: dict[str, str],
                                agents: list[dict]) -> bool:
        """failed 交接自愈（FB-104）：继任已有首报回执 → 改写 done/ok。

        失败可能发生在 guard 采样空窗（继任已完成首报又回到 idle）。此时按
        实际接手处理：清 reclaim 标记让旧舵残留回收照常执行一次。blocked/
        unknown/审批中继任不自愈（旧舵保留，P1-1/P2-3）；自愈成功后复位
        attempted 等等待字段（P1-2），同进程内可再次交接。
        """
        successor = str(fields.get("new") or "").strip()
        matches = [
            agent for agent in agents
            if successor and str(agent.get("name") or "") == successor
        ] if successor else []
        if len(matches) != 1:
            return False
        agent = matches[0]
        # P1-1：仅健康继任（idle/working、在册唯一、非审批中）可自愈。
        if not self._self_heal_target_healthy(
                agent, agents, self._agent_pane(agent)):
            return False
        # P1-1：失败会把 time 重写为失败时刻，自愈基准用交接起始 startedAt。
        since = fields.get("startedAt") or fields.get("time", "")
        report_at = self._successor_first_report_at(successor, since)
        if not report_at:
            return False
        self._record_first_report(
            successor, fields, report_at, reason="recovered-receipt")
        self._write_handoff(
            phase="done", result="ok", successorWasWorking="1",
            doneAt=utc_now(), recoveredAt=utc_now(), error="", reclaim="",
            reset="",
        )
        self.helm = successor
        name_note = self._sync_helm_agent_name(successor)
        self.handoff_failed_noted = False
        # P1-2：与 _continue_handoff_finish 同口径复位，同进程内可再次交接。
        self.handoff_attempted = False
        self.handoff_wait_rounds = 0
        self.handoff_close_rounds = 0
        self.handoff_wait_note = ""
        self.handoff_idle_rounds = 0
        self.handoff_idle_notified = False
        self._notify_handoff(
            "guard 交接",
            f"交接失败已恢复：继任 {successor} 已有首报回执，按实际接手处理；"
            f"请 Captain 知悉{name_note}。",
        )
        self.log(
            f"交接失败已恢复：继任 {successor} 已有首报回执（FB-104）{name_note}")
        return True

    def _continue_handoff_prepare(self, ctx: dict, fields: dict[str, str],
                                  agents: list[dict]) -> tuple[str, object]:
        base = ctx["base"]
        old_agent = self._find_agent(agents, ctx["old_name"])
        old_status = str(old_agent.get("agent_status") or "") if old_agent else ""
        # FB-045：操作前用 oldPane 反查真实 tab；手工 handoff 的 oldTab 可能沿用
        # 上一轮旧值。反查到就以反查为准并写回纠正；反查不到时 fail-soft。
        try:
            panes: list[dict] | None = self.list_panes()
        except Exception as exc:  # noqa: BLE001 - pane list 不可用时保持 legacy 兜底
            panes = None
            self.log(f"旧舵 pane/tab 反查失败（pane list）：{type(exc).__name__}: {exc}")
        check = validate_handoff_fields(fields, agents, panes)
        base["oldTab"] = check.old_tab
        base["tabCheck"] = f"{check.status}:{check.note}"
        if check.status == "mismatch":
            self.log(f"交接 oldTab 不一致：{check.note}；以反查为准并写回 handoff")
            self._write_handoff(oldTab=check.old_tab, tabCheck=base["tabCheck"])
        elif check.status == "missing_handoff_tab":
            self.log(f"交接 oldTab 缺失：{check.note}；已写回 handoff")
            self._write_handoff(oldTab=check.old_tab, tabCheck=base["tabCheck"])
        return old_status, check

    def _continue_handoff_close_pane(
            self, ctx: dict, old_status: str,
            check: object) -> tuple[bool, str, dict | None]:
        base = ctx["base"]
        old_name, old_pane = ctx["old_name"], ctx["old_pane"]
        close_note = f"旧舵 {old_name} 仍在运行（{old_status or 'working'}），未关闭"
        pane_closed = False
        if check.status == "pane_gone":
            close_note = (f"旧舵 {old_name} 的 pane {old_pane or '未知'} 已不存在；"
                          "旧 tab 未验证、未关闭")
            self.log(f"残留收敛：{close_note}")
        elif old_pane and old_status in ("", "idle", "done", "unknown"):
            code, output, error = self.dispatch(
                self.root, ["pane", "close", "--pane", old_pane,
                    "--caller", "guard"]
            )
            if code != 0:
                return False, "", self._handoff_fail("pane close", error or output, base)
            pane_closed = True
            close_note = "旧舵 pane 已关闭"
        elif not old_pane:
            close_note = "旧舵 pane 未知，未关闭"
        else:
            # 旧舵仍在 working/blocked：不杀，有界等待后转 failed 交人工。
            self.handoff_close_rounds += 1
            if self.handoff_close_rounds >= HANDOFF_STALL_ROUNDS:
                return False, "", self._handoff_fail(
                    "旧舵收口",
                    f"旧舵 {old_name} 连续 {self.handoff_close_rounds} 轮"
                    f"仍为 {old_status}，不自动关闭",
                    base,
                )
            self.log(
                f"{close_note}（{self.handoff_close_rounds}/{HANDOFF_STALL_ROUNDS} 轮）"
            )
            return False, "", {"action": "wait", "reason": close_note}
        return pane_closed, close_note, None

    def _continue_handoff_close_tab(self, old_tab: str, pane_closed: bool,
                                    close_note: str) -> str:
        if pane_closed and old_tab:
            remaining = None
            try:
                remaining = [
                    pane for pane in self.list_panes()
                    if isinstance(pane, dict)
                    and str(pane.get("tab_id") or "") == old_tab
                ]
            except Exception as exc:  # noqa: BLE001 - 无法确认剩余 pane 时不关旧 tab
                self.log(
                    f"旧 tab {old_tab} 剩余 pane 检查失败：{type(exc).__name__}: {exc}"
                )
            if remaining is None:
                close_note += f"；旧 tab {old_tab} 未关闭（无法确认剩余 pane）"
            elif remaining:
                close_note += (
                    f"；旧 tab {old_tab} 仍有 {len(remaining)} 个 pane，未关闭"
                )
            else:
                code, output, error = self.dispatch(
                    self.root, ["tab", "close", "--tab", old_tab,
                    "--caller", "guard"]
                )
                if code != 0:
                    detail = (error or output).strip()
                    close_note += f"；旧 tab {old_tab} 关闭失败（{detail}），已入清理队列重试"
                    self.log(f"旧 tab {old_tab} 关闭失败：{detail}")
                    self._cleanup_enqueue(
                        "tab", old_tab, detail, allow_helm=True)
                else:
                    close_note += f"；旧 tab {old_tab} 已关闭"
                    self._cleanup_remove("tab", old_tab)
        return close_note

    def _continue_handoff_finish(self, ctx: dict, close_note: str) -> dict:
        base, successor = ctx["base"], ctx["successor"]
        self._write_handoff(
            **base, phase="done", result="ok", successorWasWorking="1",
            doneAt=utc_now(), error="", recoveredFrom="", reset="",
        )
        self.helm = successor
        # 一次交接已完成；新 helm 后续再达阈值时允许再次交接（防同进程永久短路）。
        self.handoff_attempted = False
        self.handoff_wait_rounds = 0
        self.handoff_close_rounds = 0
        self.handoff_wait_note = ""
        self.handoff_idle_rounds = 0
        self.handoff_idle_notified = False
        # T102：交接完成再兜底同步一次（guard 重启跨过 started 写配置窗口时补写）。
        close_note += self._sync_helm_agent_name(successor)
        self._notify_handoff(
            "guard 交接",
            f"交接完成：{base['old']} → {successor}；{close_note}；请 Captain 知悉。",
        )
        self.log(f"交接完成：{base['old']} → {successor}；{close_note}")
        return {"action": "done", "reason": f"交接完成（{close_note}）",
                "new": successor, "newPane": base["newPane"]}

    def _continue_handoff(self, fields: dict[str, str], agents: list[dict]) -> dict:
        ctx, early = self._continue_handoff_wait(fields, agents)
        if early is not None:
            return early
        old_status, check = self._continue_handoff_prepare(ctx, fields, agents)
        pane_closed, close_note, early = self._continue_handoff_close_pane(
            ctx, old_status, check)
        if early is not None:
            return early
        close_note = self._continue_handoff_close_tab(
            ctx["base"]["oldTab"], pane_closed, close_note)
        return self._continue_handoff_finish(ctx, close_note)

    def _resolve_failed_handoff(
            self, fields: dict[str, str],
            agents: list[dict]) -> tuple[dict[str, str], int, bool, dict | None]:
        """failed 交接裁决（FB-104）：自愈 → 有界重试 → 停手等人工。

        返回 (fields, retry_next, failed_retry, early)；early 非空表示本轮直接返回。
        """
        if str(fields.get("reset") or "").strip().lower() in ("1", "true", "yes"):
            return fields, 0, False, self._reset_failed_handoff(fields)
        if self._recover_failed_handoff(fields, agents):
            return self._read_handoff(), 0, False, None
        if self._recover_failed_handoff_via_registry(fields, agents):
            return self._read_handoff(), 0, False, None
        retry = _int_or_zero(fields.get("retry"))
        # 只对「首报等待」失败自动重试——创建/关闭阶段失败重试会重复建资源
        # 或反复关同一个 pane（既有防循环口径保持不变）。
        retryable = str(fields.get("error", "")).startswith("首报等待")
        if not retryable or retry >= HANDOFF_MAX_RETRIES:
            if not self.handoff_failed_noted:
                self.handoff_failed_noted = True
                if retryable:
                    self.log(
                        f"上次交接失败（{fields.get('error', '')}）已达自动重试"
                        f"上限 {HANDOFF_MAX_RETRIES}，不再自动重试，等待人工处置"
                    )
                else:
                    self.log(
                        f"上次交接失败（{fields.get('error', '')}），"
                        "不再自动重试，等待人工处置"
                    )
            return fields, 0, False, {"action": "none"}
        # P2-2：失败继任仍在册时不新建继任（避免孤儿/双活总舵），保留现场
        # 等人工；仅当其已消失（agent 不在册）才允许新建。
        successor = str(fields.get("new") or "").strip()
        if successor and self._find_agent(agents, successor) is not None:
            if not self.handoff_failed_noted:
                self.handoff_failed_noted = True
                self.log(
                    f"上次交接失败（{fields.get('error', '')}）后失败继任 "
                    f"{successor} 仍在册，保留其 pane/tab 现场不自动重试"
                    "（避免孤儿/双活），等待人工处置"
                )
            return fields, 0, False, {"action": "none"}
        retry_next = retry + 1
        self.handoff_attempted = False
        self.handoff_wait_rounds = 0
        self.handoff_close_rounds = 0
        self.handoff_wait_note = ""
        self.handoff_idle_rounds = 0
        self.handoff_idle_notified = False
        self.handoff_failed_noted = False
        return fields, retry_next, True, None

    def _check_handoff(self, agents: list[dict]) -> dict:  # noqa: C901
        fields = self._read_handoff()
        phase = fields.get("phase")
        retry_next = 0
        failed_retry = False
        if phase == "started":
            return self._continue_handoff(fields, agents)
        if phase == "done" and fields.get("result") == "failed":
            fields, retry_next, failed_retry, early = self._resolve_failed_handoff(
                fields, agents)
            if early is not None:
                return early
            phase = fields.get("phase")
        if phase == "done" and not failed_retry:
            # done 不得永久短路：交接完成后继续监控继任总舵（handoff new）。
            successor = fields.get("new", "")
            if successor and successor != self.helm:
                self.log(f"交接已完成，改监控继任总舵 {successor}")
                self.helm = successor
            # FB-045：交接完成后回收残留旧 helm（一次有界，失败不阻断）。
            try:
                self._reclaim_residual_old_helm(fields, agents)
            except Exception as exc:  # noqa: BLE001 - 回收失败不阻断值守
                self.log(f"残留回收异常：{type(exc).__name__}: {exc}（不阻断值守）")

        ctx = self._ctx_for_helm(agents)
        if ctx is None:
            return {"action": "none"}
        ctx_k, pane, helm_name = ctx
        if helm_name != self.helm:
            self.helm = helm_name
        ratio = ctx_k / 1000.0
        cfg = load_config(self.root)["helm"]
        if ratio >= cfg["ctxHandoff"]:
            if phase == "warn":
                self.log("55–60% 窗口未完成，强制交接")
            return self._start_handoff(agents, ctx_k, pane, retry=retry_next)
        if ratio >= cfg["ctxWarn"]:
            return self._warn_handoff(
                agents, ctx_k, pane, ratio, phase, fields, cfg)
        return {"action": "none"}

    def _warn_handoff(self, agents: list[dict], ctx_k: float, pane: str,  # noqa: PLR0913
                      ratio: float, phase: str | None, fields: dict,
                      cfg: dict) -> dict:
        """T114/55%：带文档交接预警；注入走审批矩阵 + 输入区空安全门。"""
        # warn 不再一次性——每 +5%（50k）或 30 分钟重提醒一次；60% 交接判断
        # 在调用方先执行，phase=warn 不阻断交接。
        now_epoch = self.clock()
        last_warn_ctx = _float_or_none(fields.get("warnCtx"))
        last_warn_at = _float_or_none(fields.get("warnAtEpoch"))
        remind = (phase not in ("warn", "done") or last_warn_ctx is None
                  or last_warn_at is None
                  or ctx_k - last_warn_ctx >= CTX_WARN_REMIND_STEP_K
                  or now_epoch - last_warn_at >= CTX_WARN_REMIND_SECONDS)
        if not remind:
            # 仍在预警线以上：只刷新 warn 时间戳，保持告警新鲜，不重复通知。
            self._refresh_ctx_alert(pane, kinds={"warn"})
            return {"action": "none"}
        reason = f"ctx {ctx_k:g}k/1M ≥ {cfg['ctxWarn']:.0%} 预警阈值"
        if phase == "done":
            # T114 round-2：交接完成后只更新 warn 独立字段，绝不把
            # phase=done/result/doneAt 改回 warn（否则继任 30 分钟观察窗提前终止）。
            self._write_handoff(warnCtx=f"{ctx_k:g}",
                                warnAtEpoch=f"{now_epoch:.0f}")
        else:
            helm_agent = self._find_agent(agents, self.helm)
            old_tab = str(helm_agent.get("tab_id") or "") if helm_agent else ""
            self._write_handoff(
                phase="warn", old=self.helm, oldPane=pane, oldTab=old_tab,
                time=utc_now(), reason=reason, tabCheck="", reclaim="",
                warnCtx=f"{ctx_k:g}", warnAtEpoch=f"{now_epoch:.0f}",
            )
        body = (f"总舵 {self.helm} ctx 已达 {ctx_k:g}k/1M（{ratio:.0%}）。"
                f"口径：预警线 {cfg['ctxWarn']:.0%}、强制换舵线 {cfg['ctxHandoff']:.0%}"
                "（1M 窗口；两线只是极端兜底，按工作单元/主题/班次可主动轮换）。"
                f"该做什么：立即带文档交接——用 `python3 scripts/crew-ops.py handoff "
                f"write --flow <flow>` 整份写 .planning/<flow>/handoff.md"
                f"（状态/对话决策/下一步/阻塞/指针，≤2KB），下任只读文档即可接手；"
                f"guard 不解析、不覆盖正文；无需翻 crew-guard.py 源码确认阈值。"
                f"到 {cfg['ctxHandoff']:.0%} 未完成将强制换舵。")
        self._notify_logged("guard 交接预警", body, "交接预警")
        # P0-1：与 _wake 同口径——审批未闭合或输入区非空只落 guard.wake，
        # 绝不 herdr agent prompt（对话框会把注入消费成「批准」/覆盖草稿）。
        helm_agent = self._find_agent(agents, self.helm)
        approval_open = (helm_agent is not None
                         and self._helm_has_pending_ask(helm_agent, now_epoch))
        verdict = self._focused_empty_verdict()
        input_empty = str(verdict.get("verdict") or "") == "empty"
        prompted = False
        if not approval_open and input_empty:
            prompted = self._prompt_wake(body)
        if not prompted:
            self._write_wake_file(body)
            if approval_open:
                self.log("交接预警（审批未闭合，只写 guard.wake，不注入）")
            elif not input_empty:
                self.log(f"交接预警（输入区非空：{verdict.get('verdict')}，"
                         "只写 guard.wake，不注入）")
            else:
                self.log("交接预警注入失败，已落 guard.wake 待重试")
        self._update_ctx_alert(
            pane, kind="warn", line=f"guard 交接预警：{body}", name=self.helm)
        self.log(f"交接预警：{self.helm} ctx {ctx_k:g}k/1M")
        return {"action": "warn", "reason": reason}
