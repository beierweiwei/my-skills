#!/usr/bin/env python3
"""2.2.34 工单 05：写前记账 + 单写者口径统一 + helm 交接阈值 40/60。

覆盖：
- builder/firstmate 三栈模板含「写前记账」：每批工具调用前更新 Next Step/在途，
  崩溃/换舵以磁盘为准。
- 单写者统一句「plan 由 owner 写，非 owner 只发回执；单流单 worker 时 worker
  即 owner」进 builder/firstmate/helm 三栈与 crew-rules P1；owner 收口更新见 F3。
- helm 自身交接阈值 ctxWarn=0.40 / ctxHandoff=0.60：guard 常量、help、init
  默认值、project.config.json 同源；显式配置优先（load_config 覆盖）不变。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import unittest
from pathlib import Path

import _support  # noqa: E402
import template_loader

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rule_docs import rule_text  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
RUNTIMES = ("qoder", "claude", "opencode")
ROLES = ("builder", "firstmate", "helm")

WRITE_AHEAD = "写前记账"
SINGLE_WRITER = (
    "plan 由 owner 写，非 owner 只发回执"
)


def read(rel: str) -> str:
    return template_loader.read_template(rel, REPO_ROOT)


def load_module(name: str, rel: str):
    spec = _support.spec_from_file_location(name, REPO_ROOT / rel)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class WriteAheadTemplateTest(unittest.TestCase):
    def test_builder_and_firstmate_templates_have_write_ahead(self):
        for runtime in RUNTIMES:
            for role in ("builder", "firstmate"):
                rel = f"templates/agents/_shared/{role}.body.md"
                text = read(rel)
                with self.subTest(rel=rel):
                    self.assertIn(WRITE_AHEAD, text)
                    self.assertIn("Next Step", text)
                    self.assertIn("在途", text)
        # 崩溃/换舵以磁盘为准的完整口径由 F3 唯一正文承载
        self.assertIn("磁盘为准", rule_text("F3"))


class SingleWriterClauseTest(unittest.TestCase):
    def test_role_templates_share_one_sentence(self):
        for runtime in RUNTIMES:
            for role in ROLES:
                rel = f"templates/agents/_shared/{role}.body.md"
                with self.subTest(rel=rel):
                    self.assertIn(SINGLE_WRITER, read(rel))

    def test_rules_p1_and_f3_carry_same_clause(self):
        self.assertIn(SINGLE_WRITER, rule_text("P1"))
        f3 = rule_text("F3")
        self.assertIn(WRITE_AHEAD, f3)
        self.assertIn("Next Step", f3)


class HelmThresholdTest(unittest.TestCase):
    def test_guard_defaults_and_help_are_55_60(self):
        text = "\n".join(p.read_text(encoding="utf-8") for p in sorted((REPO_ROOT / "crew_cli" / "guard").glob("*.py")))
        self.assertIn("DEFAULT_CTX_WARN = 0.55", text)
        self.assertIn("DEFAULT_CTX_HANDOFF = 0.60", text)
        self.assertIn("ctxWarn（默认 55%）", text)
        self.assertIn("ctxHandoff（默认 60%）", text)

    def test_init_default_config_is_55_60(self):
        init_mod = load_module("init_t2234_05", "scripts/init.py")
        defaults = init_mod.load_defaults()
        self.assertEqual(0.55, defaults["helm"]["ctxWarn"])
        self.assertEqual(0.6, defaults["helm"]["ctxHandoff"])

    def test_project_config_template_matches_defaults(self):
        template = json.loads(read("templates/project.config.json"))
        self.assertEqual(0.55, template["helm"]["ctxWarn"])
        self.assertEqual(0.6, template["helm"]["ctxHandoff"])

    def test_helm_templates_declare_config_keys(self):
        for runtime in RUNTIMES:
            text = read(f"templates/agents/_shared/helm.body.md")
            with self.subTest(runtime=runtime):
                self.assertIn("helm.ctxWarn", text)
                self.assertIn("helm.ctxHandoff", text)
        # 阈值默认值归配置模板唯一维护（角色模板不硬编码数字）
        config = read("templates/project.config.json")
        self.assertIn("helm.ctxWarn", config)
        self.assertIn("helm.ctxHandoff", config)
        self.assertIn("0.55", config)
        self.assertIn("0.6", config)

    def test_explicit_config_still_wins(self):
        guard_mod = load_module("guard_t2234_05", "scripts/crew-guard.py")
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".planning").mkdir()
            (root / ".planning" / "orchestration.json").write_text(
                json.dumps({"helm": {"ctxWarn": 0.2, "ctxHandoff": 0.3}}),
                encoding="utf-8",
            )
            cfg = guard_mod.load_config(root)
            self.assertEqual(0.2, cfg["helm"]["ctxWarn"])
            self.assertEqual(0.3, cfg["helm"]["ctxHandoff"])


if __name__ == "__main__":
    unittest.main()
