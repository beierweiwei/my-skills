#!/usr/bin/env python3
"""过夜值守（bootstrap）：总舵停摆时叫醒它。v2 的 crew-guard.py 完成后由总舵替换。"""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

ROOT = Path("/home/wjj/projects/crew-orchestrator")
WS_LABEL = "crew-orchestrator"
HELM = "helm-crew-orchestrator"
PLAN_DIR = ROOT / ".planning/2026-11-09-crew-v2"
DONE = PLAN_DIR / "DONE"
LOG = ROOT / ".crew/night-guard.log"
INTERVAL = 300
DEBOUNCE = 2
ENGINE_ERROR_LIMIT = 3
ENGINE_CIRCUIT_SECONDS = 600
ENGINE_STATE = {"error_streak": 0, "circuit_until": 0.0}
NIGHT_STATE_FILE = "night-guard-state.json"


def herdr_json(args: list[str]) -> dict:
    p = subprocess.run(
        ["herdr", *args],
        text=True,
        capture_output=True,
        env={**os.environ, "HERDR_ENV": "1"},
        check=False,
    )
    if p.returncode != 0:
        return {}
    try:
        return json.loads(p.stdout).get("result", {})
    except ValueError:
        return {}


def herdr_agents() -> list[dict]:
    return herdr_json(["agent", "list"]).get("agents", [])


def workspace_id() -> str:
    for w in herdr_json(["workspace", "list"]).get("workspaces", []):
        if w.get("label") == WS_LABEL:
            return str(w.get("workspace_id") or "")
    return ""


def find_helm(agents: list[dict], ws_id: str) -> dict | None:
    for a in agents:
        if a.get("name") == HELM:
            return a
    for a in agents:
        name = str(a.get("name") or "")
        if ws_id and str(a.get("workspace_id")) == ws_id and name.startswith("helm-"):
            return a
    return None


def resolve_crew_dir(root: Path) -> Path:
    """与 guard 同口径解析 crew 目录（git-common-dir/crew）。"""
    try:
        import crew_paths
        return crew_paths.crew_dir(root)
    except Exception:  # noqa: BLE001 - 非 git/解析失败按历史目录
        return root / ".crew"


def load_engine_state(crew_dir: Path) -> dict:
    """加载持久化熔断状态；缺失/损坏按清零（不阻断值守）。"""
    try:
        data = json.loads((Path(crew_dir) / NIGHT_STATE_FILE)
                          .read_text(encoding="utf-8"))
        return {"error_streak": int(data.get("error_streak") or 0),
                "circuit_until": float(data.get("circuit_until") or 0.0)}
    except (OSError, ValueError, AttributeError, TypeError):
        return {"error_streak": 0, "circuit_until": 0.0}


def save_engine_state(crew_dir: Path, state: dict | None = None) -> None:
    state = state if state is not None else ENGINE_STATE
    try:
        import crew_util
        crew_util.atomic_write_json(Path(crew_dir) / NIGHT_STATE_FILE,
                                    {"version": 1, **state})
    except Exception:  # noqa: BLE001 - 状态写失败不阻断值守
        pass


def engine_allowed(root: Path, now: float,
                   crew_dir: Path | None = None) -> bool:
    """night 引擎门控；熔断期回退旧 prompt，恢复后重新接管。"""
    until = float(ENGINE_STATE.get("circuit_until") or 0)
    if until:
        if now < until:
            return False
        ENGINE_STATE["circuit_until"] = 0.0
        if crew_dir is not None:
            save_engine_state(crew_dir)
        log("夜巡引擎熔断恢复，重新接管")
    try:
        import crew_wake_nightguard as night
        return night.owns(root)
    except Exception:  # noqa: BLE001
        return False


