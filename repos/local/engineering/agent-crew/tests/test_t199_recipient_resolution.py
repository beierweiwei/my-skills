#!/usr/bin/env python3
"""T199：泛化收件人 helm/firstmate 的 ls 未读与 guard 归属一致性。"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import _support  # noqa: E402

_TESTS = Path(__file__).resolve().parent
_SCRIPTS = _TESTS.parent


def _load(name: str, path: Path):
    spec = _support.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


identity = _load("identity_t199", _SCRIPTS / "crew_identity.py")
msg = _load("msg_t199", _SCRIPTS / "crew-msg.py")
guard = _load("guard_t199", _SCRIPTS / "crew-guard.py")


class RecipientFixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        self.crew = self.root / ".crew" / "runtime"
        (self.crew / "inbox").mkdir(parents=True)
        (self.root / ".planning").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / ".planning" / "orchestration.json").write_text(
            json.dumps({"helm": {"agentName": "helm-main"}}), encoding="utf-8")
        (self.crew / "dispatch-agents.json").write_text(json.dumps({
            "helm-main": {"role": "helm", "pane": "w1:p1"},
            "fm-1": {"role": "firstmate", "pane": "w1:p2"},
            "builder-1": {"role": "builder", "pane": "w1:p3"},
        }), encoding="utf-8")

    def write_receipt(self, rid: str, to: str, status: str = "done",
                      sender: str = "builder-1") -> dict:
        data = {"receipt_id": rid, "from": sender, "to": to,
                "status": status, "task": "T199", "summary": "x"}
        (self.crew / "inbox" / f"{rid}.json").write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return data


class ResolverTest(RecipientFixture):
    def test_generic_roles_resolve_to_current_instances(self):
        self.assertEqual({"helm-main"},
                         identity.resolve_recipient_names(self.root, "helm"))
        self.assertEqual({"fm-1"},
                         identity.resolve_recipient_names(self.root, "firstmate"))
        self.assertEqual({"builder-1"},
                         identity.resolve_recipient_names(self.root, "builder-1"))


class LsUnreadTest(RecipientFixture):
    def _args(self):
        return SimpleNamespace(unread=True, all=False, since=None)

    def test_generic_helm_visible_and_specific_unaffected(self):
        generic = self.write_receipt("r-helm", "helm")
        specific = self.write_receipt("r-builder", "builder-1")
        warnings: list[str] = []
        with mock.patch.object(msg, "_ls_scope",
                               return_value=("helm-main", "")):
            result, scope = msg._filter_default_ls(
                [generic, specific], self.crew, self._args(), warnings)
        self.assertEqual("helm-main", scope["agent"])
        self.assertEqual(["r-helm"], [r["receipt_id"] for r in result])

    def test_mark_read_removes_generic_from_unread(self):
        generic = self.write_receipt("r-helm", "helm")
        (self.crew / "inbox-read-cursor.json").write_text(
            json.dumps({"version": 1, "read": {"r-helm": "2026-12-07T00:00:00Z"}}),
            encoding="utf-8")
        with mock.patch.object(msg, "_ls_scope",
                               return_value=("helm-main", "")):
            result, _scope = msg._filter_default_ls(
                [generic], self.crew, self._args(), [])
        self.assertEqual([], result)


class GuardResolutionTest(RecipientFixture):
    def _ns(self):
        return SimpleNamespace(root=self.root, helm="helm-main", crew_dir=self.crew)

    def test_targets_helm_resolves_generic_and_rejects_others(self):
        ns = self._ns()
        registry = json.loads(
            (self.crew / "dispatch-agents.json").read_text(encoding="utf-8"))
        self.assertTrue(guard.Guard._receipt_targets_helm(
            ns, {"to": "helm"}, registry))
        self.assertFalse(guard.Guard._receipt_targets_helm(
            ns, {"to": "fm-1"}, registry))

    def test_read_cursor_stops_guard_unread(self):
        self.write_receipt("r-helm", "helm")
        ns = self._ns()
        ns._read_cursor_ids = lambda: guard.Guard._read_cursor_ids(ns)
        ns._inbox_receipts = lambda: guard.Guard._inbox_receipts(ns)
        self.assertEqual(1, len(guard.Guard._unread_inbox_receipts(ns)))
        (self.crew / "inbox-read-cursor.json").write_text(
            json.dumps({"version": 1, "read": {"r-helm": "2026-12-07T00:00:00Z"}}),
            encoding="utf-8")
        self.assertEqual([], guard.Guard._unread_inbox_receipts(ns))

    def test_generic_helm_single_bucket(self):
        receipt = self.write_receipt("r-helm", "helm")
        ns = SimpleNamespace(
            root=self.root, crew_dir=self.crew, helm="helm-main",
            _dispatch_registry=lambda: json.loads(
                (self.crew / "dispatch-agents.json").read_text(encoding="utf-8")),
            _refused_prompts=lambda: [],
            _match_unconsumed_owner=guard.Guard._match_unconsumed_owner)
        candidates, keys = guard.Guard._collect_unconsumed_candidates(
            ns, [{"name": "helm-main"}, {"name": "fm-1"}], [receipt])
        self.assertEqual(["helm-main"], list(candidates))
        self.assertEqual({"receipt|r-helm"}, keys)

    def test_generic_firstmate_attributed_once(self):
        receipt = self.write_receipt("r-fm", "firstmate")
        ns = SimpleNamespace(
            root=self.root, crew_dir=self.crew,
            _dispatch_registry=lambda: json.loads(
                (self.crew / "dispatch-agents.json").read_text(encoding="utf-8")),
            _refused_prompts=lambda: [],
            _match_unconsumed_owner=guard.Guard._match_unconsumed_owner)
        candidates, keys = guard.Guard._collect_unconsumed_candidates(
            ns, [{"name": "fm-1"}], [receipt])
        self.assertEqual(["receipt|r-fm|fm-1"],
                         [key for key, _ in candidates["fm-1"]])
        self.assertEqual({"receipt|r-fm"}, keys)

    def test_generic_firstmate_broadcasts_per_instance(self):
        receipt = self.write_receipt("r-fm2", "firstmate")
        ns = SimpleNamespace(
            root=self.root, crew_dir=self.crew,
            _dispatch_registry=lambda: json.loads(
                (self.crew / "dispatch-agents.json").read_text(encoding="utf-8")),
            _refused_prompts=lambda: [],
            _match_unconsumed_owner=guard.Guard._match_unconsumed_owner)
        registry = (self.crew / "dispatch-agents.json").read_text(encoding="utf-8")
        data = json.loads(registry)
        data["fm-2"] = {"role": "firstmate", "pane": "p2", "startedAt": "2026-12-07T00:00:01Z"}
        (self.crew / "dispatch-agents.json").write_text(
            json.dumps(data), encoding="utf-8")
        candidates, keys = guard.Guard._collect_unconsumed_candidates(
            ns, [{"name": "fm-1"}, {"name": "fm-2"}], [receipt])
        self.assertEqual({"receipt|r-fm2|fm-1", "receipt|r-fm2|fm-2"},
                         {key for key, _ in candidates["fm-1"] + candidates["fm-2"]})
        self.assertEqual({"receipt|r-fm2"}, keys)

    def test_generic_branch_excludes_sender(self):
        receipt = self.write_receipt("r-self", "firstmate", sender="fm-1")
        ns = SimpleNamespace(
            root=self.root, crew_dir=self.crew,
            _dispatch_registry=lambda: json.loads(
                (self.crew / "dispatch-agents.json").read_text(encoding="utf-8")),
            _refused_prompts=lambda: [],
            _match_unconsumed_owner=guard.Guard._match_unconsumed_owner)
        candidates, keys = guard.Guard._collect_unconsumed_candidates(
            ns, [{"name": "fm-1"}], [receipt])
        self.assertNotIn("fm-1", candidates)
        self.assertEqual(set(), keys)


if __name__ == "__main__":
    unittest.main()
