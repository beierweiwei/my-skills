#!/usr/bin/env python3
"""init.py v2.1 行为契约测试：空仓安装/stub/pending/非法标记/force/refresh/check/dry-run/锁。

覆盖 impl-plan slice C A1/A2/A3/A5/A6 的单元级断言。
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("init_mod", _SCRIPTS / "init.py")
init_mod = importlib.util.module_from_spec(_spec)
sys.modules["init_mod"] = init_mod
_spec.loader.exec_module(init_mod)


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(root: Path, exclude: tuple[str, ...] = ()) -> dict[str, str]:
    out: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if not path.is_file() or rel.startswith(".git/"):
            continue
        if rel in exclude:
            continue
        out[rel] = sha(path)
    return out


class InitV21Test(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "proj"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True,
                       capture_output=True)

    def run_init(self, *extra: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = init_mod.run(["--root", str(self.root), *extra])
        return code, out.getvalue()

    def run_init_capture(self, *extra: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = init_mod.run(["--root", str(self.root), *extra])
        return code, out.getvalue(), err.getvalue()

    def crew(self) -> Path:
        return init_mod.crew_dir(self.root)

    def backups(self) -> int:
        directory = self.crew() / "backups"
        return len([p for p in directory.iterdir() if p.is_dir()]) if directory.is_dir() else 0

    def doctor(self, check: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(_SCRIPTS / "doctor.py"), "--root", str(self.root),
             "--only", check, "--json"],
            capture_output=True, text=True,
        )

    # ---- A1 空仓 ----

    def test_empty_install_contents(self):
        code, _ = self.run_init("--yes")
        self.assertEqual(code, 0)
        agents = (self.root / "AGENTS.md").read_text(encoding="utf-8")
        self.assertEqual(agents.splitlines().count("@docs/crew/AGENTS-orchestration.md"), 1)
        self.assertIn("docs/crew/AGENTS-orchestration.md", agents)
        orchestration = (self.root / "docs/crew/AGENTS-orchestration.md").read_text(
            encoding="utf-8")
        self.assertEqual(orchestration.count("<!-- agent-crew:orchestration:start -->"), 1)
        self.assertEqual(orchestration.count("<!-- agent-crew:orchestration:end -->"), 1)
        stubs = list((self.root / ".crew/agents").glob("*.md"))
        self.assertEqual(len(stubs), 7)
        for legacy in (".qoder/agents", ".opencode/agent", ".claude/agents"):
            self.assertFalse((self.root / legacy).exists(), legacy)
        manifest = json.loads((self.root / "docs/crew/manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["composedAgents"], [])
        self.assertEqual(manifest["manifestVersion"], 1)
        self.assertEqual({entry["kind"] for entry in manifest["entries"]}, {"block"})
        self.assertTrue(manifest["assets"])
        self.assertIn("skillDir", manifest)
        self.assertEqual(len(manifest["roleStubs"]), 7)
        self.assertTrue(all(item["path"].startswith(".crew/agents/")
                            for item in manifest["roleStubs"]))
        self.assertTrue(manifest["configHash"])
        for rel in ("docs/crew-rules.md", "docs/crew-acceptance.md",
                    "docs/orchestration-guide.md", "docs/plan-discipline.md"):
            self.assertFalse((self.root / rel).exists(), rel)
        self.assertFalse((self.root / "scripts").exists())
        self.assertTrue((self.root / ".qoder/skills/agent-crew/SKILL.md").is_file())
        self.assertFalse((self.root / ".opencode/skills/firstmate-dispatch").exists())
        cfg = json.loads((self.root / ".crew/orchestration.json").read_text(encoding="utf-8"))
        for key in ("projectId", "skillVersion", "roles", "hooks"):
            self.assertIn(key, cfg)
        self.assertNotIn("skillRoot", cfg)
        self.assertTrue((self.root / "docs/orchestration/topology.md").is_file())

    def test_apply_prints_guard_hint_when_absent(self):
        # T249 生产缺陷：init.py guard_absent_hint 用 crew == root/.crew/runtime
        # 判断非 git 回落，但普通 git 仓的新 crew_dir 也是该路径，导致提示恒静默。
        # 修复 init.py 后本用例应转绿并移除 expectedFailure。
        code, out = self.run_init("--yes")
        self.assertEqual(code, 0, out)
        self.assertIn("提示：未检测到值守 guard", out)
        self.assertIn("crew-guard.py", out)

    def test_apply_guard_hint_silent_when_alive(self):
        crew = self.crew()
        crew.mkdir(parents=True, exist_ok=True)
        (crew / "guard.lock").write_text(f"{os.getpid()}\n", encoding="utf-8")
        code, out = self.run_init("--yes")
        self.assertEqual(code, 0, out)
        self.assertNotIn("提示：未检测到值守 guard", out)

    def test_project_ext_dir_and_doc_created(self):
        # FB-018：首次安装创建 docs/crew/project-ext/ 并渲染说明文件
        code, _ = self.run_init("--yes")
        self.assertEqual(code, 0)
        doc = self.root / "docs/crew/project-ext/project-ext.md"
        self.assertTrue(doc.is_file())
        text = doc.read_text(encoding="utf-8")
        self.assertIn("项目角色扩展片段", text)
        self.assertNotIn("{{skill_root}}", text)
        self.assertEqual(self.doctor("docs.pointers").returncode, 0)

    def test_project_ext_existing_content_not_overwritten(self):
        ext_dir = self.root / "docs/crew/project-ext"
        ext_dir.mkdir(parents=True)
        (ext_dir / "builder.md").write_text("# 项目自有扩展\n", encoding="utf-8")
        (ext_dir / "project-ext.md").write_text("# 项目自有说明\n", encoding="utf-8")
        code, _ = self.run_init("--yes")
        self.assertEqual(code, 0)
        self.assertEqual("# 项目自有扩展\n",
                         (ext_dir / "builder.md").read_text(encoding="utf-8"))
        self.assertEqual("# 项目自有说明\n",
                         (ext_dir / "project-ext.md").read_text(encoding="utf-8"))

    def test_second_run_idempotent_except_install_log(self):
        self.assertEqual(self.run_init("--yes")[0], 0)
        before = snapshot(self.root, exclude=("docs/crew/install-log.jsonl",))
        code, _ = self.run_init("--yes")
        self.assertEqual(code, 0)
        self.assertEqual(snapshot(self.root, exclude=("docs/crew/install-log.jsonl",)), before)

    def test_dry_run_zero_write(self):
        before = snapshot(self.root)
        code, out = self.run_init("--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("dry-run", out)
        self.assertEqual(snapshot(self.root), before)

    def test_check_clean_then_drift(self):
        self.run_init("--yes")
        code, out = self.run_init("--check")
        self.assertEqual(code, 0, out)
        target = self.root / ".qoder/skills/agent-crew/references/crew-rules.md"
        target.write_text(target.read_text(encoding="utf-8") + "\n# drift\n", encoding="utf-8")
        before = snapshot(self.root, exclude=("docs/crew/install-log.jsonl",))
        code, out = self.run_init("--check")
        self.assertEqual(code, 1)
        self.assertIn("crew-rules.md", out)
        self.assertEqual(snapshot(self.root, exclude=("docs/crew/install-log.jsonl",)), before)

    # ---- A2 AGENTS ----

    def test_no_marker_agents_gets_ref_without_manual_step(self):
        """T189：无标记 AGENTS 自动接入引用行 + 独立编排文件，零人工。"""
        agents = self.root / "AGENTS.md"
        agents.write_text("# AGENTS\n\n项目自有内容。\n", encoding="utf-8")
        code, out = self.run_init("--yes")
        self.assertEqual(code, 0, out)
        text = agents.read_text(encoding="utf-8")
        self.assertIn("项目自有内容。", text)
        self.assertIn("@docs/crew/AGENTS-orchestration.md", text.splitlines())
        self.assertIn("docs/crew/AGENTS-orchestration.md", text)
        self.assertNotIn("<!-- agent-crew:orchestration:start -->", text)
        orch = self.root / "docs/crew/AGENTS-orchestration.md"
        self.assertTrue(orch.is_file())
        self.assertIn("## 编排体系（agent-crew）", orch.read_text(encoding="utf-8"))
        self.assertFalse((self.root / "docs/crew/AGENTS-block.pending.md").exists())
        self.assertTrue((self.root / ".crew/agents/builder.md").is_file())

    def test_legacy_block_migrates_to_ref_and_keeps_outside(self):
        agents = self.root / "AGENTS.md"
        agents.write_text(
            "# AGENTS\n\n项目自有内容。\n\n"
            "<!-- agent-crew:orchestration:start -->\n## 旧块\n旧正文\n"
            "<!-- agent-crew:orchestration:end -->\n\n尾部内容。\n",
            encoding="utf-8")
        code, out = self.run_init("--yes")
        self.assertEqual(code, 0, out)
        text = agents.read_text(encoding="utf-8")
        self.assertIn("项目自有内容。", text)
        self.assertIn("尾部内容。", text)
        self.assertNotIn("<!-- agent-crew:orchestration:start -->", text)
        self.assertEqual(text.splitlines().count("@docs/crew/AGENTS-orchestration.md"), 1)
        self.assertTrue((self.root / "docs/crew/AGENTS-orchestration.md").is_file())

    def test_invalid_markers_report_single_repair_command(self):
        # T189 P1-1：fail-closed 同时给单条可执行修复命令；--repair-agents 可收敛
        agents = self.root / "AGENTS.md"
        agents.write_text("<!-- agent-crew:orchestration:start -->\nA\n", encoding="utf-8")
        before = agents.read_bytes()
        code, _out, err = self.run_init_capture("--yes")
        self.assertEqual(code, 1)
        self.assertIn("python3 scripts/init.py --repair-agents", err)
        self.assertEqual(before, agents.read_bytes())
        code, out, err = self.run_init_capture("--repair-agents")
        self.assertEqual(code, 0, out + err)
        text = agents.read_text(encoding="utf-8")
        self.assertNotIn("agent-crew:orchestration:start", text)
        self.assertIn("A", text)
        self.assertEqual(text.splitlines().count("@docs/crew/AGENTS-orchestration.md"), 1)

    def test_duplicate_ref_lines_collapse_to_one(self):
        # T189 P2-1：既有重复引用行幂等收敛为 1 行
        self.assertEqual(self.run_init("--yes")[0], 0)
        agents = self.root / "AGENTS.md"
        agents.write_text(
            agents.read_text(encoding="utf-8")
            + "\n@docs/crew/AGENTS-orchestration.md\n", encoding="utf-8")
        self.assertEqual(agents.read_text(encoding="utf-8").splitlines().count(
            "@docs/crew/AGENTS-orchestration.md"), 2)
        code, out = self.run_init("--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(agents.read_text(encoding="utf-8").splitlines().count(
            "@docs/crew/AGENTS-orchestration.md"), 1)

    def test_crlf_newline_style_preserved(self):
        # T189 P2-2：保留 CRLF，不整体规范化为 LF；二次运行幂等
        agents = self.root / "AGENTS.md"
        agents.write_bytes("# AGENTS\r\n\r\n项目自有内容。\r\n".encode("utf-8"))
        code, out = self.run_init("--yes")
        self.assertEqual(code, 0, out)
        data = agents.read_bytes()
        self.assertGreater(data.count(b"\r\n"), 0)
        self.assertEqual(data.count(b"\n"), data.count(b"\r\n"))  # 无裸 LF
        self.assertIn("项目自有内容。".encode("utf-8"), data)
        code, out = self.run_init("--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(agents.read_bytes(), data)

    def test_invalid_markers_fail_closed(self):
        cases = {
            "two-pairs": (
                "<!-- agent-crew:orchestration:start -->\nA\n"
                "<!-- agent-crew:orchestration:end -->\n"
                "<!-- agent-crew:orchestration:start -->\nB\n"
                "<!-- agent-crew:orchestration:end -->\n"
            ),
            "half": "<!-- agent-crew:orchestration:start -->\nA\n",
            "fenced": "```\n<!-- agent-crew:orchestration:start -->\nA\n"
                      "<!-- agent-crew:orchestration:end -->\n```\n",
            "indented": "  <!-- agent-crew:orchestration:start -->\nA\n"
                        "  <!-- agent-crew:orchestration:end -->\n",
            "other": "<!-- agent-crew:orchestration:start -->\nA\n"
                     "<!-- agent-crew:orchestration:end -->\n"
                     "<!-- agent-crew:orchestration:extra -->\n",
        }
        for name, text in cases.items():
            with self.subTest(name=name):
                self.setUp()
                (self.root / "AGENTS.md").write_text(text, encoding="utf-8")
                before = snapshot(self.root)
                code, _ = self.run_init("--yes")
                self.assertEqual(code, 1)
                self.assertEqual(snapshot(self.root), before)

    # ---- A5 force ----

    def test_force_refuses_role_drift(self):
        self.run_init("--yes")
        role = self.root / ".crew/agents/helm.md"
        role.write_text(role.read_text(encoding="utf-8") + "\n<!-- probe -->\n",
                        encoding="utf-8")
        h0, b0 = sha(role), self.backups()
        code, _ = self.run_init("--force")
        self.assertEqual(code, 1)
        self.assertEqual(sha(role), h0)
        self.assertEqual(self.backups(), b0)

    def test_force_overwrites_script_with_backup(self):
        self.run_init("--yes")
        target = self.root / ".qoder/skills/agent-crew/references/crew-rules.md"
        target.write_text(target.read_text(encoding="utf-8") + "\n# drift\n", encoding="utf-8")
        h_drift = sha(target)
        b0 = self.backups()
        code, _ = self.run_init("--force")
        self.assertEqual(code, 0)
        self.assertNotEqual(sha(target), h_drift)
        self.assertGreater(self.backups(), b0)
        self.assertEqual(self.doctor("manifest.hash.file").returncode, 0)

    # ---- A6 refresh-block ----

    def test_refresh_block_requires_confirm_and_keeps_outside(self):
        self.run_init("--yes")
        alt = Path(self._tmp.name) / "skill-alt"
        alt.mkdir()
        shutil.copytree(_SCRIPTS.parent / "templates", alt / "templates")
        shutil.copy(_SCRIPTS.parent / "SKILL.md", alt / "SKILL.md")
        cfg_path = self.root / ".crew/orchestration.json"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["skillRoot"] = str(alt)
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        cfg_sha = sha(cfg_path)
        agents = self.root / "AGENTS.md"
        agents_before = agents.read_text(encoding="utf-8")
        orch = self.root / "docs/crew/AGENTS-orchestration.md"
        before = orch.read_text(encoding="utf-8")
        start = "<!-- agent-crew:orchestration:start -->"
        end = "<!-- agent-crew:orchestration:end -->"
        block = before.split(start, 1)[1].split(end, 1)[0]

        # 可移植：块内无绝对 skillRoot，含描述性锚点与相对名
        self.assertNotIn(str(alt), block)
        self.assertNotIn(str(Path(init_mod.SKILL_DIR).resolve()), block)
        self.assertIn("项目技能目录", block)
        self.assertIn("references/crew-rules.md", block)
        for token in ("{{skill_root}}", "{{crew_rules}}", "{{crew_acceptance}}"):
            self.assertNotIn(token, block)
        for check in ("agents.block", "docs.pointers"):
            self.assertEqual(self.doctor(check).returncode, 0, check)

        # 人工改编排文件（模拟漂移）：未确认 rc=2 零写入；确认后 2→0
        drifted = before.replace("技能根", "技能根（人工改）", 1)
        orch.write_text(drifted, encoding="utf-8")
        self.assertEqual(self.doctor("agents.block").returncode, 1)

        code, _ = self.run_init("--refresh-block")
        self.assertEqual(code, 2)
        self.assertEqual(orch.read_text(encoding="utf-8"), drifted)
        self.assertEqual(agents.read_text(encoding="utf-8"), agents_before)

        code, _ = self.run_init("--refresh-block", "--confirm")
        self.assertEqual(code, 0)
        self.assertEqual(orch.read_text(encoding="utf-8"), before)
        self.assertEqual(agents.read_text(encoding="utf-8"), agents_before)
        self.assertEqual(sha(cfg_path), cfg_sha)
        self.assertEqual(self.doctor("agents.block").returncode, 0)
        self.assertEqual(self.doctor("docs.pointers").returncode, 0)
        self.assertEqual(self.doctor("manifest.config").returncode, 0)
        log = (self.root / "docs/crew/install-log.jsonl").read_text(encoding="utf-8")
        self.assertIn('"refresh-block"', log)

    # ---- A3 锁 / A1 only-failed ----

    def test_lock_contention_returns_2_and_logs_locked(self):
        with init_mod.init_lock(self.root):
            code, _ = self.run_init("--yes")
        self.assertEqual(code, 2)
        log = (self.root / "docs/crew/install-log.jsonl").read_text(encoding="utf-8")
        self.assertIn('"locked"', log)

    def test_only_failed_reinstalls_missing_script(self):
        self.run_init("--yes")
        target = self.root / ".qoder/skills/agent-crew/references/crew-rules.md"
        target.write_text("drift\n", encoding="utf-8")
        code, _ = self.run_init("--yes")
        self.assertEqual(code, 2)
        target.unlink()
        code, _ = self.run_init("--only-failed")
        self.assertEqual(code, 0)
        self.assertTrue(target.is_file())
        self.assertEqual(self.doctor("manifest.hash.file").returncode, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
