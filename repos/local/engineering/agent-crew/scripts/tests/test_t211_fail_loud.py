#!/usr/bin/env python3
"""T211：更新/升级失败必须响，禁止假成功。

覆盖：
- update-all.sh：更新失败默认非零 + FAIL 汇总；回退仅 --allow-cache-fallback；
  回退标注缓存版本；安装后逐技能核版本，不一致失败。
- init --check：受管脚本漂移判失败，输出 path/期望与实际 hash/修复命令。
- release-check：fail 必须显式 --waive 才不阻断，且输出/JSON 留痕。
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[2]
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
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def make_update_all_fixture(tmp_path: Path, update_rc: int = 1,
                            skill: str = "agent-crew",
                            install_body: str | None = None,
                            local_md: str | None = None) -> Path:
    root = tmp_path / "proj"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(MY_SKILLS / "scripts/update-all.sh", root / "scripts/update-all.sh")
    _write(root / "skills/engineering" / skill / "SKILL.md",
           local_md if local_md is not None
           else f"---\nname: {skill}\nversion: 2.2.82\n---\n")
    _write(root / "scripts/update-skills.sh", f"""#!/usr/bin/env bash
echo "update stub ran"
echo "Completed with failures: {skill}" >&2
exit {update_rc}
""")
    _write(root / "scripts/install-skills.sh", install_body or """#!/usr/bin/env bash
echo "install stub ran"
dest="${INSTALL_DEST:?}"
name="agent-crew"
mkdir -p "$dest/$name"
ver="${INSTALL_VERSION:-2.2.82}"
printf -- '---\\nname: %s\\nversion: %s\\n---\\n' "$name" "$ver" > "$dest/$name/SKILL.md"
printf '→ %s\\n' "$dest"
printf '  + engineering/%s\\n' "$name"
exit 0
""")
    return root


def run_update_all(root: Path, args: list[str],
                   env_extra: dict | None = None) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.setdefault("INSTALL_DEST", str(root / "installed"))
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        ["bash", str(root / "scripts/update-all.sh"), *args],
        capture_output=True, text=True, env=env, check=False)


def _output(proc: subprocess.CompletedProcess) -> str:
    return proc.stdout + proc.stderr


class T211UpdateAllTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_update_failure_default_nonzero_and_no_install(self):
        root = make_update_all_fixture(self.tmp_path)
        proc = run_update_all(root, ["--skill", "agent-crew"])
        out = _output(proc)
        self.assertNotEqual(proc.returncode, 0, out)
        self.assertIn("FAIL: 技能库更新失败", out)
        self.assertIn("FAIL: agent-crew", out)
        self.assertIn("未回退", out)
        self.assertFalse((root / "installed").exists())

    def test_fallback_requires_explicit_flag_and_marks_cache_version(self):
        root = make_update_all_fixture(self.tmp_path)
        proc = run_update_all(
            root, ["--allow-cache-fallback", "--skill", "agent-crew"])
        out = _output(proc)
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn("FAIL: agent-crew", out)
        self.assertIn("CACHE: agent-crew 本地缓存版本=2.2.82", out)
        self.assertIn("版本核验通过：1 项", out)
        self.assertTrue((root / "installed/agent-crew/SKILL.md").is_file())

    def test_fallback_unavailable_without_local_skill(self):
        root = make_update_all_fixture(self.tmp_path)
        proc = run_update_all(
            root, ["--allow-cache-fallback", "--skill", "missing-skill"])
        out = _output(proc)
        self.assertNotEqual(proc.returncode, 0, out)
        self.assertIn("--allow-cache-fallback 不可用", out)
        self.assertFalse((root / "installed").exists())

    def test_version_mismatch_fails(self):
        root = make_update_all_fixture(self.tmp_path)
        proc = run_update_all(
            root, ["--allow-cache-fallback", "--skill", "agent-crew"],
            env_extra={"INSTALL_VERSION": "9.9.9"})
        out = _output(proc)
        self.assertNotEqual(proc.returncode, 0, out)
        self.assertIn("FAIL: 版本不一致 engineering/agent-crew", out)
        self.assertIn("期望=2.2.82 实际=9.9.9", out)

    def test_offline_install_verifies_versions(self):
        root = make_update_all_fixture(self.tmp_path)
        proc = run_update_all(root, ["--offline", "--skill", "agent-crew"])
        out = _output(proc)
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn("OK: engineering/agent-crew v2.2.82", out)

    def test_update_success_runs_install_and_verifies(self):
        root = make_update_all_fixture(self.tmp_path, update_rc=0)
        proc = run_update_all(root, ["--skill", "agent-crew"])
        out = _output(proc)
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn("版本核验通过：1 项", out)
        self.assertTrue((root / "installed/agent-crew/SKILL.md").is_file())

    def test_missing_installed_skill_md_fails(self):
        install_body = """#!/usr/bin/env bash
dest="${INSTALL_DEST:?}"
mkdir -p "$dest/agent-crew"
printf '→ %s\\n' "$dest"
printf '  + engineering/agent-crew\\n'
exit 0
"""
        root = make_update_all_fixture(self.tmp_path, install_body=install_body)
        proc = run_update_all(root, ["--offline", "--skill", "agent-crew"])
        out = _output(proc)
        self.assertNotEqual(proc.returncode, 0, out)
        self.assertIn("FAIL: 无法核版本 engineering/agent-crew", out)
        self.assertIn("实际=未知", out)
        self.assertNotIn("版本核验通过", out)

    def test_body_only_version_is_not_parseable(self):
        install_body = """#!/usr/bin/env bash
