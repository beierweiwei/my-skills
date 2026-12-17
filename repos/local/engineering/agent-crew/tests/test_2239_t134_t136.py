#!/usr/bin/env python3
"""T134/T136：阶段唯一重点与对抗审查执行对齐（FB-091 同根因）。

覆盖：
- 规则/剧本：合并点全量只跑一次；发布不跑测试套件；验收只做实跑。
- 对抗审查：派单前五类自检、固定评审对象 commit、负例（T113/T132/T118）
  不得进入审查范围。
- crew-lint 正/负样本：phase-focus 与 review-scope 在真实技能源全绿，
  缺自检、负例入审查、剧本重复跑全量分别报错。
"""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import template_loader  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
LINT_SCRIPT = REPO_ROOT / "scripts" / "crew-lint.py"
REVIEW = "references/review.md"
RELEASE = "templates/playbooks/release.md"
VERIFY = "templates/playbooks/real-action-verification.md"
ADVERSARIAL = "templates/playbooks/adversarial-review.md"
TICKET = "templates/_templates/ticket.md"
ROLE_FACES = (
    "templates/agents/qoder/helm.md",
    "templates/agents/qoder/firstmate.md",
    "templates/agents/claude/helm.md",
    "templates/agents/claude/firstmate.md",
    "templates/agents/opencode/helm.md",
    "templates/agents/opencode/firstmate.md",
)
NEGATIVES = ("汇报文案", "聚焦注入", "页签判定")
PLAYBOOK_NEGATIVES = ("文案措辞", "聚焦注入", "页签判定")


def read(rel: str) -> str:
    return (REPO_ROOT / rel).read_text(encoding="utf-8")


