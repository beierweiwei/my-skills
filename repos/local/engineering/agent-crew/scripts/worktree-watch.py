#!/usr/bin/env python3
"""只读监控 Git worktree，并提供 WT 规则的检查命令。

默认：监控未合并/未提交状态，状态变化时通过 Herdr 发通知；不执行合并、不删除。
检查：
  --whereami [--expect-path P] [--expect-branch B]   当前 cwd 归属校验（WT2）
  --check-scope                                       linked worktree 越界写 `.planning/` 检测（T93）
  --check-merge <source> [--base <target>]           合并后三验（WT4）
  --env-diff                                         主仓有、worktree 缺的本地配置/依赖 + 类型建议（WT3/T93）
  --status                                            git + 登记 sidecar 并集（只读）
  --pre-merge [--base <target>]                       未合并分支清单（非空 rc=1）
  --abandon <branch>                                  核销未合并分支（只改状态，不删除）
  --squash <commit>                                   核销已 squash 的 commit（只改状态）
  --cleanup --dry-run                                 列出将清理项与动作（不删除）
  --cleanup --apply                                   执行清理（T157：先关空闲 herdr 工作区，再删已合入 worktree/分支，非 force）

真源：git worktree list + git branch --no-merged；登记 sidecar
`<crew-dir>/worktrees.json` 可选，缺失只告警。跨仓（repo_key 不符）一律拒绝。

sidecar 结构（可手写，也可由 --abandon/--squash 递增）：
  {"repo_key": "<git-common-dir 真实路径>",
   "worktrees": [{"path": "...", "branch": "...", "owner": "...", "workspace": "..."}],
   "abandoned": ["task/old"], "squashed": ["<full-sha>"]}

用法：
  python3 scripts/worktree-watch.py --once
  python3 scripts/worktree-watch.py --interval 60
  python3 scripts/worktree-watch.py --whereami --expect-branch task/foo --json
  python3 scripts/worktree-watch.py --check-scope --json
  python3 scripts/worktree-watch.py --check-merge task/foo --base master
  python3 scripts/worktree-watch.py --env-diff
  python3 scripts/worktree-watch.py --status --json
  python3 scripts/worktree-watch.py --pre-merge --base master
  python3 scripts/worktree-watch.py --abandon task/old
  python3 scripts/worktree-watch.py --cleanup --dry-run
  python3 scripts/worktree-watch.py --cleanup --apply
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True  # 不在技能 scripts/ 留 __pycache__
sys.path.insert(0, str(Path(__file__).resolve().parent))
from crew_paths import crew_dir, git_common_dir  # noqa: E402
import crew_util  # noqa: E402  # 原子写唯一实现
import herdr_cli  # noqa: E402  # herdr 调用唯一封装

# T157：工作区内只有 idle/done 才允许关闭；working/blocked/unknown 一律保守跳过。
IDLE_AGENT_STATUSES = frozenset({"idle", "done"})
# T157：无论基线如何都不进入清理候选的分支（主分支/备份分支）。
PROTECTED_BRANCHES = frozenset({"master", "main"})
PROTECTED_BRANCH_PREFIXES = ("backup/",)

# WT3 环境就绪弱检查白名单：只查顶层存在性，不递归、不判定失败。
ENV_PATTERNS = (".env", ".env.*", ".venv", "node_modules", "vendor", "config.local.*")

# T93：项目类型识别（只认顶层标记文件）与对应软链/环境建议。
PROJECT_TYPE_MARKERS = (
    ("python", ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt",
                "Pipfile", "uv.lock", "poetry.lock")),
    ("node", ("package.json",)),
    ("go", ("go.mod",)),
    ("java", ("pom.xml", "build.gradle", "build.gradle.kts")),
)
TYPE_SUGGESTIONS = {
    "python": "Python：本树 `python3 -m venv .venv` 或软链主仓 `.venv`；`.env*` 软链（0600）；playwright 浏览器装全局",
    "node": "Node：`node_modules` 软链主仓或本树 `npm ci`；`.env*`/`.npmrc` 软链（0600），包缓存走全局",
    "go": "Go：module cache 走全局 `GOMODCACHE`；`vendor/` 按需软链或复制",
    "java": "Java：`~/.m2`/`~/.gradle` 用全局缓存，不复制",
}
CONFIG_SUGGESTION = ("本地配置：`.env*`、`config.local.*` 软链主仓；"
                     "`.planning/` 不复制（主仓唯一真源）；凭据只放 `.scratch/`（0600）或平台 env")
UNKNOWN_TYPE_SUGGESTION = ("未识别项目类型（顶层未见 package.json/pyproject.toml/"
                           "requirements.txt/go.mod/pom.xml 等）：仅给通用建议——"
                           "`.env*`/`config.local.*` 软链主仓，依赖按项目文档手工补齐")

SIDECAR_NAME = "worktrees.json"


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], text=True, capture_output=True, check=check
    )


def rev_parse(*args: str) -> str:
    return git("rev-parse", *args).stdout.strip()


def parse_worktrees(at: Path | None = None) -> list[dict[str, str]]:
    """worktree 清单；at 指定时按该仓解析（dispatch worktree create 复用）。"""
    out = (git("-C", str(at), "worktree", "list", "--porcelain") if at
           else git("worktree", "list", "--porcelain")).stdout
    items: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in out.splitlines():
        if not line.strip():
            if current:
                items.append(current)
                current = {}
            continue
        key, _, value = line.partition(" ")
        current[key] = value
    if current:
        items.append(current)
    return items


def branch_name(wt: dict[str, str]) -> str:
    branch = wt.get("branch", "")
    if branch.startswith("refs/heads/"):
        branch = branch[len("refs/heads/"):]
    return branch or "(detached)"


def inspect(path: Path, branch: str, base: str) -> tuple[str, bool, bool]:
    if not path.exists():
        return "STALE", False, False
    dirty = bool(git("-C", str(path), "status", "--porcelain", check=False).stdout.strip())
    merged = (
        git("-C", str(path), "merge-base", "--is-ancestor", "HEAD", base, check=False).returncode
        == 0
    )
    if branch == "(detached)":
        if dirty:
            return "DIRTY+DETACHED", dirty, merged
        return ("DETACHED" if merged else "DETACHED+UNMERGED"), dirty, merged
    if dirty and not merged:
        return "DIRTY+UNMERGED", dirty, merged
    if dirty:
        return "DIRTY", dirty, merged
    return ("MERGED" if merged else "UNMERGED"), dirty, merged


def notify(title: str, body: str) -> None:
    if os.environ.get("HERDR_ENV") != "1":
        return
    subprocess.run(
        ["herdr", "notification", "show", title, "--body", body],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


# ---------- 仓库标识 / 登记 sidecar（status、pre-merge、cleanup 共用） ----------

def repo_key_of(path: Path) -> str | None:
    """worktree/目录所属仓库的真实 common-dir；非 git 返回 None。"""
    common = git_common_dir(path)
    return str(common.resolve()) if common is not None else None


def is_merged(at: Path, ref: str, base: str) -> bool:
    return (
        git("-C", str(at), "merge-base", "--is-ancestor", ref, base, check=False).returncode
        == 0
    )


def sidecar_path(root: Path) -> Path:
    return crew_dir(root) / SIDECAR_NAME


def load_sidecar(path: Path, strict: bool = False) -> tuple[dict, list[str]]:
    if not path.is_file():
        return {}, [f"未找到登记 sidecar {path}（可选，按无登记处理）"]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        if strict:
            raise ValueError(f"登记 sidecar 无法解析：{path}：{exc}") from exc
        return {}, [f"登记 sidecar 无法解析：{exc}（按无登记处理）"]
    if not isinstance(data, dict):
        if strict:
            raise ValueError(f"登记 sidecar 顶层必须是对象：{path}")
        return {}, [f"登记 sidecar 顶层不是对象（按无登记处理）：{path}"]
    return data, []


def save_sidecar(path: Path, data: dict) -> None:
    """原子写（P3）：半份 sidecar 不会被读者看到。"""
    crew_util.atomic_write_json(path, data)


def sidecar_entries(data: dict) -> list[dict]:
    raw = data.get("worktrees")
    return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []


def string_list(data: dict, key: str) -> list[str]:
    raw = data.get(key)
    return [item for item in raw if isinstance(item, str)] if isinstance(raw, list) else []


def prune_sidecar_entries(root: Path, data: dict) -> list[str]:
    """删除指向已不存在/已非本仓 worktree 的登记条目（T110）。

    调用方：dispatch worktree create 登记前、`--cleanup` 报告前。只清理
    sidecar 元数据，不触碰任何 worktree/分支（cleanup 仍为 dry-run）。
    """
    mounted = {
        Path(str(wt.get("worktree") or "")).resolve()
        for wt in parse_worktrees(root) if wt.get("worktree")
    }
    kept: list[dict] = []
    removed: list[str] = []
    for entry in sidecar_entries(data):
        raw = str(entry.get("path") or "").strip()
        target: Path | None = None
        if raw:
            candidate = Path(raw).expanduser()
            if not candidate.is_absolute():
                candidate = root / candidate
            try:
                target = candidate.resolve()
            except (OSError, RuntimeError):
                target = None
        if target is not None and target.exists() and target in mounted:
            kept.append(entry)
        else:
            removed.append(raw or "<empty>")
    data["worktrees"] = kept
    return removed


def cross_repo_error(data: dict, key: str | None) -> str | None:
    """sidecar 声明的 repo_key 或登记的 worktree 路径与当前仓不符时返回拒绝原因。"""
    declared = data.get("repo_key")
    if declared:
        actual = str(Path(str(declared)).resolve())
        if actual != key:
            return f"跨仓拒绝：sidecar repo_key={actual} 与实际 repo_key={key} 不符"
    for entry in sidecar_entries(data):
        raw = entry.get("path")
        if not raw:
            continue
        path = Path(str(raw))
        if not path.exists():
            continue
        actual = repo_key_of(path)
        if actual is not None and actual != key:
            return f"跨仓拒绝：{path} 属于 {actual}，与本仓 repo_key={key} 不符"
    return None


def squash_waived(tip: str, squashed: list[str]) -> bool:
    return bool(tip) and any(
        tip == sha or tip.startswith(sha) or sha.startswith(tip) for sha in squashed
    )


# ---------- T157：herdr 工作区感知 ----------

def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return True


def herdr_state(warnings: list[str],
                assume_no_herdr: bool = False) -> tuple[list, list, list] | None:
    """读取 herdr 工作区/窗格/agent；读取失败返回 None（未知），由调用方保守跳过。

    herdr 未安装默认也返回 None（无法确认工作区占用）；仅在显式
    `--assume-no-herdr`（确认无 herdr 工作区）时按空状态继续。
    """
    if shutil.which("herdr") is None:
        if assume_no_herdr:
            warnings.append("herdr 未安装（--assume-no-herdr）：按无工作区占用处理")
            return [], [], []
        warnings.append("herdr 未安装：保守跳过所有删树动作"
                        "（确认无 herdr 工作区时显式 --assume-no-herdr）")
        return None
    try:
        return (
            herdr_cli.list_items("workspaces", ["workspace", "list"]),
            herdr_cli.panes(),
            herdr_cli.agents(),
        )
    except herdr_cli.HerdrError as exc:
        warnings.append(f"herdr 状态读取失败：{exc}（--apply 保守跳过候选）")
        return None


def workspace_for_path(path: Path, workspaces: list[dict],
                       panes: list[dict]) -> dict | None:
    """定位占用该 worktree 的工作区：worktree.checkout_path 或 pane cwd/foreground_cwd。"""
    for workspace in workspaces:
        tree = workspace.get("worktree")
        checkout = tree.get("checkout_path") if isinstance(tree, dict) else None
        if isinstance(checkout, str) and checkout and _is_within(Path(checkout), path):
            return workspace
    by_id = {str(item.get("workspace_id")): item for item in workspaces}
    for pane in panes:
        for key in ("cwd", "foreground_cwd"):
            raw = pane.get(key)
            if isinstance(raw, str) and raw and _is_within(Path(raw), path):
                workspace = by_id.get(str(pane.get("workspace_id") or ""))
                if workspace is not None:
                    return workspace
    return None


def workspace_statuses(workspace: dict, agents: list[dict]) -> list[str]:
    """工作区内 agent 状态（含 workspace 聚合状态）；空表示无 agent。"""
    ws_id = str(workspace.get("workspace_id") or "")
    statuses = [
        str(agent.get("agent_status") or "").strip()
        for agent in agents
        if str(agent.get("workspace_id") or "") == ws_id
    ]
    aggregate = str(workspace.get("agent_status") or "").strip()
    if aggregate:
        statuses.append(aggregate)
    return [status for status in statuses if status]


def is_protected_branch(branch: str, base: str, main_branch: str) -> bool:
    """永不清删的分支：master/main、基线、主工作树分支与 backup/*。"""
    return (
        branch in PROTECTED_BRANCHES
        or branch == base
        or branch == main_branch
        or any(branch.startswith(prefix) for prefix in PROTECTED_BRANCH_PREFIXES)
    )


# ---------- WT2：当前 cwd 归属校验 ----------

def whereami(args: argparse.Namespace) -> int:
    try:
        top = Path(rev_parse("--show-toplevel")).resolve()
    except subprocess.CalledProcessError:
        print("error: 当前目录不在 git 工作树内", file=sys.stderr)
        return 1
    common = git_common_dir(top)
    if common is None:
        print("error: 无法解析 git-common-dir", file=sys.stderr)
        return 1
    branch = rev_parse("--abbrev-ref", "HEAD")
    worktrees = parse_worktrees()
    main = worktrees[0].get("worktree") if worktrees else None
    main_path = Path(main).resolve() if main else None

    checks: dict[str, bool] = {}
    if args.expect_path:
        checks["expect_path"] = Path(args.expect_path).resolve() == top
    if args.expect_branch:
        checks["expect_branch"] = branch == args.expect_branch
    ok = all(checks.values())

    info = {
        "toplevel": str(top),
        "common_dir": str(common),
        "branch": branch,
        "main_worktree": str(main_path) if main_path else None,
        "is_linked": main_path is not None and top != main_path,
        "checks": checks,
        "ok": ok,
    }
    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
    else:
        print(f"toplevel:   {top}")
        print(f"common-dir: {common}")
        print(f"branch:     {branch}")
        print(f"主 worktree: {main_path}")
        print(f"类型:       {'linked worktree' if info['is_linked'] else '主 worktree'}")
        for name, passed in checks.items():
            print(f"{name}: {'PASS' if passed else 'FAIL'}")
        print(f"结论: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


# ---------- T93：linked worktree 越界写 `.planning/` 检测 ----------

def _status_paths(root: Path) -> list[str]:
    """`git status --porcelain -z -uall` 的文件路径（含 rename/copy 两侧）。"""
    proc = git("-C", str(root), "status", "--porcelain", "-z", "--untracked-files=all", check=False)
    tokens = proc.stdout.split("\0")
    paths: list[str] = []
    index = 0
    while index < len(tokens):
        entry = tokens[index]
        index += 1
        if not entry:
            continue
        if len(entry) > 3:
            paths.append(entry[3:])
        if entry[0] in "RC" and index < len(tokens) and tokens[index]:
            paths.append(tokens[index])
            index += 1
    return paths


def _is_planning_path(path: str) -> bool:
    return path == ".planning" or path.startswith(".planning/")


def _scope_violations(root: Path) -> list[str]:
    return sorted({
        path for path in _status_paths(root) if _is_planning_path(path)
    })


def _sidecar_entry(root: Path) -> dict | None:
    """本 worktree 在登记 sidecar 里的条目。"""
    data, _ = load_sidecar(sidecar_path(root))
    target = root.resolve()
    for entry in sidecar_entries(data):
        raw = str(entry.get("path") or "").strip()
        if raw and Path(raw).expanduser().resolve() == target:
            return entry
    return None


def _main_head(main: Path) -> tuple[str, str] | None:
    """主仓 HEAD 作基线；不可解析返回 None。"""
    proc = git("-C", str(main), "rev-parse", "--verify", "HEAD^{commit}", check=False)
    sha = proc.stdout.strip()
    return (sha, "main:HEAD") if proc.returncode == 0 and sha else None


def _scope_base_candidates(root: Path, main: Path) -> list[tuple[str, str]]:
    """基线候选（按优先级）：sidecar base 分支名 → 主仓 HEAD → sidecar base_commit。

    分支名/主仓 HEAD 都用三点 diff 以 merge-base 为准，避免把主仓侧 `.planning`
    提交算作本树越界（P1-A）；`base_commit` 是建树时快照，仅作兜底。
    """
    entry = _sidecar_entry(root) or {}
    candidates: list[tuple[str, str]] = []
    base = str(entry.get("base") or "").strip()
    if base:
        candidates.append((base, "sidecar:base"))
    head = _main_head(main)
    if head is not None:
        candidates.append(head)
    base_commit = str(entry.get("base_commit") or "").strip()
    if base_commit:
        candidates.append((base_commit, "sidecar:base_commit"))
    return candidates


def _committed_scope_paths(root: Path, base: str) -> list[str] | None:
    """`base...HEAD`（三点＝自动取 merge-base）已提交的 `.planning` 路径。

    `--no-renames`：rename-out（`.planning/x` → 树外）会显示为 D+A，否则只报新路径。
    """
    proc = git("-C", str(root), "diff", "--no-renames", "--name-only",
               f"{base}...HEAD", check=False)
    if proc.returncode != 0:
        return None
    return sorted({
        path for path in proc.stdout.splitlines() if _is_planning_path(path)
    })


def check_scope(args: argparse.Namespace) -> int:
    try:
        root = Path(rev_parse("--show-toplevel")).resolve()
    except subprocess.CalledProcessError:
        print("error: 当前目录不在 git 工作树内", file=sys.stderr)
        return 1
    worktrees = parse_worktrees()
    main = worktrees[0].get("worktree") if worktrees else None
    main_path = Path(main).resolve() if main else None
    is_linked = main_path is not None and root != main_path
    base = base_source = ""
    committed: list[str] = []
    uncommitted: list[str] = []
    if is_linked:
        committed_paths = None
        for candidate, source in _scope_base_candidates(root, main_path):
            committed_paths = _committed_scope_paths(root, candidate)
            if committed_paths is not None:
                base, base_source = candidate, source
                break
        if committed_paths is None:
            print("error: 无法确定可用基线（sidecar base / 主仓 HEAD / "
                  "sidecar base_commit 均不可用）", file=sys.stderr)
            return 1
        committed = committed_paths
        uncommitted = _scope_violations(root)
    violations = sorted(set(committed) | set(uncommitted))
    ok = not violations
    report = {"toplevel": str(root), "main_worktree": str(main_path) if main_path else None,
              "is_linked": is_linked, "base": base, "base_source": base_source,
              "committed": committed, "uncommitted": uncommitted,
              "violations": violations, "ok": ok}
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"toplevel:   {root}")
        print(f"类型:       {'linked worktree' if is_linked else '主 worktree'}")
        if not is_linked:
            print("主 worktree：`.planning/` 变更属正常，跳过越界检查")
        else:
            print(f"基线:       {base}（{base_source}）")
            if violations:
                print("越界：linked worktree 不得修改 `.planning/`（plan 只在主仓写）")
                for path in committed:
                    print(f"  - {path}（已提交）")
                for path in uncommitted:
                    print(f"  - {path}（工作区）")
            else:
                print("linked worktree 未改动 `.planning/`（已提交与工作区均无）")
        print(f"结论: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


# ---------- WT4：合并后三验 ----------

def check_merge(args: argparse.Namespace) -> int:
    root = Path(rev_parse("--show-toplevel")).resolve()
    source = args.check_merge
    base = args.base or "master"

    merged = (
        git("-C", str(root), "merge-base", "--is-ancestor", source, base, check=False).returncode
        == 0
    )

    source_wt: Path | None = None
    for wt in parse_worktrees():
        if branch_name(wt) == source:
            source_wt = Path(wt["worktree"])
            break
    if source_wt is not None and source_wt.exists():
        source_dirty = bool(
            git("-C", str(source_wt), "status", "--porcelain", check=False).stdout.strip()
        )
        source_note = str(source_wt)
    else:
        source_dirty = False
        source_note = "未找到源分支的 worktree（按无未提交处理）"

    main_dirty = bool(
        git("-C", str(root), "status", "--porcelain", check=False).stdout.strip()
    )

    report = {
        "source": source,
        "base": base,
        "merged": merged,
        "source_worktree": source_note,
        "source_clean": not source_dirty,
        "main_clean": not main_dirty,
        "tests": "未执行（需按项目验证技能复跑）",
        "ok": merged and not source_dirty and not main_dirty,
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"源: {source}  目标: {base}")
        print(f"① 目标含源全部 commit: {'PASS' if merged else 'FAIL'}")
        print(f"② 源 worktree 无未提交: {'PASS' if not source_dirty else 'FAIL'}（{source_note}）")
        print(f"③ 主仓工作区干净:       {'PASS' if not main_dirty else 'FAIL'}")
        print("④ 测试复跑:             需人工/验证技能执行")
        print(f"结论: {'PASS' if report['ok'] else 'FAIL'}")
    return 0 if report["ok"] else 1


# ---------- WT3：环境就绪弱检查 ----------

def local_entries(path: Path) -> set[str]:
    entries: set[str] = set()
    if not path.exists():
        return entries
    for pattern in ENV_PATTERNS:
        for item in path.glob(pattern):
            entries.add(item.name)
    return entries


def project_types(main: Path) -> list[str]:
    """按顶层标记文件识别项目类型；无标记但有 Python 源码视为 python 仓。"""
    types: list[str] = []
    for name, markers in PROJECT_TYPE_MARKERS:
        if any((main / marker).is_file() for marker in markers):
            types.append(name)
    scripts = main / "scripts"
    if "python" not in types and (
            any(main.glob("*.py")) or (scripts.is_dir() and any(scripts.glob("*.py")))):
        types.append("python")
    return types


def env_suggestions(types: list[str]) -> list[str]:
    """按项目类型给出软链/环境建议；类型未知时明确说明只给通用建议。"""
    suggestions = [TYPE_SUGGESTIONS[name] for name in types]
    if not suggestions:
        suggestions.append(UNKNOWN_TYPE_SUGGESTION)
    return suggestions + [CONFIG_SUGGESTION]


def env_diff(args: argparse.Namespace) -> int:
    worktrees = parse_worktrees()
    if not worktrees:
        print("没有 worktree 记录")
        return 0
    main = Path(worktrees[0]["worktree"])
    types = project_types(main)
    suggestions = env_suggestions(types)
    expected = local_entries(main)
    rows: list[dict[str, object]] = []
    for wt in worktrees[1:]:
        path = Path(wt["worktree"])
        missing = sorted(expected - local_entries(path))
        rows.append({"worktree": str(path), "branch": branch_name(wt), "missing": missing})

    if args.json:
        print(json.dumps({
            "main": str(main), "types": types,
            "suggestions": suggestions, "rows": rows,
        }, ensure_ascii=False, indent=2))
    else:
        print(f"主 worktree: {main}")
        print(f"项目类型:   {', '.join(types) if types else '未识别'}")
        if not expected:
            print("  主仓未发现白名单本地配置/依赖，无需比对")
        for row in rows:
            missing = row["missing"]
            status = "OK" if not missing else f"缺 {', '.join(missing)}"
            print(f"  {row['branch']:24} {status}  {row['worktree']}")
        for suggestion in suggestions:
            print(f"建议: {suggestion}")
        print("提示：本检查只报告，不复制、不判定失败（WT3 就绪证据以回执为准）")
    return 0


# ---------- 生命周期检查：status / pre-merge / 核销 / cleanup ----------

def branch_exists(root: Path, branch: str) -> bool:
    return (
        git(
            "-C", str(root), "rev-parse", "--verify", "--quiet",
            f"refs/heads/{branch}", check=False,
        ).returncode
        == 0
    )


def _status_worktree_items(base: str, warnings: list[str]) -> list[dict]:
    items: list[dict] = []
    for wt in parse_worktrees():
        raw = wt.get("worktree")
        if not raw:
            continue
        path = Path(raw)
        exists = path.exists()
        if not exists:
            warnings.append(f"worktree 路径不存在（可考虑 prune）：{path}")
        dirty = exists and bool(
            git("-C", str(path), "status", "--porcelain", check=False).stdout.strip()
        )
        items.append(
            {
                "path": str(path.resolve()),
                "branch": branch_name(wt),
                "base": base,
                "merged": is_merged(path, "HEAD", base) if exists else False,
                "dirty": dirty,
                "registered": False,
                "owner": None,
            }
        )
    return items


def _status_branch_items(root: Path, base: str, items: list[dict]) -> int | None:
    branch_proc = git(
        "-C", str(root), "branch", "--no-merged", base,
        "--format=%(refname:short)", check=False,
    )
    if branch_proc.returncode != 0:
        print(
            f"error: 无法列出相对 {base} 的未合并分支：{branch_proc.stderr.strip()}",
            file=sys.stderr,
        )
        return 1
    known = {item["branch"] for item in items}
    for branch in branch_proc.stdout.split():
        if branch in known:
            continue
        items.append(
            {
                "path": None,
                "branch": branch,
                "base": base,
                "merged": is_merged(root, f"refs/heads/{branch}", base),
                "dirty": False,
                "registered": False,
                "owner": None,
            }
        )
    return None


def _status_sidecar_items(
        root: Path, base: str, side: dict, items: list[dict],
        warnings: list[str]) -> None:
    for entry in sidecar_entries(side):
        entry_branch = entry.get("branch")
        entry_path = entry.get("path")
        resolved = str(Path(str(entry_path)).resolve()) if entry_path else None
        match = next(
            (
                item for item in items
                if (entry_branch and item["branch"] == entry_branch)
                or (resolved and item["path"] == resolved)
            ),
            None,
        )
        if match is not None:
            match["registered"] = True
            match["owner"] = entry.get("owner")
            continue
        path = Path(str(entry_path)) if entry_path else None
        exists = path is not None and path.exists()
        if path is not None and not exists:
            warnings.append(f"登记路径不存在：{path}")
        if not entry_branch and not entry_path:
            warnings.append(f"登记条目缺少 branch/path：{entry}")
        items.append(
            {
                "path": resolved,
                "branch": entry_branch or "(未知登记)",
                "base": base,
                "merged": bool(entry_branch)
                and branch_exists(root, entry_branch)
                and is_merged(root, f"refs/heads/{entry_branch}", base),
                "dirty": exists
                and bool(
                    git("-C", str(path), "status", "--porcelain", check=False).stdout.strip()
                ),
                "registered": True,
                "owner": entry.get("owner"),
            }
        )


def _print_status_report(args: argparse.Namespace, key: str | None, root: Path,
                         base: str, side_path: Path, items: list[dict],
                         warnings: list[str]) -> None:
    report = {
        "repo_key": key,
        "root": str(root),
        "base": base,
        "sidecar": str(side_path),
        "items": items,
        "warnings": warnings,
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"repo_key: {key}")
        print(f"root:     {root}")
        print(f"base:     {base}")
        print(f"sidecar:  {side_path}")
        for item in items:
            print(
                f"  {item['branch']:24}"
                f" merged={'yes' if item['merged'] else 'no':3}"
                f" dirty={'yes' if item['dirty'] else 'no':3}"
                f" registered={'yes' if item['registered'] else 'no':3}"
                f" owner={item['owner'] or '-'}  {item['path'] or '-'}"
            )
        for warning in warnings:
            print(f"warning: {warning}")


def status(args: argparse.Namespace) -> int:
    root = Path(rev_parse("--show-toplevel")).resolve()
    key = repo_key_of(root)
    if key is None:
        print("error: 无法解析 git-common-dir", file=sys.stderr)
        return 1
    side_path = sidecar_path(root)
    side, warnings = load_sidecar(side_path)
    refused = cross_repo_error(side, key)
    if refused:
        print(refused, file=sys.stderr)
        return 1

    base = args.base or "master"
    items = _status_worktree_items(base, warnings)
    refused = _status_branch_items(root, base, items)
    if refused is not None:
        return refused
    _status_sidecar_items(root, base, side, items, warnings)
    _print_status_report(args, key, root, base, side_path, items, warnings)
    return 0


def pre_merge(args: argparse.Namespace) -> int:
    root = Path(rev_parse("--show-toplevel")).resolve()
    key = repo_key_of(root)
    side, warnings = load_sidecar(sidecar_path(root))
    refused = cross_repo_error(side, key)
    if refused:
        print(refused, file=sys.stderr)
        return 1
    base = args.base or "master"

    proc = git(
        "-C", str(root), "branch", "--no-merged", base,
        "--format=%(refname:short)", check=False,
    )
    if proc.returncode != 0:
        print(
            f"error: 无法列出相对 {base} 的未合并分支：{proc.stderr.strip()}",
            file=sys.stderr,
        )
        return 1
    unmerged = proc.stdout.split()
    abandoned = set(string_list(side, "abandoned"))
    squashed = string_list(side, "squashed")
    waived: list[dict] = []
    blocking: list[str] = []
    for branch in unmerged:
        tip = git(
            "-C", str(root), "rev-parse", f"refs/heads/{branch}", check=False
        ).stdout.strip()
        if branch in abandoned:
            waived.append({"branch": branch, "reason": "abandoned"})
        elif squash_waived(tip, squashed):
            waived.append({"branch": branch, "reason": "squashed"})
        else:
            blocking.append(branch)

    report = {
        "base": base,
        "repo_key": key,
        "unmerged": unmerged,
        "blocking": blocking,
        "waived": waived,
        "ok": not blocking,
        "warnings": warnings,
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"目标基线: {base}")
        print(f"未合并分支: {len(unmerged)}")
        for branch in blocking:
            print(f"  - {branch}")
        if waived:
            print("已核销（不计入阻塞）:")
            for row in waived:
                print(f"  - {row['branch']} ({row['reason']})")
        for warning in warnings:
            print(f"warning: {warning}")
        print(
            f"结论: {'PASS（全部已合并/已核销）' if report['ok'] else 'FAIL（先合并或核销）'}"
        )
    return 0 if report["ok"] else 1


def sidecar_for_write(root: Path, key: str | None) -> tuple[Path, dict] | None:
    path = sidecar_path(root)
    try:
        data, _ = load_sidecar(path, strict=True)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return None
    refused = cross_repo_error(data, key)
    if refused:
        print(refused, file=sys.stderr)
        return None
    data.setdefault("repo_key", key)
    data.setdefault("worktrees", [])
    data.setdefault("abandoned", [])
    data.setdefault("squashed", [])
    return path, data


def abandon(args: argparse.Namespace) -> int:
    root = Path(rev_parse("--show-toplevel")).resolve()
    branch = args.abandon
    if not branch_exists(root, branch):
        print(f"error: 分支不存在：{branch}", file=sys.stderr)
        return 1
    loaded = sidecar_for_write(root, repo_key_of(root))
    if loaded is None:
        return 1
    path, data = loaded
    abandoned = string_list(data, "abandoned")
    if branch not in abandoned:
        abandoned.append(branch)
    data["abandoned"] = abandoned
    save_sidecar(path, data)

    report = {
        "action": "abandon",
        "branch": branch,
        "ok": True,
        "sidecar": str(path),
        "abandoned": abandoned,
        "note": "仅更新状态，不删除分支/worktree",
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"已核销（abandoned）: {branch}（仅更新状态，不删除分支；sidecar={path}）")
    return 0


def squash(args: argparse.Namespace) -> int:
    root = Path(rev_parse("--show-toplevel")).resolve()
    proc = git(
        "-C", str(root), "rev-parse", "--verify", "--quiet",
        f"{args.squash}^{{commit}}", check=False,
    )
    sha = proc.stdout.strip()
    if proc.returncode != 0 or not sha:
        print(f"error: commit 不存在：{args.squash}", file=sys.stderr)
        return 1
    loaded = sidecar_for_write(root, repo_key_of(root))
    if loaded is None:
        return 1
    path, data = loaded
    squashed = string_list(data, "squashed")
    if sha not in squashed:
        squashed.append(sha)
    data["squashed"] = squashed
    save_sidecar(path, data)

    report = {
        "action": "squash",
        "commit": sha,
        "ok": True,
        "sidecar": str(path),
        "squashed": squashed,
        "note": "仅更新状态，不删除分支/worktree",
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"已核销（squashed）: {sha}（仅更新状态，不删除分支；sidecar={path}）")
    return 0


def _worktree_reason(root: Path, path: Path, branch: str, base: str,
                     abandoned: set[str], squashed: list[str]) -> str:
    if not path.exists():
        return "stale"
    tip = (
        git("-C", str(root), "rev-parse", f"refs/heads/{branch}", check=False)
        .stdout.strip()
        if branch != "(detached)"
        else ""
    )
    if branch in abandoned:
        return "abandoned"
    if squash_waived(tip, squashed):
        return "squashed"
    if is_merged(path, "HEAD", base):
        return "merged"
    return "unmerged"


def _decide_worktree_action(row: dict, path: Path,
                            state: tuple[list, list, list] | None) -> None:
    """填 action/skip_reason/workspace：只对已合入且干净、工作区全空闲的树执行删除。"""
    if row["reason"] != "merged":
        row["skip_reason"] = f"{row['reason']}（未合入，--apply 不删除）"
        return
    if row["dirty"]:
        row["skip_reason"] = "worktree 有未提交改动"
        return
    if state is None:
        row["skip_reason"] = "herdr 状态未知，无法确认工作区空闲"
        return
    workspaces, panes, agents = state
    workspace = workspace_for_path(path, workspaces, panes)
    if workspace is None:
        row["action"] = "remove"
        return
    ws_id = str(workspace.get("workspace_id") or "")
    statuses = workspace_statuses(workspace, agents)
    row["workspace"] = ws_id
    row["agents"] = statuses
    if any(status not in IDLE_AGENT_STATUSES for status in statuses):
        row["skip_reason"] = f"工作区 {ws_id} 非空闲：{','.join(statuses)}"
        return
    row["action"] = "remove"


def _worktree_row(root: Path, base: str, abandoned: set[str], squashed: list[str],
                  worktree: dict, state: tuple[list, list, list] | None) -> dict | None:
    raw = worktree.get("worktree")
    if not raw:
        return None
    path = Path(raw)
    branch = branch_name(worktree)
    reason = _worktree_reason(root, path, branch, base, abandoned, squashed)
    row = {
        "path": str(path.resolve()) if path.exists() else raw,
        "branch": branch,
        "reason": reason,
        "dirty": path.exists() and bool(
            git("-C", str(path), "status", "--porcelain", check=False).stdout.strip()
        ),
        "workspace": None,
        "agents": [],
        "action": "prune" if reason == "stale" else "skip",
        "skip_reason": "",
    }
    if reason != "stale":
        _decide_worktree_action(row, path, state)
    return row


def _cleanup_worktree_rows(
        root: Path, base: str, abandoned: set[str], squashed: list[str],
        worktrees: list[dict],
        state: tuple[list, list, list] | None) -> list[dict]:
    """候选工作树行；跳过当前树、基线树与受保护分支（防误删现役树）。"""
    current = Path(rev_parse("--show-toplevel")).resolve()
    main_branch = branch_name(worktrees[0]) if worktrees else ""
    rows: list[dict] = []
    for worktree in worktrees[1:]:
        raw = worktree.get("worktree")
        if raw and Path(raw).resolve() == current:
            continue
        if is_protected_branch(branch_name(worktree), base, main_branch):
            continue
        row = _worktree_row(root, base, abandoned, squashed, worktree, state)
        if row is not None:
            rows.append(row)
    return rows


def _cleanup_branch_rows(
        root: Path, base: str, abandoned: set[str],
        squashed: list[str], worktrees: list[dict]) -> list[dict]:
    checked_out = {branch_name(wt) for wt in worktrees}
    main_branch = branch_name(worktrees[0]) if worktrees else ""
    branch_rows: list[dict] = []
    proc = git("-C", str(root), "for-each-ref", "--format=%(refname:short)", "refs/heads/", check=False)
    for branch in proc.stdout.split():
        if branch in checked_out or is_protected_branch(branch, base, main_branch):
            continue
        tip = git(
            "-C", str(root), "rev-parse", f"refs/heads/{branch}", check=False
        ).stdout.strip()
        if branch in abandoned:
            reason = "abandoned"
        elif squash_waived(tip, squashed):
            reason = "squashed"
        elif is_merged(root, f"refs/heads/{branch}", base):
            reason = "merged"
        else:
            continue
        branch_rows.append({
            "branch": branch, "reason": reason,
            "action": "delete" if reason == "merged" else "skip",
        })
    return branch_rows


def _cleanup_ignored(root: Path) -> list[str]:
    ignored_proc = git("-C", str(root), "status", "--ignored", "--porcelain", check=False)
    return [
        line[3:]
        for line in ignored_proc.stdout.splitlines()
        if line.startswith("!! ")
    ]


def _cleanup_backups(root: Path) -> tuple[list[str], str]:
    backup_dir = crew_dir(root) / "backups"
    backups = sorted(item.name for item in backup_dir.iterdir()) if backup_dir.is_dir() else []
    backup_hint = (
        "删除前请先建备份点：git branch backup/<branch> <sha> 或 git stash；"
        "worktree/分支清理按流程由总舵/大副执行（--apply，非 force）；"
        "删除/清理数据须 Captain 授权"
    )
    return backups, backup_hint


def _configured_base(root: Path) -> str | None:
    """配置 `worktree.baseBranch`（缺失/不可读按未配置）。"""
    path = root / ".planning/orchestration.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    section = data.get("worktree") if isinstance(data, dict) else None
    value = section.get("baseBranch") if isinstance(section, dict) else None
    return value.strip() if isinstance(value, str) and value.strip() else None


def resolve_cleanup_base(root: Path, explicit: str | None,
                         warnings: list[str]) -> tuple[str, str]:
    """cleanup 基线解析：--base > 配置 worktree.baseBranch > crew-v2 > master > HEAD。"""
    if explicit and explicit.strip():
        return explicit.strip(), "flag"
    configured = _configured_base(root)
    if configured:
        if branch_exists(root, configured):
            return configured, "config"
        warnings.append(f"配置 worktree.baseBranch={configured} 不存在，改用默认基线")
    for name in ("crew-v2", "master"):
        if branch_exists(root, name):
            return name, f"default:{name}"
    head = git("-C", str(root), "symbolic-ref", "--short", "HEAD", check=False)
    if head.returncode == 0 and head.stdout.strip():
        return head.stdout.strip(), "symbolic-ref"
    return "master", "default"


def _print_cleanup_report(args: argparse.Namespace, key: str, base: str,
                          base_source: str, worktree_rows: list[dict],
                          branch_rows: list[dict], ignored: list[str],
                          backups: list[str], backup_hint: str,
                          would_prune: int, warnings: list[str]) -> None:
    report = {
        "dry_run": True,
        "apply": False,
        "repo_key": key,
        "base": base,
        "base_source": base_source,
        "worktrees": worktree_rows,
        "branches": branch_rows,
        "ignored": ignored,
        "backups": backups,
        "backup_hint": backup_hint,
        "would_prune": would_prune,
        "warnings": warnings,
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    print(f"cleanup dry-run（不删除任何内容）  base={base}（{base_source}）")
    print(f"拟清理 worktree: {len(worktree_rows)}")
    for row in worktree_rows:
        suffix = f" 跳过：{row['skip_reason']}" if row["skip_reason"] else ""
        print(f"  - {row['branch']:24} [{row['reason']}] {row['action']}"
              f" ws={row['workspace'] or '-'}  {row['path']}{suffix}")
    print(f"拟清理分支: {len(branch_rows)}")
    for row in branch_rows:
        print(f"  - {row['branch']:24} [{row['reason']}] {row['action']}")
    print(f"git status --ignored 未跟踪文件: {len(ignored)}")
    for item in ignored:
        print(f"  - {item}")
    print(f"拟清理 sidecar 悬空条目: {would_prune}")
    print(f"已有备份点: {', '.join(backups) if backups else '无'}")
    print(f"备份提示: {backup_hint}")
    for warning in warnings:
        print(f"warning: {warning}")
    print("结论: dry-run 完成（0 删除）")


def _close_workspace(row: dict, warnings: list[str]) -> bool:
    ws_id = row.get("workspace")
    if not ws_id:
        return True
    try:
        herdr_cli.run(["workspace", "close", str(ws_id)])
    except herdr_cli.HerdrError as exc:
        row["error"] = str(exc)
        warnings.append(f"关闭工作区 {ws_id} 失败，保留 {row['path']}：{exc}")
        return False
    row["workspace_closed"] = True
    return True


def _delete_merged_branch(root: Path, row: dict, base: str, main_branch: str,
                          warnings: list[str]) -> None:
    """已合入且非受保护的分支删除；未合入/受保护/不存在一律保留。

    删除前再次用 `merge-base --is-ancestor <branch> <base>` 对基线复核。
    `git branch -d` 以当前 HEAD 判定合入，主 checkout 在 master、base=crew-v2
    时会误拒；复核通过后改用 `-D`，属「校验后删除」，不是盲 force。
    """
    branch = row["branch"]
    if branch == "(detached)" or is_protected_branch(branch, base, main_branch):
        return
    if not branch_exists(root, branch):
        return
    if not is_merged(root, f"refs/heads/{branch}", base):
        if row.get("reason") == "merged":
            row["error"] = f"分支未合入基线 {base}，拒绝删除"
            warnings.append(f"分支 {branch} 删除前复核未合入基线 {base}，已保留")
        return
    proc = git("-C", str(root), "branch", "-D", branch, check=False)
    row["branch_deleted"] = proc.returncode == 0
    if proc.returncode != 0:
        row["error"] = proc.stderr.strip()
        warnings.append(f"删除分支 {branch} 失败：{row['error']}")


def _remove_worktree(root: Path, row: dict, base: str, main_branch: str,
                     warnings: list[str]) -> None:
    proc = git("-C", str(root), "worktree", "remove", row["path"], check=False)
    if proc.returncode != 0:
        row["result"] = "skipped"
        row["error"] = proc.stderr.strip()
        warnings.append(f"删除 worktree 失败（非 force，已保留）：{row['path']}：{row['error']}")
        return
    row["result"] = "removed"
    _delete_merged_branch(root, row, base, main_branch, warnings)


def _apply_worktree_rows(root: Path, base: str, main_branch: str,
                         rows: list[dict], warnings: list[str]) -> None:
    for row in rows:
        row["result"] = "skipped"
        row["workspace_closed"] = False
        row["branch_deleted"] = False
        row["error"] = None
        if row["action"] == "prune":
            proc = git("-C", str(root), "worktree", "prune", check=False)
            if proc.returncode == 0:
                row["result"] = "pruned"
                # P2-3：prune 后该分支不再被检出，首跑即可删已合入分支
                _delete_merged_branch(root, row, base, main_branch, warnings)
            else:
                row["error"] = proc.stderr.strip()
                warnings.append(f"worktree prune 失败：{row['error']}")
            continue
        if row["action"] != "remove":
            continue
        if not _close_workspace(row, warnings):
            continue
        _remove_worktree(root, row, base, main_branch, warnings)


def _apply_branch_rows(root: Path, base: str, main_branch: str, rows: list[dict],
                       warnings: list[str]) -> None:
    for row in rows:
        row["result"] = "skipped"
        row["error"] = None
        if row["action"] != "delete":
            continue
        _delete_merged_branch(root, row, base, main_branch, warnings)
        if row.get("branch_deleted"):
            row["result"] = "deleted"


def _cleanup_summary(worktree_rows: list[dict],
                     branch_rows: list[dict]) -> dict[str, int]:
    all_rows = [*worktree_rows, *branch_rows]
    return {
        "worktrees_removed": sum(1 for row in worktree_rows if row.get("result") == "removed"),
        "worktrees_pruned": sum(1 for row in worktree_rows if row.get("result") == "pruned"),
        "branches_deleted": sum(
            1 for row in worktree_rows if row.get("branch_deleted")
        ) + sum(1 for row in branch_rows if row.get("result") == "deleted"),
        "skipped": sum(1 for row in all_rows if row.get("result") == "skipped"),
        "errors": sum(1 for row in all_rows if row.get("error")),
    }


def _print_apply_report(args: argparse.Namespace, key: str, base: str,
                        base_source: str, worktree_rows: list[dict],
                        branch_rows: list[dict], summary: dict[str, int],
                        warnings: list[str]) -> None:
    report = {
        "dry_run": False,
        "apply": True,
        "repo_key": key,
        "base": base,
        "base_source": base_source,
        "worktrees": worktree_rows,
        "branches": branch_rows,
        "summary": summary,
        "warnings": warnings,
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    print(f"cleanup apply（非 force）  base={base}（{base_source}）")
    for row in worktree_rows:
        extra = f" 错误：{row['error']}" if row["error"] else ""
        print(f"  - {row['branch']:24} [{row['reason']}] {row['result']}"
              f" ws={row['workspace'] or '-'}  {row['path']}{extra}")
    for row in branch_rows:
        extra = f" 错误：{row['error']}" if row["error"] else ""
        print(f"  - {row['branch']:24} [{row['reason']}] {row['result']}{extra}")
    print(f"汇总: worktrees_removed={summary['worktrees_removed']}"
          f" worktrees_pruned={summary['worktrees_pruned']}"
          f" branches_deleted={summary['branches_deleted']}"
          f" skipped={summary['skipped']} errors={summary['errors']}")
    for warning in warnings:
        print(f"warning: {warning}")


def cleanup(args: argparse.Namespace) -> int:
    if args.dry_run and args.apply:
        print("拒绝：--dry-run 与 --apply 不能同时使用", file=sys.stderr)
        return 2
    if not args.dry_run and not args.apply:
        print("拒绝：cleanup 需要 --dry-run（预览）或 --apply（执行）",
              file=sys.stderr)
        return 2

    root = Path(rev_parse("--show-toplevel")).resolve()
    key = repo_key_of(root)
    side, warnings = load_sidecar(sidecar_path(root))
    refused = cross_repo_error(side, key)
    if refused:
        print(refused, file=sys.stderr)
        return 1
    pruned = prune_sidecar_entries(root, side)
    if pruned and args.apply:
        save_sidecar(sidecar_path(root), side)
        warnings.append(
            f"已清理悬空 sidecar 条目 {len(pruned)} 条（T110）：{', '.join(pruned[:5])}")
    elif pruned:
        warnings.append(
            f"would prune 悬空 sidecar 条目 {len(pruned)} 条（dry-run 不写盘）："
            f"{', '.join(pruned[:5])}")
    base, base_source = resolve_cleanup_base(root, args.base, warnings)
    if not branch_exists(root, base):
        print(f"error: 基线分支不存在：{base}", file=sys.stderr)
        return 1

    abandoned = set(string_list(side, "abandoned"))
    squashed = string_list(side, "squashed")
    worktrees = parse_worktrees()
    main_branch = branch_name(worktrees[0]) if worktrees else ""
    state = herdr_state(warnings, args.assume_no_herdr)
    worktree_rows = _cleanup_worktree_rows(
        root, base, abandoned, squashed, worktrees, state)
    branch_rows = _cleanup_branch_rows(root, base, abandoned, squashed, worktrees)
    if args.dry_run:
        ignored = _cleanup_ignored(root)
        backups, backup_hint = _cleanup_backups(root)
        _print_cleanup_report(args, key, base, base_source, worktree_rows,
                              branch_rows, ignored, backups, backup_hint,
                              len(pruned), warnings)
        return 0
    _apply_worktree_rows(root, base, main_branch, worktree_rows, warnings)
    _apply_branch_rows(root, base, main_branch, branch_rows, warnings)
    after = prune_sidecar_entries(root, side)
    if after:
        save_sidecar(sidecar_path(root), side)
        warnings.append(f"已清理本次删除后的 sidecar 条目 {len(after)} 条")
    summary = _cleanup_summary(worktree_rows, branch_rows)
    _print_apply_report(args, key, base, base_source, worktree_rows,
                        branch_rows, summary, warnings)
    return 1 if summary["errors"] else 0


# ---------- 默认：只读监控 ----------

def watch(args: argparse.Namespace) -> int:
    root = Path(git("rev-parse", "--show-toplevel").stdout.strip())
    common = git_common_dir(root) or Path(".")
    state = Path(args.state_file) if args.state_file else common / "worktree-watch.state"

    while True:
        rows: list[tuple[str, str, str]] = []
        alerts: list[str] = []
        base = args.base or "master"
        for wt in parse_worktrees():
            path = Path(wt.get("worktree", ""))
            if not path or path.resolve() == root.resolve():
                continue
            branch = branch_name(wt)
            status, _, _ = inspect(path, branch, base)
            rows.append((branch, status, str(path)))
            if status != "MERGED":
                alerts.append(f"{branch} [{status}] {path}")

        print(f"[{time.strftime('%H:%M:%S')}] linked worktrees={len(rows)}")
        for branch, status, path in rows:
            print(f"  {status:14} {branch:24} {path}")
        if not rows:
            print("  没有 linked worktree（只有主 worktree）")

        if alerts:
            summary = "\n".join(alerts)
            digest = hashlib.sha256(summary.encode()).hexdigest()
            previous = state.read_text().strip() if state.exists() else ""
            if digest != previous:
                print("需要处理：")
                for alert in alerts:
                    print(f"  - {alert}")
                if not args.no_notify:
                    notify("有未合并的 worktree", summary)
                state.write_text(digest)
        else:
            if state.exists():
                state.unlink()

        if args.interval <= 0:
            return 0
        time.sleep(args.interval)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--interval", type=int, default=0, help="0=只跑一次；>0 循环秒数")
    parser.add_argument("--once", action="store_true", help="只跑一次（默认即一次）")
    parser.add_argument(
        "--base",
        help="合并目标分支（cleanup 缺省：配置 worktree.baseBranch > crew-v2 > master；"
             "其他命令缺省 master）")
    parser.add_argument("--no-notify", action="store_true")
    parser.add_argument("--state-file", help="通知去重状态文件")
    parser.add_argument("--whereami", action="store_true", help="校验当前 cwd 归属（WT2）")
    parser.add_argument(
        "--check-scope", action="store_true",
        help="linked worktree 越界写 .planning/ 检测（非空 rc=1，T93）")
    parser.add_argument("--expect-path", help="期望的 worktree 路径")
    parser.add_argument("--expect-branch", help="期望的当前分支")
    parser.add_argument("--check-merge", metavar="SOURCE", help="合并后三验（WT4）")
    parser.add_argument("--env-diff", action="store_true", help="本地配置/依赖差异（WT3）")
    parser.add_argument("--status", action="store_true", help="worktree 状态并集（只读）")
    parser.add_argument(
        "--pre-merge", action="store_true", help="未合并分支清单（非空 rc=1）"
    )
    parser.add_argument("--abandon", metavar="BRANCH", help="核销未合并分支（只改状态）")
    parser.add_argument("--squash", metavar="COMMIT", help="核销已 squash 的 commit")
    parser.add_argument("--cleanup", action="store_true", help="清理（配 --dry-run 或 --apply）")
    parser.add_argument("--dry-run", action="store_true", help="cleanup 只列将执行的动作")
    parser.add_argument(
        "--apply", action="store_true",
        help="执行清理：先关空闲 herdr 工作区，再删已合入 worktree/分支（非 force）")
    parser.add_argument(
        "--assume-no-herdr", action="store_true",
        help="确认无 herdr 工作区占用（herdr 未安装时允许继续删树；默认保守跳过）")
    parser.add_argument("--json", action="store_true", help="检查命令输出 JSON")
    args = parser.parse_args()

    if args.whereami:
        return whereami(args)
    if args.check_scope:
        return check_scope(args)
    if args.check_merge:
        return check_merge(args)
    if args.env_diff:
        return env_diff(args)
    if args.status:
        return status(args)
    if args.pre_merge:
        return pre_merge(args)
    if args.abandon:
        return abandon(args)
    if args.squash:
        return squash(args)
    if args.cleanup:
        return cleanup(args)
    return watch(args)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(0)
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)
