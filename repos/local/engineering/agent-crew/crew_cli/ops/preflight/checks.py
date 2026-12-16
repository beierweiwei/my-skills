
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from ...core import config as crew_config
from ...core import gitops as crew_gitops
from ...core import helm_agent_name
from ...core import identity as crew_identity
from ...core import taskclass as crew_taskclass
from ...core import util as crew_util
from ...core.paths import CrewPathsError
from ...core.paths import crew_dir as resolve_crew_dir
from .common import (
    CTX_READS_MAX,
    DISPATCH_COMMAND_RE,
    DISPATCH_HELP_RE,
    FIRST_REPORT_ANY_RE,
    FIRST_REPORT_MAX_COMMANDS,
    FIRST_REPORT_MAX_READS,
    FIRST_REPORT_RE,
    HERDR_TIMEOUT,
    HISTORY_CMD_RE,
    INLINE_QUERY_CMD_RE,
    LARGE_OUTPUT_BYTES,
    LARGE_READ_BYTES,
    LOCK_FILE,
    ORCHESTRATION_DATA_RE,
    PLAN_STATUS,
    PLAN_STATUS_TIMEOUT,
    SESSION_BUDGET_BYTES,
    SESSION_COMMAND_CLIP,
    _cap_lines,
    _check,
    _crew_missing,
    _unavailable,
)


def _is_under(cwd: object, root: Path) -> bool:
    if not isinstance(cwd, str) or not cwd.strip():
        return False
    try:
        path = Path(cwd).expanduser()
        if not path.is_absolute():
            return False
        path = path.resolve()
        target = root.resolve()
    except (OSError, RuntimeError):
        return False
    return path == target or target in path.parents


def _statusline_agent_ctx(root: Path, item: dict) -> str:
    """agent ctx 展示值：只读 statusline ctx 文件（不读屏），未知附原因。"""
    try:
        crew = resolve_crew_dir(root)
    except CrewPathsError as exc:
        return f"未知（ctx 文件目录不可用：{exc}）"
    pane, cwd, session = crew_util.agent_ctx_keys(item)
    if not pane and not session:
        return "未知（缺 pane_id/session）"
    ctx_k, note = crew_util.read_ctx_file(
        crew, pane=pane, cwd=cwd, session=session)
    if ctx_k is None:
        return f"未知（{note}）"
    return f"{ctx_k:g}k/1M"


def _git_worktree_roots(root: Path) -> list[Path]:
    """`git worktree list --porcelain` 的 linked worktree 路径（共享实现）。"""
    return sorted(crew_gitops.git_worktree_roots(root))


def _project_agents(root: Path, agents: list[dict]) -> list[dict]:
    """本仓（含 linked worktree）cwd 的 agent；其余项目 agent 不参与本仓巡检。"""
    project_roots = [root.resolve(), *_git_worktree_roots(root)]
    return [
        item for item in agents
        if isinstance(item, dict)
        and any(_is_under(item.get("cwd"), candidate) for candidate in project_roots)
    ]


