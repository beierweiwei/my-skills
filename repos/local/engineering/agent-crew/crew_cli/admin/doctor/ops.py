"""doctor G：handoff/registry/容量/协作检查。"""

from __future__ import annotations

import json
import os
import subprocess
import time

from ... import dispatch as dispatch_lib
from ...core import capacity as crew_capacity
from ...core import config as crew_config
from ...core import helm_agent_name, herdr_cli
from ...core import identity as crew_identity
from ...core import prompt_adapters as crew_prompt_adapters
from ...core import util as crew_util
from ...core.paths import CrewPathsError, crew_dir
from .common import (
    Result,
    read_text,
)


class OpsChecks:
    def check_ctx_helm(self) -> Result:
        """T253：helm ctx 可观测（唯一来源 statusline ctx 文件，不读屏；读不到
        warn 且不动作；展示 guard.handoff phase 与最近 ctx）。"""
        config = self.config()
        if config is None:
            return Result("ctx.helm", "fail", self._config_error)
        try:
            name = helm_agent_name.resolve_agent_name(self.root, config)
        except Exception as exc:  # noqa: BLE001
            return Result("ctx.helm", "warn", f"总舵 agent 名无法派生：{exc}")
        try:
            agents = herdr_cli.agents()
        except herdr_cli.HerdrError as exc:
            return Result("ctx.helm", "env", f"herdr 不可用：{exc}",
                          next="确认 herdr 可用（HERDR_ENV=1）后重跑 doctor")
        agent = self._resolve_helm_agent(agents, name)
        if agent is None:
            return Result("ctx.helm", "warn", f"总舵 agent 不在 herdr 列表：{name}",
                          next="确认总舵在跑（bash scripts/start-helm.sh）后重跑")
        pane = str(agent.get("pane_id") or agent.get("pane") or "").strip()
        if not pane:
            return Result("ctx.helm", "warn", f"总舵 agent 缺 pane_id：{name}",
                          next="herdr agent list 核实后重跑")
        crew = self.crew()
        if crew is None:
            return Result("ctx.helm", "warn", "总舵 ctx 不可观测：crew 目录缺失",
                          next="确认项目 .crew/runtime 存在后重跑 doctor")
        session = str((agent.get("agent_session") or {}).get("value") or "")
        adapter = crew_prompt_adapters.adapter_for(
            name, crew_dir=crew, agents=agents,
            runtime=str(agent.get("agent") or ""))
        ctx_k, reason, _last_text = adapter.read_ctx(
            name, crew_dir=crew, pane=pane, cwd=str(agent.get("cwd") or ""),
            session=session, now=time.time())
        ctx_source = "statusline 文件"
        if ctx_k is None:
            return Result("ctx.helm", "warn",
                          f"总舵 ctx 不可观测（{pane}）："
                          f"{reason or 'statusline 文件不可用'}",
                          evidence={"pane": pane},
                          next="确认 statusline 正在写 .crew/runtime/ctx/<session>.json"
                               "（缺文件/过期/schema 非法均为未知）；重跑 doctor；"
                               "ctx 只读文件源，不读屏")
        detail = f"总舵 ctx 可观测：{ctx_k / 10:.0f}%（{pane}；{ctx_source}）"
        phase = self._guard_handoff().get("phase", "")
        if phase:
            detail += (f"；guard.handoff phase={phase}"
                       f"（最近 ctx {ctx_k / 10:.0f}%）")
        summary = self._ctxalert_summary()
        if summary:
            detail += f"；{summary}"
        return Result("ctx.helm", "pass", detail)

    def _ctxalert_summary(self) -> str:  # noqa: C901, PLR0912
        """T117：ctx 告警可见性（新鲜/过期条数）；无告警返回空串。

        过期条目不改变 doctor 状态（guard 会归档），只做展示。
        """
        crew = self.crew()
        if crew is None:
            return ""
        path = crew / "guard.ctxalert.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return ""
        except (OSError, ValueError):
            return "ctx 告警文件损坏（已忽略）"
        items = raw.get("alerts") if isinstance(raw, dict) else None
        if not isinstance(items, dict):
            return "ctx 告警文件结构非法（已忽略）"
        now = time.time()
        fresh = expired = 0
        for value in items.values():
            if not isinstance(value, dict):
                continue
            # v2：{pane: {kind: entry}}；v1：{pane: entry}
            if "kind" not in value and all(
                    isinstance(item, dict) for item in value.values()):
                entries = list(value.values())
            else:
                entries = [value]
            for entry in entries:
                epoch = entry.get("generated_epoch")
                if not isinstance(epoch, (int, float)):
                    epoch = crew_util.parse_iso_epoch(entry.get("generated_at"))
                if epoch is not None and now - float(epoch) <= 7200:
                    fresh += 1
                else:
                    expired += 1
        if not fresh and not expired:
            return ""
        parts: list[str] = []
        if fresh:
            parts.append(f"{fresh} 条新鲜")
        if expired:
            parts.append(f"{expired} 条过期（待归档）")
        return "ctx 告警 " + "/".join(parts)

    def _guard_handoff(self) -> dict[str, str]:
        """T114：guard.handoff 现状（phase/最近 ctx 供检查展示；缺/坏返回空）。"""
        crew = self.crew()
        if crew is None:
            return {}
        try:
            text = (crew / "guard.handoff").read_text(encoding="utf-8")
        except OSError:
            return {}
        return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)

    def _resolve_helm_agent(self, agents: list[dict], name: str) -> dict | None:
        """精确名 → dispatch registry 最近 role=helm → 配置名 + '-N' 漂移名。"""
        exact = next((item for item in agents
                      if str(item.get("name") or "") == name), None)
        if exact is not None:
            return exact
        crew = self.crew()
        if crew is not None:
            try:
                registry = json.loads(
                    (crew / "dispatch-agents.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                registry = {}
            entries = [
                (str(info.get("startedAt") or ""), str(entry_name))
                for entry_name, info in (registry or {}).items()
                if isinstance(info, dict) and info.get("role") == "helm"]
            for _started, entry_name in sorted(entries, reverse=True):
                found = next((item for item in agents
                              if str(item.get("name") or "") == entry_name), None)
                if found is not None:
                    return found
        drift = [item for item in agents
                 if str(item.get("name") or "").startswith(name + "-")]
        return drift[0] if len(drift) == 1 else None

    @staticmethod
    def _guard_start_command() -> str:
        # 2.2.34/14：零参数即可长驻（helm 读配置 helm.agentName，间隔默认 120s）。
        return "python3 scripts/crew-guard.py"

    def check_registry_runtime(self) -> Result:
        """registry 记录 runtime 与当前配置（agents.roles > default）不符 → warn。

        只读、不删除记录；未配置 backend 的角色跳过。抽样最多 5 条。
        """
        config = self.config() or {}
        try:
            registry = dispatch_lib.load_registry(self.root)
        except Exception as exc:  # noqa: BLE001 - registry 不可读按 env 跳过
            return Result("registry.runtime", "env",
                          f"registry 不可读，无法比对：{type(exc).__name__}: {exc}")
        mismatches: list[str] = []
        checked = 0
        for name, info in sorted(registry.items()):
            if not isinstance(info, dict):
                continue
            role = str(info.get("role") or "")
            if not role:
                continue
            expected, source = dispatch_lib.resolve_runtime_from_config(config, role)
            if not expected:
                continue
            checked += 1
            actual = dispatch_lib.effective_runtime(info) or str(info.get("runtime") or "")
            if actual != expected:
                mismatches.append(f"{name}({actual or '?'}≠{expected}/{source})")
        if mismatches:
            sample = "；".join(mismatches[:5])
            return Result(
                "registry.runtime", "warn",
                f"{len(mismatches)}/{checked} 条 registry 记录 runtime 与配置不符：{sample}"
                + ("…" if len(mismatches) > 5 else ""),
                next="人工确认后重新 dispatch start 或清理旧记录（不自动删除）；"
                     "本检查只读")
        return Result("registry.runtime", "pass",
                      f"{checked} 条 registry 记录 runtime 与配置一致"
                      f"（共 {len(registry)} 条，未配置 backend 的角色跳过）")

    def check_handoff_registry(self) -> Result:  # noqa: C901
        """T204-D：guard.handoff（phase=done）与 registry 最新 helm 一致性。"""
        crew = self.crew()
        if crew is None:
            return Result("handoff.registry", "env", self._crew_error)
        handoff_text = read_text(crew / "guard.handoff")
        if handoff_text is None:
            return Result("handoff.registry", "skip", "无 guard.handoff（未交接）")
        fields: dict[str, str] = {}
        for line in handoff_text.splitlines():
            key, sep, value = line.partition("=")
            if sep:
                fields[key.strip()] = value.strip()
        phase = fields.get("phase") or ""
        if phase != "done":
            return Result("handoff.registry", "pass",
                          f"handoff phase={phase or '—'}（交接进行中/未完成，不比较）")
        handoff_new = fields.get("new") or ""
        registry_text = read_text(crew / "dispatch-agents.json")
        if registry_text is None:
            return Result("handoff.registry", "skip", "无 dispatch 注册表")
        try:
            registry = json.loads(registry_text)
        except ValueError:
            return Result("handoff.registry", "warn",
                          "dispatch 注册表 JSON 无法解析")
        if not isinstance(registry, dict):
            return Result("handoff.registry", "warn", "dispatch 注册表格式非法")
        helm, note = crew_identity.pick_registry_helm(registry)
        if helm is None:
            return Result("handoff.registry", "skip",
                          f"registry 无唯一最新 helm：{note}")
        if helm.name == handoff_new:
            return Result("handoff.registry", "pass",
                          f"handoff.new={handoff_new} 与 registry 一致")
        return Result(
            "handoff.registry", "warn",
            f"handoff.new={handoff_new or '(空)'} 与 registry 最新 "
            f"helm={helm.name} 不一致",
            evidence={"handoff_new": handoff_new, "registry_helm": helm.name},
            next="guard 下一轮巡检会自愈；可先 "
                 "`python3 scripts/crew-reaper.py --json` 核对两源")

    def check_runtime_capacity(self) -> Result:
        """运行时工位容量（2.2.31 工单 08 建议 2）：>warn=warn、>hard=fail。

        与 dispatch capacity / crew-preflight / crew-guard 同口径计数
        （crew_capacity.count_crew_agents，含总舵/白名单/外部项目排除）；
        herdr 不可用为 env（不影响其余项）；next 给必须关闭清单与出路。
        """
        try:
            proc = subprocess.run(
                ["herdr", "agent", "list"], text=True, capture_output=True,  # noqa: S607
                check=False, timeout=15,
                env={**os.environ, "HERDR_ENV": "1"})
        except (OSError, subprocess.SubprocessError) as exc:
            return Result("runtime.capacity", "env", f"herdr 不可用：{exc}",
                          next="确认 herdr 已安装且可用（HERDR_ENV=1）；"
                               "本项跳过不影响其余检查")
        if proc.returncode != 0:
            return Result("runtime.capacity", "env",
                          f"herdr agent list 退出码 {proc.returncode}",
                          next="确认 herdr 运行时可用；本项跳过不影响其余检查")
        try:
            payload = json.loads(proc.stdout)
        except ValueError:
            return Result("runtime.capacity", "env", "herdr agent list 输出非 JSON",
                          next="确认 herdr 版本与输出；本项跳过不影响其余检查")
        result = payload.get("result") if isinstance(payload, dict) else None
        agents = (result.get("agents") if isinstance(result, dict)
                  else payload.get("agents") if isinstance(payload, dict) else payload)
        config = self.config() or {}
        helm = config.get("helm") if isinstance(config, dict) else None
        helm_name = str((helm or {}).get("agentName") or "").strip()
        cap = crew_capacity.count_crew_agents(
            agents if isinstance(agents, list) else [], self.root, helm_name)
        cfg = crew_capacity.load_capacity_config(self.root)
        total = cap["total"]
        names = ", ".join(cap["names"]) or "（无）"
        listing = "\n".join(f"- {name}" for name in cap["names"][:20])
        if total > cfg["hard"]:
            return Result(
                "runtime.capacity", "fail",
                f"crew 工位 {total} > hard={cfg['hard']}（warn={cfg['warn']}）：{names}",
                evidence={"total": total, "names": cap["names"]},
                next="必须关闭清单（working/blocked 先人工处置）：\n" + listing
                     + "\n逐个 `python3 scripts/dispatch.py close <agent>`；"
                       "人工评估后可 `dispatch start --force`（留痕）；"
                       "单项复查 `doctor --only runtime.capacity`")
        if total > cfg["warn"]:
            return Result(
                "runtime.capacity", "warn",
                f"crew 工位 {total} 超 warn={cfg['warn']}（hard={cfg['hard']}）：{names}",
                evidence={"total": total, "names": cap["names"]},
                next="建议关闭空闲工位：`python3 scripts/dispatch.py close <agent>`"
                     "（working/blocked 先人工处置；guard 会对 >hard 强制回收）")
        return Result("runtime.capacity", "pass",
                      f"crew 工位 {total}（warn={cfg['warn']} hard={cfg['hard']}）",
                      evidence={"total": total})

    def check_runtime_worktree(self) -> Result:
        rc, stdout, _ = self._run_cli(["git", "-C", str(self.root), "status", "--porcelain"])
        if rc != 0:
            return Result("runtime.worktree", "warn", "非 git 项目，跳过工作区检查")
        dirty = [line for line in stdout.splitlines() if line.strip()]
        if dirty:
            return Result("runtime.worktree", "fail",
                          f"工作区不干净（{len(dirty)} 项）；升级/迁移前先清理",
                          evidence={"status": dirty[:20]})
        return Result("runtime.worktree", "pass", "工作区干净")

    def check_claim_coverage(self) -> Result:
        """T98/FB-069：改动路径无对应占用 → 非阻断 warn（可配置关闭）。

        口径（helm 代决，覆盖 T85「任一记录=已声明」）：改动路径必须有对应
        占用键才算已声明；`.planning/**` 与派生看板等编排自写路径不计入。
        检测逻辑与 preflight 共用 `crew_util.claim_coverage`，避免两处漂移。
        """
        config = self.config() or {}
        policy = config.get("occupancy")
        if isinstance(policy, dict) and policy.get("warnUnclaimed") is False:
            return Result("claim.coverage", "skip", "已配置关闭（occupancy.warnUnclaimed=false）")
        try:
            crew = crew_dir(self.root)
        except CrewPathsError:
            crew = None
        coverage = crew_util.claim_coverage(
            self.root, crew, exempt=crew_config.claim_exempt_paths(self.root))
        status = coverage["status"]
        changed = coverage["changed"]
        if status == "skip":
            return Result("claim.coverage", "skip", "非 git 项目，跳过占用检查")
        if status == "clean":
            return Result("claim.coverage", "pass",
                          f"{coverage['reason']}，无需占用声明")
        held = coverage["held"]
        if status == "claimed":
            return Result("claim.coverage", "pass",
                          f"工作区 {len(changed)} 项改动均有占用记录"
                          f"（占用记录 {len(held)} 条）")
        uncovered = coverage["uncovered"]
        sample = " ".join(uncovered[:3])
        return Result(
            "claim.coverage", "warn",
            f"工作区 {len(changed)} 项改动，未覆盖 {len(uncovered)} 项无占用记录",
            evidence={"changed": uncovered[:20]},
            next=("写前在对应仓库用 python3 scripts/crew-ticket.py claim "
                  f"--owner <工位> {sample} 声明；写后 release 释放；可在配置设 "
                  "occupancy.warnUnclaimed=false 关闭"),
        )
