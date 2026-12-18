#!/usr/bin/env python3
"""T174：合并点前秒级静态门 premerge_check 的单元/回归测试。

覆盖四类门各正反例，以及 --json / rc（0 全绿、1 有红、2 无法运行）。
运行：python3 -m unittest discover -s tests -t tests -p test_premerge_check.py
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import sys as _sys_premerge
from pathlib import Path as _Path_premerge

_sys_premerge.path.insert(0, str(_Path_premerge(__file__).resolve().parent.parent / "tools"))
import premerge_check as pc  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
SKILL_ROOT = SCRIPTS
GIT = ["git", "-c", "user.name=t174", "-c", "user.email=t174@example.invalid"]


def git(repo: Path, *args: str) -> str:
    proc = subprocess.run([*GIT, "-C", str(repo), *args], capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def make_repo(tmp: Path) -> str:
    """建最小技能仓：scripts/crew-lint.py、tests/test_thing.py、base 提交。"""
    (tmp / "tests").mkdir(parents=True)
    (tmp / "tools").mkdir(parents=True)
    (tmp / "tools" / "premerge_baseline.json").write_text(
        '{"items": []}\n', encoding="utf-8")
    (tmp / "scripts").mkdir(parents=True)
    (tmp / "scripts" / "thing.py").write_text("def short():\n    return 1\n", encoding="utf-8")
    (tmp / "tests" / "test_thing.py").write_text("import unittest\n", encoding="utf-8")
    (tmp / "templates").mkdir()
    (tmp / "templates" / "ok.md").write_text("x\n", encoding="utf-8")
    (tmp / "README.md").write_text("base\n", encoding="utf-8")
    git(tmp, "init", "-q")
    git(tmp, "add", "-A")
    git(tmp, "commit", "-q", "-m", "base")
    return git(tmp, "rev-parse", "HEAD")


def lint_ok(root: Path, args: list[str]) -> tuple[int, str]:
    return 0, "crew-lint: ok"


class LengthGateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="t174-len-"))

    def write(self, rel: str, text: str) -> None:
        path = self.tmp / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    EMPTY = {"file": {}, "function": {}}

    def test_short_function_passes(self) -> None:
        self.write("scripts/a.py", "def f():\n    return 1\n")
        self.assertEqual(
            pc.gate_length(self.tmp, self.tmp, ["scripts/a.py"],
                           baseline=self.EMPTY), [])

    def test_long_function_fails(self) -> None:
        body = "".join(f"    x{i} = {i}\n" for i in range(90))
        self.write("scripts/a.py", "def f():\n" + body)
        failures = pc.gate_length(self.tmp, self.tmp, ["scripts/a.py"],
                                  baseline=self.EMPTY)
        self.assertTrue(any("函数" in item for item in failures), failures)

    def test_template_budget_fails(self) -> None:
        rel = "templates/agents/_shared/builder.body.md"
        self.write(rel, "line\n" * 51)
        failures = pc.gate_length(self.tmp, self.tmp, [rel],
                                  baseline=self.EMPTY)
        self.assertTrue(any("超预算" in item for item in failures), failures)


class RuleSyncGateTest(unittest.TestCase):
    def test_clean_lint_passes(self) -> None:
        self.assertEqual(pc.gate_rule_sync(Path("/tmp"), lint_ok), [])

    def test_index_failure_reported(self) -> None:
        def lint(root, args):
            return 1, "references/crew-rules.md:9: index: 缺号 D9\nother.md:1: budget: 超长\n"
        failures = pc.gate_rule_sync(Path("/tmp"), lint)
        self.assertEqual(len(failures), 1)
        self.assertIn("index", failures[0])

    def test_ticket_slim_warning_fails_with_real_format(self) -> None:
        """真实 crew-lint warn(ticket.slim) 格式：工单全文 20>19 应红（P1-1）。"""
        from crew_cli.admin.crew_lint.roles import check_ticket_slim

        tmp = Path(tempfile.mkdtemp(prefix="t174-ticket-"))
        (tmp / "templates" / "_templates").mkdir(parents=True)
        lines = [f"base {i}" for i in range(15)] + ["## 并行依赖分析"] + ["x"] * 4
        (tmp / "templates" / "_templates" / "ticket.md").write_text(
            "\n".join(lines) + "\n", encoding="utf-8")
        issues: list[tuple[str, int, str, str]] = []
        warnings: list[tuple[str, int, str, str]] = []
        check_ticket_slim(tmp, issues, warnings)
        self.assertEqual(issues, [])
        self.assertEqual([rule for _, _, rule, _ in warnings], ["ticket.slim"])
        output = "\n".join(
            f"{rel}:{lineno}: warn({rule}): {msg}" for rel, lineno, rule, msg in warnings)
        failures = pc.gate_rule_sync(tmp, lambda root, args: (0, output))
        self.assertEqual(len(failures), 1, failures)
        self.assertIn("ticket.slim", failures[0])

    def test_other_warn_rules_do_not_fail(self) -> None:
        def lint(root, args):
            return 0, "templates/agents/helm.md:3: warn(role.landing-pointer): 落点细节\n"
        self.assertEqual(pc.gate_rule_sync(Path("/tmp"), lint), [])


class AffectedTestsGateTest(unittest.TestCase):
    def test_mapping_positive(self) -> None:
        mapping = pc.map_tests(SKILL_ROOT, ["scripts/crew-preflight.py"])
        self.assertIn("test_preflight_ticket.py", mapping["scripts/crew-preflight.py"])

    def test_mapping_negative_for_docs(self) -> None:
        self.assertEqual(pc.map_tests(SKILL_ROOT, ["docs/readme.md"]), {})

    def test_runner_green_passes(self) -> None:
        failures, notes = pc.gate_affected_tests(
            SKILL_ROOT, ["scripts/crew-preflight.py"], lambda root, names: (0, "OK"))
        self.assertEqual(failures, [])
        self.assertTrue(notes)

    def test_runner_red_fails(self) -> None:
        failures, _ = pc.gate_affected_tests(
            SKILL_ROOT, ["scripts/crew-preflight.py"], lambda root, names: (1, "FAILED (failures=1)"))
        self.assertTrue(any("定向测试失败" in item for item in failures), failures)


class LintModesGateTest(unittest.TestCase):
    def test_all_modes_green_passes(self) -> None:
        self.assertEqual(pc.gate_lint_modes(Path("/tmp"), lint_ok), [])

    def test_purity_red_fails(self) -> None:
        def lint(root, args):
            if args == ["--purity"]:
                return 1, "abs path: /home/x\ncrew-lint: 1 purity issue(s)"
            return 0, "ok"
        failures = pc.gate_lint_modes(Path("/tmp"), lint)
        self.assertEqual(len(failures), 1)
        self.assertIn("purity", failures[0])


class RunGatesRcTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="t174-rc-"))
        self.base = make_repo(self.tmp)

    def test_rc0_when_all_green(self) -> None:
        (self.tmp / "README.md").write_text("changed\n", encoding="utf-8")
        (self.tmp / "scripts" / "thing.py").write_text("def short():\n    return 2\n", encoding="utf-8")
        report = pc.run_gates(self.tmp, self.base, lint_ok, lambda root, names: (0, "OK"))
        self.assertEqual(report["rc"], 0)
        self.assertTrue(report["ok"])

    def test_rc1_when_length_red(self) -> None:
        body = "".join(f"    x{i} = {i}\n" for i in range(90))
        (self.tmp / "scripts" / "thing.py").write_text("def f():\n" + body, encoding="utf-8")
        report = pc.run_gates(self.tmp, self.base, lint_ok, lambda root, names: (0, "OK"))
        self.assertEqual(report["rc"], 1)
        self.assertFalse(report["ok"])

    def test_rc2_on_bad_base(self) -> None:
        with self.assertRaises(pc.CannotRun):
            pc.run_gates(self.tmp, "no-such-ref", lint_ok, lambda root, names: (0, "OK"))

    def test_cli_json_bad_base_rc2(self) -> None:
        proc = subprocess.run(
            [*_support.script_argv(SCRIPTS / "premerge_check.py"), "--base", "no-such-ref", "--json"],
            capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 2)
        payload = json.loads(proc.stdout)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["rc"], 2)


if __name__ == "__main__":
    unittest.main()
