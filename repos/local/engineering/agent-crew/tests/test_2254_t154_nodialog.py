#!/usr/bin/env python3
"""T154：从提示词与工具层消灭非总舵角色的交互式选择框。

验收断言：
① claude 非总舵角色模板 frontmatter 的 disallowedTools 含 AskUserQuestion；
② claude 总舵模板保留 AskUserQuestion（仅总舵可向 Captain 发起选择）；
③ 非总舵角色提示词（共享正文 + opencode 独立正文）含工单要求的硬规则：
   禁止交互式选择框/提问工具/「请确认后继续」等待，遇阻按 blocked 回执
   （--missing 写事实/授权/数据/环境）上报总舵；
④ 组合产物（claude/qoder/opencode）正文含该硬规则；claude 非 helm 组合
   frontmatter 含 AskUserQuestion、helm 不含；
⑤ dispatch claude 首注入提示词同步该口径；
⑥ dispatch deliver_claude 启动参数真实下发 --disallowedTools（工具层生效，
   不只停留在文件 frontmatter）；helm 不下发 AskUserQuestion；
⑦ references/receipts.md 补 blocked 回执=唯一上报通道入口。

运行：导出 PYTHONPATH=tests 后
`python3 -m unittest scripts.tests.test_2254_t154_nodialog -v`
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402
import template_loader  # noqa: E402

SKILL_DIR = Path(__file__).resolve().parent.parent
DISPATCH = SKILL_DIR / "scripts" / "dispatch.py"
_spec = _support.spec_from_file_location("dispatch_t154", DISPATCH)
dispatch_mod = importlib.util.module_from_spec(_spec)
sys.modules["dispatch_t154"] = dispatch_mod
_spec.loader.exec_module(dispatch_mod)

NON_HELM_ROLES = ("builder", "firstmate", "planner", "reviewer", "runner", "scout")
# P2-1 涉及 5 份 worker 正文（firstmate 本来没有旧「确有不明确」句）
WORKER_ROLES = ("builder", "planner", "reviewer", "runner", "scout")
ALL_ROLES = ("helm",) + NON_HELM_ROLES
RUNTIMES = ("claude", "qoder", "opencode")
CAPABILITIES = {
    "helm": ["read", "dispatch"],
    "firstmate": ["read", "write-docs", "dispatch"],
    "builder": ["read", "write-code", "run-commands"],
    "planner": ["read", "write-docs"],
    "reviewer": ["read", "report"],
    "runner": ["read", "run-commands"],
    "scout": ["read", "report"],
}
LIFECYCLE = {
    "helm": "persistent",
    "firstmate": "persistent",
    "builder": "keep-until",
    "reviewer": "review-loop",
}
# 硬规则标记：非总舵角色一律禁交互式选择框（各角色完整措辞不同，见下方分角色断言）。
HARD_RULE = "交互式选择框"
# S3 模板重写后 worker 与 firstmate 共享正文措辞不同，分别快照断言。
WORKER_HARD_RULE = (
    "不明确时立即按 blocked 回执上报（`--missing` 写清事实/授权/数据/环境），"
    "不原地提问或等待；禁交互式选择框"
)
FIRSTMATE_HARD_RULE = (
    "禁用交互式选择框、提问工具或「请确认后继续」式等待；"
    "需人工决策/授权/权限时按 blocked 回执（`--missing` 写清事实/授权/数据/环境）"
    "上报总舵，不在原地等待"
)
NO_ASK_RULE = "不明确时立即 blocked 回执上报，不原地提问/等待"
NO_ASK_RULE_BODY = WORKER_HARD_RULE
OLD_ASK_RULE = "确有不明确"
FRONTMATTER_RE = re.compile(r"disallowedTools:\s*\[([^\]]*)\]")


def read(rel: str) -> str:
    # S3 起 opencode/三栈角色模板用 {{include:...}} 共享 _shared/*.body.md。
    return template_loader.read_template(rel, SKILL_DIR)


def disallowed_tools(rel: str) -> list[str]:
    match = FRONTMATTER_RE.search(read(rel))
    if not match:
        return []
    return [item.strip() for item in match.group(1).split(",") if item.strip()]


class TemplateToolLayerTest(unittest.TestCase):
    def _claude_disallowed(self, role: str) -> list[str]:
        from crew_cli.dispatch import role_base
        fm = role_base.frontmatter_text("claude", role).splitlines()
        line = next(line for line in fm if line.startswith("disallowedTools:"))
        return [item.strip() for item in line.split("[", 1)[1].rstrip("]").split(",")]

    def test_claude_non_helm_frontmatter_disables_ask_user_question(self):
        for role in NON_HELM_ROLES:
            with self.subTest(role=role):
                self.assertIn("AskUserQuestion", self._claude_disallowed(role), role)

    def test_claude_helm_keeps_ask_user_question(self):
        self.assertNotIn("AskUserQuestion", self._claude_disallowed("helm"), "helm")


class PromptLayerTest(unittest.TestCase):
    def assert_hard_rule(self, text: str, rel: str, role: str) -> None:
        self.assertIn(HARD_RULE, text, rel)
        self.assertIn("blocked 回执", text, rel)
        self.assertIn("`--missing`", text, rel)
        self.assertIn("事实/授权/数据/环境", text, rel)
        if role == "firstmate":
            self.assertIn(FIRSTMATE_HARD_RULE, text, rel)
            self.assertIn("上报总舵", text, rel)
            self.assertIn("不在原地等待", text, rel)
        else:
            self.assertIn(WORKER_HARD_RULE, text, rel)
            self.assertIn("不原地提问或等待", text, rel)

    def test_shared_non_helm_bodies_have_hard_rule(self):
        for role in NON_HELM_ROLES:
            rel = f"templates/agents/_shared/{role}.body.md"
            text = read(rel)
            self.assert_hard_rule(text, rel, role)
            if role in WORKER_ROLES:
                self.assertIn(NO_ASK_RULE_BODY, text, rel)
                self.assertNotIn(OLD_ASK_RULE, text, rel)

    def test_opencode_non_helm_templates_have_hard_rule(self):
        for role in NON_HELM_ROLES:
            rel = f"templates/agents/_shared/{role}.body.md"
            text = read(rel)
            self.assert_hard_rule(text, rel, role)
            if role in WORKER_ROLES:
                self.assertIn(NO_ASK_RULE_BODY, text, rel)
                self.assertNotIn(OLD_ASK_RULE, text, rel)

    def test_ticket_uses_blocked_not_ask(self):
        text = read("templates/_templates/ticket.md")
        self.assertIn(NO_ASK_RULE, text)
        self.assertNotIn(OLD_ASK_RULE, text)

    def test_receipts_points_to_autonomy_rule(self):
        receipts = read("references/receipts.md")
        self.assertIn(
            "](orchestration-core.md)「自主推进（never-block-on-the-human）」",
            receipts)
        core = read("references/orchestration-core.md")
        self.assertIn("blocked 回执是唯一上报通道", core)
        self.assertIn("禁用交互式选择框", core)
        self.assertIn("请确认后继续", core)

    def test_first_inject_prompt_defers_hard_rule_to_role_files(self):
        # 2.2.108/P0：首注入只留身份与入口，禁交互规则由角色文件承担。
        self.assertNotIn("{dialog_rule}", dispatch_mod.CLAUDE_FIRST_INJECT_TEMPLATE)
        self.assertNotIn(HARD_RULE, dispatch_mod.CLAUDE_FIRST_INJECT_TEMPLATE)
        for role in ("builder", "runner", "reviewer", "scout", "planner",
                     "firstmate"):
            text = read(f"templates/agents/_shared/{role}.body.md")
            self.assertIn(HARD_RULE, text, role)
            self.assertIn("--missing", text, role)
        rule = dispatch_mod.CLAUDE_DIALOG_RULE
        self.assertIn(HARD_RULE, rule)
        self.assertIn("--missing", rule)
        self.assertIn("blocked 回执", rule)
        self.assertNotIn("交互式选择框", dispatch_mod.CLAUDE_DIALOG_RULE_HELM)

    def test_guard_stall_reinject_template_has_hard_rule(self):
        # T233：stall 重投模板随引擎拆到 crew_wake_stall.py（guard 不再内联）。
        spec = _support.spec_from_file_location(
            "crew_wake_stall_t154", SKILL_DIR / "scripts" / "crew_wake_stall.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules["crew_wake_stall_t154"] = module
        spec.loader.exec_module(module)
        text = module.STALL_REINJECT_TEMPLATE
        self.assertIn(HARD_RULE, text)
        self.assertIn("blocked 回执", text)
        self.assertIn("--missing", text)
        self.assertNotIn("一次问清后按工单默认继续", text)


class ProjectFixture(unittest.TestCase):
    """最小项目夹具：真实技能模板 + 临时项目角色 stub。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.root = self.base / "proj"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        config = {
            "projectId": "proj",
            "projectName": "Probe",
            "skillRoot": str(SKILL_DIR),
            "skillVersion": "2.2.54",
            "portfolioDir": ".planning/portfolio",
            "roles": {"enabled": list(ALL_ROLES)},
            "hooks": {"gatePolicy": {"appendGates": []}, "customRoles": []},
            "redLines": ["probe red line"],
        }
        config_path = self.root / ".crew/orchestration.json"
        config_path.parent.mkdir(parents=True)
        config_path.write_text(
            json.dumps(config, ensure_ascii=False), encoding="utf-8")

    def write_role(self, role: str, runtime: str = "claude") -> Path:
        path = dispatch_mod.role_file_path(self.root, runtime, role, False)
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = {
            "id": role,
            "extends": f"skill:{role}",
            "managed": False,
            "capabilities": CAPABILITIES[role],
            "gates": [],
            "lifecycle": LIFECYCLE.get(role, "one-shot"),
            "prompt": path.relative_to(self.root).as_posix(),
        }
        frontmatter = f"name: {role}\ndescription: probe overlay"
        path.write_text(
            "---\n" + frontmatter + "\n---\n"
            + "<!-- crew-role\n"
            + json.dumps(descriptor, ensure_ascii=False)
            + "\n-->\n# probe\n",
            encoding="utf-8")
        return path

    def compose(self, role: str, runtime: str):
        outcome = dispatch_mod.build_compose(self.root, role, runtime)
        self.assertTrue(outcome.ok, (runtime, role, outcome.errors))
        return outcome


