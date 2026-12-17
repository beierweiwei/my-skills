#!/usr/bin/env python3
"""S2 去门化：活文档无流程门表述，红线与授权保留。

覆盖：
- 技能源活文档（md/py/json，排除 CHANGELOG、tests、docs/evidence 记录面）与项目侧
  活文档 grep 流程门表述（门禁/需求门/验收门/基线门/方案门/三道门/人工门/过门/交付门）
  为零；T249 的校验/迁移/布局门禁属于技术校验术语，不在流程门范围；
- 配置 captainDecisions 无门禁项；redLines 保留；验收.md 作为交付依据；
- doctor 不再有 agents.gates 检查；组合产物重生成且无门表述。
兼容 id `three-human-gates` / `gatePolicy` 不在断言范围（内部保留）。

运行：python3 -m unittest tests/test_s2_degate.py -v
"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
# 「门禁枚举」指 receiptGate 的 evidence_type 枚举（技术/证据字段口径），
# 与流程门无关，按同类技术校验术语排除。
GATE_RE = re.compile(
    r"(?<!迁移)(?<!校验)(?<!布局)门禁(?!枚举)|需求门|验收门|基线门|方案门|三道门|人工门|过门|交付门")
SCAN_SUFFIXES = (".md", ".py", ".json")
SKIP_PARTS = ("/CHANGELOG.md", "/tests/", "/__pycache__/", "/.git/",
              "/docs/历史/", "/_archive/", "/docs/evidence/")


def project_root() -> Path | None:
    candidate = REPO_ROOT.parents[4]
    if (candidate / "AGENTS.md").is_file() and (candidate / ".planning").is_dir():
        return candidate
    return None


PROJECT_ROOT = project_root()


def offenders(root: Path, rels: list[str]) -> list[str]:
    hits = []
    for rel in rels:
        path = root / rel
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        for line_no, line in enumerate(text.splitlines(), 1):
            if GATE_RE.search(line):
                hits.append(f"{rel}:{line_no}")
    return hits


def skill_files() -> list[str]:
    files = []
    for suffix in SCAN_SUFFIXES:
        for path in REPO_ROOT.rglob(f"*{suffix}"):
            rel = path.relative_to(REPO_ROOT).as_posix()
            if any(part in f"/{rel}" for part in SKIP_PARTS):
                continue
            files.append(rel)
    return sorted(files)


class SkillDegateTest(unittest.TestCase):
    def test_skill_active_files_have_no_gate_wording(self):
        hits = offenders(REPO_ROOT, skill_files())
        self.assertEqual([], hits, "技能源活文件仍有门表述")

    def test_doctor_has_no_agents_gates_check(self):
        text = "\n".join(path.read_text(encoding="utf-8") for path in sorted((REPO_ROOT / "crew_cli" / "admin" / "doctor").glob("*.py")))
        self.assertNotIn("agents.gates", text)
        self.assertNotIn("check_agents_gates", text)


@unittest.skipIf(PROJECT_ROOT is None, "独立分发布局无项目侧文件")
class ProjectDegateTest(unittest.TestCase):
    RELS = [
        "AGENTS.md",
        "docs/交付纪律.md",
        "docs/crew/使用指南-新增技能与编排.md",
        ".crew/agents/helm.md",
        ".crew/agents/firstmate.md",
        ".crew/agents/planner.md",
        ".crew/agents/reviewer.md",
        ".crew/agents/runner.md",
        ".qoder/agents/helm.md",
        ".qoder/agents/firstmate.md",
        ".qoder/agents/planner.md",
        ".qoder/agents/reviewer.md",
        ".qoder/agents/runner.md",
        ".opencode/agent/firstmate.md",
        ".qoder/skills/verify-crew/features/worker-ctx-gate.md",
        ".qoder/skills/verify-crew/features/doctor-runtime.md",
        ".qoder/skills/verify-crew/features/release-check.md",
    ]

    def test_project_active_docs_have_no_gate_wording(self):
        self.assertEqual([], offenders(PROJECT_ROOT, self.RELS))

    def test_composed_agents_have_no_gate_wording(self):
        manifest = json.loads(
            (PROJECT_ROOT / "docs/crew/manifest.json").read_text(encoding="utf-8"))
        rels = [item["path"] for item in manifest.get("composedAgents") or []]
        self.assertTrue(rels)
        self.assertEqual([], offenders(PROJECT_ROOT, rels))

    def test_config_keeps_redlines_and_decisions_without_gate_item(self):
        config = json.loads(
            (PROJECT_ROOT / ".crew/orchestration.json").read_text(encoding="utf-8"))
        decisions = config["captainDecisions"]
        # Captain 2026-12-01 口令：合并不再需 Captain 授权，决策清单 6→5。
        self.assertEqual(5, len(decisions))
        self.assertFalse(any("门" in item for item in decisions), decisions)
        self.assertFalse(any("验收效果" in item for item in decisions), decisions)
        self.assertGreaterEqual(len(config["redLines"]), 2)
        self.assertTrue(any("原始数据" in item for item in config["redLines"]))

    def test_acceptance_doc_kept_as_delivery_basis(self):
        text = (PROJECT_ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("验收.md", text)
        self.assertIn("交付前", text)
        acceptance = (REPO_ROOT / "references" / "crew-acceptance.md").read_text(
            encoding="utf-8")
        for phrase in ("A1", "A2", "A3", "A4", "A5"):
            self.assertIn(phrase, acceptance)


if __name__ == "__main__":
    unittest.main()
