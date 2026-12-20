#!/usr/bin/env python3
"""P4a adaptation: version/asset drift guard (old script-copy guard retired)."""
from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

SKILL = Path(__file__).resolve().parent.parent


class ManifestGuardCaseTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        proc = self.run_script(SKILL / "scripts/init.py", "--yes")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)

    def run_script(self, script: Path, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([*_support.script_argv(script), "--root", str(self.root), *args],
                              capture_output=True, text=True)

    def manifest(self) -> dict:
        return json.loads((self.root / "docs/crew/manifest.json").read_text(encoding="utf-8"))

    def config(self) -> dict:
        return json.loads((self.root / ".crew/orchestration.json").read_text(encoding="utf-8"))

    def test_init_check_detects_asset_drift_without_scripts(self):
        proc = self.run_script(SKILL / "scripts/init.py", "--check")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        target = self.root / ".qoder/skills/agent-crew/references/crew-rules.md"
        target.write_text(target.read_text(encoding="utf-8") + "\nlocal drift\n", encoding="utf-8")
        proc = self.run_script(SKILL / "scripts/init.py", "--check")
        self.assertEqual(1, proc.returncode, proc.stdout + proc.stderr)
        self.assertIn("crew-rules.md", proc.stdout)
        self.assertFalse((self.root / "scripts").exists())

    def test_doctor_blocks_version_mismatch_and_upgrade_repairs(self):
        skill_md = self.root / ".qoder/skills/agent-crew/SKILL.md"
        skill_md.write_text(skill_md.read_text(encoding="utf-8").replace("2.2.122", "2.0.0"),
                            encoding="utf-8")
        doc = self.run_script(SKILL / "scripts/doctor.py", "--only", "skill.source", "--json")
        self.assertEqual(1, doc.returncode, doc.stdout)
        item = json.loads(doc.stdout)["items"][0]
        self.assertEqual("fail", item["status"])
        self.assertIn("crew upgrade", item["next"])
        up = self.run_script(SKILL / "scripts/upgrade.py", "--apply", "--confirm")
        self.assertEqual(0, up.returncode, up.stdout + up.stderr)
        doc = self.run_script(SKILL / "scripts/doctor.py", "--only", "skill.source", "--json")
        self.assertEqual(0, doc.returncode, doc.stdout)


if __name__ == "__main__":
    unittest.main()