def load_lint():
    spec = _support.spec_from_file_location("crew_lint_t134", LINT_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_check(check, files: dict[str, str]) -> list[tuple[str, int, str, str]]:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for rel, text in files.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        issues: list[tuple[str, int, str, str]] = []
        check(root, issues)
        return issues


GOOD_REVIEW = """# 审查
## 适用范围
只审五类。**派单前自检**：先判五类；不命中走常规交付 + 定向检查；不得把实现细节塞进对抗。
## 不进审查
- 负例回归：T113 汇报文案、T132 聚焦注入、T118 页签判定。
"""
GOOD_PLAYBOOK = """# 剧本
## 适用与退出条件
- 适用：只审五类。
- 派单前自检：不命中走常规交付 + 定向检查；负例 T113 汇报文案、T132 聚焦注入、T118 页签判定均不得列入。
## Phases
### Phase 1: 审
- **Status:** pending
"""


class RulesAndPlaybooksTest(unittest.TestCase):
    def test_review_rules_have_self_check_and_negatives(self):
        text = read(REVIEW)
        for phrase in ("派单前自检", "常规交付", "定向检查", "不得把实现细节"):
            self.assertIn(phrase, text)
        for label in NEGATIVES:
            self.assertIn(label, text)

    def test_adversarial_playbook_fixes_commit_and_excludes_negatives(self):
        text = read(ADVERSARIAL)
        self.assertIn("固定评审对象 commit", text)
        self.assertIn("派单前先判", text)
        for label in PLAYBOOK_NEGATIVES:
            self.assertIn(label, text)

    def test_review_md_has_stage_rule(self):
        text = read(REVIEW)
        self.assertIn("阶段口径", text)
        self.assertIn("定向检查，不跑全量", text)
        self.assertIn("阶段唯一重点", text)
        core = read("references/orchestration-core.md")
        self.assertIn("合并点", core)
        self.assertIn("全量测试与静态检查只在这一步跑一次", core)

    def test_ticket_template_requires_fixed_commit(self):
        text = read(TICKET)
        self.assertIn("固定评审对象 commit", text)
        self.assertIn("定向检查", text)

    def test_ticket_template_requires_self_check(self):
        text = read(TICKET)
        for phrase in ("派单自检", "五类", "命中", "依据"):
            self.assertIn(phrase, text)

    def test_release_phase_focus(self):
        text = read(RELEASE)
        self.assertIn("合并点证据核对（不跑测试套件）", text)
        self.assertIn("日志路径", text)
        self.assertIn("sha256", text)
        self.assertNotIn("uv run --with pytest", text)

    def test_verify_playbook_is_real_run_only(self):
        text = read(VERIFY)
        self.assertIn("验收只做实跑", text)
        self.assertIn("全量测试与静态检查在合并点只跑一次", text)
        core = read("references/orchestration-core.md")
        self.assertIn("不跑静态测试", core)

    def test_role_faces_carry_phase_and_review_pointer(self):
        core = read("references/orchestration-core.md")
        self.assertIn("全量测试与静态检查只在这一步跑一次", core)
        for rel in ROLE_FACES:
            with self.subTest(rel=rel):
                text = template_loader.read_template(rel, REPO_ROOT)
                for phrase in ("阶段与审查分流", "合并点证据核对只做一次",
                               "派单前先判五类", "常规交付 + 定向检查"):
                    self.assertIn(phrase, text)


class LintSamplesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lint = load_lint()

    def test_phase_focus_rejects_rerun_full_suite(self):
        issues = run_check(self.lint.check_phase_focus, {
            RELEASE: "# 剧本\n## Phases\n- [ ] 发布阶段复跑全量测试\n",
        })
        self.assertEqual(1, len(issues))
        self.assertEqual("phase-focus", issues[0][2])
        self.assertIn("复跑全量", issues[0][3])

    def test_phase_focus_allows_merge_point(self):
        issues = run_check(self.lint.check_phase_focus, {
            RELEASE: "# 剧本\n- [ ] 合并点全量测试只跑一次并留日志与 sha256\n",
        })
        self.assertEqual([], issues)

    def test_phase_focus_rejects_only_do_instruction(self):
        issues = run_check(self.lint.check_phase_focus, {
            RELEASE: "# 剧本\n发布只做三件事：版本五处、跑全量测试、push\n",
        })
        self.assertTrue(any("phase-focus" == issue[2] for issue in issues), issues)

    def test_phase_focus_rejects_bu_de_miss(self):
        issues = run_check(self.lint.check_phase_focus, {
            RELEASE: "# 剧本\n复核：不得遗漏，复跑全量并留证\n",
        })
        self.assertTrue(any("复跑全量" in issue[3] for issue in issues), issues)

    def test_phase_focus_allows_no_longer_repeat(self):
        issues = run_check(self.lint.check_phase_focus, {
            RELEASE: "# 剧本\n发布不再重复跑测试套件\n",
        })
        self.assertEqual([], issues)

    def test_phase_focus_rejects_execute_full(self):
        issues = run_check(self.lint.check_phase_focus, {
            RELEASE: "# 剧本\n验收阶段执行全量测试\n",
        })
        self.assertTrue(any("phase-focus" == issue[2] for issue in issues), issues)

    def test_phase_focus_scans_review_stage_rule(self):
        issues = run_check(self.lint.check_phase_focus, {
            REVIEW: "# 审查\n## 阶段口径\n- 复核阶段跑一次全量测试\n",
        })
        self.assertTrue(any("phase-focus" == issue[2] for issue in issues), issues)

    def test_phase_focus_rejects_phase_title_without_phase_word(self):
        issues = run_check(self.lint.check_phase_focus, {
            RELEASE: "### Phase 2: 全量测试与静态检查\n",
        })
        self.assertTrue(any("phase-focus" == issue[2] for issue in issues), issues)

    def test_phase_focus_rejects_rerun_without_phase_word(self):
        issues = run_check(self.lint.check_phase_focus, {
            RELEASE: "- [ ] 复跑全量测试并留证\n",
        })
        self.assertTrue(any("phase-focus" == issue[2] for issue in issues), issues)

    def test_phase_focus_rejects_pytest_without_phase_word(self):
        issues = run_check(self.lint.check_phase_focus, {
            RELEASE: "- uv run --with pytest pytest scripts/tests -q\n",
        })
        self.assertTrue(any("pytest" in issue[3] for issue in issues), issues)

    def test_phase_focus_rejects_pytest_after_release_word(self):
        issues = run_check(self.lint.check_phase_focus, {
            RELEASE: "- 发布阶段 uv run pytest\n",
        })
        self.assertTrue(any("pytest" in issue[3] for issue in issues), issues)

    def test_phase_focus_reports_old_phase2_block(self):
        issues = run_check(self.lint.check_phase_focus, {
            RELEASE: (
                "### Phase 2: 全量测试与静态检查\n"
                "- [ ] `PYTHONDONTWRITEBYTECODE=1 uv run --with pytest "
                "pytest scripts/tests -q`：0 fail\n"
            ),
        })
        self.assertGreaterEqual(len(issues), 2, issues)
        self.assertTrue(all(issue[2] == "phase-focus" for issue in issues), issues)

    def test_phase_focus_exceptions(self):
        for line in (
            "- 定稿点后代码有变才重跑全量并注明",
            "- 合并点全量测试只跑一次",
            "- 发布不再重复跑测试套件",
            "- 验收不跑静态测试",
            "- 发布无需跑全量测试",
        ):
            with self.subTest(line=line):
                issues = run_check(self.lint.check_phase_focus, {
                    RELEASE: f"{line}\n",
                })
                self.assertEqual([], issues)

    def test_review_scope_rejects_missing_self_check(self):
        issues = run_check(self.lint.check_review_scope, {
            REVIEW: GOOD_REVIEW.replace("**派单前自检**：", ""),
            ADVERSARIAL: GOOD_PLAYBOOK,
        })
        self.assertTrue(any("派单前自检" in issue[3] for issue in issues), issues)

    def test_review_scope_rejects_negative_in_scope(self):
        issues = run_check(self.lint.check_review_scope, {
            REVIEW: GOOD_REVIEW.replace("只审五类。", "只审五类。T132 聚焦注入。"),
            ADVERSARIAL: GOOD_PLAYBOOK,
        })
        self.assertTrue(any("负例被列入对抗审查范围" in issue[3] for issue in issues), issues)

    def test_review_scope_rejects_negative_in_playbook_scope(self):
        issues = run_check(self.lint.check_review_scope, {
            REVIEW: GOOD_REVIEW,
            ADVERSARIAL: GOOD_PLAYBOOK.replace(
                "- 适用：只审五类。", "- 适用：只审五类。T118 页签判定。"),
        })
        self.assertTrue(any("负例被列入对抗审查范围" in issue[3] for issue in issues), issues)

    def test_review_scope_reports_real_line(self):
        bad = GOOD_REVIEW.replace("只审五类。", "只审五类。\nT132 聚焦注入。")
        issues = run_check(self.lint.check_review_scope, {
            REVIEW: bad,
            ADVERSARIAL: GOOD_PLAYBOOK,
        })
        hit = [issue for issue in issues if "负例被列入" in issue[3]]
        self.assertEqual(1, len(hit), issues)
        expected = next(
            lineno for lineno, line in enumerate(bad.splitlines(), 1)
            if line.startswith("## 适用范围"))
        self.assertEqual(expected, hit[0][1])

    def test_review_scope_reports_playbook_real_line(self):
        bad_line = "- T118 页签判定属对抗范围。"
        pb = GOOD_PLAYBOOK.replace("- 适用：只审五类。", "- 适用：只审五类。\n" + bad_line)
        issues = run_check(self.lint.check_review_scope, {
            REVIEW: GOOD_REVIEW,
            ADVERSARIAL: pb,
        })
        hit = [issue for issue in issues if "负例被列入" in issue[3]]
        self.assertEqual(1, len(hit), issues)
        expected = pb.splitlines().index(bad_line) + 1
        self.assertEqual(expected, hit[0][1])

    def test_review_scope_does_not_skip_bu_de_clause(self):
        pb = GOOD_PLAYBOOK.replace(
            "- 适用：只审五类。", "- 适用：只审五类。\n- 不得漏，T132 聚焦注入要进对抗。")
        issues = run_check(self.lint.check_review_scope, {
            REVIEW: GOOD_REVIEW,
            ADVERSARIAL: pb,
        })
        self.assertTrue(any("聚焦注入" in issue[3] for issue in issues), issues)

    def test_review_scope_accepts_good_fixture(self):
        issues = run_check(self.lint.check_review_scope, {
            REVIEW: GOOD_REVIEW,
            ADVERSARIAL: GOOD_PLAYBOOK,
        })
        self.assertEqual([], issues)


if __name__ == "__main__":
    unittest.main()