def record_engine_error(now: float, crew_dir: Path | None = None) -> None:
    ENGINE_STATE["error_streak"] = int(ENGINE_STATE["error_streak"]) + 1
    if ENGINE_STATE["error_streak"] >= ENGINE_ERROR_LIMIT:
        ENGINE_STATE["circuit_until"] = now + ENGINE_CIRCUIT_SECONDS
        streak = ENGINE_STATE["error_streak"]
        ENGINE_STATE["error_streak"] = 0
        log(f"夜巡引擎连续 {streak} 次异常，熔断回退旧路径 "
            f"{ENGINE_CIRCUIT_SECONDS}s")
    if crew_dir is not None:
        save_engine_state(crew_dir)


def prompt_helm(helm_name: str, msg: str) -> bool:
    """旧/引擎共用的 herdr 注入原语；返回是否成功。"""
    proc = subprocess.run(
        ["herdr", "agent", "prompt", helm_name, msg],
        env={**os.environ, "HERDR_ENV": "1"},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return proc.returncode == 0


def log(msg: str) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(f"[{time.strftime('%m-%d %H:%M')}] {msg}\n")


def main() -> int:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    lock = (ROOT / ".crew/night-guard.lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return 0

    idle = 0
    idle_since: float | None = None
    crew_dir = resolve_crew_dir(ROOT)
    ENGINE_STATE.update(load_engine_state(crew_dir))
    log("guard start")
    while not DONE.exists():
        agents = herdr_agents()
        ws_id = workspace_id()
        helm = find_helm(agents, ws_id)
        helm_name = str(helm.get("name")) if helm else HELM
        helm_status = str(helm.get("agent_status") or "unknown") if helm else "missing"
        working = 0
        for a in agents:
            if helm and a.get("pane_id") == helm.get("pane_id"):
                continue
            if a.get("agent_status") != "working":
                continue
            cwd = str(a.get("cwd") or a.get("foreground_cwd") or "")
            if (ws_id and str(a.get("workspace_id")) == ws_id) or cwd.startswith(str(ROOT)):
                working += 1

        if helm and working == 0 and helm_status in {"idle", "done", "unknown"}:
            idle += 1
        else:
            idle = 0

        if idle == 1 and idle_since is None:
            idle_since = time.time()
        elif idle == 0:
            idle_since = None

        if idle >= DEBOUNCE:
            msg = (
                "继续推进稳定编排 v2：读 .planning/2026-11-09-crew-v2/progress.md 的 Next Step，"
                "按 decisions.md 执行；每批测试绿才进下一批；完成则写 MORNING-REPORT.md 并创建 "
                ".planning/2026-11-09-crew-v2/DONE。不要询问 Captain；红线项写 ⏸。"
            )
            wake_now = time.time()
            since = idle_since if idle_since is not None else wake_now
            engine = engine_allowed(ROOT, wake_now, crew_dir)
            if engine:
                try:
                    import crew_wake_nightguard as night
                    night.process(
                        ROOT, crew_dir=crew_dir, helm=helm_name,
                        idle_since=since, status=helm_status, message=msg,
                        prompt_fn=prompt_helm, now=wake_now)
                    ENGINE_STATE["error_streak"] = 0
                    save_engine_state(crew_dir)
                    log(f"ENGINE WAKE {helm_name} "
                        f"(working={working} status={helm_status})")
                except Exception as exc:  # noqa: BLE001 - 审计+告警不静默
                    log(f"夜巡引擎异常：{type(exc).__name__}: {exc}")
                    record_engine_error(wake_now, crew_dir)
                    try:
                        night.audit_error(crew_dir, helm_name, since,
                                          type(exc).__name__)
                        night.notify_error(crew_dir, helm_name, since,
                                           wake_now)
                    except Exception:  # noqa: BLE001
                        pass
            else:
                prompt_helm(helm_name, msg)
                log(f"WAKE {helm_name} "
                    f"(working={working} status={helm_status})")
            idle = 0
            idle_since = None
        time.sleep(INTERVAL)
    log("DONE detected, guard exit")
    return 0


if __name__ == "__main__":
    sys.exit(main())