class ComposedProductTest(ProjectFixture):
    def test_non_helm_composed_body_has_hard_rule(self):
        for runtime in RUNTIMES:
            for role in NON_HELM_ROLES:
                self.write_role(role, runtime)
                with self.subTest(runtime=runtime, role=role):
                    outcome = self.compose(role, runtime)
                    self.assertIn(HARD_RULE, outcome.composed_body)
                    expected = (FIRSTMATE_HARD_RULE if role == "firstmate"
                                else WORKER_HARD_RULE)
                    self.assertIn(expected, outcome.composed_body)

    def test_claude_non_helm_composed_frontmatter_disallows_question(self):
        for role in NON_HELM_ROLES:
            self.write_role(role, "claude")
            with self.subTest(role=role):
                outcome = self.compose(role, "claude")
                tools = dispatch_mod.parse_list(
                    outcome.base_frontmatter, "disallowedTools")
                self.assertIn("AskUserQuestion", tools)

    def test_claude_helm_composed_keeps_question(self):
        self.write_role("helm", "claude")
        outcome = self.compose("helm", "claude")
        self.assertNotIn(HARD_RULE, outcome.composed_body)
        tools = dispatch_mod.parse_list(
            outcome.base_frontmatter, "disallowedTools")
        self.assertNotIn("AskUserQuestion", tools)
        self.assertIn("Monitor", tools)

    def test_helm_firstmate_disable_monitor_only(self):
        for role in ("helm", "firstmate"):
            self.write_role(role, "claude")
            with self.subTest(role=role):
                outcome = self.compose(role, "claude")
                tools = dispatch_mod.parse_list(
                    outcome.base_frontmatter, "disallowedTools")
                self.assertIn("Monitor", tools)
        for role in ("builder", "planner", "reviewer", "runner", "scout"):
            self.write_role(role, "claude")
            with self.subTest(role=role):
                outcome = self.compose(role, "claude")
                tools = dispatch_mod.parse_list(
                    outcome.base_frontmatter, "disallowedTools")
                self.assertNotIn("Monitor", tools)


