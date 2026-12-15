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
# T171：kind=work 回执的改动类型/证据类型/证据层级（唯一枚举真源）。
CHANGE_TYPES = ("feature", "bugfix", "refactor", "removal", "config-ops",
                "ui", "exploration", "docs-rules", "data-migration",
                "security", "other")
EVIDENCE_TYPES = ("unit", "integration", "e2e", "repro", "regression",
                  "gate", "dry-run", "screenshot", "real-run", "review", "n/a")
EVIDENCE_LEVELS = ("模拟", "单点", "全量用户路径")
WORK_FIELD_NAMES = ("change_type", "evidence_type", "evidence_level")
WORK_FIELDS_MODES = ("warn", "enforce")
WRITEBACK_TEXT = "✅ 已完成（待总舵验收）"
# 证据文件结论头（与 doctor evidence.format 同口径；本模块为唯一实现）
EVIDENCE_FORMAT_KEYS = ("任务", "改了什么", "验证", "风险")
EVIDENCE_FORMAT_HEAD_LINES = 40
EVIDENCE_FORMAT_MARK = "evidence:format:warn"
IDEMPOTENT_STATUSES = frozenset((backlog_doc.DONE, backlog_doc.ACCEPTED,
                                 backlog_doc.ARCHIVED))
CONTRADICT_STATUSES = frozenset((backlog_doc.ARCHIVED_DUPLICATE,
                                 backlog_doc.HANDED))
REF_RE = re.compile(r"^(backlog|plan|cross|release):(.+)$")
# 工单 T135：从派单/回执正文提取绝对路径，作为跨仓 commit 解析的
# 「已登记 worktree」种子。真实派单文案是 `## 工作区` 下反引号包裹的
# worktree 绝对路径，不能绑定 `worktree：` 标签。
BACKTICK_PATH_RE = re.compile(r"`(/[^`\n]+)`")
PLAIN_PATH_RE = re.compile(
    r"(?:^|[\s：:（(，,])(/[A-Za-z0-9._~/-]{2,})(?=[\s`，,;；、）)]|$)",
    re.MULTILINE)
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


def _run_git(args: list[str], timeout: float = 10.0) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ["git", *args], capture_output=True, text=True, check=False,
            timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return 1, ""
    return proc.returncode, proc.stdout


def _git_common_root(path: Path) -> Path | None:
    """路径所属 git 仓的主 worktree 根（git-common-dir 的父）；非 git → None。"""
    rc, out = _run_git(["-C", str(path), "rev-parse", "--git-common-dir"])
    if rc != 0 or not out.strip():
        return None
    common = Path(out.strip())
    if not common.is_absolute():
        common = (Path(path).expanduser() / common).resolve()
    root = common.parent.resolve()
    return root if root.is_dir() else None


def _worktree_paths(seed: Path) -> list[Path]:
    """`git worktree list --porcelain` 中的全部 worktree 路径。"""
    rc, out = _run_git(["-C", str(seed), "worktree", "list", "--porcelain"])
    if rc != 0:
        return []
    paths: list[Path] = []
    for line in out.splitlines():
        if line.startswith("worktree "):
            raw = line[len("worktree "):].strip()
            if raw:
                paths.append(Path(raw).resolve())
    return paths


def _extract_abs_paths(text: str) -> list[Path]:
    """从正文提取绝对路径（反引号优先 + 裸路径兜底），去重保序。"""
    paths: list[Path] = []
    seen: set[str] = set()
    for regex in (BACKTICK_PATH_RE, PLAIN_PATH_RE):
        for match in regex.finditer(str(text or "")):
            raw = match.group(1).strip()
            if not raw.startswith("/") or raw in seen:
                continue
            seen.add(raw)
            paths.append(Path(raw))
    return paths


AGENT_LOG_START_LIMIT = 50


def _agent_log_cwds(crew_dir: Path, agent: str = "",
                    limit: int = AGENT_LOG_START_LIMIT) -> list[Path]:
    """按 agent 过滤最近 N 条 start 行的工位 cwd，路径去重。

    性能/隔离（T135 round-3）：只解析目标 agent 的 start 行（先字符串预筛），
    倒序取最近 `limit` 条；避免全量 start 行把无关项目仓纳入候选（跨项目同号
    commit 误认 + 每次评估约 1.2s）。
    """
    path = Path(crew_dir) / "agent-log.jsonl"
    found: list[Path] = []
    seen: set[str] = set()
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return found
    agent_mark = f'"agent": "{agent}"' if agent else ""
    starts = 0
    for line in reversed(lines):
        if '"action": "start"' not in line:
            continue
        if agent_mark and agent_mark not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("action") != "start":
            continue
        if agent and row.get("agent") != agent:
            continue
        starts += 1
        if starts > limit:
            break
        for key in ("cwd", "cwdExpected"):
            raw = str(row.get(key) or "").strip()
            if raw.startswith("/") and raw not in seen:
                seen.add(raw)
                found.append(Path(raw))
    return found


