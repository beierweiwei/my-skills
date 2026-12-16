#!/usr/bin/env python3
"""合并点前秒级静态门：长度 / 规则索引同步 / 受影响测试 / lint 三模式（T174）。

T178：长度门支持既有超限基线 `tools/premerge_baseline.json`——基线内文件按
`cap` 比较（只冻结现状，不防改基线），不在基线的文件/函数仍按 1000/80 原规矩。
`--init-baseline` 为一次性工具：扫描当前超限项写入基线（随代码 commit）。

设计（四项）：
- 架构分层：CLI（main）→ 变更收集（git）→ 四个独立 gate 函数 → 聚合 rc；
  不直连 dispatch/guard，只读技能仓。
- 流程设计：`--base <commit>`（默认 master）对比工作区（含未跟踪文件）得到变更清单，
  逐门检查并输出 pass/fail 清单；任何门红即 rc=1，环境/参数不可用 rc=2。
- 模块划分：gate_length（基线 cap + 复用 crew-lint 预算 + AST 函数长度）、
  gate_rule_sync（crew-lint 的 rule-ref/index/rule-id/ticket.slim 结果）、
  gate_affected_tests（变更文件 → 测试命名启发式 → 定向跑）、gate_lint_modes（三模式全绿）。
- 编码原则：单门单一职责、依赖注入（lint_runner/test_runner/baseline）便于单测；
  只读不写文件（`--init-baseline` 除外）；外部命令失败显式报「无法运行」，不静默吞错。

输出：每门一行 `<pass|fail> <门> <说明>`；`--json` 输出结构化结果且不写文件。
退出码：0 全绿；1 有红；2 无法运行（非 git 仓 / base 无效 / 技能根缺失 / 基线缺失或格式坏）。
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from crew_cli.admin.crew_lint.core import BUDGETS  # noqa: E402  复用 crew-lint 行数预算

SCRIPT_ROOT = Path(__file__).resolve().parent.parent
FUNC_LIMIT = 80          # 与 test_s12d_function_lengths 同口径
FILE_LIMIT = 1000        # 项目红线：单文件 >1000 行必须拆分
BASELINE_NAME = "premerge_baseline.json"  # T178：既有超限项冻结清单（只读）
SCAN_SKIP = {".git", "__pycache__", "node_modules", ".venv", "venv", ".planning"}
RULE_SYNC_RULES = ("rule-ref", "index", "rule-id", "ticket.slim")
LINT_LINE = re.compile(r"^(?P<rel>[^:]+):(?P<line>\d+): (?P<rule>[^:(]+): (?P<msg>.*)$")
LINT_WARN_LINE = re.compile(r"^(?P<rel>[^:]+):(?P<line>\d+): warn\((?P<rule>[^)]+)\): (?P<msg>.*)$")


class CannotRun(RuntimeError):
    """环境或参数不可用，对应 rc=2。"""


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 - 参数列表固定，不经 shell
        ["git", "-C", str(repo), *args],  # noqa: S607 - PATH 中 git
        capture_output=True, text=True,
    )


def repo_root_of(start: Path) -> Path:
    proc = _git(start, "rev-parse", "--show-toplevel")
    if proc.returncode != 0:
        raise CannotRun(f"不是 git 仓库：{start}（{proc.stderr.strip()}）")
    return Path(proc.stdout.strip())


def collect_changed(repo: Path, base: str) -> list[str]:
    """相对 base 的变更（已提交 + 工作区）并补未跟踪文件；repo 相对路径。"""
    diff = _git(repo, "diff", "--name-only", base)
    if diff.returncode != 0:
        raise CannotRun(f"base 无效或 git diff 失败：{base}（{diff.stderr.strip()}）")
    untracked = _git(repo, "ls-files", "--others", "--exclude-standard")
    if untracked.returncode != 0:
        raise CannotRun(f"git ls-files 失败：{untracked.stderr.strip()}")
    names = diff.stdout.splitlines() + untracked.stdout.splitlines()
    return sorted({name for name in names if name})


def baseline_path(root: Path) -> Path:
    return root / "tools" / BASELINE_NAME


def load_baseline(root: Path) -> dict:
    """读取既有超限基线；缺失/不可读/字段非法一律 CannotRun（rc=2，fail-closed）。

    返回 {"file": {path: cap}, "function": {(path, name): cap}}。不校验基线是否
    被改、不读 base 历史——基线随代码 commit，改动走正常评审（T178 口径）。
    """
    path = baseline_path(root)
    if not path.is_file():
        raise CannotRun(
            f"长度门基线缺失：{path}（先跑 --init-baseline 生成并随代码提交）")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CannotRun(f"长度门基线不可读：{path}（{exc}）") from exc
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise CannotRun(f"长度门基线格式非法（缺 items 数组）：{path}")
    file_caps: dict[str, int] = {}
    func_caps: dict[tuple[str, str], int] = {}
    for item in items:
        if not isinstance(item, dict):
            raise CannotRun(f"长度门基线条目非法：{item!r}")
        rel = str(item.get("path") or "").strip()
        kind = item.get("kind")
        cap = item.get("cap")
        if (not rel or kind not in ("file", "function")
                or not isinstance(cap, int) or isinstance(cap, bool) or cap <= 0):
            raise CannotRun(f"长度门基线条目字段非法：{item!r}")
        if kind == "file":
            file_caps[rel] = cap
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            raise CannotRun(f"长度门函数条目缺 name：{item!r}")
        func_caps[(rel, name)] = cap
    return {"file": file_caps, "function": func_caps}


def _iter_py(root: Path):
    for path in sorted(root.rglob("*.py")):
        if any(part in SCAN_SKIP for part in path.parts):
            continue
        yield path


def scan_baseline(root: Path) -> list[dict]:
    """扫描当前既有超限项（文件 >1000、函数 >80），确定性排序。"""
    items: list[dict] = []
    for path in _iter_py(root):
        rel = path.relative_to(root).as_posix()
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lines = len(text.splitlines())
        if lines > FILE_LIMIT:
            items.append({"path": rel, "kind": "file", "name": "", "cap": lines})
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                length = node.end_lineno - node.lineno + 1
                if length > FUNC_LIMIT:
                    items.append({"path": rel, "kind": "function",
                                  "name": node.name, "cap": length})
    items.sort(key=lambda item: (item["path"], item["kind"], item["name"]))
    return items


def write_baseline(root: Path, items: list[dict] | None = None) -> tuple[Path, int]:
    """把基线写入 skills/tools/premerge_baseline.json（一次性工具）。"""
    entries = scan_baseline(root) if items is None else list(items)
    path = baseline_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"items": entries}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    return path, len(entries)


def _skill_rel(path: Path, skill_root: Path) -> str:
    try:
        return path.relative_to(skill_root).as_posix()
    except ValueError:
        return ""


def _file_failure(rel: str, skill_rel: str, lines: int, file_caps: dict) -> str | None:
    cap = file_caps.get(skill_rel)
    if cap is not None:
        if lines > cap:
            return f"{rel} 文件 {lines} 行 > 基线 cap {cap}"
        return None
    if lines > FILE_LIMIT:
        return f"{rel} 文件 {lines} 行 > {FILE_LIMIT}"
    return None


def _function_failures(rel: str, skill_rel: str, tree: ast.AST,
                       func_caps: dict) -> list[str]:
    failures: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        length = node.end_lineno - node.lineno + 1
        cap = func_caps.get((skill_rel, node.name))
        if cap is not None:
            if length > cap:
                failures.append(f"{rel}:{node.name} 函数 {length} 行 > 基线 cap {cap}")
        elif length > FUNC_LIMIT:
            failures.append(f"{rel}:{node.name} 函数 {length} 行 > {FUNC_LIMIT}")
    return failures


def gate_length(repo: Path, skill_root: Path, changed: list[str],
                baseline: dict | None = None) -> list[str]:
    """变更文件：基线 cap（T178）或新文件 1000/80；模板预算（crew-lint BUDGETS）。"""
    caps = baseline if baseline is not None else load_baseline(skill_root)
    file_caps = caps.get("file", {})
    func_caps = caps.get("function", {})
    failures: list[str] = []
    budgets = dict(BUDGETS)
    for rel in changed:
        path = repo / rel
        if not path.is_file():
            continue
        skill_rel = _skill_rel(path, skill_root)
        if skill_rel in budgets:
            lines = len(path.read_text(encoding="utf-8", errors="replace").splitlines())
            if lines > budgets[skill_rel]:
                failures.append(f"{skill_rel} 行数 {lines} 超预算 {budgets[skill_rel]}")
        if path.suffix != ".py":
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        miss = _file_failure(rel, skill_rel, len(text.splitlines()), file_caps)
        if miss:
            failures.append(miss)
        try:
            tree = ast.parse(text)
        except SyntaxError as exc:
            failures.append(f"{rel} 语法错误：{exc}")
            continue
        failures += _function_failures(rel, skill_rel, tree, func_caps)
    return failures


def default_lint_runner(skill_root: Path, args: list[str]) -> tuple[int, str]:
    proc = subprocess.run(  # noqa: S603 - 参数列表固定
        [sys.executable, "-m", "crew_cli", "skill-lint", "--root",
         str(skill_root), *args],
        capture_output=True, text=True,
        env={**os.environ, "PYTHONPATH": str(skill_root)},
    )
    return proc.returncode, proc.stdout + proc.stderr


def gate_rule_sync(skill_root: Path, lint_runner=default_lint_runner) -> list[str]:
    """规则编号/索引/工单预算相关失败（crew-lint 子集）。

    crew-lint 有两类输出：错误 `<rel>:<line>: <rule>: <msg>` 与告警
    `<rel>:<line>: warn(<rule>): <msg>`；告警里的 ticket.slim 同样计失败
    （工单超行不阻断 crew-lint，但合并门必须拦）。
    """
    rc, output = lint_runner(skill_root, [])
    if rc == 3:
        return [f"crew-lint 无法运行：{output.strip()[-300:]}"]
    hits: list[str] = []
    for line in output.splitlines():
        match = LINT_WARN_LINE.match(line.strip()) or LINT_LINE.match(line.strip())
        if match and match.group("rule").strip() in RULE_SYNC_RULES:
            hits.append(line.strip())
    return hits


def _token(rel: str) -> str:
    stem = Path(rel).stem.lower()
    stem = re.sub(r"^crew[-_]", "", stem)
    return re.sub(r"[^a-z0-9]", "", stem)


def map_tests(skill_root: Path, changed: list[str]) -> dict[str, list[str]]:
    """变更文件 → 名称含同一 token 的测试文件（简单命名启发式）。"""
    tests = sorted((skill_root / "tests").glob("test_*.py"))
    indexed = [(test.name, _token(test.name)) for test in tests]
    mapping: dict[str, list[str]] = {}
    for rel in changed:
        token = _token(rel)
        if len(token) < 4:
            continue
        matched = [name for name, test_token in indexed if token in test_token]
        if matched:
            mapping[rel] = matched
    return mapping


def default_test_runner(skill_root: Path, test_names: list[str]) -> tuple[int, str]:
    outputs: list[str] = []
    for name in test_names:
        proc = subprocess.run(  # noqa: S603 - 参数列表固定
            [sys.executable, "-m", "unittest", "discover",
             "-s", "tests", "-t", "tests", "-p", name],
            cwd=skill_root, capture_output=True, text=True,
        )
        outputs.append(f"$ {name}\n{proc.stdout}{proc.stderr}")
        if proc.returncode != 0:
            return proc.returncode, "\n".join(outputs)
    return 0, "\n".join(outputs)


def gate_affected_tests(skill_root: Path, changed: list[str],
                        test_runner=default_test_runner) -> tuple[list[str], list[str]]:
    mapping = map_tests(skill_root, changed)
    if not mapping:
        return [], ["无变更文件可映射到测试（仅文档/无同名词测试）"]
    unique = sorted({name for names in mapping.values() for name in names})
    rc, output = test_runner(skill_root, unique)
    notes = [f"{rel} → {', '.join(names)}" for rel, names in sorted(mapping.items())]
    if rc != 0:
        tail = "\n".join(output.strip().splitlines()[-8:])
        return [f"定向测试失败：{tail}"], notes
    return [], notes


def gate_lint_modes(skill_root: Path, lint_runner=default_lint_runner) -> list[str]:
    failures: list[str] = []
    modes = (("crew-lint", []), ("purity", ["--purity"]),
             ("strict-links", ["--strict-links"]))
    for label, args in modes:
        rc, output = lint_runner(skill_root, args)
        if rc != 0:
            tail = "\n".join(output.strip().splitlines()[-5:])
            failures.append(f"{label} rc={rc}：{tail}")
    return failures


def run_gates(root: Path, base: str, lint_runner=default_lint_runner,
              test_runner=default_test_runner) -> dict:
    repo = repo_root_of(root)
    changed = collect_changed(repo, base)
    gates: list[dict] = []

    failures = gate_length(repo, root, changed)
    gates.append({"name": "length",
                  "status": "fail" if failures else "pass", "details": failures})

    failures = gate_rule_sync(root, lint_runner)
    gates.append({"name": "rule-sync",
                  "status": "fail" if failures else "pass", "details": failures})

    failures, notes = gate_affected_tests(root, changed, test_runner)
    status = "fail" if failures else ("pass" if map_tests(root, changed) else "skip")
    gates.append({"name": "affected-tests", "status": status,
                  "details": failures + notes})

    failures = gate_lint_modes(root, lint_runner)
    gates.append({"name": "lint-modes",
                  "status": "fail" if failures else "pass", "details": failures})

    ok = all(gate["status"] != "fail" for gate in gates)
    return {"ok": ok, "rc": 0 if ok else 1, "base": base, "skill_root": str(root),
            "repo": str(repo), "changed_files": changed, "gates": gates}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="合并点前秒级静态门（长度/规则索引/受影响测试/lint 三模式）")
    parser.add_argument("--base", default="master", help="对比基线 commit/分支（默认 master）")
    parser.add_argument("--root", help="技能根；默认脚本所在目录的上一级")
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON")
    parser.add_argument(
        "--init-baseline", action="store_true",
        help="T178 一次性工具：扫描当前超限项写入 tools/premerge_baseline.json"
             "（基线随代码 commit，改动走正常评审）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.root).expanduser().resolve() if args.root else SCRIPT_ROOT
    try:
        if not (root / "crew_cli" / "admin" / "crew_lint").is_dir():
            raise CannotRun(f"技能根缺少 crew_cli/admin/crew_lint：{root}")
        if args.init_baseline:
            path, count = write_baseline(root)
            print(f"premerge_check: baseline 已写入 {path}（{count} 项）")
            return 0
        report = run_gates(root, args.base)
    except CannotRun as exc:
        if args.json:
            print(json.dumps({"ok": False, "rc": 2, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"premerge_check: 无法运行：{exc}")
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for gate in report["gates"]:
            detail = gate["details"][0] if gate["details"] else ""
            print(f"{gate['status']:5} {gate['name']}: {detail}")
            for extra in gate["details"][1:]:
                print(f"      {extra}")
        verdict = "ok" if report["ok"] else "fail"
        n_changed = len(report["changed_files"])
        print(f"premerge_check: {verdict}（base={args.base}，{n_changed} 个变更文件）")
    return report["rc"]


if __name__ == "__main__":
    sys.exit(main())
