#!/usr/bin/env python3
"""T150 评审残留小修批（P3）回归。

1. `crew-preflight.py` docstring 序号与实际渲染一致（无 ①b；附项编号对齐；
   `--ticket` 追加项说明为第 11 个检查项；不改渲染逻辑）；
2. `crew_util.git_status_paths` 用 `--porcelain -z` 解析：重命名取新路径，
   含空格路径不加引号；claim 覆盖对重命名按新路径判定（已占用/未占用两例）；
3. `references/orchestration-core.md` G2 措辞与实现一致：回执叫醒成功后刷新
   全局冷却以抑制空闲兜底，回执叫醒自身不受全局冷却；
4. `crew-guard._first_report_fingerprint` 对 evidence 非数组输入归一化，
   字符串与单元素数组同指纹，None/缺失为空集合。
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

TESTS_DIR = Path(__file__).resolve().parent
SCRIPTS = TESTS_DIR.parent
SKILL_ROOT = SCRIPTS
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from crew_cli.core import util as crew_util  # noqa: E402


def load_module(name: str, path: Path):
    spec = _support.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class PreflightDocstringNumberingTest(unittest.TestCase):
    def setUp(self):
        self.pf = load_module("crew_preflight_t150", SCRIPTS / "crew-preflight.py")

    def test_docstring_matches_render_order(self):
        common = SKILL_ROOT / "crew_cli" / "ops" / "preflight" / "common.py"
        doc = common.read_text(encoding="utf-8")
        self.assertNotIn("①b", doc, "ctxalert 实际渲染为 ②，不再用 ①b 不占号写法")
        for expected in ("② guard.ctxalert", "⑧ 工位容量（附项）",
                         "⑨ 会话读量", "⑩ 占用声明", "⑪ helm 名一致性"):
            self.assertIn(expected, doc, f"docstring 缺少实际渲染编号：{expected}")

    def test_render_logic_unchanged(self):
        """工单限定只改 docstring；渲染仍按 11 个圆圈后回退数字序号。"""
        checks = [
            {"id": f"c{i}", "title": f"项{i}", "available": True, "ok": True,
             "value": "v", "source": "s", "detail": ""}
            for i in range(12)
        ]
        text = self.pf.render_text(Path("."), None, "", checks)
        self.assertIn("⑪ 项10", text)
        self.assertIn("12. 项11", text)


class GitStatusPathsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "repo"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        subprocess.run(["git", "-C", str(self.root), "config",
                        "user.email", "t150@example.com"], check=True)
        subprocess.run(["git", "-C", str(self.root), "config",
                        "user.name", "t150"], check=True)
        (self.root / "old.py").write_text("x\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.root), "add", "old.py"], check=True)
        subprocess.run(["git", "-C", str(self.root), "commit", "-qm", "init"],
                       check=True)

    def test_rename_takes_new_path(self):
        subprocess.run(["git", "-C", str(self.root), "mv", "old.py", "new.py"],
                       check=True)
        self.assertEqual(["new.py"], crew_util.git_status_paths(self.root))

    def test_path_with_space_not_quoted(self):
        (self.root / "spaced name.py").write_text("y\n", encoding="utf-8")
        paths = crew_util.git_status_paths(self.root)
        self.assertIn("spaced name.py", paths)

    def rename(self, new_name: str) -> None:
        subprocess.run(["git", "-C", str(self.root), "mv", "old.py", new_name],
                       check=True)

    def write_occupancy(self, files: dict) -> None:
        crew = self.root / ".git" / "crew"
        crew.mkdir(parents=True, exist_ok=True)
        (crew / "occupancy.json").write_text(
            json.dumps({"files": files}), encoding="utf-8")

    def test_rename_claimed_by_new_path(self):
        self.rename("new.py")
        self.write_occupancy({"new.py": "builder-1"})
        coverage = crew_util.claim_coverage(self.root, self.root / ".git" / "crew")
        self.assertEqual("claimed", coverage["status"])

    def test_rename_unclaimed_uses_new_path(self):
        self.rename("new.py")
        self.write_occupancy({})
        coverage = crew_util.claim_coverage(self.root, self.root / ".git" / "crew")
        self.assertEqual("unclaimed", coverage["status"])
        self.assertEqual(["new.py"], coverage["uncovered"])


class G2WordingTest(unittest.TestCase):
    def test_g2_matches_cooldown_implementation(self):
        text = (SKILL_ROOT / "references" / "orchestration-core.md").read_text(
            encoding="utf-8")
        g2 = next(line for line in text.splitlines()
                  if line.startswith("- **G2"))
        self.assertIn("叫醒成功后刷新全局冷却以抑制空闲兜底", g2)
        self.assertNotIn("共用全局冷却", g2)


class FirstReportFingerprintTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cg = load_module("crew_guard_t150", SCRIPTS / "crew-guard.py")

    def fingerprint(self, evidence):
        return self.cg.Guard._first_report_fingerprint(
            {"summary": "首报：已收工单", "evidence": evidence})

    def test_string_evidence_normalized_to_single_item(self):
        self.assertEqual(("首报：已收工单", ("a.md",)),
                         self.fingerprint("a.md"))

    def test_none_evidence_is_empty(self):
        self.assertEqual(("首报：已收工单", ()), self.fingerprint(None))
        self.assertEqual(("首报：已收工单", ()), self.fingerprint(()))

    def test_list_evidence_sorted_and_trimmed(self):
        self.assertEqual(("首报：已收工单", ("a.md", "b.md")),
                         self.fingerprint([" b.md ", "a.md"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
