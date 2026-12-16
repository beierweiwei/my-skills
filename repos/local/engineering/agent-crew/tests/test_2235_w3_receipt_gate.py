#!/usr/bin/env python3
"""2.2.35 / Backlog 闸门 W3：receipt_gate warn 观察片（设计 v0.7 §3/§8 GT5/§10 W3）。

覆盖：
A. 判定分支（只记录）：缺 ref、引用不存在、开放引用→拟代写、终态幂等、
   并入终态矛盾、partial 缺 remaining、completion 非法/none、豁免 kind、
   C 前缀限总舵、身份不可解析→unchecked、证据缺失/不可验、证据文件缺头
   →evidence:format:warn、plan 引用（完成/未完成/越界）、cross→pending-receiver、
   blocked 分支、legacy 回执。
B. 集成（GT5）：`crew-msg.write_receipt` → rc 不变、task_plan 字节不变、
   回执带 gate、gate.log 有拟写内容；CLI 真跑同口径。
C. 计时与开关：mode=off 不写 gate；warnUntil 过期只记录不 enforce。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

TESTS_DIR = Path(__file__).resolve().parent
SKILL_ROOT = TESTS_DIR.parent
SCRIPTS = SKILL_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

from crew_cli.core.identity import Identity, IdentityResult  # noqa: E402
from crew_cli.receipts import gate as receipt_gate  # noqa: E402

_cm_spec = _support.spec_from_file_location(
    "crew_msg_w3", SCRIPTS / "crew-msg.py")
cm = importlib.util.module_from_spec(_cm_spec)
sys.modules["crew_msg_w3"] = cm
_cm_spec.loader.exec_module(cm)

BACKLOG_BODY = """# portfolio plan

## Backlog

| # | 目标 | P | 依赖 | 阻塞 |
|---|------||---|---|---|
| T1 | 开放条目 | P1 | - | todo |
| T2 | 已完成条目 | P2 | - | ✅ 已完成（2.2.34） |
| T3 | 已并入条目 | P3 | - | ✅ 已并入（并入 T1） |
| C1 | 待 Captain 条目 | P2 | - | todo |
"""

PLAN_BODY = """# 流 plan

## Phases

### Phase 1: 已完成阶段
- [x] 步骤一
- **Status:** complete

