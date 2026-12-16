#!/usr/bin/env python3
"""T122（P2）：占用随工位关闭回收 + claim TTL/心跳。

背景（2026-11-29 实证）：crew-builder-t114/release239 已关闭但 occupancy.json
10+9 键仍在，后续切片报「O2 冲突即停」，需 Helm 手工 release；占用无 TTL，
陈旧键让任务静默卡死。

验收断言：
1. `release --owner X --all` 释放该 owner 全部占用（close/reaper/pane-audit 复用）；
2. claim 心跳：同 owner 重复 claim 续期；超 TTL（默认 2h）未续可被下一 claim 回收；
3. 未过期/无心跳（旧数据）不误回收，冲突输出占用者与建议；
4. dispatch close / pane close 关闭工位后按 owner 自动释放；
5. pane-audit 直接关闭完成流 tab 后释放该 tab 内工位占用。
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

TESTS_DIR = Path(__file__).resolve().parent
SKILL_DIR = TESTS_DIR.parent
SCRIPT = SKILL_DIR / "scripts" / "crew-ticket.py"


def _load(name: str, path: Path):
    spec = _support.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class OccupancyCliBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "repo"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)

    def cli(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        proc = subprocess.run(
            [*_support.script_argv(SCRIPT), "--root", str(self.root), *args],
            capture_output=True, text=True,
        )
        if check and proc.returncode != 0:
            self.fail(f"exit {proc.returncode}: {proc.stderr or proc.stdout}")
        return proc

    def crew(self) -> Path:
        return self.root / ".crew" / "runtime"

    def occupancy(self) -> dict:
        path = self.crew() / "occupancy.json"
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        return data.get("files", data)

    def write_occupancy(self, files: dict) -> None:
        path = self.crew() / "occupancy.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"files": files}), encoding="utf-8")

    def heartbeat(self) -> dict:
        path = self.crew() / "occupancy-heartbeat.json"
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        return data.get("files", data)

    def age_heartbeat(self, path: str, hours: int = 3) -> None:
        hb_path = self.crew() / "occupancy-heartbeat.json"
        data = json.loads(hb_path.read_text(encoding="utf-8"))
        container = data.get("files", data)
        old = datetime.now(timezone.utc) - timedelta(hours=hours)
        container[path]["updatedAt"] = old.strftime("%Y-%m-%dT%H:%M:%SZ")
        hb_path.write_text(json.dumps(data), encoding="utf-8")


class ClaimTtlTest(OccupancyCliBase):
    def test_expired_claim_reclaimed_by_new_owner(self):
        self.cli("claim", "--owner", "owner-a", "a.py")
        self.age_heartbeat("a.py", hours=3)
        proc = self.cli("claim", "--owner", "owner-b", "a.py")
        self.assertIn("reclaimed 1 expired claim", proc.stdout)
        self.assertEqual({"a.py": "owner-b"}, self.occupancy())
        self.assertEqual("owner-b", self.heartbeat()["a.py"]["owner"])

    def test_fresh_claim_not_reclaimed_and_conflict_has_suggestion(self):
        self.cli("claim", "--owner", "owner-a", "a.py")
        rejected = self.cli("claim", "--owner", "owner-b", "a.py", check=False)
        self.assertEqual(2, rejected.returncode)
        self.assertIn("held by owner-a", rejected.stderr)
        self.assertIn("建议", rejected.stderr)
        self.assertEqual({"a.py": "owner-a"}, self.occupancy())

    def test_expired_claim_with_open_station_not_reclaimed(self):
        """T122 残余：心跳过期但工位仍在 dispatch 注册表 → 长任务不被抢占。"""
        self.cli("claim", "--owner", "owner-a", "a.py")
        (self.crew() / "dispatch-agents.json").write_text(
            json.dumps({"owner-a": {"role": "builder"}}), encoding="utf-8")
        self.age_heartbeat("a.py", hours=3)
        rejected = self.cli("claim", "--owner", "owner-b", "a.py", check=False)
        self.assertEqual(2, rejected.returncode)
        self.assertIn("held by owner-a", rejected.stderr)
        self.assertEqual({"a.py": "owner-a"}, self.occupancy())

    def test_expired_claim_reclaimed_after_station_closed(self):
        """T122 残余：占用者已从注册表移除（工位关闭）→ 过期占用可回收。"""
        self.cli("claim", "--owner", "owner-a", "a.py")
        (self.crew() / "dispatch-agents.json").write_text(
            json.dumps({"other": {"role": "builder"}}), encoding="utf-8")
        self.age_heartbeat("a.py", hours=3)
        proc = self.cli("claim", "--owner", "owner-b", "a.py")
        self.assertIn("reclaimed 1 expired claim", proc.stdout)
        self.assertEqual({"a.py": "owner-b"}, self.occupancy())

    def test_legacy_claim_without_heartbeat_not_reclaimed(self):
        self.cli("claim", "--owner", "owner-a", "a.py")
        (self.crew() / "occupancy-heartbeat.json").unlink()
        rejected = self.cli("claim", "--owner", "owner-b", "a.py", check=False)
        self.assertEqual(2, rejected.returncode)
        self.assertEqual({"a.py": "owner-a"}, self.occupancy())

    def test_same_owner_claim_refreshes_heartbeat(self):
        self.cli("claim", "--owner", "owner-a", "a.py")
        self.age_heartbeat("a.py", hours=3)
        proc = self.cli("claim", "--owner", "owner-a", "a.py")
        self.assertIn("no-op", proc.stdout)
        stamp = datetime.strptime(
            self.heartbeat()["a.py"]["updatedAt"], "%Y-%m-%dT%H:%M:%SZ"
        ).replace(tzinfo=timezone.utc)
        self.assertLess(datetime.now(timezone.utc) - stamp, timedelta(minutes=5))
        self.assertEqual({"a.py": "owner-a"}, self.occupancy())


class ReleaseAllTest(OccupancyCliBase):
    def test_release_all_releases_only_owner_claims(self):
        self.cli("claim", "--owner", "owner-a", "x.py", "y.py")
        self.cli("claim", "--owner", "owner-b", "z.py")
        proc = self.cli("release", "--owner", "owner-a", "--all")
        self.assertIn("released 2 file(s)", proc.stdout)
        self.assertEqual({"z.py": "owner-b"}, self.occupancy())
        self.assertNotIn("x.py", self.heartbeat())
        self.assertIn("z.py", self.heartbeat())

    def test_release_requires_files_or_all(self):
        rejected = self.cli("release", "--owner", "owner-a", check=False)
        self.assertEqual(2, rejected.returncode)
        self.assertIn("--all", rejected.stderr)


class DispatchCloseReleaseTest(OccupancyCliBase):
    def setUp(self):
        super().setUp()
        self.dm = _load("dispatch_t122", SKILL_DIR / "scripts" / "dispatch.py")
        self.crew_path = self.dm.crew_dir(self.root)
        self.crew_path.mkdir(parents=True, exist_ok=True)
        registry = {"crew-a": {"role": "builder", "runtime": "claude",
                               "pane": "wX:p1"}}
        (self.crew_path / "dispatch-agents.json").write_text(
            json.dumps(registry), encoding="utf-8")
        self.agents = [{"name": "crew-a", "pane_id": "wX:p1",
                        "tab_id": "wX:t1", "agent_status": "idle",
                        "cwd": str(self.root)}]
        self.panes = [{"pane_id": "wX:p1", "tab_id": "wX:t1",
                       "cwd": str(self.root)}]
        self.write_occupancy({"a.py": "crew-a", "b.py": "other"})
        self._patch = mock.patch.object(
            self.dm, "run_herdr", side_effect=self._herdr)
        self._patch.start()
        self.addCleanup(self._patch.stop)

    def _herdr(self, argv, **_kwargs):
        if argv[:3] == ["herdr", "agent", "list"]:
            return json.dumps({"result": {"agents": self.agents}})
        if argv[:3] == ["herdr", "pane", "list"]:
            return json.dumps({"result": {"panes": self.panes}})
        return "{}"

    def _args(self, **overrides):
        values = {"agent": "crew-a", "json": False, "force": False,
                  "reason": "", "pane": "wX:p1", "pane_command": "close",
                  "caller": None}
        values.update(overrides)
        return type("A", (), values)()

    def test_close_releases_owner_occupancy(self):
        code = self.dm.cmd_close(self._args(), self.root)
        self.assertEqual(0, code)
        self.assertEqual({"b.py": "other"}, self.occupancy())

    def test_pane_close_releases_pane_agents(self):
        code = self.dm.cmd_pane(self._args(), self.root)
        self.assertEqual(0, code)
        self.assertEqual({"b.py": "other"}, self.occupancy())


class PaneAuditReleaseTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.pa = _load("pane_audit_t122", SKILL_DIR / "scripts" / "pane-audit.py")

    def test_closed_flow_tab_releases_agents(self):
        project = self.tmp / "proj"
        plan = project / ".planning" / "flow-a" / "task_plan.md"
        plan.parent.mkdir(parents=True)
        plan.write_text(
            "# Task Plan: flow-a\n\n### Phase 0\n**Status:** complete\n"
            "\n### Phase 1\n**Status:** complete\n", encoding="utf-8")
        crew = self.tmp / "crew"
        crew.mkdir(parents=True, exist_ok=True)
        (crew / "occupancy.json").write_text(
            json.dumps({"files": {"a.py": "flow-a-builder"}}), encoding="utf-8")
        (crew / "occupancy-heartbeat.json").write_text(json.dumps(
            {"files": {"a.py": {"owner": "flow-a-builder",
                                "updatedAt": "2026-01-01T00:00:00Z"}}}),
            encoding="utf-8")
        data = {
            "tabs": [{"tab_id": "t1", "label": "副舵·flow-a", "focused": False,
                      "workspace_id": "w1"}],
            "panes": [{"pane_id": "p1", "tab_id": "t1"}],
            "agents": [{"name": "flow-a-builder", "pane_id": "p1",
                        "tab_id": "t1", "agent_status": "idle"}],
        }
        closed: list[str] = []
        with mock.patch.object(self.pa, "load_live_snapshot", lambda: data), \
                mock.patch.object(self.pa, "close_tab",
                                  lambda tab_id: closed.append(tab_id) or True), \
                mock.patch.object(self.pa, "close_pane", lambda _pane: True), \
                mock.patch.object(self.pa, "probe_empty_pane", lambda _pane: None):
            code = self.pa.main(["--apply", "--root", str(project),
                                 "--crew-dir", str(crew)])
        self.assertEqual(0, code)
        self.assertEqual(["t1"], closed)
        data = json.loads((crew / "occupancy.json").read_text(encoding="utf-8"))
        self.assertEqual({}, data.get("files", data))
        log_rows = [json.loads(line) for line in
                    (crew / "agent-log.jsonl").read_text(
                        encoding="utf-8").splitlines() if line.strip()]
        released = [row for row in log_rows if row.get("action") == "released"]
        self.assertEqual(1, len(released), log_rows)
        self.assertEqual("flow-a-builder", released[0]["agent"])
        self.assertEqual("pane-audit", released[0]["caller"])
        self.assertEqual({"flow-a-builder": ["a.py"]},
                         released[0]["released"])


if __name__ == "__main__":
    unittest.main()
