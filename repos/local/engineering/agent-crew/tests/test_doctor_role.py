#!/usr/bin/env python3
"""doctor 角色检查（S9-02/S9-16 B/D/G3/S9-17 A）：frontmatter/descriptor/inherit/compose/gates/delivery/names。"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import _support  # noqa: E402
from doctor_fixtures import INIT, ProjectFixture, strip_role_meta

_SCRIPTS = Path(__file__).resolve().parent.parent
_spec = _support.spec_from_file_location("doctor_under_test", _SCRIPTS / "doctor.py")
doctor_mod = importlib.util.module_from_spec(_spec)
sys.modules["doctor_under_test"] = doctor_mod
_spec.loader.exec_module(doctor_mod)


def inject_frontmatter(path: Path, extra: str) -> None:
    text = path.read_text(encoding="utf-8")
    parts = text.split("---\n", 2)
    assert len(parts) == 3, "fixture frontmatter 缺失"
    path.write_text("---\n" + parts[1] + extra + "---\n" + parts[2], encoding="utf-8")


class DoctorRoleTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fx = ProjectFixture(Path(self._tmp.name))

    def test_role_frontmatter_legal_pass(self):
        rc, report = self.fx.doctor_json("--only", "role.frontmatter")
        self.assertEqual(0, rc, report)
        self.assertEqual("pass", self.fx.item(report, "role.frontmatter")["status"])

    def test_role_frontmatter_permission_fields_fail(self):
        path = self.fx.role_path("qoder", "reviewer")
        original = path.read_text(encoding="utf-8")
        for field in ("permission:\n  edit: allow\n", "tools:\n  write: true\n",
                      "disallowedTools: [Write, Edit]\n"):
            with self.subTest(field=field.split(":")[0]):
                path.write_text(original, encoding="utf-8")
                inject_frontmatter(path, field)
                rc, report = self.fx.doctor_json("--only", "role.frontmatter")
                self.assertEqual(1, rc, report)
                item = self.fx.item(report, "role.frontmatter")
                self.assertEqual("fail", item["status"])
                self.assertIn(field.split(":")[0], item["detail"])

    def test_role_compose_legal_pass(self):
        rc, report = self.fx.doctor_json("--only", "role.compose")
        self.assertEqual(0, rc, report)
        self.assertEqual("pass", self.fx.item(report, "role.compose")["status"])

    def test_role_compose_helm_firstmate_require_monitor_disabled(self):
        class FakeOutcome:
            ok = True
            errors: list[str] = []
            report = {
                "unresolvedTokens": [], "residualSkillRootTokens": [],
                "protectedHeadingConflicts": [], "basePointersPresent": True,
                "composedSha256": "x" * 64,
            }
            base_frontmatter = {"fields": {"disallowedTools": "[SendMessage]"}}

        doctor = doctor_mod.Doctor(self.fx.root, "dev", False)
        with mock.patch.object(doctor_mod.dispatch_lib, "build_compose",
                               return_value=FakeOutcome()):
            result = doctor.check_role_compose()
        self.assertEqual("fail", result.status)
        self.assertIn("Monitor", result.detail)

    def test_role_compose_protected_heading_fail(self):
        path = self.fx.role_path("qoder", "builder")
        path.write_text(path.read_text(encoding="utf-8") + "\n## 引用\n项目重写引用。\n",
                        encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "role.compose")
        self.assertEqual(1, rc, report)
        item = self.fx.item(report, "role.compose")
        self.assertEqual("fail", item["status"])
        self.assertIn("引用", item["detail"])

    def test_role_compose_unresolved_tokens_fail(self):
        self.fx.write_role(
            "qoder", "builder",
            body="# Builder\n## 项目补充\n{{unknown_token}}\n",
        )
        rc, report = self.fx.doctor_json("--only", "role.compose")
        self.assertEqual(1, rc, report)
        self.assertIn("unknown_token", self.fx.item(report, "role.compose")["detail"])

    def test_role_compose_residual_skill_root_token_fails(self):
        class FakeOutcome:
            ok = True
            errors: list[str] = []
            report = {
                "unresolvedTokens": [], "residualSkillRootTokens": ["{{skill_root}}"],
                "protectedHeadingConflicts": [], "basePointersPresent": True,
                "composedSha256": "x" * 64,
            }

        doctor = doctor_mod.Doctor(self.fx.root, "dev", False)
        with mock.patch.object(doctor_mod.dispatch_lib, "build_compose",
                               return_value=FakeOutcome()):
            result = doctor.check_role_compose()
        self.assertEqual("fail", result.status)
        self.assertIn("residualSkillRootTokens", result.detail)

    def test_role_compose_base_pointer_missing_fail(self):
        base = self.fx.skill / "templates/agents/_shared/builder.body.md"
        text = base.read_text(encoding="utf-8")
        start = text.index("## 引用")
        end = text.index("## 职责边界")
        base.write_text(text[:start] + text[end:], encoding="utf-8")
        rc, report = self.fx.doctor_json("--only", "role.compose")
        self.assertEqual(1, rc, report)
        self.assertIn("规则指针", self.fx.item(report, "role.compose")["detail"])

    def test_role_gates_append_ok_core_gate_and_dispatch_cap_fail(self):
        self.fx.config["hooks"]["gatePolicy"]["appendGates"] = [
            {"id": "data-review", "description": "数据复核", "approver": "Captain"}
        ]
        self.fx.write_config()
        self.fx.write_role("qoder", "builder", gates=["data-review"])
        rc, report = self.fx.doctor_json("--only", "role.gates")
        self.assertEqual(0, rc, report)

        self.fx.write_role("qoder", "builder", gates=["three-human-gates"])
        rc, report = self.fx.doctor_json("--only", "role.gates")
        self.assertEqual(1, rc, report)
        self.assertIn("核心 gate", self.fx.item(report, "role.gates")["detail"])

        self.fx.write_role(
            "qoder", "process-auditor", base="reviewer", custom=True,
            capabilities=["read", "report", "dispatch"],
        )
        rc, report = self.fx.doctor_json("--only", "role.gates")
        self.assertEqual(1, rc, report)
        self.assertIn("dispatch", self.fx.item(report, "role.gates")["detail"])

    def test_role_names_single_source_unique_pass(self):
        # T249：单份角色源按文件名唯一；自定义角色用独立 id 时合法。
        self.fx.write_role("qoder", "process-auditor", base="reviewer", custom=True)
        rc, report = self.fx.doctor_json("--only", "role.names")
        self.assertEqual(0, rc, report)
        self.assertEqual("pass", self.fx.item(report, "role.names")["status"])

    def test_managed_false_overlay_drift_is_aggregated_not_noise(self):
        """S5：managed:false 覆盖层项目编辑是预期，roleStubs/role.inherit 合并为摘要。"""
        rel = self.fx.role_path("qoder", "builder").relative_to(self.fx.root).as_posix()
        manifest = self.fx.manifest()
        manifest["roleStubs"] = [
            {"path": rel, "managed": False, "sha256": "deadbeef"}]
        self.fx.write_manifest(manifest)
        for item_id in ("manifest.roleStubs", "role.inherit"):
            rc, report = self.fx.doctor_json("--only", item_id)
            with self.subTest(item_id=item_id):
                self.assertEqual(0, rc, report)
                item = self.fx.item(report, item_id)
                self.assertEqual("pass", item["status"], item)
                self.assertIn("managed:false", item["detail"])

    @staticmethod
    def _now_ts() -> str:
        return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    def test_role_delivery_skip_pass_and_fail(self):
        rc, report = self.fx.doctor_json("--only", "role.delivery")
        self.assertEqual(0, rc, report)
        self.assertEqual("skip", self.fx.item(report, "role.delivery")["status"])

        _, compose = self.fx.compose("builder", "qoder")
        row = {
            "ts": self._now_ts(), "action": "start", "role": "builder",
            "runtime": "qoder", "agent": "proj-builder", "delivery": "inline-role",
            "baseRef": "2.1.0:templates/agents/_shared/builder.body.md",
            "composedSha256": compose["composedSha256"],
            "roleFile": ".crew/agents/builder.md",
            "composedPath": ".crew/agents/builder.md",
        }
        self.fx.write_agent_log([row])
        rc, report = self.fx.doctor_json("--only", "role.delivery")
        self.assertEqual(0, rc, report)
        self.assertEqual("pass", self.fx.item(report, "role.delivery")["status"])

        bad = dict(row, composedSha256="0" * 64)
        self.fx.write_agent_log([bad])
        rc, report = self.fx.doctor_json("--only", "role.delivery")
        self.assertEqual(1, rc, report)
        self.assertIn("composedSha256", self.fx.item(report, "role.delivery")["detail"])

        self.fx.write_agent_log([row])
        outside = dict(row, roleFile="/tmp/not-crew-role.md",
                       composedPath="/tmp/not-crew-role.md")
        self.fx.write_agent_log([outside])
        rc, report = self.fx.doctor_json("--only", "role.delivery")
        self.assertEqual(1, rc, report)
        self.assertIn("位置非法", self.fx.item(report, "role.delivery")["detail"])

    def test_role_delivery_single_role_pointer_pass_and_missing_fail(self):
        _, compose = self.fx.compose("builder", "claude")
        row = {
            "ts": self._now_ts(), "action": "start", "role": "builder",
            "runtime": "claude", "agent": "proj-builder", "delivery": "single-role",
            "baseRef": "2.1.0:templates/agents/_shared/builder.body.md",
            "composedSha256": compose["composedSha256"],
            "roleFile": ".crew/agents/builder.md",
            "composedPath": ".crew/agents/builder.md",
        }
        self.fx.write_agent_log([row])
        rc, report = self.fx.doctor_json("--only", "role.delivery")
        self.assertEqual(0, rc, report)
        self.assertEqual("pass", self.fx.item(report, "role.delivery")["status"])

        (self.fx.root / ".crew/agents/builder.md").unlink()
        rc, report = self.fx.doctor_json("--only", "role.delivery")
        self.assertEqual(1, rc, report)
        self.assertIn("角色文件不存在", self.fx.item(report, "role.delivery")["detail"])

    def test_role_delivery_crew_agents_path_legal(self):
        """T249：单份角色源 `.crew/agents/<role>.md` 入 role.delivery 白名单。"""
        for runtime, delivery in (
                ("qoder", "inline-role"),
                ("opencode", "single-role"),
                ("claude", "single-role")):
            with self.subTest(runtime=runtime):
                self.fx.write_role(runtime, "builder")
                _, compose = self.fx.compose("builder", runtime)
                row = {
                    "ts": self._now_ts(), "action": "start",
                    "role": "builder", "runtime": runtime,
                    "agent": "proj-builder", "delivery": delivery,
                    "baseRef": f"2.2.0:templates/agents/{runtime}/builder.md",
                    "composedSha256": compose["composedSha256"],
                    "roleFile": ".crew/agents/builder.md",
                    "composedPath": ".crew/agents/builder.md",
                }
                self.fx.write_agent_log([row])
                rc, report = self.fx.doctor_json("--only", "role.delivery")
                self.assertEqual(0, rc, report)
                self.assertEqual(
                    "pass", self.fx.item(report, "role.delivery")["status"])

    def test_s9_02_three_group_migration(self):
        legacy_bodies = {
            "qoder/reviewer": "# Reviewer\n\n## 项目职责\n\n- 逐行核对评审意见并给出阻断/建议。\n- 正文保持 legacy 原样，不抽取。\n",
            "qoder/process-auditor": "# Process Auditor\n\n## 项目职责\n\n- 逐行核对评审意见并给出阻断/建议。\n- 正文保持 legacy 原样，不抽取。\n",
            "opencode/firstmate": "# First Mate（大副）\n\n## 项目职责\n\n- 逐行核对评审意见并给出阻断/建议。\n- 正文保持 legacy 原样，不抽取。\n",
        }
        self.fx.config["hooks"]["customRoles"] = [
            {"id": "process-auditor", "enabled": True}
        ]
        self.fx.config["roles"]["enabled"].append("process-auditor")
        self.fx.write_config()
        paths = {}
        for key, body in legacy_bodies.items():
            runtime, role_id = key.split("/")
            custom = role_id == "process-auditor"
            base = "reviewer" if role_id == "process-auditor" else role_id
            path = self.fx.write_role(runtime, role_id, base=base, custom=custom, body=body)
            legacy = path.read_text(encoding="utf-8")
            paths[key] = (path, legacy, body)
        for key, (path, legacy, body) in paths.items():
            self.assertEqual(body.strip(), strip_role_meta(legacy).strip(), key)
            for item_id in ("role.frontmatter", "role.inherit", "role.compose", "role.gates"):
                rc, report = self.fx.doctor_json("--only", item_id)
                self.assertEqual(0, rc, (key, item_id, report))
        hashes = {key: path.read_bytes() for key, (path, _, _) in paths.items()}
        proc = self.fx.run(INIT, "--check")
        self.assertIn(proc.returncode, (0, 1, 2), proc.stderr)
        for key, (path, _, _) in paths.items():
            self.assertEqual(hashes[key], path.read_bytes(), key)


if __name__ == "__main__":
    unittest.main()
