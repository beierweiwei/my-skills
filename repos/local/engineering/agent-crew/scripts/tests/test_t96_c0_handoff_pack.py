#!/usr/bin/env python3
"""T96 C0：交接包统一为 `--digest --boot`，并带完整读取预算（五项）。

覆盖：
① 自动交接文案（`crew-guard.py:_handoff_send_brief`）指向 `--digest --boot`，
   写明 交接 ≤32KB / >20KB 禁 Read / 首报前 ≤2 命令且不派新活 /
   单条命令输出 ≤8KB / 状态查询每轮 ≤2 次；
② 手交模板（`start-helm.sh` HANDOFF）同口径；
③ 接续剧本（`templates/playbooks/session-pickup.md`）指向 `--digest --boot` 与预算。
运行：python3 -m unittest discover -s scripts/tests -p 'test_t96_c0_handoff_pack.py'
"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
GUARD = ROOT / "scripts" / "crew-guard.py"
START = ROOT / "scripts" / "start-helm.sh"
PICKUP = ROOT / "templates" / "playbooks" / "session-pickup.md"

BUDGET_KEYWORDS = (
    "--digest --boot",
    "≤32KB",
    ">20KB",
    "首报前 ≤2 命令",
    "单条命令输出 ≤8KB",
    "状态查询每轮 ≤2 次",
)


def handoff_brief_block() -> str:
    """截取 `_handoff_send_brief` 函数体（到下一个方法定义）。"""
    text = GUARD.read_text(encoding="utf-8")
    start = text.index("def _handoff_send_brief")
    end = text.index("def _handoff_finish", start)
    return text[start:end]


class HandoffPackUnifiedTest(unittest.TestCase):
    def test_guard_handoff_message_has_boot_and_budget(self):
        block = handoff_brief_block()
        for keyword in BUDGET_KEYWORDS:
            with self.subTest(keyword=keyword):
                self.assertIn(keyword, block)
        self.assertIn("不派新活", block)

    def test_guard_handoff_no_longer_points_to_brief_handover(self):
        block = handoff_brief_block()
        self.assertNotIn("--brief` 一屏", block)
        self.assertNotIn("--handover` 摘要", block)

    def test_start_helm_handoff_has_boot_and_budget(self):
        text = START.read_text(encoding="utf-8")
        for keyword in BUDGET_KEYWORDS:
            with self.subTest(keyword=keyword):
                self.assertIn(keyword, text)

    def test_session_pickup_points_to_boot_and_budget(self):
        text = PICKUP.read_text(encoding="utf-8")
        for keyword in BUDGET_KEYWORDS:
            with self.subTest(keyword=keyword):
                self.assertIn(keyword, text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
