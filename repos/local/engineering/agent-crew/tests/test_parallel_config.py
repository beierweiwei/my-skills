#!/usr/bin/env python3
"""并行配置：parallel.enabled / parallel.max 默认值、preflight 校验与 crew ops config 查询。"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import _support  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from crew_cli.core import config as crew_config  # noqa: E402
from crew_cli.ops.preflight import ticket as pf_ticket  # noqa: E402

BASE = """# 工单：示例
## 目标
演示并行配置校验。
## 边界
事项类别：feature；只改示例文件。
## 验收断言
preflight 通过。
"""

SECTION = """## 并行依赖分析
- 切片与输入输出：A：读 a.py 写 b.py；B：读 c.py 写 d.py
- 依赖：无
- 判定：{verdict}；并行上限：{limit}
- 冲突点：无
- 依据：不同文件
"""


def run_ops(root: Path, *argv: str) -> tuple[int, str]:
    import importlib.util
    spec = _support.spec_from_file_location("crew_ops_parallel_cfg", SCRIPTS / "crew-ops.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["crew_ops_parallel_cfg"] = mod
    spec.loader.exec_module(mod)
    out = io.StringIO()
    with redirect_stdout(out):
        code = mod.main(["--root", str(root), *argv])
    return code, out.getvalue()


class ParallelConfigDefaultsTest(unittest.TestCase):
    def test_defaults_same_across_sources(self):
        tpl = json.loads((ROOT / "templates/project.config.json").read_text(encoding="utf-8"))
        self.assertEqual({"enabled": True, "max": 4}, tpl["parallel"])
        self.assertEqual(tpl["parallel"], crew_config.DEFAULT_CONFIG["parallel"])
        from crew_cli.admin.init import common as init_common
        self.assertEqual(tpl["parallel"], init_common.DEFAULT_CONFIG["parallel"])

    def test_parallel_settings_fallback_and_override(self):
        self.assertEqual((True, 4), crew_config.parallel_settings({}))
        self.assertEqual((False, 2), crew_config.parallel_settings(
            {"parallel": {"enabled": False, "max": 2}}))
        self.assertEqual((True, 4), crew_config.parallel_settings(
            {"parallel": {"enabled": "no", "max": "bad"}}))
        self.assertEqual((True, 1), crew_config.parallel_settings(
            {"parallel": {"max": 0}}))


class ParallelPreflightConfigTest(unittest.TestCase):
    def test_disabled_rejects_parallel_verdict(self):
        errors, _ = pf_ticket.validate_parallel_section(
            BASE + SECTION.format(verdict="parallel", limit="2/4"),
            parallel_enabled=False)
        self.assertTrue(any("parallel.enabled=false" in item for item in errors), errors)

    def test_max_limits_limit_and_denominator(self):
        ok_text = BASE + SECTION.format(verdict="parallel", limit="2/2")
        errors, values = pf_ticket.validate_parallel_section(
            ok_text, parallel_max=2)
        self.assertEqual([], errors)
        self.assertEqual("2/2", values["并行上限"])
        bad_denom = pf_ticket.validate_parallel_section(
            BASE + SECTION.format(verdict="parallel", limit="2/4"),
            parallel_max=2)
        self.assertTrue(bad_denom[0])
        bad_value = pf_ticket.validate_parallel_section(
            BASE + SECTION.format(verdict="parallel", limit="3/2"),
            parallel_max=2)
        self.assertTrue(any("超过配置上限 2" in item for item in bad_value[0]))

    def test_check_parallel_analysis_reads_project_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".crew").mkdir()
            (root / ".crew/orchestration.json").write_text(json.dumps(
                {"parallel": {"enabled": False, "max": 2}}), encoding="utf-8")
            ticket = root / "ticket.md"
            ticket.write_text(BASE + SECTION.format(
                verdict="parallel", limit="2/2"), encoding="utf-8")
            result = pf_ticket.check_parallel_analysis(ticket, root)
            self.assertFalse(result["ok"])
            self.assertIn("parallel.enabled=false", result["value"])


class OpsConfigCommandTest(unittest.TestCase):
    def test_ops_config_text_and_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".crew").mkdir()
            (root / ".crew/orchestration.json").write_text(json.dumps(
                {"parallel": {"enabled": False, "max": 2}}), encoding="utf-8")
            code, out = run_ops(root, "config")
            self.assertEqual(0, code)
            self.assertIn("parallel.enabled = false", out)
            self.assertIn("parallel.max = 2", out)
            code, out = run_ops(root, "config", "--json")
            self.assertEqual(0, code)
            self.assertEqual({"parallel": {"enabled": False, "max": 2}},
                             json.loads(out))


if __name__ == "__main__":
    unittest.main()
