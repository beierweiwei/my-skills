"""Guard 值守 mixin：wake_receipt 职责（自 crew-guard 迁入）。"""

from __future__ import annotations

import json
import re

from ..core import identity as crew_identity
from ..core import prompt_box as crew_prompt_box
from ..core import triage as crew_triage
from . import wake_unconsumed as crew_wake_unconsumed
from .config import (
    _config_defaults,
    load_config,
)
from .constants import (
    DEFAULT_HELM_RECEIPT_WAKE_MINUTES,
    HELM_RECEIPT_WAKE_STATUSES,
    HELM_RECEIPT_WAKE_URGENT_MINUTES,
    IDLE_CHANGE_STATE_FILE,
    IDLE_CHANGE_STATE_VERSION,
    UNCONSUMED_LOG_WINDOW,
    UNCONSUMED_MIN_IDLE_SECONDS,
    UNCONSUMED_QUEUE_MAX,
    UNCONSUMED_RETRY_MAX,
    UNCONSUMED_WAKE_TEMPLATE,
    UNMATCHED_RECEIPT_LOG_SECONDS,
    WAKE_DEFER_LOG_MIN_SECONDS,
    WAKE_DIGEST_EVIDENCE_BYTES,
    WAKE_DIGEST_IDS_BYTES,
    WAKE_DIGEST_MAX_BYTES,
    WAKE_DIGEST_SUMMARY_BYTES,
    WAKE_FILE_NAME,
)
from .helpers import is_probe_agent
from .parsing import _promise_stamp
from .runtime import atomic_write_text


