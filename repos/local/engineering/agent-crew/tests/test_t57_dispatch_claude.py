#!/usr/bin/env python3
"""2.2.27 / T57：dispatch claude runtime 三栈一等公民（切片 A）。

覆盖（评估报告 §3 表 1 + §4 R7）：
① compose 显式 `--runtime claude`：单栈 claude 项目解析成功（single-runtime）；
② locate_role 默认三元枚举（qoder/opencode/claude）；
③ registry_runtime_resolution 三元化：runtime=claude 记录可解析；
④ R7 backwards：旧过渡记录 runtime=qoder + actualRuntime=claude → 读作 claude；
⑤ 并列拒绝语义保持（claude 与 qoder 最新并列 → 拒绝）；
⑥ role_file_path claude 分支：core `.claude/agents/<role>.md`、custom
   `.claude/agents/custom-<role>.md`；
⑦ PROJECT_FRONTMATTER_FIELDS["claude"]={name,description}；非法字段拒绝；
⑧ discover_roles 发现 .claude/agents 条目；
⑨ deliver_claude：herdr `--kind claude` + 最小首注入（身份 + `crew read role` 入口；
   工单随后续消息投递）；model 透传 `-- --model <model>`；
⑩ start --runtime claude：registry 记录 runtime=claude 且不再写 actualRuntime 双轨；
⑪ permission-mode 归一化（bypass_permissions → bypassPermissions）；
⑫ 组合产物守卫：`.claude/agents/crew-<role>.md` 缺失/过期 → 拒绝且不触 herdr。

运行：python3 -m unittest scripts.tests.test_t57_dispatch_claude -v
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
_spec = _support.spec_from_file_location("dispatch_t57", DISPATCH)
dispatch_mod = importlib.util.module_from_spec(_spec)
sys.modules["dispatch_t57"] = dispatch_mod
_spec.loader.exec_module(dispatch_mod)

CORE_CAPS = {
    "helm": ["read", "dispatch"],
    "builder": ["read", "write-code", "run-commands"],
}
CORE_LIFECYCLE = {"helm": "persistent", "builder": "keep-until"}

HERDR_STUB = """#!/usr/bin/env python3
import json, os, sys
with open(os.environ["CREW_TEST_HERDR_LOG"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\\n")
args = sys.argv[1:]
READY = os.environ.get("CREW_TEST_AGENT_READY") == "1"
if args[:2] == ["agent", "list"]:
    started = False
    try:
        with open(os.environ["CREW_TEST_HERDR_LOG"], encoding="utf-8") as fh:
            started = any(json.loads(line)[:2] == ["agent", "start"]
                          for line in fh if line.strip())
    except OSError:
        pass
    agents = ([{"name": "proj-builder", "pane_id": "wX:pNEW",
                "agent_status": "idle", "interactive_ready": True}]
              if READY and started else [])
    print(json.dumps({"result": {"agents": agents}}))
elif args[:2] == ["pane", "list"] and READY:
    print(json.dumps({"result": {"panes": [
        {"pane_id": "wX:pNEW", "focused": False}]}}))
elif args[:2] == ["pane", "split"]:
    print(json.dumps({"result": {"pane_id": "wX:pNEW"}}))
elif args[:2] == ["pane", "read"]:
    print("user@host:~$ ")
else:
    print(json.dumps({"result": {"ok": True}}))
"""


class DispatchClaudeHarness(unittest.TestCase):
    """T57 claude 启动夹具（无测试方法，供 T137 等用例复用）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.skill = self.base / "skill"
        shutil.copytree(
            SKILL_DIR / "templates/agents/_shared",
            self.skill / "templates/agents/_shared")
        refs = self.skill / "references"
        refs.mkdir(exist_ok=True)
        for name in ("crew-rules.md", "crew-acceptance.md"):
            (refs / name).write_text(f"# {name}\n", encoding="utf-8")
        (self.skill / "SKILL.md").write_text(
            "---\nname: agent-crew\nversion: 2.2.27\n---\n# skill\n", encoding="utf-8"
        )

        self.root = self.base / "proj"
        self.root.mkdir()
        (self.root / ".planning/portfolio").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.config = {
            "projectId": "proj",
            "projectName": "Probe Project",
            "skillRoot": str(self.skill),
            "skillVersion": "2.2.27",
            "portfolioDir": ".planning/portfolio",
            "roles": {"enabled": list(CORE_CAPS)},
            "hooks": {"gatePolicy": {"appendGates": []}, "customRoles": []},
        }
        self.write_config()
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

    def role_path(self, runtime: str, role_id: str, custom: bool = False) -> Path:
        return dispatch_mod.role_file_path(self.root, runtime, role_id, custom)

    def write_role(self, runtime: str, role_id: str) -> Path:
        path = self.role_path(runtime, role_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = {
            "id": role_id,
            "extends": f"skill:{role_id}",
            "managed": False,
            "capabilities": CORE_CAPS[role_id],
            "gates": [],
            "lifecycle": CORE_LIFECYCLE[role_id],
            "prompt": path.relative_to(self.root).as_posix(),
        }
        frontmatter = f"name: {role_id}\ndescription: project {role_id} overlay"
        path.write_text(
            "---\n" + frontmatter + "\n---\n"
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

    def env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["PATH"] = str(self.bin) + os.pathsep + env.get("PATH", "")
        env["CREW_TEST_HERDR_LOG"] = str(self.herdr_log)
        # P0/FB-032：默认不等待就绪（旧用例聚焦队列语义）；就绪用例显式置位。
        env["CREW_START_MESSAGE_READY_TIMEOUT"] = "0"
        if getattr(self, "agent_ready", False):
            env["CREW_TEST_AGENT_READY"] = "1"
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

    # ---------- ① ② 显式 --runtime claude / 默认三元 ----------

class DispatchClaudeTest(DispatchClaudeHarness):
    """T57 切片 A：dispatch claude 三栈。"""

    def test_compose_explicit_claude_runtime_single_stack(self):
        self.write_role("claude", "builder")
        rc, report, _ = self.compose("builder", "--runtime", "claude")
        self.assertEqual(0, rc, report)
        self.assertEqual("claude", report["runtime"])
        self.assertEqual("flag", report["runtimeResolvedFrom"])

    def test_locate_role_resolves_from_config_single_role_path(self):
        self.write_role("claude", "builder")
        self.config["agents"] = {"default": {"backend": "claude", "model": ""}}
        self.write_config()
        resolved = dispatch_mod.locate_role(self.root, "builder", None)
        self.assertEqual("claude", resolved[0])
        self.assertFalse(resolved[1])
        self.assertEqual(self.root / ".crew/agents/builder.md", resolved[2])
        self.assertEqual("config:default", resolved[3])

    def test_role_file_path_single_source_ignores_runtime_and_custom(self):
        for runtime in ("qoder", "opencode", "claude"):
            with self.subTest(runtime=runtime):
                self.assertEqual(
                    self.root / ".crew/agents/builder.md",
                    dispatch_mod.role_file_path(self.root, runtime, "builder", False))
                self.assertEqual(
                    self.root / ".crew/agents/acme.md",
                    dispatch_mod.role_file_path(self.root, runtime, "acme", True))

    # ---------- ③ ④ ⑤ registry 解析 / backwards / 并列 ----------

    def test_registry_runtime_claude_resolves(self):
        self.write_role("qoder", "builder")
        self.write_role("claude", "builder")
        self.write_registry({
            "proj-builder-c": {
                "role": "builder", "runtime": "claude",
                "startedAt": "2026-11-13T07:00:00Z",
            },
            "proj-builder-q": {
                "role": "builder", "runtime": "qoder",
                "startedAt": "2026-11-12T00:00:00Z",
            },
        })
        rc, report, _ = self.compose("builder")
        self.assertEqual(0, rc, report)
        self.assertEqual("claude", report["runtime"])
        self.assertEqual("registry", report["runtimeResolvedFrom"])

    def test_legacy_transition_record_reads_as_claude(self):
        """R7：旧过渡记录 runtime=qoder+actualRuntime=claude 在新版语义下读作 claude。"""
        self.write_role("qoder", "builder")
        self.write_role("opencode", "builder")
        self.write_role("claude", "builder")
        self.write_registry({
            "proj-builder-9": {
                "role": "builder", "runtime": "qoder", "actualRuntime": "claude",
                "startedAt": "2026-11-13T07:09:16Z",
            },
        })
        rc, report, _ = self.compose("builder")
        self.assertEqual(0, rc, report)
        self.assertEqual("claude", report["runtime"])
        self.assertEqual("registry", report["runtimeResolvedFrom"])

    def test_missing_single_role_file_fails_with_layout_guidance(self):
        """T249：解析 runtime 仍要求 `.crew/agents/<role>.md` 单份真源，缺失即干净拒绝。"""
        legacy = self.root / ".qoder/agents/crew/builder.md"
        legacy.parent.mkdir(parents=True)
        legacy.write_text("x", encoding="utf-8")
        self.write_registry({
            "proj-builder-9": {
                "role": "builder", "runtime": "qoder", "actualRuntime": "claude",
                "startedAt": "2026-11-13T07:09:16Z",
            },
        })
        rc, report, _ = self.compose("builder")
        self.assertEqual(1, rc)
        message = "\n".join(report["errors"])
        self.assertIn(".crew/agents/builder.md", message)
        self.assertIn("角色文件不存在", message)
        self.assertIn(".qoder/agents/crew/builder.md", message)

    def test_conflicting_claude_and_qoder_latest_fails_closed(self):
        """T254：registry 并列 fail-closed 报错并可修复，不回落默认后端 qoder。"""
        self.write_role("claude", "builder")
        self.write_registry({
            "proj-builder-c": {
                "role": "builder", "runtime": "claude",
                "startedAt": "2026-11-13T07:00:00Z",
            },
            "proj-builder-q": {
                "role": "builder", "runtime": "qoder",
                "startedAt": "2026-11-13T07:00:00Z",
            },
        })
        resolution = dispatch_mod.registry_runtime_resolution(self.root, "builder")
        self.assertEqual("ambiguous", resolution["errorKind"])
        self.assertIn("并列", resolution["error"])
        self.assertIn("crew doctor --only registry.runtime", resolution["error"])
        rc, report, _ = self.compose("builder")
        self.assertEqual(1, rc, report)
        message = "\n".join(report["errors"])
        self.assertIn("并列", message)
        self.assertIn("crew doctor --only registry.runtime", message)
        self.assertIsNone(report["runtime"])
        self.assertIsNone(report["runtimeResolvedFrom"])

    def test_effective_runtime_backwards_mapping(self):
        self.assertEqual(
            "claude", dispatch_mod.effective_runtime(
                {"runtime": "qoder", "actualRuntime": "claude"}))
        self.assertEqual("claude", dispatch_mod.effective_runtime({"runtime": "claude"}))
        self.assertEqual("qoder", dispatch_mod.effective_runtime({"runtime": "qoder"}))
        self.assertIsNone(dispatch_mod.effective_runtime({"runtime": "weird"}))
        self.assertIsNone(dispatch_mod.effective_runtime(None))

    # ---------- ⑦ frontmatter 校验 ----------

    def test_project_frontmatter_fields_claude(self):
        self.assertIn("claude", dispatch_mod.PROJECT_FRONTMATTER_FIELDS)
        self.assertEqual(
            {"name", "description"},
            dispatch_mod.PROJECT_FRONTMATTER_FIELDS["claude"])

    def test_validate_claude_frontmatter_rejects_permission_fields(self):
        self.write_role("claude", "builder")
        path = self.role_path("claude", "builder")
        text = path.read_text(encoding="utf-8").replace(
            "name: builder", "name: builder\ndisallowedTools: [Task]")
        path.write_text(text, encoding="utf-8")
        parsed = dispatch_mod.parse_project_role(
            self.root, path, "claude", False)
        errors = dispatch_mod.validate_project_frontmatter(
            parsed, "builder", "claude", False)
        self.assertTrue(any("权限/工具字段" in e for e in errors), errors)

    def test_validate_claude_frontmatter_requires_name_equal_id(self):
        self.write_role("claude", "builder")
        path = self.role_path("claude", "builder")
        text = path.read_text(encoding="utf-8").replace("name: builder", "name: wrong")
        path.write_text(text, encoding="utf-8")
        parsed = dispatch_mod.parse_project_role(self.root, path, "claude", False)
        errors = dispatch_mod.validate_project_frontmatter(
            parsed, "builder", "claude", False)
        self.assertTrue(any("name" in e for e in errors), errors)

    # ---------- ⑧ discover_roles ----------

    def test_discover_roles_finds_single_source_entries(self):
        self.write_role("claude", "builder")
        entries = dispatch_mod.discover_roles(self.root)
        matched = [e for e in entries if e["id"] == "builder"]
        self.assertEqual(1, len(matched), entries)
        self.assertEqual(".crew/agents/builder.md", matched[0]["path"])
        self.assertIsNone(matched[0]["runtime"])
        self.assertTrue(matched[0]["core"])

    def test_discover_roles_finds_custom_entry_in_single_dir(self):
        path = self.role_path("claude", "acme", custom=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = {
            "id": "acme", "extends": "skill:builder",
            "managed": False, "capabilities": ["read"], "gates": [],
            "lifecycle": "keep-until",
            "prompt": path.relative_to(self.root).as_posix(),
        }
        path.write_text(
            "---\nname: acme\ndescription: custom acme\n---\n"
            "<!-- crew-role\n" + json.dumps(descriptor) + "\n-->\n"
            "# Acme\n## 项目约定\nX\n", encoding="utf-8")
        entries = dispatch_mod.discover_roles(self.root)
        matched = [e for e in entries if e["id"] == "acme"]
        self.assertEqual(1, len(matched), entries)
        self.assertEqual(".crew/agents/acme.md", matched[0]["path"])
        self.assertIsNone(matched[0]["runtime"])
        self.assertTrue(matched[0]["core"] is False)

    # ---------- ⑨ ⑩ ⑪ ⑫ deliver_claude / start ----------

    def _start_claude(self, *extra: str) -> subprocess.CompletedProcess:
        self.write_role("claude", "builder")
        return self.run_dispatch("start", "--role", "builder", "--runtime", "claude",
                                 "--pane", "wX:p1", "--json", *extra)

    def test_start_defers_queued_prompts_until_first_report(self):
        """T139：start 不直投排队工单，留给首报后 guard `prompt --flush` 的
        首报/聚焦/审批门；启动只注入角色装配一条。"""
        self.write_role("claude", "builder")
        queue = dispatch_mod.prompt_queue_path(self.root, "proj-builder")
        queue.parent.mkdir(parents=True, exist_ok=True)
        queue.write_text(json.dumps({
            "agent": "proj-builder",
            "messages": [{"message": "排队工单正文", "receipt_required": True,
                          "task": "T139", "ts": "2026-11-30T00:00:00Z"}],
        }, ensure_ascii=False), encoding="utf-8")
        proc = self.run_dispatch("start", "--role", "builder", "--runtime",
                                 "claude", "--pane", "wX:p1", "--json")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        prompts = [c for c in self.herdr_calls() if c[:2] == ["agent", "prompt"]]
        self.assertEqual(1, len(prompts),
                         "start 只注入角色装配，不得直投排队工单")
        self.assertIn("工单随后续消息投递", prompts[0][3])
        self.assertNotIn("工单在本次注入消息中", prompts[0][3])
        self.assertTrue(queue.is_file(), "排队工单必须保留给首报后 flush")
        queued = json.loads(queue.read_text(encoding="utf-8"))["messages"]
        self.assertEqual(["排队工单正文"], [item["message"] for item in queued])

    def test_start_message_file_enqueues_first_ticket(self):
        """P0：未就绪时首单入队，并记录 deadline/source，不依赖首报。"""
        ticket = self.base / "ticket.md"
        ticket.write_text("首条工单正文\n", encoding="utf-8")
        proc = self._start_claude("--message-file", str(ticket), "--task", "T194")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        queue = dispatch_mod.prompt_queue_path(self.root, "proj-builder")
        self.assertTrue(queue.is_file(), "未就绪时 start 后首单必须入队")
        queued = json.loads(queue.read_text(encoding="utf-8"))["messages"]
        self.assertEqual(1, len(queued))
        self.assertIn("首条工单正文", queued[0]["message"])
        self.assertEqual("T194", queued[0]["task"])
        self.assertEqual("start-message", queued[0]["source"])
        self.assertTrue(queued[0].get("deadline"), "排队首单必须记录截止时间")
        prompts = [c for c in self.herdr_calls() if c[:2] == ["agent", "prompt"]]
        self.assertEqual(1, len(prompts), "未就绪时首单不直投")

    def test_start_message_file_delivers_immediately_when_ready(self):
        """P0/FB-032：interactive_ready+idle 时启动即投递，成功不入队。"""
        self.agent_ready = True
        ticket = self.base / "ticket.md"
        ticket.write_text("首条工单正文\n", encoding="utf-8")
        proc = self._start_claude("--message-file", str(ticket), "--task", "P0")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual("herdr", payload["firstMessage"])
        queue = dispatch_mod.prompt_queue_path(self.root, "proj-builder")
        self.assertFalse(queue.exists(), "就绪直投成功后不得再入队")
        prompts = [c for c in self.herdr_calls() if c[:2] == ["agent", "prompt"]]
        self.assertEqual(2, len(prompts), prompts)
        self.assertTrue(any("首条工单正文" in call[3] for call in prompts),
                        "首单必须注入目标 pane")
        log = dispatch_mod.crew_dir(self.root) / "agent-log.jsonl"
        rows = [json.loads(line) for line in
                log.read_text(encoding="utf-8").splitlines() if line]
        delivered = [row for row in rows
                     if row.get("source") == "start-message"
                     and row.get("result") == "ok"]
        self.assertEqual(1, len(delivered), rows)

    def test_start_message_queue_visible_in_status_and_list(self):
        """P0：未投递首单在 status/list 可见（agent/source/age/原因）。"""
        ticket = self.base / "ticket.md"
        ticket.write_text("首条工单正文\n", encoding="utf-8")
        proc = self._start_claude("--message-file", str(ticket), "--task", "P0")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        queue_dir = dispatch_mod.crew_dir(self.root) / "prompt-queue"
        inflight = queue_dir / "proj-builder.json.inflight-999-123"
        inflight.write_text((queue_dir / "proj-builder.json").read_text(
            encoding="utf-8"), encoding="utf-8")
        listed = self.run_dispatch("list", "--queues", "--json")
        self.assertEqual(0, listed.returncode, listed.stdout + listed.stderr)
        rows = json.loads(listed.stdout)["promptQueues"]
        self.assertEqual(2, len(rows), rows)
        self.assertTrue(any(row.get("inflight") for row in rows), rows)
        row = rows[0]
        self.assertEqual("proj-builder", row["agent"])
        self.assertEqual("start-message", row["source"])
        self.assertEqual("P0", row["task"])
        self.assertIsNotNone(row["ageSeconds"])
        self.assertTrue(row["deadline"])
        self.assertIn("首单待投", row["reason"])
        status = self.run_dispatch("status", "--json")
        self.assertEqual(0, status.returncode, status.stdout + status.stderr)
        self.assertEqual(2, len(json.loads(status.stdout)["promptQueues"]))

    def test_start_claude_delivers_via_herdr_kind_claude_with_first_inject(self):
        proc = self._start_claude()
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual("claude", payload["runtime"])
        calls = self.herdr_calls()
        starts = [c for c in calls if c[:2] == ["agent", "start"]]
        self.assertEqual(1, len(starts), calls)
        self.assertIn("--kind", starts[0])
        self.assertEqual("claude", starts[0][starts[0].index("--kind") + 1])
        prompts = [c for c in calls if c[:2] == ["agent", "prompt"]]
        self.assertEqual(1, len(prompts), calls)
        self.assertIn("工单随后续消息投递", prompts[0][3])
        self.assertNotIn("工单在本次注入消息中", prompts[0][3])
        # registry 记录：runtime=claude，不再写 actualRuntime 双轨
        registry = json.loads(
            dispatch_mod.registry_path(self.root).read_text(encoding="utf-8"))
        info = registry["proj-builder"]
        self.assertEqual("claude", info["runtime"])
        self.assertNotIn("actualRuntime", info)

    def test_start_claude_first_inject_logs_first_report_kind(self):
        """T143：首注入行带 kind=first-report，供 guard 识别首报（非证据关键词）。"""
        proc = self._start_claude()
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        log = dispatch_mod.crew_dir(self.root) / "agent-log.jsonl"
        rows = [json.loads(line) for line in
                log.read_text(encoding="utf-8").splitlines() if line]
        first = [row for row in rows if row.get("focus") == "first-inject"]
        self.assertEqual(1, len(first), rows)
        self.assertEqual("first-report", first[0].get("kind"))
        self.assertIsNone(first[0].get("task"))

    def test_start_qoder_opencode_logs_first_report_marker(self):
        """T143/P2-2：qoder/opencode 首注入也落 first-inject 标记行。"""
        for runtime, name in (("qoder", "proj-qoder"),
                              ("opencode", "proj-opencode")):
            with self.subTest(runtime=runtime):
                self.write_role(runtime, "builder")
                proc = self.run_dispatch(
                    "start", "--role", "builder", "--runtime", runtime,
                    "--pane", "wX:p1", "--name", name, "--json")
                self.assertEqual(0, proc.returncode,
                                 proc.stdout + proc.stderr)
                log = dispatch_mod.crew_dir(self.root) / "agent-log.jsonl"
                rows = [json.loads(line) for line in
                        log.read_text(encoding="utf-8").splitlines() if line]
                first = [row for row in rows
                         if row.get("focus") == "first-inject"
                         and row.get("agent") == name]
                self.assertEqual(1, len(first), rows[-3:])
                self.assertEqual("first-report", first[0].get("kind"))

    def test_start_claude_model_from_config_via_flag(self):
        # 2.2.32/T76/C2：模型不手传——agents.roles.<role> 解析后经 --model 传 claude
        self.config["agents"] = {
            "default": {"backend": "claude", "model": ""},
            "roles": {"builder": {"backend": "claude", "model": "glm-5.3"}},
        }
        self.write_config()
        proc = self._start_claude()
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual("glm-5.3", payload["model"])
        self.assertEqual("roles.builder", payload["modelSource"])
        starts = [c for c in self.herdr_calls() if c[:2] == ["agent", "start"]]
        self.assertEqual(1, len(starts))
        # T154 后角色 disallowedTools 也进 tail；模型仍为最后一个旗标值
        self.assertIn("--", starts[0])
        self.assertEqual(["--model", "glm-5.3"], starts[0][-2:])

    def test_start_claude_rejects_manual_model_and_permission_mode(self):
        # 手传一律 rc=2（配置解析为唯一入口；permissionMode 由配置/模板归一化）
        for flag, value in (("--model", "glm-5.3"),
                            ("--permission-mode", "bypass_permissions")):
            proc = self._start_claude(flag, value)
            self.assertEqual(2, proc.returncode, proc.stdout + proc.stderr)
            self.assertIn("不再接受手传", proc.stderr)

    def test_start_claude_rejects_when_role_file_missing(self):
        proc = self.run_dispatch("start", "--role", "builder", "--runtime", "claude",
                                 "--pane", "wX:p1", "--json")
        self.assertEqual(1, proc.returncode)
        self.assertIn(".crew/agents/builder.md", proc.stdout + proc.stderr)
        self.assertEqual([], [c for c in self.herdr_calls()
                              if c[:2] in (["agent", "start"], ["agent", "prompt"])])

    def test_start_claude_ignores_legacy_composed_artifact(self):
        """T249：旧 `.claude/agents/crew-<role>.md` 残留不再被读取或重写。"""
        self.write_role("claude", "builder")
        legacy = self.root / ".claude/agents/crew-builder.md"
        legacy.parent.mkdir(parents=True)
        legacy.write_text("STALE_MARKER\n", encoding="utf-8")
        before = legacy.read_text(encoding="utf-8")
        proc = self.run_dispatch("start", "--role", "builder", "--runtime", "claude",
                                 "--pane", "wX:p1", "--json")
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)
        prompts = [c for c in self.herdr_calls() if c[:2] == ["agent", "prompt"]]
        self.assertEqual(1, len(prompts))
        self.assertIn("crew read role builder", prompts[0][3])
        self.assertNotIn(".crew/agents/builder.md", prompts[0][3])
        self.assertNotIn("STALE_MARKER", prompts[0][3])
        self.assertEqual(before, legacy.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
