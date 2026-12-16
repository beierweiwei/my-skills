#!/usr/bin/env python3
"""P4a adaptation: upgrade no longer installs/rolls back project scripts; assets only."""
from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

SKILL = Path(__file__).resolve().parent.parent


class UpgradeNewScriptTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        proc = subprocess.run([*_support.script_argv(SKILL / "scripts/init.py"),
                               "--root", str(self.root), "--yes"],
                              capture_output=True, text=True)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)

    def test_upgrade_diff_and_apply_operate_on_skill_assets_only(self):
        self.assertFalse((self.root / "scripts").exists())
        diff = subprocess.run([*_support.script_argv(SKILL / "scripts/upgrade.py"),
                               "--root", str(self.root), "--diff", "--json"],
                              capture_output=True, text=True)
        self.assertEqual(0, diff.returncode, diff.stderr)
        report = json.loads(diff.stdout)
        self.assertIn("skillDir", report)
        self.assertFalse(any("scripts/" in path for path in report["changed"]))
        applied = subprocess.run([*_support.script_argv(SKILL / "scripts/upgrade.py"),
                                  "--root", str(self.root), "--apply", "--confirm"],
                                 capture_output=True, text=True)
        self.assertEqual(0, applied.returncode, applied.stdout + applied.stderr)
        self.assertFalse((self.root / "scripts").exists())
        manifest = json.loads((self.root / "docs/crew/manifest.json").read_text(encoding="utf-8"))
        self.assertTrue(manifest["assets"])
        self.assertFalse([e for e in manifest["entries"] if e.get("kind") == "file"])

    def test_doctor_scripts_source_skips_for_new_manifest(self):
        proc = subprocess.run([*_support.script_argv(SKILL / "scripts/doctor.py"),
                               "--root", str(self.root), "--only", "install.scripts_source",
                               "--json"], capture_output=True, text=True)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        item = json.loads(proc.stdout)["items"][0]
        self.assertEqual("skip", item["status"])


if __name__ == "__main__":
    unittest.main()
