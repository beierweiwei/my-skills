#!/usr/bin/env python3
"""2.2.10 T20 B/E：R6 处置动作映射与规则编号防回退。

文档断言：`crew-rules.md` R6 把 blocked 处置动作（re-task/close/escalate）
映射到合法回执 `status`（done|blocked|captain）；`ticket.md` 回执要求引用
R1–R6 并含映射要点；`references/*.md` 与 `templates/**/*.md` 无 F1–F12 残留，
guide 与两 helm 模板引用 F1–F17。
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

import template_loader

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rule_docs import rule_text  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
CREW_RULES = REPO_ROOT / "references" / "crew-rules.md"
GUIDE = REPO_ROOT / "SKILL.md"
TICKET_TPL = REPO_ROOT / "templates" / "_templates" / "ticket.md"
HELM_QODER = REPO_ROOT / "templates" / "agents" / "_shared" / "helm.body.md"
HELM_OPENCODE = REPO_ROOT / "templates" / "agents" / "_shared" / "helm.body.md"
CREW_GUARD = REPO_ROOT / "scripts" / "crew-guard.py"


def read(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    agents_dir = REPO_ROOT / "templates" / "agents"
    if path.is_relative_to(agents_dir):
        return template_loader.expand_includes(text, REPO_ROOT)
    return text


def r6_line() -> str:
    return rule_text("R6")


class R6DispositionMappingTest(unittest.TestCase):
    def test_disposition_is_action_not_receipt_status(self):
        line = r6_line()
        self.assertIn("处置动作", line)
        self.assertIn("不是回执 `status`", line)

    def test_re_task_and_close_map_to_done(self):
        line = r6_line()
        self.assertIn("re-task → `status=done`", line)
        self.assertIn("已转出：<新工单/工位>", line)
        self.assertIn("close → `status=done`", line)
        self.assertIn("已闭环：<原因>", line)

    def test_escalate_maps_to_captain(self):
        line = r6_line()
        self.assertIn("escalate → `status=captain`", line)
        self.assertIn("待 Captain：<决策项>", line)

    def test_unresolved_is_handled_same_round(self):
        line = r6_line()
        self.assertIn("当轮处置", line)
        self.assertIn("视为未处置", line)


class TicketTemplateTest(unittest.TestCase):
    def test_receipt_section_points_to_receipts_r2(self):
        text = read(TICKET_TPL)
        self.assertIn("references/receipts.md", text)
        self.assertIn("R2", text)
        self.assertIn("按你的角色回执规范回执", text)
        self.assertNotIn("R1–R4", text)


class RuleNumberRegressionTest(unittest.TestCase):
    def test_no_stale_f1_f12_in_references_and_templates(self):
        paths = sorted((REPO_ROOT / "references").glob("*.md"))
        paths += sorted((REPO_ROOT / "templates").rglob("*.md"))
        self.assertTrue(paths)
        offenders = [
            str(path.relative_to(REPO_ROOT))
            for path in paths
            if "F1–F12" in read(path)
        ]
        self.assertEqual([], offenders)

    def test_guide_points_to_split_docs(self):
        # S3：入口指针收敛到 SKILL.md「读哪里」。
        text = read(GUIDE)
        for target in ("orchestration-core.md", "receipts.md", "review.md",
                       "orchestration-core.md", "parallel-worktree.md"):
            self.assertIn(target, text)

    def test_helm_templates_reference_closure_rules(self):
        for path in (HELM_QODER, HELM_OPENCODE):
            with self.subTest(path=str(path.relative_to(REPO_ROOT))):
                text = read(path)
                self.assertIn("收口", text)
                self.assertIn("命令 → 通过/失败", text)
                self.assertIn("D7", text)


class Fb008CtxThresholdRegressionTest(unittest.TestCase):
    """2.2.34 工单 05 起 guard 交接阈值 0.40/0.60（原 FB-008 的 0.30/0.50 已被取代）。

    防回退：模板与 help 不得回到 0.30/0.50；边界由 guard 测试覆盖（39/40/59/60）。
    """

    def test_templates_have_no_legacy_30_50_handoff_wording(self):
        paths = sorted((REPO_ROOT / "references").glob("*.md"))
        paths += sorted((REPO_ROOT / "templates").rglob("*.md"))
        self.assertTrue(paths)
        offenders = [
            str(path.relative_to(REPO_ROOT))
            for path in paths
            if "30% 预警 / 50% 交接" in read(path)
            or "ctxHandoff` 默认 0.50" in read(path)
        ]
        self.assertEqual([], offenders)

    def test_helm_templates_declare_config_keys(self):
        # S3：模板只留配置键指针，默认值单一真源在 templates/project.config.json。
        config = json.loads(
            (REPO_ROOT / "templates" / "project.config.json").read_text(encoding="utf-8"))
        self.assertEqual(0.55, config["helm"]["ctxWarn"])
        self.assertEqual(0.6, config["helm"]["ctxHandoff"])
        self.assertIn("默认 0.55", config["_placeholders"]["helm.ctxWarn"])
        self.assertIn("默认 0.6", config["_placeholders"]["helm.ctxHandoff"])
        for path in (HELM_QODER, HELM_OPENCODE):
            with self.subTest(path=str(path.relative_to(REPO_ROOT))):
                text = read(path)
                self.assertIn("helm.ctxWarn", text)
                self.assertIn("helm.ctxHandoff", text)

    def test_helm_templates_use_only_60_immediate_handoff(self):
        """D1：helm 自身交接阈值口径在 orchestration-core；模板只写 worker 级 60% 关闭重建。"""
        core = (REPO_ROOT / "references" / "orchestration-core.md").read_text(encoding="utf-8")
        self.assertIn("`helm.ctxWarn` 与 `helm.ctxHandoff`", core)
        self.assertIn("到线预警/强制换舵", core)
        for path in (HELM_QODER, HELM_OPENCODE):
            with self.subTest(path=str(path.relative_to(REPO_ROOT))):
                text = read(path)
                self.assertNotIn("≥50% 立即交接", text)
                self.assertIn("达 `helm.ctxHandoff` 关闭重建", text)

    def test_guard_default_thresholds_and_help(self):
        pkg = REPO_ROOT / "crew_cli" / "guard"
        text = "\n".join(p.read_text(encoding="utf-8")
                         for p in sorted(pkg.glob("*.py")))
        self.assertIn("DEFAULT_CTX_WARN = 0.55", text)
        self.assertIn("DEFAULT_CTX_HANDOFF = 0.60", text)
        self.assertNotIn("DEFAULT_CTX_HANDOFF = 0.50", text)
        self.assertIn("ctxHandoff（默认 60%）", text)
        self.assertNotIn("ctxHandoff（默认 50%）", text)


if __name__ == "__main__":
    unittest.main()
