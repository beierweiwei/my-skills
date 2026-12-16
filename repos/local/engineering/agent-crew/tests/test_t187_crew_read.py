#!/usr/bin/env python3
"""T187/FB-119：统一读入口（角色/规则/回执/证据/任务摘要）与直读检测。

- 角色摘要 ≤2KB + 章节行号索引；`--section` 可取原文片段；
- 规则按编号优先命中唯一正文标题，输出 ≤1KB；
- 回执/证据/任务摘要 ≤2KB，任务每句 ≤40 字且 ≤10 条；
- preflight 统计本会话 Read 大文件（>20KB）与首报前直读数，warn 并列出路径。
"""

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

import _support  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent


def _load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cr = _load("crew_read_t187", "crew-read.py")
pf = _load("crew_preflight_t187", "crew-preflight.py")

ROLE_TEXT = """---
name: crew-builder
description: 测试 Builder：只执行工单。
---
# Builder

## 引用
- 引用：`references/receipts.md`。

## 职责边界
- 做：只执行指派工单，按需求实现。
- 不做：不拆任务、不派活、不合并。

## 动作清单
1. 开工读 AGENTS、CONTEXT、需求与工单，先梳理现状，不新建平行文件。
2. 先复现/先红；只改工单范围；扩围先 AMEND；范围外只报不修。
3. 写前声明占用；完成写全回执；工位处置写明关闭或保留。

## 上下文与工位
- ctx 达阈值完成当前切片即停。
"""


def _run(args: list[str]) -> tuple[int, str]:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = cr.main(args)
    return code, buffer.getvalue()


def _json_run(args: list[str]) -> dict:
    code, out = _run([*args, "--json"])
    assert code == 0, out
    return json.loads(out)


