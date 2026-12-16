#!/usr/bin/env python3
"""T120：安装/升级后清理副本内 Python/测试缓存（只动副本目录，安全删除）。

- `crew_util.clean_cache_dirs`：删除 `__pycache__`/`.pytest_cache`/`*.pyc`，
  保留其他文件，不跟随符号链接；
- `install-skills.sh`：复制技能后清理目标副本缓存（my-skills 布局下才跑）。
"""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

SKILL = Path(__file__).resolve().parent.parent
UTIL = SKILL / "scripts" / "crew_util.py"
MY_SKILLS = SKILL.parents[3]
INSTALL = MY_SKILLS / "scripts" / "install-skills.sh"


def _load_util():
    spec = _support.spec_from_file_location("crew_util_t120", UTIL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


util = _load_util()


class CleanCacheDirsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)

    def test_removes_caches_and_keeps_other_files(self):
        (self.base / "__pycache__").mkdir()
        (self.base / "__pycache__" / "x.pyc").write_text("x", encoding="utf-8")
        (self.base / ".pytest_cache" / "v").mkdir(parents=True)
        (self.base / ".pytest_cache" / "v" / "cache").write_text("c", encoding="utf-8")
        (self.base / "nested" / "__pycache__").mkdir(parents=True)
        (self.base / "nested" / "__pycache__" / "y.pyc").write_text("y", encoding="utf-8")
        (self.base / "keep.py").write_text("k", encoding="utf-8")
        (self.base / "loose.pyc").write_text("p", encoding="utf-8")

        removed = util.clean_cache_dirs(self.base)

        self.assertFalse((self.base / "__pycache__").exists())
        self.assertFalse((self.base / ".pytest_cache").exists())
        self.assertFalse((self.base / "nested" / "__pycache__").exists())
        self.assertFalse((self.base / "loose.pyc").exists())
        self.assertTrue((self.base / "keep.py").exists())
        self.assertTrue(any(item.startswith("__pycache__") for item in removed))

    def test_does_not_follow_symlinks(self):
        outside = self.base / "outside"
        (outside / "__pycache__").mkdir(parents=True)
        (outside / "__pycache__" / "z.pyc").write_text("z", encoding="utf-8")
        root = self.base / "copy"
        root.mkdir()
        (root / "link").symlink_to(outside, target_is_directory=True)

        util.clean_cache_dirs(root)

        self.assertTrue((outside / "__pycache__" / "z.pyc").exists())

    def test_non_directory_or_symlink_base_is_noop(self):
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "__pycache__").mkdir()
        link = self.base / "link"
        link.symlink_to(outside, target_is_directory=True)
        self.assertEqual([], util.clean_cache_dirs(link))
        self.assertEqual([], util.clean_cache_dirs(self.base / "missing"))
        self.assertTrue((outside / "__pycache__").exists())


@unittest.skipUnless(INSTALL.is_file(), "非 my-skills 开发布局，跳过安装脚本用例")
class InstallSkillsCacheTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Path(self._tmp.name) / "repo"
        (self.repo / "scripts").mkdir(parents=True)
        shutil.copy2(INSTALL, self.repo / "scripts" / "install-skills.sh")
        self.skill = self.repo / "skills" / "engineering" / "demo"
        (self.skill / "scripts" / "__pycache__").mkdir(parents=True)
        (self.skill / "scripts" / "__pycache__" / "x.pyc").write_text("x")
        (self.skill / ".pytest_cache" / "v").mkdir(parents=True)
        (self.skill / "SKILL.md").write_text("---\nname: demo\n---\n")

    def test_install_copy_has_no_caches(self):
        out = Path(self._tmp.name) / "out"
        proc = subprocess.run(
            ["bash", str(self.repo / "scripts" / "install-skills.sh"),
             "--skill", "demo", "--dest", str(out)],
            capture_output=True, text=True)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        target = out / "demo"
        self.assertTrue((target / "SKILL.md").is_file())
        self.assertFalse((target / "__pycache__").exists())
        self.assertFalse((target / "scripts" / "__pycache__").exists())
        self.assertFalse((target / ".pytest_cache").exists())

    def test_dry_run_writes_nothing(self):
        out = Path(self._tmp.name) / "out"
        proc = subprocess.run(
            ["bash", str(self.repo / "scripts" / "install-skills.sh"),
             "--skill", "demo", "--dest", str(out), "--dry-run"],
            capture_output=True, text=True)
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
