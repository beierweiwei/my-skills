#!/usr/bin/env python3
"""upgrade.py: skill dir rematerialization, version-only upgrade, migration, rollback."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

SKILL = Path(__file__).resolve().parent.parent


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_fixture_skill(target: Path, version: str, change_rules: bool = False) -> Path:
    target.mkdir(parents=True)
    for name in ("references", "templates"):
        shutil.copytree(SKILL / name, target / name,
                        ignore=shutil.ignore_patterns("__pycache__", "tests"))
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    (target / "SKILL.md").write_text(
        re.sub(r"^version: .*$", f"version: {version}", text, count=1, flags=re.M),
        encoding="utf-8")
    if change_rules:
        rules = target / "references/crew-rules.md"
        rules.write_text(rules.read_text(encoding="utf-8") + "\nV2_RULE_CHANGE\n",
                         encoding="utf-8")
    return target


class UpgradeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.v1 = make_fixture_skill(self.base / "skill-v1", "2.0.0")
        self.v2 = make_fixture_skill(self.base / "skill-v2", "2.1.0", change_rules=True)
        self.root = self.base / "proj"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True, capture_output=True)
        proc = subprocess.run(
            [*_support.script_argv(self.v1 / "scripts/init.py"), "--root", str(self.root), "--yes"],
            capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def upgrade(self, *args: str) -> subprocess.CompletedProcess:
        return self.upgrade_from(self.v2, *args)

    def upgrade_from(self, skill: Path, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [*_support.script_argv(skill / "scripts/upgrade.py"), "--root", str(self.root), *args],
            capture_output=True, text=True)

    def make_version_only_skill(self, version: str) -> Path:
        target = self.base / ("skill-" + version)
        shutil.copytree(self.v1, target, dirs_exist_ok=True)
        text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
        p = target / "SKILL.md"
        p.write_text(re.sub(r"^version: .*$", f"version: {version}", text, count=1, flags=re.M),
                     encoding="utf-8")
        return target

    def apply_version_only(self, version: str = "2.0.1") -> subprocess.CompletedProcess:
        return self.upgrade_from(self.make_version_only_skill(version), "--apply", "--confirm")

    def install_log_rows(self) -> list[dict]:
        return [json.loads(line) for line in
                (self.root / "docs/crew/install-log.jsonl").read_text(encoding="utf-8").splitlines()]

    def manifest(self) -> dict:
        return json.loads((self.root / "docs/crew/manifest.json").read_text(encoding="utf-8"))

    def config(self) -> dict:
        return json.loads((self.root / ".crew/orchestration.json").read_text(encoding="utf-8"))

    def backups(self) -> list[Path]:
        d = self.root / ".crew/runtime/backups"
        return sorted(d.iterdir()) if d.is_dir() else []

    def skill_file(self, rel: str) -> Path:
        return self.root / ".qoder/skills/agent-crew" / rel

    def test_init_does_not_install_scripts(self):
        self.assertFalse((self.root / "scripts").exists())
        self.assertTrue(self.skill_file("SKILL.md").is_file())
        self.assertNotIn("skillRoot", self.config())

    def test_upgrade_does_not_touch_project_scripts(self):
        scripts = self.root / "scripts"
        scripts.mkdir()
        keep = scripts / "keep.txt"
        keep.write_text("k", encoding="utf-8")
        (scripts / "__pycache__").mkdir()
        (scripts / "__pycache__" / "x.pyc").write_text("x", encoding="utf-8")
        applied = self.upgrade("--apply", "--confirm")
        self.assertEqual(0, applied.returncode, applied.stdout + applied.stderr)
        self.assertTrue(keep.is_file())
        self.assertTrue((scripts / "__pycache__" / "x.pyc").is_file())

    def test_apply_requires_confirm(self):
        before = sha(self.skill_file("references/crew-rules.md"))
        proc = self.upgrade("--apply")
        self.assertEqual(2, proc.returncode)
        self.assertEqual(before, sha(self.skill_file("references/crew-rules.md")))

    def test_diff_apply_rollback(self):
        diff = self.upgrade("--diff", "--json")
        self.assertEqual(0, diff.returncode, diff.stderr)
        report = json.loads(diff.stdout)
        self.assertIn(".qoder/skills/agent-crew/references/crew-rules.md", report["changed"])
        self.assertEqual("2.0.0", report["skillVersion"]["installed"])
        self.assertEqual("2.1.0", report["skillVersion"]["source"])
        self.assertEqual(".qoder/skills/agent-crew", report["skillDir"])
        applied = self.upgrade("--apply", "--confirm")
        self.assertEqual(0, applied.returncode, applied.stdout + applied.stderr)
        self.assertEqual("2.1.0", self.config()["skillVersion"])
        self.assertIn("V2_RULE_CHANGE", self.skill_file("references/crew-rules.md").read_text())
        self.assertEqual(".qoder/skills/agent-crew", self.manifest()["skillDir"])
        latest = self.backups()[-1]
        rolled = self.upgrade("--rollback", latest.name)
        self.assertEqual(0, rolled.returncode, rolled.stdout + rolled.stderr)
        self.assertEqual("2.0.0", self.config()["skillVersion"])
        self.assertNotIn("V2_RULE_CHANGE", self.skill_file("references/crew-rules.md").read_text())
        doc = subprocess.run(
            [*_support.script_argv(SKILL / "scripts/doctor.py"), "--root", str(self.root),
             "--only", "manifest.hash.file", "--json"],
            capture_output=True, text=True)
        self.assertEqual(0, doc.returncode, doc.stdout)

    def test_upgrade_syncs_orchestration_and_role_sources(self):
        role = self.root / ".crew/agents/builder.md"
        self.assertTrue(role.is_file())
        role.unlink()
        applied = self.upgrade("--apply", "--confirm")
        self.assertEqual(0, applied.returncode, applied.stdout + applied.stderr)
        self.assertTrue(role.is_file())
        self.assertTrue((self.root / "docs/crew/AGENTS-orchestration.md").is_file())
        block = [e for e in self.manifest()["entries"] if e.get("kind") == "block"][0]
        self.assertEqual("docs/crew/AGENTS-orchestration.md", block["path"])
        manifest = self.manifest()
        for key in ("cliVersion", "skillVersion", "skillDir", "assets"):
            self.assertIn(key, manifest)

    def test_version_only_upgrade_restores_role_sources(self):
        role = self.root / ".crew/agents/builder.md"
        role.unlink()
        applied = self.apply_version_only("2.0.1")
        self.assertEqual(0, applied.returncode, applied.stdout + applied.stderr)
        self.assertTrue(role.is_file())
        self.assertFalse((self.root / ".claude/agents").exists())

    def test_apply_prints_guard_hint_when_absent(self):
        applied = self.apply_version_only()
        self.assertEqual(0, applied.returncode, applied.stdout + applied.stderr)
        self.assertIn("upgrade 完成", applied.stdout)
        self.assertIn("提示：未检测到值守 guard", applied.stdout)

    def test_apply_guard_hint_silent_when_alive(self):
        crew = self.root / ".crew/runtime"
        crew.mkdir(parents=True, exist_ok=True)
        (crew / "guard.lock").write_text(f"{os.getpid()}\n", encoding="utf-8")
        applied = self.apply_version_only()
        self.assertEqual(0, applied.returncode, applied.stdout + applied.stderr)
        self.assertIn("upgrade 完成", applied.stdout)
        self.assertNotIn("提示：未检测到值守 guard", applied.stdout)

    def test_apply_version_only_is_noop_when_aligned(self):
        applied = self.apply_version_only()
        self.assertEqual(0, applied.returncode, applied.stdout + applied.stderr)
        before_backups = len(self.backups())
        before_log = len(self.install_log_rows())
        before_cfg = sha(self.root / ".crew/orchestration.json")
        again = self.upgrade_from(self.make_version_only_skill("2.0.1"), "--apply", "--confirm")
        self.assertEqual(0, again.returncode, again.stdout + again.stderr)
        self.assertIn("已是最新", again.stdout)
        self.assertEqual(before_backups, len(self.backups()))
        self.assertEqual(before_log, len(self.install_log_rows()))
        self.assertEqual(before_cfg, sha(self.root / ".crew/orchestration.json"))

    def test_rollback_restores_version_after_version_only_apply(self):
        applied = self.apply_version_only()
        self.assertEqual(0, applied.returncode, applied.stdout + applied.stderr)
        latest = self.backups()[-1]
        rolled = self.upgrade("--rollback", latest.name)
        self.assertEqual(0, rolled.returncode, rolled.stdout + rolled.stderr)
        self.assertEqual("2.0.0", self.config()["skillVersion"])
        self.assertEqual("2.0.0", self.manifest()["skillVersion"])

    def test_rollback_unknown_backup_fails(self):
        proc = self.upgrade("--rollback", "no-such-backup")
        self.assertEqual(1, proc.returncode)

    def test_apply_install_log_next_and_assets(self):
        applied = self.upgrade("--apply", "--confirm")
        self.assertEqual(0, applied.returncode, applied.stdout + applied.stderr)
        upgrades = [row for row in self.install_log_rows() if row.get("action") == "upgrade"]
        self.assertTrue(upgrades)
        self.assertIn("已自动同步", upgrades[-1]["next"])
        self.assertIn("--refresh-block", upgrades[-1]["next"])
        assets = {entry["path"] for entry in self.manifest()["assets"]}
        self.assertIn("references/crew-rules.md", assets)
        self.assertNotIn("scripts/init.py", assets)


if __name__ == "__main__":
    unittest.main()