class DeliverClaudeToolFlagsTest(ProjectFixture):
    """真实调用 deliver_claude（拦 herdr），核启动参数而非只看模板文本。"""

    def setUp(self):
        super().setUp()
        for role in ("helm", "builder"):
            self.write_role(role, "claude")
        self.calls: list[list[str]] = []
        original_run = dispatch_mod.run_herdr
        original_log = dispatch_mod._log_first_inject

        def fake_run(argv, timeout=None):
            self.calls.append(list(argv))
            if argv[:3] == ["herdr", "pane", "read"]:
                return "user@host:~$ "

        dispatch_mod.run_herdr = fake_run
        dispatch_mod._log_first_inject = lambda *a, **k: None
        self.addCleanup(setattr, dispatch_mod, "run_herdr", original_run)
        self.addCleanup(setattr, dispatch_mod, "_log_first_inject", original_log)

    def _start_argv(self, role: str) -> list[str]:
        outcome = self.compose(role, "claude")
        run_dir = self.base / "run"
        dispatch_mod.deliver_claude(
            outcome, f"proj-{role}", "wX:p1", run_dir,
            "bypass_permissions", "glm-test")
        starts = [call for call in self.calls
                  if call[:3] == ["herdr", "agent", "start"]]
        self.assertEqual(1, len(starts), self.calls)
        return starts[0]

    def _prompt_text(self, role: str) -> str:
        self._start_argv(role)
        prompts = [call for call in self.calls
                   if call[:3] == ["herdr", "agent", "prompt"]]
        self.assertEqual(1, len(prompts), self.calls)
        return prompts[0][4]

    @staticmethod
    def _tool_values(argv: list[str], flag: str) -> list[str]:
        if flag not in argv:
            return []
        values: list[str] = []
        for token in argv[argv.index(flag) + 1:]:
            if token.startswith("--"):
                break
            values.append(token)
        return values

    def test_builder_start_disables_ask_user_question(self):
        argv = self._start_argv("builder")
        tools = self._tool_values(argv, "--disallowedTools")
        self.assertIn("AskUserQuestion", tools, argv)
        # 既有 tool 约束不回退；Monitor 只禁编排角色
        self.assertIn("SendMessage", tools, argv)
        self.assertNotIn("Monitor", tools, argv)

    def test_helm_start_keeps_ask_user_question(self):
        argv = self._start_argv("helm")
        tools = self._tool_values(argv, "--disallowedTools")
        self.assertNotIn("AskUserQuestion", tools, argv)
        self.assertIn("SendMessage", tools, argv)
        self.assertIn("Monitor", tools, argv)

    def test_model_flag_still_last(self):
        argv = self._start_argv("builder")
        self.assertIn("--", argv)
        self.assertEqual(["--model", "glm-test"], argv[-2:], argv)

    def test_builder_first_inject_stays_slim(self):
        # 2.2.108/P0 + T329：首注入不复述角色规则/启动摘要；只留身份与入口。
        template = dispatch_mod.CLAUDE_FIRST_INJECT_TEMPLATE.format(
            name="w-builder", role="builder")
        self.assertNotIn(HARD_RULE, template)
        self.assertNotIn("--missing", template)
        self.assertNotIn("首报", template)
        self.assertNotIn("启动摘要", template)
        self.assertNotIn("动作清单", template)
        self.assertNotIn("职责边界", template)
        self.assertNotIn(".crew/agents/builder.md", template)
        self.assertIn("crew read role builder", template)
        self.assertIn("工单随后续消息投递，收到后执行", template)
        self.assertNotIn("工单在本次注入消息中", template)
        self.assertLessEqual(len(template.encode("utf-8")), 200)
        role_text = read("templates/agents/_shared/builder.body.md")
        self.assertIn(HARD_RULE, role_text)
        self.assertIn("--missing", role_text)

    def test_helm_first_inject_stays_slim(self):
        template = dispatch_mod.CLAUDE_FIRST_INJECT_TEMPLATE.format(
            name="w-helm", role="helm")
        self.assertNotIn("交互式选择框", template)
        self.assertNotIn("一次问清后按工单默认继续", template)
        self.assertNotIn("启动摘要", template)
        self.assertLessEqual(len(template.encode("utf-8")), 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
