"""Guard 值守 mixin：selfclean 职责（自 crew-guard 迁入）。"""

from __future__ import annotations

import json
from pathlib import Path

from ..core import util as crew_util
from . import rules as guard_core
from .constants import (
    CLEANUP_MAX_ATTEMPTS,
    CLEANUP_QUEUE_FILE,
    CLEANUP_QUEUE_MAX_ITEMS,
    CLEANUP_QUEUE_TTL_SECONDS,
    DEFAULT_HELM_MISSING_ROUNDS,
    HELM_TAB_LABEL_MARK,
    RECLAIM_WHITELIST_PREFIXES,
    utc_now,
)
from .runtime import pane_tab_lookup


class SelfCleanMixin:
    def _cleanup_queue_path(self) -> Path:
        return self.crew_dir / CLEANUP_QUEUE_FILE

    def _load_cleanup_queue(self) -> dict:
        path = self._cleanup_queue_path()
        if not path.exists():
            return {"version": 1, "items": {}}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            self.log(f"清理队列读取失败（按空队列继续）：{type(exc).__name__}: {exc}")
            return {"version": 1, "items": {}}
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, dict):
            return {"version": 1, "items": {}}
        return {
            "version": 1,
            "items": {str(key): value for key, value in items.items()
                      if isinstance(value, dict)},
        }

    def _save_cleanup_queue(self, data: dict) -> None:
        try:
            crew_util.atomic_write_json(self._cleanup_queue_path(), data)
        except (OSError, TypeError, ValueError) as exc:
            self.log(f"清理队列写入失败：{type(exc).__name__}: {exc}")

    def _cleanup_enqueue(self, kind: str, target: str, reason: str = "",
                         allow_helm: bool = False) -> None:
        """T230：关闭失败入队（key=kind:target 幂等，队列有界）。"""
        target = str(target or "").strip()
        if not target:
            return
        key = f"{kind}:{target}"
        data = self._load_cleanup_queue()
        items = data["items"]
        now = utc_now()
        item = items.get(key)
        if isinstance(item, dict):
            item["reason"] = str(reason or item.get("reason") or "")[:300]
            item["lastAt"] = now
            if allow_helm:
                item["allowHelm"] = True
        else:
            items[key] = {
                "kind": kind, "target": target,
                "reason": str(reason or "")[:300],
                "attempts": 0, "firstAt": now, "lastAt": now,
                "exhausted": False, "allowHelm": bool(allow_helm),
            }
            self.log(f"清理队列入队：{key}（{reason or '关闭失败'}）")
        if len(items) > CLEANUP_QUEUE_MAX_ITEMS:
            overflow = len(items) - CLEANUP_QUEUE_MAX_ITEMS
            oldest = sorted(
                items, key=lambda k: str(items[k].get("firstAt") or ""))
            for drop in oldest[:overflow]:
                items.pop(drop, None)
            self.log(f"清理队列超过 {CLEANUP_QUEUE_MAX_ITEMS} 项，淘汰最旧 {overflow} 项")
        self._save_cleanup_queue(data)

    def _cleanup_remove(self, kind: str, target: str) -> None:
        key = f"{kind}:{str(target or '').strip()}"
        data = self._load_cleanup_queue()
        if key in data["items"]:
            data["items"].pop(key, None)
            self._save_cleanup_queue(data)

    def _cleanup_mark_failure(self, data: dict, key: str, reason: str) -> bool:
        item = data["items"].get(key)
        if not isinstance(item, dict):
            return False
        attempts = int(item.get("attempts") or 0) + 1
        item["attempts"] = attempts
        item["lastAt"] = utc_now()
        item["reason"] = str(reason or item.get("reason") or "")[:300]
        if attempts >= CLEANUP_MAX_ATTEMPTS:
            item["exhausted"] = True
            self.log(
                f"清理队列：{key} 重试 {attempts} 次仍失败，停止自动重试"
                f"（{reason}）")
        else:
            self.log(
                f"清理队列：{key} 第 {attempts}/{CLEANUP_MAX_ATTEMPTS} 次"
                f"关闭失败（{reason}）")
        return True

    def _cleanup_prune(self, data: dict, now_epoch: float) -> bool:
        """清理 7 天未动作的过期条目；返回是否有改动。"""
        items = data["items"]
        changed = False
        for key, item in list(items.items()):
            last_epoch = crew_util.parse_iso_epoch(item.get("lastAt"))
            if (last_epoch is not None
                    and now_epoch - last_epoch > CLEANUP_QUEUE_TTL_SECONDS):
                items.pop(key, None)
                changed = True
        return changed

    def _cleanup_tab_allowed(self, item: dict, tab: dict | None,
                             panes: list[dict],
                             current_tab: str) -> tuple[bool, str]:
        """T230：清理队列的 tab 保护；返回 (可关闭, 跳过原因)。"""
        target = str(item.get("target") or "")
        if tab is None:
            return False, "gone"
        label = str(tab.get("label") or "")
        if target == current_tab:
            return False, "current-tab"
        if HELM_TAB_LABEL_MARK in label and not item.get("allowHelm"):
            return False, "helm-label"
        if tab.get("focused") is True:
            return False, "focused"
        remaining = [
            pane for pane in panes
            if isinstance(pane, dict)
            and str(pane.get("tab_id") or "") == target
        ]
        if remaining:
            return False, "remaining-panes"
        return True, ""

    def _cleanup_pane_allowed(self, item: dict, pane: dict | None,
                              tabs: dict[str, dict], current_pane: str,
                              current_tab: str) -> tuple[bool, str]:
        target = str(item.get("target") or "")
        if pane is None:
            return False, "gone"
        if target == current_pane:
            return False, "current-pane"
        tab_id = str(pane.get("tab_id") or "")
        tab = tabs.get(tab_id)
        if tab_id and tab_id == current_tab:
            return False, "current-tab"
        label = str(tab.get("label") or "") if tab is not None else ""
        if HELM_TAB_LABEL_MARK in label and not item.get("allowHelm"):
            return False, "helm-label"
        if pane.get("focused") is not False:
            return False, "focused"
        return True, ""

    def _process_cleanup_queue(self, agents: list[dict]) -> None:  # noqa: C901, PLR0912, PLR0915
        """T230：每轮有界重试旧 tab/pane 关闭；总舵/现役/聚焦一律不自动关。"""
        if not self._cleanup_queue_path().exists():
            return
        data = self._load_cleanup_queue()
        items = data["items"]
        if not items:
            return
        try:
            tabs = self._tabs_by_id()
            panes = self.list_panes()
        except Exception as exc:  # noqa: BLE001 - 取数失败本轮不动作
            self.log(f"清理队列：tab/pane 取数失败：{type(exc).__name__}: {exc}")
            return
        if tabs is None:
            return
        panes = [pane for pane in panes if isinstance(pane, dict)]
        panes_by_id = {
            str(pane.get("pane_id")): pane
            for pane in panes if pane.get("pane_id")
        }
        current_agent = self._find_agent(agents, self.helm)
        if current_agent is None:
            # 交接窗口内 self.helm 可能尚未切到继任；以 handoff.new 兜底保护现役。
            try:
                state = self._read_handoff()
            except Exception:  # noqa: BLE001 - 读不到时按 self.helm 口径
                state = {}
            if state.get("phase") in ("started", "done"):
                current_agent = self._find_agent(
                    agents, str(state.get("new") or "").strip())
        current_pane = self._agent_pane(current_agent) if current_agent else ""
        current_tab = str(current_agent.get("tab_id") or "") if current_agent else ""
        changed = self._cleanup_prune(data, self.clock())
        for key, item in sorted(items.items()):
            if not isinstance(item, dict) or item.get("exhausted"):
                continue
            kind, target = str(item.get("kind") or ""), str(item.get("target") or "")
            if kind == "tab":
                allowed, note = self._cleanup_tab_allowed(
                    item, tabs.get(target), panes, current_tab)
                if note in ("gone", "current-tab", "current-pane", "helm-label"):
                    items.pop(key, None)
                    changed = True
                    self.log(f"清理队列：{key} 不再自动关闭（{note}）")
                    continue
                if not allowed:
                    continue
                code, output, error = self.dispatch(
                    self.root, ["tab", "close", "--tab", target,
                                "--caller", "guard"])
            elif kind == "pane":
                allowed, note = self._cleanup_pane_allowed(
                    item, panes_by_id.get(target), tabs, current_pane, current_tab)
                if note in ("gone", "current-pane", "current-tab", "helm-label"):
                    items.pop(key, None)
                    changed = True
                    self.log(f"清理队列：{key} 不再自动关闭（{note}）")
                    continue
                if not allowed:
                    continue
                code, output, error = self.dispatch(
                    self.root, ["pane", "close", "--pane", target,
                                "--caller", "guard"])
            else:
                items.pop(key, None)
                changed = True
                self.log(f"清理队列：未知类型 {kind}，已丢弃 {target}")
                continue
            if code == 0:
                items.pop(key, None)
                changed = True
                self.log(f"清理队列：{key} 已关闭")
            else:
                detail = (error or output).strip().splitlines()
                reason = detail[0] if detail else f"退出码 {code}"
                if self._cleanup_mark_failure(data, key, reason):
                    changed = True
        if changed:
            self._save_cleanup_queue(data)

    def _tabs_by_id(self) -> dict[str, dict] | None:
        """tab_id → tab（含 label/focused）；取数失败返回 None（调用方按无法判定处理）。"""
        try:
            tabs = self.list_tabs()
        except Exception as exc:  # noqa: BLE001 - tab list 故障按无法判定处理
            self.log(f"tab list 不可用（残留回收无法确认白名单/聚焦）："
                     f"{type(exc).__name__}: {exc}")
            return None
        return {
            str(tab["tab_id"]): tab
            for tab in tabs
            if isinstance(tab, dict) and tab.get("tab_id")
        }

    def _reclaim_context(
            self, fields: dict[str, str],
            agents: list[dict]) -> tuple[dict | None, str | None]:
        if fields.get("reclaim"):
            return None, ""
        old_name = str(fields.get("old") or "").strip()
        current = str(fields.get("new") or self.helm).strip() or self.helm
        if not old_name:
            self._write_handoff(reclaim="skipped:no-old")
            return None, "skipped"
        if old_name == current:
            self._write_handoff(reclaim="skipped:current")
            return None, "skipped"
        old_agent = self._find_agent(agents, old_name)
        if old_agent is None:
            self._write_handoff(reclaim="gone")
            self.log(f"残留回收：旧 helm {old_name} 已不存在（reclaim=gone）")
            return None, "gone"
        if not self._in_project(old_agent):
            self._write_handoff(reclaim="skipped:out-of-project")
            self.log(f"残留回收：旧 helm {old_name} cwd 不在本仓/worktree，"
                     "不关闭")
            return None, "skipped"
        status = str(old_agent.get("agent_status") or "")
        if not guard_core.reclaim_status_allowed(status):
            self._write_handoff(reclaim=f"skipped:status={status or 'unknown'}")
            self.log(f"残留回收：旧 helm {old_name} 状态 {status or 'unknown'}，"
                     "不关闭（仅记录一次）")
            return None, "skipped"
        pane_id = self._agent_pane(old_agent)
        if not pane_id:
            self._write_handoff(reclaim="skipped:no-pane")
            self.log(f"残留回收：旧 helm {old_name} 无 pane 信息，不关闭")
            return None, "skipped"
        try:
            panes = self.list_panes()
        except Exception as exc:  # noqa: BLE001 - 无法确认 pane/tab 时不动作
            self._write_handoff(reclaim="skipped:pane-list")
            self.log(f"残留回收：pane list 不可用（{type(exc).__name__}: {exc}），"
                     "不关闭")
            return None, "skipped"
        return {"old_name": old_name, "current": current, "old_agent": old_agent,
                "pane_id": pane_id, "panes": panes}, None

    def _reclaim_tab_target(  # noqa: C901
            self, ctx: dict, fields: dict[str, str],
            agents: list[dict]) -> tuple[str | None, dict | None, str | None]:
        old_name, pane_id = ctx["old_name"], ctx["pane_id"]
        panes = ctx["panes"]
        pane_entry = next(
            (pane for pane in panes
             if isinstance(pane, dict)
             and str(pane.get("pane_id") or "") == pane_id),
            None,
        )
        if pane_entry is None:
            self._write_handoff(reclaim="gone")
            self.log(f"残留回收：旧 helm {old_name} 的 pane {pane_id} 已不存在"
                     "（reclaim=gone）")
            return None, None, "gone"
        current = ctx["current"]
        current_agent = self._find_agent(agents, current)
        # 现役 pane/tab 以 agent list 为准，handoff newPane/newTab 兜底（保护面更大）。
        current_pane = (self._agent_pane(current_agent)
                        or str(fields.get("newPane") or "").strip())
        current_tab = ""
        if current_agent is not None:
            current_tab = str(current_agent.get("tab_id") or "")
            if not current_tab and current_pane:
                current_tab, _ = pane_tab_lookup(current_pane, agents, panes)
        if not current_tab:
            current_tab = str(fields.get("newTab") or "").strip()
        if pane_id == current_pane:
            self._write_handoff(reclaim="skipped:current-pane")
            self.log(f"残留回收：旧 helm {old_name} pane 与现役 pane 相同，不关闭")
            return None, None, "skipped"
        tab_id = (str(pane_entry.get("tab_id") or "")
                  or str(ctx["old_agent"].get("tab_id") or ""))
        if not tab_id:
            self._write_handoff(reclaim="unresolved:tab")
            self.log(f"残留回收：旧 helm {old_name} 的 tab 无法确认（pane list/agent "
                     "list 均无 tab 信息），未关闭")
            return None, None, "unresolved"
        if tab_id == current_tab:
            self._write_handoff(reclaim="skipped:current-tab")
            self.log(f"残留回收：旧 helm {old_name} 与现役总舵同一 tab，不关闭")
            return None, None, "skipped"
        if pane_entry.get("focused") is not False:
            self._write_handoff(reclaim="skipped:focused")
            self.log(f"残留回收：旧 helm {old_name} pane {pane_id} 聚焦或聚焦无法判定，"
                     "未关闭")
            return None, None, "skipped"
        tabs = self._tabs_by_id()
        if tabs is None:
            self._write_handoff(reclaim="unresolved:tab-list")
            self.log(f"残留回收：tab list 不可用，未关闭旧 helm {old_name}")
            return None, None, "unresolved"
        tab = tabs.get(tab_id)
        if tab is None:
            self._write_handoff(reclaim="unresolved:tab-missing")
            self.log(f"残留回收：tab {tab_id} 不在 tab list 中（无法确认白名单），"
                     f"未关闭旧 helm {old_name}")
            return None, None, "unresolved"
        label = str(tab.get("label") or "")
        if label.startswith(RECLAIM_WHITELIST_PREFIXES):
            self._write_handoff(reclaim="skipped:whitelist")
            self.log(f"残留回收：旧 helm {old_name} 所在 tab {tab_id}（{label}）"
                     "属白名单，未关闭")
            return None, None, "skipped"
        if tab.get("focused") is True:
            self._write_handoff(reclaim="skipped:focused")
            self.log(f"残留回收：旧 helm {old_name} 所在 tab {tab_id} 当前聚焦，"
                     "未关闭")
            return None, None, "skipped"
        return tab_id, pane_entry, None

    def _reclaim_close(self, ctx: dict, tab_id: str) -> str:
        old_name, pane_id, panes = ctx["old_name"], ctx["pane_id"], ctx["panes"]
        code, output, error = self.dispatch(
            self.root, ["pane", "close", "--pane", pane_id,
                "--caller", "guard"]
        )
        if code != 0:
            detail = (error or output).strip().splitlines()
            reason = detail[0] if detail else f"退出码 {code}"
            self._write_handoff(reclaim="skipped:close-failed")
            self.log(f"残留回收：旧 helm {old_name} pane {pane_id} 关闭失败"
                     f"（{reason}），已入清理队列重试")
            self._cleanup_enqueue("pane", pane_id, reason, allow_helm=True)
            return "skipped"
        self._cleanup_remove("pane", pane_id)
        remaining = [
            pane for pane in panes
            if isinstance(pane, dict)
            and str(pane.get("tab_id") or "") == tab_id
            and str(pane.get("pane_id") or "") != pane_id
        ]
        note = f"pane {pane_id} 已关闭"
        if remaining:
            note += f"；旧 tab {tab_id} 仍有 {len(remaining)} 个 pane，未关闭"
        else:
            tcode, tout, terr = self.dispatch(
                self.root, ["tab", "close", "--tab", tab_id,
                    "--caller", "guard"]
            )
            if tcode == 0:
                note += f"；旧 tab {tab_id} 已关闭"
                self._cleanup_remove("tab", tab_id)
            else:
                detail = (terr or tout).strip().splitlines()
                reason = detail[0] if detail else f"退出码 {tcode}"
                note += f"；旧 tab {tab_id} 关闭失败（{reason}），已入清理队列重试"
                self.log(f"残留回收：旧 tab {tab_id} 关闭失败，已入清理队列重试")
                self._cleanup_enqueue("tab", tab_id, reason, allow_helm=True)
        self._write_handoff(reclaim="done")
        self.log(f"残留回收：旧 helm {old_name}（{note}）")
        return "done"

    def _reclaim_residual_old_helm(
        self, fields: dict[str, str], agents: list[dict]
    ) -> str:
        """phase=done 后回收残留旧 helm（FB-045）：每份 handoff 只尝试/记录一次。

        仅当旧 helm agent_status ∈ {idle, done}、pane 存在且非现役 pane、tab 非现役
        tab、pane/tab 非聚焦、tab 非白名单时才经 `dispatch pane close` 关闭，tab
        无剩余 pane 再关 tab；其余情况只记日志。结果写入 handoff `reclaim=` 标记，
        guard 重启后不重复动作；不循环、不阻断主流程。
        """
        ctx, early = self._reclaim_context(fields, agents)
        if early is not None:
            return early
        tab_id, _pane_entry, early = self._reclaim_tab_target(ctx, fields, agents)
        if early is not None:
            return early
        return self._reclaim_close(ctx, tab_id)

    def _track_helm_missing(self, agents: list[dict], handoff_phase: str,
                            guard_cfg: dict) -> bool:
        """2.2.34/13：总舵缺失收敛——连续 N 轮找不到总舵 agent 时请求退出。

        在场判定复用交接同口径反查（2.2.34/14）：名字精确匹配 → dispatch
        registry role=helm 且 pane 在 agent list；名字漂移但 registry 能解析时
        不算缺失。任一轮找到即清零；`guard.handoff` phase=warn/started（换舵
        窗口）不累计、不退出；phase 缺失/done 正常累计。返回 True 表示本轮达到
        上限，run_forever 收到 guardExit 后正常返回（rc=0，guard.lock 由 main
        的 finally 释放，不留死锁）。
        """
        if "helmMissingRoundsInvalid" in guard_cfg:
            raw = json.dumps(guard_cfg.get("helmMissingRoundsInvalid"),
                             ensure_ascii=False)
            if raw not in self.helm_missing_invalid_logged:
                self.helm_missing_invalid_logged.add(raw)
                self.log(f"helmMissingRounds 非法值 {raw}，"
                         f"fail-safe 到 {DEFAULT_HELM_MISSING_ROUNDS}")
        if guard_core.is_handoff_window(handoff_phase):
            self.helm_missing_rounds = 0
            return False
        # 在场判定复用交接同口径反查（名字 → registry role=helm pane），名字漂移
        # 但 registry 能解析到实际 pane 时不算缺失；静默调用避免重复日志。
        if self._resolve_helm_pane(agents, log=False) is not None:
            self.helm_missing_rounds = 0
            return False
        self.helm_missing_rounds += 1
        limit = guard_cfg["helmMissingRounds"]
        if self.helm_missing_rounds < limit:
            self.log(f"未找到总舵 agent {self.helm}"
                     f"（{self.helm_missing_rounds}/{limit} 轮）")
            return False
        self.log(f"连续 {limit} 轮未找到总舵，值守退出（agent {self.helm}）")
        return True
