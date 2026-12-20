#!/usr/bin/env python3
"""T135：回执闸门与复核配套（审计 2026-11-29）。

覆盖：
1. 跨仓 commit 解析：当前仓 / 同仓 linked worktree / 独立仓（crew 登记 worktree）
   / 伪 sha；命中记来源仓，不得把 worktree 内提交判不存在。
2. 主 `commit` 字段与 `kind=review` 的 review_commit/report 检查（warn 只记录）。
3. crew-report.py：白名单目录原子落盘、越界/空源拒绝。
4. crew-msg `--review-commit` 字段留存。
5. 队列 flush 去重：窗口内同 task+正文跳过，窗口外/异 task 照常投递。
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from argparse import Namespace
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import _support  # noqa: E402
import template_loader

TESTS_DIR = Path(__file__).resolve().parent
SKILL_ROOT = TESTS_DIR.parent
SCRIPTS = SKILL_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

from crew_cli import dispatch as d  # noqa: E402
from crew_cli.core.identity import Identity, IdentityResult  # noqa: E402
from crew_cli.receipts import gate as receipt_gate  # noqa: E402

REPORT = SCRIPTS / "crew-report.py"


def iso(seconds_ago: float = 0) -> str:
    ts = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


def git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t",
         *args], check=True, capture_output=True, text=True)


def commit_all(repo: Path, message: str) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message)
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True, capture_output=True, text=True).stdout.strip()


class CrossRepoCommitTest(unittest.TestCase):
    """① 跨仓 commit 解析。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        # 当前项目仓
        self.project = self.base / "project"
        self.project.mkdir()
        git(self.project, "init", "-q", "-b", "master")
        (self.project / "f.txt").write_text("x\n", encoding="utf-8")
        self.main_sha = commit_all(self.project, "T900 main")
        self.crew = self.project / ".crew" / "runtime"
        self.crew.mkdir(parents=True, exist_ok=True)
        # 同仓 linked worktree
        self.linked = self.base / "linked"
        git(self.project, "worktree", "add", "-q", str(self.linked), "-b", "feat")
        (self.linked / "g.txt").write_text("y\n", encoding="utf-8")
        self.linked_sha = commit_all(self.linked, "T900 linked")
        # 独立仓（技能开发仓场景），物理上不在项目仓
        self.external = self.base / "external"
        self.external.mkdir()
        git(self.external, "init", "-q", "-b", "master")
        (self.external / "h.txt").write_text("z\n", encoding="utf-8")
        self.external_sha = commit_all(self.external, "T900 external")
        self.config = {"skillRoot": "", "portfolioDir": ".planning/portfolio",
                       "projectId": "fixture"}

    def _register_worktree(self, path: Path) -> None:
        queue = self.crew / "prompt-queue"
        queue.mkdir(parents=True, exist_ok=True)
        (queue / "w.json").write_text(json.dumps({
            "agent": "w",
            "messages": [{"message": f"工单\n## 工作区\n- worktree：`{path}`\n",
                          "task": "T900", "ts": iso()}],
        }, ensure_ascii=False), encoding="utf-8")

    def test_main_repo_commit_ok(self):
        repos = receipt_gate._commit_repos(self.project, self.crew, self.config)
        ok, why, source = receipt_gate._check_commit(
            self.project, self.main_sha, "T900", repos)
        self.assertTrue(ok, why)
        self.assertEqual(self.project.resolve(), source)

    def test_linked_worktree_commit_ok(self):
        repos = receipt_gate._commit_repos(self.project, self.crew, self.config)
        ok, why, _source = receipt_gate._check_commit(
            self.project, self.linked_sha, "T900", repos)
        self.assertTrue(ok, why)

    def test_external_repo_registered_via_queue(self):
        self._register_worktree(self.external)
        repos = receipt_gate._commit_repos(self.project, self.crew, self.config)
        ok, why, source = receipt_gate._check_commit(
            self.project, self.external_sha, "T900", repos)
        self.assertTrue(ok, why)
        self.assertEqual(self.external.resolve(), source)

    def test_external_repo_without_registration_still_bad(self):
        repos = receipt_gate._commit_repos(self.project, self.crew, self.config)
        ok, _why, source = receipt_gate._check_commit(
            self.project, self.external_sha, "T900", repos)
        self.assertFalse(ok)
        self.assertIsNone(source)

    def test_fake_sha_bad(self):
        repos = receipt_gate._commit_repos(self.project, self.crew, self.config)
        ok, why, source = receipt_gate._check_commit(
            self.project, "deadbeef", "T900", repos)
        self.assertFalse(ok)
        self.assertIsNone(source)
        self.assertIn("commit 不存在", why)

    def test_evidence_records_source_repo(self):
        self._register_worktree(self.external)
        repos = receipt_gate._commit_repos(self.project, self.crew, self.config)
        checks: list[str] = []
        reasons: list[str] = []
        ok, _warnings = receipt_gate._check_evidence(
            self.project, self.crew,
            [f"commit:{self.external_sha}"], "T900", checks, reasons, repos)
        self.assertTrue(ok, reasons)
        self.assertTrue(any("=ok@external" in check for check in checks), checks)

    def test_real_workspace_clause_paths(self):
        """P1-1 回归：真实派单文案 `## 工作区` + 反引号裸路径（无 `worktree：` 标签）。"""
        queue = self.crew / "prompt-queue"
        queue.mkdir(parents=True, exist_ok=True)
        body = (f"## 工作区（硬）\n- `{self.external}`，交付 abc，基线 000。\n")
        (queue / "crew-reviewer.json").write_text(json.dumps({
            "agent": "crew-reviewer",
            "messages": [{"message": body, "task": "T900", "ts": iso()}],
        }, ensure_ascii=False), encoding="utf-8")
        repos = receipt_gate._commit_repos(self.project, self.crew, self.config)
        ok, why, source = receipt_gate._check_commit(
            self.project, self.external_sha, "T900", repos)
        self.assertTrue(ok, why)
        self.assertEqual(self.external.resolve(), source)

    def test_agent_log_start_cwd_seed(self):
        """P1-1：队列清空后，仍从 agent-log start 行的工位 cwd 发现外部仓。"""
        (self.crew / "agent-log.jsonl").write_text(json.dumps({
            "ts": iso(), "action": "start", "agent": "r",
            "cwd": str(self.external),
            "cwdExpected": str(self.project),
        }), encoding="utf-8")
        repos = receipt_gate._commit_repos(self.project, self.crew, self.config)
        ok, why, source = receipt_gate._check_commit(
            self.project, self.external_sha, "T900", repos)
        self.assertTrue(ok, why)
        self.assertEqual(self.external.resolve(), source)

    def test_receipt_text_abs_path_seed(self):
        """P1-1：回执正文里的绝对路径也作为候选仓种子。"""
        paths = receipt_gate._receipt_abs_paths({
            "findings": [f"交付 worktree {self.external} 完成"],
        })
        self.assertIn(Path(str(self.external)), paths)