### Phase 2: 未完成阶段
- [ ] 步骤二
- **Status:** in_progress
"""

GOOD_EVIDENCE = "\n".join([
    "# 证据：示例",
    "- 任务/目标：验证 X",
    "- 改了什么：a.py → 新增校验",
    "- 验证方式：`pytest` → OK",
    "- 差异/风险：无",
    "",
])


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class GateFixture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".planning" / "portfolio").mkdir(parents=True)
        (self.root / ".planning" / "flow").mkdir(parents=True)
        (self.root / ".planning/orchestration.json").write_text(json.dumps({
            "projectId": "fixture",
            "receiptGate": {"mode": "warn", "templateVersion": "2.2.35",
                            "warnStartedAt": "2026-11-29",
                            "warnUntil": "2099-12-31"},
        }), encoding="utf-8")
        self.plan = self.root / ".planning/portfolio/task_plan.md"
        self.plan.write_text(BACKLOG_BODY, encoding="utf-8")
        (self.root / ".planning/flow/task_plan.md").write_text(
            PLAN_BODY, encoding="utf-8")
        (self.root / "evidence-ok.md").write_text(GOOD_EVIDENCE, encoding="utf-8")
        (self.root / "raw.txt").write_text("id | old\nT1 | a\n", encoding="utf-8")
        self.crew_dir = self.root / ".crew" / "runtime"
        (self.crew_dir / "inbox").mkdir(parents=True)
        self.config = receipt_gate.load_gate_config(self.root)
        self._identity = mock.patch.object(
            receipt_gate.crew_identity, "resolve_identity",
            return_value=IdentityResult(
                ok=True, reason="ok",
                identity=Identity(agent="crew-builder-gate", role="builder",
                                  pane="P1", runtime="claude")))
        self._identity.start()
        self.addCleanup(self._identity.stop)

    def receipt(self, **overrides) -> dict:
        base = {
            "receipt_id": "RID-1", "from": "crew-builder-gate",
            "runtime": "claude", "task": "demo-task", "status": "done",
            "commit": "", "changed_files": [], "evidence": [],
            "work_slot": "w", "findings": [], "summary": "s",
            "ts": "2026-11-29T00:00:00Z",
        }
        base.update(overrides)
        return base

    def evaluate(self, receipt: dict, config: dict | None = None):
        return receipt_gate.evaluate_receipt(
            receipt, root=self.root, config=config or self.config,
            crew_dir=self.crew_dir, environ={})


class GateVerdictTest(GateFixture):

    def test_missing_ref_rejected(self):
        out = self.evaluate(self.receipt(completion="complete",
                                         task_refs=[],
                                         evidence=["report:evidence-ok.md"]))
        self.assertEqual(out.result, "reject")
        self.assertTrue(any("缺 ref" in reason for reason in out.reasons))

    def test_ref_not_found_unchecked(self):
        out = self.evaluate(self.receipt(
            completion="complete",
            task_refs=receipt_gate.parse_refs(["backlog:T99"]),
            evidence=["report:evidence-ok.md"]))
        self.assertEqual(out.result, "unchecked")
        self.assertTrue(any("引用不存在" in reason for reason in out.reasons))

    def test_open_ref_would_write_back(self):
        out = self.evaluate(self.receipt(
            completion="complete",
            task_refs=receipt_gate.parse_refs(["backlog:T1"]),
            evidence=["report:evidence-ok.md"]))
        self.assertEqual(out.result, "pass-writeback", out.reasons)
        self.assertTrue(out.would_write_back)
        self.assertEqual(out.writeback[0]["id"], "T1")
        self.assertEqual(out.writeback[0]["to"], receipt_gate.WRITEBACK_TEXT)

    def test_missing_evidence_rejected(self):
        out = self.evaluate(self.receipt(
            completion="complete",
            task_refs=receipt_gate.parse_refs(["backlog:T1"]), evidence=[]))
        self.assertEqual(out.result, "reject")
        self.assertTrue(any("证据" in reason for reason in out.reasons))

    def test_bad_commit_evidence_rejected(self):
        out = self.evaluate(self.receipt(
            completion="complete",
            task_refs=receipt_gate.parse_refs(["backlog:T1"]),
            evidence=["commit:deadbeef"]))
        self.assertEqual(out.result, "reject")

    def test_terminal_ref_idempotent(self):
        out = self.evaluate(self.receipt(
            completion="complete",
            task_refs=receipt_gate.parse_refs(["backlog:T2"]),
            evidence=["report:evidence-ok.md"]))
        self.assertEqual(out.result, "pass-idempotent")
        self.assertFalse(out.would_write_back)

    def test_merged_terminal_ref_rejected(self):
        out = self.evaluate(self.receipt(
            completion="complete",
            task_refs=receipt_gate.parse_refs(["backlog:T3"]),
            evidence=["report:evidence-ok.md"]))
        self.assertEqual(out.result, "reject")

    def test_partial_requires_remaining(self):
        out = self.evaluate(self.receipt(
            completion="partial",
            task_refs=receipt_gate.parse_refs(["backlog:T1"])))
        self.assertEqual(out.result, "reject")
        self.assertTrue(any("remaining" in reason for reason in out.reasons))

    def test_partial_with_remaining_passes(self):
        out = self.evaluate(self.receipt(
            completion="partial", remaining=["还剩一项"],
            task_refs=receipt_gate.parse_refs(["backlog:T1"])))
        self.assertEqual(out.result, "pass-partial")
        self.assertFalse(out.would_write_back)

    def test_completion_none_rejected(self):
        out = self.evaluate(self.receipt(
            completion="none",
            task_refs=receipt_gate.parse_refs(["backlog:T1"])))
        self.assertEqual(out.result, "reject")

    def test_invalid_completion_rejected(self):
        out = self.evaluate(self.receipt(
            completion="almost", task_refs=[]))
        self.assertEqual(out.result, "reject")

    def test_exempt_kind_without_ref(self):
        out = self.evaluate(self.receipt(
            completion="complete", kind="investigation", task_refs=[]))
        self.assertEqual(out.result, "exempt")

    def test_captain_prefix_requires_helm(self):
        out = self.evaluate(self.receipt(
            completion="complete",
            task_refs=receipt_gate.parse_refs(["backlog:C1"]),
            evidence=["report:evidence-ok.md"]))
        self.assertEqual(out.result, "reject")
        self.assertTrue(any("C 前缀" in reason for reason in out.reasons))

    def test_identity_unresolved_records_unchecked(self):
        with mock.patch.object(
                receipt_gate.crew_identity, "resolve_identity",
                return_value=IdentityResult(ok=False, reason="no-pane")):
            out = self.evaluate(self.receipt(
                completion="complete",
                task_refs=receipt_gate.parse_refs(["backlog:T1"]),
                evidence=["report:evidence-ok.md"]))
        self.assertEqual(out.result, "unchecked")
        self.assertTrue(any("identity:unresolved" in check
                            for check in out.checks))

    def test_evidence_without_header_warns(self):
        out = self.evaluate(self.receipt(
            completion="complete",
            task_refs=receipt_gate.parse_refs(["backlog:T1"]),
            evidence=["report:raw.txt"]))
        self.assertIn(receipt_gate.EVIDENCE_FORMAT_MARK, out.checks)
        self.assertEqual(out.result, "pass-writeback")

    def test_plan_ref_complete_passes(self):
        out = self.evaluate(self.receipt(
            completion="complete",
            task_refs=receipt_gate.parse_refs(
                ["plan:.planning/flow/task_plan.md#已完成阶段"])))
        self.assertEqual(out.result, "pass-idempotent")

    def test_plan_ref_incomplete_rejected(self):
        out = self.evaluate(self.receipt(
            completion="complete",
            task_refs=receipt_gate.parse_refs(
                ["plan:.planning/flow/task_plan.md#未完成阶段"])))
        self.assertEqual(out.result, "reject")

    def test_plan_ref_escape_rejected(self):
        out = self.evaluate(self.receipt(
            completion="complete",
            task_refs=receipt_gate.parse_refs(
                ["plan:../outside.md#已完成阶段"])))
        self.assertEqual(out.result, "reject")

    def test_cross_ref_pending_receiver(self):
        out = self.evaluate(self.receipt(
            completion="complete",
            task_refs=receipt_gate.parse_refs(["cross:case:T23"])))
        self.assertEqual(out.result, "pending-receiver")

    def test_blocked_terminal_ref_rejected(self):
        out = self.evaluate(self.receipt(
            status="blocked",
            task_refs=receipt_gate.parse_refs(["backlog:T2"]), missing=["x"]))
        self.assertEqual(out.result, "reject")

    def test_blocked_without_ref_passes(self):
        out = self.evaluate(self.receipt(status="blocked", missing=["x"]))
        self.assertEqual(out.result, "pass")

    def test_legacy_receipt_not_rejudged(self):
        out = self.evaluate(self.receipt())
        self.assertEqual(out.result, "legacy")

    def test_warn_expired_only_recorded(self):
        config = dict(self.config, warnUntil="2000-01-01")
        out = self.evaluate(self.receipt(completion="complete",
                                         task_refs=[], evidence=[]),
                            config=config)
        self.assertIn("warn:expired", out.checks)
        self.assertEqual(out.result, "reject")  # 仍按判定记录，不 enforce


class WriteReceiptIntegrationTest(GateFixture):
    """GT5：只记录、不拒绝、不改台账。"""

    def test_write_receipt_gate_smoke(self):
        before = sha256_file(self.plan)
        receipt = cm.build_receipt(
            from_="crew-builder-gate", runtime="claude", task="demo-task",
            status="done", summary="测试回执",
            evidence=["report:evidence-ok.md"],
            task_refs=["backlog:T1"], completion="complete", kind="work")
        result = cm.write_receipt(self.crew_dir, receipt, push=False,
                                  gate_root=self.root)
        self.assertFalse(result["duplicate"])
        self.assertEqual(before, sha256_file(self.plan), "task_plan 不得变化")
        gate = json.loads(
            (self.crew_dir / "inbox" / f"{receipt['receipt_id']}.json")
            .read_text(encoding="utf-8"))["gate"]
        self.assertEqual(gate["result"], "pass-writeback", gate)
        self.assertTrue(gate["wouldWriteBack"])
        self.assertFalse(gate["wroteBack"])
        log_lines = (self.crew_dir / "gate.log.jsonl").read_text(
            encoding="utf-8").strip().splitlines()
        record = json.loads(log_lines[-1])
        self.assertEqual(record["result"], "pass-writeback")
        self.assertTrue(record["wouldWriteBack"])
        self.assertEqual(record["writeback"][0]["id"], "T1")
        self.assertEqual(record["mode"], "warn")
        self.assertEqual(record["templateVersion"], "2.2.35")

    def test_mode_off_no_gate(self):
        config = json.loads(
            (self.root / ".planning/orchestration.json").read_text(
                encoding="utf-8"))
        config["receiptGate"]["mode"] = "off"
        (self.root / ".planning/orchestration.json").write_text(
            json.dumps(config), encoding="utf-8")
        receipt = cm.build_receipt(
            from_="crew-builder-gate", runtime="claude", task="demo-task",
            status="done", summary="s")
        cm.write_receipt(self.crew_dir, receipt, push=False,
                         gate_root=self.root)
        stored = json.loads(
            (self.crew_dir / "inbox" / f"{receipt['receipt_id']}.json")
            .read_text(encoding="utf-8"))
        self.assertNotIn("gate", stored)
        self.assertFalse((self.crew_dir / "gate.log.jsonl").exists())

    def test_cli_write_smoke(self):
        before = sha256_file(self.plan)
        proc = subprocess.run(
            [*_support.script_argv(SCRIPTS / "crew-msg.py"), "write",
             "--crew-dir", str(self.crew_dir),
             "--from", "crew-builder-gate", "--runtime", "claude",
             "--task", "cli-smoke", "--status", "done", "--summary", "测试",
             "--ref", "backlog:T1", "--completion", "complete",
             "--evidence", "report:evidence-ok.md", "--no-push"],
            cwd=str(self.root), capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(before, sha256_file(self.plan))
        self.assertTrue((self.crew_dir / "gate.log.jsonl").is_file())
        log_lines = (self.crew_dir / "gate.log.jsonl").read_text(
            encoding="utf-8").strip().splitlines()
        self.assertTrue(any(json.loads(line)["task"] == "cli-smoke"
                            for line in log_lines))


class AttachGateFailOpenTest(GateFixture):

    def test_attach_gate_never_raises(self):
        receipt = self.receipt()
        with mock.patch.object(receipt_gate, "evaluate_receipt",
                               side_effect=RuntimeError("boom")):
            field = receipt_gate.attach_gate(
                receipt, crew_dir=self.crew_dir, gate_root=self.root)
        self.assertEqual(field["result"], "unchecked")
        self.assertIn("gate 异常", field["reasons"][0])

    def test_gate_root_unresolvable(self):
        with tempfile.TemporaryDirectory():
            with mock.patch.object(receipt_gate, "resolve_gate_root",
                                   return_value=None):
                field = receipt_gate.attach_gate(
                    self.receipt(), crew_dir=self.crew_dir)
        # 默认 mode=enforce：根不可解析也落 unchecked 观测，不静默丢弃。
        self.assertIsNotNone(field)
        self.assertEqual("unchecked", field["result"])
        self.assertIn("项目根不可解析", field["reasons"][0])

    def test_gate_root_recorded_in_field_and_log(self):
        """P2-3：gate 字段与 gate 日志记录实际读取根，便于识别 linked worktree 回退。"""
        receipt = self.receipt(
            completion="complete",
            task_refs=receipt_gate.parse_refs(["backlog:T1"]),
            evidence=["report:evidence-ok.md"])
        field = receipt_gate.attach_gate(
            receipt, crew_dir=self.crew_dir, gate_root=self.root, environ={})
        self.assertIsNotNone(field)
        self.assertEqual(str(self.root), field["gateRoot"])
        log = (self.crew_dir / receipt_gate.GATE_LOG_NAME).read_text(encoding="utf-8")
        record = json.loads(log.splitlines()[-1])
        self.assertEqual(str(self.root), record["gateRoot"])


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t",
         *args], check=True, capture_output=True, text=True)


class LinkedWorktreeGateRootTest(unittest.TestCase):
    """T93：linked worktree 内闸门根必须指向主仓，不读 worktree 过期副本。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.main = self.base / "main"
        self.main.mkdir()
        _git(self.main, "init", "-q", "-b", "master")
        (self.main / ".planning").mkdir()
        (self.main / ".planning/orchestration.json").write_text(json.dumps({
            "projectId": "main-project",
            "receiptGate": {"mode": "warn"},
        }), encoding="utf-8")
        (self.main / "README.md").write_text("probe\n", encoding="utf-8")
        _git(self.main, "add", ".")
        _git(self.main, "commit", "-qm", "init")
        self.linked = self.base / "linked"
        _git(self.main, "worktree", "add", "-q", str(self.linked), "-b", "feat")
        # linked worktree 内的过期 .planning 副本（内容与主仓不同）
        (self.linked / ".planning").mkdir(exist_ok=True)
        (self.linked / ".planning/orchestration.json").write_text(json.dumps({
            "projectId": "stale-copy",
            "receiptGate": {"mode": "off"},
        }), encoding="utf-8")

    def test_resolve_gate_root_reads_main_worktree(self):
        resolved = receipt_gate.resolve_gate_root(self.linked)
        self.assertEqual(self.main.resolve(), resolved)

    def test_load_gate_config_uses_main_copy(self):
        config = receipt_gate.load_gate_config(
            receipt_gate.resolve_gate_root(self.linked))
        self.assertEqual("main-project", config["projectId"])
        self.assertEqual("warn", config["mode"])

    def test_plain_directory_still_falls_back_to_local_planning(self):
        plain = self.base / "plain"
        (plain / ".planning").mkdir(parents=True)
        self.assertEqual(plain.resolve(),
                         receipt_gate.resolve_gate_root(plain))


if __name__ == "__main__":
    unittest.main()
