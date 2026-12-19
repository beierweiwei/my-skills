#!/usr/bin/env python3
"""T187 追加：首报免查 inbox、ls 默认摘要/--all 分页、todo、agents、输出量告警。

覆盖评审 P0-1a/b/c、P1-1/P1-2 与 P2-1/P2-3/P2-4 的回归。
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent


def _load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cm = _load("crew_msg_t187a", "crew-msg.py")
cr = _load("crew_read_t187a", "crew-read.py")
pf = _load("crew_preflight_t187a", "crew-preflight.py")


def _receipt(index: int, *, status: str = "done", task: str = "T187") -> dict:
    return {
        "receipt_id": f"r-{index:03d}", "from": "builder", "runtime": "claude",
        "task": task, "status": status, "commit": "", "changed_files": [],
        "evidence": [], "work_slot": "w-1", "findings": [],
        "summary": "一行摘要" * 20, "ts": "2026-12-05T20:00:00Z",
    }


def _run_cm(args: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cm.main(args)
    return code, out.getvalue(), err.getvalue()


def _run_cr(args: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cr.main(args)
    return code, out.getvalue(), err.getvalue()


class AddendumTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".planning").mkdir()
        (self.root / ".crew/orchestration.json").parent.mkdir(parents=True, exist_ok=True)
        (self.root / ".crew/orchestration.json").write_text(
            json.dumps({"portfolioMatch": "*portfolio*",
                        "backlog": {"agentPrefix": "T", "captainPrefix": "C"}}),
            encoding="utf-8")
        self.crew = self.root / ".crew" / "runtime"
        self.inbox = self.crew / "inbox"
        self.inbox.mkdir(parents=True)

    def seed(self, count: int, **kwargs) -> None:
        for index in range(count):
            (self.inbox / f"r-{index:03d}.json").write_text(
                json.dumps(_receipt(index, **kwargs), ensure_ascii=False),
                encoding="utf-8")


class LsSummaryTest(AddendumTestBase):
    def test_default_ls_is_short_and_capped(self):
        self.seed(60)
        code, out, err = _run_cm(["ls", "--crew-dir", str(self.crew)])
        self.assertEqual(0, code, err)
        self.assertLessEqual(len(out.encode("utf-8")), cm.LS_SUMMARY_MAX_BYTES)
        self.assertLessEqual(len([line for line in out.splitlines()
                                  if not line.startswith("…")]), 10)
        self.assertIn("--all", out)

    def test_all_is_paginated_and_bounded(self):
        self.seed(120)
        code, out, err = _run_cm(["ls", "--crew-dir", str(self.crew), "--all"])
        self.assertEqual(0, code, err)
        self.assertLessEqual(len(out.encode("utf-8")), cm.LS_ALL_MAX_BYTES)
        self.assertIn("--offset 50", out)
        code, out2, err = _run_cm(
            ["ls", "--crew-dir", str(self.crew), "--all", "--offset", "50"])
        self.assertEqual(0, code, err)
        self.assertNotIn("r-000", out2)
        self.assertIn("r-050", out2)

    def test_all_json_reports_next_offset(self):
        self.seed(60)
        code, out, err = _run_cm(
            ["ls", "--crew-dir", str(self.crew), "--all", "--json"])
        self.assertEqual(0, code, err)
        self.assertLessEqual(len(out.encode("utf-8")), cm.LS_ALL_MAX_BYTES)
        payload = json.loads(out)
        self.assertLessEqual(len(payload["receipts"]), cm.LS_ALL_MAX_LINES)
        self.assertEqual(len(payload["receipts"]), payload["next_offset"])
        self.assertTrue(payload["truncated"])
        code, out2, err = _run_cm(
            ["ls", "--crew-dir", str(self.crew), "--all", "--json",
             "--offset", str(payload["next_offset"])])
        self.assertEqual(0, code, err)
        payload2 = json.loads(out2)
        self.assertEqual(f"r-{payload['next_offset']:03d}",
                         payload2["receipts"][0]["receipt_id"])

    def test_json_outputs_byte_capped_and_fields_bounded(self):
        huge_task = "T" + "长" * 3000
        self.seed(60, task=huge_task)
        for flags, budget in (
                (["--json"], cm.LS_SUMMARY_MAX_BYTES),
                (["--all", "--json"], cm.LS_ALL_MAX_BYTES)):
            code, out, err = _run_cm(["ls", "--crew-dir", str(self.crew), *flags])
            self.assertEqual(0, code, err)
            self.assertLessEqual(len(out.encode("utf-8")), budget, flags)
            payload = json.loads(out)
            self.assertTrue(payload["truncated"], flags)
            self.assertTrue(payload.get("pointer"), flags)
            for item in payload["receipts"]:
                self.assertLessEqual(len(item["task"]), 120)
                self.assertLessEqual(len(item["receipt_id"]), 64)
        code, out, err = _run_cm(
            ["todo", "--crew-dir", str(self.crew), "--json"])
        self.assertEqual(0, code, err)
        self.assertLessEqual(len(out.encode("utf-8")), cm.TODO_MAX_BYTES)
        payload = json.loads(out)
        self.assertTrue(payload["truncated"])
        self.assertTrue(payload.get("pointer"))


class TodoTest(AddendumTestBase):
    def test_todo_short_lines_and_cap(self):
        self.seed(15, status="blocked")
        code, out, err = _run_cm(["todo", "--crew-dir", str(self.crew)])
        self.assertEqual(0, code, err)
        self.assertLessEqual(len(out.encode("utf-8")), cm.TODO_MAX_BYTES)
        rows = [line for line in out.splitlines() if not line.startswith(("#", "…"))]
        self.assertLessEqual(len(rows), cm.TODO_MAX_LINES)
        self.assertTrue(all(len(row) <= 40 for row in rows), rows)

    def test_todo_json(self):
        self.seed(3, status="blocked")
        code, out, err = _run_cm(["todo", "--crew-dir", str(self.crew), "--json"])
        self.assertEqual(0, code, err)
        payload = json.loads(out)
        self.assertEqual(3, payload["count"])
        self.assertEqual(3, payload["status_counts"]["blocked"])


class AgentsTest(AddendumTestBase):
    def test_agents_summary_under_1kb(self):
        code, out, err = _run_cr(["agents", "--root", str(self.root), "--json"])
        self.assertIn(code, (0, 3), err)
        payload = json.loads(out)
        self.assertLessEqual(payload["output_bytes"], cr.AGENTS_MAX_BYTES)


class SessionOutputTest(unittest.TestCase):
    def test_large_command_output_warns(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "session.jsonl"
        records = [
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "b1", "name": "Bash",
                 "input": {"command": "grep -r x big.log"}}]}},
            {"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "b1",
                 "content": "x" * (25 * 1024)}]}},
        ]
        path.write_text("".join(json.dumps(r) + "\n" for r in records),
                        encoding="utf-8")
        summary = pf.summarize_session(path)
        self.assertEqual(25 * 1024, summary["bash_output_bytes"])
        check = pf.check_session_budget(path)
        self.assertFalse(check["ok"], check)
        self.assertIn("命令输出过大 1 条", check["detail"])
        self.assertIn("grep -r x big.log", check["detail"])
        self.assertIn("命令输出", check["value"])


class TemplateAndRoleTest(AddendumTestBase):
    def test_templates_and_startup_have_inbox_rule(self):
        shared = SCRIPTS / "templates/agents/_shared"
        receipts = (SCRIPTS / "references/receipts.md").read_text(encoding="utf-8")
        # T318 后 worker 开工/读取纪律唯一正文在 receipts.md「worker 启动期读取预算」
        for phrase in ("首报只回", "长输出落"):
            self.assertIn(phrase, receipts, "receipts.md 应承载 worker 开工纪律")
        self.assertNotIn("禁止 `crew msg ls` 全量", receipts)
        for name in ("helm", "firstmate", "builder", "runner", "reviewer",
                     "scout", "planner"):
            text = (shared / f"{name}.body.md").read_text(encoding="utf-8")
            self.assertIn("orchestration-core.md", text, name)
        dispatch = _load("dispatch_t187a", "dispatch.py")
        self.assertIn("crew read role {role}",
                      dispatch.CLAUDE_FIRST_INJECT_TEMPLATE)
        self.assertIn("工单随后续消息投递",
                      dispatch.CLAUDE_FIRST_INJECT_TEMPLATE)
        self.assertNotIn("工单在本次注入消息中",
                         dispatch.CLAUDE_FIRST_INJECT_TEMPLATE)
        self.assertNotIn("启动摘要", dispatch.CLAUDE_FIRST_INJECT_TEMPLATE)
        self.assertNotIn(".crew/agents/{role}.md",
                         dispatch.CLAUDE_FIRST_INJECT_TEMPLATE)
        # 2.2.108/P0：首注入不再复述读入口/首报；读取纪律由角色文件承担。
        self.assertNotIn("{read_entry}", dispatch.CLAUDE_FIRST_INJECT_TEMPLATE)
        self.assertLessEqual(
            len(dispatch.CLAUDE_FIRST_INJECT_TEMPLATE.format(
                name="proj-builder", role="builder").encode("utf-8")), 200)
        role_text = (shared / "builder.body.md").read_text(encoding="utf-8")
        self.assertIn("crew read", role_text)

    def test_role_runtime_variant(self):
        # T249：项目角色统一落 `.crew/agents/builder.md`（runtime 无关），
        # runtime 差异由 `--runtime` 选择技能基类后内存装配。
        cfg_path = self.root / ".crew/orchestration.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg.update({"skillRoot": str(SCRIPTS), "projectId": "probe"})
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        role = self.root / ".crew/agents/builder.md"
        role.parent.mkdir(parents=True)
        role.write_text(
            "---\nname: builder\ndescription: 测试 Builder\n---\n"
            "<!-- crew-role\n"
            + json.dumps({
                "id": "builder", "extends": "skill:builder", "managed": False,
                "capabilities": ["read", "write-code", "run-commands"],
                "gates": [], "lifecycle": "keep-until",
                "prompt": ".crew/agents/builder.md",
            })
            + "\n-->\n# Builder\n\n## 项目补充\n- PROJECT_VARIANT\n",
            encoding="utf-8")
        code, out, err = _run_cr(["role", "builder", "--runtime", "qoder",
                                  "--root", str(self.root), "--section", "运行时补充"])
        self.assertEqual(0, code, err)
        self.assertIn("运行时补充（qoder）", out)
        self.assertIn("跨会话确认一律 Decline", out)
        code, out, err = _run_cr(["role", "builder", "--runtime", "claude",
                                  "--root", str(self.root), "--section", "运行时补充"])
        self.assertEqual(0, code, err)
        self.assertIn("运行时补充（claude）", out)
        self.assertIn("CLI 权限确认对话框", out)
        for runtime in ("qoder", "claude"):
            code, out, err = _run_cr(["role", "builder", "--runtime", runtime,
                                      "--root", str(self.root),
                                      "--section", "项目补充"])
            self.assertEqual(0, code, err)
            self.assertIn("PROJECT_VARIANT", out)

    def test_role_actions_prioritized_over_duties(self):
        role = self.root / ".crew/agents/builder.md"
        role.parent.mkdir(parents=True, exist_ok=True)
        role.write_text(
            "# B\n\n## 职责边界\n" + "\n".join("- 长职责" + "x" * 300 for _ in range(8))
            + "\n\n## 动作清单\n1. 关键动作：先声明占用再写文件。\n",
            encoding="utf-8")
        data = json.loads(_run_cr(["role", str(role), "--root", str(self.root),
                                   "--json"])[1])
        text = data["text"]
        self.assertIn("关键动作", text)
        self.assertLess(text.index("## 动作清单"), text.index("## 职责边界"))

    def test_rule_json_excerpt_byte_cap(self):
        refs = self.root / "references"
        refs.mkdir()
        (refs / "receipts.md").write_text(
            "## R2 回执字段\n\n" + "中文" * 1500 + "\n", encoding="utf-8")
        data = json.loads(_run_cr(["rule", "R2", "--root", str(self.root),
                                   "--json"])[1])
        for item in data["matches"]:
            self.assertLessEqual(len(item["excerpt"].encode("utf-8")), 600)

    def test_receipt_pointer_points_to_summary(self):
        self.assertIn("ls --all", cr.RECEIPT_POINTER)
        self.assertNotIn("看全量回执", cr.RECEIPT_POINTER)


if __name__ == "__main__":
    unittest.main()