class GateReviewRecordTest(unittest.TestCase):
    """② 主 commit / review 检查只记录（warn）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".planning/portfolio").mkdir(parents=True)
        (self.root / ".planning/portfolio/task_plan.md").write_text(
            "# plan\n\n## Backlog\n\n| # | 目标 | P | 依赖 | 阻塞 |\n"
            "|---|---|---|---|---|\n| T1 | x | P1 | - | todo |\n",
            encoding="utf-8")
        (self.root / "docs").mkdir()
        (self.root / "docs/review.md").write_text(
            "# 评审\n任务: x\n改了什么: y\n验证: z\n风险: 无\n", encoding="utf-8")
        self.crew = self.root / ".crew" / "runtime"
        (self.crew / "inbox").mkdir(parents=True)
        self.config = {"mode": "warn", "templateVersion": "2.2.48",
                       "warnStartedAt": "2026-11-29", "warnUntil": "2099-12-31",
                       "portfolioDir": ".planning/portfolio", "projectId": "fx",
                       "agentPrefix": "T", "captainPrefix": "C", "skillRoot": ""}
        patcher = mock.patch.object(
            receipt_gate.crew_identity, "resolve_identity",
            return_value=IdentityResult(
                ok=True, reason="ok",
                identity=Identity(agent="crew-builder-x", role="builder",
                                  pane="P1", runtime="claude")))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _receipt(self, **overrides) -> dict:
        base = {
            "receipt_id": "RID-1", "from": "crew-builder-x", "runtime": "claude",
            "task": "T1", "status": "done", "commit": "", "changed_files": [],
            "evidence": [], "work_slot": "w", "findings": [], "summary": "s",
            "ts": iso(),
        }
        base.update(overrides)
        return base

    def _evaluate(self, receipt: dict):
        return receipt_gate.evaluate_receipt(
            receipt, root=self.root, config=self.config, crew_dir=self.crew,
            environ={})

    def test_main_commit_field_checked(self):
        out = self._evaluate(self._receipt(
            completion="complete", task_refs=receipt_gate.parse_refs(["backlog:T1"]),
            evidence=["report:docs/review.md"], commit="deadbeef"))
        self.assertTrue(any(check.startswith("commit:") for check in out.checks))
        self.assertTrue(any("主 commit 不可验" in reason for reason in out.reasons))

    def test_release_ref_accepted(self):
        """T139：验收/发布工单的 `release:<ver>` 引用不得判为格式非法。"""
        refs = receipt_gate.parse_refs(["release:2.2.48"])
        self.assertEqual([{"kind": "release", "version": "2.2.48"}], refs)
        out = self._evaluate(self._receipt(
            completion="complete", task_refs=refs))
        self.assertNotEqual("reject", out.result, out.reasons)
        self.assertIn("ref:release:2.2.48", out.checks)
        self.assertFalse(any("ref 格式非法" in reason for reason in out.reasons))

    def test_review_without_commit_or_report_recorded(self):
        out = self._evaluate(self._receipt(
            completion="complete", kind="review",
            task_refs=receipt_gate.parse_refs(["backlog:T1"])))
        self.assertIn("review:no-commit", out.checks)
        self.assertIn("review:no-report", out.checks)

    def test_review_with_report_path_ok(self):
        out = self._evaluate(self._receipt(
            completion="complete", kind="review",
            task_refs=receipt_gate.parse_refs(["backlog:T1"]),
            evidence=["report:docs/review.md"]))
        self.assertIn("review:report=ok", out.checks)
        self.assertNotIn("review:no-report", out.checks)

    def test_review_missing_report_file_recorded(self):
        out = self._evaluate(self._receipt(
            completion="complete", kind="review",
            task_refs=receipt_gate.parse_refs(["backlog:T1"]),
            evidence=["report:docs/none.md"]))
        self.assertIn("review:report=bad", out.checks)

    def test_review_commit_bad_recorded(self):
        # review_commit 在非 git 夹具里不可解析 → 只记录 bad，不改变判定
        out = self._evaluate(self._receipt(
            completion="complete", kind="review",
            task_refs=receipt_gate.parse_refs(["backlog:T1"]),
            evidence=["report:docs/review.md"], review_commit="deadbeef"))
        self.assertTrue(any(check.startswith("review-commit:deadbeef=bad")
                            for check in out.checks), out.checks)

    def test_review_report_resolves_across_roots(self):
        """P2-1：worktree 分支内报告在 gate root=项目仓时按候选根解析。"""
        external = self.root / "ext-repo"
        external.mkdir()
        git(external, "init", "-q", "-b", "master")
        (external / "docs/evidence").mkdir(parents=True)
        (external / "docs/evidence/r.md").write_text(
            "# 评审\n任务: x\n改了什么: y\n验证: z\n风险: 无\n", encoding="utf-8")
        (external / "f.txt").write_text("x\n", encoding="utf-8")
        commit_all(external, "T1 ext")
        (self.crew / "agent-log.jsonl").write_text(json.dumps({
            "action": "start", "agent": "crew-builder-x",
            "cwd": str(external), "ts": iso()}), encoding="utf-8")
        out = self._evaluate(self._receipt(
            completion="complete", kind="review",
            task_refs=receipt_gate.parse_refs(["backlog:T1"]),
            evidence=["report:docs/evidence/r.md"]))
        self.assertIn("review:report=ok", out.checks, out.reasons)

    def test_evidence_report_resolves_across_roots(self):
        """P2-1：普通证据 report: 同样跨候选根解析。"""
        external = self.root / "ext-repo2"
        external.mkdir()
        git(external, "init", "-q", "-b", "master")
        (external / "docs/evidence").mkdir(parents=True)
        (external / "docs/evidence/e.md").write_text(
            "# 证据\n任务: x\n改了什么: y\n验证: z\n风险: 无\n", encoding="utf-8")
        (external / "f.txt").write_text("x\n", encoding="utf-8")
        commit_all(external, "T1 ext")
        (self.crew / "agent-log.jsonl").write_text(json.dumps({
            "action": "start", "agent": "crew-builder-x",
            "cwd": str(external), "ts": iso()}), encoding="utf-8")
        out = self._evaluate(self._receipt(
            completion="complete", kind="work",
            task_refs=receipt_gate.parse_refs(["backlog:T1"]),
            evidence=["report:docs/evidence/e.md"]))
        self.assertTrue(any(check == "evidence:report:ok" for check in out.checks),
                        out.reasons)


class CrewReportScriptTest(unittest.TestCase):
    """③ crew-report.py 落盘。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".planning").mkdir()
        (self.root / "docs").mkdir()
        self.src = self.root / "src.md"
        self.src.write_text("# 报告\n正文\n", encoding="utf-8")

    def run_report(self, *extra: str):
        return subprocess.run(
            [*_support.script_argv(REPORT), "write", "--root", str(self.root),
             *extra], capture_output=True, text=True, timeout=60)

    def test_write_planning_ok(self):
        proc = self.run_report(
            "--path", ".planning/evidence/review.md",
            "--content-file", str(self.src))
        self.assertEqual(0, proc.returncode, proc.stderr)
        target = self.root / ".planning/evidence/review.md"
        self.assertEqual("# 报告\n正文\n", target.read_text(encoding="utf-8"))

    def test_write_docs_ok(self):
        proc = self.run_report(
            "--path", "docs/review.md", "--content-file", str(self.src))
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertTrue((self.root / "docs/review.md").is_file())

    def test_reject_outside_whitelist(self):
        proc = self.run_report(
            "--path", "notes/review.md", "--content-file", str(self.src))
        self.assertEqual(1, proc.returncode)
        self.assertFalse((self.root / "notes/review.md").exists())

    def test_reject_escape(self):
        proc = self.run_report(
            "--path", "../escape.md", "--content-file", str(self.src))
        self.assertEqual(1, proc.returncode)
        self.assertFalse((self.root.parent / "escape.md").exists())

    def test_reject_empty_source(self):
        empty = self.root / "empty.md"
        empty.write_text("", encoding="utf-8")
        proc = self.run_report(
            "--path", "docs/x.md", "--content-file", str(empty))
        self.assertEqual(1, proc.returncode)


