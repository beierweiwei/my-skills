#!/usr/bin/env python3
"""2.2.17 / FB-039：回执到达即唤醒（同项目默认直推）+ S3 游标历史时间戳。

覆盖：
① 同项目 + 非聚焦 + blocked → `herdr agent prompt` 注入，delivery=herdr；
    done 回执默认 notification 不注入（2.2.34 回执即报告），显式 --via herdr 仍注入；
② 同项目 + 聚焦 → 不注入，delivery=inbox_fallback（T37 守卫保留）；
③ 同项目 + 聚焦无法判定（pane list 失败/缺 focused 字段）→ inbox_fallback；
④ 跨项目 → notification 且未调用 prompt（T28 语义不破）；
⑤ 目标不可达（明确不在本机 agent list）→ unrouted 拒投（FB-053，2.2.28 起
   不再静默 ok；agent list 环境性失败仍 notification 兜底）；
⑥ 显式 `--target-runtime herdr` → 保持 notification（尊重显式选择）；
⑦ `--via sendmessage` → DELEGATE 不变，不注入；
⑧ S3：`ls --mark-read` 只补新增 id 的标记时间，既有 id 历史时间戳不变。

运行：python3 tests/test_2217_fb039_wake_on_receipt.py -v
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

SKILL_DIR = Path(__file__).resolve().parent.parent

_cm_spec = _support.spec_from_file_location(
    "crew_msg_2217", SKILL_DIR / "scripts" / "crew-msg.py")
cm = importlib.util.module_from_spec(_cm_spec)
sys.modules["crew_msg_2217"] = cm
_cm_spec.loader.exec_module(cm)

TARGET = "patch-2217-firstmate"
OLD_TS = "2026-01-01T00:00:00Z"
MANIFEST = "2026.10.11.1"


def draft_explain(preview: str = "❯ 正在写的内容",
                  region_bytes: int = 40) -> dict:
    data = empty_explain()
    data["evaluated_rules"][0]["evidence"] = {
        "region_bytes": region_bytes, "region_preview": preview}
    return data


def empty_explain(**over) -> dict:
    """空输入的 explain 结构（region_bytes=4、preview=`❯\\n`）。"""
    data = {
        "manifest_version": MANIFEST,
        "state": "idle",
        "matched_rule": {"id": "live_prompt_box", "priority": 950,
                         "region": "prompt_box_body", "state": "idle"},
        "visible_blocker": False,
        "visible_working": False,
        "screen_detection_skipped": False,
        "warning": None,
        "evaluated_rules": [{
            "id": "live_prompt_box", "matched": True, "state": "idle",
            "priority": 950, "region": "prompt_box_body",
            "evidence": {"region_bytes": 4, "region_preview": "❯\n"}}],
    }
    data.update(over)
    return data


def make_receipt(**overrides) -> dict:
    fields = dict(
        from_="patch-2217-fb039-builder",
        runtime="qoder",
        task="patch-2217/FB-039",
        status="blocked",
        summary="回执到达即唤醒",
        commit="",
        changed_files=["scripts/crew-msg.py"],
        evidence=["unit"],
        work_slot="builder·FB-039",
        findings=[],
        missing=["fixture gap"],
        receipt_id="r-fb039-1",
        ts="2026-11-12T00:00:00Z",
    )
    fields.update(overrides)
    return cm.build_receipt(**fields)


class FakeHerdr:
    """按 argv 模拟 herdr agent list / pane list / agent prompt / notification 与 git。"""

    def __init__(self, agents: list[dict], panes: list[dict] | None = None,
                 prompt_rc: int = 0, pane_mode: str = "ok",
                 agent_mode: str = "ok", notify_rc: int = 0,
                 explain_data: dict | None = None,
                 visible: str = "────\n❯\n────\n  status\n") -> None:
        self.agents = agents
        self.panes = panes if panes is not None else []
        self.prompt_rc = prompt_rc
        self.pane_mode = pane_mode
        self.agent_mode = agent_mode
        self.notify_rc = notify_rc
        self.explain_data = explain_data if explain_data is not None else (
            empty_explain())
        self.visible = visible
        self.calls: list[list[str]] = []

    def __call__(self, argv, **_kwargs):
        self.calls.append(list(argv))
        if argv[:3] == ["herdr", "agent", "list"]:
            if self.agent_mode == "down":
                return mock.Mock(returncode=1, stderr="agent list down", stdout="")
            return mock.Mock(returncode=0, stderr="", stdout=json.dumps(
                {"result": {"agents": self.agents}}))
        if argv[:3] == ["herdr", "agent", "explain"]:
            return mock.Mock(returncode=0, stderr="",
                             stdout=json.dumps(self.explain_data, ensure_ascii=False))
        if argv[:3] == ["herdr", "pane", "read"]:
            return mock.Mock(returncode=0, stderr="", stdout=self.visible)
        if argv[:3] == ["herdr", "pane", "list"]:
            if self.pane_mode == "down":
                return mock.Mock(returncode=1, stderr="pane list down", stdout="")
            if self.pane_mode == "bad-json":
                return mock.Mock(returncode=0, stderr="", stdout="not-json")
            return mock.Mock(returncode=0, stderr="", stdout=json.dumps(
                {"result": {"panes": self.panes}}))
        if argv[:2] == ["git", "-C"]:
            return mock.Mock(returncode=0, stdout=".git\n", stderr="")
        if argv[:3] == ["herdr", "notification", "show"]:
            return mock.Mock(returncode=self.notify_rc, stdout="", stderr="")
        return mock.Mock(returncode=self.prompt_rc, stdout="",
                         stderr="prompt failed" if self.prompt_rc else "")

    def prompt_calls(self) -> list[list[str]]:
        return [call for call in self.calls
                if call[:3] == ["herdr", "agent", "prompt"]]


class WakeOnReceiptTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name).resolve()
        self.repo = self.base / "proj"
        self.other = self.base / "other-proj"
        for root in (self.repo, self.other):
            (root / ".git").mkdir(parents=True)
        # T132 起 focusedEmptyInject 默认开；本组旧 T37 用例默认显式关闭，
        # 需要聚焦空输入放行的用例由 write_helm_config(focused_empty=True) 覆盖。
        planning = self.repo / ".planning"
        planning.mkdir(parents=True, exist_ok=True)
        (planning.parent / ".crew" / "orchestration.json").parent.mkdir(parents=True, exist_ok=True)
        (planning.parent / ".crew" / "orchestration.json").write_text(
            '{"guard": {"focusedEmptyInject": false}}', encoding="utf-8")
        self.crew = self.repo / ".crew" / "runtime"
        self.notify_calls: list[tuple] = []

    def run_write(self, fake: FakeHerdr, *, receipt_id: str = "r-fb039-1",
                  to: str = TARGET, target_runtime: str = "auto",
                  via: str = "auto", runtime: str = "qoder",
                  status: str = "blocked"):
        receipt = make_receipt(receipt_id=receipt_id, runtime=runtime, status=status)
        with mock.patch.object(cm.subprocess, "run", side_effect=fake), \
                mock.patch.object(
                    cm, "notify",
                    side_effect=lambda *a, **k: (
                        self.notify_calls.append(a), True)[1]):
            result = cm.write_receipt(
                self.crew, receipt, to=to, target_runtime=target_runtime, via=via)
        data = json.loads(Path(result["path"]).read_text(encoding="utf-8"))
        return result, data

    def target_agent(self, cwd: Path | None = None,
                     name: str = TARGET) -> dict:
        return {"name": name, "cwd": str(cwd or self.repo), "pane_id": "wQ:p1",
                "revision": 1, "state_change_seq": 5}

    def write_helm_config(self, name: str = TARGET,
                          focused_empty: bool = False) -> None:
        """配置 helm.agentName（P0-1）+ guard.focusedEmptyInject（D7 开关）。"""
        planning = self.repo / ".planning"
        planning.mkdir(parents=True, exist_ok=True)
        (planning.parent / ".crew" / "orchestration.json").parent.mkdir(parents=True, exist_ok=True)
        (planning.parent / ".crew" / "orchestration.json").write_text(
            json.dumps({"helm": {"agentName": name},
                        "guard": {"focusedEmptyInject": focused_empty}}),
            encoding="utf-8")

    def test_same_project_unfocused_injects_prompt(self):
        fake = FakeHerdr(
            [self.target_agent()],
            [{"pane_id": "wQ:p1", "focused": False}])
        result, data = self.run_write(fake)

        push = result["push"]
        self.assertEqual("herdr", push["delivery"])
        self.assertTrue(push["ok"])
        self.assertEqual("same", push["peer_inbox"]["status"])
        calls = fake.prompt_calls()
        self.assertEqual(1, len(calls))
        self.assertEqual(calls[0][:4], ["herdr", "agent", "prompt", TARGET])
        self.assertIn("r-fb039-1", calls[0][4])
        self.assertEqual("herdr", data["delivery"])

    def test_same_project_focused_skips_injection(self):
        """T226 契约更新：聚焦只记审计；输入区判定兜底不再发 Herdr 通知。"""
        fake = FakeHerdr(
            [self.target_agent()],
            [{"pane_id": "wQ:p1", "focused": True}])
        result, data = self.run_write(fake)

        push = result["push"]
        self.assertEqual("inbox_fallback", push["delivery"])
        self.assertTrue(push["ok"])
        self.assertTrue(push["focused"])
        self.assertIn("聚焦", push["note"])
        self.assertEqual([], fake.prompt_calls())
        self.assertEqual("inbox_fallback", data["delivery"])
        self.assertEqual(0, len(self.notify_calls))

    def test_same_project_unknown_focus_is_fail_safe(self):
        cases = {
            "pane-list-down": FakeHerdr([self.target_agent()], pane_mode="down"),
            "focused-field-missing": FakeHerdr(
                [self.target_agent()], [{"pane_id": "wQ:p1"}]),
        }
        for label, fake in cases.items():
            with self.subTest(case=label):
                result, data = self.run_write(fake, receipt_id=f"r-{label}")
                push = result["push"]
                self.assertEqual("inbox_fallback", push["delivery"])
                self.assertTrue(push["ok"])
                self.assertIsNone(push["focused"])
                self.assertIn("fail-safe", push["note"])
                self.assertEqual([], fake.prompt_calls())
                self.assertEqual("inbox_fallback", data["delivery"])

    def test_cross_project_keeps_notification_without_prompt(self):
        fake = FakeHerdr(
            [self.target_agent(cwd=self.other)],
            [{"pane_id": "wQ:p1", "focused": False}])
        result, data = self.run_write(fake)

        push = result["push"]
        self.assertEqual("notification", push["delivery"])
        self.assertTrue(push["ok"])
        self.assertEqual("written", push["peer_inbox"]["status"])
        self.assertIn("未注入", push["note"])
        self.assertEqual([], fake.prompt_calls())
        self.assertEqual("notification", data["delivery"])
        # T28：回执副本落收件方 inbox
        peer_files = sorted(
            (self.other / ".crew" / "runtime" / "inbox").glob("*.json"))
        self.assertEqual(1, len(peer_files))

    def test_unreachable_target_is_unrouted(self):
        """FB-053：明确不在本机 agent list（空名单）→ unrouted 拒投，不再静默 ok。

        旧契约（FB-039 ⑤）是 notification ok=true；2.2.28 起「与已知 agent 名
        都不匹配」必须显式失败，agent list 环境性失败仍走 notification 兜底。
        """
        fake = FakeHerdr([])
        result, data = self.run_write(fake)

        push = result["push"]
        self.assertEqual("unrouted", push["delivery"])
        self.assertFalse(push["ok"])
        self.assertIn("不在本机 herdr agent list", push["error"])
        self.assertEqual([], fake.prompt_calls())
        self.assertEqual("unrouted", data["delivery"])

    def test_explicit_herdr_target_runtime_keeps_notification(self):
        fake = FakeHerdr(
            [self.target_agent()],
            [{"pane_id": "wQ:p1", "focused": False}])
        result, data = self.run_write(fake, target_runtime="herdr")

        push = result["push"]
        self.assertEqual("notification", push["delivery"])
        self.assertTrue(push["ok"])
        self.assertEqual([], fake.prompt_calls())
        self.assertEqual("notification", data["delivery"])

    def test_auto_same_project_sendmessage_still_delegates(self):
        fake = FakeHerdr(
            [self.target_agent()],
            [{"pane_id": "wQ:p1", "focused": False}])
        result, data = self.run_write(fake, via="sendmessage")

        push = result["push"]
        self.assertEqual("delegate", push["delivery"])
        self.assertTrue(push["ok"])
        self.assertIn("需接收方人工确认", push["warning"])
        self.assertEqual([], fake.prompt_calls())
        self.assertEqual("sendmessage-delegate", data["delivery"])

    def test_done_receipt_defaults_to_notification_without_injection(self):
        """2.2.34/工单10：done 默认只落 inbox + 通知，不注入 pane（回执即报告）。"""
        fake = FakeHerdr(
            [self.target_agent()],
            [{"pane_id": "wQ:p1", "focused": False}])
        result, data = self.run_write(fake, status="done", receipt_id="r-done-1")

        push = result["push"]
        self.assertEqual("notification", push["delivery"])
        self.assertTrue(push["ok"])
        self.assertTrue(push["notified"])
        self.assertIn("status=done", push["note"])
        self.assertEqual([], fake.prompt_calls())
        self.assertEqual("notification", data["delivery"])
        self.assertEqual(1, len(self.notify_calls))
        self.assertTrue(Path(result["path"]).exists(), "done 回执仍须落 inbox")
        # P2：通知是否真实发出可事后核验（落盘到回执副本）。
        self.assertIs(data.get("delivery_notified"), True)

    def test_done_receipt_to_helm_injects_when_unfocused(self):
        """P0-1：done 闸门对总舵豁免，失焦时恢复同项目直推。"""
        self.write_helm_config()
        fake = FakeHerdr(
            [self.target_agent()],
            [{"pane_id": "wQ:p1", "focused": False}])
        result, data = self.run_write(
            fake, status="done", receipt_id="r-done-helm")
        push = result["push"]
        self.assertEqual("herdr", push["delivery"])
        self.assertTrue(push["ok"])
        self.assertEqual(1, len(fake.prompt_calls()))
        self.assertEqual("herdr", data["delivery"])

    def test_done_receipt_to_helm_focused_falls_back(self):
        """P0-1：总舵 pane 聚焦 → 仍受 T37 聚焦守卫，inbox 兜底不注入。"""
        self.write_helm_config()
        fake = FakeHerdr(
            [self.target_agent()],
            [{"pane_id": "wQ:p1", "focused": True}])
        result, data = self.run_write(
            fake, status="done", receipt_id="r-done-helm-focus")
        push = result["push"]
        self.assertEqual("inbox_fallback", push["delivery"])
        self.assertIn("聚焦", push["note"])
        self.assertEqual([], fake.prompt_calls())
        self.assertEqual("inbox_fallback", data["delivery"])

    def test_done_receipt_to_helm_pending_approval_not_injected(self):
        """P0-1：审批安全矩阵不放松——有未闭合审批时不注入。"""
        self.write_helm_config()
        fake = FakeHerdr(
            [self.target_agent()],
            [{"pane_id": "wQ:p1", "focused": False}])
        with mock.patch.object(
                cm, "pending_approval_block",
                return_value=(True, "目标有未闭合审批")):
            result, data = self.run_write(
                fake, status="done", receipt_id="r-done-helm-ask")
        push = result["push"]
        self.assertEqual("inbox_fallback", push["delivery"])
        self.assertIn("审批", push["note"])
        self.assertEqual([], fake.prompt_calls())
        self.assertEqual("inbox_fallback", data["delivery"])

    def test_focused_empty_helm_injects_with_prefix(self):
        """D7：helm 聚焦且输入区空（双采样）→ 注入，带固定前缀。"""
        self.write_helm_config(focused_empty=True)
        fake = FakeHerdr(
            [self.target_agent()],
            [{"pane_id": "wQ:p1", "focused": True}])
        result, data = self.run_write(
            fake, status="done", receipt_id="r-fe-empty")
        self.assertEqual("herdr", result["push"]["delivery"])
        calls = fake.prompt_calls()
        self.assertEqual(1, len(calls))
        self.assertTrue(calls[0][4].startswith("[guard 叫醒]"), calls[0][4][:40])
        self.assertEqual("herdr", data["delivery"])

    def test_focused_nonempty_helm_falls_back(self):
        """D7：输入区有内容 → 不注入（inbox+通知）。"""
        self.write_helm_config(focused_empty=True)
        fake = FakeHerdr(
            [self.target_agent()],
            [{"pane_id": "wQ:p1", "focused": True}],
            explain_data=draft_explain(),
            visible="────\n❯ 正在写的内容\n────\n  status\n")
        result, data = self.run_write(
            fake, status="done", receipt_id="r-fe-content")
        self.assertEqual("inbox_fallback", result["push"]["delivery"])
        self.assertEqual([], fake.prompt_calls())
        self.assertIn("输入区", result["push"]["note"])
        self.assertEqual("inbox_fallback", data["delivery"])

    def test_focused_unknown_state_falls_back(self):
        """D7：explain 判定 unknown（working）→ 不注入。"""
        self.write_helm_config(focused_empty=True)
        working = empty_explain(state="working", matched_rule={
            "id": "osc_title_working", "priority": 1100,
            "region": "osc_title", "state": "working"})
        fake = FakeHerdr(
            [self.target_agent()],
            [{"pane_id": "wQ:p1", "focused": True}],
            explain_data=working)
        result, _data = self.run_write(
            fake, status="done", receipt_id="r-fe-working")
        self.assertEqual("inbox_fallback", result["push"]["delivery"])
        self.assertEqual([], fake.prompt_calls())

    def test_focused_empty_flag_off_keeps_t37(self):
        """D7：开关关闭时行为完全不变（聚焦一律 inbox_fallback）。"""
        self.write_helm_config(focused_empty=False)
        fake = FakeHerdr(
            [self.target_agent()],
            [{"pane_id": "wQ:p1", "focused": True}])
        result, _data = self.run_write(
            fake, status="done", receipt_id="r-fe-off")
        self.assertEqual("inbox_fallback", result["push"]["delivery"])
        self.assertEqual([], fake.prompt_calls())

    def test_focused_empty_approval_gate_blocks(self):
        """D7：审批硬门先于输入区检测（有未闭合审批不注入）。"""
        self.write_helm_config(focused_empty=True)
        fake = FakeHerdr(
            [self.target_agent()],
            [{"pane_id": "wQ:p1", "focused": True}])
        with mock.patch.object(
                cm, "pending_approval_block",
                return_value=(True, "目标有未闭合审批")):
            result, _data = self.run_write(
                fake, status="done", receipt_id="r-fe-ask")
        self.assertEqual("inbox_fallback", result["push"]["delivery"])
        self.assertIn("审批", result["push"]["note"])
        self.assertEqual([], fake.prompt_calls())

    def test_blocked_receipt_focused_empty_injects(self):
        """blocked 回执到 helm：聚焦+输入区空同样放行（不静默重要事项）。"""
        self.write_helm_config(focused_empty=True)
        fake = FakeHerdr(
            [self.target_agent()],
            [{"pane_id": "wQ:p1", "focused": True}])
        result, _data = self.run_write(
            fake, status="blocked", receipt_id="r-fe-blocked")
        self.assertEqual("herdr", result["push"]["delivery"])
        self.assertEqual(1, len(fake.prompt_calls()))

    def audit_rows(self) -> list[dict]:
        path = self.crew / "prompt-box-audit.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_worker_focused_empty_injects_with_prefix(self):
        """T132：worker 目标聚焦且输入区空 → 同样注入，带前缀并落审计。"""
        self.write_helm_config(focused_empty=True)
        self.crew.mkdir(parents=True, exist_ok=True)
        (self.crew / "dispatch-agents.json").write_text(
            json.dumps({"crew-integrator": {"role": "builder"}}),
            encoding="utf-8")
        fake = FakeHerdr(
            [self.target_agent(name="crew-integrator")],
            [{"pane_id": "wQ:p1", "focused": True}])
        result, data = self.run_write(
            fake, to="crew-integrator", receipt_id="r-t132-empty")
        self.assertEqual("herdr", result["push"]["delivery"])
        calls = fake.prompt_calls()
        self.assertEqual(1, len(calls))
        self.assertEqual(calls[0][:4],
                         ["herdr", "agent", "prompt", "crew-integrator"])
        self.assertTrue(calls[0][4].startswith("[guard 叫醒]"))
        rows = self.audit_rows()
        self.assertEqual("inject", rows[-1]["action"])
        self.assertEqual("empty", rows[-1]["verdict"])
        self.assertEqual("crew-msg", rows[-1]["entry"])
        self.assertEqual("builder", rows[-1]["role"])
        self.assertEqual("herdr", data["delivery"])

    def test_worker_focused_nonempty_falls_back(self):
        """T132：worker 输入区有内容 → 不注入，回退 inbox+通知并落 skip 审计。"""
        self.write_helm_config(focused_empty=True)
        fake = FakeHerdr(
            [self.target_agent(name="crew-integrator")],
            [{"pane_id": "wQ:p1", "focused": True}],
            explain_data=draft_explain(),
            visible="────\n❯ 正在写的内容\n────\n  status\n")
        result, data = self.run_write(
            fake, to="crew-integrator", receipt_id="r-t132-content")
        self.assertEqual("inbox_fallback", result["push"]["delivery"])
        self.assertIn("输入区", result["push"]["note"])
        self.assertEqual([], fake.prompt_calls())
        rows = self.audit_rows()
        self.assertEqual("skip", rows[-1]["action"])
        self.assertEqual("content", rows[-1]["verdict"])
        self.assertEqual("inbox_fallback", data["delivery"])

    def test_worker_focused_unknown_state_falls_back(self):
        """T132：worker 判定 unknown（working）→ 不注入并落 skip 审计。"""
        self.write_helm_config(focused_empty=True)
        working = empty_explain(state="working", matched_rule={
            "id": "osc_title_working", "priority": 1100,
            "region": "osc_title", "state": "working"})
        fake = FakeHerdr(
            [self.target_agent(name="crew-integrator")],
            [{"pane_id": "wQ:p1", "focused": True}],
            explain_data=working)
        result, _data = self.run_write(
            fake, to="crew-integrator", receipt_id="r-t132-unknown")
        self.assertEqual("inbox_fallback", result["push"]["delivery"])
        self.assertEqual([], fake.prompt_calls())
        rows = self.audit_rows()
        self.assertEqual("skip", rows[-1]["action"])
        self.assertEqual("unknown", rows[-1]["verdict"])

    def test_worker_focused_approval_gate_blocks(self):
        """T132：worker 审批硬门先于输入区检测（不检测、不注入）。"""
        self.write_helm_config(focused_empty=True)
        fake = FakeHerdr(
            [self.target_agent(name="crew-integrator")],
            [{"pane_id": "wQ:p1", "focused": True}])
        with mock.patch.object(
                cm, "pending_approval_block",
                return_value=(True, "目标有未闭合审批")):
            result, _data = self.run_write(
                fake, to="crew-integrator", receipt_id="r-t132-ask")
        self.assertEqual("inbox_fallback", result["push"]["delivery"])
        self.assertIn("审批", result["push"]["note"])
        self.assertEqual([], fake.prompt_calls())
        self.assertEqual([], self.audit_rows())

    def test_done_receipt_to_helm_via_dispatch_registry(self):
        """P0-1：registry（dispatch-agents.json）role=helm 同样豁免。"""
        self.crew.mkdir(parents=True, exist_ok=True)
        (self.crew / "dispatch-agents.json").write_text(
            json.dumps({TARGET: {"role": "helm", "runtime": "claude"}}),
            encoding="utf-8")
        fake = FakeHerdr(
            [self.target_agent()],
            [{"pane_id": "wQ:p1", "focused": False}])
        result, data = self.run_write(
            fake, status="done", receipt_id="r-done-helm-reg")
        self.assertEqual("herdr", result["push"]["delivery"])
        self.assertEqual(1, len(fake.prompt_calls()))
        self.assertEqual("herdr", data["delivery"])

    def test_done_receipt_explicit_via_herdr_still_injects(self):
        """显式 --via herdr 保留旧行为开关：done 仍可注入。"""
        fake = FakeHerdr(
            [self.target_agent()],
            [{"pane_id": "wQ:p1", "focused": False}])
        result, data = self.run_write(
            fake, status="done", via="herdr", receipt_id="r-done-herdr")

        push = result["push"]
        self.assertEqual("herdr", push["delivery"])
        self.assertEqual(1, len(fake.prompt_calls()))
        self.assertEqual("herdr", data["delivery"])

    def test_blocked_receipt_still_injects(self):
        """blocked 回执维持注入（不静默重要事项）。"""
        fake = FakeHerdr(
            [self.target_agent()],
            [{"pane_id": "wQ:p1", "focused": False}])
        result, _data = self.run_write(fake, status="blocked", receipt_id="r-blocked-1")
        self.assertEqual("herdr", result["push"]["delivery"])
        self.assertEqual(1, len(fake.prompt_calls()))

    def test_cli_write_default_auto_wakes_same_project_target(self):
        """CLI 不传 --target-runtime（默认 auto）也直推同项目 herdr 目标（blocked）。"""
        fake = FakeHerdr(
            [self.target_agent()],
            [{"pane_id": "wQ:p1", "focused": False}])
        argv = [
            "write", "--crew-dir", str(self.crew), "--json",
            "--from", "patch-2217-fb039-builder", "--runtime", "qoder",
            "--task", "patch-2217/FB-039", "--status", "blocked",
            "--summary", "回执到达即唤醒", "--receipt-id", "r-cli-auto",
            "--to", TARGET, "--missing", "缺授权（测试夹具）",
        ]
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(cm.subprocess, "run", side_effect=fake), \
                mock.patch.object(cm, "notify", return_value=True), \
                redirect_stdout(out), redirect_stderr(err):
            code = cm.main(argv)

        self.assertEqual(0, code, err.getvalue())
        push = json.loads(out.getvalue())["push"]
        self.assertEqual("herdr", push["delivery"])
        self.assertEqual(1, len(fake.prompt_calls()))


class CursorTimestampTest(unittest.TestCase):
    """S3：mark-read 重写游标不得刷新既有 id 的历史标记时间。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.crew = Path(self._tmp.name) / ".crew" / "runtime"
        self.cursor_file = self.crew / "inbox-read-cursor.json"

    def write_receipts(self, *receipt_ids: str) -> None:
        for index, receipt_id in enumerate(receipt_ids):
            cm.write_receipt(
                self.crew,
                make_receipt(receipt_id=receipt_id,
                             ts=f"2026-11-12T00:00:{index:02d}Z"),
                push=False,
            )

    def ls(self, *extra: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cm.main(["ls", "--crew-dir", str(self.crew), *extra])
        return code, out.getvalue(), err.getvalue()

    def cursor_read(self) -> dict:
        return json.loads(self.cursor_file.read_text(encoding="utf-8"))["read"]

    def test_mark_read_only_appends_new_ids_timestamps(self):
        self.write_receipts("r-1", "r-2")
        self.cursor_file.write_text(json.dumps(
            {"version": 1, "read": {"r-1": OLD_TS}}), encoding="utf-8")

        code, out, err = self.ls("--mark-read", "r-2", "--json")
        self.assertEqual(0, code, err)
        payload = json.loads(out)
        self.assertEqual(["r-2"], payload["marked"])
        self.assertEqual([], payload["already_read"])

        read = self.cursor_read()
        self.assertEqual(OLD_TS, read["r-1"], "既有 id 的标记时间被刷新")
        self.assertIn("r-2", read)
        new_ts = read["r-2"]

        # 再标记已读 id：不得改动任何既有时间戳
        code, _out, err = self.ls("--mark-read", "r-1", "--json")
        self.assertEqual(0, code, err)
        read_again = self.cursor_read()
        self.assertEqual(OLD_TS, read_again["r-1"])
        self.assertEqual(new_ts, read_again["r-2"])

    def test_mark_all_preserves_existing_and_adds_rest(self):
        self.write_receipts("r-1", "r-2", "r-3")
        self.cursor_file.write_text(json.dumps(
            {"version": 1, "read": {"r-2": OLD_TS}}), encoding="utf-8")

        code, out, err = self.ls("--mark-read", "--all", "--json")
        self.assertEqual(0, code, err)
        payload = json.loads(out)
        self.assertEqual(["r-1", "r-3"], payload["marked"])
        self.assertEqual(["r-2"], payload["already_read"])

        read = self.cursor_read()
        self.assertEqual(OLD_TS, read["r-2"])
        self.assertEqual({"r-1", "r-2", "r-3"}, set(read))


if __name__ == "__main__":
    unittest.main(verbosity=2)
