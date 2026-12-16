"""upgrade.py — 技能目录重物化 / 版本与旧 skillRoot 迁移 / 回滚。

范围解脱（P4a）：
- 比对 CLI 版本、项目技能目录版本、配置/清单版本；
- 不一致或检测到旧 `.crew/orchestration.json.skillRoot` 时，按 CLI 包内资源
  重物化项目技能目录（默认 `.qoder/skills/agent-crew/`），删除 `skillRoot` 键，
  同步 config.skillVersion、AGENTS 受管块/指针、manifest（cliVersion/skillVersion/
  skillDir/assets）；不再同步项目 `scripts/` 副本；
- `--diff` 只读；`--apply --confirm` 持锁写入并备份；`--rollback` 按备份还原。
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import sys
from pathlib import Path

from ..core import paths as crew_paths
from ..core import util as crew_util
from ..core.paths import CrewPathsError, crew_dir
from . import init as init_lib
from . import skill_store


class UpgradeError(Exception):
    pass


utc_now = crew_util.utc_now


def source_root(root: Path) -> Path:
    _ = root
    return skill_store.resources_dir()


def skill_version(root: Path | None = None) -> str:
    _ = root
    return skill_store.skill_version()


# --- legacy script-diff helpers (release-check compatibility; P5 migration) ---
def source_text(name: str, source_dir: Path) -> str | None:
    path = source_dir / "scripts" / name
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


_MANIFEST_SOURCES = (
    Path("scripts") / "init.py",
    Path("crew_cli") / "admin" / "init" / "common.py",
)


def source_script_manifest(source_dir: Path) -> list[str]:  # noqa: C901
    """安装源声称的受管脚本清单（AST 读取源清单真源，兼容旧/新布局）。

    用项目已安装的 upgrade.py 跑升级时，本进程 import 的 init 是旧清单；源新增的
    受管脚本只有读源清单才能发现（T34）。读取失败或结构不符时回退本地清单。
    """
    for rel in _MANIFEST_SOURCES:
        try:
            tree = ast.parse((source_dir / rel).read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue
        for node in tree.body:
            if not isinstance(node, ast.Assign) or len(node.targets) != 1:
                continue
            target = node.targets[0]
            if not (isinstance(target, ast.Name) and target.id == "SCRIPT_MANIFEST"):
                continue
            try:
                value = ast.literal_eval(node.value)
            except (ValueError, SyntaxError):
                break
            if isinstance(value, list) and all(isinstance(name, str) for name in value):
                return value
            break
    return list(init_lib.SCRIPT_MANIFEST)


def managed_script_names(manifest: dict, source_names: list[str]) -> list[str]:
    """受管脚本集合 = 源 SCRIPT_MANIFEST ∪ manifest kind:file 条目（去重，源清单在前）。"""
    names: list[str] = []
    seen: set[str] = set()
    for name in source_names:
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    for entry in manifest.get("entries", []):
        if not isinstance(entry, dict) or entry.get("kind") != "file":
            continue
        rel = str(entry.get("path") or "")
        if rel.startswith("scripts/") and rel.endswith((".py", ".sh")):
            name = Path(rel).name
            if name and name not in seen:
                seen.add(name)
                names.append(name)
    return names


def missing_source_scripts(source_dir: Path, source_names: list[str]) -> list[str]:
    """源清单中安装源缺失的受管脚本相对路径（T33 覆盖集缺口）。"""
    return [
        (Path("scripts") / name).as_posix()
        for name in source_names
        if not (source_dir / "scripts" / name).is_file()
    ]


def managed_script_mismatches(root: Path, source_dir: Path,
                              names: list[str]) -> list[str]:
    """给定覆盖集内受管脚本与安装源内容不一致的相对路径（B-1 复核口径）。

    只比较源侧存在的脚本；复制后复核阶段项目侧缺失也计为不一致（漏装/写盘
    异常不应假绿）。比较口径与 manifest 一致（sha256_text：CRLF 归一化）。
    """
    mismatches: list[str] = []
    for name in names:
        rel = Path("scripts") / name
        origin = source_dir / rel
        if not origin.is_file():
            continue
        target = root / rel
        if not target.is_file():
            mismatches.append(rel.as_posix())
            continue
        try:
            same = (init_lib.sha256_text(target.read_text(encoding="utf-8"))
                    == init_lib.sha256_text(origin.read_text(encoding="utf-8")))
        except (OSError, UnicodeDecodeError):
            same = False
        if not same:
            mismatches.append(rel.as_posix())
    return mismatches


def names_preview(names: list[str], limit: int = 5) -> str:
    preview = "、".join(names[:limit])
    return preview + ("…" if len(names) > limit else "")


def legacy_diff_report(root: Path, manifest: dict, version: str, source_dir: Path) -> dict:
    installed_version = manifest.get("skillVersion")
    rows: list[dict] = []
    for name in managed_script_names(manifest, source_script_manifest(source_dir)):
        content = source_text(name, source_dir)
        if content is None:
            continue
        rel = Path("scripts") / name
        target = root / rel
        actual = None
        if target.is_file():
            actual = init_lib.sha256_text(target.read_text(encoding="utf-8"))
        expected = init_lib.sha256_text(content)
        status = "missing" if actual is None else ("same" if actual == expected else "changed")
        rows.append({"path": rel.as_posix(), "status": status,
                     "installedSha256": actual, "sourceSha256": expected})
    return {
        "root": str(root),
        "skillVersion": {"installed": installed_version, "source": version},
        "scripts": rows,
        "changed": [row["path"] for row in rows if row["status"] != "same"],
        "managedOnly": True,
    }


def _config_on_disk(root: Path) -> tuple[dict, Path]:
    path = init_lib.existing_config_path(root)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, path
    return (data if isinstance(data, dict) else {}), path


def _sha_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _skill_dir_rel(root: Path, config: dict) -> str:
    """目标项目技能目录：已有有效目录复用；否则默认 `.qoder/skills/agent-crew`。"""
    try:
        return crew_paths.skill_dir_display(root, crew_paths.discover_skill_root(root))
    except crew_paths.ProjectSkillRootError:
        return crew_paths.PROJECT_SKILL_REL


def migration_needed(config: dict) -> bool:
    return "skillRoot" in config and bool(config.get("skillRoot"))


def diff_report(root: Path, manifest: dict, version: str,  # noqa: PLR0913
                source_dir: Path | None = None) -> dict:
    config, config_path = _config_on_disk(root)
    skill_rel = _skill_dir_rel(root, config)
    skill_root = root / skill_rel
    config_installed = (config.get("skillVersion") if config else manifest.get("skillVersion"))
    installed_version = manifest.get("skillVersion")
    try:
        if (skill_root / "SKILL.md").is_file():
            installed_version = crew_paths.read_skill_version(skill_root)
    except crew_paths.ProjectSkillRootError:
        pass
    rows: list[dict] = []
    for rel, origin in skill_store.resource_assets(source_dir):
        target = skill_root / rel
        expected = _sha_file(origin)
        actual = _sha_file(target) if target.is_file() else None
        status = "missing" if actual is None else ("same" if actual == expected else "changed")
        rows.append({"path": rel, "status": status,
                     "installedSha256": actual, "sourceSha256": expected})
    changed = [f"{skill_rel}/{row['path']}" for row in rows if row["status"] != "same"]
    migrate = migration_needed(config)
    version_mismatch = bool(
        version != (config_installed or installed_version)
        or manifest.get("skillVersion") != version
        or manifest.get("cliVersion") != skill_store.cli_version()
        or manifest.get("skillDir") != skill_rel
    )
    if migrate:
        changed.append(f"{init_lib.CONFIG_REL.as_posix()}#skillRoot")
    return {
        "root": str(root),
        "cliVersion": skill_store.cli_version(),
        "skillDir": skill_rel,
        "skillVersion": {
            "installed": installed_version,
            "config": config_installed,
            "source": version,
        },
        "assets": rows,
        "changed": changed,
        "migrationNeeded": migrate,
        "versionMismatch": version_mismatch,
        "_config": config,
        "_configPath": str(config_path),
    }


def public_report(report: dict) -> dict:
    return {key: value for key, value in report.items() if not key.startswith("_")}


def print_diff(report: dict) -> None:
    version = report["skillVersion"]
    print(f"CLI 版本：{report['cliVersion']}；技能目录：{report['skillDir']}")
    print(f"版本：installed={version['installed']} config={version['config']} "
          f"source={version['source']}")
    if report["migrationNeeded"]:
        print("[迁移] 检测到旧配置 skillRoot；upgrade 将迁移到项目技能目录并删除该键")
    for row in report["assets"]:
        mark = {"same": "=", "changed": "~", "missing": "+"}[row["status"]]
        if row["status"] == "changed":
            print(f"[{mark}] {row['path']} 实际={row['installedSha256']} "
                  f"期望={row['sourceSha256']}")
        else:
            print(f"[{mark}] {row['path']}")
    if not report["changed"] and not report["versionMismatch"]:
        print("技能目录已是最新。")
    else:
        print(f"发现 {len(report['changed'])} 项差异；修复：crew upgrade --apply --confirm")


def _load_manifest(root: Path) -> dict:
    manifest = init_lib.read_manifest(root)
    if manifest is None:
        raise UpgradeError(f"缺少 {init_lib.MANIFEST_REL.as_posix()}；先跑 init")
    return manifest


def _write_manifest(root: Path, manifest: dict) -> None:
    init_lib.atomic_write_text(
        root / init_lib.MANIFEST_REL,
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
    )


def _sync_role_stubs(root: Path, manifest: dict) -> None:
    manifest["composedAgents"] = []
    stubs: list[dict] = []
    for role in init_lib.ROLE_ORDER:
        rel = init_lib.role_stub_path("", role)
        target = root / rel
        if target.is_file():
            stubs.append({"path": rel.as_posix(), "managed": False,
                          "sha256": init_lib.sha256_file_raw(target)})
    manifest["roleStubs"] = stubs


def _sync_block_entry(root: Path, entries: list[dict], version: str) -> list[dict]:
    orch = root / init_lib.ORCHESTRATION_REL
    if not orch.is_file():
        return entries
    scan = init_lib.marker_scan(orch.read_text(encoding="utf-8"))
    if scan["state"] != "ok":
        return entries
    rel = init_lib.ORCHESTRATION_REL.as_posix()
    entries = [entry for entry in entries
               if isinstance(entry, dict)
               and not (entry.get("kind") == "block"
                        and entry.get("path") in {"AGENTS.md", rel})]
    entries.append({
        "kind": "block", "path": rel,
        "marker": "agent-crew:orchestration",
        "blockSha256": init_lib.sha256_text(scan["body"]),
        "renderVersion": version,
    })
    return entries


def _update_manifest(root: Path, manifest: dict, version: str, skill_rel: str) -> None:
    config, _ = _config_on_disk(root)
    old_entries = manifest.get("entries") if isinstance(manifest.get("entries"), list) else []
    entries = [entry for entry in old_entries
               if not (isinstance(entry, dict) and entry.get("kind") == "file")]
    manifest["entries"] = _sync_block_entry(root, entries, version)
    manifest["cliVersion"] = skill_store.cli_version()
    manifest["skillVersion"] = version
    manifest["skillDir"] = skill_rel
    manifest["projectId"] = config.get("projectId") or manifest.get("projectId")
    manifest["configHash"] = init_lib.config_hash(config)
    manifest["assets"] = skill_store.asset_hashes(root / skill_rel)
    _sync_role_stubs(root, manifest)
    manifest["composedAgents"] = []
    _write_manifest(root, manifest)


def _backup_paths(root: Path, skill_rel: str, config_path: Path) -> list[Path]:
    paths: list[Path] = []
    skill_root = root / skill_rel
    for rel, origin in skill_store.resource_assets():
        _ = origin
        target = skill_root / rel
        if target.is_file():
            paths.append(target)
    for candidate in (config_path, root / init_lib.LEGACY_CONFIG_REL,
                      root / "AGENTS.md", root / init_lib.ORCHESTRATION_REL,
                      root / init_lib.MANIFEST_REL):
        if candidate.is_file() and candidate not in paths:
            paths.append(candidate)
    return paths


def _apply_locked(root: Path, version: str, report: dict, manifest: dict) -> tuple[int | None, dict]:  # noqa: E501
    """持锁执行升级；返回 (rc|None, info)。"""
    config, config_path = _config_on_disk(root)
    skill_rel = report["skillDir"]
    skill_root = root / skill_rel  # noqa: F841
    before_files = {target.relative_to(root).as_posix(): _sha_file(target)
                    for target in _backup_paths(root, skill_rel, config_path)}
    backup_paths = _backup_paths(root, skill_rel, config_path)
    backup_id = init_lib.create_backup(
        root, "upgrade", backup_paths,
        extra={"skillVersionBefore": manifest.get("skillVersion"),
               "skillDir": skill_rel})
    result = skill_store.materialize(root, skill_rel, overwrite=True)
    # 旧配置/角色/运行状态迁移到 .crew
    init_lib.migrate_legacy_config(root)
    init_lib.migrate_legacy_roles(root)
    init_lib.migrate_legacy_runtime(root)
    init_lib.ensure_runtime_ignored(root)
    config_path = root / init_lib.CONFIG_REL
    if (root / init_lib.LEGACY_CONFIG_REL).is_file() and not config_path.is_file():
        init_lib.migrate_legacy_config(root)
    # 写入配置：删 skillRoot、更新 skillVersion（保留用户值）
    try:
        cfg = json.loads(config_path.read_text(encoding="utf-8")) if config_path.is_file() else {}
    except ValueError as exc:
        raise UpgradeError(f"配置损坏：{exc}") from exc
    if not isinstance(cfg, dict):
        cfg = {}
    cfg.pop("skillRoot", None)
    cfg["skillVersion"] = version
    init_lib.atomic_write_text(config_path,
                               json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
    # 刷新编排正文 / AGENTS 引用行（不碰项目角色文案）
    try:
        init_lib.sync_orchestration(root, source_root(root), version)
    except init_lib.InitError as exc:
        print(f"[警告] 编排文件/AGENTS 引用同步失败：{exc}；"
              "请运行 crew init 修复", file=sys.stderr)
    _update_manifest(root, manifest, version, skill_rel)
    files = [{"path": f"{skill_rel}/{rel}", "kind": "asset", "status": "updated"}
             for rel in result["written"]]
    init_lib.append_install_log(root, {
        "ts": utc_now(), "action": "upgrade",
        "operator": os.environ.get("USER") or "unknown",
        "projectId": manifest.get("projectId"),
        "skillVersion": version,
        "root": str(root), "backupId": backup_id,
        "files": files, "conflicts": [], "result": "ok",
        "next": ("skillVersion 已自动同步为源版本；编排正文与 AGENTS 引用行已同步，"
                 "如需单独刷新运行 crew init --refresh-block --confirm"),
    })
    return None, {"backupId": backup_id, "before": before_files,
                  "written": result["written"], "migration": report["migrationNeeded"]}


def _needs_upgrade(report: dict) -> bool:
    return bool(report["changed"] or report["migrationNeeded"]
                or report["versionMismatch"])


def _apply_payload(root: Path, report: dict) -> dict:
    """apply 结果结构：与 diff 同口径的差异字段 + 应用结果/错误。"""
    return {
        "action": "apply",
        "ok": False,
        "root": str(root),
        "cliVersion": skill_store.cli_version(),
        "skillDir": report["skillDir"],
        "skillVersion": report["skillVersion"],
        "changed": report["changed"],
        "migrationNeeded": report["migrationNeeded"],
        "versionMismatch": report["versionMismatch"],
        "backupId": None,
        "written": [],
        "migration": False,
        "message": "",
        "error": "",
    }


def _apply_upgrade_impl(root: Path, confirm: bool, version: str,  # noqa: PLR0913
                        source_dir: Path | None = None, *,
                        manifest: dict | None = None,
                        report: dict | None = None) -> tuple[int, dict]:
    """执行 apply 并返回 (rc, payload)；payload 供人类输出与 --json/--out 共用。"""
    if manifest is None:
        manifest = _load_manifest(root)
    if report is None:
        report = diff_report(root, manifest, version, source_dir)
    payload = _apply_payload(root, report)
    if not confirm:
        payload.update(error="upgrade --apply 需要 --confirm（不会自动覆盖技能目录）。",
                       _error_stdout=True)
        return 2, payload
    if os.environ.get("CREW_LEGACY_SKILL_DIR") is None and version != skill_store.cli_version():
        payload.update(
            error=f"FAIL: CLI 版本 {skill_store.cli_version()} 与技能资源版本 {version} 不一致；"
                  "请重新安装 CLI（uv tool install --reinstall）")
        return 1, payload
    if not _needs_upgrade(report):
        payload.update(ok=True, message="技能目录已是最新，无需升级。",
                       hint=init_lib.guard_absent_hint(root))
        return 0, payload
    try:
        with init_lib.init_lock(root):
            refused, info = _apply_locked(root, version, report, manifest)
            if refused is not None:
                payload.update(error="upgrade 被拒绝（locked）。")
                return refused, payload
    except init_lib.InitLocked:
        payload.update(error="upgrade: 另一个 init/upgrade 正在运行（locked）。")
        return 2, payload
    except (OSError, UpgradeError, init_lib.InitError) as exc:
        payload.update(error=f"upgrade 失败：{exc}")
        return 1, payload
    suffix = "" if not info["migration"] else "；已迁移旧 skillRoot 到项目技能目录"
    payload.update(
        ok=True, backupId=info["backupId"], written=info["written"],
        migration=bool(info["migration"]),
        message=(f"upgrade 完成：技能目录 {report['skillDir']} 对齐 {version}"
                 f"（{len(info['written'])} 项资产更新）；backup={info['backupId']}{suffix}"),
        hint=init_lib.guard_absent_hint(root))
    return 0, payload


def _print_apply_human(rc: int, payload: dict) -> None:
    """人类默认输出（与 JSON 模式前的文本逐行一致）。"""
    if rc != 0:
        stream = sys.stdout if payload.get("_error_stdout") else sys.stderr
        print(payload.get("error", ""), file=stream)
        return
    if payload.get("message"):
        print(payload["message"])
    if payload.get("hint"):
        print(payload["hint"])


def apply_upgrade(root: Path, confirm: bool, version: str,
                  source_dir: Path | None = None) -> int:  # noqa: PLR0913
    rc, payload = _apply_upgrade_impl(root, confirm, version, source_dir)
    _print_apply_human(rc, payload)
    return rc


def _rollback_paths_allowed(root: Path, rel: str, skill_dir: str) -> bool:
    return (rel == init_lib.CONFIG_REL.as_posix()
            or rel in {"AGENTS.md", init_lib.ORCHESTRATION_REL.as_posix(),
                       init_lib.MANIFEST_REL.as_posix()}
            or rel.startswith(skill_dir.rstrip("/") + "/"))


def _rollback_load(root: Path, backup_id: str) -> tuple:
    manifest = _load_manifest(root)
    try:
        crew = crew_dir(root)
    except CrewPathsError as exc:
        print(f"rollback: {exc}", file=sys.stderr)
        return None, None, None, None, 3
    directory = crew / "backups" / backup_id
    backup_manifest = directory / "backup-manifest.json"
    if not backup_manifest.is_file():
        print(f"rollback: 备份不存在：{directory}", file=sys.stderr)
        return None, None, None, None, 1
    try:
        data = json.loads(backup_manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"rollback: 备份 manifest 损坏：{exc}", file=sys.stderr)
        return None, None, None, None, 1
    files = data.get("files") if isinstance(data.get("files"), list) else []
    return manifest, directory, data, files, None


def rollback(root: Path, backup_id: str) -> int:
    manifest, directory, data, files, refused = _rollback_load(root, backup_id)
    if refused is not None:
        return refused
    skill_dir = str(data.get("skillDir") or crew_paths.PROJECT_SKILL_REL)
    restored: list[str] = []
    try:
        with init_lib.init_lock(root):
            for entry in files:
                rel = str(entry.get("path") or "")
                if not _rollback_paths_allowed(root, rel, skill_dir):
                    continue
                source = directory / rel
                if not source.is_file():
                    raise UpgradeError(f"备份缺文件：{rel}")
                expected = str(entry.get("sha256") or "").removeprefix("sha256:")
                if expected and init_lib.sha256_file_raw(source) != expected:
                    raise UpgradeError(f"备份文件 hash 不一致：{rel}")
                target = root / rel
                init_lib.atomic_write(target, source.read_bytes())
                restored.append(rel)
            restored_manifest = init_lib.MANIFEST_REL.as_posix() in restored
            if not restored_manifest:
                if data.get("skillVersionBefore"):
                    manifest["skillVersion"] = data["skillVersionBefore"]
                _write_manifest(root, manifest)
    except init_lib.InitLocked:
        print("rollback: 另一个 init/upgrade 正在运行（locked）。", file=sys.stderr)
        return 2
    except (OSError, UpgradeError, init_lib.InitError) as exc:
        print(f"rollback 失败：{exc}", file=sys.stderr)
        return 1
    print(f"rollback 完成：{len(restored)} 个文件逐字节还原（backup={backup_id}）")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="upgrade.py", description="agent-crew 受管脚本升级/回滚（v2.1）")  # noqa: E501
    parser.add_argument("--root", help="目标项目仓根（默认 cwd）")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--diff", action="store_true", help="只读列出版本/脚本差异")
    mode.add_argument("--apply", action="store_true", help="替换受管脚本（需 --confirm）")
    mode.add_argument("--rollback", metavar="BACKUP_ID", help="按备份逐字节还原")
    parser.add_argument("--confirm", action="store_true", help="确认写入")
    parser.add_argument("--json", action="store_true", help="JSON 输出")
    parser.add_argument("--out", help="把 JSON 结果写到该路径")
    return parser


def _emit_json(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _write_out(out_path: str | None, payload: dict) -> None:
    if not out_path:
        return
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    init_lib.atomic_write_text(Path(out_path), text + "\n")


def _run_diff(args, report: dict) -> int:
    payload = public_report(report)
    if args.json:
        _emit_json(payload)
    else:
        print_diff(payload)
    _write_out(args.out, payload)
    return 0


def _run_apply(args, root: Path, version: str, source_dir: Path,  # noqa: PLR0913
               manifest: dict, report: dict) -> int:
    rc, payload = _apply_upgrade_impl(
        root, args.confirm, version, source_dir,
        manifest=manifest, report=report)
    public = public_report(payload)
    if args.json:
        _emit_json(public)
    else:
        _print_apply_human(rc, payload)
    _write_out(args.out, public)
    return rc


def _upgrade_error_rc(args, root: Path, exc: UpgradeError) -> int:
    if args.apply and args.json:
        public = {"action": "apply", "ok": False, "root": str(root),
                  "error": str(exc)}
        _emit_json(public)
        _write_out(args.out, public)
        return 1
    print(f"upgrade: {exc}", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.root).resolve() if args.root else Path.cwd().resolve()
    if not root.is_dir():
        print(f"错误：目标目录不存在：{root}", file=sys.stderr)
        return 1
    source_dir = source_root(root)
    try:
        version = skill_version(root)
        if args.rollback:
            return rollback(root, args.rollback)
        manifest = _load_manifest(root)
        report = diff_report(root, manifest, version, source_dir)
        if args.diff:
            return _run_diff(args, report)
        return _run_apply(args, root, version, source_dir, manifest, report)
    except UpgradeError as exc:
        return _upgrade_error_rc(args, root, exc)


if __name__ == "__main__":
    raise SystemExit(main())
