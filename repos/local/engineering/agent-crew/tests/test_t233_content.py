#!/usr/bin/env python3
"""T233 S3/M2 第四片：content-fallback 引擎接管（矩阵/存根/回滚）。"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))


def _load(name: str, filename: str | None = None):
    spec = _support.spec_from_file_location(
        name, SCRIPTS / (filename or f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


content = _load("crew_wake_content")
cw = _load("crew_wake")
guard_mod = _load("crew_guard_t233", "crew-guard.py")
T0 = 1_700_000_000.0
CFG = {"focusedContentFallback": True,
       "focusedContentFallbackAgents": ("qoder",)}


def make_root(tmp: str) -> Path:
    root = Path(tmp)
    (root / ".planning").mkdir(parents=True, exist_ok=True)
    (root / ".planning" / "orchestration.json").write_text(json.dumps({
        "helm": {"agentName": "helm"}}), encoding="utf-8")
    return root


class FakeGuard:
    def __init__(self, root: Path, verdicts, *, cleared=True,
                 pending=True, receipts=("receipt|r-1",), approval=False,
                 kind="qoder", status="idle"):
        self.kind = kind
        self.status = status
        self.root = root
        self.crew_dir = root / ".crew" / "runtime"
        self.crew_dir.mkdir(parents=True, exist_ok=True)
        self.helm = "helm"
        self.focused_empty_inject = True
        self.verdicts = list(verdicts)
        self.cleared = cleared
        self.pending = pending
        self.receipts = set(receipts)
        self.approval = approval
        self.injections: list[str] = []
        self.wake_files: list[str] = []
        self.notifications: list[tuple] = []
        self.streak: dict = {}
        self.logs: list[str] = []
        self.unconsumed_woken: dict = {}
        self.persisted = 0
        self.last_wake_at = None
        self.wake_prompt_this_round = False
        self.clear_calls = 0
        self.sample_calls = 0
        self.content_fallback_dry_run = False
        self.audits: list[tuple] = []

    def _audit_agent_log(self, action, *args, **kwargs):
        self.audits.append((action, args, kwargs))

    def _find_agent(self, _agents, name):
        return {"name": name, "agent": self.kind, "agent_status": self.status}

    def _agent_pane(self, _agent):
        return "pane-1"

    def _content_wake_pending(self, *_args):
        # 模拟真实 `_helm_wake_due`：已成功投递（done）的回执不再 due。
        keys = {key for key in self.receipts
                if not self.unconsumed_woken.get(key, {}).get("done")}
        return self.pending and bool(keys), "message-body", keys

    def _helm_has_pending_ask(self, *_args):
        return self.approval

    def _content_sample(self):
        self.sample_calls += 1
        return self.verdicts.pop(0) if self.verdicts else {"verdict": "empty"}

    def _clear_input_attempts(self, _pane):
        self.clear_calls += 1
        return self.cleared, {}

    def _load_content_state(self):
        return dict(self.streak)

    def _save_content_state(self, state):
        self.streak = dict(state or {})

    def _content_reset(self, _reason):
        self.streak = {}

    def _content_success(self, state, message, now, receipt_keys):
        for key in receipt_keys:
            self.unconsumed_woken.setdefault(key, {}).update(
                {"via": "helm-receipt", "pending": False, "done": True,
                 "at": now})
        if receipt_keys:
            self.persisted += 1
        self.streak = {}
        self.last_wake_at = now

    def _force_inject_after_threshold(self, *_args):
        self.injections.append("force")
        self.wake_prompt_this_round = True
        return True

    def _wake(self, message, _agents, _now):
        self.injections.append(message)
        return "prompt"

    def _write_wake_file(self, message):
        self.wake_files.append(message)

    def _write_notification(self, message, *, receipt_required=False):
        self.notifications.append((message, receipt_required))
        return "written", "id"

    def _notify_logged(self, *_args):
        return True

    def log(self, message):
        self.logs.append(message)


class ContentEngineTest(unittest.TestCase):
    def test_empty_injects_once_and_writes_receipt_stub(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            fake = FakeGuard(root, [{"verdict": "empty"}])
            result = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0, guard_cfg=CFG)
            self.assertEqual(result["action"], "inject")
            self.assertEqual(result["injected"], 1)
            self.assertEqual(len(fake.injections), 1)
            item = cw.WakeStore(root / ".crew" / "runtime" / "wake-state.json").get_item(
                cw.state_key("helm", "receipt:r-1"))
            self.assertEqual(item.phase, "resolved")
            self.assertEqual(item.delivered_outcome, "episode")

    def test_content_waits_without_inject(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(make_root(tmp), [{"verdict": "content"}])
            result = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0, guard_cfg=CFG)
            self.assertEqual(result["action"], "wait-retry")
            self.assertEqual(result["injected"], 0)
            self.assertEqual(fake.injections, [])
            self.assertEqual(fake.streak["last_verdict"], "content")

    def test_unknown_clears_then_injects(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(
                make_root(tmp),
                [{"verdict": "unknown"}, {"verdict": "empty"}], cleared=True)
            result = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0, guard_cfg=CFG)
            self.assertEqual(result["action"], "inject")
            self.assertEqual(len(fake.injections), 1)

    def test_unknown_clear_failure_waits(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(
                make_root(tmp), [{"verdict": "degraded"}], cleared=False)
            result = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0, guard_cfg=CFG)
            self.assertEqual(result["action"], "wait-retry")
            self.assertEqual(fake.injections, [])

    # T226/M3b-6：dry-run 只审计，不清屏/不采样/不注入（三条安全断言）。
    def _assert_dry_run(self, fake, result):
        self.assertTrue(result["handled"])
        self.assertEqual(0, result["injected"])
        self.assertEqual([], fake.injections)
        self.assertEqual([], fake.wake_files)
        self.assertEqual(0, fake.clear_calls)
        self.assertEqual(0, fake.sample_calls)
        self.assertEqual(["content-fallback-dry-run"],
                         [audit[0] for audit in fake.audits])

    def test_dry_run_normal_only_audits(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(make_root(tmp), [{"verdict": "empty"}])
            fake.content_fallback_dry_run = True
            result = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0, guard_cfg=CFG)
            self._assert_dry_run(fake, result)

    def test_dry_run_degraded_does_not_clear_or_inject(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(make_root(tmp), [{"verdict": "degraded"}],
                             cleared=False)
            fake.content_fallback_dry_run = True
            result = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0, guard_cfg=CFG)
            self._assert_dry_run(fake, result)

    def test_dry_run_force_does_not_clear_or_inject(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(make_root(tmp), [{"verdict": "content"}])
            fake.content_fallback_dry_run = True
            fake.streak = {"first_blocked_at": T0 - 3700,
                           "attempts": 2, "phase": "retry"}
            result = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0, guard_cfg=CFG)
            self._assert_dry_run(fake, result)

    def test_non_qoder_agent_is_inert(self):
        # 恢复被删 t219 的 integration 断言：非 qoder helm 不采样/不清屏/不注入。
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(make_root(tmp), [{"verdict": "empty"}],
                             kind="claude")
            result = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0, guard_cfg=CFG)
            self.assertFalse(result["handled"])
            self.assertEqual(0, fake.sample_calls)
            self.assertEqual(0, fake.clear_calls)
            self.assertEqual([], fake.injections)

    # M3b-7：dry-run 只在 content fallback 实际适用时短路；否则交还主 wake。
    def _assert_dry_run_inapplicable(self, fake, result):
        self.assertFalse(result["handled"])
        self.assertEqual([], fake.audits)
        self.assertEqual(0, fake.sample_calls)
        self.assertEqual(0, fake.clear_calls)
        self.assertEqual([], fake.injections)

    def test_dry_run_fallback_disabled_returns_unhandled(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(make_root(tmp), [])
            fake.content_fallback_dry_run = True
            result = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0, guard_cfg={**CFG, "focusedContentFallback": False})
            self._assert_dry_run_inapplicable(fake, result)

    def test_dry_run_non_qoder_returns_unhandled(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(make_root(tmp), [], kind="claude")
            fake.content_fallback_dry_run = True
            result = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0, guard_cfg=CFG)
            self._assert_dry_run_inapplicable(fake, result)

    def test_dry_run_busy_returns_unhandled(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(make_root(tmp), [], status="working")
            fake.content_fallback_dry_run = True
            result = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0, guard_cfg=CFG)
            self._assert_dry_run_inapplicable(fake, result)

    def test_dry_run_approval_returns_unhandled(self):
        # M3b-8 P1：审批未闭合时不接管，交还主 wake 处理 approval inbox/ack。
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(make_root(tmp), [{"verdict": "empty"}],
                             approval=True)
            fake.content_fallback_dry_run = True
            result = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0, guard_cfg=CFG)
            self._assert_dry_run_inapplicable(fake, result)
            self.assertEqual([], fake.wake_files)
            self.assertEqual([], fake.notifications)

    def test_approval_goes_inbox_without_inject(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(make_root(tmp), [{"verdict": "empty"}],
                             approval=True)
            result = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0, guard_cfg=CFG)
            self.assertEqual(result["action"], "inbox")
            self.assertEqual(fake.injections, [])
            self.assertTrue(fake.notifications)
            self.assertTrue(fake.notifications[0][1])

    def test_same_receipt_after_episode_is_wait(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            fake = FakeGuard(root, [{"verdict": "empty"}])
            content.process(fake, ctx={}, agents=[], reason="r",
                            ctx_alerts=[], now=T0, guard_cfg=CFG)
            store = cw.WakeStore(root / ".crew" / "runtime" / "wake-state.json")
            view = store.pending_view(cw.state_key("helm", "receipt:r-1"))
            decision = cw.decide_wake(
                "helm", "unconsumed-receipt", channel="unconsumed",
                event_id="receipt:r-1", pending=view,
                verdict={"verdict": "empty"}, now=T0 + 1)
            self.assertEqual(decision.action, "wait-retry")

    def test_second_round_does_not_reinject_same_receipts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            fake = FakeGuard(root, [{"verdict": "empty"}, {"verdict": "empty"}])
            first = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0, guard_cfg=CFG)
            self.assertEqual(first["injected"], 1)
            self.assertTrue(
                fake.unconsumed_woken["receipt|r-1"]["done"])
            self.assertEqual(fake.persisted, 1)
            second = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0 + 1, guard_cfg=CFG)
            self.assertFalse(second["handled"])
            self.assertEqual(len(fake.injections), 1)

    def test_clear_failure_accumulates_and_backs_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(
                make_root(tmp),
                [{"verdict": "degraded"}, {"verdict": "degraded"}],
                cleared=False)
            result = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0, guard_cfg=CFG)
            self.assertEqual(result["action"], "wait-retry")
            self.assertEqual(fake.streak["clear_failures"], 1)
            self.assertEqual(fake.streak["attempts"], 1)
            self.assertGreater(fake.streak["next_at"], T0)
            self.assertEqual(fake.clear_calls, 1)
            # 短退避窗内不重复清空。
            backoff = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0 + 1, guard_cfg=CFG)
            self.assertEqual(backoff["action"], "backoff-wait")
            self.assertEqual(fake.clear_calls, 1)
            self.assertEqual(fake.injections, [])

    def test_clear_failure_escalates_with_wake_file_and_ack(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(
                make_root(tmp),
                [{"verdict": "degraded"}, {"verdict": "degraded"}],
                cleared=False)
            content.process(fake, ctx={}, agents=[], reason="r",
                            ctx_alerts=[], now=T0, guard_cfg=CFG)
            result = content.process(fake, ctx={}, agents=[], reason="r",
                                     ctx_alerts=[], now=T0 + 301,
                                     guard_cfg=CFG)
            self.assertEqual(result["action"], "escalate")
            self.assertTrue(fake.wake_files)
            self.assertTrue(fake.notifications[-1][1])
            self.assertEqual(fake.injections, [])
            # 同一 episode 升级后不再重复告警。
            again = content.process(fake, ctx={}, agents=[], reason="r",
                                    ctx_alerts=[], now=T0 + 700,
                                    guard_cfg=CFG)
            self.assertEqual(again["action"], "wait-retry")
            self.assertEqual(len(fake.wake_files), 1)

    def test_force_inject_reports_actual_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(make_root(tmp), [{"verdict": "content"}])
            fake.streak = {"first_blocked_at": T0 - 7200, "attempts": 1}
            result = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0, guard_cfg=CFG)
            self.assertEqual(result["action"], "force-inject")
            self.assertEqual(result["injected"], 1)
            self.assertEqual(fake.injections, ["force"])

    def test_episode_key_includes_round_facts(self):
        base = content._episode_id({"receipt|r-1"}, "r")
        self.assertEqual(base, content._episode_id({"receipt|r-1"}, "r"))
        self.assertNotEqual(
            base, content._episode_id({"receipt|r-1"}, "r", {"edge:w|3"}))
        self.assertNotEqual(
            base, content._episode_id(
                {"receipt|r-1"}, "r", set(), {"blocked:w"}))
        self.assertNotEqual(
            base, content._episode_id(
                {"receipt|r-1"}, "r", set(), set(), {"approval:helm"}))

    def test_no_pending_is_not_handled(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeGuard(make_root(tmp), [{"verdict": "empty"}],
                             pending=False)
            result = content.process(
                fake, ctx={}, agents=[], reason="r", ctx_alerts=[],
                now=T0, guard_cfg=CFG)
            self.assertFalse(result["handled"])

    def test_event_id_is_episode_key(self):
        key = content._episode_id({"receipt|r-1"}, "r")
        self.assertTrue(key.startswith("episode:"))


class UnconsumedDeferScopeTest(unittest.TestCase):
    """P1-3：只有 content 引擎本轮真能接管时才延后 unconsumed。"""

    def _fake(self, root: Path, *, verdict: str = "unknown",  # noqa: C901
              cleared: bool = True):
        class Fake:
            helm = "helm"
            focused_empty_inject = True
            content_fallback_dry_run = False
            wake_input_verdict = None
            _content_engine_eligible = guard_mod.Guard._content_engine_eligible

            def __init__(self):
                self.root = root
                self.crew_dir = root / ".crew" / "runtime"
                self.crew_dir.mkdir(parents=True, exist_ok=True)
                self.content_guard_cfg = dict(CFG)
                self.verdict = verdict
                self.cleared = cleared

            def _content_fallback_owned(self):
                return True

            def _detect_stuck(self, _agents, _now):
                return False

            def _pane_focus_state(self, _agent):
                return False, ""

            def _unconsumed_focus_audit(self, *_args):
                pass

            def _input_verdict(self, _name):
                return {"verdict": self.verdict, "reason": "test"}

            @staticmethod
            def _verdict_degraded(value):
                return guard_mod.Guard._verdict_degraded(value)

            def _agent_pane(self, _agent):
                return "pane-1"

            def _content_receipt_due(self):
                return True

            def _clear_input_attempts(self, _pane, **_kwargs):
                return self.cleared, {}

            def _audit_agent_log(self, *_args, **_kwargs):
                pass

        return Fake()

    def _reason(self, fake, agent):
        return guard_mod.Guard._unconsumed_defer_reason(fake, agent, T0)

    def test_worker_unconsumed_not_deferred(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._fake(Path(tmp))
            agent = {"name": "w1", "agent": "qoder",
                     "agent_status": "idle"}
            self.assertIsNone(self._reason(fake, agent))

    def test_unsupported_kind_not_deferred(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._fake(Path(tmp))
            agent = {"name": "helm", "agent": "cursor",
                     "agent_status": "idle"}
            self.assertIsNone(self._reason(fake, agent))

    def test_content_engine_owned_helm_still_defers(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = self._fake(Path(tmp))
            agent = {"name": "helm", "agent": "qoder",
                     "agent_status": "idle"}
            self.assertEqual(self._reason(fake, agent), "wake-file")


if __name__ == "__main__":
    unittest.main()
