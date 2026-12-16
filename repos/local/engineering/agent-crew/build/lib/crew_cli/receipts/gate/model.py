"""crew_cli.receipts.model（T271 迁自 scripts/receipt_gate.py）。"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from ...core import util as crew_util
from ...docmodel import backlog_doc

GATE_LOG_NAME = "gate.log.jsonl"


GATE_MODES = ("off", "warn", "enforce")


COMPLETIONS = ("complete", "partial", "none")


KINDS = ("work", "investigation", "ops", "design", "review", "scout", "audit")


EXEMPT_KINDS = frozenset(KINDS) - {"work"}


CHANGE_TYPES = ("feature", "bugfix", "refactor", "removal", "config-ops",
                "ui", "exploration", "docs-rules", "data-migration",
                "security", "other")


EVIDENCE_TYPES = ("unit", "integration", "e2e", "repro", "regression",
                  "gate", "dry-run", "screenshot", "real-run", "review", "n/a")


EVIDENCE_LEVELS = ("模拟", "单点", "全量用户路径")


WORK_FIELD_NAMES = ("change_type", "evidence_type", "evidence_level")


WORK_FIELDS_MODES = ("warn", "enforce")


WRITEBACK_TEXT = "✅ 已完成（待总舵验收）"


EVIDENCE_FORMAT_KEYS = ("任务", "改了什么", "验证", "风险")


EVIDENCE_FORMAT_HEAD_LINES = 40


EVIDENCE_FORMAT_MARK = "evidence:format:warn"


IDEMPOTENT_STATUSES = frozenset((backlog_doc.DONE, backlog_doc.ACCEPTED,
                                 backlog_doc.ARCHIVED))


CONTRADICT_STATUSES = frozenset((backlog_doc.ARCHIVED_DUPLICATE,
                                 backlog_doc.HANDED))


REF_RE = re.compile(r"^(backlog|plan|cross|release):(.+)$")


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
        proc = subprocess.run(  # noqa: S603
            ["git", "-C", str(start), "worktree", "list", "--porcelain"],  # noqa: S607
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
        proc = subprocess.run(  # noqa: S603
            ["git", *args], capture_output=True, text=True, check=False,  # noqa: S607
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


def _agent_log_cwds(crew_dir: Path, agent: str = "",  # noqa: C901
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


def _registered_worktree_seeds(crew_dir: Path | None, config: dict,  # noqa: C901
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
        proc = subprocess.run(  # noqa: S603
            ["git", "-C", str(current), "rev-parse", "--show-toplevel"],  # noqa: S607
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
