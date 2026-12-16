"""init apply 写入管线（dry-run 计划、写入、manifest、日志）。"""

from __future__ import annotations

import fnmatch
import json
import os
import sys
from pathlib import Path

from ...core import util as crew_util
from ...core.paths import ensure_runtime_ignored
from .backup import (
    _backup_before_write,
    _crew_dir,
    acquire_owner,
    append_install_log,
    create_backup,
    guard_absent_hint,
    init_lock,
    load_config,
    prepare_config,
    read_manifest,
    release_owner,
)
from .common import (
    CONFIG_REL,
    DEFAULT_TOPOLOGY_REL,
    FINDINGS_SKELETON,
    LEGACY_CONFIG_REL,
    MANIFEST_REL,
    ORCHESTRATION_REL,
    PENDING_REL,
    PORTFOLIO_PLAN_TEMPLATE,
    PROGRESS_SKELETON,
    ROLE_ORDER,
    SCRIPT_MANIFEST,
    InitError,
    InitLocked,
    Item,
    Report,
    agents_sync_text,
    apply_template,
    atomic_write_text,
    config_hash,
    marker_scan,
    orchestration_text,
    read_text_raw,
    render_context,
    sha256_file_raw,
    sha256_text,
    utc_now,
)
from .roles import (
    agents_ref_hint,
    detect,
    migrate_legacy_config,
    migrate_legacy_roles,
    render_agents_section,
    role_stub_content,
    role_stub_path,
    script_source,
    script_source_mismatches,
)


def sha256_text_file_matches(path: Path, stored: str | None) -> bool:
    if not stored:
        return False
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return False
    return sha256_text(text) == str(stored).removeprefix("sha256:")


# ---------------------------------------------------------------------------
# --only-failed 记录
# ---------------------------------------------------------------------------

def init_report_path(root: Path) -> Path:
    try:
        return _crew_dir(root) / "init-report.json"
    except InitError:
        return root / ".planning" / ".agent-crew-init.json"


def read_init_report(root: Path) -> list[str] | None:
    path = init_report_path(root)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InitError(f"上次 init 记录损坏：{exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("failed"), list):
        raise InitError(f"上次 init 记录损坏：{path}")
    return [entry if isinstance(entry, str) else entry.get("path")
            for entry in data["failed"]
            if isinstance(entry, str) or isinstance(entry, dict)]


def write_init_report(root: Path, failed: list[Item]) -> None:
    path = init_report_path(root)
    payload = [{"path": item.target.as_posix(), "status": item.status, "note": item.note}
               for item in failed]
    if not payload:
        if path.exists():
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps({"version": 1, "updatedAt": utc_now(),
                                        "failed": payload}, ensure_ascii=False, indent=2) + "\n")
def _portfolio_rel(root: Path, cfg: dict) -> Path:
    configured = Path(str(cfg.get("portfolioDir") or ".planning/portfolio"))
    pattern = str(cfg.get("portfolioMatch") or "*portfolio*")
    planning = root / ".planning"
    if planning.is_dir():
        matches = sorted(p for p in planning.iterdir()
                         if p.is_dir() and fnmatch.fnmatch(p.name, pattern))
        if matches and configured not in [p.relative_to(root) for p in matches]:
            return matches[0].relative_to(root)
    return configured


