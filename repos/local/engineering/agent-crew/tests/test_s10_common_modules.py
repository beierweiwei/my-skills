#!/usr/bin/env python3
"""S10 公共模块单测 + A1–A8 关键断言。"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = REPO_ROOT / "scripts"


def load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cu = load("crew_util_s10", "crew_util.py")
hc = load("herdr_cli_s10", "herdr_cli.py")
pd = load("plan_doc_s10", "plan_doc.py")
cc = load("crew_config_s10", "crew_config.py")


class CrewUtilTest(unittest.TestCase):
    def test_pid_alive_semantics(self):
        with mock.patch.object(cu.os, "kill", side_effect=PermissionError):
            self.assertTrue(cu.pid_alive(1))
        with mock.patch.object(cu.os, "kill", side_effect=ProcessLookupError):
            self.assertFalse(cu.pid_alive(1))
        with mock.patch.object(cu.os, "kill", side_effect=OverflowError):
            self.assertFalse(cu.pid_alive(1))
        with mock.patch.object(cu.os, "kill", side_effect=OSError("x")):
            self.assertFalse(cu.pid_alive(1))
        with mock.patch.object(cu.os, "kill", return_value=None):
            self.assertTrue(cu.pid_alive(1))

    def test_utc_and_lock_pid(self):
        self.assertRegex(cu.utc_now(), r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertEqual(42, cu.lock_text_pid("42\n"))
        self.assertEqual(7, cu.lock_text_pid('{"pid": 7}'))
        self.assertIsNone(cu.lock_text_pid("bad"))


class HerdrCliTest(unittest.TestCase):
    def test_parse_with_and_without_result(self):
        self.assertEqual([{"name": "a"}],
                         hc.parse_list('{"result":{"agents":[{"name":"a"}]}}', "agents"))
        self.assertEqual([{"name": "b"}],
                         hc.parse_list('{"agents":[{"name":"b"}]}', "agents"))
        self.assertEqual([], hc.parse_list('{"result":{}}', "agents"))

    def test_run_nonzero_raises(self):
        proc = mock.Mock(returncode=2, stdout="", stderr="boom")
        with mock.patch.object(hc.subprocess, "run", return_value=proc):
            with self.assertRaises(hc.HerdrError):
                hc.run(["agent", "list"])


class PlanDocTest(unittest.TestCase):
    def test_phase_status_trailing_and_illegal(self):
        lines = ["### Phase 1: 一", "- **Status:** complete（2026-11-28）",
                 "### Phase 2: 二", "- **Status:** in progress",
                 "### Phase 3: 三", "- **Status:** weird"]
        phases, warnings = pd.parse_phases(lines)
        self.assertEqual([("一", "complete"), ("二", "in_progress"), ("三", "pending")],
                         phases)
        self.assertEqual(1, len(warnings))

    def test_tables_handoff_promise_prefix(self):
        rows = pd.parse_tables(["| a | b |", "|---|---|", "| 1 | 2 |"])
        self.assertEqual([["1", "2"]], rows)
        self.assertEqual({"phase": "done", "new": "h"},
                         pd.parse_handoff_text("phase=done\nnew=h\n"))
        self.assertEqual({}, pd.parse_handoff_text("x=y\n"))
        self.assertTrue(pd.promise_row_done(["T1", "已完成"]))
        self.assertTrue(pd.promise_row_paused(["T1", "⏸ 下批"]))
        self.assertEqual(".planning/score",
                         pd.match_stream_prefix(".planning/score/x",
                                                [".planning/sc", ".planning/score"]))


class CrewConfigTest(unittest.TestCase):
    def test_defaults_and_merge(self):
        self.assertEqual(7, cc.CAPACITY_WARN_DEFAULT)
        self.assertEqual(10, cc.CAPACITY_HARD_DEFAULT)
        self.assertEqual(7200, cc.WAKE_TTL_SECONDS)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".planning").mkdir()
            (root / ".crew/orchestration.json").parent.mkdir(parents=True, exist_ok=True)
            (root / ".crew/orchestration.json").write_text(
                json.dumps({"guard": {"wakeCooldownMinutes": 3}}), encoding="utf-8")
            cfg = cc.load_config(root)
            self.assertEqual(3, cfg["guard"]["wakeCooldownMinutes"])
            self.assertEqual(15, cfg["guard"]["blockedRepeatMinutes"])


class PreflightRenderTest(unittest.TestCase):
    def test_six_items_render_capacity(self):
        pf = load("preflight_s10", "crew-preflight.py")
        checks = [
            {"id": f"c{i}", "title": f"项{i}", "available": True, "ok": True,
             "value": "v", "source": "s", "detail": ""}
            for i in range(5)
        ] + [{"id": "capacity", "label": "工位容量（附项）", "available": True,
              "ok": True, "detail": "7 level=ok"}]
        text = pf.render_text(Path("."), None, "", checks)
        self.assertIn("⑥ 工位容量（附项）", text)
        self.assertIn("7 level=ok", text)

    def test_detail_not_expanded_each_item_one_line(self):
        """人读输出每项一行（关键值 + 来源），不展开 detail 长段；明细走 --json。"""
        pf = load("preflight_s10", "crew-preflight.py")
        checks = [{"id": f"c{i}", "title": f"项{i}", "available": True, "ok": True,
                   "value": "关键值", "source": "src", "detail": "DETAIL-长段-标记"}
                  for i in range(5)]
        text = pf.render_text(Path("."), None, "", checks)
        self.assertNotIn("DETAIL-长段-标记", text)
        item_lines = [line for line in text.splitlines()
                      if line and line[0] in "①②③④⑤"]
        self.assertEqual(5, len(item_lines))

    def test_wake_body_first_line_and_pending_status(self):
        """B2：wake 存在时附正文首行（≤200B）并标「待处理」，不只报新鲜度。"""
        pf = load("preflight_b2_wake", "crew-preflight.py")
        checks = [{"id": "wake", "title": "guard.wake 新鲜度", "available": True,
                   "ok": True, "value": "新鲜（generated_at=…，age=1s，TTL=7200s）",
                   "source": "guard.wake",
                   "detail": "叫醒正文首行-WAKE\n第二行不该出现"}]
        text = pf.render_text(Path("."), None, "", checks)
        self.assertIn("待处理", text)
        self.assertNotIn("；健康]", text)
        self.assertIn("叫醒正文首行-WAKE", text)
        self.assertNotIn("第二行不该出现", text)

    def test_wake_body_clipped_to_200_bytes(self):
        pf = load("preflight_b2_clip", "crew-preflight.py")
        checks = [{"id": "wake", "title": "guard.wake", "available": True, "ok": True,
                   "value": "新鲜", "source": "s", "detail": "唤" * 500}]
        text = pf.render_text(Path("."), None, "", checks)
        body = next(line for line in text.splitlines() if "叫醒正文：" in line)
        self.assertLessEqual(len(body.split("叫醒正文：", 1)[1].encode("utf-8")), 200)

    def test_agents_only_list_over_ctx_warn(self):
        """B2：③ 只列 ctx 超过 helm.ctxWarn 的 agent，格式 name ctx=NNNk。"""
        pf = load("preflight_b2_agents", "crew-preflight.py")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".planning").mkdir()
            (root / ".crew/orchestration.json").parent.mkdir(parents=True, exist_ok=True)
            (root / ".crew/orchestration.json").write_text(
                json.dumps({"helm": {"ctxWarn": 0.4}}), encoding="utf-8")
            checks = [{"id": "agents", "title": "agent 状态 + ctx", "available": True,
                       "ok": True, "value": "3 个本仓 agent", "source": "s",
                       "detail": "- a status=working ctx=399k/1M pane=a\n"
                                 "- b status=working ctx=400k/1M pane=b\n"
                                 "- c status=idle ctx=未知（缺 pane_id） pane=-"}]
            text = pf.render_text(root, None, "", checks)
        self.assertIn("b ctx=400k", text)  # 恰好达阈值也算预警（与 guard 同口径）
        self.assertNotIn("a ctx=399k", text)
        self.assertNotIn("无超阈 agent", text)

    def test_agents_without_over_threshold_prints_one_line(self):
        pf = load("preflight_b2_none", "crew-preflight.py")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".planning").mkdir()
            (root / ".crew/orchestration.json").parent.mkdir(parents=True, exist_ok=True)
            (root / ".crew/orchestration.json").write_text(
                json.dumps({"helm": {"ctxWarn": 0.4}}), encoding="utf-8")
            checks = [{"id": "agents", "title": "agent 状态 + ctx", "available": True,
                       "ok": True, "value": "1 个本仓 agent", "source": "s",
                       "detail": "- a status=idle ctx=47.4k/1M pane=a"}]
            text = pf.render_text(root, None, "", checks)
        self.assertIn("无超阈 agent", text)
        self.assertNotIn("a ctx=", text)


class PreflightJsonTest(unittest.TestCase):
    """R5：--json 保留 detail / ctx，供机器消费（人读输出才做折叠）。"""

    def test_json_keeps_wake_detail_and_agent_ctx(self):
        pf = load("preflight_json", "crew-preflight.py")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".planning").mkdir()
            (root / ".crew/orchestration.json").parent.mkdir(parents=True, exist_ok=True)
            (root / ".crew/orchestration.json").write_text(
                json.dumps({"helm": {"ctxWarn": 0.4}}), encoding="utf-8")
            crew = root / ".crew" / "runtime"
            crew.mkdir(parents=True, exist_ok=True)
            fresh = datetime.now(timezone.utc).replace(
                microsecond=0).isoformat().replace("+00:00", "Z")
            (crew / "guard.wake").write_text(
                f"generated_at: {fresh}\n叫醒正文-JSON\n", encoding="utf-8")
            folder = crew / "ctx"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "s1.json").write_text(json.dumps({
                "session_id": "s1", "pane": "p1", "cwd": str(root),
                "used_percentage": 62, "ts": fresh}), encoding="utf-8")

            def fake_run(cmd, **_kwargs):
                args = [str(part) for part in cmd]
                joined = " ".join(args)
                if "agent" in args and "list" in args:
                    return mock.Mock(returncode=0, stderr="", stdout=json.dumps(
                        {"result": {"agents": [{"name": "a", "agent_status": "working",
                                                "pane_id": "p1", "cwd": str(root)}]}}))
                if "pane" in args and "read" in args:
                    raise AssertionError(f"不得读屏：{args}")
                if "plan-status.py" in joined:
                    return mock.Mock(returncode=0, stderr="", stdout="看板新鲜\n")
                return mock.Mock(returncode=0, stderr="", stdout="")

            out = io.StringIO()
            with mock.patch.object(pf.subprocess, "run", side_effect=fake_run), \
                    mock.patch.object(pf, "resolve_crew_dir", return_value=crew), \
                    mock.patch.object(pf.crew_gitops, "git_worktree_roots",
                                      return_value=[]), \
                    contextlib.redirect_stdout(out):
                rc = pf.main(["--root", str(root), "--json"])
        self.assertEqual(0, rc)
        data = json.loads(out.getvalue())
        checks = {item["id"]: item for item in data["checks"]}
        self.assertIn("叫醒正文-JSON", checks["wake"]["detail"])
        self.assertIn("ctx=620k/1M", checks["agents"]["detail"])


class TemplateResidualTest(unittest.TestCase):
    def test_gates_and_opencode_residue(self):
        for path in (SCRIPTS.parent / "templates/agents").glob("*/*.md"):
            self.assertNotIn("three-human-gates", path.read_text(encoding="utf-8"),
                             path)
        text = (SCRIPTS.parent / "templates/agents/_shared/firstmate.body.md").read_text(
            encoding="utf-8")
        self.assertNotIn("Qoder 跨会话", text)
        numbers = [int(line.split(".", 1)[0]) for line in text.splitlines()
                   if line[:1].isdigit() and ". " in line]
        self.assertEqual(list(range(1, len(numbers) + 1)), numbers)


class ProjectDocsTest(unittest.TestCase):
    def setUp(self):
        self.root = REPO_ROOT.parents[4]
        if not (self.root / ".planning").is_dir():
            self.skipTest("独立分发布局")

    def test_playbooks_and_guide(self):
        pre = (self.root / ".planning/playbooks/dispatch-preflight.md").read_text(
            encoding="utf-8")
        self.assertNotIn('--message "/compact"', pre)
        self.assertNotIn("30%", pre)
        self.assertNotIn("50%", pre)
        readme = (self.root / ".planning/playbooks/README.md").read_text(encoding="utf-8")
        self.assertNotIn("/home/", readme)
        claude = (self.root / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertNotIn("2.2.24", claude)


if __name__ == "__main__":
    unittest.main()


class InstallCompletenessTest(unittest.TestCase):
    """发布阻断护栏：init→upgrade 安装新公共模块，入口逐个冒烟。"""

    def setUp(self):
        import subprocess
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        self.root.mkdir()
        (self.root / ".planning/portfolio").mkdir(parents=True)
        init = load("init_s10_install", "init.py")
        cfg = {
            "projectId": "s10proj", "projectName": "S10", "skillRoot": str(REPO_ROOT),
            "skillVersion": "2.2.34", "portfolioDir": ".planning/portfolio",
            "roles": {"enabled": ["helm", "firstmate", "builder", "planner",
                                   "reviewer", "runner", "scout"]},
            "hooks": {"gatePolicy": {"appendGates": []}, "customRoles": []},
        }
        (self.root / ".crew/orchestration.json").parent.mkdir(parents=True, exist_ok=True)
        (self.root / ".crew/orchestration.json").write_text(
            json.dumps(cfg), encoding="utf-8")
        self.subprocess = subprocess
        self.assertEqual(0, init.run(["--root", str(self.root), "--yes"]))

    def test_skill_assets_installed_and_cli_smoke(self):
        skill_dir = self.root / ".qoder/skills/agent-crew"
        for rel in ("SKILL.md", "references/crew-rules.md",
                    "templates/agents/_shared/builder.body.md"):
            self.assertTrue((skill_dir / rel).is_file(), rel)
        self.assertFalse((self.root / "scripts").exists())
        smoke = [
            ("dispatch.py", ["--help"]),
            ("plan-status.py", ["--digest", "--root", str(self.root)]),
            ("crew-reaper.py", ["--help"]),
            ("crew-guard.py", ["--help"]),
        ]
        for script, args in smoke:
            proc = self.subprocess.run(
                [*_support.script_argv(SCRIPTS / script), *args],
                capture_output=True, text=True, cwd=str(self.root), timeout=60)
            self.assertEqual(0, proc.returncode, f"{script}: {proc.stderr}")
        proc = self.subprocess.run(
            [*_support.script_argv(SCRIPTS / "upgrade.py"), "--root", str(self.root),
             "--apply", "--confirm"],
            capture_output=True, text=True, cwd=str(self.root), timeout=120)
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertTrue((skill_dir / "SKILL.md").is_file())
        self.assertFalse((self.root / "scripts").exists())
