#!/usr/bin/env python3
"""S3：规则索引/唯一正文辅助与终检门（rule_docs + lint --strict-links + T90）。"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
import unittest
from pathlib import Path

import _support  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))

import rule_docs

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "crew-lint.py"


def load_lint():
    spec = _support.spec_from_file_location("crew_lint_rule_docs", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RuleIndexTest(unittest.TestCase):
    def test_index_covers_all_planned_ids(self):
        lint = load_lint()
        mapping = rule_docs.rule_index()
        self.assertEqual(lint.PLANNED_IDS, set(mapping))
        for ident, doc in mapping.items():
            self.assertIn(doc, lint.PLANNED_DOCS, ident)

    def test_s43_not_swallowed_by_parent_range(self):
        self.assertEqual("receipts.md", rule_docs.rule_doc("S4.3").name)

    def test_index_has_no_rule_body(self):
        text = (REPO_ROOT / "references" / "crew-rules.md").read_text(
            encoding="utf-8")
        body = re.findall(
            r"^\s*(?:[-*+]\s+)?\*\*(?:WT|VR|D|R|W|O|F|P|G|S|X)\d+", text,
            re.MULTILINE)
        self.assertEqual([], body, "索引页含编号正文定义")

    def test_unknown_id_raises(self):
        with self.assertRaises(rule_docs.RuleDocError):
            rule_docs.rule_doc("D99")


class RuleTextTest(unittest.TestCase):
    def test_heading_and_bullet_sections(self):
        self.assertTrue(rule_docs.rule_text("F6").startswith("### F6"))
        self.assertTrue(rule_docs.rule_text("D1").startswith("- **D1"))
        self.assertGreater(rule_docs.rule_line("F6"), 0)


class FinalGateTest(unittest.TestCase):
    def test_strict_links_green(self):
        proc = subprocess.run(
            [*_support.script_argv(SCRIPT), "--strict-links"],
            cwd=REPO_ROOT, capture_output=True, text=True,
        )
        self.assertEqual(0, proc.returncode, proc.stdout + proc.stderr)

    def test_t90_legacy_wording_zero(self):
        pattern = re.compile(
            r"阻断/建议|降「建议」|阻断\+建议数|建议项|建议级")
        offenders = []
        for base in ("references", "templates"):
            for path in sorted((REPO_ROOT / base).rglob("*.md")):
                for lineno, line in enumerate(
                        path.read_text(encoding="utf-8").splitlines(), 1):
                    if pattern.search(line):
                        offenders.append(
                            f"{path.relative_to(REPO_ROOT)}:{lineno}")
        self.assertEqual([], offenders, f"T90 旧词残留：{offenders}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
