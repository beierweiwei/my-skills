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
接手总舵。首报前命令上限 2 条：1) python3 scripts/plan-status.py --digest --boot（≤8KB 一屏；## 0. BOOT 含活跃流/待 Captain/未读回执/wake+guard/超阈 agent/未处理通知与未落盘决策，末尾 <!-- digest_bytes=N --> 是机器测量字节，首报引用该 N，不自报）；2) 仅当 BOOT 缺项时，按编号/关键词执行一次 grep（活跃流 Next Step / feedback 待复盘 / 未读回执）。项目文档 AGENTS.md / ${DOC_CONTEXT} 只读相关段。
首报协议：确认 BOOT 六类信息 + 上抛待决策 ≤3 条；首报格式不变：状态 3 行（做了什么/测试结果或不可复跑入口/变化）+ 待决策 ≤3（问题/为什么/选项与影响/推荐）。
读文件口径（硬）：只读白名单＝BOOT 一屏 + 活跃流 plan 的 Next Step 未完成首条（跳过 - [x]，grep）+ feedback 待复盘条目（grep）+ <crew-dir>/guard.handoff；交接必读 ≤32KB。progress 只允许 head -n 10 .planning/portfolio/progress.md（倒序，最新在顶部）；portfolio 的 task_plan.md 禁止 Read（digest 已含摘要，需细节按编号 grep）；各流 task_plan.md 只允许 grep Next Step|Current Phase|Status，禁止 Read；其余按编号/关键词 grep，单文件 >20KB 禁 Read，不读整看板，不整读 portfolio 三文件。
读取预算（硬，与 BOOT 预算行一致）：交接 ≤32KB；开工后单条命令输出 ≤8KB；状态查询每轮 ≤2 次；累计 >64KB 停手收口；首报前 ≤2 命令且不派新活。
S1 首报（快照优先）：读 portfolio（>1 活跃流）+ handoff-state 快照 + pending_receipts 前 3；首报带 handoff_read_bytes；degraded 白名单 ≤8KB、连续 2 次 fail-closed。
HANDOFF_EOF

"${DISPATCH[@]}" prompt --agent "$AGENT_NAME" --message-file "$HANDOFF_MSG" >/dev/null \
  || die "接手指令发送失败（dispatch.py prompt）。到 tab「$TAB_LABEL」手动输入。"
rm -f "$HANDOFF_MSG"

sync_agent_name

echo "总舵已启动：tab「$TAB_LABEL」，agent $AGENT_NAME，pane $PANE_ID"
echo "切过去：herdr agent focus $AGENT_NAME"
ensure_guard
echo "停止：  python3 $ROOT/scripts/dispatch.py --root $ROOT close --agent $AGENT_NAME"
