#!/usr/bin/env python3
"""S3 证据口径：过程记录即证据（不另存每切片证据文件）。

覆盖：
- F1 四件（numstat/工作区/回执四要素/测试结果）、F6 一行结果 + 不可复跑例外、
  R2 `evidence[]` 为指针（commit/plan/不可复跑落盘）。
- A1.3「真实证据 ≠ 证据文件」与不可复跑例外。
- 活文档无 `evidence/phase*` 要求；release 剧本人读日志合并为
  `release-evidence.md`，机器件（doctor-after.json/guard-once.json/配置快照/
  upgrade 输出）保留。
- 角色模板不再强制 `命令 + stdout/stderr + 退出码 + 证据路径`；crew-evidence 为可选。

运行：python3 -m unittest tests/test_s3_evidence.py -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

import template_loader

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rule_docs import rule_text  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent


def read(rel: str) -> str:
    return template_loader.read_template(rel, REPO_ROOT)


class RulesEvidenceTest(unittest.TestCase):
    def test_f1_has_four_items_and_test_result(self):
        line = rule_text("F1")
        for phrase in ("numstat", "工作区状态", "回执四要素", "测试结果",
                       "命令 → 通过/失败"):
            self.assertIn(phrase, line, f"F1 缺少：{phrase}")

    def test_f6_no_stdout_evidence_file_requirement(self):
        line = rule_text("F6")
        self.assertIn("命令 → 通过/失败", line)
        self.assertIn("不可复跑场景", line)
        self.assertNotIn("stdout/stderr", line)
        self.assertNotIn("证据路径", line)

    def test_r2_evidence_is_pointer(self):
        # S1：R2 字段表 + 「回执与证据落点」唯一正文；可复跑证据优先指针。
        text = read("references/receipts.md")
        self.assertIn("`evidence[]`", text)
        self.assertIn("优先回执指针 `commit:<sha>` + 一行命令结果", text)
        self.assertIn("不强制落文件", text)


class AcceptanceEvidenceTest(unittest.TestCase):
    def test_a13_real_evidence_not_file(self):
        line = next(ln for ln in read("references/crew-acceptance.md").splitlines()
                    if ln.startswith("- **A1.3 "))
        self.assertIn("真实证据 ≠ 证据文件", line)
        self.assertIn("不要求逐条留档", line)
        self.assertIn("不可复跑场景", line)


class PlaybookEvidenceTest(unittest.TestCase):
    def test_no_per_slice_evidence_dir_requirement(self):
        # S3：在现役 references 全集与发布剧本上验证。
        rels = [f"references/{path.name}"
                for path in sorted((REPO_ROOT / "references").glob("*.md"))]
        rels += ["templates/playbooks/release.md",
                 "templates/playbooks/README.md"]
        for rel in rels:
            text = read(rel)
            with self.subTest(rel=rel):
                self.assertNotIn("evidence/phase", text)
                self.assertNotIn("myskills-push.txt", text)
                self.assertNotIn("user-install.txt", text)
                self.assertNotIn("init-check.txt", text)
                self.assertNotIn("guard-restart.txt", text)
                self.assertNotIn("handover-readiness.txt", text)
                self.assertNotIn("verify-skill.txt", text)

    def test_release_merges_human_logs_keeps_machine_artifacts(self):
        text = read("templates/playbooks/release.md")
        self.assertIn("release-evidence.md", text)
        for kept in ("doctor-after.json", "guard-once.json",
                     "config-snapshot-pre", "config-snapshot-post",
                     "upgrade-apply.txt"):
            self.assertIn(kept, text, f"release 缺机器件：{kept}")

    def test_crew_evidence_optional(self):
        for stack in ("qoder", "opencode", "claude"):
            for role in ("firstmate", "runner"):
                path = f"templates/agents/_shared/{role}.body.md"
                text = read(path)
                with self.subTest(path=path):
                    if role == "firstmate":
                        self.assertIn("可选", text)
                        self.assertIn("命令 → 通过/失败", text)
                    else:
                        # Runner 模板改为「可用 crew evidence 采集」，仍非强制。
                        self.assertIn("可用 `crew evidence` 采集", text)
                    self.assertNotIn("stdout/stderr", text)


if __name__ == "__main__":
    unittest.main()
