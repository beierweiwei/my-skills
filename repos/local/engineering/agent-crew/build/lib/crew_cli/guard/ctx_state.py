"""Guard 值守 mixin：ctx_state 职责（自 crew-guard 迁入）。"""

from __future__ import annotations

import json
import os

from ..core import prompt_adapters as crew_prompt_adapters
from ..core import util as crew_util
from .config import load_config
from .constants import (
    CTX_ALERT_ARCHIVE_FILE,
    CTX_ALERT_FILE,
    CTX_ALERT_JSON_FILE,
    CTX_ALERT_PANE_GONE_SECONDS,
    CTX_ALERT_TTL_SECONDS,
    CTX_FAIL_ALERT_DEDUPE_SECONDS,
    CTX_FAIL_ALERT_ROUNDS,
    CTX_FAIL_WINDOW,
    CTX_FAIL_WINDOW_COUNT,
    IDLE_CHANGE_STATE_FILE,
    IDLE_CHANGE_STATE_VERSION,
    utc_now,
)
from .helpers import effective_helm_runtime
from .parsing import _float_or_none
from .runtime import (
    atomic_write_json,
    atomic_write_text,
)


class CtxStateMixin:
    def _read_ctx_retry(self, pane: str, *, cwd: str = "",
                        session: str = "") -> tuple[float | None, str]:
        """T253：ctx 唯一来源＝statusline 文件（适配器统一入口，不读屏）。

        文件匹配 session → pane → cwd（仅 pane 为空且唯一）；文件缺失/过期/
        schema 非法/不匹配一律返回未知（reason 附原因），guard 只记录/告警、
        不自动动作。doctor 共用同一适配器实现。
        """
        adapter = crew_prompt_adapters.adapter_for(
            self.helm, crew_dir=self.crew_dir)
        ctx_k, reason, _last_text = adapter.read_ctx(
            self.helm, crew_dir=self.crew_dir, pane=pane, cwd=cwd,
            session=session, now=self.clock(),
            on_file_note=self._note_ctx_file_unavailable)
        return ctx_k, reason

    def _ensure_ctx_read_restored(self) -> None:
        if self.ctx_read_restored:
            return
        self.ctx_read_restored = True
        state = self._read_idle_state()
        saved = state.get("ctxRead") if isinstance(state, dict) else None
        if isinstance(saved, dict):
            self.ctx_read_state = {
                str(key): dict(value) for key, value in saved.items()
                if isinstance(value, dict)}

    def _persist_ctx_read(self) -> None:
        """ctxRead 并入 guard.state.json（合并读改写，与 unconsumedWake 同款）。"""
        state = self._read_idle_state()
        if state is None:
            state = {"version": IDLE_CHANGE_STATE_VERSION,
                     "buckets": {}, "pendingNotify": None}
        state["ctxRead"] = self.ctx_read_state
        try:
            atomic_write_text(self.crew_dir / IDLE_CHANGE_STATE_FILE,
                              json.dumps(state, ensure_ascii=False, indent=1))
        except OSError as exc:
            self.log(f"guard.state.json 写入失败（ctxRead）："
                     f"{type(exc).__name__}: {exc}")

    def _record_ctx_success(self, pane: str, ctx_k: float,
                            *, threshold: float | None = None,
                            kinds: set[str] | None = None) -> None:
        """成功读取：记录最后已知 ctx；失败过的 pane 计数复位（告警去重窗保留）。

        T114 round-2：无失败历史时，若已到阈值线也建一条 consecutive=0 条目并
        持久化——否则重启后首轮失败会丢失「最后已知 ctx」，临近阈值告警失效。
        T117：成功读只清「不可观测」类告警；交接预警按自身生命周期（ctx 降到
        预警线以下才清，仍在线上则刷新时间戳保持新鲜），不被普通成功读清掉。
        T169：`kinds` 指定阈值告警类型（默认 warn 给 helm/worker；firstmate 传
        firstmate_ctx），降低到阈值下必须清除，防止告警滞留到 TTL。
        """
        self._ensure_ctx_read_restored()
        self.ctx_last_known[pane] = ctx_k
        self._clear_ctx_alert(pane, kinds={"alert"})
        warn_kinds = {"warn"} if kinds is None else set(kinds)
        ratio = ctx_k / 1000.0
        if threshold is not None and ratio < threshold:
            self._clear_ctx_alert(pane, kinds=warn_kinds)
        else:
            self._refresh_ctx_alert(pane, kinds=warn_kinds)
        entry = self.ctx_read_state.get(pane)
        if entry is None:
            if threshold is None or ratio < threshold:
                return
            self.ctx_read_state[pane] = {
                "consecutive": 0, "history": [], "lastKnownCtx": float(ctx_k)}
            self._persist_ctx_read()
            return
        history = [int(item) for item in entry.get("history") or []]
        entry.update(consecutive=0,
                     history=(history + [0])[-CTX_FAIL_WINDOW:],
                     lastKnownCtx=float(ctx_k))
        self._persist_ctx_read()

    def _track_ctx_read(self, pane: str, reason: str,
                        *, threshold: float | None = None,
                        name: str = "") -> None:
        """记录一次失败；触发条件任一成立且 30 分钟去重窗已过 → 告警（不注入）。"""
        self._ensure_ctx_read_restored()
        now = self.clock()
        prev = self.ctx_read_state.get(pane) or {}
        history = [int(item) for item in prev.get("history") or []]
        history = (history + [1])[-CTX_FAIL_WINDOW:]
        known = self.ctx_last_known.get(pane)
        if known is None and prev.get("lastKnownCtx") is not None:
            known = float(prev["lastKnownCtx"])
        entry = {
            "consecutive": int(prev.get("consecutive") or 0) + 1,
            "history": history,
            "lastFailAt": now,
            "lastKnownCtx": known,
        }
        if "lastAlertAt" in prev:
            entry["lastAlertAt"] = float(prev["lastAlertAt"])
        self.ctx_read_state[pane] = entry
        triggers: list[str] = []
        if entry["consecutive"] >= CTX_FAIL_ALERT_ROUNDS:
            triggers.append(f"连续 {entry['consecutive']} 轮")
        if sum(history) >= CTX_FAIL_WINDOW_COUNT:
            triggers.append(f"最近 {CTX_FAIL_WINDOW} 轮 {sum(history)} 次")
        if (threshold is not None and known is not None
                and known / 1000.0 >= threshold):
            triggers.append(f"最后已知 ctx {known:g}k/1M ≥ {threshold:.0%}")
        if triggers and ("lastAlertAt" not in entry
                         or now - entry["lastAlertAt"]
                         >= CTX_FAIL_ALERT_DEDUPE_SECONDS):
            entry["lastAlertAt"] = now
            self._ctx_alert(pane, triggers, reason, name=name)
        self._persist_ctx_read()

    def _read_legacy_ctx_alert(self) -> dict | None:
        """旧单文件（T114）→ 一条内存条目；缺失/坏格式返回 None。"""
        path = self.crew_dir / CTX_ALERT_FILE
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return None
        generated = next((line.split(":", 1)[1].strip() for line in lines
                          if line.startswith("generated_at:")), "")
        pane = next((line.split(":", 1)[1].strip() for line in lines
                     if line.startswith("pane:")), "")
        body = "\n".join(line for line in lines
                         if not line.startswith(("generated_at:", "pane:"))).strip()
        if not pane or not body:
            return None
        epoch = crew_util.parse_iso_epoch(generated) or 0.0
        return {"pane": pane,
                "kind": "warn" if "交接预警" in body else "alert",
                "line": body.splitlines()[0][:500],
                "generated_at": generated,
                "generated_epoch": epoch}

    def _read_ctx_alerts(self) -> dict[str, dict[str, dict]]:  # noqa: C901
        """读结构化告警：`{pane: {kind: entry}}`。

        P2-1：按 pane+kind 键控，warn 与 alert 并存到各自生命周期。兼容
        v1（pane → entry，单条）与旧单文件（T114）。
        """
        path = self.crew_dir / CTX_ALERT_JSON_FILE
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raw = None
        except (OSError, ValueError) as exc:
            self._log_ctx_alert_bad(
                f"无法解析（{type(exc).__name__}: {exc}）")
            raw = None
        alerts: dict[str, dict[str, dict]] = {}
        if isinstance(raw, dict):
            items = raw.get("alerts")
            if isinstance(items, dict):
                for pane, value in items.items():
                    if not isinstance(value, dict):
                        continue
                    if "kind" not in value and all(
                            isinstance(item, dict) for item in value.values()):
                        # v2：{pane: {kind: entry}}
                        kinds = {
                            str(kind): dict(entry)
                            for kind, entry in value.items()
                            if isinstance(entry, dict)}
                        if kinds:
                            alerts[str(pane)] = kinds
                    elif "kind" in value or "line" in value:
                        # v1：{pane: entry}；同 pane+kind 已存在时不覆盖新条目
                        kind = str(value.get("kind") or "alert")
                        alerts.setdefault(str(pane), {}).setdefault(
                            kind, dict(value))
        elif raw is not None:
            self._log_ctx_alert_bad("结构非法（非对象）")
        # P2-3：旧单文件只补缺失的 pane+kind（不覆盖 v2 新条目），且无论
        # JSON 是否非空都要合并，避免 prune 删旧文件时丢另一 pane 的告警。
        legacy = self._read_legacy_ctx_alert()
        if legacy:
            legacy_pane = str(legacy.get("pane") or "")
            legacy_kind = str(legacy.get("kind") or "alert")
            legacy["pane"] = legacy_pane
            alerts.setdefault(legacy_pane, {}).setdefault(legacy_kind, legacy)
        return alerts

    def _log_ctx_alert_bad(self, note: str) -> None:
        """结构化告警文件损坏：按文本去重记一次，忽略并按无告警处理。"""
        key = f"ctxalert:{note}"[:200]
        if key in self.ctx_file_notes:
            return
        if len(self.ctx_file_notes) >= 100:
            self.ctx_file_notes.clear()
        self.ctx_file_notes.add(key)
        self.log(f"{CTX_ALERT_JSON_FILE} {note}，按空处理（忽略）")

    def _save_ctx_alerts(self, alerts: dict[str, dict[str, dict]]) -> None:
        try:
            atomic_write_json(
                self.crew_dir / CTX_ALERT_JSON_FILE,
                {"version": 2, "alerts": alerts}, mode=0o600)
        except OSError as exc:
            self.log(f"{CTX_ALERT_JSON_FILE} 写入失败："
                     f"{type(exc).__name__}: {exc}")

    def _drop_legacy_ctx_alert(self) -> None:
        try:
            (self.crew_dir / CTX_ALERT_FILE).unlink()
        except FileNotFoundError:
            return
        except OSError as exc:
            self.log(f"{CTX_ALERT_FILE} 清理失败：{type(exc).__name__}: {exc}")

    def _update_ctx_alert(self, pane: str, *, kind: str, line: str,
                          name: str = "") -> None:
        """写入/刷新该 pane 该类型告警（多 pane、多类型并存，不互相覆盖）。"""
        alerts = self._read_ctx_alerts()
        entries = alerts.setdefault(pane, {})
        entry = entries.get(kind) or {}
        entry.update(
            pane=pane, kind=kind, line=line,
            name=(name or str(entry.get("name") or "")),
            generated_at=utc_now(), generated_epoch=self.clock())
        entries[kind] = entry
        self._save_ctx_alerts(alerts)
        self._drop_legacy_ctx_alert()

    def _refresh_ctx_alert(self, pane: str,
                           *, kinds: set[str] | None = None) -> None:
        """已有告警条目只更新时间戳（活跃告警不因 TTL 被归档）。"""
        alerts = self._read_ctx_alerts()
        entries = alerts.get(pane)
        if not entries:
            return
        targets = [kind for kind in entries
                   if kinds is None or kind in kinds]
        if not targets:
            return
        for kind in targets:
            entries[kind].update(generated_at=utc_now(),
                                 generated_epoch=self.clock())
        self._save_ctx_alerts(alerts)
        self._drop_legacy_ctx_alert()

    def _clear_ctx_alert(self, pane: str, *, kinds: set[str] | None = None) -> bool:
        """清理该 pane 的告警；kinds 限定只清指定类型。返回是否清理。"""
        alerts = self._read_ctx_alerts()
        entries = alerts.get(pane)
        if not entries:
            return False
        targets = [kind for kind in list(entries)
                   if kinds is None or kind in kinds]
        if not targets:
            return False
        for kind in targets:
            del entries[kind]
            self.log(f"guard.ctxalert 已清理（{pane}，{kind}）")
        if not entries:
            del alerts[pane]
        if alerts:
            self._save_ctx_alerts(alerts)
        else:
            try:
                (self.crew_dir / CTX_ALERT_JSON_FILE).unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                self.log(f"{CTX_ALERT_JSON_FILE} 清理失败："
                         f"{type(exc).__name__}: {exc}")
        self._drop_legacy_ctx_alert()
        return True

    def _archive_ctx_alerts(self, entries: list[dict], reason: str = "") -> None:
        """过期/失联告警归档到 guard.ctxalert.archive（保留可查，不破 strict）。"""
        if not entries:
            return
        path = self.crew_dir / CTX_ALERT_ARCHIVE_FILE
        try:
            with open(path, "a", encoding="utf-8") as handle:
                for entry in entries:
                    record = {"archived_at": utc_now(), **entry}
                    record.setdefault("reason", reason)
                    handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            os.chmod(path, 0o600)
        except OSError as exc:
            self.log(f"{CTX_ALERT_ARCHIVE_FILE} 写入失败："
                     f"{type(exc).__name__}: {exc}")

    def _prune_ctx_alerts(self, active_panes: set[str]) -> None:
        """归档过期告警与消失 pane 的告警；顺带把旧单文件迁移到新结构。"""
        alerts = self._read_ctx_alerts()
        if not alerts:
            self._drop_legacy_ctx_alert()
            return
        now = self.clock()
        kept: dict[str, dict[str, dict]] = {}
        archived: list[dict] = []
        for pane, entries in alerts.items():
            kept_kinds: dict[str, dict] = {}
            for kind, entry in entries.items():
                epoch = _float_or_none(entry.get("generated_epoch"))
                if epoch is None:
                    epoch = crew_util.parse_iso_epoch(
                        entry.get("generated_at")) or 0.0
                age = max(0.0, now - epoch) if epoch else CTX_ALERT_TTL_SECONDS + 1
                gone = pane not in active_panes
                if age > CTX_ALERT_TTL_SECONDS or (
                        gone and age > CTX_ALERT_PANE_GONE_SECONDS):
                    archived.append({
                        **entry, "pane": pane, "kind": kind,
                        "reason": "pane 消失" if gone else "过期"})
                    continue
                kept_kinds[kind] = entry
            if kept_kinds:
                kept[pane] = kept_kinds
        if archived:
            self._archive_ctx_alerts(archived)
            items = "；".join(str(e.get("pane")) + "/" + str(e.get("kind"))
                             for e in archived)
            self.log(f"guard.ctxalert 归档 {len(archived)} 条（{items}）")
        legacy_exists = (self.crew_dir / CTX_ALERT_FILE).exists()
        if archived or legacy_exists or kept != alerts:
            self._save_ctx_alerts(kept)
        if legacy_exists:
            # P2-3：legacy 条目已在上面的 kept/archived 中落定（合并或归档），
            # 删除旧文件不会丢告警。
            self.log("guard.ctxalert legacy 单文件已合并/归档后删除")
        self._drop_legacy_ctx_alert()

    def _note_ctx_file_unavailable(self, note: str) -> None:
        """ctx 文件源不可用（过期/损坏/无匹配）时记一次日志，防每轮刷屏。"""
        key = note[:200]
        if key in self.ctx_file_notes:
            return
        if len(self.ctx_file_notes) >= 100:
            self.ctx_file_notes.clear()
        self.ctx_file_notes.add(key)
        self.log(f"ctx 文件源不可用：{note}（不读屏，按未知处理）")

    def _ctx_alert(self, pane: str, triggers: list[str], reason: str,
                   *, name: str = "") -> None:
        """ctx 告警：通知记投递结果 + guard.ctxalert 持久留痕 + guard.log（不注入）。"""
        line = f"guard ctx 告警：{pane} 不可观测（{'；'.join(triggers)}；{reason}）"
        sent = self._notify_logged("guard ctx 告警", line, "ctx 不可观测")
        self._update_ctx_alert(pane, kind="alert", line=line, name=name)
        self.log(f"{line}（通知={'成功' if sent else '失败'}，guard.ctxalert 留痕，"
                 "不注入总舵）")

    def _ctx_for_helm(self, agents: list[dict]) -> tuple[float, str, str] | None:
        resolved = self._resolve_helm_pane(agents)
        if resolved is None:
            return None
        pane, helm_name = resolved
        try:
            threshold: float | None = load_config(self.root)["helm"]["ctxWarn"]
        except Exception:  # noqa: BLE001 - 配置不可读时不启用临近判定
            threshold = None
        agent = self._find_agent(agents, helm_name)
        ctx_k, reason = self._read_ctx_retry(
            pane, cwd=self._agent_cwd(agent),
            session=self._agent_session(agent))
        if ctx_k is None:
            self._track_ctx_read(pane, reason, threshold=threshold,
                                 name=helm_name)
            self.log(f"ctx 不可观测（{pane}）：{reason}；本轮不动作")
            return None
        self._record_ctx_success(pane, ctx_k, threshold=threshold)
        return ctx_k, pane, helm_name

    def _helm_runtime(self) -> str:
        try:
            registry = json.loads(
                (self.crew_dir / "dispatch-agents.json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return ""
        info = registry.get(self.helm) if isinstance(registry, dict) else None
        return effective_helm_runtime(info)
