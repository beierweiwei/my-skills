#!/usr/bin/env python3
"""T243：crew-ops 扩展（agent show / wait / receipt 字段化与校验 / plan / progress）。

覆盖每个子命令的正常、边界、超时、缺文件与大输出截断。
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

spec = _support.spec_from_file_location("crew_ops_t243",
                                              SCRIPTS / "crew-ops.py")
ops = importlib.util.module_from_spec(spec)
sys.modules["crew_ops_t243"] = ops
spec.loader.exec_module(ops)

RECEIPT_FIELDS = (
    "receipt_id", "from", "runtime", "task", "status", "commit",
    "evidence", "work_slot", "findings", "summary", "ts",
)


def run_ops(root: Path, *argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = ops.main(["--root", str(root), *argv])
    return code, out.getvalue(), err.getvalue()


def receipt(rid: str, **over) -> dict:
    data = {
        "receipt_id": rid, "from": "builder-1", "runtime": "claude",
        "task": "T243", "status": "done", "commit": "abc1234",
        "evidence": ["cmd:unittest"], "work_slot": "builder-1",
        "findings": ["root: ok"], "summary": "done " + "s" * 10,
        "ts": "2026-12-15T10:00:00Z",
    }
    data.update(over)
    return data


def worker(name: str = "crew-builder-x", **over) -> dict:
    data = {
        "name": name, "pane": "w1:p1", "role": "builder",
        "agent_status": "idle", "background_shells": [],
        "background_unknown": False, "receipt_pending": [],
        "in_flight": 0, "active": False, "reasons": [],
    }
    data.update(over)
    return data


class AgentShowExtTest(unittest.TestCase):
    def test_summary_ctx_compact_activity_under_2kb(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            crew = root / ".crew" / "runtime"
            (crew / "ctx").mkdir(parents=True)
            now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            (crew / "ctx" / "s1.json").write_text(json.dumps({
                "session_id": "s1", "pane": "w1:p1", "used_percentage": 50,
                "ts": now,
            }), encoding="utf-8")
            (crew / "agent-log.jsonl").write_text("\n".join([
                json.dumps({"ts": "2026-12-15T09:00:00Z", "agent": "crew-builder-x",
                            "action": "prompt", "task": "T243", "result": "ok"}),
                json.dumps({"ts": "2026-12-15T09:30:00Z", "agent": "crew-builder-x",
                            "action": "prompt", "task": "T243", "compact": 1,
                            "result": "ok"}),
            ]) + "\n", encoding="utf-8")
            w = worker(receipt_pending=["r1"], in_flight=1)
            with mock.patch.object(ops, "_crew_dir", return_value=crew), \
                    mock.patch.object(ops.crew_workers, "collect",
                                      return_value={"workers": [w]}):
                code, out, err = run_ops(root, "agent", "show", "crew-builder-x")
            self.assertEqual(0, code, err)
            self.assertLessEqual(len(out.encode("utf-8")), 2048)
            self.assertIn("ctx_percent=50", out)
            self.assertIn("compact_state=ok", out)
            self.assertIn("compact_flag=0", out)
            self.assertIn("last_compact=", out)
            self.assertIn("receipt_pending=1", out)
            self.assertIn("last_activity=", out)

    def test_high_ctx_sets_compact_flags_with_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".planning").mkdir()
            (root / ".planning" / "orchestration.json").write_text(
                json.dumps({"helm": {"ctxWarn": 0.4, "ctxHandoff": 0.6}}),
                encoding="utf-8")
            crew = root / ".crew" / "runtime"
            (crew / "ctx").mkdir(parents=True)
            now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            (crew / "ctx" / "s1.json").write_text(json.dumps({
                "pane": "w1:p1", "used_percentage": 65, "ts": now,
            }), encoding="utf-8")
            with mock.patch.object(ops, "_crew_dir", return_value=crew), \
                    mock.patch.object(ops.crew_workers, "collect",
                                      return_value={"workers": [worker()]}):
                code, out, _ = run_ops(root, "agent", "show", "crew-builder-x")
                code2, out2, _ = run_ops(root, "agent", "show",
                                         "crew-builder-x", "--json")
            self.assertEqual(0, code)
            self.assertIn("compact_suggested=1", out)
            self.assertIn("compact_flag=1", out)
            data = json.loads(out2)
            self.assertEqual(0, code2)
            self.assertTrue(data["compact_suggested"])
            self.assertTrue(data["compact_flag"])
            self.assertEqual("w1:p1", data["pane"])
            self.assertIn("recent_activities", data)

    def test_stale_ctx_falls_back_without_scrape(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            crew = root / ".crew" / "runtime"
            (crew / "ctx").mkdir(parents=True)
            (crew / "ctx" / "old.json").write_text(json.dumps({
                "pane": "w1:p1", "used_percentage": 50,
                "ts": "2020-01-01T00:00:00Z",
            }), encoding="utf-8")
            with mock.patch.object(ops, "_crew_dir", return_value=crew), \
                    mock.patch.object(ops.crew_workers, "collect",
                                      return_value={"workers": [worker()]}):
                code, out2, _ = run_ops(root, "agent", "show",
                                        "crew-builder-x", "--json")
            data = json.loads(out2)
            self.assertEqual(0, code)
            self.assertIsNone(data["ctx_percent"])
            self.assertEqual("unknown", data["ctx_source"])

    def test_full_shows_more_activities(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            crew = root / ".crew" / "runtime"
            crew.mkdir(parents=True, exist_ok=True)
            rows = [{"ts": f"2026-12-15T09:0{i}:00Z", "agent": "crew-builder-x",
                     "action": "prompt", "task": "T243"}
                    for i in range(6)]
            (crew / "agent-log.jsonl").write_text(
                "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            with mock.patch.object(ops, "_crew_dir", return_value=crew), \
                    mock.patch.object(ops.crew_workers, "collect",
                                      return_value={"workers": [worker()]}):
                code, out, _ = run_ops(root, "agent", "show",
                                       "crew-builder-x", "--full")
            self.assertEqual(0, code)
            self.assertGreaterEqual(out.count("action=prompt"), 4)

    def test_summary_over_cap_writes_pointer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            crew = root / ".crew" / "runtime"
            crew.mkdir(parents=True, exist_ok=True)
            rows = [{"ts": "2026-12-15T09:00:00Z", "agent": "crew-builder-x",
                     "action": "prompt", "sender": "s" * 3000,
                     "task": "T243"}]
            (crew / "agent-log.jsonl").write_text(
                json.dumps(rows[0]) + "\n", encoding="utf-8")
            with mock.patch.object(ops, "_crew_dir", return_value=crew), \
                    mock.patch.object(ops.crew_workers, "collect",
                                      return_value={"workers": [worker()]}):
                code, out, _ = run_ops(root, "agent", "show", "crew-builder-x")
            self.assertEqual(0, code)
            self.assertLessEqual(len(out.encode("utf-8")), 2048)
            self.assertIn("超帽", out)
            files = list((root / ".scratch" / "crew-ops").glob("agent-show-*.txt"))
            self.assertEqual(1, len(files))

    def test_missing_agent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(ops.crew_workers, "collect",
                                   return_value={"workers": []}):
                code, _, err = run_ops(root, "agent", "show", "ghost")
            self.assertEqual(1, code)
            self.assertIn("agent 不存在", err)


class WaitTest(unittest.TestCase):
    def test_unread_receipt_immediate_and_target_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = [receipt("r1", status="done")]
            with mock.patch.object(ops, "_receipt_rows", return_value=rows):
                code, out, _ = run_ops(root, "wait", "--for", "unread-receipt")
                code_j, out_j, _ = run_ops(
                    root, "wait", "--for", "unread-receipt", "--json")
            self.assertEqual(0, code)
            self.assertIn("hit=unread-receipt id=r1", out)
            self.assertEqual(0, code_j)
            self.assertTrue(json.loads(out_j)["hit"])
            with mock.patch.object(ops, "_receipt_rows", return_value=rows):
                code_t, out_t, _ = run_ops(
                    root, "wait", "--for", "unread-receipt", "--target",
                    "other-agent", "--timeout", "0.05", "--interval", "0.01")
            self.assertEqual(124, code_t)
            self.assertIn("timeout", out_t)

    def test_unread_receipt_appears_later(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            calls = {"n": 0}

            def rows(*_a, **_k):
                calls["n"] += 1
                return [] if calls["n"] == 1 else [receipt("r2")]

            with mock.patch.object(ops, "_receipt_rows", side_effect=rows):
                code, out, _ = run_ops(
                    root, "wait", "--for", "unread-receipt",
                    "--timeout", "1", "--interval", "0.01")
            self.assertEqual(0, code)
            self.assertIn("id=r2", out)

    def test_agent_idle_and_done(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            active = worker(active=True, agent_status="working",
                            reasons=["working"])
            idle = worker()
            with mock.patch.object(ops.crew_workers, "collect",
                                   side_effect=[
                                       {"workers": [active]},
                                       {"workers": [idle]},
                                   ]):
                code, out, _ = run_ops(
                    root, "wait", "--for", "agent-idle",
                    "--target", "crew-builder-x",
                    "--timeout", "1", "--interval", "0.01")
            self.assertEqual(0, code)
            self.assertIn("hit=agent-idle", out)
            done = worker(agent_status="done")
            with mock.patch.object(ops.crew_workers, "collect",
                                   return_value={"workers": [done]}):
                code, out, _ = run_ops(
                    root, "wait", "--for", "agent-done",
                    "--target", "crew-builder-x")
            self.assertEqual(0, code)
            self.assertIn("hit=agent-done", out)
            code_m, _, err_m = run_ops(root, "wait", "--for", "agent-idle")
            self.assertEqual(1, code_m)
            self.assertIn("--target", err_m)

    def test_agent_done_via_unread_done_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(
                    ops, "_receipt_rows", return_value=[
                        receipt("r3", **{"from": "crew-builder-x",
                                         "status": "done"})]):
                code, out, _ = run_ops(
                    root, "wait", "--for", "agent-done",
                    "--target", "crew-builder-x")
            self.assertEqual(0, code)
            self.assertIn("id=r3", out)

    def test_task_change_detects_transition(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seq = [
                {"T1": {"state": "ready"}},
                {"T1": {"state": "running"}},
            ]
            with mock.patch.object(ops, "_tasks", side_effect=seq):
                code, out, _ = run_ops(
                    root, "wait", "--for", "task-change", "--target", "T1",
                    "--timeout", "1", "--interval", "0.01")
            self.assertEqual(0, code)
            self.assertIn("task=T1 ready->running", out)

    def test_timeout_cap_and_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".planning").mkdir()
            (root / ".planning" / "orchestration.json").write_text(
                json.dumps({"ops": {"wait": {"maxTimeoutSeconds": 0.05}}}),
                encoding="utf-8")
            started = time.monotonic()
            with mock.patch.object(ops, "_receipt_rows", return_value=[]):
                code, out, _ = run_ops(
                    root, "wait", "--for", "unread-receipt", "--timeout",
                    "99", "--interval", "0.01", "--json")
            elapsed = time.monotonic() - started
            data = json.loads(out)
            self.assertEqual(124, code)
            self.assertLess(elapsed, 1.0)
            self.assertFalse(data["hit"])
            self.assertTrue(data["timeout"])
            self.assertAlmostEqual(0.05, data["timeout_s"], places=2)


class ReceiptExtTest(unittest.TestCase):
    def test_pending_limit_fields_and_json(self):
        rows = [receipt(f"r{i}", kind="work") for i in range(25)]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(ops, "_receipt_rows", return_value=rows):
                code, out, _ = run_ops(root, "receipt", "pending",
                                       "--limit", "5")
                code_j, out_j, _ = run_ops(
                    root, "receipt", "pending", "--limit", "2", "--json",
                    "--fields", "receipt_id,status,task")
                code_f, out_f, _ = run_ops(
                    root, "receipt", "pending", "--limit", "2",
                    "--fields", "receipt_id,status")
            self.assertEqual(0, code)
            self.assertIn("显示前 5", out)
            self.assertIn("其余 20 条", out)
            self.assertLessEqual(len(out.encode("utf-8")), 2048)
            data = json.loads(out_j)
            self.assertEqual(0, code_j)
            self.assertEqual(2, len(data["receipts"]))
            self.assertEqual({"receipt_id", "status", "task"},
                             set(data["receipts"][0]))
            self.assertEqual(0, code_f)
            self.assertIn("receipt_id=r0", out_f)
            self.assertNotIn("summary=", out_f.splitlines()[1])
            code_bad, _, err = run_ops(root, "receipt", "pending",
                                       "--fields", "bad-field")
            self.assertEqual(1, code_bad)
            self.assertIn("--fields", err)

    def _run_show(self, root: Path, rid: str, payload, *extra):
        inbox = root / ".crew" / "runtime" / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        if isinstance(payload, str):
            (inbox / f"{rid}.json").write_text(payload, encoding="utf-8")
        else:
            (inbox / f"{rid}.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8")
        with mock.patch.object(ops, "_crew_dir", return_value=root / ".crew" / "runtime"):
            return run_ops(root, "receipt", "show", rid, *extra)

    def test_show_verify_pass_and_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            code, out, _ = self._run_show(root, "r1", receipt("r1"), "--verify")
            code_j, out_j, _ = self._run_show(
                root, "r1", receipt("r1"), "--verify", "--json")
            data = json.loads(out_j)
            self.assertEqual(0, code)
            self.assertIn("verify=pass", out)
            self.assertIn("详情:", out)
            self.assertEqual(0, code_j)
            self.assertTrue(data["verify"]["ok"])
            self.assertIn("receipt_id", data["receipt"])

    def test_show_verify_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            code, out, _ = self._run_show(root, "r1", receipt("r2"), "--verify")
            self.assertEqual(1, code)
            self.assertIn("receipt_id", out)
            bad = receipt("r1")
            bad.pop("summary")
            code, out, _ = self._run_show(root, "r1", bad, "--verify")
            self.assertEqual(1, code)
            self.assertIn("missing fields: summary", out)
            big = receipt("r1", summary="x" * 5000)
            code, out, _ = self._run_show(root, "r1", big, "--verify")
            self.assertEqual(1, code)
            self.assertIn("4096", out)
            code, out, _ = self._run_show(root, "r1", "{not json", "--verify")
            self.assertEqual(1, code)
            self.assertIn("json", out)

    def test_show_missing_and_bad_pending_args(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".crew" / "runtime" / "inbox").mkdir(parents=True)
            with mock.patch.object(ops, "_crew_dir", return_value=root / ".crew" / "runtime"):
                code, _, err = run_ops(root, "receipt", "show", "missing")
            self.assertEqual(1, code)
            self.assertIn("不存在", err)
            code_b, _, err_b = run_ops(root, "receipt", "pending",
                                       "--limit", "-1")
            self.assertEqual(1, code_b)
            self.assertIn("--limit", err_b)

    def test_show_fields_and_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            code, out, _ = self._run_show(
                root, "r1", receipt("r1"), "--fields", "receipt_id,status")
            code_j, out_j, _ = self._run_show(
                root, "r1", receipt("r1"), "--json",
                "--fields", "receipt_id,commit")
            data = json.loads(out_j)
            self.assertEqual(0, code)
            self.assertIn("receipt_id=r1", out)
            self.assertIn("status=done", out)
            self.assertNotIn("summary=", out)
            self.assertEqual(0, code_j)
            self.assertEqual({"receipt_id": "r1", "commit": "abc1234"}, data)


class PlanProgressTest(unittest.TestCase):
    def _plan(self, root: Path) -> Path:
        flow = root / ".planning" / "demo-flow"
        flow.mkdir(parents=True)
        body = [
            "# Demo Plan",
            "",
            "## Goal",
            "goal line alpha",
            "",
            "## Next Step",
            "step one keyword",
            "step two beta",
            "",
            "## Done",
        ] + [f"done line {i}" for i in range(20)]
        path = flow / "task_plan.md"
        path.write_text("\n".join(body) + "\n", encoding="utf-8")
        return path

    def test_plan_show_default_query_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._plan(root)
            code, out, _ = run_ops(root, "plan", "show", "--flow", "demo-flow")
            self.assertEqual(0, code)
            self.assertIn("L1: # Demo Plan", out)
            self.assertLessEqual(len(out.encode("utf-8")), 2048)
            code, out_q, _ = run_ops(root, "plan", "show", "--flow", "demo-flow",
                                     "--query", "KEYWORD")
            self.assertEqual(0, code)
            self.assertIn("L7: step one keyword", out_q)
            code, out_s, _ = run_ops(root, "plan", "show", "--flow", "demo-flow",
                                     "--section", "Next Step")
            self.assertEqual(0, code)
            self.assertIn("step one keyword", out_s)
            self.assertIn("step two beta", out_s)
            self.assertNotIn("goal line alpha", out_s)
            code_n, out_n, _ = run_ops(root, "plan", "show", "--flow",
                                       "demo-flow", "--query", "absent-xyz")
            self.assertEqual(0, code_n)
            self.assertIn("未命中", out_n)

    def test_plan_show_missing_and_invalid_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._plan(root)
            code, _, err = run_ops(root, "plan", "show", "--flow", "nope")
            self.assertEqual(1, code)
            self.assertIn("不存在", err)
            self.assertIn("demo-flow", err)
            code, _, err = run_ops(root, "plan", "show", "--flow", "../x")
            self.assertEqual(1, code)
            self.assertIn("非法 flow", err)

    def test_plan_show_caps_and_full(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            flow = root / ".planning" / "big"
            flow.mkdir(parents=True)
            (flow / "plan.md").write_text(
                "\n".join(f"line {i} " + "x" * 100 for i in range(40)) + "\n",
                encoding="utf-8")
            code, out, _ = run_ops(root, "plan", "show", "--flow", "big")
            self.assertEqual(0, code)
            self.assertLessEqual(len(out.encode("utf-8")), 2048)
            code_f, out_f, _ = run_ops(root, "plan", "show", "--flow", "big",
                                       "--full")
            self.assertEqual(0, code_f)
            self.assertGreater(len(out_f.encode("utf-8")), 2048)

    def test_progress_tail_and_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            flow = root / ".planning" / "demo-flow"
            flow.mkdir(parents=True)
            (flow / "progress.md").write_text(
                "\n".join(f"entry {i}" for i in range(1, 31)) + "\n",
                encoding="utf-8")
            code, out, _ = run_ops(root, "progress", "tail",
                                   "--flow", "demo-flow", "--lines", "5")
            self.assertEqual(0, code)
            self.assertIn("L30: entry 30", out)
            self.assertIn("L26: entry 26", out)
            self.assertNotIn("L25:", out)
            (flow / "progress.md").write_text(
                "\n".join("long " + "y" * 300 for _ in range(30)) + "\n",
                encoding="utf-8")
            code_l, out_l, _ = run_ops(root, "progress", "tail",
                                       "--flow", "demo-flow", "--lines", "20")
            self.assertEqual(0, code_l)
            self.assertLessEqual(len(out_l.encode("utf-8")), 2048)
            self.assertIn("L30:", out_l)
            code_b, _, err = run_ops(root, "progress", "tail", "--flow",
                                     "demo-flow", "--lines", "0")
            self.assertEqual(1, code_b)
            self.assertIn("--lines", err)
            code_m, _, err_m = run_ops(root, "progress", "tail", "--flow",
                                       "missing")
            self.assertEqual(1, code_m)
            self.assertIn("不存在", err_m)

    def test_l0_map_lists_new_commands(self):
        text = ops._l0_map()
        self.assertLessEqual(len(text.encode("utf-8")), 1024)
        for marker in ("wait", "plan show", "plan next-step", "progress tail",
                       "--verify"):
            self.assertIn(marker, text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
