"""crew guard watchdog：guard 外部探活/拉起逻辑（原 crew-guard-watchdog.sh 迁入）。

用法：
  crew guard watchdog --root /path/to/project
  crew guard watchdog --root /path/to/project --dry-run

环境变量：
  CREW_ROOT                 --root 缺省时的项目根（默认当前目录）
  CREW_GUARD_PYTHON         python 解释器（默认 python3）
  CREW_GUARD_WATCHDOG_LOG   拉起日志路径（默认 <crew-dir>/guard.watchdog.log）

退出码：0 = guard 存活或已成功拉起；1 = 无法拉起；2 = 参数错误。
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

USAGE = """\
用法：crew-guard-watchdog.sh [--root DIR] [--dry-run]

  --root DIR   项目根（默认 $CREW_ROOT 或当前目录）
  --dry-run    只打印将执行的拉起命令，不启动 guard
  -h, --help   显示本帮助

退出码：0 = guard 存活或已拉起；1 = 拉起失败；2 = 参数错误。
"""


def _parse_args(argv) -> tuple[dict, int]:
    opts = {"root": "", "dry_run": False}
    i = 0
    args = list(sys.argv[1:] if argv is None else argv)
    while i < len(args):
        arg = args[i]
        if arg == "--root":
            if i + 1 >= len(args) or not args[i + 1]:
                sys.stderr.write("watchdog: --root 需要目录参数\n")
                sys.stderr.write(USAGE)
                return opts, 2
            opts["root"] = args[i + 1]
            i += 2
            continue
        if arg.startswith("--root="):
            value = arg.split("=", 1)[1]
            if not value:
                sys.stderr.write("watchdog: --root 需要目录参数\n")
                sys.stderr.write(USAGE)
                return opts, 2
            opts["root"] = value
            i += 1
            continue
        if arg == "--dry-run":
            opts["dry_run"] = True
            i += 1
            continue
        if arg in ("-h", "--help"):
            sys.stdout.write(USAGE)
            return opts, 0
        sys.stderr.write(f"watchdog: 未知参数 {arg}\n")
        sys.stderr.write(USAGE)
        return opts, 2
    return opts, -1


def _crew_dir(root: Path) -> Path:
    """与旧 watchdog 同口径：<git-common-dir>/crew，非 git 回落 <root>/.crew。"""
    try:
        proc = subprocess.run(  # noqa: S603
            ["git", "-C", str(root), "rev-parse", "--git-common-dir"],  # noqa: S607
            capture_output=True, text=True, check=False,
        )
        common = proc.stdout.strip() if proc.returncode == 0 else ""
    except OSError:
        common = ""
    if not common:
        return root / ".crew"
    common_path = Path(common)
    if not common_path.is_absolute():
        common_path = root / common_path
    return common_path / "crew"


def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _log_line(path: Path, text: str) -> None:
    try:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(text + "\n")
    except OSError:
        pass


def main(argv=None) -> int:
    opts, early = _parse_args(argv)
    if early != -1:
        return early
    root_text = opts["root"] or os.environ.get("CREW_ROOT") or os.getcwd()
    root = Path(root_text)
    guard_script = os.environ.get("CREW_GUARD_WATCHDOG_GUARD") or ""
    env_python = os.environ.get("CREW_GUARD_PYTHON")
    if guard_script:
        python = env_python or "python3"
        cmd_prefix = [python, guard_script]
        guard_label = guard_script
    else:
        python = env_python or sys.executable
        cmd_prefix = [python, "-m", "crew_cli", "guard"]
        guard_label = "-m crew_cli guard"
    crew_dir = _crew_dir(root)
    out_log = Path(os.environ.get("CREW_GUARD_WATCHDOG_LOG")
                   or str(crew_dir / "guard.watchdog.log"))
    try:
        crew_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    try:
        probe = subprocess.run(  # noqa: S603
            [*cmd_prefix, "--root", str(root), "--self-check"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
    except OSError as exc:
        sys.stderr.write(f"watchdog: 找不到 {guard_script or 'crew guard'}: {exc}\n")
        return 1
    if probe.returncode == 0:
        return 0
    if opts["dry_run"]:
        print(f"would start: {python} {guard_label} --root {root}")
        return 0
    stamp = _stamp()
    _log_line(out_log, f"{stamp} watchdog: guard 未运行，尝试拉起")
    try:
        with out_log.open("a", encoding="utf-8") as handle:
            proc = subprocess.Popen(  # noqa: S603
                [*cmd_prefix, "--root", str(root)],
                stdin=subprocess.DEVNULL, stdout=handle,
                stderr=subprocess.STDOUT, start_new_session=True,
            )
    except OSError as exc:
        _log_line(out_log,
                  f"{stamp} watchdog: 拉起失败（{exc}）")
        return 1
    time.sleep(1)
    if proc.poll() is None:
        _log_line(out_log, f"{stamp} watchdog: 已拉起 pid={proc.pid}")
        return 0
    _log_line(out_log, f"{stamp} watchdog: 拉起失败（pid={proc.pid} 已退出，"
                       f"详见 {out_log}）")
    return 1
