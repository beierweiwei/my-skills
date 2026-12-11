#!/usr/bin/env python3
"""T233 S3/M2 第三片：night-guard 引擎接管（注入/inbox/lease/回滚）。"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))


def _load(name: str, filename: str | None = None):
    spec = importlib.util.spec_from_file_location(
        name, SCRIPTS / (filename or f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


night = _load("crew_wake_nightguard")
night_guard = _load("night_guard_t233", "night-guard.py")
cw = _load("crew_wake")
T0 = 1_700_000_000.0
MESSAGE = "夜间巡检正文不变"


def make_root(tmp: str, mode: str = "on", channels=("night-guard",)) -> Path:
    root = Path(tmp)
    (root / ".planning").mkdir(parents=True, exist_ok=True)
    (root / ".planning" / "orchestration.json").write_text(json.dumps({
        "wakeEngine": {"mode": mode, "channels": list(channels)}}),
        encoding="utf-8")
    return root


class NightGuardEngineTest(unittest.TestCase):
    def test_done_idle_injects_exactly_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            prompts = []
            result = night.process(
                root, crew_dir=root / ".crew", helm="helm", idle_since=T0,
                status="idle", message=MESSAGE,
                prompt_fn=lambda h, m: prompts.append((h, m)) or True, now=T0)
            self.assertEqual(result["action"], "inject")
            self.assertEqual(result["injected"], 1)
            self.assertEqual(len(prompts), 1)
            audit = (root / ".crew" / "wake-decisions.jsonl").read_text("utf-8")
            self.assertIn("night-guard", audit)
            self.assertNotIn(MESSAGE, audit)  # 审计无正文

    def test_second_wake_same_event_waits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            prompts = []
            fn = lambda h, m: prompts.append((h, m)) or True
            night.process(root, crew_dir=root / ".crew", helm="helm",
                          idle_since=T0, status="idle", message=MESSAGE,
                          prompt_fn=fn, now=T0)
            result = night.process(root, crew_dir=root / ".crew", helm="helm",
                                   idle_since=T0, status="idle",
                                   message=MESSAGE, prompt_fn=fn, now=T0 + 1)
            self.assertEqual(result["action"], "wait-retry")
            self.assertEqual(len(prompts), 1)

    def test_approval_inbox_without_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            prompts = []
            result = night.process(
                root, crew_dir=root / ".crew", helm="helm", idle_since=T0,
                status="idle", message=MESSAGE,
                prompt_fn=lambda h, m: prompts.append(m) or True,
                approval_open=True, now=T0)
            self.assertEqual(result["action"], "inbox")
            self.assertEqual(prompts, [])
            inbox = list((root / ".crew" / "inbox").glob("notify-*.json"))
            self.assertEqual(len(inbox), 1)
            self.assertTrue(json.loads(inbox[0].read_text())["receipt_required"])

    def test_busy_inbox_without_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            prompts = []
            result = night.process(
                root, crew_dir=root / ".crew", helm="helm", idle_since=T0,
                status="working", message=MESSAGE,
                prompt_fn=lambda h, m: prompts.append(m) or True, now=T0)
            self.assertEqual(result["action"], "inbox")
            self.assertEqual(prompts, [])

    def test_lease_held_by_other_process_waits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            (root / ".crew").mkdir(parents=True, exist_ok=True)
            key = cw.state_key("helm", f"night:helm|{int(T0)}")
            store = cw.WakeStore(root / ".crew" / "wake-state.json")
            self.assertIsNotNone(store.acquire(key, "guard",
                                               target="helm",
                                               event_id=f"night:helm|{int(T0)}",
                                               now=T0))
            prompts = []
            result = night.process(
                root, crew_dir=root / ".crew", helm="helm", idle_since=T0,
                status="idle", message=MESSAGE,
                prompt_fn=lambda h, m: prompts.append(m) or True, now=T0 + 1)
            self.assertEqual(result["action"], "wait-retry")
            self.assertEqual(prompts, [])
            item = store.get_item(key)
            self.assertGreater(item.next_attempt_at, T0 + 1)

    def test_prompt_failure_marks_not_delivered(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            result = night.process(
                root, crew_dir=root / ".crew", helm="helm", idle_since=T0,
                status="done", message=MESSAGE,
                prompt_fn=lambda h, m: False, now=T0)
            self.assertEqual(result["injected"], 0)
            item = cw.WakeStore(root / ".crew" / "wake-state.json").get_item(
                cw.state_key("helm", f"night:helm|{int(T0)}"))
            self.assertEqual(item.phase, "retry")
            self.assertEqual(item.attempts, 1)
            self.assertGreater(item.next_attempt_at, T0)

    def test_approval_unavailable_is_audited(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            night.process(root, crew_dir=root / ".crew", helm="helm",
                          idle_since=T0, status="idle", message=MESSAGE,
                          prompt_fn=lambda h, m: True, now=T0)
            audit = (root / ".crew" / "wake-decisions.jsonl").read_text("utf-8")
            self.assertIn("approval_unavailable", audit)
            self.assertIn('"approval_unavailable": true', audit)

    def test_shared_crew_dir_resolution(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            import crew_paths
            expected = crew_paths.crew_dir(root)
            self.assertEqual(night_guard.resolve_crew_dir(root), expected)
            self.assertEqual(expected, root / ".git" / "crew")

    def test_engine_circuit_and_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            night_guard.ENGINE_STATE.update(
                {"error_streak": 0, "circuit_until": 0.0})
            for _ in range(3):
                night_guard.record_engine_error(T0)
            self.assertFalse(night_guard.engine_allowed(root, T0 + 1))
            night_guard.ENGINE_STATE["circuit_until"] = 0.0
            self.assertTrue(night_guard.engine_allowed(root, T0 + 2))

    def test_notify_error_writes_inbox_with_ack(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            crew = root / ".crew"
            night.notify_error(crew, "helm", T0, T0)
            inbox = list((crew / "inbox").glob("notify-*.json"))
            self.assertEqual(len(inbox), 1)
            self.assertTrue(json.loads(inbox[0].read_text())["receipt_required"])

    def test_circuit_state_persists_across_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            crew = root / ".crew"
            crew.mkdir(parents=True, exist_ok=True)
            night_guard.ENGINE_STATE.update(
                {"error_streak": 0, "circuit_until": 0.0})
            for _ in range(3):
                night_guard.record_engine_error(T0, crew)
            self.assertTrue((crew / night_guard.NIGHT_STATE_FILE).exists())
            # 模拟进程重启：内存清零后从磁盘加载
            night_guard.ENGINE_STATE.update(
                {"error_streak": 0, "circuit_until": 0.0})
            night_guard.ENGINE_STATE.update(
                night_guard.load_engine_state(crew))
            self.assertFalse(night_guard.engine_allowed(root, T0 + 1, crew))

    def test_first_failure_at_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            fn = lambda h, m: False
            night.process(root, crew_dir=root / ".crew", helm="helm",
                          idle_since=T0, status="idle", message=MESSAGE,
                          prompt_fn=fn, now=T0)
            night.process(root, crew_dir=root / ".crew", helm="helm",
                          idle_since=T0, status="idle", message=MESSAGE,
                          prompt_fn=fn, now=T0 + 10)
            item = cw.WakeStore(root / ".crew" / "wake-state.json").get_item(
                cw.state_key("helm", f"night:helm|{int(T0)}"))
            self.assertEqual(item.attempts, 2)
            self.assertEqual(item.first_failure_at, T0)

    def test_notification_ident_matches_guard_formula(self):
        import hashlib
        material = "\x1f".join(["src", "helm", "m", "1"])
        expected = "notify-" + hashlib.sha256(
            material.encode("utf-8")).hexdigest()[:16]
        self.assertEqual(night.notification_ident("src", "helm", "m", True),
                         expected)

    def test_owns_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            self.assertTrue(night.owns(root))
            (root / ".planning" / "orchestration.json").write_text(
                json.dumps({"wakeEngine": {"mode": "on", "channels": []}}))
            self.assertFalse(night.owns(root))

    def test_import_has_no_side_effects(self):
        code = (
            "import importlib.util, os, sys, threading;"
            f"spec=importlib.util.spec_from_file_location('probe_ng', {str(SCRIPTS / 'crew_wake_nightguard.py')!r});"
            "mod=importlib.util.module_from_spec(spec);"
            "sys.modules['probe_ng']=mod;spec.loader.exec_module(mod);"
            "assert threading.active_count()==1;"
            "assert os.listdir('.')==[]"
        )
        with tempfile.TemporaryDirectory() as tmp:
            import subprocess
            subprocess.run([sys.executable, "-I", "-c", code], cwd=tmp,
                           check=True, capture_output=True, text=True)


class NightGuardMainTest(unittest.TestCase):
    def _run_main(self, tmp: str, channels):
        root = make_root(tmp, channels=channels)
        (root / ".crew").mkdir(parents=True, exist_ok=True)
        night_guard.ENGINE_STATE.update(
            {"error_streak": 0, "circuit_until": 0.0})
        done = mock.Mock()
        done.exists.side_effect = [False, False, True]
        agents = [{"name": night_guard.HELM, "agent_status": "idle",
                   "pane_id": "p1"}]
        prompts = []
        with mock.patch.object(night_guard, "ROOT", root), \
                mock.patch.object(night_guard, "DONE", done), \
                mock.patch.object(night_guard, "LOG", root / "ng.log"), \
                mock.patch.object(night_guard, "herdr_agents",
                                  return_value=agents), \
                mock.patch.object(night_guard, "workspace_id",
                                  return_value=""), \
                mock.patch.object(night_guard, "prompt_helm",
                                  side_effect=lambda h, m: (
                                      prompts.append((h, m)), True)[1]), \
                mock.patch.object(night_guard.time, "sleep",
                                  return_value=None), \
                mock.patch.object(night, "process",
                                  wraps=night.process) as proc:
            self.assertEqual(night_guard.main(), 0)
        return prompts, proc

    def test_main_uses_engine_once_and_skips_old_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            prompts, proc = self._run_main(tmp, ("night-guard",))
            self.assertEqual(proc.call_count, 1)
            self.assertEqual(len(prompts), 1)  # prompt_fn 由引擎调用一次

    def test_main_circuit_uses_old_prompt_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            (root / ".crew").mkdir(parents=True, exist_ok=True)
            done = mock.Mock()
            done.exists.side_effect = [False, False, True]
            agents = [{"name": night_guard.HELM, "agent_status": "idle",
                       "pane_id": "p1"}]
            prompts = []
            night_guard.save_engine_state(
                root / ".crew",
                {"error_streak": 0, "circuit_until": time.time() + 600})
            night_guard.ENGINE_STATE.update(
                {"error_streak": 0, "circuit_until": 0.0})
            with mock.patch.object(night_guard, "ROOT", root), \
                    mock.patch.object(night_guard, "DONE", done), \
                    mock.patch.object(night_guard, "LOG", root / "ng.log"), \
                    mock.patch.object(night_guard, "herdr_agents",
                                      return_value=agents), \
                    mock.patch.object(night_guard, "workspace_id",
                                      return_value=""), \
                    mock.patch.object(night_guard, "prompt_helm",
                                      side_effect=lambda h, m: (
                                          prompts.append((h, m)), True)[1]), \
                    mock.patch.object(night_guard.time, "sleep"), \
                    mock.patch.object(night, "process") as proc:
                self.assertEqual(night_guard.main(), 0)
            proc.assert_not_called()
            self.assertEqual(len(prompts), 1)

    def test_main_restart_honors_persisted_circuit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            crew = root / ".crew"
            crew.mkdir(parents=True, exist_ok=True)
            night_guard.save_engine_state(
                crew, {"error_streak": 0, "circuit_until": time.time() + 600})
            night_guard.ENGINE_STATE.update(
                {"error_streak": 0, "circuit_until": 0.0})  # 模拟新进程
            done = mock.Mock()
            done.exists.side_effect = [False, False, True]
            agents = [{"name": night_guard.HELM, "agent_status": "idle",
                       "pane_id": "p1"}]
            prompts = []
            with mock.patch.object(night_guard, "ROOT", root), \
                    mock.patch.object(night_guard, "DONE", done), \
                    mock.patch.object(night_guard, "LOG", root / "ng.log"), \
                    mock.patch.object(night_guard, "herdr_agents",
                                      return_value=agents), \
                    mock.patch.object(night_guard, "workspace_id",
                                      return_value=""), \
                    mock.patch.object(night_guard, "prompt_helm",
                                      side_effect=lambda h, m: (
                                          prompts.append((h, m)), True)[1]), \
                    mock.patch.object(night_guard.time, "sleep"), \
                    mock.patch.object(night, "process") as proc:
                self.assertEqual(night_guard.main(), 0)
            proc.assert_not_called()
            self.assertEqual(len(prompts), 1)

    def test_main_rollback_uses_old_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            prompts, proc = self._run_main(tmp, ())
            self.assertEqual(proc.call_count, 0)
            self.assertEqual(len(prompts), 1)  # 旧路径 prompt_helm


if __name__ == "__main__":
    unittest.main()
