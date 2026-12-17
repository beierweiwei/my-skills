#!/usr/bin/env python3
"""T241：crew-ops 指令暴露面补齐（单一真源入口）。

覆盖：
A. helm/firstmate 三栈角色模板动作清单均暴露 task/handoff/receipt 入口；
B. 工单模板与派单指引有 task show 查询指针；
C. preflight 摘要/输出带 crew-ops 入口指针且摘要 ≤2KB；
D. orchestration-core 单一入口说明；crew-read.py task 仅 fallback。
"""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

import _support  # noqa: E402
import template_loader  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
SKILL = SCRIPTS
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _read(rel: str) -> str:
    text = (SKILL / rel).read_text(encoding="utf-8")
    if rel.startswith("templates/agents/"):
        return template_loader.expand_includes(text, SKILL)
    return text


def _load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


OPS_MARKERS = (
    "crew ops task running|open|ready",
    "crew ops handoff read|write",
    "crew ops receipt pending",
)
ROLE_FILES = (
    "templates/agents/qoder/helm.md",
    "templates/agents/opencode/helm.md",
    "templates/agents/claude/helm.md",
    "templates/agents/qoder/firstmate.md",
    "templates/agents/opencode/firstmate.md",
    "templates/agents/claude/firstmate.md",
)


class RoleExposureTest(unittest.TestCase):
    def test_three_stacks_expose_ops_entries(self):
        for rel in ROLE_FILES:
            text = _read(rel)
            for marker in OPS_MARKERS:
                self.assertIn(marker, text, f"{rel} 缺少 {marker}")

    def test_helm_handoff_has_brief_and_task_show(self):
        for rel in ROLE_FILES[:3]:
            text = _read(rel)
            self.assertIn("crew plan status --brief", text, rel)
            self.assertIn("task show <id>", text, rel)

    def test_shared_bodies_route_queries_to_ops(self):
        helm = _read("templates/agents/_shared/helm.body.md")
        mate = _read("templates/agents/_shared/firstmate.body.md")
        self.assertIn("任务/交接/回执查 `crew ops`", helm)
        self.assertIn("任务/交接/回执查 `crew ops`", mate)


class TicketExposureTest(unittest.TestCase):
    def test_ticket_template_task_pointer(self):
        text = _read("templates/_templates/ticket.md")
        self.assertIn("crew ops task show <id> --file", text)
        self.assertIn("crew ops task running|open|ready", text)

    def test_dispatch_guides_task_pointer(self):
        for rel in ("references/dispatch.md",
                    "templates/playbooks/dispatch-preflight.md"):
            text = _read(rel)
            self.assertIn("crew ops task show <id> --file", text, rel)


class PreflightExposureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pf = _load("t241_preflight_mod", "crew-preflight.py")

    def test_summary_has_pointer_and_cap(self):
        checks = [
            {"id": "a", "available": True, "ok": True, "detail": "ok"},
            {"id": "b", "available": True, "ok": False, "detail": "坏了" * 200},
        ]
        text = self.pf.render_summary(checks, None)
        self.assertIn("crew ops task running|open|ready|show", text)
        self.assertIn("crew ops handoff read|write", text)
        self.assertIn("crew ops receipt pending", text)
        self.assertLessEqual(len(text.encode("utf-8")), 2048)

    def test_full_text_has_pointer(self):
        checks = [{"id": "c0", "title": "项0", "available": True, "ok": True,
                   "value": "v", "source": "s", "detail": ""}]
        text = self.pf.render_text(Path("."), None, "", checks)
        self.assertIn("crew ops task running|open|ready|show", text)


class SingleSourceTest(unittest.TestCase):
    def test_orchestration_core_single_entry(self):
        text = _read("references/orchestration-core.md")
        self.assertIn("公共操作单一入口（crew ops）", text)
        self.assertIn("crew ops", text)
        self.assertIn("`crew read task` 仅作启动摘要失败 fallback", text)

    def test_read_task_kept_as_fallback_only(self):
        # T267：dispatch 实现在 crew_cli/dispatch/ 包，拼接包内模块检查
        pkg = SKILL / "crew_cli" / "dispatch"
        dispatch_text = "".join(path.read_text(encoding="utf-8")
                                for path in sorted(pkg.glob("*.py")))
        pkg = SKILL / "crew_cli" / "ops" / "read"
        read_text = "".join(path.read_text(encoding="utf-8")
                            for path in sorted(pkg.glob("*.py")))
        self.assertIn("（fallback）", dispatch_text)
        self.assertIn("常规任务查询用", dispatch_text)
        self.assertIn("启动摘要失败 fallback", read_text)


if __name__ == "__main__":
    unittest.main()
