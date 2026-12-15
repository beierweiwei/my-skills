#!/usr/bin/env python3
"""T235：派单台账与查重（CASE 场景、身份/精确/近似、广播、改派、并发、owner）。"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "dispatch_dedupe", SCRIPTS / "dispatch_dedupe.py")
dedupe = importlib.util.module_from_spec(_spec)
sys.modules["dispatch_dedupe"] = dedupe
_spec.loader.exec_module(dedupe)

CONFIG = {
    "mode": "enforce",
    "exactBlock": True,
    "nearDuplicate": "warn",
    "nearJaccard": 0.90,
    "nearHamming": 3,
    "taskWindowMinutes": 1440,
    "digestWindowMinutes": 60,
    "intentTtlMinutes": 10,
    "requireDedupeKey": True,
    "requireTaskOwner": True,
    "maxSupersedesPerHour": 3,
}

HALT = (
    "# 停止工单\n\n"
    "请立即停止 perffix 流的所有实现工作，保留现有证据与未提交改动。\n"
    "等待总舵下一步指令，不要自行继续开发或提交。\n"
)


def _reserve(crew, **overrides):
    params = {
        "project": "proj",
        "sender": "helm",
        "target": "firstmate",
        "kind": "task",
        "task": None,
        "dedupe_key": "D1",
        "message": HALT,
        "config": CONFIG,
        "root": None,
    }
    params.update(overrides)
    return dedupe.precheck_and_reserve(crew, **params)


class DedupeCoreTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.crew = Path(self._tmp.name) / "crew"
        self.crew.mkdir(parents=True, exist_ok=True)

    def test_normalize_ignores_role_decorations(self):
        decorated = (HALT.rstrip("\n") + "\n"
                     + dedupe.normalize_source("")  # 空
                     + "写项目文件前先 `python3 scripts/crew-ticket.py claim "
                       "--owner x a.py` 声明占用。\n"
                       "完成后按角色规则回执（R2）。\n")
        self.assertEqual(dedupe.content_sha256(HALT),
                         dedupe.content_sha256(decorated))

    def test_case_same_source_two_targets_second_blocks(self):
        # CASE：task 为空，firstmate 收原样，runner 收带 CLAIM_LINE 的同文。
        first = _reserve(self.crew, target="firstmate",
                         dedupe_key="halt-perffix")
        self.assertEqual("ok", first.action)
        dedupe.mark(self.crew, first.dispatch_id, "delivered")
        decorated = (HALT.rstrip("\n") + "\n"
                     "写项目文件前先 `python3 scripts/crew-ticket.py claim "
                     "--owner runner a.py` 声明占用。\n")
        second = _reserve(self.crew, target="runner", message=decorated,
                          dedupe_key="halt-perffix")
        self.assertEqual("block", second.action)
        self.assertIn(second.code, ("identity", "exact"))
        self.assertIn("firstmate", second.message)

    def test_same_target_same_source_is_idempotent_skip(self):
        first = _reserve(self.crew, target="firstmate")
        dedupe.mark(self.crew, first.dispatch_id, "delivered")
        again = _reserve(self.crew, target="firstmate")
        self.assertEqual("skip", again.action)

    def test_identity_cross_target_blocks(self):
        first = _reserve(self.crew, target="a", task="T235")
        dedupe.mark(self.crew, first.dispatch_id, "delivered")
        second = _reserve(self.crew, target="b", task="T235",
                          message="完全不同的新正文")
        self.assertEqual("block", second.action)
        self.assertEqual("identity", second.code)

    def test_same_task_new_content_is_continuation(self):
        first = _reserve(self.crew, target="a", task="T235")
        dedupe.mark(self.crew, first.dispatch_id, "delivered")
        second = _reserve(self.crew, target="a", task="T235",
                          message=HALT + "\n补充：先跑 3 个回归测试。\n")
        self.assertEqual("ok", second.action)

    def test_near_duplicate_only_warns(self):
        long_text = (HALT + "\n补充：" +
                     "逐项核对证据链与回执字段，不要跳过任何一步。" * 12 + "\n")
        first = _reserve(self.crew, target="a", dedupe_key="K1",
                         message=long_text)
        dedupe.mark(self.crew, first.dispatch_id, "delivered")
        # 等价改写：长正文里只替换一个词，Jaccard 仍高于阈值。
        rewritten = long_text.replace("逐项核对", "逐条核对")
        second = _reserve(self.crew, target="b", message=rewritten,
                          dedupe_key="K2")
        self.assertEqual("warn", second.action)
        self.assertEqual("near-duplicate", second.code)

    def test_broadcast_multi_target_allowed(self):
        for target in ("a", "b", "c"):
            decision = _reserve(self.crew, target=target, kind="broadcast",
                                dedupe_key=None)
            self.assertIn(decision.action, ("ok", "warn"))
            dedupe.mark(self.crew, decision.dispatch_id, "delivered")

    def test_missing_key_execution_blocks(self):
        decision = _reserve(self.crew, target="a", kind="unclassified",
                            dedupe_key=None)
        self.assertEqual("block", decision.action)
        self.assertEqual("unclassified", decision.code)

    def test_allow_multi_target_with_reason_passes(self):
        first = _reserve(self.crew, target="a")
        dedupe.mark(self.crew, first.dispatch_id, "delivered")
        second = _reserve(self.crew, target="b", allow_multi_target=True,
                          reason="评审+实现双角色")
        self.assertEqual("ok", second.action)

    def test_force_requires_reason(self):
        first = _reserve(self.crew, target="a")
        dedupe.mark(self.crew, first.dispatch_id, "delivered")
        blocked = _reserve(self.crew, target="b", force=True)
        self.assertEqual("block", blocked.action)
        self.assertEqual("force-reason", blocked.code)
        allowed = _reserve(self.crew, target="b", force=True, reason="人工确认")
        self.assertEqual("ok", allowed.action)

    def test_supersede_marks_old_and_stops(self):
        first = _reserve(self.crew, target="a", dedupe_key="T1")
        dedupe.mark(self.crew, first.dispatch_id, "delivered")
        second = _reserve(self.crew, target="b", dedupe_key="T1",
                          message="改派后的新正文", supersedes=first.dispatch_id)
        self.assertEqual("ok", second.action)
        self.assertEqual("a", second.superseded_owner)
        self.assertEqual("superseded",
                         dedupe.status_of(self.crew, first.dispatch_id))

    def test_cross_project_same_task_independent(self):
        other = Path(self._tmp.name) / "other-crew"
        other.mkdir(parents=True)
        self.assertEqual("ok", _reserve(self.crew, target="a", task="T1").action)
        self.assertEqual("ok", _reserve(other, project="proj2", target="a",
                                        task="T1").action)

    def test_warn_mode_downgrades_block(self):
        first = _reserve(self.crew, target="a", dedupe_key="W1")
        dedupe.mark(self.crew, first.dispatch_id, "delivered")
        second = _reserve(self.crew, target="b", dedupe_key="W1",
                          config={**CONFIG, "mode": "warn"})
        self.assertEqual("warn", second.action)
        self.assertEqual("identity-warn", second.code)

    def test_resource_conflict_blocks(self):
        root = Path(self._tmp.name) / "repo"
        (root / ".crew" / "runtime").mkdir(parents=True)
        (root / ".crew" / "runtime" / "occupancy.json").write_text(
            json.dumps({"files": {"scripts/a.py": "other"}}), encoding="utf-8")
        decision = _reserve(self.crew, target="a", root=root,
                            task="T9", files=["scripts/a.py"])
        self.assertEqual("block", decision.action)
        self.assertEqual("resource", decision.code)


class ConcurrencyTest(unittest.TestCase):
    def test_two_processes_only_one_intent(self):
        with tempfile.TemporaryDirectory() as tmp:
            crew = Path(tmp) / "crew"
            crew.mkdir(parents=True, exist_ok=True)
            script = f"""
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location(
    "dd", {str(SCRIPTS / 'dispatch_dedupe.py')!r})
