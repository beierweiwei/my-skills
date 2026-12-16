#!/usr/bin/env python3
"""crew-state 状态机用例（统一模型 2.2.98）：五状态/权限/前置条件/幂等/恢复/并发。"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

SCRIPT = Path(__file__).resolve().parent.parent / "crew-state.py"


class CrewStateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True,
                       capture_output=True)

    def tearDown(self):
        self._tmp.cleanup()

    # ---- helpers ---------------------------------------------------------

    def cli(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        proc = subprocess.run(
            [*_support.script_argv(SCRIPT), "--root", str(self.root), *args],
            capture_output=True,
            text=True,
        )
        if check and proc.returncode != 0:
            self.fail(f"exit {proc.returncode}: {proc.stderr or proc.stdout}")
        return proc

    def status(self) -> dict:
        return json.loads(self.cli("status", "--json").stdout)

    def log_lines(self) -> list[dict]:
        path = self.root / ".crew" / "runtime" / "events.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def add_ticket(self, ident: str, **overrides) -> Path:
        path = self.root / ".crew" / "runtime" / "tickets" / f"{ident}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"goal": "测试目标", "acceptance": ["验收断言"], "boundary": ["边界规则"]}
        payload.update(overrides)
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def add_receipt(self, receipt_id: str, **payload) -> Path:
        path = self.root / ".crew" / "runtime" / "inbox" / f"{receipt_id}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def add_file(self, name: str, text: str = "evidence") -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def start_slot(self, slot: str = "s1") -> None:
        self.cli("transition", "slot", slot, "working", "--revision", "r1")

    def create_task(self, ident: str, *, actor="helm-1", owner="s1",
                    check=True, **opts):
        args = ["transition", "task", ident, "ready", "--revision", "r1",
                "--actor", actor, "--owner", owner]
        for name, value in opts.items():
            args.extend(["--" + name.replace("_", "-"), str(value)])
        return self.cli(*args, check=check)

    def drive_task(self, ident: str, target: str, slot: str = "s1") -> None:
        """把任务推到 target：ready -> running -> blocked/done。"""
        self.create_task(ident, owner=slot)
        if target == "ready":
            return
        self.cli("transition", "task", ident, "running", "--revision", "r1",
                 "--actor", slot, "--owner", slot)
        if target == "running":
            return
        if target == "blocked":
            self.cli("transition", "task", ident, "blocked", "--revision", "r1",
                     "--actor", slot, "--reason", "need:decision")
            return
        self.cli("transition", "task", ident, "done", "--revision", "r1",
                 "--actor", slot, "--evidence", "cmd:ok")

    # ---- ① 合法迁移可执行且可见 -------------------------------------------

    def test_task_full_path_and_blocked_cycle_visible(self):
        self.start_slot()
        self.create_task("T-1")
        self.cli("transition", "task", "T-1", "running", "--revision", "r1",
                 "--actor", "s1")
        self.cli("transition", "task", "T-1", "blocked", "--revision", "r1",
                 "--actor", "s1", "--reason", "need:decision")
        self.cli("transition", "task", "T-1", "running", "--revision", "r2",
                 "--actor", "s1")
        self.cli("transition", "task", "T-1", "done", "--revision", "r1",
                 "--actor", "s1", "--evidence", "cmd:ok")

        state = self.status()
        self.assertEqual(state["tasks"]["T-1"]["state"], "done")
        history = self.cli("history", "--task", "T-1").stdout.strip().splitlines()
        self.assertEqual(len(history), 5)
        self.assertIn("->ready", history[0])
        self.assertIn("running->blocked", "\n".join(history))
        self.assertIn("blocked->running", "\n".join(history))
        self.assertIn("running->done", history[-1])

    def test_cancel_from_every_state(self):
        self.start_slot()
        states = ["ready", "running", "blocked"]
        for index, state in enumerate(states):
            ident = f"T-C{index}"
            self.drive_task(ident, state)
            self.cli(
                "transition", "task", ident, "cancelled",
                "--revision", "cancel", "--note", "测试取消",
                "--actor", "helm-1",
            )
            current = self.status()["tasks"][ident]["state"]
            self.assertEqual(current, "cancelled", state)
            last = self.log_lines()[-1]
            self.assertEqual((last["id"], last["to"]), (ident, "cancelled"))

    def test_slot_lifecycle_and_registry_cleanup(self):
        self.cli("transition", "slot", "s1", "working", "--revision", "r1")
        self.cli("transition", "slot", "s1", "blocked", "--revision", "r1")
        self.cli("transition", "slot", "s1", "working", "--revision", "r2")

        rejected = self.cli("transition", "slot", "s1", "done", "--revision", "r1", check=False)
        self.assertEqual(rejected.returncode, 2)
        self.assertEqual(self.status()["slots"]["s1"]["state"], "working")

        self.add_receipt(
            "slot-done", task="T-9", status="done", work_slot="s1",
            changed_files=["x.py"], evidence=["e"],
        )
        self.cli("transition", "slot", "s1", "done", "--revision", "r1")

        registry = self.root / ".crew" / "runtime" / "registry.json"
        registry.write_text(
            json.dumps({"slots": {"s1": {"kind": "qoder"}, "s2": {}}}), encoding="utf-8"
        )
        self.cli("transition", "slot", "s1", "closed", "--revision", "r1")

        data = json.loads(registry.read_text(encoding="utf-8"))
        self.assertEqual(list(data["slots"]), ["s2"])
        self.assertEqual(self.status()["slots"]["s1"]["state"], "closed")
        history = self.cli("history", "--slot", "s1").stdout.strip().splitlines()
        self.assertEqual(len(history), 5)

    # ---- ② 非法迁移拒绝且状态不变 -----------------------------------------

    def test_illegal_transitions_rejected_state_unchanged(self):
        self.add_ticket("T-1")
        rejected = self.cli("transition", "task", "T-1", "done",
                            "--revision", "r1", check=False)
        self.assertEqual(rejected.returncode, 2)
        self.assertEqual(len(rejected.stderr.strip().splitlines()), 1)
        self.assertIn("illegal transition", rejected.stderr)
        self.assertEqual(self.log_lines(), [])
        self.assertNotIn("T-1", self.status()["tasks"])

        self.create_task("T-1")
        rejected = self.cli("transition", "task", "T-1", "done",
                            "--revision", "r1", check=False)
        self.assertEqual(rejected.returncode, 2)
        self.assertEqual(self.status()["tasks"]["T-1"]["state"], "ready")

    def test_duplicate_close_is_not_reopened(self):
        self.cli("transition", "slot", "s1", "working", "--revision", "r1")
        self.add_receipt("slot-done", task="T-1", status="done", work_slot="s1")
        self.cli("transition", "slot", "s1", "done", "--revision", "r1")
        self.cli("transition", "slot", "s1", "closed", "--revision", "r1")
        rejected = self.cli("transition", "slot", "s1", "working", "--revision", "r2", check=False)
        self.assertEqual(rejected.returncode, 2)
        self.assertEqual(self.status()["slots"]["s1"]["state"], "closed")

    # ---- ③ 幂等键 ---------------------------------------------------------

    def test_idempotent_transition_single_event(self):
        self.add_ticket("T-1")
        self.create_task("T-1")
        again = self.create_task("T-1")
        self.assertIn("duplicate", again.stdout)
        self.assertEqual(len(self.log_lines()), 1)

        self.cli("transition", "slot", "s1", "working", "--revision", "r1")
        again = self.cli("transition", "slot", "s1", "working", "--revision", "r1")
        self.assertIn("duplicate", again.stdout)
        self.assertEqual(len(self.log_lines()), 2)

    # ---- ④ 从日志重建 -----------------------------------------------------

    def test_recover_rebuilds_after_derived_state_removed(self):
        self.start_slot()
        self.drive_task("T-1", "running")
        before = self.status()

        crew_dir = self.root / ".crew" / "runtime"
        for path in sorted(crew_dir.iterdir()):
            if path.name == "events.jsonl":
                continue
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()

        recovered = self.cli("recover")
        self.assertIn("kept", recovered.stdout)
        self.assertIn("tasks=1", recovered.stdout)
        after = self.status()
        self.assertEqual(before["tasks"], after["tasks"])
        self.assertEqual(before["slots"], after["slots"])
        derived = json.loads(self.cli("derive").stdout)
        self.assertEqual(derived["tasks"], after["tasks"])

    # ---- ⑤ 并发追加 -------------------------------------------------------

    def test_concurrent_same_key_single_event(self):
        self.add_ticket("T-1")
        cmd = [
            *_support.script_argv(SCRIPT), "--root", str(self.root),
            "transition", "task", "T-1", "ready", "--revision", "r1",
            "--actor", "helm-1",
        ]
        procs = [
            subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            for _ in range(10)
        ]
        for proc in procs:
            _, err = proc.communicate(timeout=60)
            self.assertEqual(proc.returncode, 0, err)
        self.assertEqual(len(self.log_lines()), 1)
        self.assertEqual(self.status()["tasks"]["T-1"]["state"], "ready")

    def test_concurrent_distinct_appends_not_corrupted(self):
        identifiers = [f"T-{i}" for i in range(10)]
        for ident in identifiers:
            self.add_ticket(ident)
        procs = [
            subprocess.Popen(
                [
                    *_support.script_argv(SCRIPT), "--root", str(self.root),
                    "transition", "task", ident, "ready", "--revision", "r1",
                    "--actor", "helm-1",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for ident in identifiers
        ]
        for proc in procs:
            _, err = proc.communicate(timeout=60)
            self.assertEqual(proc.returncode, 0, err)

        events = self.log_lines()  # 任一行损坏都会在这里抛 JSONDecodeError
        self.assertEqual(len(events), 10)
        self.assertEqual({ev["id"] for ev in events}, set(identifiers))
        self.assertEqual(self.cli("validate").returncode, 0)

    # ---- ⑥ 半行/损坏行恢复 -------------------------------------------------

    def test_recover_handles_partial_and_corrupt_lines(self):
        self.add_ticket("T-1")
        self.create_task("T-1")
        log = self.root / ".crew" / "runtime" / "events.jsonl"
        with open(log, "a", encoding="utf-8") as fh:
            fh.write("this is not json\n")
            fh.write('{"seq": 99, "kind": "task"')

        broken = self.cli("status", "--json", check=False)
        self.assertEqual(broken.returncode, 3)
        self.assertIn("corrupt", broken.stderr)
        self.assertIn("recover", broken.stderr)

        recovered = self.cli("recover")
        self.assertIn("kept 1 event", recovered.stdout)
        self.assertIn("dropped 1 corrupt line", recovered.stdout)
        self.assertIn("truncated partial trailing line", recovered.stdout)

        self.assertEqual(self.status()["tasks"]["T-1"]["state"], "ready")
        self.assertEqual(len(self.log_lines()), 1)

        again = self.cli("recover")
        self.assertIn("no repairs needed", again.stdout)
        self.assertIn("kept 1 event", again.stdout)

    # ---- ⑦ 交付前置条件 -----------------------------------------------------------

    def test_gates_reject_and_allow(self):
        self.start_slot()

        self.add_ticket("T-1", acceptance=[])
        rejected = self.create_task(
            "T-1", check=False,
            ticket_file=str(self.root / ".crew/runtime/tickets/T-1.json"))
        self.assertEqual(rejected.returncode, 2)
        self.assertIn("acceptance", rejected.stderr)

        self.add_ticket("T-1")
        self.create_task("T-1", ticket_file=str(self.root / ".crew/runtime/tickets/T-1.json"))

        occupancy = self.root / ".crew" / "runtime" / "occupancy.json"
        occupancy.write_text(json.dumps({"files": {"shared.py": "other"}}), encoding="utf-8")
        rejected = self.cli(
            "transition", "task", "T-1", "running", "--revision", "r1",
            "--actor", "s1", "--slot", "s1", "--files", "shared.py", check=False,
        )
        self.assertEqual(rejected.returncode, 2)
        self.assertIn("occupancy conflict", rejected.stderr)

        self.cli(
            "transition", "task", "T-1", "running", "--revision", "r1",
            "--actor", "s1", "--slot", "s1", "--files", "free.py",
        )
        rejected = self.cli("transition", "task", "T-1", "blocked",
                            "--revision", "r1", "--actor", "s1", check=False)
        self.assertEqual(rejected.returncode, 2)
        self.assertIn("reason", rejected.stderr)

        self.cli("transition", "task", "T-1", "blocked", "--revision", "r1",
                 "--actor", "s1", "--reason", "need:decision")
        self.cli("transition", "task", "T-1", "running", "--revision", "r2",
                 "--actor", "s1")

        rejected = self.cli("transition", "task", "T-1", "done",
                            "--revision", "r1", "--actor", "s1", check=False)
        self.assertEqual(rejected.returncode, 2)
        self.assertIn("evidence", rejected.stderr)

        self.cli("transition", "task", "T-1", "done", "--revision", "r1",
                 "--actor", "s1", "--evidence", "cmd:ok")
        self.assertEqual(self.status()["tasks"]["T-1"]["state"], "done")

    def test_validate_flags_semantically_illegal_event(self):
        self.add_ticket("T-1")
        self.create_task("T-1")
        log = self.root / ".crew" / "runtime" / "events.jsonl"
        bad_event = {
            "seq": 2, "ts": "2026-11-09T00:00:00Z", "kind": "task", "id": "T-1",
            "action": "running", "from": "cancelled", "to": "running",
            "key": "task:T-1:running:bad", "rev": "bad", "actor": "", "note": "",
        }
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(bad_event) + "\n")
        checked = self.cli("validate", check=False)
        self.assertEqual(checked.returncode, 3)
        self.assertIn("invalid", checked.stderr)


if __name__ == "__main__":
    unittest.main()