class WakeReceiptMixin:
    def _worker_receipts_all_read(self, name: str) -> bool:
        """该 worker 名下回执全部已标读（无回执时返回 False，不据此抑制叫醒）。"""
        read_ids = self._read_cursor_ids()
        total = unread = 0
        for data in self._inbox_receipts():
            if str(data.get("from") or "") != name:
                continue
            total += 1
            if str(data.get("receipt_id") or "") not in read_ids:
                unread += 1
        return total > 0 and unread == 0

    def _unread_done_receipts(self) -> list[dict]:
        """未读 `status=done` 且收件方为现役 helm 的回执（T205）。

        精确匹配 `to=现役 helm`（复用 `resolve_recipient_names`，泛化 `helm`
        解析为当前实例），排除 `from=自己` 与旧代际 helm 名；无 `to` 的回执
        不再计入（此前会误含旧舵/自发回执）。silent 档「未读完成 N」与升级
        判定共用本口径。
        """
        try:
            registry_roles = self._dispatch_registry()
        except Exception:  # noqa: BLE001 - 注册表不可读按配置名兜底
            registry_roles = {}
        return [
            receipt for receipt in self._unread_inbox_receipts()
            if str(receipt.get("status") or "") == "done"
            and str(receipt.get("from") or "").strip() != self.helm
            and self._receipt_targets_helm(receipt, registry_roles)
        ]

    @staticmethod
    def _match_unconsumed_owner(receipt: dict, name: str) -> bool:
        """保守归属（2.2.32 补强）：优先 receipt['to'] == name 精确命中
        （crew-msg write 落的收件方字段）；无 to 才回退 work_slot/task/findings
        正文匹配；发送方自己排除（D7 B2-①：匹配不上跳过＋记日志，宁可漏叫
        不叫错）。"""
        if str(receipt.get("from") or "") == name:
            return False
        to = str(receipt.get("to") or "").strip()
        if to:
            return to == name
        findings = receipt.get("findings")
        hay = " ".join(filter(None, [
            str(receipt.get("work_slot") or ""),
            str(receipt.get("task") or ""),
            " ".join(str(x) for x in findings) if isinstance(findings, list) else "",
        ]))
        return name in hay

    def _refused_prompts(self) -> list[dict]:
        """agent-log.jsonl 近窗口内 result=refused 的 prompt 行（含目标 agent 名），
        供 dispatch prompt 聚焦/审批拒后的兜底复投提醒。"""
        path = self.crew_dir / "agent-log.jsonl"
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        rows: list[dict] = []
        for line in lines[-UNCONSUMED_LOG_WINDOW:]:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if (isinstance(row, dict) and row.get("action") == "prompt"
                    and row.get("result") == "refused"):
                rows.append(row)
        return rows

    def _persist_unconsumed(self) -> None:
        """unconsumedWake 并入 guard.state.json（合并读改写，不覆盖其它键；写失败
        只记日志）。_write_idle_state 亦恒带该键，两写入路径互不丢。

        首轮护栏：state 文件不存在且队列为空时直接 return——主流程 idle 基线
        以「文件是否存在」判首轮（首轮建基线静默），此处预创建空文件会让首轮
        被当成 diff 误叫醒（IdleChangeWakeTest 10 例回归实证）。"""
        state = self._read_idle_state()
        if state is None and not self.unconsumed_woken:
            return
        if state is None:
            state = {"version": IDLE_CHANGE_STATE_VERSION,
                     "buckets": {}, "pendingNotify": None}
        state["unconsumedWake"] = self.unconsumed_woken
        try:
            atomic_write_text(
                self.crew_dir / IDLE_CHANGE_STATE_FILE,
                json.dumps(state, ensure_ascii=False, indent=1))
        except OSError as exc:
            self.log(f"guard.state.json 写入失败（unconsumed）：{type(exc).__name__}: {exc}")

    def _restore_unconsumed(self) -> None:
        """跨重启恢复未消费唤醒状态（S1：旧文件无 unconsumedWake 键=空队列）。"""
        state = self._read_idle_state()
        saved = state.get("unconsumedWake") if isinstance(state, dict) else None
        if isinstance(saved, dict):
            self.unconsumed_woken = {
                str(k): dict(v) for k, v in saved.items() if isinstance(v, dict)}

    def _collect_unconsumed_candidates(
            self, agents: list[dict],
            unread: list[dict]) -> tuple[dict, set[str]]:
        candidates: dict[str, list[tuple[str, str]]] = {}
        matched_keys: set[str] = set()
        try:
            registry_roles = self._dispatch_registry()
        except Exception:  # noqa: BLE001 - 注册表不可读按精确匹配
            registry_roles = {}
        for receipt in unread[:UNCONSUMED_QUEUE_MAX]:
            # T86：已 herdr 直投的回执不再列入未消费清单（避免重复提醒）
            if str(receipt.get("delivery") or "") == "herdr":
                continue
            rid = str(receipt.get("receipt_id") or "")
            to = str(receipt.get("to") or "").strip()
            sender = str(receipt.get("from") or "").strip()
            for agent in agents:
                name = str(agent.get("name") or "")
                matched = self._match_unconsumed_owner(receipt, name)
                if (not matched and to in crew_identity.GENERIC_RECIPIENT_ROLES
                        and sender != name):
                    # P2-1：泛化收件人也不唤醒发送方，防自我唤醒。
                    matched = name in crew_identity.resolve_recipient_names(
                        self.root, to, registry_roles)
                if name and matched:
                    match_key = f"receipt|{rid}"
                    matched_keys.add(match_key)
                    # P2-3：多实例泛化按实例去重唤醒——同一回执对每个归属实例
                    # 各叫一次；唤醒状态键带实例名，避免首实例 done 后其余
                    # 实例被全局 key 吞掉。
                    candidates.setdefault(name, []).append(
                        (f"{match_key}|{name}",
                         f"回执 {rid}（task={receipt.get('task') or '—'}）"))
        for row in self._refused_prompts()[:UNCONSUMED_QUEUE_MAX]:
            target = str(row.get("agent") or "")
            if not target:
                continue
            key = f"refused|{target}|{row.get('ts')}"
            matched_keys.add(key)
            candidates.setdefault(target, []).append(
                (key, f"被拒派单（task={row.get('task') or '—'}）"))
        return candidates, matched_keys

    def _unconsumed_eligible(self, name: str, agent: dict,
                             registry_roles: dict, now: float) -> bool:
        if (str(agent.get("agent_status") or "") not in ("idle", "done")
                or is_probe_agent(agent) or self._excluded(agent)):
            return False
        info = registry_roles.get(name) if isinstance(registry_roles, dict) else None
        role = (str(info.get("role")) if isinstance(info, dict)
                else "").strip().lower()
        if role == "helm" or name.startswith("helm"):
            return False
        idle_since = self.agent_idle_since.get(name)
        return idle_since is not None and now - idle_since >= UNCONSUMED_MIN_IDLE_SECONDS

    def _unconsumed_focus_audit(self, name: str, focused: bool | None,
                                reason: str) -> None:
        """T228：聚焦只记审计（状态变化时一行），不再作为注入门。"""
        if not name:
            return
        state = ("focused" if focused is True
                 else "unfocused" if focused is False
                 else f"unknown:{reason}")
        if self.unconsumed_focus_audit.get(name) == state:
            return
        if len(self.unconsumed_focus_audit) >= 200:
            self.unconsumed_focus_audit.clear()
        self.unconsumed_focus_audit[name] = state
        self._audit_agent_log(
            "unconsumed-focus", name, focused=focused, reason=reason)

    def _unconsumed_defer_reason(self, agent: dict, now: float) -> str | None:
        """T228：与主 wake 通道对齐——聚焦只审计，按输入区 verdict 判定。

        可信 content 才延后保护草稿；empty/unknown/degraded 均放行
        （未知读屏不当内容拒绝，可靠性优先）。
        """
        name = str(agent.get("name") or "").strip()
        if self._detect_stuck([agent], now):
            return "目标有未闭合审批"
        focused, focus_reason = self._pane_focus_state(agent)
        self._unconsumed_focus_audit(name, focused, focus_reason)
        if name == self.helm and self.wake_input_verdict is not None:
            # 本轮 `_wake` 已判定过，直接复用，避免同一轮重复读屏。
            verdict = self.wake_input_verdict
        else:
            verdict = self._input_verdict(name) if name else {
                "verdict": "unknown", "reason": "agent_name_missing",
                "evidence": {}}
        vstate = str(verdict.get("verdict") or "")
        degraded = self._verdict_degraded(verdict)
        if self._content_engine_eligible(agent) and (
                vstate in ("content", "unknown", "degraded") or degraded):
            crew_prompt_box.audit(
                self.crew_dir, self.helm, verdict, "skip",
                {"entry": "guard", "role": "helm",
                 "content_owned_by_engine": True})
            return "wake-file"
        if vstate == "empty":
            return None
        if vstate == "content" and not degraded:
            self._audit_agent_log(
                "unconsumed-defer", name, reason="trusted-content",
                focused=focused, **self._content_meta(verdict))
            return "目标输入区有可信草稿"
        # T228/P2-4：unknown/degraded 不可信，清空复核后放行；helm 本轮
        # _wake 已做过清空复核（失败才写 wake-file），不重复按键。
        if name == self.helm and self.wake_input_verdict is not None:
            return "输入区不可信（本轮清空复核未通过）"
        if self.content_fallback_dry_run:
            self._audit_agent_log(
                "unconsumed-clear-dry-run", name, reason="dry-run",
                focused=focused, verdict=verdict.get("verdict"),
                **self._content_meta(verdict))
            return "输入区不可信（dry-run 不清空）"
        pane = self._agent_pane(agent)
        if not pane:
            return "输入区不可信且 pane 无法解析"
        cleared, clear_meta = self._clear_input_attempts(pane, target=name)
        if cleared:
            self._audit_agent_log(
                "unconsumed-clear", name, pane_id=pane,
                verdict=verdict.get("verdict"),
                reason=verdict.get("reason"), focused=focused,
                clear_attempts=clear_meta.get("attempts"))
            return None
        self._audit_agent_log(
            "unconsumed-clear-failed", name, pane_id=pane,
            cleared=False, verdict=verdict.get("verdict"),
            reason=verdict.get("reason"), focused=focused,
            clear_attempts=clear_meta.get("attempts"),
            **self._content_meta(verdict))
        return "输入区不可信且清空复核未通过"

    def _unconsumed_wake_one(self, name: str, pending: list[tuple[str, str]],
                             keys: list[str], now: float) -> None:
        message = UNCONSUMED_WAKE_TEMPLATE.format(
            count=len(pending),
            items="\n".join(f"- {label}" for _, label in pending))
        try:
            prompted = bool(self.prompt(name, message))
        except Exception as exc:  # noqa: BLE001 - 注入异常按失败重试
            prompted = False
            self.log(f"未消费唤醒注入异常（{name}）：{type(exc).__name__}: {exc}")
        for key in keys:
            entry = self.unconsumed_woken.setdefault(key, {"retries": 0})
            entry["pending"] = False
            entry["at"] = now
            if prompted:
                entry["done"] = True
                continue
            entry["retries"] = int(entry.get("retries") or 0) + 1
            if entry["retries"] >= UNCONSUMED_RETRY_MAX:
                entry["done"] = True  # 停止重试，升级通知一次
                self.log(f"未消费唤醒重试 {entry['retries']} 次未成功（{name}，"
                         f"{key}），升级通知后停止注入")
                try:
                    self.notify("guard 未消费唤醒升级",
                                f"{name} 的未消费项 {key} 连续 "
                                f"{UNCONSUMED_RETRY_MAX} 次注入失败，请人工查看。")
                except Exception as exc:  # noqa: BLE001
                    self.log(f"guard 通知失败：{exc}")
        if prompted:
            self.log(f"未消费唤醒（herdr agent prompt {name}）：{len(pending)} 项")

    def _receipt_targets_helm(self, receipt: dict,
                              registry_roles: dict | None = None) -> bool:
        """回执收件方是否总舵（配置名或 dispatch 注册表 role=helm）。"""
        target = str(receipt.get("to") or "").strip()
        if not target:
            return False
        if target == self.helm:
            return True
        return self.helm in crew_identity.resolve_recipient_names(
            self.root, target, registry_roles)

    @staticmethod
    def _receipt_wake_age(receipt: dict, now: float) -> float | None:
        """回执龄期（秒）；ts 缺失/不可解析返回 None（按已到龄处理，宁叫不漏）。"""
        stamp = _promise_stamp(str(receipt.get("ts") or ""))
        if stamp is None:
            return None
        return max(0.0, now - stamp)

    def _helm_wake_settings(self) -> dict[str, float]:
        """T148/T209/2.2.94：helm 未读回执叫醒的分级龄期阈值（秒）。

        done 走 `guard.helmReceiptWakeMinutes`（默认 2，夹取 1–60）；
        blocked/captain 固定 1 分钟（内部常量，不暴露配置键）；不设重试冷却。
        """
        try:
            guard_cfg = load_config(self.root)["guard"]
        except Exception:  # noqa: BLE001 - 配置不可读用默认值
            guard_cfg = _config_defaults()["guard"]
        done = float(guard_cfg.get(
            "helmReceiptWakeMinutes", DEFAULT_HELM_RECEIPT_WAKE_MINUTES))
        urgent = float(HELM_RECEIPT_WAKE_URGENT_MINUTES)
        return {"done": done * 60, "blocked": urgent * 60,
                "captain": urgent * 60}

    def _helm_target_receipts(self, unread: list[dict],
                              registry_roles: dict) -> tuple[list[dict], set[str]]:
        """T148：筛出 `to=helm` 的未读回执与记账键（排除 herdr 直投）。"""
        helm_receipts = [
            receipt for receipt in unread
            if str(receipt.get("delivery") or "") != "herdr"
            and self._receipt_targets_helm(receipt, registry_roles)]
        keys = {f"receipt|{receipt.get('receipt_id')}"
                for receipt in helm_receipts if receipt.get("receipt_id")}
        return helm_receipts, keys

    def _clear_stale_helm_wakes(self, keys: set[str]) -> None:
        """T148：曾由 helm 桶叫醒、现已离开未读集合的条目清理并留痕。"""
        stale = [key for key, entry in self.unconsumed_woken.items()
                 if entry.get("via") == "helm-receipt" and key not in keys]
        for key in stale:
            self.unconsumed_woken.pop(key, None)
        if stale:
            self._audit_agent_log(
                "wake-receipt-clear", self.helm, cleared=len(stale))
            self.log(f"未消费唤醒（helm {self.helm}）：{len(stale)} 条回执已"
                     "核收，停止重叫")

    def _helm_wake_due(self, helm_receipts: list[dict], now: float,
                       age_limits: dict[str, float]
                       ) -> list[tuple[str, dict, float | None]]:
        """T148/T209/2.2.94：按 status 分级龄期筛出本轮应叫醒的回执。

        阈值取 `age_limits[status]`；未知 status 落 done（保守慢叫；
        当前已被 HELM_RECEIPT_WAKE_STATUSES 过滤，新增 status 须同步 map）。
        已成功注入（done）的不再重叫；安全门延后的 pending 每轮重试，
        不设退避/冷却（Captain 2026-12-08：投递可靠性优先）。
        """
        due: list[tuple[str, dict, float | None]] = []
        for receipt in helm_receipts:
            rid = receipt.get("receipt_id")
            if not rid:
                continue
            if str(receipt.get("from") or "").strip() == self.helm:
                continue  # 自身发出的回执不叫醒
            status = str(receipt.get("status") or "").strip().lower()
            if status not in HELM_RECEIPT_WAKE_STATUSES:
                continue
            age = self._receipt_wake_age(receipt, now)
            limit = age_limits.get(status, age_limits["done"])
            if age is not None and age < limit:
                continue
            key = f"receipt|{rid}"
            if (self.unconsumed_woken.get(key) or {}).get("done"):
                continue  # 每 receipt_id 只成功注入一次
            due.append((key, receipt, age))
        return due

    @staticmethod
    def _clip_digest(value: object, limit: int) -> str:
        """按字节截断摘要字段（不切坏 UTF-8），超限加省略号。"""
        data = str(value or "").replace("\n", " ").strip().encode("utf-8")
        if len(data) <= limit:
            return data.decode("utf-8", "ignore")
        return data[:limit].decode("utf-8", "ignore").rstrip() + "…"

    def _wake_digest_line(self, receipt: dict) -> str:
        """T209/T340：单条回执摘要行（含证据短指针与待分诊标记）。"""
        status = self._clip_digest(receipt.get("status"), 12) or "?"
        sender = self._clip_digest(receipt.get("from"), 40) or "?"
        task = self._clip_digest(receipt.get("task"), 40) or "—"
        summary = self._clip_digest(
            receipt.get("summary"), WAKE_DIGEST_SUMMARY_BYTES) or "—"
        evidence = receipt.get("evidence")
        evidence = evidence if isinstance(evidence, list) else []
        ev_text = self._clip_digest(
            "; ".join(str(item) for item in evidence[:2]),
            WAKE_DIGEST_EVIDENCE_BYTES)
        line = f"- [{status}] {sender} | task={task} | {summary}"
        triage_count = crew_triage.receipt_triage(receipt)["count"]
        if triage_count:
            line += f" | 待分诊{triage_count}条"
        if ev_text:
            line += f" | 证据={ev_text}"
        return line + "\n"

    def _helm_wake_digest(self, receipts: list[dict], budget: int) -> str:
        """T209：≤budget 字节的回执摘要（时间倒序、receipt_id 去重）。"""
        seen: set[str] = set()
        ordered: list[tuple[str, dict]] = []
        for receipt in sorted(
                receipts,
                key=lambda item: _promise_stamp(str(item.get("ts") or "")) or 0,
                reverse=True):
            rid = str(receipt.get("receipt_id") or "").strip()
            if not rid or rid in seen:
                continue
            seen.add(rid)
            ordered.append((rid, receipt))
        if not ordered:
            return ""
        intro = "回执摘要（时间倒序，inbox 为真源）：\n"
        used = len(intro.encode("utf-8"))
        lines: list[str] = []
        omitted = 0
        for index, (rid, receipt) in enumerate(ordered):  # noqa: B007
            line = self._wake_digest_line(receipt)
            if used + len(line.encode("utf-8")) > budget:
                omitted = len(ordered) - index
                break
            lines.append(line)
            used += len(line.encode("utf-8"))
        note = ""
        if omitted:
            note = (f"…另有 {omitted} 条见 inbox"
                    "（`crew msg ls --unread`）。\n")
            while lines and used + len(note.encode("utf-8")) > budget:
                used -= len(lines.pop().encode("utf-8"))
                omitted += 1
                note = (f"…另有 {omitted} 条见 inbox"
                        "（`crew msg ls --unread`）。\n")
        if used + len(note.encode("utf-8")) > budget:
            return ""
        return intro + "".join(lines) + note

    def _helm_wake_message(self, receipts: list[dict],
                           include_ids: bool | None = None) -> str:
        """T148/T205/T209：helm 未读回执叫醒正文（写 guard.wake 与刷新共用）。"""
        ids = ""
        if include_ids is None:
            include_ids = self.wake_digest
        if include_ids:
            ids_all = [str(receipt.get("receipt_id") or "?")
                       for receipt in receipts]
            ids = ", ".join(ids_all)
            ids_data = ids.encode("utf-8")
            if len(ids_data) > WAKE_DIGEST_IDS_BYTES:
                ids = (ids_data[:WAKE_DIGEST_IDS_BYTES]
                       .decode("utf-8", "ignore").rstrip(" ,") + "…")
        header = f"guard 叫醒：你名下有 {len(receipts)} 项未消费回执"
        if include_ids:
            header += f" | receipt={ids}"
        header += "\n"
        if not self.wake_digest:
            return header
        budget = WAKE_DIGEST_MAX_BYTES - len(header.encode("utf-8"))
        if budget <= 0:
            return header
        return header + self._helm_wake_digest(receipts, budget)

    @staticmethod
    def _wake_receipt_ids(text: str) -> set[str]:
        """从 guard.wake 正文提取 `receipt=<id, ...>` 集合（T205）。"""
        match = re.search(r"receipt=([^\n|]+)", text)
        if not match:
            return set()
        return {part.strip() for part in match.group(1).split(",")
                if part.strip()}

    def _sync_helm_wake_file(self, receipts: list[dict]) -> None:
        """T205：未读集合变化/清空时重写或删除 helm 回执类 guard.wake。

        只处理本链写出的正文（`guard 叫醒：你名下有 …`），其他叫醒理由的
        wake 原样保留；集合一致不触碰，避免每轮重写。
        """
        path = self.crew_dir / WAKE_FILE_NAME
        actionable = [
            receipt for receipt in receipts
            if str(receipt.get("status") or "").strip().lower()
            in HELM_RECEIPT_WAKE_STATUSES
            and str(receipt.get("from") or "").strip() != self.helm
        ]
        current = {str(receipt.get("receipt_id"))
                   for receipt in actionable if receipt.get("receipt_id")}
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            # T233：引擎注入分支不再写 wake 文件，首次按未读集合创建摘要。
            if current:
                self._write_wake_file(self._helm_wake_message(
                    actionable, include_ids=True))
                self._audit_agent_log("wake-receipt-rewrite", self.helm,
                                      count=len(current))
            return
        except OSError as exc:
            self.log(f"guard.wake 读取失败，跳过回执文案同步：{exc}")
            return
        body = "\n".join(text.splitlines()[1:])
        if not body.startswith("guard 叫醒：你名下有"):
            return
        if current == self._wake_receipt_ids(body):
            return
        if not current:
            try:
                path.unlink()
            except FileNotFoundError:
                return
            except OSError as exc:
                self.log(f"guard.wake 回执文案清空失败：{exc}")
                return
            self._audit_agent_log("wake-receipt-clear-wake", self.helm)
            self.log(f"未消费唤醒（helm {self.helm}）：未读集合已清空，"
                     "删除旧 guard.wake 文案")
            return
        # guard.wake 需保留 receipt=… 供集合同步；注入侧才按 wakeDigest 收敛。
        self._write_wake_file(self._helm_wake_message(actionable, include_ids=True))
        self._audit_agent_log(
            "wake-receipt-rewrite", self.helm, count=len(current))
        self.log(f"未消费唤醒（helm {self.helm}）：未读集合变化，"
                 f"guard.wake 改写为 {len(current)} 项")

    def _defer_log_allowed(self, key: str, now: float) -> bool:
        """P1-1：同一延后状态 10 分钟内只记一次，避免每轮刷屏。"""
        last = self.wake_defer_logged.get(key)
        if isinstance(last, (int, float)) and now - float(last) < WAKE_DEFER_LOG_MIN_SECONDS:
            return False
        self.wake_defer_logged[key] = now
        if len(self.wake_defer_logged) > 200:
            for stale in sorted(self.wake_defer_logged,
                                key=self.wake_defer_logged.get)[:100]:
                self.wake_defer_logged.pop(stale, None)
        return True

    def _log_wake_defer(self, state_key: str, now: float, message: str, *,  # noqa: PLR0913
                        receipt_ids: str = "", count: int = 0,
                        reason: str = "", outcome: str = "wake-file") -> None:
        """P1-1/P2-3：延后只记计数/原因/receipt_id，不记摘要正文。"""
        if not self._defer_log_allowed(state_key, now):
            return
        self._audit_agent_log(
            "wake-receipt-defer", self.helm, receipt_ids=receipt_ids,
            count=count, reason=reason, outcome=outcome)
        self.log(message)

    def _wake_helm_unconsumed(self, agents: list[dict], unread: list[dict],
                              now: float) -> set[str]:
        """T148/FB-096：`to == helm` 的未读回执在总舵空闲时作为叫醒理由走 `_wake`。

        只认配置总舵名 / dispatch 注册表 role=helm；排除 helm 自身发出的回执与
        herdr 直投回执。actionable = status ∈ {done,blocked,captain} 且龄期达到
        分级阈值（done 默认 2 分钟，可经 `guard.helmReceiptWakeMinutes` 覆盖；
        blocked/captain 固定 1 分钟；ts 不可解析按已到龄）。
        helm 非 idle/done（working 等）延后并记原因，下一轮继续。按
        receipt_id 成功注入一次即止；安全门延后/失败保留 pending、不设冷却。
        叫醒走 `_wake`（聚焦/审批安全矩阵不变），成功以 prompt 返回为准并更新
        全局冷却 `last_wake_at`；agent-log 记 `wake-receipt`（成功）或
        `wake-receipt-defer`（延后，含原因）；回执标读或离开收件集合后清理
        记账并记 `wake-receipt-clear`。
        """
        try:
            registry_roles = self._dispatch_registry()
        except Exception:  # noqa: BLE001 - 注册表不可读按配置名兜底
            registry_roles = {}
        helm_receipts, keys = self._helm_target_receipts(unread, registry_roles)
        self._clear_stale_helm_wakes(keys)
        # T205：未读集合变化/清空时同步 guard.wake 旧文案（先于早退）。
        self._sync_helm_wake_file(helm_receipts)
        if not keys:
            return keys
        helm_agent = self._find_agent(agents, self.helm)
        if helm_agent is None:
            self._log_wake_defer(
                "helm-status|missing", now,
                f"未消费唤醒（helm {self.helm}）延后：helm 不存在，下一轮重试",
                receipt_ids=", ".join(sorted(keys)), count=len(keys),
                reason="helm-missing", outcome="deferred")
            return keys
        # T233 M3b：unconsumed 引擎恒为唯一决策路径；异常只审计+告警，
        # 不注入、不回退旧路径。
        state = {"injected": False}
        try:
            pass
            crew_wake_unconsumed.process(
                self, helm_receipts=helm_receipts, agents=agents,
                now=now, state=state)
            return keys
        except Exception as exc:  # noqa: BLE001 - 审计+告警，不静默丢
            self.log(f"unconsumed 引擎异常：{type(exc).__name__}: {exc}")
            try:
                pass
                crew_wake_unconsumed.audit_error(self.crew_dir, exc, now)
                message = (f"unconsumed 引擎异常（{type(exc).__name__}），"
                           "本轮未注入，下轮重试")
                self._write_notification(message, receipt_required=True)
                self._notify_logged("guard 未消费引擎异常", message,
                                    "unconsumed-engine-error")
            except Exception:  # noqa: BLE001, S110
                pass
            return keys

    def _scan_unconsumed_wake(self, agents: list[dict], now: float,
                              all_agents: list[dict] | None = None) -> None:
        """兜底桶主扫描：idle/done ≥300s 的在册工位名下有未消费回执/被拒派单 →
        注入固定消费模板。守卫链（安全矩阵不放松）：working/blocked 不叫；
        probe/排除名单跳过；审批挂起或输入区有可信草稿 → 延后（不注入、不计数；
        聚焦只审计，unknown/degraded 不放行拒绝）；
        注入失败按重试计，UNCONSUMED_RETRY_MAX 次后升级通知并停叫；
        按条目 key 只成功叫一次；候选上限 UNCONSUMED_QUEUE_MAX。
        P1/B2：额外接受 `all_agents`（含总舵），用于 `to==helm` 未读回执叫醒。"""
        # P2-3：kind=notification 走 notify --ack 未处理口径，不参与回执未消费扫描。
        unread = [receipt for receipt in self._unread_inbox_receipts()
                  if str(receipt.get("kind") or "receipt") != "notification"]
        candidates, matched_keys = self._collect_unconsumed_candidates(agents, unread)
        matched_keys |= self._wake_helm_unconsumed(
            all_agents if all_agents is not None else agents, unread, now)
        # 编排角色排除（对齐 _scan_worker_ctx 口径）：总舵不进兜底桶（guard 只叫
        # helm 的既有拓扑不变；叫 helm 走 _wake 各通道）；registry role=helm 漂移
        # 名与 helm 前缀测试名都命中；firstmate 仍可被叫。
        try:
            registry_roles = self._dispatch_registry()
        except Exception:  # noqa: BLE001 - registry 不可读按名字前缀兜底
            registry_roles = {}
        for name, items in sorted(candidates.items()):
            agent = next((a for a in agents if str(a.get("name") or "") == name), None)
            if agent is None:
                continue
            if not self._unconsumed_eligible(name, agent, registry_roles, now):
                continue
            pending = [(key, label) for key, label in items[:UNCONSUMED_QUEUE_MAX]
                       if not self.unconsumed_woken.get(key, {}).get("done")]
            if not pending:
                continue
            keys = [key for key, _ in pending]
            defer_reason = self._unconsumed_defer_reason(agent, now)
            if defer_reason:
                for key in keys:
                    self.unconsumed_woken.setdefault(key, {})["pending"] = True
                state_key = f"generic|{name}|{defer_reason}"
                if self._defer_log_allowed(state_key, now):
                    self.log(f"未消费唤醒延后（{name}：{defer_reason}，"
                             f"不注入）：{len(pending)} 项")
                continue
            self._unconsumed_wake_one(name, pending, keys, now)
        # 无主未读回执只记日志（宁可漏叫不叫错）
        unmatched = [r for r in unread
                     if f"receipt|{r.get('receipt_id')}" not in matched_keys]
        self._log_unmatched_receipts(unmatched, now)
        self._persist_unconsumed()

    def _log_unmatched_receipts(self, unmatched: list[dict],
                                now: float) -> None:
        """T332：无在册归属回执日志去重限频（状态变化/标读消失后复位）。"""
        if not unmatched:
            self.unmatched_receipts_logged_at = None
            return
        last = getattr(self, "unmatched_receipts_logged_at", None)
        if last is not None and now - last < UNMATCHED_RECEIPT_LOG_SECONDS:
            return
        self.unmatched_receipts_logged_at = now
        sample = "、".join(
            str(item.get("receipt_id") or "?") for item in unmatched[:3])
        more = " 等" if len(unmatched) > 3 else ""
        self.log(
            f"未消费唤醒：{len(unmatched)} 条未读回执无在册归属"
            f"（跳过；{sample}{more}；每 "
            f"{UNMATCHED_RECEIPT_LOG_SECONDS // 60} 分钟至多提示一次，"
            "标读/归档后消失）")
