#!/usr/bin/env python3
"""T141 r3 验收：用真实 inbox 全量跑工作回执分类。

口径（r3 P1-1/P2-1）：
- 有 changed_files / commit / evidence 任一 → 工作回执（不因摘要关键词否决）；
- 无交付证据 → 非工作回执（首报/就位类明确不算；无证据畸形 done 同样保守不计）。

断言：
- 带交付证据却被判非工作回执 = 0（含「证据+首报/交接等关键词」）；
- 工作回执被误催 = 0（分类为工作回执的条数与带证据条数一致，催办判定同源）；
- 无证据首报类全部判非工作回执（首报后停仍可催）。

复跑：python3 docs/evidence/t141/20261130-t141-r3-inbox-classify.py \
        [--inbox /home/wjj/projects/crew-orchestrator/.git/crew/inbox]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

TESTS = (Path(__file__).resolve().parents[3]
         / "repos/local/engineering/agent-crew/scripts/tests")
sys.path.insert(0, str(TESTS))
from t141_t104_helpers import cg  # noqa: E402

DEFAULT_INBOX = Path("/home/wjj/projects/crew-orchestrator/.git/crew/inbox")
KEYWORDS = ("首报", "就位", "接手", "上岗", "交接")


def has_evidence(receipt: dict) -> bool:
    return bool(receipt.get("changed_files")
                or str(receipt.get("commit") or "").strip()
                or receipt.get("evidence"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--inbox", default=str(DEFAULT_INBOX))
    args = parser.parse_args()
    inbox = Path(args.inbox)
    rows = []
    for path in sorted(inbox.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        text = f"{data.get('task') or ''} {data.get('summary') or ''}"
        rows.append({
            "id": str(data.get("receipt_id") or path.stem),
            "evidence": has_evidence(data),
            "keyword": any(mark in text for mark in KEYWORDS),
            "work": cg.Guard._is_work_receipt(data),
        })
    evidence_rows = [row for row in rows if row["evidence"]]
    evidence_keyword = [row for row in evidence_rows if row["keyword"]]
    keyword_no_evidence = [row for row in rows
                           if row["keyword"] and not row["evidence"]]
    evidence_but_not_work = [row for row in evidence_rows if not row["work"]]
    work_but_no_evidence = [row for row in rows
                            if row["work"] and not row["evidence"]]
    keyword_no_evidence_counted = [row for row in keyword_no_evidence
                                   if row["work"]]
    result = {
        "ok": (not evidence_but_not_work
               and not work_but_no_evidence
               and not keyword_no_evidence_counted
               and len(evidence_rows) == len([r for r in rows if r["work"]])),
        "inbox": str(inbox),
        "total": len(rows),
        "withEvidence": len(evidence_rows),
        "withEvidenceAndKeyword": len(evidence_keyword),
        "evidenceButNotWork": len(evidence_but_not_work),
        "workButNoEvidence": len(work_but_no_evidence),
        "keywordNoEvidence": len(keyword_no_evidence),
        "keywordNoEvidenceCountedAsWork": len(keyword_no_evidence_counted),
        "samplesEvidenceWithKeyword": [row["id"] for row in evidence_keyword[:5]],
    }
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