dd = importlib.util.module_from_spec(spec)
sys.modules["dd"] = dd
spec.loader.exec_module(dd)
target = sys.argv[1]
decision = dd.precheck_and_reserve(
    {str(crew)!r}, project="p", sender="s", target=target, kind="task",
    task=None, dedupe_key="K1", message={HALT!r}, config={CONFIG!r})
print(decision.action)
"""
            procs = [subprocess.Popen([sys.executable, "-c", script, target],
                                      stdout=subprocess.PIPE, text=True)
                     for target in ("a", "b")]
            actions = sorted(proc.communicate(timeout=30)[0].strip()
                             for proc in procs)
            self.assertEqual(["block", "ok"], actions)


class OwnerConflictTest(unittest.TestCase):
    def test_running_owner_blocks_other_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            crew = root / ".crew" / "runtime"
            crew.mkdir(parents=True, exist_ok=True)
            env = {"PYTHONPATH": str(SCRIPTS)}
            subprocess.run(
                [sys.executable, str(SCRIPTS / "crew-task.py"), "--root",
                 str(root), "create", "T1", "--actor", "helm", "--title", "x",
                 "--task-kind", "feature"],
                check=True, capture_output=True, text=True, env=env)
            subprocess.run(
                [sys.executable, str(SCRIPTS / "crew-task.py"), "--root",
                 str(root), "start", "T1", "--owner", "a"],
                check=True, capture_output=True, text=True, env=env)
            decision = _reserve(crew, target="b", task="T1",
                                message="新的正文安排", root=root)
            self.assertEqual("block", decision.action)
            self.assertEqual("owner", decision.code)
            self.assertEqual("a", decision.holder["target"])


if __name__ == "__main__":
    unittest.main()
