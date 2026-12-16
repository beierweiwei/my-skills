#!/usr/bin/env python3
"""2.2.32 工单 C/T76/C1：通知送达唤醒链（B1 同项目直连注入 + B2 兜底桶）。

B1（D7 验收断言，fake herdr 端到端）：
- claude→claude / claude→qoder 同项目回执到达即注入（delivery=herdr、
  runtime=same-project、delivery_runtime=herdr-prompt；2.2.34 起 done 默认
  仅通知不注入，本节用 blocked 验证注入链，done 另测）；
- 收件方聚焦 → inbox_fallback 不注入（守卫不回归）；
- 跨产品/跨项目 → 仍 notification（不超放宽）。
to 字段（补强）：--to 落进回执留存；guard 归属优先 to 精确命中，无 to 回退
work_slot/task 正文；发送方自己排除。
B2 兜底桶（guard fake）：idle≥300s 工位名下未消费回执/被拒派单注入固定模板；
聚焦/审批延后；同条目只叫一次；跨重启恢复（guard.state.json unconsumedWake）；
无主回执跳过；working 不叫；helm 角色/前缀排除、firstmate 可叫。
fixture 全部为中性占位内容。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import _support  # noqa: E402

_TESTS_DIR = Path(__file__).resolve().parent
_SCRIPTS = _TESTS_DIR.parent


def _load(name: str, path: Path):
    spec = _support.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


cm = _load("crew_msg_t76c1", _SCRIPTS / "crew-msg.py")
cg = _load("crew_guard_t76c1", _SCRIPTS / "crew-guard.py")

TARGET = "proj-worker-1"


def make_receipt(**overrides) -> dict:
    fields = dict(
        from_="patch-2232-crewmate",
        runtime="claude",
        task="patch-2232/03-C",
        status="blocked",
        summary="回执到达即唤醒",
        commit="",
        changed_files=[],
        evidence=["unit"],
        work_slot="patch-2232-crewmate（claude 工位）",
        findings=[],
        missing=["fixture gap"],
        receipt_id="r-t76-1",
        ts="2026-11-14T00:00:00Z",
    )
    fields.update(overrides)
    return cm.build_receipt(**fields)


class FakeHerdr:
    """按 argv 模拟 herdr agent list / pane list / agent prompt / notification 与 git。"""

    def __init__(self, agents: list[dict], panes: list[dict] | None = None,
                 focused: bool | None = False) -> None:
        self.agents = agents
        self.panes = panes if panes is not None else [
            {"pane_id": "wQ:p1", "focused": focused}]
        self.calls: list[list[str]] = []
        self.notify_calls: list[tuple] = []

    def __call__(self, argv, **_kwargs):
        self.calls.append(list(argv))
        if argv[:3] == ["herdr", "agent", "list"]:
            return mock.Mock(returncode=0, stderr="", stdout=json.dumps(
                {"result": {"agents": self.agents}}))
        if argv[:3] == ["herdr", "pane", "list"]:
            return mock.Mock(returncode=0, stderr="", stdout=json.dumps(
                {"result": {"panes": self.panes}}))
        if argv[:2] == ["git", "-C"]:
            return mock.Mock(returncode=0, stdout=".git\n", stderr="")
        if argv[:3] == ["herdr", "notification", "show"]:
            self.notify_calls.append(tuple(argv[3:]))
            return mock.Mock(returncode=0, stdout="", stderr="")
        return mock.Mock(returncode=0, stdout="", stderr="")

    def prompt_calls(self) -> list[list[str]]:
        return [call for call in self.calls
                if call[:3] == ["herdr", "agent", "prompt"]]


# —— B1：同项目直连注入链 ——

class SameProjectInjectTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name).resolve()
        self.repo = self.base / "proj"
        (self.repo / ".crew" / "runtime").mkdir(parents=True)
        self.crew = self.repo / ".crew" / "runtime"

    def _agent(self, cwd: Path | None = None) -> dict:
        return {"name": TARGET, "cwd": str(cwd or self.repo), "pane_id": "wQ:p1"}

    def _push(self, fake: FakeHerdr, receipt: dict, *,
              to: str = TARGET, target_runtime: str = "auto") -> dict:
        with mock.patch.object(cm.subprocess, "run", side_effect=fake):
            result = cm.write_receipt(
                self.crew, receipt, to=to,
                target_runtime=target_runtime, push=True)
        return result["push"]  # 投递结果在 push 键下

    def test_claude_to_claude_same_project_injects(self):
        fake = FakeHerdr([self._agent()])
        result = self._push(fake, make_receipt(runtime="claude"))
        self.assertEqual("herdr", result["delivery"], result)
        self.assertEqual("same-project", result.get("runtime"))
        self.assertEqual("herdr-prompt", result.get("delivery_runtime"))
        self.assertEqual(1, len(fake.prompt_calls()), fake.calls)
        self.assertEqual(TARGET, fake.prompt_calls()[0][3])

    def test_claude_sender_to_qoder_target_same_project_injects(self):
        # 收件方是 qoder kind 工位（herdr agent list 不区分 kind；同项目即注入）
        fake = FakeHerdr([self._agent()])
        result = self._push(fake, make_receipt(runtime="claude"))
        self.assertEqual("herdr", result["delivery"])
        self.assertEqual(1, len(fake.prompt_calls()))

    def test_focused_target_falls_back_no_injection(self):
        fake = FakeHerdr([self._agent()], focused=True)
        result = self._push(fake, make_receipt())
        self.assertEqual("inbox_fallback", result["delivery"])
        self.assertEqual([], fake.prompt_calls())

    def test_cross_project_stays_notification(self):
        other = self.base / "other-proj"
        (other / ".crew" / "runtime").mkdir(parents=True)
        fake = FakeHerdr([self._agent(cwd=other)])
        result = self._push(fake, make_receipt())
        self.assertEqual("notification", result["delivery"])
        self.assertEqual([], fake.prompt_calls())

    def test_explicit_cross_runtime_stays_notification(self):
        fake = FakeHerdr([self._agent()])
        result = self._push(fake, make_receipt(runtime="claude"),
                            target_runtime="qoder")
        self.assertEqual("notification", result["delivery"], result)
        self.assertEqual([], fake.prompt_calls())

    def test_qoder_sender_same_project_still_injects(self):
        fake = FakeHerdr([self._agent()])
        result = self._push(fake, make_receipt(runtime="qoder"))
        self.assertEqual("herdr", result["delivery"])
        self.assertEqual(1, len(fake.prompt_calls()))

    def test_done_receipt_same_project_notifies_without_injection(self):
        """2.2.34 回执即报告：done 默认只落 inbox + 通知，不注入 pane。"""
        fake = FakeHerdr([self._agent()])
        result = self._push(fake, make_receipt(status="done"))
        self.assertEqual("notification", result["delivery"], result)
        self.assertEqual([], fake.prompt_calls())
        self.assertTrue(result["ok"])


# —— to 字段：写入与归属 ——

class ReceiptToFieldTest(unittest.TestCase):
    def test_build_receipt_records_to_when_given(self):
        receipt = make_receipt(to=TARGET)
        self.assertEqual(TARGET, receipt.get("to"))
        receipt = make_receipt()
        self.assertNotIn("to", receipt)  # 可选：不给不落，旧口径不变

    def test_match_owner_prefers_exact_to(self):
        receipt = make_receipt(to=TARGET)
        self.assertTrue(cg.Guard._match_unconsumed_owner(receipt, TARGET))
        self.assertFalse(cg.Guard._match_unconsumed_owner(receipt, "other-worker"))

    def test_match_owner_falls_back_without_to(self):
        receipt = make_receipt(work_slot=f"{TARGET}（claude 工位，保留至 21:00）")
        self.assertNotIn("to", receipt)
        self.assertTrue(cg.Guard._match_unconsumed_owner(receipt, TARGET))
        self.assertFalse(cg.Guard._match_unconsumed_owner(receipt, "other-worker"))

    def test_match_owner_excludes_sender_self(self):
        receipt = make_receipt(from_=TARGET, to=TARGET)
        self.assertFalse(cg.Guard._match_unconsumed_owner(receipt, TARGET))


# —— B2：guard 未消费唤醒桶 ——

class UnconsumedWakeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name).resolve()
        self.root = self.base / "proj"
        self.crew = self.root / ".crew" / "runtime"
        self.inbox = self.crew / "inbox"
        self.inbox.mkdir(parents=True)
        self.now = [1_000_000.0]
        self.logs: list[str] = []
        self.prompt_calls: list[tuple[str, str]] = []
        self.notify_calls: list[tuple[str, str]] = []

    def make_guard(self, **overrides) -> cg.Guard:
        kwargs = dict(
            root=self.root,
            crew_dir=self.crew,
            helm="crew-helm-live",
            clock=lambda: self.now[0],
            list_agents=lambda: [],
            list_panes=lambda: [{"pane_id": "wQ:p1", "focused": False}],
            prompt=lambda name, message: (
                self.prompt_calls.append((name, message)) or True),
            notify=lambda title, body: (
                self.notify_calls.append((title, body)) or True),
            stuck_detect=lambda agents, now: [],
            # T228：默认输入区为空；可信草稿/不可信读屏用例显式覆盖。
            prompt_box_state=lambda _target: {
                "verdict": "empty", "reason": "empty_input",
                "samples": 1, "evidence": {}},
            send_keys=lambda _pane, _keys: True,
            pause=lambda _seconds: None,
            log_fn=self.logs.append,
        )
        kwargs.update(overrides)
        return cg.Guard(**kwargs)

    def agent(self, name: str, status: str = "idle") -> dict:
        # cwd 用非 /tmp 路径：is_probe_agent 按 /tmp cwd 判探针（真机工位不在
        # /tmp；夹具 root 在 tempfile 下会被误判，故虚构路径）
        return {"name": name, "agent_status": status, "pane_id": "wQ:p1",
                "cwd": "/home/fixture/proj"}

    def write_receipt(self, rid: str, *, to: str = "", work_slot: str = "",
                      status: str = "done", sender: str = "patch-2232-firstmate",
                      age_seconds: int = 600) -> None:
        # ts 相对当前测试时钟，供 T148 龄期判定（默认 10 分钟前，已到龄）。
        stamp = datetime.fromtimestamp(
            self.now[0] - age_seconds, timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ")
        receipt = {
            "receipt_id": rid, "from": sender, "runtime": "claude",
            "task": "patch-2232/03-C", "status": status, "commit": "",
            "changed_files": [], "evidence": [], "work_slot": work_slot,
            "findings": [], "summary": "测试回执", "ts": stamp,
        }
        if to:
            receipt["to"] = to
        (self.inbox / f"{rid}.json").write_text(
            json.dumps(receipt, ensure_ascii=False), encoding="utf-8")

    def agent_log_actions(self) -> list[str]:
        path = self.crew / "agent-log.jsonl"
        if not path.exists():
            return []
        return [json.loads(line).get("action") for line in
                path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def write_refused(self, target: str, ts: str = "2026-11-14T10:00:00Z") -> None:
        row = {"ts": ts, "action": "prompt", "agent": target, "result": "refused",
               "delivery": "none", "task": "patch-2232/03-C"}
        with open(self.crew / "agent-log.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    def settle_idle(self, guard: cg.Guard, agents: list[dict], rounds: int = 3):
        """推进轮次使工位 idle 时长 ≥300s（每轮 +120s）。"""
        for _ in range(rounds):
            guard._track_agent_idle(agents, self.now[0])
            self.now[0] += 120
        guard._track_agent_idle(agents, self.now[0])

    def test_unread_receipt_wakes_idle_worker_with_fixed_template(self):
        self.write_receipt("r-b2-1", to="proj-worker-1")
        guard = self.make_guard()
        agents = [self.agent("proj-worker-1")]
        self.settle_idle(guard, agents)
        guard._scan_unconsumed_wake(agents, self.now[0])
        self.assertEqual(1, len(self.prompt_calls))
        name, message = self.prompt_calls[0]
        self.assertEqual("proj-worker-1", name)
        self.assertIn("[guard 未消费唤醒]", message)      # 固定模板
        self.assertIn("r-b2-1", message)                  # 清单拼接
        self.assertIn("crew msg ls --unread", message)  # 消费指引

    def test_refused_prompt_wakes_target_when_idle(self):
        self.write_refused("proj-worker-1")
        guard = self.make_guard()
        agents = [self.agent("proj-worker-1")]
        self.settle_idle(guard, agents)
        guard._scan_unconsumed_wake(agents, self.now[0])
        self.assertEqual(1, len(self.prompt_calls))
        self.assertIn("被拒派单", self.prompt_calls[0][1])

    def test_focused_worker_with_trusted_draft_deferred_not_injected(self):
        # T228：聚焦只审计；输入区可信草稿才延后。
        self.write_receipt("r-b2-2", to="proj-worker-1")
        guard = self.make_guard(
            list_panes=lambda: [{"pane_id": "wQ:p1", "focused": True}])
        guard.prompt_box_state = lambda _target: {
            "verdict": "content", "reason": "preview_non_empty",
            "samples": 1, "evidence": {}}
        agents = [self.agent("proj-worker-1")]
        self.settle_idle(guard, agents)
        guard._scan_unconsumed_wake(agents, self.now[0])
        self.assertEqual([], self.prompt_calls)
        self.assertTrue(any("延后" in line for line in self.logs), self.logs)

    def test_focused_worker_empty_input_injected(self):
        # T228：focused=true 不再挡，输入区 empty 即注入。
        self.write_receipt("r-b2-2e", to="proj-worker-1")
        guard = self.make_guard(
            list_panes=lambda: [{"pane_id": "wQ:p1", "focused": True}])
        guard.prompt_box_state = lambda _target: {
            "verdict": "empty", "reason": "empty_input", "samples": 1,
            "evidence": {}}
        agents = [self.agent("proj-worker-1")]
        self.settle_idle(guard, agents)
        guard._scan_unconsumed_wake(agents, self.now[0])
        self.assertEqual(1, len(self.prompt_calls))

    def test_same_receipt_wakes_only_once(self):
        self.write_receipt("r-b2-3", to="proj-worker-1")
        guard = self.make_guard()
        agents = [self.agent("proj-worker-1")]
        self.settle_idle(guard, agents)
        guard._scan_unconsumed_wake(agents, self.now[0])
        self.now[0] += 600
        guard._scan_unconsumed_wake(agents, self.now[0])  # 第二轮同条目不再叫
        self.assertEqual(1, len(self.prompt_calls))

    def test_state_survives_guard_restart(self):
        self.write_receipt("r-b2-4", to="proj-worker-1")
        guard = self.make_guard()
        agents = [self.agent("proj-worker-1")]
        self.settle_idle(guard, agents)
        guard._scan_unconsumed_wake(agents, self.now[0])
        self.assertEqual(1, len(self.prompt_calls))
        # 重启：新实例从 guard.state.json 恢复，已叫条目不重叫（挂起不丢）
        guard2 = self.make_guard()
        guard2._restore_unconsumed()
        guard2._track_agent_idle(agents, self.now[0])
        self.now[0] += 600
        guard2._track_agent_idle(agents, self.now[0])
        guard2._scan_unconsumed_wake(agents, self.now[0])
        self.assertEqual(1, len(self.prompt_calls))

    def test_unmatched_receipt_skipped_and_logged(self):
        self.write_receipt("r-b2-5")  # 无 to、work_slot 不含任何工位名
        guard = self.make_guard()
        agents = [self.agent("proj-worker-1")]
        self.settle_idle(guard, agents)
        guard._scan_unconsumed_wake(agents, self.now[0])
        self.assertEqual([], self.prompt_calls)
        self.assertTrue(any("无在册归属" in line for line in self.logs), self.logs)

    def test_working_worker_not_woken(self):
        self.write_receipt("r-b2-6", to="proj-worker-1")
        guard = self.make_guard()
        agents = [self.agent("proj-worker-1", status="working")]
        guard._track_agent_idle(agents, self.now[0])
        self.now[0] += 600
        guard._scan_unconsumed_wake(agents, self.now[0])
        self.assertEqual([], self.prompt_calls)

    def test_helm_role_and_prefix_excluded_firstmate_wakeable(self):
        (self.crew / "dispatch-agents.json").write_text(json.dumps({
            "crew-helm-drift": {"role": "helm"},
            "proj-firstmate": {"role": "firstmate"},
        }), encoding="utf-8")
        self.write_receipt("r-b2-7", to="crew-helm-drift")
        self.write_receipt("r-b2-8", to="helm-legacy-name")   # 前缀兜底
        self.write_receipt("r-b2-9", to="proj-firstmate")     # firstmate 可叫
        guard = self.make_guard()
        agents = [self.agent("crew-helm-drift"), self.agent("helm-legacy-name"),
                  self.agent("proj-firstmate")]
        self.settle_idle(guard, agents)
        guard._scan_unconsumed_wake(agents, self.now[0])
        self.assertEqual([("proj-firstmate", self.prompt_calls[0][1])],
                         self.prompt_calls)

    def test_helm_to_receipt_wakes_idle_helm(self):
        """P1/B2：未读回执 to==helm 且总舵空闲 → 作为叫醒理由走 _wake。"""
        self.write_receipt("r-b2-helm", to="crew-helm-live")
        guard = self.make_guard()
        agents = [self.agent("crew-helm-live")]
        # 生产调用形态：workers 不含总舵，all_agents 含总舵。
        guard._scan_unconsumed_wake([], self.now[0], all_agents=agents)
        self.assertEqual(1, len(self.prompt_calls))  # 统一 inject
        self.assertIn("r-b2-helm", self.prompt_calls[0][1])
        self.assertTrue(
            any("未消费回执" in line for line in self.logs), self.logs)
        self.assertFalse(any("无在册归属" in line for line in self.logs))

    def test_helm_to_receipt_waits_while_helm_working(self):
        """T233：working 硬门 → 落 inbox 通知，不注入。"""
        self.write_receipt("r-b2-helm-w", to="crew-helm-live")
        guard = self.make_guard()
        agents = [self.agent("crew-helm-live", status="working")]
        guard._scan_unconsumed_wake(agents, self.now[0])
        self.assertEqual(1, len(self.notify_calls))
        self.assertTrue(any("未消费回执" in body
                            for _title, body in self.notify_calls))
        self.assertEqual([], self.prompt_calls)
        self.assertFalse(any("无在册归属" in line for line in self.logs))

    def test_helm_receipt_age_threshold_defers_recent(self):
        """T148/2.2.94：done 默认 2 分钟、blocked/captain 固定 1 分钟。"""
        self.write_receipt("r-t148-age", to="crew-helm-live", age_seconds=60)
        self.write_receipt("r-t148-blocked-age", to="crew-helm-live",
                           status=" Blocked ", age_seconds=59)
        self.write_receipt("r-t148-captain-age", to="crew-helm-live",
                           status="captain", age_seconds=59)
        guard = self.make_guard()
        agents = [self.agent("crew-helm-live")]
        # 直调 _scan_unconsumed_wake 模拟每轮：重置 run_once 才会清的 owner。
        guard.round_wake_owner = None
        # done 60s < 120s；blocked/captain 59s < 60s：均不叫。
        guard._scan_unconsumed_wake([], self.now[0], all_agents=agents)
        self.assertEqual([], self.prompt_calls)
        self.now[0] += 1  # blocked/captain 达 60s
        guard.round_wake_owner = None
        guard._scan_unconsumed_wake([], self.now[0], all_agents=agents)
        self.assertEqual(1, len(self.prompt_calls))
        body = self.prompt_calls[0][1]
        self.assertIn("r-t148-blocked-age", body)
        self.assertIn("r-t148-captain-age", body)
        self.assertNotIn("r-t148-age", body)
        self.now[0] += 59  # done 达 120s
        guard.round_wake_owner = None
        guard._scan_unconsumed_wake([], self.now[0], all_agents=agents)
        self.assertEqual(2, len(self.prompt_calls))
        self.assertIn("r-t148-age", self.prompt_calls[1][1])

    def test_helm_receipt_status_filter(self):
        """T148：未读 done/blocked/captain 叫醒；processed 等非行动态忽略。"""
        self.write_receipt("r-t148-done", to="crew-helm-live", status="done")
        self.write_receipt("r-t148-blocked", to="crew-helm-live", status="blocked")
        self.write_receipt("r-t148-captain", to="crew-helm-live", status="captain")
        self.write_receipt("r-t148-proc", to="crew-helm-live", status="processed")
        guard = self.make_guard()
        agents = [self.agent("crew-helm-live")]
        guard._scan_unconsumed_wake([], self.now[0], all_agents=agents)
        self.assertEqual(1, len(self.prompt_calls))
        body = self.prompt_calls[0][1]
        for rid in ("r-t148-done", "r-t148-blocked", "r-t148-captain"):
            self.assertIn(rid, body)
        self.assertNotIn("r-t148-proc", body)

    def test_helm_receipt_self_receipt_ignored(self):
        """T148：helm 自己发出的回执不在叫醒范围。"""
        self.write_receipt("r-t148-self", to="crew-helm-live",
                           sender="crew-helm-live")
        guard = self.make_guard()
        agents = [self.agent("crew-helm-live")]
        guard._scan_unconsumed_wake([], self.now[0], all_agents=agents)
        self.assertEqual([], self.notify_calls)

    def test_helm_receipt_injects_once_per_receipt_id(self):
        """T209：同一 receipt_id 成功注入一次后不再重叫（无退避重投）。"""
        self.write_receipt("r-t148-rep", to="crew-helm-live")
        guard = self.make_guard()
        agents = [self.agent("crew-helm-live")]
        guard._scan_unconsumed_wake([], self.now[0], all_agents=agents)
        guard._scan_unconsumed_wake([], self.now[0] + 599, all_agents=agents)
        guard._scan_unconsumed_wake([], self.now[0] + 600, all_agents=agents)
        self.assertEqual(1, len(self.prompt_calls))

    def test_helm_receipt_stops_after_read(self):
        """T148：回执标读后停止叫醒，agent-log 记 clear。"""
        self.write_receipt("r-t148-stop", to="crew-helm-live")
        guard = self.make_guard()
        agents = [self.agent("crew-helm-live")]
        guard._scan_unconsumed_wake([], self.now[0], all_agents=agents)
        (self.crew / "inbox-read-cursor.json").write_text(
            json.dumps({"read": {"r-t148-stop": "2026-12-01T00:00:00Z"}}),
            encoding="utf-8")
        guard._scan_unconsumed_wake([], self.now[0] + 700, all_agents=agents)
        self.assertEqual(1, len(self.prompt_calls))
        self.assertIn("wake-receipt-clear", self.agent_log_actions())

    def test_helm_receipt_wake_logs_agent_log(self):
        """T148：叫醒落 agent-log：action=wake-receipt + receipt_id/数量/龄期。"""
        self.write_receipt("r-t148-log", to="crew-helm-live")
        guard = self.make_guard()
        agents = [self.agent("crew-helm-live")]
        guard._scan_unconsumed_wake([], self.now[0], all_agents=agents)
        rows = [json.loads(line) for line in
                (self.crew / "agent-log.jsonl").read_text(
                    encoding="utf-8").splitlines() if line.strip()]
        row = next(r for r in rows if r.get("action") == "wake-receipt")
        self.assertEqual("crew-helm-live", row.get("agent"))
        self.assertEqual(1, row.get("count"))
        self.assertIn("r-t148-log", row.get("receipt_id"))
        self.assertGreaterEqual(row.get("ageMinutes"), 10)

    def test_helm_receipt_wake_updates_global_cooldown(self):
        """T148：叫醒后更新全局冷却，与空闲兜底同轮去重。"""
        self.write_receipt("r-t148-cd", to="crew-helm-live")
        guard = self.make_guard()
        agents = [self.agent("crew-helm-live")]
        guard._scan_unconsumed_wake([], self.now[0], all_agents=agents)
        self.assertEqual(self.now[0], guard.last_wake_at)

    def test_queue_max_bounds_candidates(self):
        for i in range(cg.UNCONSUMED_QUEUE_MAX + 5):
            self.write_receipt(f"r-b2-q{i}", to="proj-worker-1")
        guard = self.make_guard()
        agents = [self.agent("proj-worker-1")]
        self.settle_idle(guard, agents)
        guard._scan_unconsumed_wake(agents, self.now[0])
        self.assertEqual(1, len(self.prompt_calls))
        # 清单行数受队列上限约束
        self.assertEqual(cg.UNCONSUMED_QUEUE_MAX,
                         self.prompt_calls[0][1].count("- 回执 ")
                         + self.prompt_calls[0][1].count("- 被拒派单"))

    def test_read_cursor_excludes_consumed_receipts(self):
        self.write_receipt("r-b2-c1", to="proj-worker-1")
        (self.crew / "inbox-read-cursor.json").write_text(json.dumps(
            {"read": {"r-b2-c1": "2026-11-14T00:00:00Z"}}), encoding="utf-8")
        guard = self.make_guard()
        agents = [self.agent("proj-worker-1")]
        self.settle_idle(guard, agents)
        guard._scan_unconsumed_wake(agents, self.now[0])
        self.assertEqual([], self.prompt_calls)  # 已标读不叫


if __name__ == "__main__":
    unittest.main(verbosity=2)
