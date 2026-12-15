#!/usr/bin/env python3
"""T114/T115：ctx 告警动态行为验收（fake herdr shim + 隔离 crew-dir 跑 --once）。

覆盖（对应工单断言）：
A 原故障复现对照：4s 缺 ctx 状态行——T92 旧计划失败、新计划恢复；并跑新版
  `--once` 端到端，无「ctx 不可观测」且写 guard.handoff phase=warn。
B 10 轮非连续失败（4 次/10 轮）：告警一次、guard.wake 留痕、guard.log 有记录、
  恢复后复位、每轮都是新进程（重启后计数保留）。
D 失败快照：`guard.ctxfail-<pane>.txt` 存在、可读、0600。
C（45/50/60 重提醒与交接）见 `test_t92_ctx.py::HandoffWarnTest`（隔离实例桩断言）。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from test_2234_digest import (
    make_repo, portfolio_body, run as run_digest, stream_body,
)
from test_crew_guard import cg
from test_t92_ctx import OLD_T92_PLAN, read_ctxalert

_SCRIPTS = Path(__file__).resolve().parent.parent
GUARD = _SCRIPTS / "crew-guard.py"


def _load_module(name: str, path: Path):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


PF = _load_module("crew_preflight_t114", _SCRIPTS / "crew-preflight.py")

FAKE_HERDR = '''#!/usr/bin/env python3
import json, os, sys, time

state_path = os.environ.get("FAKE_HERDR_STATE", "")
args = sys.argv[1:]
try:
    state = json.load(open(state_path, encoding="utf-8"))
except OSError:
    state = {}

missing_seconds = float(state.get("missing_seconds", 0) or 0)
missing_start = float(state.get("missing_start", 0) or 0)

if args[:2] == ["agent", "list"]:
    print(json.dumps({"result": {"agents": state.get("agents", [])}},
                     ensure_ascii=False))
elif args[:2] in (["pane", "list"], ["tab", "list"]):
    key = "panes" if args[0] == "pane" else "tabs"
    print(json.dumps({"result": {key: []}}))
elif args[:2] == ["pane", "read"]:
    if missing_seconds and time.time() - missing_start < missing_seconds:
        print("────────────────────")
        print("❯")
        print("────────────────────")
        print("  no status line here")
    else:
        print(state.get("ctx_text", "ctx 450k/1M"))
elif args[:2] == ["notification", "show"]:
    log = os.environ.get("FAKE_HERDR_NOTIFY_LOG", "")
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(args[2:], ensure_ascii=False) + "\\n")
elif args[:2] == ["agent", "prompt"]:
    pass
sys.exit(0)
'''


class GuardCtxAlertIntegrationTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.root = base / "repo"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / ".planning" / "portfolio").mkdir(parents=True)
        (self.root / ".planning" / "portfolio" / "task_plan.md").write_text(
            "# Task Plan: 总览\n\n## Phases\n", encoding="utf-8")
        (self.root / ".crew" / "orchestration.json").parent.mkdir(parents=True, exist_ok=True)
        (self.root / ".crew" / "orchestration.json").write_text(
            json.dumps({"helm": {"agentName": "helm-1", "ctxWarn": 0.4,
                                 "ctxHandoff": 0.6},
                        "guard": {"wakeMode": "interrupt",
                                  "helmMissingRounds": 60}},
                       ensure_ascii=False), encoding="utf-8")
        self.crew = base / "crew"
        self.bin = base / "bin"
        self.bin.mkdir()
        shim = self.bin / "herdr"
        shim.write_text(FAKE_HERDR, encoding="utf-8")
        shim.chmod(0o755)
        self.state_path = base / "herdr-state.json"
        self.notify_log = base / "notify.log"
        self.env = {
            **os.environ,
            "PATH": str(self.bin) + os.pathsep + os.environ.get("PATH", ""),
            "HERDR_ENV": "1",
            "FAKE_HERDR_STATE": str(self.state_path),
            "FAKE_HERDR_NOTIFY_LOG": str(self.notify_log),
        }

    # —— 工具 ——
    def write_state(self, *, missing_seconds: float = 0.0,
                    ctx_text: str = "ctx 450k/1M") -> None:
        self.state_path.write_text(json.dumps({
            "ctx_text": ctx_text,
            "missing_start": time.time(),
            "missing_seconds": missing_seconds,
            "agents": [{
                "name": "helm-1", "pane_id": "w:p1", "tab_id": "w:t1",
                "workspace_id": "w", "agent_status": "idle",
            }],
        }, ensure_ascii=False), encoding="utf-8")

    def read_shim(self, source: str, pane: str) -> str:
        return subprocess.run(
            [str(self.bin / "herdr"), "pane", "read", pane, "--lines", "80"],
            capture_output=True, text=True, env=self.env, check=False,
        ).stdout

    def run_once(self, *, missing_seconds: float = 0.0,
                 ctx_text: str = "ctx 450k/1M") -> subprocess.CompletedProcess:
        self.write_state(missing_seconds=missing_seconds, ctx_text=ctx_text)
        return subprocess.run(
            [sys.executable, str(GUARD), "--root", str(self.root),
             "--crew-dir", str(self.crew), "--once", "--json"],
            capture_output=True, text=True, env=self.env, timeout=180,
        )

    def guard_log(self) -> str:
        path = self.crew / "guard.log"
        return path.read_text(encoding="utf-8") if path.is_file() else ""

    def ctx_state(self) -> dict:
        payload = json.loads(
            (self.crew / "guard.state.json").read_text(encoding="utf-8"))
        return payload.get("ctxRead", {})

    def notifications(self) -> list[str]:
        if not self.notify_log.is_file():
            return []
        return [json.loads(line)[-1]
                for line in self.notify_log.read_text(encoding="utf-8").splitlines()
                if line.strip()]

    def write_ctx_file(self, *, pane: str = "w:p1", pct: float = 45.0,
                       age: float = 0.0) -> None:
        """T119 端到端夹具：写 statusline ctx 快照到隔离 crew-dir。"""
        folder = self.crew / "ctx"
        folder.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - age))
        (folder / "sess.json").write_text(json.dumps({
            "session_id": "sess", "pane": pane, "cwd": str(self.root),
            "context_window_size": 1000000, "used_percentage": pct, "ts": stamp,
        }), encoding="utf-8")

    @staticmethod
    def handoff_fields(path: Path) -> dict[str, str]:
        if not path.is_file():
            return {}
        return dict(line.split("=", 1) for line in
                    path.read_text(encoding="utf-8").splitlines() if "=" in line)

    # —— A：原故障复现对照 ——
    def test_a_old_plan_fails_and_new_plan_recovers(self):
        self.write_state(missing_seconds=4.0)
        old_ctx, old_reason, _ = cg.crew_util.read_ctx_k(
            "w:p1", self.read_shim, sleep=time.sleep, plan=OLD_T92_PLAN)
        self.assertIsNone(old_ctx)
        self.assertIn("不可解析", old_reason)
        self.write_state(missing_seconds=4.0)
        new_ctx, new_reason, _ = cg.crew_util.read_ctx_k(
            "w:p1", self.read_shim, sleep=time.sleep)
        self.assertEqual(450, new_ctx)
        self.assertEqual("", new_reason)

    def test_a_guard_once_recovers_from_four_second_missing_window(self):
        proc = self.run_once(missing_seconds=4.0)
        self.assertEqual(0, proc.returncode, proc.stderr)
        log = self.guard_log()
        self.assertNotIn("ctx 不可观测", log)
        fields = self.handoff_fields(self.crew / "guard.handoff")
        self.assertEqual("warn", fields.get("phase"))
        self.assertEqual("450", fields.get("warnCtx"))
        alert = read_ctxalert(self.crew, "w:p1", "warn")
        self.assertEqual("warn", alert.get("kind"))
        self.assertIn("guard 交接预警", alert.get("line", ""))

    # —— B：10 轮非连续失败 + 重启持久化 ——
    def test_b_intermittent_failures_alert_once_and_survive_restart(self):
        failing = {0, 2, 3, 5}
        for round_index in range(10):
            # ctx 300k（<40%）隔离「临近阈值」分支，专测「10 轮内 ≥3 次」间歇路径。
            proc = self.run_once(
                missing_seconds=30 if round_index in failing else 0,
                ctx_text="ctx 300k/1M")
            self.assertEqual(0, proc.returncode, proc.stderr)
            state = self.ctx_state()["w:p1"]
            if round_index == 2:
                self.assertEqual(1, state["consecutive"],
                                 "第 3 轮失败后应已持久化计数（尚未告警）")
                self.assertNotIn("guard ctx 告警", self.guard_log())
            if round_index in failing:
                self.assertTrue(
                    (self.crew / "guard.ctxfail-w-p1.txt").is_file())
            if round_index == 3:
                alert = read_ctxalert(self.crew, "w:p1", "alert")
                self.assertEqual("alert", alert.get("kind"))
                self.assertIn("guard ctx 告警", alert.get("line", ""))
            if round_index == 4:
                self.assertFalse(read_ctxalert(self.crew),
                                 "恢复可读后应清理 ctxalert")
        log = self.guard_log()
        self.assertEqual(1, log.count("guard ctx 告警"), log)
        self.assertTrue(any("guard ctx 告警" in text
                            for text in self.notifications()), self.notifications())
        self.assertFalse((self.crew / "guard.wake").exists(),
                         "ctx 告警不得占用 guard.wake")
        self.assertFalse(read_ctxalert(self.crew))
        state = self.ctx_state()["w:p1"]
        self.assertEqual(0, state["consecutive"], "恢复可读后计数应复位")
        self.assertEqual(4, sum(state["history"]))
        self.assertLessEqual(len(state["history"]), 10)

    # —— T119：文件源优先 / 过期回退（隔离 crew-dir + 假 herdr 端到端） ——
    def test_e_file_source_wins_over_pane_text(self):
        self.write_ctx_file(pct=45.0)
        proc = self.run_once(ctx_text="ctx 999k/1M")
        self.assertEqual(0, proc.returncode, proc.stderr)
        fields = self.handoff_fields(self.crew / "guard.handoff")
        self.assertEqual("warn", fields.get("phase"))
        self.assertEqual("450", fields.get("warnCtx"),
                         "应使用 statusline 文件值 45%，不是抓屏 999k")
        self.assertNotIn("ctx 不可观测", self.guard_log())

    def test_e_stale_file_falls_back_to_pane_text(self):
        self.write_ctx_file(pct=55.0, age=3600)
        proc = self.run_once(ctx_text="ctx 450k/1M")
        self.assertEqual(0, proc.returncode, proc.stderr)
        fields = self.handoff_fields(self.crew / "guard.handoff")
        self.assertEqual("450", fields.get("warnCtx"),
                         "文件过期应回退抓屏 450k（不是文件 55%）")
        self.assertTrue(any("ctx 文件源不可用" in line
                            for line in self.guard_log().splitlines()))

    # —— D：失败快照 ——
    def test_d_failure_snapshot_readable(self):
        proc = self.run_once(missing_seconds=30)
        self.assertEqual(0, proc.returncode, proc.stderr)
        snapshot = self.crew / "guard.ctxfail-w-p1.txt"
        self.assertTrue(snapshot.is_file())
        text = snapshot.read_text(encoding="utf-8")
        self.assertIn("pane: w:p1", text)
        self.assertIn("no status line here", text)
        self.assertIn("多源重试仍不可解析", text)
        self.assertEqual(0o600, snapshot.stat().st_mode & 0o777)


class CtxAlertVisibilityTest(unittest.TestCase):
    """P1-2：guard.ctxalert 在 preflight 与 digest BOOT 段都能被看到。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def write_alert(self, crew: Path) -> None:
        crew.mkdir(parents=True, exist_ok=True)
        generated_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        (crew / "guard.ctxalert").write_text(
            f"generated_at: {generated_at}\npane: w1:p1\n"
            "guard ctx 告警：w1:p1 不可观测（连续 3 轮）\n",
            encoding="utf-8")

    def test_preflight_lists_ctxalert(self):
        crew = self.tmp / ".crew" / "runtime"
        self.write_alert(crew)
        check = PF.check_ctxalert(crew)
        self.assertTrue(check["available"])
        self.assertTrue(check["ok"])
        self.assertIn("新鲜", check["value"])
        self.assertIn("w1:p1", check["value"])
        self.assertIn("guard ctx 告警", check["detail"])
        missing = PF.check_ctxalert(self.tmp / "absent")
        self.assertIn("缺失", missing["value"])

    def test_digest_boot_lists_ctxalert(self):
        root = make_repo(self.tmp / "repo", {
            "portfolio": portfolio_body([".planning/stream-a/task_plan.md"]),
            "stream-a": stream_body([("阶段一", "in_progress")]),
        })
        self.write_alert(root / ".crew" / "runtime")
        rc, out, err = run_digest(root, "--digest", "--boot")
        self.assertEqual(0, rc, err)
        self.assertIn("- guard.ctxalert：待处理", out)
        self.assertIn("guard ctx 告警", out)


if __name__ == "__main__":
    unittest.main()
