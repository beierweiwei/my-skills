#!/usr/bin/env python3
"""doctor.py — agent-crew 只读体检（hash + 语义），实现 doctor-checklist A–H。

用法：
  python3 scripts/doctor.py --root . --profile release --strict --json --out <path>
  python3 scripts/doctor.py --root . --only role.frontmatter --json
  python3 scripts/doctor.py --root . --only install.version --check-source <skill>

退出码：0=PASS（warn 允许；--strict 时 warn 失败）；1=FAIL；2=PENDING；3=ENV。
只读：不自动修复、不杀 agent、不覆盖 AGENTS/角色，不写项目文件（--out 为用户显式输出）。
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

sys.dont_write_bytecode = True  # 不在项目 scripts/ 留 __pycache__
sys.path.insert(0, str(Path(__file__).resolve().parent))
from crew_paths import CrewPathsError, crew_dir  # noqa: E402
import crew_util  # noqa: E402  # pid/utc/锁解析唯一实现
import crew_prompt_adapters  # noqa: E402  # P0：ctx/输入区 runtime 适配器
import dispatch as dispatch_lib  # noqa: E402
import crew_capacity  # noqa: E402  # 工单 08 建议 2：运行时容量检查同口径计数
import crew_config  # noqa: E402  # T118：总舵 tab 标签/识别唯一实现
import crew_gitops  # noqa: E402  # T118：linked worktree 归属
import crew_taskclass  # noqa: E402  # T237：同类单工位结构清单
import receipt_gate  # noqa: E402  # 证据文件结论头唯一实现（W3 起与闸门同口径）
import herdr_cli  # noqa: E402  # T92：ctx 可观测检查（herdr 调用唯一实现）
import helm_agent_name  # noqa: E402  # T92：总舵 agent 名派生唯一实现
import crew_identity  # noqa: E402  # T102/P2：registry 最新 helm 选主唯一实现

try:  # T33 覆盖集与 upgrade 同口径（init 顶层无副作用）；init 缺失时按不可判定跳过
    import init as init_lib  # noqa: E402
except Exception:  # noqa: BLE001
    init_lib = None  # type: ignore[assignment]

try:  # B-1：源新增受管脚本只有读源侧 AST 清单才能发现（复用 upgrade 实现）
    import upgrade as upgrade_lib  # noqa: E402
except Exception:  # noqa: BLE001
    upgrade_lib = None  # type: ignore[assignment]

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
#   组合产物 >10KB → 提示覆盖层/基类瘦身；
#   CONTEXT >3KB 或 AGENTS 受管块 >6KB → 提示正文移 docs；
#   角色组合 + AGENTS + CONTEXT + 交接必读估算 >60KB → 提示先摘要/清理交接必读。
ROLE_COMPOSED_MAX_BYTES = 10 * 1024
# T195：接手首报历史感知检查（只看 72h 内最新首报，避免回溯旧回执噪声）
HISTORY_REF_RE = re.compile(
    r"(?:crew-read(?:\.py)?\s+history|crew-history(?:\.py)?|history[:：])")
HISTORY_RECEIPT_WINDOW_SECONDS = 72 * 3600
ROLE_OVERLAY_HELM_FIRSTMATE_MAX = 1536
ROLE_OVERLAY_OTHER_MAX = 1024
CONTEXT_DOC_MAX_BYTES = 3 * 1024; AGENTS_BLOCK_MAX_BYTES = 6 * 1024
EVIDENCE_FILE_WARN_BYTES = 64 * 1024
# W2/W3：证据文件结论头（非阻断 warn；实现唯一入口 receipt_gate.evidence_header_missing）
EVIDENCE_FORMAT_NEXT = (
    "按技能 `templates/evidence-template.md` 补头部（任务/根因/改动/验证/风险/未竟项），"
    "原始输出放附录；可复跑场景以回执指针为准，可不落证据文件"
)
# W2：回执闸门配置与模板/解析器同版本识别（设计 v0.7 §3.10/§9）
RECEIPT_GATE_MODES = ("off", "warn", "enforce")
RECEIPT_TEMPLATE_FIELDS = ("--ref", "--completion", "--kind")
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
    "按 .planning/orchestration.json 的 agents 结构修正：backend ∈ qoder/opencode/claude；"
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
SKILL_ROOT_ANCHORS = (".planning/orchestration.json", "skillRoot")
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
    """AGENTS 受管块技能指针判定（agents.block / docs.pointers 共用，避免两处漂移）。

    - 描述性块（含全部技能根锚点）：只用技能根相对名；出现任何绝对路径即 stale
      （即使恰为当前 skillRoot，也不应写进描述性块，保证换机可移植）。
    - 遗留绝对指针块（无完整锚点）：必须指向当前 skillRoot（配置原值或解析值），
      否则 stale；裸技能根绝对路径同样可检出。
    - 块内无技能指针：不判定。
    """
    if not any(name in body for name in SKILL_POINTER_MARKERS):
        return None
    anchors_present = all(anchor in body for anchor in SKILL_ROOT_ANCHORS)
    has_abs_path = bool(ABS_PATH_RE.search(body))
    if has_abs_path and anchors_present:
        return ("块内为描述性指针却出现绝对路径（stale）；"
                "描述性块应只用技能根相对名")
    accepted = {str(skill_root)} if skill_root else set()
    if isinstance(raw_root, str) and raw_root.strip():
        accepted.add(raw_root.strip().rstrip("/"))
    if has_abs_path:
        if any(item in body for item in accepted):
            return None
        return "块内指针未指向当前 skillRoot（stale）"
    if anchors_present:
        return None
    return ("块内缺少技能根锚点（" + " / ".join(SKILL_ROOT_ANCHORS)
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


class Doctor:
    def __init__(self, root: Path, profile: str, strict: bool,
                 check_source: str | None = None):
        self.root = root
        self.profile = profile
        self.strict = strict
        self.check_source = check_source
        self._config: dict | None = None
        self._config_error = ""
        self._config_loaded = False
        self._manifest: dict | None = None
        self._manifest_error = ""
        self._manifest_loaded = False
        self._crew: Path | None = None
        self._crew_error = ""

    # ---------- 缓存加载 ----------

    def config(self) -> dict | None:
        if not self._config_loaded:
            self._config_loaded = True
            path = self.root / ".planning/orchestration.json"
            text = read_text(path)
            if text is None:
                self._config_error = f"缺少配置：{path}"
            else:
                try:
                    data = json.loads(text)
                except ValueError as exc:
                    self._config_error = f"配置 JSON 非法：{exc}"
                else:
                    if isinstance(data, dict):
                        self._config = data
                    else:
                        self._config_error = "配置必须是 JSON 对象"
        return self._config

    def manifest(self) -> dict | None:
        if not self._manifest_loaded:
            self._manifest_loaded = True
            self._manifest_error = ""
            path = self.root / "docs/crew/manifest.json"
            text = read_text(path)
            if text is None:
                self._manifest_error = f"缺少 manifest：{path}"
            else:
                try:
                    data = json.loads(text)
                except ValueError as exc:
                    self._manifest_error = f"manifest JSON 非法：{exc}"
                else:
                    if isinstance(data, dict):
                        self._manifest = data
                    else:
                        self._manifest_error = "manifest 必须是 JSON 对象"
        return self._manifest

    def crew(self) -> Path | None:
        if self._crew is None and not self._crew_error:
            try:
                self._crew = crew_dir(self.root)
            except CrewPathsError as exc:
                self._crew_error = str(exc)
        return self._crew

    def skill_root(self) -> Path | None:
        config = self.config()
        if not config:
            return None
        raw = config.get("skillRoot")
        if not isinstance(raw, str) or not raw.strip():
            return None
        return resolve_under(self.root, raw)

    def source_root(self) -> Path | None:
        if self.check_source:
            return Path(self.check_source).expanduser().resolve()
        return self.skill_root()

    def manifest_entries(self, kind: str) -> list[dict]:
        manifest = self.manifest() or {}
        entries = manifest.get("entries")
        if not isinstance(entries, list):
            return []
        return [entry for entry in entries
                if isinstance(entry, dict) and entry.get("kind") == kind]

    def managed_script_names(self, source: Path) -> list[str]:
        """受管脚本覆盖集=源 AST 清单 ∪ manifest entries ∪ 本进程 init 清单。

        项目内安装的 init 清单可能滞后一代（首升中间态）；源新增脚本只有读源侧
        AST 清单才可见，否则会漏报「项目缺失 scripts/<新脚本>」。upgrade 缺失或
        读取失败时回退本进程清单（不劣于旧行为）。
        """
        names: list[str] = []
        reader = getattr(upgrade_lib, "source_script_manifest", None)
        if callable(reader):
            names.extend(reader(source))
        names.extend(init_lib.SCRIPT_MANIFEST)
        for entry in self.manifest_entries("file"):
            rel = str(entry.get("path") or "")
            if rel.startswith("scripts/") and rel.endswith((".py", ".sh")):
                names.append(Path(rel).name)
        return list(dict.fromkeys(name for name in names if name))

    def role_entries(self) -> list[dict]:
        entries: list[dict] = []
        qoder_dir = self.root / ".qoder/agents"
        for path in sorted(qoder_dir.glob("*.md")):
            entries.append({"path": path, "runtime": "qoder", "custom": False})
        custom_dir = qoder_dir / "custom"
        for path in sorted(custom_dir.glob("*.md")):
            entries.append({"path": path, "runtime": "qoder", "custom": True})
        oc_dir = self.root / ".opencode/agent"
        for path in sorted(oc_dir.glob("*.md")):
            if path.name.startswith("crew-"):
                continue  # managed 组合基础代理，不是项目角色
            custom = path.name.startswith("custom-")
            entries.append({"path": path, "runtime": "opencode", "custom": custom})
        cl_dir = self.root / ".claude/agents"
        if cl_dir.is_dir():
            for path in sorted(cl_dir.glob("*.md")):
                if path.name.startswith("crew-"):
                    continue  # managed 组合基础代理，不是项目角色
                custom = path.name.startswith("custom-")
                entries.append({"path": path, "runtime": "claude", "custom": custom})
        for entry in entries:
            stem = entry["path"].stem
            if entry["runtime"] in ("opencode", "claude") and entry["custom"] \
                    and stem.startswith("custom-"):
                stem = stem[len("custom-"):]
            entry["id"] = stem
        return entries

    def nested_role_files(self) -> list[Path]:
        nested: list[Path] = []
        qoder_custom = self.root / ".qoder/agents/custom"
        if qoder_custom.is_dir():
            nested.extend(path for path in qoder_custom.rglob("*.md")
                          if path.parent != qoder_custom)
        oc_dir = self.root / ".opencode/agent"
        if oc_dir.is_dir():
            nested.extend(path for path in oc_dir.rglob("*.md")
                          if path.parent != oc_dir)
        cl_dir = self.root / ".claude/agents"
        if cl_dir.is_dir():
            nested.extend(path for path in cl_dir.rglob("*.md")
                          if path.parent != cl_dir)
        return sorted(nested)

    # ---------- 通用 ----------

    def _parse_role(self, entry: dict) -> tuple[dict | None, str]:
        try:
            parsed = dispatch_lib.parse_project_role(
                self.root, entry["path"], entry["runtime"], entry["custom"]
            )
            return parsed, ""
        except dispatch_lib.DispatchError as exc:
            return None, str(exc)

    def _descriptor_errors(self, parsed: dict) -> list[str]:
        descriptor = parsed.get("descriptor") or {}
        extends = descriptor.get("extends")
        base_role = extends[6:] if isinstance(extends, str) and extends.startswith("skill:") else None
        base_gates = dispatch_lib.CORE_ROLES.get(base_role or "", {}).get("gates", [])
        config = self.config() or {}
        _, errors = dispatch_lib.validate_descriptor(parsed, config, base_gates)
        return errors

    def _manifest_block_hash(self) -> tuple[str | None, str | None]:
        for entry in self.manifest_entries("block"):
            if entry.get("path") in {ORCHESTRATION_REL, "AGENTS.md"}:
                return entry.get("blockSha256"), entry.get("renderVersion")
        return None, None

    def _skip_scan_path(self, path: Path, archived: bool = False) -> bool:
        rel = path.relative_to(self.root).as_posix()
        if any(part in crew_util.THIRD_PARTY_DIRS for part in Path(rel).parts):
            return True
        return archived and rel.startswith(ARCHIVED_DOCS_PREFIX)

    def _is_git_ignored(self, rel: str) -> bool:
        """git 仓内被忽略的路径不算项目内容；非 git/无 git 时按未忽略处理。"""
        rc, _, _ = self._run_cli(
            ["git", "-C", str(self.root), "check-ignore", "-q", "--", rel])
        return rc == 0

    # ================= A. manifest =================

    def check_manifest_schema(self) -> Result:
        manifest = self.manifest()
        if manifest is None:
            return Result("manifest.schema", "fail", self._manifest_error,
                          next="先跑 init/upgrade 生成 docs/crew/manifest.json")
        problems: list[str] = []
        if manifest.get("manifestVersion") != 1:
            problems.append(f"manifestVersion={manifest.get('manifestVersion')!r}（支持 1）")
        for key in ("skillVersion", "projectId"):
            if not isinstance(manifest.get(key), str) or not manifest.get(key):
                problems.append(f"缺 {key}")
        entries = manifest.get("entries")
        if not isinstance(entries, list):
            problems.append("entries 必须是数组")
            entries = []
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict) or entry.get("kind") not in {"file", "block"}:
                problems.append(f"entries[{index}] kind 必须是 file/block")
                continue
            path = str(entry.get("path") or "")
            basename = Path(path).name
            if basename in crew_util.COPY_BASENAMES:
                problems.append(f"entries[{index}] 登记了规则/验收副本：{path}")
            if entry["kind"] == "file":
                for key in ("path", "sha256"):
                    if not entry.get(key):
                        problems.append(f"entries[{index}] 缺 {key}")
            else:
                for key in ("path", "marker", "blockSha256", "renderVersion"):
                    if not entry.get(key):
                        problems.append(f"entries[{index}] 缺 {key}")
        role_stubs = manifest.get("roleStubs", [])
        if not isinstance(role_stubs, list):
            problems.append("roleStubs 必须是数组")
        if problems:
            return Result("manifest.schema", "fail", "；".join(problems),
                          evidence={"path": "docs/crew/manifest.json"})
        return Result("manifest.schema", "pass",
                      f"manifestVersion=1；entries={len(entries)}")

    def check_manifest_hash_file(self) -> Result:
        if self.manifest() is None:
            return Result("manifest.hash.file", "fail", self._manifest_error)
        entries = self.manifest_entries("file")
        problems: list[str] = []
        for entry in entries:
            rel = str(entry.get("path") or "")
            if not rel.startswith("scripts/") or not rel.endswith((".py", ".sh")):
                problems.append(f"{rel} 不是受管脚本（scripts/*.py|sh）")
                continue
            path = self.root / rel
            if not path.is_file():
                problems.append(f"{rel} 不存在")
                continue
            actual = sha256_text_file(path)
            if not same_hash(entry.get("sha256"), actual):
                problems.append(f"{rel} sha256 不一致（manifest={entry.get('sha256')} actual={actual}）")
        if problems:
            return Result("manifest.hash.file", "fail", "；".join(problems))
        return Result("manifest.hash.file", "pass", f"{len(entries)} 个受管脚本 hash 一致")

    def check_manifest_hash_block(self) -> Result:
        if self.manifest() is None:
            return Result("manifest.hash.block", "fail", self._manifest_error)
        entries = self.manifest_entries("block")
        if not entries:
            return Result("manifest.hash.block", "fail",
                          "manifest 未登记编排文件 block 条目")
        problems: list[str] = []
        for entry in entries:
            rel = str(entry.get("path") or "")
            path = self.root / rel
            text = read_text(path)
            if text is None:
                problems.append(f"{rel} 不存在")
                continue
            body, errors = block_body(text)
            if errors:
                problems.append(f"{rel}: {'；'.join(errors)}")
                continue
            actual = sha256_bytes((body or "").encode("utf-8"))
            if not same_hash(entry.get("blockSha256"), actual):
                problems.append(f"{rel} blockSha256 不一致（manifest={entry.get('blockSha256')} actual={actual}）")
            if entry.get("sha256"):
                problems.append(f"{rel} 不得存整文件 sha256")
        if problems:
            return Result("manifest.hash.block", "fail", "；".join(problems))
        return Result("manifest.hash.block", "pass", f"{len(entries)} 个 block hash 一致")

    def check_manifest_config(self) -> Result:
        if self.manifest() is None:
            return Result("manifest.config", "fail", self._manifest_error)
        config = self.config()
        if config is None:
            return Result("manifest.config", "fail", self._config_error)
        stored = self.manifest().get("configHash")
        actual = config_hash(config)
        if not stored:
            return Result("manifest.config", "warn", "manifest 缺 configHash",
                          next="init --refresh-block --confirm 重算 manifest")
        if not same_hash(stored, actual):
            return Result(
                "manifest.config", "warn",
                f"configHash 不一致（manifest={stored} actual={actual}）",
                next="init --refresh-block --confirm（重算 manifest configHash，不改配置文件）",
            )
        return Result("manifest.config", "pass", "configHash 一致")

    def check_manifest_role_stubs(self) -> Result:
        if self.manifest() is None:
            return Result("manifest.roleStubs", "fail", self._manifest_error)
        stubs = self.manifest().get("roleStubs") or []
        entry_paths = {entry.get("path") for entry in self.manifest_entries("file")}
        problems: list[str] = []
        warns: list[str] = []
        expected_edits = 0
        for stub in stubs:
            if not isinstance(stub, dict):
                problems.append("roleStubs 条目必须是对象")
                continue
            rel = stub.get("path")
            if not rel:
                problems.append("roleStubs 条目缺 path")
                continue
            if rel in entry_paths:
                problems.append(f"{rel} 被列入受管 entries")
            path = self.root / rel
            if not path.is_file():
                problems.append(f"{rel} 不存在")
                continue
            if stub.get("managed") is not False:
                problems.append(f"{rel} managed 必须为 false")
            if stub.get("sha256") and not same_hash(stub.get("sha256"), sha256_bytes(path.read_bytes())):
                if stub.get("managed") is False:
                    expected_edits += 1
                else:
                    warns.append(f"{rel} 项目已编辑（project-modified）")
        if problems:
            return Result("manifest.roleStubs", "fail", "；".join(problems))
        if warns:
            return Result("manifest.roleStubs", "warn", "；".join(warns))
        detail = f"{len(stubs)} 条 stub 记录"
        if expected_edits:
            detail += (f"；{expected_edits} 个 managed:false 覆盖层有项目编辑（预期，"
                       "基线由 init/upgrade 刷新）")
        return Result("manifest.roleStubs", "pass", detail)

    def check_manifest_orphan(self) -> Result:
        if self.manifest() is None:
            return Result("manifest.orphan", "fail", self._manifest_error)
        missing = [str(entry.get("path")) for entry in self.manifest_entries("file")
                   if not (self.root / str(entry.get("path"))).is_file()]
        if missing:
            return Result("manifest.orphan", "fail", f"manifest 指向不存在文件：{missing}")
        registered = {str(entry.get("path")) for entry in self.manifest_entries("file")}
        config = self.config() or {}
        hooks = config.get("hooks") if isinstance(config.get("hooks"), dict) else {}
        project_scripts = hooks.get("projectScripts")
        if isinstance(project_scripts, list):
            for entry in project_scripts:
                if isinstance(entry, dict):
                    rel = entry.get("path")
                    if isinstance(rel, str) and rel:
                        registered.add(rel)
        scripts = self.root / "scripts"
        orphans: list[str] = []
        if scripts.is_dir():
            for path in sorted(scripts.rglob("*")):
                rel = path.relative_to(self.root).as_posix()
                if not path.is_file() or path.suffix not in (".py", ".sh"):
                    continue
                if rel.startswith("scripts/custom/") or "tests/" in rel or "__pycache__" in rel:
                    continue
                if rel not in registered:
                    orphans.append(rel)
        if orphans:
            return Result("manifest.orphan", "warn",
                          f"未登记脚本：{orphans}",
                          next="init/upgrade 纳入 manifest，或移到 scripts/custom/")
        return Result("manifest.orphan", "pass", "无孤儿受管脚本")

    # ================= B. AGENTS =================

    def check_agents_markers(self) -> Result:
        path = self.root / "AGENTS.md"
        text = read_text(path)
        if text is None:
            return Result("agents.markers", "fail", "AGENTS.md 不存在",
                          next="python3 scripts/init.py --yes")
        info = marker_info(text)
        if info["starts"] or info["ends"]:
            # 旧受管块（兼容）：可读但提示迁移到独立编排文件
            _, errors = block_body(text)
            if errors:
                return Result("agents.markers", "fail", "；".join(errors),
                              evidence={"lines": info["starts"] + info["ends"]},
                              next="python3 scripts/init.py --yes")
            return Result("agents.markers", "pass",
                          "旧受管块（兼容）；下次 init/upgrade 迁移为独立编排文件")
        if not has_agents_ref(text):
            return Result("agents.markers", "fail", "AGENTS.md 无编排引用",
                          next="python3 scripts/init.py --yes")
        orch_text = read_text(self.root / ORCHESTRATION_REL)
        if orch_text is None:
            return Result("agents.markers", "fail", f"缺 {ORCHESTRATION_REL}",
                          next="python3 scripts/init.py --yes")
        _, errors = block_body(orch_text)
        if errors:
            return Result("agents.markers", "fail",
                          "独立编排文件标记非法：" + "；".join(errors),
                          next="python3 scripts/init.py --refresh-block --confirm")
        return Result("agents.markers", "pass",
                      "AGENTS 引用行 + 独立编排文件标记合法")

    def check_agents_block(self) -> Result:
        agents_text = read_text(self.root / "AGENTS.md")
        if agents_text is None:
            return Result("agents.block", "fail", "AGENTS.md 不存在")
        if marker_info(agents_text)["starts"]:
            body, errors = block_body(agents_text)  # 旧受管块
            target = "AGENTS.md"
        else:
            orch_text = read_text(self.root / ORCHESTRATION_REL)
            if orch_text is None:
                return Result("agents.block", "fail", f"缺 {ORCHESTRATION_REL}",
                              next="python3 scripts/init.py --yes")
            body, errors = block_body(orch_text)
            target = ORCHESTRATION_REL
        if errors:
            return Result("agents.block", "fail", "；".join(errors))
        line_count = body.count("\n")
        problems: list[str] = []
        if not body.strip():
            problems.append("块体为空")
        if line_count > BLOCK_LINE_LIMIT:
            problems.append(f"块体 {line_count} 行 > {BLOCK_LINE_LIMIT}")
        if MARK_START in body:
            problems.append("块体内嵌套 start 标记")
        tokens = sorted(set(RESIDUAL_TOKEN_RE.findall(body)))
        if tokens:
            problems.append(f"块内未解析 token：{tokens}")
        config = self.config() or {}
        pointer_problem = agents_block_pointer_problem(
            body, self.skill_root(), config.get("skillRoot"))
        if pointer_problem:
            problems.append(pointer_problem)
        stored, _ = self._manifest_block_hash()
        actual = sha256_bytes(body.encode("utf-8"))
        if stored and not same_hash(stored, actual):
            problems.append(f"blockSha256 不一致（manifest={stored} actual={actual}）")
        if problems:
            next_step = "init --refresh-block --confirm" if any(
                key in "；".join(problems) for key in ("stale", "blockSha256")) else ""
            return Result("agents.block", "fail", "；".join(problems),
                          evidence={"lines": line_count}, next=next_step)
        if not stored:
            return Result("agents.block", "warn", "块体合法，但 manifest 未登记 block hash",
                          next="init --refresh-block --confirm")
        return Result("agents.block", "pass",
                      f"{target} 块体 {line_count} 行；blockSha256 一致")

    def check_agents_template_drift(self) -> Result:
        """T35：按当前技能模板渲染比对 AGENTS 受管块（模板升级/配置变更 → 过期）。"""
        if init_lib is None:
            return Result("agents.drift", "skip", "init 模块不可用，跳过模板渲染比对")
        skill_root = self.skill_root()
        if skill_root is None or not skill_root.is_dir():
            return Result("agents.drift", "skip", f"skillRoot 不可读：{skill_root}")
        templates = skill_root / "templates"
        template = templates / "AGENTS-编排节.md"
        if not template.is_file():
            return Result("agents.drift", "skip", f"技能模板不可读：{template}")
        text = read_text(self.root / "AGENTS.md")
        if text is None:
            return Result("agents.drift", "skip", "AGENTS.md 不存在（由 agents.block 负责）")
        if marker_info(text)["starts"]:
            target_text = text  # 旧受管块
        else:
            target_text = read_text(self.root / ORCHESTRATION_REL)
            if target_text is None:
                return Result("agents.drift", "skip",
                              "独立编排文件缺失（由 agents.markers 负责）")
        body, errors = block_body(target_text)
        if errors:
            return Result("agents.drift", "skip", "编排标记非法（由 agents.markers 负责）")
        try:
            cfg, _ = init_lib.load_config(self.root, templates)
            cfg = init_lib.prepare_config(
                self.root, cfg, None, init_lib.read_skill_version(skill_root),
                source_dir=skill_root)
            rendered = init_lib.marker_scan(init_lib.render_agents_section(
                templates, init_lib.render_context(cfg, self.root)))["body"]
        except Exception as exc:  # noqa: BLE001 - 配置/模板不可读按 skip，不误报
            return Result("agents.drift", "skip",
                          f"模板渲染不可用：{type(exc).__name__}: {exc}")
        if body != rendered:
            return Result(
                "agents.drift", "warn",
                "独立编排文件已过期：与当前技能模板渲染不一致"
                "（技能模板已升级或渲染配置已变更）",
                evidence={"blockSha256": sha256_bytes(body.encode("utf-8")),
                          "renderedSha256": sha256_bytes(rendered.encode("utf-8"))},
                next="python3 scripts/init.py --refresh-block --confirm",
            )
        return Result("agents.drift", "pass", "独立编排文件与当前技能模板渲染一致")

    def check_agents_budget(self) -> Result:
        path = self.root / "AGENTS.md"
        try:
            # S1：按磁盘字节口径读取（不用 read_text 的 universal newlines），
            # 保证 total_bytes / block_bytes / owned_bytes 与磁盘一致（含 CRLF）。
            text = path.read_bytes().decode("utf-8")
        except FileNotFoundError:
            return Result("agents.budget", "skip", "AGENTS.md 不存在（由 agents.markers 负责）")
        except OSError as exc:
            return Result("agents.budget", "skip", f"AGENTS.md 不可读：{exc}")
        except UnicodeDecodeError as exc:
            return Result("agents.budget", "skip", f"AGENTS.md 非 UTF-8：{exc}")
        info = marker_info(text)
        if len(info["starts"]) != 1 or len(info["ends"]) != 1:
            if not has_agents_ref(text):
                return Result("agents.budget", "skip",
                              "AGENTS.md 无编排引用/旧标记（由 agents.markers 负责）")
            total_bytes = len(text.encode("utf-8"))
            total_lines = len(text.splitlines())
            block_bytes = 0  # T189：正文已移出 AGENTS.md
        else:
            total_bytes = len(text.encode("utf-8"))
            total_lines = len(text.splitlines())
            start, end = info["starts"][0], info["ends"][0]
            # 保留行尾（CRLF 时每行 2B），与标记之间的磁盘原始切片逐字节一致
            lines = text.splitlines(keepends=True)
            block_bytes = len("".join(lines[start:end])[len(MARK_START):].encode("utf-8"))
        owned_bytes = total_bytes - block_bytes
        owned_ratio = owned_bytes / total_bytes if total_bytes else 0.0
        triggers: list[str] = []
        if total_bytes > AGENTS_BUDGET_MAX_BYTES:
            triggers.append(f"全文 >{AGENTS_BUDGET_MAX_BYTES} 字节")
        if total_lines > AGENTS_BUDGET_MAX_LINES:
            triggers.append(f"全文 >{AGENTS_BUDGET_MAX_LINES} 行")
        # 整数比较避免浮点误差：恰 65.0% 不应命中（要求严格大于）
        if (owned_bytes * 100 > total_bytes * int(AGENTS_BUDGET_OWNED_RATIO * 100)
                and total_bytes > AGENTS_BUDGET_OWNED_MIN_BYTES):
            triggers.append(
                f"项目自有段 >{AGENTS_BUDGET_OWNED_RATIO:.0%} 且全文 "
                f">{AGENTS_BUDGET_OWNED_MIN_BYTES} 字节")
        detail = (
            f"全文 {total_bytes} 字节 / {total_lines} 行；受管块 {block_bytes} 字节；"
            f"项目自有段 {owned_bytes} 字节（{owned_ratio:.1%}）；"
            f"阈值：>{AGENTS_BUDGET_MAX_BYTES} 字节 或 >{AGENTS_BUDGET_MAX_LINES} 行 或 "
            f"（自有段 >{AGENTS_BUDGET_OWNED_RATIO:.0%} 且全文 "
            f">{AGENTS_BUDGET_OWNED_MIN_BYTES} 字节）"
        )
        if triggers:
            return Result("agents.budget", "warn",
                          detail + "；触发：" + "、".join(triggers),
                          evidence={"bytes": total_bytes, "lines": total_lines,
                                    "blockBytes": block_bytes, "ownedRatio": round(owned_ratio, 4)},
                          next=AGENTS_BUDGET_NEXT)
        return Result("agents.budget", "pass", detail)

    def check_agents_duplicate(self) -> Result:
        text = read_text(self.root / "AGENTS.md")
        if text is None:
            return Result("agents.duplicate", "fail", "AGENTS.md 不存在")
        seen: dict[str, int] = {}
        duplicates: list[str] = []
        for line_no, _, title in headings(text):
            key = normalize_line(title)
            if key in seen:
                duplicates.append(f"{title}（行 {seen[key] + 1}/{line_no + 1}）")
            else:
                seen[key] = line_no
        if duplicates:
            return Result("agents.duplicate", "fail", "重复标题：" + "；".join(duplicates))
        return Result("agents.duplicate", "pass", "无重复标题")

    def check_agents_pending(self) -> Result:
        text = read_text(self.root / "AGENTS.md")
        if text is None:
            return Result("agents.pending", "fail", "AGENTS.md 不存在",
                          next="python3 scripts/init.py --yes")
        if has_agents_ref(text) and (self.root / ORCHESTRATION_REL).is_file():
            return Result("agents.pending", "pass", "AGENTS.md 已接入独立编排文件")
        if marker_info(text)["starts"]:
            return Result("agents.pending", "pass", "旧受管块（兼容）")
        return Result("agents.pending", "fail", "无编排引用且无旧受管块",
                      next="python3 scripts/init.py --yes")

    # ================= C. docs =================

    def check_docs_pointers(self) -> Result:
        problems: list[str] = []
        files: list[Path] = []
        config = self.config() or {}
        agents = self.root / "AGENTS.md"
        if agents.is_file():
            files.append(agents)
        orchestration = self.root / ORCHESTRATION_REL
        if orchestration.is_file():
            files.append(orchestration)
        files.extend(entry["path"] for entry in self.role_entries())
        for path in files:
            text = read_text(path) or ""
            rel = path.relative_to(self.root).as_posix()
            for line_no, line in enumerate(text.splitlines(), 1):
                for token in RESIDUAL_TOKEN_RE.findall(line):
                    problems.append(f"{rel}:{line_no} 残留 {token}")
        agents_text = read_text(agents) if agents.is_file() else None
        if agents_text:
            if marker_info(agents_text)["starts"]:
                block_text = agents_text
            else:
                block_text = read_text(orchestration) or ""
            body, _ = block_body(block_text) if block_text else (None, None)
            pointer_problem = agents_block_pointer_problem(
                body or "", self.skill_root(), config.get("skillRoot"))
            if pointer_problem:
                problems.append("AGENTS.md " + pointer_problem)
        # project-ext 以配置 paths.projectExt 为唯一真源：目录必须存在（init 负责创建）；
        # 受管块由模板渲染，自定义 projectExt 时块内默认字面量不算断链。
        hooks = config.get("hooks") if isinstance(config.get("hooks"), dict) else {}
        paths = hooks.get("paths") if isinstance(hooks.get("paths"), dict) else {}
        project_ext = str(paths.get("projectExt") or DEFAULT_PROJECT_EXT).strip().rstrip("/")
        if not (self.root / project_ext).is_dir():
            problems.append(f"paths.projectExt 目录不存在：{project_ext}/")
        # 角色文件正文由项目自维护：引用配置路径或默认 project-ext 路径都要求目录存在
        ext_tokens = sorted({f"{project_ext}/", f"{DEFAULT_PROJECT_EXT}/"})
        for entry in self.role_entries():
            text = read_text(entry["path"]) or ""
            rel = entry["path"].relative_to(self.root).as_posix()
            for token in ext_tokens:
                if token in text and not (self.root / token).is_dir():
                    problems.append(f"{rel} 正文引用 {token}，但目录不存在")
        role_ext = ((config.get("hooks") or {}).get("roleExt")
                    if isinstance(config.get("hooks"), dict) else None)
        if isinstance(role_ext, dict):
            known = CORE_IDS | {entry["id"] for entry in self.role_entries()}
            for role_id, rel in role_ext.items():
                if role_id not in known and role_id != "_common":
                    problems.append(f"roleExt 未知角色：{role_id}")
                    continue
                if not (self.root / str(rel)).is_file():
                    problems.append(f"roleExt 文件不存在：{rel}")
        if problems:
            next_steps: list[str] = []
            if any("stale" in item for item in problems):
                next_steps.append("init --refresh-block --confirm")
            if any("正文引用" in item for item in problems):
                next_steps.append("修正指针或运行 python3 scripts/init.py --yes")
            elif any("目录不存在" in item for item in problems):
                next_steps.append("python3 scripts/init.py --yes")
            return Result("docs.pointers", "fail", "；".join(problems[:20]),
                          evidence={"count": len(problems)}, next="；".join(next_steps))
        return Result("docs.pointers", "pass", f"扫描 {len(files)} 个项目文件，无残留 token/断链")

    def check_docs_duplicate(self) -> Result:
        config = self.config() or {}
        hooks = config.get("hooks") if isinstance(config.get("hooks"), dict) else {}
        paths = hooks.get("paths") if isinstance(hooks.get("paths"), dict) else {}
        files: list[Path] = []
        if (self.root / "AGENTS.md").is_file():
            files.append(self.root / "AGENTS.md")
        topology = paths.get("topology")
        if topology and (self.root / str(topology)).is_file():
            files.append(self.root / str(topology))
        ext_dir = paths.get("projectExt")
        if ext_dir and (self.root / str(ext_dir)).is_dir():
            files.extend(sorted((self.root / str(ext_dir)).glob("*.md")))
        files.extend(entry["path"] for entry in self.role_entries())
        docs_dir = self.root / "docs"
        if docs_dir.is_dir():
            for path in sorted(docs_dir.rglob("*.md")):
                if ORCH_DOC_NAME_RE.search(path.name) and path not in files:
                    files.append(path)
        occurrences: dict[str, list[str]] = {}
        for path in files:
            rel = path.relative_to(self.root).as_posix()
            in_fence = False
            for line_no, line in enumerate((read_text(path) or "").splitlines(), 1):
                stripped = line.strip()
                if stripped.startswith("```") or stripped.startswith("~~~"):
                    in_fence = not in_fence
                    continue
                if in_fence or not stripped or stripped.startswith("#"):
                    continue
                normalized = normalize_line(line)
                if len(normalized) < 30:
                    continue
                occurrences.setdefault(normalized, []).append(f"{rel}:{line_no}")
        def _role_only(locations: list[str]) -> bool:
            """三栈角色文件互比不判重复（角色文件本就同构；与 crew-lint is_role 同口径）。"""
            paths = {loc.rsplit(":", 1)[0] for loc in locations}
            return all(path.startswith(ROLE_FILE_PREFIXES) for path in paths)

        duplicates = [
            f"{locations[0]} 与 {locations[1]} 重复同一规则句"
            for locations in occurrences.values()
            if len({loc.rsplit(":", 1)[0] for loc in locations}) >= 2
            and not _role_only(locations)
        ]
        if duplicates:
            return Result("docs.duplicate", "fail", "；".join(duplicates[:10]),
                          evidence={"count": len(duplicates)})
        return Result("docs.duplicate", "pass", f"扫描 {len(files)} 个项目文件，无跨文档重复规则句")

    def check_skill_source(self) -> Result:
        config = self.config()
        if config is None:
            return Result("skill.source", "fail", self._config_error)
        raw = config.get("skillRoot")
        if not isinstance(raw, str) or not raw.strip():
            return Result("skill.source", "fail", "配置缺 skillRoot")
        skill_root = resolve_under(self.root, raw)
        if not skill_root.is_dir():
            return Result("skill.source", "fail", f"skillRoot 不存在或不可读：{skill_root}")
        problems: list[str] = []
        warns: list[str] = []
        worktree: Path | None = None
        if not is_inside(skill_root, self.root):
            worktree = linked_worktree_root(skill_root)
            if worktree is not None:
                warns.append(f"skillRoot 指向开发 worktree：{worktree}"
                             "（源随开发分支漂移，安装版本易失配）")
        if Path(raw).is_absolute():
            warns.append("skillRoot 是绝对路径（不可移植）")
        elif is_inside(skill_root, self.root):
            rel = skill_root.resolve().relative_to(self.root.resolve()).as_posix()
            if not (rel.startswith(".qoder/skills/") or rel.startswith(".opencode/skills/")):
                problems.append(f"skillRoot 位置非法：{rel}（只允许 .qoder/skills/ 或 .opencode/skills/）")
        copies: list[str] = []
        source_names = set(crew_util.SOURCE_COPY_BASENAMES)
        for path in self.root.rglob("*"):
            rel = path.relative_to(self.root).as_posix()
            if not path.is_file() or rel.startswith(".git/") or rel.startswith(".planning/"):
                continue
            if self._skip_scan_path(path):
                continue
            if rel.startswith(crew_util.PROJECT_SKILLS_PREFIXES):
                continue  # 项目级 skills 目录由技能安装器管理，不判技能源副本
            if path.name in source_names and not is_inside(path, skill_root):
                if self._is_git_ignored(rel):
                    continue  # 被 .gitignore 忽略的外部技能源（如 skill-src/）不算项目副本
                copies.append(rel)
        if copies:
            problems.append(f"项目内出现技能源/规则副本：{sorted(set(copies))}")
        if problems:
            return Result("skill.source", "fail", "；".join(problems))
        if warns:
            if worktree is not None:
                next_step = ("将 skillRoot 改指稳定分发副本（如 skills/engineering/agent-crew "
                             "指向 repos/local 实体），避免依赖开发 worktree 造成版本漂移")
            else:
                next_step = "可移植时改用项目相对路径 .qoder/skills/agent-crew"
            return Result("skill.source", "warn", "；".join(warns), next=next_step)
        return Result("skill.source", "pass", f"skillRoot 合法：{skill_root}")

    def check_docs_links(self) -> Result:
        files: list[Path] = []
        if (self.root / "AGENTS.md").is_file():
            files.append(self.root / "AGENTS.md")
        docs = self.root / "docs"
        if docs.is_dir():
            files.extend(sorted(path for path in docs.rglob("*.md")
                                if not self._skip_scan_path(path, archived=True)))
        files.extend(entry["path"] for entry in self.role_entries()
                     if not self._skip_scan_path(entry["path"]))
        broken: list[str] = []
        for path in files:
            text = read_text(path) or ""
            rel = path.relative_to(self.root).as_posix()
            for line_no, line in enumerate(text.splitlines(), 1):
                for target in LINK_RE.findall(line):
                    if target.startswith(("http://", "https://", "mailto:", "#")):
                        continue
                    clean = target.split("#", 1)[0]
                    if not clean:
                        continue
                    resolved = Path(clean) if Path(clean).is_absolute() else path.parent / clean
                    if not resolved.exists():
                        broken.append(f"{rel}:{line_no} -> {target}")
        if broken:
            return Result("docs.links", "warn", "断链：" + "；".join(broken[:10]),
                          evidence={"count": len(broken)})
        return Result("docs.links", "pass", f"扫描 {len(files)} 个 Markdown 相对链接")

    # ================= D. config =================

    def check_config_schema(self) -> Result:
        config = self.config()
        if config is None:
            return Result("config.schema", "fail", self._config_error)
        problems: list[str] = []
        warnings: list[str] = []
        unknown = sorted(key for key in config
                         if not key.startswith("_") and key not in CORE_TOP_KEYS)
        # 旧项目遗留的未知键：空值只 warn（删行即清零），非空仍 fail。
        empty_unknown = [key for key in unknown
                         if config.get(key) in (None, "", [], {})]
        hard_unknown = [key for key in unknown if key not in empty_unknown]
        if empty_unknown:
            warnings.append(f"未知配置键（空值，已忽略）：{empty_unknown}")
        if hard_unknown:
            problems.append(f"未知配置键：{hard_unknown}")
        capacity = config.get("capacity")
        if capacity is not None:
            problems.extend(_schema_capacity_problems(capacity))
        project_id = config.get("projectId")
        if not isinstance(project_id, str) or not dispatch_lib.ROLE_ID_RE.match(project_id):
            problems.append(f"projectId 非法：{project_id!r}")
        if not isinstance(config.get("skillRoot"), str) or not config.get("skillRoot"):
            problems.append("缺 skillRoot")
        if not isinstance(config.get("skillVersion"), str) or not config.get("skillVersion"):
            problems.append("缺 skillVersion")
        occupancy = config.get("occupancy")
        if occupancy is not None:
            problems.extend(_schema_occupancy_problems(occupancy))
        retro = config.get("retro")
        if retro is not None:
            problems.extend(_schema_retro_problems(retro))
        debug = config.get("debug")
        if debug is not None:
            problems.extend(_schema_debug_problems(debug))
        guard = config.get("guard")
        if guard is not None:
            problems.extend(_schema_guard_problems(guard))
        warnings.extend(_schema_guard_warnings(guard))
        dedupe = config.get("dispatchDedupe")
        if dedupe is not None:
            problems.extend(_schema_dispatch_dedupe_problems(dedupe))
        problems.extend(_schema_roles_problems(config.get("roles"), self.role_entries))
        if problems:
            return Result("config.schema", "fail", "；".join(problems),
                          evidence={"path": ".planning/orchestration.json"})
        if warnings:
            if empty_unknown:
                next_step = ("确认后删除空值未知键：" + "、".join(empty_unknown)
                             + "；非空未知键必须改为已知键")
            else:
                next_step = "把 guard.helmMissingRounds 改为 1–60 的整数"
            return Result("config.schema", "warn", "；".join(warnings),
                          evidence={"path": ".planning/orchestration.json"},
                          next=next_step)
        return Result("config.schema", "pass", "配置 schema 合法")

    def check_verify_version(self) -> Result:
        """S9-C：verify-crew 各篇「适用版本」与配置 skillVersion 不符 → warn（聚合）。"""
        config = self.config() or {}
        version = str(config.get("skillVersion") or "").strip()
        if not version:
            return Result("verify.version", "skip", "配置缺 skillVersion")
        dirs = [self.root / ".qoder/skills/verify-crew/features",
                self.root / ".opencode/skills/verify-crew/features"]
        features: list[Path] = []
        for directory in dirs:
            if directory.is_dir():
                features.extend(sorted(directory.glob("*.md")))
        features = [path for path in features if path.name != "README.md"]
        if not features:
            return Result("verify.version", "skip", "未找到 verify-crew features")
        mismatched: list[str] = []
        missing: list[str] = []
        for path in features:
            text = read_text(path) or ""
            match = re.search(r"适用版本：\s*([0-9.]+)", text)
            if not match:
                missing.append(path.name)
            elif match.group(1) != version:
                mismatched.append(f"{path.name}({match.group(1)})")
        if mismatched or missing:
            detail = (f"verify-crew {len(features)} 篇：版本不符 {len(mismatched)} 篇，"
                      f"缺适用版本 {len(missing)} 篇（当前 {version}）")
            if mismatched:
                detail += "；不符样例：" + "、".join(mismatched[:5])
            if missing:
                detail += "；缺版本样例：" + "、".join(missing[:5])
            return Result("verify.version", "warn", detail,
                          next="把这些篇的「适用版本」改为当前 skillVersion（或补版本头）")
        return Result("verify.version", "pass",
                      f"{len(features)} 篇 verify-crew 适用版本均为 {version}")

    def check_history_pickup(self) -> Result:
        """T195：72h 内最新接手首报（带 handoff_read_bytes）须引用历史查询。"""
        config = self.config() or {}
        policy = config.get("history")
        if isinstance(policy, dict) and policy.get("pickupWarn") is False:
            return Result("history.pickup", "skip",
                          "已配置关闭（history.pickupWarn=false）")
        crew = self.crew()
        if crew is None:
            return Result("history.pickup", "skip", "crew 运行时目录不可用")
        inbox = crew / "inbox"
        if not inbox.is_dir():
            return Result("history.pickup", "pass", "无回执目录，跳过首报历史检查")
        handoffs: list[tuple[float, Path, dict]] = []
        for path in inbox.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                mtime = path.stat().st_mtime
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and "handoff_read_bytes" in data:
                handoffs.append((mtime, path, data))
        if not handoffs:
            return Result("history.pickup", "pass", "无接手首报回执，跳过")
        mtime, path, data = max(handoffs, key=lambda item: item[0])
        if time.time() - mtime > HISTORY_RECEIPT_WINDOW_SECONDS:
            return Result("history.pickup", "pass",
                          f"最近接手首报已超 72h（{path.name}），不回溯告警")
        text = " ".join(
            json.dumps(data.get(key, ""), ensure_ascii=False)
            for key in ("summary", "findings", "evidence"))
        if HISTORY_REF_RE.search(text):
            return Result("history.pickup", "pass",
                          f"接手首报已引用历史（{path.name}）")
        return Result(
            "history.pickup", "warn",
            f"接手首报未见历史引用（{path.name}）",
            next="先跑 `python3 scripts/crew-read.py history <关键词>`，"
                 "把 commit/工单/回执指针写进首报；不需要时配置 "
                 "history.pickupWarn=false")

    def check_evidence_budget(self) -> Result:
        """S9-E：`.planning/**/evidence/` 下单文件 >64KB → warn（聚合一条）。"""
        planning = self.root / ".planning"
        if not planning.is_dir():
            return Result("evidence.budget", "skip", "无 .planning")
        offenders: list[tuple[str, int]] = []
        for evidence_dir in planning.rglob("evidence"):
            if not evidence_dir.is_dir():
                continue
            for path in evidence_dir.rglob("*"):
                if not path.is_file():
                    continue
                size = path.stat().st_size
                if size > EVIDENCE_FILE_WARN_BYTES:
                    offenders.append((path.relative_to(self.root).as_posix(), size))
        if offenders:
            offenders.sort(key=lambda item: -item[1])
            sample = "、".join(f"{rel} {size // 1024}KB" for rel, size in offenders[:3])
            return Result("evidence.budget", "warn",
                          f"{len(offenders)} 个 evidence 文件 >64KB：{sample}"
                          + ("…" if len(offenders) > 3 else ""),
                          next="历史大日志建议摘要化/归档；新切片按 S3 口径不强制落盘")
        return Result("evidence.budget", "pass", "evidence 单文件均 ≤64KB")

    def check_evidence_format(self) -> Result:
        """W2：`.planning/**/evidence/*.{md,txt}` 缺结论头四段 → warn（不阻断）。"""
        planning = self.root / ".planning"
        if not planning.is_dir():
            return Result("evidence.format", "skip", "无 .planning")
        files: list[Path] = []
        for evidence_dir in planning.rglob("evidence"):
            if not evidence_dir.is_dir():
                continue
            files.extend(path for path in evidence_dir.rglob("*")
                         if path.is_file() and path.suffix in (".md", ".txt"))
        if not files:
            return Result("evidence.format", "pass", "无证据文件")
        offenders: list[str] = []
        for path in sorted(files):
            missing = receipt_gate.evidence_header_missing(read_text(path) or "")
            if missing:
                offenders.append(
                    f"{path.relative_to(self.root).as_posix()} 缺 {'/'.join(missing)}")
        if offenders:
            shown = "；".join(offenders[:3])
            return Result("evidence.format", "warn",
                          f"{len(offenders)} 个证据文件缺结论头：{shown}"
                          + ("…" if len(offenders) > 3 else ""),
                          evidence={"count": len(offenders)},
                          next=EVIDENCE_FORMAT_NEXT)
        return Result("evidence.format", "pass",
                      f"{len(files)} 个证据文件头部齐全")

    def check_receipt_gate(self) -> Result:
        """W2：receiptGate 可识别 + 模板含新字段 + guard/parser 同版本安装。"""
        config = self.config() or {}
        gate = config.get("receiptGate")
        if not isinstance(gate, dict):
            return Result(
                "receipt.gate", "skip", "未配置 receiptGate",
                next="按设计 v0.7 §3.10 在 .planning/orchestration.json 补 receiptGate")
        problems: list[str] = []
        warnings: list[str] = []
        mode = gate.get("mode")
        if mode is not None and mode not in RECEIPT_GATE_MODES:
            problems.append(f"receiptGate.mode 非法：{mode!r}")
        version = gate.get("templateVersion")
        if version is not None and not (
                isinstance(version, str) and VERSION_FORMAT_RE.match(version)):
            problems.append(f"templateVersion 非法：{version!r}")
        started = gate.get("warnStartedAt")
        if started is not None and not (
                isinstance(started, str) and DATE_FORMAT_RE.match(started)):
            problems.append(f"warnStartedAt 非法：{started!r}")
        skill_root = self.skill_root()
        templates = skill_root / "templates/agents" if skill_root else None
        markers = False
        if templates is not None and templates.is_dir():
            for path in templates.rglob("*.md"):
                text = read_text(path) or ""
                if all(field in text for field in RECEIPT_TEMPLATE_FIELDS):
                    markers = True
                    break
        if mode in ("warn", "enforce") and not markers:
            warnings.append("模板未包含新回执字段（--ref/--completion/--kind）")
        guard_text = read_text(self.root / GUARD_SCRIPT) or ""
        if "import backlog_doc" in guard_text:
            registered = {str(entry.get("path"))
                          for entry in self.manifest_entries("file")}
            if not (self.root / PARSER_SCRIPT).is_file():
                problems.append(f"guard 依赖解析器但缺 {PARSER_SCRIPT}")
            if GUARD_SCRIPT not in registered:
                problems.append(f"manifest 未登记 {GUARD_SCRIPT}")
            if PARSER_SCRIPT not in registered:
                problems.append(f"manifest 未登记 {PARSER_SCRIPT}")
        if problems:
            return Result("receipt.gate", "fail", "；".join(problems),
                          next="guard 与 backlog_doc 必须同版本安装并登记 manifest"
                               "（设计 v0.7 §9）；模板未同步时先升级模板再启用闸门")
        if warnings:
            return Result("receipt.gate", "warn", "；".join(warnings),
                          next="升级角色模板到 templateVersion 后再启用闸门")
        return Result("receipt.gate", "pass",
                      f"receiptGate 可识别（mode={mode or '未设'}，"
                      f"templateVersion={version or '未设'}）；guard/parser 已同装")

    def check_config_paths(self) -> Result:
        config = self.config()
        if config is None:
            return Result("config.paths", "fail", self._config_error)
        problems: list[str] = []
        warns: list[str] = []
        skill_root = self.skill_root()
        if not skill_root or not skill_root.is_dir():
            problems.append(f"skillRoot 不存在：{skill_root}")
        hooks = config.get("hooks") if isinstance(config.get("hooks"), dict) else {}
        paths = hooks.get("paths") if isinstance(hooks.get("paths"), dict) else {}
        topology = paths.get("topology") or "docs/orchestration/topology.md"
        topology_path = self.root / str(topology)
        if not topology_path.is_file():
            if paths.get("topology"):
                problems.append(f"paths.topology 不存在：{topology}")
            else:
                warns.append(f"默认 topology 不存在：{topology}")
        elif not is_inside(topology_path, self.root) or ".git" in topology_path.parts:
            problems.append(f"paths.topology 越界：{topology}")
        ext = paths.get("projectExt")
        if ext:
            ext_path = self.root / str(ext)
            if not ext_path.is_dir():
                problems.append(f"paths.projectExt 不存在：{ext}")
        portfolio = self.root / str(config.get("portfolioDir") or ".planning/portfolio")
        if not portfolio.is_dir():
            problems.append(f"portfolioDir 不存在：{portfolio}")
        board = config.get("board") if isinstance(config.get("board"), dict) else {}
        board_path = board.get("path")
        if board_path:
            target = self.root / str(board_path)
            if not is_inside(target, self.root):
                problems.append(f"board.path 越界：{board_path}")
            elif not target.parent.is_dir():
                problems.append(f"board.path 父目录不存在：{target.parent}")
        data_dir = self.root / str(config.get("dataDir") or "data/raw/")
        if not data_dir.is_dir():
            warns.append(f"dataDir 不存在：{data_dir}")
        if problems:
            return Result("config.paths", "fail", "；".join(problems))
        if warns:
            return Result("config.paths", "warn", "；".join(warns))
        return Result("config.paths", "pass", "配置路径合法")

    def check_config_identity(self) -> Result:
        config = self.config()
        if config is None:
            return Result("config.identity", "fail", self._config_error)
        problems: list[str] = []
        warns: list[str] = []
        project_id = config.get("projectId")
        manifest = self.manifest() or {}
        if manifest.get("projectId") and manifest.get("projectId") != project_id:
            problems.append(f"projectId 与 manifest 不一致：{project_id} vs {manifest.get('projectId')}")
        helm = config.get("helm") if isinstance(config.get("helm"), dict) else {}
        name = helm.get("agentName")
        if name:
            if not dispatch_lib.INSTANCE_NAME_RE.match(str(name)):
                problems.append(f"helm.agentName 非法：{name!r}")
            elif not str(name).startswith(f"{project_id}-"):
                warns.append(f"helm.agentName 未命名空间化：{name}")
        if problems:
            return Result("config.identity", "fail", "；".join(problems))
        if warns:
            return Result("config.identity", "warn", "；".join(warns))
        return Result("config.identity", "pass", f"projectId={project_id}")

    def check_config_git_clean(self) -> Result:
        """编排配置未提交告警（FB-063）：只提醒不阻断，发布判定以 fail=0 为准。

        `orchestration.json`/`docs/crew/manifest.json` 有未提交/未跟踪改动 → warn
        （未提交配置暴露在破坏性 git 操作下的丢失风险）；干净 → pass；非 git 仓
        或 git 不可用 → skip。`--strict` 下 warn 仍按既有语义计入 rc=1。
        """
        watched = (".planning/orchestration.json", "docs/crew/manifest.json")
        rc, stdout, stderr = self._run_cli(
            ["git", "-C", str(self.root), "status", "--porcelain", "--", *watched])
        if rc != 0:
            return Result("config.git_clean", "skip",
                          f"非 git 项目或 git 不可用（rc={rc}）：{stderr.strip()[:120]}")
        dirty = [line.strip() for line in stdout.splitlines() if line.strip()]
        if dirty:
            summary = "；".join(dirty[:6]) + ("…" if len(dirty) > 6 else "")
            return Result(
                "config.git_clean", "warn",
                f"编排配置未提交 {len(dirty)} 项：{summary}",
                next=f"git add {' '.join(watched)} && git commit（或先跑 "
                     "release-check --snapshot-dir 固定快照再处置）")
        return Result("config.git_clean", "pass",
                      f"{len(watched)} 项编排配置无未提交改动（{'、'.join(watched)}）")

    # ================= D2. agents（角色→模型配置，I 切片） =================

    @staticmethod
    def _agents_entry_problems(prefix: str, entry: dict) -> list[str]:
        problems: list[str] = []
        backend = entry.get("backend")
        if backend not in AGENT_BACKENDS:
            problems.append(
                f"agents.{prefix}.backend 非法：{backend!r}"
                f"（应为 {'/'.join(AGENT_BACKENDS)}）")
        model = entry.get("model")
        if not isinstance(model, str):
            problems.append(f"agents.{prefix}.model 必须是字符串：{model!r}")
        elif model != "" and not model.strip():
            problems.append(f"agents.{prefix}.model 不得为空白字符串")
        return problems

    def check_agents_config(self) -> Result:
        """I：agents 角色→模型映射结构 + backend 命令存在性（命令缺失仅 warn）。"""
        config = self.config()
        if config is None:
            return Result("agents.config", "fail", self._config_error)
        agents = config.get("agents")
        if agents is None:
            return Result("agents.config", "skip",
                          "配置无 agents（存量项目按 init 默认回落；重跑 init --yes 可补齐）")
        if not isinstance(agents, dict):
            return Result("agents.config", "fail",
                          f"agents 必须是对象：{agents!r}", next=AGENTS_CONFIG_NEXT)
        problems: list[str] = []
        default = agents.get("default")
        roles = agents.get("roles")
        playbooks = agents.get("playbooks")
        if not isinstance(default, dict):
            problems.append("缺 agents.default 或不是对象")
            default = {}
        else:
            problems.extend(self._agents_entry_problems("default", default))
        if not isinstance(roles, dict):
            problems.append("缺 agents.roles 或不是对象")
            roles = {}
        else:
            problems.extend(_agents_roles_problems(roles, self._agents_entry_problems))
        if not isinstance(playbooks, dict):
            problems.append("缺 agents.playbooks 或不是对象")
            playbooks = {}
        else:
            problems.extend(_agents_playbooks_problems(
                playbooks, roles, self._agents_entry_problems))
        used_backends = _agents_used_backends(default, roles, playbooks)
        missing = sorted(
            f"{backend}（{BACKEND_COMMANDS[backend]}）"
            for backend in used_backends
            if shutil.which(BACKEND_COMMANDS[backend]) is None)
        if problems:
            detail = "；".join(problems[:20])
            if missing:
                detail += "；另缺命令：" + "、".join(missing)
            return Result("agents.config", "fail", detail, next=AGENTS_CONFIG_NEXT)
        summary = (f"default={default.get('backend')}；"
                   f"roles={len(roles)}；playbooks={len(playbooks)}")
        # 2.2.32/T76/S5：编排角色完备性——helm/firstmate 缺 roles 条目时起舵/大副
        # 静默落 default 模型（#88 同型配置事故）；warn 不阻断（与 start 硬拒手传
        # 同批交付，存量项目可显式接受 default 回落）。
        orchestration_missing = [
            role for role in ("helm", "firstmate") if role not in roles]
        if missing:
            return Result("agents.config", "warn",
                          summary + "；缺命令：" + "、".join(missing),
                          next=AGENTS_COMMAND_NEXT)
        if orchestration_missing:
            return Result("agents.config", "warn",
                          summary + "；编排角色缺 roles 条目："
                          + "、".join(orchestration_missing)
                          + "（将回落 agents.default；补 agents.roles.<role> 显式声明）")
        return Result("agents.config", "pass", summary)

    def check_role_frontmatter(self) -> Result:
        problems: list[str] = []
        entries = self.role_entries()
        for entry in entries:
            text = read_text(entry["path"])
            if text is None:
                problems.append(f"{entry['path'].name}: 不可读")
                continue
            frontmatter, _ = dispatch_lib.split_frontmatter(text)
            rel = entry["path"].relative_to(self.root).as_posix()
            if frontmatter is None:
                problems.append(f"{rel}: 缺 frontmatter")
                continue
            parsed = {"frontmatter": frontmatter, "rel_path": rel}
            problems.extend(dispatch_lib.validate_project_frontmatter(
                parsed, entry["id"], entry["runtime"], entry["custom"]))
            if entry["runtime"] == "opencode" and not entry["custom"]:
                parsed_full, error = self._parse_role(entry)
                if not error and self.skill_root():
                    descriptor = parsed_full.get("descriptor") or {}
                    extends = descriptor.get("extends")
                    base_role = extends[6:] if isinstance(extends, str) and extends.startswith("skill:") else None
                    base_path = (self.skill_root() / "templates/agents/opencode"
                                 / f"{base_role}.md")
                    base_text = read_text(base_path) if base_role else None
                    base_fm, _ = dispatch_lib.split_frontmatter(base_text or "")
                    base_mode = dispatch_lib.scalar(
                        (base_fm or {}).get("fields", {}).get("mode", ""))
                    mode = dispatch_lib.scalar(frontmatter["fields"].get("mode", ""))
                    if base_mode and mode and mode != base_mode:
                        problems.append(
                            f"{rel}: mode={mode!r} 必须等于基类 {base_mode!r}")
        if problems:
            return Result("role.frontmatter", "fail", "；".join(problems[:20]),
                          evidence={"roles": len(entries)})
        return Result("role.frontmatter", "pass", f"{len(entries)} 个项目角色 frontmatter 合法")

    def check_role_descriptor(self) -> Result:
        problems: list[str] = []
        entries = self.role_entries()
        for entry in entries:
            parsed, error = self._parse_role(entry)
            if error:
                problems.append(error)
                continue
            problems.extend(self._descriptor_errors(parsed))
        if problems:
            return Result("role.descriptor", "fail", "；".join(problems[:20]))
        return Result("role.descriptor", "pass", f"{len(entries)} 个描述符合法")

    def _filter_errors(self, errors: list[str], keywords: tuple[str, ...]) -> list[str]:
        return [error for error in errors if any(key in error for key in keywords)]

    def check_role_capability(self) -> Result:
        errors: list[str] = []
        for entry in self.role_entries():
            parsed, error = self._parse_role(entry)
            if error:
                continue
            errors.extend(self._filter_errors(self._descriptor_errors(parsed),
                                              ("capabilities", "capability")))
        if errors:
            return Result("role.capability", "fail", "；".join(errors[:20]))
        return Result("role.capability", "pass", "能力边界合法")

    def check_role_gates(self) -> Result:
        errors: list[str] = []
        for entry in self.role_entries():
            parsed, error = self._parse_role(entry)
            if error:
                continue
            errors.extend(self._filter_errors(
                self._descriptor_errors(parsed),
                ("gate", "第二派单入口"),
            ))
        if errors:
            return Result("role.gates", "fail", "；".join(errors[:20]))
        return Result("role.gates", "pass", "gates 声明合法（兼容 id；base ∪ appendGates）")

    def check_role_inherit(self) -> Result:
        problems: list[str] = []
        warns: list[str] = []
        expected_edits = 0
        seen: dict[tuple[str, str], str] = {}
        manifest_entries = {entry.get("path") for entry in self.manifest_entries("file")}
        stubs = {stub.get("path"): stub for stub in (self.manifest() or {}).get("roleStubs", [])
                 if isinstance(stub, dict)}
        for entry in self.role_entries():
            rel = entry["path"].relative_to(self.root).as_posix()
            key = (entry["runtime"], entry["id"])
            if key in seen:
                problems.append(f"{rel} 与 {seen[key]} 重复同一逻辑角色 {entry['id']}")
            seen[key] = rel
            if rel in manifest_entries:
                problems.append(f"{rel} 被列入受管 entries")
            parsed, error = self._parse_role(entry)
            if error:
                problems.append(error)
                continue
            errors = self._filter_errors(self._descriptor_errors(parsed),
                                         ("extends", "managed", "基类"))
            problems.extend(errors)
            stub = stubs.get(rel)
            if stub and stub.get("sha256") and not same_hash(
                    stub.get("sha256"), sha256_bytes(entry["path"].read_bytes())):
                if stub.get("managed") is False:
                    expected_edits += 1
                else:
                    warns.append(f"{rel} 项目已编辑（project-modified）")
        if problems:
            return Result("role.inherit", "fail", "；".join(problems[:20]))
        if warns:
            return Result("role.inherit", "warn", "；".join(warns))
        detail = f"{len(seen)} 个角色继承关系合法"
        if expected_edits:
            detail += (f"；{expected_edits} 个 managed:false 覆盖层有项目编辑（预期）")
        return Result("role.inherit", "pass", detail)

    def check_role_compose(self) -> Result:
        problems: list[str] = []
        entries = self.role_entries()
        for entry in entries:
            parsed, error = self._parse_role(entry)
            if error:
                problems.append(error)
                continue
            descriptor = parsed.get("descriptor") or {}
            role_id = descriptor.get("id") or entry["id"]
            outcome = dispatch_lib.build_compose(self.root, str(role_id), entry["runtime"])
            report = outcome.report
            if not outcome.ok:
                problems.extend(f"{role_id}: {item}" for item in outcome.errors)
                continue
            if report["unresolvedTokens"]:
                problems.append(f"{role_id}: unresolvedTokens={report['unresolvedTokens']}")
            if report["residualSkillRootTokens"]:
                problems.append(f"{role_id}: residualSkillRootTokens={report['residualSkillRootTokens']}")
            if report["protectedHeadingConflicts"]:
                problems.append(f"{role_id}: 受保护标题冲突 {report['protectedHeadingConflicts']}")
            if not report["basePointersPresent"]:
                problems.append(f"{role_id}: basePointersPresent=false")
            if not report["composedSha256"]:
                problems.append(f"{role_id}: 缺 composedSha256")

        if problems:
            return Result("role.compose", "fail", "；".join(problems[:20]),
                          evidence={"roles": len(entries)})
        return Result("role.compose", "pass", f"{len(entries)} 个角色组合通过（append-only，无残留 token）")

    # ---------- H2/H3 上下文预算（非阻断 warn） ----------

    def _qoder_overlay_entries(self) -> list[dict]:
        qoder_dir = self.root / ".qoder/agents"
        return [entry for entry in self.role_entries()
                if entry["runtime"] == "qoder" and entry["path"].parent == qoder_dir]

    def _composed_role_sizes(
            self, entries: list[dict]) -> tuple[list[tuple[str, int]], list[str]]:
        sizes: list[tuple[str, int]] = []
        errors: list[str] = []
        for entry in entries:
            parsed, error = self._parse_role(entry)
            if error:
                errors.append(f"{entry['id']}: {error}")
                continue
            descriptor = parsed.get("descriptor") or {}
            role_id = str(descriptor.get("id") or entry["id"])
            outcome = dispatch_lib.build_compose(self.root, role_id, entry["runtime"])
            if not outcome.ok:
                errors.append(f"{role_id}: 组合失败")
                continue
            sizes.append((role_id, outcome.composed_body_bytes))
        return sizes, errors

    def check_role_overlay_budget(self) -> Result:
        """H2（S8/S9/T182）：覆盖层超限或组合产物 >10KB → warn，提示瘦身。

        阈值：helm/firstmate 覆盖层 1.5KB、其他 1KB；组合产物 10KB；三栈同规则。
        覆盖层只写增量，规则正文留技能源 `references/`。
        """
        entries = self.role_entries()
        if not entries:
            return Result("role.overlay_budget", "skip", "无项目角色覆盖层")
        overlays: list[tuple[str, str, int, int]] = []
        for entry in entries:
            rel = entry["path"].relative_to(self.root).as_posix()
            runtime = str(entry["runtime"])
            role = str(entry["id"])
            limit = (ROLE_OVERLAY_HELM_FIRSTMATE_MAX
                     if role in ("helm", "firstmate") else ROLE_OVERLAY_OTHER_MAX)
            overlays.append((rel, f"{runtime}/{role}", entry["path"].stat().st_size, limit))
        composed, compose_errors = self._composed_role_sizes(entries)
        triggers = [f"{rel} {size}B > {limit}B（{label}）"
                    for rel, label, size, limit in overlays if size > limit]
        triggers += [f"组合产物 {role} {size}B > {ROLE_COMPOSED_MAX_BYTES}B"
                     for role, size in composed if size > ROLE_COMPOSED_MAX_BYTES]
        detail = (
            "覆盖层：" + "、".join(f"{rel} {size}B" for rel, _, size, _ in overlays)
            + "；组合产物：" + ("、".join(f"{role} {size}B" for role, size in composed)
                                or "不可用")
            + f"；阈值：helm/firstmate {ROLE_OVERLAY_HELM_FIRSTMATE_MAX}B、"
              f"其他 {ROLE_OVERLAY_OTHER_MAX}B、组合产物 {ROLE_COMPOSED_MAX_BYTES}B"
              f"（口径＝组合正文，不含 frontmatter）"
        )
        if compose_errors:
            detail += "；组合异常：" + "；".join(compose_errors[:5]) + "（由 role.compose 负责）"
        if triggers:
            return Result("role.overlay_budget", "warn",
                          detail + "；触发：" + "、".join(triggers),
                          evidence={"overlays": {rel: size for rel, _, size, _ in overlays},
                                    "composed": dict(composed),
                                    "metric": "composed_body_utf8"},
                          next="覆盖层只保留项目增量（规则正文留技能源 references/），"
                               "迁移按 `templates/playbooks/role-context-slimming.md`；"
                               "项目独有扩展迁入 docs/crew/project-ext/role-ext.md")
        return Result("role.overlay_budget", "pass", detail)

    def _handover_required_bytes(self) -> tuple[int | None, str]:
        """跑技能自带 plan-status.py --handover，解析「本次必读字节」；不可用返回 None+原因。
        portfolio 目录按配置 portfolioDir（缺省 .planning/portfolio），不硬编码。"""
        config = self.config() or {}
        pdir = str(config.get("portfolioDir") or ".planning/portfolio").rstrip("/")
        script = Path(__file__).resolve().parent / "plan-status.py"
        if not (self.root / pdir).is_dir():
            return None, f"无 {pdir}"
        if not script.is_file():
            return None, "plan-status.py 不可用"
        rc, stdout, stderr = self._run_cli(
            [sys.executable, str(script), "--handover", "--root", str(self.root)], timeout=60)
        if rc != 0:
            return None, f"plan-status --handover 失败 rc={rc}：{stderr.strip()[:120]}"
        match = re.search(r"本次必读字节：(\d+)", stdout)
        if not match:
            return None, "plan-status --handover 输出无「本次必读字节」字段"
        return int(match.group(1)), ""

    def check_context_baseline(self) -> Result:
        """H3：角色组合（取最大）+ AGENTS + CONTEXT + 交接必读估算 >60KB → warn。"""
        overlays = self._qoder_overlay_entries()
        composed, compose_errors = self._composed_role_sizes(overlays)
        top_role, composed_bytes = max(composed, key=lambda item: item[1]) if composed else ("", 0)

        agents_path = self.root / "AGENTS.md"
        agents_bytes = agents_path.stat().st_size if agents_path.is_file() else 0
        block_text, block_errors = block_body(read_text(agents_path) or ""); block_bytes = len(block_text.encode("utf-8")) if block_text is not None and not block_errors else 0
        config = self.config() or {}
        doc_names = config.get("docNames") if isinstance(config.get("docNames"), dict) else {}
        context_rel = str(doc_names.get("context") or "CONTEXT.md")
        context_path = self.root / context_rel
        context_bytes = context_path.stat().st_size if context_path.is_file() else 0

        handover_bytes, handover_note = self._handover_required_bytes()
        if not any((composed_bytes, agents_bytes, context_bytes)) and handover_bytes is None:
            return Result("context.baseline", "skip",
                          "无 AGENTS/CONTEXT/角色组合/portfolio，无法估算基线")
        handover_part = handover_bytes or 0
        total = composed_bytes + agents_bytes + context_bytes + handover_part
        detail = (f"角色组合 {composed_bytes}B（{top_role or '不可用'}）/ AGENTS {agents_bytes}B（受管块 {block_bytes}B）/ "
                  f"CONTEXT {context_bytes}B / 交接必读 {handover_part}B{'（不可用）' if handover_bytes is None else ''}；"
                  f"合计 {total}B；阈值 >{CONTEXT_BASELINE_MAX_BYTES}B")
        if handover_note:
            detail += f"；交接必读说明：{handover_note}"
        if compose_errors:
            detail += "；组合异常：" + "；".join(compose_errors[:5]) + "（由 role.compose 负责）"
        triggers = [msg for flag, msg in ((context_bytes > CONTEXT_DOC_MAX_BYTES, f"CONTEXT {context_bytes}B > {CONTEXT_DOC_MAX_BYTES}B"), (block_bytes > AGENTS_BLOCK_MAX_BYTES, f"AGENTS 受管块 {block_bytes}B > {AGENTS_BLOCK_MAX_BYTES}B"), (total > CONTEXT_BASELINE_MAX_BYTES, f"合计 {total}B > {CONTEXT_BASELINE_MAX_BYTES}B")) if flag]
        evidence = {"composedBytes": composed_bytes, "composedRole": top_role, "agentsBytes": agents_bytes, "agentsBlockBytes": block_bytes, "contextBytes": context_bytes, "handoverBytes": handover_part, "totalBytes": total}
        if triggers:
            return Result("context.baseline", "warn", detail + "；触发：" + "、".join(triggers),
                          evidence=evidence, next=CONTEXT_BASELINE_NEXT)
        return Result("context.baseline", "pass", detail, evidence=evidence)

    def check_role_composed(self) -> Result:
        config = self.config() or {}
        manifest = self.manifest() or {}
        roles = config.get("roles") if isinstance(config.get("roles"), dict) else {}
        enabled = roles.get("enabled") if isinstance(roles.get("enabled"), list) else list(CORE_IDS)
        manifest_entries = {
            str(item.get("path")): item
            for item in (manifest.get("composedAgents") or [])
            if isinstance(item, dict)
        }
        problems: list[str] = []
        checked = 0
        for runtime in ("qoder", "opencode", "claude"):
            for role in enabled:
                try:
                    dispatch_lib.locate_role(self.root, str(role), runtime)
                except Exception:  # noqa: BLE001
                    continue
                if runtime == "qoder":
                    rel = Path(".qoder/agents/crew") / f"{role}.md"
                elif runtime == "claude":
                    rel = Path(".claude/agents") / f"crew-{role}.md"
                else:
                    rel = Path(".opencode/agent") / f"crew-{role}.md"
                path = self.root / rel
                if not path.is_file():
                    problems.append(f"缺少组合基础代理：{rel.as_posix()}")
                    continue
                entry = manifest_entries.get(rel.as_posix())
                if not entry:
                    problems.append(f"manifest 未登记组合基础代理：{rel.as_posix()}")
                    continue
                text = read_text(path) or ""
                if entry.get("sha256") and sha256_bytes(text.encode("utf-8")) != str(
                        entry.get("sha256")).removeprefix("sha256:"):
                    problems.append(f"组合基础代理 hash 不一致：{rel.as_posix()}")
                    continue
                outcome = dispatch_lib.build_compose(self.root, str(role), runtime)
                if not outcome.ok or outcome.composed_body not in text:
                    problems.append(f"组合基础代理过期：{rel.as_posix()}")
                    continue
                checked += 1
        if problems:
            return Result("role.composed", "fail", "；".join(problems[:20]))
        return Result("role.composed", "pass",
                      f"{checked} 个组合基础代理存在且 hash/内容一致")

    def check_role_delivery(self) -> Result:
        crew = self.crew()
        if crew is None:
            return Result("role.delivery", "env", self._crew_error)
        log = crew / "agent-log.jsonl"
        if not log.is_file():
            return Result("role.delivery", "skip", "无 start 记录（agent-log 不存在）")
        rows: list[dict] = []
        for line_no, line in enumerate((read_text(log) or "").splitlines(), 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                return Result("role.delivery", "fail", f"agent-log:{line_no} JSON 非法")
            if isinstance(row, dict):
                rows.append(row)
        starts = [row for row in rows if row.get("action") == "start"]
        if not starts:
            return Result("role.delivery", "skip", "无 start 记录")
        row = starts[-1]
        problems: list[str] = []
        if row.get("delivery") != "composed-agent":
            problems.append(f"delivery 非法：{row.get('delivery')!r}")
        if not row.get("composedSha256"):
            problems.append("缺 composedSha256")
        # T242：启动不再写 <crew>/compose/<run-id>/ 快照；新记录无 composePath
        # 属正常。历史记录若带 composePath/promptPath 也不再要求其仍存在
        # （清理/归档后不得误报）；仅当历史 composePath 显式指向错误位置时才报。
        compose_path = row.get("composePath")
        if compose_path:
            path = Path(str(compose_path))
            compose_root = crew / "compose"
            if not is_inside(path, compose_root):
                problems.append(f"composePath 不在 {compose_root}：{compose_path}")
        if row.get("delivery") == "composed-agent":
            composed = row.get("composedPath")
            if not composed:
                # 历史日志兼容：仅当 promptPath 指向项目 runtime 落点时视同
                # composedPath；旧 compose 快照路径（可能已被清理）不再核验。
                prompt = str(row.get("promptPath") or "")
                if prompt and not is_inside(Path(prompt), crew / "compose"):
                    composed = prompt
            if not composed:
                problems.append("缺 composedPath")
            else:
                composed_path = Path(str(composed))
                # 白名单=各 runtime 组合产物落点（T57 起含 claude 栈
                # .claude/agents；发布门修复：此前缺该落点，claude 启动
                # 记录全报「composedPath 位置非法」）。
                allowed = (is_inside(composed_path, crew / "compose")
                           or is_inside(composed_path, self.root / ".qoder/agents/crew")
                           or is_inside(composed_path, self.root / ".opencode/agent")
                           or is_inside(composed_path, self.root / ".claude/agents"))
                if not allowed:
                    problems.append(f"composedPath 位置非法：{composed}")
                elif not composed_path.is_file():
                    problems.append(f"composedPath 不存在：{composed}")
        for base in (self.root / ".qoder/agents", self.root / ".opencode/agent",
                     self.root / "docs"):
            if base.exists():
                for path in base.rglob("*composed*"):
                    problems.append(f"项目发现目录出现组合产物：{path.relative_to(self.root)}")
        role_id, runtime = row.get("role"), row.get("runtime")
        if role_id and runtime:
            outcome = dispatch_lib.build_compose(self.root, str(role_id), str(runtime))
            if outcome.ok and row.get("composedSha256") != outcome.report["composedSha256"]:
                problems.append(
                    "agent-log composedSha256 与当前 compose 报告不一致 "
                    f"({row.get('composedSha256')} vs {outcome.report['composedSha256']})"
                )
        if problems:
            return Result("role.delivery", "fail", "；".join(problems[:20]),
                          evidence={"agentLog": str(log)})
        return Result("role.delivery", "pass",
                      f"最近 start({row.get('agent')}) 交付可复核")

    def check_role_names(self) -> Result:
        problems: list[str] = []
        ids: dict[tuple[str, str], str] = {}
        runtime_names: dict[tuple[str, str], str] = {}
        for entry in self.role_entries():
            rel = entry["path"].relative_to(self.root).as_posix()
            key = (entry["runtime"], entry["id"])
            if key in ids:
                problems.append(f"重复逻辑 id {entry['id']}（{ids[key]} / {rel}）")
            ids[key] = rel
            if entry["custom"] and entry["id"] in CORE_IDS:
                problems.append(f"自定义角色与核心角色同名：{rel}")
            if entry["runtime"] == "opencode":
                runtime_name = entry["path"].stem
            else:
                frontmatter, _ = dispatch_lib.split_frontmatter(read_text(entry["path"]) or "")
                runtime_name = (dispatch_lib.scalar(
                    (frontmatter or {}).get("fields", {}).get("name", ""))
                    or entry["path"].stem)
            name_key = (entry["runtime"], runtime_name)
            if name_key in runtime_names:
                problems.append(f"重复 runtime agent 名 {runtime_name}（{runtime_names[name_key]} / {rel}）")
            runtime_names[name_key] = rel
        if problems:
            return Result("role.names", "fail", "；".join(problems[:20]))
        return Result("role.names", "pass", "角色 id / runtime 名唯一")

    def _run_cli(self, argv: list[str], timeout: int = 30) -> tuple[int, str, str]:
        try:
            proc = subprocess.run(argv, capture_output=True, text=True,
                                  cwd=str(self.root), timeout=timeout, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 127, "", str(exc)
        return proc.returncode, proc.stdout, proc.stderr

    def check_role_discovery_qoder(self) -> Result:
        nested = [path for path in self.nested_role_files()
                  if ".qoder/agents" in path.as_posix()]
        if nested:
            return Result("role.discovery.qoder", "fail",
                          f"非规范落点：{[p.relative_to(self.root).as_posix() for p in nested]}")
        entries = [entry for entry in self.role_entries() if entry["runtime"] == "qoder"]
        if not entries:
            return Result("role.discovery.qoder", "pass", "无 Qoder 角色文件")
        if not shutil.which("qodercli"):
            return Result("role.discovery.qoder", "env", "qodercli 不在 PATH")
        rc, stdout, stderr = self._run_cli(
            ["qodercli", "agent", "list", "--setting-sources", "project"], timeout=60)
        if rc != 0:
            return Result("role.discovery.qoder", "env",
                          f"qodercli agent list rc={rc}：{stderr.strip()[:200]}")
        discovered = parse_qoder_agent_list(stdout)
        missing = [entry["id"] for entry in entries if entry["id"] not in discovered]
        if missing:
            return Result("role.discovery.qoder", "fail", f"文件存在但未被发现：{missing}")
        return Result("role.discovery.qoder", "pass", f"{len(entries)} 个 Qoder 角色被发现")

    def check_role_discovery_opencode(self) -> Result:
        nested = [path for path in self.nested_role_files()
                  if ".opencode/agent" in path.as_posix()]
        if nested:
            return Result("role.discovery.opencode", "fail",
                          "非规范落点："
                          f"{[p.relative_to(self.root).as_posix() for p in nested]}；"
                          "自定义角色应在顶层 custom-<id>.md")
        entries = [entry for entry in self.role_entries() if entry["runtime"] == "opencode"]
        if not entries:
            return Result("role.discovery.opencode", "pass", "无 opencode 角色文件")
        if not shutil.which("opencode"):
            return Result("role.discovery.opencode", "env", "opencode 不在 PATH")
        rc, stdout, stderr = self._run_cli(["opencode", "agent", "list"], timeout=60)
        if rc != 0:
            return Result("role.discovery.opencode", "env",
                          f"opencode agent list rc={rc}：{stderr.strip()[:200]}")
        discovered = {line.strip().split(" ")[0] for line in stdout.splitlines() if line.strip()}
        missing = [entry["path"].stem for entry in entries
                   if entry["path"].stem not in discovered]
        if missing:
            return Result("role.discovery.opencode", "fail", f"文件存在但未被发现：{missing}")
        return Result("role.discovery.opencode", "pass", f"{len(entries)} 个 opencode 角色被发现")

    def check_role_discovery_claude(self) -> Result:
        """claude 栈落点规范检查（claude 无 agent list 等价 CLI，只查落点）。"""
        nested = [path for path in self.nested_role_files()
                  if ".claude/agents" in path.as_posix()]
        if nested:
            return Result("role.discovery.claude", "fail",
                          "非规范落点："
                          f"{[p.relative_to(self.root).as_posix() for p in nested]}；"
                          "自定义角色应在顶层 custom-<id>.md")
        entries = [entry for entry in self.role_entries() if entry["runtime"] == "claude"]
        if not entries:
            return Result("role.discovery.claude", "pass", "无 claude 角色文件")
        return Result("role.discovery.claude", "pass",
                      f"{len(entries)} 个 claude 角色文件落点规范")

    def _runtime_direct_files(self) -> list[Path]:
        files: list[Path] = []
        agents = self.root / "AGENTS.md"
        if agents.is_file():
            files.append(agents)
        for rel in ("docs/orchestration", "docs/crew"):
            base = self.root / rel
            if base.is_dir():
                files.extend(sorted(path for path in base.rglob("*.md") if path.is_file()))
        files.extend(entry["path"] for entry in self.role_entries())
        custom = self.root / "scripts/custom"
        if custom.is_dir():
            files.extend(sorted(path for path in custom.rglob("*") if path.is_file()))
        return [path for path in files if not self._skip_scan_path(path)]

    def check_role_runtime_direct(self) -> Result:
        hits: list[str] = []
        for path in self._runtime_direct_files():
            rel = path.relative_to(self.root).as_posix()
            if rel.startswith("scripts/") and Path(rel).name.startswith("start-"):
                text = read_text(path) or ""
                if "dispatch.py" in text:
                    continue
            text = read_text(path)
            if text is None:
                continue
            for line_no, line in enumerate(text.splitlines(), 1):
                for pattern in RUNTIME_DIRECT_PATTERNS:
                    match = pattern.search(line)
                    if match:
                        hits.append(f"{rel}:{line_no} `{match.group(0)}`")
                        break
        if hits:
            return Result("role.runtime-direct", "fail",
                          "禁止绕过 dispatch 直启：" + "；".join(hits[:20]),
                          next="改用 python3 scripts/dispatch.py start/prompt/close")
        return Result("role.runtime-direct", "pass", "未发现 runtime 直启/生命周期命令")

    def check_role_orphan(self) -> Result:
        config = self.config() or {}
        hooks = config.get("hooks") if isinstance(config.get("hooks"), dict) else {}
        problems: list[str] = []
        warns: list[str] = []
        custom_entries = hooks.get("customRoles")
        registered: set[str] = set()
        if custom_entries is not None:
            if not isinstance(custom_entries, list):
                problems.append("hooks.customRoles 必须是数组")
            else:
                for entry in custom_entries:
                    if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                        problems.append("hooks.customRoles 条目缺 id")
                        continue
                    registered.add(entry["id"])
                    role_id = entry["id"]
                    if not (dispatch_lib.custom_role_path(self.root, "qoder", role_id).is_file()
                            or dispatch_lib.custom_role_path(self.root, "opencode", role_id).is_file()):
                        problems.append(f"customRoles 启用的角色缺角色文件：{role_id}")
        discovered_custom = {entry["id"] for entry in self.role_entries() if entry["custom"]}
        for role_id in sorted(discovered_custom - registered):
            warns.append(f"未登记自定义角色（禁用）：{role_id}")
        role_ext = hooks.get("roleExt")
        if isinstance(role_ext, dict):
            for role_id, rel in role_ext.items():
                if not (self.root / str(rel)).is_file():
                    problems.append(f"roleExt 文件不存在：{rel}")
        if problems:
            return Result("role.orphan", "fail", "；".join(problems[:20]))
        if warns:
            return Result("role.orphan", "warn", "；".join(warns))
        return Result("role.orphan", "pass", "无孤儿自定义角色/扩展")

    # ================= F. runtime =================

    def check_runtime_dir(self) -> Result:
        crew = self.crew()
        if crew is None:
            return Result("runtime.dir", "env", self._crew_error)
        if (self.root / ".git").is_file() and (self.root / ".git/crew").exists():
            return Result("runtime.dir", "fail",
                          f"worktree 内出现本地状态目录：{self.root / '.git/crew'}")
        mode = "non-git" if crew.name == ".crew" and crew.parent == self.root else "git"
        if mode == "non-git":
            return Result("runtime.dir", "warn", f"非 git 项目，降级 {crew}（mode=non-git）")
        return Result("runtime.dir", "pass", f"crewDir={crew}")

    def check_runtime_state(self) -> Result:
        crew = self.crew()
        if crew is None:
            return Result("runtime.state", "env", self._crew_error)
        events = crew / "events.jsonl"
        if not events.is_file():
            return Result("runtime.state", "pass", "无事件日志（空状态）")
        for line_no, line in enumerate((read_text(events) or "").splitlines(), 1):
            if not line.strip():
                continue
            try:
                json.loads(line)
            except ValueError:
                return Result("runtime.state", "fail", f"events.jsonl:{line_no} JSON 非法",
                              next="保留现场；用 crew-state recover")
        return Result("runtime.state", "pass", "事件日志可解析")

    def check_runtime_names(self) -> Result:
        config = self.config()
        if config is None:
            return Result("runtime.names", "fail", self._config_error)
        if not shutil.which("herdr"):
            return Result("runtime.names", "env", "herdr 不在 PATH")
        rc, stdout, stderr = self._run_cli(["herdr", "agent", "list"])
        if rc != 0:
            return Result("runtime.names", "env",
                          f"herdr agent list rc={rc}：{stderr.strip()[:200]}")
        try:
            data = json.loads(stdout)
        except ValueError:
            return Result("runtime.names", "env", "herdr agent list 输出非 JSON")
        result = data.get("result") if isinstance(data, dict) else None
        agents = result.get("agents") if isinstance(result, dict) else None
        agents = agents if isinstance(agents, list) else []
        project_id = str(config.get("projectId") or "")
        helm = config.get("helm") if isinstance(config.get("helm"), dict) else {}
        helm_name = helm.get("agentName")
        role_ids = {entry["id"] for entry in self.role_entries()} | CORE_IDS
        custom_entries = ((config.get("hooks") or {}).get("customRoles")
                          if isinstance(config.get("hooks"), dict) else None)
        if isinstance(custom_entries, list):
            role_ids |= {str(entry.get("alias")) for entry in custom_entries
                         if isinstance(entry, dict) and entry.get("alias")}
        warns: list[str] = []
        for agent in agents:
            if not isinstance(agent, dict):
                continue
            name = str(agent.get("name") or "")
            if not name or name == helm_name:
                continue
            if project_id and name.startswith(f"{project_id}-"):
                suffix = name[len(project_id) + 1:]
                suffix = re.sub(r"-\d+$", "", suffix)
                if suffix not in role_ids:
                    warns.append(f"未知托管 agent 名：{name}")
        if warns:
            return Result("runtime.names", "warn", "；".join(warns))
        return Result("runtime.names", "pass", f"Herdr {len(agents)} 个 agent 命名合法")

    def check_runtime_helm_tab(self) -> Result:
        """T118/FB-087：本仓非 helm agent 不得位于总舵 tab（worker 一律独立 tab）。"""
        try:
            agents = herdr_cli.agents()
            panes = herdr_cli.panes()
            tabs = herdr_cli.tabs()
        except herdr_cli.HerdrError as exc:
            return Result("runtime.helm_tab", "env", f"herdr 不可用：{exc}",
                          next="确认 herdr 可用（HERDR_ENV=1）后重跑 doctor")
        labels = crew_config.load_helm_labels(self.root)
        if not any(crew_config.is_helm_tab(tab, labels) for tab in tabs):
            return Result("runtime.helm_tab", "pass", "无总舵 tab（或未运行）")
        roots = [self.root.resolve(), *crew_gitops.git_worktree_roots(self.root)]

        def _under(cwd: object) -> bool:
            if not isinstance(cwd, str) or not cwd.strip():
                return False
            try:
                path = Path(cwd).expanduser().resolve()
            except (OSError, RuntimeError):
                return False
            return any(path == root or root in path.parents for root in roots)

        project = [agent for agent in agents if _under(agent.get("cwd"))]
        config = self.config() or {}
        try:
            registry = dispatch_lib.load_registry(self.root)
        except Exception:  # noqa: BLE001 - registry 不可读不阻断巡检
            registry = {}
        try:
            resolved = helm_agent_name.resolve_agent_name(self.root, config)
        except Exception:  # noqa: BLE001 - 解析失败不阻断巡检
            resolved = ""
        helm_names = crew_config.helm_agents_from(config, registry)
        if resolved:
            helm_names.add(resolved)
        candidates = [
            agent for agent in project
            if str(agent.get("name") or "") not in helm_names
        ]
        offenders = crew_config.agents_in_helm_tabs(
            candidates, panes, tabs, labels)
        if not offenders:
            return Result("runtime.helm_tab", "pass",
                          f"{len(project)} 个本仓 agent 均不在总舵 tab")
        names = "、".join(
            str(agent.get("name") or agent.get("pane_id") or "-")
            for agent in offenders)
        return Result(
            "runtime.helm_tab", "warn",
            f"{len(offenders)} 个非 helm 工位在总舵 tab：{names}",
            next="用 `python3 scripts/dispatch.py tab create` 建独立 tab"
                 "（<流>·<角色>）后迁出；禁止 split 总舵 tab（T118/FB-087）")

    def check_runtime_repo_guard(self) -> Result:
        """T236：dispatch 托管工位的实际 cwd 必须与项目根同仓。

        以 registry（dispatch-agents.json）圈定「应属本仓」的工位，对 live cwd
        做 repo_identity/same_repo 比对；跨仓列 warn 清单（repoGuard.doctor=fail
        可升级为 fail），cwd 缺失/非 git 按 unknown 清单单列。herdr/registry
        不可用按 env 跳过；不自动 close，处置仍走 dispatch/流程。
        """
        try:
            agents = herdr_cli.agents()
        except herdr_cli.HerdrError as exc:
            return Result("runtime.repo_guard", "env",
                          f"herdr 不可用：{exc}",
                          next="确认 herdr 可用（HERDR_ENV=1）后重跑 doctor")
        try:
            registry = dispatch_lib.load_registry(self.root)
        except Exception as exc:  # noqa: BLE001 - registry 不可读按 env 跳过
            return Result("runtime.repo_guard", "env",
                          f"registry 不可读：{type(exc).__name__}: {exc}")
        if not isinstance(registry, dict) or not registry:
            return Result("runtime.repo_guard", "pass",
                          "registry 为空，无托管工位可查")
        by_name = {str(agent.get("name") or ""): agent
                   for agent in agents if isinstance(agent, dict)}
        offenders: list[str] = []
        unknown: list[str] = []
        for name, info in registry.items():
            if not isinstance(info, dict):
                continue
            entry = by_name.get(str(name))
            if entry is None:
                continue  # 已退出/不在 live 列表，由 stale/registry 检查负责
            cwd = str(entry.get("cwd")
                      or entry.get("foreground_cwd") or "").strip()
            if not cwd:
                unknown.append(str(name))
                continue
            match = crew_gitops.same_repo(cwd, self.root)
            if match is True:
                continue
            if match is None:
                unknown.append(f"{name}（{cwd}）")
            else:
                offenders.append(f"{name}（cwd={cwd}）")
        overrides = self._repo_guard_recent_overrides()
        evidence = {"offenders": offenders, "unknown": unknown,
                    "overrides": overrides}
        mode = "warn"
        try:
            section = (self.config() or {}).get("repoGuard")
            if (isinstance(section, dict)
                    and str(section.get("doctor") or "").strip().lower()
                    == "fail"):
                mode = "fail"
        except Exception:  # noqa: BLE001 - 配置不可读不阻断巡检
            pass
        if offenders:
            return Result(
                "runtime.repo_guard", mode,
                f"{len(offenders)} 个托管工位 cwd 跨仓："
                + "；".join(offenders[:5]),
                evidence=evidence,
                next="到目标仓 re-start 该工位；过渡可用 helm 手动 "
                     "`--force-cross-repo --reason <理由>`；长期场景配 "
                     "repoGuard.allow（Captain 批）")
        if unknown:
            return Result(
                "runtime.repo_guard", "warn",
                f"{len(unknown)} 个托管工位 cwd 不可判定："
                + "；".join(unknown[:5]),
                evidence=evidence,
                next="确认工位 cwd 可观测；严格环境配 repoGuard.unknownRepo=block")
        return Result("runtime.repo_guard", "pass",
                      f"{len(registry)} 个托管工位均与本仓同仓",
                      evidence=evidence)

    def _repo_guard_recent_overrides(self) -> list[str]:
        """agent-log 尾部最近 5 条 repoGuardOverride（审计展示，不改判定）。"""
        path = crew_dir(self.root) / "agent-log.jsonl"
        try:
            lines = path.read_text(encoding="utf-8").splitlines()[-2000:]
        except (OSError, CrewPathsError):
            return []
        rows: list[str] = []
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or row.get("repoGuard") != "override":
                continue
            detail = row.get("repoGuardOverride")
            detail = detail if isinstance(detail, dict) else {}
            rows.append(
                f"{row.get('agent') or '?'}: {detail.get('fromRepo') or '?'} -> "
                f"{detail.get('toRepo') or '?'}"
                f"（{detail.get('reason') or '无理由'}）")
        return rows[-5:]

    def check_runtime_task_class(self) -> Result:
        """T237：task_kind 待补录 + 同类多 active 工位/任务清单（只读）。

        结构判定与 preflight/crew-lint 共用 `crew_taskclass.lint_work_items`；
        输出「工位/任务/父任务/建议动作」，不自动 close。`taskClassGuard.doctor`
        可把 warn 升级为 fail。
        """
        live_names = None
        note = ""
        try:
            agents = herdr_cli.agents()
            live_names = {str(agent.get("name") or "")
                          for agent in agents if isinstance(agent, dict)}
        except herdr_cli.HerdrError as exc:
            note = f"herdr 不可用（按 registry 判定）：{exc}"
        try:
            findings = crew_taskclass.lint_work_items(
                self.root, live_names=live_names)
        except Exception as exc:  # noqa: BLE001 - 清单异常不阻断体检
            return Result("runtime.task_class", "env",
                          f"结构清单不可用：{type(exc).__name__}: {exc}")
        mode = "warn"
        try:
            section = (self.config() or {}).get("taskClassGuard")
            if (isinstance(section, dict)
                    and str(section.get("doctor") or "").strip().lower()
                    == "fail"):
                mode = "fail"
        except Exception:  # noqa: BLE001 - 配置不可读不阻断巡检
            pass
        evidence = dict(findings)
        if note:
            evidence["note"] = note
        if not crew_taskclass.has_findings(findings):
            detail = "无待补录/同类多工位/轮次新开/清理独立根" + (
                f"；{note}" if note else "")
            return Result("runtime.task_class", "pass", detail,
                          evidence=evidence)
        lines = crew_taskclass.lint_lines(findings)
        return Result(
            "runtime.task_class", mode,
            detail=crew_taskclass.summary(findings) + "\n" + "\n".join(lines[:10]),
            evidence=evidence,
            next="先 `dispatch.py reuse --task <id> --task-kind <kind>` 复用同一"
                 "工位；存量任务补录 `crew-task.py kind <T-ID> <kind>`；"
                 "不自动 close（T237）")

    def check_runtime_helm_name(self) -> Result:
        """T102：配置 helm.agentName 与活 helm（registry 最新 role=helm）一致。

        配置名指向旧舵会让回执/通知按不存在目标路由（FB-079）；换舵/start-helm
        已自动写配置，本检查兜底发现手工/跨窗口残留。registry 无 helm 记录时
        无可比对，skip；不一致只 warn（可 `helm_agent_name.py --set` 修复）。
        """
        config = self.config()
        if config is None:
            return Result("runtime.helm_name", "fail", self._config_error)
        try:
            configured = helm_agent_name.resolve_agent_name(self.root, config)
        except Exception as exc:  # noqa: BLE001
            return Result("runtime.helm_name", "warn", f"总舵 agent 名无法派生：{exc}")
        try:
            registry = dispatch_lib.load_registry(self.root)
        except Exception as exc:  # noqa: BLE001 - registry 不可读按 env 跳过
            return Result("runtime.helm_name", "env",
                          f"registry 不可读：{type(exc).__name__}: {exc}")
        picked, reason = crew_identity.pick_registry_helm(registry)
        if picked is None:
            if reason == "registry 无 role=helm 记录":
                return Result("runtime.helm_name", "skip",
                              "registry 无 helm 记录（未启动或已清理），无可比对")
            return Result("runtime.helm_name", "warn",
                          f"活 helm 无法唯一判定：{reason}",
                          next="herdr agent list + registry 核实后清理重复/补 startedAt")
        active = picked.name
        if active == configured:
            return Result("runtime.helm_name", "pass",
                          f"配置名与活 helm 一致：{configured}")
        return Result(
            "runtime.helm_name", "warn",
            f"配置 helm.agentName={configured} ≠ 活 helm {active}",
            evidence={"configured": configured, "active": active},
            next=(f"运行 bash scripts/start-helm.sh 或完成交接；手动同步："
                  f"python3 scripts/helm_agent_name.py --set {active} ."))

    def check_runtime_legacy_registry(self) -> Result:
        """R7（T57）：dispatch-agents.json 旧过渡记录（actualRuntime 双轨）一次性
        warn 提示清理——close 后自然淘汰，或人工把 runtime 改为实际 runtime。
        只读不改写（不自动改写存量记录）。"""
        crew = self.crew()
        if crew is None:
            return Result("runtime.legacy-registry", "env", self._crew_error)
        registry_path = crew / "dispatch-agents.json"
        if not registry_path.is_file():
            return Result("runtime.legacy-registry", "pass", "无 dispatch 注册表")
        try:
            registry = json.loads(registry_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return Result("runtime.legacy-registry", "env",
                          f"dispatch-agents.json 不可读：{exc}")
        if not isinstance(registry, dict):
            return Result("runtime.legacy-registry", "pass", "注册表为空")
        legacy = sorted(
            name for name, info in registry.items()
            if isinstance(info, dict) and "actualRuntime" in info
        )
        if legacy:
            return Result(
                "runtime.legacy-registry", "warn",
                f"旧过渡记录（actualRuntime 双轨，T57 前手工登记）：{legacy}；"
                "close 后自然淘汰，或人工把 runtime 字段改为实际 runtime 并删除 actualRuntime")
        return Result("runtime.legacy-registry", "pass", "注册表无旧过渡记录")

    def check_runtime_lock(self) -> Result:
        crew = self.crew()
        if crew is None:
            return Result("runtime.lock", "env", self._crew_error)
        locks = sorted(crew.glob("*.lock")) if crew.is_dir() else []
        if not locks:
            return Result("runtime.lock", "pass", "无锁文件")
        active: list[str] = []
        stale: list[str] = []
        guard_pid: int | None = None
        idle_occupancy = False
        for lock in locks:
            pid = None
            text = read_text(lock)
            if lock.name == "occupancy.lock" and text is not None and not text.strip():
                # crew-ticket.py 用 open(..., "a+") + flock 互斥，空闲时内容恒为空；
                # 只有「读成功且内容为空」才是空闲 flock 目标，读失败/非普通文件仍按 stale 处理
                idle_occupancy = True
                continue
            # guard.lock 等纯文本锁：首行/首列写 pid；JSON 对象锁取 pid 字段
            pid = _lock_text_pid(text or "")
            if lock.name == "guard.lock":
                # guard 常驻持锁：活 pid 属正常，不算活锁 fail
                if pid is not None and pid > 0 and _pid_alive(pid):
                    guard_pid = pid
                elif pid is None:
                    stale.append(f"{lock.name}（无法识别 pid）")
                else:
                    stale.append(f"{lock.name}（pid={pid}）")
                continue
            if pid is None:
                stale.append(f"{lock.name}（无法识别 pid）")
            elif pid > 0 and _pid_alive(pid):
                active.append(f"{lock.name}（pid={pid}）")
            else:
                stale.append(f"{lock.name}（pid={pid}）")
        if active:
            return Result("runtime.lock", "fail", f"有活锁：{active}",
                          next="等待锁释放；确认无 init/upgrade 在跑后人工清理")
        if stale:
            return Result("runtime.lock", "warn", f"stale 锁：{stale}",
                          next="确认进程已退出后人工删除锁文件")
        if guard_pid is not None:
            return Result("runtime.lock", "pass", f"guard 运行中（pid={guard_pid}）")
        if idle_occupancy:
            return Result("runtime.lock", "pass", "无活跃锁（occupancy.lock 为空闲锁文件）")
        return Result("runtime.lock", "pass", "无活跃锁")

    def check_runtime_guard(self) -> Result:
        """值守 guard 存在性（FB-028）：区分「从未启动」与「已停止」。

        与 runtime.lock 独立：无锁项目不该因未启用值守改变既有基线，
        但长期无值守必须能被 doctor 与 init/upgrade 提示发现。
        """
        crew = self.crew()
        if crew is None:
            return Result("runtime.guard", "env", self._crew_error)
        next_step = f"启动：{self._guard_start_command()}"
        lock = crew / "guard.lock"
        text = read_text(lock)
        if text is None:
            detail = "guard.lock 缺失" if not lock.exists() else "guard.lock 无法读取"
            return Result("runtime.guard", "warn",
                          f"值守 guard 未运行（{detail}）；自动叫醒不会发生",
                          next=next_step)
        pid = _lock_text_pid(text)
        if pid is None:
            return Result("runtime.guard", "warn",
                          "值守 guard 未运行（guard.lock 无法识别 pid）；自动叫醒不会发生",
                          next=next_step)
        if pid > 0 and _pid_alive(pid):
            return Result("runtime.guard", "pass", f"值守 guard 运行中（pid={pid}）")
        return Result("runtime.guard", "warn",
                      f"值守 guard 未运行（pid={pid} 不活）；自动叫醒不会发生",
                      next=next_step)

    def check_ctx_helm(self) -> Result:
        """T92/T114：helm pane ctx 可观测（多源长窗口重试，读不到 warn；展示
        guard.handoff phase 与最近 ctx）。"""
        config = self.config()
        if config is None:
            return Result("ctx.helm", "fail", self._config_error)
        try:
            name = helm_agent_name.resolve_agent_name(self.root, config)
        except Exception as exc:  # noqa: BLE001
            return Result("ctx.helm", "warn", f"总舵 agent 名无法派生：{exc}")
        try:
            agents = herdr_cli.agents()
        except herdr_cli.HerdrError as exc:
            return Result("ctx.helm", "env", f"herdr 不可用：{exc}",
                          next="确认 herdr 可用（HERDR_ENV=1）后重跑 doctor")
        agent = self._resolve_helm_agent(agents, name)
        if agent is None:
            return Result("ctx.helm", "warn", f"总舵 agent 不在 herdr 列表：{name}",
                          next="确认总舵在跑（bash scripts/start-helm.sh）后重跑")
        pane = str(agent.get("pane_id") or agent.get("pane") or "").strip()
        if not pane:
            return Result("ctx.helm", "warn", f"总舵 agent 缺 pane_id：{name}",
                          next="herdr agent list 核实后重跑")
        crew = self.crew()
        if crew is None:
            return Result("ctx.helm", "warn", "总舵 ctx 不可观测：crew 目录缺失",
                          next="确认项目 .git/crew 存在后重跑 doctor")
        session = str((agent.get("agent_session") or {}).get("value") or "")
        notes: list[str] = []
        adapter = crew_prompt_adapters.adapter_for(
            name, crew_dir=crew, agents=agents,
            runtime=str(agent.get("agent") or ""))
        ctx_k, reason, _last_text = adapter.read_ctx(
            name, crew_dir=crew, pane=pane, cwd=str(agent.get("cwd") or ""),
            session=session, now=time.time(),
            source_read=self._ctx_source_read, sleep=time.sleep,
            on_file_note=notes.append)
        ctx_source = "适配器（statusline 文件 → pane 抓屏）"
        if ctx_k is None:
            note = f"；文件源：{notes[0]}" if notes else ""
            return Result("ctx.helm", "warn",
                          f"总舵 ctx 不可观测（{pane}）："
                          f"{reason or '状态行不可解析'}{note}",
                          evidence={"pane": pane},
                          next="面板重绘瞬间可能缺状态行；重跑 doctor；持续不可读查"
                               "总舵 pane 状态行与 herdr 版本")
        detail = f"总舵 ctx 可观测：{ctx_k / 10:.0f}%（{pane}；{ctx_source}）"
        phase = self._guard_handoff().get("phase", "")
        if phase:
            detail += (f"；guard.handoff phase={phase}"
                       f"（最近 ctx {ctx_k / 10:.0f}%）")
        summary = self._ctxalert_summary()
        if summary:
            detail += f"；{summary}"
        return Result("ctx.helm", "pass", detail)

    @staticmethod
    def _ctx_source_read(source: str, pane: str) -> str:
        if source == "visible":
            return herdr_cli.pane_read_visible(pane, 40)
        if source == "detection":
            return herdr_cli.pane_read_detection(pane, 80)
        return herdr_cli.pane_read(pane, 80)

    def _ctxalert_summary(self) -> str:
        """T117：ctx 告警可见性（新鲜/过期条数）；无告警返回空串。

        过期条目不改变 doctor 状态（guard 会归档），只做展示。
        """
        crew = self.crew()
        if crew is None:
            return ""
        path = crew / "guard.ctxalert.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return ""
        except (OSError, ValueError):
            return "ctx 告警文件损坏（已忽略）"
        items = raw.get("alerts") if isinstance(raw, dict) else None
        if not isinstance(items, dict):
            return "ctx 告警文件结构非法（已忽略）"
        now = time.time()
        fresh = expired = 0
        for value in items.values():
            if not isinstance(value, dict):
                continue
            # v2：{pane: {kind: entry}}；v1：{pane: entry}
            if "kind" not in value and all(
                    isinstance(item, dict) for item in value.values()):
                entries = list(value.values())
            else:
                entries = [value]
            for entry in entries:
                epoch = entry.get("generated_epoch")
                if not isinstance(epoch, (int, float)):
                    epoch = crew_util.parse_iso_epoch(entry.get("generated_at"))
                if epoch is not None and now - float(epoch) <= 7200:
                    fresh += 1
                else:
                    expired += 1
        if not fresh and not expired:
            return ""
        parts: list[str] = []
        if fresh:
            parts.append(f"{fresh} 条新鲜")
        if expired:
            parts.append(f"{expired} 条过期（待归档）")
        return "ctx 告警 " + "/".join(parts)

    def _guard_handoff(self) -> dict[str, str]:
        """T114：guard.handoff 现状（phase/最近 ctx 供检查展示；缺/坏返回空）。"""
        crew = self.crew()
        if crew is None:
            return {}
        try:
            text = (crew / "guard.handoff").read_text(encoding="utf-8")
        except OSError:
            return {}
        return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)

    def _resolve_helm_agent(self, agents: list[dict], name: str) -> dict | None:
        """精确名 → dispatch registry 最近 role=helm → 配置名 + '-N' 漂移名。"""
        exact = next((item for item in agents
                      if str(item.get("name") or "") == name), None)
        if exact is not None:
            return exact
        crew = self.crew()
        if crew is not None:
            try:
                registry = json.loads(
                    (crew / "dispatch-agents.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                registry = {}
            entries = [
                (str(info.get("startedAt") or ""), str(entry_name))
                for entry_name, info in (registry or {}).items()
                if isinstance(info, dict) and info.get("role") == "helm"]
            for _started, entry_name in sorted(entries, reverse=True):
                found = next((item for item in agents
                              if str(item.get("name") or "") == entry_name), None)
                if found is not None:
                    return found
        drift = [item for item in agents
                 if str(item.get("name") or "").startswith(name + "-")]
        return drift[0] if len(drift) == 1 else None

    @staticmethod
    def _guard_start_command() -> str:
        # 2.2.34/14：零参数即可长驻（helm 读配置 helm.agentName，间隔默认 120s）。
        return "python3 scripts/crew-guard.py"

    def check_registry_runtime(self) -> Result:
        """registry 记录 runtime 与当前配置（agents.roles > default）不符 → warn。

        只读、不删除记录；未配置 backend 的角色跳过。抽样最多 5 条。
        """
        config = self.config() or {}
        try:
            registry = dispatch_lib.load_registry(self.root)
        except Exception as exc:  # noqa: BLE001 - registry 不可读按 env 跳过
            return Result("registry.runtime", "env",
                          f"registry 不可读，无法比对：{type(exc).__name__}: {exc}")
        mismatches: list[str] = []
        checked = 0
        for name, info in sorted(registry.items()):
            if not isinstance(info, dict):
                continue
            role = str(info.get("role") or "")
            if not role:
                continue
            expected, source = dispatch_lib.resolve_runtime_from_config(config, role)
            if not expected:
                continue
            checked += 1
            actual = dispatch_lib.effective_runtime(info) or str(info.get("runtime") or "")
            if actual != expected:
                mismatches.append(f"{name}({actual or '?'}≠{expected}/{source})")
        if mismatches:
            sample = "；".join(mismatches[:5])
            return Result(
                "registry.runtime", "warn",
                f"{len(mismatches)}/{checked} 条 registry 记录 runtime 与配置不符：{sample}"
                + ("…" if len(mismatches) > 5 else ""),
                next="人工确认后重新 dispatch start 或清理旧记录（不自动删除）；"
                     "本检查只读")
        return Result("registry.runtime", "pass",
                      f"{checked} 条 registry 记录 runtime 与配置一致"
                      f"（共 {len(registry)} 条，未配置 backend 的角色跳过）")

    def check_handoff_registry(self) -> Result:
        """T204-D：guard.handoff（phase=done）与 registry 最新 helm 一致性。"""
        crew = self.crew()
        if crew is None:
            return Result("handoff.registry", "env", self._crew_error)
        handoff_text = read_text(crew / "guard.handoff")
        if handoff_text is None:
            return Result("handoff.registry", "skip", "无 guard.handoff（未交接）")
        fields: dict[str, str] = {}
        for line in handoff_text.splitlines():
            key, sep, value = line.partition("=")
            if sep:
                fields[key.strip()] = value.strip()
        phase = fields.get("phase") or ""
        if phase != "done":
            return Result("handoff.registry", "pass",
                          f"handoff phase={phase or '—'}（交接进行中/未完成，不比较）")
        handoff_new = fields.get("new") or ""
        registry_text = read_text(crew / "dispatch-agents.json")
        if registry_text is None:
            return Result("handoff.registry", "skip", "无 dispatch 注册表")
        try:
            registry = json.loads(registry_text)
        except ValueError:
            return Result("handoff.registry", "warn",
                          "dispatch 注册表 JSON 无法解析")
        if not isinstance(registry, dict):
            return Result("handoff.registry", "warn", "dispatch 注册表格式非法")
        helm, note = crew_identity.pick_registry_helm(registry)
        if helm is None:
            return Result("handoff.registry", "skip",
                          f"registry 无唯一最新 helm：{note}")
        if helm.name == handoff_new:
            return Result("handoff.registry", "pass",
                          f"handoff.new={handoff_new} 与 registry 一致")
        return Result(
            "handoff.registry", "warn",
            f"handoff.new={handoff_new or '(空)'} 与 registry 最新 "
            f"helm={helm.name} 不一致",
            evidence={"handoff_new": handoff_new, "registry_helm": helm.name},
            next="guard 下一轮巡检会自愈；可先 "
                 "`python3 scripts/crew-reaper.py --json` 核对两源")

    def check_runtime_capacity(self) -> Result:
        """运行时工位容量（2.2.31 工单 08 建议 2）：>warn=warn、>hard=fail。

        与 dispatch capacity / crew-preflight / crew-guard 同口径计数
        （crew_capacity.count_crew_agents，含总舵/白名单/外部项目排除）；
        herdr 不可用为 env（不影响其余项）；next 给必须关闭清单与出路。
        """
        try:
            proc = subprocess.run(
                ["herdr", "agent", "list"], text=True, capture_output=True,
                check=False, timeout=15,
                env={**os.environ, "HERDR_ENV": "1"})
        except (OSError, subprocess.SubprocessError) as exc:
            return Result("runtime.capacity", "env", f"herdr 不可用：{exc}",
                          next="确认 herdr 已安装且可用（HERDR_ENV=1）；"
                               "本项跳过不影响其余检查")
        if proc.returncode != 0:
            return Result("runtime.capacity", "env",
                          f"herdr agent list 退出码 {proc.returncode}",
                          next="确认 herdr 运行时可用；本项跳过不影响其余检查")
        try:
            payload = json.loads(proc.stdout)
        except ValueError:
            return Result("runtime.capacity", "env", "herdr agent list 输出非 JSON",
                          next="确认 herdr 版本与输出；本项跳过不影响其余检查")
        result = payload.get("result") if isinstance(payload, dict) else None
        agents = (result.get("agents") if isinstance(result, dict)
                  else payload.get("agents") if isinstance(payload, dict) else payload)
        config = self.config() or {}
        helm = config.get("helm") if isinstance(config, dict) else None
        helm_name = str((helm or {}).get("agentName") or "").strip()
        cap = crew_capacity.count_crew_agents(
            agents if isinstance(agents, list) else [], self.root, helm_name)
        cfg = crew_capacity.load_capacity_config(self.root)
        total = cap["total"]
        names = ", ".join(cap["names"]) or "（无）"
        listing = "\n".join(f"- {name}" for name in cap["names"][:20])
        if total > cfg["hard"]:
            return Result(
                "runtime.capacity", "fail",
                f"crew 工位 {total} > hard={cfg['hard']}（warn={cfg['warn']}）：{names}",
                evidence={"total": total, "names": cap["names"]},
                next="必须关闭清单（working/blocked 先人工处置）：\n" + listing
                     + "\n逐个 `python3 scripts/dispatch.py close <agent>`；"
                       "人工评估后可 `dispatch start --force`（留痕）；"
                       "单项复查 `doctor --only runtime.capacity`")
        if total > cfg["warn"]:
            return Result(
                "runtime.capacity", "warn",
                f"crew 工位 {total} 超 warn={cfg['warn']}（hard={cfg['hard']}）：{names}",
                evidence={"total": total, "names": cap["names"]},
                next="建议关闭空闲工位：`python3 scripts/dispatch.py close <agent>`"
                     "（working/blocked 先人工处置；guard 会对 >hard 强制回收）")
        return Result("runtime.capacity", "pass",
                      f"crew 工位 {total}（warn={cfg['warn']} hard={cfg['hard']}）",
                      evidence={"total": total})

    def check_runtime_worktree(self) -> Result:
        rc, stdout, _ = self._run_cli(["git", "-C", str(self.root), "status", "--porcelain"])
        if rc != 0:
            return Result("runtime.worktree", "warn", "非 git 项目，跳过工作区检查")
        dirty = [line for line in stdout.splitlines() if line.strip()]
        if dirty:
            return Result("runtime.worktree", "fail",
                          f"工作区不干净（{len(dirty)} 项）；升级/迁移前先清理",
                          evidence={"status": dirty[:20]})
        return Result("runtime.worktree", "pass", "工作区干净")

    def check_claim_coverage(self) -> Result:
        """T98/FB-069：改动路径无对应占用 → 非阻断 warn（可配置关闭）。

        口径（helm 代决，覆盖 T85「任一记录=已声明」）：改动路径必须有对应
        占用键才算已声明；`.planning/**` 与派生看板等编排自写路径不计入。
        检测逻辑与 preflight 共用 `crew_util.claim_coverage`，避免两处漂移。
        """
        config = self.config() or {}
        policy = config.get("occupancy")
        if isinstance(policy, dict) and policy.get("warnUnclaimed") is False:
            return Result("claim.coverage", "skip", "已配置关闭（occupancy.warnUnclaimed=false）")
        try:
            crew = crew_dir(self.root)
        except CrewPathsError:
            crew = None
        coverage = crew_util.claim_coverage(
            self.root, crew, exempt=crew_config.claim_exempt_paths(self.root))
        status = coverage["status"]
        changed = coverage["changed"]
        if status == "skip":
            return Result("claim.coverage", "skip", "非 git 项目，跳过占用检查")
        if status == "clean":
            return Result("claim.coverage", "pass",
                          f"{coverage['reason']}，无需占用声明")
        held = coverage["held"]
        if status == "claimed":
            return Result("claim.coverage", "pass",
                          f"工作区 {len(changed)} 项改动均有占用记录"
                          f"（占用记录 {len(held)} 条）")
        uncovered = coverage["uncovered"]
        sample = " ".join(uncovered[:3])
        return Result(
            "claim.coverage", "warn",
            f"工作区 {len(changed)} 项改动，未覆盖 {len(uncovered)} 项无占用记录",
            evidence={"changed": uncovered[:20]},
            next=("写前在对应仓库用 python3 scripts/crew-ticket.py claim "
                  f"--owner <工位> {sample} 声明；写后 release 释放；可在配置设 "
                  "occupancy.warnUnclaimed=false 关闭"),
        )

    # ================= G. hooks =================

    def check_hooks_schema(self) -> Result:
        config = self.config()
        if config is None:
            return Result("hooks.schema", "fail", self._config_error)
        hooks = config.get("hooks")
        if hooks is None:
            return Result("hooks.schema", "pass", "未配置 hooks")
        if not isinstance(hooks, dict):
            return Result("hooks.schema", "fail", "hooks 必须是对象")
        problems: list[str] = []
        allowed = {"paths", "roleExt", "customRoles", "gatePolicy", "projectScripts"}
        unknown = sorted(set(hooks) - allowed)
        if unknown:
            problems.append(f"未知 hooks 类：{unknown}")
        paths = hooks.get("paths")
        if paths is not None:
            if not isinstance(paths, dict):
                problems.append("hooks.paths 必须是对象")
            else:
                extra = sorted(set(paths) - {"topology", "projectExt"})
                if extra:
                    problems.append(f"hooks.paths 未知键：{extra}")
        if hooks.get("roleExt") is not None and not isinstance(hooks.get("roleExt"), dict):
            problems.append("hooks.roleExt 必须是对象")
        if hooks.get("customRoles") is not None and not isinstance(hooks.get("customRoles"), list):
            problems.append("hooks.customRoles 必须是数组")
        if hooks.get("gatePolicy") is not None and not isinstance(hooks.get("gatePolicy"), dict):
            problems.append("hooks.gatePolicy 必须是对象")
        if hooks.get("projectScripts") is not None and not isinstance(hooks.get("projectScripts"), list):
            problems.append("hooks.projectScripts 必须是数组")
        if problems:
            return Result("hooks.schema", "fail", "；".join(problems))
        return Result("hooks.schema", "pass", "五类 hooks schema 合法")

    def check_hooks_gates(self) -> Result:
        config = self.config()
        if config is None:
            return Result("hooks.gates", "fail", self._config_error)
        hooks = config.get("hooks") if isinstance(config.get("hooks"), dict) else {}
        policy = hooks.get("gatePolicy")
        if policy is None:
            return Result("hooks.gates", "pass", "未配置项目追加 gate")
        if not isinstance(policy, dict):
            return Result("hooks.gates", "fail", "gatePolicy 必须是对象")
        problems: list[str] = []
        forbidden_keys = {"remove", "delete", "override", "disable", "rewrite"}
        unknown = sorted(set(policy) - {"appendGates", "approvers"})
        if unknown:
            problems.append(f"gatePolicy 未知键：{unknown}")
        for key in forbidden_keys & set(policy):
            problems.append(f"gatePolicy 出现删除/改写核心门字段：{key}")
        append = policy.get("appendGates")
        if append is not None:
            if not isinstance(append, list):
                problems.append("appendGates 必须是数组")
                append = []
            for entry in append:
                if not isinstance(entry, dict):
                    problems.append("appendGates 条目必须是对象")
                    continue
                gate_id = entry.get("id")
                if gate_id in dispatch_lib.CORE_GATE_IDS:
                    problems.append(f"appendGates 不得使用核心 gate id：{gate_id}")
                if not entry.get("description"):
                    problems.append(f"gate {gate_id} 缺 description")
                approver = entry.get("approver")
                if approver and approver not in (CORE_IDS | {"Captain"}):
                    problems.append(f"gate {gate_id} approver 未知：{approver}")
        if problems:
            return Result("hooks.gates", "fail", "；".join(problems))
        return Result("hooks.gates", "pass", "gates 只追加、无核心声明改写")

    def check_hooks_scripts(self) -> Result:
        config = self.config()
        if config is None:
            return Result("hooks.scripts", "fail", self._config_error)
        hooks = config.get("hooks") if isinstance(config.get("hooks"), dict) else {}
        scripts = hooks.get("projectScripts")
        if scripts is None:
            return Result("hooks.scripts", "pass", "未配置项目脚本")
        if not isinstance(scripts, list):
            return Result("hooks.scripts", "fail", "projectScripts 必须是数组")
        problems: list[str] = []
        warns: list[str] = []
        seen: set[str] = set()
        for entry in scripts:
            if not isinstance(entry, dict):
                problems.append("projectScripts 条目必须是对象")
                continue
            script_id = entry.get("id")
            rel = entry.get("path")
            if not script_id or not rel:
                problems.append("projectScripts 条目缺 id/path")
                continue
            if script_id in seen:
                problems.append(f"projectScripts 重复 id：{script_id}")
            seen.add(script_id)
            path = self.root / str(rel)
            if not path.is_file():
                problems.append(f"项目脚本不存在：{rel}")
            elif not is_inside(path, self.root):
                problems.append(f"项目脚本越界：{rel}")
            if entry.get("readOnly") is False:
                warns.append(f"{script_id} 可写（声明 readOnly=false）")
        if problems:
            return Result("hooks.scripts", "fail", "；".join(problems))
        if warns:
            return Result("hooks.scripts", "warn", "；".join(warns))
        return Result("hooks.scripts", "pass", f"{len(scripts)} 个项目脚本声明合法")

    # ================= H. install / upgrade / skill =================

    def check_install_log(self) -> Result:
        log = self.root / "docs/crew/install-log.jsonl"
        text = read_text(log)
        if text is None:
            return Result("install.log", "warn", "缺少 install-log.jsonl",
                          next="重跑 init 生成安装日志")
        lines = [line for line in text.splitlines() if line.strip()]
        for line_no, line in enumerate(lines, 1):
            try:
                data = json.loads(line)
            except ValueError:
                return Result("install.log", "fail", f"install-log.jsonl:{line_no} JSON 非法",
                              next="保留现场；检查后重跑 init")
            if not isinstance(data, dict) or not data.get("result"):
                return Result("install.log", "fail",
                              f"install-log.jsonl:{line_no} 缺 result")
        return Result("install.log", "pass", f"{len(lines)} 条安装日志")

    def check_install_version(self) -> Result:
        config = self.config()
        if config is None:
            return Result("install.version", "fail", self._config_error)
        config_version = config.get("skillVersion")
        if not isinstance(config_version, str) or not config_version:
            return Result("install.version", "fail", "配置缺 skillVersion")
        source = self.source_root()
        source_version = ""
        if source and (source / "SKILL.md").is_file():
            frontmatter, _ = dispatch_lib.split_frontmatter(
                read_text(source / "SKILL.md") or "")
            if frontmatter:
                source_version = dispatch_lib.scalar(
                    frontmatter["fields"].get("version", ""))
        if not source_version:
            return Result("install.version", "warn",
                          f"技能源版本不可读（source={source}）",
                          next="检查 skillRoot/--check-source，或重跑 upgrade")
        manifest = self.manifest() or {}
        manifest_version = manifest.get("skillVersion")
        problems: list[str] = []
        if config_version != source_version:
            problems.append(f"config skillVersion={config_version} != 源 {source_version}")
        if manifest_version and manifest_version != config_version:
            problems.append(f"manifest skillVersion={manifest_version} != config {config_version}")
        if problems:
            return Result("install.version", "fail", "；".join(problems),
                          next="改 config 或重跑 upgrade")
        return Result("install.version", "pass",
                      f"config/源/manifest 版本一致：{config_version}")

    def check_install_scripts_source(self) -> Result:
        """受管脚本与安装源一致（T33 假绿防护 + B-1 口径统一）。

        覆盖集=安装源 AST 清单 ∪ manifest entries ∪ 本进程 init 清单（与 upgrade
        复核同一口径）：源缺失、项目缺失、两侧不一致均 warn；全部存在且一致才
        pass；不可判定（缺 manifest/源/init）skip。
        """
        manifest = self.manifest()
        if manifest is None:
            return Result("install.scripts_source", "skip", "未安装（缺 manifest），跳过")
        source = self.source_root()
        if source is None or not source.is_dir():
            return Result("install.scripts_source", "skip",
                          f"技能源不可用（source={source}），跳过")
        if init_lib is None:
            return Result("install.scripts_source", "skip",
                          "缺少 init.py，无法确定受管脚本清单，跳过")
        source_missing: list[str] = []
        project_missing: list[str] = []
        mismatches: list[str] = []
        compared = 0
        for name in self.managed_script_names(source):
            rel = Path("scripts") / name
            origin = source / rel
            if not origin.is_file():
                source_missing.append(rel.as_posix())
                continue
            project = self.root / rel
            if not project.is_file():
                project_missing.append(rel.as_posix())
                continue
            compared += 1
            try:
                # 与 manifest 同口径（sha256_text_file：CRLF 归一化 + 补尾换行）
                if sha256_text_file(project) != sha256_text_file(origin):
                    mismatches.append(rel.as_posix())
            except (OSError, UnicodeDecodeError) as exc:
                mismatches.append(f"{rel.as_posix()}（读取失败：{exc}）")
        problems: list[str] = []
        if source_missing:
            problems.append(
                f"源缺失 {len(source_missing)} 项：{names_preview(source_missing)}")
        if project_missing:
            problems.append(
                f"项目缺失 {len(project_missing)} 项：{names_preview(project_missing)}")
        if mismatches:
            problems.append(
                f"{len(mismatches)}/{compared} 个受管脚本与安装源不一致："
                f"{names_preview(mismatches)}")
        if problems:
            return Result(
                "install.scripts_source", "warn", "；".join(problems),
                evidence={"compared": compared, "sourceMissing": source_missing,
                          "projectMissing": project_missing,
                          "mismatches": mismatches},
                next=("运行 python3 scripts/upgrade.py --apply --confirm 后再核"
                      "（源新增受管脚本时可能需再跑一次 upgrade）；"
                      "源不完整时先修复技能源安装"))
        return Result("install.scripts_source", "pass",
                      f"受管脚本与安装源一致（核对 {compared} 项）")

    def check_upgrade_scripts(self) -> Result:
        crew = self.crew()
        if crew is None:
            return Result("upgrade.scripts", "env", self._crew_error)
        backups = crew / "backups"
        dirs = sorted(path for path in backups.glob("*") if path.is_dir()) if backups.is_dir() else []
        if not dirs:
            return Result("upgrade.scripts", "warn", "无升级记录（backups 为空）")
        latest = dirs[-1]
        manifest = latest / "backup-manifest.json"
        text = read_text(manifest)
        if text is None:
            return Result("upgrade.scripts", "fail", f"最新备份缺 backup-manifest.json：{latest}")
        try:
            data = json.loads(text)
        except ValueError as exc:
            return Result("upgrade.scripts", "fail", f"backup-manifest.json 非法：{exc}")
        files = data.get("files") if isinstance(data, dict) else None
        if not isinstance(files, list):
            return Result("upgrade.scripts", "fail", "backup-manifest.json 缺 files 数组")
        for entry in files:
            if not isinstance(entry, dict) or not entry.get("path"):
                return Result("upgrade.scripts", "fail", "backup-manifest files 条目缺 path")
        return Result("upgrade.scripts", "pass",
                      f"最新备份 {latest.name}，{len(files)} 个文件记录")

    def _crew_lint(self) -> Path | None:
        source = self.source_root()
        if not source:
            return None
        lint = source / "scripts/crew-lint.py"
        return lint if lint.is_file() else None

    def check_skill_lint(self) -> Result:
        lint = self._crew_lint()
        source = self.source_root()
        if lint is None or source is None:
            return Result("skill.lint", "skip", "技能源无 crew-lint.py（D 交付前）")
        rc, stdout, stderr = self._run_cli(
            [sys.executable, str(lint), "--root", str(source)], timeout=120)
        if rc == 0:
            return Result("skill.lint", "pass", (stdout.strip().splitlines() or [""])[-1])
        if rc == 3:
            return Result("skill.lint", "env", stderr.strip()[:300])
        return Result("skill.lint", "fail", (stdout + stderr).strip()[:500],
                      next="按 crew-lint 输出修复技能资产")

    def check_skill_purity(self) -> Result:
        lint = self._crew_lint()
        source = self.source_root()
        if lint is None or source is None:
            return Result("skill.purity", "skip", "技能源无 crew-lint.py（D 交付前）")
        rc, stdout, _ = self._run_cli([sys.executable, str(lint), "--help"], timeout=60)
        if "--purity" not in stdout:
            return Result("skill.purity", "skip",
                          "crew-lint 尚无 --purity（D 交付前，E 必须 PASS）")
        rc, stdout, stderr = self._run_cli(
            [sys.executable, str(lint), "--root", str(source), "--purity"], timeout=120)
        if rc == 0:
            return Result("skill.purity", "pass", (stdout.strip().splitlines() or [""])[-1])
        return Result("skill.purity", "fail", (stdout + stderr).strip()[:500])

    # ================= I. playbooks =================

    def check_playbooks_library(self) -> Result:
        skill_root = self.skill_root()
        if skill_root is None:
            return Result("playbooks.library", "fail",
                          self._config_error or "配置缺 skillRoot",
                          next="先跑 python3 scripts/init.py 生成配置")
        layers = (
            ("技能层", skill_root / "templates/playbooks", ("README.md", *PLAYBOOK_SEEDS)),
            ("项目层", self.root / ".planning/playbooks", ("README.md",)),
        )
        lint = Path(__file__).resolve().parent / "plan-status.py"
        problems: list[str] = []
        next_steps: list[str] = []
        summary: list[str] = []
        for layer, directory, required in layers:
            if not directory.is_dir():
                problems.append(f"{layer}剧本库目录缺失：{directory}")
                next_steps.append(
                    "重跑 python3 scripts/init.py 生成 .planning/playbooks/README.md"
                    if layer == "项目层"
                    else "补齐技能源 templates/playbooks/（README + 种子剧本）"
                )
                continue
            missing = [name for name in required if not (directory / name).is_file()]
            if missing:
                problems.append(f"{layer}剧本库缺少：{', '.join(missing)}")
                next_steps.append(
                    "重跑 python3 scripts/init.py 生成项目层 README"
                    if layer == "项目层"
                    else "补齐技能源 templates/playbooks/ 种子剧本"
                )
            files = sorted(path for path in directory.glob("*.md")
                           if path.is_file() and path.name.lower() != "readme.md")
            summary.append(f"{layer} {len(files)} 个剧本")
            if not files:
                continue
            rc, stdout, stderr = self._run_cli(
                [sys.executable, str(lint), "--playbooks", str(directory)], timeout=60)
            if rc == 3:
                problems.append(f"剧本校验不可用：{stderr.strip()[:200]}")
                next_steps.append("确认 scripts/plan-status.py 已随技能安装")
            elif rc != 0:
                detail = (stdout + stderr).strip().replace("\n", "；")[:400]
                problems.append(f"{layer}剧本结构不合法：{detail}")
                next_steps.append(
                    f"按输出修复剧本结构后重跑 python3 scripts/plan-status.py "
                    f"--playbooks {directory}")
        if problems:
            return Result("playbooks.library", "fail", "；".join(problems),
                          evidence={"layers": summary},
                          next="；".join(dict.fromkeys(next_steps)))
        return Result("playbooks.library", "pass",
                      f"两层剧本库结构合法（{'；'.join(summary)}；README 齐全）")

    def check_playbooks_drift(self) -> Result:
        project_dir = self.root / ".planning/playbooks"
        if not project_dir.is_dir():
            return Result("playbooks.drift", "skip",
                          "项目层无 .planning/playbooks，跳过剧本漂移比对")
        skill_root = self.skill_root()
        if skill_root is None:
            return Result("playbooks.drift", "skip",
                          self._config_error or "配置缺 skillRoot，跳过剧本漂移比对")
        skill_dir = skill_root / "templates/playbooks"
        if not skill_dir.is_dir():
            return Result("playbooks.drift", "skip",
                          "技能层无 templates/playbooks，跳过剧本漂移比对")
        duplicated: list[str] = []
        compared = 0
        for path in sorted(project_dir.glob("*.md")):
            base = skill_dir / path.name
            if not base.is_file():
                continue
            compared += 1
            ratio = difflib.SequenceMatcher(
                None,
                _playbook_similarity_text(read_text(path) or ""),
                _playbook_similarity_text(read_text(base) or ""),
            ).ratio()
            if ratio > PLAYBOOK_DRIFT_RATIO:
                duplicated.append(f"{path.name} {ratio:.0%}")
        if duplicated:
            shown = "、".join(duplicated[:5])
            more = f" 等 {len(duplicated)} 个" if len(duplicated) > 5 else ""
            return Result(
                "playbooks.drift", "warn",
                f"项目层剧本与技能层同名文件相似度 >90%{more}：{shown}",
                evidence={"duplicated": duplicated, "compared": compared},
                next="项目层只写增量：通用内容留在技能层，同名覆盖只写差异段，勿整篇复制")
        return Result("playbooks.drift", "pass",
                      f"项目层 {compared} 个剧本无整篇复制（技能层同名比对）")


_pid_alive = crew_util.pid_alive


_lock_text_pid = crew_util.lock_text_pid

CHECKS = [
    "manifest.schema", "manifest.hash.file", "manifest.hash.block", "manifest.config",
    "manifest.roleStubs", "manifest.orphan",
    "agents.markers", "agents.block", "agents.drift", "agents.budget", "agents.duplicate", "agents.pending",
    "agents.config",
    "context.baseline",
    "docs.duplicate", "docs.pointers", "skill.source", "docs.links",
    "config.schema", "config.paths", "config.identity", "config.git_clean",
    "role.frontmatter", "role.descriptor", "role.capability", "role.inherit",
    "role.compose", "role.overlay_budget", "role.composed", "role.delivery", "role.gates",
    "role.names",
    "role.discovery.qoder", "role.discovery.opencode", "role.discovery.claude",
    "role.runtime-direct",
    "role.orphan",
    "runtime.dir", "runtime.state", "runtime.names", "runtime.helm_tab",
    "runtime.repo_guard",
    "runtime.lock", "runtime.guard", "handoff.registry",
    "runtime.helm_name", "runtime.capacity", "runtime.worktree", "runtime.legacy-registry",
    "ctx.helm", "claim.coverage",
    "registry.runtime", "verify.version", "evidence.budget", "evidence.format",
    "receipt.gate",
    "history.pickup",
    "hooks.schema", "hooks.gates", "hooks.scripts",
    "install.log", "install.version", "install.scripts_source", "upgrade.scripts",
    "skill.purity", "skill.lint",
    "playbooks.library", "playbooks.drift",
]
METHODS = {
    "manifest.schema": "check_manifest_schema",
    "manifest.hash.file": "check_manifest_hash_file",
    "manifest.hash.block": "check_manifest_hash_block",
    "manifest.config": "check_manifest_config",
    "manifest.roleStubs": "check_manifest_role_stubs",
    "manifest.orphan": "check_manifest_orphan",
    "agents.markers": "check_agents_markers",
    "agents.block": "check_agents_block",
    "agents.drift": "check_agents_template_drift",
    "agents.budget": "check_agents_budget",
    "agents.duplicate": "check_agents_duplicate",
    "agents.pending": "check_agents_pending",
    "agents.config": "check_agents_config",
    "context.baseline": "check_context_baseline",
    "docs.duplicate": "check_docs_duplicate",
    "docs.pointers": "check_docs_pointers",
    "skill.source": "check_skill_source",
    "docs.links": "check_docs_links",
    "config.schema": "check_config_schema",
    "config.paths": "check_config_paths",
    "config.identity": "check_config_identity",
    "config.git_clean": "check_config_git_clean",
    "role.frontmatter": "check_role_frontmatter",
    "role.descriptor": "check_role_descriptor",
    "role.capability": "check_role_capability",
    "role.inherit": "check_role_inherit",
    "role.compose": "check_role_compose",
    "role.overlay_budget": "check_role_overlay_budget",
    "role.composed": "check_role_composed",
    "role.delivery": "check_role_delivery",
    "role.gates": "check_role_gates",
    "role.names": "check_role_names",
    "role.discovery.qoder": "check_role_discovery_qoder",
    "role.discovery.opencode": "check_role_discovery_opencode",
    "role.discovery.claude": "check_role_discovery_claude",
    "role.runtime-direct": "check_role_runtime_direct",
    "role.orphan": "check_role_orphan",
    "runtime.dir": "check_runtime_dir",
    "runtime.state": "check_runtime_state",
    "runtime.names": "check_runtime_names",
    "runtime.helm_tab": "check_runtime_helm_tab",
    "runtime.repo_guard": "check_runtime_repo_guard",
    "runtime.task_class": "check_runtime_task_class",
    "runtime.lock": "check_runtime_lock",
    "runtime.guard": "check_runtime_guard",
    "handoff.registry": "check_handoff_registry",
    "runtime.helm_name": "check_runtime_helm_name",
    "ctx.helm": "check_ctx_helm",
    "runtime.capacity": "check_runtime_capacity",
    "runtime.worktree": "check_runtime_worktree",
    "claim.coverage": "check_claim_coverage",
    "runtime.legacy-registry": "check_runtime_legacy_registry",
    "registry.runtime": "check_registry_runtime",
    "verify.version": "check_verify_version",
    "evidence.budget": "check_evidence_budget",
    "evidence.format": "check_evidence_format",
    "receipt.gate": "check_receipt_gate",
    "history.pickup": "check_history_pickup",
    "hooks.schema": "check_hooks_schema",
    "hooks.gates": "check_hooks_gates",
    "hooks.scripts": "check_hooks_scripts",
    "install.log": "check_install_log",
    "install.version": "check_install_version",
    "install.scripts_source": "check_install_scripts_source",
    "upgrade.scripts": "check_upgrade_scripts",
    "skill.purity": "check_skill_purity",
    "skill.lint": "check_skill_lint",
    "playbooks.library": "check_playbooks_library",
    "playbooks.drift": "check_playbooks_drift",
}


# ---------- config.schema / agents.config 步骤函数（S12d：≤80 行） ----------

def _schema_dispatch_dedupe_problems(value) -> list[str]:
    """T235：dispatchDedupe 子键校验（mode/近似阈值/窗口）。"""
    if not isinstance(value, dict):
        return [f"dispatchDedupe 应为对象：{value!r}"]
    problems: list[str] = []
    mode = value.get("mode", "enforce")
    if mode not in ("enforce", "warn", "off"):
        problems.append(f"dispatchDedupe.mode 非法：{mode!r}（enforce|warn|off）")
    near = value.get("nearDuplicate", "warn")
    if near not in ("warn", "off"):
        problems.append(
            f"dispatchDedupe.nearDuplicate 非法：{near!r}（warn|off）")
    for key, kind, low in (("nearJaccard", float, 0.0),
                           ("nearHamming", int, 0),
                           ("taskWindowMinutes", (int, float), 0),
                           ("digestWindowMinutes", (int, float), 0),
                           ("intentTtlMinutes", (int, float), 0),
                           ("maxSupersedesPerHour", int, 1)):
        if key not in value:
            continue
        item = value[key]
        if isinstance(item, bool) or not isinstance(item, kind) or item < low:
            problems.append(f"dispatchDedupe.{key} 非法：{item!r}")
    return problems


def _schema_capacity_problems(capacity) -> list[str]:
    if not isinstance(capacity, dict):
        return [f"capacity 应为对象：{capacity!r}"]
    problems: list[str] = []
    warn, hard = capacity.get("warn"), capacity.get("hard")
    if not isinstance(warn, int) or isinstance(warn, bool) or warn < 1:
        problems.append(f"capacity.warn 应为 ≥1 整数：{warn!r}")
    if (not isinstance(hard, int) or isinstance(hard, bool)
            or not isinstance(warn, int) or hard <= warn):
        problems.append(
            f"capacity.hard 应为整数且 > warn（1 ≤ warn < hard）："
            f"warn={warn!r} hard={hard!r}")
    return problems


def _schema_occupancy_problems(occupancy) -> list[str]:
    """T85：occupancy 只承载非阻断策略；未知键不再静默（doctor 保守）。"""
    if not isinstance(occupancy, dict):
        return [f"occupancy 必须是对象：{occupancy!r}"]
    problems: list[str] = []
    unknown = sorted(set(occupancy) - {"warnUnclaimed"})
    if unknown:
        problems.append(f"occupancy 未知键：{unknown}")
    flag = occupancy.get("warnUnclaimed")
    if flag is not None and not isinstance(flag, bool):
        problems.append(f"occupancy.warnUnclaimed 必须是布尔：{flag!r}")
    return problems


def _schema_retro_problems(retro) -> list[str]:
    if not isinstance(retro, dict):
        return [f"retro 必须是对象：{retro!r}"]
    problems: list[str] = []
    enabled = retro.get("enabled")
    if enabled is not None and not isinstance(enabled, bool):
        problems.append(f"retro.enabled 必须是布尔：{enabled!r}")
    period = retro.get("periodDays")
    if period is not None and (
            isinstance(period, bool) or not isinstance(period, int)
            or not 1 <= period <= 30):
        problems.append(f"retro.periodDays 必须是 1–30 的整数：{period!r}")
    return problems


def _schema_guard_problems(guard) -> list[str]:
    if not isinstance(guard, dict):
        return [f"guard 必须是对象：{guard!r}"]
    problems: list[str] = []
    for key in ("blockedRepeatMinutes", "blockedGraceMinutes"):
        value = guard.get(key)
        if value is not None and (
                isinstance(value, bool) or not isinstance(value, int)
                or not 1 <= value <= 240):
            problems.append(f"guard.{key} 必须是 1–240 的整数：{value!r}")
    repeat = guard.get("blockedRepeatMinutes")
    grace = guard.get("blockedGraceMinutes")
    effective_repeat = (
        repeat if isinstance(repeat, int) and not isinstance(repeat, bool)
        else GUARD_BLOCKED_REPEAT_DEFAULT)
    effective_grace = (
        grace if isinstance(grace, int) and not isinstance(grace, bool)
        else GUARD_BLOCKED_GRACE_DEFAULT)
    if effective_repeat > effective_grace:
        problems.append(
            "guard.blockedRepeatMinutes 必须 <= guard.blockedGraceMinutes："
            f"effective repeat={effective_repeat} > grace={effective_grace}"
            "（缺省值 repeat=15、grace=30）；"
            "repeat 是重复叫醒间隔，grace 是累计提示阈值；"
            "repeat 更大时 grace 提示要等到下一次叫醒才出现；"
            f"下一步：把 blockedRepeatMinutes 调低到 <= {effective_grace}，"
            f"或把 blockedGraceMinutes 调高到 >= {effective_repeat}")
    return problems


def _schema_guard_warnings(guard) -> list[str]:
    guard_cfg = guard if isinstance(guard, dict) else {}
    rounds_value = guard_cfg.get("helmMissingRounds")
    if rounds_value is not None and (
            isinstance(rounds_value, bool) or not isinstance(rounds_value, int)
            or not 1 <= rounds_value <= 60):
        return [
            f"guard.helmMissingRounds 非法（{rounds_value!r}）：应为 1–60 的整数；"
            "crew-guard 运行时 fail-safe 到 3"]
    return []


def _schema_roles_problems(roles, role_entries_fn) -> list[str]:
    if roles is None:
        return ["缺 roles.enabled"]
    if not isinstance(roles, dict) or not isinstance(roles.get("enabled"), list) \
            or not roles.get("enabled"):
        return ["roles.enabled 必须是非空数组"]
    problems: list[str] = []
    known = CORE_IDS | {entry["id"] for entry in role_entries_fn()}
    unknown_roles = sorted(set(roles["enabled"]) - known)
    if unknown_roles:
        problems.append(f"roles.enabled 含未知角色：{unknown_roles}")
    if not ({"helm", "firstmate"} & set(roles["enabled"])):
        problems.append("roles.enabled 至少保留一个 dispatch 角色（helm/firstmate）")
    return problems


def _agents_roles_problems(roles, entry_problems_fn) -> list[str]:
    problems: list[str] = []
    for role, entry in sorted(roles.items()):
        if not isinstance(role, str) or not role:
            problems.append(f"agents.roles 键非法：{role!r}")
        elif not isinstance(entry, dict):
            problems.append(f"agents.roles.{role} 必须是对象")
        else:
            problems.extend(entry_problems_fn(f"roles.{role}", entry))
    return problems


def _agents_playbooks_problems(playbooks, roles, entry_problems_fn) -> list[str]:
    problems: list[str] = []
    for name, entry in sorted(playbooks.items()):
        if not isinstance(entry, dict):
            problems.append(f"agents.playbooks.{name} 必须是对象")
            continue
        refs = entry.get("roles")
        if refs is None:
            continue
        if not isinstance(refs, dict):
            problems.append(f"agents.playbooks.{name}.roles 必须是对象")
            continue
        for role, role_entry in sorted(refs.items()):
            prefix = f"playbooks.{name}.roles.{role}"
            if role != "default" and role not in roles:
                problems.append(
                    f"agents.{prefix} 未在 agents.roles/default 中定义")
            if not isinstance(role_entry, dict):
                problems.append(f"agents.{prefix} 必须是对象")
                continue
            problems.extend(entry_problems_fn(prefix, role_entry))
    return problems


def _agents_used_backends(default, roles, playbooks) -> set[str]:
    used: set[str] = set()
    for entry in [default, *roles.values()]:
        if isinstance(entry, dict) and entry.get("backend") in AGENT_BACKENDS:
            used.add(entry["backend"])
    for entry in playbooks.values():
        refs = entry.get("roles") if isinstance(entry, dict) else None
        if not isinstance(refs, dict):
            continue
        for role_entry in refs.values():
            if isinstance(role_entry, dict) \
                    and role_entry.get("backend") in AGENT_BACKENDS:
                used.add(role_entry["backend"])
    return used



def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="doctor.py", description="agent-crew 只读体检（hash + 语义）")
    parser.add_argument("--root", default=".", help="项目仓根（默认 cwd）")
    parser.add_argument("--profile", default="dev", choices=["dev", "release"])
    parser.add_argument("--strict", action="store_true", help="warn 视为失败")
    parser.add_argument("--json", action="store_true", help="输出机读 JSON")
    parser.add_argument("--out", help="JSON 落盘路径（用户显式指定）")
    parser.add_argument("--only", action="append", default=[], help="只跑指定检查项（可重复）")
    parser.add_argument("--check-source", help="技能源路径覆盖（install.version 用）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.root).expanduser().resolve()
    if not root.is_dir():
        print(f"doctor: 项目根不存在：{root}", file=sys.stderr)
        return 1
    doctor = Doctor(root, args.profile, args.strict, args.check_source)
    selected = args.only or CHECKS
    results: list[Result] = []
    for item_id in selected:
        if item_id not in METHODS:
            results.append(Result(item_id, "fail", f"未知检查项：{item_id}",
                                  next=f"可用：{', '.join(CHECKS)}"))
            continue
        method = getattr(doctor, METHODS[item_id])
        try:
            results.append(method())
        except Exception as exc:  # noqa: BLE001 - 单检查异常不得打崩 doctor
            results.append(Result(item_id, "fail", f"检查异常：{type(exc).__name__}: {exc}"))
    counts = {"pass": 0, "warn": 0, "fail": 0, "skip": 0, "pending": 0, "env": 0}
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1
    if counts["fail"]:
        exit_code = 1
    elif counts["env"]:
        exit_code = 3
    elif counts["pending"]:
        exit_code = 2
    elif args.strict and counts["warn"]:
        exit_code = 1
    else:
        exit_code = 0
    config = doctor.config() or {}
    skill_root = doctor.source_root()
    skill_version = ""
    if skill_root and (skill_root / "SKILL.md").is_file():
        frontmatter, _ = dispatch_lib.split_frontmatter(
            read_text(skill_root / "SKILL.md") or "")
        if frontmatter:
            skill_version = dispatch_lib.scalar(frontmatter["fields"].get("version", ""))
    report = {
        "schemaVersion": 1,
        "runId": utc_now().replace(":", "").replace("-", "") + "-" + os.urandom(3).hex(),
        "root": str(root),
        "profile": args.profile,
        "strict": args.strict,
        "skillVersion": skill_version or str(config.get("skillVersion") or ""),
        "configHash": config_hash(config) if config else "",
        "summary": counts,
        "items": [result.as_dict() for result in results],
        "exitCode": exit_code,
    }
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        out = Path(args.out).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(payload + "\n", encoding="utf-8")
    if args.json:
        print(payload)
    else:
        for result in results:
            print(f"[{result.status.upper()}] {result.id}：{result.detail}")
            if result.next:
                print(f"  下一步：{result.next}")
        print(f"doctor: {counts}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
