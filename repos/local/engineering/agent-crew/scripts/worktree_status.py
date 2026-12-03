"""worktree-watch 的只读检查、状态视图与默认监控。

T158：从 worktree-watch.py 拆出的只读域——WT2/WT3/WT4 检查、status、
pre-merge 与常驻 watch；写入/删除能力在 worktree_cleanup，本模块不 import 它。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

from crew_paths import git_common_dir
from worktree_common import (
    branch_exists,
    branch_name,
    cross_repo_error,
    git,
    inspect,
    is_merged,
    load_sidecar,
    notify,
    parse_worktrees,
    repo_key_of,
    rev_parse,
    sidecar_entries,
    sidecar_path,
    squash_waived,
    string_list,
)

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


# ---------- 状态视图：status / pre-merge ----------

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
