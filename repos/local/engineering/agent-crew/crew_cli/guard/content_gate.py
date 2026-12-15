"""Guard 值守 mixin：content_gate 职责（自 crew-guard 迁入）。"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime

from ..core import gitops as crew_gitops
from ..core import prompt_adapters as crew_prompt_adapters
from ..core import prompt_box as crew_prompt_box
from ..core import util as crew_util
from .config import load_config
from .constants import (
    CONTENT_FALLBACK_MAX_FAILURES,
    DEFAULT_DEGRADED_BACKOFF_SECONDS,
    DEFAULT_WAKE_MODE,
    DEGRADED_BACKOFF_MAX,
    DEGRADED_BACKOFF_MIN,
    DEGRADED_NOTIFY_FILE,
    DUE_DATE_RE,
    IDLE_CHANGE_STATE_FILE,
    IDLE_CHANGE_STATE_VERSION,
    WAKE_FILE_NAME,
    utc_now,
)
from .helpers import Todo
from .runtime import atomic_write_text
from .wake_engine import WakeItem, WakeStore, state_key


class ContentGateMixin:
    def _read_idle_state(self) -> dict | None:
        """读 guard.state.json（基线指纹 + 待补发增量）；缺/坏/版本不符返回 None。"""
        try:
            data = json.loads((self.crew_dir / IDLE_CHANGE_STATE_FILE)
                              .read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if (not isinstance(data, dict)
                or data.get("version") != IDLE_CHANGE_STATE_VERSION
                or not isinstance(data.get("buckets"), dict)):
            return None
        return data

    def _write_idle_state(self, buckets: dict[str, list[str]],
                          pending_notify: dict | None, *,
                          idle_quiet_epoch: int | None | str = "keep") -> None:
        if idle_quiet_epoch == "keep":
            prev = self._read_idle_state() or {}
            idle_quiet_epoch = prev.get("idleQuietEpoch")
        payload = {
            "version": IDLE_CHANGE_STATE_VERSION,
            "ts": utc_now(),
            "digest": hashlib.sha256(
                json.dumps(buckets, ensure_ascii=False, sort_keys=True)
                .encode("utf-8")).hexdigest(),
            "buckets": buckets,
            "pendingNotify": pending_notify,
            # 2.2.32/T76/B2：未消费唤醒状态恒随写（两写入路径互不丢；S1 向后兼容）
            "unconsumedWake": self.unconsumed_woken,
            # T114：ctx 失败计数恒随写（同款两写入路径互不丢）
            "ctxRead": self.ctx_read_state,
            # T233 M3：idle-quiet 主动唤醒 epoch（同安静期稳定，送达后清空）
            "idleQuietEpoch": idle_quiet_epoch,
        }
        try:
            atomic_write_text(self.crew_dir / IDLE_CHANGE_STATE_FILE,
                              json.dumps(payload, ensure_ascii=False, indent=1))
        except OSError as exc:
            self.log(f"guard.state.json 写入失败：{type(exc).__name__}: {exc}")

    def _activity_buckets(self, pending: list[Todo], paused: list[Todo],  # noqa: PLR0913
                          working_keys: set[str], blocked: list[dict],
                          stuck: list[dict], now: float) -> dict[str, list[str]]:
        """状态变化驱动的指纹桶（要件 1）：仅兜底盲区两桶——Backlog 暂停（⏸/⛔）
        与排队到期。

        收窄依据（guard-noise 流实现取舍）：pending/在跑/blocked/审批的变化会打断
        安静期（idle_quiet=False）且由既有叫醒通道承载（D7 报告 a 项六通道独立、
        cfg=0 下照常触发，E3/E4 运行复现），进指纹会与旧通道叠加并改变 2.2.30
        已验收行为（test_2221 两例回归实证）；paused/due 恰不打断安静期——兜底
        在安静语境触达即覆盖真盲区（审查建议 1 的敞口）。审批残留（FB-054 开口）
        同口径不进指纹。
        """
        return {
            "paused": sorted(todo.text for todo in paused),
            "due": sorted(self._due_entries(paused, now)),
        }

    @staticmethod
    def _due_entries(paused: list[Todo], now: float) -> list[str]:
        """⏸ 排队条目到期检测（要件 5）：文本含 YYYY-MM-DD 且今天 ≥ 最小日期。"""
        today = datetime.fromtimestamp(now).date()
        due: list[str] = []
        for todo in paused:
            if not todo.text.startswith("⏸ 排队："):
                continue
            dates = []
            for match in DUE_DATE_RE.findall(todo.text):
                try:
                    dates.append(datetime.strptime(match, "%Y-%m-%d").date())
                except ValueError:
                    continue  # 形如 2026-13-45 的假日期忽略
            if dates and today >= min(dates):
                due.append(todo.text)
        return due

    @staticmethod
    def _bucket_diff(old: dict,
                     new: dict[str, list[str]]) -> dict[str, dict[str, list[str]]]:
        """逐桶集合 diff：产出新增/移除增量（要件 2 的消息来源）。"""
        changes: dict[str, dict[str, list[str]]] = {}
        for bucket in sorted(set(old) | set(new)):
            old_set = set(old.get(bucket) or [])
            new_set = set(new.get(bucket) or [])
            added = sorted(new_set - old_set)
            removed = sorted(old_set - new_set)
            if added or removed:
                changes[bucket] = {"added": added, "removed": removed}
        return changes

    @staticmethod
    def _merge_notify(pending_notify: dict | None,
                      changes: dict[str, dict[str, list[str]]]) -> dict:
        """被冷却吞掉的增量合并持久化（要件 7）：同桶 added/removed 取并集。"""
        sources: list[dict] = []
        if pending_notify:
            sources.append(pending_notify.get("changes") or {})
        sources.append(changes)
        merged: dict[str, dict[str, list[str]]] = {}
        for bucket in sorted({key for source in sources for key in source}):
            added: set[str] = set()
            removed: set[str] = set()
            for source in sources:
                entry = source.get(bucket) or {}
                added |= set(entry.get("added") or [])
                removed |= set(entry.get("removed") or [])
            merged[bucket] = {"added": sorted(added), "removed": sorted(removed)}
        return {"changes": merged}

    @staticmethod
    def _reconcile_notify(pending_notify: dict | None,
                          changes: dict[str, dict[str, list[str]]],
                          buckets: dict[str, list[str]]) -> dict | None:
        """T104：补发前与当前快照对齐，丢弃已完成/旧状态增量。

        pendingNotify 是「被冷却吞掉待补发」的旧增量；条目完成（离开快照）或
        重新出现后，旧 added/removed 已不代表当前状态——只保留与当前快照一致
        的增量，避免已完成项被当成「新增」重复叫醒（FB-080）。
        """
        merged = ContentGateMixin._merge_notify(pending_notify, changes)
        current = {key: set(value or [])
                   for key, value in (buckets or {}).items()}
        reconciled: dict[str, dict[str, list[str]]] = {}
        for bucket, entry in merged["changes"].items():
            present = current.get(bucket, set())
            added = [item for item in entry.get("added") or []
                     if item in present]
            removed = [item for item in entry.get("removed") or []
                       if item not in present]
            if added or removed:
                reconciled[bucket] = {"added": added, "removed": removed}
        return {"changes": reconciled} if reconciled else None

    def _idle_change_message(self, notify: dict) -> str:
        lines = ["guard 状态变化：值守范围内状态发生变化，增量如下。"]
        changes = notify.get("changes") or {}
        titles = {"pending": "待办", "paused": "Backlog 暂停",
                  "workers": "在跑 worker", "blocked": "blocked worker",
                  "stuck": "等待审批", "due": "排队条目到期"}
        for bucket in sorted(changes):
            title = titles.get(bucket, bucket)
            for arrow, key, verb in (("+", "added", "新增"),
                                     ("-", "removed", "移除")):
                items = changes[bucket].get(key) or []
                if not items:
                    continue
                lines.append(f"- {title}{verb}：")
                lines.extend(f"  {arrow} {item}" for item in items[:10])
                if len(items) > 10:
                    lines.append(f"  …等 {len(items)} 条")
        lines.append("状态变化驱动模式（idleWakeRounds=0）：无变化时保持静默；"
                     "请按增量评估分派/核收。")
        freshness = self._freshness_note()
        if freshness:
            lines.append(freshness)
        lines.append("请接手编排。")
        return "\n".join(lines)

    def _idle_change_wake(self, agents: list[dict], now: float,
                          cooldown_seconds: int,
                          pending_notify: dict | None) -> str | None:
        """状态变化兜底（idleWakeRounds=0 新口径，要件 2/7）：送达待补发增量。

        变化属强信号，只受全局冷却、不受 pending 心跳间隔压制；被冷却吞掉的
        增量已持久化在 guard.state.json，冷却期满后的首个无既有叫醒轮次补发
        一次。返回消息或 None（不叫/失败）。
        """
        if not pending_notify or not (pending_notify.get("changes") or {}):
            return None
        message = self._idle_change_message(pending_notify)
        epoch = pending_notify.get("epoch")
        if not isinstance(epoch, (int, float)):
            epoch = int(now)
        result = self._active_engine_wake(
            event_id=f"idle-change:{int(epoch)}", reason="idle-change",
            message=message, agents=agents, now=now)
        if result.get("outcome") == "error":
            self.log("状态变化叫醒失败：引擎异常")
            return None
        self.last_wake_at = now
        return message

    def _pane_focus_state(self, agent: dict) -> tuple[bool | None, str]:
        """目标 agent 的 pane 是否聚焦（T37）；None=无法判定，按 fail-safe 不注入。"""
        pane_id = str(agent.get("pane_id") or "").strip()
        if not pane_id:
            return None, "agent list 缺 pane_id"
        try:
            panes = self.list_panes()
        except Exception as exc:  # noqa: BLE001 - pane list 故障按无法判定处理
            return None, f"herdr pane list 不可用：{type(exc).__name__}: {exc}"
        pane = next((item for item in panes
                     if isinstance(item, dict)
                     and str(item.get("pane_id") or "") == pane_id), None)
        if pane is None:
            return None, f"pane list 未找到 {pane_id}"
        focused = pane.get("focused")
        if not isinstance(focused, bool):
            return None, f"pane {pane_id} 缺 focused 字段"
        return focused, ""

    def _apply_wake_mode(self, guard_cfg: dict) -> None:
        """T208：叫醒恒 interrupt；旧值/非法值首见记一次迁移告警。"""
        if "wakeModeInvalid" in guard_cfg:
            raw = json.dumps(guard_cfg.get("wakeModeInvalid"), ensure_ascii=False)
            if raw not in self.wake_mode_invalid_logged:
                self.wake_mode_invalid_logged.add(raw)
                self.log(
                    f"wakeMode 旧值/非法值 {raw}，按 {DEFAULT_WAKE_MODE} 执行"
                    "（迁移告警）")
        mode = DEFAULT_WAKE_MODE
        if mode == self.wake_mode:
            return
        previous = self.wake_mode or "（初始）"
        self.wake_mode = mode
        self.log(f"wakeMode 生效/切换：{previous} → {mode}")

    def _focused_empty_verdict(self) -> dict:
        """输入区双采样检测（异常一律 unknown → 走兜底，不直接拒绝）。"""
        try:
            if self.focused_verdict_fn is not None:
                return self.focused_verdict_fn(self.helm)
            return crew_prompt_box.focused_empty_inject(self.helm)
        except Exception as exc:  # noqa: BLE001 - 检测器异常回退不注入
            return {"verdict": "unknown",
                    "reason": f"detector_error:{type(exc).__name__}",
                    "evidence": {}}

    def _content_state_key(self) -> str:
        pass
        return state_key(self.helm, "content-episode")

    def _load_content_state(self) -> dict:
        """content 退避/清空状态唯一源：wake-state.json 的 content-episode。"""
        try:
            pass
            item = WakeStore(self.crew_dir / "wake-state.json").get_item(
                self._content_state_key())
        except Exception as exc:  # noqa: BLE001 - 读失败按空状态
            self.log(f"content 状态读取失败（按空计数继续）：{exc}")
            return {}
        delivery = getattr(item, "delivery", None)
        data = (delivery or {}).get("content_state") if isinstance(delivery, dict) else None
        return data if isinstance(data, dict) else {}

    def _save_content_state(self, state: dict | None) -> None:
        """写/清 content-episode；失败只记日志，不影响叫醒主流程。"""
        try:
            pass
            store = WakeStore(self.crew_dir / "wake-state.json")
            key = self._content_state_key()
            if not state:
                store.apply_patch(key, {"delivery": None, "phase": "resolved",
                                        "delivered_outcome": "content-reset"})
                return
            item = store.get_item(key) or WakeItem(
                target=self.helm, event_id="content-episode", scope="content")
            item.delivery = {**(item.delivery or {}), "content_state": state}
            item.phase = "pending"
            store.upsert_item(key, item)
        except Exception as exc:  # noqa: BLE001
            self.log(f"content 状态写入失败（不影响叫醒）：{exc}")

    def _content_reset(self, reason: str, *, keep_retry: bool = False) -> None:
        state = self._load_content_state()
        if not state:
            return
        if keep_retry and (state.get("retry_pending") or state.get("paused_at")):
            state.update({"count": 0, "first_at": None,
                          "last_reason": reason})
            self._save_content_state(state)
        else:
            self._save_content_state(None)
        self._audit_agent_log("content-streak-reset", self.helm, reason=reason)

    def _input_verdict(self, target: str) -> dict:
        """单次输入区判定；检测器异常/结构非法一律 unknown（不动作）。

        P0：runtime 差异（Qoder 空区 cross_check_content）收敛到适配器；
        生产采样 seam `self.prompt_box_state` 保留，测试可继续替换。
        """
        try:
            adapter = crew_prompt_adapters.adapter_for(
                target, crew_dir=self.crew_dir)
            verdict = adapter.get_verdict(
                target, verdict_fn=self.prompt_box_state)
        except Exception as exc:  # noqa: BLE001 - 检测器异常按 unknown 不动作
            return {"verdict": "unknown",
                    "reason": f"detector_error:{type(exc).__name__}",
                    "evidence": {}}
        return verdict if isinstance(verdict, dict) else {
            "verdict": "unknown", "reason": "schema_not_object", "evidence": {}}

    def _content_sample(self) -> dict:
        return self._input_verdict(self.helm)

    @staticmethod
    def _content_meta(verdict: dict) -> dict:
        """审计只落 preview 长度/哈希，不落草稿原文。"""
        preview = str((verdict.get("evidence") or {}).get("preview") or "")
        return {
            "preview_len": len(preview),
            "preview_hash": hashlib.sha256(
                preview.encode("utf-8", "replace")).hexdigest()[:12],
            "region_bytes": (verdict.get("evidence") or {}).get("region_bytes"),
        }

    def _content_wake_pending(self, ctx: dict, agents: list[dict],
                              reason: str, ctx_alerts: list[dict],
                              now: float) -> tuple[bool, str, set[str]]:
        """复用叫醒待办口径：helm 未读回执 / pending_idle / due_edges / ctx 告警。

        第三个返回值是 helm 回执待叫醒 key：兜底注入成功后要标 done，避免下一轮
        同一 pending 再次触发重复 prompt（P1-1）。
        """
        try:
            registry = self._dispatch_registry()
        except Exception:  # noqa: BLE001 - 注册表不可读按配置名兜底
            registry = {}
        unread = [receipt for receipt in self._unread_inbox_receipts()
                  if str(receipt.get("kind") or "receipt") != "notification"]
        receipts, _keys = self._helm_target_receipts(unread, registry)
        due = self._helm_wake_due(receipts, now, self._helm_wake_settings())
        if due:
            return True, self._helm_wake_message(
                [receipt for _key, receipt, _age in due]), {
                    key for key, _receipt, _age in due}
        if ctx.get("pending_idle") or ctx.get("due_edges") or ctx_alerts:
            if not reason:
                parts = []
                if ctx.get("pending_idle"):
                    parts.append(
                        f"有待办 {len(ctx.get('pending') or [])} 条且无在跑 worker")
                if ctx.get("due_edges"):
                    parts.append(
                        f"补发完成待核收 {len(ctx.get('due_edges') or [])} 条")
                if ctx_alerts:
                    parts.append("worker ctx 超阈值")
                reason = "；".join(parts)
            return True, self._wake_message(
                ctx, reason or "guard 兜底叫醒", ctx_alerts, now), set()
        return False, "", set()

    @staticmethod
    def _verdict_degraded(verdict: dict) -> bool:
        return crew_prompt_box.is_degraded(verdict)

    def _clear_input_attempts(self, pane: str, *, verify: bool = True,
                              target: str | None = None) -> tuple[bool, dict]:
        """T226/P0：逐方法清空输入并（默认）逐次读屏校验。

        target 指定复核对象（默认 helm）；未消费唤醒对 worker 清空时传入其名。
        实现收敛到 `crew_prompt_adapters.PromptAdapter`（runtime 唯一入口）；
        `send_keys` / `_input_verdict` / `pause` 仍作为可测 seam 注入。
        """
        name = target or self.helm
        adapter = crew_prompt_adapters.adapter_for(
            name, crew_dir=self.crew_dir)
        return adapter.clear_input(
            name, pane=pane, verify=verify, send_keys=self.send_keys,
            verdict_fn=self._input_verdict, pause=self.pause)

    def _force_inject_after_threshold(  # noqa: PLR0913
            self, state: dict, message: str, helm_agent: dict,
            guard_cfg: dict, pane: str, now: float,
            receipt_keys: set[str], verdict: dict) -> bool:
        """T226：累计 ≥ 阈值后最后一次 best-effort 清空并强制 prompt。

        安全硬门（未闭合审批）仍不注入；working/blocked/awaiting_approval
        已在 step 入口拦截。force 之后不得再以 content/unknown/clear-failed 拒绝。
        """
        if guard_cfg.get("focusedContentFallbackDryRun"):
            self._audit_agent_log(
                "content-force-dry-run", self.helm, force_after_60m=1,
                pane_id=pane, verdict=verdict.get("verdict"),
                reason=verdict.get("reason"),
                pending_age_seconds=self._pending_age(state, now),
                **self._content_meta(verdict))
            self.log("force 兜底 dry-run：只审计，不清空/不注入")
            return True
        retry_at = state.get("force_retry_at")
        if isinstance(retry_at, (int, float)) and now < float(retry_at):
            self._save_content_state(state)
            self._audit_agent_log(
                "content-force-backoff", self.helm, pane_id=pane,
                remaining_seconds=int(float(retry_at) - now),
                pending_age_seconds=self._pending_age(state, now))
            return True
        if self._helm_has_pending_ask(helm_agent, now):
            self._save_content_state(state)
            self._audit_agent_log(
                "content-force-abort", self.helm, pane_id=pane,
                reason="approval", pending_age_seconds=self._pending_age(state, now))
            return True
        # 最后一次 best-effort 清空，失败也不阻断强制注入。
        cleared, clear_meta = self._clear_input_attempts(pane, verify=False)
        try:
            prompted = bool(self.prompt(
                self.helm, crew_prompt_box.prefixed(message)))
        except Exception as exc:  # noqa: BLE001
            prompted = False
            self.log(f"强制注入异常：{type(exc).__name__}: {exc}")
        pending_age = self._pending_age(state, now)
        self._write_wake_file(message)
        self._audit_agent_log(
            "content-force-inject", self.helm, force_after_60m=1,
            verdict=verdict.get("verdict"), reason=verdict.get("reason"),
            degraded=bool(self._verdict_degraded(verdict)),
            cleared=cleared, pane_id=pane,
            clear_attempts=clear_meta.get("attempts"),
            screen_sample=(verdict.get("evidence") or {}).get("screen_sample"),
            pending_age_seconds=pending_age, prompted=prompted,
            **self._content_meta(verdict))
        if not state.get("force_notified_at"):
            state["force_notified_at"] = now
            self._save_content_state(state)
            self._notify_logged(
                "guard 强制注入",
                f"wake_pending 持续 {pending_age}s 无法正常注入"
                f"（{verdict.get('reason') or verdict.get('verdict')}），"
                f"已执行最后一次清空并强制注入（cleared={cleared}, "
                f"prompted={prompted}）。",
                "force-inject")
        else:
            self._save_content_state(state)
        if prompted:
            self.wake_prompt_this_round = True
            self._content_success(state, message, now, receipt_keys)
            self.log(f"累计 {pending_age}s 无法注入，强制注入成功")
            return True
        backoff = int(guard_cfg.get("degradedBackoffSeconds")
                      or DEFAULT_DEGRADED_BACKOFF_SECONDS)
        backoff = max(DEGRADED_BACKOFF_MIN, min(DEGRADED_BACKOFF_MAX, backoff))
        state["force_retry_at"] = now + backoff
        self._save_content_state(state)
        self.log(f"强制注入失败，退避 {backoff}s 后重试，保留 wake_pending")
        return True

    @staticmethod
    def _pending_age(state: dict, now: float) -> int:
        first = state.get("first_blocked_at")
        if isinstance(first, (int, float)):
            return max(0, int(now - float(first)))
        return 0

    def _content_success(self, state: dict, message: str, now: float,
                         receipt_keys: set[str]) -> None:
        self._save_content_state(None)
        self.last_wake_at = now
        # P1-1：兜底注入成功即视为这批 helm 回执已送达，标 done 持久化，
        # 否则下一轮 _helm_wake_due 仍 due，会对同一 pending 重复 prompt。
        for key in receipt_keys:
            entry = self.unconsumed_woken.setdefault(key, {})
            entry.update({"via": "helm-receipt", "pending": False,
                          "done": True, "at": now, "skipLogged": False,
                          "deferReason": None})
        if receipt_keys:
            self._persist_unconsumed()
        try:
            (self.crew_dir / WAKE_FILE_NAME).unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            self.log(f"content 兜底成功但 guard.wake 删除失败：{exc}")
        self._audit_agent_log(
            "content-clear-inject", self.helm,
            count=state.get("count"), pane_id=state.get("pane_id"),
            receipt_keys=len(receipt_keys))
        self.log("content 兜底：清空输入并注入叫醒成功"
                 f"：{message.splitlines()[0] if message else ''}")

    def _content_pause(self, state: dict, reason: str, now: float,
                       *, backoff_seconds: int | None = None) -> None:
        """T226：连续清空/注入失败改为 300–600s 短退避，不再暂停 1h。

        退避后继续尝试；累计 1h 由 _force_inject_after_threshold 强制注入。
        """
        seconds = int(backoff_seconds or DEFAULT_DEGRADED_BACKOFF_SECONDS)
        seconds = max(DEGRADED_BACKOFF_MIN, min(DEGRADED_BACKOFF_MAX, seconds))
        state.update({
            "count": 0, "first_at": None, "last_at": now,
            "retry_pending": False, "attempts": 0,
            "degraded_backoff_until": now + seconds,
            "pause_reason": reason,
        })
        state.pop("paused_at", None)
        self._save_content_state(state)
        self._audit_agent_log(
            "content-fallback-backoff", self.helm, reason=reason,
            pane_id=state.get("pane_id"), backoff_seconds=seconds,
            ttl_seconds=seconds)
        self._notify_logged(
            "guard 内容兜底短退避",
            f"连续 {CONTENT_FALLBACK_MAX_FAILURES} 次{reason}，已短退避 "
            f"{seconds}s（不再暂停 1h）；退避后继续尝试，累计 1h 强制注入。"
            "保留 guard.wake，请人工检查目标 pane。",
            "content-fallback-backoff")

    def _notify_logged(self, title: str, body: str, tag: str) -> bool:
        """通知并记一行结果（P2：横幅成功/失败事后可核验）。"""
        try:
            sent = bool(self.notify(title, body))
        except Exception as exc:  # noqa: BLE001 - 通知失败不阻断值守
            self.log(f"{tag} 通知失败：{type(exc).__name__}: {exc}")
            return False
        self.log(f"{tag} 通知结果：{'成功' if sent else '失败'}")
        return sent

    def _prompt_wake(self, message: str, verdict: dict | None = None) -> bool:
        """T226：注入叫醒并审计；成功即清零阻塞计时。"""
        try:
            prompted = bool(self.prompt(
                self.helm, crew_prompt_box.prefixed(message)))
        except Exception as exc:  # noqa: BLE001
            prompted = False
            self.log(f"输入区空注入异常：{type(exc).__name__}: {exc}")
        if verdict is not None:
            crew_prompt_box.audit(
                self.crew_dir, self.helm, verdict,
                "inject" if prompted else "inject_failed",
                {"entry": "guard", "role": "helm"})
        if prompted:
            self.wake_prompt_this_round = True
            self._content_reset("delivered")
            self.log(f"叫醒（输入区空，双采样通过，注入）："
                     f"{message.splitlines()[0]}")
        return prompted

    def _degraded_notify_once(self, target: str, now: float, body: str,
                              tag: str) -> bool:
        """T226 P2-4：同目标 600s 内只发一次升级通知，跨轮/跨重启持久。"""
        path = self.crew_dir / DEGRADED_NOTIFY_FILE
        data: dict = {}
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError):
            data = {}
        last = data.get(target)
        if (isinstance(last, (int, float))
                and now - float(last) < DEGRADED_BACKOFF_MAX):
            return False
        data[target] = now
        try:
            crew_util.atomic_write_json(path, data)
        except OSError as exc:
            self.log(f"{DEGRADED_NOTIFY_FILE} 写入失败：{exc}")
        return self._notify_logged("guard 输入区判定不可信", body, tag)

    def _wake(self, message: str, agents: list[dict],
              now: float | None = None) -> str:
        """T233 M3b-2：仅保留传输原语（注入 / 落 guard.wake），判定归引擎。"""
        current = self.clock() if now is None else now
        helm_agent = next(
            (agent for agent in agents
             if str(agent.get("name") or "") == self.helm), None)
        if (helm_agent is not None
                and self._helm_has_pending_ask(helm_agent, current)):
            # 审批安全矩阵：注入会被权限对话框消费为「批准」。
            self._write_wake_file(message)
            self._notify_logged("guard 叫醒", message, "叫醒(审批拦截)")
            self.log("叫醒（helm 自身有未闭合审批，只写 guard.wake + 通知，"
                     "不注入）")
            return "wake-file"
        if self._prompt_wake(message):
            return "prompt"
        self._write_wake_file(message)
        self._notify_logged("guard 叫醒", message, "叫醒(prompt 失败回退)")
        self.log(f"prompt 失败，回退 guard.wake：{message.splitlines()[0]}")
        return "wake-file"

    def _round_prelude(self, now: float):
        """每轮前置：配置/巡检/清理，返回 (guard_cfg, rework, promises, agents, error)。"""
        guard_cfg = load_config(self.root)["guard"]  # 每轮重读（wakeMode 热切换）
        self._apply_wake_mode(guard_cfg)
        self._maintain_runtime(guard_cfg, now)
        self.wake_digest = guard_cfg.get("wakeDigest") is not False
        self.focused_empty_inject = guard_cfg.get("focusedEmptyInject") is True
        self.content_fallback_dry_run = (
            guard_cfg.get("focusedContentFallbackDryRun") is True)
        if "focusedEmptyInjectInvalid" in guard_cfg:
            raw = json.dumps(guard_cfg.get("focusedEmptyInjectInvalid"),
                             ensure_ascii=False)
            if raw not in self.focused_empty_invalid_logged:
                self.focused_empty_invalid_logged.add(raw)
                self.log(f"focusedEmptyInject 非法值 {raw}，按关闭处理")
        for key, label in (
                ("focusedContentFallbackInvalid", "按关闭处理"),
                ("focusedContentFallbackDryRunInvalid", "按 dry-run 处理")):
            if key not in guard_cfg:
                continue
            raw = json.dumps(guard_cfg.get(key), ensure_ascii=False)
            dedupe = f"{key}:{raw}"
            if dedupe not in self.focused_empty_invalid_logged:
                self.focused_empty_invalid_logged.add(dedupe)
                self.log(f"{key} 非法值 {raw}，{label}")
        rework = self._scan_rework()
        try:
            promise_drifts = self._scan_promise_drifts(now)
        except Exception as exc:  # noqa: BLE001 - 巡检失败不阻断值守
            self.log(f"承诺漂移巡检异常：{type(exc).__name__}: {exc}")
            promise_drifts = []
        self._consume_stale_wake(now)
        self._periodic_write(now)
        self._sync_handoff_registry()
        self._maybe_run_reaper()
        # 2.2.33/A4/FB-063：破坏性 git 操作观测（只观测不阻断；import 失败静默降级）。
        try:
            pass
            crew_gitops.observe_once(self)
        except Exception as exc:  # noqa: BLE001 - 观测失败不影响值守
            self.log(f"gitops 观测异常：{type(exc).__name__}: {exc}")
        try:
            agents = self.list_agents()
        except Exception as exc:  # noqa: BLE001 - Herdr 故障时不误判“无在跑”
            self.log(f"herdr agent list 失败：{type(exc).__name__}: {exc}")
            error = {"error": str(exc), "woke": False, "rework": rework,
                     "promises": promise_drifts}
            return guard_cfg, rework, promise_drifts, [], error
        try:
            self._process_cleanup_queue(agents)
        except Exception as exc:  # noqa: BLE001 - 清理重试失败不阻断值守
            self.log(f"清理队列处理异常：{type(exc).__name__}: {exc}")
        return guard_cfg, rework, promise_drifts, agents, None