class CrewReadTest(unittest.TestCase):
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
        role = self.root / ".claude/agents/crew-builder.md"
        role.parent.mkdir(parents=True)
        role.write_text(ROLE_TEXT, encoding="utf-8")
        self.role = role

    def test_role_summary_size_and_pointer(self):
        data = _json_run(["role", str(self.role), "--root", str(self.root)])
        self.assertLessEqual(len(data["text"].encode("utf-8")), cr.ROLE_MAX_BYTES)
        # 2.2.109/P0：去章节索引，只留动作/职责 + 指针
        self.assertNotIn("[章节索引]", data["text"])
        self.assertIn("--section", data["text"])
        self.assertTrue(any(item["title"] == "职责边界" for item in data["sections"]))
        self.assertIn("L", data["text"])

    def test_role_section_reads_raw(self):
        code, out = _run(["role", str(self.role), "--section", "动作清单",
                          "--root", str(self.root)])
        self.assertEqual(0, code, out)
        self.assertIn("写前声明占用", out)
        self.assertNotIn("上下文与工位", out)

    def test_role_summary_truncates_large_role(self):
        sections = ("引用", "职责边界", "动作清单", "上下文与工位")
        body = ["---", "name: crew-builder", "description: 测试。", "---", "# Builder", ""]
        for section in sections:
            body += [f"## {section}"]
            body += [f"- 超长条目{i}" + "x" * 400 for i in range(8)]
            body.append("")
        self.role.write_text("\n".join(body), encoding="utf-8")
        data = _json_run(["role", str(self.role), "--root", str(self.root)])
        # 2.2.109/P0：摘要瘦身（4 动作 + 3 职责）后不再必然截断，但必须 ≤2KB
        self.assertLessEqual(len(data["text"].encode("utf-8")), cr.ROLE_MAX_BYTES)

    def test_role_summary_still_truncates_very_long_role(self):
        # 2.2.109 评审 P2-6：超长角色（中文 3B/字）仍必须硬截断并给 --section 指针
        body = ["---", "name: crew-builder", "description: 测试。", "---", "# Builder", ""]
        for section in ("职责边界", "动作清单"):
            body += [f"## {section}"]
            body += [f"- 超长条目{i}" + "长" * 400 for i in range(8)]
            body.append("")
        self.role.write_text("\n".join(body), encoding="utf-8")
        data = _json_run(["role", str(self.role), "--root", str(self.root)])
        self.assertTrue(data["truncated"])
        self.assertLessEqual(len(data["text"].encode("utf-8")), cr.ROLE_MAX_BYTES)
        self.assertIn("--section", data["text"])

    def test_rule_prefers_unique_heading(self):
        refs = self.root / "references"
        refs.mkdir()
        (refs / "aaa.md").write_text("# 别处\n\n- **R2 只是被引用**：内容。\n",
                                     encoding="utf-8")
        (refs / "receipts.md").write_text(
            "## R2 回执字段（一次性写全）\n\n必填字段说明。" + "x" * 2000 + "\n"
            "## 下一节\n- 其它。\n", encoding="utf-8")
        data = _json_run(["rule", "R2", "--root", str(self.root)])
        code, text = _run(["rule", "R2", "--root", str(self.root)])
        self.assertEqual(0, code, text)
        self.assertLessEqual(len(text.encode("utf-8")), cr.RULE_MAX_BYTES)
        self.assertTrue(data["truncated"])
        self.assertEqual("receipts.md", data["matches"][0]["file"])
        self.assertIn("R2 回执字段", data["matches"][0]["heading"])

    def test_rule_keyword_hits(self):
        refs = self.root / "references"
        refs.mkdir()
        (refs / "review.md").write_text("## D7 审查\n关键词契约在此。\n",
                                        encoding="utf-8")
        data = _json_run(["rule", "关键词契约", "--root", str(self.root)])
        self.assertEqual("review.md", data["matches"][0]["file"])

    def test_receipt_summary_size(self):
        inbox = self.root / ".crew/runtime/inbox"
        inbox.mkdir(parents=True)
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        receipt = {
            "receipt_id": "r-0", "from": "builder", "runtime": "claude",
            "task": "T187", "status": "done", "commit": "", "changed_files": [],
            "evidence": [], "work_slot": "w1", "findings": [],
            "summary": "摘要" * 80, "ts": now,
        }
        (inbox / "r-0.json").write_text(
            json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
        data = _json_run(["receipt", "--root", str(self.root), "--since", "24h"])
        code, text = _run(["receipt", "--root", str(self.root), "--since", "24h"])
        self.assertEqual(0, code, text)
        self.assertEqual(1, data["count"])
        self.assertLessEqual(len(text.encode("utf-8")), cr.RECEIPT_MAX_BYTES)
        self.assertEqual(1, data["task_counts"]["T187"])
        self.assertEqual(1, data["status_counts"]["done"])

    def test_evidence_summary_and_reuse(self):
        folder = self.root / "docs/evidence/t187"
        folder.mkdir(parents=True)
        original = folder / "a.md"
        original.write_text("# 结论\n\n内容。\n", encoding="utf-8")
        (folder / "a-copy.md").write_text(original.read_text(encoding="utf-8"),
                                          encoding="utf-8")
        data = _json_run(["evidence", "docs/evidence/t187/a.md", "--root", str(self.root)])
        code, text = _run(["evidence", "docs/evidence/t187/a.md", "--root", str(self.root)])
        self.assertEqual(0, code, text)
        self.assertLessEqual(len(text.encode("utf-8")), cr.EVIDENCE_MAX_BYTES)
        self.assertEqual("# 结论", data["first_line"])
        self.assertGreater(data["size"], 0)
        self.assertTrue(any("a-copy.md" in item for item in data["reused"]))

    def test_task_rows_limited_and_clipped(self):
        (self.root / ".planning/portfolio").mkdir()
        (self.root / ".planning/portfolio/task_plan.md").write_text(
            "# 总览\n\n## Goal\n目标。\n\n## Next Step\n推进。\n\n## Phases\n\n"
            "### Phase 1: stream-a\n- plan: `.planning/stream-a/task_plan.md`\n"
            "**Status:** pending\n", encoding="utf-8")
        (self.root / ".planning/stream-a").mkdir()
        (self.root / ".planning/stream-a/task_plan.md").write_text(
            "# 流 A\n\n## Goal\n目标。\n\n## Next Step\n- [ ] 下一步非常长的描述"
            + "长" * 80 + "\n\n## Phases\n\n### Phase 1: 阶段一\n**Status:** pending\n",
            encoding="utf-8")
        data = _json_run(["task", "--root", str(self.root)])
        code, text = _run(["task", "--root", str(self.root)])
        self.assertEqual(0, code, text)
        self.assertLessEqual(len(data["rows"]), cr.TASK_MAX_ITEMS)
        self.assertTrue(all(len(row) <= cr.TASK_LINE_CHARS for row in data["rows"]))
        self.assertLessEqual(len(text.encode("utf-8")), cr.TASK_MAX_BYTES)


def _assistant_tool(tool_id: str, name: str, payload: dict) -> dict:
    return {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": tool_id, "name": name, "input": payload}]}}


def _tool_result(tool_id: str, content: str) -> dict:
    return {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": tool_id, "content": content}]}}


class DirectReadTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def _write(self, records: list[dict]) -> Path:
        path = self.tmp / "session.jsonl"
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n"
                                for r in records), encoding="utf-8")
        return path

    def test_large_read_warns_and_lists_path(self):
        path = self._write([
            _assistant_tool("r1", "Read", {"file_path": "/big/report.md"}),
            _tool_result("r1", "x" * (25 * 1024)),
        ])
        summary = pf.summarize_session(path)
        self.assertEqual(1, summary["read_total"])
        self.assertIn("/big/report.md", summary["large_reads"])
        check = pf.check_session_budget(path)
        self.assertFalse(check["ok"], check)
        self.assertIn("直读大文件 1 个", check["detail"])
        self.assertIn("/big/report.md", check["detail"])

    def test_reads_before_report_warn(self):
        records = []
        for index in range(4):
            records += [_assistant_tool(f"r{index}", "Read", {"file_path": f"/f{index}.md"}),
                        _tool_result(f"r{index}", "ok")]
        records.append(_assistant_tool("b1", "Bash", {
            "command": "python3 scripts/crew-msg.py write --from x --runtime claude "
                       "--task t --status done --summary 首报"}))
        records.append(_tool_result("b1", "ok"))
        path = self._write(records)
        summary = pf.summarize_session(path)
        self.assertEqual(4, summary["reads_before_report"])
        check = pf.check_session_budget(path)
        self.assertFalse(check["ok"], check)
        self.assertIn("首报前直读文件 4 >3", check["detail"])

    def test_small_reads_ok(self):
        path = self._write([
            _assistant_tool("r1", "Read", {"file_path": "/small.md"}),
            _tool_result("r1", "ok"),
        ])
        check = pf.check_session_budget(path)
        self.assertTrue(check["ok"], check)

    def test_preflight_text_shows_read_alert(self):
        check = {"id": "session", "title": "会话读量 + 首报", "available": True,
                 "ok": False, "value": "直读 1 个", "source": "-",
                 "detail": "直读大文件 1 个（>20KB）：/big/report.md（25.0KB）"}
        text = pf.render_text(self.tmp, None, "", [check])
        self.assertIn("告警：直读大文件 1 个", text)
        self.assertIn("/big/report.md", text)


class FirstInjectSummaryTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.dispatch = _load("dispatch_t187", "dispatch.py")
        import crew_cli.ops.read as read_cli
        self.read_cli = read_cli

    def test_missing_script_degrades_empty(self):
        from unittest import mock
        with mock.patch.object(self.read_cli, "main",
                               side_effect=RuntimeError("read unavailable")):
            self.assertEqual(
                "", self.dispatch.first_inject_summary(self.root, "builder"))

    def test_runs_role_and_task_scripts(self):
        from unittest import mock
        calls: list[list[str]] = []

        def fake(argv):
            calls.append(list(argv))
            print("SUMMARY:" + argv[0])
            return 0

        with mock.patch.object(self.read_cli, "main", side_effect=fake):
            summary = self.dispatch.first_inject_summary(self.root, "builder")
        self.assertIn("SUMMARY:role", summary)
        self.assertIn("SUMMARY:task", summary)
        self.assertEqual(["role", "task"], [c[0] for c in calls])
        self.assertIn("--runtime", calls[0])


if __name__ == "__main__":
    unittest.main()
