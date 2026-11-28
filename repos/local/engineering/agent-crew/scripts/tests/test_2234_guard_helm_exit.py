#!/usr/bin/env python3
"""2.2.34 工单 13：guard 连续找不到总舵自动退出。

覆盖：
- 配置：缺省 3；整数夹取 1–60；非整数非法值 fail-safe 到 3 并留标记；
  init 默认配置与 project.config.json 同源。
- 行为：连续 N 轮找不到 `--helm` agent → run_forever 正常返回，guard.log 记
  「连续 N 轮未找到总舵，值守退出」；任一轮找到即清零；handoff phase
  warn/started 豁免不累计，phase 缺失/done 正常累计。
- 退出路径：main 以 rc=0 返回并释放 guard.lock（可再次加锁，无死锁）。

运行：python3 -m unittest scripts/tests/test_2234_guard_helm_exit.py -v
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_2221_stuck_detect import GuardHarness, cg  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def load_init_module(name: str = "init_2234_guard_helm_exit"):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / "init.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class HelmMissingConfigTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".planning").mkdir()

    def write_config(self, guard: dict) -> None:
        (self.root / ".planning" / "orchestration.json").write_text(
            json.dumps({"guard": guard}), encoding="utf-8")

    def test_default_is_three(self):
        self.assertEqual(3, cg.DEFAULT_HELM_MISSING_ROUNDS)
        self.assertEqual(3, cg.load_config(self.root)["guard"]["helmMissingRounds"])

    def test_integer_is_clamped_to_1_60(self):
        for raw, expected in ((1, 1), (3, 3), (60, 60), (0, 1), (-5, 1),
                              (61, 60), (999, 60)):
            with self.subTest(raw=raw):
                self.write_config({"helmMissingRounds": raw})
                guard_cfg = cg.load_config(self.root)["guard"]
                self.assertEqual(expected, guard_cfg["helmMissingRounds"])
                self.assertNotIn("helmMissingRoundsInvalid", guard_cfg)

    def test_invalid_value_fail_safe_to_three(self):
        for raw in ("3", 3.5, True, False, None, ["3"], {"n": 3}):
            with self.subTest(raw=raw):
                self.write_config({"helmMissingRounds": raw})
                guard_cfg = cg.load_config(self.root)["guard"]
                self.assertEqual(3, guard_cfg["helmMissingRounds"])
                self.assertIn("helmMissingRoundsInvalid", guard_cfg)

    def test_missing_key_has_no_invalid_marker(self):
        self.write_config({"wakeCooldownMinutes": 5})
        guard_cfg = cg.load_config(self.root)["guard"]
        self.assertEqual(3, guard_cfg["helmMissingRounds"])
        self.assertNotIn("helmMissingRoundsInvalid", guard_cfg)

    def test_init_default_and_template_match(self):
        init_mod = load_init_module()
        self.assertEqual(3, init_mod.load_defaults()["guard"]["helmMissingRounds"])
        template = json.loads(
            (REPO_ROOT / "templates" / "project.config.json").read_text(encoding="utf-8"))
        self.assertEqual(3, template["guard"]["helmMissingRounds"])


class HelmMissingExitTest(GuardHarness):
    def make_exit_guard(self, rounds: int = 3, **overrides) -> "cg.Guard":
        self.write_guard_config(helmMissingRounds=rounds)
        return self.make_guard(**overrides)

    def assert_no_exit(self, result: dict) -> None:
        self.assertNotIn("guardExit", result)

    def test_counts_missing_rounds_without_exit_before_limit(self):
        self.write_fixture()
        guard = self.make_exit_guard(rounds=3)
        for expected in (1, 2):
            result = guard.run_once()
            self.assert_no_exit(result)
            self.assertEqual(expected, guard.helm_missing_rounds)

    def test_found_round_resets_counter(self):
        self.write_fixture()
        guard = self.make_exit_guard(rounds=3)
        guard.run_once()
        guard.run_once()
        self.assertEqual(2, guard.helm_missing_rounds)

        self.agents = [{"name": "helm-1", "agent_status": "idle"}]
        self.assert_no_exit(guard.run_once())
        self.assertEqual(0, guard.helm_missing_rounds)

        self.agents = []
        guard.run_once()
        self.assertEqual(1, guard.helm_missing_rounds)

    def test_run_forever_exits_after_limit_and_logs_reason(self):
        self.write_fixture()
        guard = self.make_exit_guard(rounds=3, interval=0)

        sleeps: list[float] = []

        def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)
            if len(sleeps) > 10:  # 防回归导致死循环挂住测试
                raise AssertionError("guard 未在缺失上限后退出")

        with mock.patch.object(cg.time, "sleep", fake_sleep):
            guard.run_forever()

        self.assertEqual(3, guard.helm_missing_rounds)
        self.assertEqual(2, len(sleeps))  # 第 3 轮即退出，不再 sleep
        self.assertTrue(any("连续 3 轮未找到总舵，值守退出" in line
                            for line in self.logs))

    def test_warn_handoff_window_is_exempt(self):
        self.write_fixture()
        (self.crew).mkdir(parents=True, exist_ok=True)
        (self.crew / "guard.handoff").write_text(
            "phase=warn\nold=helm-1\noldPane=pane-helm-1\ntime=2026-11-28T00:00:00Z\n",
            encoding="utf-8")
        guard = self.make_exit_guard(rounds=3)
        for _ in range(5):
            self.assert_no_exit(guard.run_once())
            self.assertEqual(0, guard.helm_missing_rounds)
        self.assertFalse(any("值守退出" in line for line in self.logs))

    def test_started_handoff_window_is_exempt(self):
        self.write_fixture()
        self.crew.mkdir(parents=True, exist_ok=True)
        (self.crew / "guard.handoff").write_text(
            "phase=started\nold=helm-1\noldPane=pane-helm-1\nnew=helm-2\n"
            "newPane=pane-helm-2\ntime=2026-11-28T00:00:00Z\n",
            encoding="utf-8")
        guard = self.make_exit_guard(rounds=2)
        for _ in range(3):
            self.assert_no_exit(guard.run_once())
            self.assertEqual(0, guard.helm_missing_rounds)
        self.assertFalse(any("值守退出" in line for line in self.logs))

    def test_done_handoff_counts_against_successor(self):
        self.write_fixture()
        self.crew.mkdir(parents=True, exist_ok=True)
        (self.crew / "guard.handoff").write_text(
            "phase=done\nold=helm-1\noldPane=pane-helm-1\nnew=helm-2\n"
            "newPane=pane-helm-2\nresult=ok\ntime=2026-11-28T00:00:00Z\n",
            encoding="utf-8")
        guard = self.make_exit_guard(rounds=2)

        first = guard.run_once()
        self.assert_no_exit(first)
        self.assertEqual("helm-2", guard.helm)  # 改监控继任
        self.assertEqual(1, guard.helm_missing_rounds)
        second = guard.run_once()
        self.assertTrue(second.get("guardExit"))
        self.assertEqual(2, second["helmMissingRounds"])

    def test_invalid_config_logged_once_and_fail_safe(self):
        self.write_fixture()
        self.write_guard_config(helmMissingRounds="3")
        self.agents = [{"name": "helm-1", "agent_status": "idle"}]
        guard = self.make_guard()
        guard.run_once()
        guard.run_once()
        self.assertTrue(any("helmMissingRounds 非法值" in line
                            and "fail-safe 到 3" in line for line in self.logs))
        self.assertEqual(1, sum("helmMissingRounds 非法值" in line
                                for line in self.logs))

    def test_main_exits_zero_and_releases_lock(self):
        self.write_fixture()
        self.write_guard_config(helmMissingRounds=2)
        sleeps: list[float] = []

        def bounded_sleep(seconds: float) -> None:
            sleeps.append(seconds)
            if len(sleeps) > 10:  # 旧实现无退出收敛时防挂住测试
                raise AssertionError("guard 未在缺失上限后退出")

        with mock.patch.object(cg, "herdr_agents", lambda: []), \
                mock.patch.object(cg.time, "sleep", bounded_sleep):
            code, out, err = self.run_main([
                "--root", str(self.root), "--crew-dir", str(self.crew),
                "--helm", "helm-1", "--interval", "1"])

        self.assertEqual(0, code, out + err)
        log_text = (self.crew / "guard.log").read_text(encoding="utf-8")
        self.assertIn("连续 2 轮未找到总舵，值守退出", log_text)
        # 锁已由 main 的 finally 释放：可再次非阻塞加锁（无死锁）。
        again = cg.acquire_lock(self.crew)
        self.assertIsNotNone(again)
        again.close()


if __name__ == "__main__":
    unittest.main()
