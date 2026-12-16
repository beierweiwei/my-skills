#!/usr/bin/env python3
"""T201 既有流程索引/派单前置/plan 边界/在途凭据 + T200 P2 收尾。"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_SCRIPTS))
sys.dont_write_bytecode = True


def _load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, _SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


ps = _load("ps_t201", "plan-status.py")
pc = _load("pc_t201", "plan_checks.py")
pf = _load("pf_t201", "crew-preflight.py")
pd = _load("pd_t201", "plan_digest.py")
identity = _load("identity_t200", "crew_identity.py")
dispatch = _load("dispatch_t200", "dispatch.py")


def _portfolio(root: Path, index_text: str | None) -> None:
    pdir = root / ".planning" / "portfolio"
    pdir.mkdir(parents=True)
    (pdir / "task_plan.md").write_text(
        "# Portfolio\n\n## Status\n- active\n\n## Next Step\n- [ ] 推进\n\n"
        "## 待 Captain\n- 无\n", encoding="utf-8")
    if index_text is not None:
        (pdir / "process-index.md").write_text(index_text, encoding="utf-8")


def _digest(root: Path) -> str:
    proc = subprocess.run(
        [*_support.script_argv(_SCRIPTS / "plan-status.py"), "--digest",
         "--root", str(root)],
        text=True, capture_output=True, check=False, timeout=60)
    return proc.stdout


class ProcessIndexDigestTest(unittest.TestCase):
    def test_digest_emits_index_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _portfolio(root, "# 既有流程索引\n\n- 发版：`scripts/release.sh`\n"
                             "- 部署：`docs/deploy.md`\n")
            out = _digest(root)
            self.assertIn("## 既有流程索引", out)
            self.assertIn("scripts/release.sh", out)
            self.assertIn("docs/deploy.md", out)

    def test_oversize_index_gives_pointer_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _portfolio(root, "# 既有流程索引\n\n" + "- 长行 " + "x" * 3000 + "\n")
            out = _digest(root)
            self.assertIn("只给指针", out)
            self.assertIn("process-index.md", out)
            self.assertNotIn("x" * 100, out)

    def test_missing_index_is_explicit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _portfolio(root, None)
            out = _digest(root)
            self.assertIn("## 既有流程索引", out)
            self.assertIn("未配置", out)

    def test_boot_digest_includes_index_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _portfolio(root, "# 既有流程索引\n\n- 发版：`scripts/release.sh`\n")
            proc = subprocess.run(
                [*_support.script_argv(_SCRIPTS / "plan-status.py"), "--digest",
                 "--boot", "--root", str(root)],
                text=True, capture_output=True, check=False, timeout=60)
            self.assertIn("## 0. BOOT", proc.stdout)
            self.assertIn("## 既有流程索引", proc.stdout)
            self.assertIn("scripts/release.sh", proc.stdout)

    def test_boot_fit_trim_keeps_pointer(self):
        pd.bind(ps)
        pd._ensure()
        lines = [
            "# 交接 digest", "## 0. BOOT", "- 读取预算",
            "## 既有流程索引", "- 长行 " + "x" * 200, "- 第二行 " + "y" * 200,
        ]
        out = pd._boot_fit(lines, 10)
        self.assertTrue(any("已裁" in line for line in out), out)
        self.assertTrue(any("--handover" in line for line in out), out)


RESEARCH_TICKET = """# 工单：调研发版流程
## 目标
调研现有发版流程。
## 边界
任务类型：分析；事项类别：feature；固定输入：不适用；成本上限：1 轮；停手：超时 blocked
## 验收断言
- 给出结论；改动类型：docs-rules
"""


class PreflightProcessIndexTest(unittest.TestCase):
    def test_research_ticket_without_field_warns(self):
        errors, values, hints = pf.validate_task_scope(RESEARCH_TICKET)
        self.assertTrue(any("已查既有流程" in item for item in errors), errors)
        self.assertTrue(values["enforce_block"])
        self.assertTrue(any("process-index" in item for item in hints), hints)

    def test_execution_ticket_mentioning_assessment_not_blocked(self):
        text = RESEARCH_TICKET.replace("任务类型：分析", "任务类型：执行").replace(
            "调研现有发版流程。", "修复发版流程并做回归评估。")
        errors, _values, _hints = pf.validate_task_scope(text)
        self.assertFalse(any("已查既有流程" in item for item in errors), errors)

    def test_research_ticket_with_field_passes(self):
        text = RESEARCH_TICKET.replace(
            "任务类型：分析；事项类别：feature；",
            "任务类型：分析；事项类别：feature；已查既有流程：`.planning/portfolio/process-index.md` "
            "命中发版；")
        errors, _values, _hints = pf.validate_task_scope(text)
        self.assertFalse(any("已查既有流程" in item for item in errors), errors)


class PlanBoundaryTest(unittest.TestCase):
    def test_rule_sections_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan = root / ".planning" / "s1" / "task_plan.md"
            plan.parent.mkdir(parents=True)
            plan.write_text("# 流\n\n## 规则\n- 派单先做 X\n", encoding="utf-8")
            issues = pc.rule_sections(root)
            self.assertEqual(1, len(issues), issues)
            self.assertIn("task_plan.md:3", issues[0])
            item = pf.check_plan_boundary(root)
            self.assertFalse(item["ok"], item)
            self.assertIn("规则类段落", item["value"])

    def test_clean_plan_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan = root / ".planning" / "s1" / "task_plan.md"
            plan.parent.mkdir(parents=True)
            plan.write_text("# 流\n\n## Next Step\n- [ ] 做\n", encoding="utf-8")
            self.assertEqual([], pc.rule_sections(root))

    def test_phase_title_with_rule_keyword_not_flagged(self):
        """T203：阶段标题含「规则补强」是结构行，不按规则正文告警。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan = root / ".planning" / "s1" / "task_plan.md"
            plan.parent.mkdir(parents=True)
            plan.write_text(
                "# 流\n\n## Phases\n\n### Phase 8: 规则补强\n"
                "- [ ] 补规则\n\n**Status:** pending\n",
                encoding="utf-8")
            self.assertEqual([], pc.rule_sections(root))


