"""T141/T104 测试共用基座（fixture 生成 + 隔离 Guard 实例）。

按文件直接运行（`python3 tests/test_*.py`）时脚本目录在 sys.path，
测试文件 `import t141_t104_helpers` 即可；不做包级导入假设。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import _support  # noqa: E402

TESTS_DIR = Path(__file__).resolve().parent
SCRIPTS = TESTS_DIR.parent
SKILL_ROOT = SCRIPTS
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


from crew_cli.docmodel import backlog_doc as backlog_doc  # noqa: E402,F401  # 转导出给 test_t104_backlog_noise

_spec = _support.spec_from_file_location(
    "crew_guard_t141_t104", SCRIPTS / "crew-guard.py")
cg = importlib.util.module_from_spec(_spec)
sys.modules["crew_guard_t141_t104"] = cg
_spec.loader.exec_module(cg)

TABLE_HEAD = ("| # | 目标 | P | 依赖 | 阻塞 |\n"
              "|---|------|---|---|---|\n")
EMPTY_STREAM = "# Task Plan: Empty\n\n## Phases\n"


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace(
        "+00:00", "Z")


def portfolio(rows: list[str]) -> str:
    return ("# Task Plan: 总览\n\n## Backlog\n\n" + TABLE_HEAD
            + "\n".join(rows) + "\n")


def row(ident: str, status: str) -> str:
    return f"| {ident} | 样例目标 {ident} | P2 | - | {status} |"


class GuardBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "repo"
        self.crew = Path(self._tmp.name) / "crew"
        (self.crew / "inbox").mkdir(parents=True)
        self.now = [1_000_000.0]
        self.prompts: list[tuple[str, str]] = []
        self.notifies: list[tuple[str, str]] = []
        self.logs: list[str] = []
        self.agents: list[dict] = []
        self.panes = [{"pane_id": "wQ:p1", "focused": False}]
        self.stuck: list[dict] = []

    def write_fixture(self, rows: list[str]) -> None:
        stream = self.root / ".planning" / "flow-a" / "task_plan.md"
        stream.parent.mkdir(parents=True, exist_ok=True)
        stream.write_text(EMPTY_STREAM, encoding="utf-8")
        plan = self.root / ".planning" / "portfolio" / "task_plan.md"
        plan.parent.mkdir(parents=True, exist_ok=True)
        plan.write_text(portfolio(rows), encoding="utf-8")
        (self.root / ".crew" / "runtime").mkdir(parents=True, exist_ok=True)
        (self.root / ".crew" / "orchestration.json").parent.mkdir(parents=True, exist_ok=True)
        (self.root / ".crew" / "orchestration.json").write_text(
            json.dumps({"guard": {"wakeMode": "interrupt",
                                  "helmMissingRounds": 60}}),
            encoding="utf-8")

    def make_guard(self) -> "cg.Guard":
        return cg.Guard(
            root=self.root,
            crew_dir=self.crew,
            helm="helm-1",
            interval=120,
            clock=lambda: self.now[0],
            list_agents=lambda: [dict(agent) for agent in self.agents],
            list_panes=lambda: [dict(pane) for pane in self.panes],
            prompt=lambda name, message: (
                self.prompts.append((name, message)) or True),
            notify=lambda title, body: (
                self.notifies.append((title, body)) or True),
            stuck_detect=lambda agents, now: [dict(item) for item in self.stuck],
            # T228：默认输入区为空，stall/未消费唤醒按主通道口径直接注入；
            # 需要可信草稿/不可信读屏的用例显式覆盖。
            prompt_box_state=lambda _target: {
                "verdict": "empty", "reason": "empty_input",
                "samples": 1, "evidence": {}},
            send_keys=lambda _pane, _keys: True,
            pause=lambda _seconds: None,
            log_fn=self.logs.append,
        )

    def write_start(self, name: str, ts: float) -> None:
        line = {"ts": iso(ts), "action": "start", "agent": name,
                "result": "ok"}
        with open(self.crew / "agent-log.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")

    def write_registry(self, name: str, role: str = "builder") -> dict:
        data = {name: {"role": role, "pane": "wQ:p1"}}
        (self.crew / "dispatch-agents.json").write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return data

    def write_receipt(self, name: str, ts: float,
                      rid: str = "r-1", *, task: str = "T141",
                      summary: str = "首报", changed_files: list[str] | None = None,
                      evidence: list[str] | None = None,
                      kind: str | None = None, commit: str = "",
                      status: str = "done",
                      completion: str | None = None,
                      review_commit: str = "") -> None:
        receipt = {"receipt_id": rid, "from": name, "runtime": "claude",
                   "task": task, "status": status, "ts": iso(ts),
                   "commit": commit,
                   "changed_files": list(changed_files or []),
                   "evidence": list(evidence or []),
                   "summary": summary}
        if kind:
            receipt["kind"] = kind
        if completion:
            receipt["completion"] = completion
        if review_commit:
            receipt["review_commit"] = review_commit
        (self.crew / "inbox" / f"{rid}.json").write_text(
            json.dumps(receipt, ensure_ascii=False), encoding="utf-8")

    def agent(self, name: str, status: str = "done",
              seq: int | None = 10,
              cwd: str = "/home/fixture/proj") -> dict:
        # cwd 用非 /tmp 虚拟路径：tempfile 下会被 is_probe_agent 误判为探针。
        entry = {"name": name, "agent_status": status,
                 "pane_id": "wQ:p1", "cwd": cwd}
        if seq is not None:
            entry["completion_seq"] = seq
        return entry
