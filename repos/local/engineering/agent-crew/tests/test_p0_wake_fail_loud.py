#!/usr/bin/env python3
"""P0 wake-fail-loud：适配器契约、Qoder 空区降级、清空失败、强提醒/升级。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

from crew_cli.core import prompt_adapters as pa  # noqa: E402
from crew_cli.core import prompt_box as crew_prompt_box  # noqa: E402
from crew_cli.core import wake_core as cw  # noqa: E402


def _iso(now: float) -> str:
    return datetime.fromtimestamp(now, tz=timezone.utc).isoformat().replace(
        "+00:00", "Z")


def make_crew(root: Path, *, runtime: str = "qoder") -> Path:
    crew = root / ".crew" / "runtime"
    crew.mkdir(parents=True, exist_ok=True)
    (crew / "dispatch-agents.json").write_text(json.dumps({
        "helm-q": {"runtime": runtime},
        "helm-c": {"runtime": "claude"},
    }), encoding="utf-8")
    return crew


class AdapterFactoryTest(unittest.TestCase):
    def test_runtime_selects_adapter(self):
        with tempfile.TemporaryDirectory() as tmp:
            crew = make_crew(Path(tmp))
            qoder = pa.adapter_for("helm-q", crew_dir=crew)
            claude = pa.adapter_for("helm-c", crew_dir=crew)
            default = pa.adapter_for("unknown", crew_dir=crew)
            self.assertIsInstance(qoder, pa.QoderPromptAdapter)
            self.assertIsInstance(claude, pa.ClaudePromptAdapter)
            self.assertIsInstance(default, pa.ClaudePromptAdapter)

    def test_explicit_runtime_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            crew = make_crew(Path(tmp))
            self.assertIsInstance(
                pa.adapter_for("helm-c", crew_dir=crew, runtime="qodercli"),
                pa.QoderPromptAdapter)


class QoderNormalizeTest(unittest.TestCase):
    def _verdict(self, **overrides):
        base = {
            "verdict": "content", "reason": "cross_check_content",
            "evidence": {"region_bytes": 0, "agent": "qodercli"},
        }
        base.update(overrides)
        return base

    def test_empty_region_cross_check_downgrades(self):
        adapter = pa.QoderPromptAdapter()
        with mock.patch.object(crew_prompt_box, "prompt_box_state",
                               return_value=self._verdict()):
            out = adapter.get_verdict("helm")
        self.assertEqual(out["verdict"], "degraded")
        self.assertTrue(out.get("degraded"))
        self.assertEqual(out["evidence"]["degraded_from"],
                         "qoder_cross_check_content")

    def test_real_draft_content_stays_trusted(self):
        adapter = pa.QoderPromptAdapter()
        with mock.patch.object(crew_prompt_box, "prompt_box_state",
                               return_value=self._verdict(
                                   evidence={"region_bytes": 40})):
            out = adapter.get_verdict("helm")
        self.assertEqual(out["verdict"], "content")

    def test_preview_content_not_downgraded(self):
        adapter = pa.QoderPromptAdapter()
        with mock.patch.object(crew_prompt_box, "prompt_box_state",
                               return_value=self._verdict(
                                   reason="preview_non_empty")):
            out = adapter.get_verdict("helm")
        self.assertEqual(out["verdict"], "content")


class ClearInputTest(unittest.TestCase):
    def test_all_methods_fail_returns_false(self):
        adapter = pa.ClaudePromptAdapter()
        calls: list[tuple] = []

        def send(_pane, keys):
            calls.append(keys)
            return False

        cleared, meta = adapter.clear_input(
            "helm", pane="p1", send_keys=send)
        self.assertFalse(cleared)
        self.assertEqual(len(calls), len(adapter.clear_methods))
        self.assertFalse(meta["cleared"])

    def test_first_method_success_stops(self):
        adapter = pa.ClaudePromptAdapter()
        cleared, meta = adapter.clear_input(
            "helm", pane="p1", send_keys=lambda _p, _k: True)
        self.assertTrue(cleared)
        self.assertEqual(len(meta["attempts"]), 1)
        self.assertEqual(meta["keys"], "ctrl+a+ctrl+k")

    def test_verify_uses_verdict(self):
        adapter = pa.ClaudePromptAdapter()
        verdicts = [{"verdict": "empty"}]
        cleared, meta = adapter.clear_input(
            "helm", pane="p1", verify=True,
            send_keys=lambda _p, _k: True,
            verdict_fn=lambda _t: verdicts.pop(0), pause=lambda _s: None)
        self.assertTrue(cleared)
        self.assertEqual(meta["attempts"][0]["verdict"], "empty")

class FailLoudTest(unittest.TestCase):
    def test_three_failures_escalate_and_success_resets(self):
        with tempfile.TemporaryDirectory() as tmp:
            crew = Path(tmp) / ".crew" / "runtime"
            with mock.patch.dict("os.environ", {"HERDR_ENV": ""}):
                for index in range(3):
                    out = pa.record_inject_failure(
                        crew, "helm", runtime="qodercli",
                        reason="inject-failed", now=1000.0 + index * 700)
            self.assertEqual(out["consecutive"], 3)
            self.assertTrue(out["escalated"])
            self.assertFalse(out["notified"])  # a3d86d2：无 HERDR_ENV 不发
            state = pa.failure_state(crew, "helm")
            self.assertEqual(state["escalate_to"], "captain")
            audit = (crew / pa.FAIL_LOUD_AUDIT).read_text(
                encoding="utf-8").splitlines()
            self.assertEqual(len(audit), 3)
            last = json.loads(audit[-1])
            self.assertEqual(last["escalated_to"], "captain")
            self.assertTrue((crew / "inbox" / f"{last['notification_id']}.json")
                            .is_file())
            pa.record_inject_success(crew, "helm")
            self.assertEqual(pa.failure_state(crew, "helm"), {})

    def test_failure_state_is_per_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            crew = Path(tmp) / ".crew" / "runtime"
            pa.record_inject_failure(crew, "a", reason="x", now=1.0)
            pa.record_inject_failure(crew, "a", reason="x", now=2.0)
            pa.record_inject_failure(crew, "b", reason="y", now=3.0)
            self.assertEqual(pa.failure_state(crew, "a")["consecutive"], 2)
            self.assertEqual(pa.failure_state(crew, "b")["consecutive"], 1)


class EngineClearInjectTest(unittest.TestCase):
    def test_clear_ok_injects_without_second_sample(self):
        decision = cw.decide_wake(
            "helm", "wake", channel="guard-main", event_id="e1",
            verdict={"verdict": "unknown", "rechecked": True,
                     "clear_ok": True}, now=100.0)
        self.assertEqual(decision.action, "inject")
        self.assertEqual(decision.reason_code, "verdict-clear-inject")

    def test_clear_failed_keeps_short_backoff(self):
        decision = cw.decide_wake(
            "helm", "wake", channel="guard-main", event_id="e1",
            verdict={"verdict": "degraded", "rechecked": True,
                     "clear_ok": False}, now=100.0)
        self.assertEqual(decision.action, "wait-retry")
        self.assertGreaterEqual(decision.next_at - 100.0, 300)

    def test_rechecked_without_clear_ok_keeps_backoff(self):
        decision = cw.decide_wake(
            "helm", "wake", channel="guard-main", event_id="e1",
            verdict={"verdict": "unknown", "rechecked": True}, now=100.0)
        self.assertEqual(decision.action, "wait-retry")


class ReadCtxTest(unittest.TestCase):
    def test_statusline_file_is_single_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            crew = Path(tmp) / ".crew" / "runtime"
            (crew / "ctx").mkdir(parents=True)
            now = datetime.now(timezone.utc).timestamp()
            (crew / "ctx" / "s1.json").write_text(json.dumps({
                "ts": _iso(now), "pane": "p1", "session_id": "s1",
                "used_percentage": 42.5,
            }), encoding="utf-8")
            adapter = pa.ClaudePromptAdapter(crew_dir=crew)
            ctx_k, reason, _last = adapter.read_ctx(
                "helm", crew_dir=crew, session="s1", now=now)
            self.assertEqual(ctx_k, 425.0)
            self.assertEqual(reason, "")

    def test_missing_file_returns_unknown_without_screen_read(self):
        """T253：文件缺失即未知（附原因），不调用任何屏幕抓取。"""
        with tempfile.TemporaryDirectory() as tmp:
            crew = Path(tmp) / ".crew" / "runtime"
            notes: list[str] = []
            adapter = pa.ClaudePromptAdapter(crew_dir=crew)
            with mock.patch.object(pa, "resolve_pane",
                                   side_effect=AssertionError("不得解析 pane 抓屏")):
                ctx_k, reason, last = adapter.read_ctx(
                    "helm", crew_dir=crew, pane="p1", now=1.0,
                    on_file_note=notes.append)
            self.assertIsNone(ctx_k)
            self.assertIn("ctx 未知", reason)
            self.assertIn("statusline 文件不可用", reason)
            self.assertEqual("", last)
            self.assertEqual([], notes, "目录不存在不写噪声日志")


class AdapterContractTest(unittest.TestCase):
    """两适配器共用契约：接口齐全、清空返回结构一致；fake adapter 可替换。"""

    def test_both_adapters_expose_contract(self):
        for cls in (pa.ClaudePromptAdapter, pa.QoderPromptAdapter):
            adapter = cls()
            self.assertTrue(adapter.runtime)
            for method in ("get_verdict", "clear_input", "read_ctx"):
                self.assertTrue(callable(getattr(adapter, method)))

    def test_shared_clear_contract(self):
        for cls in (pa.ClaudePromptAdapter, pa.QoderPromptAdapter):
            adapter = cls()
            cleared, meta = adapter.clear_input(
                "helm", pane="p1", send_keys=lambda _p, _k: True)
            self.assertTrue(cleared)
            self.assertIn("attempts", meta)
            self.assertEqual(meta["keys"], "ctrl+a+ctrl+k")

    def test_fake_adapter_matches_interface(self):
        class FakeAdapter(pa.PromptAdapter):
            runtime = "fake"

            def get_verdict(self, target, **_kwargs):
                return {"verdict": "empty", "reason": "fake"}

            def clear_input(self, target, **_kwargs):
                return True, {"fake": True}

            def read_ctx(self, target, **_kwargs):
                return 100.0, "", ""

        fake = FakeAdapter()
        self.assertEqual(fake.get_verdict("x")["verdict"], "empty")
        self.assertEqual(fake.clear_input("x"), (True, {"fake": True}))
        self.assertEqual(fake.read_ctx("x")[0], 100.0)


if __name__ == "__main__":
    unittest.main()