dest="${INSTALL_DEST:?}"
mkdir -p "$dest/agent-crew"
printf 'name: agent-crew\\nversion: 2.2.82\\n' > "$dest/agent-crew/SKILL.md"
printf '→ %s\\n' "$dest"
printf '  + engineering/agent-crew\\n'
exit 0
"""
        root = make_update_all_fixture(self.tmp_path, install_body=install_body)
        proc = run_update_all(root, ["--offline", "--skill", "agent-crew"])
        out = _output(proc)
        self.assertNotEqual(proc.returncode, 0, out)
        self.assertIn("FAIL: 无法核版本 engineering/agent-crew", out)

    def test_zero_verified_fails(self):
        install_body = """#!/usr/bin/env bash
dest="${INSTALL_DEST:?}"
printf '→ %s\\n' "$dest"
exit 0
"""
        root = make_update_all_fixture(self.tmp_path, install_body=install_body)
        proc = run_update_all(root, ["--offline"])
        out = _output(proc)
        self.assertNotEqual(proc.returncode, 0, out)
        self.assertIn("FAIL: 版本核验 0 项", out)

    def test_requested_skill_missing_from_output_fails(self):
        install_body = """#!/usr/bin/env bash
dest="${INSTALL_DEST:?}"
mkdir -p "$dest/other"
printf -- '---\\nname: other\\nversion: 1.0.0\\n---\\n' > "$dest/other/SKILL.md"
printf '→ %s\\n' "$dest"
printf '  + engineering/other\\n'
exit 0
"""
        root = make_update_all_fixture(self.tmp_path, install_body=install_body)
        proc = run_update_all(root, ["--offline", "--skill", "agent-crew"])
        out = _output(proc)
        self.assertNotEqual(proc.returncode, 0, out)
        self.assertIn("FAIL: 安装输出未包含请求技能 agent-crew", out)

    def test_unmanaged_skill_warns_and_managed_passes(self):
        install_body = """#!/usr/bin/env bash
dest="${INSTALL_DEST:?}"
mkdir -p "$dest/agent-crew" "$dest/extra"
printf -- '---\\nname: agent-crew\\nversion: 2.2.82\\n---\\n' > "$dest/agent-crew/SKILL.md"
printf -- '---\\nname: extra\\nversion: 1.0.0\\n---\\n' > "$dest/extra/SKILL.md"
printf '→ %s\\n' "$dest"
printf '  + engineering/agent-crew\\n'
printf '  + engineering/extra\\n'
exit 0
"""
        root = make_update_all_fixture(self.tmp_path, install_body=install_body)
        proc = run_update_all(
            root, ["--offline", "--skill", "agent-crew,extra"])
        out = _output(proc)
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn("WARN: 非受管技能 engineering/extra", out)
        self.assertIn("版本核验通过：1 项", out)

    def test_body_version_does_not_override_frontmatter(self):
        local_md = "---\nname: agent-crew\nversion: 2.2.82\n---\n\nversion: 9.9.9\n"
        root = make_update_all_fixture(self.tmp_path, local_md=local_md)
        proc = run_update_all(root, ["--offline", "--skill", "agent-crew"])
        out = _output(proc)
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn("OK: engineering/agent-crew v2.2.82", out)

    def test_dry_run_skips_version_verification(self):
        install_body = """#!/usr/bin/env bash
dest="${INSTALL_DEST:?}"
printf '→ %s\\n' "$dest"
printf '  + engineering/agent-crew\\n'
exit 0
"""
        root = make_update_all_fixture(self.tmp_path, install_body=install_body)
        proc = run_update_all(
            root, ["--offline", "--dry-run", "--skill", "agent-crew"])
        out = _output(proc)
        self.assertEqual(proc.returncode, 0, out)
        self.assertIn("跳过版本核验", out)


class T211DriftGateTest(unittest.TestCase):
    def test_init_drift_details_and_fail_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            init = _load_module("init_t211", "init.py")
            root = tmp_path / "proj"
            source = tmp_path / "source"
            name = init.SCRIPT_MANIFEST[0]
            _write(root / "scripts" / name, "project version\n")
            _write(source / "scripts" / name, "source version\n")

            details = init.script_source_mismatch_details(root, source)
            self.assertEqual([row["path"] for row in details], [f"scripts/{name}"])
            self.assertTrue(details[0]["expected"].startswith("sha256:"))
            self.assertTrue(details[0]["actual"].startswith("sha256:"))
            self.assertEqual(init.script_source_mismatches(root, source),
                             [f"scripts/{name}"])

            same_version = init.source_mismatch_problem(
                details, "2.2.82", "2.2.82")
            self.assertIn(f"scripts/{name}", same_version)
            self.assertIn("期望 sha256:", same_version)
            self.assertIn("实际 sha256:", same_version)
            self.assertIn("python3 scripts/upgrade.py --apply --confirm",
                          same_version)
            self.assertNotIn("manifest 版本", same_version)

            drift_version = init.source_mismatch_problem(
                details, "2.2.81", "2.2.82")
            self.assertIn("manifest 版本 2.2.81→2.2.82", drift_version)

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
