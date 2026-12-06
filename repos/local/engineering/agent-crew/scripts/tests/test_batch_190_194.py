#!/usr/bin/env python3
"""规则批 T190/T194/T188/T193：模板/规则/命令入口的契约断言。

只读 grep + `dispatch.py start --help`，不改项目文件。
"""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent.parent


def read(rel: str) -> str:
    return (SKILL / rel).read_text(encoding="utf-8")


class Batch190194Test(unittest.TestCase):
    def test_helm_firstmate_use_crew_entries_only(self):
        # T190：编排查询只用 crew-* 入口，禁止内联 python 遍历编排数据
        for rel in ("templates/agents/_shared/helm.body.md",
                    "templates/agents/_shared/firstmate.body.md"):
            text = read(rel)
            self.assertIn("编排查询只用 crew-* 入口", text, rel)
            self.assertIn("禁止临时 python/内联脚本", text, rel)
            self.assertIn("≤2KB", text, rel)

    def test_preflight_warns_inline_orchestration_query(self):
        # T190：preflight 会话项对「内联 python 查编排数据」warn（实现见 check_session_budget）
        text = read("scripts/crew-preflight.py")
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
        guard = read("scripts/crew-guard.py")
        self.assertIn("评审循环中的 reviewer 工位保留", guard)

    def test_start_message_file_atomic_option(self):
        # T194 CASE 1：start --message-file 一次启动+首单入队
        proc = subprocess.run(
            [sys.executable, str(SKILL / "scripts/dispatch.py"), "start", "--help"],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertIn("--message-file", proc.stdout)
        self.assertIn("首报后自动重投", proc.stdout)

    def test_guard_auto_flush_after_first_report(self):
        # T194 CASE 2：首报后 guard 自动重投排队消息（非手工 --flush）
        text = read("scripts/crew-guard.py")
        self.assertIn("_flush_prompt_queues", text)
        self.assertIn('["prompt", "--agent", name, "--flush"]', text)

    def test_ticket_template_defaults_end_to_end(self):
        # T194 CASE 3：工单默认端到端，仅硬门 blocked
        text = read("templates/playbooks/dispatch-preflight.md")
        self.assertIn("工单默认端到端", text)
        self.assertIn("仅业务行为变更/需新增授权/轮次到顶才 blocked", text)


if __name__ == "__main__":
    unittest.main()
