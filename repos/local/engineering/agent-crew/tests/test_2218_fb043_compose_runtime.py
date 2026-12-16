#!/usr/bin/env python3
"""2.2.18 / FB-043 / T249：dispatch compose/start runtime 解析（单份角色源）。

覆盖：
① 多 runtime 注册表记录：按同 role 最新 `startedAt` 的 runtime 唯一解析；
   JSON 与 human 输出注明 `runtimeResolvedFrom=registry`；
② 跨 runtime 取最新（opencode 记录更晚 → 解析 opencode，反之 qoder）；
③ 无配置/无注册表/注册表无该 role 记录 → 回落默认 qoder（default）；注册表
   损坏/不可读/非 JSON 对象/最新并列 → fail-closed 报错（rc≠0 + 修复指引，不回落
   default qoder）；
④ 显式 `--runtime` 优先且不读注册表（注册表损坏仍按显式 runtime 组合）；
⑤ start 与 compose 同口径，start JSON 带 runtimeResolvedFrom；
⑥ 角色源缺失时 start 拒绝且不调用 herdr；
⑦ 配置 agents.roles/default backend 优先于 registry；
⑧ 三栈配置映射 builder/helm/firstmate。

运行：python3 -m unittest tests/test_2218_fb043_compose_runtime.py -v
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

SKILL_DIR = Path(__file__).resolve().parent.parent
DISPATCH = SKILL_DIR / "scripts" / "dispatch.py"
_spec = _support.spec_from_file_location("dispatch_fb043", DISPATCH)
dispatch_mod = importlib.util.module_from_spec(_spec)
sys.modules["dispatch_fb043"] = dispatch_mod
_spec.loader.exec_module(dispatch_mod)

CORE_CAPS = {
    "helm": ["read", "dispatch"],
    "builder": ["read", "write-code", "run-commands"],
    "firstmate": ["read", "write-docs", "dispatch"],
}
CORE_LIFECYCLE = {"helm": "persistent", "builder": "keep-until",
                  "firstmate": "persistent"}

HERDR_STUB = """#!/usr/bin/env python3
import json, os, sys
with open(os.environ["CREW_TEST_HERDR_LOG"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\\n")
args = sys.argv[1:]
if args[:2] == ["agent", "list"]:
    print(json.dumps({"result": {"agents": []}}))
elif args[:2] == ["pane", "split"]:
    print(json.dumps({"result": {"pane_id": "wX:pNEW"}}))
else:
    print(json.dumps({"result": {"ok": True}}))
"""


class ComposeRuntimeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.skill = self.base / "skill"
        for runtime in ("qoder", "opencode", "claude", "_shared"):
            shutil.copytree(
                SKILL_DIR / "templates/agents" / runtime,
                self.skill / "templates/agents" / runtime,
            )
        refs = self.skill / "references"
        refs.mkdir()
        for name in ("crew-rules.md", "crew-acceptance.md", "plan-discipline.md"):
            (refs / name).write_text(f"# {name}\n", encoding="utf-8")
        (self.skill / "SKILL.md").write_text(
            "---\nname: agent-crew\nversion: 2.2.18\n---\n# skill\n", encoding="utf-8"
        )

        self.root = self.base / "proj"
        self.root.mkdir()
        (self.root / ".planning/portfolio").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.config = {
            "projectId": "proj",
            "projectName": "Probe Project",
            "skillRoot": str(self.skill),
            "skillVersion": "2.2.18",
            "portfolioDir": ".planning/portfolio",
            "roles": {"enabled": list(CORE_CAPS)},
            "captainDecisions": ["合并/推送"],
            "redLines": ["原始数据不全量读取"],
            "hooks": {"gatePolicy": {"appendGates": []}, "customRoles": []},
        }
        self.write_config()
        self.write_role("builder")

        self.bin = self.base / "bin"
        self.bin.mkdir()
        stub = self.bin / "herdr"
        stub.write_text(HERDR_STUB, encoding="utf-8")
        stub.chmod(0o755)
        self.herdr_log = self.base / "herdr.log"

    # ---------- fixture ----------

    def write_config(self) -> None:
        path = self.root / ".crew/orchestration.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.config, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")

    def role_path(self, role_id: str) -> Path:
        return self.root / ".crew/agents" / f"{role_id}.md"

    def write_role(self, role_id: str) -> Path:
        path = self.role_path(role_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = {
            "id": role_id,
            "extends": f"skill:{role_id}",
            "managed": False,
            "capabilities": CORE_CAPS[role_id],
            "gates": [],
            "lifecycle": CORE_LIFECYCLE[role_id],
            "prompt": f".crew/agents/{role_id}.md",
        }
        path.write_text(
            "---\n"
            f"name: {role_id}\n"
            f"description: project {role_id} overlay\n"
            "---\n"
            + "<!-- crew-role\n" + json.dumps(descriptor, ensure_ascii=False) + "\n-->\n"
            + f"# {role_id.capitalize()}\n## 项目约定\nPROJECT_ONLY_MARKER\n",
            encoding="utf-8",
        )
        return path

    def write_registry(self, records: dict) -> Path:
        path = dispatch_mod.registry_path(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
        return path

    def write_corrupt_registry(self) -> Path:
        path = dispatch_mod.registry_path(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")
        return path

    def env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["PATH"] = str(self.bin) + os.pathsep + env.get("PATH", "")
        env["CREW_TEST_HERDR_LOG"] = str(self.herdr_log)
        return env

    def run_dispatch(self, *args: str) -> subprocess.CompletedProcess:
        if args and args[0] == "start" and "--task-kind" not in args:
            args = (*args, "--task-kind", "feature")  # T237
        return subprocess.run(
            [*_support.script_argv(DISPATCH), "--root", str(self.root), *args],
            capture_output=True, text=True, env=self.env(), cwd=str(self.root),
        )

    def compose(self, role: str = "builder", *extra: str) -> tuple[int, dict, str]:
        proc = self.run_dispatch("compose", "--role", role, *extra, "--json")
        try:
            report = json.loads(proc.stdout)
        except ValueError:
            self.fail(f"compose stdout 非 JSON：rc={proc.returncode}\n"
                      f"stdout={proc.stdout}\nstderr={proc.stderr}")
        return proc.returncode, report, proc.stdout

    def herdr_calls(self) -> list[list[str]]:
        if not self.herdr_log.exists():
            return []
        return [json.loads(line) for line in
                self.herdr_log.read_text(encoding="utf-8").splitlines() if line.strip()]

    # ---------- ① ② 注册表唯一解析 / 取最新 ----------

    def test_dual_runtime_resolves_latest_registry_runtime(self):
        self.write_registry({
            "proj-builder-q": {
                "role": "builder", "runtime": "qoder",
                "startedAt": "2026-11-10T00:00:00Z",
            },
            "proj-builder-o": {
                "role": "builder", "runtime": "opencode",
                "startedAt": "2026-11-11T00:00:00Z",
            },
        })
        rc, report, _ = self.compose("builder")
        self.assertEqual(0, rc, report)
        self.assertEqual("opencode", report["runtime"])
        self.assertEqual("registry", report["runtimeResolvedFrom"])

    def test_dual_runtime_latest_wins_in_either_direction(self):
        self.write_registry({
            "proj-builder-o": {
                "role": "builder", "runtime": "opencode",
                "startedAt": "2026-11-10T00:00:00Z",
            },
            "proj-builder-q": {
                "role": "builder", "runtime": "qoder",
                "startedAt": "2026-11-11T00:00:00Z",
            },
        })
        rc, report, _ = self.compose("builder")
        self.assertEqual(0, rc, report)
        self.assertEqual("qoder", report["runtime"])
        self.assertEqual("registry", report["runtimeResolvedFrom"])

    def test_dual_runtime_human_output_notes_resolution_source(self):
        self.write_registry({
            "proj-builder-q": {
                "role": "builder", "runtime": "qoder",
                "startedAt": "2026-11-11T00:00:00Z",
            },
        })
        proc = self.run_dispatch("compose", "--role", "builder")
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertIn("registry", proc.stdout)

    # ---------- ③ 无依据回落 / 注册表异常 fail-closed ----------

    def test_no_config_or_registry_defaults_to_qoder(self):
        rc, report, _ = self.compose("builder")
        self.assertEqual(0, rc, report)
        self.assertEqual("qoder", report["runtime"])
        self.assertEqual("default", report["runtimeResolvedFrom"])
        self.assertFalse(dispatch_mod.registry_path(self.root).exists())

    def test_registry_without_role_records_uses_default(self):
        self.write_registry({
            "proj-helm": {
                "role": "helm", "runtime": "qoder",
                "startedAt": "2026-11-11T00:00:00Z",
            },
        })
        resolution = dispatch_mod.registry_runtime_resolution(self.root, "builder")
        self.assertIn("无 role=builder", resolution["error"])
        self.assertEqual("no_records", resolution["errorKind"])
        rc, report, _ = self.compose("builder")
        self.assertEqual(0, rc, report)
        self.assertEqual("qoder", report["runtime"])
        self.assertEqual("default", report["runtimeResolvedFrom"])

    def test_corrupt_registry_fails_closed_with_repair_guidance(self):
        path = self.write_corrupt_registry()
        resolution = dispatch_mod.registry_runtime_resolution(self.root, "builder")
        self.assertEqual("corrupt", resolution["errorKind"])
        self.assertIn("注册表不可读/损坏", resolution["error"])
        self.assertIn(str(path), resolution["error"])
        self.assertIn("crew doctor --only registry.runtime", resolution["error"])
        self.assertIn("--runtime", resolution["error"])
        rc, report, _ = self.compose("builder")
        self.assertEqual(1, rc, report)
        message = "\n".join(report["errors"])
        self.assertIn("注册表不可读/损坏", message)
        self.assertIn(str(path), message)
        self.assertIn("crew doctor --only registry.runtime", message)
        self.assertIsNone(report["runtime"])
        self.assertIsNone(report["runtimeResolvedFrom"])

    def test_unreadable_registry_fails_closed(self):
        path = self.write_registry({
            "proj-builder-q": {
                "role": "builder", "runtime": "qoder",
                "startedAt": "2026-11-11T00:00:00Z",
            },
        })
        path.chmod(0o000)
        self.addCleanup(path.chmod, 0o644)
        resolution = dispatch_mod.registry_runtime_resolution(self.root, "builder")
        self.assertEqual("corrupt", resolution["errorKind"])
        self.assertIn("注册表不可读/损坏", resolution["error"])
        self.assertIn(str(path), resolution["error"])
        rc, report, _ = self.compose("builder")
        self.assertEqual(1, rc, report)
        message = "\n".join(report["errors"])
        self.assertIn("注册表不可读/损坏", message)
        self.assertIn(str(path), message)
        self.assertIsNone(report["runtime"])

    def test_registry_non_object_json_fails_closed(self):
        path = self.write_registry([])
        resolution = dispatch_mod.registry_runtime_resolution(self.root, "builder")
        self.assertEqual("corrupt", resolution["errorKind"])
        self.assertIn("顶层必须是 JSON 对象", resolution["error"])
        rc, report, _ = self.compose("builder")
        self.assertEqual(1, rc, report)
        message = "\n".join(report["errors"])
        self.assertIn(str(path), message)
        self.assertIn("顶层必须是 JSON 对象", message)
        self.assertIsNone(report["runtime"])

    def test_conflicting_latest_records_fails_closed_no_silent_pick(self):
        self.write_registry({
            "proj-builder-q": {
                "role": "builder", "runtime": "qoder",
                "startedAt": "2026-11-11T00:00:00Z",
            },
            "proj-builder-o": {
                "role": "builder", "runtime": "opencode",
                "startedAt": "2026-11-11T00:00:00Z",
            },
        })
        resolution = dispatch_mod.registry_runtime_resolution(self.root, "builder")
        self.assertEqual("ambiguous", resolution["errorKind"])
        self.assertIn("并列", resolution["error"])
        self.assertIn("歧义", resolution["error"])
        self.assertIn("proj-builder-q", resolution["error"])
        self.assertIn("proj-builder-o", resolution["error"])
        rc, report, _ = self.compose("builder")
        self.assertEqual(1, rc, report)
        message = "\n".join(report["errors"])
        self.assertIn("并列", message)
        self.assertIn("歧义", message)
        self.assertIn("crew doctor --only registry.runtime", message)
        self.assertIsNone(report["runtime"])
        self.assertIsNone(report["runtimeResolvedFrom"])
        # 显式 --runtime 优先且不读注册表，不被 registry 异常覆盖
        rc2, report2, _ = self.compose("builder", "--runtime", "opencode")
        self.assertEqual(0, rc2, report2)
        self.assertEqual("opencode", report2["runtime"])
        self.assertEqual("flag", report2["runtimeResolvedFrom"])

    # ---------- ④ 显式优先 ----------

    def test_explicit_runtime_takes_precedence_and_skips_registry(self):
        self.write_corrupt_registry()
        rc, report, _ = self.compose("builder", "--runtime", "qoder")
        self.assertEqual(0, rc, report)
        self.assertEqual("qoder", report["runtime"])
        self.assertEqual("flag", report["runtimeResolvedFrom"])

    # ---------- ⑤ ⑥ start 同口径 ----------

    def test_start_uses_same_resolution_and_reports_source(self):
        self.write_registry({
            "proj-builder-q": {
                "role": "builder", "runtime": "qoder",
                "startedAt": "2026-11-11T00:00:00Z",
            },
            "proj-builder-o": {
                "role": "builder", "runtime": "opencode",
                "startedAt": "2026-11-10T00:00:00Z",
            },
        })
        _, compose_report, _ = self.compose("builder")
        proc = self.run_dispatch("start", "--role", "builder", "--pane", "wX:p1", "--json")
        self.assertEqual(0, proc.returncode, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(compose_report["runtime"], payload["runtime"])
        self.assertEqual("qoder", payload["runtime"])
        self.assertEqual("registry", payload["runtimeResolvedFrom"])
        starts = [c for c in self.herdr_calls() if c[:2] == ["agent", "start"]]
        self.assertEqual(1, len(starts), starts)
        self.assertIn("qodercli", starts[0])

    def test_start_missing_role_file_rejects_before_herdr(self):
        self.role_path("builder").unlink()
        proc = self.run_dispatch("start", "--role", "builder", "--pane", "wX:p1", "--json")
        self.assertEqual(1, proc.returncode)
        payload = json.loads(proc.stdout)
        self.assertTrue(payload["errors"], payload)
        self.assertIn(".crew/agents/builder.md", "\n".join(payload["errors"]))
        self.assertEqual([], [c for c in self.herdr_calls() if c != ["agent", "list"]],
                    "除容量门只读 agent list（07B）外不得有 herdr 调用")

    def test_start_corrupt_registry_fails_closed_before_herdr_start(self):
        path = self.write_corrupt_registry()
        proc = self.run_dispatch("start", "--role", "builder", "--pane", "wX:p1", "--json")
        self.assertEqual(1, proc.returncode, proc.stderr)
        payload = json.loads(proc.stdout)
        message = "\n".join(payload.get("errors") or [])
        self.assertIn("注册表不可读/损坏", message)
        self.assertIn(str(path), message)
        self.assertIn("crew doctor --only registry.runtime", message)
        self.assertIsNone(payload.get("runtime"))
        self.assertEqual(
            [], [c for c in self.herdr_calls() if c[:2] == ["agent", "start"]],
            "registry 损坏时 start 必须 fail-closed，不投递、不回落 qoder")

    # ---------- ⑦ S0：配置 backend 优先于 registry ----------

    def set_agents(self, roles: dict | None = None,
                   default: str | None = None) -> None:
        agents = dict(self.config.get("agents") or {})
        if roles is not None:
            agents["roles"] = roles
        if default is not None:
            agents["default"] = {"backend": default}
        self.config["agents"] = agents
        self.write_config()

    def test_config_role_backend_beats_newer_registry(self):
        self.set_agents(roles={"builder": {"backend": "claude"}})
        self.write_registry({
            "proj-builder-o": {
                "role": "builder", "runtime": "opencode",
                "startedAt": "2026-11-12T00:00:00Z",
            },
        })
        rc, report, _ = self.compose("builder")
        self.assertEqual(0, rc, report)
        self.assertEqual("claude", report["runtime"])
        self.assertEqual("config:roles.builder", report["runtimeResolvedFrom"])

    def test_config_default_backend_used_when_role_unset(self):
        self.set_agents(default="opencode")
        self.write_registry({
            "proj-builder-q": {
                "role": "builder", "runtime": "qoder",
                "startedAt": "2026-11-12T00:00:00Z",
            },
        })
        rc, report, _ = self.compose("builder")
        self.assertEqual(0, rc, report)
        self.assertEqual("opencode", report["runtime"])
        self.assertEqual("config:default", report["runtimeResolvedFrom"])

    def test_config_backend_missing_role_file_gives_layout_guidance(self):
        self.role_path("builder").unlink()
        self.set_agents(roles={"builder": {"backend": "claude"}})
        rc, report, _ = self.compose("builder")
        self.assertEqual(1, rc)
        message = "\n".join(report["errors"])
        self.assertIn(".crew/agents/builder.md", message)
        self.assertIn("crew init --yes", message)

    def test_explicit_runtime_beats_config_backend(self):
        self.set_agents(roles={"builder": {"backend": "claude"}})
        rc, report, _ = self.compose("builder", "--runtime", "opencode")
        self.assertEqual(0, rc, report)
        self.assertEqual("opencode", report["runtime"])
        self.assertEqual("flag", report["runtimeResolvedFrom"])

    def test_invalid_backend_falls_through_to_registry(self):
        self.set_agents(roles={"builder": {"backend": "rust"}})
        self.write_registry({
            "proj-builder-q": {
                "role": "builder", "runtime": "qoder",
                "startedAt": "2026-11-12T00:00:00Z",
            },
        })
        rc, report, _ = self.compose("builder")
        self.assertEqual(0, rc, report)
        self.assertEqual("qoder", report["runtime"])
        self.assertEqual("registry", report["runtimeResolvedFrom"])

    def test_three_stack_config_maps_builder_helm_firstmate(self):
        for role in ("helm", "firstmate"):
            self.write_role(role)
        self.set_agents(roles={
            "builder": {"backend": "claude"},
            "helm": {"backend": "qoder"},
            "firstmate": {"backend": "qoder"},
        })
        for role, expected in (("builder", "claude"), ("helm", "qoder"),
                               ("firstmate", "qoder")):
            with self.subTest(role=role):
                rc, report, _ = self.compose(role)
                self.assertEqual(0, rc, report)
                self.assertEqual(expected, report["runtime"])
                self.assertEqual(f"config:roles.{role}",
                                 report["runtimeResolvedFrom"])


if __name__ == "__main__":
    unittest.main()
