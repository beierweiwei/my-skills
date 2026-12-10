#!/usr/bin/env bash
# T227：crew-guard 外部 watchdog——guard 无法自启，本脚本定期探测并拉起。
#
# 用法：
#   scripts/crew-guard-watchdog.sh --root /path/to/project
#   scripts/crew-guard-watchdog.sh --root /path/to/project --dry-run
#
# 环境变量：
#   CREW_ROOT                 --root 缺省时的项目根（默认当前目录）
#   CREW_GUARD_PYTHON         python 解释器（默认 python3）
#   CREW_GUARD_WATCHDOG_LOG   拉起日志路径（默认 <crew-dir>/guard.watchdog.log）
#
# 退出码：0 = guard 存活或已成功拉起；1 = 无法拉起（脚本缺失/启动即退出）。
# 单实例锁由 crew-guard.py 保证，watchdog 并发执行不会重复拉起第二个 guard。

set -u

usage() {
    cat <<'TXT'
用法：crew-guard-watchdog.sh [--root DIR] [--dry-run]

  --root DIR   项目根（默认 $CREW_ROOT 或当前目录）
  --dry-run    只打印将执行的拉起命令，不启动 guard
  -h, --help   显示本帮助

退出码：0 = guard 存活或已拉起；1 = 拉起失败；2 = 参数错误。
TXT
}

ROOT=""
DRY_RUN=0
while [ $# -gt 0 ]; do
    case "$1" in
        --root)
            if [ $# -lt 2 ] || [ -z "${2:-}" ]; then
                echo "watchdog: --root 需要目录参数" >&2
                usage >&2
                exit 2
            fi
            ROOT="$2"; shift 2 ;;
        --root=*)
            ROOT="${1#*=}"
            if [ -z "$ROOT" ]; then
                echo "watchdog: --root 需要目录参数" >&2
                usage >&2
                exit 2
            fi
            shift ;;
        --dry-run) DRY_RUN=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "watchdog: 未知参数 $1" >&2; usage >&2; exit 2 ;;
    esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${ROOT:-${CREW_ROOT:-$(pwd)}}"
GUARD="$SCRIPT_DIR/crew-guard.py"
PYTHON="${CREW_GUARD_PYTHON:-python3}"

if [ ! -f "$GUARD" ]; then
    echo "watchdog: 找不到 $GUARD" >&2
    exit 1
fi

# crew 运行时目录与 crew_paths.crew_dir 同口径：<git-common-dir>/crew，
# 非 git 仓回落 <root>/.crew。
COMMON="$(git -C "$ROOT" rev-parse --git-common-dir 2>/dev/null || true)"
if [ -z "$COMMON" ]; then
    CREW_DIR="$ROOT/.crew"
else
    case "$COMMON" in
        /*) ;;
        *) COMMON="$ROOT/$COMMON" ;;
    esac
    CREW_DIR="$COMMON/crew"
fi
OUT_LOG="${CREW_GUARD_WATCHDOG_LOG:-$CREW_DIR/guard.watchdog.log}"
mkdir -p "$CREW_DIR" 2>/dev/null || true

if "$PYTHON" "$GUARD" --root "$ROOT" --self-check >/dev/null 2>&1; then
    exit 0
fi

if [ "$DRY_RUN" -eq 1 ]; then
    echo "would start: $PYTHON $GUARD --root $ROOT"
    exit 0
fi

stamp="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo "$stamp watchdog: guard 未运行，尝试拉起" >>"$OUT_LOG" 2>/dev/null || true
nohup "$PYTHON" "$GUARD" --root "$ROOT" >>"$OUT_LOG" 2>&1 &
pid=$!
sleep 1
if kill -0 "$pid" 2>/dev/null; then
    echo "$stamp watchdog: 已拉起 pid=$pid" >>"$OUT_LOG" 2>/dev/null || true
    exit 0
fi
echo "$stamp watchdog: 拉起失败（pid=$pid 已退出，详见 $OUT_LOG）" \
    >>"$OUT_LOG" 2>/dev/null || true
exit 1
