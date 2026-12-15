#!/usr/bin/env bash
# 一键启动总舵（helm）。重复执行安全：已在运行则提示并退出。
# 本脚本是 dispatch.py 的薄包装：tab create / start / prompt / pane close 全部走 dispatcher，
# 不直接拼 herdr 启动命令或 qodercli 参数。
# 工位来源（T118/FB-087，硬）：worker 一律 `dispatch.py tab create` 建独立 tab
# （命名 `<流>·<角色>`）；dispatch start 对与总舵 agent 同 tab 的目标 fail-closed
# （rc=2，仅 `--allow-helm-tab` 显式放行并留痕）；pane split 在总舵 tab 仅告警。
# 总舵 tab 只保留总舵自身 1 个 pane。
# 2.2.34/14：启动总舵后自动确保值守 guard 在跑（零参数 setsid nohup，
# guard 单实例锁兜底，重复执行安全）。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DISPATCH=(python3 "$ROOT/scripts/dispatch.py" --root "$ROOT")

# 读配置：AGENT_NAME / TAB_LABEL / PORTFOLIO_DIR / DOC_CONTEXT
eval "$(python3 "$ROOT/scripts/helm_agent_name.py" "$ROOT")"

die() { echo "错误：$*" >&2; exit 1; }

# T102：把本次实际启动名写回配置 helm.agentName（换舵/首启后路由真源一致）。
# 失败只告警不阻断启动；名字未变化时零写入。
sync_agent_name() {
  python3 "$ROOT/scripts/helm_agent_name.py" --set "$AGENT_NAME" "$ROOT" >/dev/null \
    || echo "警告：helm.agentName 写入失败，配置未更新（检查 .planning/orchestration.json）" >&2
}

# 值守 guard 存活探测：输出 pid 并 rc=0；未运行/pid 不活 rc=1。
guard_pid() {
  python3 - "$ROOT" <<'PY'
import os
import sys
from pathlib import Path

root = Path(sys.argv[1])
sys.path.insert(0, str(root / "scripts"))
try:
    from crew_paths import crew_dir
    crew = crew_dir(root)
    pid = int((crew / "guard.lock").read_text(encoding="utf-8").strip())
except Exception:
    sys.exit(1)
if pid <= 0:
    sys.exit(1)
try:
    os.kill(pid, 0)
except OSError:
    sys.exit(1)
print(pid)
PY
}

# 确保 guard 在跑：已在运行直接复用；否则零参数后台拉起（单实例锁兜底）。
ensure_guard() {
  local pid="" note=""
  if pid="$(guard_pid 2>/dev/null)"; then
    note="已在运行"
  else
    ( cd "$ROOT" && exec setsid nohup python3 "$ROOT/scripts/crew-guard.py" \
        </dev/null >/dev/null 2>&1 ) &
    for _ in $(seq 1 25); do
      if pid="$(guard_pid 2>/dev/null)"; then break; fi
      sleep 0.2
    done
    [ -n "$pid" ] || die "值守 guard 启动失败（见 <crew-dir>/guard.log；复查：python3 scripts/doctor.py --only runtime.guard）"
    note="已启动"
  fi
  echo "值守 guard：pid $pid（$note）"
}

# 已在运行：只读检查后提示，不重复启动
if herdr agent list 2>/dev/null | python3 -c '
import json, sys
name = sys.argv[1]
try:
    agents = json.load(sys.stdin)["result"]["agents"]
except Exception:
    sys.exit(1)
sys.exit(0 if any(a.get("name") == name for a in agents) else 1)
' "$AGENT_NAME"; then
  echo "总舵已在运行（agent $AGENT_NAME）。切过去：herdr agent focus $AGENT_NAME"
  sync_agent_name
  ensure_guard
  exit 0
fi

TAB_JSON="$("${DISPATCH[@]}" tab create --cwd "$ROOT" --label "$TAB_LABEL" --no-focus)" \
  || die "创建 tab 失败（经 dispatch.py tab create）。"
PANE_ID="$(printf '%s' "$TAB_JSON" | python3 -c 'import json,sys;print(json.load(sys.stdin)["pane"])')" \
  || die "解析 pane 失败：$TAB_JSON"
CREATED_PANE="$PANE_ID"

cleanup_tab() {
  [ -n "${CREATED_PANE:-}" ] || return 0
  "${DISPATCH[@]}" pane close --pane "$CREATED_PANE" >/dev/null 2>&1 || true
}
trap cleanup_tab EXIT

"${DISPATCH[@]}" start --role helm --pane "$PANE_ID" >/dev/null \
  || die "启动总舵失败（dispatch.py start）。检查 herdr server、qodercli 与命名冲突后重试。（2.2.32/T76：模型/权限模式由 orchestration.json agents 解析，不再手传）"

trap - EXIT
CREATED_PANE=""

# 2.2.32/T76/B3：接手指令先落临时文件（dispatch --message 只收文件路径）
HANDOFF_MSG="$(mktemp /tmp/helm-handoff-msg-XXXXXX.md)"
cat > "$HANDOFF_MSG" <<HANDOFF_EOF
接手总舵。首报前 ≤2 命令：1) python3 scripts/crew-handoff.py read --json --strict（读交接快照 .planning/<flow>/handoff-state.md；>1 活跃流同批读 portfolio 索引 ≤2KB + 快照 ≤2 份，单流不读 portfolio）；快照是唯一交接状态源；2) 仅当快照缺 pending_receipts 时，读指定回执前 ≤3 条（每条 ≤1KB），不跑 crew-msg.py ls 全量。命令 1 输出的 handoff_read_bytes=<n> 是实际读取字节，首报原样引用，不自报。
首报协议（R2）：只回「已收工单/无」+ handoff_read_bytes=<n>，不派新活；首报格式不变：状态/Next Step/待回执与待 Captain ≤3 放到首报后增量（§4.4）。
读取范围（硬）：快照 + 指定回执 + <crew-dir>/guard.handoff；禁止 --digest --boot / history / process-index 作为首报必读；禁整读 >20KB、看板/progress/task_plan/feedback/findings/历史流 plan；长输出落文件。
读取预算（硬）：单流 ≤8.5KB（快照 5 + 回执 3 + ctx 0.5）；多流 ≤9.5KB（portfolio 2 + 快照 2×2 + 回执 3 + ctx 0.5）；输出 ≤1KB；累计 >64KB 停手收口。
degraded：快照缺失/过期按白名单 guard.handoff 2 + Next Step 1 + process-index 1 + 回执 3 + ctx 0.5 ≤8KB、命令 ≤3；连续 2 次接班仍无效（fail_closed=true）停止派活并报 Captain 重生成快照。
ctx 门限：首报 50k 仅告警；helm.ctxWarn 0.4 停新活、ctxHandoff 0.6 交接。
HANDOFF_EOF

# T240：T235 分类门禁要求执行派单带 key；--replay 保证同名重启/重发同文必达。
"${DISPATCH[@]}" prompt --agent "$AGENT_NAME" --message-file "$HANDOFF_MSG" \
  --dedupe-key "start-helm:${AGENT_NAME}" --replay >/dev/null \
  || die "接手指令发送失败（dispatch.py prompt）。到 tab「$TAB_LABEL」手动输入。"
rm -f "$HANDOFF_MSG"

sync_agent_name

echo "总舵已启动：tab「$TAB_LABEL」，agent $AGENT_NAME，pane $PANE_ID"
echo "切过去：herdr agent focus $AGENT_NAME"
ensure_guard
echo "停止：  python3 $ROOT/scripts/dispatch.py --root $ROOT close --agent $AGENT_NAME"
