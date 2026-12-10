#!/usr/bin/env python3
"""T202：dispatch.py reuse 可复用已完成工位查询。"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_SCRIPTS))
sys.dont_write_bytecode = True


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, _SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


d = _load("dispatch_t202", "dispatch.py")


class ReuseFixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".planning").mkdir()
        (self.root / ".planning" / "orchestration.json").write_text(
            json.dumps({"helm": {"ctxWarn": 0.4}}), encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.crew = self.root / ".git" / "crew"
        (self.crew / "inbox").mkdir(parents=True)
        self.registry = {}
        self.agents = []

    def role(self, name: str, role: str, pane: str) -> None:
        self.registry[name] = {"role": role, "pane": pane}

    def agent(self, name: str, role: str, pane: str, status: str = "idle",
              cwd: str | None = None) -> None:
        self.role(name, role, pane)
        self.agents.append({"name": name, "agent_status": status,
                            "pane_id": pane, "cwd": cwd or str(self.root)})

    def receipt(self, rid: str, agent: str, task: str,
                ts: str = "2026-12-07T10:00:00Z", status: str = "done") -> None:
        (self.crew / "inbox" / f"{rid}.json").write_text(json.dumps({
            "receipt_id": rid, "from": agent, "to": "helm", "status": status,
            "task": task, "ts": ts}), encoding="utf-8")

    def query(self, task: str = "T202", role: str | None = None) -> dict:
        (self.crew / "dispatch-agents.json").write_text(
            json.dumps(self.registry), encoding="utf-8")
        with mock.patch.object(d, "herdr_agents", lambda: self.agents):
            return d._reuse_candidates(self.root, task, role)


class ReuseCandidateTest(ReuseFixture):
    def test_candidates_and_sorting(self):
        self.agent("builder-a", "builder", "p1")
        self.agent("builder-b", "builder", "p2")
        self.receipt("r1", "builder-a", "T202", "2026-12-07T10:00:00Z")
        self.receipt("r2", "builder-b", "T202-r2", "2026-12-07T11:00:00Z")
        data = self.query()
        self.assertEqual(["builder-b", "builder-a"],
                         [item["agent"] for item in data["candidates"]])
        self.assertIn("--message-file", data["candidates"][0]["suggestion"])
        self.assertIn("--task T202", data["candidates"][0]["suggestion"])

    def test_r2_suffix_normalized(self):
        self.agent("builder-a", "builder", "p1")
        self.receipt("r1", "builder-a", "T202-round2", "2026-12-07T10:00:00Z")
        data = self.query("T202")
        self.assertEqual(1, len(data["candidates"]))
        self.assertEqual("t202", data["normalized"])

    def test_role_mismatch_excluded(self):
        self.agent("builder-a", "builder", "p1")
        self.agent("reviewer-a", "reviewer", "p2")
        self.receipt("r1", "builder-a", "T202")
        self.receipt("r2", "reviewer-a", "T202")
        data = self.query("T202", "reviewer")
        self.assertEqual(["reviewer-a"],
                         [item["agent"] for item in data["candidates"]])

    def test_ctx_over_threshold_excluded(self):
        self.agent("builder-a", "builder", "p1")
        self.receipt("r1", "builder-a", "T202")
        (self.crew / "guard.state.json").write_text(json.dumps(
            {"ctxRead": {"p1": {"lastKnownCtx": 500.0}}}), encoding="utf-8")
        data = self.query()
        self.assertEqual([], data["candidates"])
        self.assertEqual("ctx 50% ≥ 40%", data["excluded"][0]["reason"])

    def test_in_flight_and_occupancy_excluded(self):
        self.agent("builder-busy", "builder", "p1")
        self.agent("builder-held", "builder", "p2")
        self.receipt("r1", "builder-busy", "T202")
        self.receipt("r2", "builder-held", "T202")
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        (self.crew / "agent-log.jsonl").write_text(json.dumps({
            "action": "prompt", "result": "ok", "ts": now,
            "agent": "builder-busy", "task": "T202"}) + "\n", encoding="utf-8")
        (self.crew / "occupancy.json").write_text(json.dumps(
            {"files": {"x": "builder-held"}}), encoding="utf-8")
        data = self.query()
        self.assertEqual([], data["candidates"])
        self.assertEqual({"builder-busy", "builder-held"},
                         {item["agent"] for item in data["excluded"]})

    def test_other_project_excluded(self):
        self.agent("builder-a", "builder", "p1", cwd="/tmp/other-project")
        self.receipt("r1", "builder-a", "T202")
        self.assertEqual([], self.query()["candidates"])

    def test_no_candidate_hint(self):
        data = self.query("T999")
        text = d._reuse_text(data)
        self.assertIn("无候选", text)
        self.assertIn("仅提示不自动发送", text)

    def test_text_capped_2kb(self):
        data = {"task": "T202", "normalized": "t202", "role": None,
                "excluded": [],
                "candidates": [{"agent": f"a{i}", "role": "builder",
                                "pane": f"p{i}",
                                "last_receipt": "2026-12-07T10:00:00Z",
                                "ctx": "10%",
                                "suggestion": "x" * 300}
                               for i in range(20)]}
        text = d._reuse_text(data)
        self.assertLessEqual(len(text.encode("utf-8")), d.REUSE_MAX_BYTES)
        self.assertIn("超出 2KB", text)

    def test_working_agent_not_candidate(self):
        self.agent("builder-a", "builder", "p1", status="working")
        self.receipt("r1", "builder-a", "T202")
        self.assertEqual([], self.query()["candidates"])

    def test_ctx_unknown_annotated_not_excluded(self):
        """T203/T223：ctx 未知不排除，候选标注；未知已默认放行并审计。"""
        self.agent("builder-a", "builder", "p1")
        self.receipt("r1", "builder-a", "T202")
        data = self.query()
        self.assertEqual(1, len(data["candidates"]))
        item = data["candidates"][0]
        self.assertEqual("未知", item["ctx"])
        self.assertTrue(item["ctx_unknown"])
        self.assertNotIn("--allow-unknown-ctx", item["suggestion"])
        text = d._reuse_text(data)
        self.assertIn("ctx 未知", text)
        self.assertIn("ctx_unknown_allowed", text)

    def test_reuse_busy_exception_warns_not_silent(self):
        """T203：在途查询异常必须留痕，不再静默按无在途。"""
        self.agent("builder-a", "builder", "p1")
        self.receipt("r1", "builder-a", "T202")
        stderr = io.StringIO()
        with mock.patch.object(
                d.crew_taskstate, "in_flight",
                side_effect=RuntimeError("boom")), \
                contextlib.redirect_stderr(stderr):
            data = self.query()
        self.assertIn("在途查询失败", stderr.getvalue())
        self.assertIn("boom", stderr.getvalue())
        self.assertEqual(1, len(data["candidates"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
