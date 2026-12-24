"""crew start-helm：原 scripts/start-helm.sh 逻辑并入（P3）。

一键启动总舵（helm）。重复执行安全：已在运行则提示并退出。tab create / start /
prompt / pane close 全部走 `crew dispatch` 包内入口，不手拼 scripts/ 路径、
不子进程调壳；启动后确保值守 guard 在跑（零参数后台拉起，单实例锁兜底）。

用法：crew start-helm [--root DIR]
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from ..core import helm_agent_name as helm_name
from ..core import herdr_cli
from ..core import paths as crew_paths
from ..core import util as crew_util
from ..dispatch import cli as dispatch_cli

GUARD_WAIT_POLLS = 25
GUARD_WAIT_INTERVAL = 0.2
HANDOFF_MESSAGE = "\n".join([
    "接手总舵。首报前 ≤2 命令：1) crew handoff read --json --strict（读交接快照 .planning/<flow>/handoff-state.md；>1 活跃流同批读 portfolio 索引 ≤2KB + 快照 ≤2 份，单流不读 portfolio）；快照是唯一交接状态源；2) 仅当快照缺 pending_receipts 时，读指定回执前 ≤3 条（每条 ≤1KB），不跑 crew msg ls 全量。命令 1 输出的 handoff_read_bytes=<n> 是实际读取字节，首报原样引用，不自报。"  # noqa: E501
    "首报协议（R2）：只回「已收工单/无」+ handoff_read_bytes=<n>，不派新活；首报格式不变：状态/Next Step/待回执与待 Captain ≤3 放到首报后增量（§4.4）。"  # noqa: E501
    "读取范围（硬）：快照 + 指定回执 + <crew-dir>/guard.handoff；禁止 --digest --boot / history / process-index 作为首报必读；禁整读 >20KB、看板/progress/task_plan/feedback/findings/历史流 plan；长输出落文件。"  # noqa: E501
    "读取预算（硬）：单流 ≤8.5KB（快照 5 + 回执 3 + ctx 0.5）；多流 ≤9.5KB（portfolio 2 + 快照 2×2 + 回执 3 + ctx 0.5）；输出 ≤1KB；累计 >64KB 停手收口。"  # noqa: E501
    "degraded：快照缺失/过期按白名单 guard.handoff 2 + Next Step 1 + process-index 1 + 回执 3 + ctx 0.5 ≤8KB、命令 ≤3；连续 2 次接班仍无效（fail_closed=true）停止派活并报 Captain 重生成快照。"  # noqa: E501
    "ctx 门限：首报 50k 仅告警；helm.ctxWarn 0.4 停新活、ctxHandoff 0.6 交接。"  # noqa: E501
    "首报后最小读取（硬）：直接按快照行动；禁全量勘探——禁读技能源码/references/cheatsheet/脚本实现、禁 `crew --help`/子命令 help 探索、禁全量 grep inbox/dispatch-ledger/plan、禁 `git show`/diff 历史、禁重复 cat 快照/handoff.md、禁 `herdr agent list|pane list|tab list|agent read` 全量；补查只用 `crew ops handoff status --json`/`crew plan status --brief`/`grep -n`+Read ≤2KB；首轮新增读取 ≤24KB，超限先按快照行动；herdr 仅排障证据：crew 查询无法判定且有明确目标时定向只读单 pane（`herdr agent read <pane> --lines N` 小窗），日常/交接后不读 herdr。"  # noqa: E501
]) + "\n"

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="crew start-helm",
        description=("一键启动总舵（helm）。重复执行安全：已在运行则提示并退出；"
                     "启动后确保值守 guard 在跑。"),
    )
    parser.add_argument("--root", default=".", help="项目根（默认 cwd）")
    return parser


def _die(message: str) -> int:
    print(f"错误：{message}", file=sys.stderr)
    return 1


def _guard_pid(root: Path) -> int | None:
    """值守 guard 存活探测：输出 pid 并返回；未运行/pid 不活返回 None。"""
    try:
        crew = crew_paths.crew_dir(root)
        lines = (crew / "guard.lock").read_text(
            encoding="utf-8", errors="replace").splitlines()
        pid = int(lines[0].strip()) if lines and lines[0].strip() else 0
    except (OSError, ValueError, crew_paths.CrewPathsError):
        return None
    if pid <= 0 or not crew_util.pid_alive(pid):
        return None
    return pid


def _ensure_guard(root: Path) -> int:
    """确保 guard 在跑：已在运行直接复用；否则零参数后台拉起（单实例锁兜底）。"""
    pid = _guard_pid(root)
    if pid is not None:
        print(f"值守 guard：pid {pid}（已在运行）")
        return 0
    try:
        subprocess.Popen(  # noqa: S603
            [sys.executable, "-m", "crew_cli", "guard", "--root", str(root)],
            cwd=str(root), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    except OSError:
        pass
    for _ in range(GUARD_WAIT_POLLS):
        pid = _guard_pid(root)
        if pid is not None:
            print(f"值守 guard：pid {pid}（已启动）")
            return 0
        time.sleep(GUARD_WAIT_INTERVAL)
    return _die("值守 guard 启动失败（见 <crew-dir>/guard.log；复查："
                "crew doctor --only runtime.guard）")


def _sync_agent_name(root: Path, agent_name: str) -> None:
    """把本次实际启动名写回配置 helm.agentName（失败只告警不阻断启动）。"""
    try:
        helm_name.write_agent_name(root, agent_name)
    except (ValueError, OSError):
        print("警告：helm.agentName 写入失败，配置未更新（检查 .crew/orchestration.json）",
              file=sys.stderr)


def _helm_running(agent_name: str) -> bool:
    try:
        agents = herdr_cli.agents()
    except herdr_cli.HerdrError:
        return False
    return any(isinstance(agent, dict) and agent.get("name") == agent_name
               for agent in agents)


def _run_dispatch(root: Path, argv: list[str]) -> tuple[int, str]:
    """包内调用 dispatch CLI：捕获 stdout、stderr 直通，返回 (rc, stdout)。"""
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            rc = int(dispatch_cli.main(["--root", str(root), *argv]))
    except SystemExit as exc:
        rc = int(exc.code or 0)
    return rc, out.getvalue()


def _close_pane(root: Path, pane: str) -> None:
    _run_dispatch(root, ["pane", "close", "--pane", pane])


def _extract_pane(output: str) -> str:
    try:
        data = json.loads(output)
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    pane = data.get("pane")
    return pane if isinstance(pane, str) else ""


def _send_handoff(root: Path, agent_name: str, tab_label: str) -> int:
    fd, path = tempfile.mkstemp(prefix="helm-handoff-msg-", suffix=".md")
    try:
        os.close(fd)
        Path(path).write_text(HANDOFF_MESSAGE, encoding="utf-8")
        rc, _ = _run_dispatch(root, [
            "prompt", "--agent", agent_name, "--message-file", path,
            "--dedupe-key", f"start-helm:{agent_name}", "--replay",
        ])
    finally:
        Path(path).unlink(missing_ok=True)
    if rc != 0:
        return _die(f"接手指令发送失败（crew dispatch prompt）。到 tab「{tab_label}」手动输入。")
    return 0


def _launch_helm(root: Path, agent_name: str, tab_label: str) -> int:
    rc, out = _run_dispatch(root, [
        "tab", "create", "--cwd", str(root), "--label", tab_label, "--no-focus",
    ])
    if rc != 0:
        return _die("创建 tab 失败（经 crew dispatch tab create）。")
    pane = _extract_pane(out)
    if not pane:
        return _die(f"解析 pane 失败：{out.strip()}")
    rc, _ = _run_dispatch(root, ["start", "--role", "helm", "--pane", pane])
    if rc != 0:
        _close_pane(root, pane)
        return _die(
            "启动总舵失败（crew dispatch start）。检查 herdr server、qodercli 与命名"
            "冲突后重试。（2.2.32/T76：模型/权限模式由 orchestration.json agents "
            "解析，不再手传）")
    rc = _send_handoff(root, agent_name, tab_label)
    if rc != 0:
        return rc
    _sync_agent_name(root, agent_name)
    print(f"总舵已启动：tab「{tab_label}」，agent {agent_name}，pane {pane}")
    print(f"切过去：herdr agent focus {agent_name}")
    rc = _ensure_guard(root)
    if rc != 0:
        return rc
    print(f"停止：  crew dispatch close --root {root} --agent {agent_name}")
    return 0


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(raw)
    root = Path(args.root).expanduser().resolve()
    cfg = helm_name.load_config(root)
    agent_name = helm_name.resolve_agent_name(root, cfg)
    tab_label = str(helm_name.get(cfg, "helm", "tabLabel", default="总舵"))
    if _helm_running(agent_name):
        print(f"总舵已在运行（agent {agent_name}）。切过去：herdr agent focus {agent_name}")
        _sync_agent_name(root, agent_name)
        return _ensure_guard(root)
    return _launch_helm(root, agent_name, tab_label)
