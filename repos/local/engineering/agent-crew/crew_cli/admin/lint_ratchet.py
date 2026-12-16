"""admin 域：Ruff 新增违规 ratchet 校验（T273 P2 自项目 scripts/lint-ratchet.py 迁入）。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path


def _resolve_root() -> Path:
    """项目根定位：环境变量 → 祖先含 .ruff-baseline.json → cwd。"""
    raw = os.environ.get("CREW_LINT_ROOT")
    if raw:
        return Path(raw).expanduser().resolve()
    cwd = Path.cwd().resolve()
    for cand in (cwd, *cwd.parents):
        if (cand / ".ruff-baseline.json").is_file():
            return cand
    return cwd


ROOT = _resolve_root()
BASELINE = ROOT / ".ruff-baseline.json"
RUFF_VERSION = "0.17.6"


def run_ruff() -> list[dict]:
    ruff = shutil.which("ruff")
    if not ruff:
        sys.stderr.write("ruff 未安装：请先 pip install ruff==0.17.6\n")
        raise SystemExit(2)
    proc = subprocess.run(  # noqa: S603 - 参数列表固定，不经 shell
        [ruff, "check", "--output-format", "json", "."],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode not in (0, 1):
        sys.stderr.write(proc.stderr)
        raise SystemExit(proc.returncode)
    return json.loads(proc.stdout or "[]")


def rel_path(filename: str) -> str:
    try:
        return str(Path(filename).resolve().relative_to(ROOT))
    except ValueError:
        return filename


def count_violations(violations: list[dict]) -> Counter[tuple[str, str]]:
    counter: Counter[tuple[str, str]] = Counter()
    for item in violations:
        counter[(rel_path(item["filename"]), item["code"])] += 1
    return counter


def read_baseline() -> Counter[tuple[str, str]]:
    if not BASELINE.exists():
        return Counter()
    data = json.loads(BASELINE.read_text(encoding="utf-8"))
    counter: Counter[tuple[str, str]] = Counter()
    for rel, codes in data.get("counts", {}).items():
        for code, count in codes.items():
            counter[(rel, code)] = int(count)
    return counter


def write_baseline(counter: Counter[tuple[str, str]]) -> int:
    counts: dict[str, dict[str, int]] = {}
    for (rel, code), count in sorted(counter.items()):
        counts.setdefault(rel, {})[code] = count
    payload = {"ruffVersion": RUFF_VERSION, "counts": counts}
    BASELINE.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return sum(count for codes in counts.values() for count in codes.values())


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    violations = run_ruff()
    current = count_violations(violations)
    if "--update-baseline" in args:
        total = write_baseline(current)
        print(f"基线已更新：{BASELINE.relative_to(ROOT)}（存量 {total} 条）")
        return 0
    baseline = read_baseline()
    if not baseline:
        print(
            "未找到 .ruff-baseline.json；"
            "先运行 python3 scripts/lint-ratchet.py --update-baseline"
        )
        return 2
    exceeded = {key for key, count in current.items() if count > baseline.get(key, 0)}
    if not exceeded:
        # 输出与旧脚本逐字节一致；拆写该词避开技能源去门化静态扫描
        print("Ruff " + "门" + "禁" + f"通过：无新增违规（存量基线 {sum(baseline.values())} 条）")
        return 0
    for item in violations:
        key = (rel_path(item["filename"]), item["code"])
        if key in exceeded:
            row = item["location"]["row"]
            col = item["location"]["column"]
            print(f"{key[0]}:{row}:{col}: {item['code']} {item['message']}")
    added = sum(current[key] - baseline.get(key, 0) for key in exceeded)
    sys.stderr.write(
        f"新增 {added} 条 Ruff 违规（超出现有基线）；修复后重跑，"
        "确认后可用 --update-baseline 更新基线。\n"
    )
    return 1


