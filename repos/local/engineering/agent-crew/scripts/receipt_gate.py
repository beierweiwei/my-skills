#!/usr/bin/env python3
"""回执闸门（W3：warn 观察片，只记录不拦不写；设计 v0.7 §3/§5/§7/§10）。

本切片职责：
- 解析回执新字段 `--ref/--completion/--kind`（含多引用），做格式与一致性检查
  （台账可读、引用存在、completion 合法、身份可解析、证据可验）；
- 产出 `{result, checks[], reasons[], wouldWriteBack, writeback[], ...}`，
  由 `crew-msg.py write_receipt` 写进回执 `gate` 字段与 `<crew-dir>/gate.log.jsonl`；
- 所有异常只记录：**不改 rc、不拒绝、不改 task_plan**；warn 计时只用于日志标注；
  不调用 `crew-backlog accept/decision`（属切片 5/6）。
- 直写 inbox 的纠正在切片 4（audit）；本模块提供 `evaluate_receipt()` 供后续直接调用。

result 取值（与设计判定表一致；warn 下仅记录）：
pass / pass-writeback / pass-partial / pass-idempotent / exempt /
pending-receiver / reject / unchecked / legacy。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # noqa: E402

import backlog_doc  # noqa: E402  # Backlog 状态词表/表解析唯一实现
import crew_identity  # noqa: E402  # 运行时身份解析
import crew_util  # noqa: E402  # 原子写/时间戳唯一实现
import plan_doc  # noqa: E402  # plan 文档解析

GATE_LOG_NAME = "gate.log.jsonl"
GATE_MODES = ("off", "warn", "enforce")
COMPLETIONS = ("complete", "partial", "none")
KINDS = ("work", "investigation", "ops", "design", "review", "scout", "audit")
EXEMPT_KINDS = frozenset(KINDS) - {"work"}
WRITEBACK_TEXT = "✅ 已完成（待总舵验收）"
# 证据文件结论头（与 doctor evidence.format 同口径；本模块为唯一实现）
EVIDENCE_FORMAT_KEYS = ("任务", "改了什么", "验证", "风险")
EVIDENCE_FORMAT_HEAD_LINES = 40
EVIDENCE_FORMAT_MARK = "evidence:format:warn"
IDEMPOTENT_STATUSES = frozenset((backlog_doc.DONE, backlog_doc.ACCEPTED,
                                 backlog_doc.ARCHIVED))
CONTRADICT_STATUSES = frozenset((backlog_doc.ARCHIVED_DUPLICATE,
                                 backlog_doc.HANDED))
REF_RE = re.compile(r"^(backlog|plan|cross):(.+)$")
TODO_RE = re.compile(r"^\s*-\s*\[\s\]\s*(.+)$")
TASK_ID_RE = re.compile(r"(?<![A-Za-z0-9])([A-Z]\d+)(?![A-Za-z0-9])")
TASK_TRAILER_RE = re.compile(r"^Task:\s*(\S+)", re.MULTILINE)


@dataclass
class GateOutcome:
    result: str = "pass"
    checks: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    would_write_back: bool = False
    writeback: list[dict] = field(default_factory=list)
    from_claimed: str = ""
    from_resolved: str = ""
    identity_source: str = ""
    project_id: str = ""

    def as_gate_field(self) -> dict:
        return {
            "result": self.result,
            "checks": list(self.checks),
            "reasons": list(self.reasons),
            "wouldWriteBack": bool(self.would_write_back),
            "wroteBack": False,
            "override": None,
            "resolver": None,
            "projectId": self.project_id,
            "fromClaimed": self.from_claimed,
            "fromResolved": self.from_resolved,
            "identitySource": self.identity_source,
            "checked_at": crew_util.utc_now(),
        }


def evidence_header_missing(text: str) -> list[str]:
    """证据文件头部（首个「## 附录」之前、上限 40 行）缺失的键。"""
    head_lines: list[str] = []
    for line in text.splitlines()[:EVIDENCE_FORMAT_HEAD_LINES]:
        if line.startswith("## 附录"):
            break
        head_lines.append(line)
    head = "\n".join(head_lines)
    return [key for key in EVIDENCE_FORMAT_KEYS if key not in head]


