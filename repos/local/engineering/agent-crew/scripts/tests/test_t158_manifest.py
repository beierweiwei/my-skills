#!/usr/bin/env python3
"""T158 返工：安装清单完整性（SCRIPT_MANIFEST）与安装模拟回归。

P0-1：worktree-watch 拆分出的本地模块必须登记在 SCRIPT_MANIFEST，否则
安装/升级只复制入口脚本，运行即 ModuleNotFoundError。
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
NEW_MODULES = ("worktree_common.py", "worktree_herdr.py",
               "worktree_status.py", "worktree_cleanup.py")


def manifest() -> set[str]:
    tree = ast.parse((SCRIPTS.parent / "crew_cli" / "admin" / "init" / "common.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if (isinstance(node, ast.Assign)
                and any(isinstance(target, ast.Name) and target.id == "SCRIPT_MANIFEST"
                        for target in node.targets)):
            return set(ast.literal_eval(node.value))
    raise AssertionError("scripts/init.py 未找到 SCRIPT_MANIFEST")


def local_imports(path: Path, local_stems: set[str]) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        modules: list[str] = []
        if isinstance(node, ast.Import):
            modules = [alias.name.split(".")[0] for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            modules = [node.module.split(".")[0]]
        found.update(name for name in modules if name in local_stems)
    return found


def git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args],
        check=True, capture_output=True, text=True,
    )


class ManifestCompletenessTest(unittest.TestCase):
    def test_split_modules_registered(self):
        missing = set(NEW_MODULES) - manifest()
        self.assertEqual(set(), missing, f"SCRIPT_MANIFEST 未登记：{sorted(missing)}")

    def test_managed_scripts_local_imports_registered(self):
        """举一反三：受管脚本 import 的本地模块也必须在清单内（安装后才可用）。"""
        names = manifest()
        local_stems = {path.stem for path in SCRIPTS.glob("*.py") if "-" not in path.stem}
        missing: dict[str, set[str]] = {}
        for name in sorted(names):
            if not name.endswith(".py"):
                continue
            path = SCRIPTS / name
            if not path.is_file():
                continue
            for module in sorted(local_imports(path, local_stems)):
                if module + ".py" not in names:
                    missing.setdefault(name, set()).add(module)
        self.assertEqual({}, missing, f"受管脚本 import 了未登记模块：{missing}")


class InstallSimulationTest(unittest.TestCase):
    """按 SCRIPT_MANIFEST 复制到临时目录，模拟安装后的真实运行。"""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._tmp.cleanup)
        base = Path(cls._tmp.name)
        cls.install = base / "install"
        cls.install.mkdir()
        # T267：dispatch 旧入口为 crew_cli 薄委托；过渡期安装模拟把包放到上级目录
        import shutil
        shutil.copytree(SCRIPTS.parent / "crew_cli", base / "crew_cli",
                        ignore=shutil.ignore_patterns("__pycache__"))
        for name in manifest():
            source = SCRIPTS / name
            if source.is_file():
                (cls.install / name).write_bytes(source.read_bytes())
        cls.repo = base / "repo"
        cls.repo.mkdir()
        git(cls.repo, "init", "-q", "-b", "master")
        (cls.repo / "README.md").write_text("probe\n", encoding="utf-8")
        git(cls.repo, "add", "README.md")
        git(cls.repo, "commit", "-qm", "init")

    def _run(self, argv: list[str],
             extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        """隔离环境：`-I` 忽略 PYTHON* 变量，再显式剔除 PYTHONPATH/PYTHONHOME。

        否则外层 PYTHONPATH 指向技能源时，临时安装缺模块也会「假绿」。
        """
        env = {key: value for key, value in os.environ.items()
               if key not in ("PYTHONPATH", "PYTHONHOME")}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        if extra_env:
            env.update(extra_env)
        return subprocess.run([sys.executable, "-I", *argv], cwd=self.repo,
                              capture_output=True, text=True, env=env)

    def _install_missing_new_modules(self) -> Path:
        """T269：worktree 实现已迁 crew_cli.reaper.worktree；构造缺该子包的安装夹具。"""
        import shutil
        base = Path(self._tmp.name) / "missing-base"
        target = base / "install"
        base.mkdir(parents=True, exist_ok=True)
        target.mkdir()
        shutil.copytree(
            SCRIPTS.parent / "crew_cli", base / "crew_cli",
            ignore=shutil.ignore_patterns(
                "__pycache__", "worktree"))
        for name in manifest():
            source = SCRIPTS / name
            if source.is_file():
                (target / name).write_bytes(source.read_bytes())
        return target

    def test_missing_modules_fail_with_and_without_outer_pythonpath(self):
        """假绿反例：外层 PYTHONPATH 指向技能源时，缺模块安装仍须报 ModuleNotFoundError。"""
        target = self._install_missing_new_modules()
        for extra_env in ({}, {"PYTHONPATH": str(SCRIPTS)}):
            with self.subTest(extra_env=extra_env):
                proc = self._run([str(target / "worktree-watch.py"), "--help"],
                                 extra_env=extra_env)
                self.assertNotEqual(0, proc.returncode, proc.stdout)
                self.assertRegex(proc.stderr, r"ModuleNotFoundError|ImportError")
                self.assertIn("worktree", proc.stderr)

    def test_installed_help(self):
        proc = self._run([str(self.install / "worktree-watch.py"), "--help"])
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertIn("--cleanup", proc.stdout)

    def test_installed_status(self):
        proc = self._run([str(self.install / "worktree-watch.py"), "--status"])
        self.assertEqual(0, proc.returncode, proc.stderr)

    def test_installed_dispatch_path_load(self):
        code = (
            "import importlib.util, sys\n"
            "from pathlib import Path\n"
            "base = Path(sys.argv[1])\n"
            "spec = importlib.util.spec_from_file_location('dispatch_probe',"
            " base / 'dispatch.py')\n"
            "module = importlib.util.module_from_spec(spec)\n"
            "sys.modules['dispatch_probe'] = module\n"
            "spec.loader.exec_module(module)\n"
            "ww = module._worktree_watch()\n"
            "print(bool(ww.load_sidecar and ww.parse_worktrees))\n"
        )
        proc = self._run(["-c", code, str(self.install)])
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertEqual("True", proc.stdout.strip())


if __name__ == "__main__":
    unittest.main()
