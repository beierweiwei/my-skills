#!/usr/bin/env python3
"""剧本防回退断言（维护循环 + release 交付门 + 剧本索引）。

S3 瘦身重写后只锁结构与关键契约，不再锁历史措辞快照。
"""

from __future__ import annotations

import os
import re
import subprocess
import unittest
from pathlib import Path

import _support  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
PLAYBOOKS = REPO_ROOT / "templates" / "playbooks"
MAINTAIN = PLAYBOOKS / "maintain-verification.md"
README = PLAYBOOKS / "README.md"
RELEASE = PLAYBOOKS / "release.md"

RELEASE_PHASES = (
    "版本五处一致",
    "合并点证据核对（不跑测试套件）",
    "同步与 push",
    "用户目录刷新",
    "项目升级与体检",
    "升级后重启与可交接检查",
    "发布后维护循环（验证技能）",
    "收口回执",
)


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def phase_chunks(text: str) -> dict[str, str]:
    """取 `## Phases` 到下一个 `## ` 之间的 Phase 文本块，键为「Phase N」。"""
    body = text.partition("## Phases")[2].partition("\n## ")[0]
    heads = list(re.finditer(r"^### Phase (\d+): (.*)$", body, flags=re.MULTILINE))
    chunks: dict[str, str] = {}
    for index, match in enumerate(heads):
        end = heads[index + 1].start() if index + 1 < len(heads) else len(body)
        chunks[f"Phase {match.group(1)}"] = body[match.start():end]
    return chunks


def phase_index(text: str, title: str) -> int:
    match = re.search(rf"^### Phase (\d+): {re.escape(title)}", text, flags=re.MULTILINE)
    if not match:
        raise AssertionError(f"缺少 Phase：{title}")
    return int(match.group(1))


def phase_by_title(text: str, title: str) -> str:
    for chunk in phase_chunks(text).values():
        if chunk.splitlines() and title in chunk.splitlines()[0]:
            return chunk
    raise AssertionError(f"缺少 Phase：{title}")


def owner_of(chunk: str) -> str:
    match = re.search(r"^- owner:\s*(\S+)", chunk, flags=re.MULTILINE)
    if not match:
        raise AssertionError("Phase 缺少 owner")
    return match.group(1)


class MaintainVerificationPlaybookTest(unittest.TestCase):
    """维护循环剧本的结构、角色能力对齐与关键契约。"""

    @classmethod
    def setUpClass(cls):
        if not MAINTAIN.exists():
            raise AssertionError(f"缺少维护循环剧本：{MAINTAIN}")
        cls.text = read(MAINTAIN)
        cls.phases = phase_chunks(cls.text)

    def test_three_outcomes_are_explicit(self):
        for outcome in ("**clean**", "**changed**", "**blocked**"):
            self.assertIn(outcome, self.text)
        for phrase in ("不提交", "一次本地 commit", "不 push", "blocked", "卡点"):
            self.assertIn(phrase, self.text)

    def test_edit_scope_is_verification_skill_only(self):
        for phrase in ("Edit scope", "只改验证技能自身目录", "绝不改产品代码",
                       "doc drift", "product regression", "只报不修"):
            self.assertIn(phrase, self.text)

    def test_pass_steps_cover_full_loop(self):
        self.assertEqual(6, len(self.phases), sorted(self.phases))
        joined = "\n".join(self.phases.values())
        for phrase in (
            "定位", "index hygiene", "source wave", "reconcile", "live pass",
            "triage", "ship or stop", "Sub-features",
            "How to get to it (user POV)", "Driving it with", "Gotchas",
            "verified-unreachable",
        ):
            self.assertIn(phrase, joined, f"缺少 Pass 关键词：{phrase}")

    def test_live_pass_invariants(self):
        for phrase in ("已落盘件清理后仍在", "失败先清理再重试", "重试一次",
                       "teardown"):
            self.assertIn(phrase, self.text)

    def test_economy_mode_is_serial_but_coverage_unchanged(self):
        for phrase in ("默认串行", "每个 feature 必须有结论", "副舵按预算增派只读子代理"):
            self.assertIn(phrase, self.text)

    def test_run_notes_land_in_scratch_and_stay_uncommitted(self):
        for phrase in (".scratch/", "covered", "unreachable", "drift", "outcome", "不提交"):
            self.assertIn(phrase, self.text)

    def test_each_phase_has_one_status_and_steps(self):
        self.assertEqual(6, len(self.phases))
        for name, chunk in self.phases.items():
            self.assertEqual(1, chunk.count("**Status:** pending"), name)
            self.assertTrue(owner_of(chunk))
            self.assertTrue(any(line.startswith("- [ ] ") for line in chunk.splitlines()), name)

    def test_owner_matches_role_capability(self):
        for phase in ("Phase 1", "Phase 3", "Phase 4", "Phase 5", "Phase 6"):
            self.assertIn(owner_of(self.phases[phase]), {"builder", "runner"}, phase)
        self.assertIn(owner_of(self.phases["Phase 2"]), {"scout", "firstmate"})
        for phrase in ("firstmate", "scout", "builder", "runner"):
            self.assertIn(phrase, self.text)

    def test_trigger_matches_release_and_readme(self):
        for phrase in ("发布执行完成（最终收口回执前）", "最迟下个工作会话",
                       "每周复盘兜底", "outcome"):
            self.assertIn(phrase, self.text)

    def test_create_verification_skill_is_external(self):
        self.assertIn("create-verification-skill", self.text)
        self.assertIn("⏸ 上抛 Captain", self.text)


