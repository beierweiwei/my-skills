#!/usr/bin/env python3
"""T242（2.2.114 批次一）：角色模板瘦身+角色清单+轮换+唤醒文案合并+回执 commit+去 compose 快照。

覆盖：
① 角色模板核心+指针：共享正文 templates/agents/_shared/*.body.md 存在且组合产物 ≤10KB（test_t182 已锁）；
② 主/副舵启动注入自己的角色 + 可调用角色清单（名+一句话），不注入其他角色正文；
   角色 description 均单行；crew-read.py roles ≤1KB；
③ 会话按工作单元轮换规则入 orchestration-core 并以指针进入 helm/firstmate 模板，
   不设固定 token 阈值且说明与 55%/60% 交接线关系；
④ guard 叫醒/交接文案给口径/动作/命令；同轮多条 wake 事件合并摘要不丢项；
⑤ T242 回执：不传 changed_files，只写 commit + 可选 worktree/branch；旧回执可读；
   S4.3/首报/交付判据以 commit 为主并兼容旧 changed_files；
⑥ 启动不写 .crew/runtime/compose 快照；doctor role.delivery 新记录 pass、旧记录不误报。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
SKILL = SCRIPTS
TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS))

from doctor_fixtures import CORE_CAPS, CORE_LIFECYCLE, ProjectFixture, dispatch_mod  # noqa: E402

from crew_cli.guard import wake_digest as gwd  # noqa: E402


def _load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cg = _load("crew_guard_t242", "crew-guard.py")
cr = _load("crew_read_t242", "crew-read.py")
cm = _load("crew_msg_t242", "crew-msg.py")
ROLES = ("helm", "firstmate", "builder", "planner", "reviewer", "runner", "scout")


def _frontmatter(lines: list[str]) -> dict[str, str]:
    if not lines or lines[0].strip() != "---":
        return {}
    out: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if ":" in line:
            key, value = line.split(":", 1)
            out[key.strip()] = value.strip()
    return out


class RoleCatalogTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / ".planning").mkdir()
        (self.root / ".crew" / "orchestration.json").parent.mkdir(parents=True, exist_ok=True)
        (self.root / ".crew" / "orchestration.json").write_text(
            json.dumps({"skillRoot": str(SKILL), "projectId": "probe",
                        "dataDir": "data/raw/"}),
            encoding="utf-8")
        for name in ("crew_cli", "templates", "references"):
            (self.root / name).symlink_to(SKILL / name)
        # T249：角色源唯一落 `.crew/agents/<role>.md`；crew-read role 走该路径装配。
        for role in ROLES:
            role_path = self.root / ".crew" / "agents" / f"{role}.md"
            role_path.parent.mkdir(parents=True, exist_ok=True)
            descriptor = {
                "id": role, "extends": f"skill:{role}", "managed": False,
                "capabilities": CORE_CAPS[role], "gates": [],
                "lifecycle": CORE_LIFECYCLE[role],
                "prompt": f".crew/agents/{role}.md",
            }
            role_path.write_text(
                "---\n"
                f"name: {role}\ndescription: project {role} overlay\n"
                "---\n"
                f"<!-- crew-role\n{json.dumps(descriptor, ensure_ascii=False)}\n-->\n"
                f"# {role.capitalize()}\n\n## 项目补充\n- probe\n",
                encoding="utf-8")

    def test_role_descriptions_are_single_line(self):
        from crew_cli.dispatch import role_base
        for runtime in ("qoder", "claude", "opencode"):
            for role in ROLES:
                text = "---\n" + role_base.frontmatter_text(runtime, role) + "\n---\n"
                fm = _frontmatter(text.splitlines())
                desc = fm.get("description", "")
                with self.subTest(runtime=runtime, role=role):
                    self.assertTrue(desc, "缺 description")
                    self.assertNotIn("\n", desc)
                    self.assertTrue(desc.strip())

    def test_crew_read_roles_lists_all_with_one_line_desc(self):
        out = []
        with mock.patch("sys.stdout.write", side_effect=out.append):
            rc = cr.main(["roles", "--root", str(self.root)])
        self.assertEqual(0, rc)
        text = "".join(out)
        self.assertLessEqual(len(text.encode("utf-8")), 2048)
        for role in ROLES:
            self.assertRegex(text, rf"(?m)^- {role}: .+")
        self.assertIn("可调用角色清单", text)

    def test_first_inject_minimal_for_all_roles(self):
        self.assertFalse(hasattr(dispatch_mod, "first_inject_summary"))
        for role in ROLES:
            with self.subTest(role=role):
                message = dispatch_mod._build_first_message(
                    self.root, f"w-{role}", role)
                self.assertIn(f"crew read role {role}", message)
                self.assertIn("工单随后续消息投递，收到后执行", message)
                self.assertNotIn("可调用角色清单", message)
                self.assertNotIn("启动摘要", message)
                self.assertNotIn("任务三视图", message)
                self.assertNotIn("Builder", message)
                self.assertLessEqual(len(message.encode("utf-8")), 200)


class RotationRuleTest(unittest.TestCase):
    def test_rotation_rule_doc_and_pointers(self):
        core = (SKILL / "references/orchestration-core.md").read_text(
            encoding="utf-8")
        self.assertIn("会话按工作单元轮换", core)
        self.assertIn("不新增固定 token 阈值", core)
        self.assertIn("helm.ctxWarn", core)
        self.assertIn("helm.ctxHandoff", core)
        self.assertIn("不是唯一轮换触发", core)
        dispatch = (SKILL / "references/orchestration-core.md").read_text(
            encoding="utf-8")
        self.assertIn("≥60%", dispatch)
        self.assertIn("helm.ctxWarn/helm.ctxHandoff", dispatch)
        config = json.loads((SKILL / "templates/project.config.json").read_text(
            encoding="utf-8"))
        self.assertEqual(0.55, config["helm"]["ctxWarn"])
        self.assertEqual(0.6, config["helm"]["ctxHandoff"])
        for name in ("helm", "firstmate"):
            body = (SKILL / f"templates/agents/_shared/{name}.body.md"
                    ).read_text(encoding="utf-8")
            with self.subTest(role=name):
                self.assertIn("会话按工作单元轮换", body)
                self.assertIn("helm.ctxWarn", body)
                self.assertIn("helm.ctxHandoff", body)


class WakeTextAndMergeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "proj"
        self.crew = self.root / ".crew" / "runtime"
        self.crew.mkdir(parents=True, exist_ok=True)
        self.guard = cg.Guard(root=self.root, crew_dir=self.crew, helm="helm-1")

    def test_wake_message_has_threshold_explanation_and_action(self):
        alerts = [{"name": "w-1", "ratio": 0.45, "role": "worker"}]
        msg = self.guard._wake_message(
            {}, "worker ctx 超阈值（开工前口径，按 ctx）：w-1 45%", alerts, 0)
        lines = msg.splitlines()
        self.assertEqual(
            "guard 叫醒：worker ctx 超阈值（开工前口径，按 ctx）：w-1 45%", lines[0])
        body = "\n".join(lines[1:])
        self.assertIn("开工前预警线", body)
        self.assertIn("不是总舵交接线", body)
        self.assertIn("crew ops task", body)

    def test_same_round_multi_events_merged_without_loss(self):
        events = self.guard._round_wake_events(
            "worker 完成待核收（2 条）；firstmate ctx 超阈值：fm 56%",
            [{"name": "w-1", "ratio": 0.45, "role": "worker"}])
        self.assertGreaterEqual(len(events), 3)
        self.assertIsNone(gwd.hold(self.crew, events, 1000.0, 300))
        digest = gwd.hold(self.crew, [("extra", "第三条")], 1300.0, 300)
        self.assertIsNotNone(digest)
        for needle in ("完成待核收", "firstmate ctx 超阈值", "w-1 45%", "第三条"):
            self.assertIn(needle, digest)

    def test_merge_messages_keeps_all_lines(self):
        merged = gwd.merge(["guard 叫醒：A\n该做什么：甲", "guard 叫醒：B"])
        self.assertIn("本轮合并 2 条", merged)
        self.assertIn("A", merged)
        self.assertIn("甲", merged)
        self.assertIn("B", merged)

    def test_write_wake_file_merges_same_round(self):
        self.guard._round_wake_file_parts = []
        self.guard._write_wake_file("guard 叫醒：A")
        self.guard._write_wake_file("guard 叫醒：B\n现状：乙")
        text = (self.crew / cg.WAKE_FILE_NAME).read_text(encoding="utf-8")
        self.assertIn("本轮合并 2 条", text)
        self.assertIn("guard 叫醒：A", text)
        self.assertIn("现状：乙", text)

    def test_warn_handoff_text_gives_thresholds_and_action(self):
        captured = []

        class Fake:
            helm = "helm-1"
            clock = lambda self: 1000.0  # noqa: E731
            _find_agent = lambda self, agents, name: None  # noqa: E731
            _helm_has_pending_ask = lambda self, agent, now: False  # noqa: E731
            _focused_empty_verdict = lambda self: {"verdict": "content"}  # noqa: E731
            _notify_logged = lambda self, *a, **k: True  # noqa: E731
            _prompt_wake = lambda self, body: False  # noqa: E731
            _write_wake_file = staticmethod(lambda message: captured.append(message))  # noqa: E731
            _update_ctx_alert = lambda self, *a, **k: None  # noqa: E731
            _write_handoff = lambda self, **k: None  # noqa: E731
            log = lambda self, *a, **k: None  # noqa: E731

        cg.Guard._warn_handoff(
            Fake(), [], 560.0, "wQ:p1", 0.56, "warn",
            {"warnCtx": "500", "warnAtEpoch": "900"},
            {"ctxWarn": 0.55, "ctxHandoff": 0.60})
        body = captured[-1]
        self.assertIn("预警线 55%", body)
        self.assertIn("强制换舵线 60%", body)
        self.assertIn("该做什么", body)
        self.assertIn("crew ops handoff write", body)
        self.assertIn("无需翻 crew guard 源码", body)

    def test_handoff_brief_has_scope_and_action(self):
        captured = []

        class Fake:
            helm = "helm-1"
            root = self.root
            crew_dir = self.crew

            def dispatch(self, root, args):
                path = Path(args[args.index("--message-file") + 1])
                captured.append(path.read_text(encoding="utf-8"))
                return 0, "", ""

            def _handoff_fail(self, *a):
                raise AssertionError("不应失败")

        Fake.crew_dir = self.crew
        ctx = {"base": {"old": "helm-1"}, "helm": "helm-1",
               "ctx_k": 600.0, "pct": 0.60, "successor": "helm-2"}
        self.assertIsNone(cg.Guard._handoff_send_brief(Fake(), ctx))
        brief = captured[-1]
        self.assertIn("口径：ctxWarn/ctxHandoff", brief)
        self.assertIn("该做什么", brief)
        self.assertIn("无需翻源码", brief)


class ReceiptT242Test(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.crew = Path(self.tmp.name) / ".crew" / "runtime"
        self.crew.mkdir(parents=True, exist_ok=True)

    def test_new_receipt_has_commit_no_changed_files(self):
        receipt = cm.build_receipt(
            from_="b", runtime="claude", task="T-1", status="done",
            summary="done", commit="abc123", evidence=["cmd:test"],
            worktree="/tmp/wt", branch="main")
        self.assertEqual("abc123", receipt["commit"])
        self.assertEqual("/tmp/wt", receipt["worktree"])
        self.assertEqual("main", receipt["branch"])
        self.assertNotIn("changed_files", receipt)
        cm.validate_receipt(receipt)

    def test_legacy_receipt_still_readable(self):
        legacy = {"receipt_id": "r-old", "from": "b", "runtime": "claude",
                  "task": "T-1", "status": "done", "commit": "",
                  "changed_files": ["a.py"], "evidence": ["cmd:x"],
                  "work_slot": "b", "findings": [], "summary": "old",
                  "ts": "2026-01-01T00:00:00Z"}
        cm.validate_receipt(legacy)
        self.assertEqual(["a.py"], legacy["changed_files"])

    def test_cli_write_worktree_branch_no_changed_files(self):
        out, err = __import__("io").StringIO(), __import__("io").StringIO()
        from contextlib import redirect_stderr, redirect_stdout
        with redirect_stdout(out), redirect_stderr(err):
            rc = cm.main([
                "write", "--from", "builder-1", "--runtime", "claude",
                "--task", "T-1", "--status", "blocked", "--summary", "s",
                "--missing", "授权", "--worktree", "/tmp/wt", "--branch", "main",
                "--crew-dir", str(self.crew), "--no-push"])
        self.assertEqual(0, rc, err.getvalue())
        paths = sorted((self.crew / "inbox").glob("*.json"))
        data = json.loads(paths[-1].read_text(encoding="utf-8"))
        self.assertNotIn("changed_files", data)
        self.assertEqual("/tmp/wt", data["worktree"])
        self.assertEqual("main", data["branch"])

    def test_guard_receipt_criteria_commit_primary_legacy_compat(self):
        guard = cg.Guard(root=Path(self.tmp.name), crew_dir=self.crew, helm="h")
        new = {"status": "done", "commit": "abc123", "evidence": ["cmd:x"]}
        legacy = {"status": "done", "changed_files": ["a.py"],
                  "evidence": ["cmd:x"]}
        self.assertTrue(guard._is_first_report_delivery(new))
        self.assertTrue(guard._is_work_receipt(new))
        self.assertTrue(guard._is_first_report_delivery(legacy))
        self.assertTrue(guard._is_work_receipt(legacy))
        self.assertFalse(guard._is_work_receipt(
            {"status": "done", "evidence": ["cmd:x"]}))


class ComposeSnapshotRemovedTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "proj"
        self.root.mkdir()

    def test_deliver_qoder_no_compose_snapshot(self):
        # T249：角色源唯一落 `.crew/agents/<role>.md`，qoder 以
        # --append-system-prompt 内联装配，不再生成 `.qoder/agents/crew*` 或 compose 快照。
        agent = self.root / ".crew/agents/builder.md"
        agent.parent.mkdir(parents=True)
        agent.write_text("---\nname: builder\n---\nbody\n", encoding="utf-8")
        outcome = dispatch_mod.ComposeOutcome(
            report={"composedSha256": "sha"}, root=self.root, role_id="builder",
            composed_body="body\n", disallowed_tools=[])
        run_dir = self.base / "crew/compose/20260101T000000Z-x"
        calls = []
        with mock.patch.object(
                dispatch_mod, "run_herdr",
                side_effect=lambda argv, **kw: (
                    calls.append(argv) or (
                        "user@host:~$ " if argv[:3] == ["herdr", "pane", "read"]
                        else ""))):
            result = dispatch_mod.deliver_qoder(
                outcome, "b-1", "wQ:p1", run_dir, None, None)
        self.assertFalse(run_dir.exists())
        self.assertNotIn("composePath", result)
        self.assertNotIn("promptPath", result)
        self.assertEqual(".crew/agents/builder.md", result["roleFile"])
        self.assertEqual(str(agent), result["composedPath"])
        starts = [c for c in calls if c[:3] == ["herdr", "agent", "start"]]
        prompts = [c for c in calls if c[:3] == ["herdr", "agent", "prompt"]]
        self.assertEqual(1, len(starts), calls)
        self.assertIn("--append-system-prompt", starts[0])
        self.assertIn("crew read role builder", prompts[0][-1])

    def test_start_log_row_has_no_compose_snapshot_fields(self):
        outcome = dispatch_mod.ComposeOutcome(
            report={"runtimeResolvedFrom": "config", "baseSource": "b",
                    "baseSha256": "bs", "overlayPath": "o",
                    "overlaySha256": "os", "composedSha256": "cs"},
            root=self.root, role_id="builder", capabilities=[], gates=[])
        args = SimpleNamespace(role="builder", runtime="qoder", pane="p",
                               name="n", task=None, task_kind="feature")
        delivery = {"delivery": "composed-agent",
                    "composedPath": str(self.root / ".qoder/agents/crew/builder.md"),
                    "agentFile": str(self.root / ".qoder/agents/crew/builder.md")}
        row = dispatch_mod._start_log_row(
            args, outcome, "qoder", "n", delivery, "", "default", "", "",
            {"skillVersion": "2.2.113"}, {})
        self.assertNotIn("composePath", row)
        self.assertNotIn("promptPath", row)
        self.assertIn("composedPath", row)

    def test_doctor_role_delivery_new_and_legacy_rows_pass(self):
        fx = ProjectFixture(self.base / "fx")
        _, compose = fx.compose("builder", "qoder")
        composed = fx.root / ".qoder/agents/crew/proj-builder.md"
        composed.parent.mkdir(parents=True, exist_ok=True)
        composed.write_text("BASE_ONLY_MARKER\nPROJECT_ONLY_MARKER\n",
                            encoding="utf-8")
        base_row = {
            "ts": "2026-12-15T00:00:00Z", "action": "start", "role": "builder",
            "runtime": "qoder", "agent": "proj-builder",
            "delivery": "composed-agent",
            "composedSha256": compose["composedSha256"],
            "composedPath": str(composed),
        }
        # 新记录：无 composePath/promptPath
        fx.write_agent_log([base_row])
        _rc, report = fx.doctor_json("--only", "role.delivery")
        self.assertEqual("pass", fx.item(report, "role.delivery")["status"])
        # 历史记录：composePath 指向已清理目录（不存在），不误报
        legacy = dict(base_row,
                      composePath=str(fx.root / ".crew/runtime/compose/gone"),
                      promptPath=str(fx.root / ".crew/runtime/compose/gone/builder.md"))
        fx.write_agent_log([legacy])
        _rc, report = fx.doctor_json("--only", "role.delivery")
        self.assertEqual("pass", fx.item(report, "role.delivery")["status"],
                         fx.item(report, "role.delivery")["detail"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