def _generate_skeletons(root: Path, templates: Path, cfg: dict, ctx: dict) -> dict[Path, str]:
    products: dict[Path, str] = {}
    portfolio = _portfolio_rel(root, cfg)
    plan_tpl = templates / PORTFOLIO_PLAN_TEMPLATE
    if plan_tpl.exists():
        products[portfolio / "task_plan.md"] = apply_template(
            plan_tpl.read_text(encoding="utf-8"), ctx)
    products[portfolio / "findings.md"] = FINDINGS_SKELETON
    products[portfolio / "progress.md"] = PROGRESS_SKELETON
    feedback_tpl = templates / "project" / "portfolio-feedback.md"
    if feedback_tpl.exists():
        products[portfolio / "feedback.md"] = feedback_tpl.read_text(encoding="utf-8")
    process_index_tpl = templates / "project" / "process-index.md"
    if process_index_tpl.exists():
        products[portfolio / "process-index.md"] = apply_template(
            process_index_tpl.read_text(encoding="utf-8"), ctx)
    context_tpl = templates / "CONTEXT-骨架.md"
    if context_tpl.exists():
        products[Path("CONTEXT.md")] = apply_template(
            context_tpl.read_text(encoding="utf-8"), ctx)
    topology_rel = Path(str((cfg.get("hooks") or {}).get("paths", {}).get("topology")
                            or DEFAULT_TOPOLOGY_REL))
    topology_tpl = templates / "project" / "topology.md"
    if topology_tpl.exists():
        # 红线与授权唯一落点是独立编排文件；topology 只留指针，避免跨文档重复句
        topology_ctx = dict(ctx)
        topology_ctx["red_lines"] = (
            "项目红线与授权以 `docs/crew/AGENTS-orchestration.md` 为准（唯一落点）。")
        products[topology_rel] = apply_template(
            topology_tpl.read_text(encoding="utf-8"), topology_ctx)
    playbooks_readme = templates / "project" / "playbooks-README.md"
    if playbooks_readme.exists():
        products[Path(".planning/playbooks/README.md")] = apply_template(
            playbooks_readme.read_text(encoding="utf-8"), ctx)
    project_ext_rel = Path(str((cfg.get("hooks") or {}).get("paths", {}).get("projectExt")
                              or "docs/crew/project-ext"))
    project_ext_tpl = templates / "project" / "project-ext.md"
    if project_ext_tpl.exists():
        products[project_ext_rel / "project-ext.md"] = apply_template(
            project_ext_tpl.read_text(encoding="utf-8"), ctx)
    return products


def run_apply(root: Path, source_dir: Path, templates: Path, skill_version: str,  # noqa: PLR0913
              force: bool, only: set[Path] | None, dry_run: bool) -> int:
    owner = None if dry_run else acquire_owner(root)
    if not dry_run and owner is None:
        try:
            append_install_log(root, {
                "ts": utc_now(), "action": "init", "result": "locked",
                "operator": os.environ.get("USER") or "unknown",
                "skillVersion": skill_version, "root": str(root),
            })
        except OSError:
            pass
        print("错误：另一个 init/upgrade 正在运行（locked）", file=sys.stderr)
        return 2
    try:
        return _run_apply_locked(root, source_dir, templates, skill_version, force,
                                 only, dry_run)
    finally:
        release_owner(owner)


def _prepare_apply(root: Path, source_dir: Path, templates: Path,  # noqa: C901, PLR0913
                   skill_version: str, force: bool, dry_run: bool,
                   report: Report) -> tuple[dict | None, int]:
    try:
        cfg, existing = load_config(root, templates)
        cfg = prepare_config(root, cfg, existing, skill_version, source_dir=source_dir)
    except InitError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return None, 1
    ctx = render_context(cfg, root)
    # 预检 AGENTS 标记
    agents_path = root / "AGENTS.md"
    current_agents = read_text_raw(agents_path) if agents_path.is_file() else None
    scan = marker_scan(current_agents) if current_agents is not None else {
        "state": "missing", "body": "", "errors": []
    }
    if scan["state"] == "invalid":
        print("错误：AGENTS.md 标记非法，fail closed（零写入）：" + "；".join(scan["errors"])
              + "；单条修复：python3 scripts/init.py --repair-agents", file=sys.stderr)
        return None, 1
    try:
        section = render_agents_section(templates, ctx)
    except InitError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return None, 1
    rendered_body = marker_scan(section)["body"]
    # --force 拒绝项目自有漂移（AGENTS 块 / 项目角色）
    manifest_before = read_manifest(root)
    # T33 假绿防护：旧脚本 + 新技能源时拒绝把 manifest 打成新版本（写入前判定）
    source_mismatches = script_source_mismatches(root, source_dir)
    if manifest_before is not None:
        manifest_version = str(manifest_before.get("skillVersion") or "")
        if source_mismatches and manifest_version != skill_version:
            message = (
                "受管脚本与安装源不一致"
                f"（{len(source_mismatches)} 项，如 {'、'.join(source_mismatches[:3])}）；"
                f"manifest 版本 {manifest_version}→{skill_version}。"
                "请先运行 python3 scripts/upgrade.py --apply --confirm，再重跑 init"
            )
            if dry_run:
                report.warnings.append(message)
            else:
                print(f"错误：{message}。本次零写入。", file=sys.stderr)
                return None, 1
        elif source_mismatches:
            report.warnings.append(
                "受管脚本与安装源存在本地差异"
                f"（{len(source_mismatches)} 项，如 {'、'.join(source_mismatches[:3])}）；"
                "请确认是否需要 upgrade 对齐")
    known_stubs = {
        str(stub.get("path")): str(stub.get("sha256") or "").removeprefix("sha256:")
        for stub in (manifest_before or {}).get("roleStubs", [])
        if isinstance(stub, dict)
    }
    if force:
        for role in ROLE_ORDER:
            rel = role_stub_path("", role)
            path = root / rel
            if path.is_file() and known_stubs.get(rel.as_posix()) \
                    and sha256_file_raw(path) != known_stubs[rel.as_posix()]:
                print(f"错误：--force 不覆盖项目角色文件：{rel.as_posix()}（项目自有）",
                      file=sys.stderr)
                return None, 1
    return {
        "cfg": cfg,
        "ctx": ctx,
        "agents_path": agents_path,
        "scan": scan,
        "section": section,
        "rendered_body": rendered_body,
        "agents_new_text": agents_sync_text(current_agents, scan),
        "orchestration_text": orchestration_text(section),
        "legacy_block": scan["state"] == "ok",
        "manifest_before": manifest_before,
        "known_stubs": known_stubs,
    }, 0


