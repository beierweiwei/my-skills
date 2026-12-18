#!/usr/bin/env python3
"""2.2.28 FB-041/048(a)+FB-057③：worker（runner/scout）模板「报告+回执成对」防回退。

背景（FB-041/048(a) 复发 + FB-057③）：reviewer 模板 2.2.18 已加「报告落盘后
立即发回执」硬门槛（test_2218_fb041_receipt_pairing.py），但 runner/scout
只写「完成后按 R2 字段写回执」——报告落盘≠回执已发，scout/runner 仍出现
「报告落盘、无回执、firstmate 追要」的复发。FB-057③ 将 scout/runner 回执
纪律与 FB-041/048(a) 合并实施。

钉死契约（三栈 qoder/opencode/claude 同改；S1–S3 重写后共享正文
`templates/agents/_shared/*.body.md` 被三栈 include，措辞映射为新正文等价表述）：
1. runner/scout 动作清单含「完成门槛（硬）：报告落盘后立即发回执」+「成对」+
   「未完成」硬门槛措辞；
2. reviewer 三栈保持既有硬门槛（防回退）：立即回执、报告+回执成对、缺回执视为
   评审未完成；
3. 位置约束：runner/scout 均钉在动作清单条目 4 内、reviewer 钉在条目 5 内，
   防文本漂移到无关段落。
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

import template_loader

REPO_ROOT = Path(__file__).resolve().parent.parent

STACKS = ("qoder", "opencode", "claude")
PAIR_NEEDLE = "报告落盘后立即发回执"
PAIRING_NEEDLE = "成对"
GATE_NEEDLE = "完成门槛（硬）"
INCOMPLETE_NEEDLE = "未完成"
NUMBERED_ITEM = re.compile(r"^(\d+)\. ", re.MULTILINE)


def read(rel: str) -> str:
    return template_loader.read_template(rel, REPO_ROOT)


def action_item(text: str, number: str) -> str:
    """取动作清单第 number 条正文（到下一个编号条目或文档尾），防漂移。"""
    begin = text.find("## 动作清单")
    if begin < 0:
        raise AssertionError("缺少「## 动作清单」章节")
    marker = re.search(rf"^{number}\. ", text[begin:], re.MULTILINE)
    if marker is None:
        raise AssertionError(f"动作清单缺少条目 {number}")
    start = begin + marker.start()
    rest = text[start + len(f"{number}. "):]
    nxt = NUMBERED_ITEM.search(rest)
    return rest[:nxt.start()] if nxt else rest


class Fb041WorkerReceiptPairingTest(unittest.TestCase):
    def test_runner_and_scout_have_pairing_gate_in_all_stacks(self):
        for stack in STACKS:
            for role in ("runner", "scout"):
                with self.subTest(stack=stack, role=role):
                    text = read(f"templates/agents/_shared/{role}.body.md")
                    # S3 共享正文：runner/scout 完成门槛均在动作清单条目 4。
                    item = action_item(text, "4")
                    self.assertIn(PAIR_NEEDLE, item,
                                  f"{stack}/{role} 条目缺「{PAIR_NEEDLE}」")
                    self.assertIn(PAIRING_NEEDLE, item,
                                  f"{stack}/{role} 条目缺「{PAIRING_NEEDLE}」")
                    self.assertIn(GATE_NEEDLE, item,
                                  f"{stack}/{role} 条目缺「{GATE_NEEDLE}」")
                    self.assertIn(INCOMPLETE_NEEDLE, item,
                                  f"{stack}/{role} 条目缺「{INCOMPLETE_NEEDLE}」")

    def test_reviewer_keeps_existing_pairing_gate(self):
        for stack in STACKS:
            with self.subTest(stack=stack):
                text = read(f"templates/agents/_shared/reviewer.body.md")
                item = action_item(text, "5")
                self.assertIn(PAIR_NEEDLE, item)
                self.assertIn("报告+回执成对", item)
                self.assertIn("缺回执视为评审未完成", item)
                self.assertIn(GATE_NEEDLE, item)

    def test_gates_live_in_action_list_not_prose(self):
        """硬门槛措辞必须在动作清单条目内，不得漂移到引用/边界等叙述段。"""
        for stack in STACKS:
            for role in ("runner", "scout"):
                with self.subTest(stack=stack, role=role):
                    text = read(f"templates/agents/_shared/{role}.body.md")
                    begin = text.find("## 动作清单")
                    body = text[begin:] if begin >= 0 else ""
                    self.assertIn(PAIR_NEEDLE, body)
                    self.assertIn(PAIRING_NEEDLE, body)
                    self.assertIn(GATE_NEEDLE, body)
                    self.assertIn(INCOMPLETE_NEEDLE, body)


if __name__ == "__main__":
    unittest.main()
