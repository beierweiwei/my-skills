"""init --check 与 --refresh-block 校验/刷新。"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from ...core import paths as crew_paths
from .backup import (
    _backup_before_write,
    append_install_log,
    guard_absent_hint,
    init_lock,
    load_config,
    prepare_config,
    read_manifest,
)
from .common import (
    CONFIG_REL,
    LEGACY_CONFIG_REL,
    MANIFEST_REL,
    ORCHESTRATION_REL,
    InitError,
    InitLocked,
    agents_sync_text,
    atomic_write_text,
    config_hash,
    existing_config_path,
    has_agents_ref,
    is_inside,
    linked_worktree_root,
    marker_scan,
    orchestration_text,
    read_text_raw,
    render_context,
    resolve_source,
    sha256_bytes,
    sha256_file_raw,
    sha256_text,
    utc_now,
)
from .roles import (
    agents_ref_hint,
    composed_agent_text,
    forbidden_copies,
    legacy_role_files,
    render_agents_section,
    rendered_agents_block_body,
)
from .write import sha256_text_file_matches


def _refresh_block_hash_only(root: Path, manifest: dict, actual_hash: str,
                            skill_version: str) -> int:
    try:
        with init_lock(root):
            backup_id = _backup_before_write(root, "refresh-block",
                                             [root / MANIFEST_REL])
            manifest["configHash"] = actual_hash
            atomic_write_text(root / MANIFEST_REL,
                              json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        append_install_log(root, {
            "ts": utc_now(),
            "action": "refresh-block",
            "operator": os.environ.get("USER") or "unknown",
            "projectId": manifest.get("projectId"),
            "skillVersion": skill_version,
            "configHash": actual_hash,
            "backupId": backup_id,
            "root": str(root),
            "result": "ok",
            "files": [],
            "conflicts": [],
            "next": "",
        })
    except InitLocked:
        print("refresh-block: 另一个 init/upgrade 正在运行（locked）", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"refresh-block: 写前备份失败，中止写入：{exc}", file=sys.stderr)
        return 1
    print("refresh-block: 编排文件与引用已是最新；已重算 manifest configHash")
    return 0


def _refresh_block_write(root: Path, manifest: dict, section: str,
                         skill_version: str) -> int:
    orchestration = orchestration_text(section)
    agents_path = root / "AGENTS.md"
    try:
        with init_lock(root):
            current = read_text_raw(agents_path)
            scan = marker_scan(current)
            if scan["state"] == "invalid":
                print("refresh-block: 锁内复检 AGENTS 标记失败", file=sys.stderr)
                return 1
            backup_id = _backup_before_write(
                root, "refresh-block",
                [root / MANIFEST_REL, root / ORCHESTRATION_REL, agents_path])
            atomic_write_text(root / ORCHESTRATION_REL, orchestration, mode=0o644)
            new_agents = agents_sync_text(current, scan)
            if new_agents != current:
                atomic_write_text(agents_path, new_agents)
            body = marker_scan(orchestration)["body"]
            config_on_disk = json.loads(existing_config_path(root).read_text(encoding="utf-8"))
            entries = [entry for entry in manifest.get("entries", [])
                       if isinstance(entry, dict)]
            entries = [entry for entry in entries
                       if not (entry.get("kind") == "block"
                               and entry.get("path") == "AGENTS.md")]
            block_entries = [entry for entry in entries if entry.get("kind") == "block"]
            payload = {
                "kind": "block", "path": ORCHESTRATION_REL.as_posix(),
                "marker": "agent-crew:orchestration",
                "blockSha256": sha256_text(body),
                "renderVersion": skill_version,
            }
            if block_entries:
                block_entries[0].update(payload)
            else:
                entries.append(payload)
            manifest["entries"] = entries
            manifest["configHash"] = config_hash(config_on_disk)
            manifest["skillVersion"] = skill_version
            atomic_write_text(root / MANIFEST_REL,
                              json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
            append_install_log(root, {
                "ts": utc_now(),
                "action": "refresh-block",
                "operator": os.environ.get("USER") or "unknown",
                "projectId": manifest.get("projectId"),
                "skillVersion": skill_version,
                "configHash": manifest["configHash"],
                "backupId": backup_id,
                "root": str(root),
                "result": "ok",
                "files": [{
                    "path": ORCHESTRATION_REL.as_posix(), "kind": "block",
                    "status": "refreshed",
                    "beforeSha": sha256_text(scan["body"]) if scan["body"] else "",
                    "afterSha": sha256_bytes(body.encode("utf-8")),
                }],
                "conflicts": [],
                "next": "",
            })
    except InitLocked:
        print("refresh-block: 另一个 init/upgrade 正在运行（locked）", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"refresh-block: 写前备份失败，中止写入：{exc}", file=sys.stderr)
        return 1
    print("refresh-block: 已重渲染独立编排文件并确保 AGENTS 引用行")
    return 0


def _render_refresh_section(root: Path, templates: Path,
                            skill_version: str) -> str:
    cfg, _ = load_config(root, templates)
    cfg = prepare_config(root, cfg, None, skill_version,
                         source_dir=resolve_source(root))
    return render_agents_section(templates, render_context(cfg, root))
def refresh_block(root: Path, templates: Path, skill_version: str, confirm: bool) -> int:  # noqa: C901
    agents_path = root / "AGENTS.md"
    if not agents_path.is_file():
        print("refresh-block: AGENTS.md 不存在；先跑 init", file=sys.stderr)
        return 2
    manifest = read_manifest(root)
    if manifest is None:
        print("refresh-block: 缺少 manifest；先跑 init", file=sys.stderr)
        return 1
    current = read_text_raw(agents_path)
    scan = marker_scan(current)
    if scan["state"] == "invalid":
        print("refresh-block: 标记非法，拒绝写入：" + "；".join(scan["errors"])
              + "；单条修复：python3 scripts/init.py --repair-agents", file=sys.stderr)
        return 1
    try:
        section = _render_refresh_section(root, templates, skill_version)
    except InitError as exc:
        print(f"refresh-block: {exc}", file=sys.stderr)
        return 1
    new_body = marker_scan(section)["body"]
    rendered = orchestration_text(section)
    orch_path = root / ORCHESTRATION_REL
    old_text = orch_path.read_text(encoding="utf-8") if orch_path.is_file() else ""
    old_scan = marker_scan(old_text) if old_text else {"state": "missing", "body": ""}
    if old_scan["state"] == "invalid":
        print("refresh-block: 编排文件标记非法，拒绝写入："
              + "；".join(old_scan["errors"]), file=sys.stderr)
        return 1
    needs_ref = not has_agents_ref(current)
    needs_migrate = scan["state"] == "ok"
    file_changed = old_text != rendered
    if not (file_changed or needs_ref or needs_migrate):
        # 未变仍重算 manifest configHash（FB-048）
        config_on_disk = json.loads(existing_config_path(root).read_text(encoding="utf-8"))
        actual_hash = config_hash(config_on_disk)
        if manifest.get("configHash") == actual_hash:
            print("refresh-block: 编排文件与引用已是最新，无需重渲染")
            return 0
        return _refresh_block_hash_only(root, manifest, actual_hash, skill_version)
    if not confirm:
        print("refresh-block: 检测到编排文件/引用变化（未写入）。"
              "确认后重跑 --refresh-block --confirm。")
        if old_scan["state"] == "ok":
            import difflib
            diff = difflib.unified_diff(
                old_scan["body"].splitlines(), new_body.splitlines(),
                fromfile=f"{ORCHESTRATION_REL.as_posix()}#current",
                tofile=f"{ORCHESTRATION_REL.as_posix()}#rendered", lineterm="",
            )
            for line in list(diff)[:80]:
                print(line)
        return 2
    return _refresh_block_write(root, manifest, section, skill_version)

def _check_manifest_entries(root: Path, manifest: dict,  # noqa: C901
                            expected_block_body: str | None) -> dict:
    problems: list[str] = []
    stale: list[str] = []
    ok = 0
    template_drift = False
    pending_state = False

    def check_file_entry(entry: dict) -> None:
        nonlocal ok
        rel = str(entry.get("path") or "")
        path = root / rel
        if not path.is_file():
            problems.append(f"缺失 {rel}")
            return
        if sha256_text_file_matches(path, entry.get("sha256")):
            ok += 1
        else:
            stale.append(rel)

    entries = manifest.get("entries")
    if not isinstance(entries, list):
        problems.append("manifest entries 非法")
        entries = []
    for entry in entries:
        if not isinstance(entry, dict):
            problems.append("manifest entry 非对象")
            continue
        if entry.get("kind") == "file":
            check_file_entry(entry)
        elif entry.get("kind") == "block":
            rel = str(entry.get("path") or "AGENTS.md")
            path = root / rel
            text = path.read_text(encoding="utf-8") if path.is_file() else ""
            scan = marker_scan(text) if text else {"state": "pending", "body": ""}
            if scan["state"] == "pending":
                pending_state = True
            elif scan["state"] == "invalid":
                problems.append("AGENTS.md 标记非法：" + "；".join(scan["errors"]))
            elif sha256_text(scan["body"]) != str(
                    entry.get("blockSha256") or "").removeprefix("sha256:"):
                stale.append(f"{rel}#block")
            elif expected_block_body is not None and scan["body"] != expected_block_body:
                stale.append(f"{rel}#block(template-drift)")
                template_drift = True
            else:
                ok += 1
    return {"problems": problems, "stale": stale, "ok": ok,
            "template_drift": template_drift, "pending_state": pending_state}


def _check_agents_ref(root: Path) -> dict:
    """T189：只看 AGENTS.md 引用行 + 独立编排文件是否已接/合法。"""
    agents_path = root / "AGENTS.md"
    if not agents_path.is_file():
        return {"pending_state": True}
    text = read_text_raw(agents_path)
    scan = marker_scan(text)
    if scan["state"] == "invalid":
        return {"problems": ["AGENTS.md 标记非法：" + "；".join(scan["errors"])]}
    if not has_agents_ref(text):
        # 旧受管块兼容：仍在 AGENTS.md 时视为已接入；下次 init/upgrade 迁移
        if scan["state"] == "ok":
            return {}
        return {"pending_state": True}
    orch = root / ORCHESTRATION_REL
    if not orch.is_file():
        return {"pending_state": True}
    oscan = marker_scan(orch.read_text(encoding="utf-8"))
    if oscan["state"] == "invalid":
        return {"problems": ["编排文件标记非法：" + "；".join(oscan["errors"])]}
    if oscan["state"] != "ok":
        return {"pending_state": True}
    return {}


def _check_config_state(root: Path, config_path: Path, manifest: dict,
                        skill_version: str) -> tuple[list[str], list[str], dict]:
    problems: list[str] = []
    stale: list[str] = []
    try:
        config_on_disk = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        problems.append(f"配置损坏：{exc}")
        config_on_disk = {}
    config_hash_stored = manifest.get("configHash")
    if config_hash_stored and config_hash(config_on_disk) != str(
            config_hash_stored).removeprefix("sha256:"):
        stale.append(f"{CONFIG_REL.as_posix()}#configHash")
    config_version = config_on_disk.get("skillVersion")
    if config_version != skill_version:
        stale.append(f"{CONFIG_REL.as_posix()}#skillVersion({config_version}→{skill_version})")
    return problems, stale, config_on_disk


def _check_hints(root: Path, config_on_disk: dict, template_drift: bool) -> list[str]:
    hints: list[str] = []
    if template_drift:
        hints.append(
            "独立编排文件与当前技能模板渲染不一致（技能模板已升级或渲染配置已变更）；"
            "下一步：python3 scripts/init.py --refresh-block --confirm 重渲染编排文件")
    skill_root_raw = config_on_disk.get("skillRoot")
    if isinstance(skill_root_raw, str) and skill_root_raw.strip():
        try:
            skill_root_path: Path | None = Path(skill_root_raw).expanduser()
        except RuntimeError:
            skill_root_path = None
        if skill_root_path is not None:
            if not skill_root_path.is_absolute():
                skill_root_path = root / skill_root_path
            if not skill_root_path.is_dir():
                hints.append(
                    f"skillRoot 不存在或不可读：{skill_root_path}；"
                    "下一步：修正 .crew/orchestration.json 的 skillRoot "
                    "指向实际存在的技能目录（绝对路径或项目相对路径）")
            else:
                worktree = linked_worktree_root(skill_root_path)
                if worktree is not None and not is_inside(skill_root_path, root):
                    hints.append(
                        f"skillRoot 指向开发 worktree：{worktree}"
                        "（源随开发分支漂移，安装版本易失配）；"
                        "下一步：将 skillRoot 改指稳定分发副本（如 skills/engineering/agent-crew "
                        "指向 repos/local 实体）")
    return hints

def _check_role_stubs(root: Path, manifest: dict) -> tuple[list[str], list[str], int]:
    problems: list[str] = []
    modified: list[str] = []
    ok = 0
    stubs = (manifest.get("roleStubs")
             if isinstance(manifest.get("roleStubs"), list) else [])
    for stub in stubs:
        if not isinstance(stub, dict) or not stub.get("path"):
            continue
        path = root / str(stub["path"])
        if not path.is_file():
            problems.append(f"缺失 {stub['path']}")
        elif stub.get("sha256") and sha256_file_raw(path) != str(
                stub["sha256"]).removeprefix("sha256:"):
            modified.append(str(stub["path"]))
        else:
            ok += 1
    return problems, modified, ok


def _check_composed_agents(root: Path, manifest: dict) -> tuple[list[str], list[str], int]:
    problems: list[str] = []
    stale: list[str] = []
    ok = 0
    items = (manifest.get("composedAgents")
             if isinstance(manifest.get("composedAgents"), list) else [])
    for item in items:
        if not isinstance(item, dict) or not item.get("path"):
            continue
        rel = str(item["path"])
        path = root / rel
        if not path.is_file():
            problems.append(f"缺失组合基础代理 {rel}")
            continue
        if item.get("sha256") and sha256_text(
                path.read_text(encoding="utf-8")) != str(
                    item["sha256"]).removeprefix("sha256:"):
            stale.append(rel)
            continue
        try:
            expected = composed_agent_text(root, str(item.get("runtime") or ""),
                                           str(item.get("role") or ""))
        except InitError as exc:
            problems.append(str(exc))
            continue
        if sha256_text(expected) != sha256_text(path.read_text(encoding="utf-8")):
            stale.append(f"{rel}#composedStale")
        else:
            ok += 1
    return problems, stale, ok


def _check_forbidden_copies(root: Path, templates: Path, source_dir: Path,
                            skill_version: str) -> list[str]:
    _ = (templates, source_dir)
    try:
        skill_rel = crew_paths.skill_dir_display(root)
    except Exception:
        skill_rel = crew_paths.PROJECT_SKILL_REL
    copies = forbidden_copies(root, str((root / skill_rel).resolve()))
    if copies:
        return ["项目内出现规则/技能源副本：" + ", ".join(copies)]
    return []
def _print_check_results(problems: list[str], stale: list[str],
                         modified: list[str], hints: list[str], ok: int) -> None:
    for rel in sorted(set(problems)):
        print(f"[缺失/失败] {rel}")
    for rel in sorted(set(stale)):
        print(f"[过期] {rel}")
    for rel in sorted(set(modified)):
        print(f"[项目修改] {rel}（不判漂移）")
    for hint in hints:
        print(f"[风险提示] {hint}")
    print(f"检查结果：{ok} 项一致，{len(set(problems))} 项失败，"
          f"{len(set(stale))} 项过期，{len(set(modified))} 项项目修改。")


def _check_manifest_assets(root: Path, manifest: dict, skill_dir: Path) -> tuple[list[str], list[str], int]:  # noqa: E501
    problems: list[str] = []
    stale: list[str] = []
    ok = 0
    assets = manifest.get("assets")
    if not isinstance(assets, list):
        return ["manifest assets 非法"], stale, ok
    for entry in assets:
        if not isinstance(entry, dict) or not entry.get("path"):
            problems.append("manifest assets 条目非对象或缺 path")
            continue
        rel = str(entry["path"])
        target = skill_dir / rel
        if not target.is_file():
            problems.append(f"技能资产缺失 {rel}")
            continue
        actual = sha256_file_raw(target)
        expected = str(entry.get("sha256") or "").removeprefix("sha256:")
        if expected and actual == expected:
            ok += 1
        else:
            stale.append(f"{skill_dir.name}/{rel}#asset")
    return problems, stale, ok


def _check_skill_root(root: Path, manifest: dict, skill_version: str) -> tuple[list[str], list[str], int]:  # noqa: E501
    problems: list[str] = []
    if "assets" not in manifest:
        return problems, [], 0
    stale: list[str] = []
    try:
        skill_dir = crew_paths.discover_skill_root(root)
    except crew_paths.ProjectSkillRootError as exc:
        return [str(exc)], stale, 0
    try:
        version = crew_paths.read_skill_version(skill_dir)
    except crew_paths.ProjectSkillRootError as exc:
        problems.append(str(exc))
        return problems, stale, 0
    if manifest.get("skillVersion") not in (None, "", version):
        stale.append(f"manifest skillVersion({manifest.get('skillVersion')}→{skill_version})")
    if version != skill_version:
        stale.append(f"{crew_paths.skill_dir_display(root, skill_dir)}#version {version}→{skill_version}")  # noqa: E501
    asset_problems, asset_stale, asset_ok = _check_manifest_assets(root, manifest, skill_dir)
    # 资产完整：以 CLI 包资源为真源，缺资产/被改均算过期
    for problem in asset_problems:
        problems.append(problem)
    stale.extend(asset_stale)
    return problems, stale, asset_ok


def run_check(root: Path, templates: Path, skill_version: str) -> int:  # noqa: PLR0915
    config_path = existing_config_path(root)
    agents_path = root / "AGENTS.md"
    if not config_path.is_file():
        state = "pending" if agents_path.is_file() else "missing"
        print(f"未安装（{state}）：缺少 {CONFIG_REL.as_posix()}")
        return 2
    manifest = read_manifest(root)
    if manifest is None:
        print(f"未安装：缺少 {MANIFEST_REL.as_posix()}")
        return 2
    source_dir = resolve_source(root)
    expected_block_body = None if "assets" not in manifest else rendered_agents_block_body(
        root, templates, skill_version, source_dir)
    problems: list[str] = []
    stale: list[str] = []
    modified: list[str] = []
    entries_state = _check_manifest_entries(root, manifest, expected_block_body)
    problems.extend(entries_state["problems"])
    stale.extend(entries_state["stale"])
    ok = entries_state["ok"]
    skill_problems, skill_stale, skill_ok = _check_skill_root(root, manifest, skill_version)
    problems.extend(skill_problems)
    stale.extend(skill_stale)
    ok += skill_ok
    template_drift = False if "assets" not in manifest else entries_state["template_drift"]
    pending_state = entries_state["pending_state"]
    marker = _check_agents_ref(root)
    pending_state = pending_state or marker.get("pending_state", False)
    problems.extend(marker.get("problems", []))
    cfg_problems, cfg_stale, config_on_disk = _check_config_state(
        root, config_path, manifest, skill_version)
    problems.extend(cfg_problems)
    stale.extend(cfg_stale)
    hints = _check_hints(root, config_on_disk, template_drift)
    stub_problems, stub_modified, stub_ok = _check_role_stubs(root, manifest)
    problems.extend(stub_problems)
    modified.extend(stub_modified)
    ok += stub_ok
    comp_problems, comp_stale, comp_ok = _check_composed_agents(root, manifest)
    problems.extend(comp_problems)
    stale.extend(comp_stale)
    ok += comp_ok
    problems.extend(_check_forbidden_copies(root, templates, source_dir, skill_version))
    legacy_roles = legacy_role_files(root)
    if legacy_roles:
        problems.append(
            "旧 runtime 角色文件残留（T249 单一真源）："
            + "、".join(legacy_roles[:5])
            + f"（共 {len(legacy_roles)} 个）；迁移：python3 scripts/init.py --yes"
        )
    if (root / LEGACY_CONFIG_REL).is_file():
        hints.append(
            f"配置仍在旧路径 {LEGACY_CONFIG_REL.as_posix()}；"
            f"迁移：python3 scripts/init.py --yes（写入 {CONFIG_REL.as_posix()} 并移除旧文件）"
        )
    _print_check_results(problems, stale, modified, hints, ok)
    hint = guard_absent_hint(root)
    if hint:
        print(hint)
    if problems:
        return 1
    if pending_state:
        print(agents_ref_hint())
        return 2
    if stale:
        return 1
    return 0
