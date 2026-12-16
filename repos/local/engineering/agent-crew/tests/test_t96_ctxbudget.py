#!/usr/bin/env python3
"""T96 Phase A：BOOT 读取预算行（C1）+ preflight 会话读量/首报检查（C3）。

C1：`plan-status.py --digest --boot` 的 BOOT 段含读取预算行；字节裁剪后仍在。
C3：`crew-preflight.py` 新增「会话读量 + 首报」检查（warn 不阻断）：
    - 累计 tool_result >64KB → warn
    - 首报（带 `--handoff-read-bytes` 的回执命令）前 Bash >4 条 → warn
    - 首报前出现 `dispatch.py prompt|start` → warn
    - 无首报回执（非交接会话）→ 跳过首报前检查，只报读量
    - 正常不报；定位失败/非 claude 会话标不可用，不影响退出码
运行：python3 -m unittest discover -s tests -p 'test_t96_ctxbudget.py'
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _support  # noqa: E402
from test_2234_digest import (
    make_repo,
    portfolio_body,
    ps,
    run,
    section,
    stream_body,
)

_SCRIPTS = Path(__file__).resolve().parent.parent


def _load_module(name: str, path: Path):
    spec = _support.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


pf = _load_module("crew_preflight_t96", _SCRIPTS / "crew-preflight.py")

BUDGET_LINE = (
    "- 本会话读取预算：交接 ≤32KB；开工后单条命令输出 ≤8KB；"
    "状态查询每轮 ≤2 次；累计 >64KB 停手收口；首报前 ≤2 命令且不派新活")


# ---------------------------------------------------------------------------
# C1：BOOT 预算行
# ---------------------------------------------------------------------------


class BootBudgetLineTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.root = make_repo(
            self.tmp,
            {
                "portfolio": portfolio_body([".planning/stream-a/task_plan.md"]),
                "stream-a": stream_body(
                    [("阶段一", "in_progress")], next_step="- [ ] 下一步"),
            },
        )

    def test_boot_has_budget_line(self):
        rc, out, err = run(self.root, "--digest", "--boot")
        self.assertEqual(0, rc, err)
        boot = section(out, "## 0. BOOT")
        self.assertIn(BUDGET_LINE, boot)
        # 首屏预算行置于 BOOT 段首，优先级最高。
        first_business = next(
            line for line in boot.splitlines() if line.strip()
            and not line.startswith("## "))
        self.assertEqual(BUDGET_LINE, first_business)

    def test_budget_line_survives_truncation(self):
        captains = [
            f"| C{i:02d} | 待拍板 " + "题" * 300 + " | P0 | — | 需 Captain 决策 |"
            for i in range(1, 13)
        ]
        heavy = make_repo(
            self.tmp / "heavy",
            {
                "portfolio": portfolio_body(
                    [".planning/stream-a/task_plan.md"], captain_rows=captains),
                "stream-a": stream_body(
                    [("阶段一", "in_progress")], next_step="超长 " + "推" * 4000),
            },
            progress="# Progress\n\n## 自动驾驶里程\n\n"
                     + "\n".join(f"- 2026-11-{i:02d} " + "z" * 3000 for i in range(1, 15))
                     + "\n",
        )
        rc, out, err = run(heavy, "--digest", "--boot")
        self.assertEqual(0, rc, err)
        self.assertLessEqual(len(out.encode("utf-8")), ps.DIGEST_MAX_BYTES)
        self.assertIn(BUDGET_LINE, section(out, "## 0. BOOT"))

    def test_plain_digest_has_no_budget_line(self):
        rc, out, err = run(self.root, "--digest")
        self.assertEqual(0, rc, err)
        self.assertNotIn(BUDGET_LINE, out)


# ---------------------------------------------------------------------------
# C3：会话读量 / 首报统计（纯函数 + 检查项）
# ---------------------------------------------------------------------------


def assistant_use(tool_id: str, name: str, payload: dict) -> dict:
    return {"type": "assistant", "message": {
        "role": "assistant", "content": [
            {"type": "tool_use", "id": tool_id, "name": name, "input": payload}]}}


def bash_use(tool_id: str, command: str) -> dict:
    return assistant_use(tool_id, "Bash", {"command": command})


def tool_result(tool_id: str, text: str) -> dict:
    return {"type": "user", "message": {
        "role": "user", "content": [
            {"type": "tool_result", "tool_use_id": tool_id, "content": text}]}}


def first_report() -> dict:
    """crew-helm 首报回执（协议硬要求 `--handoff-read-bytes`），是检查的机械锚点。"""
    return bash_use(
        "report",
        "python3 scripts/crew-msg.py write --from helm --runtime claude "
        "--task handoff-20261129 --status done --handoff-read-bytes 7960 "
        "--summary 首报")


class SessionSummaryTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def write(self, records: list[dict]) -> Path:
        path = self.tmp / "session.jsonl"
        path.write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records),
            encoding="utf-8")
        return path

    def test_large_output_warns(self):
        path = self.write([
            bash_use("t1", "grep x big.log"),
            tool_result("t1", "y" * (70 * 1024)),
        ])
        summary = pf.summarize_session(path)
        self.assertEqual(70 * 1024, summary["tool_bytes"])
        check = pf.check_session_budget(path)
        self.assertTrue(check["available"])
        self.assertFalse(check["ok"], check)
        self.assertIn("70.0KB", check["value"])
        self.assertIn(">64KB", check["detail"])

    def test_inline_orchestration_query_warns(self):
        path = self.write([
            bash_use("q1", "python3 -c \"import glob;"
                           "print(glob.glob('.crew/runtime/inbox/*'))\""),
            tool_result("q1", "ok"),
        ])
        check = pf.check_session_budget(path)
        self.assertFalse(check["ok"], check)
        self.assertIn("内联脚本查编排数据", check["detail"])

    def test_duplicate_tool_result_counts_max_once(self):
        path = self.write([
            bash_use("t1", "echo hi"),
            tool_result("t1", "a" * 100),
            tool_result("t1", "a" * 100),
        ])
        summary = pf.summarize_session(path)
        self.assertEqual(100, summary["tool_bytes"])

    def test_commands_before_first_report_warn(self):
        records = []
        for i in range(5):
            records += [bash_use(f"t{i}", f"echo {i}"), tool_result(f"t{i}", "ok")]
        records.append(first_report())
        path = self.write(records)
        summary = pf.summarize_session(path)
        self.assertEqual(5, summary["commands_before_report"])
        self.assertTrue(summary["first_report_seen"])
        check = pf.check_session_budget(path)
        self.assertFalse(check["ok"], check)
        self.assertIn("首报前命令 5", check["value"])
        self.assertIn(">4", check["detail"])

    def test_dispatch_before_first_report_warns(self):
        path = self.write([
            bash_use("t1", "python3 scripts/dispatch.py prompt --task X --text hi"),
            tool_result("t1", "ok"),
            first_report(),
        ])
        summary = pf.summarize_session(path)
        self.assertTrue(summary["dispatch_before_report"])
        check = pf.check_session_budget(path)
        self.assertFalse(check["ok"], check)
        self.assertIn("首报前派单：是", check["value"])
        self.assertIn("dispatch.py prompt", check["detail"])

    def test_dispatch_help_not_counted(self):
        path = self.write([
            bash_use("t1", "python3 scripts/dispatch.py prompt --help 2>&1 | head -50"),
            bash_use("t2", "python3 scripts/dispatch.py start --help"),
            bash_use("h1", "python3 scripts/crew-read.py history 关键词"),
            first_report(),
        ])
        summary = pf.summarize_session(path)
        self.assertFalse(summary["dispatch_before_report"])
        self.assertTrue(pf.check_session_budget(path)["ok"])

    def test_commands_after_first_report_not_counted(self):
        path = self.write([
            bash_use("t1", "git status"), tool_result("t1", "clean"),
            first_report(),
            bash_use("t2", "make test"), tool_result("t2", "ok"),
        ])
        summary = pf.summarize_session(path)
        self.assertEqual(1, summary["commands_before_report"])
        self.assertEqual(3, summary["command_total"], "总数含首报回执命令")

    def test_normal_session_ok(self):
        path = self.write([
            bash_use("t1", "git status"), tool_result("t1", "clean"),
            bash_use("t2", "ls"), tool_result("t2", "a\nb"),
            bash_use("h1", "python3 scripts/crew-read.py history 关键词"),
            first_report(),
            bash_use("t3", "make test"), tool_result("t3", "ok"),
        ])
        summary = pf.summarize_session(path)
        self.assertEqual(3, summary["commands_before_report"])
        self.assertFalse(summary["dispatch_before_report"])
        check = pf.check_session_budget(path)
        self.assertTrue(check["ok"], check)
        self.assertIn("首报前命令 3", check["value"])
        self.assertIn("首报前派单：无", check["value"])

    def test_without_handoff_receipt_skips_first_report_check(self):
        records = [bash_use(f"t{i}", "echo x") for i in range(6)]
        records += [tool_result(f"t{i}", "ok") for i in range(6)]
        path = self.write(records)
        check = pf.check_session_budget(path)
        self.assertIn("未检测到首报回执", check["value"])
        self.assertNotIn("首报前命令", check["value"])
        self.assertTrue(check["ok"], "非交接会话不因命令数告警，只报读量")

    def test_missing_transcript_unavailable(self):
        check = pf.check_session_budget(self.tmp / "nope.jsonl")
        self.assertFalse(check["available"])
        self.assertFalse(check["ok"])
        self.assertIn("不可用", check["value"])


class LocateSessionTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "repo"
        self.root.mkdir()
        self.projects = self.tmp / "projects"
        self.projects.mkdir()

    def _agent(self, pane: str, session: str, agent: str = "claude") -> dict:
        return {"pane_id": pane, "agent": agent,
                "agent_session": {"agent": agent, "kind": "id",
                                  "source": f"herdr:{agent}", "value": session}}

    def test_locates_current_pane_session(self):
        slug = pf.crew_gitops.slug_of(self.root.resolve())
        folder = self.projects / slug
        folder.mkdir()
        target = folder / "sess-1.jsonl"
        target.write_text("", encoding="utf-8")
        path, reason = pf.locate_session_transcript(
            self.root, projects_dir=self.projects, pane_id="p1",
            agents=[self._agent("p1", "sess-1"), self._agent("p2", "sess-2")])
        self.assertEqual(target, path)
        self.assertEqual("", reason)

    def test_non_claude_session_unavailable(self):
        path, reason = pf.locate_session_transcript(
            self.root, projects_dir=self.projects, pane_id="p1",
            agents=[self._agent("p1", "sess-1", agent="qoder")])
        self.assertIsNone(path)
        self.assertIn("qoder", reason)

    def test_missing_pane_unavailable(self):
        path, reason = pf.locate_session_transcript(
            self.root, projects_dir=self.projects, pane_id="",
            agents=[self._agent("p1", "sess-1")])
        self.assertIsNone(path)
        self.assertIn("HERDR_PANE_ID", reason)


class SessionCheckWiringTest(unittest.TestCase):
    def test_collect_checks_has_session_item(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = make_repo(
            Path(tmp.name),
            {
                "portfolio": portfolio_body([".planning/stream-a/task_plan.md"]),
                "stream-a": stream_body([("阶段一", "in_progress")],
                                        next_step="- [ ] 下一步"),
            },
        )
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HERDR_PANE_ID", None)
            checks, _crew, _err = pf.collect_checks(root, 7200)
        ids = [item.get("id") for item in checks]
        self.assertIn("session", ids)
        session_check = next(item for item in checks if item.get("id") == "session")
        self.assertFalse(session_check["available"])
        # warn/不可用不阻断：main 的 healthy 口径不变
        self.assertIn("会话读量", pf.TITLES["session"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
