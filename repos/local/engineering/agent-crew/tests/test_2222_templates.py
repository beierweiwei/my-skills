#!/usr/bin/env python3
"""2.2.22 角色模板指针与防副本静态断言（S-1/S-2/S-3/S-R2/S-4）。

覆盖工单验收断言：
① qoder/opencode × builder/reviewer/firstmate/runner/helm 各含
   `references/verification-redlines.md`（VR1–VR6）指针，
   每份模板恰好一处（并入验收行或独立一行），不复制 VR 正文；
② builder/runner 另指真动作剧本 `templates/playbooks/real-action-verification.md`；
③ `templates/AGENTS-编排节.md`「规则与文档指针」含 verification-redlines.md；
④ firstmate/runner 双栈 4 处只留 X2 指针，不复述凭据落点清单。
⑤ 2.2.34 编排默认直派：三栈 helm 默认派 worker、FirstMate 按需；firstmate 标明按需启动。
"""

from __future__ import annotations

import unittest
from pathlib import Path

import template_loader

REPO_ROOT = Path(__file__).resolve().parent.parent
RUNTIMES = ("qoder", "opencode")
POINTER_ROLES = ("builder", "reviewer", "runner")
PLAYBOOK_ROLES = ("builder", "runner")
VR_POINTER = "references/verification-redlines.md"
PLAYBOOK_POINTER = "templates/playbooks/real-action-verification.md"
X2_TEMPLATES = (
    "templates/agents/_shared/firstmate.body.md",
    "templates/agents/_shared/runner.body.md",
    "templates/agents/_shared/firstmate.body.md",
    "templates/agents/_shared/runner.body.md",
)


def read(rel: str) -> str:
    return template_loader.read_template(rel, REPO_ROOT)


class TemplatePointerTest(unittest.TestCase):
    def test_affected_roles_point_to_verification_redlines(self):
        for role in POINTER_ROLES:
                rel = f"templates/agents/_shared/{role}.body.md"
                text = read(rel)
                with self.subTest(rel=rel):
                    self.assertEqual(1, text.count(VR_POINTER), rel)
                    self.assertIn("VR1–VR6", text, rel)

    def test_builder_runner_point_to_real_action_playbook(self):
        for role in PLAYBOOK_ROLES:
                rel = f"templates/agents/_shared/{role}.body.md"
                with self.subTest(rel=rel):
                    self.assertIn(PLAYBOOK_POINTER, read(rel), rel)

    def test_agents_block_pointer_section_mentions_verification_redlines(self):
        text = read("templates/AGENTS-编排节.md")
        self.assertIn("`references/verification-redlines.md`", text)
        self.assertIn("VR1–VR6", text)
        self.assertIn("`templates/playbooks/README.md`", text)
        playbook_index = read("templates/playbooks/README.md")
        self.assertIn("`real-action-verification.md`", playbook_index)

    def test_credential_placement_restriction_removed(self):
        """凭据落点限制已删除：模板只保留涉凭据上抛，不复述存放位置。"""
        for rel in X2_TEMPLATES:
            text = read(rel)
            with self.subTest(rel=rel):
                self.assertIn("涉凭据一律上抛", text, rel)
                for banned in ("凭据/会话文件按", "只放 `.scratch/`", "平台 env"):
                    self.assertNotIn(banned, text, f"{rel} 残留凭据落点限制：{banned}")
            for zone in ("沙箱", "共享目录", "线程工作区"):
                with self.subTest(rel=rel, zone=zone):
                    self.assertNotIn(zone, text, f"{rel} 残留 X2 落点复述：{zone}")


class DirectDispatchDefaultTest(unittest.TestCase):
    """2.2.34：helm 默认直派 worker，FirstMate 仅在多流/并行值守时创建。"""

    RUNTIMES = ("qoder", "claude", "opencode")
    FIRSTMATE_TRIGGER = "First Mate 仅 ≥2 活跃流或 Captain 要求并行值守时创建"

    def test_helm_defaults_to_direct_worker_dispatch(self):
        text = read("templates/agents/_shared/helm.body.md")
        self.assertIn("派 worker（默认", text)
        self.assertIn(self.FIRSTMATE_TRIGGER, text)
        self.assertNotIn("2. 派副舵", text, "旧默认（无条件派副舵）回退")
        self.assertNotIn("直接操作 worker", text)

    def test_flow_plan_writer_is_owner_not_helm(self):
        text = read("templates/agents/_shared/helm.body.md")
        self.assertIn(
            "plan 由 owner 写，非 owner 只发回执；单流单 worker 时 worker 即 owner",
            text)
        self.assertIn("总舵不写", text)

    def test_firstmate_declares_on_demand_start(self):
        from crew_cli.dispatch import role_base
        self.assertIn("总舵按需启动（≥2 活跃流或 Captain 要求并行值守）",
                      role_base.ROLE_META["firstmate"]["description"])


if __name__ == "__main__":
    unittest.main()