class InflightCredentialTest(unittest.TestCase):
    def test_missing_credential_marked(self):
        line = "- **s1** Next Step：在途等回执"
        self.assertTrue(ps._annotate_inflight(line).endswith("（凭据待识别）"))

    def test_bare_hex_not_treated_as_credential(self):
        """T203：裸 hex/数字不再当作 commit，仍标凭据待识别。"""
        for text in ("- 在途 1234567", "- 在途 deadbeef"):
            self.assertTrue(
                ps._annotate_inflight(text).endswith("（凭据待识别）"), text)

    def test_receipt_or_commit_kept(self):
        for text in ("- 在途 receipt:r-123", "- 在途 commit:abcdef1",
                     "- 在途 sha=abcdef1", "- 在途 abcdef1 提交"):
            self.assertEqual(text, ps._annotate_inflight(text))


class IdentityP2Test(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.crew = self.root / ".crew" / "runtime"
        self.crew.mkdir(parents=True, exist_ok=True)
        self.registry = self.crew / "dispatch-agents.json"

    def _write(self, data: dict) -> None:
        self.registry.write_text(json.dumps(data), encoding="utf-8")

    def test_role_missing_falls_back_to_name(self):
        self._write({"s1-firstmate": {"pane": "p1"}})
        self.assertEqual({"s1-firstmate"},
                         identity.resolve_recipient_names(self.root, "firstmate"))

    def test_missing_firstmate_warns_not_silent(self):
        identity._WARNED_MISSING.clear()
        self._write({"helm-main": {"role": "helm", "pane": "p1"}})
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            names = identity.resolve_recipient_names(self.root, "firstmate")
        self.assertEqual(set(), names)
        self.assertIn("fail-closed", stderr.getvalue())

    def test_registry_path_cached(self):
        identity._default_registry_path_cached.cache_clear()
        first = identity.default_registry_path(self.root)
        second = identity.default_registry_path(self.root)
        self.assertEqual(first, second)
        self.assertGreaterEqual(
            identity._default_registry_path_cached.cache_info().hits, 1)


class ComposeBytesTest(unittest.TestCase):
    def test_composed_body_bytes_is_utf8_body_only(self):
        outcome = dispatch.ComposeOutcome(report={}, composed_body="中文")
        self.assertEqual(len("中文".encode("utf-8")),
                         outcome.composed_body_bytes)


if __name__ == "__main__":
    unittest.main(verbosity=2)