def _herdr_items(herdr_bin: str, args: list[str], key: str) -> list[dict] | None:
    """跑 herdr 只读命令并取 `result.<key>`；不可用/非零/非 JSON 返回 None。"""
    try:
        proc = subprocess.run(  # noqa: S603
            [herdr_bin, *args],
            text=True, capture_output=True, check=False, timeout=HERDR_TIMEOUT,
            env={**os.environ, "HERDR_ENV": "1"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    try:
        payload = json.loads(proc.stdout)
    except ValueError:
        return None
    result = payload.get("result") if isinstance(payload, dict) else None
    items = (result.get(key) if isinstance(result, dict)
             else payload.get(key) if isinstance(payload, dict) else None)
    return items if isinstance(items, list) else None


def check_capacity(root: Path, herdr_bin: str = "herdr") -> dict:
    """容量检查（2.2.31 工单 07B）：与 dispatch capacity/guard 同口径计数；
    ok ≤warn / warn >warn / hard ≥hard（满编，dispatch 拒新增口径）；仅展示，
    不改变既有检查项结构与退出码语义。工单 08 B-3：读 config 传 helm_name（总舵排除）
    并剥 herdr result 包装——四处同数字。"""
    import crew_capacity
    helm_name = ""
    try:
        cfg_path = root / ".crew" / "orchestration.json"
        if not cfg_path.is_file():
            cfg_path = root / ".crew" / "orchestration.json"
        if not cfg_path.is_file():
            cfg_path = root / ".planning" / "orchestration.json"
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        helm = data.get("helm") if isinstance(data, dict) else None
        helm_name = str((helm or {}).get("agentName") or "").strip()
    except (OSError, ValueError):
        pass
    try:
        proc = subprocess.run(  # noqa: S603
            [herdr_bin, "agent", "list"],
            text=True, capture_output=True, check=False, timeout=HERDR_TIMEOUT,
            env={**os.environ, "HERDR_ENV": "1"},
        )
        payload = json.loads(proc.stdout) if proc.returncode == 0 else {}
        result = payload.get("result") if isinstance(payload, dict) else None
        agents = (result.get("agents") if isinstance(result, dict)
                  else payload.get("agents") if isinstance(payload, dict) else payload)
        cap = crew_capacity.count_crew_agents(agents or [], root, helm_name)
        cfg = crew_capacity.load_capacity_config(root)
        total = cap["total"]
        level = ("ok" if total <= cfg["warn"]
                 else "warn" if total < cfg["hard"] else "hard")
        return {"capacity": f"{total} 工位（warn={cfg['warn']} hard={cfg['hard']}；"
                            "容量告警先回收 one-shot builder/runner，"
                            "评审循环中的 reviewer 保留）",
                "level": level, "names": cap["names"]}
    except Exception as exc:  # noqa: BLE001 - 容量检查失败不影响其余检查项
        return {"capacity": f"不可用：{type(exc).__name__}: {exc}", "level": "unknown",
                "names": []}


def check_agents(root: Path, herdr_bin: str = "herdr") -> dict:
    source = f"{herdr_bin} agent list + statusline ctx 文件"
    try:
        proc = subprocess.run(  # noqa: S603
            [herdr_bin, "agent", "list"],
            text=True, capture_output=True, check=False, timeout=HERDR_TIMEOUT,
            env={**os.environ, "HERDR_ENV": "1"},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return _unavailable("agents", f"herdr 不可用：{exc}", source)
    if proc.returncode != 0:
        return _unavailable(
            "agents", f"herdr agent list 退出码 {proc.returncode}", source)
    try:
        payload = json.loads(proc.stdout)
    except ValueError as exc:
        return _unavailable("agents", f"herdr agent list 输出非 JSON：{exc}", source)
    result = payload.get("result") if isinstance(payload, dict) else None
    agents = result.get("agents") if isinstance(result, dict) else None
    if not isinstance(agents, list):
        return _unavailable("agents", "herdr agent list 缺 agents", source)

    project = _project_agents(root, agents)
    project.sort(key=lambda item: str(item.get("name") or ""))
    if not project:
        return _check("agents", available=True, ok=True,
                      value=f"0 个本仓 agent（本机共 {len(agents)} 个）",
                      source=source)

    counts: dict[str, int] = {}
    lines: list[str] = []
    for index, item in enumerate(project):
        name = str(item.get("name") or item.get("pane_id") or "-")
        status = str(item.get("agent_status") or "unknown").strip().lower() or "unknown"
        counts[status] = counts.get(status, 0) + 1
        pane = str(item.get("pane_id") or "").strip()
        ctx = "未知（未读取）"
        if index < CTX_READS_MAX:
            ctx = _statusline_agent_ctx(root, item)
        lines.append(f"- {name} status={status} ctx={ctx} pane={pane or '-'}")
    if len(project) > CTX_READS_MAX:
        lines.append(f"…（ctx 仅读取前 {CTX_READS_MAX} 个 agent）")
    order = ("working", "idle", "blocked", "done")
    parts = [f"{key}={counts.get(key, 0)}" for key in order]
    others = sum(value for key, value in counts.items() if key not in order)
    if others:
        parts.append(f"其他={others}")
    return _check(
        "agents", available=True, ok=True,
        value=f"{len(project)} 个本仓 agent（{'，'.join(parts)}）",
        source=source, detail=_cap_lines(lines, CTX_READS_MAX + 2))


def _helm_agent_names(root: Path) -> set[str]:
    """总舵 agent 名集合：配置名 / helm_agent_name 解析 / registry role=helm。

    按角色/配置判定（P2-1），不按名字子串，避免自定义名（如 captain）误判。
    """
    config = crew_config.load_config(root)
    try:
        resolved = helm_agent_name.resolve_agent_name(root, config)
    except Exception:  # noqa: BLE001 - 解析失败不阻断巡检
        resolved = ""
    try:
        registry = json.loads(
            crew_identity.default_registry_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        registry = {}
    names = crew_config.helm_agents_from(config, registry)
    if resolved:
        names.add(resolved)
    return names


def check_helm_tab(root: Path, herdr_bin: str = "herdr") -> dict:
    """T118/FB-087：本仓非 helm agent 不得位于总舵 tab（worker 一律独立 tab）。"""
    source = f"{herdr_bin} agent list + pane list + tab list"
    agents = _herdr_agents(herdr_bin)
    panes = _herdr_items(herdr_bin, ["pane", "list"], "panes")
    tabs = _herdr_items(herdr_bin, ["tab", "list"], "tabs")
    if agents is None or panes is None or tabs is None:
        return _unavailable("helmtab", "herdr agent/pane/tab list 不可用", source)
    labels = crew_config.load_helm_labels(root)
    if not any(crew_config.is_helm_tab(tab, labels) for tab in tabs):
        return _check("helmtab", available=True, ok=True,
                      value="无总舵 tab（或未运行）", source=source)
    project = _project_agents(root, agents)
    helm_names = _helm_agent_names(root)
    candidates = [
        item for item in project
        if str(item.get("name") or "") not in helm_names
    ]
    offenders = crew_config.agents_in_helm_tabs(candidates, panes, tabs, labels)
    if not offenders:
        return _check("helmtab", available=True, ok=True,
                      value=f"{len(project)} 个本仓 agent 均不在总舵 tab",
                      source=source)
    names = "、".join(
        str(item.get("name") or item.get("pane_id") or "-") for item in offenders)
    return _check(
        "helmtab", available=True, ok=False,
        value=f"{len(offenders)} 个工位在总舵 tab：{names}", source=source,
        detail=("worker 一律 `dispatch.py tab create` 建独立 tab（<流>·<角色>）后迁出；"
                "禁止 split 总舵 tab（T118/FB-087）"))


def check_repo(root: Path, herdr_bin: str = "herdr") -> dict:  # noqa: C901
    """T236：dispatch 托管工位的 cwd 必须与项目根同仓（warn 附项）。

    以 registry 圈定「应属本仓」的工位，对 live cwd 做 repo_identity/same_repo
    比对；跨仓/cwd 不可判定列清单。仅展示，不改变退出码语义、不自动 close。
    """
    source = f"{herdr_bin} agent list + dispatch registry"
    agents = _herdr_agents(herdr_bin)
    if agents is None:
        return _unavailable("repo", "herdr agent list 不可用", source)
    try:
        registry = json.loads(
            (resolve_crew_dir(root) / "dispatch-agents.json")
            .read_text(encoding="utf-8"))
    except (CrewPathsError, OSError, ValueError):
        registry = {}
    if not isinstance(registry, dict) or not registry:
        return _check("repo", available=True, ok=True,
                      value="registry 为空，无托管工位可查", source=source)
    by_name = {str(item.get("name") or ""): item
               for item in agents if isinstance(item, dict)}
    offenders: list[str] = []
    unknown: list[str] = []
    for name, info in registry.items():
        if not isinstance(info, dict):
            continue
        entry = by_name.get(str(name))
        if entry is None:
            continue  # 已退出/不在 live 列表
        cwd = str(entry.get("cwd") or entry.get("foreground_cwd") or "").strip()
        if not cwd:
            unknown.append(str(name))
            continue
        match = crew_gitops.same_repo(cwd, root)
        if match is True:
            continue
        if match is None:
            unknown.append(f"{name}（{cwd}）")
        else:
            offenders.append(f"{name}（cwd={cwd}）")
    if offenders:
        return _check(
            "repo", available=True, ok=False,
            value=f"{len(offenders)} 个托管工位跨仓", source=source,
            detail=_cap_lines(offenders) + "\n处置：到目标仓 re-start；过渡可用 helm "
                   "`--force-cross-repo --reason <理由>`（T236）")
    if unknown:
        return _check(
            "repo", available=True, ok=False,
            value=f"{len(unknown)} 个托管工位 cwd 不可判定", source=source,
            detail=_cap_lines(unknown))
    return _check("repo", available=True, ok=True,
                  value=f"{len(registry)} 个托管工位均与项目根同仓",
                  source=source)


def check_close_safety(crew: Path | None, crew_error: str = "") -> dict:  # noqa: C901
    """T238/P0-2：近 24h 非 helm/firstmate 的 close（且无 --by-owner）→ warn。

    工位关闭应是编排动作；worker 只写建议。旧行无 senderRole 时按 sender 名推导。
    """
    if crew is None:
        return _unavailable("closecheck", f"crew-dir 不可用：{crew_error}",
                            "agent-log.jsonl")
    path = crew / "agent-log.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-2000:]
    except OSError as exc:
        return _unavailable("closecheck", f"agent-log 不可读：{exc}", str(path))
    now = time.time()
    offenders: list[str] = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("action") != "close":
            continue
        if str(row.get("result") or "") not in ("ok", "done"):
            continue
        try:
            stamp = datetime.fromisoformat(
                str(row.get("ts") or "").replace("Z", "+00:00")).timestamp()
        except ValueError:
            stamp = None
        if stamp is not None and now - stamp > 24 * 3600:
            continue
        if row.get("byOwner"):
            continue
        sender = str(row.get("sender") or "")
        role = str(row.get("senderRole") or "").strip().lower()
        if not role and sender:
            role = crew_identity.derive_role(sender)
        if sender == "dispatch" or role in ("helm", "firstmate"):
            continue
        offenders.append(f"{row.get('agent') or '?'}（by {sender or '?'}）")
    if not offenders:
        return _check("closecheck", available=True, ok=True,
                      value="近 24h 无 worker 自关工位", source=str(path))
    return _check(
        "closecheck", available=True, ok=False,
        value=f"{len(offenders)} 次 worker 自关", source=str(path),
        detail=_cap_lines(offenders)
        + "\n处置：关闭由 helm/firstmate 执行；worker 回执只写"
          "「工位处置建议：关/留至 HH:MM」（T238/P0-2）")


def check_taskclass(root: Path, herdr_bin: str = "herdr") -> dict:
    """T237：task_kind 待补录 + 同类多工位/轮次新开/清理独立根（warn 附项）。

    与 doctor `runtime.task_class`、`crew-lint.py --runtime` 共用同一只读判定；
    只列清单与建议，不自动修、不自动 close。
    """
    source = f"{herdr_bin} agent list + 任务协议 + dispatch registry"
    agents = _herdr_agents(herdr_bin)
    live_names = None
    if agents is not None:
        live_names = {str(item.get("name") or "")
                      for item in agents if isinstance(item, dict)}
    try:
        findings = crew_taskclass.lint_work_items(
            root, live_names=live_names)
    except Exception as exc:  # noqa: BLE001 - 清单失败不影响其余检查项
        return _unavailable("taskclass", f"结构清单不可用："
                            f"{type(exc).__name__}: {exc}", source)
    if not crew_taskclass.has_findings(findings):
        return _check("taskclass", available=True, ok=True,
                      value="无待补录/同类多工位/轮次新开/清理独立根",
                      source=source)
    lines = crew_taskclass.lint_lines(findings)
    return _check(
        "taskclass", available=True, ok=False,
        value=crew_taskclass.summary(findings), source=source,
        detail=_cap_lines(lines)
        + "\n处置：先 `dispatch.py reuse --task <id> --task-kind <kind>` 复用；"
          "存量补录 `crew-task.py kind <T-ID> <kind>`（不自动 close）")


def _plan_status_check_fresh(root: Path) -> tuple[int, str, str]:
    """包内调用 plan.status --check-fresh（替代子进程调兄弟脚本，输出/退出码等价）。"""
    import contextlib
    import io

    from ...plan import status as plan_status_cli

    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = plan_status_cli.main(["--root", str(root), "--check-fresh"])
    except SystemExit as exc:
        code = exc.code
        rc = code if isinstance(code, int) else (0 if code is None else 2)
    return int(rc or 0), out.getvalue(), err.getvalue()


def check_board(root: Path, plan_status: Path = PLAN_STATUS) -> dict:
    source = f"{plan_status} --check-fresh"
    if plan_status != PLAN_STATUS:
        if not plan_status.is_file():
            return _unavailable("board", f"缺少 {plan_status.name}", source)
        try:
            proc = subprocess.run(  # noqa: S603
                [sys.executable, str(plan_status), "--root", str(root), "--check-fresh"],
                text=True, capture_output=True, check=False,
                timeout=PLAN_STATUS_TIMEOUT,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return _unavailable("board", f"调用失败：{exc}", source)
        returncode, stdout, stderr = proc.returncode, proc.stdout, proc.stderr
    else:
        try:
            returncode, stdout, stderr = _plan_status_check_fresh(root)
        except (OSError, subprocess.SubprocessError, ImportError) as exc:
            return _unavailable("board", f"调用失败：{exc}", source)
    output = (stdout + stderr).strip()
    if returncode == 0:
        first = stdout.strip().splitlines()[0] if stdout.strip() else "看板新鲜"
        return _check("board", available=True, ok=True, value=first, source=source)
    if returncode == 1:
        lines = [line for line in (stderr or stdout).splitlines() if line.strip()]
        first = lines[0] if lines else "看板过期"
        return _check("board", available=True, ok=False, value=first,
                      source=source, detail=_cap_lines(lines[1:]))
    return _unavailable("board", f"plan-status 退出码 {returncode}", source) | {
        "detail": output[:500]}


_pid_alive = crew_util.pid_alive

def _lock_held(path: Path) -> tuple[bool, str]:
    """flock 探测：guard 存活时持有 guard.lock；返回 (held, error)（共享实现）。"""
    return crew_util.lock_held(path)


def _proc_cmdline(pid: int) -> str:
    try:
        data = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return ""
    return data.replace(b"\0", b" ").decode("utf-8", "replace").strip()


def check_guard(crew: Path | None, crew_error: str = "") -> dict:
    if crew is None:
        return _crew_missing("guard", crew_error)
    path = crew / LOCK_FILE
    source = str(path)
    if not path.is_file():
        return _check("guard", available=True, ok=False,
                      value="guard.lock 缺失（guard 未运行）", source=source)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return _unavailable("guard", f"guard.lock 读取失败：{exc}", source)
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    try:
        pid = int(first)
    except ValueError:
        return _check("guard", available=True, ok=False,
                      value=f"guard.lock 无有效 pid（内容：{first[:40]}）",
                      source=source)
    if pid <= 0:
        return _check("guard", available=True, ok=False,
                      value=f"guard.lock 无有效 pid（{pid}）", source=source)
    held, lock_error = _lock_held(path)
    if lock_error:
        return _unavailable("guard", f"guard.lock 不可读：{lock_error}", source)
    alive = _pid_alive(pid)
    if alive and held:
        value = f"pid={pid} 存活；锁=持有"
    elif not alive and not held:
        value = f"pid={pid} 已退出；锁=未持有（陈旧锁）"
    elif alive and not held:
        value = f"pid={pid} 存活但锁未持有（可能非 guard 或 pid 复用）"
    else:
        value = f"pid={pid} 已退出但锁被持有（异常）"
    cmdline = _proc_cmdline(pid) if alive else ""
    return _check("guard", available=True, ok=alive and held, value=value,
                  source=source, detail=f"cmdline={cmdline}" if cmdline else "")


def _dispatch_calls(command: str) -> list[str]:
    """从一条 Bash 命令拆出真正派单段（`dispatch.py prompt|start`，排除 --help）。"""
    parts = re.split(r"[;&|]+", command)
    return [part.strip() for part in parts
            if DISPATCH_COMMAND_RE.search(part)
            and not DISPATCH_HELP_RE.search(part)]


def _content_bytes(content: object) -> int:
    """tool_result 正文按 UTF-8 字节计（str 直接计；list/其他按 JSON 序列化）。"""
    if isinstance(content, str):
        return len(content.encode("utf-8"))
    if content is None:
        return 0
    try:
        return len(json.dumps(content, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError):
        return len(str(content).encode("utf-8"))


def _scan_tool_uses(content: list, state: dict) -> None:  # noqa: C901
    """assistant tool_use → Bash 命令/首报锚点/Read 统计（纯函数）。"""
    for item in content:
        if not isinstance(item, dict) or item.get("type") != "tool_use":
            continue
        tool_input = item.get("input") if isinstance(item.get("input"), dict) else {}
        tool_id = str(item.get("id") or "")
        if item.get("name") == "Read":
            state["read_total"] += 1
            if not state["first_report_any"]:
                state["reads_before_report"] += 1
                state["read_before_ids"].add(tool_id)
            read_path = tool_input.get("file_path") or tool_input.get("path")
            if isinstance(read_path, str) and read_path.strip():
                state["read_paths"][tool_id] = read_path
            continue
        if item.get("name") != "Bash":
            continue
        command = tool_input.get("command")
        if not isinstance(command, str):
            continue
        state["bash_commands"][tool_id] = command[:SESSION_COMMAND_CLIP]
        state["command_total"] += 1
        if HISTORY_CMD_RE.search(command) and not state["first_report_any"]:
            state["history_before_report"] = True
        if (FIRST_REPORT_ANY_RE.search(command)
                and not re.search(r"\s(?:--help|-h)\b", command)):
            state["first_report_any"] = True
        if FIRST_REPORT_RE.search(command):
            state["first_report_seen"] = True
            continue
        if state["first_report_seen"]:
            continue
        state["commands_before"] += 1
        calls = _dispatch_calls(command)
        if calls:
            state["dispatch_before"] = True
            state["dispatch_commands"].extend(
                call[:SESSION_COMMAND_CLIP] for call in calls)


def _scan_tool_results(content: list, index: int, state: dict) -> None:
    """user tool_result → 读量去重与 Read 大文件统计（纯函数）。"""
    for item in content:
        if not isinstance(item, dict) or item.get("type") != "tool_result":
            continue
        key = str(item.get("tool_use_id") or f"line:{index}")
        size = _content_bytes(item.get("content"))
        state["tool_bytes"][key] = max(state["tool_bytes"].get(key, 0), size)
        read_path = state["read_paths"].get(key)
        if read_path and size > LARGE_READ_BYTES:
            state["large_reads"][read_path] = max(
                state["large_reads"].get(read_path, 0), size)
        command = state["bash_commands"].get(key)
        if command is None:
            continue
        if key not in state["bash_seen"]:
            state["bash_seen"].add(key)
            if not state["first_report_any"]:
                state["bash_before_ids"].add(key)
        if size > LARGE_OUTPUT_BYTES:
            state["large_outputs"][command] = max(
                state["large_outputs"].get(command, 0), size)


def summarize_session(path: Path) -> dict:
    """claude session JSONL → 读量/首报/直读统计（纯函数，离线可测）。

    首报锚点＝会话内第一条带 `--handoff-read-bytes` 的 Bash 命令（crew-helm 首报
    协议硬要求，契约唯一机械锚点）；未检测到时不做首报前判定（避免把开场白当首报）。
    T187：另以任意 `crew-msg.py write` 为首报锚点统计「首报前直读文件数」与 >20KB
    的 Read 大文件；tool_result 按 tool_use_id 去重取 max。
    """
    state = {
        "tool_bytes": {}, "commands_before": 0, "command_total": 0,
        "dispatch_before": False, "dispatch_commands": [],
        "first_report_seen": False, "first_report_any": False,
        "history_before_report": False,
        "read_paths": {}, "read_total": 0, "reads_before_report": 0,
        "read_before_ids": set(), "large_reads": {},
        "bash_commands": {}, "bash_seen": set(), "bash_before_ids": set(),
        "large_outputs": {},
    }
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for index, line in enumerate(handle):
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if not isinstance(data, dict):
                continue
            message = data.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, list):
                continue
            if data.get("type") == "assistant":
                _scan_tool_uses(content, state)
            elif data.get("type") == "user":
                _scan_tool_results(content, index, state)
    return {
        "tool_bytes": sum(state["tool_bytes"].values()),
        "command_total": state["command_total"],
        "commands_before_report": state["commands_before"],
        "first_report_seen": state["first_report_seen"],
        "first_report_any": state["first_report_any"],
        "history_before_report": state["history_before_report"],
        "dispatch_before_report": state["dispatch_before"],
        "dispatch_commands": state["dispatch_commands"],
        "read_total": state["read_total"],
        "reads_before_report": state["reads_before_report"],
        "large_reads": state["large_reads"],
        "bash_commands": dict(state["bash_commands"]),
        "bash_output_bytes": sum(
            state["tool_bytes"].get(key, 0) for key in state["bash_commands"]),
        "bash_bytes_before_report": sum(
            state["tool_bytes"].get(key, 0) for key in state["bash_before_ids"]),
        "read_bytes_before_report": sum(
            state["tool_bytes"].get(key, 0) for key in state["read_before_ids"]),
        "large_outputs": state["large_outputs"],
    }


def check_session_budget(path: Path, history_warn: bool = True) -> dict:  # noqa: C901, PLR0912
    """⑨ 会话读量 + 首报检查项：warn 不阻断（ok=False 只展示）。"""
    source = str(path)
    if not path.is_file():
        return _unavailable("session", f"transcript 不存在：{path}", source)
    try:
        summary = summarize_session(path)
    except OSError as exc:
        return _unavailable("session", f"transcript 读取失败：{exc}", source)
    total = summary["tool_bytes"]
    before = summary["commands_before_report"]
    anchored = summary["first_report_seen"]
    anchored_any = anchored or summary.get("first_report_any", False)
    reads_before = summary.get("reads_before_report", 0)
    large_reads = summary.get("large_reads") or {}
    large_outputs = summary.get("large_outputs") or {}
    bash_bytes = summary.get("bash_output_bytes", 0)
    bash_before = summary.get("bash_bytes_before_report", 0)
    read_before = summary.get("read_bytes_before_report", 0)
    warnings: list[str] = []
    if total > SESSION_BUDGET_BYTES:
        warnings.append(f"累计读量 {total / 1024:.1f}KB >64KB")
    if bash_bytes > SESSION_BUDGET_BYTES:
        warnings.append(f"命令输出 {bash_bytes / 1024:.1f}KB >64KB")
    if bash_before > SESSION_BUDGET_BYTES:
        warnings.append(f"首报前命令输出 {bash_before / 1024:.1f}KB >64KB")
    if read_before > SESSION_BUDGET_BYTES:
        warnings.append(f"首报前读取 {read_before / 1024:.1f}KB >64KB")
    if large_reads:
        items = [f"{path}（{size / 1024:.1f}KB）"
                 for path, size in sorted(large_reads.items(),
                                          key=lambda item: item[1], reverse=True)[:5]]
        warnings.append(f"直读大文件 {len(large_reads)} 个（>20KB）：" + "；".join(items))
    if large_outputs:
        items = [f"{command}（{size / 1024:.1f}KB）"
                 for command, size in sorted(large_outputs.items(),
                                             key=lambda item: item[1], reverse=True)[:5]]
        warnings.append(f"命令输出过大 {len(large_outputs)} 条（>20KB）：" + "；".join(items))
    inline_hits = [command for command in summary.get("bash_commands", {}).values()
                   if INLINE_QUERY_CMD_RE.search(command)
                   and ORCHESTRATION_DATA_RE.search(command)]
    if inline_hits:
        warnings.append(
            f"内联脚本查编排数据 {len(inline_hits)} 条（T190）；改用 "
            "crew-read/crew-msg/crew-state 入口：" + "；".join(inline_hits[:3]))
    if anchored:
        if before > FIRST_REPORT_MAX_COMMANDS:
            warnings.append(f"首报前命令 {before} >4")
        if summary["dispatch_before_report"]:
            warnings.append("首报前派单：" + "；".join(summary["dispatch_commands"]))
        if history_warn and not summary.get("history_before_report"):
            warnings.append(
                "接手首报未查历史（T195）：先 `crew-read.py history <关键词>` "
                "并引用 commit/工单/回执")
        report_part = (f"首报前命令 {before}/{FIRST_REPORT_MAX_COMMANDS}（已首报）；"
                       f"首报前派单：{'是' if summary['dispatch_before_report'] else '无'}；"
                       f"首报前历史：{'已查' if summary.get('history_before_report') else '未查'}")
    else:
        report_part = "未检测到首报回执（首报前检查跳过）"
    if anchored_any and reads_before > FIRST_REPORT_MAX_READS:
        warnings.append(f"首报前直读文件 {reads_before} >{FIRST_REPORT_MAX_READS}")
    read_part = (f"直读 {summary.get('read_total', 0)} 个（首报前 {reads_before}，"
                 f"{read_before / 1024:.1f}KB）")
    output_part = (f"命令输出 {bash_bytes / 1024:.1f}KB"
                   f"（首报前 {bash_before / 1024:.1f}KB）")
    value = (f"累计 {total / 1024:.1f}KB（{summary['command_total']} 条命令；"
             f"{read_part}；{output_part}）；" + report_part)
    detail = "\n".join(warnings) or ("正常" if anchored_any else "正常（首报前检查跳过）")
    return _check("session", available=True, ok=not warnings, value=value,
                  source=source, detail=detail)


def check_helm_name(root: Path, crew: Path | None, crew_error: str = "") -> dict:
    """⑪ helm 名一致性（--ticket 时为第 12 个）：配置 `helm.agentName` 与
    registry 最新 role=helm（T102）。

    活 helm 以 dispatch registry 最新 `startedAt` 为准；registry 无 helm 记录
    （未启动/已清理）时跳过。不一致只 warn（附项，不改变退出码语义）。
    """
    if crew is None:
        return _crew_missing("helmname", crew_error)
    path = crew / "dispatch-agents.json"
    source = f"{path} + .crew/orchestration.json"
    try:
        registry = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return _check("helmname", available=True, ok=True,
                      value="registry 无 helm 记录（未启动或已清理），跳过",
                      source=str(path))
    except ValueError as exc:
        return _unavailable("helmname", f"registry 解析失败：{exc}", str(path))
    if not isinstance(registry, dict):
        return _unavailable("helmname", "registry 不是 JSON 对象", str(path))
    picked, reason = crew_identity.pick_registry_helm(registry)
    if picked is None:
        if reason == "registry 无 role=helm 记录":
            return _check("helmname", available=True, ok=True,
                          value="registry 无 helm 记录（未启动或已清理），跳过",
                          source=str(path))
        return _check("helmname", available=True, ok=False,
                      value=f"活 helm 无法唯一判定：{reason}", source=str(path),
                      detail="herdr agent list + registry 核实后清理重复/补 startedAt")
    active = picked.name
    try:
        configured = helm_agent_name.resolve_agent_name(
            root, crew_config.load_config(root))
    except Exception as exc:  # noqa: BLE001 - 配置异常按不可用展示，不崩
        return _unavailable("helmname", f"配置解析失败：{exc}", source)
    if configured == active:
        return _check("helmname", available=True, ok=True,
                      value=f"配置名与活 helm 一致：{configured}", source=source)
    return _check(
        "helmname", available=True, ok=False,
        value=f"配置 helm.agentName={configured} ≠ 活 helm {active}",
        source=source,
        detail=(f"运行 bash scripts/start-helm.sh 或完成交接；手动同步："
                f"python3 scripts/helm_agent_name.py --set {active} ."))


def _herdr_agents(herdr_bin: str = "herdr") -> list[dict] | None:
    return _herdr_items(herdr_bin, ["agent", "list"], "agents")


def locate_session_transcript(  # noqa: C901
        root: Path, projects_dir: Path | None = None,
        pane_id: str | None = None, agents: list[dict] | None = None,
        herdr_bin: str = "herdr") -> tuple[Path | None, str]:
    """按 HERDR_PANE_ID → agent_session.value 定位当前 claude session 的 JSONL。"""
    if pane_id is None:
        pane_id = os.environ.get("HERDR_PANE_ID", "")
    pane_id = pane_id.strip()
    if not pane_id:
        return None, "缺 HERDR_PANE_ID（非 herdr 工位或未注入）"
    if agents is None:
        agents = _herdr_agents(herdr_bin)
    if not agents:
        return None, "herdr agent list 不可用"
    match = next((item for item in agents
                  if str(item.get("pane_id") or "") == pane_id), None)
    if match is None:
        return None, f"herdr agent list 未找到 pane {pane_id}"
    session = match.get("agent_session") or {}
    agent_kind = str(session.get("agent") or match.get("agent") or "")
    if agent_kind != "claude":
        return None, f"当前会话非 claude（agent={agent_kind or '未知'}），无 JSONL transcript"
    session_id = str(session.get("value") or "").strip()
    if not session_id:
        return None, "agent_session 缺 session id"
    projects = Path(projects_dir) if projects_dir is not None else (
        Path.home() / ".claude" / "projects")
    try:
        roots = {Path(root).expanduser().resolve()}
    except (OSError, RuntimeError):
        roots = {Path(root)}
    candidates = [directory / f"{session_id}.jsonl"
                  for directory in crew_gitops.find_transcript_dirs(projects, roots)]
    try:
        candidates += sorted(projects.glob(f"*/{session_id}.jsonl"))
    except OSError:
        pass
    for candidate in candidates:
        if candidate.is_file():
            return candidate, ""
    return None, f"未找到 session {session_id[:8]} 的 transcript"


def _history_warn_enabled(root: Path) -> bool:
    """history.pickupWarn（默认 true）；读配置失败按开启处理。"""
    try:
        policy = crew_config.load_config(root).get("history")
    except (OSError, ValueError):
        return True
    return not (isinstance(policy, dict) and policy.get("pickupWarn") is False)


def check_session(root: Path, projects_dir: Path | None = None,
                  pane_id: str | None = None,
                  agents: list[dict] | None = None) -> dict:
    path, reason = locate_session_transcript(
        root, projects_dir=projects_dir, pane_id=pane_id, agents=agents)
    if path is None:
        return _unavailable("session", reason, "herdr agent list + session transcript")
    return check_session_budget(path, history_warn=_history_warn_enabled(root))


def _claim_warn_enabled(root: Path) -> bool:
    """occupancy.warnUnclaimed（默认 true）；读配置失败按开启处理。"""
    try:
        policy = crew_config.load_config(root).get("occupancy")
    except (OSError, ValueError):
        return True
    return not (isinstance(policy, dict)
                and policy.get("warnUnclaimed") is False)


def check_claim(root: Path, crew: Path | None,
                crew_error: str = "") -> dict:
    """T98/O1：改动路径无对应占用 → 需关注（warn，不改变退出码语义）。

    与 doctor `claim.coverage` 同口径（同一 `crew_util.claim_coverage`）：
    按改动路径 vs 占用键比对，`.planning/**` 与派生看板不计入；覆盖
    「已启动工位开工未 claim」：每轮 preflight 即可看到未覆盖清单。
    """
    if crew is None:
        return _crew_missing("claim", crew_error)
    if not _claim_warn_enabled(root):
        return _check("claim", available=True, ok=True,
                      value="已配置关闭（occupancy.warnUnclaimed=false）",
                      source="仓库配置")
    source = str(crew / "occupancy.json")
    coverage = crew_util.claim_coverage(
        root, crew, exempt=crew_config.claim_exempt_paths(root))
    status, changed = coverage["status"], coverage["changed"]
    if status == "skip":
        return _check("claim", available=True, ok=True,
                      value="不适用（非 git 项目，跳过）", source=source)
    if status == "clean":
        return _check("claim", available=True, ok=True,
                      value=f"{coverage['reason']}，无需占用声明",
                      source=source)
    held = coverage["held"]
    if status == "claimed":
        return _check("claim", available=True, ok=True,
                      value=(f"改动 {len(changed)} 项均有占用"
                             f"（占用记录 {len(held)} 条）"), source=source)
    uncovered = coverage["uncovered"]
    sample = " ".join(uncovered[:5])
    detail = (
        f"未覆盖改动（{len(uncovered)} 项，样例）：{sample}\n"
        "提示：写前在对应仓库执行 python3 scripts/crew-ticket.py claim "
        "--owner <工位> " + " ".join(uncovered[:3]) + " 声明占用（O1），"
        "写完 release（O3）。")
    return _check("claim", available=True, ok=False,
                  value=(f"改动 {len(changed)} 项，未覆盖 {len(uncovered)} 项"
                         f"（样例：{sample}）"),
                  source=source, detail=detail)



def check_layout(root: Path) -> dict:
    """T249：旧 `.git/crew`、旧配置路径、旧 runtime 角色文件残留检查（warn 附项）。"""
    problems: list[str] = []
    patterns = (".qoder/agents/crew/*.md", ".qoder/agents/*.md",
                ".qoder/agents/custom/*.md", ".opencode/agent/crew-*.md",
                ".opencode/agent/*.md", ".claude/agents/crew-*.md",
                ".claude/agents/*.md")
    legacy: list[str] = []
    for pattern in patterns:
        legacy.extend(path.relative_to(root).as_posix()
                      for path in root.glob(pattern) if path.is_file())
    if legacy:
        problems.append(f"旧 runtime 角色文件 {len(legacy)} 个（如 {sorted(legacy)[0]}）")
    if (root / ".planning/orchestration.json").is_file():
        problems.append("配置仍在旧路径 .planning/orchestration.json")
    if (root / ".git/crew").exists():
        problems.append("旧运行状态目录 .git/crew 残留")
    if problems:
        return _check(
            "layout", available=True, ok=False,
            value="；".join(problems[:5]),
            source=str(root),
            detail=("迁移：python3 scripts/init.py --yes；"
                    "说明见 references/role-extension.md"),
        )
    return _check("layout", available=True, ok=True,
                  value=".crew 统一布局（无旧残留）", source=str(root))