def _plan_write(root: Path, actions: list, rel: Path, content: str, note: str,  # noqa: PLR0913
                force: bool, only: set[Path] | None) -> None:
    if only is not None and rel not in only:
        return
    target = root / rel
    if target.exists():
        try:
            same = target.read_text(encoding="utf-8") == content
        except OSError:
            same = False
        if same:
            actions.append((rel, "跳过", note, None))
        elif rel.suffix in {".py", ".sh"}:
            actions.append((rel, "覆盖" if force else "冲突", note, content))
        else:
            actions.append((rel, "跳过", note + "（已存在，不重建）", None))
    else:
        actions.append((rel, "新建", note, content))


def _plan_scripts_and_roles(root: Path, source_dir: Path, actions: list,  # noqa: PLR0913
                            force: bool, only: set[Path] | None,
                            report: Report) -> None:
    for name in SCRIPT_MANIFEST:
        src = script_source(name, source_dir)
        if not src.exists():
            report.warnings.append(f"技能脚本缺失：scripts/{name}")
            continue
        _plan_write(root, actions, Path("scripts") / name,
                    src.read_text(encoding="utf-8"), f"脚本 {name}", force, only)
    for role in ROLE_ORDER:
        rel = role_stub_path("", role)
        if only is not None and rel not in only:
            continue
        target = root / rel
        if target.exists():
            actions.append((rel, "跳过", "项目角色（已存在，永不覆盖）", None))
        else:
            actions.append((rel, "新建", f"项目角色 [{role}]（.crew/agents 单份）",
                            role_stub_content("", role)))


def _plan_config_and_skeletons(root: Path, templates: Path, actions: list,  # noqa: PLR0913
                               cfg: dict, ctx: dict, only: set[Path] | None) -> None:
    config_text = json.dumps(cfg, ensure_ascii=False, indent=2) + "\n"
    config_path = root / CONFIG_REL
    if not config_path.exists() and (root / LEGACY_CONFIG_REL).is_file():
        config_path = root / LEGACY_CONFIG_REL
    if config_path.exists():
        try:
            same = config_path.read_text(encoding="utf-8") == config_text
        except OSError:
            same = False
        actions.append((CONFIG_REL, "跳过" if same else "新建",
                        "配置（保留用户值；更新 skillVersion/补齐新键）" if not same else "配置",
                        None if same else config_text))
    else:
        actions.append((CONFIG_REL, "新建", "配置", config_text))
    for rel, content in _generate_skeletons(root, templates, cfg, ctx).items():
        if only is not None and rel not in only:
            continue
        target = root / rel
        actions.append((rel, "跳过" if target.exists() else "新建",
                        "骨架（已存在不重建）" if target.exists() else "骨架",
                        None if target.exists() else content))


