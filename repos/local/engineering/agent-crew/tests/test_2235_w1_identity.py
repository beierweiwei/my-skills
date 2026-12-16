#!/usr/bin/env python3
"""2.2.35 / Backlog 回执闸门 W1：身份底座 crew_identity（设计 v0.7 §3.5.2 N1）。

覆盖：
A. 解析链：HERDR_PANE_ID → dispatch-agents.json（按 pane 精确匹配，0/多 条
   均不可解析）→ herdr_cli.agents() 交叉校验（agent 存在且 pane 一致）；
   env CREW_AGENT_NAME / CREW_ROLE 只作 claim，不一致即拒绝。
B. 失败分型：no-pane / registry-unavailable / unregistered / ambiguous /
   herdr-unavailable / herdr-mismatch / claim-mismatch / role-missing。
C. role 缺失时按 agent 名推导（crew-builder-* → builder），推导不出则拒绝。
D. 默认登记路径 = <git-common-dir>/crew/dispatch-agents.json，非 git 目录
   回退 <root>/.crew/runtime/dispatch-agents.json。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

TESTS_DIR = Path(__file__).resolve().parent
SKILL_ROOT = TESTS_DIR.parent
SCRIPTS = SKILL_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

_SPEC = _support.spec_from_file_location(
    "crew_identity_2235", SCRIPTS / "crew_identity.py")
cid = importlib.util.module_from_spec(_SPEC)
sys.modules["crew_identity_2235"] = cid
_SPEC.loader.exec_module(cid)

PANE = "wR:p18"


def registry(tmp: Path, entries: dict) -> Path:
    path = tmp / ".crew" / "runtime" / "dispatch-agents.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
    return path


def entry(*, role=None, pane=PANE, agent="crew-builder-gate"):
    data = {"agent": agent, "pane": pane, "runtime": "claude"}
    if role is not None:
        data["role"] = role
    return data


def agents(*, name="crew-builder-gate", pane=PANE):
    return [{"agent": name, "name": name, "pane_id": pane,
             "agent_status": "idle"}]


class ResolveIdentityTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def resolve(self, entries, *, pane=PANE, environ=None, agents_list=None,
                registry_path=None):
        path = (registry_path if registry_path is not None
                else registry(self.root, entries))
        return cid.resolve_identity(
            root=self.root, pane=pane, registry_path=path,
            agents_fn=lambda: (agents_list if agents_list is not None
                               else agents()),
            environ=environ or {})

    def test_ok_full_chain(self):
        result = self.resolve({"crew-builder-gate": entry(role="builder")})
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.identity.agent, "crew-builder-gate")
        self.assertEqual(result.identity.role, "builder")
        self.assertEqual(result.identity.pane, PANE)
        self.assertEqual(result.identity.source, "pane+dispatch-agents+herdr")

    def test_no_pane(self):
        result = self.resolve({"crew-builder-gate": entry(role="builder")},
                              pane="")
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "no-pane")

    def test_registry_missing(self):
        result = self.resolve({}, registry_path=self.root / "nope" / "x.json")
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "registry-unavailable")

    def test_registry_bad_json(self):
        path = self.root / ".crew" / "runtime" / "dispatch-agents.json"
        path.parent.mkdir(parents=True)
        path.write_text("{oops", encoding="utf-8")
        result = self.resolve({}, registry_path=path)
        self.assertEqual(result.reason, "registry-unavailable")

    def test_unregistered_pane(self):
        result = self.resolve({"crew-builder-gate": entry(
            role="builder", pane="wR:p99")})
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "unregistered")

    def test_ambiguous_pane(self):
        entries = {"a": entry(role="runner", agent="a"),
                   "b": entry(role="builder", agent="b")}
        result = self.resolve(entries)
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "ambiguous")

    def test_herdr_unavailable(self):
        result = cid.resolve_identity(
            root=self.root, pane=PANE,
            registry_path=registry(self.root, {
                "crew-builder-gate": entry(role="builder")}),
            agents_fn=lambda: (_ for _ in ()).throw(
                cid.HerdrError("boom")),
            environ={})
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "herdr-unavailable")

    def test_herdr_pane_mismatch(self):
        result = self.resolve({"crew-builder-gate": entry(role="builder")},
                              agents_list=agents(pane="wR:p0"))
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "herdr-mismatch")

    def test_claim_mismatch(self):
        result = self.resolve(
            {"crew-builder-gate": entry(role="builder")},
            environ={"CREW_ROLE": "helm"})
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "claim-mismatch")

    def test_claim_agent_mismatch(self):
        result = self.resolve(
            {"crew-builder-gate": entry(role="builder")},
            environ={"CREW_AGENT_NAME": "crew-runner-x"})
        self.assertEqual(result.reason, "claim-mismatch")

    def test_claims_consistent_ok(self):
        result = self.resolve(
            {"crew-builder-gate": entry(role="builder")},
            environ={"CREW_ROLE": "builder",
                     "CREW_AGENT_NAME": "crew-builder-gate"})
        self.assertTrue(result.ok, result.reason)

    def test_role_derived_from_name(self):
        result = self.resolve({"crew-builder-gate": entry()})
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.identity.role, "builder")

    def test_role_missing_and_underivable(self):
        result = self.resolve({"mystery-agent": entry(agent="mystery-agent")},
                              agents_list=agents(name="mystery-agent"))
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "role-missing")

    def test_herdr_without_names_uses_pane(self):
        result = self.resolve(
            {"crew-builder-gate": entry(role="builder")},
            agents_list=[{"pane_id": PANE, "agent_status": "idle"}])
        self.assertTrue(result.ok, result.reason)


class RegistryPathTest(unittest.TestCase):

    def test_non_git_root_fallback(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            self.assertEqual(
                cid.default_registry_path(root),
                root / ".crew" / "runtime" / "dispatch-agents.json")

    def test_first_mate_role(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            path = registry(root, {"crew-x-firstmate": entry(
                role=None, agent="crew-x-firstmate")})
            result = cid.resolve_identity(
                root=root, pane=PANE, registry_path=path,
                agents_fn=lambda: agents(name="crew-x-firstmate"), environ={})
            self.assertTrue(result.ok, result.reason)
            self.assertEqual(result.identity.role, "firstmate")


if __name__ == "__main__":
    unittest.main()