class ReviewCommitFieldTest(unittest.TestCase):
    """④ crew-msg 回执保留 review_commit。"""

    def test_build_receipt_keeps_review_commit(self):
        import importlib.util
        spec = _support.spec_from_file_location(
            "crew_msg_t135", SCRIPTS / "crew-msg.py")
        cm = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = cm
        spec.loader.exec_module(cm)
        receipt = cm.build_receipt(
            from_="b", runtime="claude", task="T1", status="done",
            summary="s", kind="review", review_commit="abcdef1")
        self.assertEqual("abcdef1", receipt["review_commit"])


class FlushDedupeTest(unittest.TestCase):
    """⑤ 队列 flush 去重。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".planning").mkdir()
        self.crew = self.root / ".crew" / "runtime"
        self.crew.mkdir(parents=True, exist_ok=True)
        (self.crew / "dispatch-agents.json").write_text(json.dumps({
            "w-1": {"role": "builder", "runtime": "claude", "agent": "w-1"},
        }), encoding="utf-8")
        self.msg = self.root / "msg.md"
        self.msg.write_text("占位\n", encoding="utf-8")

    def args(self) -> Namespace:
        return Namespace(agent="w-1", message_file=str(self.msg), json=False,
                         task="T135", no_require_receipt=False,
                         allow_unknown_ctx=False, flush=True)

    def write_queue(self, message: str, task: str = "T135") -> None:
        path = self.crew / "prompt-queue" / "w-1.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "agent": "w-1",
            "messages": [{"message": message, "receipt_required": True,
                          "task": task, "ts": iso()}],
        }, ensure_ascii=False), encoding="utf-8")

    def write_log(self, message: str, task: str = "T135",
                  seconds_ago: float = 60) -> None:
        row = {"ts": iso(seconds_ago), "action": "prompt", "agent": "w-1",
               "role": "builder", "runtime": "claude", "task": task,
               "message_digest": d.message_digest(message), "result": "ok"}
        with (self.crew / "agent-log.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def patches(self):
        stack = ExitStack()
        stack.enter_context(mock.patch.object(
            d, "pane_focus_state", return_value=(False, "", True)))
        stack.enter_context(mock.patch.object(
            d, "check_worker_ctx", return_value=(0.1, "ctx 10%")))
        stack.enter_context(mock.patch.object(
            d, "pending_approval_for", return_value=[]))
        run = stack.enter_context(mock.patch.object(d, "run_herdr"))
        self.addCleanup(stack.close)
        return run

    @staticmethod
    def prompt_calls(run) -> list[list[str]]:
        """T236：只统计实际 herdr agent prompt 投递（跨仓校验的 agent list 不算）。"""
        return [call.args[0] for call in run.call_args_list
                if call.args and isinstance(call.args[0], list)
                and call.args[0][:3] == ["herdr", "agent", "prompt"]]

    def log_rows(self) -> list[dict]:
        return [json.loads(line) for line in
                (self.crew / "agent-log.jsonl").read_text(encoding="utf-8")
                .splitlines() if line.strip()]

    def test_flush_skips_recent_same_task_message(self):
        run = self.patches()
        self.write_queue("同样的工单正文")
        self.write_log("同样的工单正文", seconds_ago=60)
        self.assertEqual(0, d.cmd_prompt(self.args(), self.root))
        self.assertEqual([], self.prompt_calls(run))
        rows = self.log_rows()
        self.assertTrue(any(row.get("result") == "dedupe-skip" for row in rows))

    def test_flush_delivers_outside_window(self):
        run = self.patches()
        self.write_queue("同样的工单正文",
                         task="T145")
        self.write_log("同样的工单正文",
                       seconds_ago=d.PROMPT_DEDUPE_WINDOW_SECONDS + 60)
        self.assertEqual(0, d.cmd_prompt(self.args(), self.root))
        self.assertEqual(1, len(self.prompt_calls(run)))
        self.assertFalse(any(row.get("result") == "dedupe-skip"
                             for row in self.log_rows()))
        # P1-1：flush 是首报窗口内重投，不落任务级标记（与 queuedFlush 排除同口径）。
        self.assertFalse([row for row in self.log_rows()
                          if row.get("focus") == "task-inject"],
                         "flush 重投不得落 task-marker")

    def test_direct_prompt_logs_task_marker(self):
        run = self.patches()
        args = Namespace(agent="w-1", message_file=str(self.msg), json=False,
                         task="T145", no_require_receipt=False,
                         allow_unknown_ctx=False, flush=False)
        self.assertEqual(0, d.cmd_prompt(args, self.root))
        self.assertEqual(1, len(self.prompt_calls(run)))
        markers = [row for row in self.log_rows()
                   if row.get("focus") == "task-inject"]
        self.assertTrue(markers, self.log_rows())
        self.assertEqual("T145", markers[-1].get("task"))

    def test_prompt_without_task_logs_no_task_marker(self):
        run = self.patches()
        args = Namespace(agent="w-1", message_file=str(self.msg), json=False,
                         task=None, no_require_receipt=False,
                         allow_unknown_ctx=False, flush=False)
        # T235：本用例测无 task 不落任务标记，隔离派单判重（无 key 会被默认拦）。
        with mock.patch.object(d, "_precheck_dispatch", return_value=None):
            self.assertEqual(0, d.cmd_prompt(args, self.root))
        self.assertEqual(1, len(self.prompt_calls(run)))
        self.assertFalse([row for row in self.log_rows()
                          if row.get("focus") == "task-inject"],
                         "无 task 派单不落任务级标记")

    def test_flush_delivers_different_message(self):
        run = self.patches()
        self.write_queue("新的工单正文", task="T135")
        self.write_log("旧的工单正文", task="T135", seconds_ago=60)
        self.assertEqual(0, d.cmd_prompt(self.args(), self.root))
        self.assertEqual(1, len(self.prompt_calls(run)))

    def test_flush_delivers_same_digest_different_task(self):
        """T139：同正文不同非空 task（如多条「继续」）不得互相吞掉。"""
        run = self.patches()
        self.write_queue("继续", task="T139")
        self.write_log("继续", task="T135", seconds_ago=60)
        self.assertEqual(0, d.cmd_prompt(self.args(), self.root))
        self.assertEqual(1, len(self.prompt_calls(run)))
        self.assertFalse(any(row.get("result") == "dedupe-skip"
                             for row in self.log_rows()))

    def test_flush_skips_same_digest_without_task(self):
        """B 场景：工单正文摘要相同但 task 为空，仍应跳过（herdr 未调用）。"""
        run = self.patches()
        self.write_queue("同样的工单正文", task="T135")
        self.write_log("同样的工单正文", task="", seconds_ago=60)
        self.assertEqual(0, d.cmd_prompt(self.args(), self.root))
        self.assertEqual([], self.prompt_calls(run))

    def test_flush_skips_same_digest_when_queue_task_empty(self):
        """T139：任一方 task 为空即视为同单（队列 task 为空、日志有 task）。"""
        run = self.patches()
        self.write_queue("同样的工单正文", task="")
        self.write_log("同样的工单正文", task="T135", seconds_ago=60)
        self.assertEqual(0, d.cmd_prompt(self.args(), self.root))
        self.assertEqual([], self.prompt_calls(run))

    def test_flush_skips_first_inject_order_digest(self):
        """A 场景：首注入已投递同一工单（focus=first-inject-queued），flush 跳过。"""
        run = self.patches()
        self.write_queue("同样的工单正文", task="T135")
        with (self.crew / "agent-log.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "ts": iso(30), "action": "prompt", "agent": "w-1",
                "role": "builder", "runtime": "claude", "task": "T135",
                "focus": "first-inject-queued",
                "message_digest": d.message_digest("同样的工单正文"),
                "result": "ok"}, ensure_ascii=False) + "\n")
        self.assertEqual(0, d.cmd_prompt(self.args(), self.root))
        self.assertEqual([], self.prompt_calls(run))

    def test_flush_delivers_queued_record_without_delivery(self):
        """T197/FB-129：queued 记录不是实际送达，flush 不得据此跳过。"""
        run = self.patches()
        self.write_queue("同样的工单正文", task="T135")
        with (self.crew / "agent-log.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "ts": iso(30), "action": "prompt", "agent": "w-1",
                "role": "builder", "runtime": "claude", "task": "T135",
                "message_digest": d.message_digest("同样的工单正文"),
                "result": "queued"}, ensure_ascii=False) + "\n")
        self.assertEqual(0, d.cmd_prompt(self.args(), self.root))
        self.assertEqual(1, len(self.prompt_calls(run)))
        self.assertFalse(any(row.get("result") == "dedupe-skip"
                             for row in self.log_rows()))

    def test_flush_delivers_enqueue_queued_row_not_lost(self):
        """防丢单：enqueue 自身排队行（source=enqueue）不参与去重，flush 照常投递。"""
        run = self.patches()
        self.write_queue("同样的工单正文", task="T135")
        with (self.crew / "agent-log.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "ts": iso(30), "action": "prompt", "agent": "w-1",
                "role": "builder", "runtime": "claude", "task": "T135",
                "message_digest": d.message_digest("同样的工单正文"),
                "source": "enqueue", "result": "queued"},
                ensure_ascii=False) + "\n")
        self.assertEqual(0, d.cmd_prompt(self.args(), self.root))
        self.assertEqual(1, len(self.prompt_calls(run)))

    def test_deliver_logs_message_digest(self):
        run = self.patches()
        self.write_queue("新工单正文")
        self.assertEqual(0, d.cmd_prompt(self.args(), self.root))
        self.assertEqual(1, len(self.prompt_calls(run)))
        row = [r for r in self.log_rows() if r.get("action") == "prompt"][-1]
        self.assertEqual(d.message_digest("新工单正文"), row.get("message_digest"))

    # ---------- T139 round-2：入队/恢复/并回统一 digest+task ----------

    def queue_messages(self) -> list[dict]:
        path = self.crew / "prompt-queue" / "w-1.json"
        return json.loads(path.read_text(encoding="utf-8"))["messages"]

    def test_enqueue_keeps_same_message_different_task_and_flushes_both(self):
        d.enqueue_prompt(self.root, "w-1", "继续", True, "T1")
        d.enqueue_prompt(self.root, "w-1", "继续", True, "T2")
        self.assertEqual(["T1", "T2"],
                         [item["task"] for item in self.queue_messages()])
        run = self.patches()
        self.assertEqual(0, d.cmd_prompt(self.args(), self.root))
        self.assertEqual(2, len(self.prompt_calls(run)),
                         "同文不同 task 两条都要投递")

    def test_enqueue_dedupes_same_message_same_task(self):
        d.enqueue_prompt(self.root, "w-1", "继续", True, "T1")
        d.enqueue_prompt(self.root, "w-1", "继续", True, "T1")
        self.assertEqual(1, len(self.queue_messages()))

    def test_enqueue_dedupes_same_message_when_task_empty(self):
        d.enqueue_prompt(self.root, "w-1", "继续", True, "T1")
        d.enqueue_prompt(self.root, "w-1", "继续", True, None)
        self.assertEqual(1, len(self.queue_messages()))

    def test_recover_keeps_same_message_different_task(self):
        path = self.crew / "prompt-queue" / "w-1.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"agent": "w-1", "messages": [
            {"message": "继续", "task": "T2", "ts": iso()}]},
            ensure_ascii=False), encoding="utf-8")
        inflight = path.with_name(path.name + ".inflight-test")
        inflight.write_text(json.dumps({"agent": "w-1", "messages": [
            {"message": "继续", "task": "T1", "ts": iso()}]},
            ensure_ascii=False), encoding="utf-8")
        self.assertEqual(1, d.recover_prompt_inflight(self.root, "w-1"))
        self.assertEqual(["T1", "T2"],
                         sorted(item["task"] for item in self.queue_messages()))

    def test_restore_keeps_same_message_different_task(self):
        path = self.crew / "prompt-queue" / "w-1.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"agent": "w-1", "messages": [
            {"message": "继续", "task": "T2", "ts": iso()}]},
            ensure_ascii=False), encoding="utf-8")
        inflight = path.with_name(path.name + ".inflight-test")
        inflight.write_text("{}", encoding="utf-8")
        d._restore_prompt_queue(
            path, inflight, [{"message": "继续", "task": "T1", "ts": iso()}])
        self.assertEqual(["T1", "T2"],
                         sorted(item["task"] for item in self.queue_messages()))
        self.assertFalse(inflight.exists())


class InstallManifestTest(unittest.TestCase):
    """P1-2：crew-report.py 进安装清单 + 通用 lint。"""

    def test_manifest_registers_crew_report(self):
        import ast
        tree = ast.parse((SCRIPTS.parent / "crew_cli" / "admin" / "init" / "common.py").read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(
                    getattr(target, "id", None) == "SCRIPT_MANIFEST"
                    for target in node.targets):
                self.assertIn("crew-report.py", ast.literal_eval(node.value))
                return
        self.fail("init.py 缺少 SCRIPT_MANIFEST")

    def test_init_installs_crew_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [*_support.script_argv(SCRIPTS / "init.py"), "--root", tmp,
                 "--yes"],
                capture_output=True, text=True, timeout=180,
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
            self.assertEqual(0, proc.returncode, proc.stderr[-2000:])
            self.assertFalse((Path(tmp) / "scripts").exists())
            self.assertTrue((Path(tmp) / ".qoder/skills/agent-crew/SKILL.md").is_file())

    def test_lint_flags_unregistered_template_script(self):
        spec = _support.spec_from_file_location(
            "crew_lint_t135", SCRIPTS / "crew-lint.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "scripts").mkdir()
            (root / "scripts/init.py").write_text(
                "SCRIPT_MANIFEST = ['crew-msg.py']\n", encoding="utf-8")
            (root / "scripts/crew-msg.py").write_text("", encoding="utf-8")
            (root / "scripts/crew-report.py").write_text("", encoding="utf-8")
            (root / "templates").mkdir()
            (root / "templates/x.md").write_text(
                "python3 scripts/crew-report.py write --path a\n", encoding="utf-8")
            issues: list[tuple] = []
            mod.check_script_manifest_refs(root, issues)
            self.assertTrue(any("crew-report.py" in item[3] for item in issues),
                            issues)


class PromptDigestChannelsTest(unittest.TestCase):
    """P2-3：首报排队/首注入也记 digest。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".planning").mkdir()
        self.crew = self.root / ".crew" / "runtime"
        self.crew.mkdir(parents=True, exist_ok=True)
        (self.crew / "dispatch-agents.json").write_text(json.dumps({
            "w-1": {"role": "builder", "runtime": "claude", "agent": "w-1"},
        }), encoding="utf-8")
        self.msg = self.root / "msg.md"
        self.msg.write_text("T135 工单正文\n", encoding="utf-8")

    def _start(self, agent: str = "w-1") -> None:
        with (self.crew / "agent-log.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": iso(5), "action": "start",
                                 "agent": agent, "role": "builder",
                                 "runtime": "claude"}) + "\n")

    def _logs(self) -> list[dict]:
        return [json.loads(line) for line in
                (self.crew / "agent-log.jsonl").read_text(encoding="utf-8")
                .splitlines() if line.strip()]

    def test_enqueue_logs_digest(self):
        self._start()
        args = Namespace(agent="w-1", message_file=str(self.msg), json=False,
                         task="T135", no_require_receipt=False,
                         allow_unknown_ctx=False, flush=False)
        with mock.patch.object(d, "run_herdr"):
            self.assertEqual(0, d.cmd_prompt(args, self.root))
        queued = [row for row in self._logs() if row.get("result") == "queued"]
        self.assertTrue(queued, self._logs())
        self.assertTrue(queued[-1].get("message_digest"))
        self.assertEqual(d.message_digest(
            str(json.loads((self.crew / "prompt-queue/w-1.json")
                           .read_text(encoding="utf-8"))["messages"][0]["message"])),
            queued[-1]["message_digest"])

    def test_first_inject_logs_digest(self):
        agent_rel = Path(".crew/agents/reviewer.md")
        (self.root / agent_rel).parent.mkdir(parents=True)
        (self.root / agent_rel).write_text("body\n", encoding="utf-8")
        outcome = SimpleNamespace(root=self.root, role_id="reviewer",
                                  composed_body="body\n")
        run_dir = self.crew / "compose" / "run1"
        with mock.patch.object(
                d, "run_herdr",
                return_value="user@host:~$ ") as run:
            d.deliver_claude(outcome, "w-2", "pane", run_dir,
                             "bypass_permissions")
        self.assertTrue(run.called)
        rows = [row for row in self._logs() if row.get("focus") == "first-inject"]
        self.assertTrue(rows, self._logs())
        self.assertTrue(rows[-1].get("message_digest"))
        self.assertEqual("ok", rows[-1].get("result"))