def _plan_orchestration_actions(actions: list, root: Path, state: dict,
                                only: set[Path] | None) -> None:
    """T189：正文写独立编排文件；AGENTS.md 只维护一行引用。"""
    if only is None or ORCHESTRATION_REL in only:
        target = root / ORCHESTRATION_REL
        content = state["orchestration_text"]
        if target.is_file():
            try:
                same = target.read_text(encoding="utf-8") == content
            except OSError:
                same = False
            actions.append((ORCHESTRATION_REL, "跳过" if same else "覆盖",
                            "受管编排文件一致" if same else "受管编排文件（刷新正文）",
                            None if same else content))
        else:
            actions.append((ORCHESTRATION_REL, "新建", "受管编排文件", content))
    if only is not None and Path("AGENTS.md") not in only:
        return
    agents_path = root / "AGENTS.md"
    if not agents_path.is_file():
        actions.append((Path("AGENTS.md"), "新建", "AGENTS.md（骨架+编排引用）",
                        state["agents_new_text"]))
        return
    current = read_text_raw(agents_path)
    if current == state["agents_new_text"]:
        actions.append((Path("AGENTS.md"), "跳过", "AGENTS 编排引用已就绪", None))
        return
    note = ("AGENTS.md 迁移旧受管块为引用行" if state["legacy_block"]
            else "AGENTS.md 追加编排引用行")
    actions.append((Path("AGENTS.md"), "覆盖", note, state["agents_new_text"]))


def _build_apply_actions(root: Path, source_dir: Path, templates: Path,  # noqa: PLR0913
                         state: dict, force: bool, only: set[Path] | None,
                         report: Report) -> tuple[list, bool]:
    cfg = state["cfg"]
    ctx = state["ctx"]
    actions: list[tuple[Path, str, str, str | None]] = []
    _plan_scripts_and_roles(root, source_dir, actions, force, only, report)
    _plan_config_and_skeletons(root, templates, actions, cfg, ctx, only)
    _plan_orchestration_actions(actions, root, state, only)
    return actions, False


def _print_apply_dry_run(root: Path, skill_version: str, actions: list,
                         warnings: list[str]) -> None:
    print(f"=== agent-crew init --dry-run（{root}；技能版本 {skill_version}） ===")
    for rel, status, note, _content in actions:
        print(f"[{status}] {rel.as_posix()}" + (f"（{note}）" if note else ""))
    for warning in warnings:
        print(f"[警告] {warning}")
    print("dry-run：零写入。")


def _apply_write_actions(root: Path, actions: list, force: bool,
                         report: Report) -> str | None:
    files = [root / rel for rel, status, _note, _content in actions
             if status in {"新建", "覆盖"} and _content is not None
             and (root / rel).is_file()]
    backup_id = None
    if force and any(action[1] == "覆盖" for action in actions):
        backup_id = create_backup(root, "init-force", files)
    else:
        # 常规 init 写前备份（FB-063/A2）：配置类 + 被改写的 AGENTS/编排文件
        config_targets = [path for path in files
                          if path.name in ("orchestration.json", "manifest.json")
                          or path == root / "AGENTS.md"
                          or path == root / ORCHESTRATION_REL]
        if config_targets:
            backup_id = _backup_before_write(root, "init-write", config_targets)
    for rel, status, note, content in actions:
        target = root / rel
        if status == "新建" or status == "覆盖":
            if content is None:
                continue
            mode = (0o755 if rel.suffix == ".sh"
                    else 0o644 if rel == ORCHESTRATION_REL else None)
            atomic_write_text(target, content, mode=mode)
            report.add(Item(rel, status, note))
        elif status == "跳过":
            report.add(Item(rel, "跳过", note))
        else:
            report.add(Item(rel, "冲突", note))
    # T189：成功接入引用后清理旧 pending 文件（不再需要人工插入）
    try:
        (root / PENDING_REL).unlink(missing_ok=True)
    except OSError:
        pass
    # T120：安装后清理项目 scripts 副本内的 Python/测试缓存（只动副本目录）。
    crew_util.clean_cache_dirs(root / "scripts")
    return backup_id


def _scan_agents(agents_path: Path) -> dict:
    current_agents = read_text_raw(agents_path) if agents_path.is_file() else None
    return marker_scan(current_agents) if current_agents is not None else {
        "state": "missing", "body": "", "errors": []
    }


