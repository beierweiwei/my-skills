"""Guard 值守 mixin：handoff 职责（自 crew-guard 迁入）。"""

from __future__ import annotations

import json
import time

from ..core import helm_agent_name
from ..core import util as crew_util
from . import handoff_model as crew_handoff
from .config import (
    fit_helm_name,
    helm_name_base,
    load_config,
    parse_helm_seq,
)
from .constants import (
    HANDOFF_CREATE_FAILURE_STEPS,
    HANDOFF_MAX_RETRIES,
    HELM_NAME_SEQ_FILE,
    HERDR_AGENT_NAME_RE,
    ROTATE_KEEP,
    utc_now,
)
from .helpers import handoff_start_args
from .runtime import (
    atomic_write_text,
    run_plan_status_args,
)


class HandoffMixin:
    def _write_handoff(self, **updates: object) -> None:
        fields = self._read_handoff()
        fields.update({key: str(value).replace("\n", " ") for key, value in updates.items()})
        order = ("phase", "old", "oldPane", "oldTab", "tabCheck", "new", "newPane",
                 "newTab", "reclaim", "time", "reason", "result", "error",
                 "successorWasWorking", "doneAt")
        lines = [f"{key}={fields[key]}" for key in order if key in fields]
        lines.extend(f"{key}={value}" for key, value in fields.items() if key not in order)
        atomic_write_text(self.crew_dir / "guard.handoff", "\n".join(lines) + "\n")

    def _notify_handoff(self, title: str, body: str) -> None:
        try:
            self.notify(title, body)
        except Exception as exc:  # noqa: BLE001 - 通知失败不影响值守
            self.log(f"guard 交接通知失败：{exc}")

    def _handoff_fail(self, step: str, detail: str, base: dict[str, str]) -> dict:
        error = f"{step}: {detail}".strip()
        fields = dict(base)
        fields.setdefault("time", utc_now())
        self._write_handoff(**fields, phase="done", result="failed", error=error,
                            doneAt=utc_now())
        old = str(base.get("old") or self.helm)
        body = f"{old} 自动交接失败（{step}），旧舵未关闭；请 Captain 人工接手。\n{detail}"
        resources = [
            f"{label} {base[key]}"
            for key, label in (("newPane", "pane"), ("newTab", "tab"))
            if base.get(key)
        ]
        if resources:
            if step in HANDOFF_CREATE_FAILURE_STEPS:
                body += (f"\n已创建资源：{'，'.join(resources)}；"
                         "请人工确认后清理（crew dispatch pane close / tab close）。")
            else:
                body += (f"\n继任资源：{'，'.join(resources)}；"
                         "请保留，人工确认后处置（不要当作孤儿资源）。")
        self._notify_handoff("guard 交接失败", body)
        self.log(f"交接失败（{step}）：{detail}")
        return {"action": "failed", "reason": f"交接失败：{error}", "error": error}

    def _find_agent(self, agents: list[dict], name: str) -> dict | None:
        return next(
            (agent for agent in agents if str(agent.get("name") or "") == name),
            None,
        )

    def _agent_pane(self, agent: dict | None) -> str:
        if not isinstance(agent, dict):
            return ""
        for key in ("pane_id", "pane"):
            value = agent.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    @staticmethod
    def _agent_cwd(agent: dict | None) -> str:
        """agent 工作目录（statusline ctx 文件的 cwd 兜底匹配用）。"""
        return crew_util.agent_ctx_keys(agent)[1]

    @staticmethod
    def _agent_session(agent: dict | None) -> str:
        """agent 会话 id（herdr `agent_session.value`，ctx 文件最可靠匹配键）。"""
        return crew_util.agent_ctx_keys(agent)[2]

    def _dispatch_registry(self) -> dict:
        try:
            data = json.loads(
                (self.crew_dir / "dispatch-agents.json").read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _registry_pane(info: object) -> str:
        if not isinstance(info, dict):
            return ""
        for key in ("pane", "pane_id"):
            value = info.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    def _resolve_helm_pane(self, agents: list[dict], *,  # noqa: C901, PLR0912
                           log: bool = True) -> tuple[str, str] | None:
        """总舵 pane 解析：agent name → dispatch registry（按名/最近 helm 条目反查）。

        名字漂移时以 registry pane 在 agent list 中的实际名字为准；解析不到
        返回 None（fail-safe：本轮不动作、不误交接）。`log=False` 供在场判定
        静默复用（2.2.34/14：_track_helm_missing 不重复写「ctx 检查跳过」）。
        """
        agent = self._find_agent(agents, self.helm)
        pane = self._agent_pane(agent)
        if pane:
            return pane, self.helm

        registry = self._dispatch_registry()
        candidates: list[tuple[str, str]] = []
        direct_info = registry.get(self.helm)
        if isinstance(direct_info, dict) and direct_info.get("role") == "helm":
            direct = self._registry_pane(direct_info)
            if direct:
                candidates.append((self.helm, direct))
        helm_entries = []
        for name, info in registry.items():
            if not isinstance(info, dict) or info.get("role") != "helm":
                continue
            entry_pane = self._registry_pane(info)
            if entry_pane:
                helm_entries.append(
                    (str(info.get("startedAt") or ""), str(name), entry_pane))
        for _, name, entry_pane in sorted(helm_entries, reverse=True):
            if all(entry_pane != pane for _, pane in candidates):
                candidates.append((name, entry_pane))

        for name, entry_pane in candidates:
            actual = next(
                (item for item in agents if self._agent_pane(item) == entry_pane),
                None,
            )
            if actual is None:
                continue
            actual_name = str(actual.get("name") or "").strip() or name
            if actual_name != name and not actual_name.startswith(self.helm):
                if log:
                    self.log(
                        f"registry 反查关系不可解释：条目 {name} 指向 pane {entry_pane}，"
                        f"实际 agent {actual_name}；fail-safe 不动作"
                    )
                continue
            if actual_name != self.helm and log:
                self.log(
                    f"helm 名漂移：guard 记录 {self.helm}，实际 agent "
                    f"{actual_name}（pane {entry_pane}，来源 dispatch registry）"
                )
            return entry_pane, actual_name
        if log:
            self.log(
                f"ctx 检查跳过：未找到总舵 agent {self.helm}"
                "（dispatch registry 未解析到可用 pane）"
            )
        return None

    def _read_helm_name_seq(self) -> int:
        """T230：读持久序号；缺失/损坏时从现役 `-r<seq>` 兼容解析。"""
        path = self.crew_dir / HELM_NAME_SEQ_FILE
        try:
            return max(0, int(path.read_text(encoding="utf-8").strip()))
        except (OSError, ValueError):
            return parse_helm_seq(self.helm)

    def _write_helm_name_seq(self, seq: int) -> None:
        try:
            crew_util.atomic_write_text(
                self.crew_dir / HELM_NAME_SEQ_FILE, f"{seq}\n")
        except OSError as exc:
            self.log(f"helm 命名序号写入失败：{type(exc).__name__}: {exc}")

    def _successor_name(self, agents: list[dict]) -> str:
        """T230：扁平递增命名 `helm-<slug>-r<seq>`；seq 持久化并校验 herdr 约束。

        先按配置 projectName（无则剥离旧代名尾部代际段）取基准名，再递增序号并
        避开 agent/registry 现有名。生成结果必须匹配 `[a-z][a-z0-9_-]{0,31}`。
        """
        names = {str(agent.get("name") or "") for agent in agents}
        names.add(self.helm)
        try:
            registry = json.loads(
                (self.crew_dir / "dispatch-agents.json").read_text(encoding="utf-8")
            )
            if isinstance(registry, dict):
                names.update(str(name) for name in registry)
        except (OSError, ValueError):
            pass
        project_name = ""
        try:
            project_name = str(
                helm_agent_name.load_config(self.root).get("projectName") or "")
        except (OSError, ValueError):
            pass
        base = helm_name_base(self.helm, project_name)
        seq = self._read_helm_name_seq()
        for _ in range(1000):
            seq += 1
            candidate = fit_helm_name(base, seq)
            if (candidate not in names
                    and HERDR_AGENT_NAME_RE.match(candidate)):
                break
        else:
            # 极端撞名：退回最短合法名，仍保持扁平递增。
            seq += 1
            while f"helm-r{seq}" in names:
                seq += 1
            candidate = fit_helm_name("helm", seq)
        self._write_helm_name_seq(seq)
        self.log(
            f"继任命名：{self.helm} → {candidate}"
            f"（base={base}，seq={seq}，长度={len(candidate)}）")
        return candidate

    @staticmethod
    def _extract_id(output: str, keys: tuple[str, ...]) -> str:  # noqa: C901
        try:
            data = json.loads(output)
        except ValueError:
            return ""

        def walk(value: object) -> str:
            if isinstance(value, dict):
                for key in keys:
                    item = value.get(key)
                    if isinstance(item, str) and ":" in item:
                        return item
                for item in value.values():
                    found = walk(item)
                    if found:
                        return found
            elif isinstance(value, list):
                for item in value:
                    found = walk(item)
                    if found:
                        return found
            return ""

        return walk(data)

    @staticmethod
    def _extract_pane(output: str) -> str:
        return HandoffMixin._extract_id(output, ("pane_id", "pane"))

    @staticmethod
    def _extract_tab(output: str) -> str:
        return HandoffMixin._extract_id(output, ("tab_id", "tab"))

    def _rotate_progress_before_handoff(self) -> None:
        """交接前 progress 归档（`--rotate --apply --keep ROTATE_KEEP`）：
        成功记日志；失败/异常只告警，不阻断交接、不回落 split。"""
        try:
            if self.run_rotate is not None:
                code, output = self.run_rotate(self.root)
            else:
                code, output = run_plan_status_args(
                    self.root,
                    ["--rotate", "--apply", "--keep", str(ROTATE_KEEP)],
                )
        except Exception as exc:  # noqa: BLE001 - 归档失败不得中断交接
            self.log(f"交接前 progress rotate 异常：{type(exc).__name__}: {exc}（继续交接）")
            return
        detail = " / ".join(line.strip() for line in output.splitlines() if line.strip())
        if code == 0:
            if "无需轮转" in output:
                self.log(f"交接前 progress 无需轮转（零写入）：{detail or 'ok'}")
            else:
                self.log(f"交接前 progress 已归档（rotate --apply --keep {ROTATE_KEEP}）："
                         f"{detail or 'ok'}")
        else:
            self.log(f"交接前 progress rotate 失败（退出码 {code}，继续交接）：{detail}")

    def _ensure_handoff_tab_single_pane(self, new_tab: str, new_pane: str) -> None:
        """FB-038：`tab create` 后校验新 tab pane 数=1，多出的空 pane 关闭。

        只关「非 new_pane、无 agent 字段、状态非 working/blocked」的明确空 pane；
        pane list 取数/解析失败、多余 pane 非空或关闭失败一律只记 guard.log 告警，
        不中断交接（fail-safe：宁可留告警，不误杀）。
        """
        try:
            panes = self.list_panes()
        except Exception as exc:  # noqa: BLE001 - 校验失败不得中断交接
            self.log(f"交接 tab pane 数校验失败：{type(exc).__name__}: {exc}"
                     f"（继续交接，请人工核查 tab {new_tab}）")
            return
        tab_panes = [
            pane for pane in panes
            if isinstance(pane, dict) and str(pane.get("tab_id") or "") == new_tab
        ]
        if not tab_panes:
            self.log(f"交接 tab pane 数校验：pane list 未返回 tab {new_tab} 的 pane"
                     "（继续交接，请人工核查）")
            return
        pane_ids_in_tab = {str(pane.get("pane_id") or "") for pane in tab_panes}
        if new_pane not in pane_ids_in_tab:
            # 返回的 new_pane 与 pane list 对不上（解析漂移）：无法判断哪个是继任 pane，
            # 一律不关闭，避免误杀唯一 pane。
            self.log(f"交接 tab pane 数校验：pane list 未包含新 pane {new_pane}"
                     f"（tab {new_tab}），仅告警不关闭（继续交接，请人工核查）")
            return
        extras = [
            pane for pane in tab_panes
            if str(pane.get("pane_id") or "") != new_pane
        ]
        if not extras:
            return
        for pane in extras:
            pane_id = str(pane.get("pane_id") or "?")
            status = str(pane.get("agent_status") or "")
            if pane.get("agent") or status in ("working", "blocked"):
                self.log(f"交接 tab 多余 pane {pane_id} 非空或 {status or '有 agent'}，"
                         f"未关闭（请人工核查 tab {new_tab}）")
                continue
            code, output, error = self.dispatch(
                self.root, ["pane", "close", "--pane", pane_id,
                "--caller", "guard"]
            )
            if code == 0:
                self.log(f"交接 tab 多余 pane 已关闭：{pane_id}（tab {new_tab}）")
            else:
                detail = (error or output).strip().splitlines()
                reason = detail[0] if detail else f"退出码 {code}"
                self.log(f"交接 tab 多余 pane {pane_id} 关闭失败（退出码 {code}）：{reason}"
                         f"（继续交接，请人工核查 tab {new_tab}）")

    def _handoff_init(self, agents: list[dict], ctx_k: float,
                      old_pane: str,
                      retry: int = 0) -> tuple[dict | None, dict | None]:
        if self.handoff_attempted:
            return None, {"action": "wait", "reason": "交接已尝试，等待继任首报"}
        self.handoff_attempted = True
        self.handoff_failed_noted = False
        self.handoff_wait_rounds = 0
        self.handoff_close_rounds = 0
        self.handoff_wait_note = ""
        self.handoff_idle_rounds = 0
        self.handoff_idle_notified = False
        if retry:
            self.log(
                f"上次交接失败后按 config helm 恢复自动交接"
                f"（重试 {retry}/{HANDOFF_MAX_RETRIES}）"
            )
        pct = ctx_k / 1000.0
        helm_cfg = load_config(self.root)["helm"]
        reason = f"ctx {ctx_k:g}k/1M ≥ {helm_cfg['ctxHandoff']:.0%} 交接阈值"
        old_agent = self._find_agent(agents, self.helm)
        old_tab = str(old_agent.get("tab_id") or "") if old_agent else ""
        workspace = str(old_agent.get("workspace_id") or "") if old_agent else ""
        if not workspace and ":" in old_pane:
            workspace = old_pane.split(":", 1)[0]
        started_at = utc_now()
        base = {
            "old": self.helm,
            "oldPane": old_pane,
            "oldTab": old_tab,
            # P1-1：time 会被后续失败重写为失败时刻，自愈基准固定用 startedAt。
            "startedAt": started_at,
            "time": started_at,
            "reason": reason,
            # 每次新交接重置；failed 后重试时保留递增计数（FB-104）。
            "retry": str(retry),
        }
        if not workspace:
            return None, self._handoff_fail(
                "tab create",
                "无法确定 workspace（agent 无 workspace_id 且旧 pane 无冒号前缀）",
                base,
            )
        return {
            "base": base,
            "workspace": workspace,
            "successor": self._successor_name(agents),
            "tab_label": helm_cfg["tabLabel"],
            "reason": reason,
            "ctx_k": ctx_k,
            "pct": pct,
        }, None

    def _handoff_create_tab(self, ctx: dict) -> tuple[str, str, dict | None]:
        base = ctx["base"]
        # 交接前置：先归档 progress（失败只告警），再做任何 tab/pane 变更。
        self._rotate_progress_before_handoff()
        code, output, error = self.dispatch(
            self.root,
            ["tab", "create", "--workspace", ctx["workspace"], "--cwd", str(self.root),
             "--label", ctx["tab_label"], "--no-focus"],
        )
        if code != 0:
            return "", "", self._handoff_fail("tab create", error or output, base)
        new_pane = self._extract_pane(output)
        new_tab = self._extract_tab(output)
        base.update({"new": ctx["successor"], "newPane": new_pane, "newTab": new_tab})
        if not new_pane:
            return "", "", self._handoff_fail(
                "tab create", f"未返回 pane：{output.strip()}", base)
        if not new_tab:
            return "", "", self._handoff_fail(
                "tab create", f"未返回 tab：{output.strip()}", base)

        # FB-038：tab create 后确认新 tab 只有一个 pane（多出空 pane 关闭，失败只告警）。
        self._ensure_handoff_tab_single_pane(new_tab, new_pane)
        return new_pane, new_tab, None

    def _handoff_start_successor(self, ctx: dict, new_pane: str) -> dict | None:
        runtime = self._helm_runtime()
        start_args = handoff_start_args(runtime, new_pane, ctx["successor"])
        code, output, error = self.dispatch(self.root, start_args)
        if code != 0:
            return self._handoff_fail("dispatch start", error or output, ctx["base"])
        return None

    def _handoff_send_brief(self, ctx: dict) -> dict | None:
        base = ctx["base"]
        message = (
            f"交接接手：原总舵 {self.helm} 的 ctx 已达 "
            f"{ctx['ctx_k']:g}k/1M（{ctx['pct']:.0%}）。\n"
            "口径：ctxWarn/ctxHandoff（默认 55%/60%）是极端兜底，换舵按工作单元/主题轮换；\n"
            "该做什么：按下列入口接手，无需翻源码确认阈值；\n"
            "首报前 ≤2 命令：`crew handoff read --json --strict`"
            "（读快照 .planning/<flow>/handoff-state.md；>1 活跃流同批读 portfolio + ≤2 快照，"
            "单流不读 portfolio）；仅当快照缺 pending_receipts 时读指定回执前 ≤3 条。"
            "快照是唯一交接状态源。\n"
            "禁翻进度文件/看板（progress/看板给 Captain，"
            "状态查询走 crew ops / crew plan status --brief）；"
            "禁整读 task_plan/feedback/findings/历史流 plan/共识；"
            "单文件 >20KB 禁 Read；Next Step 取快照字段。\n"
            "读取预算（硬）：单流 ≤8.5KB、多流 ≤9.5KB、输出 ≤1KB；累计 >64KB 停手收口；"
            "首报前 ≤2 命令且不派新活。\n"
            "首报后最小读取（硬）：直接按快照行动；禁全量勘探——禁读技能源码/references/cheatsheet/脚本实现、禁 `crew --help`/子命令 help 探索、禁全量 grep inbox/dispatch-ledger/plan、禁 `git show`/diff 历史、禁重复 cat 快照/handoff.md、禁 `herdr agent list|pane list|tab list|agent read` 全量；"  # noqa: E501
            "补查只用 `crew ops handoff status --json`/`crew plan status --brief`/`grep -n`+Read ≤2KB；首轮新增读取 ≤24KB，超限先按快照行动；herdr 仅排障证据：crew 查询无法判定且有明确目标时定向只读单 pane（`herdr agent read <pane> --lines N` 小窗），日常/交接后不读 herdr。\n"  # noqa: E501
            "degraded 白名单 ≤8KB（guard.handoff/Next Step/process-index/回执/ctx），命令 ≤3；"
            "连续 2 次接班仍无效 fail-closed：停止派活并报 Captain 重生成快照。\n"
            "完成接手首报：只回「已收工单/无」+ handoff_read_bytes=<n>"
            "（取命令 1 实际字节，不自报）；首报后 guard 会确认并关闭旧舵 pane 与旧 tab。"
        )
        # 2.2.32/T76/B3：交接 prompt 走文件（dispatch --message 只收文件路径，
        # 内联文本被拒；先落 <crew>/handoff-message-<ts>.md 再传 --message-file）。
        message_file = self.crew_dir / f"handoff-message-{int(time.time())}.md"
        try:
            message_file.write_text(message, encoding="utf-8")
        except OSError as exc:
            return self._handoff_fail(
                "handoff message file", f"写入失败：{exc}", base)
        # T230：brief 路径写回 handoff，交接证据可直接读取。
        base["briefFile"] = str(message_file)
        # T240：T235 派单分类要求执行派单带 key；dedupe-key 按本次换舵稳定唯一，
        # --replay 保证重试/自愈重发同文不被幂等 skip 静默吞掉（brief 必须送达）。
        old = str(base.get("old") or self.helm)
        dedupe_key = f"handoff:{old}->{ctx['successor']}"
        code, output, error = self.dispatch(
            self.root, ["prompt", "--agent", ctx["successor"],
                        "--message-file", str(message_file),
                        "--dedupe-key", dedupe_key, "--replay"]
        )
        if code != 0:
            return self._handoff_fail("dispatch prompt", error or output, base)
        return None

    def _sync_helm_agent_name(self, successor: str) -> str:
        """T102：把配置 helm.agentName 同步为继任名；返回需附在通知里的失败说明。"""
        try:
            changed = helm_agent_name.write_agent_name(self.root, successor)
        except Exception as exc:  # noqa: BLE001 - 配置写失败不阻断交接
            self.log(f"helm.agentName 更新失败：{type(exc).__name__}: {exc}")
            return f"；helm.agentName 未更新（{type(exc).__name__}: {exc}）"
        if changed:
            self.log(f"helm.agentName 已更新为 {successor}")
        return ""

    def _handoff_finish(self, ctx: dict, new_pane: str, new_tab: str) -> dict:
        base = ctx["base"]
        # 新一轮交接：清掉上一轮 handoff 的校验/回收标记，避免误抑制本轮残留回收。
        self._write_handoff(
            **base, phase="started", result="ok", successorWasWorking="0",
            tabCheck="", reclaim="", error="", recoveredAt="",
            recoveredFrom="", reset="", firstReportAt="", firstReportSec="",
        )
        name_note = self._sync_helm_agent_name(ctx["successor"])
        self._notify_handoff(
            "guard 交接",
            f"交接已启动：继任总舵 {ctx['successor']}（pane {new_pane}，tab {new_tab}），"
            f"旧舵 {self.helm} 待首报后关闭；请 Captain 知悉{name_note}。",
        )
        self.log(f"交接已启动：{self.helm} → {ctx['successor']}（pane {new_pane}，tab {new_tab}）")
        return {"action": "started", "reason": ctx["reason"], "new": ctx["successor"],
                "newPane": new_pane, "newTab": new_tab}

    def _start_handoff(self, agents: list[dict], ctx_k: float, old_pane: str,
                       retry: int = 0) -> dict:
        # CTX-HANDOFF S1：交接前生成快照（失败只告警，不阻断既有交接）。
        try:
            snap = crew_handoff.write_all(self.root)
            if not snap.get("ok"):
                self.log(f"交接快照生成失败：{snap.get('error') or snap.get('errors')}")
        except Exception as exc:  # noqa: BLE001 - 快照非交接前置硬门
            self.log(f"交接快照生成异常：{type(exc).__name__}: {exc}")
        ctx, early = self._handoff_init(agents, ctx_k, old_pane, retry=retry)
        if early is not None:
            return early
        new_pane, new_tab, early = self._handoff_create_tab(ctx)
        if early is not None:
            return early
        early = self._handoff_start_successor(ctx, new_pane)
        if early is not None:
            return early
        early = self._handoff_send_brief(ctx)
        if early is not None:
            return early
        return self._handoff_finish(ctx, new_pane, new_tab)
