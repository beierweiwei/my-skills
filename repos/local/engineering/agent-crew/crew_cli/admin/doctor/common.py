"""doctor 公共层：常量、基础解析/比较工具与 Result 数据类。"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from ... import dispatch as dispatch_lib
from ...core import util as crew_util

MARK_START = "<!-- agent-crew:orchestration:start -->"
MARK_END = "<!-- agent-crew:orchestration:end -->"
ORCHESTRATION_REL = "docs/crew/AGENTS-orchestration.md"
AGENTS_REF_LINE = "@" + ORCHESTRATION_REL
BLOCK_LINE_LIMIT = 150
RESIDUAL_TOKEN_RE = re.compile(r"\{\{[^{}\n]+\}\}")
# AGENTS 体量非阻断阈值（agents.budget 批次引入，样本见 evidence/agents-budget-warn.md）：
# 本仓 14,621B/149 行/自有段 61.5% 不告警；大型项目 25,227B/178 行/76.5% 告警。
AGENTS_BUDGET_MAX_BYTES = 20 * 1024
AGENTS_BUDGET_MAX_LINES = 180
AGENTS_BUDGET_OWNED_RATIO = 0.65
AGENTS_BUDGET_OWNED_MIN_BYTES = 16 * 1024
AGENTS_BUDGET_NEXT = (
    "按 `agents-md-slimming` 剧本（技能层 `templates/playbooks/agents-md-slimming.md`）"
    "做只读诊断，方案经确认后再改 AGENTS"
)
# H2/H3 上下文预算（非阻断 warn；T182 收紧）：
#   覆盖层只写增量（helm/firstmate ≤1.5KB，其他 ≤1KB）；
#   组合产物 >10KB → 提示覆盖层/基类瘦身；helm/firstmate 留 ≥100B 余量（T265 与 test_t182 同口径）；
#   CONTEXT >3KB 或 AGENTS 受管块 >6KB → 提示正文移 docs；
#   角色组合 + AGENTS + CONTEXT + 交接必读估算 >60KB → 提示先摘要/清理交接必读。
ROLE_COMPOSED_MAX_BYTES = 10 * 1024
ROLE_COMPOSED_HEADROOM_BYTES = 100
ROLE_COMPOSED_HELM_FIRSTMATE_MAX = ROLE_COMPOSED_MAX_BYTES - ROLE_COMPOSED_HEADROOM_BYTES
# T195：接手首报历史感知检查（只看 72h 内最新首报，避免回溯旧回执噪声）
HISTORY_REF_RE = re.compile(
    r"(?:crew-read(?:\.py)?\s+history|crew-history(?:\.py)?|history[:：])")
HISTORY_RECEIPT_WINDOW_SECONDS = 72 * 3600
ROLE_OVERLAY_HELM_FIRSTMATE_MAX = 1536
ROLE_OVERLAY_OTHER_MAX = 1024
CONTEXT_DOC_MAX_BYTES = 3 * 1024; AGENTS_BLOCK_MAX_BYTES = 6 * 1024  # noqa: E702
EVIDENCE_FILE_WARN_BYTES = 64 * 1024
# W2/W3：证据文件结论头（非阻断 warn；实现唯一入口 receipt_gate.evidence_header_missing）
EVIDENCE_FORMAT_NEXT = (
    "按技能 `templates/evidence-template.md` 补头部（任务/根因/改动/验证/风险/未竟项），"
    "原始输出放附录；可复跑场景以回执指针为准，可不落证据文件"
)
# W2：回执闸门配置与模板/解析器同版本识别（设计 v0.7 §3.10/§9）
RECEIPT_GATE_MODES = ("off", "warn", "enforce")
RECEIPT_TEMPLATE_FIELDS = ("--ref", "--completion", "--kind")
# 瘦身后字段正文在 references/receipts.md（R2 字段表用字段名而非 CLI 旗标）
RECEIPT_DOC_FILE = "references/receipts.md"
RECEIPT_DOC_FIELDS = ("task_refs", "completion", "kind")
VERSION_FORMAT_RE = re.compile(r"^\d+\.\d+\.\d+$")
DATE_FORMAT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PARSER_SCRIPT = "scripts/backlog_doc.py"
GUARD_SCRIPT = "scripts/crew-guard.py"
CONTEXT_BASELINE_MAX_BYTES = 60 * 1024
CONTEXT_BASELINE_NEXT = (
    "先摘要/关键词 grep 缩小交接必读；精简 AGENTS/CONTEXT 或把业务规则外移到项目文档；"
    "角色覆盖层/CONTEXT 迁移按技能 `templates/playbooks/role-context-slimming.md`"
)
# I 切片：agents 角色→模型配置校验（结构问题 fail；backend 命令缺失仅 warn）
AGENT_BACKENDS = ("qoder", "opencode", "claude")
BACKEND_COMMANDS = {"qoder": "qodercli", "opencode": "opencode", "claude": "claude"}
AGENTS_CONFIG_NEXT = (
    "按 .crew/orchestration.json 的 agents 结构修正：backend ∈ qoder/opencode/claude；"
    "model 为字符串或 \"\"；playbooks.<name>.roles.<role> 须在 agents.roles/default 中；"
    "或删除 agents 让 init 重建默认"
)
AGENTS_COMMAND_NEXT = "安装缺失命令或改用已安装的 backend（backend 只影响派单启动）"
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
# T146：副本清单统一由 crew_util 定义（与 init --check 同口径）
# docs.duplicate 扫描清单：AGENTS.md、配置 topology/projectExt、角色文件，以及
# docs/**/*.md 中文件名匹配 编排|orchestration|协作|agents（大小写不敏感）的编排文档。
ORCH_DOC_NAME_RE = re.compile(r"(编排|orchestration|协作|agents)", re.IGNORECASE)
SKILL_POINTER_MARKERS = (
    "references/crew-rules.md", "references/crew-acceptance.md",
    "references/plan-discipline.md", "SKILL.md",
)
DEFAULT_PROJECT_EXT = "docs/crew/project-ext"
SKILL_ROOT_ANCHORS = ("项目技能目录",)
# 绝对路径形态（家目录/盘符/任意 / 开头路径；URL 的 // 与 :// 不会命中）
ABS_PATH_RE = re.compile(
    r"(?:^|[\s`'\"「『（(])(?:~/|/|[A-Za-z]:[\\/])[^\s`'\"」』）)]+"
)
# 与 crew-guard.py 的 DEFAULT_BLOCKED_{REPEAT,GRACE}_MINUTES 对齐；缺省参与 effective 比较
GUARD_BLOCKED_REPEAT_DEFAULT = 15
GUARD_BLOCKED_GRACE_DEFAULT = 30
ROLE_FILE_PREFIXES = (".qoder/agents/", ".opencode/agent/", ".claude/agents/")
QODER_AGENT_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
CORE_IDS = set(dispatch_lib.CORE_ROLES)
CORE_TOP_KEYS = {
    "projectId", "projectName", "skillRoot", "skillVersion", "portfolioDir",
    "portfolioMatch", "board", "backlog", "docNames", "captainDecisions",
    "redLines", "dataDir", "occupancy", "helm", "retro", "guard", "capacity",
    "receiptGate", "roles",
    "agents", "hooks", "schemaVersion",
    "taskProtocol", "taskLeaseMinutes", "preflight", "history",
    "dispatchDedupe", "repoGuard", "taskClassGuard", "debug",
}
RUNTIME_DIRECT_PATTERNS = (
    re.compile(r"herdr\s+agent\s+(?:start|prompt|close)\b"),
    re.compile(r"herdr\s+tab\s+(?:create|close)\b"),
    re.compile(r"herdr\s+pane\s+(?:split|close)\b"),
    re.compile(r"qodercli\b[^\n]*\s--agent\b"),
    re.compile(r"opencode\s+run\b[^\n]*\s--agent\b"),
    re.compile(r"opencode\s+--agent\b"),
)
ARCHIVED_DOCS_PREFIX = "docs/历史/"
PLAYBOOK_SEEDS = ("autonomous-run.md", "babysit.md", "session-pickup.md", "investigation.md")
# 项目层剧本与技能层同名文件的相似度阈值（整篇复制 → warn，建议只写增量）
PLAYBOOK_DRIFT_RATIO = 0.90


def _playbook_similarity_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


utc_now = crew_util.utc_now


def parse_qoder_agent_list(stdout: str) -> set[str]:
    """解析 `qodercli agent list`：兼容 `name · Inherit` 与历史 `name (Project)` 格式。

    跳过空行、`N active agents` 与 `Project:`/`Built-in:`/`Custom:` 等分节行；
    只取第一个分隔符（`·`/`(`）前的角色名，非角色名行忽略。
    """
    names: set[str] = set()
    for line in stdout.splitlines():
        stripped = re.sub(r"^[-*+]\s+", "", line.strip())
        if not stripped or stripped.endswith(":"):
            continue
        if re.fullmatch(r"\d+\s+active agents?", stripped, re.IGNORECASE):
            continue
        name = re.split(r"\s+·\s+|\s*\(", stripped, maxsplit=1)[0].strip()
        if QODER_AGENT_NAME_RE.fullmatch(name):
            names.add(name)
    return names


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text_file(path: Path) -> str:
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    if not text.endswith("\n"):
        text += "\n"
    return sha256_bytes(text.encode("utf-8"))


def same_hash(left: str | None, right: str | None) -> bool:
    def clean(value: str | None) -> str:
        return (value or "").strip().removeprefix("sha256:")

    return bool(clean(left)) and clean(left) == clean(right)


def config_hash(config: dict) -> str:
    data = {key: value for key, value in config.items()
            if not key.startswith("_") and key != "skillVersion"}
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256_bytes(payload.encode("utf-8"))


def read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def names_preview(names: list[str], limit: int = 5) -> str:
    """列表预览：最多 limit 项，超出以省略号收尾（detail 保留可读性）。"""
    preview = "、".join(names[:limit])
    return preview + ("…" if len(names) > limit else "")


def resolve_under(root: Path, value: str) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else (root / path)


def is_inside(path: Path, base: Path) -> bool:
    try:
        path.resolve().relative_to(base.resolve())
        return True
    except ValueError:
        return False


def linked_worktree_root(path: Path) -> Path | None:
    """path 位于 linked worktree 时返回该 worktree 根。

    仅认 `git worktree add` 形态：祖先 `.git` 是文件且其 `gitdir:` 目标解析后
    父目录名为 `worktrees`（即 `<common>/worktrees/<name>`）。submodule（`modules/`）、
    `--separate-git-dir`、外部 gitdir 与其他形态返回 None；读取/解析失败 fail-soft。
    """
    resolved = path.resolve()
    for parent in (resolved, *resolved.parents):
        git = parent / ".git"
        if git.is_dir():
            return None
        if not git.is_file():
            continue
        try:
            text = git.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return None
        prefix = "gitdir:"
        if not text.lower().startswith(prefix):
            return None
        target = text[len(prefix):].strip()
        if not target:
            return None
        target_path = Path(target)
        if not target_path.is_absolute():
            target_path = parent / target_path
        try:
            target_path = target_path.resolve()
        except (OSError, RuntimeError):
            return None
        return parent if target_path.parent.name == "worktrees" else None
    return None


def normalize_line(line: str) -> str:
    text = line.strip()
    text = re.sub(r"^(?:[-*+]\s+|\d+[.)]\s+|>\s+)+", "", text)
    return re.sub(r"\s+", " ", text).strip()


def headings(text: str) -> list[tuple[int, int, str]]:
    result: list[tuple[int, int, str]] = []
    in_fence = False
    for index, line in enumerate(text.splitlines()):
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = HEADING_RE.match(line)
        if match:
            result.append((index, len(match.group(1)), match.group(2).strip()))
    return result


def marker_info(text: str) -> dict:
    """标记位置：start/end 行号、是否行首、是否围栏内、其他标记行。"""
    lines = text.splitlines()
    in_fence = False
    starts: list[int] = []
    ends: list[int] = []
    others: list[tuple[int, str]] = []
    fenced: list[int] = []
    indented: list[int] = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        if not stripped.startswith("<!-- agent-crew:orchestration:"):
            continue
        if stripped == MARK_START:
            starts.append(index)
        elif stripped == MARK_END:
            ends.append(index)
        else:
            others.append((index + 1, stripped))
            continue
        if in_fence:
            fenced.append(index + 1)
        if line != stripped:
            indented.append(index + 1)
    return {
        "lines": lines, "starts": starts, "ends": ends,
        "others": others, "fenced": fenced, "indented": indented,
    }


def block_body(text: str) -> tuple[str | None, list[str]]:
    info = marker_info(text)
    errors: list[str] = []
    if len(info["starts"]) != 1 or len(info["ends"]) != 1:
        errors.append(f"标记必须恰好一对（start={len(info['starts'])}, end={len(info['ends'])}）")
    elif info["starts"][0] >= info["ends"][0]:
        errors.append("start 必须在 end 之前")
    if info["others"]:
        errors.append(f"出现其他 agent-crew:orchestration 标记行：{info['others']}")
    if info["fenced"]:
        errors.append(f"标记位于代码围栏内：{info['fenced']}")
    if info["indented"]:
        errors.append(f"标记前有缩进：{info['indented']}")
    if errors:
        return None, errors
    start, end = info["starts"][0], info["ends"][0]
    lines = info["lines"][start + 1:end]
    normalized = [line.rstrip() for line in lines]
    while normalized and not normalized[0]:
        normalized.pop(0)
    while normalized and not normalized[-1]:
        normalized.pop()
    return "\n".join(normalized) + "\n", []


def has_agents_ref(text: str | None) -> bool:
    if not text:
        return False
    return any(line.strip() == AGENTS_REF_LINE for line in text.splitlines())


def agents_block_pointer_problem(
    body: str, skill_root: Path | None, raw_root: object
) -> str | None:
    """AGENTS 受管块技能指针判定（agents.block / docs.pointers 共用）。"""
    if not any(name in body for name in SKILL_POINTER_MARKERS):
        return None
    has_abs_path = bool(ABS_PATH_RE.search(body))
    new_anchor = all(anchor in body for anchor in SKILL_ROOT_ANCHORS)
    old_anchors = (".crew/orchestration.json" in body and "skillRoot" in body)
    if new_anchor or old_anchors:
        if has_abs_path:
            return ("块内为描述性指针却出现绝对路径（stale）；"
                    "描述性块应只用项目技能目录相对路径")
        return None
    accepted = {str(skill_root)} if skill_root else set()
    if isinstance(raw_root, str) and raw_root.strip():
        accepted.add(raw_root.strip().rstrip("/"))
    if has_abs_path:
        if any(item in body for item in accepted):
            return None
        return "块内指针未指向当前 skillRoot（stale）"
    if old_anchors:
        return None
    return ("块内缺少技能根锚点（" + " / ".join(("项目技能目录", ".crew/orchestration.json + skillRoot"))  # noqa: E501
            + "）（stale）")


@dataclass
class Result:
    id: str
    status: str = "pass"  # pass/warn/fail/skip/pending/env
    detail: str = ""
    evidence: dict = field(default_factory=dict)
    next: str = ""

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "status": self.status,
            "detail": self.detail,
            "evidence": self.evidence,
            "next": self.next,
        }


def _schema_debug_problems(debug: object) -> list[str]:
    """T241：debug 配置段校验（enabled 布尔、logPath 字符串）。"""
    if not isinstance(debug, dict):
        return ["debug 必须是对象"]
    problems: list[str] = []
    enabled = debug.get("enabled")
    if enabled is not None and not isinstance(enabled, bool):
        problems.append("debug.enabled 必须是布尔值")
    log_path = debug.get("logPath")
    if log_path is not None and not isinstance(log_path, str):
        problems.append("debug.logPath 必须是字符串")
    return problems


_pid_alive = crew_util.pid_alive


_lock_text_pid = crew_util.lock_text_pid


def _run_plan_status(argv: list[str], timeout: int = 60) -> tuple[int, str, str]:
    """包内调用 plan.status（替代子进程调兄弟脚本 plan-status.py，输出/退出码等价）。"""
    from ...plan import status as plan_status_cli
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = int(plan_status_cli.main(argv))
    except SystemExit as exc:
        rc = int(exc.code or 0)
    return rc, out.getvalue(), err.getvalue()
