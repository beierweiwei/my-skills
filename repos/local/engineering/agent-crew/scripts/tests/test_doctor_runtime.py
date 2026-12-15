#!/usr/bin/env python3
"""doctor 运行时/发现/升级检查（S9-06/S9-07/S9-12/S9-14）：runtime.*/role.discovery.*/role.runtime-direct/upgrade.scripts。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from doctor_fixtures import DOCTOR, ProjectFixture, write_json


class DoctorRuntimeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.fx = ProjectFixture(self.base)

    def test_runtime_dir_normal_linked_worktree_and_non_git(self):
        rc, report = self.fx.doctor_json("--only", "runtime.dir")
        self.assertEqual(0, rc, report)
        self.assertEqual("pass", self.fx.item(report, "runtime.dir")["status"])

        main = self.base / "main"
        main.mkdir()
        subprocess.run(["git", "-C", str(main), "init", "-q"], check=True)
        (main / "README.md").write_text("probe\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(main), "add", "README.md"], check=True)
        subprocess.run(["git", "-C", str(main), "-c", "user.email=t@t", "-c", "user.name=t",
                        "commit", "-qm", "init"], check=True)
        worktree = self.base / "wt"
        subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", str(worktree)],
                       check=True)
        proc = subprocess.run(
            [sys.executable, str(DOCTOR), "--root", str(worktree),
             "--only", "runtime.dir", "--json"],
            capture_output=True, text=True, env=self.fx.env(),
        )
        report = json.loads(proc.stdout)
        self.assertEqual(0, proc.returncode, report)
        self.assertIn(str(main / ".crew/runtime"), self.fx.item(report, "runtime.dir")["detail"])
        self.assertFalse((worktree / ".crew/runtime").exists())

        non_git = self.base / "plain"
        non_git.mkdir()
        proc = subprocess.run(
            [sys.executable, str(DOCTOR), "--root", str(non_git),
             "--only", "runtime.dir", "--json"],
            capture_output=True, text=True, env=self.fx.env(),
        )
        report = json.loads(proc.stdout)
        self.assertEqual(0, proc.returncode, report)
        item = self.fx.item(report, "runtime.dir")
        # 非 git 项目回退 <root>/.crew/runtime；T250 修复 doctor 用 git_common_dir_reason 判定。
        self.assertEqual("warn", item["status"], item)
        self.assertIn(str(non_git / ".crew/runtime"), item["detail"])

    def test_runtime_lock_active_fail_stale_warn(self):
        lock_dir = self.fx.root / ".crew/runtime"
        lock_dir.mkdir(parents=True, exist_ok=True)
        lock = lock_dir / "init.lock"
        write_json(lock, {"pid": os.getpid()})
        rc, report = self.fx.doctor_json("--only", "runtime.lock")
        self.assertEqual(1, rc, report)
        self.assertIn("活锁", self.fx.item(report, "runtime.lock")["detail"])

        write_json(lock, {"pid": 1 << 30})
        rc, report = self.fx.doctor_json("--only", "runtime.lock")
        self.assertEqual(0, rc, report)
        self.assertEqual("warn", self.fx.item(report, "runtime.lock")["status"])

    def test_runtime_lock_guard_pid_alive_pass_dead_or_missing_warn(self):
        lock_dir = self.fx.root / ".crew/runtime"
        lock_dir.mkdir(parents=True, exist_ok=True)
        guard = lock_dir / "guard.lock"
        guard.write_text(f"{os.getpid()}\n", encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "runtime.lock")
        self.assertEqual(0, rc, report)
        item = self.fx.item(report, "runtime.lock")
        self.assertEqual("pass", item["status"], item)
        self.assertIn(f"guard 运行中（pid={os.getpid()}）", item["detail"])

        guard.write_text(f"{1 << 30}\n", encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "runtime.lock")
        self.assertEqual(0, rc, report)
        self.assertEqual("warn", self.fx.item(report, "runtime.lock")["status"])

        guard.write_text("", encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "runtime.lock")
        self.assertEqual(0, rc, report)
        item = self.fx.item(report, "runtime.lock")
        self.assertEqual("warn", item["status"])
        self.assertIn("无法识别 pid", item["detail"])

    def test_runtime_lock_empty_occupancy_is_idle_not_stale(self):
        lock_dir = self.fx.root / ".crew/runtime"
        lock_dir.mkdir(parents=True, exist_ok=True)
        (lock_dir / "occupancy.lock").write_text("", encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "runtime.lock")
        self.assertEqual(0, rc, report)
        item = self.fx.item(report, "runtime.lock")
        self.assertEqual("pass", item["status"], item)
        self.assertNotIn("stale", item["detail"])
        self.assertIn("occupancy.lock 为空闲锁文件", item["detail"])

    def test_runtime_lock_empty_occupancy_does_not_mask_other_stale(self):
        lock_dir = self.fx.root / ".crew/runtime"
        lock_dir.mkdir(parents=True, exist_ok=True)
        (lock_dir / "occupancy.lock").write_text("", encoding="utf-8")
        (lock_dir / "init.lock").write_text("", encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "runtime.lock")
        self.assertEqual(0, rc, report)
        item = self.fx.item(report, "runtime.lock")
        self.assertEqual("warn", item["status"], item)
        self.assertIn("init.lock", item["detail"])
        self.assertNotIn("occupancy.lock", item["detail"])

    def test_runtime_lock_guard_alive_with_empty_occupancy_reports_guard(self):
        lock_dir = self.fx.root / ".crew/runtime"
        lock_dir.mkdir(parents=True, exist_ok=True)
        (lock_dir / "guard.lock").write_text(f"{os.getpid()}\n", encoding="utf-8")
        (lock_dir / "occupancy.lock").write_text("", encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "runtime.lock")
        self.assertEqual(0, rc, report)
        item = self.fx.item(report, "runtime.lock")
        self.assertEqual("pass", item["status"], item)
        self.assertIn("guard 运行中（pid=", item["detail"])

    def test_runtime_lock_occupancy_directory_is_stale(self):
        lock_dir = self.fx.root / ".crew/runtime"
        lock_dir.mkdir(parents=True, exist_ok=True)
        (lock_dir / "occupancy.lock").mkdir()
        rc, report = self.fx.doctor_json("--only", "runtime.lock")
        self.assertEqual(0, rc, report)
        item = self.fx.item(report, "runtime.lock")
        self.assertEqual("warn", item["status"], item)
        self.assertIn("occupancy.lock", item["detail"])

    def test_runtime_lock_occupancy_dangling_symlink_is_stale(self):
        lock_dir = self.fx.root / ".crew/runtime"
        lock_dir.mkdir(parents=True, exist_ok=True)
        os.symlink("/nonexistent-target", lock_dir / "occupancy.lock")
        rc, report = self.fx.doctor_json("--only", "runtime.lock")
        self.assertEqual(0, rc, report)
        item = self.fx.item(report, "runtime.lock")
        self.assertEqual("warn", item["status"], item)
        self.assertIn("occupancy.lock", item["detail"])

    def test_runtime_guard_missing_warn_with_start_command(self):
        rc, report = self.fx.doctor_json("--only", "runtime.guard")
        self.assertEqual(0, rc, report)
        item = self.fx.item(report, "runtime.guard")
        self.assertEqual("warn", item["status"], item)
        self.assertIn("guard.lock 缺失", item["detail"])
        self.assertIn("python3 scripts/crew-guard.py", item["next"])
        self.assertNotIn("--helm", item["next"])
        self.assertNotIn("--interval", item["next"])

    def test_runtime_guard_strict_turns_warn_into_rc1(self):
        rc, report = self.fx.doctor_json("--only", "runtime.guard", "--strict")
        self.assertEqual(1, rc, report)
        self.assertEqual("warn", self.fx.item(report, "runtime.guard")["status"])

    def test_runtime_guard_alive_pid_pass(self):
        lock_dir = self.fx.root / ".crew/runtime"
        lock_dir.mkdir(parents=True, exist_ok=True)
        (lock_dir / "guard.lock").write_text(f"{os.getpid()}\n", encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "runtime.guard")
        self.assertEqual(0, rc, report)
        item = self.fx.item(report, "runtime.guard")
        self.assertEqual("pass", item["status"], item)
        self.assertIn(f"pid={os.getpid()}", item["detail"])

    def test_runtime_guard_dead_and_unparsed_pid_warn(self):
        lock_dir = self.fx.root / ".crew/runtime"
        lock_dir.mkdir(parents=True, exist_ok=True)
        guard = lock_dir / "guard.lock"
        guard.write_text(f"{1 << 30}\n", encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "runtime.guard")
        self.assertEqual(0, rc, report)
        item = self.fx.item(report, "runtime.guard")
        self.assertEqual("warn", item["status"], item)
        self.assertIn(f"pid={1 << 30} 不活", item["detail"])

        guard.write_text("", encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "runtime.guard")
        self.assertEqual(0, rc, report)
        item = self.fx.item(report, "runtime.guard")
        self.assertEqual("warn", item["status"], item)
        self.assertIn("无法识别 pid", item["detail"])

    def test_runtime_guard_uses_zero_arg_start_command(self):
        self.fx.config["helm"] = {"agentName": "helm-demo"}
        self.fx.write_config()
        rc, report = self.fx.doctor_json("--only", "runtime.guard")
        self.assertEqual(0, rc, report)
        next_step = self.fx.item(report, "runtime.guard")["next"]
        self.assertIn("python3 scripts/crew-guard.py", next_step)
        self.assertNotIn("--helm", next_step)
        self.assertNotIn("--interval", next_step)

    def test_runtime_worktree_clean_pass_dirty_fail(self):
        self.fx.commit()
        rc, report = self.fx.doctor_json("--only", "runtime.worktree")
        self.assertEqual(0, rc, report)
        self.assertEqual("pass", self.fx.item(report, "runtime.worktree")["status"])
        (self.fx.root / "dirty.txt").write_text("x\n", encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "runtime.worktree")
        self.assertEqual(1, rc, report)

    def test_role_discovery_unified_pass_and_legacy_residual_fail(self):
        # T249：角色源统一在 .crew/agents，不依赖 runtime 注册文件/CLI。
        for runtime in ("qoder", "opencode", "claude"):
            item_id = f"role.discovery.{runtime}"
            with self.subTest(runtime=runtime):
                rc, report = self.fx.doctor_json("--only", item_id)
                self.assertEqual(0, rc, report)
                self.assertEqual("pass", self.fx.item(report, item_id)["status"])
        legacy = self.fx.root / ".opencode/agent/crew-builder.md"
        legacy.parent.mkdir(parents=True)
        legacy.write_text("---\ndescription: legacy\n---\n# legacy\n",
                          encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "role.discovery.opencode")
        self.assertEqual(1, rc, report)
        self.assertIn("旧 opencode 角色文件残留",
                      self.fx.item(report, "role.discovery.opencode")["detail"])

    def test_role_discovery_nested_in_crew_agents_fails(self):
        nested = self.fx.root / ".crew/agents/custom/nested.md"
        nested.parent.mkdir(parents=True, exist_ok=True)
        nested.write_text("---\nname: nested\ndescription: x\n---\nbody\n",
                          encoding="utf-8")
        for runtime in ("qoder", "opencode", "claude"):
            item_id = f"role.discovery.{runtime}"
            rc, report = self.fx.doctor_json("--only", item_id)
            self.assertEqual(1, rc, report)
            item = self.fx.item(report, item_id)
            self.assertEqual("fail", item["status"], item)
            self.assertIn("非规范落点", item["detail"])

    def test_role_discovery_qoder_no_cli_dependency_and_legacy_fail(self):
        # 当前格式与历史括号格式均无需 qodercli 探测；失败只看旧残留。
        rc, report = self.fx.doctor_json("--only", "role.discovery.qoder")
        self.assertEqual(0, rc, report)
        self.assertEqual("pass", self.fx.item(report, "role.discovery.qoder")["status"])
        self.fx.stub_cli(
            "qodercli",
            "#!/usr/bin/env python3\nimport sys\nsys.exit(1)\n",
        )
        rc, report = self.fx.doctor_json("--only", "role.discovery.qoder")
        self.assertEqual(0, rc, report)
        legacy = self.fx.root / ".qoder/agents/builder.md"
        legacy.parent.mkdir(parents=True)
        legacy.write_text("---\nname: builder\n---\n# legacy\n", encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "role.discovery.qoder")
        self.assertEqual(1, rc, report)
        item = self.fx.item(report, "role.discovery.qoder")
        self.assertEqual("fail", item["status"])
        self.assertIn("旧 Qoder 角色文件残留", item["detail"])

    def test_role_discovery_qoder_missing_cli_still_passes(self):
        (self.fx.bin / "qodercli").unlink()
        env = self.fx.env()
        env["PATH"] = str(self.fx.bin)
        proc = subprocess.run(
            [sys.executable, str(DOCTOR), "--root", str(self.fx.root),
             "--only", "role.discovery.qoder", "--json"],
            capture_output=True, text=True, env=env,
        )
        self.assertEqual(0, proc.returncode, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual("pass", self.fx.item(report, "role.discovery.qoder")["status"])

    def test_role_runtime_direct_fail_and_dispatcher_exempt(self):
        self.fx.script.write_text(
            "#!/usr/bin/env python3\n# herdr agent start placeholder\n", encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "role.runtime-direct")
        self.assertEqual(0, rc, report)

        doc = self.fx.root / "docs/orchestration/topology.md"
        doc.write_text(doc.read_text(encoding="utf-8") + "\nherdr agent start foo\n",
                       encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "role.runtime-direct")
        self.assertEqual(1, rc, report)
        self.assertIn("agent start", self.fx.item(report, "role.runtime-direct")["detail"])

    def test_role_runtime_direct_flags_agents(self):
        self.fx.write_agents(outside="# AGENTS\n\nherdr agent start foo\n")
        rc, report = self.fx.doctor_json("--only", "role.runtime-direct")
        self.assertEqual(1, rc, report)
        item = self.fx.item(report, "role.runtime-direct")
        self.assertEqual("fail", item["status"], item)
        self.assertIn("AGENTS.md", item["detail"])
        self.assertIn("agent start", item["detail"])

    def test_role_runtime_direct_ignores_unscoped_docs(self):
        for rel, command in (
            ("docs/编排系统.md", "herdr agent start foo"),
            ("docs/某方案/需求0/需求.md", "herdr tab create foo"),
            ("docs/crew/只读示例.md", "herdr agent list"),
        ):
            path = self.fx.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"# 文档\n\n{command}\n", encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "role.runtime-direct")
        self.assertEqual(0, rc, report)
        self.assertEqual("pass", self.fx.item(report, "role.runtime-direct")["status"])

    def test_role_runtime_direct_ignores_third_party_dirs(self):
        for rel in (
            "docs/orchestration/.venv/lib/site-packages/pkg/README.md",
            "docs/crew/node_modules/pkg/README.md",
            "scripts/custom/.venv/tool.py",
        ):
            path = self.fx.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("herdr agent prompt foo\n", encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "role.runtime-direct")
        self.assertEqual(0, rc, report)
        self.assertEqual("pass", self.fx.item(report, "role.runtime-direct")["status"])

    def test_role_runtime_direct_flags_role_file(self):
        path = self.fx.role_path("qoder", "builder")
        path.write_text(path.read_text(encoding="utf-8") + "\nherdr agent close crew-builder\n",
                        encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "role.runtime-direct")
        self.assertEqual(1, rc, report)
        item = self.fx.item(report, "role.runtime-direct")
        self.assertEqual("fail", item["status"], item)
        self.assertIn(".crew/agents/builder.md", item["detail"])

    def test_role_runtime_direct_flags_custom_scripts(self):
        path = self.fx.root / "scripts/custom/ops.sh"
        path.parent.mkdir(parents=True)
        path.write_text("herdr pane split foo\n", encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "role.runtime-direct")
        self.assertEqual(1, rc, report)
        item = self.fx.item(report, "role.runtime-direct")
        self.assertEqual("fail", item["status"], item)
        self.assertIn("scripts/custom/ops.sh", item["detail"])

    def test_upgrade_scripts_warn_then_pass(self):
        rc, report = self.fx.doctor_json("--only", "upgrade.scripts")
        self.assertEqual(0, rc, report)
        self.assertEqual("warn", self.fx.item(report, "upgrade.scripts")["status"])

        backup = self.fx.root / ".crew/runtime/backups/2026-11-09T00:00:00Z"
        backup.mkdir(parents=True)
        write_json(backup / "backup-manifest.json", {
            "backupId": "2026-11-09T00:00:00Z",
            "files": [{"path": "scripts/dispatch.py", "sha256": "0" * 64}],
        })
        rc, report = self.fx.doctor_json("--only", "upgrade.scripts")
        self.assertEqual(0, rc, report)
        self.assertEqual("pass", self.fx.item(report, "upgrade.scripts")["status"])


if __name__ == "__main__":
    unittest.main()
