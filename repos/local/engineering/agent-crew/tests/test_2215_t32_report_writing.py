#!/usr/bin/env python3
"""2.2.15 T32 报告落盘方式防回退断言（FB-029；2.2.21 随 FB-046 改版）。

统一口径：报告/运行记录落盘禁止正文进 Bash 命令文本（heredoc/echo/printf
均算）；qoder 走 `crew-write.py --from-transcript`，claude 走 crew-claude.py
stdout，opencode/有 Write 角色用 Write，无 Write 且 transcript 不可用才按
分段预算兜底。新会话按此口径落盘不触发 Qoder 权限弹窗、不卡住 verifier/会话。

覆盖落点（S2/S3 瘦身后「报告落盘统一口径」唯一正文在 `references/receipts.md`）：
- `templates/playbooks/release.md`：退出条件指针 + Phase 8 报告/回执成对与 R2 回执；
- `templates/playbooks/maintain-verification.md`：运行记录落盘通道指针；
- `templates/_templates/ticket.md`：回执要求段落（只留 receipts R2 指针）；
- `templates/agents/{qoder,opencode}/{firstmate,reviewer,runner}.md`：动作清单
  （firstmate/runner 留 receipts「回执与证据落点」指针；reviewer 只读、无 Write，
  保留紧凑落盘条款 + receipts 指针 + `crew report write` 落盘命令）。

反向断言：目标文档不得引入示例性无引号 heredoc（含注释），只允许
单引号 heredoc 口径的文字描述，不提供代码示例。
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

import template_loader

REPO_ROOT = Path(__file__).resolve().parent.parent

# S2 后唯一正文迁到 references/receipts.md「报告落盘统一口径」；模板只留指针/签名。
CLAUSE = (
    "禁止正文进 Bash 命令文本（heredoc/echo/printf 均算）；"
    "qoder 用 `crew write --from-transcript`，claude 走 `crew claude` stdout，"
    "opencode/有 Write 角色用 Write，无 Write 且 transcript 不可用才分段兜底；"
    "审批等待不自救，检测归 guard 卡死检测"
)

TARGETS = (
    "templates/playbooks/release.md",
    "templates/playbooks/maintain-verification.md",
    "templates/_templates/ticket.md",
    "templates/agents/qoder/firstmate.md",
    "templates/agents/qoder/reviewer.md",
    "templates/agents/qoder/runner.md",
    "templates/agents/opencode/firstmate.md",
    "templates/agents/opencode/reviewer.md",
    "templates/agents/opencode/runner.md",
)

ROLE_TARGETS = (
    "templates/agents/qoder/firstmate.md",
    "templates/agents/qoder/reviewer.md",
    "templates/agents/qoder/runner.md",
    "templates/agents/opencode/firstmate.md",
    "templates/agents/opencode/reviewer.md",
    "templates/agents/opencode/runner.md",
)
FIRSTMATE_TARGETS = tuple(rel for rel in ROLE_TARGETS if rel.endswith("firstmate.md"))
REVIEWER_TARGETS = tuple(rel for rel in ROLE_TARGETS if rel.endswith("reviewer.md"))
RUNNER_TARGETS = tuple(rel for rel in ROLE_TARGETS if rel.endswith("runner.md"))
# S2/S3：报告落盘统一口径唯一正文在 references/receipts.md，模板/剧本只留指针。
CLAUSE_OWNER = "references/receipts.md"
LANDING_POINTER = "落盘通道见 `references/receipts.md`「回执与证据落点」"
RELEASE_POINTER = "报告落盘口径见 `maintain-verification.md`"
REVIEWER_SIGNATURES = (
    "禁止正文进 Bash 命令文本",
    "references/receipts.md",
    "回执与证据落点",
    "crew report write --path",
    "report:<路径>",
)

# 无引号 heredoc 模式（定界符未加引号）；加引号定界符属允许口径，不匹配。
UNQUOTED_HEREDOC = re.compile("<" + r"<-?\s*([A-Za-z_][A-Za-z0-9_]*)")


def read(rel: str) -> str:
    return template_loader.read_template(rel, REPO_ROOT)


def section(text: str, start: str, end: str | None) -> str:
    """取 [start, end) 正文；缺 start 直接失败，避免静默空段。"""
    begin = text.find(start)
    if begin < 0:
        raise AssertionError(f"缺少章节起点：{start}")
    if end is None:
        return text[begin:]
    tail = text.find(end, begin + len(start))
    if tail < 0:
        raise AssertionError(f"缺少章节终点：{end}")
    return text[begin:tail]


class ReportWritingClauseTest(unittest.TestCase):
    """统一落盘口径存在于全部收口/终验落点。"""

    def test_each_target_has_clause(self):
        for rel in TARGETS:
            text = read(rel)
            with self.subTest(rel=rel):
                if rel == "templates/_templates/ticket.md":
                    # S1 瘦身：工单只留 receipts R2 指针，不抄落盘口径正文。
                    self.assertIn(CLAUSE_OWNER, text)
                    self.assertIn("R2", text)
                elif rel == "templates/playbooks/release.md":
                    # release 退出条件链式指向 maintain-verification（其内再指 receipts）。
                    self.assertIn(RELEASE_POINTER, text, "release 缺少落盘口径指针")
                elif rel == "templates/playbooks/maintain-verification.md":
                    self.assertIn(LANDING_POINTER, text, f"{rel} 缺少落盘口径指针")
                elif rel in REVIEWER_TARGETS:
                    for signature in REVIEWER_SIGNATURES:
                        self.assertIn(signature, text, f"{rel} 缺少落盘签名：{signature}")
                elif rel in (*FIRSTMATE_TARGETS, *RUNNER_TARGETS):
                    # firstmate / runner：动作清单只留 receipts 落盘通道指针。
                    self.assertIn(LANDING_POINTER, text, f"{rel} 缺少落盘口径指针")
                else:
                    self.fail(f"未分类落点：{rel}")

    def test_release_exit_condition_has_clause(self):
        lines = [
            line
            for line in read("templates/playbooks/release.md").splitlines()
            if line.startswith("- 退出：")
        ]
        self.assertTrue(lines, "release 缺少「- 退出：」行")
        for line in lines:
            with self.subTest(line=line):
                self.assertIn(RELEASE_POINTER, line)
        # 指针链终点 maintain-verification 必须落到唯一正文 receipts。
        self.assertIn(
            LANDING_POINTER,
            read("templates/playbooks/maintain-verification.md"),
            "release 退出条件的落盘指针链未落到 receipts",
        )

    def test_release_phase8_has_clause(self):
        text = read("templates/playbooks/release.md")
        chunk = section(text, "### Phase 8:", "\n## 跳过规则")
        # S3 稿 Phase 8 不再抄口径/签名，改为报告与回执成对 + 按 R2（receipts 唯一正文）写回执。
        self.assertIn("报告与回执成对", chunk, "release Phase 8 缺少报告与回执成对要求")
        self.assertIn("按 R2 写回执", chunk, "release Phase 8 缺少 receipts R2 回执指针")

    def test_maintain_verification_record_section_has_clause(self):
        text = read("templates/playbooks/maintain-verification.md")
        chunk = section(text, "## 角色分工与硬边界", "\n## Phases")
        self.assertIn("运行记录落", chunk, "maintain-verification 缺少运行记录落盘说明")
        self.assertIn(LANDING_POINTER, chunk, "maintain-verification 运行记录缺少落盘口径指针")

    def test_ticket_requirement_points_to_receipts(self):
        text = read("templates/_templates/ticket.md")
        chunk = section(text, "## 回执", None)
        self.assertIn(CLAUSE_OWNER, chunk)
        self.assertIn("R2", chunk)
        receipts = read("references/receipts.md")
        self.assertIn("报告落盘统一口径", receipts)
        self.assertIn(CLAUSE, receipts)
        self.assertIn("禁止正文进 Bash 命令文本", receipts)

    def test_role_templates_clause_in_action_list(self):
        for rel in ROLE_TARGETS:
            text = read(rel)
            start = text.find("## 动作清单")
            ctx = text.find("## 上下文与工位")
            # 动作清单可能因运行时差异被下放到产物末尾；仅当上下文段确在其后才截断。
            end = "## 上下文与工位" if 0 <= start < ctx else None
            chunk = section(text, "## 动作清单", end)
            with self.subTest(rel=rel):
                if rel in REVIEWER_TARGETS:
                    # reviewer 无 Write：保留紧凑落盘条款 + receipts 指针 + 专用落盘命令。
                    for signature in REVIEWER_SIGNATURES:
                        self.assertIn(signature, chunk,
                                      f"{rel} 动作清单缺少落盘签名：{signature}")
                elif rel in (*FIRSTMATE_TARGETS, *RUNNER_TARGETS):
                    # firstmate / runner：动作清单只留 receipts 落盘通道指针。
                    self.assertIn(CLAUSE_OWNER, chunk, f"{rel} 动作清单缺少落盘口径指针")
                    self.assertIn(LANDING_POINTER, chunk, f"{rel} 动作清单缺少落盘通道指针")
                else:
                    self.fail(f"未分类落点：{rel}")

    def test_no_unquoted_heredoc_examples(self):
        for rel in TARGETS:
            for lineno, line in enumerate(read(rel).splitlines(), 1):
                with self.subTest(rel=rel, lineno=lineno):
                    self.assertIsNone(
                        UNQUOTED_HEREDOC.search(line),
                        f"{rel}:{lineno} 引入示例性无引号 heredoc：{line.strip()}",
                    )


if __name__ == "__main__":
    unittest.main()
