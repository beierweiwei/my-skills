#!/usr/bin/env python3
"""规则批 T190/T194/T188/T193：模板/规则/命令入口的契约断言。

只读 grep + `dispatch.py start --help`，不改项目文件。
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import _support  # noqa: E402

SKILL = Path(__file__).resolve().parent.parent
SCRIPTS = SKILL / "scripts"


def read(rel: str) -> str:
    return (SKILL / rel).read_text(encoding="utf-8")


def _load_module(name: str, path: Path):
    spec = _support.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


dispatch = _load_module("dispatch_batch190", SCRIPTS / "dispatch.py")
guard = _load_module("guard_batch190", SCRIPTS / "crew-guard.py")


class Batch190194Test(unittest.TestCase):
    def test_helm_firstmate_use_crew_entries_only(self):
        # T190：编排查询只用 crew-* 入口，禁止内联 python 遍历编排数据
        for rel in ("templates/agents/_shared/helm.body.md",
                    "templates/agents/_shared/firstmate.body.md"):
            text = read(rel)
            self.assertIn("编排查询只用 `crew` 子命令入口", text, rel)
            self.assertIn("禁止临时 python/内联脚本", text, rel)
            self.assertIn("≤2KB", text, rel)

    def test_preflight_warns_inline_orchestration_query(self):
        # T190：preflight 会话项对「内联 python 查编排数据」warn（实现见 check_session_budget）
        pkg = SKILL / "crew_cli" / "ops" / "preflight"
        text = "".join(path.read_text(encoding="utf-8")
                       for path in sorted(pkg.glob("*.py")))
        self.assertIn("INLINE_QUERY_CMD_RE", text)
        self.assertIn("内联脚本查编排数据", text)

    def test_review_scope_skips_test_files_but_keeps_anti_padding(self):
        # T188：不逐条审 test 文件；反凑数底线保留
        text = read("references/review.md")
        self.assertIn("不逐条审 test 文件", text)
        self.assertIn("反凑数底线", text)
        self.assertIn("无断言、只测 mock、复制实现", text)
        adv = read("templates/playbooks/adversarial-review.md")
        self.assertIn("测试文件不逐条审实现", adv)

    def test_reviewer_slot_reuse_in_loop(self):
        # T193：评审循环 ≤3 轮保留 reviewer 工位；容量先回收 one-shot
        text = read("references/review.md")
        self.assertIn("评审循环工位复用", text)
        self.assertIn("reviewer 工位保留", text)
        self.assertIn("先回收 one-shot builder/runner", text)
        adv = read("templates/playbooks/adversarial-review.md")
        self.assertIn("reviewer 工位保留", adv)
        guard = "\n".join(p.read_text(encoding="utf-8") for p in sorted((SKILL / "crew_cli" / "guard").glob("*.py")))
        self.assertIn("评审循环中的 reviewer 工位保留", guard)

    def test_start_message_file_atomic_option(self):
        # T194 CASE 1：start --message-file 一次启动+首单入队
        proc = subprocess.run(
            [*_support.script_argv(SKILL / "scripts/dispatch.py"), "start", "--help"],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertIn("--message-file", proc.stdout)
        self.assertIn("首报后自动重投", proc.stdout)

    def test_guard_auto_flush_after_first_report(self):
        # T194 CASE 2：首报后 guard 自动重投一次，重投后不重复，无 queued no-op
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        queue_dir = Path(tmp.name) / "prompt-queue"
        queue_dir.mkdir()
        queue = queue_dir / "w-1.json"
        queue.write_text(json.dumps({
            "agent": "w-1",
            "messages": [{"message": "工单", "receipt_required": True}],
        }, ensure_ascii=False), encoding="utf-8")
        calls: list[list[str]] = []
        queued = {"w-1"}

        def dispatch_call(_root, argv):
            calls.append(list(argv))
            queue.unlink(missing_ok=True)
            return 0, "", ""

        ns = SimpleNamespace(
            helm="helm", root=Path(tmp.name),
            prompt_flush_last={}, prompt_flush_manual={},
            prompt_flush_failures={},
            log=lambda _msg: None,
            _queued_prompt_agents=lambda: set(queued),
            _prompt_queue_files=lambda _name: [queue] if queue.exists() else [],
            _prompt_queue_state=lambda _path, _now: "fresh",
            dispatch=dispatch_call,
        )
        agents = [{"name": "w-1", "agent_status": "idle"}]
        guard.Guard._flush_prompt_queues(ns, agents, set(), 1000.0)
        self.assertEqual([["prompt", "--agent", "w-1", "--flush"]], calls)
        guard.Guard._flush_prompt_queues(ns, agents, set(), 1001.0)
        self.assertEqual(1, len(calls), "队列已清，不得重复重投")
        queued.clear()
        guard.Guard._flush_prompt_queues(ns, agents, set(), 2000.0)
        self.assertEqual(1, len(calls), "无 queued 时 no-op")

    def test_ticket_template_defaults_end_to_end(self):
        # T194 CASE 3：工单默认端到端，仅硬门 blocked
        text = read("templates/playbooks/dispatch-preflight.md")
        self.assertIn("工单默认端到端", text)
        self.assertIn("仅业务行为变更/需新增授权/轮次到顶才 blocked", text)


class StartMessageParityTest(unittest.TestCase):
    """T194 P1-1：start --message-file 与 prompt 同样补 claim/读取预算。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.msg = self.root / "msg.md"

    def _args(self, text: str, *, with_read_budget: bool = False):
        self.msg.write_text(text, encoding="utf-8")
        return SimpleNamespace(message_file=str(self.msg), message=None,
                               no_require_receipt=True, compact=False,
                               with_read_budget=with_read_budget)

    def test_builder_gets_claim_without_default_budget(self):
        message, receipt_required = dispatch._start_first_message(
            self._args("## 边界\n任务类型：执行\n"), "builder", self.root)
        self.assertFalse(receipt_required)
        self.assertIn(dispatch.CLAIM_LINE, message)
        self.assertNotIn("【读取预算】", message)

    def test_builder_opt_in_read_budget(self):
        message, _ = dispatch._start_first_message(
            self._args("## 边界\n任务类型：执行\n", with_read_budget=True),
            "builder", self.root)
        self.assertIn(dispatch.READ_BUDGET_LINE, message)

    def test_custom_budget_not_duplicated(self):
        text = ("## 边界\n任务类型：执行\n"
                "读取预算：≤6 个文件；≤15 次工具调用；ctx≤40%\n")
        message, _ = dispatch._start_first_message(
            self._args(text), "builder", self.root)
        self.assertIn("读取预算：≤6 个文件", message)
        self.assertEqual(1, message.count("读取预算"))
        self.assertNotIn("【读取预算】", message)


if __name__ == "__main__":
    unittest.main()
