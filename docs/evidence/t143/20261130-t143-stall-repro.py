#!/usr/bin/env python3
"""T143 原故障复现 + 修复对照（隔离夹具，真实回执形态；round-3）。

夹具根模拟「真实项目根」：首报文件真实写入 `.planning/portfolio/evidence/`
（与现役 verify244/ops-55/release244-canary 首报同形态）。用例：
A 真实首报形态（kind=ops/review/audit，changed_files/evidence 指向存在的首报
  文件）→ 首注入后第一条回执＝首报只认 commit/非证据改动 → 应催（原目标）。
B 完工回执早于首条实际投递且带 commit（现役 crew-fix-t143 形态）→ 不催。
B2 无实际投递但已完工（首条回执带 commit）→ 不催。
C 首报之后以报告为唯一交付（verify/ops/review 完成回执，evidence 指向
  docs//.planning/ 内存在文件）→ 不催。
D 首报之后报告 evidence 落在允许目录外（存在但越界）→ 催（P2-1 自证面收窄）。
E 无首注入标记的旧派单（仅证据路径）→ 沿用证据优先，不催（兼容）。
每例给出 workReceipt/prompts/notifies 三列，并对照修复前基线。

运行：python3 docs/evidence/t143/20261130-t143-stall-repro.py
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SCRIPTS = REPO / "repos/local/engineering/agent-crew/scripts"
TESTS = SCRIPTS / "tests"
sys.path.insert(0, str(TESTS))
from t141_t104_helpers import cg as guard_new  # noqa: E402

# T143 修复前基线（2.2.44 定版）；冻结自历史提交，保证日后可复跑。
BASE_COMMIT = "daabce1"
REAL_INBOX = Path(
    "/home/wjj/projects/crew-orchestrator/.git/crew/inbox/"
    "20261130T123925Z-crew-verify244-d15162.json")
FALLBACK_RECEIPT = {
    "kind": "ops",
    "task": "release-2.2.44 验收首报",
    "summary": "验收工位已就位，能按工单对 2.2.44 做独立实跑核验",
    "changed_files": [
        ".planning/portfolio/evidence/20261130-crew-verify244-first-report.md"],
    "evidence": [
        ".planning/portfolio/evidence/20261130-crew-verify244-first-report.md"],
}
NAME = "worker-t143"
T0 = 1_000_000.0
FIRST_REPORT_FILE = ".planning/portfolio/evidence/20261130-first-report.md"
REPORT_FILE = ".planning/portfolio/evidence/20261130-verify.md"


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace(
        "+00:00", "Z")


def load_old_guard():
    proc = subprocess.run(
        ["git", "-C", str(REPO), "show",
         f"{BASE_COMMIT}:repos/local/engineering/agent-crew/scripts/crew-guard.py"],
        capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        return None
    tmp = tempfile.TemporaryDirectory()
    path = Path(tmp.name) / "crew_guard_old.py"
    path.write_text(proc.stdout, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("crew_guard_t143_old", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["crew_guard_t143_old"] = module
    spec.loader.exec_module(module)
    return tmp, module


def real_receipt_fields() -> dict:
    try:
        data = json.loads(REAL_INBOX.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return dict(FALLBACK_RECEIPT)
    return {key: data.get(key) for key in FALLBACK_RECEIPT}


def run_case(module, *, receipts: list[tuple[float, str, dict]],
             marker: bool = True, enqueue: bool = False,
             delivery_at: float | None = None,
             second_marker_at: float | None = None,
             files: tuple[str, ...] = ()) -> dict:
    tmp = tempfile.TemporaryDirectory()
    base = Path(tmp.name)
    root, crew = base / "repo", base / "crew"
    (crew / "inbox").mkdir(parents=True)
    (root / ".planning").mkdir(parents=True)
    for ref in files:
        path = root / ref
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("report\n", encoding="utf-8")
    log = crew / "agent-log.jsonl"
    rows = [{"ts": iso(T0), "action": "start", "agent": NAME, "result": "ok"}]
    if marker:
        rows.insert(0, {
            "ts": iso(T0), "action": "prompt", "agent": NAME,
            "role": "builder", "runtime": "claude",
            "delivery": "composed-agent", "focus": "first-inject",
            "kind": "first-report", "task": None, "result": "ok"})
    if second_marker_at is not None:
        rows.append({
            "ts": iso(second_marker_at), "action": "prompt", "agent": NAME,
            "role": "builder", "runtime": "claude",
            "delivery": "composed-agent", "focus": "first-inject",
            "kind": "first-report", "task": None, "result": "ok"})
    if enqueue:
        rows.append({"ts": iso(T0 + 10), "action": "prompt", "agent": NAME,
                     "role": "builder", "runtime": "claude",
                     "delivery": "queued", "focus": "deferred-first-report",
                     "task": "T143", "source": "enqueue", "result": "queued"})
    if delivery_at is not None:
        rows.append({"ts": iso(delivery_at), "action": "prompt",
                     "agent": NAME, "role": "builder", "runtime": "claude",
                     "task": "T143", "result": "ok", "queuedFlush": True})
    log.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows)
                   + "\n", encoding="utf-8")
    for offset, rid, fields in receipts:
        receipt_row = {"receipt_id": rid, "from": NAME, "runtime": "claude",
                       "status": "done", "task": "T143", "ts": iso(T0 + offset),
                       "changed_files": [], "evidence": []}
        receipt_row.update(fields)
        (crew / "inbox" / f"{rid}.json").write_text(
            json.dumps(receipt_row, ensure_ascii=False), encoding="utf-8")
    registry = {NAME: {"role": "builder", "pane": "wQ:p1"}}
    (crew / "dispatch-agents.json").write_text(
        json.dumps(registry), encoding="utf-8")
    prompts: list[str] = []
    notifies: list[str] = []
    agent = {"name": NAME, "agent_status": "done", "pane_id": "wQ:p1",
             "cwd": "/home/fixture/proj", "completion_seq": 10}
    guard = module.Guard(
        root=root, crew_dir=crew, helm="helm-1", interval=120,
        clock=lambda: T0, list_agents=lambda: [dict(agent)],
        list_panes=lambda: [{"pane_id": "wQ:p1", "focused": False}],
        prompt=lambda n, m: (prompts.append(n) or True),
        notify=lambda t, b: (notifies.append(t) or True),
        stuck_detect=lambda a, n: [],
        pause=lambda s: None, log_fn=lambda m: None,
    )
    if hasattr(guard, "_worker_receipt_state"):
        has_work, _blocked = guard._worker_receipt_state(
            NAME, T0, agent["cwd"])
    else:
        has_work = guard._worker_has_work_receipt(NAME, T0)
    for offset in (0, 190, 380, 570):
        guard._scan_stalled_workers([agent], registry, T0 + offset)
    tmp.cleanup()
    return {"workReceipt": has_work, "prompts": len(prompts),
            "notifies": len(notifies)}


def cases(real: dict) -> dict[str, dict]:
    first_shape = dict(real, changed_files=[FIRST_REPORT_FILE],
                       evidence=[FIRST_REPORT_FILE])
    first = (40, "r-first", first_shape)
    completion = (60, "r-work", dict(kind="work", commit="a4409ab",
                                     changed_files=[], evidence=[]))
    report = (60, "r-report", dict(kind="audit",
                                   evidence=[REPORT_FILE]))
    outside = (60, "r-report", dict(kind="audit",
                                    evidence=["assets/report.md"]))
    return {
        "A_ops_first_report_real_shape": dict(
            receipts=[(40, "r-first", first_shape)],
            files=(FIRST_REPORT_FILE,)),
        "A_review_first_report_real_shape": dict(
            receipts=[(40, "r-first", dict(first_shape, kind="review"))],
            files=(FIRST_REPORT_FILE,)),
        "A_audit_first_report_real_shape": dict(
            receipts=[(40, "r-first", dict(first_shape, kind="audit"))],
            files=(FIRST_REPORT_FILE,)),
        "B_completion_before_delivery": dict(
            receipts=[completion], enqueue=True, delivery_at=T0 + 120),
        "B2_completion_no_delivery": dict(receipts=[completion]),
        "C_report_after_first_report": dict(
            receipts=[first, report], delivery_at=T0 + 30,
            files=(FIRST_REPORT_FILE, REPORT_FILE)),
        "D_report_outside_allowed_dirs": dict(
            receipts=[first, outside], delivery_at=T0 + 30,
            files=(FIRST_REPORT_FILE, "assets/report.md")),
        "E_legacy_no_marker": dict(
            receipts=[(60, "r-1", dict(first_shape, kind="ops"))],
            marker=False, delivery_at=T0 + 30),
    }


def main() -> int:
    loaded = load_old_guard()
    old = loaded[1] if loaded else None
    real = real_receipt_fields()
    specs = cases(real)
    new = {key: run_case(guard_new, **spec) for key, spec in specs.items()}
    out = {
        "realReceipt": real,
        "expectNew": {
            "A_ops_first_report_real_shape": {"workReceipt": False,
                                              "prompts": 2, "notifies": 1},
            "A_review_first_report_real_shape": {"workReceipt": False,
                                                 "prompts": 2,
                                                 "notifies": 1},
            "A_audit_first_report_real_shape": {"workReceipt": False,
                                                "prompts": 2, "notifies": 1},
            "B_completion_before_delivery": {"workReceipt": True,
                                             "prompts": 0, "notifies": 0},
            "B2_completion_no_delivery": {"workReceipt": True,
                                          "prompts": 0, "notifies": 0},
            "C_report_after_first_report": {"workReceipt": True,
                                            "prompts": 0, "notifies": 0},
            "D_report_outside_allowed_dirs": {"workReceipt": False,
                                              "prompts": 2, "notifies": 1},
            "E_legacy_no_marker": {"workReceipt": True,
                                   "prompts": 0, "notifies": 0},
        },
        "new": new,
    }
    ok = all(new[key] == expected
             for key, expected in out["expectNew"].items())
    if old is not None:
        old_cases = {
            "A_ops_first_report_real_shape": specs[
                "A_ops_first_report_real_shape"],
            "B_completion_before_delivery": specs[
                "B_completion_before_delivery"],
            "C_report_after_first_report": specs[
                "C_report_after_first_report"],
        }
        out["old"] = {key: run_case(old, **spec)
                      for key, spec in old_cases.items()}
        # 修复前：真实首报形态被当交付（0 催）＝原故障复现。
        ok = (ok and out["old"]["A_ops_first_report_real_shape"]["prompts"] == 0
              and out["old"]["B_completion_before_delivery"]["prompts"] == 0
              and out["old"]["C_report_after_first_report"]["prompts"] == 0)
        loaded[0].cleanup()
    print(json.dumps({"ok": ok, **out}, ensure_ascii=False, indent=1))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
