#!/usr/bin/env python3
"""T85/FB-069：占用声明纪律（模板用法 + claim/release + doctor 非阻断提醒）。

- builder/firstmate/工单模板写明 `crew-ticket.py claim/release` 正确用法；
- claim/release 可跑、锁串行 + 原子写、冲突即失败；
- doctor `claim.coverage`：有改动无占用记录 → warn；有占用 → pass；
  `occupancy.warnUnclaimed=false` → skip。
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402
import template_loader
from doctor_fixtures import ProjectFixture

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts/crew-ticket.py"
TICKET = REPO_ROOT / "templates/_templates/ticket.md"


def read(rel: str) -> str:
    return template_loader.read_template(rel, REPO_ROOT)


class ClaimTemplateTest(unittest.TestCase):
    def test_builder_body_points_to_claim_and_source_has_commands(self):
        # 文档重构后：命令正文唯一在 receipts.md，角色体只留 O1 指针。
        text = read("templates/agents/_shared/builder.body.md")
        self.assertIn("O1", text)
        self.assertIn("claim", text)
        receipts = (REPO_ROOT / "references/receipts.md").read_text(encoding="utf-8")
        self.assertIn("crew ticket claim --owner", receipts)
        self.assertIn("**O3", receipts)
        self.assertIn("`release`", receipts)

    def test_firstmate_templates_have_claim_and_release(self):
        for stack in ("qoder", "claude", "opencode"):
            text = read(f"templates/agents/_shared/firstmate.body.md")
            with self.subTest(stack=stack):
                self.assertIn("crew ticket claim --owner", text)
                self.assertIn("crew ticket release --owner", text)

    def test_ticket_points_to_receipts_with_claim_and_mark_read(self):
        text = TICKET.read_text(encoding="utf-8")
        self.assertIn("references/receipts.md", text)
        receipts = (REPO_ROOT / "references/receipts.md").read_text(encoding="utf-8")
        self.assertIn("crew ticket claim --owner", receipts)
        self.assertIn("**O3", receipts)
        self.assertIn("`release`", receipts)
        self.assertIn("read --mark-read", receipts)


class ClaimCommandTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / "a.py").write_text("x\n", encoding="utf-8")
        self.occupancy = self.root / ".crew/runtime/occupancy.json"

    def run_ticket(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [*_support.script_argv(SCRIPT), "--root", str(self.root), *args],
            capture_output=True, text=True, check=False)

    def test_claim_release_round_trip_is_atomic(self):
        claimed = self.run_ticket("claim", "--owner", "builder-1", "a.py")
        self.assertEqual(0, claimed.returncode, claimed.stderr)
        data = json.loads(self.occupancy.read_text(encoding="utf-8"))
        self.assertEqual({"a.py": "builder-1"},
                         data.get("files", data))
        self.assertEqual([], list(self.occupancy.parent.glob("*.tmp")),
                         "原子写不得遗留 tmp")

        released = self.run_ticket("release", "--owner", "builder-1", "a.py")
        self.assertEqual(0, released.returncode, released.stderr)
        after = json.loads(self.occupancy.read_text(encoding="utf-8"))
        self.assertEqual({}, after.get("files", after))
        again = self.run_ticket("release", "--owner", "builder-1", "a.py")
        self.assertEqual(0, again.returncode, again.stderr)

    def test_conflicting_claim_rejected(self):
        self.assertEqual(0, self.run_ticket("claim", "--owner", "b1", "a.py").returncode)
        conflict = self.run_ticket("claim", "--owner", "b2", "a.py")
        self.assertEqual(2, conflict.returncode)
        self.assertIn("b1", conflict.stderr + conflict.stdout)


class ClaimCoverageDoctorTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fx = ProjectFixture(Path(self._tmp.name))
        # T249：.crew/runtime 默认由 .gitignore 忽略；夹具用本地 exclude 模拟。
        exclude = self.fx.root / ".git" / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text(".crew/runtime/\n", encoding="utf-8")

    def _item(self):
        rc, report = self.fx.doctor_json("--only", "claim.coverage")
        return rc, self.fx.item(report, "claim.coverage")

    def test_dirty_worktree_without_claim_warns(self):
        rc, item = self._item()
        self.assertEqual(0, rc)
        self.assertEqual("warn", item["status"], item)
        self.assertIn("无占用记录", item["detail"])
        self.assertIn("crew ticket claim", item["next"])

    def test_occupancy_record_passes(self):
        """T98 返工：覆盖比对按改动路径；把实际改动（除 .planning）全部声明。"""
        (self.fx.root / ".crew/runtime").mkdir(parents=True, exist_ok=True)
        changed = self._changed_files()
        (self.fx.root / ".crew/runtime/occupancy.json").write_text(
            json.dumps({"files": {path: "builder-1" for path in changed}},
                       ensure_ascii=False), encoding="utf-8")
        rc, item = self._item()
        self.assertEqual(0, rc)
        self.assertEqual("pass", item["status"], item)

    def test_occupancy_for_other_file_warns(self):
        """T98 返工 P1-1：占用表非空但未覆盖改动路径 → warn。"""
        (self.fx.root / ".crew/runtime").mkdir(parents=True, exist_ok=True)
        (self.fx.root / ".crew/runtime/occupancy.json").write_text(
            json.dumps({"files": {"scripts/other.py": "builder-1"}}),
            encoding="utf-8")
        rc, item = self._item()
        self.assertEqual(0, rc)
        self.assertEqual("warn", item["status"], item)
        self.assertIn("未覆盖", item["detail"])

    def _changed_files(self) -> list[str]:
        out = subprocess.run(
            ["git", "-C", str(self.fx.root), "-c", "core.quotepath=false",
             "status", "--porcelain", "-uall"],
            capture_output=True, text=True, check=True).stdout
        files = [line[3:].strip().strip('"') for line in out.splitlines()
                 if line.strip()]
        return [path for path in files if not path.startswith(".planning/")]

    def test_clean_worktree_passes(self):
        self.fx.commit()
        rc, item = self._item()
        self.assertEqual(0, rc)
        self.assertEqual("pass", item["status"], item)

    def test_config_can_disable_warning(self):
        self.fx.config["occupancy"] = {"warnUnclaimed": False}
        self.fx.write_config()
        rc, item = self._item()
        self.assertEqual(0, rc)
        self.assertEqual("skip", item["status"], item)

    def test_occupancy_schema_rejects_bad_values(self):
        self.fx.config["occupancy"] = {"warnUnclaimed": "yes"}
        self.fx.write_config()
        rc, report = self.fx.doctor_json("--only", "config.schema")
        self.assertEqual(1, rc)
        self.assertIn("occupancy.warnUnclaimed",
                      self.fx.item(report, "config.schema")["detail"])


if __name__ == "__main__":
    unittest.main()
