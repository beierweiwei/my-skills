"""worktree-watch 的核销与清理执行域。

T158：从 worktree-watch.py 拆出——`--abandon`/`--squash` 只改登记状态；
`--cleanup --dry-run/--apply` 做候选判定、herdr 关区与非 force 删除。
依赖 worktree_common（git/sidecar）与 worktree_herdr（现场感知）。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from crew_paths import crew_dir
from worktree_common import (
    branch_exists,
    branch_name,
    cross_repo_error,
    git,
    is_merged,
    load_sidecar,
    parse_worktrees,
    prune_sidecar_entries,
    repo_key_of,
    rev_parse,
    save_sidecar,
    sidecar_path,
    squash_waived,
    string_list,
)
from worktree_herdr import close_workspace, herdr_state, workspace_for_path, workspace_statuses

# T157：工作区内只有 idle/done 才允许关闭；working/blocked/unknown 一律保守跳过。
IDLE_AGENT_STATUSES = frozenset({"idle", "done"})
# T157：无论基线如何都不进入清理候选的分支（主分支/备份分支）。
PROTECTED_BRANCHES = frozenset({"master", "main"})
PROTECTED_BRANCH_PREFIXES = ("backup/",)


def is_protected_branch(branch: str, base: str, main_branch: str) -> bool:
    """永不清删的分支：master/main、基线、主工作树分支与 backup/*。"""
    return (
        branch in PROTECTED_BRANCHES
        or branch == base
        or branch == main_branch
        or any(branch.startswith(prefix) for prefix in PROTECTED_BRANCH_PREFIXES)
    )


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


def _ambiguous_reason(workspace: dict | None, source: dict | None) -> str:
    """ambiguous 跳过原因：带出冲突工作区/pane/命中 cwd/checkout_path 实际值。"""
    pane = (source or {}).get("pane") or {}
    hit_path = str((source or {}).get("path") or "")
    ws_id = str((workspace or {}).get("workspace_id") or pane.get("workspace_id") or "未知")
    pane_id = str(pane.get("pane_id") or "未知")
    tree = (workspace or {}).get("worktree")
    checkout = tree.get("checkout_path") if isinstance(tree, dict) else None
    checkout_text = checkout if isinstance(checkout, str) and checkout else "无"
    return (
        f"非专属工作区 {ws_id}（pane {pane_id} cwd={hit_path}；"
        f"checkout_path={checkout_text}），占用未知，保守跳过"
    )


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
    workspace, match, source = workspace_for_path(path, workspaces, panes)
    if match == "ambiguous":
        row["skip_reason"] = _ambiguous_reason(workspace, source)
        return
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
    path = root / ".crew/orchestration.json"
    if not path.is_file():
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
    error = close_workspace(str(ws_id))
    if error is not None:
        row["error"] = error
        warnings.append(f"关闭工作区 {ws_id} 失败，保留 {row['path']}：{error}")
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
