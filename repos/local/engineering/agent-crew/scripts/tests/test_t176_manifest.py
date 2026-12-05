#!/usr/bin/env python3
"""T176 P0-1 防回归：新依赖必须登记 SCRIPT_MANIFEST，安装副本三入口可 import。

1. crew-guard / dispatch / crew-reaper 顶层 import 的本地模块必须在 manifest 内；
2. 按 manifest 复制脚本到临时目录后，三个入口 `--help` 均 rc=0 且无
   ModuleNotFoundError（模拟安装后运行）。
"""

from __future__ import annotations

import ast
import importlib.util
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
ENTRIES = ("crew-guard.py", "dispatch.py", "crew-reaper.py")


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


init_mod = _load("init_t176_manifest", "init.py")


def local_module_stems() -> set[str]:
    return {path.stem for path in SCRIPTS.glob("*.py")}


def imported_local_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


class ManifestCoverageTest(unittest.TestCase):
    def test_entry_imports_registered(self):
        manifest = set(init_mod.SCRIPT_MANIFEST)
        local = local_module_stems()
        for entry in ENTRIES:
            with self.subTest(entry=entry):
                missing = sorted(
                    name for name in imported_local_modules(SCRIPTS / entry)
                    if name in local and f"{name}.py" not in manifest)
                self.assertEqual([], missing,
                                 f"{entry} 依赖未登记 SCRIPT_MANIFEST：{missing}")

    def test_new_modules_registered(self):
        manifest = set(init_mod.SCRIPT_MANIFEST)
        for name in ("guard_wake_digest.py", "dispatch_dedupe.py",
                     "crew_reaper_compose.py"):
            self.assertIn(name, manifest)


class InstalledImportTest(unittest.TestCase):
    def test_three_entries_help_after_manifest_copy(self):
        tmp = Path(tempfile.mkdtemp(prefix="t176-install-"))
        for name in init_mod.SCRIPT_MANIFEST:
            source = SCRIPTS / name
            if source.is_file():
                shutil.copy2(source, tmp / name)
        for entry in ENTRIES:
            with self.subTest(entry=entry):
                proc = subprocess.run(
                    [sys.executable, str(tmp / entry), "--help"],
                    capture_output=True, text=True, timeout=60,
                )
                self.assertEqual(0, proc.returncode,
                                 f"{entry} rc={proc.returncode}: {proc.stderr[-500:]}")
                self.assertNotIn("ModuleNotFoundError", proc.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
