#!/usr/bin/env python3
"""T141 round-2 复核复现：停滞重投必须复用聚焦/审批 defer 门。

来源：复核回执 `20261130T045636Z-crew-reviewer-t141-42402a` 的
`/tmp/repro_t141_gate.py`；本版把断言改为修复后口径——
defer 场景 stallPrompts=0，clean 场景 stallPrompts=1。

复跑：python3 docs/evidence/t141/20261130-t141-r2-gate-repro.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

TESTS = (Path(__file__).resolve().parents[3]
         / "repos/local/engineering/agent-crew/scripts/tests")
sys.path.insert(0, str(TESTS))
from t141_t104_helpers import cg  # noqa: E402


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def run_case(label: str, *, stuck: bool, focused: bool) -> dict:
    tmp = tempfile.TemporaryDirectory()
    base = Path(tmp.name)
    root, crew = base / "repo", base / "crew"
    (crew / "inbox").mkdir(parents=True)
    (root / ".planning").mkdir(parents=True)
    now = [1_000_000.0]
    name = "worker-x"
    (crew / "agent-log.jsonl").write_text(
        json.dumps({"ts": iso(now[0]), "action": "start", "agent": name,
                    "result": "ok"}) + "\n", encoding="utf-8")
    registry = {name: {"role": "builder", "pane": "wQ:p1"}}
    (crew / "dispatch-agents.json").write_text(json.dumps(registry), encoding="utf-8")
    agent = {"name": name, "agent_status": "done", "pane_id": "wQ:p1",
             "cwd": "/home/fixture/proj", "completion_seq": 10}
    prompts: list = []
    stuck_detect = (lambda agents, n: [{"agent": name, "call_id": "c1"}]) if stuck else (lambda a, n: [])
    guard = cg.Guard(
        root=root, crew_dir=crew, helm="helm-1", interval=120,
        clock=lambda: now[0], list_agents=lambda: [dict(agent)],
        list_panes=lambda: [{"pane_id": "wQ:p1", "focused": focused}],
        prompt=lambda n, m: (prompts.append((n, m)) or True),
        notify=lambda t, b: True, stuck_detect=stuck_detect,
        pause=lambda s: None, log_fn=lambda m: None,
    )
    defer = guard._unconsumed_defer_reason(agent, now[0])
    guard._scan_stalled_workers([agent], registry, now[0])
    now[0] += 190
    guard._scan_stalled_workers([agent], registry, now[0])
    out = {"case": label, "deferReason": defer,
           "stallPrompts": len(prompts)}
    tmp.cleanup()
    return out


def main() -> int:
    cases = [
        run_case("pending-approval+focused", stuck=True, focused=True),
        run_case("focused-only", stuck=False, focused=True),
        run_case("pending-approval-only", stuck=True, focused=False),
        run_case("clean", stuck=False, focused=False),
    ]
    defer_cases = [c for c in cases if c["deferReason"]]
    clean_cases = [c for c in cases if not c["deferReason"]]
    ok = (all(c["stallPrompts"] == 0 for c in defer_cases)
          and all(c["stallPrompts"] == 1 for c in clean_cases))
    print(json.dumps({"ok": ok, "cases": cases}, ensure_ascii=False, indent=1))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
