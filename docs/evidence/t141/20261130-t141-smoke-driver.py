#!/usr/bin/env python3
"""T141 隔离真机冒烟：真实 crew-guard 长驻进程 + 假 herdr（不碰现役）。

可复跑入口（本文件为证据脚本，非受管脚本）：
    python3 docs/evidence/t141/20261130-t141-smoke-driver.py

做两件事：
1. 复制技能源 scripts/*.py 到临时目录（仅把 STALL_MIN_SECONDS 调成 5s 短测，
   算法与其余代码原样）；
2. 隔离 repo/crew-dir + 假 herdr 启动长驻 guard，制造「done + 无回执 +
   completion_seq 不变」，断言限次重投 2 次后 notify 升级一次、不再重投。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

WORKTREE = Path(__file__).resolve().parents[3]
DEFAULT_SKILL = WORKTREE / "repos" / "local" / "engineering" / "agent-crew"
SLEEP_SECONDS = 70

FAKE_HERDR = r'''#!/usr/bin/env python3
import json, os, sys
base = os.environ["FAKE_HERDR_DIR"]
args = sys.argv[1:]
with open(os.path.join(base, "state.json"), encoding="utf-8") as handle:
    state = json.load(handle)
def out(obj):
    print(json.dumps(obj, ensure_ascii=False))
if args[:2] == ["agent", "list"]:
    out({"result": {"agents": state.get("agents", [])}})
elif args[:2] == ["pane", "list"]:
    out({"result": {"panes": state.get("panes", [])}})
elif args[:2] == ["agent", "prompt"]:
    with open(os.path.join(base, "prompts.log"), "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"agent": args[2],
                                 "message": " ".join(args[3:])},
                                ensure_ascii=False) + "\n")
    sys.exit(0)
elif args[:1] == ["notification"]:
    with open(os.path.join(base, "notifications.log"), "a",
              encoding="utf-8") as handle:
        handle.write(" ".join(args) + "\n")
    sys.exit(0)
elif args[:2] == ["agent", "explain"]:
    out({})
elif args[:2] == ["pane", "process-info"]:
    out({"result": {"process_info": {}}})
elif args[:2] == ["tab", "list"]:
    out({"result": {"tabs": []}})
elif args[:2] == ["pane", "read"]:
    print("")
else:
    out({"result": {}})
'''


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skill-root", default=str(DEFAULT_SKILL))
    args = parser.parse_args()
    skill = Path(args.skill_root).resolve()
    tmp = Path(tempfile.mkdtemp(prefix="t141-smoke-"))
    proc = None
    try:
        # 1) 临时技能副本：只改阈值常量，算法/其余代码原样。
        scripts = tmp / "scripts"
        scripts.mkdir()
        for path in (skill / "scripts").glob("*.py"):
            shutil.copy2(path, scripts / path.name)
        guard = scripts / "crew-guard.py"
        text = guard.read_text(encoding="utf-8")
        patched, count = re.subn(r"^STALL_MIN_SECONDS = 180$",
                                 "STALL_MIN_SECONDS = 5", text, flags=re.M)
        if count != 1:
            print(json.dumps({"ok": False, "error": "常量替换失败", "count": count}))
            return 2
        guard.write_text(patched, encoding="utf-8")

        # 2) 隔离项目 + 假 herdr。
        repo, bin_dir, fake = tmp / "repo", tmp / "bin", tmp / "fake"
        for folder in (repo / ".planning" / "portfolio", bin_dir, fake):
            folder.mkdir(parents=True, exist_ok=True)
        herdr = bin_dir / "herdr"
        herdr.write_text(FAKE_HERDR, encoding="utf-8")
        herdr.chmod(0o755)
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=False)
        (repo / ".planning" / "orchestration.json").write_text(json.dumps({
            "projectId": "smoke", "helm": {"agentName": "helm-1"},
            "guard": {"wakeMode": "interrupt", "wakeCooldownMinutes": 1,
                      "pendingHeartbeatMinutes": 1, "helmMissingRounds": 60},
        }), encoding="utf-8")
        # T104 去重冒烟：🔁 形态应识别不告警；未知形态每状态只告警一次。
        (repo / ".planning" / "portfolio" / "task_plan.md").write_text(
            "# Task Plan: smoke\n\n## Backlog\n\n"
            "| # | 目标 | P | 依赖 | 阻塞 |\n|---|---|---|---|---|\n"
            "| T92 | 部分失效样例 | P2 | - | 🔁 部分失效（占位说明） |\n"
            "| T129 | 并入样例 | P2 | - | 🔁 并入 T130（占位说明） |\n"
            "| T7 | 未知形态样例 | P2 | - | 待定占位 |\n",
            encoding="utf-8")
        crew = repo / ".git" / "crew"
        crew.mkdir(parents=True, exist_ok=True)
        (crew / "dispatch-agents.json").write_text(json.dumps({
            "worker-1": {"role": "builder", "pane": "pane-worker"},
            "helm-1": {"role": "helm", "pane": "pane-helm"},
        }), encoding="utf-8")
        # 缺 cwd：/tmp 夹具会被 is_probe_agent 误判，缺失按归属包含（同 T47 夹具）。
        agents = [
            {"name": "helm-1", "agent_status": "idle", "pane_id": "pane-helm"},
            {"name": "worker-1", "agent_status": "done",
             "pane_id": "pane-worker", "completion_seq": 10},
        ]
        panes = [{"pane_id": "pane-helm", "focused": False},
                 {"pane_id": "pane-worker", "focused": False}]
        (fake / "state.json").write_text(json.dumps(
            {"agents": agents, "panes": panes}), encoding="utf-8")
        start = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 30))
        (crew / "agent-log.jsonl").write_text(json.dumps({
            "ts": start, "action": "start", "agent": "worker-1",
            "result": "ok"}) + "\n", encoding="utf-8")
        env = {**os.environ, "HERDR_ENV": "1",
               "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
               "FAKE_HERDR_DIR": str(fake)}
        proc = subprocess.Popen(
            [sys.executable, str(guard), "--root", str(repo),
             "--crew-dir", str(crew), "--helm", "helm-1", "--interval", "6"],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(SLEEP_SECONDS)

        prompts = []
        pfile = fake / "prompts.log"
        if pfile.exists():
            prompts = [json.loads(line) for line in
                       pfile.read_text(encoding="utf-8").splitlines() if line]
        notes = []
        nfile = fake / "notifications.log"
        if nfile.exists():
            notes = [line for line in nfile.read_text(encoding="utf-8").splitlines()
                     if line]
        logs = (crew / "guard.log").read_text(encoding="utf-8") \
            if (crew / "guard.log").exists() else ""
        stalls = [p for p in prompts if "继续执行" in p["message"]]
        relogs = [line for line in logs.splitlines() if "停滞重投" in line]
        escalations = [line for line in logs.splitlines() if "升级通知" in line]
        backlog_warnings = [line for line in logs.splitlines()
                            if "Backlog 状态告警" in line]
        result = {
            "ok": (len(stalls) == 2 and len(relogs) >= 3
                   and any("停滞升级" in note for note in notes)
                   and len(escalations) == 1
                   and len(backlog_warnings) == 1
                   and "T7" in backlog_warnings[0]
                   and not any("T92" in line or "T129" in line
                               for line in backlog_warnings)),
            "stallPrompts": len(stalls),
            "stallLogs": relogs,
            "escalationLogs": escalations,
            "backlogWarnings": backlog_warnings,
            "notifications": notes,
        }
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return 0
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
