"""worktree create 唯一入口与 worktree sidecar 登记/占用释放桥接。"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from ..core.paths import crew_dir
from .base import DispatchError, append_log, load_json, print_json, utc_now
from .herdr import run_herdr, sender_agent_name


def _worktree_watch():
    """复用 worktree sidecar 读写（与 --status/--cleanup 同一语义；包内唯一实现）。"""
    from ..core import worktree_common
    return worktree_common



def _crew_ticket():
    """占用释放原语（T122；包内唯一实现，替代按路径加载 crew-ticket.py）。"""
    from ..core import occupancy
    return occupancy



def release_occupancy_owners(root: Path, owners) -> dict[str, list[str]]:
    """按 owner 释放占用（T122）：close/reaper/pane-audit 关闭工位后调用。

    单 owner 失败只告警不阻断关闭；返回 {owner: [被释放键]}（无释放为空 dict）。
    """
    names = sorted({str(owner).strip() for owner in owners if str(owner).strip()})
    if not names:
        return {}
    try:
        module = _crew_ticket()
        crew_path = crew_dir(root)
    except Exception as exc:  # noqa: BLE001 - 回收失败不得阻断关闭主流程
        print(f"dispatch: 警告：占用回收模块不可用：{exc}", file=sys.stderr)
        return {}
    released: dict[str, list[str]] = {}
    for name in names:
        try:
            keys = module.release_owner(crew_path, name)
        except Exception as exc:  # noqa: BLE001 - 单 owner 失败不中断其余
            print(f"dispatch: 警告：释放 {name} 的占用失败：{exc}", file=sys.stderr)
            continue
        if keys:
            released[name] = keys
    return released



def git_at(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args],  # noqa: S603, S607
                          capture_output=True, text=True, check=False)



def worktree_is_linked(root: Path, ww) -> bool:
    """当前 root 是否为 linked worktree（主 worktree = worktree list 首项）。"""
    top = git_at(root, "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        raise DispatchError(f"不在 git 工作树内：{root}")
    items = ww.parse_worktrees(root)
    main = items[0].get("worktree") if items else None
    if not main:
        return False
    return Path(main).resolve() != Path(top.stdout.strip()).resolve()



def worktree_toplevel(root: Path) -> Path:
    proc = git_at(root, "rev-parse", "--show-toplevel")
    if proc.returncode != 0 or not proc.stdout.strip():
        raise DispatchError(f"不在 git 工作树内：{root}")
    return Path(proc.stdout.strip()).resolve()



def worktree_remote(root: Path) -> str:
    """当前仓的 identity remote：优先 origin，否则唯一 remote；无 remote 返回空串。"""
    names = git_at(root, "remote").stdout.split()
    if not names:
        return ""
    name = "origin" if "origin" in names else names[0]
    proc = git_at(root, "remote", "get-url", name)
    return proc.stdout.strip() if proc.returncode == 0 else ""



def _worktree_config(root: Path) -> dict:
    """配置 `worktree` 节；缺失/非对象返回空 dict，读取失败按派单错误。"""
    config_path = root / ".crew/orchestration.json"
    if not config_path.is_file() and (root / ".planning/orchestration.json").is_file():
        config_path = root / ".planning/orchestration.json"
    if not config_path.is_file():
        return {}
    try:
        config = load_json(config_path)
    except (OSError, ValueError) as exc:
        raise DispatchError(f"配置读取失败：{config_path}：{exc}") from exc
    section = config.get("worktree") if isinstance(config, dict) else None
    return section if isinstance(section, dict) else {}



def _worktree_identity(args: argparse.Namespace, root: Path) -> dict:
    """建树前仓库身份硬校验（T93）：期望值优先 CLI，其次配置，不符即拒。"""
    config = _worktree_config(root)
    top = worktree_toplevel(root)
    expected_toplevel = str(
        args.expect_toplevel or config.get("expectedToplevel") or "").strip()
    if expected_toplevel:
        expected_path = Path(expected_toplevel).expanduser().resolve()
        if expected_path != top:
            raise DispatchError(
                f"拒绝建树：仓库根不符：实际 {top}，期望 {expected_path}")
    remote = worktree_remote(root)
    expected_remote = str(
        args.expect_remote or config.get("expectedRemote") or "").strip()
    if expected_remote and remote != expected_remote:
        raise DispatchError(
            f"拒绝建树：remote 不符：实际 {remote or '（无）'}，期望 {expected_remote}")
    return {"toplevel": str(top), "remote": remote}



def _worktree_base_commit(root: Path, base: str) -> str:
    """记录基线完整 commit sha；取不到即拒（WT2）。"""
    proc = git_at(root, "rev-parse", "--verify", f"{base}^{{commit}}")
    sha = proc.stdout.strip()
    if proc.returncode != 0 or not sha:
        raise DispatchError(f"拒绝建树：base commit 解析失败：{base}")
    return sha



def mounted_worktree_branches(root: Path, ww) -> dict[str, str]:
    mounted: dict[str, str] = {}
    for item in ww.parse_worktrees(root):
        name = ww.branch_name(item)
        if name != "(detached)":
            mounted[name] = item.get("worktree", "")
    return mounted



def herdr_worktrees_directory() -> Path:
    """herdr worktrees.directory：`[worktrees] directory`；缺省 ~/.herdr/worktrees。"""
    directory = "~/.herdr/worktrees"
    config_dir = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    try:
        lines = (config_dir / "herdr/config.toml").read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    section = ""
    for raw in lines:
        line = raw.split("#", 1)[0].strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip()
            continue
        key, sep, value = line.partition("=")
        if section == "worktrees" and sep and key.strip() == "directory":
            value = value.strip().strip('"').strip("'")
            if value:
                directory = value
    return Path(directory).expanduser()



def branch_path_slug(branch: str) -> str:
    """与 herdr src/worktree.rs `branch_to_path_slug` 同规则。"""
    slug: list[str] = []
    last_was_dash = False
    for char in branch:
        if char.isascii() and char.isalnum():
            slug.append(char.lower())
            last_was_dash = False
        elif not last_was_dash:
            slug.append("-")
            last_was_dash = True
    trimmed = "".join(slug).strip("-")
    return trimmed or "worktree"



def default_worktree_path(root: Path, branch: str) -> Path:
    """herdr 无 --path 时的默认落点：<worktrees.directory>/<repo>/<branch-slug>。"""
    top = git_at(root, "rev-parse", "--show-toplevel").stdout.strip()
    repo_name = Path(top).name if top else root.name
    return herdr_worktrees_directory() / repo_name / branch_path_slug(branch)



def resolve_worktree_base(root: Path, explicit: str | None,
                         config: dict | None = None) -> tuple[str, str]:
    """base 三级解析：--base > 配置 worktree.baseBranch > symbolic-ref。"""
    if explicit and explicit.strip():
        base, source = explicit.strip(), "flag"
    else:
        base, source = "", ""
        section = _worktree_config(root) if config is None else config
        configured = section.get("baseBranch") if isinstance(section, dict) else None
        if isinstance(configured, str) and configured.strip():
            base, source = configured.strip(), "config"
        if not base:
            proc = git_at(root, "symbolic-ref", "--short", "HEAD")
            base = proc.stdout.strip()
            if proc.returncode != 0 or not base:
                raise DispatchError(
                    "无法解析 base：当前仓库处于 detached HEAD，且未指定 --base "
                    "或配置 worktree.baseBranch")
            source = "symbolic-ref"
    verify = git_at(root, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}")
    if verify.returncode != 0:
        raise DispatchError(f"base ref 不存在：{base}（来源 {source}）")
    return base, source



def register_worktree(root: Path, entry: dict) -> tuple[str | None, list[str]]:
    """写登记 sidecar；失败只告警（worktree 已创建，不回滚）。"""
    ww = _worktree_watch()
    try:
        path = ww.sidecar_path(root)
        data, _ = ww.load_sidecar(path)
        key = ww.repo_key_of(root)
        refused = ww.cross_repo_error(data, key)
        if refused:
            return None, [refused]
        data.setdefault("repo_key", key)
        ww.prune_sidecar_entries(root, data)  # T110：登记前清理悬空条目
        entries = [item for item in ww.sidecar_entries(data)
                   if item.get("path") != entry["path"]]
        entries.append(entry)
        data["worktrees"] = entries
        ww.save_sidecar(path, data)
        return str(path), []
    except Exception as exc:  # noqa: BLE001 - 登记失败不得回滚已建 worktree
        return None, [f"登记 sidecar 写入失败：{exc}"]



def cmd_worktree(args: argparse.Namespace, root: Path) -> int:
    """worktree create：校验 → herdr worktree create → 成功才写登记 sidecar。"""
    if args.worktree_command != "create":
        raise DispatchError(f"未知 worktree 子命令：{args.worktree_command}")
    ww = _worktree_watch()
    identity = _worktree_identity(args, root)
    target, base, base_source = _worktree_validate(args, root, ww)
    base_commit = _worktree_base_commit(root, base)
    path, workspace_id, pane_id = _worktree_create(args, root, target, base)
    entry, sidecar, warnings = _worktree_register(
        root, args, path, workspace_id, pane_id, base, base_source,
        base_commit, identity)
    _worktree_report(args, path, base, base_source, base_commit, identity,
                     workspace_id, pane_id, entry, sidecar, warnings)
    return 0



def _worktree_validate(args: argparse.Namespace, root: Path, ww):
    if worktree_is_linked(root, ww):
        raise DispatchError(
            "拒绝建树：当前根是 linked worktree；只在主仓根创建 worktree（WT1）")
    mounted = mounted_worktree_branches(root, ww)
    if args.branch in mounted:
        raise DispatchError(
            f"拒绝建树：分支 {args.branch} 已挂载于 {mounted[args.branch] or '其它 worktree'}")
    target = (Path(args.path).expanduser().resolve() if args.path
              else default_worktree_path(root, args.branch))
    if target.exists():
        raise DispatchError(f"拒绝建树：目标路径已存在：{target}")
    config = _worktree_config(root)
    base, base_source = resolve_worktree_base(root, args.base, config)
    expected_base = str(
        getattr(args, "expect_base", None) or config.get("expectedBase") or "").strip()
    if expected_base:
        base_commit = _worktree_base_commit(root, base)
        expected_commit = _worktree_base_commit(root, expected_base)
        if base_commit != expected_commit:
            raise DispatchError(
                f"拒绝建树：base {base}（{base_commit[:12]}）与预期主分支 "
                f"{expected_base}（{expected_commit[:12]}）不一致"
                f"（来源 {base_source}；显式 --base 也须与预期主分支同 commit）")
    return target, base, base_source



def _worktree_create(args: argparse.Namespace, root: Path, target: Path,
                     base: str):
    argv = ["herdr", "worktree", "create", "--cwd", str(root),
            "--branch", args.branch, "--base", base]
    if args.path:
        argv.extend(["--path", str(target)])
    if args.label:
        argv.extend(["--label", args.label])
    output = run_herdr(argv)
    try:
        payload = json.loads(output)
    except ValueError as exc:
        raise DispatchError(
            f"herdr worktree create 输出非 JSON：{output.strip()!r}", 3) from exc
    result = payload.get("result") if isinstance(payload, dict) else None
    if not isinstance(result, dict) or result.get("type") != "worktree_created":
        raise DispatchError(
            f"herdr worktree create 未返回 worktree_created：{output.strip()!r}", 3)
    worktree = result.get("worktree")
    worktree = worktree if isinstance(worktree, dict) else {}
    workspace = result.get("workspace")
    workspace = workspace if isinstance(workspace, dict) else {}
    pane = result.get("root_pane")
    pane = pane if isinstance(pane, dict) else {}
    path = str(worktree.get("path") or "")
    if not path:
        raise DispatchError(
            f"herdr worktree create 未返回 worktree.path：{output.strip()!r}", 3)
    workspace_id = str(workspace.get("workspace_id") or "")
    pane_id = str(pane.get("pane_id") or "")
    return path, workspace_id, pane_id



def _worktree_register(root: Path, args: argparse.Namespace, path: str,  # noqa: PLR0913
                       workspace_id: str, pane_id: str, base: str,
                       base_source: str, base_commit: str, identity: dict):
    entry = {
        "path": path,
        "branch": args.branch,
        "stream": args.stream,
        "base": base,
        "base_commit": base_commit,
        "remote": identity["remote"],
        "toplevel": identity["toplevel"],
        "owner": (args.owner or sender_agent_name()),
        "workspace": workspace_id,
        "pane": pane_id,
        "created_at": utc_now(),
    }
    sidecar, warnings = register_worktree(root, entry)
    try:
        append_log(root, {
            "ts": utc_now(), "action": "worktree", "op": "create",
            "stream": args.stream, "branch": args.branch, "base": base,
            "baseSource": base_source, "baseCommit": base_commit,
            "remote": identity["remote"], "toplevel": identity["toplevel"],
            "path": path, "workspace": workspace_id, "pane": pane_id,
            "owner": entry["owner"], "result": "ok" if sidecar else "partial",
        })
    except OSError as exc:
        warnings.append(f"agent-log 写入失败：{exc}")
    return entry, sidecar, warnings



def _worktree_report(args: argparse.Namespace, path: str, base: str,  # noqa: PLR0913
                     base_source: str, base_commit: str, identity: dict,
                     workspace_id: str, pane_id: str, entry: dict, sidecar,
                     warnings: list[str]) -> None:
    for warning in warnings:
        print(f"dispatch: warning: {warning}", file=sys.stderr)
    report = {
        "ok": True, "path": path, "branch": args.branch, "base": base,
        "baseSource": base_source, "baseCommit": base_commit,
        "remote": identity["remote"], "toplevel": identity["toplevel"],
        "stream": args.stream, "owner": entry["owner"],
        "workspace": workspace_id, "pane": pane_id,
        "sidecar": sidecar, "warnings": warnings,
    }
    if args.json:
        print_json(report)
    else:
        print(f"worktree 已创建：{path}（分支 {args.branch}，base {base}"
              f"（{base_source}）@{base_commit[:12]}，workspace {workspace_id or '-'}，"
              f"pane {pane_id or '-'}）")
