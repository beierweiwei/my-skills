"""doctor F：运行时工位/值守检查。"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from ... import dispatch as dispatch_lib
from ...core import config as crew_config
from ...core import gitops as crew_gitops
from ...core import helm_agent_name, herdr_cli
from ...core import identity as crew_identity
from ...core import paths as crew_paths
from ...core import taskclass as crew_taskclass
from ...core.paths import CrewPathsError, crew_dir
from .common import (
    CORE_IDS,
    RUNTIME_DIRECT_PATTERNS,
    Result,
    _lock_text_pid,
    _pid_alive,
    read_text,
)


class RuntimeChecks:
    def _runtime_direct_files(self) -> list[Path]:
        files: list[Path] = []
        agents = self.root / "AGENTS.md"
        if agents.is_file():
            files.append(agents)
        for rel in ("docs/orchestration", "docs/crew"):
            base = self.root / rel
            if base.is_dir():
                files.extend(sorted(path for path in base.rglob("*.md") if path.is_file()))
        files.extend(entry["path"] for entry in self.role_entries())
        custom = self.root / "scripts/custom"
        if custom.is_dir():
            files.extend(sorted(path for path in custom.rglob("*") if path.is_file()))
        return [path for path in files if not self._skip_scan_path(path)]

    def check_role_runtime_direct(self) -> Result:
        hits: list[str] = []
        for path in self._runtime_direct_files():
            rel = path.relative_to(self.root).as_posix()
            if rel.startswith("scripts/") and Path(rel).name.startswith("start-"):
                text = read_text(path) or ""
                if "dispatch.py" in text:
                    continue
            text = read_text(path)
            if text is None:
                continue
            for line_no, line in enumerate(text.splitlines(), 1):
                for pattern in RUNTIME_DIRECT_PATTERNS:
                    match = pattern.search(line)
                    if match:
                        hits.append(f"{rel}:{line_no} `{match.group(0)}`")
                        break
        if hits:
            return Result("role.runtime-direct", "fail",
                          "禁止绕过 dispatch 直启：" + "；".join(hits[:20]),
                          next="改用 python3 scripts/dispatch.py start/prompt/close")
        return Result("role.runtime-direct", "pass", "未发现 runtime 直启/生命周期命令")

    def check_role_orphan(self) -> Result:  # noqa: C901
        config = self.config() or {}
        hooks = config.get("hooks") if isinstance(config.get("hooks"), dict) else {}
        problems: list[str] = []
        warns: list[str] = []
        custom_entries = hooks.get("customRoles")
        registered: set[str] = set()
        if custom_entries is not None:
            if not isinstance(custom_entries, list):
                problems.append("hooks.customRoles 必须是数组")
            else:
                for entry in custom_entries:
                    if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                        problems.append("hooks.customRoles 条目缺 id")
                        continue
                    registered.add(entry["id"])
                    role_id = entry["id"]
                    if not (dispatch_lib.custom_role_path(self.root, "qoder", role_id).is_file()
                            or dispatch_lib.custom_role_path(self.root, "opencode", role_id).is_file()):  # noqa: E501
                        problems.append(f"customRoles 启用的角色缺角色文件：{role_id}")
        discovered_custom = {entry["id"] for entry in self.role_entries() if entry["custom"]}
        for role_id in sorted(discovered_custom - registered):
            warns.append(f"未登记自定义角色（禁用）：{role_id}")
        role_ext = hooks.get("roleExt")
        if isinstance(role_ext, dict):
            for role_id, rel in role_ext.items():  # noqa: B007
                if not (self.root / str(rel)).is_file():
                    problems.append(f"roleExt 文件不存在：{rel}")
        if problems:
            return Result("role.orphan", "fail", "；".join(problems[:20]))
        if warns:
            return Result("role.orphan", "warn", "；".join(warns))
        return Result("role.orphan", "pass", "无孤儿自定义角色/扩展")

    # ================= F. runtime =================

    def check_runtime_dir(self) -> Result:
        crew = self.crew()
        if crew is None:
            return Result("runtime.dir", "env", self._crew_error)
        if (self.root / ".git").is_file() and (self.root / ".git/crew").exists():
            return Result("runtime.dir", "fail",
                          f"worktree 内出现本地状态目录：{self.root / '.git/crew'}")
        try:
            _common, code, _detail = crew_paths.git_common_dir_reason(self.root)
            mode = "non-git" if code == "not_git" else "git"
        except Exception:  # noqa: BLE001 - 解析失败按 non-git 保守告警
            mode = "non-git" if not (self.root / ".git").exists() else "git"
        if mode == "non-git":
            return Result("runtime.dir", "warn", f"非 git 项目，降级 {crew}（mode=non-git）")
        return Result("runtime.dir", "pass", f"crewDir={crew}")

    def check_runtime_state(self) -> Result:
        crew = self.crew()
        if crew is None:
            return Result("runtime.state", "env", self._crew_error)
        events = crew / "events.jsonl"
        if not events.is_file():
            return Result("runtime.state", "pass", "无事件日志（空状态）")
        for line_no, line in enumerate((read_text(events) or "").splitlines(), 1):
            if not line.strip():
                continue
            try:
                json.loads(line)
            except ValueError:
                return Result("runtime.state", "fail", f"events.jsonl:{line_no} JSON 非法",
                              next="保留现场；用 crew-state recover")
        return Result("runtime.state", "pass", "事件日志可解析")

    def check_runtime_names(self) -> Result:  # noqa: C901
        config = self.config()
        if config is None:
            return Result("runtime.names", "fail", self._config_error)
        if not shutil.which("herdr"):
            return Result("runtime.names", "env", "herdr 不在 PATH")
        rc, stdout, stderr = self._run_cli(["herdr", "agent", "list"])
        if rc != 0:
            return Result("runtime.names", "env",
                          f"herdr agent list rc={rc}：{stderr.strip()[:200]}")
        try:
            data = json.loads(stdout)
        except ValueError:
            return Result("runtime.names", "env", "herdr agent list 输出非 JSON")
        result = data.get("result") if isinstance(data, dict) else None
        agents = result.get("agents") if isinstance(result, dict) else None
        agents = agents if isinstance(agents, list) else []
        project_id = str(config.get("projectId") or "")
        helm = config.get("helm") if isinstance(config.get("helm"), dict) else {}
        helm_name = helm.get("agentName")
        role_ids = {entry["id"] for entry in self.role_entries()} | CORE_IDS
        custom_entries = ((config.get("hooks") or {}).get("customRoles")
                          if isinstance(config.get("hooks"), dict) else None)
        if isinstance(custom_entries, list):
            role_ids |= {str(entry.get("alias")) for entry in custom_entries
                         if isinstance(entry, dict) and entry.get("alias")}
        warns: list[str] = []
        for agent in agents:
            if not isinstance(agent, dict):
                continue
            name = str(agent.get("name") or "")
            if not name or name == helm_name:
                continue
            if project_id and name.startswith(f"{project_id}-"):
                suffix = name[len(project_id) + 1:]
                suffix = re.sub(r"-\d+$", "", suffix)
                if suffix not in role_ids:
                    warns.append(f"未知托管 agent 名：{name}")
        if warns:
            return Result("runtime.names", "warn", "；".join(warns))
        return Result("runtime.names", "pass", f"Herdr {len(agents)} 个 agent 命名合法")

    def check_runtime_helm_tab(self) -> Result:
        """T118/FB-087：本仓非 helm agent 不得位于总舵 tab（worker 一律独立 tab）。"""
        try:
            agents = herdr_cli.agents()
            panes = herdr_cli.panes()
            tabs = herdr_cli.tabs()
        except herdr_cli.HerdrError as exc:
            return Result("runtime.helm_tab", "env", f"herdr 不可用：{exc}",
                          next="确认 herdr 可用（HERDR_ENV=1）后重跑 doctor")
        labels = crew_config.load_helm_labels(self.root)
        if not any(crew_config.is_helm_tab(tab, labels) for tab in tabs):
            return Result("runtime.helm_tab", "pass", "无总舵 tab（或未运行）")
        roots = [self.root.resolve(), *crew_gitops.git_worktree_roots(self.root)]

        def _under(cwd: object) -> bool:
            if not isinstance(cwd, str) or not cwd.strip():
                return False
            try:
                path = Path(cwd).expanduser().resolve()
            except (OSError, RuntimeError):
                return False
            return any(path == root or root in path.parents for root in roots)

        project = [agent for agent in agents if _under(agent.get("cwd"))]
        config = self.config() or {}
        try:
            registry = dispatch_lib.load_registry(self.root)
        except Exception:  # noqa: BLE001 - registry 不可读不阻断巡检
            registry = {}
        try:
            resolved = helm_agent_name.resolve_agent_name(self.root, config)
        except Exception:  # noqa: BLE001 - 解析失败不阻断巡检
            resolved = ""
        helm_names = crew_config.helm_agents_from(config, registry)
        if resolved:
            helm_names.add(resolved)
        candidates = [
            agent for agent in project
            if str(agent.get("name") or "") not in helm_names
        ]
        offenders = crew_config.agents_in_helm_tabs(
            candidates, panes, tabs, labels)
        if not offenders:
            return Result("runtime.helm_tab", "pass",
                          f"{len(project)} 个本仓 agent 均不在总舵 tab")
        names = "、".join(
            str(agent.get("name") or agent.get("pane_id") or "-")
            for agent in offenders)
        return Result(
            "runtime.helm_tab", "warn",
            f"{len(offenders)} 个非 helm 工位在总舵 tab：{names}",
            next="用 `python3 scripts/dispatch.py tab create` 建独立 tab"
                 "（<流>·<角色>）后迁出；禁止 split 总舵 tab（T118/FB-087）")

    def check_runtime_repo_guard(self) -> Result:  # noqa: C901, PLR0912
        """T236：dispatch 托管工位的实际 cwd 必须与项目根同仓。

        以 registry（dispatch-agents.json）圈定「应属本仓」的工位，对 live cwd
        做 repo_identity/same_repo 比对；跨仓列 warn 清单（repoGuard.doctor=fail
        可升级为 fail），cwd 缺失/非 git 按 unknown 清单单列。herdr/registry
        不可用按 env 跳过；不自动 close，处置仍走 dispatch/流程。
        """
        try:
            agents = herdr_cli.agents()
        except herdr_cli.HerdrError as exc:
            return Result("runtime.repo_guard", "env",
                          f"herdr 不可用：{exc}",
                          next="确认 herdr 可用（HERDR_ENV=1）后重跑 doctor")
        try:
            registry = dispatch_lib.load_registry(self.root)
        except Exception as exc:  # noqa: BLE001 - registry 不可读按 env 跳过
            return Result("runtime.repo_guard", "env",
                          f"registry 不可读：{type(exc).__name__}: {exc}")
        if not isinstance(registry, dict) or not registry:
            return Result("runtime.repo_guard", "pass",
                          "registry 为空，无托管工位可查")
        by_name = {str(agent.get("name") or ""): agent
                   for agent in agents if isinstance(agent, dict)}
        offenders: list[str] = []
        unknown: list[str] = []
        for name, info in registry.items():
            if not isinstance(info, dict):
                continue
            entry = by_name.get(str(name))
            if entry is None:
                continue  # 已退出/不在 live 列表，由 stale/registry 检查负责
            cwd = str(entry.get("cwd")
                      or entry.get("foreground_cwd") or "").strip()
            if not cwd:
                unknown.append(str(name))
                continue
            match = crew_gitops.same_repo(cwd, self.root)
            if match is True:
                continue
            if match is None:
                unknown.append(f"{name}（{cwd}）")
            else:
                offenders.append(f"{name}（cwd={cwd}）")
        overrides = self._repo_guard_recent_overrides()
        evidence = {"offenders": offenders, "unknown": unknown,
                    "overrides": overrides}
        mode = "warn"
        try:
            section = (self.config() or {}).get("repoGuard")
            if (isinstance(section, dict)
                    and str(section.get("doctor") or "").strip().lower()
                    == "fail"):
                mode = "fail"
        except Exception:  # noqa: BLE001, S110 - 配置不可读不阻断巡检
            pass
        if offenders:
            return Result(
                "runtime.repo_guard", mode,
                f"{len(offenders)} 个托管工位 cwd 跨仓："
                + "；".join(offenders[:5]),
                evidence=evidence,
                next="到目标仓 re-start 该工位；过渡可用 helm 手动 "
                     "`--force-cross-repo --reason <理由>`；长期场景配 "
                     "repoGuard.allow（Captain 批）")
        if unknown:
            return Result(
                "runtime.repo_guard", "warn",
                f"{len(unknown)} 个托管工位 cwd 不可判定："
                + "；".join(unknown[:5]),
                evidence=evidence,
                next="确认工位 cwd 可观测；严格环境配 repoGuard.unknownRepo=block")
        return Result("runtime.repo_guard", "pass",
                      f"{len(registry)} 个托管工位均与本仓同仓",
                      evidence=evidence)

    def _repo_guard_recent_overrides(self) -> list[str]:
        """agent-log 尾部最近 5 条 repoGuardOverride（审计展示，不改判定）。"""
        path = crew_dir(self.root) / "agent-log.jsonl"
        try:
            lines = path.read_text(encoding="utf-8").splitlines()[-2000:]
        except (OSError, CrewPathsError):
            return []
        rows: list[str] = []
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or row.get("repoGuard") != "override":
                continue
            detail = row.get("repoGuardOverride")
            detail = detail if isinstance(detail, dict) else {}
            rows.append(
                f"{row.get('agent') or '?'}: {detail.get('fromRepo') or '?'} -> "
                f"{detail.get('toRepo') or '?'}"
                f"（{detail.get('reason') or '无理由'}）")
        return rows[-5:]

    def check_runtime_task_class(self) -> Result:
        """T237：task_kind 待补录 + 同类多 active 工位/任务清单（只读）。

        结构判定与 preflight/crew-lint 共用 `crew_taskclass.lint_work_items`；
        输出「工位/任务/父任务/建议动作」，不自动 close。`taskClassGuard.doctor`
        可把 warn 升级为 fail。
        """
        live_names = None
        note = ""
        try:
            agents = herdr_cli.agents()
            live_names = {str(agent.get("name") or "")
                          for agent in agents if isinstance(agent, dict)}
        except herdr_cli.HerdrError as exc:
            note = f"herdr 不可用（按 registry 判定）：{exc}"
        try:
            findings = crew_taskclass.lint_work_items(
                self.root, live_names=live_names)
        except Exception as exc:  # noqa: BLE001 - 清单异常不阻断体检
            return Result("runtime.task_class", "env",
                          f"结构清单不可用：{type(exc).__name__}: {exc}")
        mode = "warn"
        try:
            section = (self.config() or {}).get("taskClassGuard")
            if (isinstance(section, dict)
                    and str(section.get("doctor") or "").strip().lower()
                    == "fail"):
                mode = "fail"
        except Exception:  # noqa: BLE001, S110 - 配置不可读不阻断巡检
            pass
        evidence = dict(findings)
        if note:
            evidence["note"] = note
        if not crew_taskclass.has_findings(findings):
            detail = "无待补录/同类多工位/轮次新开/清理独立根" + (
                f"；{note}" if note else "")
            return Result("runtime.task_class", "pass", detail,
                          evidence=evidence)
        lines = crew_taskclass.lint_lines(findings)
        return Result(
            "runtime.task_class", mode,
            detail=crew_taskclass.summary(findings) + "\n" + "\n".join(lines[:10]),
            evidence=evidence,
            next="先 `dispatch.py reuse --task <id> --task-kind <kind>` 复用同一"
                 "工位；存量任务补录 `crew-task.py kind <T-ID> <kind>`；"
                 "不自动 close（T237）")

    def check_runtime_helm_name(self) -> Result:
        """T102：配置 helm.agentName 与活 helm（registry 最新 role=helm）一致。

        配置名指向旧舵会让回执/通知按不存在目标路由（FB-079）；换舵/start-helm
        已自动写配置，本检查兜底发现手工/跨窗口残留。registry 无 helm 记录时
        无可比对，skip；不一致只 warn（可 `helm_agent_name.py --set` 修复）。
        """
        config = self.config()
        if config is None:
            return Result("runtime.helm_name", "fail", self._config_error)
        try:
            configured = helm_agent_name.resolve_agent_name(self.root, config)
        except Exception as exc:  # noqa: BLE001
            return Result("runtime.helm_name", "warn", f"总舵 agent 名无法派生：{exc}")
        try:
            registry = dispatch_lib.load_registry(self.root)
        except Exception as exc:  # noqa: BLE001 - registry 不可读按 env 跳过
            return Result("runtime.helm_name", "env",
                          f"registry 不可读：{type(exc).__name__}: {exc}")
        picked, reason = crew_identity.pick_registry_helm(registry)
        if picked is None:
            if reason == "registry 无 role=helm 记录":
                return Result("runtime.helm_name", "skip",
                              "registry 无 helm 记录（未启动或已清理），无可比对")
            return Result("runtime.helm_name", "warn",
                          f"活 helm 无法唯一判定：{reason}",
                          next="herdr agent list + registry 核实后清理重复/补 startedAt")
        active = picked.name
        if active == configured:
            return Result("runtime.helm_name", "pass",
                          f"配置名与活 helm 一致：{configured}")
        return Result(
            "runtime.helm_name", "warn",
            f"配置 helm.agentName={configured} ≠ 活 helm {active}",
            evidence={"configured": configured, "active": active},
            next=(f"运行 bash scripts/start-helm.sh 或完成交接；手动同步："
                  f"python3 scripts/helm_agent_name.py --set {active} ."))

    def check_runtime_legacy_registry(self) -> Result:
        """R7（T57）：dispatch-agents.json 旧过渡记录（actualRuntime 双轨）一次性
        warn 提示清理——close 后自然淘汰，或人工把 runtime 改为实际 runtime。
        只读不改写（不自动改写存量记录）。"""
        crew = self.crew()
        if crew is None:
            return Result("runtime.legacy-registry", "env", self._crew_error)
        registry_path = crew / "dispatch-agents.json"
        if not registry_path.is_file():
            return Result("runtime.legacy-registry", "pass", "无 dispatch 注册表")
        try:
            registry = json.loads(registry_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return Result("runtime.legacy-registry", "env",
                          f"dispatch-agents.json 不可读：{exc}")
        if not isinstance(registry, dict):
            return Result("runtime.legacy-registry", "pass", "注册表为空")
        legacy = sorted(
            name for name, info in registry.items()
            if isinstance(info, dict) and "actualRuntime" in info
        )
        if legacy:
            return Result(
                "runtime.legacy-registry", "warn",
                f"旧过渡记录（actualRuntime 双轨，T57 前手工登记）：{legacy}；"
                "close 后自然淘汰，或人工把 runtime 字段改为实际 runtime 并删除 actualRuntime")
        return Result("runtime.legacy-registry", "pass", "注册表无旧过渡记录")

    def check_runtime_lock(self) -> Result:  # noqa: C901, PLR0912
        crew = self.crew()
        if crew is None:
            return Result("runtime.lock", "env", self._crew_error)
        locks = sorted(crew.glob("*.lock")) if crew.is_dir() else []
        if not locks:
            return Result("runtime.lock", "pass", "无锁文件")
        active: list[str] = []
        stale: list[str] = []
        guard_pid: int | None = None
        idle_occupancy = False
        for lock in locks:
            pid = None
            text = read_text(lock)
            if lock.name == "occupancy.lock" and text is not None and not text.strip():
                # crew-ticket.py 用 open(..., "a+") + flock 互斥，空闲时内容恒为空；
                # 只有「读成功且内容为空」才是空闲 flock 目标，读失败/非普通文件仍按 stale 处理
                idle_occupancy = True
                continue
            # guard.lock 等纯文本锁：首行/首列写 pid；JSON 对象锁取 pid 字段
            pid = _lock_text_pid(text or "")
            if lock.name == "guard.lock":
                # guard 常驻持锁：活 pid 属正常，不算活锁 fail
                if pid is not None and pid > 0 and _pid_alive(pid):
                    guard_pid = pid
                elif pid is None:
                    stale.append(f"{lock.name}（无法识别 pid）")
                else:
                    stale.append(f"{lock.name}（pid={pid}）")
                continue
            if pid is None:
                stale.append(f"{lock.name}（无法识别 pid）")
            elif pid > 0 and _pid_alive(pid):
                active.append(f"{lock.name}（pid={pid}）")
            else:
                stale.append(f"{lock.name}（pid={pid}）")
        if active:
            return Result("runtime.lock", "fail", f"有活锁：{active}",
                          next="等待锁释放；确认无 init/upgrade 在跑后人工清理")
        if stale:
            return Result("runtime.lock", "warn", f"stale 锁：{stale}",
                          next="确认进程已退出后人工删除锁文件")
        if guard_pid is not None:
            return Result("runtime.lock", "pass", f"guard 运行中（pid={guard_pid}）")
        if idle_occupancy:
            return Result("runtime.lock", "pass", "无活跃锁（occupancy.lock 为空闲锁文件）")
        return Result("runtime.lock", "pass", "无活跃锁")

    def check_runtime_guard(self) -> Result:
        """值守 guard 存在性（FB-028）：区分「从未启动」与「已停止」。

        与 runtime.lock 独立：无锁项目不该因未启用值守改变既有基线，
        但长期无值守必须能被 doctor 与 init/upgrade 提示发现。
        """
        crew = self.crew()
        if crew is None:
            return Result("runtime.guard", "env", self._crew_error)
        next_step = f"启动：{self._guard_start_command()}"
        lock = crew / "guard.lock"
        text = read_text(lock)
        if text is None:
            detail = "guard.lock 缺失" if not lock.exists() else "guard.lock 无法读取"
            return Result("runtime.guard", "warn",
                          f"值守 guard 未运行（{detail}）；自动叫醒不会发生",
                          next=next_step)
        pid = _lock_text_pid(text)
        if pid is None:
            return Result("runtime.guard", "warn",
                          "值守 guard 未运行（guard.lock 无法识别 pid）；自动叫醒不会发生",
                          next=next_step)
        if pid > 0 and _pid_alive(pid):
            return Result("runtime.guard", "pass", f"值守 guard 运行中（pid={pid}）")
        return Result("runtime.guard", "warn",
                      f"值守 guard 未运行（pid={pid} 不活）；自动叫醒不会发生",
                      next=next_step)
