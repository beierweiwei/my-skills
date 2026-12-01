#!/usr/bin/env python3
"""2.2.34 工单 03-C / S3：AGENTS 编排节模板瘦身回归断言。

字节上限口径（T101 口径 A）：
- 3584B 只约束模板 `templates/AGENTS-编排节.md`，是防回退棘轮，不是上下文预算；
- 渲染块 = 模板 + 项目配置注入（captainDecisions / redLines 等），不参与 3584B 比对；
  其兜底为 ③ 的 ≤150 行与 doctor `context.baseline`（60KB）。

断言：
① 模板字节数 ≤3584（S1 文档重构新增指针后 3427B；原 6.4KB 级）；
② 九个小节标题与关键判据仍在：规则指针、dispatch 唯一入口、init/upgrade/doctor/
   guard 必核、plan 真源/看板派生、剧本路由、F6–F12、红线与授权、数据安全、版本/反馈；
③ init 渲染成功：无残留 token、标记成对、块体非空且 ≤150 行；
④ 渲染块含配置注入可超模板上限，由行数与 doctor `context.baseline` 兜底（T101）。
"""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
TEMPLATE = REPO_ROOT / "templates" / "AGENTS-编排节.md"
MAX_BYTES = 3584  # 只约束模板（防回退棘轮）；渲染块含配置注入，不参与该上限（T101 口径 A）

_spec = importlib.util.spec_from_file_location(
    "init_slim_mod", REPO_ROOT / "scripts" / "init.py")
init_mod = importlib.util.module_from_spec(_spec)
sys.modules["init_slim_mod"] = init_mod
_spec.loader.exec_module(init_mod)


def read_template() -> str:
    return TEMPLATE.read_text(encoding="utf-8")


class AgentsBlockSlimTest(unittest.TestCase):
    def test_template_within_byte_budget(self):
        size = TEMPLATE.stat().st_size
        self.assertLessEqual(size, MAX_BYTES, f"模板 {size}B > {MAX_BYTES}B")

    def test_section_titles_kept(self):
        text = read_template()
        for heading in (
            "### 规则与文档指针",
            "### 唯一入口",
            "### 安装升级体检",
            "### 进度与协同",
            "### 剧本库（playbook 路由）",
            "### 收口与验证原则",
            "### 红线与授权",
            "### 数据安全",
            "### 版本与反馈",
        ):
            self.assertIn(heading, text)

    def test_core_criteria_kept(self):
        text = read_template()
        for phrase in (
            "`references/crew-rules.md`",
            "`references/crew-acceptance.md`",
            "`references/verification-redlines.md`",
            "`templates/playbooks/real-action-verification.md`",
            "`python3 scripts/dispatch.py`",
            "`python3 scripts/init.py`",
            "`python3 scripts/upgrade.py`",
            "`python3 scripts/doctor.py --json`",
            "必核 guard 存在",
            "runtime.guard",
            "python3 scripts/crew-guard.py",
            "plan-status.py --write",
            "`templates/playbooks/`",
            "`.planning/playbooks/`",
            "F4/F6",
            "F1–F3、F7–F9",
            "F11–F12",
            "关键决策对抗审查",
            "Captain 直令不豁免",
            "触项目红线",
            "须 Captain 授权",
            "原始数据 `{{data_dir}}`",
            "retro-<YYYYMMDD>.md",
            "auto-memory",
        ):
            self.assertIn(phrase, text, f"缺少核心判据：{phrase}")

    def test_guard_required_line_complete(self):
        lines = [line for line in read_template().splitlines() if "必核 guard 存在" in line]
        self.assertEqual(1, len(lines))
        for phrase in ("升级", "换舵", "runtime.guard",
                       "python3 scripts/crew-guard.py"):
            self.assertIn(phrase, lines[0])

    def test_init_render_succeeds(self):
        ctx = {
            "doc_context": "CONTEXT.md",
            "captain_decisions": "- 合并/推送\n- 花钱采购",
            "red_lines": "- 原始数据不全量读取",
            "doc_accept": "验收.md",
            "data_dir": "data/raw/",
            "portfolio_dir": ".planning/portfolio",
            "skill_root": "/tmp/skill",
            "crew_rules": "/tmp/skill/references/crew-rules.md",
            "crew_acceptance": "/tmp/skill/references/crew-acceptance.md",
        }
        section = init_mod.render_agents_section(REPO_ROOT / "templates", ctx)
        body = section.replace(init_mod.MARK_START, "").replace(init_mod.MARK_END, "")
        self.assertTrue(body.strip())
        self.assertNotIn("{{", body)
        self.assertNotIn("}}", body)
        self.assertLessEqual(body.count("\n"), 150)

    def test_rendered_block_not_byte_gated_by_template_limit(self):
        """T101 口径 A：3584B 只约束模板；渲染块含配置注入可超上限，由行数与 doctor context.baseline 兜底。"""
        ctx = {
            "doc_context": "CONTEXT.md",
            "captain_decisions": "- 合并/推送\n- 花钱采购",
            "red_lines": "- " + "常驻红线" * 200,
            "doc_accept": "验收.md",
            "data_dir": "data/raw/",
            "portfolio_dir": ".planning/portfolio",
            "skill_root": "/tmp/skill",
            "crew_rules": "/tmp/skill/references/crew-rules.md",
            "crew_acceptance": "/tmp/skill/references/crew-acceptance.md",
        }
        section = init_mod.render_agents_section(TEMPLATE.parent, ctx)
        body = section.replace(init_mod.MARK_START, "").replace(init_mod.MARK_END, "")
        self.assertGreater(len(section.encode("utf-8")), MAX_BYTES,
                           "渲染块含项目配置注入，可超模板上限（T101 口径 A）")
        self.assertLessEqual(body.count("\n"), 150)


if __name__ == "__main__":
    unittest.main()
