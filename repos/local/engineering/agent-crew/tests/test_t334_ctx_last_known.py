#!/usr/bin/env python3
"""T334：ctx 未知放行修复——最后已知水位兜底与未知提醒。

覆盖：
1. 同 cwd 多会话、target 无新鲜 statusline → 回退精确 pane/session 最后已知水位
   （guard.state.json → ctx 快照历史 → guard.ctxalert.json），复用既有阈值门；
2. 最后已知 >40% 拒派（要求 compact）；`--compact` 可投递；≥60% 拒绝含 compact；
3. 最后已知 <40% 或确无历史 → 未知放行并审计 last_known + stderr/JSON 提醒；
4. fresh session/pane 精确匹配优先于最后已知回退；
5. 不采用同 cwd 其它会话；环境错误仍 rc=3（见 test_t223_first_message_ctx）。
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from crew_cli import dispatch as d  # noqa: E402
from crew_cli.core import util as crew_util  # noqa: E402


def _iso(ts: float | None = None) -> str:
    moment = datetime.fromtimestamp(
        time.time() if ts is None else ts, tz=timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


class CtxLastKnownHarness(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        self.root.mkdir()
        (self.root / ".planning").mkdir()
        self.crew = d.crew_dir(self.root)
        self.ctx_dir = self.crew / "ctx"
        registry = d.registry_path(self.root)
        registry.parent.mkdir(parents=True, exist_ok=True)
        registry.write_text(json.dumps({
            "w-1": {"role": "builder", "runtime": "claude", "pane": "wX:p1"},
        }), encoding="utf-8")
        self.msg = self.root / "msg.md"
        self.msg.write_text("T334 工单正文\n", encoding="utf-8")
        self.calls: list[list[str]] = []

    def write_ctx(self, name: str, payload: dict) -> None:
        self.ctx_dir.mkdir(parents=True, exist_ok=True)
        (self.ctx_dir / name).write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def write_other_session_ctx(self, used_percentage: float = 20) -> None:
        """同 cwd 其它会话（pane 非空）：不采用，但会让 target 落未知分支。"""
        self.write_ctx("other-sess.json", {
            "session_id": "sess-other", "pane": "wX:p9",
            "cwd": str(self.root), "used_percentage": used_percentage,
            "ts": _iso()})

    def write_last_known(self, ctx_k: float, pane: str = "wX:p1") -> None:
        self.crew.mkdir(parents=True, exist_ok=True)
        (self.crew / "guard.state.json").write_text(json.dumps({
            "version": 1, "buckets": {}, "ctxRead": {
                pane: {"consecutive": 0, "history": [0],
                       "lastKnownCtx": ctx_k}}}), encoding="utf-8")

    def write_alert(self, ctx_k: float, pane: str = "wX:p1") -> None:
        self.crew.mkdir(parents=True, exist_ok=True)
        line = (f"guard ctx 告警：{pane} 不可观测（最后已知 ctx {ctx_k:g}k/1M "
                "≥ 40%；ctx 未知（statusline 文件不可用：无匹配））")
        (self.crew / "guard.ctxalert.json").write_text(json.dumps({
            "version": 2, "alerts": {pane: {"alert": {
                "pane": pane, "kind": "alert", "line": line,
                "generated_epoch": time.time()}}}}, ensure_ascii=False),
            encoding="utf-8")

    def fake_herdr(self, argv: list[str]) -> str:
        self.calls.append(list(argv))
        if argv[:3] == ["herdr", "agent", "list"]:
            return json.dumps({"result": {"agents": [{
                "name": "w-1", "pane_id": "wX:p1", "cwd": str(self.root),
                "agent_session": {"value": "sess-1"}}]}})
        if argv[:3] == ["herdr", "pane", "list"]:
            return json.dumps({"result": {"panes": [
                {"pane_id": "wX:p1", "focused": False}]}})
        if argv[:3] == ["herdr", "pane", "process-info"]:
            return json.dumps({"result": {"approvals": []}})
        if argv[:3] == ["herdr", "agent", "prompt"]:
            return ""
        return ""

    def run_prompt(self, *extra: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        argv = ["--root", str(self.root), "prompt", "--agent", "w-1", *extra]
        with mock.patch.object(d, "_precheck_dispatch", return_value=None), \
                mock.patch.object(d, "run_herdr", side_effect=self.fake_herdr), \
                redirect_stdout(out), redirect_stderr(err):
            code = d.main(argv)
        self.assertFalse(
            [c for c in self.calls if c[:3] == ["herdr", "pane", "read"]],
            f"ctx 未知不得读屏：{self.calls}")
        return code, out.getvalue(), err.getvalue()

    def prompt_json(self, *extra: str) -> tuple[int, dict, str]:
        code, out, err = self.run_prompt(
            "--message-file", str(self.msg), "--json", *extra)
        payload = {}
        for line in out.splitlines():
            if line.strip().startswith("{"):
                payload = json.loads(line)
        return code, payload, err

    def prompt_rows(self) -> list[dict]:
        path = self.crew / "agent-log.jsonl"
        if not path.is_file():
            return []
        rows = [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [row for row in rows if row.get("action") == "prompt"]

    def audit_rows(self) -> list[dict]:
        return [row for row in self.prompt_rows()
                if row.get("ctx_unknown_allowed") == 1]

    def ok_deliver_rows(self) -> list[dict]:
        return [row for row in self.prompt_rows()
                if row.get("delivery") == "herdr" and row.get("result") == "ok"]


class DispatchLastKnownTest(CtxLastKnownHarness):
    def test_no_history_unknown_allowed_with_reminder_json(self):
        self.write_other_session_ctx()
        code, payload, err = self.prompt_json()
        self.assertEqual(0, code, err)
        self.assertEqual(1, payload.get("ctx_unknown_allowed"))
        self.assertEqual("无", payload.get("last_known"))
        self.assertIn("可能高水位", payload.get("ctx_warning", ""))
        self.assertIn("建议开工前确认", payload.get("ctx_warning", ""))
        self.assertIn("ctx 未知放行", err)
        self.assertIn("last_known=无", err)
        audit = self.audit_rows()
        self.assertEqual(1, len(audit))
        self.assertEqual("无", audit[0]["last_known"])
        self.assertIn("同 cwd 其它会话", audit[0]["reason"])

    def test_last_known_over_40_rejected_and_compact_allowed(self):
        self.write_other_session_ctx()
        self.write_last_known(450.0)
        code, _, err = self.run_prompt("--message-file", str(self.msg))
        self.assertEqual(1, code)
        self.assertIn("最后已知 ctx 45%", err)
        self.assertIn(">40%", err)
        self.assertIn("/compact", err)
        self.assertEqual([], self.audit_rows())
        refused = [row for row in self.prompt_rows()
                   if row.get("result") == "refused-ctx"]
        self.assertEqual(1, len(refused))
        self.assertIn("最后已知", refused[0]["reason"])

        with mock.patch.dict(os.environ, {"CREW_COMPACT_REFRESH_TIMEOUT": "0"}):
            code, _, err = self.run_prompt("--compact", "--json")
        self.assertEqual(0, code, err)
        rows = self.ok_deliver_rows()
        self.assertEqual(1, len(rows))
        self.assertEqual(1, rows[0].get("compact"))
        self.assertIn("最后已知 ctx 45%", rows[0]["ctx"])
        self.assertIn("compact 投递放行", rows[0]["ctx"])
        self.assertIn("last_known=45%", rows[0]["ctx"])
        self.assertEqual([], self.audit_rows())

    def test_last_known_over_60_rejected_even_compact(self):
        self.write_other_session_ctx()
        self.write_last_known(730.0)
        code, _, err = self.run_prompt("--message-file", str(self.msg))
        self.assertEqual(1, code)
        self.assertIn("最后已知 ctx 73%", err)
        self.assertIn("≥60%", err)
        self.assertIn("关闭", err)
        self.assertIn("重建", err)
        with mock.patch.dict(os.environ, {"CREW_COMPACT_REFRESH_TIMEOUT": "0"}):
            code, _, err = self.run_prompt("--compact", "--json")
        self.assertEqual(1, code)
        self.assertIn("≥60%", err)
        self.assertEqual([], self.ok_deliver_rows())

    def test_last_known_below_40_allows_unknown_with_reminder(self):
        self.write_other_session_ctx()
        self.write_last_known(300.0)
        code, payload, err = self.prompt_json()
        self.assertEqual(0, code, err)
        self.assertEqual(1, payload.get("ctx_unknown_allowed"))
        self.assertEqual("30%", payload.get("last_known"))
        self.assertIn("last_known=30%", err)
        self.assertIn("可能高水位", err)
        audit = self.audit_rows()
        self.assertEqual(1, len(audit))
        self.assertEqual("30%", audit[0]["last_known"])
        rows = self.ok_deliver_rows()
        self.assertEqual(1, len(rows))
        self.assertIn("最后已知 ctx 300k/1M", rows[0]["ctx"])
        self.assertIn("last_known=30%", rows[0]["ctx"])
        self.assertIn("未知放行", rows[0]["ctx"])

    def test_fresh_session_match_beats_last_known(self):
        self.write_ctx("sess-1.json", {
            "session_id": "sess-1", "pane": "wX:p1", "cwd": str(self.root),
            "used_percentage": 20, "ts": _iso()})
        self.write_last_known(750.0)
        code, payload, err = self.prompt_json()
        self.assertEqual(0, code, err)
        self.assertNotIn("ctx_unknown_allowed", payload)
        self.assertNotIn("ctx 未知放行", err)
        self.assertEqual([], self.audit_rows())
        rows = self.ok_deliver_rows()
        self.assertEqual(1, len(rows))
        self.assertEqual("ctx 20%", rows[0]["ctx"])

    def test_stale_exact_pane_snapshot_used_as_last_known(self):
        self.write_ctx("old.json", {
            "session_id": "sess-1", "pane": "wX:p1",
            "used_percentage": 45, "ts": _iso(time.time() - 3600)})
        self.write_other_session_ctx(10)
        code, _, err = self.run_prompt("--message-file", str(self.msg))
        self.assertEqual(1, code)
        self.assertIn("最后已知 ctx 45%", err)
        self.assertIn(">40%", err)

    def test_alert_last_known_fallback_rejects(self):
        self.write_other_session_ctx()
        self.write_alert(450.0)
        code, _, err = self.run_prompt("--message-file", str(self.msg))
        self.assertEqual(1, code)
        self.assertIn("最后已知 ctx 45%", err)
        self.assertIn(">40%", err)


class ReadLastKnownSourceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.crew = Path(self._tmp.name) / "crew"
        self.crew.mkdir()

    def test_source_precedence_and_exact_match(self):
        ctx_dir = self.crew / "ctx"
        ctx_dir.mkdir()
        (ctx_dir / "target.json").write_text(json.dumps({
            "session_id": "s1", "pane": "wX:p1", "used_percentage": 20,
            "ts": _iso(time.time() - 3600)}), encoding="utf-8")
        (ctx_dir / "other.json").write_text(json.dumps({
            "session_id": "s2", "pane": "wX:p9", "used_percentage": 90,
            "ts": _iso()}), encoding="utf-8")
        # 精确 pane/session 快照；同 cwd 其它会话（other.json）不采用
        self.assertEqual((200.0, "ctx 快照 target.json"),
                         crew_util.read_ctx_last_known(
                             self.crew, pane="wX:p1", session="s1"))
        # 旧 session 快照不作为当前最后已知
        self.assertEqual((None, ""), crew_util.read_ctx_last_known(
            self.crew, pane="wX:p1", session="s-new"))
        (self.crew / "guard.ctxalert.json").write_text(json.dumps({
            "version": 2, "alerts": {"wX:p1": {"alert": {
                "kind": "alert", "generated_epoch": time.time(),
                "line": "guard ctx 告警：wX:p1 不可观测（最后已知 ctx 730k/1M ≥ 40%）"}}}},
            ensure_ascii=False), encoding="utf-8")
        self.assertEqual((730.0, "guard.ctxalert.json alert"),
                         crew_util.read_ctx_last_known(
                             self.crew, pane="wX:p1", session="s-new"))
        (self.crew / "guard.state.json").write_text(json.dumps({
            "ctxRead": {"wX:p1": {"lastKnownCtx": 410.0}}}), encoding="utf-8")
        self.assertEqual((410.0, "guard.state.json ctxRead[wX:p1]"),
                         crew_util.read_ctx_last_known(self.crew, pane="wX:p1"))
        self.assertEqual((None, ""), crew_util.read_ctx_last_known(
            self.crew, pane="wX:none"))


if __name__ == "__main__":
    unittest.main()