class PlaybookIndexTest(unittest.TestCase):
    """README：登记维护循环剧本与 release 交付顺序。"""

    def test_readme_registers_playbook_and_trigger(self):
        text = read(README)
        self.assertIn("`maintain-verification.md`", text)
        for phrase in ("发布执行完成后", "最迟下个工作会话", "每周复盘兜底"):
            self.assertIn(phrase, text)
        self.assertIn("clean/changed/blocked", text)

    def test_readme_release_row_mentions_gate_and_order(self):
        text = read(README)
        self.assertIn("`release.md`", text)
        self.assertIn("八 Phase", text)
        self.assertIn("维护循环", text)
        self.assertIn("收口", text)


class ReleaseDeliveryGateTest(unittest.TestCase):
    """release.md：Phase 结构、验证门时序与维护/收口顺序。"""

    @classmethod
    def setUpClass(cls):
        cls.text = read(RELEASE)
        cls.phases = phase_chunks(cls.text)

    def test_release_phases_preserved(self):
        for title in RELEASE_PHASES:
            self.assertIn(f": {title}", self.text)
        self.assertEqual(8, len(self.phases), sorted(self.phases))

    def test_each_phase_has_owner_status_and_steps(self):
        for name, chunk in self.phases.items():
            with self.subTest(phase=name):
                self.assertEqual(1, chunk.count("**Status:** pending"), name)
                self.assertTrue(owner_of(chunk))
                self.assertTrue(any(line.startswith("- [ ] ") for line in chunk.splitlines()), name)

    def test_delivery_gate_runs_after_project_upgrade(self):
        gate = phase_index(self.text, "升级后重启与可交接检查")
        upgrade = phase_index(self.text, "项目升级与体检")
        self.assertGreater(gate, upgrade)
        gate_chunk = phase_by_title(self.text, "升级后重启与可交接检查")
        for phrase in ("验证技能检查", "行为/脚本改动", "真实驱动",
                       "文本改动", "grep/lint/schema", "smoke feature",
                       "create-verification-skill", "上抛 Captain"):
            self.assertIn(phrase, gate_chunk)
        self.assertNotIn("验证技能检查", self.phases["Phase 2"])

    def test_phase6_evidence_list_has_gate_and_maintenance_outcome(self):
        lines = [line for line in self.text.splitlines() if line.startswith("- [ ] ④ 证据落")]
        self.assertEqual(1, len(lines))
        for phrase in ("doctor-after.json", "guard-once.json", "release-evidence.md",
                       "维护 outcome", "不得报发布收口"):
            self.assertIn(phrase, lines[0])

    def test_project_guide_version_sync_in_upgrade_phase(self):
        chunk = phase_by_title(self.text, "项目升级与体检")
        for phrase in ("使用指南", "features/*.md", "适用版本", "随定版同步",
                       "crew doctor --only verify.version"):
            self.assertIn(phrase, chunk, f"Phase「项目升级与体检」缺少：{phrase}")

    def test_project_cleanup_copy_check_in_upgrade_phase(self):
        chunk = phase_by_title(self.text, "项目升级与体检")
        for phrase in ("项目侧清理措辞", "worktree/分支清理", "按流程执行",
                       "数据清理", "Captain 授权"):
            self.assertIn(phrase, chunk, f"Phase「项目升级与体检」缺少：{phrase}")

    def test_worktree_cleanup_after_merge_in_phase2(self):
        chunk = phase_by_title(self.text, "合并点证据核对（不跑测试套件）")
        for phrase in (
            "合并后 worktree 清理",
            "crew worktree-watch --cleanup --dry-run --json",
            "`--cleanup --apply`",
            "working/blocked",
            "非 force",
        ):
            self.assertIn(phrase, chunk, f"Phase「合并点证据核对」缺少：{phrase}")

    def test_maintenance_phase_precedes_receipt(self):
        maintenance = phase_index(self.text, "发布后维护循环（验证技能）")
        receipt = phase_index(self.text, "收口回执")
        self.assertLess(maintenance, receipt)
        self.assertLess(phase_index(self.text, "升级后重启与可交接检查"), maintenance)
        maintenance_chunk = phase_by_title(self.text, "发布后维护循环（验证技能）")
        for phrase in (
            "完整执行 `maintain-verification.md` Phase 1–6",
            "outcome 三选一",
            "release-evidence.md",
            "不 push",
            "只报不修",
            "Phase 8 回执",
        ):
            self.assertIn(phrase, maintenance_chunk)
        receipt_chunk = phase_by_title(self.text, "收口回执")
        for phrase in ("Phase 6 验证技能结果", "Phase 7 outcome"):
            self.assertIn(phrase, receipt_chunk)

    def test_trigger_wording_matches_readme_and_maintain(self):
        maintenance_chunk = phase_by_title(self.text, "发布后维护循环（验证技能）")
        for phrase in ("发布执行完成（最终收口回执前）", "最迟下个工作会话",
                       "每周复盘兜底", "outcome 写入 Phase 8 回执"):
            self.assertIn(phrase, maintenance_chunk)

    def test_no_source_chain_residue_in_playbooks(self):
        for path in (RELEASE, MAINTAIN, README):
            text = read(path)
            with self.subTest(path=path.name):
                self.assertNotIn("真源链", text)
                self.assertNotIn("人肉核对清单", text)

    def test_phase5_strict_warn_semantics(self):
        phase5 = self.phases["Phase 5"]
        for phrase in ("--strict", "fail=0 为准", "warn 记原因不停发",
                       "仅未解释 fail 才停"):
            self.assertIn(phrase, phase5)

    def test_phase2_grep_uses_word_boundary_and_production_dirs(self):
        phase2 = self.phases["Phase 2"]
        for phrase in ("grep -rnw", "生产目录", "反向断言"):
            self.assertIn(phrase, phase2)

    def test_phase2_is_merge_evidence_not_rerun(self):
        phase2 = self.phases["Phase 2"]
        for phrase in (
            "合并点", "日志路径", "sha256", "不重复跑测试套件",
            "仅定稿点后代码有变才重跑",
        ):
            self.assertIn(phrase, phase2)
        self.assertNotIn("uv run --with pytest", phase2)

    def test_install_diff_excludes_caches(self):
        phase4 = self.phases["Phase 4"]
        for phrase in ("__pycache__", ".pytest_cache", "diff -rq -x"):
            self.assertIn(phrase, phase4)

    def test_external_snapshot_has_timestamp_and_head(self):
        phase6 = self.phases["Phase 6"]
        for phrase in ("date -Iseconds", "git rev-parse HEAD", "外部并发提交", "只读"):
            self.assertIn(phrase, phase6)

    def test_maintenance_is_not_skippable(self):
        tail = self.text.partition("## 跳过规则")[2]
        for phrase in ("发布后维护循环", "发布后维护循环", "不可跳过"):
            self.assertIn(phrase, tail)


class PlaybooksLintTest(unittest.TestCase):
    """剧本结构可被 plan-status 解析（每 Phase 一行 Status、标准 `- [ ]`）。"""

    def test_playbooks_lint_green(self):
        proc = subprocess.run(
            [*_support.script_argv('scripts/plan-status.py'), "--playbooks", "templates/playbooks"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            check=False,
        )
        self.assertEqual(0, proc.returncode, proc.stderr)
        match = re.search(r"剧本 lint ok：(\d+) 个剧本", proc.stdout)
        self.assertIsNotNone(match, proc.stdout)
        self.assertGreaterEqual(int(match.group(1)), 9, proc.stdout)


if __name__ == "__main__":
    unittest.main()
