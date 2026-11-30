#!/usr/bin/env python3
"""T90：crew-rules 索引 F14 标签与 review.md 正文口径同步。

覆盖：
1. 索引行使用「证据门槛分级」，与 review.md 的 F14 标题一致；
2. F14 正文使用 P0/P1/P2 三档，不残留旧「建议级」/「阻断/建议」口径。

运行：python3 -m unittest scripts.tests.test_t90_f14_docs
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent.parent


class F14WordingTest(unittest.TestCase):
    def test_index_label_matches_f14_title(self):
        index = (SKILL_ROOT / "references/crew-rules.md").read_text(encoding="utf-8")
        self.assertIn("证据门槛分级", index)

    def test_review_f14_uses_p0p1p2_only(self):
        review = (SKILL_ROOT / "references/review.md").read_text(encoding="utf-8")
        self.assertIn("**F14 证据门槛分级**", review)
        self.assertIn("P0/P1/P2", review)
        self.assertIsNone(
            re.search(r"建议级|阻断/建议|降「建议」", review),
            "F14 不得残留旧分级词")


if __name__ == "__main__":
    unittest.main()
