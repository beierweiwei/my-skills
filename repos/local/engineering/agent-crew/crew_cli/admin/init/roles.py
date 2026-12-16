"""init 角色 stub、组合角色、迁移与编排块渲染。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from ... import dispatch as dispatch_lib
from ...core import util as crew_util
from ...core.paths import CrewPathsError, crew_dir
from .backup import (
    _backup_before_write,
    append_install_log,
    init_lock,
    load_config,
    prepare_config,
)
from .common import (
    CONFIG_REL,
    FALLBACK_ROLES,
    LEGACY_CONFIG_REL,
    MARK_END,
    MARK_PREFIX,
    MARK_START,
    ORCHESTRATION_REL,
    PENDING_REL,
    ROLE_DIR_REL,
    ROLE_ORDER,
    ROLE_TITLES,
    SCRIPT_MANIFEST,
    SKILL_DIR,
    InitError,
    InitLocked,
    Item,
    Report,
    agents_sync_text,
    apply_template,
    atomic_write_text,
    marker_scan,
    orchestration_text,
    read_text_raw,
    render_context,
    sha256_text,
    strip_marker_lines,
    utc_now,
)


def role_spec(role: str) -> dict:
    if dispatch_lib is not None:
        spec = dispatch_lib.CORE_ROLES.get(role)
        if spec:
            return spec
    return FALLBACK_ROLES[role]


def role_stub_path(runtime: str, role: str) -> Path:
    """T249：角色文件唯一落点 `.crew/agents/<role>.md`（runtime 参数保留兼容）。"""
    _ = runtime
    return ROLE_DIR_REL / f"{role}.md"


def composed_agent_path(runtime: str, role: str) -> Path:
    """T249：不再生成 runtime 组合产物；返回旧口径路径仅供迁移/诊断引用。"""
    if runtime == "qoder":
        return Path(".qoder/agents/crew") / f"{role}.md"
    if runtime == "claude":
        return Path(".claude/agents") / f"crew-{role}.md"
    return Path(".opencode/agent") / f"crew-{role}.md"


def composed_agent_text(root: Path, runtime: str, role: str,
                        skill_root: Path | None = None) -> str:
    if dispatch_lib is None:
        raise InitError("dispatch 模块不可用，无法生成组合基础代理")
    try:
        outcome = dispatch_lib.build_compose(root, role, runtime, skill_root=skill_root)
    except Exception as exc:  # noqa: BLE001
        raise InitError(f"组合基础代理失败（{runtime}/{role}）：{exc}") from exc
    if not outcome.ok:
        raise InitError(f"组合基础代理失败（{runtime}/{role}）：{outcome.errors}")
    description = dispatch_lib.scalar(
        outcome.base_frontmatter["fields"].get("description", "")) or role
    if runtime in ("qoder", "claude"):
        descriptor = {
            "id": f"crew-{role}",
            "runtime": runtime,
            "composed": True,
            "managed": True,
            "source": outcome.report.get("baseSource"),
            "override": outcome.role_path.relative_to(root).as_posix(),
        }
        fm_lines = [
            f"name: crew-{role}",
            f"description: {json.dumps(description, ensure_ascii=False)}",
        ]
        if runtime == "claude":
            tools = dispatch_lib.parse_list(outcome.base_frontmatter, "disallowedTools")
            if tools:
                fm_lines.append(f"disallowedTools: [{', '.join(tools)}]")
        return (
            "---\n" + "\n".join(fm_lines) + "\n"
            "---\n"
            "<!-- crew-role\n"
            f"{json.dumps(descriptor, ensure_ascii=False)}\n"
            "-->\n"
            f"{outcome.composed_body}"
        )
    raw = outcome.base_frontmatter["raw"].strip()
    return f"---\n{raw}\n---\n{outcome.composed_body}"


def regenerate_composed_agents(root: Path, skill_root: Path | None = None) -> list[dict]:
    """T249：角色组合改在 dispatch 内存完成，不再写 runtime 目录组合产物。"""
    _ = (root, skill_root)
    return []


LEGACY_ROLE_GLOBS = (
    ".qoder/agents/crew/*.md",
    ".qoder/agents/*.md",
    ".qoder/agents/custom/*.md",
    ".opencode/agent/crew-*.md",
    ".opencode/agent/*.md",
    ".claude/agents/crew-*.md",
    ".claude/agents/*.md",
)


def legacy_role_files(root: Path) -> list[str]:
    """旧布局 runtime 目录角色文件（`.qoder/agents` 等）相对路径清单。"""
    found: set[str] = set()
    for pattern in LEGACY_ROLE_GLOBS:
        for path in root.glob(pattern):
            if path.is_file():
                found.add(path.relative_to(root).as_posix())
    return sorted(found)


def _legacy_overlay_body(root: Path, role: str) -> str:
    """从旧 runtime stub 提取项目扩展正文（迁移到 `.crew/agents` 时不丢项目增量）。"""
    candidates = (
        Path(".claude/agents") / f"{role}.md",
        Path(".qoder/agents") / f"{role}.md",
        Path(".opencode/agent") / f"{role}.md",
    )
    for rel in candidates:
        path = root / rel
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if "-->" not in text:
            continue
        body = text.split("-->\n", 1)[1].strip() if "-->\n" in text else ""
        if not body:
            continue
        lines = []
        for line in body.splitlines():
            stripped = line.strip()
            if stripped.startswith("# "):
                continue
            if "只在此追加项目自有指令" in stripped:
                continue
            lines.append(line)
        cleaned = "\n".join(lines).strip()
        if cleaned:
            return cleaned + "\n"
    return ""


def migrate_legacy_roles(root: Path) -> list[str]:
    """T249：补齐/迁移 `.crew/agents/<role>.md` 并清理旧 runtime 角色文件。

    返回清理掉的旧角色文件相对路径（调用方写日志/证据）。不删除 runtime 非角色配置。
    """
    removed: list[str] = []
    for role in ROLE_ORDER:
        target = root / role_stub_path("", role)
        if not target.is_file():
            overlay = _legacy_overlay_body(root, role)
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(target, role_stub_content("", role, overlay=overlay))
    for rel in legacy_role_files(root):
        path = root / rel
        try:
            path.unlink()
            removed.append(rel)
        except OSError:
            pass
    for directory in (Path(".qoder/agents/crew"), Path(".qoder/agents/custom"),
                      Path(".qoder/agents"), Path(".claude/agents"),
                      Path(".opencode/agent")):
        path = root / directory
        try:
            if path.is_dir() and not any(path.iterdir()):
                path.rmdir()
        except OSError:
            pass
    return removed


def migrate_legacy_runtime(root: Path) -> list[str]:
    """旧 `<git-common-dir>/crew` → `.crew/runtime`（保留 runtime 非角色数据）。"""
    import shutil
    old = root / ".git" / "crew"
    if not old.is_dir():
        return []
    try:
        new = crew_dir(root)
    except CrewPathsError:
        return []
    if old.resolve() == new.resolve():
        return []
    moved: list[str] = []
    new.mkdir(parents=True, exist_ok=True)
    for item in sorted(old.iterdir()):
        dest = new / item.name
        if dest.exists():
            continue
        try:
            shutil.move(str(item), str(dest))
            moved.append(item.name)
        except OSError:
            continue
    try:
        if old.is_dir() and not any(old.iterdir()):
            old.rmdir()
    except OSError:
        pass
    return moved


def migrate_legacy_config(root: Path) -> bool:
    """旧 `.planning/orchestration.json` → `.crew/orchestration.json`（成功后删旧文件）。"""
    legacy = root / LEGACY_CONFIG_REL
    new = root / CONFIG_REL
    if not legacy.is_file() or new.is_file():
        return False
    new.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(new, legacy.read_text(encoding="utf-8"))
    try:
        legacy.unlink()
    except OSError:
        pass
    return True

def sync_orchestration(root: Path, source_dir: Path,
                       skill_version: str) -> list[Item]:
    """upgrade 已持锁时调用：刷新独立编排文件并确保 AGENTS 引用行（T189）。"""
    templates = source_dir / "templates"
    cfg, existing = load_config(root, templates)
    cfg = prepare_config(root, cfg, existing, skill_version, source_dir=source_dir)
    ctx = render_context(cfg, root)
    section = render_agents_section(templates, ctx)
    agents_path = root / "AGENTS.md"
    current = (read_text_raw(agents_path)
               if agents_path.is_file() else None)
    scan = marker_scan(current) if current is not None else {
        "state": "missing", "body": "", "errors": []}
    if scan["state"] == "invalid":
        raise InitError("AGENTS.md 标记非法，拒绝写入：" + "；".join(scan["errors"])
                        + "；单条修复：python3 scripts/init.py --repair-agents")
    items: list[Item] = []
    target = root / ORCHESTRATION_REL
    text = orchestration_text(section)
    if not target.is_file() or target.read_text(encoding="utf-8") != text:
        items.append(Item(ORCHESTRATION_REL, "新建" if not target.is_file() else "覆盖",
                          "受管编排文件"))
        atomic_write_text(target, text, mode=0o644)
    new_agents = agents_sync_text(current, scan)
    if new_agents != current:
        items.append(Item(Path("AGENTS.md"),
                          "新建" if current is None else "覆盖", "编排引用行"))
        atomic_write_text(agents_path, new_agents)
    try:
        (root / PENDING_REL).unlink(missing_ok=True)
    except OSError:
        pass
    return items


def role_stub_content(runtime: str, role: str, overlay: str = "") -> str:
    """生成 `.crew/agents/<role>.md` 唯一项目角色文件（runtime 无关）。"""
    _ = runtime
    spec = role_spec(role)
    title = ROLE_TITLES[role]
    rel = role_stub_path("", role).as_posix()
    descriptor = {
        "id": role,
        "extends": f"skill:{role}",
        "managed": False,
        "capabilities": list(spec["capabilities"]),
        "gates": [],
        "lifecycle": spec["lifecycle"],
        "prompt": rel,
    }
    description = (
        f"{title}（项目角色 {role}：技能基类 + 项目扩展，正文只写项目增量）"
    )
    frontmatter = (
        "---\n"
        f"name: {role}\n"
        f"description: {description}\n"
        "---\n"
    )
    body = (
        "<!-- crew-role\n"
        + json.dumps(descriptor, ensure_ascii=False)
        + "\n-->\n"
        f"# {title}\n\n"
        "项目角色唯一真源 `.crew/agents/<role>.md`：只在此追加项目增量；"
        "基类与扩展规范见技能 `references/role-extension.md`，"
        "完整角色装配用 `python3 scripts/crew-read.py role "
        f"{role}`（基类 + 本扩展）。\n"
    )
    if overlay.strip():
        body += "\n" + overlay.strip() + "\n"
    return frontmatter + body

def script_source(name: str, source_dir: Path | None = None) -> Path:
    return (source_dir or SKILL_DIR) / "scripts" / name


def script_source_mismatch_details(root: Path, source_dir: Path) -> list[dict]:
    """受管脚本磁盘内容与安装源不一致的明细（T211：漂移必须可定位）。

    每项含 path / expected（源 sha256_text）/ actual（项目 sha256_text），
    供 init --check 直接输出修复所需证据；比较口径与 manifest 一致
    （sha256_text：CRLF 归一化 + 补尾换行），仅换行差异不误报。
    """
    rows: list[dict] = []
    for name in SCRIPT_MANIFEST:
        rel = Path("scripts") / name
        project = root / rel
        source = (source_dir or SKILL_DIR) / rel
        if not project.is_file() or not source.is_file():
            continue
        try:
            project_text = project.read_text(encoding="utf-8")
            source_text = source.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        actual = sha256_text(project_text)
        expected = sha256_text(source_text)
        if actual != expected:
            rows.append({"path": rel.as_posix(),
                         "expected": "sha256:" + expected,
                         "actual": "sha256:" + actual})
    return rows


def script_source_mismatches(root: Path, source_dir: Path) -> list[str]:
    """受管脚本磁盘内容与安装源不一致的相对路径（T33 假绿防护）。

    只比较两侧都存在的受管脚本：项目缺失（init 会新建）或源缺失（不可判定）
    不计入；upgrade 复制后复核复用本函数。
    """
    return [row["path"] for row in script_source_mismatch_details(root, source_dir)]


def source_mismatch_problem(details: list[dict], manifest_version: str,
                            skill_version: str) -> str:
    """init --check 的漂移失败消息：path/期望/实际 hash + 单条修复命令。"""
    shown = "；".join(
        f"{row['path']} 期望 {row['expected']} 实际 {row['actual']}"
        for row in details[:10])
    more = f"；另有 {len(details) - 10} 项" if len(details) > 10 else ""
    version_note = (
        f"manifest 版本 {manifest_version}→{skill_version}；"
        if manifest_version != skill_version else "")
    return (
        f"受管脚本与安装源不一致（{len(details)} 项）：{shown}{more}；"
        f"{version_note}"
        "修复：python3 scripts/upgrade.py --apply --confirm，"
        "再重跑 python3 scripts/init.py --check")


def render_agents_section(templates: Path, ctx: dict) -> str:
    path = templates / "AGENTS-编排节.md"
    if not path.exists():
        raise InitError(f"未找到模板 {path}")
    raw = apply_template(path.read_text(encoding="utf-8"), ctx)
    body = strip_marker_lines(raw).strip("\n")
    if not body:
        raise InitError("AGENTS 编排节渲染为空")
    section = f"{MARK_START}\n{body}\n{MARK_END}"
    return section


def rendered_agents_block_body(root: Path, templates: Path, skill_version: str,
                               source_dir: Path) -> str | None:
    """按当前技能模板 + 项目配置渲染 AGENTS 受管块体（T35 模板漂移检查）。

    返回 None 表示不可判定（配置/技能源/模板不可读、skillRoot 无法解析）：
    调用方按 skip 处理，不误报。渲染口径与 --refresh-block 一致。
    """
    try:
        cfg, _ = load_config(root, templates)
        cfg = prepare_config(root, cfg, None, skill_version, source_dir=source_dir)
        raw_root = cfg.get("skillRoot")
        if not isinstance(raw_root, str) or not raw_root.strip():
            return None
        skill_path = Path(raw_root).expanduser()
        if not skill_path.is_absolute():
            skill_path = (root / skill_path).resolve()
        render_templates = skill_path / "templates"
        if not (render_templates / "AGENTS-编排节.md").is_file():
            return None
        scan = marker_scan(render_agents_section(render_templates, render_context(cfg, root)))
        return scan["body"] if scan["state"] == "ok" else None
    except (InitError, OSError, RuntimeError, UnicodeDecodeError):
        return None


def agents_ref_hint() -> str:
    """引用缺失/待迁移时给单条可执行命令（T189 零手动）。"""
    return (
        "AGENTS.md 未接入编排引用。单条修复：python3 scripts/init.py --yes"
        f"（自动追加引用行，编排正文落到 {ORCHESTRATION_REL.as_posix()}）"
    )


def repair_agents(root: Path) -> int:
    """T189 P1-1：剥除残缺/重复 marker，再确保一行编排引用（单条命令）。"""
    agents_path = root / "AGENTS.md"
    if not agents_path.is_file():
        print("repair-agents: AGENTS.md 不存在；先跑 init", file=sys.stderr)
        return 2
    try:
        with init_lock(root):
            raw = read_text_raw(agents_path)
            stripped = "".join(
                line for line in raw.splitlines(keepends=True)
                if not line.strip().startswith(MARK_PREFIX))
            scan = marker_scan(stripped)
            if scan["state"] == "invalid":
                print("repair-agents: 剥除 marker 后仍非法："
                      + "；".join(scan["errors"]), file=sys.stderr)
                return 1
            new_text = agents_sync_text(stripped, scan)
            if new_text == raw:
                print("repair-agents: 无需修复（无残缺/重复标记且引用已就绪）")
                return 0
            backup_id = _backup_before_write(root, "repair-agents", [agents_path])
            atomic_write_text(agents_path, new_text)
            append_install_log(root, {
                "ts": utc_now(), "action": "repair-agents",
                "operator": os.environ.get("USER") or "unknown",
                "root": str(root), "backupId": backup_id, "result": "ok",
                "files": [{"path": "AGENTS.md", "status": "repaired"}],
            })
    except InitLocked:
        print("repair-agents: 另一个 init/upgrade 正在运行（locked）", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"repair-agents: 写前备份失败，中止写入：{exc}", file=sys.stderr)
        return 1
    print("repair-agents: 已剥除非法标记并确保编排引用行")
    return 0

def detect(root: Path, report: Report) -> None:
    if sys.version_info < (3, 10):  # noqa: UP036
        report.warnings.append("python3 版本过低：需要 ≥3.10。")
    probe = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], cwd=root,  # noqa: S607
        capture_output=True, text=True, check=False,
    )
    if probe.returncode != 0:
        report.warnings.append(
            "非 git 仓：运行时状态落 <root>/.crew；worktree-watch/agent-watch 监听不可用。"
        )


def git_ignored_path(root: Path, rel: str) -> bool:
    """rel 被 .gitignore 忽略时为 True；非 git 仓/无 git 可用时按未忽略处理。"""
    try:
        probe = subprocess.run(  # noqa: S603
            ["git", "-C", str(root), "check-ignore", "-q", "--", rel],  # noqa: S607
            capture_output=True, timeout=30, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return probe.returncode == 0


def forbidden_copies(root: Path, skill_root: str) -> list[str]:
    skill_path = Path(skill_root)
    if not skill_path.is_absolute():
        skill_path = (root / skill_path).resolve()
    copies: list[str] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if rel.startswith((".git/", ".planning/")):
            continue
        if rel.startswith(crew_util.PROJECT_SKILLS_PREFIXES):
            continue  # 项目级 skills 由安装器管理，不判技能源副本（与 doctor 同口径）
        if any(part in crew_util.THIRD_PARTY_DIRS for part in Path(rel).parts):
            continue
        try:
            path.resolve().relative_to(skill_path)
            continue
        except ValueError:
            pass
        if path.name in crew_util.SOURCE_COPY_BASENAMES and not git_ignored_path(root, rel):
            copies.append(rel)
    return sorted(set(copies))


# ---------------------------------------------------------------------------
