"""crew_cli.receipts.eval（T271 迁自 scripts/receipt_gate.py）。"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from ...core import identity as crew_identity
from ...core import util as crew_util
from ...docmodel import backlog_doc, plan_doc
from .model import (
    CHANGE_TYPES,
    COMPLETIONS,
    CONTRADICT_STATUSES,
    EVIDENCE_FORMAT_MARK,
    EVIDENCE_LEVELS,
    EVIDENCE_TYPES,
    EXEMPT_KINDS,
    GATE_LOG_NAME,
    GATE_MODES,
    IDEMPOTENT_STATUSES,
    TASK_ID_RE,
    TASK_TRAILER_RE,
    TODO_RE,
    WORK_FIELD_NAMES,
    WRITEBACK_TEXT,
    GateOutcome,
    _commit_repos,
    _receipt_abs_paths,
    evidence_header_missing,
    load_gate_config,
    resolve_gate_root,
)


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


def _realpath_in_roots(root: Path, repos: list[Path] | None, raw: str
                       ) -> tuple[Path | None, Path | None]:
    """按候选根逐个解析证据路径（P2-1：worktree 分支报告在跨根场景可解析）。

    返回 (命中文件, 命中根)；都不命中时返回 (None, None)。绝对路径只需落在
    任一候选根内；相对路径按候选根展开。
    """
    bases: list[Path] = [Path(root).resolve()]
    for repo in repos or []:
        resolved = Path(repo).resolve()
        if resolved not in bases:
            bases.append(resolved)
    for base in bases:
        target = _realpath_under(base, raw)
        if target is not None and target.is_file():
            return target, base
    return None, None


def _check_commit_in(repo: Path, sha: str, task: str) -> tuple[bool, str]:
    try:
        exists = subprocess.run(  # noqa: S603
            ["git", "-C", str(repo), "cat-file", "-e", f"{sha}^{{commit}}"],  # noqa: S607
            capture_output=True, text=True, check=False, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"git 不可用：{exc}"
    if exists.returncode != 0:
        return False, f"commit 不存在：{sha}"
    try:
        log = subprocess.run(  # noqa: S603
            ["git", "-C", str(repo), "log", "-1", "--format=%B", sha],  # noqa: S607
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


def _check_commit(root: Path, sha: str, task: str,
                  repos: list[Path] | None = None
                  ) -> tuple[bool, str, Path | None]:
    """逐候选仓解析 commit；返回 (ok, 原因, 命中仓)。

    T135：除当前仓外，对已登记 worktree（含技能开发仓）逐仓 `cat-file -e`；
    命中即记来源仓，不得把 worktree 内提交误判为不存在。
    """
    candidates = list(repos) if repos else _commit_repos(root)
    first_reason = ""
    for repo in candidates:
        ok, why = _check_commit_in(repo, sha, task)
        if ok:
            return True, "", repo
        if not first_reason:
            first_reason = why
    return False, first_reason or f"commit 不存在：{sha}", None


def _check_evidence(root: Path, crew_dir: Path | None,  # noqa: C901, PLR0912, PLR0913
                    raw_evidence: list[str], task: str,
                    checks: list[str], reasons: list[str],
                    repos: list[Path] | None = None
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
            ok, why, source = _check_commit(root, payload.strip(), task, repos)
            mark = "ok"
            if ok and source is not None and root is not None \
                    and source != Path(root).resolve():
                mark = f"ok@{source.name}"
            checks.append(
                f"evidence:commit:{payload.strip()[:12]}={mark if ok else 'bad'}")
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
            target, base = _realpath_in_roots(root, repos, payload.strip())
            ok = target is not None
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
                        f"{target.relative_to(base).as_posix()}（仅记录）")
        else:
            target, _base = _realpath_in_roots(root, repos, text)
            if target is not None:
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
        # 硬拒在 crew-msg.py 写前按 compliance_issues 执行；闸门仍只记录判定。
        outcome.checks.append("mode:enforce")
    if config.get("warnUntil") and crew_util.utc_now()[:10] > str(
            config["warnUntil"]):
        outcome.checks.append("warn:expired")
        outcome.reasons.append("warn 期已到（切片 3 只记录，不自动升级）")


def _helm_like(outcome: GateOutcome) -> bool:
    return any(check in ("identity:helm", "identity:firstmate")
               for check in outcome.checks)


def _check_backlog_refs(root: Path, config: dict, refs: list[dict],  # noqa: C901, PLR0912, PLR0913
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
        elif ref_kind == "release":
            outcome.checks.append(f"ref:release:{ref.get('version')}")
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


def _finalize(outcome: GateOutcome, reject: list[str],  # noqa: PLR0913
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


def _eval_blocked(root: Path, config: dict, completion, refs: list[dict],  # noqa: PLR0913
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


def _commit_mark(root: Path | None, ok: bool, source: Path | None) -> str:
    """命中标记：ok / ok@<来源仓名> / bad。"""
    if ok and source is not None and root is not None \
            and source != Path(root).resolve():
        return f"ok@{source.name}"
    return "ok" if ok else "bad"


def _check_receipt_commit(root: Path, receipt: dict, task: str,
                          repos: list[Path] | None,
                          outcome: GateOutcome) -> None:
    """主 `commit` 字段也按跨仓解析；只记录，不改 rc（T135）。"""
    sha = str(receipt.get("commit") or "").strip()
    if not sha:
        return
    ok, why, source = _check_commit(root, sha, task, repos)
    outcome.checks.append(f"commit:{sha[:12]}={_commit_mark(root, ok, source)}")
    if not ok:
        outcome.reasons.append(f"主 commit 不可验（仅记录）：{why}")


def _check_review(root: Path, receipt: dict, task: str,
                  repos: list[Path] | None, outcome: GateOutcome) -> None:
    """kind=review：评审对象固定 commit + 报告落盘存在（T135；warn 只记录）。"""
    sha = str(receipt.get("review_commit") or receipt.get("commit") or "").strip()
    if not sha:
        outcome.checks.append("review:no-commit")
        outcome.reasons.append("review 回执缺 review_commit/commit（仅记录）")
    else:
        ok, why, source = _check_commit(root, sha, task, repos)
        outcome.checks.append(
            f"review-commit:{sha[:12]}={_commit_mark(root, ok, source)}")
        if not ok:
            outcome.reasons.append(f"评审对象 commit 不可验（仅记录）：{why}")
    reports = [str(raw).strip() for raw in (receipt.get("evidence") or [])
               if str(raw).strip().startswith("report:")]
    if not reports:
        outcome.checks.append("review:no-report")
        outcome.reasons.append("review 回执缺 report: 证据（仅记录）")
        return
    for raw in reports:
        payload = raw.partition(":")[2].strip()
        target, _base = _realpath_in_roots(root, repos, payload)
        ok = target is not None
        outcome.checks.append(f"review:report={'ok' if ok else 'bad'}")
        if not ok:
            outcome.reasons.append(f"评审报告不存在或越界（仅记录）：{payload}")


def _check_work_fields(receipt: dict, config: dict, outcome: GateOutcome,
                       reject: list[str]) -> None:
    """T171：kind=work 回执必须有改动类型/证据类型/证据层级；默认 warn。"""
    if str(receipt.get("kind") or "") != "work":
        return
    missing = [name for name in WORK_FIELD_NAMES
               if not str(receipt.get(name) or "").strip()]
    invalid: list[str] = []
    for name, allowed in (("change_type", CHANGE_TYPES),
                          ("evidence_type", EVIDENCE_TYPES),
                          ("evidence_level", EVIDENCE_LEVELS)):
        value = str(receipt.get(name) or "").strip()
        if value and value not in allowed:
            invalid.append(f"{name}={value}")
    if not missing and not invalid:
        outcome.checks.append("work-fields:ok")
        return
    parts: list[str] = []
    if missing:
        outcome.checks.append("work-fields:missing=" + ",".join(missing))
        parts.append("缺 " + "/".join(missing))
    if invalid:
        outcome.checks.append("work-fields:invalid=" + ",".join(invalid))
        parts.append("非法 " + ", ".join(invalid))
    message = "kind=work 回执 " + "；".join(parts)
    if config.get("workFieldsMode") == "enforce":
        reject.append(message)
    else:
        outcome.reasons.append(message + "（warn）")


def _eval_done(root: Path, config: dict, receipt: dict, outcome: GateOutcome,  # noqa: C901, PLR0913
               kind: str, completion, remaining: list, refs: list[dict],
               crew_dir: Path | None, unchecked: list[str],
               repos: list[Path] | None = None) -> None:
    reject: list[str] = []
    would: list[dict] = []
    task = str(receipt.get("task") or "")
    _check_work_fields(receipt, config, outcome, reject)
    if kind == "review":
        _check_review(root, receipt, task, repos, outcome)
    _check_receipt_commit(root, receipt, task, repos, outcome)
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
            task, outcome.checks, reject, repos)
        outcome.reasons.extend(warnings)
        if not evidence_ok:
            reject.append("完成证据缺失或不可验")
            would.clear()
    _finalize(outcome, reject, unchecked, would, refs,
              pending_receiver=any(ref.get("kind") == "cross" for ref in refs))


def evaluate_receipt(receipt: dict, *, root: Path | None, config: dict,  # noqa: PLR0913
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
    repos = _commit_repos(root, crew_dir, config, _receipt_abs_paths(receipt),
                          agent=str(receipt.get("from") or ""))
    _eval_done(root, config, receipt, outcome, kind, completion, remaining,
               refs, crew_dir, unchecked, repos)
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


def attach_gate(receipt: dict, *, crew_dir: Path, gate_root: Path | None = None,  # noqa: PLR0913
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
