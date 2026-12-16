#!/usr/bin/env python3
"""T240：guard 交接 brief 过 T235 分类门禁 + 自愈同步 helm.agentName。

覆盖：
A. `_handoff_send_brief` 的 prompt args 含稳定唯一 dedupe-key 与 --replay；
B. 生成 args 走真实 `dispatch._precheck_dispatch` 不被 unclassified 拦截，
   同内容重发（重试/自愈）不被幂等 skip 吞掉；
C. 两条自愈路径同步配置 helm.agentName 并留痕；
D. `--flush` / `--compact` 内部入口不受 unclassified 门禁影响；start-helm.sh 同修。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from crew_cli import dispatch as d  # noqa: E402


def _load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


GUARD = _load("t240_guard_mod", "crew-guard.py")


def make_guard(tmp: str, helm: str = "helm-old"):
    root = Path(tmp) / "proj"
    guard = object.__new__(GUARD.Guard)
    guard.root = root
    guard.crew_dir = root / ".crew"
    guard.root.mkdir(parents=True, exist_ok=True)
    guard.crew_dir.mkdir(parents=True, exist_ok=True)
    (guard.root / ".planning").mkdir(parents=True, exist_ok=True)
    guard.helm = helm
    guard.logs: list[str] = []
    guard.log = lambda message: guard.logs.append(message)
    guard.dispatch = lambda root, args: (0, "", "")
    guard.clock = lambda: 1_000_000.0
    return guard


def write_config(guard, agent_name: str) -> Path:
    path = guard.root / ".crew" / "orchestration.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "projectId": "proj",
        "helm": {"agentName": agent_name},
        "dispatchDedupe": {
            "mode": "enforce", "requireDedupeKey": True,
            "exactBlock": True, "requireTaskOwner": True,
        },
    }), encoding="utf-8")
    return path


def helm_agent(name: str, pane: str, tab: str, status: str) -> dict:
    return {"name": name, "pane_id": pane, "tab_id": tab,
            "agent_status": status}


class HandoffBriefPromptArgsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.guard = make_guard(self._tmp.name)
        self.calls: list[list[str]] = []

        def fake_dispatch(root, args):
            self.calls.append(list(args))
            return 0, "", ""

        self.guard.dispatch = fake_dispatch

    def test_brief_prompt_has_dedupe_key_and_replay(self):
        ctx = {"base": {"old": "helm-old"}, "successor": "helm-new",
               "ctx_k": 600, "pct": 0.6}
        self.assertIsNone(self.guard._handoff_send_brief(ctx))
        args = self.calls[-1]
        self.assertEqual("prompt", args[0])
        self.assertIn("--dedupe-key", args)
        key_index = args.index("--dedupe-key")
        self.assertEqual("handoff:helm-old->helm-new", args[key_index + 1])
        self.assertIn("--replay", args)
        self.assertTrue(Path(ctx["base"]["briefFile"]).exists())


class HandoffBriefRealPrecheckTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.guard = make_guard(self._tmp.name)
        write_config(self.guard, "helm-old")
        self.parser = d.build_parser()
        self.decisions = []

        def fake_dispatch(root, argv):
            ns = self.parser.parse_args(argv)
            message = Path(ns.message_file).read_text(encoding="utf-8")
            decision = d._precheck_dispatch(
                ns, root, ns.agent, message, ns.task)
            self.decisions.append(decision)
            return 0, "", ""

        self.guard.dispatch = fake_dispatch

    def test_brief_not_blocked_by_unclassified_and_retry_not_skipped(self):
        ctx = {"base": {"old": "helm-old"}, "successor": "helm-new",
               "ctx_k": 600, "pct": 0.6}
        self.assertIsNone(self.guard._handoff_send_brief(ctx))
        self.assertNotEqual("block", self.decisions[-1].action)
        self.assertNotEqual("unclassified", self.decisions[-1].code)
        # 同 target 同文重发（重试/自愈）必须继续放行，不得幂等 skip。
        retry = {"base": {"old": "helm-old"}, "successor": "helm-new",
                 "ctx_k": 600, "pct": 0.6}
        self.assertIsNone(self.guard._handoff_send_brief(retry))
        self.assertIn(self.decisions[-1].action, ("ok", "warn"))


class SelfHealSyncAgentNameTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.guard = make_guard(self._tmp.name)
        self.config = write_config(self.guard, "helm-old")
        self.written: list[dict] = []
        self.guard._write_handoff = lambda **kw: self.written.append(kw)
        self.guard._notify_handoff = lambda *args: None
        self.guard.stuck_detect = lambda agents, now: []
        self.agents = [helm_agent("helm-new", "p2", "t2", "idle")]

    def config_helm_name(self) -> str:
        return json.loads(self.config.read_text(encoding="utf-8"))[
            "helm"]["agentName"]

    def test_registry_self_heal_syncs_helm_agent_name(self):
        self.guard._dispatch_registry = lambda: {
            "helm-old": {"role": "helm", "pane": "p1",
                         "startedAt": "2026-12-10T08:00:00Z"},
            "helm-new": {"role": "helm", "pane": "p2",
                         "startedAt": "2026-12-10T09:00:00Z"},
        }
        healed = self.guard._recover_failed_handoff_via_registry(
            {"new": "helm-new", "old": "helm-old", "result": "failed"},
            self.agents)
        self.assertTrue(healed)
        self.assertEqual("helm-new", self.config_helm_name())
        self.assertTrue(any("helm.agentName 已更新为 helm-new" in line
                            for line in self.guard.logs), self.guard.logs)

    def test_first_report_self_heal_syncs_helm_agent_name(self):
        self.guard._inbox_receipts = lambda: [
            {"from": "helm-new", "status": "done",
             "ts": "2026-12-10T10:00:00Z"}]
        self.guard._record_first_report = lambda *a, **k: None
        fields = {"new": "helm-new", "old": "helm-old",
                  "startedAt": "2026-12-10T09:00:00Z"}
        healed = self.guard._recover_failed_handoff(fields, self.agents)
        self.assertTrue(healed)
        self.assertEqual("helm-new", self.config_helm_name())
        self.assertTrue(any("helm.agentName 已更新为 helm-new" in line
                            for line in self.guard.logs), self.guard.logs)


class InternalPromptGateScanTest(unittest.TestCase):
    """D：--flush 与 --compact 路径不经过 unclassified 门禁；start-helm.sh 同修。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".planning").mkdir()
        (self.root / ".crew" / "runtime").mkdir(parents=True, exist_ok=True)
        (self.root / ".crew" / "orchestration.json").parent.mkdir(parents=True, exist_ok=True)
        (self.root / ".crew" / "orchestration.json").write_text(json.dumps({
            "projectId": "proj",
            "dispatchDedupe": {"mode": "enforce", "requireDedupeKey": True},
        }), encoding="utf-8")
        (self.root / ".crew" / "runtime" / "dispatch-agents.json").write_text(
            json.dumps({"helm-x": {"role": "helm", "runtime": "claude",
                                   "agent": "helm-x"}}), encoding="utf-8")

    def args(self, **overrides) -> Namespace:
        base = dict(agent="helm-x", message=None, message_file=None, json=True,
                    task=None, no_require_receipt=False,
                    allow_unknown_ctx=False, flush=False, compact=False)
        base.update(overrides)
        return Namespace(**base)

    def test_flush_path_skips_unclassified_precheck(self):
        with mock.patch.object(d, "_repo_guard_prompt"), \
                mock.patch.object(d, "_prompt_flush", return_value=0), \
                mock.patch.object(d, "_precheck_dispatch") as precheck:
            self.assertEqual(0, d.cmd_prompt(self.args(flush=True), self.root))
        precheck.assert_not_called()

    def test_compact_path_skips_unclassified_precheck(self):
        with mock.patch.object(d, "_repo_guard_prompt"), \
                mock.patch.object(d, "_precheck_dispatch") as precheck, \
                mock.patch.object(d, "_prompt_check_ctx", return_value="ctx"), \
                mock.patch.object(d, "_prompt_check_focus",
                                  return_value=False), \
                mock.patch.object(d, "_prompt_check_approvals"), \
                mock.patch.object(d, "_prompt_deliver"):
            self.assertEqual(0, d.cmd_prompt(self.args(compact=True), self.root))
        precheck.assert_not_called()

    def test_start_helm_prompt_has_dedupe_key_and_replay(self):
        text = (_support.SKILL_ROOT / "crew_cli" / "admin" / "start_helm.py").read_text(encoding="utf-8")
        self.assertIn("--dedupe-key", text)
        self.assertIn("start-helm:", text)
        self.assertIn("--replay", text)


if __name__ == "__main__":
    unittest.main()
