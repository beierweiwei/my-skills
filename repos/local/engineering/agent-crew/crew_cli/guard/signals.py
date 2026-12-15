"""Guard 值守 mixin：signals 职责（自 crew-guard 迁入）。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from ..core.approvals import pending_approvals
from . import workers as crew_workers
from .config import load_config
from .constants import (
    APPROVAL_RESIDUAL_MINUTES,
    CALL_ID_NORMAL_RE,
    CLAUDE_PROCESS_MARKER,
    CLAUDE_RUN_MAX_AGE_SECONDS,
    DEFAULT_PRE_EDIT_CTX_WARN,
    PID_MAX_VALID,
    RETRO_MARKER_NAME,
    git_worktree_roots,
    pid_alive,
)
from .helpers import (
    is_probe_agent,
    proc_cmdline,
    registry_age_seconds,
)
from .parsing import (
    latest_retro_date,
    parse_feedback_open,
)
from .runtime import atomic_write_text


class SignalsMixin:
    def _retro_due(self, running: list[dict], handoff: dict) -> str:
        """返回周复盘提醒文案；不满足（未到期/有在跑/交接中/同日已提醒）返回空串。"""
        if running or handoff.get("action") in ("started", "wait"):
            return ""
        config = load_config(self.root)
        retro = config["retro"]
        if not retro["enabled"]:
            return ""
        portfolio_rel = str(config["portfolioDir"])
        portfolio = self.root / portfolio_rel
        open_count = parse_feedback_open(portfolio / "feedback.md", self.log)
        if not open_count:
            return ""
        today = datetime.fromtimestamp(self.clock()).date()
        latest = latest_retro_date(portfolio)
        if latest is not None and (today - latest).days <= retro["periodDays"]:
            return ""
        marker = self.crew_dir / RETRO_MARKER_NAME
        try:
            last = marker.read_text(encoding="utf-8").strip()
        except OSError:
            last = ""
        except ValueError as exc:
            self.log(f"retro.wake 读取失败，跳过复盘提醒：{exc}")
            return ""
        if last == today.isoformat():
            return ""
        latest_text = latest.strftime("%Y%m%d") if latest else "无"
        report = f"{portfolio_rel}/retro-{today.strftime('%Y%m%d')}.md"
        return (f"周复盘到期：feedback 待复盘 {open_count} 条，最近复盘 {latest_text}；"
                f"请按 helm 模板「复盘」执行，报告 {report}。")

    def _mark_retro_wake(self) -> None:
        today = datetime.fromtimestamp(self.clock()).date()
        try:
            atomic_write_text(
                self.crew_dir / RETRO_MARKER_NAME, today.isoformat() + "\n")
        except OSError as exc:
            self.log(f"retro.wake 写入失败：{exc}")

    def _roots(self) -> set[Path]:
        if self.project_roots is not None:
            return {Path(root).expanduser().resolve() for root in self.project_roots}
        if self.roots_cache is None:
            self.roots_cache = {self.root.resolve()} | git_worktree_roots(self.root)
        return self.roots_cache

    def _in_project(self, agent: dict) -> bool:
        """只统计本仓 / linked worktree 的 agent；cwd 缺失或不可解析时沿用旧口径包含。"""
        cwd = agent.get("cwd")
        if not isinstance(cwd, str) or not cwd.strip():
            return True
        try:
            path = Path(cwd).expanduser().resolve()
        except (OSError, RuntimeError):
            return True
        return any(path == root or root in path.parents for root in self._roots())

    def _in_scope(self, agent: dict, registry: dict) -> bool:
        """T130/FB-088：本仓 cwd 或本 dispatch 注册表托管的工位都算本仓工位。

        dispatch 可把工位启在外部仓的 worktree（如技能源切片树）；只看 cwd 会把
        这类 working 工位过滤掉，导致 guard 误报「无在跑 worker」。按 pane/名字
        命中 `dispatch-agents.json`（role=helm 除外）即纳入，来源精确、不误收邻居。
        """
        if self._in_project(agent):
            return True
        if not isinstance(registry, dict) or not registry:
            return False
        pane = self._agent_pane(agent)
        name = str(agent.get("name") or "").strip()
        for key, info in registry.items():
            if not isinstance(info, dict):
                continue
            if str(info.get("role") or "").strip().lower() == "helm":
                continue
            if pane and self._registry_pane(info) == pane:
                return True
            if name and (str(key) == name
                         or str(info.get("agent") or "") == name):
                return True
        return False

    def _claude_runs(self) -> list[dict]:  # noqa: C901, PLR0912
        """读 `<crew-dir>/runs/*.json` 的存活注册（FB-040）。

        `crew-claude.py run` 用普通子进程跑 claude，不在 herdr 注册；这里按 os.kill
        判活计入在跑 worker。死 pid 顺手删除；坏 JSON / 缺 pid 忽略并记一行日志；
        超出 pid_t 范围的 pid 视为无效并删除（不因 OverflowError 中断整轮）。
        存活注册再做进程身份/年龄核验（互检建议-2）：cmdline 可读且不含 crew-claude
        （含空串，如僵尸进程）视为 pid 复用，删除注册并按死处理；cmdline 不可读时
        started_at 超龄（>24h）忽略但保留取证，started_at 缺失/不可解析按存活计入
        （fail-safe，宁可误等不误叫醒）。
        """
        runs_dir = self.crew_dir / "runs"
        try:
            paths = sorted(runs_dir.glob("*.json"))
        except OSError:
            return []
        alive: list[dict] = []
        for path in paths:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, ValueError) as exc:
                self.log(f"claude 运行注册读取失败，忽略：{path.name}"
                         f"（{type(exc).__name__}: {exc}）")
                continue
            pid = data.get("pid") if isinstance(data, dict) else None
            if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
                self.log(f"claude 运行注册缺少有效 pid，忽略：{path.name}")
                continue
            if pid > PID_MAX_VALID:
                self.log(f"claude 运行注册 pid={pid} 为无效/超范围 pid，"
                         f"忽略并删除：{path.name}")
                try:
                    path.unlink()
                except OSError as exc:
                    self.log(f"claude 运行注册删除失败：{path.name}（{exc}）")
                continue
            if not pid_alive(pid):
                self.log(f"claude 运行注册 pid={pid} 已死，忽略：{path.name}")
                try:
                    path.unlink()
                except OSError as exc:
                    self.log(f"claude 运行注册删除失败：{path.name}（{exc}）")
                continue
            try:
                cmdline: str | None = proc_cmdline(pid)
            except OSError:
                cmdline = None
            if cmdline is not None and CLAUDE_PROCESS_MARKER not in cmdline:
                self.log(
                    f"claude 运行注册 pid={pid} 的进程 cmdline 不含 "
                    f"{CLAUDE_PROCESS_MARKER}（pid 复用/非 crew-claude 进程），"
                    f"按死处理并删除：{path.name}")
                try:
                    path.unlink()
                except OSError as exc:
                    self.log(f"claude 运行注册删除失败：{path.name}（{exc}）")
                continue
            if cmdline is None:
                age = registry_age_seconds(
                    str(data.get("started_at") or ""), self.clock())
                if age is not None and age > CLAUDE_RUN_MAX_AGE_SECONDS:
                    self.log(
                        f"claude 运行注册 pid={pid} 超龄（{age / 3600:.1f}h）且无法"
                        f"核验进程，忽略：{path.name}")
                    continue
                if age is None:
                    self.log(
                        f"claude 运行注册 pid={pid} 无法读取 cmdline 且缺 started_at"
                        f"（或不可解析），按存活计入（fail-safe）：{path.name}")
            alive.append({
                "pid": pid,
                "role": str(data.get("role") or ""),
                "started_at": str(data.get("started_at") or ""),
                "out_dir": str(data.get("out_dir") or ""),
            })
        return alive

    def _active_workers(self, registry: dict, agents: list[dict]) -> dict | None:
        """T130：三源在跑快照（working / 后台 shell / 未消费回执+在途任务）。

        与 `crew-workers.py` 共用 `crew_workers.evaluate` 唯一实现；取数失败返回
        None（不额外阻断既有叫醒路径，异常记日志）。
        """
        try:
            return crew_workers.evaluate(
                registry=registry,
                agents=agents,
                receipts=self._inbox_receipts(),
                read_ids=self._read_cursor_ids(),
                queue_counts=crew_workers.read_queue_counts(self.crew_dir),
                process_info=self.process_info,
            )
        except Exception as exc:  # noqa: BLE001 - 判定异常不阻断值守
            self.log(f"在跑工位判定异常：{type(exc).__name__}: {exc}")
            return None

    def _scan_worker_ctx(self, workers: list[dict], now: float) -> list[dict]:  # noqa: C901
        """T69②/T169：逐 worker/firstmate 扫 ctx；失败可见不静默。

        helm 按 dispatch registry role 排除（交接机制另走 `_ctx_for_helm`）。
        firstmate 纳入扫描（T169/FB-106）：阈值读 helm.ctxWarn/ctxHandoff
        （默认 0.55/0.60，`>=` 语义、等值先判 handoff），>预警线写独立
        kind=firstmate_ctx 告警（不混用 helm 的 warn）；降到阈值下由
        `_record_ctx_success` 清除。worker 保持 >40% 收进 reason 的既有口径。
        发布门修复（2026-11-14 guard.log 17:19 事故）：helm 工位名带代号漂移
        （如 crew-orchestrator-helm-10 ≠ 配置名）时 workers 名单按配置名排除
        失效——这里统一以 registry 最新 role 记录为准，漂移名同样命中
        role=helm 排除，不止比配置名。探针 agent 不扫（无编排意义）。
        pane 缺失或 ctx 解析不出：不误报，但**必须可见**（4c②）——按 agent
        去重记一行日志；读取失败沿用统一告警语义（连续 3 轮 / 近 10 轮 ≥3 次 /
        最后已知 ctx ≥ 对应角色预警线），30 分钟去重、guard.ctxalert 留痕、
        恢复后复位。返回 [{name, pane, ratio, role[, action]}]。
        """
        try:
            registry = self._dispatch_registry()
        except Exception:  # noqa: BLE001 - registry 不可读不阻断扫描
            registry = {}
        alerts: list[dict] = []
        unresolved: dict[str, list[str]] = {"worker": [], "firstmate": []}
        fm_warn = fm_handoff = None
        try:
            pre_edit_warn = float(
                load_config(self.root)["guard"]["preEditCtxWarn"])
        except Exception:  # noqa: BLE001 - 配置不可读按默认线
            pre_edit_warn = DEFAULT_PRE_EDIT_CTX_WARN
        for agent in workers:
            if is_probe_agent(agent):
                continue
            name = self._blocked_label(agent)
            info = registry.get(name) if isinstance(registry, dict) else None
            role = (str(info.get("role")) if isinstance(info, dict)
                    else "").strip().lower()
            if role == "helm":
                continue
            is_firstmate = role == "firstmate"
            if is_firstmate and fm_warn is None:
                cfg_helm = load_config(self.root)["helm"]
                fm_warn = float(cfg_helm["ctxWarn"])
                fm_handoff = float(cfg_helm["ctxHandoff"])
            threshold = fm_warn if is_firstmate else pre_edit_warn
            role_key = "firstmate" if is_firstmate else "worker"
            pane = self._agent_pane(agent)
            if not pane:
                unresolved[role_key].append(f"{name}（缺 pane_id）")
                continue
            ctx_k, reason = self._read_ctx_retry(
                pane, cwd=self._agent_cwd(agent),
                session=self._agent_session(agent))
            if ctx_k is None:
                unresolved[role_key].append(f"{name}（pane {pane}）")
                self._track_ctx_read(pane, reason,
                                     threshold=threshold, name=name)
                continue
            self._record_ctx_success(
                pane, ctx_k, threshold=threshold,
                kinds={"firstmate_ctx"} if is_firstmate else None)
            self.ctx_unresolved_logged.discard(name)
            ratio = ctx_k / 1000.0
            if is_firstmate:
                alert = self._firstmate_ctx_alert(
                    name, pane, ratio, fm_warn, fm_handoff)
                if alert:
                    alerts.append(alert)
            else:
                alert = self._pre_edit_ctx_alert(
                    name, pane, ratio, pre_edit_warn)
                if alert:
                    alerts.append(alert)
        self._report_ctx_unresolved(unresolved)
        return alerts

    def _pre_edit_ctx_alert(self, name: str, pane: str, ratio: float,
                            threshold: float) -> dict | None:
        """T192：worker 开工前 ctx 达线时告警一次（按 pane 去重，降到线下复位）。

        判定口径：daemon 读不到 worker 工具调用记录，按 ctx 口径近似「开工前」，
        在告警正文注明；ctx ≥ 阈值即写 ctxalert 并交给 helm 通知。
        """
        if ratio < threshold:
            self.pre_edit_ctx_alerted.discard(pane)
            return None
        if pane in self.pre_edit_ctx_alerted:
            return None
        self.pre_edit_ctx_alerted.add(pane)
        line = (f"guard worker ctx 告警：{name}（pane {pane}）"
                f"ctx {ratio:.0%} ≥ 开工前预警线 {threshold:.0%}"
                "（按 ctx 口径）")
        self._update_ctx_alert(pane, kind="warn", line=line, name=name)
        return {"name": name, "pane": pane, "ratio": ratio,
                "role": "worker", "action": "pre_edit_warn"}

    def _firstmate_ctx_alert(self, name: str, pane: str, ratio: float,
                             warn: float, handoff: float) -> dict | None:
        """T169：firstmate 超线写独立 ctxalert 并返回 reason 条目；未超线 None。"""
        if ratio >= handoff:
            action = "handoff"
            line = (f"guard firstmate ctx 告警：{name} ctx {ratio:.0%}"
                    f"（≥交接线 {handoff:.0%}）：停止接新切片，"
                    "完成当前切片后交接/换副舵")
        elif ratio >= warn:
            action = "warn"
            line = (f"guard firstmate ctx 告警：{name} ctx {ratio:.0%}"
                    f"（≥预警线 {warn:.0%}）：停止接新切片，"
                    "准备 compact 或交接")
        else:
            return None
        self._update_ctx_alert(pane, kind="firstmate_ctx", line=line, name=name)
        return {"name": name, "pane": pane, "ratio": ratio,
                "role": "firstmate", "action": action}

    def _report_ctx_unresolved(self, unresolved: dict[str, list[str]]) -> None:
        """ctx 解析失败按角色去重记日志（不误报，但必须可见，恢复后复位）。"""
        for role_key, items in unresolved.items():
            fresh = [item for item in items
                     if item.split("（")[0] not in self.ctx_unresolved_logged]
            if not fresh:
                continue
            for item in fresh:
                self.ctx_unresolved_logged.add(item.split("（")[0])
            self.log(f"{role_key} ctx 解析失败（不误报、本轮不可见，恢复后复位）："
                     + "；".join(sorted(fresh)))

    def _working_keys(self, running: list[dict], claude_runs: list[dict]) -> set[str]:
        """FB-057①：working 名单集合（herdr `_blocked_key` + claude runs pid）。

        探针 agent（is_probe_agent）不进集合——S0 A1 并入修法：cwd 在本仓的
        探针结束时不得触发快速叫醒（FB-002 刷屏教训）。
        """
        keys: set[str] = set()
        for agent in running:
            if is_probe_agent(agent):
                continue
            key = self._blocked_key(agent)
            if key:
                keys.add(key)
        for run in claude_runs:
            pid = run.get("pid")
            if pid:
                # 4c⑤：带 role——总舵看到「刚完成待核收」能对应到工位。
                role = str(run.get("role") or "").strip() or "?"
                keys.add(f"claude:{role}:{pid}")
        return keys

    def _excluded(self, agent: dict) -> bool:
        name = str(agent.get("name") or "")
        return name == self.helm or name.startswith("Captain")

    @staticmethod
    def _blocked_key(agent: dict) -> str:
        """blocked 年龄身份：name，缺省 pane_id；两者皆空返回空串（不计数）。"""
        name = str(agent.get("name") or "").strip()
        if name:
            return name
        return str(agent.get("pane_id") or agent.get("pane") or "").strip()

    @staticmethod
    def _blocked_label(agent: dict) -> str:
        return SignalsMixin._blocked_key(agent) or "?"

    def _track_blocked(self, now: float, blocked: list[dict]) -> dict[str, float]:
        """更新 blocked 年龄表；agent 不再 blocked 或消失时清除（含上次叫醒时间）。"""
        active: dict[str, float] = {}
        for agent in blocked:
            key = self._blocked_key(agent)
            if key:
                active[key] = self.blocked_since.get(key, now)
        for key in list(self.blocked_since):
            if key not in active:
                del self.blocked_since[key]
                self.blocked_last_wake.pop(key, None)
                self.blocked_wake_epoch.pop(key, None)
        self.blocked_since.update(active)
        return active

    def _blocked_epochs(self, blocked: list[dict],
                        since_map: dict[str, float]) -> dict[str, str]:
        """T264：blocked episode 重复 epoch（首次观察时间 + 已送达代数）。

        同一次 blocked 期间首次叫醒与每次成功送达后各成一代；guard 重启后
        blocked_since 为新值，同样自然形成新代，不与历史 resolved episode 冲突。
        """
        epochs: dict[str, str] = {}
        for agent in blocked:
            key = self._blocked_key(agent)
            if not key:
                continue
            since = float(since_map.get(key, 0.0) or 0.0)
            count = int(self.blocked_wake_epoch.get(key, 0) or 0)
            epochs[key] = f"{since:.3f}:{count}"
        return epochs

    def _blocked_minutes(self, now: float, agent: dict,
                         since_map: dict[str, float]) -> int:
        key = self._blocked_key(agent)
        since = since_map.get(key, now) if key else now
        return max(0, int((now - since) // 60))

    def _blocked_ages(self, now: float, blocked: list[dict],
                      since_map: dict[str, float]) -> dict[str, int]:
        return {self._blocked_label(agent): self._blocked_minutes(now, agent, since_map)
                for agent in blocked}

    def _blocked_due(self, now: float, blocked: list[dict],
                     repeat_seconds: int) -> tuple[list[dict], bool]:
        """返回（到期叫醒的 agent，是否含重复叫醒）；重复叫醒不受全局冷却压制。"""
        due: list[dict] = []
        repeat_due = False
        for agent in blocked:
            key = self._blocked_key(agent)
            last = self.blocked_last_wake.get(key) if key else None
            if last is None:
                due.append(agent)
            elif now - last >= repeat_seconds:
                due.append(agent)
                repeat_due = True
        return due, repeat_due

    def _approval_log(self, message: str) -> None:
        """检测原因按消息去重，避免每轮为同一 agent 重复写 guard.log。"""
        if message in self.approval_logged:
            return
        self.approval_logged.add(message)
        self.log(message)

    def _detect_stuck(self, agents: list[dict], now: float) -> list[dict]:
        """检测未闭合 permission-ask（awaiting_approval）；失败 fail-soft 返回空。"""
        try:
            if self.stuck_detect is not None:
                items = self.stuck_detect(agents, now)
            elif pending_approvals is None:
                self._approval_log(
                    "审批等待检测器不可用（crew_approvals.py 缺失），跳过检测")
                return []
            else:
                items = pending_approvals(agents, now, log=self._approval_log)
        except Exception as exc:  # noqa: BLE001 - 检测失败不得中断值守
            self.log(f"审批等待检测失败：{type(exc).__name__}: {exc}")
            return []
        return [item for item in items or [] if isinstance(item, dict)]

    @staticmethod
    def _approval_key(entry: dict) -> str:
        agent = str(entry.get("agent") or entry.get("pane") or "?").strip()
        call_id = str(entry.get("call_id") or "?").strip()
        return f"{agent}|{call_id}"

    @staticmethod
    def _approval_label(entry: dict) -> str:
        return str(entry.get("agent") or entry.get("pane") or "?").strip() or "?"

    @staticmethod
    def _approval_age(entry: dict) -> int:
        try:
            return max(0, int(entry.get("age_seconds") or 0))
        except (TypeError, ValueError):
            return 0

    def _track_approvals(self, approvals: list[dict],
                         extra_active: set[str] | None = None) -> None:
        """ask 消失即清除年龄/去重状态（只保留本轮仍存在的 agent+callId）。

        extra_active：被抑制的残留项键（4c①）——并入存活集参与清理，使
        residual_logged 在 ask 消失（settle 补写）后复位、复现为新事件。
        """
        active = {self._approval_key(item) for item in approvals}
        if extra_active:
            active |= extra_active
        for key in list(self.approval_last_wake):
            if key not in active:
                del self.approval_last_wake[key]
        for key in list(self.approval_max_logged):
            if key not in active:
                self.approval_max_logged.discard(key)
        for key in list(self.residual_logged):
            if key not in active:
                self.residual_logged.discard(key)

    @staticmethod
    def _agent_status_index(agents: list[dict]) -> tuple[dict[str, str], dict[str, str]]:
        """herdr agent 状态索引（name / pane_id → 归一化 status）。"""
        by_name: dict[str, str] = {}
        by_pane: dict[str, str] = {}
        for agent in agents or []:
            if not isinstance(agent, dict):
                continue
            status = str(agent.get("agent_status") or "").strip().lower()
            if not status:
                continue
            name = str(agent.get("name") or "").strip()
            if name:
                by_name[name] = status
            pane = str(agent.get("pane_id") or agent.get("pane") or "").strip()
            if pane:
                by_pane[pane] = status
        return by_name, by_pane

    def _suppress_finished_stuck(
        self, agents: list[dict], stuck: list[dict],
    ) -> tuple[list[dict], list[tuple[dict, str]]]:
        """FB-054 ①：agent idle/done 即视为审批结束，从卡住集合移除。

        只作用于 guard 叫醒判定层（S0 B1）：crew_approvals.pending_approvals
        公共返回不动（crew-msg/dispatch 注入前安全检查依赖它）；helm 走
        `_helm_has_pending_ask` 独立路径，不受影响。agent↔entry 匹配失配时
        fail-open 照常保留叫醒（S7，宁可误报不漏报）。
        """
        if not stuck:
            return stuck, []
        by_name, by_pane = self._agent_status_index(agents)
        kept: list[dict] = []
        suppressed: list[tuple[dict, str]] = []
        for entry in stuck:
            name = str(entry.get("agent") or "").strip()
            pane = str(entry.get("pane") or "").strip()
            status = by_name.get(name) if name else None
            if status is None and pane:
                status = by_pane.get(pane)
            if status is None:
                kept.append(entry)
            elif status in ("idle", "done"):
                suppressed.append((entry, status))
            else:
                kept.append(entry)
        return kept, suppressed

    def _log_residual_approvals(self, suppressed: list[tuple[dict, str]]) -> None:
        """S6（4c① keyed 去重）：超龄（>APPROVAL_RESIDUAL_MINUTES）被抑制项记残留日志。

        按 agent|callId keyed 去重（消息含时变年龄，按文本去重永不命中——
        subA 实证 4 轮 4 条）；键随 _track_approvals 的 ask 存活集清理。
        """
        for entry, status in suppressed:
            age = self._approval_age(entry)
            if age < APPROVAL_RESIDUAL_MINUTES * 60:
                continue
            key = (f"{self._approval_label(entry)}|{entry.get('call_id') or '?'}")
            if key in self.residual_logged:
                continue
            self.residual_logged.add(key)
            self.log(
                f"审批残留（已抑制叫醒，agent {status}）："
                f"{self._approval_label(entry)} callId {entry.get('call_id') or '?'}，"
                f"ask 开口 {age // 60} 分钟无 settle——疑日志未写 settle/滚出窗口，"
                "审批数据链缺陷待排查（FB-054）；同键不重复记录")

    def _note_abnormal_call_ids(self, stuck: list[dict]) -> None:
        """B2：callId 非 call_数字 形态只标注不抑制（叫醒判定照常）。"""
        for entry in stuck:
            call_id = str(entry.get("call_id") or "").strip()
            if call_id and not CALL_ID_NORMAL_RE.match(call_id):
                self._approval_log(
                    f"callId 形态异常（{call_id}，非 call_N）："
                    f"{self._approval_label(entry)}——疑审批数据链缺陷，"
                    "叫醒判定照常（FB-054 S0 B2）")

    @staticmethod
    def _call_id_note(entry: dict) -> str:
        call_id = str(entry.get("call_id") or "").strip()
        if call_id and not CALL_ID_NORMAL_RE.match(call_id):
            return f"；callId 形态异常（{call_id}），疑数据链缺陷"
        return ""

    def _approval_due(
        self,
        now: float,
        approvals: list[dict],
        guard_cfg: dict,
    ) -> tuple[list[dict], bool]:
        """返回（到期叫醒项，是否含重复叫醒）；≥max 停止重复并记日志。"""
        wait = guard_cfg["approvalWaitMinutes"] * 60
        repeat = guard_cfg["approvalRepeatMinutes"] * 60
        max_age = guard_cfg["approvalMaxAgeMinutes"] * 60
        due: list[dict] = []
        repeat_due = False
        for entry in approvals:
            age = self._approval_age(entry)
            if age < wait:
                continue
            key = self._approval_key(entry)
            last = self.approval_last_wake.get(key)
            if age >= max_age and last is not None:
                if key not in self.approval_max_logged:
                    self.approval_max_logged.add(key)
                    self.log(
                        f"审批等待超过上限（{guard_cfg['approvalMaxAgeMinutes']} 分钟），"
                        f"停止重复叫醒：{key}（age={age // 60} 分钟）")
                continue
            if last is None:
                due.append(entry)
            elif now - last >= repeat:
                due.append(entry)
                repeat_due = True
        return due, repeat_due

    @staticmethod
    def _stuck_payload(approvals: list[dict]) -> list[dict]:
        payload: list[dict] = []
        for entry in approvals:
            age = SignalsMixin._approval_age(entry)
            payload.append({
                "agent": str(entry.get("agent") or ""),
                "pane": str(entry.get("pane") or ""),
                "callId": str(entry.get("call_id") or ""),
                "tool": str(entry.get("tool") or ""),
                "ageSeconds": age,
                "ageMinutes": age // 60,
                "commandPreview": str(entry.get("command_preview") or ""),
            })
        return payload