def _build_apply_manifest(root: Path, final_scan: dict, cfg_on_disk: dict,
                          source_dir: Path, skill_version: str) -> dict:
    entries: list[dict] = []
    for name in SCRIPT_MANIFEST:
        rel = Path("scripts") / name
        target = root / rel
        if target.is_file():
            entries.append({"kind": "file", "path": rel.as_posix(),
                            "sha256": sha256_text(target.read_text(encoding="utf-8"))})
    if final_scan["state"] == "ok":
        entries.append({
            "kind": "block", "path": ORCHESTRATION_REL.as_posix(),
            "marker": "agent-crew:orchestration",
            "blockSha256": sha256_text(final_scan["body"]),
            "renderVersion": skill_version,
        })
    role_stubs: list[dict] = []
    for role in ROLE_ORDER:
        rel = role_stub_path("", role)
        target = root / rel
        if target.is_file():
            role_stubs.append({"path": rel.as_posix(), "managed": False,
                               "sha256": sha256_file_raw(target)})
    composed_agents = []
    return {
        "manifestVersion": 1,
        "skillVersion": skill_version,
        "projectId": cfg_on_disk.get("projectId"),
        "configHash": config_hash(cfg_on_disk),
        "entries": entries,
        "roleStubs": role_stubs,
        "composedAgents": composed_agents,
    }


def _append_init_log(root: Path, cfg_on_disk: dict, skill_version: str,  # noqa: PLR0913
                     backup_id: str | None, manifest: dict, pending: bool,
                     report: Report) -> None:
    result = "pending" if pending else ("conflict" if report.conflicts else "ok")
    append_install_log(root, {
        "ts": utc_now(),
        "action": "init",
        "operator": os.environ.get("USER") or "unknown",
        "projectId": cfg_on_disk.get("projectId"),
        "skillVersion": skill_version,
        "configHash": manifest["configHash"],
        "root": str(root),
        "backupId": backup_id,
        "files": [{"path": item.target.as_posix(), "status": item.status}
                  for item in report.items],
        "conflicts": [item.target.as_posix() for item in report.conflicts],
        "result": result,
        "next": "",
    })


def _apply_with_lock(root: Path, actions: list,  # noqa: PLR0913
                     source_dir: Path, skill_version: str, force: bool,
                     pending: bool, report: Report) -> int:
    try:
        with init_lock(root):
            backup_id = _apply_write_actions(root, actions, force, report)
            migrate_legacy_config(root)
            migrate_legacy_roles(root)
            ensure_runtime_ignored(root)
            final_scan = _scan_agents(root / ORCHESTRATION_REL)
            cfg_on_disk = json.loads((root / CONFIG_REL).read_text(encoding="utf-8"))
            manifest = _build_apply_manifest(root, final_scan, cfg_on_disk,
                                             source_dir, skill_version)
            atomic_write_text(root / MANIFEST_REL,
                              json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
            _append_init_log(root, cfg_on_disk, skill_version, backup_id,
                             manifest, pending, report)
            write_init_report(root, report.conflicts)
    except InitLocked:
        try:
            append_install_log(root, {
                "ts": utc_now(), "action": "init", "result": "locked",
                "operator": os.environ.get("USER") or "unknown",
                "skillVersion": skill_version, "root": str(root),
            })
        except OSError:
            pass
        print("错误：另一个 init/upgrade 正在运行（locked）", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"错误：init 写前备份失败，中止写入：{exc}", file=sys.stderr)
        return 1
    except InitError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    return 0


def _print_apply_summary(root: Path, skill_version: str, report: Report,
                         pending: bool) -> None:
    print(f"\n=== agent-crew init 核对清单（{root}；技能版本 {skill_version}） ===")
    for item in report.items:
        print(f"[{item.status}] {item.target.as_posix()}"
              + (f"（{item.note}）" if item.note else ""))
    for warning in report.warnings:
        print(f"[警告] {warning}")
    if report.conflicts:
        print("\n冲突清单（默认不覆盖）：")
        for item in report.conflicts:
            print(f"  - {item.target.as_posix()}（{item.note}）")
    hint = guard_absent_hint(root)
    if hint:
        print(hint)
    if pending:
        print(f"\n{agents_ref_hint()}")


def _run_apply_locked(root: Path, source_dir: Path, templates: Path, skill_version: str,  # noqa: PLR0913
                      force: bool, only: set[Path] | None, dry_run: bool) -> int:
    report = Report()
    detect(root, report)
    state, code = _prepare_apply(root, source_dir, templates, skill_version,
                                 force, dry_run, report)
    if state is None:
        return code
    actions, pending = _build_apply_actions(
        root, source_dir, templates, state, force, only, report)
    if dry_run:
        _print_apply_dry_run(root, skill_version, actions, report.warnings)
        return 0
    code = _apply_with_lock(root, actions, source_dir,
                            skill_version, force, pending, report)
    if code:
        return code
    _print_apply_summary(root, skill_version, report, pending)
    return 2 if (pending or report.conflicts) else 0

