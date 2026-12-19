#!/usr/bin/env python3
"""2.2.108/P0：幂等队列宽限（P0-1）与 worker 自关工位（P0-2）。

覆盖：
① queued 未消费在宽限内 skip，文案给 --force/--replay；
② queued 超宽限（默认 60s）允许同文重投，ledger 记 attempts；
③ --replay 解析为人工放行；
④ dispatch close：worker 无 --by-owner --reason → rc=2；带则放行并留痕；
⑤ preflight closecheck：worker 自关 warn，helm/dispatch 不报；
⑥ 首注入模板精简（身份 + `crew read role` 入口 + 工单后续投递）且不含重复规则/启动摘要（2.2.108 P0-3/T249/T329）。

运行：python3 -m unittest discover -s tests -p 'test_t238_p0_worker_close_queue.py'
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

SKILL_DIR = Path(__file__).resolve().parent.parent
SCRIPTS = SKILL_DIR / "scripts"
sys.path.insert(0, str(SCRIPTS))

import _support  # noqa: E402

crew_protocol = _support.compat_module("crew_protocol.py")
from crew_cli.dispatch import dedupe as dispatch_dedupe  # noqa: E402

_preflight_spec = _support.spec_from_file_location(
    "crew_preflight_t238", SCRIPTS / "crew-preflight.py")
crew_preflight = importlib.util.module_from_spec(_preflight_spec)
sys.modules["crew_preflight_t238"] = crew_preflight
_preflight_spec.loader.exec_module(crew_preflight)

_spec = _support.spec_from_file_location(
    "dispatch_t238", SCRIPTS / "dispatch.py")
dispatch_mod = importlib.util.module_from_spec(_spec)
sys.modules["dispatch_t238"] = dispatch_mod
_spec.loader.exec_module(dispatch_mod)


class QueueGraceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.crew = self.base / "crew"
        self.msg = "# 工单\n修复登录。\n"
        self.kw = dict(project="p", sender="helm", target="builder-1",
                       kind="task", task="T238", dedupe_key="T238",
                       message=self.msg, config={"mode": "enforce"})

    def decide(self, now: float, **extra):
        return dispatch_dedupe.precheck_and_reserve(
            self.crew, now=now, **self.kw, **extra)

    def test_queued_skip_within_grace_then_retry_after_grace(self):
        t0 = time.time()
        first = self.decide(t0)
        self.assertEqual("ok", first.action)
        dispatch_dedupe.mark(self.crew, first.dispatch_id, "queued")
        within = self.decide(t0 + 30)
        self.assertEqual("skip", within.action)
        self.assertIn("--force", within.message)
        self.assertIn("--replay", within.message)
        after = self.decide(t0 + 61)
        self.assertEqual("ok", after.action)
        self.assertTrue(any("queued" in item for item in after.warnings))
        rows = [json.loads(line) for line in
                (self.crew / "dispatch-ledger.jsonl").read_text(
                    encoding="utf-8").splitlines() if line.strip()]
        intents = [row for row in rows
                   if row.get("dispatch_id") == after.dispatch_id
                   and row.get("status") == "intent"]
        self.assertTrue(intents)
        self.assertEqual(1, intents[-1].get("attempts"))

    def test_force_or_replay_bypasses_skip(self):
        t0 = time.time()
        first = self.decide(t0)
        dispatch_dedupe.mark(self.crew, first.dispatch_id, "queued")
        forced = self.decide(t0 + 5, force=True, reason="确认未消费重投")
        self.assertEqual("ok", forced.action)
        self.assertTrue(any("--replay" in item or "人工" in item
                            for item in forced.warnings))

    def test_replay_flag_parses(self):
        args = dispatch_mod.build_parser().parse_args(
            ["prompt", "--agent", "a", "--message-file", "x", "--replay"])
        self.assertTrue(args.replay)


class WorkerCloseTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "repo"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)

    def close_args(self, *extra: str):
        return dispatch_mod.build_parser().parse_args(
            ["--root", str(self.root), "close", "--agent", "w1", *extra])

    def run_close(self, args, env_name: str):
        out, err = io.StringIO(), io.StringIO()
        patches = {
            "registry_lock": mock.Mock(return_value=contextlib.nullcontext()),
            "load_registry": mock.Mock(return_value={
                "w1": {"role": "builder", "runtime": "claude",
                       "pane": "w1:p1"}}),
            "herdr_agents_locked": mock.Mock(return_value=[]),
            "run_herdr": mock.Mock(return_value=""),
            "save_registry": mock.Mock(),
            "release_occupancy_owners": mock.Mock(return_value={}),
            "_close_orphan_warnings": mock.Mock(return_value=[]),
        }
        with mock.patch.dict(os.environ, {"CREW_AGENT_NAME": env_name}), \
                mock.patch.multiple(dispatch_mod, **patches), \
                redirect_stdout(out), redirect_stderr(err):
            code = dispatch_mod.cmd_close(args, self.root)
        return code, out.getvalue(), err.getvalue(), patches

    def test_worker_close_blocked_without_by_owner(self):
        with self.assertRaises(dispatch_mod.DispatchError) as ctx:
            self.run_close(self.close_args(), "crew-builder-x")
        self.assertEqual(2, ctx.exception.code)
        self.assertIn("worker-self-close", str(ctx.exception))

    def test_worker_close_allowed_with_by_owner_reason(self):
        code, _out, _err, patches = self.run_close(
            self.close_args("--by-owner", "--reason", "任务完成自关"),
            "crew-builder-x")
        self.assertEqual(0, code)
        patches["run_herdr"].assert_called()
        rows = [json.loads(line) for line in
                (crew_protocol.crew_root(self.root) / "agent-log.jsonl")
                .read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertTrue(rows[-1].get("byOwner"))

    def test_helm_close_not_restricted(self):
        code, _out, _err, _patches = self.run_close(
            self.close_args(), "crew-helm")
        self.assertEqual(0, code)


class CloseCheckPreflightTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.crew = Path(self._tmp.name) / "crew"
        self.crew.mkdir(parents=True, exist_ok=True)

    def write_log(self, sender: str, **extra) -> None:
        row = {"ts": dispatch_mod.utc_now(), "action": "close",
               "agent": "w1", "sender": sender, "result": "ok", **extra}
        (self.crew / "agent-log.jsonl").write_text(
            json.dumps(row) + "\n", encoding="utf-8")

    def test_worker_close_is_warn(self):
        self.write_log("crew-builder-x")
        item = crew_preflight.check_close_safety(self.crew)
        self.assertFalse(item["ok"])
        self.assertIn("worker 自关", item["value"])

    def test_helm_and_manual_close_ok(self):
        self.write_log("crew-helm")
        calls = [json.loads(line) for line in
                 (self.crew / "agent-log.jsonl").read_text().splitlines()]
        calls.append({"ts": dispatch_mod.utc_now(), "action": "close",
                      "agent": "w2", "sender": "dispatch", "result": "ok"})
        (self.crew / "agent-log.jsonl").write_text(
            "\n".join(json.dumps(row) for row in calls) + "\n",
            encoding="utf-8")
        self.assertTrue(crew_preflight.check_close_safety(self.crew)["ok"])


class FirstInjectSlimTest(unittest.TestCase):
    def test_template_slim_and_no_duplicate_rules(self):
        template = dispatch_mod.CLAUDE_FIRST_INJECT_TEMPLATE.format(
            name="w1", role="builder")
        self.assertLessEqual(len(template.encode("utf-8")), 220)
        self.assertIn("crew read role builder", template)
        self.assertIn("工单随后续消息投递", template)
        self.assertNotIn(".crew/agents/builder.md", template)
        self.assertNotIn("启动摘要", template)
        self.assertNotIn("工单在本次注入消息中", template)
        for phrase in ("首报只回", "首报后必须执行", "禁止使用交互式",
                       "crew-read.py 取段", "{read_entry}", "{dialog_rule}"):
            self.assertNotIn(phrase, template)


if __name__ == "__main__":
    unittest.main()