def _registered_worktree_seeds(crew_dir: Path | None, config: dict,
                               extra_paths: list[Path] | None = None,
                               agent: str = "") -> list[Path]:
    """「已登记 worktree」种子：回执正文路径、skillRoot、工位 cwd、队列正文路径。

    这些路径可能位于另一个独立仓（技能开发仓）；逐个作为 seed 再用
    `git worktree list` 展开，才能覆盖审计里 12/20 次跨仓误判。真实派单文案
    是 `## 工作区` + 裸路径，故按绝对路径提取而非 `worktree：` 标签；队列投递
    后被清理时，仍从 agent-log start 行的工位 cwd 取种子。
    """
    seeds: list[Path] = list(extra_paths or [])
    skill_root = str(config.get("skillRoot") or "").strip()
    if skill_root:
        seeds.append(Path(skill_root).expanduser())
    if crew_dir is None:
        return seeds
    base = Path(crew_dir)
    seeds.extend(_agent_log_cwds(base, agent))
    panes = base / "dispatch-panes.json"
    try:
        data = json.loads(panes.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if isinstance(data, dict):
        for entry in data.values():
            if isinstance(entry, dict) and entry.get("cwd"):
                seeds.append(Path(str(entry["cwd"])).expanduser())
    queue_dir = base / "prompt-queue"
    try:
        files = sorted(queue_dir.glob("*.json"))
    except OSError:
        files = []
    for path in files:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        messages = payload.get("messages") if isinstance(payload, dict) else None
        for item in messages or []:
            text = str(item.get("message") or "") if isinstance(item, dict) else ""
            seeds.extend(_extract_abs_paths(text))
    return seeds


def _receipt_abs_paths(receipt: dict) -> list[Path]:
    """回执正文（证据/改动文件/发现/摘要）里的绝对路径。"""
    parts: list[str] = []
    for key in ("evidence", "changed_files", "findings", "summary",
                "commit", "worktree", "branch"):
        value = receipt.get(key)
        if isinstance(value, list):
            parts.extend(str(item) for item in value)
        elif isinstance(value, str):
            parts.append(value)
    return _extract_abs_paths("\n".join(parts))


def _commit_repos(root: Path, crew_dir: Path | None = None,
                  config: dict | None = None,
                  extra_paths: list[Path] | None = None,
                  agent: str = "") -> list[Path]:
    """可解析 commit 的候选仓（T135 跨仓解析）。

    当前仓 + 已登记 worktree（`git worktree list` 逐仓）去重；每个 seed 先回
    到其所属仓主 worktree（git-common-dir 的父），再展开该仓全部 worktree
    （linked worktree 共享对象库，逐仓 cat-file 覆盖该仓所有提交）。非 git
    路径忽略；无候选时回退 root。
    """
    config = config or {}
    seeds = [root,
             *_registered_worktree_seeds(crew_dir, config, extra_paths, agent)]
    repos: list[Path] = []
    seen: set[Path] = set()

    def add(path: Path) -> None:
        resolved = Path(path).expanduser().resolve()
        if resolved in seen:
            return
        seen.add(resolved)
        repos.append(resolved)

    for seed in seeds:
        repo = _git_common_root(seed)
        if repo is None:
            continue
        add(repo)
        for worktree in _worktree_paths(seed):
            add(worktree)
    if not repos:
        add(root)
    return repos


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
            cfg_path = Path(root) / ".crew/orchestration.json"
            if not cfg_path.is_file():
                cfg_path = Path(root) / ".planning/orchestration.json"
            parsed = json.loads(cfg_path.read_text(encoding="utf-8"))
            data = parsed if isinstance(parsed, dict) else {}
        except (OSError, ValueError):
            data = {}
    gate = data.get("receiptGate")
    gate = dict(gate) if isinstance(gate, dict) else {}
    work_fields = gate.get("workFields")
    work_fields = work_fields if isinstance(work_fields, dict) else {}
    work_fields_mode = str(work_fields.get("mode") or "warn")
    if work_fields_mode not in WORK_FIELDS_MODES:
        work_fields_mode = "warn"
    config = {
        "mode": str(gate.get("mode") or "enforce"),
        "workFieldsMode": work_fields_mode,
        "templateVersion": gate.get("templateVersion") or "",
        "warnStartedAt": gate.get("warnStartedAt") or "",
        "warnUntil": gate.get("warnUntil") or "",
        "portfolioDir": str(data.get("portfolioDir") or ".planning/portfolio"),
        "projectId": str(data.get("projectId") or ""),
        # T135：技能安装/开发根，作为跨仓 commit 解析的额外 seed。
        "skillRoot": str(data.get("skillRoot") or ""),
    }
    backlog = data.get("backlog") if isinstance(data.get("backlog"), dict) else {}
    config["agentPrefix"] = str(backlog.get("agentPrefix") or "T")
    config["captainPrefix"] = str(backlog.get("captainPrefix") or "C")
    return config


def parse_refs(raw_refs) -> list[dict]:
    """`backlog:<ID>` / `plan:<path>#<Phase>[#<item>]` / `cross:<proj>:<ID>`
    / `release:<ver>`（T139：验收/发布工单引用版本）。"""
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
        elif kind == "release":
            refs.append({"kind": "release", "version": payload.strip()})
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
        exists = subprocess.run(
            ["git", "-C", str(repo), "cat-file", "-e", f"{sha}^{{commit}}"],
            capture_output=True, text=True, check=False, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"git 不可用：{exc}"
    if exists.returncode != 0:
        return False, f"commit 不存在：{sha}"
    try:
        log = subprocess.run(
            ["git", "-C", str(repo), "log", "-1", "--format=%B", sha],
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


def _check_evidence(root: Path, crew_dir: Path | None,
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


def _eval_done(root: Path, config: dict, receipt: dict, outcome: GateOutcome,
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
