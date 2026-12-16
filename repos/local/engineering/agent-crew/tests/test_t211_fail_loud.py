#!/usr/bin/env python3
"""T211: update-all.sh 失败要响，只更新技能源与全局 CLI；drift 门禁与 waiver 留痕。"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL_ROOT / "scripts"
MY_SKILLS = next(
    parent for parent in (SKILL_ROOT, *SKILL_ROOT.parents)
    if (parent / "scripts/update-all.sh").is_file())


def _write(path: Path, text: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)


def _load_module(name: str, filename: str):
    sys.path.insert(0, str(SCRIPTS))
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def make_update_all_fixture(tmp_path: Path, update_rc: int = 0, uv_rc: int = 0,
                            with_uv: bool = True) -> Path:
    root = tmp_path / "proj"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(MY_SKILLS / "scripts/update-all.sh", root / "scripts/update-all.sh")
    skill_src = root / "repos/local/engineering/agent-crew"
    (skill_src).mkdir(parents=True)
    (skill_src / "pyproject.toml").write_text("[project]\nname='crew-cli'\n", encoding="utf-8")
    _write(root / "scripts/update-skills.sh", f"""#!/usr/bin/env bash
echo update-ran >> "$UPDATE_MARKER"
echo "Completed with failures: agent-crew" >&2
exit {update_rc}
""")
    _write(root / "scripts/install-skills.sh", """#!/usr/bin/env bash
echo install-ran >> "$INSTALL_MARKER"
exit 0
""")
    if with_uv:
        _write(root / "bin/uv",
               f"#!/usr/bin/env bash\necho \"$@\" >> \"$UV_LOG\"\nexit {uv_rc}\n", 0o755)
    return root

def run_update_all(root: Path, args: list[str], log_dir: Path) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["PATH"] = str(root / "bin") + os.pathsep + env.get("PATH", "")
    env["UPDATE_MARKER"] = str(log_dir / "update.marker")
    env["INSTALL_MARKER"] = str(log_dir / "install.marker")
    env["UV_LOG"] = str(log_dir / "uv.log")
    return subprocess.run(["bash", str(root / "scripts/update-all.sh"), *args],
                          capture_output=True, text=True, env=env, check=False)


def _output(proc: subprocess.CompletedProcess) -> str:
    return proc.stdout + proc.stderr


class T211UpdateAllTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def test_success_updates_source_then_reinstalls_cli(self):
        root = make_update_all_fixture(self.tmp)
        proc = run_update_all(root, [], self.tmp)
        self.assertEqual(0, proc.returncode, _output(proc))
        self.assertTrue((self.tmp / "update.marker").is_file())
        uv_log = (self.tmp / "uv.log").read_text(encoding="utf-8")
        self.assertIn("tool install --reinstall", uv_log)
        self.assertIn("repos/local/engineering/agent-crew", uv_log)
        self.assertFalse((self.tmp / "install.marker").exists())

    def test_update_failure_nonzero_and_skips_install(self):
        root = make_update_all_fixture(self.tmp, update_rc=1)
        proc = run_update_all(root, [], self.tmp)
        self.assertNotEqual(0, proc.returncode)
        self.assertIn("FAIL", _output(proc))
        self.assertFalse((self.tmp / "uv.log").exists())

    def test_cache_fallback_runs_install_after_update_failure(self):
        root = make_update_all_fixture(self.tmp, update_rc=1)
        proc = run_update_all(root, ["--allow-cache-fallback"], self.tmp)
        self.assertEqual(0, proc.returncode, _output(proc))
        self.assertTrue((self.tmp / "uv.log").is_file())
        self.assertIn("WARN", proc.stderr)

    def test_offline_skips_update(self):
        root = make_update_all_fixture(self.tmp, update_rc=1)
        proc = run_update_all(root, ["--offline"], self.tmp)
        self.assertEqual(0, proc.returncode, _output(proc))
        self.assertFalse((self.tmp / "update.marker").exists())
        self.assertTrue((self.tmp / "uv.log").is_file())

    def test_legacy_install_args_rejected(self):
        root = make_update_all_fixture(self.tmp)
        proc = run_update_all(root, ["--skill", "agent-crew"], self.tmp)
        self.assertEqual(2, proc.returncode)
        self.assertIn("不再支持参数", proc.stderr)

    def test_uv_failure_is_nonzero(self):
        root = make_update_all_fixture(self.tmp, uv_rc=1)
        proc = run_update_all(root, ["--offline"], self.tmp)
        self.assertEqual(1, proc.returncode)
        self.assertIn("FAIL", proc.stderr)

    def test_missing_uv_fails(self):
        root = make_update_all_fixture(self.tmp, with_uv=False)
        env_path = "/usr/bin:/bin"
        env = os.environ.copy()
        env["PATH"] = env_path
        env["UPDATE_MARKER"] = str(self.tmp / "update.marker")
        proc = subprocess.run(["bash", str(root / "scripts/update-all.sh"), "--offline"],
                              capture_output=True, text=True, env=env, check=False)
        self.assertEqual(1, proc.returncode)
        self.assertIn("未找到 uv", proc.stderr)


class T211DriftGateTest(unittest.TestCase):
    def test_release_check_fail_requires_explicit_waiver(self):
        with tempfile.TemporaryDirectory():
            release = _load_module("release_check_t211", "release-check.py")
            checks = [release.Check("init", release.FAIL, "drift"),
                      release.Check("doctor", release.PASS, "ok")]
            _, blocking = release.apply_waivers(checks, set())
            self.assertEqual([check.id for check in blocking], ["init"])
            waived_checks = [release.Check("init", release.FAIL, "drift")]
            _, blocking = release.apply_waivers(waived_checks, {"init"})
            self.assertEqual(blocking, [])
            self.assertTrue(waived_checks[0].waived)
            ctx = release.Context(root=Path("."), source=None, source_note="",
                                  crew=Path("."), timeout=1)
            report = release.build_report(ctx, waived_checks, 0)
            self.assertEqual(report["waived"], ["init"])
            self.assertTrue(report["checks"][0]["waived"])


if __name__ == "__main__":
    unittest.main()
