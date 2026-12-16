#!/usr/bin/env python3
"""T178：premerge 长度门基线（最简版）。

覆盖：基线内文件/函数按 cap 通过、超 cap 红、新文件超限红、基线缺失格式坏
rc=2、函数同名不同文件区分、证据脚本函数记基线后通过、--init-baseline 生成。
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


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def func(name: str, lines: int) -> str:
    body = "".join(f"    x{i} = {i}\n" for i in range(max(1, lines - 1)))
    return f"def {name}():\n{body}"


class BaselineLengthTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="t178-"))

    def gate(self, changed: list[str], items: list[dict]) -> list[str]:
        baseline = {
            "file": {item["path"]: item["cap"]
                     for item in items if item["kind"] == "file"},
            "function": {(item["path"], item["name"]): item["cap"]
                         for item in items if item["kind"] == "function"},
        }
        return pc.gate_length(self.tmp, self.tmp, changed, baseline=baseline)

    def test_file_under_cap_passes(self):
        write(self.tmp / "scripts" / "a.py", "x = 1\n" * 1500)
        items = [{"path": "scripts/a.py", "kind": "file", "name": "", "cap": 1500}]
        self.assertEqual([], self.gate(["scripts/a.py"], items))

    def test_file_over_cap_fails(self):
        write(self.tmp / "scripts" / "a.py", "x = 1\n" * 1501)
        items = [{"path": "scripts/a.py", "kind": "file", "name": "", "cap": 1500}]
        failures = self.gate(["scripts/a.py"], items)
        self.assertTrue(any("基线 cap" in item for item in failures), failures)

    def test_new_file_over_limit_fails(self):
        write(self.tmp / "scripts" / "new.py", "x = 1\n" * 1200)
        failures = self.gate(["scripts/new.py"], [])
        self.assertTrue(any("1000" in item for item in failures), failures)

    def test_new_file_under_limit_passes(self):
        write(self.tmp / "scripts" / "new.py", "x = 1\n" * 200)
        self.assertEqual([], self.gate(["scripts/new.py"], []))

    def test_function_same_name_other_file_distinguished(self):
        write(self.tmp / "scripts" / "a.py", func("f", 90))
        write(self.tmp / "scripts" / "b.py", func("f", 90))
        items = [{"path": "scripts/a.py", "kind": "function", "name": "f", "cap": 90}]
        # a.py 已记基线 → 通过；b.py 未记 → 按 80 红
        failures = self.gate(["scripts/a.py", "scripts/b.py"], items)
        self.assertTrue(any("b.py:f" in item for item in failures), failures)
        self.assertFalse(any("a.py:f" in item for item in failures), failures)

    def test_baselined_function_over_cap_fails(self):
        write(self.tmp / "scripts" / "a.py", func("f", 91))
        items = [{"path": "scripts/a.py", "kind": "function", "name": "f", "cap": 90}]
        failures = self.gate(["scripts/a.py"], items)
        self.assertTrue(any("基线 cap" in item for item in failures), failures)

    def test_evidence_script_function_baselined_passes(self):
        write(self.tmp / "docs" / "evidence" / "smoke.py", func("main", 113))
        items = [{"path": "docs/evidence/smoke.py", "kind": "function",
                  "name": "main", "cap": 113}]
        self.assertEqual([], self.gate(["docs/evidence/smoke.py"], items))


class BaselineLoadTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="t178-load-"))

    def test_missing_baseline_rc2(self):
        with self.assertRaises(pc.CannotRun):
            pc.gate_length(self.tmp, self.tmp, [])

    def test_bad_json_rc2(self):
        write(self.tmp / "tools" / pc.BASELINE_NAME, "{not json")
        with self.assertRaises(pc.CannotRun):
            pc.load_baseline(self.tmp)

    def test_bad_schema_rc2(self):
        write(self.tmp / "tools" / pc.BASELINE_NAME,
              json.dumps({"items": [{"path": "x.py", "kind": "file", "cap": "1"}]}))
        with self.assertRaises(pc.CannotRun):
            pc.load_baseline(self.tmp)

    def test_function_item_requires_name(self):
        write(self.tmp / "tools" / pc.BASELINE_NAME,
              json.dumps({"items": [{"path": "x.py", "kind": "function", "cap": 90}]}))
        with self.assertRaises(pc.CannotRun):
            pc.load_baseline(self.tmp)

    def test_cli_missing_baseline_rc2(self):
        tmp = Path(tempfile.mkdtemp(prefix="t178-cli-"))
        (tmp / "crew_cli" / "admin" / "crew_lint").mkdir(parents=True)
        (tmp / "crew_cli" / "admin" / "crew_lint" / "__init__.py").write_text("", encoding="utf-8")
        proc = subprocess.run(
            [*_support.script_argv(SCRIPTS / "premerge_check.py"),
             "--root", str(tmp), "--json"],
            capture_output=True, text=True,
        )
        self.assertEqual(2, proc.returncode, proc.stderr)
        self.assertEqual(2, json.loads(proc.stdout)["rc"])


class InitBaselineTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="t178-init-"))

    def test_scan_and_write_items(self):
        write(self.tmp / "scripts" / "big.py", "x = 1\n" * 1200)
        write(self.tmp / "scripts" / "fn.py", func("long", 90))
        items = pc.scan_baseline(self.tmp)
        self.assertIn({"path": "scripts/big.py", "kind": "file",
                       "name": "", "cap": 1200}, items)
        self.assertIn({"path": "scripts/fn.py", "kind": "function",
                       "name": "long", "cap": 90}, items)
        path, count = pc.write_baseline(self.tmp, items)
        self.assertEqual(self.tmp / "tools" / pc.BASELINE_NAME, path)
        self.assertEqual(len(items), count)
        loaded = pc.load_baseline(self.tmp)
        self.assertEqual(1200, loaded["file"]["scripts/big.py"])
        self.assertEqual(90, loaded["function"][("scripts/fn.py", "long")])

    def test_cli_init_baseline_then_gate_passes(self):
        write(self.tmp / "scripts" / "big.py", "x = 1\n" * 1200)
        write(self.tmp / "crew_cli" / "admin" / "crew_lint" / "__init__.py", "")
        proc = subprocess.run(
            [*_support.script_argv(SCRIPTS / "premerge_check.py"),
             "--root", str(self.tmp), "--init-baseline"],
            capture_output=True, text=True,
        )
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertIn("baseline", proc.stdout)
        baseline = pc.load_baseline(self.tmp)
        failures = pc.gate_length(self.tmp, self.tmp, ["scripts/big.py"],
                                  baseline=baseline)
        self.assertEqual([], failures)


if __name__ == "__main__":
    unittest.main(verbosity=2)
