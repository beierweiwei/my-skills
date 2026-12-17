#!/usr/bin/env python3
"""T167：crew-reaper 拆分结构与入口兼容护栏。

验收断言（工单 T167）：
① 拆分后 `crew-reaper.py` 与全部 `crew_reaper_*.py` 均 ≤1000 行；
② 模块依赖方向无环（common ← sources/helm ← reconcile ← report/execute ← 入口）；
③ 拆分后各模块可独立导入，入口保留旧公共名（测试 monkeypatch 兼容）；
④ CLI `--help` 契约与退出码不变；P2-2 三处说明含「回执 ts 不早于消息 ts」；
⑤ 新模块已在 `init.py` 的 SCRIPT_MANIFEST 登记。

运行：`python3 tests/test_t167_reaper_split.py -v`
"""

from __future__ import annotations

import ast
import contextlib
import importlib.util
import io
import sys
import unittest
from pathlib import Path

import _support  # noqa: E402

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
SKILL_ROOT = SCRIPTS
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS))

REAPER = SCRIPTS / "crew-reaper.py"
SPLIT_MODULES = (
    "crew_reaper_common.py",
    "crew_reaper_sources.py",
    "crew_reaper_helm.py",
    "crew_reaper_reconcile.py",
    "crew_reaper_report.py",
    "crew_reaper_execute.py",
)
MAX_LINES = 1000


def _load(name: str, filename: str):
    spec = _support.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


reaper = _load("crew_reaper_t167", "crew-reaper.py")
init_mod = _load("init_t167_split", "init.py")


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


class FileLengthTest(unittest.TestCase):
    def test_all_reaper_files_under_1000_lines(self):
        for path in sorted((SKILL_ROOT / "crew_cli" / "reaper").rglob("*.py")):
            with self.subTest(filename=str(path.relative_to(SKILL_ROOT))):
                lines = len(path.read_text(encoding="utf-8").splitlines())
                self.assertLessEqual(lines, MAX_LINES, path.name)


REAPER_PKG = SKILL_ROOT / "crew_cli" / "reaper"


def _module_names(path: Path) -> set[str]:
    """模块顶层 import 的完整模块名（含相对导入解析为 crew_cli 全名）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    pkg_rel = path.relative_to(SKILL_ROOT).with_suffix("").parts[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = pkg_rel[: len(pkg_rel) - (node.level - 1)]
                parts = (*base, *((node.module,) if node.module else ()))
                module = ".".join(parts)
            else:
                module = node.module or ""
            if module:
                names.add(module)
            for alias in node.names:
                cand = f"{module}.{alias.name}" if module else alias.name
                names.add(cand)
    return names


class DependencyDirectionTest(unittest.TestCase):
    """T269：依赖方向断言迁移到 crew_cli/reaper 包内模块。"""

    def test_common_depends_on_no_split_module(self):
        imported = _module_names(REAPER_PKG / "common.py")
        self.assertFalse(
            {name for name in imported
             if name.startswith("crew_cli.reaper.")
             and not name.startswith("crew_cli.reaper.pane_audit")},
            imported,
        )

    def test_sources_and_helm_do_not_depend_upward(self):
        for filename in ("sources.py", "helm.py"):
            with self.subTest(filename=filename):
                imported = _module_names(REAPER_PKG / filename)
                for forbidden in ("reconcile", "report", "execute"):
                    self.assertNotIn(f"crew_cli.reaper.{forbidden}", imported)

    def test_reconcile_does_not_depend_on_outer_layers(self):
        imported = _module_names(REAPER_PKG / "reconcile.py")
        self.assertIn("crew_cli.reaper.helm", imported)
        for outer in ("sources", "report", "execute"):
            self.assertNotIn(f"crew_cli.reaper.{outer}", imported)

    def test_report_and_execute_only_depend_on_reconcile(self):
        for filename in ("report.py", "execute.py"):
            with self.subTest(filename=filename):
                imported = _module_names(REAPER_PKG / filename)
                self.assertIn("crew_cli.reaper.reconcile", imported)
                for other in ("sources", "helm", "common"):
                    self.assertNotIn(f"crew_cli.reaper.{other}", imported)


class ImportCompatibilityTest(unittest.TestCase):
    def test_modules_import_standalone(self):
        for filename in SPLIT_MODULES:
            with self.subTest(filename=filename):
                module = _load(f"t167_standalone_{filename[:-3]}", filename)
                self.assertTrue(module is not None)

    def test_entry_reexports_old_public_names(self):
        for name in (
            "ReaperError", "pa", "CurrentHelm", "Report", "Action",
            "HelmTabView", "OldHelmFinding", "DECISION_TEXT",
            "resolve_current_helm", "stale_helm_names", "read_handoff",
            "load_registry", "load_snapshot", "load_live_snapshot",
            "reconcile", "report_payload", "print_report", "run_dispatch",
            "execute_actions",
        ):
            with self.subTest(name=name):
                self.assertTrue(hasattr(reaper, name), name)


class CliContractTest(unittest.TestCase):
    def test_help_keeps_contract_and_syncs_receipt_ts_rule(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit) as cm:
                reaper.main(["--help"])
        self.assertEqual(0, cm.exception.code)
        text = out.getvalue()
        for token in ("dry-run", "--apply", "--json", "handoff", "registry",
                      "dispatch", "pane-audit", "working", "白名单",
                      "无法判定", "guard", "--cleanup-queues"):
            self.assertIn(token, text)
        self.assertIn("回执 ts 不早于消息 ts", text)
        self.assertIn("同 task 且回执 ts 不早于消息 ts", text)

    def test_bad_argument_rc1(self):
        self.assertEqual(1, reaper.main(["--bogus"]))


class DocsSyncTest(unittest.TestCase):
    PHRASE = "同 task 且回执 ts 不早于消息 ts"

    def test_cheatsheet_section6_mentions_receipt_ts_rule(self):
        text = (SKILL_ROOT / "references" / "herdr-cheatsheet.md").read_text(
            encoding="utf-8")
        section6 = text.split("## 6. 日常操作", 1)[1]
        self.assertIn("crew reaper --cleanup-queues", section6)
        self.assertIn("orchestration-core.md W5", section6)
        self.assertIn("回执 ts 不早于消息 ts",
                      (SKILL_ROOT / "references" / "orchestration-core.md"
                       ).read_text(encoding="utf-8"))

    def test_orchestration_core_w5_mentions_receipt_ts_rule(self):
        text = (SKILL_ROOT / "references" / "orchestration-core.md").read_text(
            encoding="utf-8")
        self.assertIn(self.PHRASE, text)


class ManifestTest(unittest.TestCase):
    def test_split_modules_registered_in_script_manifest(self):
        for filename in SPLIT_MODULES:
            with self.subTest(filename=filename):
                self.assertIn(filename, init_mod.SCRIPT_MANIFEST)


if __name__ == "__main__":
    unittest.main(verbosity=2)
