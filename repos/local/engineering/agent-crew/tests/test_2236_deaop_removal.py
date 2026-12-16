#!/usr/bin/env python3
"""2.2.36 deaop：方法论解绑回归防线（唯一扫描器，测试与验收共用）。

扫描范围与排除规则见 `.planning/deaop/plan.md` v4 §1：
- 生产面/活面命中 `aop|六维` 必须为 0；
- 记录面按枚举排除（`.planning` 下默认记录，只有白名单进入扫描）；
- managed 模式按 manifest 实际字段（composedAgents `managed:true` + entries，
  排除 roleStubs），只做受管面核对，**不作为 CASE 跨项目 0 验收**——
  CASE 验收按 plan §5.3 #10 两分支（升级冒烟 / 书面延后），不跑 managed 0。

CLI（fail-closed；`--scan` 解析不到项目根或显式路径不可读一律 rc=1）：

    python3 tests/test_2236_deaop_removal.py --scan \
      --skill <技能源> --project <项目根> --project-mode live

无输出且 rc=0 表示生产面与项目活面均为 0。
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import _support  # noqa: E402

FORBIDDEN = re.compile(r"aop|六维", re.IGNORECASE)
REPO_ROOT = Path(__file__).resolve().parent.parent

# §1.2 记录面排除（枚举；`.planning` 默认记录，只有白名单扫）
RECORD_DIRS = (
    ".planning/portfolio",
    ".planning/deaop",
    ".planning/backlog-structured",
    ".planning/backlog-reconcile",
    ".planning/evidence-format-probe",
    ".planning/_archive",
    "docs/历史",
)
RECORD_FILES = (
    "CHANGELOG.md",               # 历史发布记录（工单明确排除）
    "docs/crew/install-log.jsonl",  # 安装日志流水
)
CONFIG_RELS = (".crew/orchestration.json", ".planning/orchestration.json")
PLANNING_WHITELIST = (".crew/orchestration.json", ".planning/orchestration.json",
                      ".planning/playbooks")
PROJECT_ENTRY_DOCS = ("AGENTS.md", "CLAUDE.md", "CONTEXT.md")
PROJECT_AGENT_DIRS = (".crew/agents", ".claude/agents", ".qoder/agents",
                      ".opencode/agent")
PROJECT_SKILL_DIRS = (".qoder/skills", ".opencode/skills", ".claude/skills")


def _files(base: Path, suffixes: set[str]) -> list[Path]:
    if not base.is_dir():
        return []
    return [path for path in sorted(base.rglob("*"))
            if path.is_file() and path.suffix in suffixes
            and "__pycache__" not in path.parts]


def skill_files(skill_root: Path) -> list[Path]:
    """§1.1 技能源生产面：SKILL.md / references / templates / scripts。"""
    root = Path(skill_root)
    files = [root / "SKILL.md"] if (root / "SKILL.md").is_file() else []
    files.extend(_files(root / "references", {".md"}))
    files.extend(_files(root / "templates", {".md", ".json"}))
    scripts = root / "scripts"
    if scripts.is_dir():
        files.extend(path for path in sorted(scripts.rglob("*.py"))
                     if "tests" not in path.relative_to(scripts).parts
                     and "__pycache__" not in path.parts)
    return files


def _config_path(project_root: Path) -> Path | None:
    """T249：配置优先 `.crew/orchestration.json`，旧 `.planning` 只读兼容。"""
    for rel in CONFIG_RELS:
        path = project_root / rel
        if path.is_file():
            return path
    return None


def _board_path(project_root: Path) -> Path:
    config_path = _config_path(project_root)
    if config_path is None:
        raise KeyError("缺少 orchestration.json")
    config = json.loads(config_path.read_text(encoding="utf-8"))
    board = config.get("board") or {}
    return project_root / str(board.get("path") or "docs/进度追踪.md")


def _docs_live(project_root: Path) -> list[Path]:
    board = _board_path(project_root).resolve()
    return [path for path in _files(project_root / "docs", {".md"})
            if path.resolve() != board
            and not _relative(project_root, path).startswith("docs/历史/")]


def _scripts_live(project_root: Path) -> list[Path]:
    scripts = project_root / "scripts"
    if not scripts.is_dir():
        return []
    return [path for path in sorted(scripts.rglob("*.py"))
            if "tests" not in path.relative_to(scripts).parts
            and "__pycache__" not in path.parts]


def _planning_live(project_root: Path) -> list[Path]:
    config_path = _config_path(project_root)
    files = [config_path] if config_path is not None else []
    files.extend(_files(project_root / ".planning/playbooks", {".md", ".json"}))
    return files


def _relative(project_root: Path, path: Path) -> str:
    return path.relative_to(project_root).as_posix()


def project_files(project_root: Path, mode: str = "live") -> list[Path]:
    """§1.1 项目活面 / §1.3 managed 受管面。"""
    root = Path(project_root)
    if mode == "managed":
        return managed_files(root)
    if mode != "live":
        raise ValueError(f"未知 project-mode：{mode}")
    files: list[Path] = [root / name for name in PROJECT_ENTRY_DOCS
                         if (root / name).is_file()]
    files.extend(_docs_live(root))
    files.extend(_scripts_live(root))
    files.extend(_files(root / "templates", {".md", ".json"}))
    for prefix in PROJECT_AGENT_DIRS:
        files.extend(_files(root / prefix, {".md"}))
    for prefix in PROJECT_SKILL_DIRS:
        files.extend(_files(root / prefix, {".md"}))
    files.extend(_planning_live(root))
    return list(dict.fromkeys(files))


def managed_files(project_root: Path) -> list[Path]:
    """§1.3：composedAgents(managed:true) + entries，排除 roleStubs 与不存在的路径。"""
    root = Path(project_root)
    manifest = json.loads((root / "docs/crew/manifest.json").read_text(encoding="utf-8"))
    stubs = {entry.get("path") for entry in manifest.get("roleStubs", [])}
    out = [root / entry["path"] for entry in manifest.get("composedAgents", [])
           if entry.get("managed") is True and entry.get("path")]
    out.extend(root / entry["path"] for entry in manifest.get("entries", [])
               if entry.get("path"))
    return [path for path in dict.fromkeys(out)
            if path.is_file() and _relative(root, path) not in stubs]


def scan(files: list[Path]) -> list[tuple[Path, int, str]]:
    hits: list[tuple[Path, int, str]] = []
    for path in files:
        try:
            text = Path(path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            if FORBIDDEN.search(line):
                hits.append((Path(path), lineno, line.strip()))
    return hits


def resolve_project(start: Path) -> Path | None:
    current = Path(start).resolve()
    for candidate in (current, *current.parents):
        if ((candidate / "AGENTS.md").is_file()
                and _config_path(candidate) is not None):
            return candidate
    return None


def _collect_files(args: argparse.Namespace) -> list[Path] | None:
    skill_root = Path(args.skill).expanduser().resolve()
    if not (skill_root / "SKILL.md").is_file():
        print(f"技能源不可读或缺 SKILL.md：{skill_root}", file=sys.stderr)
        return None
    files = skill_files(skill_root)
    if args.skill_only:
        return files
    project = (Path(args.project).expanduser().resolve() if args.project
               else resolve_project(skill_root))
    if (project is None or not project.is_dir()
            or _config_path(project) is None):
        print("无法解析项目根：请显式 --project 或用 --skill-only 跳过", file=sys.stderr)
        return None
    try:
        files.extend(project_files(project, args.project_mode))
    except (OSError, ValueError, KeyError) as exc:
        print(f"项目面不可读：{exc}", file=sys.stderr)
        return None
    return files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="deaop 生产面扫描（fail-closed）")
    parser.add_argument("--scan", action="store_true", help="执行扫描并打印命中")
    parser.add_argument("--skill", default=str(REPO_ROOT), help="技能源根")
    parser.add_argument("--project", default=None, help="项目根（显式优先）")
    parser.add_argument("--project-mode", choices=("live", "managed"), default="live")
    parser.add_argument("--skill-only", action="store_true", help="只扫技能源")
    args = parser.parse_args(argv)
    if not args.scan:
        parser.error("必须显式传 --scan")
    files = _collect_files(args)
    if files is None:
        return 1
    hits = scan(files)
    for path, lineno, text in hits:
        print(f"{path}:{lineno}: {text}")
    return 1 if hits else 0


def _project_root() -> Path | None:
    candidate = resolve_project(REPO_ROOT)
    return candidate if candidate != REPO_ROOT else None


PROJECT_ROOT = _project_root()


class SkillSourceScanTest(unittest.TestCase):
    def test_skill_surface_zero(self):
        hits = scan(skill_files(REPO_ROOT))
        detail = [f"{path.relative_to(REPO_ROOT)}:{lineno}: {text}"
                  for path, lineno, text in hits]
        self.assertEqual([], detail, f"技能源生产面仍有方法论绑定：{detail}")


@unittest.skipIf(PROJECT_ROOT is None, "独立分发布局无项目侧文件")
class ProjectLiveSurfaceTest(unittest.TestCase):
    def live(self) -> set[Path]:
        return {path.resolve() for path in project_files(PROJECT_ROOT, "live")}

    def assert_live_zero(self, rel: str) -> None:
        path = (PROJECT_ROOT / rel).resolve()
        self.assertTrue(path.is_file(), f"活面必须存在：{rel}")
        self.assertIn(path, self.live(), f"活面必须进扫描集：{rel}")
        self.assertEqual([], scan([path]), f"活面必须 0 命中：{rel}")

    def test_playbooks_live_surface_included(self):
        self.assert_live_zero(".planning/playbooks/README.md")

    def test_project_skills_live_surfaces_included(self):
        self.assert_live_zero(".qoder/skills/verify-crew/SKILL.md")
        self.assert_live_zero(".opencode/skills/firstmate-dispatch/SKILL.md")

    def test_board_and_records_excluded(self):
        files = self.live()
        board = _board_path(PROJECT_ROOT).resolve()
        self.assertNotIn(board, files, "派生看板必须按 board.path 排除")
        for path in files:
            rel = _relative(PROJECT_ROOT, path)
            self.assertFalse(rel in RECORD_FILES or rel.startswith(tuple(RECORD_DIRS)),
                             f"记录面混入扫描集：{rel}")
            if rel.startswith(".planning/"):
                self.assertTrue(rel == ".planning/orchestration.json"
                                or rel.startswith(".planning/playbooks/"),
                                f".planning 只放行白名单：{rel}")
            if rel.startswith(".crew/"):
                self.assertTrue(rel == ".crew/orchestration.json"
                                or rel.startswith(".crew/agents/"),
                                f".crew 只放行配置与角色源：{rel}")

    def test_project_root_fail_closed(self):
        script = Path(__file__).resolve()
        with tempfile.TemporaryDirectory() as tmp:
            skill = Path(tmp) / "skill"
            skill.mkdir()
            (skill / "SKILL.md").write_text("---\nname: x\n---\n", encoding="utf-8")
            base = [*_support.script_argv(script), "--scan", "--skill", str(skill)]
            cases = (base, base + ["--project", str(Path(tmp) / "missing")])
            for argv in cases:
                proc = subprocess.run(argv, capture_output=True, text=True, check=False)
                self.assertEqual(1, proc.returncode, proc.stderr)


@unittest.skipIf(PROJECT_ROOT is None, "独立分发布局无项目侧文件")
class ManagedSurfaceTest(unittest.TestCase):
    def test_managed_covers_entries(self):
        managed = {path.resolve() for path in managed_files(PROJECT_ROOT)}
        self.assertIn((PROJECT_ROOT / "scripts/init.py").resolve(), managed,
                      "entries 的 file 项必须进受管集")

    def test_managed_covers_composed(self):
        manifest = json.loads(
            (PROJECT_ROOT / "docs/crew/manifest.json").read_text(encoding="utf-8"))
        composed = [entry["path"] for entry in manifest.get("composedAgents", [])
                    if entry.get("managed") is True and entry.get("path")]
        if composed:
            managed = {path.resolve() for path in managed_files(PROJECT_ROOT)}
            for rel in composed:
                self.assertIn((PROJECT_ROOT / rel).resolve(), managed,
                              "composedAgents managed:true 必须进受管集")
            return
        # T249：新布局角色为 `.crew/agents/*.md`（roleStubs managed:false），
        # 无组合产物；用临时 manifest 验证 managed_files 的 composed 语义。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            role = root / ".crew/agents/planner.md"
            role.parent.mkdir(parents=True)
            role.write_text("x", encoding="utf-8")
            (root / "docs/crew").mkdir(parents=True)
            (root / "docs/crew/manifest.json").write_text(json.dumps({
                "composedAgents": [{"path": ".crew/agents/planner.md",
                                    "managed": True}],
                "entries": [], "roleStubs": [],
            }), encoding="utf-8")
            managed = {path.resolve() for path in managed_files(root)}
            self.assertIn(role.resolve(), managed)

    def test_managed_excludes_role_stubs(self):
        managed = {path.resolve() for path in managed_files(PROJECT_ROOT)}
        self.assertNotIn((PROJECT_ROOT / ".crew/agents/planner.md").resolve(), managed,
                         "roleStubs managed:false 不得进受管集")


if __name__ == "__main__":
    CLI_FLAGS = {"--scan", "--skill", "--project", "--project-mode",
                 "--skill-only", "-h", "--help"}
    if any(arg.split("=", 1)[0] in CLI_FLAGS for arg in sys.argv[1:]):
        raise SystemExit(main())
    unittest.main()
