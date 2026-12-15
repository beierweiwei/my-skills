#!/usr/bin/env python3
"""统一读入口（T187/FB-119）：角色/规则/任务/回执/证据一律摘要读取。

用法:
    python3 scripts/crew-read.py role <角色|路径> [--runtime <栈>] [--section <标题|序号>]
    python3 scripts/crew-read.py roles      # 可调用角色清单（名 + 一句话描述，≤2KB）
    python3 scripts/crew-read.py rule <D7|R2|VR5|关键词>
    python3 scripts/crew-read.py receipt [--since 24h] [--agent NAME]
    python3 scripts/crew-read.py evidence <path|task>
    python3 scripts/crew-read.py agents
    python3 scripts/crew-read.py task     # 启动摘要失败 fallback（常规任务查询用 crew-ops.py task）
    python3 scripts/crew-read.py history <关键词> [--all]

全部子命令支持 --json；输出有硬上限（角色/回执/证据/任务 ≤2KB、规则/agents ≤1KB），
超限确定性截断并给原文指针（role --section / rule / 原命令）。

只读：不写 .planning、不改回执、不注入消息。
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import importlib.util
import json
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.dont_write_bytecode = True
SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import crew_config  # noqa: E402
import crew_identity  # noqa: E402
import crew_paths  # noqa: E402

ROLE_MAX_BYTES = 2048
RULE_MAX_BYTES = 1024
RECEIPT_MAX_BYTES = 2048
EVIDENCE_MAX_BYTES = 2048
AGENTS_MAX_BYTES = 1024
ROLES_MAX_BYTES = 2048
TASK_MAX_BYTES = 2048
SECTION_MAX_BYTES = 8192
TASK_MAX_ITEMS = 10
TASK_LINE_CHARS = 40
ROLE_LINE_CHARS = 120

ROLE_POINTER = "〔已截断：`crew-read.py role <角色> --section <标题>` 取原文〕"
RULE_POINTER = "〔已截断：`crew-read.py rule <编号|关键词>` 或按 path:line 取原文〕"
RECEIPT_POINTER = "〔已截断：`crew-msg.py ls` 看摘要；全量用 `crew-msg.py ls --all` 分页〕"
EVIDENCE_POINTER = "〔已截断：直接查看原文件或缩小 --task 范围〕"
AGENTS_POINTER = "〔已截断：`crew-read.py agents --json` 或 `crew-workers.py --active`〕"
ROLES_POINTER = "〔已截断：`crew-read.py roles --json` 看全量角色清单〕"
TASK_POINTER = "〔已截断：`plan-status.py --brief` 或各流 plan 取全量〕"

ROLE_SECTIONS = ("动作清单", "职责边界", "回复格式", "上下文与工位", "引用")
ROLE_CANDIDATES = {
    "eval": (".crew/agents/{name}.md",),
}
ROLE_RUNTIMES = ("claude", "qoder", "opencode")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
SINCE_RE = re.compile(r"^(\d+)([smhd])$")


def _resolve_root(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    current = Path.cwd().resolve()
    for candidate in (current, *current.parents):
        if (candidate / ".planning").is_dir():
            return candidate
    return SCRIPT_DIR.parent


def _text_bytes(text: str) -> int:
    return len(text.encode("utf-8"))


def _clip_chars(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"


def _clip_bytes(text: str, limit: int) -> tuple[str, bool]:
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text, False
    ellipsis = "…".encode("utf-8")
    head = data[: max(0, limit - len(ellipsis))]
    return head.decode("utf-8", errors="ignore") + "…", True


def _cap_lines(lines: list[str], limit: int, pointer: str) -> tuple[str, bool]:
    """按行装配并硬 ≤limit 字节；超限追加指针，返回 (文本, 是否截断)。"""
    reserve = _text_bytes(pointer) + 1 if pointer else 0
    budget = max(1, limit - reserve)
    kept: list[str] = []
    used = 0
    truncated = False
    for line in lines:
        cost = _text_bytes(line) + 1
        if used + cost > budget:
            truncated = True
            break
        kept.append(line)
        used += cost
    if truncated and pointer:
        remaining = max(0, limit - used - 1)
        kept.append(pointer.encode("utf-8")[:remaining].decode("utf-8", errors="ignore"))
    text = "\n".join(kept) + ("\n" if kept else "")
    return text, truncated


def _heading_index(lines: list[str]) -> list[dict]:
    return [{"line": index + 1, "level": len(match.group(1)),
             "title": match.group(2).strip()}
            for index, line in enumerate(lines)
            if (match := HEADING_RE.match(line))]


def _strip_frontmatter(lines: list[str]) -> tuple[int, dict]:
    if not lines or lines[0].strip() != "---":
        return 0, {}
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            meta: dict[str, str] = {}
            for raw in lines[1:index]:
                if ":" in raw:
                    key, value = raw.split(":", 1)
                    meta[key.strip()] = value.strip().strip('"')
            return index + 1, meta
    return 0, {}


def _section_bounds(lines: list[str], wanted: str | int) -> tuple[int, int] | None:
    headings = _heading_index(lines)
    level_two = [item for item in headings if item["level"] == 2]
    target = None
    if isinstance(wanted, int):
        if 1 <= wanted <= len(level_two):
            target = level_two[wanted - 1]
    else:
        needle = wanted.strip()
        target = next((item for item in level_two if needle in item["title"]), None)
        if target is None:
            target = next((item for item in level_two
                           if needle.lower() in item["title"].lower()), None)
    if target is None:
        return None
    start = target["line"] - 1
    end = len(lines)
    for item in headings:
        if item["line"] - 1 > start and item["level"] <= 2:
            end = item["line"] - 1
            break
    return start, end


def _detect_runtime(root: Path) -> str:
    """按运行身份解析当前 runtime；失败返回空串（不阻断 role 读取）。"""
    try:
        result = crew_identity.resolve_identity(root)
        if result.ok and result.identity is not None:
            return result.identity.runtime
    except Exception:  # noqa: BLE001 - 身份不可解析时按默认顺序
        pass
    return ""


def _resolve_role(name: str, root: Path, runtime: str = "") -> Path:
    """T249：角色文件唯一落点 `.crew/agents/<role>.md`；越界/旧布局给迁移指引。"""
    candidate = Path(name).expanduser()
    if candidate.is_file():
        return candidate.resolve()
    stem = candidate.name[:-3] if candidate.name.endswith(".md") else candidate.name
    stem = re.sub(r"^crew-", "", stem)
    new_path = root / ".crew" / "agents" / f"{stem}.md"
    if new_path.is_file():
        return new_path
    legacy = []
    for pattern in (".claude/agents/crew-{name}.md", ".claude/agents/{name}.md",
                    ".qoder/agents/crew/{name}.md", ".qoder/agents/{name}.md",
                    ".opencode/agent/crew-{name}.md", ".opencode/agent/{name}.md"):
        rel = pattern.format(name=stem)
        if (root / rel).is_file():
            legacy.append(rel)
    if legacy:
        raise FileNotFoundError(
            f"角色文件仍在旧 runtime 布局：{legacy[0]}；"
            "先运行 python3 scripts/init.py --yes 迁移到 .crew/agents/"
        )
    raise FileNotFoundError(
        f"角色文件不存在：{name}（查找 .crew/agents/{stem}.md；"
        "先运行 python3 scripts/init.py --yes 生成/迁移）")


def _compose_role_text(path: Path, root: Path, runtime: str) -> str | None:
    """`.crew/agents/<role>.md` 单份角色源 + 技能基类内存装配（runtime 选择基类）。"""
    try:
        path.resolve().relative_to((root / ".crew" / "agents").resolve())
    except ValueError:
        return None
    try:
        sys.path.insert(0, str(SCRIPT_DIR))
        import dispatch as dispatch_lib
        outcome = dispatch_lib.build_compose(root, path.stem, runtime or None)
    except Exception:  # noqa: BLE001 - 组合失败退回原文件，不阻断读取
        return None
    if not outcome.ok or not outcome.composed_body:
        return None
    base_raw = ""
    if outcome.base_frontmatter:
        base_raw = str(outcome.base_frontmatter.get("raw") or "")
    fm = f"---\n{base_raw}\n---\n" if base_raw else ""
    pointer = (
        f"〔角色真源：.crew/agents/{path.stem}.md；"
        f"下方为技能基类（{outcome.runtime}）+ 项目扩展装配〕\n\n"
    )
    return fm + pointer + outcome.composed_body


def _load_role_text(path: Path, root: Path | None = None,
                    runtime: str = "") -> str:
    text = path.read_text(encoding="utf-8", errors="replace")
    if root is not None:
        composed = _compose_role_text(path, root, runtime)
        if composed is not None:
            return composed
    if "{{include:" not in text:
        return text
    try:
        from template_include import expand_includes
        return expand_includes(text, path.parents[3])
    except Exception:  # noqa: BLE001 - include 展开失败时退回原文，不阻断读取
        return text

def _role_summary(lines: list[str]) -> list[str]:
    body_start, meta = _strip_frontmatter(lines)
    body = lines[body_start:]
    out: list[str] = []
    title = next((line.lstrip("# ").strip() for line in body
                  if line.startswith("# ")), "")
    if title:
        out.append(f"# {title}")
    description = meta.get("description", "")
    if description:
        out.append(f"description: {_clip_chars(description, ROLE_LINE_CHARS)}")
    # 2.2.109/P0：摘要只留 4 条动作 + 3 条职责（含首报/blocked/禁交互），
    # 去掉章节索引与低价值章节；其余按 --section 取原文。
    limits = {"动作清单": 4, "职责边界": 3}
    for section in ("动作清单", "职责边界"):
        bounds = _section_bounds(lines, section)
        if bounds is None:
            continue
        start, end = bounds
        out.append(f"## {section}（L{start + 1}）")
        count = 0
        for raw in lines[start + 1:end]:
            stripped = raw.strip()
            if stripped.startswith(("- ", "* ")) or re.match(r"^\d+\.\s", stripped):
                out.append(_clip_chars(stripped, ROLE_LINE_CHARS))
                count += 1
                if count >= limits[section]:
                    break
    out.append("〔角色文件 .crew/agents/<role>.md（技能基类+项目扩展装配）；先读并按它履职；"
               "按节取：`crew-read.py role <角色> --section <标题>`〕")
    return out


def _cmd_role(args, root: Path) -> int:
    try:
        runtime = args.runtime or _detect_runtime(root)
        path = _resolve_role(args.name, root, runtime)
    except FileNotFoundError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    lines = _load_role_text(path, root, runtime).splitlines()
    headings = _heading_index(lines)
    if args.lines:
        try:
            start, end = (int(part) for part in args.lines.split("-", 1))
        except ValueError:
            print("--lines 格式：A-B（1 起）", file=sys.stderr)
            return 1
        picked = lines[max(0, start - 1): max(0, end)]
        text, truncated = _cap_lines(picked, SECTION_MAX_BYTES, ROLE_POINTER)
    elif args.section:
        wanted: str | int = int(args.section) if args.section.isdigit() else args.section
        bounds = _section_bounds(lines, wanted)
        if bounds is None:
            print(f"未找到章节：{args.section}", file=sys.stderr)
            return 1
        start, end = bounds
        text, truncated = _cap_lines(lines[start:end], SECTION_MAX_BYTES, ROLE_POINTER)
    else:
        text, truncated = _cap_lines(_role_summary(lines), ROLE_MAX_BYTES, ROLE_POINTER)
    payload = {
        "kind": "role", "path": str(path), "file_bytes": _text_bytes("\n".join(lines)),
        "output_bytes": _text_bytes(text), "truncated": truncated,
        "sections": [{"line": item["line"], "title": item["title"]}
                     for item in headings if item["level"] == 2],
    }
    if args.json:
        payload["text"] = text
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(text)
    return 0


def _role_catalog_entries(root: Path) -> list[tuple[str, str]]:
    """扫描技能基类模板与项目 `.crew/agents/*.md`，产出 (role, 一行 description)。"""
    found: dict[str, str] = {}
    skill_root = None
    try:
        configured = crew_config.load_config(root).get("skillRoot")
        if isinstance(configured, str) and configured.strip():
            skill_root = Path(configured).expanduser()
    except (OSError, ValueError):
        skill_root = None
    base_candidates: list[Path] = []
    if skill_root is not None and skill_root.is_dir():
        base_candidates.extend(sorted((skill_root / "templates/agents/claude").glob("*.md")))
    else:
        base_candidates.extend(sorted((SCRIPT_DIR.parent / "templates/agents/claude").glob("*.md")))
    project_candidates = sorted((root / ".crew/agents").glob("*.md"))
    for path in [*base_candidates, *project_candidates]:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        _offset, meta = _strip_frontmatter(lines)
        name = meta.get("name") or (
            path.stem.removeprefix("crew-") if path.stem.startswith("crew-")
            else path.stem)
        if not name or name in found:
            continue
        desc = " ".join(str(meta.get("description") or "").split())
        found[name] = desc or "（无 description）"
    return sorted(found.items())

def _cmd_roles(args, root: Path) -> int:
    entries = _role_catalog_entries(root)
    lines = ["# 可调用角色清单（名 + 一句话描述；按需派单，不读其他角色正文）"]
    lines.extend(
        f"- {name}: {_clip_chars(desc, ROLE_LINE_CHARS)}"
        for name, desc in entries)
    lines.append("〔派单/查角色清单用 `crew-read.py roles`；"
                 "按需取段用 `crew-read.py role <本角色>`〕")
    text, truncated = _cap_lines(lines, ROLES_MAX_BYTES, ROLES_POINTER)
    if args.json:
        print(json.dumps({
            "kind": "roles", "roles": [
                {"name": name, "description": _clip_chars(desc, ROLE_LINE_CHARS)}
                for name, desc in entries],
            "output_bytes": _text_bytes(text), "truncated": truncated,
            "text": text}, ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(text)
    return 0


def _references_dir(root: Path) -> Path | None:
    candidates = [root / "references"]
    try:
        skill_root = crew_config.load_config(root).get("skillRoot")
        if isinstance(skill_root, str) and skill_root.strip():
            candidates.append(Path(skill_root).expanduser() / "references")
    except (OSError, ValueError):
        pass
    candidates.append(SCRIPT_DIR.parent / "references")
    return next((path for path in candidates if path.is_dir()), None)


def _heading_for(lines: list[str], index: int) -> str:
    for position in range(index, -1, -1):
        match = HEADING_RE.match(lines[position])
        if match:
            return match.group(2).strip()
    return ""


def _rule_id_matches(query: str, lines: list[str]) -> list[tuple[int, int, int]]:
    """规则编号匹配 → (rank, 行号, 标题层级)。rank 0=标题以编号开头（正文唯一），
    1=标题含编号，2=加粗条目以编号开头；正文顺带提及不收录，避免命中别处引用。"""
    direct = re.compile(rf"^{re.escape(query)}(?![0-9])", re.IGNORECASE)
    bold = re.compile(rf"^\s*(?:-\s*)?\*\*{re.escape(query)}(?![0-9])", re.IGNORECASE)
    anywhere = re.compile(
        rf"(?<![A-Za-z0-9.]){re.escape(query)}(?![0-9])", re.IGNORECASE)
    found: list[tuple[int, int, int]] = []
    for index, line in enumerate(lines):
        match = HEADING_RE.match(line)
        if match:
            title = match.group(2).strip()
            if direct.search(title):
                found.append((0, index, len(match.group(1))))
            elif anywhere.search(title):
                found.append((1, index, len(match.group(1))))
            continue
        if bold.match(line):
            found.append((2, index, 7))
    return found


def _rule_id_excerpt(lines: list[str], start: int, level: int) -> list[str]:
    end = len(lines)
    if level <= 6:
        for index in range(start + 1, len(lines)):
            match = HEADING_RE.match(lines[index])
            if match and len(match.group(1)) <= level:
                end = index
                break
    else:  # 加粗条目：到下一个加粗条目/标题为止，最多 20 行
        for index in range(start + 1, min(len(lines), start + 21)):
            if lines[index].lstrip().startswith(("- **", "**")) or HEADING_RE.match(lines[index]):
                end = index
                break
    return lines[start:end]


def _cmd_rule(args, root: Path) -> int:
    folder = _references_dir(root)
    if folder is None:
        print("未找到 references 目录（检查 .crew/orchestration.json skillRoot）", file=sys.stderr)
        return 1
    query = args.query.strip()
    is_id = bool(re.fullmatch(r"[A-Za-z]{1,4}\d+(?:\.\d+)?", query))
    ranked: list[tuple[int, Path, int, int]] = []
    for path in sorted(folder.glob("*.md")):
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        if is_id:
            for rank, index, level in _rule_id_matches(query, lines):
                ranked.append((rank, path, index, level))
        else:
            for index, line in enumerate(lines):
                if query.lower() in line.lower():
                    ranked.append((2, path, index, 7))
    ranked.sort(key=lambda item: (item[0], item[1].name, item[2]))
    matches: list[dict] = []
    for _rank, path, index, level in ranked[:5]:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        excerpt = _rule_id_excerpt(lines, index, level or 8)
        if excerpt and HEADING_RE.match(excerpt[0]):
            excerpt = excerpt[1:]
        matches.append({
            "file": path.name, "line": index + 1,
            "heading": _heading_for(lines, index),
            "excerpt": "\n".join(excerpt),
        })
    if not matches:
        print(f"未命中：{query}", file=sys.stderr)
        return 1
    lines_out = [f"# 规则检索：{query}"]
    clipped = False
    for item in matches:
        lines_out.append(f"## {item['file']}:{item['line']} {item['heading']}")
        for raw in item["excerpt"].splitlines():
            line, line_clipped = _clip_bytes(raw, 600)
            lines_out.append(line)
            clipped = clipped or line_clipped
    text, truncated = _cap_lines(lines_out, RULE_MAX_BYTES, RULE_POINTER)
    truncated = truncated or clipped
    if args.json:
        capped = [{**item, "excerpt": _clip_bytes(item["excerpt"], 600)[0]}
                  for item in matches[:5]]
        print(json.dumps({"kind": "rule", "query": query, "output_bytes": _text_bytes(text),
                          "truncated": truncated, "matches": capped},
                         ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(text)
    return 0


def _load_module(name: str, filename: str):
    path = SCRIPT_DIR / filename
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _parse_since(value: str | None) -> datetime | None:
    if not value:
        return None
    match = SINCE_RE.match(value.strip())
    now = datetime.now().astimezone()
    if match:
        amount = int(match.group(1))
        unit = match.group(2)
        delta = {"s": timedelta(seconds=amount), "m": timedelta(minutes=amount),
                 "h": timedelta(hours=amount), "d": timedelta(days=amount)}[unit]
        return now - delta
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone()
    except ValueError:
        raise ValueError(f"--since 只收 24h/7d 或 ISO 时间：{value}") from None


def _receipt_ts(receipt: dict) -> datetime | None:
    value = str(receipt.get("ts") or "")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone()
    except ValueError:
        return None


def _cmd_receipt(args, root: Path) -> int:
    try:
        cutoff = _parse_since(args.since)
    except ValueError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    try:
        folder = crew_paths.crew_dir(root)
    except crew_paths.CrewPathsError as exc:
        print(f"crew 目录不可用：{exc}", file=sys.stderr)
        return 3
    msg = _load_module("crew_read_msg", "crew-msg.py")
    receipts = msg.list_receipts(folder, status=args.status)
    if args.agent:
        receipts = [item for item in receipts if item.get("from") == args.agent]
    if cutoff is not None:
        receipts = [item for item in receipts
                    if _receipt_ts(item) is None or _receipt_ts(item) >= cutoff]
    receipts.sort(key=lambda item: str(item.get("ts", "")), reverse=True)
    rows: list[str] = []
    for item in receipts[:10]:
        summary = _clip_chars(str(item.get("summary") or ""), 60)
        rows.append(_clip_chars(
            f"- {str(item.get('ts', ''))[:16].replace('T', ' ')} "
            f"{item.get('status')} {item.get('from')} {item.get('task')}: {summary}", 160))
    counts: dict[str, int] = {}
    tasks: dict[str, int] = {}
    for item in receipts:
        counts[str(item.get("status"))] = counts.get(str(item.get("status")), 0) + 1
        tasks[str(item.get("task"))] = tasks.get(str(item.get("task")), 0) + 1
    head = (f"# 回执摘要（{args.since or '全部'}，共 {len(receipts)} 条；"
            + " ".join(f"{key}={value}" for key, value in sorted(counts.items())) + "）")
    lines_out = [head, *rows]
    text, truncated = _cap_lines(lines_out, RECEIPT_MAX_BYTES, RECEIPT_POINTER)
    if args.json:
        print(json.dumps({"kind": "receipt", "count": len(receipts), "status_counts": counts,
                          "task_counts": tasks, "output_bytes": _text_bytes(text),
                          "truncated": truncated,
                          "receipts": [
                              {key: (_clip_chars(str(item.get(key) or ""), 120)
                                     if key == "summary" else item.get(key))
                               for key in ("receipt_id", "ts", "status", "from",
                                           "task", "summary")}
                              for item in receipts[:10]]}, ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(text)
    return 0


def _evidence_dirs(root: Path) -> list[Path]:
    dirs = [root / "docs/evidence"]
    planning = root / ".planning"
    if planning.is_dir():
        dirs.extend(sorted(path for path in planning.glob("*/evidence") if path.is_dir()))
    return [path for path in dirs if path.is_dir()]


def _file_summary(path: Path) -> dict:
    digest = hashlib.sha256()
    first = ""
    size = 0
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            digest.update(chunk)
            size += len(chunk)
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            first = next((line.strip() for line in handle if line.strip()), "")
    except OSError:
        first = ""
    return {"path": str(path), "size": size, "sha256": digest.hexdigest(),
            "first_line": _clip_chars(first, 160)}


def _find_reuse(root: Path, summary: dict) -> list[str]:
    reused: list[str] = []
    checked = 0
    for folder in _evidence_dirs(root):
        for path in folder.rglob("*"):
            if not path.is_file() or path.resolve() == Path(summary["path"]).resolve():
                continue
            try:
                if path.stat().st_size != summary["size"]:
                    continue
                checked += 1
                if checked > 300:
                    break
                if _file_summary(path)["sha256"] == summary["sha256"]:
                    reused.append(path.relative_to(root).as_posix())
            except OSError:
                continue
    return reused[:5]


def _cmd_evidence(args, root: Path) -> int:
    target = Path(args.target).expanduser()
    if not target.is_absolute():
        relative = Path(args.target)
        target = relative if relative.is_file() else root / relative
    if target.is_file():
        summary = _file_summary(target)
        reused = _find_reuse(root, summary)
        lines_out = ["# 证据摘要",
                     f"- 路径：{target}",
                     f"- 大小：{summary['size']} 字节",
                     f"- 首行：{summary['first_line'] or '（空）'}",
                     f"- sha256：{summary['sha256']}",
                     "- 复用：" + ("；".join(reused) if reused else "未发现同哈希副本")]
        payload = {"kind": "evidence", **summary, "reused": reused}
    else:
        query = args.target
        matches: list[str] = []
        for folder in _evidence_dirs(root):
            for path in sorted(folder.rglob("*")):
                if not path.is_file():
                    continue
                if query.lower() not in path.name.lower() and query.lower() not in path.as_posix().lower():
                    continue
                try:
                    info = _file_summary(path)
                except OSError:
                    continue
                matches.append(f"- {path.relative_to(root).as_posix()} "
                               f"{info['size']}B 首行：{info['first_line'] or '（空）'}")
                if len(matches) >= 8:
                    break
            if len(matches) >= 8:
                break
        lines_out = [f"# 证据摘要：{query}（{len(matches)} 条）", *matches]
        payload = {"kind": "evidence", "query": query, "matches": matches}
    text, truncated = _cap_lines(lines_out, EVIDENCE_MAX_BYTES, EVIDENCE_POINTER)
    if args.json:
        payload.update({"output_bytes": _text_bytes(text), "truncated": truncated})
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(text)
    return 0


def _cmd_agents(args, root: Path) -> int:
    """本仓/本工位 agent 摘要（复用 preflight.check_agents，≤1KB）。"""
    pf = _load_module("crew_read_preflight", "crew-preflight.py")
    check = pf.check_agents(root)
    lines = [str(check.get("value") or "-")]
    detail = str(check.get("detail") or "").strip()
    if detail:
        lines.extend(detail.splitlines())
    text, truncated = _cap_lines(lines, AGENTS_MAX_BYTES, AGENTS_POINTER)
    payload = {"kind": "agents", "available": check.get("available"),
               "value": check.get("value"), "detail": check.get("detail"),
               "output_bytes": _text_bytes(text), "truncated": truncated}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(text)
    return 0 if check.get("available") else 3


def _task_rows(ps, root: Path) -> tuple[list[str], dict]:
    cfg = ps.load_config(root)
    plans = ps.load_plans(root)
    portfolio = next((plan for plan in plans
                      if fnmatch.fnmatch(plan.path.parent.name, cfg["portfolioMatch"])), None)
    streams = ps._ordered_active_streams(plans, portfolio)
    names = {plan.rel: name for name, plan in streams}
    rows: list[str] = []
    for name, plan in streams[:5]:
        rows.append(_clip_chars(
            f"{name} {plan.complete}/{plan.total} {ps._next_step_pick(plan) or '—'}",
            TASK_LINE_CHARS))
    captain = (ps._captain_lines(plans, portfolio, cfg["backlog"]["captainPrefix"], names)
               if portfolio is not None else [])
    rows.extend(_clip_chars(line, TASK_LINE_CHARS) for line in captain[:3])
    progress = ps._recent_progress(ps._progress_path(root, cfg), count=2, by_time=True)
    rows.extend(_clip_chars(f"进展 {line}", TASK_LINE_CHARS) for line in progress[:2])
    counts = {"streams": len(streams), "captain": len(captain)}
    return rows[:TASK_MAX_ITEMS], counts


def _task_groups(rows: list[str], counts: dict) -> list[tuple[str, list[str]]]:
    """任务三视图分组：活跃流 ≤5 / 待 Captain ≤3 / 最近进展余下，总行数 ≤10。"""
    stream_count = min(counts["streams"], 5)
    captain_count = min(counts["captain"], 3)
    progress_count = max(0, TASK_MAX_ITEMS - stream_count - captain_count)
    return [
        ("活跃流", rows[:stream_count]),
        ("待 Captain", rows[stream_count:stream_count + captain_count]),
        ("最近进展", rows[stream_count + captain_count:
                          stream_count + captain_count + progress_count]),
    ]


def _cmd_task(args, root: Path) -> int:
    ps = _load_module("crew_read_plan_status", "plan-status.py")
    rows, counts = _task_rows(ps, root)
    groups = _task_groups(rows, counts)
    lines_out = ["# 任务速览"]
    for title, group in groups:
        lines_out.append(f"## {title}")
        lines_out.extend(f"- {row}" for row in group or ["无"])
    text, truncated = _cap_lines(lines_out, TASK_MAX_BYTES, TASK_POINTER)
    if args.json:
        print(json.dumps({"kind": "task", "counts": counts, "rows": rows,
                          "groups": {title: group for title, group in groups},
                          "output_bytes": _text_bytes(text), "truncated": truncated},
                         ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(text)
    return 0


HANDOFF_MAX_BYTES = 2048
HANDOFF_POINTER = ("〔已截断：`plan-status.py --handover` / `crew-msg.py todo` / "
                   "`crew_taskstate.py` 取全量〕")


def _guard_handoff_line(crew_dir: Path) -> str:
    fields: dict[str, str] = {}
    try:
        for line in (crew_dir / "guard.handoff").read_text(
                encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep:
                fields[key.strip()] = value.strip()
    except OSError:
        pass
    if fields:
        return (f"guard {fields.get('phase', '—')}/{fields.get('result', '—')} "
                f"继任={fields.get('new') or '—'}")
    try:
        pid = (crew_dir / "guard.lock").read_text(encoding="utf-8").strip()
    except OSError:
        pid = ""
    return f"guard pid={pid or '—'}"


def _handoff_receipts(crew_dir: Path) -> tuple[list[str], int]:
    cm = _load_module("crew_read_crew_msg", "crew-msg.py")
    try:
        read_map, _warning = cm.load_read_cursor(crew_dir)
        receipts = cm.list_receipts(crew_dir)
    except Exception:  # noqa: BLE001 - 交接包降级，不拖垮
        return [], 0
    actionable = [
        item for item in receipts
        if item.get("receipt_id") not in read_map
        or item.get("status") in ("blocked", "captain")
    ]
    actionable.sort(key=lambda item: str(item.get("ts", "")), reverse=True)
    lines = [f"{item.get('status')} {item.get('task')} "
             f"§{item.get('receipt_id')}" for item in actionable[:3]]
    return lines, len(actionable)


def _handoff_plans(root: Path) -> tuple[list[str], list[str]]:
    ps = _load_module("crew_read_handoff_ps", "plan-status.py")
    cfg = ps.load_config(root)
    plans = ps.load_plans(root)
    portfolio = next((plan for plan in plans
                      if fnmatch.fnmatch(plan.path.parent.name,
                                         cfg["portfolioMatch"])), None)
    if portfolio is None:
        return [], []
    streams = ps._ordered_active_streams(plans, portfolio)
    names = {plan.rel: name for name, plan in streams}
    stream_lines = [
        _clip_chars(f"{name} {plan.complete}/{plan.total} "
                    f"{ps._next_step_pick(plan) or '—'}", TASK_LINE_CHARS)
        for name, plan in streams[:3]
    ]
    captain = ps._captain_lines(plans, portfolio,
                                cfg["backlog"]["captainPrefix"], names)
    return stream_lines, captain[:3]


def _handoff_in_flight(root: Path) -> list[str]:
    try:
        ts = _load_module("crew_read_handoff_ts", "crew_taskstate.py")
        crew_dir = crew_paths.crew_dir(root)
        rows = ts.in_flight(crew_dir)[:3]
    except Exception:  # noqa: BLE001 - 在途段降级
        return []
    return [f"{row.get('task')} @ {row.get('agent')}" for row in rows]


def _boot_digest_text(root: Path) -> str:
    """T204-E：同一入口内取 plan-status --digest --boot（≤8KB）。"""
    script = Path(__file__).resolve().parent / "plan-status.py"
    try:
        proc = subprocess.run(
            [sys.executable, str(script), "--digest", "--boot", "--root", str(root)],
            capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        return "（plan-status 启动摘要不可用）\n"
    if proc.returncode != 0:
        return f"（plan-status 退出码 {proc.returncode}）\n"
    return proc.stdout


def _cmd_handoff(args, root: Path) -> int:
    """T184：≤2KB 交接包（活跃流/待处置回执/在途/guard/未决）。"""
    try:
        crew_dir = crew_paths.crew_dir(root)
    except crew_paths.CrewPathsError:
        crew_dir = root / ".crew" / "runtime"
    stream_lines, captain = _handoff_plans(root)
    receipt_lines, receipt_count = _handoff_receipts(crew_dir)
    lines = ["# 交接包（≤2KB）", "## 活跃流"]
    lines += [f"- {line}" for line in stream_lines] or ["- 无"]
    lines.append(f"## 待处置回执（{receipt_count} 条）")
    lines += [f"- {line}" for line in receipt_lines] or ["- 无"]
    lines.append("## 在途")
    lines += [f"- {line}" for line in _handoff_in_flight(root)] or ["- 无"]
    lines.append("## guard")
    lines.append(f"- {_guard_handoff_line(crew_dir)}")
    lines.append("## 未决")
    lines += [f"- {_clip_chars(line, TASK_LINE_CHARS)}" for line in captain] or ["- 无"]
    text, truncated = _cap_lines(lines, HANDOFF_MAX_BYTES, HANDOFF_POINTER)
    boot = (_boot_digest_text(root)
            if getattr(args, "with_boot", False) else "")
    if args.json:
        payload = {"kind": "handoff", "text": text,
                   "output_bytes": _text_bytes(text),
                   "truncated": truncated}
        if boot:
            payload["boot"] = boot
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(text)
        if boot:
            sys.stdout.write("\n## 启动摘要（plan-status --digest --boot）\n")
            sys.stdout.write(boot)
    return 0


HISTORY_MAX_BYTES = 2048
HISTORY_POINTER = "〔已截断：`crew-read.py history <关键词> --all` 看全量〕"
HISTORY_LIMITS = {"commits": 6, "plans": 6, "receipts": 4}
HISTORY_SKIP_DIRS = {"_archive", "node_modules", ".git", "__pycache__"}


def _history_commits(root: Path, query: str, limit: int | None) -> list[str]:
    """git log --all --grep 命中（sha/日期/标题），非 git 或失败返回空。"""
    argv = ["git", "-C", str(root), "log", "--all", "--date=short",
            "--pretty=format:%h %ad %s", "--regexp-ignore-case",
            "--fixed-strings", f"--grep={query}"]
    if limit:
        argv.append(f"-n{limit}")
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def _history_plan_hits(root: Path, query: str, limit: int | None) -> list[str]:
    """`.planning` 与 `需求*/**/*.md` 关键词命中（path:line + 片段）。"""
    needle = query.casefold()
    bases = [root / ".planning", *sorted(root.glob("需求*"))]
    hits: list[str] = []
    for base in bases:
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.md")):
            if any(part in HISTORY_SKIP_DIRS for part in path.parts):
                continue
            try:
                if path.stat().st_size > 512 * 1024:
                    continue
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for number, line in enumerate(lines, 1):
                if needle not in line.casefold():
                    continue
                hits.append(
                    f"{path.relative_to(root).as_posix()}:{number} {line.strip()[:120]}")
                if limit and len(hits) >= limit:
                    return hits
    return hits


def _history_receipts(root: Path, query: str, limit: int | None) -> list[str]:
    """crew inbox 回执命中（receipt_id/from/status/task → 路径）。"""
    try:
        inbox = crew_paths.crew_dir(root) / "inbox"
    except crew_paths.CrewPathsError:
        return []
    if not inbox.is_dir():
        return []
    needle = query.casefold()
    hits: list[str] = []
    for path in sorted(inbox.glob("*.json"), reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        text = " ".join(
            json.dumps(data.get(key, ""), ensure_ascii=False)
            for key in ("task", "summary", "findings", "evidence",
                        "changed_files", "commit", "worktree", "branch"))
        if needle not in text.casefold():
            continue
        hits.append(
            f"{data.get('receipt_id', path.stem)} {data.get('from', '?')} "
            f"[{data.get('status', '?')}] {data.get('task', '?')} → "
            f"{path.relative_to(root).as_posix()}")
        if limit and len(hits) >= limit:
            break
    return hits


def _cmd_history(args, root: Path) -> int:
    """T195：按关键词查历史（commits/工单 plan/回执）；默认 ≤2KB，--all 全量。"""
    query = args.query.strip()
    limits = None if args.all else HISTORY_LIMITS
    commits = _history_commits(root, query, limits and limits["commits"])
    plans = _history_plan_hits(root, query, limits and limits["plans"])
    receipts = _history_receipts(root, query, limits and limits["receipts"])
    lines = [f"# 历史感知：{query}"
             f"（commit {len(commits)} / 工单plan {len(plans)} / 回执 {len(receipts)}）"]
    lines.append("## 相关 commit")
    lines += [f"- {line}" for line in commits] or ["- 未命中"]
    lines.append("## 相关工单/plan")
    lines += [f"- {line}" for line in plans] or ["- 未命中"]
    lines.append("## 相关回执/证据")
    lines += [f"- {line}" for line in receipts] or ["- 未命中"]
    if commits or plans or receipts:
        lines.append("- 引用上述 sha/路径到首报；未命中不等于未开发。")
    else:
        lines.append("- 未命中不等于未开发：换关键词、用 `--all`，或查会话记录/需求目录。")
    if limits:
        text, truncated = _cap_lines(lines, HISTORY_MAX_BYTES, HISTORY_POINTER)
    else:
        text = "\n".join(lines) + "\n"
        truncated = False
    if args.json:
        print(json.dumps({"kind": "history", "query": query, "text": text,
                          "commits": commits, "plans": plans, "receipts": receipts,
                          "output_bytes": _text_bytes(text),
                          "truncated": truncated}, ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(text)
    return 0


def _common_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--root", help="目标仓根（默认 cwd 向上找 .planning）")
    parser.add_argument("--json", action="store_true", help="JSON 输出（含体积/截断标记）")
    return parser


def build_parser() -> argparse.ArgumentParser:
    common = _common_parser()
    parser = argparse.ArgumentParser(
        prog="crew-read.py",
        description="统一读入口：角色/规则/回执/证据/任务摘要（全部只读，超限给指针）。",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    role = sub.add_parser("role", parents=[common], help="角色摘要 + 章节索引")
    role.add_argument("name", help="角色名（builder/crew-builder）或角色文件路径")
    role.add_argument("--section", help="按章节标题或序号（1 起）取原文片段")
    role.add_argument("--lines", help="按行号取片段：A-B（1 起）")
    role.add_argument("--runtime", choices=ROLE_RUNTIMES,
                      help="按运行时选角色变体（缺省按身份解析，失败按 claude 优先）")
    role.set_defaults(func=_cmd_role)

    roles = sub.add_parser("roles", parents=[common],
                           help="可调用角色清单（名 + 一句话描述，≤2KB）")
    roles.set_defaults(func=_cmd_roles)

    rule = sub.add_parser("rule", parents=[common], help="规则编号/关键词检索")
    rule.add_argument("query", help="规则编号（R2/D7/VR5）或关键词")
    rule.set_defaults(func=_cmd_rule)

    receipt = sub.add_parser("receipt", parents=[common], help="回执摘要")
    receipt.add_argument("--since", help="时间窗：24h/7d/30m 或 ISO 时间")
    receipt.add_argument("--agent", help="只列该 from 的回执")
    receipt.add_argument("--status", choices=("done", "blocked", "captain"))
    receipt.set_defaults(func=_cmd_receipt)

    evidence = sub.add_parser("evidence", parents=[common], help="证据摘要/复用检测")
    evidence.add_argument("target", help="证据文件路径或 task ID/关键词")
    evidence.set_defaults(func=_cmd_evidence)

    agents = sub.add_parser("agents", parents=[common],
                            help="本仓/本工位 agent 摘要（≤1KB）")
    agents.set_defaults(func=_cmd_agents)

    task = sub.add_parser("task", parents=[common], help="任务三视图（活跃流/待 Captain/最近进展）")
    task.set_defaults(func=_cmd_task)

    handoff = sub.add_parser("handoff", parents=[common],
                             help="交接包（活跃流/待处置回执/在途/guard/未决，≤2KB）")
    handoff.add_argument(
        "--with-boot", action="store_true",
        help="T204-E：在同一命令内追加 plan-status.py --digest --boot（≤8KB）")
    handoff.set_defaults(func=_cmd_handoff)

    history = sub.add_parser("history", parents=[common],
                             help="按关键词查历史（commits/工单 plan/回执，≤2KB）")
    history.add_argument("query", help="功能名/关键词（如「询价技能」）")
    history.add_argument("--all", action="store_true", help="全量输出（不截断）")
    history.set_defaults(func=_cmd_history)
    return parser


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    started = time.monotonic()
    args = build_parser().parse_args(argv)
    root = _resolve_root(args.root)
    rc = args.func(args, root)
    crew_config.debug_event(root, "crew-read.py", raw_argv, rc=rc,
                            started=started)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
