#!/usr/bin/env python3
"""T96 C0 / T107：交接包统一为 S1 快照首报，读取预算同源同措辞。

覆盖：
① 自动交接文案（`crew-guard.py:_handoff_send_brief`）与手交模板
   （`start-helm.sh` HANDOFF）指向 `crew-handoff.py read` + handoff-state 快照；
② 预算行统一为单流 ≤8.5KB / 多流 ≤9.5KB / 输出 ≤1KB，含「累计 >64KB 停手收口」；
③ 预算行不再残留读取范围条目（「单文件 >20KB 禁 Read」属读取范围）；
④ 接续剧本（`templates/playbooks/session-pickup.md`）同口径。
运行：python3 -m unittest discover -s tests -p 'test_t96_c0_handoff_pack.py'
"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GUARD = ROOT / "crew_cli" / "guard" / "handoff.py"
START = ROOT / "crew_cli" / "admin" / "start_helm.py"
PICKUP = ROOT / "templates" / "playbooks" / "session-pickup.md"


def handoff_brief_block() -> str:
    """截取 `_handoff_send_brief` 函数体（到下一个方法定义）。"""
    text = GUARD.read_text(encoding="utf-8")
    start = text.index("def _handoff_send_brief")
    end = text.index("def _handoff_finish", start)
    return text[start:end]


def budget_line(text: str) -> str:
    return next(line for line in text.splitlines() if "读取预算（硬" in line)


class HandoffPackUnifiedTest(unittest.TestCase):
    def test_guard_handoff_message_uses_snapshot_and_s1_budget(self):
        block = handoff_brief_block()
        self.assertIn("crew handoff read", block)
        self.assertIn("handoff-state.md", block)
        self.assertIn("handoff_read_bytes", block)
        self.assertIn("快照是唯一交接状态源", block)
        self.assertIn("只回「已收工单/无」", block)
        self.assertIn("不派新活", block)

    def test_guard_handoff_no_longer_points_to_brief_handover(self):
        block = handoff_brief_block()
        self.assertNotIn("--brief` 一屏", block)
        self.assertNotIn("--handover` 摘要", block)

    def test_start_helm_handoff_has_snapshot_and_s1_budget(self):
        text = START.read_text(encoding="utf-8")
        self.assertIn("crew handoff read", text)
        self.assertIn("handoff-state.md", text)
        self.assertNotIn("plan-status.py --digest --boot", text)
        line = budget_line(text)
        for item in ("单流 ≤8.5KB", "多流 ≤9.5KB", "输出 ≤1KB", "累计 >64KB 停手收口"):
            with self.subTest(item=item):
                self.assertIn(item, line)

    def test_session_pickup_points_to_boot_and_shared_budget(self):
        text = PICKUP.read_text(encoding="utf-8")
        # S1：接续剧本改快照协议；预算项统一指向 orchestration-core.md F11。
        self.assertIn("handoff-state.md", text)
        self.assertIn("快照", text)
        self.assertIn("handoff_read_bytes", text)
        self.assertIn("orchestration-core.md", text)
        self.assertIn("F11", text)
        core = (ROOT / "references" / "orchestration-core.md").read_text(
            encoding="utf-8")
        f11 = next(line for line in core.splitlines() if "**F11 " in line)
        for item in ("9.5KB", "8.5KB"):
            with self.subTest(item=item):
                self.assertIn(item, f11)

    def test_budget_lines_do_not_repeat_read_scope_item(self):
        """T107：>20KB 是读取范围条目，不得混进读取预算行。"""
        guard_line = budget_line(handoff_brief_block())
        self.assertNotIn(">20KB", guard_line)
        self.assertIn("单流 ≤8.5KB", guard_line)
        self.assertIn("多流 ≤9.5KB", guard_line)
        start_line = budget_line(START.read_text(encoding="utf-8"))
        self.assertNotIn(">20KB", start_line)
        self.assertIn("累计 >64KB 停手收口", start_line)
        pickup = PICKUP.read_text(encoding="utf-8")
        self.assertIn("读取预算", pickup)
        self.assertIn("F11", pickup)
        self.assertNotIn(">20KB", pickup)


if __name__ == "__main__":
    unittest.main(verbosity=2)