def main_worktree_root(start: Path) -> Path | None:
    """`git worktree list` 首项＝主 worktree 根（linked worktree 的共享真源）。"""
    try:
        proc = subprocess.run(
            ["git", "-C", str(start), "worktree", "list", "--porcelain"],
            text=True, capture_output=True, check=False, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    for line in proc.stdout.splitlines():
        if line.startswith("worktree "):
            raw = line[len("worktree "):].strip()
            return Path(raw).resolve() if raw else None
    return None


def resolve_gate_root(start: Path | None = None) -> Path | None:
    """项目根：优先主 worktree（linked worktree 内不读过期 `.planning` 副本）。

    主仓 `.planning` 缺失时 fail-open，回退到从 start 向上找 `.planning`
    或 git toplevel（设计 §3.5.1；T93）。
    """
    current = Path(start or Path.cwd()).resolve()
    main = main_worktree_root(current)
    if main is not None and (main / ".planning").is_dir():
        return main
    for candidate in (current, *current.parents):
        if (candidate / ".planning").is_dir():
            return candidate
    try:
        proc = subprocess.run(
            ["git", "-C", str(current), "rev-parse", "--show-toplevel"],
            text=True, capture_output=True, check=False, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode == 0 and proc.stdout.strip():
        return Path(proc.stdout.strip())
    return None


def load_gate_config(root: Path | None) -> dict:
    data: dict = {}
    if root is not None:
        try:
            parsed = json.loads(
                (Path(root) / ".planning/orchestration.json").read_text(
                    encoding="utf-8"))
            data = parsed if isinstance(parsed, dict) else {}
        except (OSError, ValueError):
            data = {}
    gate = data.get("receiptGate")
    gate = dict(gate) if isinstance(gate, dict) else {}
    config = {
        "mode": str(gate.get("mode") or "off"),
        "templateVersion": gate.get("templateVersion") or "",
        "warnStartedAt": gate.get("warnStartedAt") or "",
        "warnUntil": gate.get("warnUntil") or "",
        "portfolioDir": str(data.get("portfolioDir") or ".planning/portfolio"),
        "projectId": str(data.get("projectId") or ""),
    }
    backlog = data.get("backlog") if isinstance(data.get("backlog"), dict) else {}
    config["agentPrefix"] = str(backlog.get("agentPrefix") or "T")
    config["captainPrefix"] = str(backlog.get("captainPrefix") or "C")
    return config


def parse_refs(raw_refs) -> list[dict]:
    """`backlog:<ID>` / `plan:<path>#<Phase>[#<item>]` / `cross:<proj>:<ID>`。"""
    refs: list[dict] = []
    for raw in raw_refs or []:
        text = str(raw).strip()
        match = REF_RE.match(text)
        if not match:
            refs.append({"kind": "invalid", "raw": text})
            continue
        kind, payload = match.groups()
        if kind == "backlog":
            refs.append({"kind": "backlog", "id": payload.strip()})
        elif kind == "cross":
            project, _, ident = payload.partition(":")
            refs.append({"kind": "cross", "project": project.strip(),
                         "id": ident.strip()})
        else:
            path, _, rest = payload.partition("#")
            phase, _, item = rest.partition("#")
            refs.append({"kind": "plan", "path": path.strip(),
                         "phase": phase.strip(), "item": item.strip() or None})
    return refs


def _portfolio_plan(root: Path, config: dict) -> Path:
    return Path(root) / config["portfolioDir"] / "task_plan.md"


def _realpath_under(root: Path, raw: str) -> Path | None:
    try:
        path = Path(raw)
        if not path.is_absolute():
            path = root / path
        resolved = path.resolve()
        resolved.relative_to(root.resolve())
    except (OSError, ValueError):
        return None
    return resolved


def _check_commit(root: Path, sha: str, task: str) -> tuple[bool, str]:
    try:
        exists = subprocess.run(
            ["git", "-C", str(root), "cat-file", "-e", f"{sha}^{{commit}}"],
            capture_output=True, text=True, check=False, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"git 不可用：{exc}"
    if exists.returncode != 0:
        return False, f"commit 不存在：{sha}"
    try:
        log = subprocess.run(
            ["git", "-C", str(root), "log", "-1", "--format=%B", sha],
            capture_output=True, text=True, check=False, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"git log 不可用：{exc}"
    message = log.stdout if log.returncode == 0 else ""
    trailer = TASK_TRAILER_RE.findall(message)
    if task and (task in message or task in trailer):
        return True, ""
    ids = TASK_ID_RE.findall(message)
    if ids:
        return True, ""
    return False, f"commit 说明未含任务 ID/Task trailer：{sha[:12]}"


def _check_evidence(root: Path, crew_dir: Path | None,
                    raw_evidence: list[str], task: str,
                    checks: list[str], reasons: list[str]
                    ) -> tuple[bool, list[str]]:
    """返回 (证据是否齐全可验, 仅记录的格式告警)；不可验原因进 reasons。"""
    warnings: list[str] = []
    if not raw_evidence:
        return False, warnings
    verified = 0
    for raw in raw_evidence:
        text = str(raw).strip()
        kind, _, payload = text.partition(":")
        if kind == "commit":
            ok, why = _check_commit(root, payload.strip(), task)
            checks.append(f"evidence:commit:{payload.strip()[:12]}={'ok' if ok else 'bad'}")
            if ok:
                verified += 1
            else:
                reasons.append(f"证据不可验：{why}")
        elif kind == "receipt":
            rid = payload.strip()
            path = (crew_dir / "inbox" / f"{rid}.json") if crew_dir else None
            ok = bool(path and path.is_file())
            checks.append(f"evidence:receipt:{rid}={'ok' if ok else 'bad'}")
            if ok:
                verified += 1
            else:
                reasons.append(f"证据回执不在 inbox：{rid}")
        elif kind in ("report", "changelog"):
            target = _realpath_under(root, payload.strip())
            ok = bool(target and target.is_file())
            checks.append(f"evidence:{kind}:{'ok' if ok else 'bad'}")
            if not ok:
                reasons.append(f"证据路径不存在或越界：{payload.strip()}")
                continue
            verified += 1
            if target.suffix in (".md", ".txt"):
                missing = evidence_header_missing(
                    _read_text(target))
                if missing:
                    checks.append(EVIDENCE_FORMAT_MARK)
                    warnings.append(
                        f"证据文件缺结论头（{'/'.join(missing)}）："
                        f"{target.relative_to(root).as_posix()}（仅记录）")
        else:
            target = _realpath_under(root, text)
            if target and target.is_file():
                checks.append("evidence:path:ok")
                verified += 1
            else:
                checks.append("evidence:path:bad")
                reasons.append(f"证据不可识别：{text}")
    return verified > 0, warnings


def _read_text(path: Path) -> str:
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _check_plan_ref(root: Path, ref: dict, checks: list[str],
                    reasons: list[str]) -> str:
    """返回 pass / reject / unchecked（设计 §3.3 表 A plan 行）。"""
    raw_path = ref.get("path") or ""
    target = _realpath_under(root, raw_path)
    if target is None:
        reasons.append(f"plan 路径越界/伪造：{raw_path}")
        return "reject"
    try:
        target.relative_to((root / ".planning").resolve())
    except ValueError:
        reasons.append(f"plan 路径不在 .planning 下：{raw_path}")
        return "reject"
    text = _read_text(target)
    if not text:
        checks.append("plan:unreadable")
        reasons.append(f"plan 不可读：{raw_path}")
        return "unchecked"
    lines = [line for line in text.splitlines()]
    phases, _warnings = plan_doc.parse_phases(
        _strip_comments(lines))
    phase = ref.get("phase") or ""
    statuses = dict(phases)
    if phase not in statuses:
        checks.append("plan:phase-missing")
        reasons.append(f"plan Phase 不存在：{phase}")
        return "unchecked"
    block = _phase_block(lines, phase)
    open_items = [line for line in block if TODO_RE.match(line)]
    item = ref.get("item")
    if item is not None:
        matches = [line for line in block
                   if TODO_RE.match(line)
                   and item in plan_doc.TODO_RE.match(line).group(1)]
        if len(matches) != 1:
            reasons.append(f"plan item 未唯一命中：{item}")
            return "reject"
        open_items = matches
    if statuses[phase] != "complete" or open_items:
        reasons.append(f"plan Phase 未完成：{phase}")
        return "reject"
    checks.append(f"plan:{phase}=complete")
    return "pass"


def _strip_comments(lines: list[str]) -> list[str]:
    return list(backlog_doc._strip_comments(lines))  # noqa: SLF001 同口径


def _phase_block(lines: list[str], phase: str) -> list[str]:
    block: list[str] = []
    inside = False
    for line in lines:
        head = plan_doc.PHASE_RE.match(line)
        if head:
            inside = head.group(1).strip() == phase
            continue
        if inside:
            if line.startswith("## "):
                break
            block.append(line)
    return block


def _identity_check(receipt: dict, root: Path, outcome: GateOutcome,
                    environ: dict | None, agents_fn) -> bool:
    result = crew_identity.resolve_identity(
        root, environ=environ, agents_fn=agents_fn)
    if result.ok and result.identity:
        outcome.from_resolved = result.identity.agent
        outcome.identity_source = result.identity.source
        outcome.checks.append(f"identity:{result.identity.role}")
        claimed = str(receipt.get("from") or "")
        if claimed and claimed != result.identity.agent:
            outcome.reasons.append(
                f"from 与运行时身份不一致：{claimed} ≠ {result.identity.agent}")
            return False
        return True
    outcome.checks.append(f"identity:unresolved:{result.reason}")
    outcome.reasons.append(f"身份不可解析（{result.reason}）")
    return False


def _base_checks(config: dict, outcome: GateOutcome) -> None:
    outcome.checks.extend([
        f"mode:{config.get('mode')}",
        f"templateVersion:{config.get('templateVersion') or '-'}",
        f"warnStartedAt:{config.get('warnStartedAt') or '-'}",
        f"warnUntil:{config.get('warnUntil') or '-'}",
    ])
    if config.get("mode") == "enforce":
        outcome.checks.append("mode:enforce(未实现，按 warn 观察)")
    if config.get("warnUntil") and crew_util.utc_now()[:10] > str(
            config["warnUntil"]):
        outcome.checks.append("warn:expired")
        outcome.reasons.append("warn 期已到（切片 3 只记录，不自动升级）")


def _helm_like(outcome: GateOutcome) -> bool:
    return any(check in ("identity:helm", "identity:firstmate")
               for check in outcome.checks)


def _check_backlog_refs(root: Path, config: dict, refs: list[dict],
                        outcome: GateOutcome, reject: list[str],
                        unchecked: list[str], would: list[dict],
                        write_back: bool) -> None:
    for ref in refs:
        ref_kind = ref.get("kind")
        if ref_kind == "invalid":
            reject.append(f"ref 格式非法：{ref.get('raw')}")
        elif ref_kind == "cross":
            outcome.checks.append(
                f"ref:cross:{ref.get('project')}:{ref.get('id')}")
        elif ref_kind == "backlog":
            item = _backlog_item(root, config, ref.get("id"), unchecked)
            if item is None:
                continue
            if item.id.startswith(config["captainPrefix"]) and not _helm_like(
                    outcome):
                reject.append(f"C 前缀条目仅总舵/大副可完成：{item.id}")
            if write_back and item.status in CONTRADICT_STATUSES:
                reject.append(f"引用条目为并入/移交终态，与完成矛盾：{item.id}")
            elif item.status in IDEMPOTENT_STATUSES:
                outcome.checks.append(f"ref:backlog:{item.id}=terminal")
            elif write_back:
                outcome.checks.append(f"ref:backlog:{item.id}=open")
                would.append({"id": item.id, "from": item.status_cell,
                              "to": WRITEBACK_TEXT})
            elif item.status in CONTRADICT_STATUSES:
                reject.append(f"引用条目与 partial 矛盾：{item.id}")
        elif ref_kind == "plan":
            verdict = _check_plan_ref(root, ref, outcome.checks, reject)
            if verdict == "unchecked":
                unchecked.append(f"plan 引用不可解析：{ref.get('path')}")
        else:
            reject.append(f"未知 ref 类型：{ref_kind}")


def _finalize(outcome: GateOutcome, reject: list[str],
              unchecked: list[str], would: list[dict], refs: list[dict],
              pending_receiver: bool) -> None:
    if pending_receiver and not reject:
        outcome.checks.append("cross:pending-receiver")
        outcome.reasons.extend(unchecked)
        outcome.result = "pending-receiver"
        return
    outcome.reasons.extend(reject + unchecked)
    if reject:
        outcome.result = "reject"
    elif unchecked:
        outcome.result = "unchecked"
    elif would:
        outcome.result = "pass-writeback"
        outcome.would_write_back = True
        outcome.writeback = would
        outcome.checks.append(
            "writeback:would:" + str(len(would)) + ":"
            + ",".join(item["id"] for item in would))
    elif refs:
        outcome.result = "pass-idempotent"
    else:
        outcome.result = "pass"


def _eval_blocked(root: Path, config: dict, completion, refs: list[dict],
                  outcome: GateOutcome, unchecked: list[str]) -> None:
    reject: list[str] = []
    if completion == "complete":
        reject.append("blocked + completion=complete 矛盾")
    for ref in refs:
        if ref.get("kind") == "backlog":
            item = _backlog_item(root, config, ref.get("id"), unchecked)
            if item and item.status in backlog_doc.TERMINAL:
                reject.append(f"引用条目已终态：{item.id}")
    outcome.reasons.extend(reject + unchecked)
    outcome.result = "reject" if reject else "pass"
    outcome.checks.append("blocked:no-write")


def _eval_done(root: Path, config: dict, receipt: dict, outcome: GateOutcome,
               kind: str, completion, remaining: list, refs: list[dict],
               crew_dir: Path | None, unchecked: list[str]) -> None:
    reject: list[str] = []
    would: list[dict] = []
    if completion == "none":
        reject.append("done 不允许 completion=none")
    if completion == "partial":
        if not remaining:
            reject.append("partial 缺 remaining")
        if not refs and kind == "work":
            reject.append("partial work 缺引用")
        _check_backlog_refs(root, config, refs, outcome, reject, unchecked,
                            would, write_back=False)
        outcome.checks.append("writeback:none(partial)")
        outcome.reasons.extend(reject + unchecked)
        outcome.result = ("reject" if reject else
                          "unchecked" if unchecked else "pass-partial")
        return
    if completion in (None, ""):
        reject.append("done 缺 completion（legacy 或未声明）")
    if not refs and kind == "work":
        reject.append("done+work 缺 ref")
    if not refs and kind in EXEMPT_KINDS:
        outcome.checks.append(f"exempt:{kind}")
        outcome.reasons.extend(reject + unchecked)
        outcome.result = ("reject" if reject else
                          "unchecked" if unchecked else "exempt")
        return
    _check_backlog_refs(root, config, refs, outcome, reject, unchecked,
                        would, write_back=True)
    if completion == "complete" and would:
        evidence_ok, warnings = _check_evidence(
            root, crew_dir, receipt.get("evidence") or [],
            str(receipt.get("task") or ""), outcome.checks, reject)
        outcome.reasons.extend(warnings)
        if not evidence_ok:
            reject.append("完成证据缺失或不可验")
            would.clear()
    _finalize(outcome, reject, unchecked, would, refs,
              pending_receiver=any(ref.get("kind") == "cross" for ref in refs))


def evaluate_receipt(receipt: dict, *, root: Path | None, config: dict,
                     crew_dir: Path | None = None,
                     environ: dict | None = None,
                     agents_fn=None) -> GateOutcome:
    """按判定表计算 warn 观察结果；不写任何文件、不抛业务异常。"""
    root = Path(root) if root is not None else None
    outcome = GateOutcome(project_id=str(config.get("projectId") or ""))
    outcome.from_claimed = str(receipt.get("from") or "")
    status = str(receipt.get("status") or "")
    kind = str(receipt.get("kind") or "work")
    completion = receipt.get("completion")
    remaining = receipt.get("remaining") or []
    raw_refs = receipt.get("task_refs")
    refs = raw_refs if isinstance(raw_refs, list) else []
    _base_checks(config, outcome)
    outcome.checks.extend([f"status:{status}", f"kind:{kind}"])
    if root is None:
        outcome.result = "unchecked"
        outcome.reasons.append("项目根不可解析")
        return outcome
    unchecked: list[str] = []
    if not _identity_check(receipt, root, outcome, environ, agents_fn):
        unchecked.append("身份不可解析（仅记录）")
    if status == "done" and not refs and not receipt.get("completion"):
        outcome.result = "legacy"
        outcome.reasons.append("legacy：缺 task_refs/completion，不重判")
        return outcome
    if completion is not None and completion not in COMPLETIONS:
        outcome.checks.append("completion:invalid")
    if status == "blocked":
        _eval_blocked(root, config, completion, refs, outcome, unchecked)
        return outcome
    if status == "captain":
        if _helm_like(outcome):
            outcome.checks.append("captain:helm-like")
            outcome.result = "pass"
            return outcome
        outcome.checks.append("captain:treated-as-done")
        status = "done"
    if status != "done":
        outcome.reasons.extend(unchecked)
        outcome.result = "pass"
        return outcome
    _eval_done(root, config, receipt, outcome, kind, completion, remaining,
               refs, crew_dir, unchecked)
    return outcome


def _backlog_item(root: Path, config: dict, ident,
                  unchecked: list[str]):
    path = _portfolio_plan(root, config)
    try:
        doc = backlog_doc.parse_backlog(path, prefix="")
    except (backlog_doc.BacklogParseError, OSError, ValueError) as exc:
        unchecked.append(f"台账不可读：{exc}")
        return None
    for item in doc.items:
        if item.id == ident:
            return item
    unchecked.append(f"引用不存在：{ident}")
    return None


def gate_log_record(receipt: dict, gate_field: dict, *, to: str | None,
                    config: dict) -> dict:
    return {
        "ts": crew_util.utc_now(),
        "receipt_id": receipt.get("receipt_id"),
        "task": receipt.get("task"),
        "from": receipt.get("from"),
        "target": to or "",
        "status": receipt.get("status"),
        "mode": config.get("mode"),
        "templateVersion": config.get("templateVersion"),
        "warnStartedAt": config.get("warnStartedAt"),
        "warnUntil": config.get("warnUntil"),
        "projectId": gate_field.get("projectId"),
        "gateRoot": gate_field.get("gateRoot", ""),
        "fromClaimed": gate_field.get("fromClaimed"),
        "fromResolved": gate_field.get("fromResolved"),
        "identitySource": gate_field.get("identitySource"),
        "result": gate_field.get("result"),
        "checks": gate_field.get("checks"),
        "reasons": gate_field.get("reasons"),
        "wouldWriteBack": gate_field.get("wouldWriteBack"),
        "writeback": gate_field.get("writeback", []),
        "evidence": list(receipt.get("evidence") or [])[:5],
    }


def append_gate_log(crew_dir: Path, record: dict) -> str | None:
    """追加一行 gate 日志；失败返回错误串（不抛）。"""
    try:
        path = Path(crew_dir) / GATE_LOG_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        return None
    except OSError as exc:
        return str(exc)


def attach_gate(receipt: dict, *, crew_dir: Path, gate_root: Path | None = None,
                to: str | None = None, environ: dict | None = None,
                agents_fn=None) -> dict | None:
    """给回执附 `gate` 字段并写 gate 日志；任何异常 fail-open 成 unchecked。

    mode=off 或项目根不可判定时返回 None（不写 gate 字段）；不抛异常、不改 rc。
    """
    config = {"mode": "off"}
    field_value: dict | None = None
    try:
        root = gate_root if gate_root is not None else resolve_gate_root()
        config = load_gate_config(root)
        if config.get("mode") == "off" or config.get("mode") not in GATE_MODES:
            return None
        outcome = evaluate_receipt(
            receipt, root=root, config=config, crew_dir=crew_dir,
            environ=environ if environ is not None else os.environ,
            agents_fn=agents_fn)
        field_value = outcome.as_gate_field()
        field_value["writeback"] = outcome.writeback
        # 观测用：记录闸门实际读取的根（linked worktree 回退时便于识别 gate:root=worktree）
        field_value["gateRoot"] = str(root) if root is not None else ""
    except Exception as exc:  # noqa: BLE001  fail-open：观测失败不影响回执
        field_value = {
            "result": "unchecked",
            "checks": ["gate:error"],
            "reasons": [f"gate 异常（仅记录）：{exc}"],
            "wouldWriteBack": False,
            "wroteBack": False,
            "override": None,
            "resolver": None,
            "projectId": "",
            "checked_at": crew_util.utc_now(),
            "writeback": [],
            "gateRoot": "",
        }
    receipt["gate"] = field_value
    record = gate_log_record(receipt, field_value, to=to, config=config)
    append_gate_log(crew_dir, record)
    return field_value
