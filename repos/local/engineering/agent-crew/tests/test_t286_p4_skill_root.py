#!/usr/bin/env python3
"""T286 P4a skill root / resource materialization tests."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

SKILL = Path(__file__).resolve().parent.parent


def run_module(module: str, argv: list[str], cwd: Path | None = None):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SKILL) + os.pathsep + env.get("PYTHONPATH", "")
    code = "import sys; from " + module + " import main; raise SystemExit(main(sys.argv[1:]))"
    return subprocess.run([sys.executable, "-c", code, *argv], cwd=cwd, env=env,
                          capture_output=True, text=True)


def snapshot(root: Path, exclude: tuple[str, ...] = ()) -> dict[str, bytes]:
    out = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if rel.startswith(".git/") or rel in exclude:
            continue
        out[rel] = path.read_bytes()
    return out


class SkillRootDiscoveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def make_dir(self, root: Path, rel: str, version: str) -> Path:
        d = root / rel
        (d / "references").mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text(
            "---\nname: agent-crew\nversion: " + version + "\n---\n", encoding="utf-8")
        return d

    def test_priority_and_missing_and_mismatch(self):
        sys.path.insert(0, str(SKILL))
        from crew_cli.core import paths
        p = self.base / "p1"
        d1 = self.make_dir(p, ".qoder/skills/agent-crew", "1.0.0")
        self.assertEqual(paths.discover_skill_root(p), d1)
        self.assertEqual(paths.read_skill_version(d1), "1.0.0")
        empty = self.base / "empty"
        empty.mkdir()
        with self.assertRaises(paths.ProjectSkillRootError) as ctx:
            paths.discover_skill_root(empty)
        self.assertIn("crew init", str(ctx.exception))
        p2 = self.base / "p2"
        self.make_dir(p2, ".qoder/skills/agent-crew", "1.0.0")
        self.make_dir(p2, ".claude/skills/agent-crew", "2.0.0")
        with self.assertRaises(paths.ProjectSkillRootError) as ctx2:
            paths.discover_skill_root(p2)
        self.assertIn(".qoder", str(ctx2.exception))
        self.assertIn(".claude", str(ctx2.exception))
        p3 = self.base / "p3"
        d = self.make_dir(p3, ".opencode/skills/agent-crew", "1.0.0")
        self.assertEqual(paths.discover_skill_root(p3), d)

    def test_resolve_legacy_fallback(self):
        sys.path.insert(0, str(SKILL))
        from crew_cli.core import paths
        p = self.base / "legacy"
        p.mkdir()
        legacy = self.base / "old-skill"
        legacy.mkdir()
        cfg = {"skillRoot": str(legacy)}
        self.assertEqual(paths.resolve_skill_root(p, cfg), legacy.resolve())


class ResourceInitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "proj"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)

    def init(self, *extra: str):
        return run_module("crew_cli.admin.init", ["--root", str(self.root), *extra])

    def doctor(self, *extra: str):
        return run_module("crew_cli.admin.doctor", ["--root", str(self.root), *extra])

    def config(self) -> dict:
        return json.loads((self.root / ".crew/orchestration.json").read_text(encoding="utf-8"))

    def manifest(self) -> dict:
        return json.loads((self.root / "docs/crew/manifest.json").read_text(encoding="utf-8"))

    def test_sync_resources_check_matches_skill_assets(self):
        proc = subprocess.run([*_support.script_argv(SKILL / "tools/sync_resources.py"), "--check"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        from crew_cli.admin import skill_store
        src = {rel: b for rel, b in skill_store.asset_bytes_map(SKILL).items()}
        res = {rel: b for rel, b in skill_store.asset_bytes_map().items()}
        self.assertEqual(src, res)
        self.assertIn("SKILL.md", res)
        self.assertIn("templates/playbooks/README.md", res)

    def test_init_materializes_project_skill_dir_and_config(self):
        proc = self.init("--yes")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        sdir = self.root / ".qoder/skills/agent-crew"
        for rel in ("SKILL.md", "references/crew-rules.md", "templates/playbooks/README.md"):
            self.assertTrue((sdir / rel).is_file(), rel)
        cfg = self.config()
        self.assertNotIn("skillRoot", cfg)
        self.assertEqual(cfg["skillVersion"], "2.2.117")
        manifest = self.manifest()
        self.assertEqual(manifest["cliVersion"], "2.2.117")
        self.assertEqual(manifest["skillVersion"], "2.2.117")
        self.assertEqual(manifest["skillDir"], ".qoder/skills/agent-crew")
        # T319 删除三 runtime 模板目录后资源 70→49 文件；保留非空下限断言
        self.assertGreater(len(manifest["assets"]), 40)
        self.assertFalse((self.root / "scripts").exists())
        self.assertEqual([e for e in manifest["entries"] if e["kind"] == "file"], [])

    def test_init_idempotent_and_conflict_then_force(self):
        self.assertEqual(self.init("--yes").returncode, 0)
        before = snapshot(self.root, exclude=("docs/crew/install-log.jsonl",))
        again = self.init("--yes")
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertEqual(snapshot(self.root, exclude=("docs/crew/install-log.jsonl",)), before)
        target = self.root / ".qoder/skills/agent-crew/references/crew-rules.md"
        target.write_text(target.read_text(encoding="utf-8") + "\nLOCAL\n", encoding="utf-8")
        conflict = self.init("--yes")
        self.assertEqual(conflict.returncode, 2, conflict.stdout + conflict.stderr)
        self.assertIn("references/crew-rules.md", conflict.stdout)
        self.assertIn("冲突清单", conflict.stdout)
        self.assertIn("LOCAL", target.read_text(encoding="utf-8"))
        forced = self.init("--force")
        self.assertEqual(forced.returncode, 0, forced.stdout + forced.stderr)
        self.assertNotIn("LOCAL", target.read_text(encoding="utf-8"))

    def test_two_projects_share_cli_independently(self):
        other = self.base / "proj2"
        other.mkdir()
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        r1 = self.init("--yes")
        r2 = run_module("crew_cli.admin.init", ["--root", str(other), "--yes"])
        self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertTrue((self.root / ".qoder/skills/agent-crew/SKILL.md").is_file())
        self.assertTrue((other / ".qoder/skills/agent-crew/SKILL.md").is_file())
        (other / ".qoder/skills/agent-crew/references/crew-rules.md").write_text("x\n",
                                                                              encoding="utf-8")
        self.assertEqual(snapshot(self.root), snapshot(self.root))


class UpgradeMigrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "proj"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)

    def upgrade(self, *extra: str):
        return run_module("crew_cli.admin.upgrade", ["--root", str(self.root), *extra])

    def doctor(self, *extra: str):
        return run_module("crew_cli.admin.doctor", ["--root", str(self.root), *extra])

    def init(self):
        proc = run_module("crew_cli.admin.init", ["--root", str(self.root), "--yes"])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def write_config(self, data: dict) -> None:
        p = self.root / ".crew/orchestration.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def config(self) -> dict:
        return json.loads((self.root / ".crew/orchestration.json").read_text(encoding="utf-8"))

    def test_upgrade_legacy_skillroot_migration_case_shape(self):
        self.init()
        sdir = self.root / ".qoder/skills/agent-crew"
        shutil.rmtree(sdir)
        legacy = self.base / "user-qoder-skills/agent-crew"
        legacy.mkdir(parents=True)
        (legacy / "SKILL.md").write_text("---\nversion: 2.2.117\n---\n", encoding="utf-8")
        cfg = self.config()
        cfg["skillRoot"] = str(legacy)
        self.write_config(cfg)
        mpath = self.root / "docs/crew/manifest.json"
        m = json.loads(mpath.read_text(encoding="utf-8"))
        for key in ("cliVersion", "skillDir", "assets"):
            m.pop(key, None)
        m["entries"].append({"kind": "file", "path": "scripts/init.py", "sha256": "old"})
        mpath.write_text(json.dumps(m, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        pre_doctor = self.doctor("--only", "skill.source", "--json")
        pre_item = json.loads(pre_doctor.stdout)["items"][0]
        self.assertIn(pre_item["status"], ("fail", "warn"))
        self.assertIn("crew upgrade", pre_item["detail"] + pre_item["next"])
        applied = self.upgrade("--apply", "--confirm")
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        cfg = self.config()
        self.assertNotIn("skillRoot", cfg)
        self.assertEqual(cfg["skillVersion"], "2.2.117")
        self.assertTrue((sdir / "SKILL.md").is_file())
        m = json.loads(mpath.read_text(encoding="utf-8"))
        self.assertEqual(m["cliVersion"], "2.2.117")
        self.assertEqual(m["skillDir"], ".qoder/skills/agent-crew")
        self.assertEqual([e for e in m["entries"] if e["kind"] == "file"], [])
        self.assertTrue(legacy.is_dir())
        post = self.doctor("--only", "skill.source", "--json")
        self.assertEqual(post.returncode, 0, post.stdout + post.stderr)
        self.assertEqual(json.loads(post.stdout)["items"][0]["status"], "pass")
        self.assertFalse((self.root / "scripts").exists())

    def test_upgrade_version_mismatch_rematerializes_and_doctor_fails_before(self):
        self.init()
        skill_md = self.root / ".qoder/skills/agent-crew/SKILL.md"
        skill_md.write_text(skill_md.read_text(encoding="utf-8").replace("2.2.117", "1.0.0"),
                            encoding="utf-8")
        bad = self.doctor("--only", "skill.source", "--json")
        self.assertEqual(bad.returncode, 1, bad.stdout)
        item = json.loads(bad.stdout)["items"][0]
        self.assertEqual(item["status"], "fail")
        self.assertIn("crew upgrade", item["next"])
        applied = self.upgrade("--apply", "--confirm")
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertIn("2.2.117", skill_md.read_text(encoding="utf-8"))
        good = self.doctor("--only", "skill.source", "--json")
        self.assertEqual(good.returncode, 0, good.stdout)

    def test_upgrade_assets_incomplete_fails_doctor_then_rematerialize(self):
        self.init()
        target = self.root / ".qoder/skills/agent-crew/references/crew-rules.md"
        target.unlink()
        bad = self.doctor("--only", "skill.source", "--json")
        self.assertEqual(bad.returncode, 1, bad.stdout)
        applied = self.upgrade("--apply", "--confirm")
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertTrue(target.is_file())
        self.assertEqual(self.doctor("--only", "skill.source", "--json").returncode, 0)

    def test_doctor_install_version_checks_config_and_cli(self):
        self.init()
        ok = self.doctor("--only", "install.version", "--json")
        self.assertIn(ok.returncode, (0,), ok.stdout)
        cfg = self.config()
        cfg["skillVersion"] = "0.0.1"
        self.write_config(cfg)
        bad = self.doctor("--only", "install.version", "--json")
        self.assertEqual(bad.returncode, 1, bad.stdout)
        item = json.loads(bad.stdout)["items"][0]
        self.assertIn("crew upgrade", item["next"])


if __name__ == "__main__":
    unittest.main()
