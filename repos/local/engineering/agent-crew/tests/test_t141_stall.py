#!/usr/bin/env python3
"""T141 工位接单后停滞：角色/派单模板 + guard 限次重投回归。

- 角色/派单模板：工单要素明确则直接实施、不等待二次确认（五类 worker 角色
  × claude/qoder 共享正文 + opencode 内联模板；dispatch 首注入 prompt；
  工单模板）。
- guard 停滞检测：done + 本任务无回执 + completion_seq 连续 ≥180s 未变
  → 自动重投「继续执行」最多 2 次，仍未响应 notify 升级一次，不无限重投；
  有回执 / 新输出 / working / 编排角色 / 有排队派单不介入。
- T143：首注入后第一条回执＝首报，只认 commit/非证据 changed_files（报告类
  evidence 不在首报生效）；首报之后的回执按收紧判据（status=done + commit/
  非证据 changed_files，报告类 evidence 须落在项目 docs//.planning/ 且存在）；
  无标记旧派单沿用证据优先；最近回执 blocked/captain 不催。
- T145：任务级标记（dispatch 直投带 task 记 focus=task-inject，flush 重投不记）
  作为窗口起点，复用工位的新任务首条回执同样按首报排除；仅当与窗口首报
  内容一致（同 task/summary/evidence）时才按重复投递排除，report-kind 完工
  回执即使 summary 含「首报」也按交付（P2-2）。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

from t141_t104_helpers import SKILL_ROOT, GuardBase, iso
from template_loader import read_template

from crew_cli import dispatch as d  # noqa: E402  # 依赖 helper 先把 scripts 目录加入 sys.path


class StallWatchTest(GuardBase):
    NAME = "crew-fix-x"

    def setUp(self):
        super().setUp()
        self.start = self.now[0]

    def scan(self, guard, registry, agent):
        guard._scan_stalled_workers([agent], registry, self.now[0])

    def audit_rows(self, action: str | None = None) -> list[dict]:
        path = self.crew / "agent-log.jsonl"
        rows = [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line]
        return [row for row in rows
                if str(row.get("action") or "").startswith("stall-")
                and (action is None or row.get("action") == action)]

    def test_stall_reinjects_twice_then_escalates_once(self):
        self.write_start(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        guard = self.make_guard()
        agent = self.agent(self.NAME)

        self.scan(guard, registry, agent)          # 观察起点
        self.now[0] = self.start + 120
        self.scan(guard, registry, agent)
        self.assertEqual(self.prompts, [], "未满阈值不得重投")

        self.now[0] = self.start + 190
        self.scan(guard, registry, agent)
        self.assertEqual(len(self.prompts), 1, "停滞满阈值重投一次")
        self.assertEqual(self.prompts[0][0], self.NAME)
        self.assertIn("继续执行", self.prompts[0][1])

        self.now[0] = self.start + 250
        self.scan(guard, registry, agent)
        self.assertEqual(len(self.prompts), 1, "重投间隔未到不重复")

        self.now[0] = self.start + 380
        self.scan(guard, registry, agent)
        self.assertEqual(len(self.prompts), 2, "第二次重投")

        self.now[0] = self.start + 570
        self.scan(guard, registry, agent)
        self.assertEqual(len(self.prompts), 2, "最多 2 次，不无限重投")
        self.assertEqual(len(self.notifies), 1, "仍未响应升级通知一次")
        self.assertIn("停滞", self.notifies[0][0])

        self.now[0] = self.start + 900
        self.scan(guard, registry, agent)
        self.assertEqual(len(self.notifies), 1, "升级后不反复通知")
        self.assertEqual(len(self.audit_rows("stall-detect")), 1)
        self.assertEqual(len(self.audit_rows("stall-inject")), 2)
        self.assertEqual(len(self.audit_rows("stall-escalate")), 1)

    def write_prompt(self, name: str, ts: float, *,
                     queued_flush: bool = False, task: str = "T141") -> None:
        row = {"ts": iso(ts), "action": "prompt", "agent": name,
               "role": "builder", "runtime": "claude", "task": task,
               "result": "ok"}
        if queued_flush:
            row["queuedFlush"] = True
        with open(self.crew / "agent-log.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def write_task_inject(self, name: str, ts: float, task: str) -> None:
        """dispatch 任务级派单标记（T145：focus=task-inject/kind=task-dispatch）。"""
        row = {"ts": iso(ts), "action": "task-marker", "agent": name,
               "role": "builder", "runtime": "claude",
               "delivery": "task-marker", "focus": "task-inject",
               "kind": "task-dispatch", "task": task, "result": "ok"}
        with open(self.crew / "agent-log.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def write_compact_prompt(self, name: str, ts: float) -> None:
        """T332：/compact 投递行（compact=1；不是新任务起点）。"""
        row = {"ts": iso(ts), "action": "prompt", "agent": name,
               "role": "reviewer", "runtime": "claude", "task": None,
               "result": "ok", "compact": 1, "source": "prompt"}
        with open(self.crew / "agent-log.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def deliver_flush(self, task: str = "T145") -> None:
        """走真实 dispatch._prompt_deliver(queued_flush=True) 落投递行。

        P2-1（评审第 2 轮）：flush 用例必须经过生产投递路径，验证其不落
        task-marker；手写 prompt 行无法钉住该修复。
        """
        args = Namespace(agent=self.NAME, json=True, task=task)
        info = {"role": "builder", "runtime": "claude"}
        stamp = iso(self.start + 25)
        with mock.patch.object(d, "run_herdr"), \
                mock.patch.object(d, "crew_dir", lambda _root: self.crew), \
                mock.patch.object(d, "utc_now", lambda: stamp):
            d._prompt_deliver(args, info, "ctx 10%", True, self.root,
                              "复核工单正文", task=task, queued_flush=True)

    def log_rows(self) -> list[dict]:
        path = self.crew / "agent-log.jsonl"
        return [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line]

    def write_enqueue(self, name: str, ts: float, task: str = "T143") -> None:
        """首报窗口入队行（result=queued/source=enqueue，不是实际投递）。"""
        row = {"ts": iso(ts), "action": "prompt", "agent": name,
               "role": "builder", "runtime": "claude", "delivery": "queued",
               "focus": "deferred-first-report", "task": task,
               "source": "enqueue", "result": "queued"}
        with open(self.crew / "agent-log.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def write_first_inject(self, name: str, ts: float,
                           kind: str | None = "first-report") -> None:
        """dispatch 首注入行（T143：focus=first-inject，2.2.4x 起带 kind）。"""
        row = {"ts": iso(ts), "action": "prompt", "agent": name,
               "role": "builder", "runtime": "claude",
               "delivery": "composed-agent", "focus": "first-inject",
               "task": None, "result": "ok"}
        if kind:
            row["kind"] = kind
        with open(self.crew / "agent-log.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def test_queued_redelivery_does_not_advance_task_start(self):
        """T141 残余：01:07 已完成回执 + 01:09 队列重投，不得把起点推到 01:09。"""
        self.write_start(self.NAME, self.start)
        self.write_receipt(self.NAME, self.start + 120,
                           changed_files=["scripts/x.py"])
        self.write_prompt(self.NAME, self.start + 150, queued_flush=True)
        registry = self.write_registry(self.NAME)
        guard = self.make_guard()
        self.assertEqual(self.start,
                         guard._worker_task_starts({self.NAME})[self.NAME],
                         "队列重投行不构成新任务起点")
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(self.prompts, [], "重投不得让已完成工单被误判停滞")

    def test_normal_prompt_still_advances_task_start(self):
        """对照：普通派单行仍推进起点（只豁免 queuedFlush）。"""
        self.write_start(self.NAME, self.start)
        self.write_receipt(self.NAME, self.start + 120,
                           changed_files=["scripts/x.py"])
        self.write_prompt(self.NAME, self.start + 150)
        registry = self.write_registry(self.NAME)
        guard = self.make_guard()
        self.assertEqual(self.start + 150,
                         guard._worker_task_starts({self.NAME})[self.NAME])
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertGreaterEqual(len(self.prompts), 1,
                                "新派单后无回执应继续催办")

    def test_receipt_suppresses_stall_reinject(self):
        self.write_start(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        self.write_receipt(self.NAME, self.start + 60, summary="完成",
                           changed_files=["scripts/x.py"],
                           evidence=["commit:abc1234"])
        guard = self.make_guard()
        agent = self.agent(self.NAME)

        for offset in (0, 120, 190, 380, 570):
            self.now[0] = self.start + offset
            self.scan(guard, registry, agent)
        self.assertEqual(self.prompts, [], "正常 done 有工作回执不重投")
        self.assertEqual(self.notifies, [])

    def test_first_report_does_not_suppress_stall(self):
        # P2-1：首报/就位类回执不是交付，首报后停摆仍要催。
        self.write_start(self.NAME, self.start)
        self.write_first_inject(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        self.write_receipt(self.NAME, self.start + 60, task="T141 首报",
                           summary="首报：已读完角色与工单", kind="ops")
        guard = self.make_guard()
        self.scan(guard, registry, self.agent(self.NAME))
        self.now[0] = self.start + 190
        self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(len(self.prompts), 1, "首报后停摆仍催办")

    def test_work_receipt_with_keyword_still_suppresses(self):
        # r3 P1-1：交付证据优先，摘要含「交接/就位」不得误判为首报。
        self.write_start(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        self.write_receipt(self.NAME, self.start + 60,
                           summary="交接完成，改动见 commit",
                           changed_files=["scripts/x.py"])
        guard = self.make_guard()
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(self.prompts, [], "有交付证据即工作回执，不催")

    def test_bare_done_without_evidence_still_nudged(self):
        # 无交付证据的 done 回执（含关键词或无关键词）保守不计工作回执。
        self.write_start(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        self.write_receipt(self.NAME, self.start + 60, summary="做完但没写证据",
                           task="T141")
        guard = self.make_guard()
        self.scan(guard, registry, self.agent(self.NAME))
        self.now[0] = self.start + 190
        self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(len(self.prompts), 1, "无证据回执不抑制催办")

    def _write_file(self, ref: str) -> None:
        path = self.root / ref
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("report\n", encoding="utf-8")

    def _run_first_report_case(self, kind: str) -> None:
        """P1-1 a：真实首报形态（kind=ops/review/audit，evidence 指向存在的
        首报文件、项目根内）→ 首注入后第一条回执只认 commit/非证据改动 → 催。"""
        self.write_start(self.NAME, self.start)
        self.write_first_inject(self.NAME, self.start)
        report = ".planning/portfolio/evidence/20261130-first-report.md"
        self._write_file(report)
        registry = self.write_registry(self.NAME)
        self.write_receipt(
            self.NAME, self.start + 60, rid="r-first", task="T143 首报",
            kind=kind, summary="首报：已读完角色与工单",
            changed_files=[report], evidence=[report])
        guard = self.make_guard()
        self.scan(guard, registry, self.agent(self.NAME))
        self.now[0] = self.start + 190
        self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(len(self.prompts), 1,
                         f"{kind} 首报带存在证据仍不算交付，停摆要催")

    def test_ops_first_report_with_existing_evidence_still_nudged(self):
        self._run_first_report_case("ops")

    def test_review_first_report_with_existing_evidence_still_nudged(self):
        self._run_first_report_case("review")

    def test_audit_first_report_with_existing_evidence_still_nudged(self):
        self._run_first_report_case("audit")

    def test_completion_receipt_before_first_delivery_suppresses(self):
        """P1-1：完工回执早于首条实际投递（queuedFlush），不得当首报丢弃。"""
        self.write_start(self.NAME, self.start)
        self.write_first_inject(self.NAME, self.start)
        self.write_enqueue(self.NAME, self.start + 10)
        registry = self.write_registry(self.NAME)
        self.write_receipt(self.NAME, self.start + 60, summary="完成",
                           commit="a4409ab")
        self.write_prompt(self.NAME, self.start + 120, queued_flush=True)
        guard = self.make_guard()
        for offset in (0, 190, 380, 570):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(self.prompts, [], "完工回执不得被投递窗口丢弃")
        self.assertEqual(self.notifies, [])

    def test_completion_without_any_delivery_suppresses(self):
        """P1-1：无实际投递但已完工，照样不算停滞。"""
        self.write_start(self.NAME, self.start)
        self.write_first_inject(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        self.write_receipt(self.NAME, self.start + 60, summary="完成",
                           changed_files=["scripts/x.py"])
        guard = self.make_guard()
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(self.prompts, [], "无投递的完工回执不催")

    def test_multiple_first_injects_do_not_discard_completion(self):
        """P1-1：多次首注入/重投（重启）后完工回执照样计交付。"""
        self.write_start(self.NAME, self.start)
        self.write_first_inject(self.NAME, self.start)
        self.write_first_inject(self.NAME, self.start + 30)
        registry = self.write_registry(self.NAME)
        self.write_receipt(self.NAME, self.start + 60, summary="完成",
                           commit="a4409ab")
        guard = self.make_guard()
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(self.prompts, [], "重投不得丢弃完工回执")

    def _write_first_report(self, ts: float, *, kind: str = "ops",
                            report: str | None = None) -> None:
        """首注入后的第一条回执（首报）：可带存在的首报证据，仍不算交付。"""
        kw = {"evidence": [report]} if report else {}
        self.write_receipt(self.NAME, ts, rid="r-first", task="T143 首报",
                           kind=kind, summary="首报：已读完角色与工单", **kw)

    def _run_report_case(self, kind: str, evidence: list[str]) -> None:
        """P1-1 c：首报之后以报告为唯一交付 → 算交付、不催。"""
        self.write_start(self.NAME, self.start)
        self.write_first_inject(self.NAME, self.start)
        self.write_prompt(self.NAME, self.start + 30, queued_flush=True)
        registry = self.write_registry(self.NAME)
        first_report = ".planning/portfolio/evidence/20261130-first-report.md"
        self._write_file(first_report)
        self._write_first_report(self.start + 40, report=first_report)
        self.write_receipt(self.NAME, self.start + 60, rid="r-report",
                           summary="报告完成", kind=kind, evidence=evidence)
        guard = self.make_guard()
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(self.prompts, [], f"{kind} 首报后报告交付算交付")

    def test_audit_kind_existing_evidence_suppresses(self):
        """T143/P2-1：首报后报告类回执 evidence 指向存在文件时算交付。"""
        self._write_file("docs/evidence/t143/20261130-verify.md")
        self._run_report_case("audit",
                              ["docs/evidence/t143/20261130-verify.md"])

    def test_ops_kind_existing_evidence_suppresses(self):
        """T143/P2-1：首报后 ops 以报告为唯一交付时同样计交付。"""
        self._write_file(".planning/portfolio/evidence/20261130-ops.md")
        self._run_report_case(
            "ops", ["report:.planning/portfolio/evidence/20261130-ops.md "
                    "（9 行 / 933 字节）"])

    def _run_bad_evidence_case(self, kind: str, evidence: list[str],
                               extra_ref: str | None = None) -> None:
        """首报后报告 evidence 不合格（常量/不存在/越界）→ 仍催。"""
        self.write_start(self.NAME, self.start)
        self.write_first_inject(self.NAME, self.start)
        self.write_prompt(self.NAME, self.start + 30, queued_flush=True)
        registry = self.write_registry(self.NAME)
        if extra_ref:
            self._write_file(extra_ref)
        self._write_first_report(self.start + 40)
        self.write_receipt(self.NAME, self.start + 60, rid="r-report",
                           summary="报告", kind=kind, evidence=evidence)
        guard = self.make_guard()
        self.scan(guard, registry, self.agent(self.NAME))
        self.now[0] = self.start + 190
        self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(len(self.prompts), 1, f"{kind} 不合格证据仍要催")

    def test_audit_kind_constant_evidence_still_nudged(self):
        """T143/P2-1：常量串 evidence 不算报告交付。"""
        self._run_bad_evidence_case("audit", ["unit"])

    def test_ops_kind_missing_evidence_still_nudged(self):
        """T143/P2-1：不存在的 evidence 路径不算报告交付。"""
        self._run_bad_evidence_case("ops", ["docs/evidence/missing.md"])

    def test_report_evidence_outside_allowed_dirs_nudged(self):
        """T143/P2-1：存在但落在 docs//.planning/ 之外的路径不算交付。"""
        self._run_bad_evidence_case("audit", ["assets/report.md"],
                                    extra_ref="assets/report.md")

    def test_report_evidence_traversal_rejected(self):
        """T143/P2-1：穿越回项目根（禁越出允许目录）不算交付。"""
        self._run_bad_evidence_case("audit", ["docs/../secret.md"],
                                    extra_ref="secret.md")

    def test_report_kind_evidence_in_worker_cwd_suppresses(self):
        """T143/P2-1：工位 cwd 内 docs/ 报告也计交付（P2-3 夹具自建）。"""
        self.write_start(self.NAME, self.start)
        self.write_first_inject(self.NAME, self.start)
        self.write_prompt(self.NAME, self.start + 30, queued_flush=True)
        registry = self.write_registry(self.NAME)
        self._write_first_report(self.start + 40)
        # cwd 用非 /tmp 临时目录（is_probe_agent 跳过 /tmp 探针路径），
        # 报告文件在夹具内自建，不依赖仓库内既有证据（P2-3 自足）。
        cwd_tmp = tempfile.TemporaryDirectory(prefix="t143-cwd-", dir="/var/tmp")
        self.addCleanup(cwd_tmp.cleanup)
        cwd = Path(cwd_tmp.name)
        report = cwd / "docs" / "evidence" / "t141" / "report.md"
        report.parent.mkdir(parents=True)
        report.write_text("# 报告\n", encoding="utf-8")
        self.write_receipt(
            self.NAME, self.start + 60, rid="r-report", summary="报告完成",
            kind="audit", evidence=["docs/evidence/t141/report.md"])
        guard = self.make_guard()
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME, cwd=str(cwd)))
        self.assertEqual(self.prompts, [], "工位 cwd docs/ 内报告证据算交付")

    def test_commit_only_receipt_after_delivery_suppresses(self):
        """T143：commit 是最小工作回执门槛（不需 changed_files）。"""
        self.write_start(self.NAME, self.start)
        self.write_first_inject(self.NAME, self.start)
        self.write_prompt(self.NAME, self.start + 30, queued_flush=True)
        registry = self.write_registry(self.NAME)
        self.write_receipt(self.NAME, self.start + 60, summary="完成",
                           commit="abc1234")
        guard = self.make_guard()
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(self.prompts, [], "有 commit 即工作回执，不催")

    def test_legacy_receipt_without_marker_keeps_evidence_priority(self):
        """T143 兼容：无首注入标记（旧派单/非 claude 栈）沿用证据优先，不误催。"""
        self.write_start(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        self.write_receipt(
            self.NAME, self.start + 60, summary="完成",
            changed_files=[".planning/portfolio/evidence/x-report.md"],
            evidence=[".planning/portfolio/evidence/x-report.md"])
        guard = self.make_guard()
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(self.prompts, [], "旧回执证据优先，不误催已完成")

    def test_reused_worker_new_task_first_report_not_delivery(self):
        """T145：复用工位（不重新 start）新任务首条 report-kind 回执不算交付。"""
        self.write_start(self.NAME, self.start)
        self.write_first_inject(self.NAME, self.start)
        self.write_receipt(self.NAME, self.start + 20, rid="r-old",
                           task="T140", summary="完成", commit="abc1234")
        # 同名工位不重新 start，直接派新任务：只有任务级标记，无新首注入。
        self.write_prompt(self.NAME, self.start + 100, task="T145")
        self.write_task_inject(self.NAME, self.start + 100, "T145")
        report = ".planning/portfolio/evidence/20261201-first-report.md"
        self._write_file(report)
        self.write_receipt(
            self.NAME, self.start + 130, rid="r-first-new", task="T145",
            kind="ops", summary="首报：已收工单，开始执行",
            evidence=[report])
        registry = self.write_registry(self.NAME)
        guard = self.make_guard()
        self.scan(guard, registry, self.agent(self.NAME))
        self.now[0] = self.start + 190
        self.scan(guard, registry, self.agent(self.NAME))
        self.assertGreaterEqual(
            len(self.prompts), 1, "复用工位新任务首报带证据仍不算交付，停摆要催")

    def test_task_marked_first_review_completion_counts_as_work(self):
        """T172/FB-109：任务标记后首条 review 完工回执算工作回执，不 stall。"""
        self.write_start(self.NAME, self.start)
        self.write_first_inject(self.NAME, self.start)
        self.write_prompt(self.NAME, self.start + 100, task="T172")
        self.write_task_inject(self.NAME, self.start + 100, "T172")
        report = ".planning/portfolio/evidence/20261204-t172-review.md"
        self._write_file(report)
        self.write_receipt(
            self.NAME, self.start + 130, rid="r-review", task="T172",
            kind="review", summary="评审完成：PASS", completion="complete",
            review_commit="ad3667d",
            changed_files=[report], evidence=[f"report:{report}"])
        registry = self.write_registry(self.NAME, role="reviewer")
        guard = self.make_guard()
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(
            self.prompts, [],
            "任务标记后首条 review 完工回执应算工作回执，不得误判 stall")

    def _scan_task_marked(self, registry):
        guard = self.make_guard()
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        return guard

    def test_task_marked_first_review_without_commit_still_nudged(self):
        """T172 反例：review 首报有 completion 但无 review_commit/commit → 仍催。"""
        self.write_start(self.NAME, self.start)
        self.write_first_inject(self.NAME, self.start)
        self.write_prompt(self.NAME, self.start + 100, task="T172")
        self.write_task_inject(self.NAME, self.start + 100, "T172")
        report = ".planning/portfolio/evidence/20261204-t172-review.md"
        self._write_file(report)
        self.write_receipt(
            self.NAME, self.start + 130, rid="r-review-nocommit", task="T172",
            kind="review", summary="评审开始：已就位", completion="complete",
            changed_files=[report], evidence=[f"report:{report}"])
        registry = self.write_registry(self.NAME, role="reviewer")
        self._scan_task_marked(registry)
        self.assertGreaterEqual(
            len(self.prompts), 1,
            "无固定评审 commit 的 review 首报仍按首报，停摆要催")

    def test_task_marked_first_ops_with_completion_still_nudged(self):
        """T172 反例：ops smoke 首报 + evidence + completion → 仍按首报催（T143）。"""
        self.write_start(self.NAME, self.start)
        self.write_first_inject(self.NAME, self.start)
        self.write_prompt(self.NAME, self.start + 100, task="T172")
        self.write_task_inject(self.NAME, self.start + 100, "T172")
        report = ".planning/portfolio/evidence/20261204-t172-smoke.md"
        self._write_file(report)
        self.write_receipt(
            self.NAME, self.start + 130, rid="r-ops", task="T172",
            kind="ops", summary="冒烟就位", completion="complete",
            changed_files=[report], evidence=[f"report:{report}"])
        registry = self.write_registry(self.NAME)
        self._scan_task_marked(registry)
        self.assertGreaterEqual(
            len(self.prompts), 1, "ops 首报即使带 evidence + completion 仍要催")

    def test_task_marked_first_review_missing_report_brief_evidence(self):
        """T172/P2：报告文件缺失但 brief evidence 存在 → 按工作回执（当前语义）。"""
        self.write_start(self.NAME, self.start)
        self.write_first_inject(self.NAME, self.start)
        self.write_prompt(self.NAME, self.start + 100, task="T172")
        self.write_task_inject(self.NAME, self.start + 100, "T172")
        report = ".planning/portfolio/evidence/20261204-t172-missing.md"
        brief = ".planning/portfolio/evidence/20261204-t172-brief.md"
        self._write_file(brief)
        self.write_receipt(
            self.NAME, self.start + 130, rid="r-brieffallback", task="T172",
            kind="review", summary="评审完成：PASS", completion="complete",
            review_commit="ad3667d",
            changed_files=[report],
            evidence=[f"report:{report}", brief])
        registry = self.write_registry(self.NAME, role="reviewer")
        self._scan_task_marked(registry)
        self.assertEqual(
            self.prompts, [],
            "报告缺失但 brief evidence 存在时 _is_work_receipt 认交付，不催")

    def test_duplicate_first_report_within_task_not_delivery(self):
        """T145：同一任务内重复投递的首报同样不计交付。"""
        self.write_start(self.NAME, self.start)
        self.write_first_inject(self.NAME, self.start)
        self.write_prompt(self.NAME, self.start + 30, task="T145")
        self.write_task_inject(self.NAME, self.start + 30, "T145")
        report = ".planning/portfolio/evidence/20261201-first-report.md"
        self._write_file(report)
        self.write_receipt(self.NAME, self.start + 50, rid="r-first",
                           task="T145", kind="ops",
                           summary="首报：已收工单", evidence=[report])
        self.write_receipt(self.NAME, self.start + 70, rid="r-first-dup",
                           task="T145", kind="ops",
                           summary="首报：已收工单", evidence=[report])
        registry = self.write_registry(self.NAME)
        guard = self.make_guard()
        self.scan(guard, registry, self.agent(self.NAME))
        self.now[0] = self.start + 190
        self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(len(self.prompts), 1, "重复首报不算交付，停摆要催")

    def test_post_first_report_completion_not_mistaken(self):
        """T145：首报之后的正常报告类完工回执仍计交付（不误伤）。"""
        self.write_start(self.NAME, self.start)
        self.write_first_inject(self.NAME, self.start)
        self.write_prompt(self.NAME, self.start + 30, task="T145")
        self.write_task_inject(self.NAME, self.start + 30, "T145")
        report = ".planning/portfolio/evidence/20261201-review.md"
        self._write_file(report)
        self.write_receipt(self.NAME, self.start + 50, rid="r-first",
                           task="T145", kind="ops",
                           summary="首报：已收工单", evidence=[report])
        self.write_receipt(self.NAME, self.start + 70, rid="r-report",
                           task="T145", kind="review",
                           summary="复核完成：PASS", evidence=[report])
        registry = self.write_registry(self.NAME)
        guard = self.make_guard()
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(self.prompts, [], "正常完工回执不得被当成首报")

    def test_report_completion_with_first_report_text_counts(self):
        """P2-2：report-kind 完工回执即使 summary 含「首报」也计交付（0 催）。"""
        self.write_start(self.NAME, self.start)
        self.write_first_inject(self.NAME, self.start)
        self.write_prompt(self.NAME, self.start + 30, task="T145")
        self.write_task_inject(self.NAME, self.start + 30, "T145")
        report = ".planning/portfolio/evidence/20261201-review.md"
        self._write_file(report)
        self.write_receipt(self.NAME, self.start + 50, rid="r-first",
                           task="T145", kind="ops",
                           summary="首报：已收工单", evidence=[report])
        self.write_receipt(self.NAME, self.start + 70, rid="r-report",
                           task="T145", kind="review",
                           summary="首报：复核完成 PASS", evidence=[report])
        registry = self.write_registry(self.NAME)
        guard = self.make_guard()
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(self.prompts, [],
                         "report-kind 完工回执不得因含「首报」字样被误排除")

    def test_task_first_receipt_with_commit_counts(self):
        """T145：任务窗口首条回执带 commit 即交付，不误催。"""
        self.write_start(self.NAME, self.start)
        self.write_first_inject(self.NAME, self.start)
        self.write_prompt(self.NAME, self.start + 30, task="T145")
        self.write_task_inject(self.NAME, self.start + 30, "T145")
        self.write_receipt(self.NAME, self.start + 50, rid="r-done",
                           task="T145", summary="完成", commit="abc1234")
        registry = self.write_registry(self.NAME)
        guard = self.make_guard()
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(self.prompts, [], "任务窗口首条带 commit 仍算交付")

    def test_flush_redelivery_completion_report_counts(self):
        """P1-1：入队→首报→真实 dispatch flush 重投→完工报告回执仍计交付。

        P2-1（评审第 2 轮）：走 `dispatch._prompt_deliver(queued_flush=True)`
        落行并断言不产生 task-marker——手写 prompt 行钉不住该修复。
        """
        self.write_start(self.NAME, self.start)
        self.write_first_inject(self.NAME, self.start)
        self.write_enqueue(self.NAME, self.start + 10, task="T145")
        self.deliver_flush("T145")
        self.assertFalse([row for row in self.log_rows()
                          if row.get("focus") == "task-inject"],
                         "flush 重投不得落 task-marker")
        report = ".planning/portfolio/evidence/20261201-first-report.md"
        self._write_file(report)
        self.write_receipt(self.NAME, self.start + 20, rid="r-first",
                           task="T145", kind="ops",
                           summary="首报：已收工单", evidence=[report])
        self.write_receipt(self.NAME, self.start + 40, rid="r-done",
                           task="T145", kind="review",
                           summary="复核完成：PASS", evidence=[report])
        registry = self.write_registry(self.NAME)
        guard = self.make_guard()
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(self.prompts, [], "flush 重投后完工报告回执应计交付")

    def test_flush_marker_does_not_shift_first_report_window(self):
        """P1-1：修复前落盘/合成在 flush 同刻的 task-marker 不得推后首报窗口。"""
        self.write_start(self.NAME, self.start)
        self.write_first_inject(self.NAME, self.start)
        self.write_enqueue(self.NAME, self.start + 10, task="T145")
        self.write_prompt(self.NAME, self.start + 25, queued_flush=True,
                          task="T145")
        self.write_task_inject(self.NAME, self.start + 25, "T145")
        report = ".planning/portfolio/evidence/20261201-first-report.md"
        self._write_file(report)
        self.write_receipt(self.NAME, self.start + 20, rid="r-first",
                           task="T145", kind="ops",
                           summary="首报：已收工单", evidence=[report])
        self.write_receipt(self.NAME, self.start + 40, rid="r-done",
                           task="T145", kind="review",
                           summary="复核完成：PASS", evidence=[report])
        registry = self.write_registry(self.NAME)
        guard = self.make_guard()
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(self.prompts, [], "flush 同刻 marker 不得把完工回执当首报")

    def test_first_report_attribution_ignores_old_task_receipt(self):
        """P2-2：有任务级标记时首报候选须属于当前 task，旧任务回执不得占位。

        P2-1（评审第 2 轮）：首报用中性文本，避免被重复首报启发式兜住而
        钉不住归属修复；并直接断言状态。
        """
        self.write_start(self.NAME, self.start)
        self.write_first_inject(self.NAME, self.start)
        self.write_prompt(self.NAME, self.start + 30, task="T145")
        self.write_task_inject(self.NAME, self.start + 30, "T145")
        report = ".planning/portfolio/evidence/20261201-first-report.md"
        self._write_file(report)
        # 旧任务 T140 的 done 回执（无 commit/非证据改动，本就不算交付）
        self.write_receipt(self.NAME, self.start + 40, rid="r-old",
                           task="T140", kind="work", summary="状态更新",
                           evidence=[report])
        # 新任务 T145 首报：中性文本，按首报位排除（非被旧回执占位后误计交付）
        self.write_receipt(self.NAME, self.start + 50, rid="r-first",
                           task="T145", kind="ops",
                           summary="工单已收，开始复核", evidence=[report])
        guard = self.make_guard()
        self.assertEqual(
            (False, False), guard._worker_receipt_state(self.NAME,
                                                        self.start + 30),
            "旧任务回执不得占据新任务首报位")
        registry = self.write_registry(self.NAME)
        self.scan(guard, registry, self.agent(self.NAME))
        self.now[0] = self.start + 190
        self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(len(self.prompts), 1, "旧任务回执不得占据新任务首报位")

    def test_task_match_boundary(self):
        """T145：task 归属按分隔边界匹配，T1 不得误配 T145。"""
        guard = self.make_guard()
        self.assertTrue(guard._receipt_task_matches("T145 首报", "T145"))
        self.assertTrue(guard._receipt_task_matches("T145-review", "T145"))
        self.assertFalse(guard._receipt_task_matches("T1450", "T145"))
        self.assertFalse(guard._receipt_task_matches("T14", "T145"))

    def test_blocked_receipt_skips_stall_nudges(self):
        """P2-3：最近回执 blocked 的工位不再收「继续执行/停滞升级」。"""
        self.write_start(self.NAME, self.start)
        self.write_first_inject(self.NAME, self.start)
        self.write_prompt(self.NAME, self.start + 30, queued_flush=True)
        registry = self.write_registry(self.NAME)
        self.write_receipt(self.NAME, self.start + 60, summary="卡住",
                           status="blocked", changed_files=["scripts/x.py"])
        guard = self.make_guard()
        for offset in (0, 190, 380, 570):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(self.prompts, [], "blocked 工位不催")
        self.assertEqual(self.notifies, [])

    def test_captain_receipt_skips_stall_nudges(self):
        """P2-3：最近回执 captain（待决策）的工位同样不催。"""
        self.write_start(self.NAME, self.start)
        self.write_first_inject(self.NAME, self.start)
        self.write_prompt(self.NAME, self.start + 30, queued_flush=True)
        registry = self.write_registry(self.NAME)
        self.write_receipt(self.NAME, self.start + 60, summary="待决策",
                           status="captain")
        guard = self.make_guard()
        for offset in (0, 190, 380, 570):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(self.prompts, [], "captain 工位不催")

    def test_trusted_content_defers_without_consuming_retry(self):
        # T228：聚焦只审计；输入区可信草稿才延后，不注入、不耗重试。
        self.write_start(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        self.panes = [{"pane_id": "wQ:p1", "focused": True}]
        guard = self.make_guard()
        guard.prompt_box_state = lambda _target: {
            "verdict": "content", "reason": "preview_non_empty",
            "samples": 1, "evidence": {}}
        self.scan(guard, registry, self.agent(self.NAME))
        for offset in (190, 250, 320):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(self.prompts, [], "输入区可信草稿时不得注入")
        skips = self.audit_rows("stall-skip")
        self.assertEqual(len(skips), 1, "同一 defer 原因只审计一次")
        self.assertIn("可信草稿", skips[0]["reason"])

        # T228：聚焦不再挡；输入区为空即重投，并从 1/2 开始。
        guard.prompt_box_state = lambda _target: {
            "verdict": "empty", "reason": "empty_input",
            "samples": 1, "evidence": {}}
        self.now[0] = self.start + 400
        self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(len(self.prompts), 1, "聚焦但输入区空应立即重投")
        self.assertEqual(self.audit_rows("stall-inject")[0]["retry"], 1,
                         "defer 期间不得消耗重试次数")
        self.now[0] = self.start + 600
        self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(len(self.prompts), 2)

    def test_pending_approval_defers_stall_reinject(self):
        self.write_start(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        self.stuck = [{"agent": self.NAME, "call_id": "c1"}]
        guard = self.make_guard()
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(self.prompts, [], "审批未闭合不得注入")
        skips = self.audit_rows("stall-skip")
        self.assertTrue(skips and "审批" in skips[0]["reason"])

    def test_output_change_resets_window(self):
        self.write_start(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        guard = self.make_guard()

        self.now[0] = self.start
        self.scan(guard, registry, self.agent(self.NAME, seq=10))  # 观察起点
        self.now[0] = self.start + 190
        self.scan(guard, registry, self.agent(self.NAME, seq=10))
        self.assertEqual(len(self.prompts), 1)
        # 重投后产生新输出：completion_seq 变化 → 重新计时，不继续催
        self.now[0] = self.start + 200
        self.scan(guard, registry, self.agent(self.NAME, seq=11))
        self.now[0] = self.start + 300
        self.scan(guard, registry, self.agent(self.NAME, seq=11))
        self.assertEqual(len(self.prompts), 1, "新输出后重新计时")

    def test_working_and_missing_seq_not_reinjected(self):
        self.write_start(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        guard = self.make_guard()
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME, status="working"))
            self.scan(guard, registry, self.agent(self.NAME, seq=None))
        self.assertEqual(self.prompts, [])

    def test_orchestration_roles_excluded(self):
        self.write_start("crew-helm-x", self.start)
        registry = self.write_registry("crew-helm-x", role="helm")
        guard = self.make_guard()
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent("crew-helm-x"))
        self.assertEqual(self.prompts, [])

    def test_queued_prompt_agent_not_reinjected(self):
        self.write_start(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        queue = self.crew / "prompt-queue"
        queue.mkdir()
        (queue / f"{self.NAME}.json").write_text("{}", encoding="utf-8")
        guard = self.make_guard()
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, self.agent(self.NAME))
        self.assertEqual(self.prompts, [], "有排队派单交给 flush，不催执行")

    def test_run_once_injects_stall_reminder(self):
        self.write_fixture([])
        self.write_start(self.NAME, self.start)
        self.write_registry(self.NAME)
        self.agents = [self.agent(self.NAME)]
        guard = self.make_guard()
        self.now[0] = self.start
        guard.run_once()
        self.now[0] = self.start + 190
        guard.run_once()
        self.assertTrue(any(name == self.NAME and "继续执行" in message
                            for name, message in self.prompts))

    def test_compact_prompt_does_not_shift_start_or_stall_completed(self):
        """T332：/compact 不推进任务起点，已完成回执工位不得被 stall 重投。"""
        self.write_start(self.NAME, self.start)
        self.write_prompt(self.NAME, self.start)
        self.write_receipt(self.NAME, self.start + 40, rid="r-done-1",
                           task="T141", summary="done", commit="abc1234",
                           kind="review", completion="complete",
                           review_commit="abc1234")
        self.write_compact_prompt(self.NAME, self.start + 300)
        registry = self.write_registry(self.NAME)
        guard = self.make_guard()
        self.assertEqual(self.start,
                         guard._worker_task_starts({self.NAME})[self.NAME],
                         "/compact 不推进任务起点")
        for offset in (310, 500, 800):
            self.now[0] = self.start + offset
            self.scan(guard, registry,
                      self.agent(self.NAME, status="idle", seq=840))
        self.assertEqual(self.prompts, [], "已回执工位 compact 后不得 stall 重投")

    def test_short_task_between_polls_emits_completion_edge(self):
        """T332：轮询间隙完成（从未观测到 working）按 completion_seq 变化补边沿。"""
        self.write_fixture([])
        self.write_start(self.NAME, self.start)
        self.write_prompt(self.NAME, self.start)
        self.write_registry(self.NAME)
        guard = self.make_guard()
        self.agents = [self.agent(self.NAME, status="idle", seq=10)]
        self.now[0] = self.start
        guard.run_once()
        self.assertEqual(self.prompts, [])
        self.agents = [self.agent(self.NAME, status="idle", seq=11)]
        self.now[0] = self.start + 120
        result = guard.run_once()
        self.assertTrue(result.get("woke"), result)
        self.assertTrue(any("完成边沿待核收" in message and self.NAME in message
                            for _name, message in self.prompts), self.prompts)

    def test_short_task_with_unaddressed_review_receipt_emits_edge(self):
        """T332 现场复现：无 to/work_slot 的 review 回执 + 轮询间隙完成仍叫醒。"""
        self.write_fixture([])
        self.write_start(self.NAME, self.start)
        self.write_prompt(self.NAME, self.start)
        self.write_receipt(self.NAME, self.start + 40, rid="r-review-case",
                           task="T141", summary="review done",
                           commit="58589b73", kind="review",
                           completion="complete", review_commit="58589b73")
        self.write_registry(self.NAME)
        guard = self.make_guard()
        self.agents = [self.agent(self.NAME, status="idle", seq=10)]
        self.now[0] = self.start
        guard.run_once()
        self.agents = [self.agent(self.NAME, status="idle", seq=11)]
        self.now[0] = self.start + 120
        result = guard.run_once()
        self.assertTrue(result.get("woke"), result)
        self.assertTrue(any("完成边沿待核收" in message and self.NAME in message
                            for _name, message in self.prompts), self.prompts)

    def test_idle_without_receipt_nudged_once_per_window_bounded(self):
        self.write_start(self.NAME, self.start)
        self.write_prompt(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        guard = self.make_guard()
        agent = self.agent(self.NAME, status="idle")
        self.scan(guard, registry, agent)
        self.now[0] = self.start + 190
        self.scan(guard, registry, agent)
        self.assertEqual(len(self.prompts), 1, "idle 完成无回执必须补发回执提醒")
        self.assertEqual(self.prompts[0][0], self.NAME)
        self.assertIn("本次完成尚无回执", self.prompts[0][1])
        self.assertIn("crew msg write", self.prompts[0][1])
        self.assertIn("继续执行", self.prompts[0][1])
        self.now[0] = self.start + 250
        self.scan(guard, registry, agent)
        self.assertEqual(len(self.prompts), 1, "窗口内不重复提醒")
        self.now[0] = self.start + 380
        self.scan(guard, registry, agent)
        self.assertEqual(len(self.prompts), 2, "有界重试 2 次")
        self.now[0] = self.start + 570
        self.scan(guard, registry, agent)
        self.assertEqual(len(self.prompts), 2, "到顶不无限提醒")
        self.assertEqual(len(self.notifies), 1, "仍未响应升级一次")

    def test_idle_without_prompt_not_nudged(self):
        self.write_start(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        guard = self.make_guard()
        agent = self.agent(self.NAME, status="idle")
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, agent)
        self.assertEqual(self.prompts, [], "刚就位未派单 prompt 的 idle 不误催")

    def test_idle_with_work_receipt_suppressed(self):
        self.write_start(self.NAME, self.start)
        self.write_prompt(self.NAME, self.start)
        self.write_receipt(self.NAME, self.start + 60,
                           changed_files=["scripts/x.py"])
        registry = self.write_registry(self.NAME)
        guard = self.make_guard()
        agent = self.agent(self.NAME, status="idle")
        for offset in (0, 190, 380):
            self.now[0] = self.start + offset
            self.scan(guard, registry, agent)
        self.assertEqual(self.prompts, [], "有工作回执不补催")

    def test_idle_first_report_still_nudged(self):
        self.write_start(self.NAME, self.start)
        self.write_prompt(self.NAME, self.start)
        self.write_receipt(self.NAME, self.start + 60, task="T141 首报",
                           summary="首报：已读完角色与工单", kind="ops")
        registry = self.write_registry(self.NAME)
        guard = self.make_guard()
        agent = self.agent(self.NAME, status="idle")
        self.scan(guard, registry, agent)
        self.now[0] = self.start + 190
        self.scan(guard, registry, agent)
        self.assertEqual(len(self.prompts), 1, "首报不算交付，idle 停摆仍催")

    def test_idle_working_or_blocked_not_nudged(self):
        self.write_start(self.NAME, self.start)
        self.write_prompt(self.NAME, self.start)
        registry = self.write_registry(self.NAME)
        guard = self.make_guard()
        for status in ("working", "blocked"):
            with self.subTest(status=status):
                for offset in (0, 190):
                    self.now[0] = self.start + offset
                    self.scan(guard, registry, self.agent(
                        self.NAME, status=status))
                self.assertEqual(self.prompts, [])


class TemplateWordingTest(unittest.TestCase):
    WORKER_ROLES = ("builder", "reviewer", "runner", "scout", "planner")

    def test_shared_worker_bodies_strengthened(self):
        # S3 起共享正文只留压缩硬规则；完整措辞在 receipts.md 唯一正文。
        receipts = (SKILL_ROOT / "references" / "receipts.md").read_text(
            encoding="utf-8")
        self.assertIn("工单要素已明确则直接实施", receipts)
        self.assertIn("不明确时立即 blocked 回执上报，不原地提问/等待",
                      receipts)
        for phrase in ("先写回执再结束回合", "未回执视为未完成",
                       "worker 派单默认随附短回执提醒",
                       "guard 对离开 working"):
            self.assertIn(phrase, receipts, f"receipts 缺收口回执硬规则：{phrase}")
        for role in self.WORKER_ROLES:
            with self.subTest(role=role):
                text = (SKILL_ROOT / "templates" / "agents" / "_shared"
                        / f"{role}.body.md").read_text(encoding="utf-8")
                self.assertIn("首报后直接执行已收工单，不等待二次确认", text)
                self.assertIn("不明确时立即按 blocked 回执上报", text)
                self.assertIn("不原地提问或等待", text)
                self.assertNotIn("一次问清后按工单默认继续", text)

    def test_opencode_worker_templates_strengthened(self):
        for role in self.WORKER_ROLES:
            with self.subTest(role=role):
                text = read_template(
                    f"templates/agents/_shared/{role}.body.md", SKILL_ROOT)
                self.assertIn("首报后直接执行已收工单，不等待二次确认", text)
                self.assertIn("不明确时立即按 blocked 回执上报", text)
                self.assertIn("不原地提问或等待", text)
                self.assertNotIn("一次问清后按工单默认继续", text)

    def test_dispatch_first_inject_prompt_strengthened(self):
        # 2.2.108/P0 + T329：首注入只留身份与入口；执行纪律由角色文件承担。
        template = d.CLAUDE_FIRST_INJECT_TEMPLATE
        self.assertNotIn("工单要素已明确则直接实施", template)
        self.assertIn("crew read role {role}", template)
        self.assertIn("工单随后续消息投递", template)
        self.assertNotIn("启动摘要", template)
        self.assertNotIn("动作清单", template)
        self.assertNotIn("职责边界", template)
        role_text = (SKILL_ROOT / "templates/agents/_shared/builder.body.md"
                     ).read_text(encoding="utf-8")
        self.assertIn("首报后直接执行已收工单，不等待二次确认", role_text)
        self.assertIn("禁止使用交互式选择框、提问工具", d.CLAUDE_DIALOG_RULE)
        self.assertIn("--missing", d.CLAUDE_DIALOG_RULE)
        self.assertNotIn("一次问清后按工单默认继续", d.CLAUDE_DIALOG_RULE)
        self.assertIn("一次问清后按工单默认继续", d.CLAUDE_DIALOG_RULE_HELM)

    def test_ticket_template_has_execution_discipline(self):
        text = (SKILL_ROOT / "templates" / "_templates" / "ticket.md"
                ).read_text(encoding="utf-8")
        self.assertIn("不等待二次确认", text)
        self.assertIn("不明确时立即 blocked 回执上报，不原地提问/等待", text)
        self.assertNotIn("确有不明确", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