class AgentLogCwdIsolationTest(unittest.TestCase):
    """P2-1：候选仓按 receipt.from 过滤、去重、限最近 N 条。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.crew = self.root / ".crew" / "runtime"
        self.crew.mkdir(parents=True, exist_ok=True)
        self.repo_ok = self.root / "repo_ok"
        self.repo_ok.mkdir()
        git(self.repo_ok, "init", "-q", "-b", "master")
        (self.repo_ok / "a.txt").write_text("a\n", encoding="utf-8")
        self.sha_ok = commit_all(self.repo_ok, "T1 ok")
        self.repo_unrelated = self.root / "repo_unrelated"
        self.repo_unrelated.mkdir()
        git(self.repo_unrelated, "init", "-q", "-b", "master")
        (self.repo_unrelated / "b.txt").write_text("b\n", encoding="utf-8")
        self.sha_unrelated = commit_all(self.repo_unrelated, "T1 unrelated")

    def _start(self, agent: str, cwd: Path, seconds_ago: float = 0) -> None:
        with (self.crew / "agent-log.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": iso(seconds_ago), "action": "start",
                                 "agent": agent, "cwd": str(cwd)}) + "\n")

    def test_filters_by_agent(self):
        self._start("agent-a", self.repo_ok)
        self._start("agent-b", self.repo_unrelated)
        got = receipt_gate._agent_log_cwds(self.crew, "agent-b")
        self.assertEqual([self.repo_unrelated], got)

    def test_unrelated_project_commit_not_accepted(self):
        self._start("agent-a", self.repo_ok)
        self._start("other", self.repo_unrelated)
        repos = receipt_gate._commit_repos(self.root, self.crew, {},
                                           agent="agent-a")
        ok, _why, _src = receipt_gate._check_commit(
            self.root, self.sha_unrelated, "T1", repos)
        self.assertFalse(ok)
        ok_ok, why_ok, _src = receipt_gate._check_commit(
            self.root, self.sha_ok, "T1", repos)
        self.assertTrue(ok_ok, why_ok)

    def test_start_limit(self):
        for index in range(60):
            cwd = self.root / f"d{index}"
            cwd.mkdir(exist_ok=True)
            self._start("agent-a", cwd, seconds_ago=60 - index)
        got = receipt_gate._agent_log_cwds(self.crew, "agent-a")
        self.assertLessEqual(len(got), receipt_gate.AGENT_LOG_START_LIMIT)
        self.assertIn(self.root / "d59", got)
        self.assertNotIn(self.root / "d0", got)


class ReviewCommitWiringTest(unittest.TestCase):
    """P2-2：review_commit 进角色动作清单与字段说明。"""

    def test_reviewer_templates_require_review_commit(self):
        for stack in ("qoder", "opencode", "claude"):
            text = template_loader.read_template(
                f"templates/agents/_shared/reviewer.body.md", SKILL_ROOT)
            actions = text.split("## 动作清单", 1)[1]
            with self.subTest(stack=stack):
                self.assertIn("--review-commit", actions)

    def test_receipts_marks_review_commit_required(self):
        text = (SKILL_ROOT / "references/receipts.md").read_text(encoding="utf-8")
        line = next((row for row in text.splitlines()
                     if "review_commit" in row), "")
        self.assertIn("必填", line)


if __name__ == "__main__":
    unittest.main()
