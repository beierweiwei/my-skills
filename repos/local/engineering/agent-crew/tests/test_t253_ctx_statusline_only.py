#!/usr/bin/env python3
"""T253：ctx 读取统一走 statusline 文件源（不读屏）。

覆盖：
1. dispatch ctx 门禁按 statusline 文件阈值放行/拒绝（session/pane 匹配 + TTL，
   used_percentage 优先、current_usage 兜底）；
2. 文件缺失/过期/不匹配/schema 非法 → ctx 未知：dispatch 未知放行+审计，
   guard/doctor 只记录/告警不动作，且都不触发任何 herdr pane read；
3. 同一 statusline 文件被 dispatch 与 crew-ops 读到一致数值（真实链路）。
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from doctor_fixtures import ProjectFixture  # noqa: E402
from test_crew_guard import GuardTestBase, cg  # noqa: E402
from test_t92_ctx import DOCTOR_MOD  # noqa: E402

from crew_cli import dispatch as d  # noqa: E402
from crew_cli.core import util as crew_util  # noqa: E402
from crew_cli.ops import ops_ext as crew_ops_ext  # noqa: E402


def _iso(now: float) -> str:
    return datetime.fromtimestamp(now, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


class DispatchStatuslineGateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        self.root.mkdir()
        (self.root / ".planning").mkdir()
        self.crew = d.crew_dir(self.root)
        self.ctx_dir = self.crew / "ctx"

    def write_ctx(self, name: str, payload: dict) -> None:
        self.ctx_dir.mkdir(parents=True, exist_ok=True)
        (self.ctx_dir / name).write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def agent(self, *, session: str = "sess-1", pane: str = "wX:p1") -> dict:
        return {"name": "w-1", "pane_id": pane, "cwd": str(self.root),
                "agent_session": {"value": session}}

    def ratio_for(self, entry: dict | None = None,
                  name: str = "w-1") -> tuple[float | None, str]:
        with mock.patch.object(d, "herdr_agents",
                               return_value=[entry or self.agent()]), \
                mock.patch.object(d, "run_herdr",
                                  side_effect=AssertionError("不得读屏")):
            return d.worker_ctx_ratio(name, root=self.root)

    def test_matching_file_threshold_allow_and_reject(self):
        now = time.time()
        self.write_ctx("sess-1.json", {
            "session_id": "sess-1", "pane": "wX:p1", "cwd": str(self.root),
            "used_percentage": 45, "ts": _iso(now)})
        with mock.patch.object(d, "herdr_agents",
                               return_value=[self.agent()]), \
                mock.patch.object(d, "run_herdr",
                                  side_effect=AssertionError("不得读屏")):
            ratio, note = d.worker_ctx_ratio("w-1", root=self.root)
            self.assertAlmostEqual(0.45, ratio)
            self.assertIn("statusline", note)
            with self.assertRaises(d.DispatchError) as ctx:
                d.check_worker_ctx("w-1", "builder", True, root=self.root)
            self.assertIn(">40%", str(ctx.exception))

        self.write_ctx("sess-1.json", {
            "session_id": "sess-1", "pane": "wX:p1",
            "used_percentage": 30, "ts": _iso(now)})
        ratio, _ = self.ratio_for()
        self.assertAlmostEqual(0.30, ratio)

        self.write_ctx("sess-1.json", {
            "session_id": "sess-1", "pane": "wX:p1",
            "used_percentage": 60, "ts": _iso(now)})
        with mock.patch.object(d, "herdr_agents",
                               return_value=[self.agent()]), \
                mock.patch.object(d, "run_herdr",
                                  side_effect=AssertionError("不得读屏")):
            with self.assertRaises(d.DispatchError) as ctx:
                d.check_worker_ctx("w-1", "builder", True, root=self.root)
            self.assertIn("≥60%", str(ctx.exception))

    def test_session_match_and_used_percentage_priority(self):
        now = time.time()
        self.write_ctx("sess-1.json", {
            "session_id": "sess-1", "pane": "wX:p9",
            "used_percentage": 33,
            "current_usage": {"input_tokens": 900000},
            "context_window_size": 1000000, "ts": _iso(now)})
        ratio, _ = self.ratio_for(self.agent(session="sess-1", pane="wX:p1"))
        self.assertAlmostEqual(0.33, ratio,
                               msg="session 精确匹配优先，used_percentage 优先")

    def test_current_usage_fallback_when_percentage_missing(self):
        self.write_ctx("sess-1.json", {
            "session_id": "sess-1", "pane": "wX:p1",
            "context_window_size": 1000,
            "current_usage": {"input_tokens": 100,
                              "cache_creation_input_tokens": 50,
                              "cache_read_input_tokens": 50},
            "ts": _iso(time.time())})
        ratio, _ = self.ratio_for()
        self.assertAlmostEqual(0.20, ratio)

    def test_missing_stale_mismatch_all_unknown_without_screen(self):
        ratio, reason = self.ratio_for()
        self.assertIsNone(ratio)
        self.assertIn("ctx 未知", reason)
        self.assertIn("目录不存在", reason)

        self.write_ctx("old.json", {
            "session_id": "sess-1", "pane": "wX:p1",
            "used_percentage": 90, "ts": _iso(time.time() - 3600)})
        ratio, reason = self.ratio_for()
        self.assertAlmostEqual(0.90, ratio,
                               msg="T334：无新鲜读数时回退精确 pane/session 快照历史")
        self.assertIn("最后已知", reason)
        self.assertIn("过期", reason)

        self.write_ctx("sess-1.json", {
            "session_id": "old-sess", "pane": "wX:p1",
            "used_percentage": 90, "ts": _iso(time.time())})
        ratio, reason = self.ratio_for(self.agent(session="new-sess"))
        self.assertIsNone(ratio)
        self.assertIn("session 旧", reason)

        (self.ctx_dir / "old.json").unlink()
        self.write_ctx("sess-1.json", {
            "session_id": "other", "pane": "wX:p9",
            "used_percentage": 90, "ts": _iso(time.time())})
        ratio, reason = self.ratio_for()
        self.assertIsNone(ratio)
        self.assertIn("无匹配", reason)

    def test_dispatch_unknown_allowed_and_audited(self):
        registry = d.registry_path(self.root)
        registry.parent.mkdir(parents=True, exist_ok=True)
        registry.write_text(json.dumps({
            "w-1": {"role": "builder", "runtime": "claude"}}),
            encoding="utf-8")
        msg = self.root / "msg.md"
        msg.write_text("hi\n", encoding="utf-8")
        calls: list[list[str]] = []

        def fake_herdr(argv):
            calls.append(list(argv))
            if argv[:3] == ["herdr", "agent", "list"]:
                return json.dumps({"result": {"agents": [{
                    "name": "w-1", "pane_id": "wX:p1", "cwd": str(self.root),
                    "agent_session": {"value": "sess-missing"}}]}})
            if argv[:3] == ["herdr", "pane", "list"]:
                return json.dumps({"result": {"panes": [
                    {"pane_id": "wX:p1", "focused": False}]}})
            if argv[:3] == ["herdr", "pane", "process-info"]:
                return json.dumps({"result": {"approvals": []}})
            return ""

        with mock.patch.object(d, "_precheck_dispatch", return_value=None), \
                mock.patch.object(d, "run_herdr", side_effect=fake_herdr), \
                mock.patch("sys.stdout"), mock.patch("sys.stderr"):
            code = d.main(["--root", str(self.root), "prompt", "--agent",
                           "w-1", "--message-file", str(msg)])
        self.assertEqual(0, code)
        self.assertFalse(
            [c for c in calls if c[:3] == ["herdr", "pane", "read"]],
            f"ctx 未知不得读屏：{calls}")
        rows = [json.loads(line) for line in
                (self.crew / "agent-log.jsonl").read_text(
                    encoding="utf-8").splitlines() if line.strip()]
        audit = [row for row in rows if row.get("ctx_unknown_allowed") == 1]
        self.assertEqual(1, len(audit))
        self.assertIn("ctx 未知", audit[0]["reason"])


class GuardDoctorUnknownTest(GuardTestBase):
    def patch_no_screen(self):
        return [
            mock.patch.object(cg.herdr_cli, "pane_read",
                              side_effect=AssertionError("不得读屏")),
            mock.patch.object(cg.herdr_cli, "pane_read_visible",
                              side_effect=AssertionError("不得读屏")),
        ]

    def test_guard_missing_or_bad_file_unknown_no_action(self):
        self.write_fixture()
        self.agents = [{"name": "helm-1", "agent_status": "idle",
                        "pane_id": "p1"}]
        guard = self.make_guard()
        patches = self.patch_no_screen()
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.assertIsNone(guard._ctx_for_helm(self.agents))
        self.assertFalse((self.crew / "guard.handoff").exists())
        self.assertEqual([], self.prompt_calls)
        self.assertEqual([], self.notify_calls)
        self.assertTrue(any("不可观测" in line and "不动作" in line
                            for line in self.logs), self.logs)

        folder = self.crew / "ctx"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "bad.json").write_text("{oops", encoding="utf-8")
        self.assertIsNone(guard._ctx_for_helm(self.agents))
        self.assertFalse((self.crew / "guard.handoff").exists())

    def test_doctor_missing_or_bad_file_unknown_no_action(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fx = ProjectFixture(Path(tmp.name))
        fx.config["helm"] = {"agentName": "helm-x"}
        fx.write_config()
        doctor = DOCTOR_MOD.Doctor(fx.root, "release", False, None)
        patches = [
            mock.patch.object(DOCTOR_MOD.herdr_cli, "agents",
                              return_value=[{"name": "helm-x", "pane_id": "p1"}]),
            mock.patch.object(DOCTOR_MOD.herdr_cli, "pane_read",
                              side_effect=AssertionError("不得读屏")),
            mock.patch.object(DOCTOR_MOD.herdr_cli, "pane_read_visible",
                              side_effect=AssertionError("不得读屏")),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        result = doctor.check_ctx_helm()
        self.assertEqual("warn", result.status)
        self.assertIn("不可观测", result.detail)
        self.assertTrue(result.next)


class RealChainConsistencyTest(unittest.TestCase):
    """dispatch 与 crew-ops 读同一 statusline 文件得到一致数值。"""

    def test_dispatch_and_ops_agree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            (root / ".planning").mkdir()
            crew = d.crew_dir(root)
            folder = crew / "ctx"
            folder.mkdir(parents=True, exist_ok=True)
            now = time.time()
            (folder / "sess-1.json").write_text(json.dumps({
                "session_id": "sess-1", "pane": "wX:p1", "cwd": str(root),
                "context_window_size": 1000000, "used_percentage": 42.5,
                "ts": _iso(now)}), encoding="utf-8")
            entry = {"name": "w-1", "pane_id": "wX:p1", "cwd": str(root),
                     "agent_session": {"value": "sess-1"}}
            with mock.patch.object(d, "herdr_agents", return_value=[entry]), \
                    mock.patch.object(d, "run_herdr",
                                      side_effect=AssertionError("不得读屏")):
                ratio, _ = d.worker_ctx_ratio("w-1", root=root)
            snap = crew_ops_ext._ctx_snapshot(crew, {
                "pane": "wX:p1", "cwd": str(root), "session_id": "sess-1"})
            snap_pane_only = crew_ops_ext._ctx_snapshot(
                crew, {"pane": "wX:p1"})
            self.assertAlmostEqual(0.425, ratio)
            self.assertAlmostEqual(ratio * 100, snap["ctx_percent"])
            self.assertAlmostEqual(ratio * 100, snap_pane_only["ctx_percent"])
            self.assertTrue(snap["ctx_source"].startswith("statusline 文件"))
            self.assertFalse(hasattr(crew_util, "read_ctx_k"))
            self.assertFalse(hasattr(crew_util, "parse_ctx_k"))


if __name__ == "__main__":
    unittest.main()
