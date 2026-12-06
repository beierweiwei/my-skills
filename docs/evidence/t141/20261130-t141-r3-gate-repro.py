#!/usr/bin/env python3
"""T141 第3轮复核复现（来源复核 r2 独立脚本，路径改为相对证据目录）。

覆盖：
A. 安全门：审批+聚焦/仅聚焦/仅审批 → stallPrompts=0、有 stall-skip、无 stall-inject；
   解除后立即注入且 retry=1（defer 不耗重试）；clean → 注入 1。
B. 首报后停摆 → 仍催；工作回执 → 不催。
C. 首报识别误伤风险：工作回执含「交接」关键词 → 被误判为首报而催；
   首报带 evidence 但不含关键词 → 被误判为工作回执而不催。
D. 审计：stall-detect / stall-skip / stall-inject / stall-escalate 落 agent-log。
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


def build(*, stuck=False, focused=False):
    tmp = tempfile.TemporaryDirectory()
    base = Path(tmp.name)
    root, crew = base / "repo", base / "crew"
    (crew / "inbox").mkdir(parents=True)
    (root / ".planning").mkdir(parents=True)
    name = "worker-x"
    now = [1_000_000.0]
    (crew / "agent-log.jsonl").write_text(
        json.dumps({"ts": iso(now[0]), "action": "start", "agent": name,
                    "result": "ok"}) + "\n", encoding="utf-8")
    registry = {name: {"role": "builder", "pane": "wQ:p1"}}
    (crew / "dispatch-agents.json").write_text(json.dumps(registry), encoding="utf-8")
    ctx = {"prompts": [], "notifies": [],
           "panes": [{"pane_id": "wQ:p1", "focused": focused}],
           "stuck": ([{"agent": name, "call_id": "c1"}] if stuck else [])}
    agent = {"name": name, "agent_status": "done", "pane_id": "wQ:p1",
             "cwd": "/home/fixture/proj", "completion_seq": 10}
    guard = cg.Guard(
        root=root, crew_dir=crew, helm="helm-1", interval=120,
        clock=lambda: now[0], list_agents=lambda: [dict(agent)],
        list_panes=lambda: [dict(p) for p in ctx["panes"]],
        prompt=lambda n, m: (ctx["prompts"].append(n) or True),
        notify=lambda t, b: (ctx["notifies"].append(t) or True),
        stuck_detect=lambda a, n: [dict(i) for i in ctx["stuck"]],
        pause=lambda s: None, log_fn=lambda m: None,
    )

    def scan(at):
        now[0] = at
        guard._scan_stalled_workers([agent], registry, now[0])

    def audit(action):
        rows = [json.loads(l) for l in
                (crew / "agent-log.jsonl").read_text(encoding="utf-8").splitlines() if l]
        return [r for r in rows if r.get("action") == action]

    def receipt(**kw):
        row = {"receipt_id": "r-1", "from": name, "runtime": "claude",
               "task": "T141", "status": "done", "ts": iso(now[0]),
               "changed_files": [], "evidence": [], "summary": "首报"}
        row.update(kw)
        (crew / "inbox" / "r-1.json").write_text(json.dumps(row), encoding="utf-8")

    return tmp, guard, ctx, scan, audit, receipt


def case_gate(label, *, stuck, focused):
    tmp, guard, ctx, scan, audit, _ = build(stuck=stuck, focused=focused)
    t0 = 1_000_000.0
    scan(t0)                      # 观察起点
    scan(t0 + 190)                # 到点：应 defer
    deferred = len(ctx["prompts"])
    # 解除 defer，再给一轮 → 应从 retry=1 开始立即注入
    if stuck:
        ctx["stuck"] = []
    ctx["panes"] = [{"pane_id": "wQ:p1", "focused": False}]
    scan(t0 + 200)
    injected = len(ctx["prompts"])
    retries = [r.get("retry") for r in audit("stall-inject")]
    out = {"case": label, "deferredPrompts": deferred,
           "afterClearPrompts": injected, "injectRetry": retries,
           "skipRows": len(audit("stall-skip")),
           "detectRows": len(audit("stall-detect"))}
    tmp.cleanup()
    return out


def case_clean():
    tmp, guard, ctx, scan, audit, _ = build()
    t0 = 1_000_000.0
    scan(t0); scan(t0 + 190)
    first_due = len(ctx["prompts"])
    scan(t0 + 380); scan(t0 + 570)
    out = {"case": "clean", "firstDuePrompts": first_due,
           "stallPrompts": len(ctx["prompts"]),
           "escalate": len(audit("stall-escalate")),
           "inject": len(audit("stall-inject")), "detect": len(audit("stall-detect"))}
    tmp.cleanup()
    return out


def case_receipt(label, *, task="T141", summary="完成", evidence=None,
                 changed_files=None, kind=None):
    tmp, guard, ctx, scan, audit, receipt = build()
    t0 = 1_000_000.0
    scan(t0)
    kw = {"task": task, "summary": summary}
    if evidence is not None:
        kw["evidence"] = evidence
    if changed_files is not None:
        kw["changed_files"] = changed_files
    if kind:
        kw["kind"] = kind
    receipt(ts=iso(t0 + 60), **kw)
    scan(t0 + 190); scan(t0 + 380)
    out = {"case": label, "stallPrompts": len(ctx["prompts"])}
    tmp.cleanup()
    return out


def main() -> int:
    results = [
        case_gate("pending-approval+focused", stuck=True, focused=True),
        case_gate("focused-only", stuck=False, focused=True),
        case_gate("pending-approval-only", stuck=True, focused=False),
        case_clean(),
        case_receipt("first-report", task="T141 首报",
                     summary="首报：已读完角色与工单", kind="ops"),
        case_receipt("work-receipt", summary="完成",
                     changed_files=["scripts/x.py"], evidence=["commit:abc1234"]),
        case_receipt("work-receipt-with-keyword-风险", summary="交接完成，改动见 commit",
                     changed_files=["scripts/x.py"]),
        case_receipt("first-report-with-evidence-风险", summary="已读完角色与工单，待办如下",
                     evidence=["unit"]),
    ]
    ok_gate = all(r.get("deferredPrompts") == 0 and r.get("afterClearPrompts") == 1
                  and r.get("injectRetry") == [1] for r in results[:3])
    ok_clean = (results[3]["firstDuePrompts"] == 1
                and results[3]["stallPrompts"] == 2
                and results[3]["escalate"] == 1)
    ok_first = results[4]["stallPrompts"] >= 1
    ok_work = results[5]["stallPrompts"] == 0
    risks = [{"case": results[6]["case"], "stallPrompts": results[6]["stallPrompts"]},
             {"case": results[7]["case"], "stallPrompts": results[7]["stallPrompts"]}]
    print(json.dumps({"ok": ok_gate and ok_clean and ok_first and ok_work,
                      "gateOk": ok_gate, "cleanOk": ok_clean,
                      "firstReportStillReinjected": ok_first,
                      "workReceiptSuppresses": ok_work,
                      "riskCases": risks, "cases": results},
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
