#!/usr/bin/env python3
"""2.2.11 T21 docs：FB-009/010/013/014 规则、模板与发布剧本防回退断言。

覆盖：
- FB-009：两 helm 口头决策当轮落盘 + 回显 + 交接 digest「未落盘决策」栏；
  crew-rules 新增 G6；索引/guide/两 helm/两 firstmate 的 G 范围更新为 G1–G7
  （A3/A4 随 C2 的 G7 同步）。
- FB-010：两 firstmate 回合末先查 inbox，未处置回执/待续派不得结束回合。
- FB-013：plan-discipline 与两 firstmate 的 Errors 当轮记录、空表写「无」禁「待记录」；
  10 个 worker 模板回执 findings 带出 Error/Resolution。
- FB-014：guide §5.11 发布后重启与可交接检查；release 剧本结构合法且覆盖步骤；
  README 剧本表列出 release。
- AMEND1：FB-011 两 helm 核对 guard.wake 首行 `generated_at:` 与过期 fail-safe；
  FB-012 crew-rules 唯一 dispatcher 含 `notify` 及跨项目通知边界。
- AMEND2：B-1 `--once --json` 无锁取证与非空 JSON 判定；B-2 firstmate digest
  「未落盘决策」、helm 落盘「含生效口径与时间」；B-3/B-4 release 证据文件与
  upgrade 自动同步；B-5 全仓编号防回退扫描（含 ASCII 连字符变体）与每 Phase 至少一个步骤。
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

import template_loader

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rule_docs import rule_text  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
CREW_RULES = REPO_ROOT / "references" / "crew-rules.md"
CORE = REPO_ROOT / "references" / "orchestration-core.md"
PLAN_DISCIPLINE = REPO_ROOT / "references" / "plan-discipline.md"
GUIDE = REPO_ROOT / "SKILL.md"
PLAYBOOK_README = REPO_ROOT / "templates" / "playbooks" / "README.md"
RELEASE_PLAYBOOK = REPO_ROOT / "templates" / "playbooks" / "release.md"
PREFLIGHT = REPO_ROOT / "crew_cli" / "ops" / "preflight" / "common.py"

HELM = {
    "qoder": REPO_ROOT / "templates" / "agents" / "qoder" / "helm.md",
    "opencode": REPO_ROOT / "templates" / "agents" / "opencode" / "helm.md",
}
FIRSTMATE = {
    "qoder": REPO_ROOT / "templates" / "agents" / "qoder" / "firstmate.md",
    "opencode": REPO_ROOT / "templates" / "agents" / "opencode" / "firstmate.md",
}
WORKERS = tuple(
    REPO_ROOT / "templates" / "agents" / runtime / f"{role}.md"
    for runtime in ("qoder", "opencode")
    for role in ("builder", "planner", "reviewer", "runner", "scout")
)


def read(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    agents_dir = REPO_ROOT / "templates" / "agents"
    if path.is_relative_to(agents_dir):
        return template_loader.expand_includes(text, REPO_ROOT)
    return text


class Fb009HelmDecisionPersistenceTest(unittest.TestCase):
    """FB-009：Captain 口头决策当轮落盘、回显，交接 digest 带未落盘决策栏。"""

    def test_helm_persists_verbal_decision_same_turn(self):
        g6_line = rule_text("G6")
        for phrase in (
            "G6 口头决策落盘",
            "Captain 口头/会话决策",
            "当轮",
            "progress.md",
            "plan-discipline.md",
            "已落盘条目",
            "未落盘不得当作已决执行",
            "未落盘决策",
            "无则写「无」",
        ):
            self.assertIn(phrase, g6_line)
        discipline = read(PLAN_DISCIPLINE)
        self.assertIn("crew ops progress append --flow <流>", discipline)
        self.assertIn(
            "禁止 agent 用 Read/Edit/grep/sed 直接读写 progress.md", discipline)
        for runtime, path in HELM.items():
            with self.subTest(runtime=runtime):
                text = read(path)
                self.assertIn("G1–G7", text)
                self.assertIn("references/orchestration-core.md", text)
                self.assertIn("references/plan-discipline.md", text)
                self.assertIn("未落盘决策", text)

    def test_helm_handover_digest_lists_unpersisted_decisions(self):
        for runtime, path in HELM.items():
            with self.subTest(runtime=runtime):
                text = read(path)
                self.assertIn("--digest", text)
                self.assertIn("未落盘决策", text)
                self.assertIn("无则「无」", text)

    def test_firstmate_handover_digest_lists_unpersisted_decisions(self):
        for runtime, path in FIRSTMATE.items():
            with self.subTest(runtime=runtime):
                text = read(path)
                self.assertIn("交接 digest", text)
                self.assertIn("未落盘决策", text)
                self.assertIn("无则「无」", text)

    def test_crew_rules_adds_g6_and_indexes_g7(self):
        rules = read(CREW_RULES)
        self.assertIn("| G1–G7 | `orchestration-core.md` |", rules)
        self.assertIn("G1–G7", read(CORE))
        g6_line = rule_text("G6")
        self.assertIn("G6 口头决策落盘", g6_line)
        for phrase in (
            "当轮",
            "progress.md",
            "plan-discipline.md",
            "已落盘条目",
            "未落盘不得当作已决执行",
            "未落盘决策",
        ):
            self.assertIn(phrase, g6_line)
        self.assertIn("crew ops progress append --flow <流>", read(PLAN_DISCIPLINE))

    def test_no_stale_g1_g5_range(self):
        # 全仓防回退：排除 VCS/缓存目录；同时匹配 en dash 与 ASCII 连字符变体。
        excluded = {".git", "__pycache__", ".pytest_cache"}
        needles = ("G1" + "\u2013" + "G5", "G1" + "-" + "G5")
        offenders = []
        for path in sorted(REPO_ROOT.rglob("*")):
            if not path.is_file() or excluded & set(path.relative_to(REPO_ROOT).parts):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            if any(needle in text for needle in needles):
                offenders.append(str(path.relative_to(REPO_ROOT)))
        self.assertEqual([], offenders)

    def test_core_helm_firstmate_reference_g1_g7(self):
        self.assertIn("G1–G7", read(CORE))
        self.assertIn("orchestration-core.md", read(GUIDE))
        for path in (*HELM.values(), *FIRSTMATE.values()):
            with self.subTest(path=str(path.relative_to(REPO_ROOT))):
                self.assertIn("G1–G7", read(path))


class Fb010FirstmateTurnEndTest(unittest.TestCase):
    """FB-010：每轮结束前查 inbox，有未处置回执/待续派工作不得结束回合。"""

    def test_firstmate_checks_inbox_before_ending_turn(self):
        for runtime, path in FIRSTMATE.items():
            with self.subTest(runtime=runtime):
                text = read(path)
                for phrase in (
                    "每轮结束前查",
                    "inbox",
                    "未处置回执",
                    "待续派",
                    "不得结束回合",
                    "R6",
                ):
                    self.assertIn(phrase, text)


class Fb013ErrorsTest(unittest.TestCase):
    """FB-013：Errors 当轮落表，空表写「无」禁「待记录」，worker 回执带出错误。"""

    def test_plan_discipline_records_errors_same_turn(self):
        text = read(PLAN_DISCIPLINE)
        for phrase in (
            "当轮",
            "Errors Encountered",
            "Error/Resolution",
            "空表写「无」",
            "不得留「待记录」",
        ):
            self.assertIn(phrase, text)

    def test_firstmate_checks_errors_on_close(self):
        for runtime, path in FIRSTMATE.items():
            with self.subTest(runtime=runtime):
                text = read(path)
                for phrase in (
                    "Errors Encountered",
                    "当轮已记录",
                    "空表写「无」",
                ):
                    self.assertIn(phrase, text)
        self.assertIn("不得留「待记录」", read(PLAN_DISCIPLINE))

    def test_worker_templates_point_to_receipts_r2(self):
        # S1 瘦身后 worker 只留 receipts 指针；findings/错误带出由 R2 唯一正文承担。
        for path in WORKERS:
            with self.subTest(path=str(path.relative_to(REPO_ROOT))):
                text = read(path)
                self.assertIn("receipts.md", text)
        self.assertIn("findings[]", rule_text("R2"))


class Fb014ReleaseRestartTest(unittest.TestCase):
    """FB-014：发布后重启与可交接检查进入 guide 与 release 剧本。"""

    def test_release_restart_section_lives_in_release_playbook(self):
        text = read(RELEASE_PLAYBOOK)
        for phrase in (
            "### Phase 6: 升级后重启与可交接检查",
            "无锁时 `crew guard --once --json`",
            "非空 JSON",
            "--once",
            "长驻角色",
            "升级不热更新已运行会话",
            "可交接性",
        ):
            self.assertIn(phrase, text)

    def test_release_playbook_structure(self):
        text = read(RELEASE_PLAYBOOK)
        head, marker, rest = text.partition("## Phases")
        self.assertTrue(marker, "release.md 缺少 ## Phases")
        body, _, tail = rest.partition("\n## ")
        phase_count = len(re.findall(r"^### Phase \d+: ", body, re.MULTILINE))
        status_count = len(re.findall(r"^- \*\*Status:\*\* pending$", body, re.MULTILINE))
        self.assertGreaterEqual(phase_count, 5)
        self.assertEqual(phase_count, status_count)
        allowed = re.compile(r"^- (?:\[ \]|\[x\]|owner:|plan:|\*\*Status:\*\* pending$)")
        offenders = [
            line
            for line in body.splitlines()
            if line.startswith("- ") and not allowed.match(line)
        ]
        self.assertEqual([], offenders)
        phases = re.split(r"^### Phase \d+: .*$", body, flags=re.MULTILINE)[1:]
        self.assertEqual(phase_count, len(phases))
        for index, chunk in enumerate(phases, start=1):
            steps = [line for line in chunk.splitlines() if line.startswith("- [ ] ")]
            self.assertTrue(steps, f"Phase {index} 缺少 - [ ] 步骤")
        for outside in (head, tail):
            self.assertNotIn("### Phase", outside)
            self.assertNotIn("**Status:**", outside)

    def test_release_playbook_covers_release_steps(self):
        text = read(RELEASE_PLAYBOOK)
        for phrase in (
            "版本五处",
            "合并点",
            "日志路径",
            "sha256",
            "不重复跑测试套件",
            "my-skills",
            "dry-run",
            "update-all.sh",
            "用户目录",
            "upgrade",
            "init",
            "doctor",
            "guard",
            "lock",
            "--once",
            "非空 JSON",
            "长驻角色",
            "可交接性实测",
            "evidence/release/",
            "release-evidence.md",
            "upgrade-apply.txt",
            "doctor-after.json",
            "收口回执",
        ):
            self.assertIn(phrase, text)

    def test_readme_lists_release_playbook(self):
        text = read(PLAYBOOK_README)
        self.assertIn("`release.md`", text)
        self.assertIn("技能版本发布/升级", text)


class Fb011WakeTimestampTest(unittest.TestCase):
    """AMEND1/FB-011：helm 核对 guard.wake 时间戳，过期或无法解析按 fail-safe 忽略。"""

    def test_helm_checks_wake_generated_at(self):
        for runtime, path in HELM.items():
            with self.subTest(runtime=runtime):
                text = read(path)
                self.assertIn("crew preflight", text)
                self.assertIn("按输出逐项处理", text)
        preflight = PREFLIGHT.read_text(encoding="utf-8")
        for phrase in (
            "generated_at",
            "默认 7200s",
            "首行无法解析（按过期处理）",
            "已过期，正文已忽略",
        ):
            self.assertIn(phrase, preflight)


class Fb012NotifyRuleTest(unittest.TestCase):
    """AMEND1/FB-012：跨项目通知只走 dispatch.py notify，禁止直写 herdr agent prompt。"""

    def test_dispatcher_list_includes_notify(self):
        rules = read(CORE)
        self.assertIn("crew dispatch", rules)
        self.assertIn("notify", rules)

    def test_cross_project_notify_boundary(self):
        rules = read(CORE)
        for phrase in (
            "跨项目通知（外部 agent）",
            "crew dispatch notify",
            "只收文件路径",
            "不 start/close",
            "禁止直写 `herdr agent prompt`",
        ):
            self.assertIn(phrase, rules)


if __name__ == "__main__":
    unittest.main()
