#!/usr/bin/env python3
"""轮次预检：一次输出默认十二项开工检查；缺失或命令失败一律标注「不可用/未知」，
不崩、不误报（检查器语义）。

编号按默认渲染（附项：⑧ 容量、⑨ 会话、⑩ 占用声明、⑪ plan 边界、⑫ helm 名）：
  ① guard.wake 新鲜度：有无 / 首行 generated_at / 是否超过 TTL（默认 7200s）
  ② guard.ctxalert（T114）：ctx 告警/交接预警独立留痕，与 wake 并列展示
  ③ 未读回执：inbox 文件；T42 已读游标（inbox-read-cursor.json）就绪时按其扣减，
     未就绪或损坏时按全部回执计数并标注
  ④ herdr agent 状态 + ctx：本仓（含 `git worktree list` 的 linked worktree）cwd 的
     agent；`herdr pane read` 可解析时给出 ctx（与 crew-guard.py 同口径），不可解析标未知
  ⑤ 总舵 tab 工位违规（T118/FB-087）：本仓非 helm agent 不得位于总舵 tab（健康检查项）
  ⑥ 看板新鲜度：调用 plan-status.py --check-fresh
  ⑦ guard pid：guard.lock + 进程存活 + 锁持有
  ⑧ 工位容量（附项）：本仓工位数与 warn/hard 阈值
  ⑨ 会话读量 + 首报 + 直读（T96 Phase A / T187，warn 不阻断）：按当前 herdr pane
     定位 claude session JSONL，统计 tool_result 累计字节（>64KB warn）、首报前
     Bash 命令数（>4 warn）、首报前是否派单（dispatch.py prompt/start）、Read
     直读数与首报前直读数（>3 warn）、单次 Read >20KB 的大文件（warn 并列路径）。
     首报锚点＝首条带 `--handoff-read-bytes` 的回执命令；T187 直读统计另认
     `crew-msg.py write`。未检测到锚点时不做首报前判定。定位失败标不可用。
  ⑩ 占用声明（T98/O1，warn 附项）：改动路径无对应占用键时提示「开工前
     claim」并列出未覆盖样例（`.planning/**` 与派生看板不计入）；与 doctor
     claim.coverage 同口径，不改变退出码语义。
  ⑪ helm 名一致性（T102，warn 附项）：配置 `helm.agentName` 与 dispatch registry
     最新 role=helm 是否一致；registry 无 helm 记录时跳过。
  `--ticket` 追加并行依赖分析（S3）：插在 ⑩ 之后为第 11 个检查项，helm 名顺延为第 12 个。
     工单固定节 `## 并行依赖分析` 的六字段、
     判定枚举与并行上限 ≤4；parallel 可写「无」（无共享文件），仅冲突点缺失/空/
     未填占位符拒绝。单切片工单可省略该节（不适用跳过）；多切片（切片条目 ≥2）或声明并行缺失 → rc=1。
  第 12 项任务范围（T170 B1）：校验「任务类型/固定输入/停手」；执行类缺固定输入
     或停手、复核类缺评审 commit、任务类型缺失/非法即不通过。默认 warn 只告警；
     配置 `preflight.taskScope.mode=enforce` 时 rc=1。旧工单缺字段只告警不崩。
  第 13 项工单措辞（T207，warn 附项）：执行类工单出现「导出到/复制到/改为/
     执行以下步骤」等实现式措辞时告警，提示改为目标+真源指针；排除验收断言节、
     禁止语境与代码块。配置 `preflight.ticketWording.mode=off` 关闭，`keywords`
     可替换默认关键词；不改变退出码语义。
  附项 跨仓工位（T236，warn 不阻断）：dispatch 托管工位的 live cwd 与项目根按
     `git rev-parse --git-common-dir` 判定同仓；跨仓或 cwd 不可判定列清单，处置
     走 dispatch/流程，不自动 close。

每项输出「值 / 来源 / 是否可用」；`--json` 输出同一结构。
退出码：0 检查完成（默认检查器语义）；`--strict` 时任一检查不可用或不健康 → 1
（⑧⑨⑩⑪ 与任务范围为附项/warn 项，不改变退出码语义；并行依赖分析不合法恒为 1，
任务范围 enforce 模式不通过 → 1）。

用法：
  python3 scripts/crew-preflight.py [--root <仓根>] [--json] [--strict] \\
      [--wake-ttl 7200]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from crew_paths import CrewPathsError, crew_dir as resolve_crew_dir  # noqa: E402
import crew_config  # noqa: E402  # helm.ctxWarn 默认值唯一来源
import plan_checks  # noqa: E402  # plan 写入边界扫描（T201）
import crew_gitops  # noqa: E402  # worktree roots 唯一实现
import crew_identity  # noqa: E402  # T102/P2：registry 最新 helm 选主唯一实现
import crew_taskclass  # noqa: E402  # T237：同类单工位结构清单
import crew_util  # noqa: E402  # ctx 解析 / flock 探测唯一实现
import helm_agent_name  # noqa: E402  # T102：总舵 agent 名派生唯一实现
import receipt_gate  # noqa: E402  # T179：change_type 枚举真源（不复制）
from crew_util import parse_ctx_k  # noqa: E402

SCRIPT_ROOT = Path(__file__).resolve().parent.parent
PLAN_STATUS = Path(__file__).resolve().parent / "plan-status.py"

WAKE_FILE = "guard.wake"
CTXALERT_FILE = "guard.ctxalert"  # T114 round-2：ctx 告警/预警独立留痕（旧格式只读兼容）
CTXALERT_JSON_FILE = "guard.ctxalert.json"  # T117：pane 键控多条目
LOCK_FILE = "guard.lock"
INBOX_DIR = "inbox"
CURSOR_FILE = "inbox-read-cursor.json"
DEFAULT_WAKE_TTL_SECONDS = 7200
DETAIL_ITEMS_MAX = 10
UNREAD_SHOW_MAX = 3  # S3：inbox 未读默认展示上限（--full 展开全量）
CTX_READS_MAX = 8
HERDR_TIMEOUT = 10.0
PLAN_STATUS_TIMEOUT = 60.0

WAKE_GENERATED_RE = re.compile(r"^generated_at:\s*(\S+)\s*$")

TITLES = {
    "wake": "guard.wake 新鲜度",
    "ctxalert": "guard.ctxalert 告警",
    "inbox": "未读回执",
    "agents": "agent 状态 + ctx",
    "helmtab": "总舵 tab 工位违规（T118）",
    "board": "看板新鲜度",
    "guard": "guard pid",
    "session": "会话读量 + 首报",
    "claim": "占用声明（O1，T98）",
    "helmname": "helm 名一致性（附项）",
    "parallel": "并行依赖分析",
    "task_scope": "任务类型/固定输入/读取预算（T170/T192）",
    "ticket_wording": "工单措辞（执行类，T207）",
    "plan_boundary": "plan 写入边界（规则类段落，T201）",
    "repo": "跨仓工位（T236，附项）",
    "taskclass": "同类单工位/事项类别（T237，附项）",
    "closecheck": "worker 自关工位（T238，附项）",
    "layout": "统一布局（T249）",
}

PARALLEL_HEADING_RE = re.compile(r"^##\s+并行依赖分析\b.*$", re.MULTILINE)
PARALLEL_FIELDS = ("切片与输入输出", "依赖", "判定", "并行上限", "冲突点", "依据")
PARALLEL_VERDICTS = ("parallel", "serial", "interface-first")
PARALLEL_HINT_RE = re.compile(r"多切片|多个切片|多工位|并行工单|并行切片|并行执行|片并行")
# T103/T170：未填占位符唯一实现（冲突点与固定输入共用；「无」对冲突点合法，
# 对执行类固定输入仍视为未填）。
PLACEHOLDER_RE = re.compile(r"^(?:tbd|todo|待填|x+)$", re.IGNORECASE)

# T170 B1：任务范围字段（与 2.2.69 ticket.md / dispatch.md D10 同名）。
SLICE_HEADING_RE = re.compile(r"^##\s+切片\b.*$", re.MULTILINE)
TASK_SCOPE_HEADING_RE = re.compile(r"^##\s+边界\b.*$", re.MULTILINE)
TASK_TYPES = ("决策", "分析", "执行", "复核", "其他")
# T237：事项类别（task_kind）取值；与 crew_taskclass.DEFAULT_KINDS 同源。
TASK_KINDS = ("cleanup", "ops", "docs", "feature", "bugfix", "investigation",
              "review")
TASK_KIND_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
TASK_SCOPE_MODES = ("warn", "enforce")
# T207：执行类工单实现式措辞（warn 附项，可配关键词/关闭）
TICKET_WORDING_MODES = ("warn", "off")
TICKET_WORDING_DEFAULT_KEYWORDS = (
    "导出到", "复制到", "拷贝到", "移动到", "改为", "改成",
    "执行以下步骤", "按以下步骤", "依次执行", "具体做法",
)
TICKET_WORDING_EXEMPT_RE = re.compile(r"禁止|禁写|不得|勿|避免|反例|不能|不可")
# T192/FB-124：执行/复核工单须写读取预算（文件数/命令数/开工前 ctx 阈值）。
# 读取预算允许用分号分隔多条（文件数；命令数；ctx 阈值），不能按 `_field_value`
# 在首个分号处截断。
READ_BUDGET_LINE_RE = re.compile(r"读取预算[ \t]*[:：][ \t]*([^\n]*)")
READ_BUDGET_FILE_RE = re.compile(r"(?:≤|<=|不超过|最多)?\s*\d+\s*(?:个)?\s*文件")
# T192 返工 P1-1：读取范围也可用「禁整读>20KB」表达，替代文件数。
READ_BUDGET_RANGE_RE = re.compile(r"\d+\s*KB", re.IGNORECASE)
READ_BUDGET_CMD_RE = re.compile(
    r"(?:≤|<=|不超过|最多)?\s*\d+\s*(?:次)?\s*(?:工具调用|命令|调用)")
READ_BUDGET_CTX_RE = re.compile(
    r"(?:ctx|上下文)[^\n；;]{0,20}(?:≤|<=|>=|≥|不超过|低于|达到)\s*\d{1,3}\s*%",
    re.IGNORECASE)
STOP_FIELD_ALIASES = ("停手条件", "停手")
COST_FIELD_ALIASES = ("成本上限", "成本")
# T179：改动类型读 `## 验收断言` 或 `## 边界`；缺失/非法/feature 误标只告警。
ACCEPTANCE_HEADING_RE = re.compile(r"^##\s+验收断言\b.*$", re.MULTILINE)
GOAL_HEADING_RE = re.compile(r"^##\s+目标\b.*$", re.MULTILINE)
CHANGE_FIELD = "改动类型"
CHANGE_EMPTY_VALUES = ("无", "不适用", "n/a", "na", "-", "—")
FEATURE_HINT_RE = re.compile(
    r"新增(?:功能|模块|接口|数据模型|业务流程|能力)|新模块|新接口|新数据模型")
COMMIT_REF_RE = re.compile(r"(?<![0-9a-zA-Z])[0-9a-fA-F]{7,40}(?![0-9a-zA-Z])")

SESSION_BUDGET_BYTES = 64 * 1024      # 累计 tool_result 读量 warn 线
FIRST_REPORT_MAX_COMMANDS = 4         # 首报前 Bash 命令数 warn 线
FIRST_REPORT_MAX_READS = 3            # T187：首报前直读文件数 warn 线
LARGE_READ_BYTES = 20 * 1024          # T187：单次 Read 大文件 warn 线
LARGE_OUTPUT_BYTES = 20 * 1024        # T187 追加：单条命令输出 warn 线
# T190：内联脚本遍历编排数据的告警口径（命中命令→session 项 warn）
INLINE_QUERY_CMD_RE = re.compile(r"python3?\s+(?:-c\b|-\s*<<)")
ORCHESTRATION_DATA_RE = re.compile(
    r"inbox|agent-log|agent_log|prompt-queue|task_plan|progress\.md|回执")
DISPATCH_COMMAND_RE = re.compile(r"dispatch\.py\s+(?:prompt|start)\b")
DISPATCH_HELP_RE = re.compile(r"dispatch\.py\s+(?:prompt|start)\s+(?:--help|-h)\b")
FIRST_REPORT_RE = re.compile(r"--handoff-read-bytes\b")  # 首报回执唯一机械锚点
FIRST_REPORT_ANY_RE = re.compile(r"crew-msg\.py\s+write\b")  # T187：任意角色首报锚点（直读统计用）
# T195：接手/新会话首报前必须查历史（crew-read.py history 或 crew-history.py）
HISTORY_CMD_RE = re.compile(r"(?:crew-read(?:\.py)?\s+history|crew-history(?:\.py)?)\b")
SESSION_COMMAND_CLIP = 120


utc_now = crew_util.utc_now

def parse_wake_generated_at(text: str) -> datetime | None:
    """解析 guard.wake 首行：`generated_at: <ISO>` 或旧格式裸 ISO；失败返回 None。"""
    lines = text.splitlines()
    if not lines:
        return None
    head = lines[0].strip()
    match = WAKE_GENERATED_RE.match(head)
    raw = (match.group(1) if match else head).strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        generated = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if generated.tzinfo is None:
        generated = generated.replace(tzinfo=timezone.utc)
    return generated.astimezone(timezone.utc)


def _check(check_id: str, *, available: bool, ok: bool, value: str,
           source: str = "-", detail: str = "") -> dict:
    return {
        "id": check_id,
        "title": TITLES[check_id],
        "available": available,
        "ok": ok,
        "value": value,
        "source": source,
        "detail": detail,
    }


def _unavailable(check_id: str, reason: str, source: str = "-",
                 detail: str = "") -> dict:
    return _check(check_id, available=False, ok=False,
                  value=f"不可用（{reason}）", source=source,
                  detail=detail or reason)


def _crew_missing(check_id: str, crew_error: str) -> dict:
    reason = crew_error or "crew 运行时目录不可用"
    return _unavailable(check_id, f"crew 运行时目录不可用：{reason}")


def _cap_lines(lines: list[str], limit: int = DETAIL_ITEMS_MAX) -> str:
    shown = lines[:limit]
    if len(lines) > limit:
        shown = shown + [f"…（其余 {len(lines) - limit} 条省略）"]
    return "\n".join(shown)


def check_wake(crew: Path | None, ttl: int = DEFAULT_WAKE_TTL_SECONDS,
               crew_error: str = "") -> dict:
    if crew is None:
        return _crew_missing("wake", crew_error)
    path = crew / WAKE_FILE
    source = str(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return _check("wake", available=True, ok=True,
                      value="缺失（无待处理叫醒）", source=source)
    except OSError as exc:
        return _unavailable("wake", f"读取失败：{exc}", source)
    generated = parse_wake_generated_at(text)
    if generated is None:
        first = text.splitlines()[0] if text.splitlines() else ""
        return _check("wake", available=True, ok=False,
                      value="首行无法解析（按过期处理）", source=source,
                      detail=f"首行：{first[:200]}")
    age = max(0, int(time.time() - generated.timestamp()))
    expired = age > ttl
    stamp = generated.isoformat().replace("+00:00", "Z")
    body = "\n".join(text.splitlines()[1:]).strip()
    return _check(
        "wake", available=True, ok=not expired,
        value=(f"{'过期' if expired else '新鲜'}（generated_at={stamp}，"
               f"age={age}s，TTL={ttl}s）"),
        source=source,
        detail=(body[:500] if not expired
                else "（已过期，正文已忽略；如需追溯见 guard.log）"))


def _read_legacy_ctxalert(crew: Path) -> tuple[dict | None, list[str]]:
    """旧单文件（T114）→ 一条条目；缺失返回 (None, [])，坏格式记录问题。"""
    path = crew / CTXALERT_FILE
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return None, []
    except OSError as exc:
        return None, [f"{path.name} 读取失败：{exc}"]
    if not lines:
        return None, []
    generated = next((line.split(":", 1)[1].strip() for line in lines
                      if line.startswith("generated_at:")), "")
    pane = next((line.split(":", 1)[1].strip() for line in lines
                 if line.startswith("pane:")), "")
    body = "\n".join(line for line in lines
                     if not line.startswith(("generated_at:", "pane:"))).strip()
    if not pane or not body:
        return None, [f"{path.name} 缺 pane/正文（忽略）"]
    return {"pane": pane,
            "kind": "warn" if "交接预警" in body else "alert",
            "line": body.splitlines()[0][:500],
            "generated_at": generated}, []


def _read_ctxalert_entries(crew: Path) -> tuple[dict[str, dict[str, dict]], list[str]]:
    """T117/P2-1：读结构化告警 `{pane: {kind: entry}}` + v1/旧单文件兼容。"""
    alerts: dict[str, dict[str, dict]] = {}
    problems: list[str] = []
    path = crew / CTXALERT_JSON_FILE
    raw = None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raw = None
    except (OSError, ValueError) as exc:
        problems.append(f"{path.name} 无法解析：{exc}")
    if isinstance(raw, dict):
        items = raw.get("alerts")
        if isinstance(items, dict):
            for pane, value in items.items():
                if not isinstance(value, dict):
                    problems.append(f"{path.name} 条目 {pane} 非对象（忽略）")
                    continue
                if "kind" not in value and all(
                        isinstance(item, dict) for item in value.values()):
                    # v2：{pane: {kind: entry}}
                    for kind, entry in value.items():
                        if isinstance(entry, dict):
                            alerts.setdefault(str(pane), {})[
                                str(kind)] = dict(entry)
                elif "kind" in value or "line" in value:
                    # v1：{pane: entry}；同 pane+kind 已存在时不覆盖新条目
                    kind = str(value.get("kind") or "alert")
                    alerts.setdefault(str(pane), {}).setdefault(
                        kind, dict(value))
        else:
            problems.append(f"{path.name} 缺少 alerts 对象（忽略）")
    elif raw is not None:
        problems.append(f"{path.name} 非对象（忽略）")
    # P2-3：旧单文件只补缺失的 pane+kind，不覆盖 v2 新条目。
    legacy, legacy_problems = _read_legacy_ctxalert(crew)
    problems.extend(legacy_problems)
    if legacy:
        pane = str(legacy.get("pane"))
        kind = str(legacy.get("kind") or "alert")
        alerts.setdefault(pane, {}).setdefault(kind, legacy)
    return alerts, problems


def check_ctxalert(crew: Path | None, ttl: int = DEFAULT_WAKE_TTL_SECONDS,
                   crew_error: str = "") -> dict:
    """T114/T117：ctx 告警（pane 键控多条目）状态。

    缺失视为无告警；新鲜条目按待处理展示，过期条目标「过期（待归档）」
    但 **ok=True**——过期不应让 `--strict` 失败（guard 会自行归档）。
    坏条目忽略并记录，不崩。detail 每行一条，供 -v 与 digest 首行展示。
    """
    if crew is None:
        return _crew_missing("ctxalert", crew_error)
    source = str(crew / CTXALERT_JSON_FILE)
    alerts, problems = _read_ctxalert_entries(crew)
    if not alerts:
        value = "缺失（无 ctx 告警）"
        if problems:
            value = "坏条目已忽略（无有效 ctx 告警）"
        return _check("ctxalert", available=True, ok=True, value=value,
                      source=source, detail="\n".join(problems)[:500])
    now = time.time()
    fresh: list[str] = []
    expired: list[str] = []
    lines: list[str] = []
    for pane in sorted(alerts):
        for kind in sorted(alerts[pane]):
            entry = alerts[pane][kind]
            epoch = entry.get("generated_epoch")
            if not isinstance(epoch, (int, float)):
                epoch = crew_util.parse_iso_epoch(entry.get("generated_at"))
            line = str(entry.get("line") or "").replace("\n", " ")
            label = f"{pane}/{kind}"
            is_expired = epoch is None or now - float(epoch) > ttl
            if is_expired:
                expired.append(label)
                if epoch is None:
                    problems.append(f"{label} 缺时间戳（按过期）")
                lines.append(f"（过期）[{kind}] {pane}: {line[:200]}")
            else:
                fresh.append(label)
                lines.append(f"[{kind}] {pane}: {line[:200]}")
    parts: list[str] = []
    if fresh:
        parts.append(f"新鲜 {len(fresh)} 条（{', '.join(fresh)}）")
    if expired:
        parts.append(f"过期 {len(expired)} 条（待归档）")
    if problems:
        parts.append(f"忽略 {len(problems)} 个异常项")
    lines.extend(problems)
    return _check("ctxalert", available=True, ok=True,
                  value="；".join(parts), source=source,
                  detail="\n".join(lines[:DETAIL_ITEMS_MAX])[:500])


def _read_inbox(folder: Path) -> tuple[list[dict], list[str]]:
    entries: list[dict] = []
    broken: list[str] = []
    for path in sorted(folder.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            broken.append(f"{path.name} 无法解析：{exc}")
            continue
        if not isinstance(data, dict):
            broken.append(f"{path.name} 无法解析：不是 JSON 对象")
            continue
        entries.append({
            "receipt_id": str(data.get("receipt_id") or path.stem),
            "status": str(data.get("status") or "-"),
            "kind": str(data.get("kind") or "receipt"),
            "from": str(data.get("from") or "-"),
            "task": str(data.get("task") or "-"),
        })
    entries.sort(key=lambda item: item["receipt_id"])
    return entries, broken


def check_inbox(crew: Path | None, crew_error: str = "", full: bool = False) -> dict:
    if crew is None:
        return _crew_missing("inbox", crew_error)
    folder = crew / INBOX_DIR
    source = str(folder)
    if not folder.is_dir():
        return _check("inbox", available=True, ok=True,
                      value="0 条未读（inbox 目录不存在）", source=source)
    try:
        entries, broken = _read_inbox(folder)
    except OSError as exc:
        return _unavailable("inbox", f"读取失败：{exc}", source)

    read_ids: set[str] = set()
    cursor = crew / CURSOR_FILE
    if cursor.is_file():
        try:
            data = json.loads(cursor.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            note = f"游标损坏，按全部回执计未读：{exc}"
        else:
            read = data.get("read") if isinstance(data, dict) else None
            if isinstance(read, dict):
                read_ids = {str(key) for key in read}
                note = f"游标已就绪（{len(read_ids)} 条已读）"
                source = f"{folder} + {CURSOR_FILE}"
            else:
                note = "游标损坏，按全部回执计未读：缺 read 对象"
    else:
        note = "游标未就绪（按 inbox 全部文件计未读）"

    unread = [item for item in entries if item["receipt_id"] not in read_ids]
    lines = [
        f"- {item['receipt_id']} status={item['status']} "
        f"kind={item['kind']} from={item['from']} task={item['task']}"
        for item in unread
    ]
    if not full and len(lines) > UNREAD_SHOW_MAX:
        # S3：未读默认只展示前 3 条，其余折叠计数（--full 保持全量）。
        rest = len(lines) - UNREAD_SHOW_MAX
        lines = lines[:UNREAD_SHOW_MAX] + [f"…另有 {rest} 条（--full 展开）"]
    lines.extend(f"- {item}" for item in broken)
    return _check(
        "inbox", available=True, ok=not broken,
        value=(f"{len(unread)} 条未读（inbox 共 {len(entries)} 条；{note}；"
               "已读≠已处置：处置以回执 status + plan 为准）"),
        source=source, detail=_cap_lines(lines))


def _is_under(cwd: object, root: Path) -> bool:
    if not isinstance(cwd, str) or not cwd.strip():
        return False
    try:
        path = Path(cwd).expanduser()
        if not path.is_absolute():
            return False
        path = path.resolve()
        target = root.resolve()
    except (OSError, RuntimeError):
        return False
    return path == target or target in path.parents


def _herdr_pane_ctx(herdr_bin: str, pane: str) -> str:
    try:
        proc = subprocess.run(
            [herdr_bin, "pane", "read", pane, "--lines", "80"],
            text=True, capture_output=True, check=False, timeout=HERDR_TIMEOUT,
            env={**os.environ, "HERDR_ENV": "1"},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f"未知（pane read 失败：{exc}）"
    if proc.returncode != 0:
        return f"未知（pane read 退出码 {proc.returncode}）"
    ctx_k = parse_ctx_k(proc.stdout)
    if ctx_k is None:
        return "未知（不可解析）"
    return f"{ctx_k:g}k/1M"


def _git_worktree_roots(root: Path) -> list[Path]:
    """`git worktree list --porcelain` 的 linked worktree 路径（共享实现）。"""
    return sorted(crew_gitops.git_worktree_roots(root))


def _project_agents(root: Path, agents: list[dict]) -> list[dict]:
    """本仓（含 linked worktree）cwd 的 agent；其余项目 agent 不参与本仓巡检。"""
    project_roots = [root.resolve(), *_git_worktree_roots(root)]
    return [
        item for item in agents
        if isinstance(item, dict)
        and any(_is_under(item.get("cwd"), candidate) for candidate in project_roots)
    ]


def _herdr_items(herdr_bin: str, args: list[str], key: str) -> list[dict] | None:
    """跑 herdr 只读命令并取 `result.<key>`；不可用/非零/非 JSON 返回 None。"""
    try:
        proc = subprocess.run(
            [herdr_bin, *args],
            text=True, capture_output=True, check=False, timeout=HERDR_TIMEOUT,
            env={**os.environ, "HERDR_ENV": "1"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    try:
        payload = json.loads(proc.stdout)
    except ValueError:
        return None
    result = payload.get("result") if isinstance(payload, dict) else None
    items = (result.get(key) if isinstance(result, dict)
             else payload.get(key) if isinstance(payload, dict) else None)
    return items if isinstance(items, list) else None


def check_capacity(root: Path, herdr_bin: str = "herdr") -> dict:
    """容量检查（2.2.31 工单 07B）：与 dispatch capacity/guard 同口径计数；
    ok ≤warn / warn >warn / hard ≥hard（满编，dispatch 拒新增口径）；仅展示，
    不改变既有检查项结构与退出码语义。工单 08 B-3：读 config 传 helm_name（总舵排除）
    并剥 herdr result 包装——四处同数字。"""
    import crew_capacity
    helm_name = ""
    try:
        cfg_path = root / ".crew" / "orchestration.json"
        if not cfg_path.is_file():
            cfg_path = root / ".crew" / "orchestration.json"
        if not cfg_path.is_file():
            cfg_path = root / ".planning" / "orchestration.json"
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        helm = data.get("helm") if isinstance(data, dict) else None
        helm_name = str((helm or {}).get("agentName") or "").strip()
    except (OSError, ValueError):
        pass
    try:
        proc = subprocess.run(
            [herdr_bin, "agent", "list"],
            text=True, capture_output=True, check=False, timeout=HERDR_TIMEOUT,
            env={**os.environ, "HERDR_ENV": "1"},
        )
        payload = json.loads(proc.stdout) if proc.returncode == 0 else {}
        result = payload.get("result") if isinstance(payload, dict) else None
        agents = (result.get("agents") if isinstance(result, dict)
                  else payload.get("agents") if isinstance(payload, dict) else payload)
        cap = crew_capacity.count_crew_agents(agents or [], root, helm_name)
        cfg = crew_capacity.load_capacity_config(root)
        total = cap["total"]
        level = ("ok" if total <= cfg["warn"]
                 else "warn" if total < cfg["hard"] else "hard")
        return {"capacity": f"{total} 工位（warn={cfg['warn']} hard={cfg['hard']}；"
                            "容量告警先回收 one-shot builder/runner，"
                            "评审循环中的 reviewer 保留）",
                "level": level, "names": cap["names"]}
    except Exception as exc:  # noqa: BLE001 - 容量检查失败不影响其余检查项
        return {"capacity": f"不可用：{type(exc).__name__}: {exc}", "level": "unknown",
                "names": []}


def check_agents(root: Path, herdr_bin: str = "herdr") -> dict:
    source = f"{herdr_bin} agent list + pane read"
    try:
        proc = subprocess.run(
            [herdr_bin, "agent", "list"],
            text=True, capture_output=True, check=False, timeout=HERDR_TIMEOUT,
            env={**os.environ, "HERDR_ENV": "1"},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return _unavailable("agents", f"herdr 不可用：{exc}", source)
    if proc.returncode != 0:
        return _unavailable(
            "agents", f"herdr agent list 退出码 {proc.returncode}", source)
    try:
        payload = json.loads(proc.stdout)
    except ValueError as exc:
        return _unavailable("agents", f"herdr agent list 输出非 JSON：{exc}", source)
    result = payload.get("result") if isinstance(payload, dict) else None
    agents = result.get("agents") if isinstance(result, dict) else None
    if not isinstance(agents, list):
        return _unavailable("agents", "herdr agent list 缺 agents", source)

    project = _project_agents(root, agents)
    project.sort(key=lambda item: str(item.get("name") or ""))
    if not project:
        return _check("agents", available=True, ok=True,
                      value=f"0 个本仓 agent（本机共 {len(agents)} 个）",
                      source=source)

    counts: dict[str, int] = {}
    lines: list[str] = []
    for index, item in enumerate(project):
        name = str(item.get("name") or item.get("pane_id") or "-")
        status = str(item.get("agent_status") or "unknown").strip().lower() or "unknown"
        counts[status] = counts.get(status, 0) + 1
        pane = str(item.get("pane_id") or "").strip()
        ctx = "未知（缺 pane_id）"
        if pane and index < CTX_READS_MAX:
            ctx = _herdr_pane_ctx(herdr_bin, pane)
        lines.append(f"- {name} status={status} ctx={ctx} pane={pane or '-'}")
    if len(project) > CTX_READS_MAX:
        lines.append(f"…（ctx 仅读取前 {CTX_READS_MAX} 个 agent）")
    order = ("working", "idle", "blocked", "done")
    parts = [f"{key}={counts.get(key, 0)}" for key in order]
    others = sum(value for key, value in counts.items() if key not in order)
    if others:
        parts.append(f"其他={others}")
    return _check(
        "agents", available=True, ok=True,
        value=f"{len(project)} 个本仓 agent（{'，'.join(parts)}）",
        source=source, detail=_cap_lines(lines, CTX_READS_MAX + 2))


def _helm_agent_names(root: Path) -> set[str]:
    """总舵 agent 名集合：配置名 / helm_agent_name 解析 / registry role=helm。

    按角色/配置判定（P2-1），不按名字子串，避免自定义名（如 captain）误判。
    """
    config = crew_config.load_config(root)
    try:
        resolved = helm_agent_name.resolve_agent_name(root, config)
    except Exception:  # noqa: BLE001 - 解析失败不阻断巡检
        resolved = ""
    try:
        registry = json.loads(
            crew_identity.default_registry_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        registry = {}
    names = crew_config.helm_agents_from(config, registry)
    if resolved:
        names.add(resolved)
    return names


def check_helm_tab(root: Path, herdr_bin: str = "herdr") -> dict:
    """T118/FB-087：本仓非 helm agent 不得位于总舵 tab（worker 一律独立 tab）。"""
    source = f"{herdr_bin} agent list + pane list + tab list"
    agents = _herdr_agents(herdr_bin)
    panes = _herdr_items(herdr_bin, ["pane", "list"], "panes")
    tabs = _herdr_items(herdr_bin, ["tab", "list"], "tabs")
    if agents is None or panes is None or tabs is None:
        return _unavailable("helmtab", "herdr agent/pane/tab list 不可用", source)
    labels = crew_config.load_helm_labels(root)
    if not any(crew_config.is_helm_tab(tab, labels) for tab in tabs):
        return _check("helmtab", available=True, ok=True,
                      value="无总舵 tab（或未运行）", source=source)
    project = _project_agents(root, agents)
    helm_names = _helm_agent_names(root)
    candidates = [
        item for item in project
        if str(item.get("name") or "") not in helm_names
    ]
    offenders = crew_config.agents_in_helm_tabs(candidates, panes, tabs, labels)
    if not offenders:
        return _check("helmtab", available=True, ok=True,
                      value=f"{len(project)} 个本仓 agent 均不在总舵 tab",
                      source=source)
    names = "、".join(
        str(item.get("name") or item.get("pane_id") or "-") for item in offenders)
    return _check(
        "helmtab", available=True, ok=False,
        value=f"{len(offenders)} 个工位在总舵 tab：{names}", source=source,
        detail=("worker 一律 `dispatch.py tab create` 建独立 tab（<流>·<角色>）后迁出；"
                "禁止 split 总舵 tab（T118/FB-087）"))


def check_repo(root: Path, herdr_bin: str = "herdr") -> dict:
    """T236：dispatch 托管工位的 cwd 必须与项目根同仓（warn 附项）。

    以 registry 圈定「应属本仓」的工位，对 live cwd 做 repo_identity/same_repo
    比对；跨仓/cwd 不可判定列清单。仅展示，不改变退出码语义、不自动 close。
    """
    source = f"{herdr_bin} agent list + dispatch registry"
    agents = _herdr_agents(herdr_bin)
    if agents is None:
        return _unavailable("repo", "herdr agent list 不可用", source)
    try:
        registry = json.loads(
            (resolve_crew_dir(root) / "dispatch-agents.json")
            .read_text(encoding="utf-8"))
    except (CrewPathsError, OSError, ValueError):
        registry = {}
    if not isinstance(registry, dict) or not registry:
        return _check("repo", available=True, ok=True,
                      value="registry 为空，无托管工位可查", source=source)
    by_name = {str(item.get("name") or ""): item
               for item in agents if isinstance(item, dict)}
    offenders: list[str] = []
    unknown: list[str] = []
    for name, info in registry.items():
        if not isinstance(info, dict):
            continue
        entry = by_name.get(str(name))
        if entry is None:
            continue  # 已退出/不在 live 列表
        cwd = str(entry.get("cwd") or entry.get("foreground_cwd") or "").strip()
        if not cwd:
            unknown.append(str(name))
            continue
        match = crew_gitops.same_repo(cwd, root)
        if match is True:
            continue
        if match is None:
            unknown.append(f"{name}（{cwd}）")
        else:
            offenders.append(f"{name}（cwd={cwd}）")
    if offenders:
        return _check(
            "repo", available=True, ok=False,
            value=f"{len(offenders)} 个托管工位跨仓", source=source,
            detail=_cap_lines(offenders) + "\n处置：到目标仓 re-start；过渡可用 helm "
                   "`--force-cross-repo --reason <理由>`（T236）")
    if unknown:
        return _check(
            "repo", available=True, ok=False,
            value=f"{len(unknown)} 个托管工位 cwd 不可判定", source=source,
            detail=_cap_lines(unknown))
    return _check("repo", available=True, ok=True,
                  value=f"{len(registry)} 个托管工位均与项目根同仓",
                  source=source)


def check_close_safety(crew: Path | None, crew_error: str = "") -> dict:
    """T238/P0-2：近 24h 非 helm/firstmate 的 close（且无 --by-owner）→ warn。

    工位关闭应是编排动作；worker 只写建议。旧行无 senderRole 时按 sender 名推导。
    """
    if crew is None:
        return _unavailable("closecheck", f"crew-dir 不可用：{crew_error}",
                            "agent-log.jsonl")
    path = crew / "agent-log.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-2000:]
    except OSError as exc:
        return _unavailable("closecheck", f"agent-log 不可读：{exc}", str(path))
    now = time.time()
    offenders: list[str] = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("action") != "close":
            continue
        if str(row.get("result") or "") not in ("ok", "done"):
            continue
        try:
            stamp = datetime.fromisoformat(
                str(row.get("ts") or "").replace("Z", "+00:00")).timestamp()
        except ValueError:
            stamp = None
        if stamp is not None and now - stamp > 24 * 3600:
            continue
        if row.get("byOwner"):
            continue
        sender = str(row.get("sender") or "")
        role = str(row.get("senderRole") or "").strip().lower()
        if not role and sender:
            role = crew_identity.derive_role(sender)
        if sender == "dispatch" or role in ("helm", "firstmate"):
            continue
        offenders.append(f"{row.get('agent') or '?'}（by {sender or '?'}）")
    if not offenders:
        return _check("closecheck", available=True, ok=True,
                      value="近 24h 无 worker 自关工位", source=str(path))
    return _check(
        "closecheck", available=True, ok=False,
        value=f"{len(offenders)} 次 worker 自关", source=str(path),
        detail=_cap_lines(offenders)
        + "\n处置：关闭由 helm/firstmate 执行；worker 回执只写"
          "「工位处置建议：关/留至 HH:MM」（T238/P0-2）")


def check_taskclass(root: Path, herdr_bin: str = "herdr") -> dict:
    """T237：task_kind 待补录 + 同类多工位/轮次新开/清理独立根（warn 附项）。

    与 doctor `runtime.task_class`、`crew-lint.py --runtime` 共用同一只读判定；
    只列清单与建议，不自动修、不自动 close。
    """
    source = f"{herdr_bin} agent list + 任务协议 + dispatch registry"
    agents = _herdr_agents(herdr_bin)
    live_names = None
    if agents is not None:
        live_names = {str(item.get("name") or "")
                      for item in agents if isinstance(item, dict)}
    try:
        findings = crew_taskclass.lint_work_items(
            root, live_names=live_names)
    except Exception as exc:  # noqa: BLE001 - 清单失败不影响其余检查项
        return _unavailable("taskclass", f"结构清单不可用："
                            f"{type(exc).__name__}: {exc}", source)
    if not crew_taskclass.has_findings(findings):
        return _check("taskclass", available=True, ok=True,
                      value="无待补录/同类多工位/轮次新开/清理独立根",
                      source=source)
    lines = crew_taskclass.lint_lines(findings)
    return _check(
        "taskclass", available=True, ok=False,
        value=crew_taskclass.summary(findings), source=source,
        detail=_cap_lines(lines)
        + "\n处置：先 `dispatch.py reuse --task <id> --task-kind <kind>` 复用；"
          "存量补录 `crew-task.py kind <T-ID> <kind>`（不自动 close）")


def check_board(root: Path, plan_status: Path = PLAN_STATUS) -> dict:
    source = f"{plan_status} --check-fresh"
    if not plan_status.is_file():
        return _unavailable("board", f"缺少 {plan_status.name}", source)
    try:
        proc = subprocess.run(
            [sys.executable, str(plan_status), "--root", str(root), "--check-fresh"],
            text=True, capture_output=True, check=False,
            timeout=PLAN_STATUS_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return _unavailable("board", f"调用失败：{exc}", source)
    output = (proc.stdout + proc.stderr).strip()
    if proc.returncode == 0:
        first = proc.stdout.strip().splitlines()[0] if proc.stdout.strip() else "看板新鲜"
        return _check("board", available=True, ok=True, value=first, source=source)
    if proc.returncode == 1:
        lines = [line for line in (proc.stderr or proc.stdout).splitlines() if line.strip()]
        first = lines[0] if lines else "看板过期"
        return _check("board", available=True, ok=False, value=first,
                      source=source, detail=_cap_lines(lines[1:]))
    return _unavailable("board", f"plan-status 退出码 {proc.returncode}", source) | {
        "detail": output[:500]}


_pid_alive = crew_util.pid_alive

def _lock_held(path: Path) -> tuple[bool, str]:
    """flock 探测：guard 存活时持有 guard.lock；返回 (held, error)（共享实现）。"""
    return crew_util.lock_held(path)


def _proc_cmdline(pid: int) -> str:
    try:
        data = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return ""
    return data.replace(b"\0", b" ").decode("utf-8", "replace").strip()


def check_guard(crew: Path | None, crew_error: str = "") -> dict:
    if crew is None:
        return _crew_missing("guard", crew_error)
    path = crew / LOCK_FILE
    source = str(path)
    if not path.is_file():
        return _check("guard", available=True, ok=False,
                      value="guard.lock 缺失（guard 未运行）", source=source)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return _unavailable("guard", f"guard.lock 读取失败：{exc}", source)
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    try:
        pid = int(first)
    except ValueError:
        return _check("guard", available=True, ok=False,
                      value=f"guard.lock 无有效 pid（内容：{first[:40]}）",
                      source=source)
    if pid <= 0:
        return _check("guard", available=True, ok=False,
                      value=f"guard.lock 无有效 pid（{pid}）", source=source)
    held, lock_error = _lock_held(path)
    if lock_error:
        return _unavailable("guard", f"guard.lock 不可读：{lock_error}", source)
    alive = _pid_alive(pid)
    if alive and held:
        value = f"pid={pid} 存活；锁=持有"
    elif not alive and not held:
        value = f"pid={pid} 已退出；锁=未持有（陈旧锁）"
    elif alive and not held:
        value = f"pid={pid} 存活但锁未持有（可能非 guard 或 pid 复用）"
    else:
        value = f"pid={pid} 已退出但锁被持有（异常）"
    cmdline = _proc_cmdline(pid) if alive else ""
    return _check("guard", available=True, ok=alive and held, value=value,
                  source=source, detail=f"cmdline={cmdline}" if cmdline else "")


def _dispatch_calls(command: str) -> list[str]:
    """从一条 Bash 命令拆出真正派单段（`dispatch.py prompt|start`，排除 --help）。"""
    parts = re.split(r"[;&|]+", command)
    return [part.strip() for part in parts
            if DISPATCH_COMMAND_RE.search(part)
            and not DISPATCH_HELP_RE.search(part)]


def _content_bytes(content: object) -> int:
    """tool_result 正文按 UTF-8 字节计（str 直接计；list/其他按 JSON 序列化）。"""
    if isinstance(content, str):
        return len(content.encode("utf-8"))
    if content is None:
        return 0
    try:
        return len(json.dumps(content, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError):
        return len(str(content).encode("utf-8"))


def _scan_tool_uses(content: list, state: dict) -> None:
    """assistant tool_use → Bash 命令/首报锚点/Read 统计（纯函数）。"""
    for item in content:
        if not isinstance(item, dict) or item.get("type") != "tool_use":
            continue
        tool_input = item.get("input") if isinstance(item.get("input"), dict) else {}
        tool_id = str(item.get("id") or "")
        if item.get("name") == "Read":
            state["read_total"] += 1
            if not state["first_report_any"]:
                state["reads_before_report"] += 1
                state["read_before_ids"].add(tool_id)
            read_path = tool_input.get("file_path") or tool_input.get("path")
            if isinstance(read_path, str) and read_path.strip():
                state["read_paths"][tool_id] = read_path
            continue
        if item.get("name") != "Bash":
            continue
        command = tool_input.get("command")
        if not isinstance(command, str):
            continue
        state["bash_commands"][tool_id] = command[:SESSION_COMMAND_CLIP]
        state["command_total"] += 1
        if HISTORY_CMD_RE.search(command) and not state["first_report_any"]:
            state["history_before_report"] = True
        if (FIRST_REPORT_ANY_RE.search(command)
                and not re.search(r"\s(?:--help|-h)\b", command)):
            state["first_report_any"] = True
        if FIRST_REPORT_RE.search(command):
            state["first_report_seen"] = True
            continue
        if state["first_report_seen"]:
            continue
        state["commands_before"] += 1
        calls = _dispatch_calls(command)
        if calls:
            state["dispatch_before"] = True
            state["dispatch_commands"].extend(
                call[:SESSION_COMMAND_CLIP] for call in calls)


def _scan_tool_results(content: list, index: int, state: dict) -> None:
    """user tool_result → 读量去重与 Read 大文件统计（纯函数）。"""
    for item in content:
        if not isinstance(item, dict) or item.get("type") != "tool_result":
            continue
        key = str(item.get("tool_use_id") or f"line:{index}")
        size = _content_bytes(item.get("content"))
        state["tool_bytes"][key] = max(state["tool_bytes"].get(key, 0), size)
        read_path = state["read_paths"].get(key)
        if read_path and size > LARGE_READ_BYTES:
            state["large_reads"][read_path] = max(
                state["large_reads"].get(read_path, 0), size)
        command = state["bash_commands"].get(key)
        if command is None:
            continue
        if key not in state["bash_seen"]:
            state["bash_seen"].add(key)
            if not state["first_report_any"]:
                state["bash_before_ids"].add(key)
        if size > LARGE_OUTPUT_BYTES:
            state["large_outputs"][command] = max(
                state["large_outputs"].get(command, 0), size)


def summarize_session(path: Path) -> dict:
    """claude session JSONL → 读量/首报/直读统计（纯函数，离线可测）。

    首报锚点＝会话内第一条带 `--handoff-read-bytes` 的 Bash 命令（crew-helm 首报
    协议硬要求，契约唯一机械锚点）；未检测到时不做首报前判定（避免把开场白当首报）。
    T187：另以任意 `crew-msg.py write` 为首报锚点统计「首报前直读文件数」与 >20KB
    的 Read 大文件；tool_result 按 tool_use_id 去重取 max。
    """
    state = {
        "tool_bytes": {}, "commands_before": 0, "command_total": 0,
        "dispatch_before": False, "dispatch_commands": [],
        "first_report_seen": False, "first_report_any": False,
        "history_before_report": False,
        "read_paths": {}, "read_total": 0, "reads_before_report": 0,
        "read_before_ids": set(), "large_reads": {},
        "bash_commands": {}, "bash_seen": set(), "bash_before_ids": set(),
        "large_outputs": {},
    }
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for index, line in enumerate(handle):
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if not isinstance(data, dict):
                continue
            message = data.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, list):
                continue
            if data.get("type") == "assistant":
                _scan_tool_uses(content, state)
            elif data.get("type") == "user":
                _scan_tool_results(content, index, state)
    return {
        "tool_bytes": sum(state["tool_bytes"].values()),
        "command_total": state["command_total"],
        "commands_before_report": state["commands_before"],
        "first_report_seen": state["first_report_seen"],
        "first_report_any": state["first_report_any"],
        "history_before_report": state["history_before_report"],
        "dispatch_before_report": state["dispatch_before"],
        "dispatch_commands": state["dispatch_commands"],
        "read_total": state["read_total"],
        "reads_before_report": state["reads_before_report"],
        "large_reads": state["large_reads"],
        "bash_commands": dict(state["bash_commands"]),
        "bash_output_bytes": sum(
            state["tool_bytes"].get(key, 0) for key in state["bash_commands"]),
        "bash_bytes_before_report": sum(
            state["tool_bytes"].get(key, 0) for key in state["bash_before_ids"]),
        "read_bytes_before_report": sum(
            state["tool_bytes"].get(key, 0) for key in state["read_before_ids"]),
        "large_outputs": state["large_outputs"],
    }


def check_session_budget(path: Path, history_warn: bool = True) -> dict:
    """⑨ 会话读量 + 首报检查项：warn 不阻断（ok=False 只展示）。"""
    source = str(path)
    if not path.is_file():
        return _unavailable("session", f"transcript 不存在：{path}", source)
    try:
        summary = summarize_session(path)
    except OSError as exc:
        return _unavailable("session", f"transcript 读取失败：{exc}", source)
    total = summary["tool_bytes"]
    before = summary["commands_before_report"]
    anchored = summary["first_report_seen"]
    anchored_any = anchored or summary.get("first_report_any", False)
    reads_before = summary.get("reads_before_report", 0)
    large_reads = summary.get("large_reads") or {}
    large_outputs = summary.get("large_outputs") or {}
    bash_bytes = summary.get("bash_output_bytes", 0)
    bash_before = summary.get("bash_bytes_before_report", 0)
    read_before = summary.get("read_bytes_before_report", 0)
    warnings: list[str] = []
    if total > SESSION_BUDGET_BYTES:
        warnings.append(f"累计读量 {total / 1024:.1f}KB >64KB")
    if bash_bytes > SESSION_BUDGET_BYTES:
        warnings.append(f"命令输出 {bash_bytes / 1024:.1f}KB >64KB")
    if bash_before > SESSION_BUDGET_BYTES:
        warnings.append(f"首报前命令输出 {bash_before / 1024:.1f}KB >64KB")
    if read_before > SESSION_BUDGET_BYTES:
        warnings.append(f"首报前读取 {read_before / 1024:.1f}KB >64KB")
    if large_reads:
        items = [f"{path}（{size / 1024:.1f}KB）"
                 for path, size in sorted(large_reads.items(),
                                          key=lambda item: item[1], reverse=True)[:5]]
        warnings.append(f"直读大文件 {len(large_reads)} 个（>20KB）：" + "；".join(items))
    if large_outputs:
        items = [f"{command}（{size / 1024:.1f}KB）"
                 for command, size in sorted(large_outputs.items(),
                                             key=lambda item: item[1], reverse=True)[:5]]
        warnings.append(f"命令输出过大 {len(large_outputs)} 条（>20KB）：" + "；".join(items))
    inline_hits = [command for command in summary.get("bash_commands", {}).values()
                   if INLINE_QUERY_CMD_RE.search(command)
                   and ORCHESTRATION_DATA_RE.search(command)]
    if inline_hits:
        warnings.append(
            f"内联脚本查编排数据 {len(inline_hits)} 条（T190）；改用 "
            "crew-read/crew-msg/crew-state 入口：" + "；".join(inline_hits[:3]))
    if anchored:
        if before > FIRST_REPORT_MAX_COMMANDS:
            warnings.append(f"首报前命令 {before} >4")
        if summary["dispatch_before_report"]:
            warnings.append("首报前派单：" + "；".join(summary["dispatch_commands"]))
        if history_warn and not summary.get("history_before_report"):
            warnings.append(
                "接手首报未查历史（T195）：先 `crew-read.py history <关键词>` "
                "并引用 commit/工单/回执")
        report_part = (f"首报前命令 {before}/{FIRST_REPORT_MAX_COMMANDS}（已首报）；"
                       f"首报前派单：{'是' if summary['dispatch_before_report'] else '无'}；"
                       f"首报前历史：{'已查' if summary.get('history_before_report') else '未查'}")
    else:
        report_part = "未检测到首报回执（首报前检查跳过）"
    if anchored_any and reads_before > FIRST_REPORT_MAX_READS:
        warnings.append(f"首报前直读文件 {reads_before} >{FIRST_REPORT_MAX_READS}")
    read_part = (f"直读 {summary.get('read_total', 0)} 个（首报前 {reads_before}，"
                 f"{read_before / 1024:.1f}KB）")
    output_part = (f"命令输出 {bash_bytes / 1024:.1f}KB"
                   f"（首报前 {bash_before / 1024:.1f}KB）")
    value = (f"累计 {total / 1024:.1f}KB（{summary['command_total']} 条命令；"
             f"{read_part}；{output_part}）；" + report_part)
    detail = "\n".join(warnings) or ("正常" if anchored_any else "正常（首报前检查跳过）")
    return _check("session", available=True, ok=not warnings, value=value,
                  source=source, detail=detail)


def check_helm_name(root: Path, crew: Path | None, crew_error: str = "") -> dict:
    """⑪ helm 名一致性（--ticket 时为第 12 个）：配置 `helm.agentName` 与 registry 最新 role=helm（T102）。

    活 helm 以 dispatch registry 最新 `startedAt` 为准；registry 无 helm 记录
    （未启动/已清理）时跳过。不一致只 warn（附项，不改变退出码语义）。
    """
    if crew is None:
        return _crew_missing("helmname", crew_error)
    path = crew / "dispatch-agents.json"
    source = f"{path} + .crew/orchestration.json"
    try:
        registry = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return _check("helmname", available=True, ok=True,
                      value="registry 无 helm 记录（未启动或已清理），跳过",
                      source=str(path))
    except ValueError as exc:
        return _unavailable("helmname", f"registry 解析失败：{exc}", str(path))
    if not isinstance(registry, dict):
        return _unavailable("helmname", "registry 不是 JSON 对象", str(path))
    picked, reason = crew_identity.pick_registry_helm(registry)
    if picked is None:
        if reason == "registry 无 role=helm 记录":
            return _check("helmname", available=True, ok=True,
                          value="registry 无 helm 记录（未启动或已清理），跳过",
                          source=str(path))
        return _check("helmname", available=True, ok=False,
                      value=f"活 helm 无法唯一判定：{reason}", source=str(path),
                      detail="herdr agent list + registry 核实后清理重复/补 startedAt")
    active = picked.name
    try:
        configured = helm_agent_name.resolve_agent_name(
            root, crew_config.load_config(root))
    except Exception as exc:  # noqa: BLE001 - 配置异常按不可用展示，不崩
        return _unavailable("helmname", f"配置解析失败：{exc}", source)
    if configured == active:
        return _check("helmname", available=True, ok=True,
                      value=f"配置名与活 helm 一致：{configured}", source=source)
    return _check(
        "helmname", available=True, ok=False,
        value=f"配置 helm.agentName={configured} ≠ 活 helm {active}",
        source=source,
        detail=(f"运行 bash scripts/start-helm.sh 或完成交接；手动同步："
                f"python3 scripts/helm_agent_name.py --set {active} ."))


def _herdr_agents(herdr_bin: str = "herdr") -> list[dict] | None:
    return _herdr_items(herdr_bin, ["agent", "list"], "agents")


def locate_session_transcript(
        root: Path, projects_dir: Path | None = None,
        pane_id: str | None = None, agents: list[dict] | None = None,
        herdr_bin: str = "herdr") -> tuple[Path | None, str]:
    """按 HERDR_PANE_ID → agent_session.value 定位当前 claude session 的 JSONL。"""
    if pane_id is None:
        pane_id = os.environ.get("HERDR_PANE_ID", "")
    pane_id = pane_id.strip()
    if not pane_id:
        return None, "缺 HERDR_PANE_ID（非 herdr 工位或未注入）"
    if agents is None:
        agents = _herdr_agents(herdr_bin)
    if not agents:
        return None, "herdr agent list 不可用"
    match = next((item for item in agents
                  if str(item.get("pane_id") or "") == pane_id), None)
    if match is None:
        return None, f"herdr agent list 未找到 pane {pane_id}"
    session = match.get("agent_session") or {}
    agent_kind = str(session.get("agent") or match.get("agent") or "")
    if agent_kind != "claude":
        return None, f"当前会话非 claude（agent={agent_kind or '未知'}），无 JSONL transcript"
    session_id = str(session.get("value") or "").strip()
    if not session_id:
        return None, "agent_session 缺 session id"
    projects = Path(projects_dir) if projects_dir is not None else (
        Path.home() / ".claude" / "projects")
    try:
        roots = {Path(root).expanduser().resolve()}
    except (OSError, RuntimeError):
        roots = {Path(root)}
    candidates = [directory / f"{session_id}.jsonl"
                  for directory in crew_gitops.find_transcript_dirs(projects, roots)]
    try:
        candidates += sorted(projects.glob(f"*/{session_id}.jsonl"))
    except OSError:
        pass
    for candidate in candidates:
        if candidate.is_file():
            return candidate, ""
    return None, f"未找到 session {session_id[:8]} 的 transcript"


def _history_warn_enabled(root: Path) -> bool:
    """history.pickupWarn（默认 true）；读配置失败按开启处理。"""
    try:
        policy = crew_config.load_config(root).get("history")
    except (OSError, ValueError):
        return True
    return not (isinstance(policy, dict) and policy.get("pickupWarn") is False)


def check_session(root: Path, projects_dir: Path | None = None,
                  pane_id: str | None = None,
                  agents: list[dict] | None = None) -> dict:
    path, reason = locate_session_transcript(
        root, projects_dir=projects_dir, pane_id=pane_id, agents=agents)
    if path is None:
        return _unavailable("session", reason, "herdr agent list + session transcript")
    return check_session_budget(path, history_warn=_history_warn_enabled(root))


def _claim_warn_enabled(root: Path) -> bool:
    """occupancy.warnUnclaimed（默认 true）；读配置失败按开启处理。"""
    try:
        policy = crew_config.load_config(root).get("occupancy")
    except (OSError, ValueError):
        return True
    return not (isinstance(policy, dict)
                and policy.get("warnUnclaimed") is False)


def check_claim(root: Path, crew: Path | None,
                crew_error: str = "") -> dict:
    """T98/O1：改动路径无对应占用 → 需关注（warn，不改变退出码语义）。

    与 doctor `claim.coverage` 同口径（同一 `crew_util.claim_coverage`）：
    按改动路径 vs 占用键比对，`.planning/**` 与派生看板不计入；覆盖
    「已启动工位开工未 claim」：每轮 preflight 即可看到未覆盖清单。
    """
    if crew is None:
        return _crew_missing("claim", crew_error)
    if not _claim_warn_enabled(root):
        return _check("claim", available=True, ok=True,
                      value="已配置关闭（occupancy.warnUnclaimed=false）",
                      source="仓库配置")
    source = str(crew / "occupancy.json")
    coverage = crew_util.claim_coverage(
        root, crew, exempt=crew_config.claim_exempt_paths(root))
    status, changed = coverage["status"], coverage["changed"]
    if status == "skip":
        return _check("claim", available=True, ok=True,
                      value="不适用（非 git 项目，跳过）", source=source)
    if status == "clean":
        return _check("claim", available=True, ok=True,
                      value=f"{coverage['reason']}，无需占用声明",
                      source=source)
    held = coverage["held"]
    if status == "claimed":
        return _check("claim", available=True, ok=True,
                      value=(f"改动 {len(changed)} 项均有占用"
                             f"（占用记录 {len(held)} 条）"), source=source)
    uncovered = coverage["uncovered"]
    sample = " ".join(uncovered[:5])
    detail = (
        f"未覆盖改动（{len(uncovered)} 项，样例）：{sample}\n"
        "提示：写前在对应仓库执行 python3 scripts/crew-ticket.py claim "
        "--owner <工位> " + " ".join(uncovered[:3]) + " 声明占用（O1），"
        "写完 release（O3）。")
    return _check("claim", available=True, ok=False,
                  value=(f"改动 {len(changed)} 项，未覆盖 {len(uncovered)} 项"
                         f"（样例：{sample}）"),
                  source=source, detail=detail)


def _md_section(text: str, heading_re: re.Pattern) -> str | None:
    """按二级标题正则取节正文（至下一个 `## `）；缺失返回 None。"""
    heading = heading_re.search(text)
    if heading is None:
        return None
    start = heading.end()
    following = re.search(r"^##\s", text[start:], re.MULTILINE)
    end = start + following.start() if following else len(text)
    return text[start:end]


def _parallel_section(text: str) -> str | None:
    """取 `## 并行依赖分析` 节正文；缺失返回 None。"""
    return _md_section(text, PARALLEL_HEADING_RE)


def _field_value(section: str, field: str) -> str:
    # `[ \t]*` 而非 `\s*`：空值不得跨行吃掉下一条 bullet（P1-1）。
    match = re.search(rf"{re.escape(field)}[ \t]*[:：][ \t]*([^\n；;]*)", section)
    return match.group(1).strip() if match else ""


def _slice_section(text: str) -> str | None:
    return _md_section(text, SLICE_HEADING_RE)


def ticket_needs_parallel_analysis(text: str) -> bool:
    """结构/开关判定：有固定节、声明并行、或切片条目 ≥2 即需要依赖分析。"""
    if _parallel_section(text) is not None:
        return True
    if PARALLEL_HINT_RE.search(text):
        return True
    section = _slice_section(text)
    if section is not None and len(
            re.findall(r"^[ \t]*(?:[-*+]|\d+[.)])\s+", section, re.MULTILINE)) >= 2:
        return True
    # T106：按结构计数切片条目；单条目不触发。切片值只按分号拆列表
    # （`切片：A；B`），不按 `/` 拆——路径 `scripts/a.py` 不是两个切片。
    if len(re.findall(
            r"^[ \t]*(?:[-*+]|\d+[.)])\s+切片[^:：\n]*[:：]",
            text, re.MULTILINE)) >= 2:
        return True
    for match in re.finditer(
            r"^[ \t]*(?:[-*+]\s*)?切片[^:：\n]*[:：][ \t]*(.+)$",
            text, re.MULTILINE):
        parts = [part for part in re.split(r"[；;]", match.group(1))
                 if part.strip()]
        if len(parts) >= 2:
            return True
    return False


def _clean_verdict(value: str) -> str:
    return value.strip().strip("`*<>[]｜| ").strip()


def validate_parallel_section(text: str) -> tuple[list[str], dict]:
    """校验工单并行依赖分析；返回 (错误清单, 解析结果)。

    单切片工单可省略该节（不适用，检查跳过）；多切片/含「并行」的工单缺失即拒绝。
    """
    section = _parallel_section(text)
    if section is None:
        if ticket_needs_parallel_analysis(text):
            return ["多切片/并行工单缺少固定节 `## 并行依赖分析`"], {}
        return [], {"applicable": False}
    errors: list[str] = []
    values: dict[str, str] = {}
    for field in PARALLEL_FIELDS:
        raw = _field_value(section, field)
        values[field] = raw
        if not raw:
            errors.append(f"字段「{field}」缺失或为空")
    verdict = _clean_verdict(values.get("判定", ""))
    values["判定"] = verdict
    if verdict and verdict not in PARALLEL_VERDICTS:
        errors.append(
            "判定须为 parallel/serial/interface-first，实际 "
            f"「{values.get('判定') or '空'}」")
    cap_raw = values.get("并行上限", "")
    cap_match = re.fullmatch(r"(\d+)\s*/\s*4", cap_raw.strip()) if cap_raw else None
    if cap_raw and not cap_match:
        errors.append(f"并行上限须写成 `N/4`，实际「{cap_raw}」")
    elif cap_match:
        value = int(cap_match.group(1))
        values["并行上限"] = f"{value}/4"
        if not 1 <= value <= 4:
            errors.append(f"并行上限 {value}/4 超过上限 4")
    conflict_raw = values.get("冲突点", "")
    conflict = _clean_verdict(conflict_raw)
    values["冲突点"] = conflict
    # parallel 且无共享文件时写「无」合法；T103：TBD/TODO/待填/xxx 仍是未填占位符。
    if conflict_raw and (conflict in ("具体文件/安装根",)
                         or PLACEHOLDER_RE.fullmatch(conflict)
                         or any(ch in conflict_raw for ch in "<>｜|")):
        errors.append(f"冲突点格式非法（未填写完整）：{conflict_raw}")
    return errors, values


def check_parallel_analysis(ticket: Path) -> dict:
    """⑪ 工单并行依赖分析固定节校验（派单前置检查；仅 --ticket）。"""
    source = str(ticket)
    try:
        text = ticket.read_text(encoding="utf-8")
    except OSError as exc:
        return _unavailable("parallel", f"工单不可读：{exc}", source)
    errors, values = validate_parallel_section(text)
    if values.get("applicable") is False:
        return _check("parallel", available=True, ok=True,
                      value="不适用（单切片工单未带并行依赖分析，检查跳过）",
                      source=source)
    if errors:
        return _check("parallel", available=True, ok=False,
                      value=f"不合法（{len(errors)} 项）：" + "；".join(errors),
                      source=source, detail="\n".join(errors))
    return _check(
        "parallel", available=True, ok=True,
        value=(f"通过（判定={values.get('判定')}；"
               f"并行上限={values.get('并行上限')}；"
               f"冲突点={values.get('冲突点')}）"),
        source=source)


# --- T170 B1：任务类型与固定输入（--ticket 第 12 项） ---


def _task_scope_section(text: str) -> str:
    """优先取 `## 边界` 节；无该节时退化为全文（兼容旧/自由格式工单）。"""
    return _md_section(text, TASK_SCOPE_HEADING_RE) or text


def _stop_value(section: str) -> str:
    for field in STOP_FIELD_ALIASES:
        value = _field_value(section, field)
        if value:
            return value
    return ""


def _cost_value(section: str) -> str:
    for field in COST_FIELD_ALIASES:
        value = _field_value(section, field)
        if value:
            return value
    return ""


def _execution_scope_issues(fixed: str, stop: str,
                            cost: str) -> tuple[list[str], list[str], bool]:
    """执行类固定输入/停手/成本上限；返回 (errors, hints, enforce_block)。"""
    errors: list[str] = []
    hints: list[str] = []
    block = False
    if _is_placeholder(fixed):
        errors.append(
            "执行类缺固定输入（名单/ID/路径/字段/命令/期望值）或仍是未填占位符")
        hints.append(
            "先列全外部事实；列不全则改标分析类并路由 Scout/调查或 "
            "helm/planner，不得硬标执行")
        block = True
    if _is_placeholder(stop):
        errors.append(
            "执行类缺停手条件（时间上限；ctx 引用 "
            "helm.ctxWarn/helm.ctxHandoff）")
        hints.append("补时间上限与 ctx 引用，超限按 blocked 回执，不硬跑")
        block = True
    if _is_placeholder(cost):
        errors.append(
            "执行类缺成本上限（轮次 ≤3/时长/工位数/token 可观测时）")
        hints.append("补成本上限；到限即停并回执，禁止无上限投入（T181）")
        block = True
    elif not any(key in cost.lower() for key in ("轮次", "时长", "工位", "token")):
        errors.append("成本上限需含轮次/时长/工位数/token 至少一项（轮次 ≤3）")
        block = True
    return errors, hints, block


def _clean_task_type(raw: str) -> str:
    value = _clean_verdict(raw)
    if value.endswith("类"):
        value = value[:-1]
    return value if value in TASK_TYPES else ""


def _change_type_value(text: str) -> str:
    """读取改动类型：验收断言优先、边界次之；空值不遮蔽（T179/P2-1）。"""
    for pattern in (ACCEPTANCE_HEADING_RE, TASK_SCOPE_HEADING_RE):
        section = _md_section(text, pattern) or ""
        value = _clean_verdict(_field_value(section, CHANGE_FIELD)).rstrip("。.")
        if (value and not _is_placeholder(value)
                and value not in CHANGE_EMPTY_VALUES and not value.startswith("不适用")):
            return value
    return ""


def _is_placeholder(value: str) -> bool:
    """空值、尖括号占位、TBD/TODO/待填/x 一律视为未填。"""
    raw = (value or "").strip()
    if not raw:
        return True
    if "<" in raw or ">" in raw:
        return True
    return bool(PLACEHOLDER_RE.fullmatch(raw.strip("`*[]｜| ")))


def _has_commit_ref(value: str) -> bool:
    """复核类固定输入须为评审对象 commit：含 commit 字样或 7-40 位 sha。"""
    raw = (value or "").strip()
    if not raw or _is_placeholder(raw):
        return False
    if "commit" in raw.lower():
        return True
    return bool(COMMIT_REF_RE.search(raw))


def _read_budget_is_placeholder(value: str) -> bool:
    """读取预算占位：空、TBD/TODO/待填/x、或整值被单个 `<...>` 模板包裹。

    与 `_is_placeholder` 的区别：预算值天然含 `>`/`<`（「禁整读>20KB」
    「ctx<=40%」），不能见尖括号即判占位（T192 返工 P1-1）。只有整值恰好
    为单个尖括号模板（内部不再含尖括号）才算占位，`<=`/`>=` 开头的合法
    预算不受影响（T192 r3）。
    """
    raw = (value or "").strip()
    if not raw:
        return True
    stripped = raw.strip("`*[]｜| ")
    if PLACEHOLDER_RE.fullmatch(stripped):
        return True
    return (stripped.startswith("<") and stripped.endswith(">")
            and stripped.count("<") == 1 and stripped.count(">") == 1)


def _read_budget_issues(text: str, task_type: str
                        ) -> tuple[list[str], list[str], bool]:
    """T192：执行/复核工单的读取预算校验；返回 (errors, hints, enforce_block)。"""
    if task_type not in ("执行", "复核"):
        return [], [], False
    section = _task_scope_section(text)
    match = READ_BUDGET_LINE_RE.search(section)
    value = match.group(1).strip() if match else ""
    missing: list[str] = []
    if _read_budget_is_placeholder(value):
        missing.append("读取预算")
    else:
        if not (READ_BUDGET_FILE_RE.search(value)
                or READ_BUDGET_RANGE_RE.search(value)):
            missing.append("文件数")
        if not READ_BUDGET_CMD_RE.search(value):
            missing.append("命令数")
        if not READ_BUDGET_CTX_RE.search(value):
            missing.append("开工前 ctx 阈值")
    if not missing:
        return [], [], False
    errors = ["缺读取预算要素（" + "、".join(missing) + "）"]
    hints = [
        "在 ## 边界 补「读取预算：≤N 个文件；≤N 次工具调用；"
        "开工前 ctx≤40%，达 60% 停手」"]
    return errors, hints, True


RESEARCH_TICKET_RE = re.compile(r"调研|评估")
PROCESS_INDEX_FIELD = "已查既有流程"


def _has_process_index_field(text: str) -> bool:
    return not _is_placeholder(_field_value(text, PROCESS_INDEX_FIELD))


def _process_index_issue(text: str, task_type: str) -> tuple[str, str]:
    """T201：调研/评估类缺「已查既有流程」时返回 (error, hint)。"""
    if (task_type in ("", "分析") and RESEARCH_TICKET_RE.search(text)
            and not _has_process_index_field(text)):
        return (
            "调研/评估类缺「已查既有流程：<指针/无命中>」",
            "先查 `.planning/portfolio/process-index.md`（digest「既有流程索引」段）；"
            "已有流程直接派执行，不派调研")
    return "", ""


def _task_kind_issues(raw_kind: str) -> tuple[list[str], list[str], bool, str]:
    """T237：事项类别必填/合法性；返回 (errors, hints, enforce_block, kind)。"""
    cleaned = _clean_verdict(raw_kind).lower()
    task_kind = cleaned if TASK_KIND_RE.match(cleaned) else ""
    if _is_placeholder(cleaned):
        return (
            ["缺「事项类别」（T237：cleanup/ops/docs/feature/bugfix/"
             "investigation/review；旧工单迁移同此）"],
            ["在 ## 边界 补「事项类别：<kind>」；新建工位/新任务未声明 "
             "dispatch start 直接 rc=2"],
            True, "",
        )
    if not task_kind:
        return (
            ["「事项类别」非法（须为小写英文 ID：" + "/".join(TASK_KINDS) + "）"],
            [], True, "",
        )
    return [], [], False, task_kind


def _change_type_issues(change_type: str,
                        text: str) -> tuple[list[str], list[str], bool]:
    """改动类型缺失/非法/feature 误标（T179）；返回 (errors, hints, block)。"""
    errors: list[str] = []
    hints: list[str] = []
    if not change_type:
        errors.append(
            "缺「改动类型」（旧工单迁移：验收断言/边界补 feature/bugfix/...；"
            "缺失只告警，不拒派）")
    elif change_type not in receipt_gate.CHANGE_TYPES:
        errors.append(
            "「改动类型」非法（须为英文 ID："
            + "/".join(receipt_gate.CHANGE_TYPES) + "）")
    elif (change_type != "feature" and FEATURE_HINT_RE.search(
            _md_section(text, GOAL_HEADING_RE) or "")):
        errors.append(
            "改动类型标为小改，但目标含新增功能/模块迹象：请复核或改标 "
            "feature，由 reviewer 按 diff 判定")
        hints.append(
            "新增对外能力/接口/数据模型/跨模块流程必须按 feature 走四项设计；"
            "误标按 F5 阻断")
    return errors, hints, False


def validate_task_scope(text: str) -> tuple[list[str], dict, list[str]]:
    """校验任务类型/固定输入/停手；返回 (错误清单, 解析结果, 修复提示)。

    只做机械判定，不判断派给谁，也不回显固定输入原值（数据安全）。
    `enforce_block` 区分拒派项与迁移告警：缺失任务类型（旧工单）只告警，
    非法类型/执行类缺项/复核缺 commit 才在 enforce 下拒派。
    """
    section = _task_scope_section(text)
    raw_type = _field_value(section, "任务类型")
    task_type = _clean_task_type(raw_type)
    fixed = _field_value(section, "固定输入")
    stop = _stop_value(section)
    cost = _cost_value(section)
    change_type = _change_type_value(text)
    kind_errors, kind_hints, kind_block, task_kind = _task_kind_issues(
        _field_value(section, "事项类别"))
    change_errors, change_hints, change_block = _change_type_issues(
        change_type, text)
    errors: list[str] = [*kind_errors, *change_errors]
    hints: list[str] = [*kind_hints, *change_hints]
    enforce_block = kind_block or change_block
    if not raw_type.strip():
        errors.append(
            "缺「任务类型」（旧工单迁移：按 D10 补 决策/分析/执行/复核/其他；"
            "缺失只告警，不拒派）")
    elif not task_type:
        errors.append("「任务类型」非法（须为 决策/分析/执行/复核/其他）")
        enforce_block = True
    elif task_type == "执行":
        scope_errors, scope_hints, scope_block = _execution_scope_issues(
            fixed, stop, cost)
        errors.extend(scope_errors)
        hints.extend(scope_hints)
        enforce_block = enforce_block or scope_block
    elif task_type == "分析":
        hints.append(
            "分析类（取证/调研/诊断）→ Scout/runner 诊断任务；"
            "worker 自检项同此路由；内部业务判断 → helm/planner，不派执行位")
    elif task_type == "决策":
        hints.append("决策类 → helm/planner 拍板，不派执行位")
    elif task_type == "复核":
        if not _has_commit_ref(fixed):
            errors.append(
                "复核类固定输入须为评审对象 commit（7-40 位 sha 或含 commit "
                "字样，不能为空/占位/「无」）")
            enforce_block = True
        hints.append("复核类固定评审对象 commit，只做定向检查")
    else:  # 其他
        hints.append("按验收断言给证据类型，不硬性要求固定输入")
    process_error, process_hint = _process_index_issue(text, task_type)
    if process_error:
        errors.append(process_error); hints.append(process_hint)
        enforce_block = True
    read_errors, read_hints, read_block = _read_budget_issues(text, task_type)
    errors.extend(read_errors)
    hints.extend(read_hints)
    enforce_block = enforce_block or read_block
    values = {
        "task_type": task_type,
        "task_kind": task_kind,
        "change_type": change_type,
        "applicable": bool(task_type),
        "has_fixed_input": not _is_placeholder(fixed),
        "has_stop": not _is_placeholder(stop),
        "has_cost_cap": not _is_placeholder(cost),
        "has_read_budget": not read_errors,
        "enforce_block": enforce_block,
    }
    return errors, values, hints


def _plan_boundary_settings(root: Path) -> tuple[str, tuple[str, ...] | None]:
    """`preflight.planBoundary.mode`（warn|off）与关键词；非法回落 warn。"""
    try:
        preflight = crew_config.load_config(root).get("preflight") or {}
        section = preflight.get("planBoundary") if isinstance(preflight, dict) else None
    except (OSError, TypeError, ValueError):
        return "warn", None
    if not isinstance(section, dict):
        return "warn", None
    mode = str(section.get("mode") or "warn").strip().lower()
    if mode not in ("warn", "off"):
        mode = "warn"
    raw = section.get("keywords")
    keywords = None
    if isinstance(raw, list):
        cleaned = tuple(str(item).strip() for item in raw if str(item).strip())
        keywords = cleaned or None
    return mode, keywords


def check_plan_boundary(root: Path) -> dict:
    """T201：plan 中规则类段落 warn（可配置 `preflight.planBoundary`）。"""
    source = f"{root}/.planning/*/task_plan.md"
    mode, keywords = _plan_boundary_settings(root)
    if mode == "off":
        return _check("plan_boundary", available=True, ok=True,
                      value="关闭（preflight.planBoundary.mode=off）", source=source)
    issues = plan_checks.rule_sections(root, keywords)
    if not issues:
        return _check("plan_boundary", available=True, ok=True,
                      value="通过（plan 无规则类段落）", source=source)
    return _check(
        "plan_boundary", available=True, ok=False,
        value=f"{len(issues)} 处规则类段落（plan 只写状态/决策/待办）",
        source=source, detail="\n".join(issues[:20]))


def _task_scope_mode(root: Path) -> str:
    """`preflight.taskScope.mode`（warn|enforce）；缺失/非法回落 warn。"""
    try:
        preflight = crew_config.load_config(root).get("preflight")
        scope = preflight.get("taskScope") if isinstance(preflight, dict) else None
        mode = str(scope.get("mode") or "warn") if isinstance(scope, dict) else "warn"
    except (OSError, TypeError, ValueError):
        return "warn"
    return mode if mode in TASK_SCOPE_MODES else "warn"


def check_task_scope(ticket: Path, mode: str = "warn") -> dict:
    """⑫ 任务类型/固定输入/停手校验（仅 --ticket；warn 只告警，enforce 拒派）。"""
    source = str(ticket)
    try:
        text = ticket.read_text(encoding="utf-8")
    except OSError as exc:
        return _unavailable("task_scope", f"工单不可读：{exc}", source)
    errors, values, hints = validate_task_scope(text)
    ok = not errors
    if ok:
        value = (f"通过（任务类型={values['task_type']}；"
                 f"改动类型={values['change_type']}）")
        if hints:
            value += "；" + "；".join(hints)
        detail = "\n".join(hints)
    else:
        prefix = ("enforce 模式拒绝派出"
                  if mode == "enforce" and values["enforce_block"] else
                  ("warn 模式只告警" if mode == "warn"
                   else "enforce 模式仅告警（非拒派项）"))
        value = f"{prefix}（{len(errors)} 项）：" + "；".join(errors)
        # P2-1：默认（不带 --json）也要看得到修复提示，并入 value 一行。
        if hints:
            value += "；修复：" + "；".join(hints)
        detail = "\n".join([*errors, *hints])
    item = _check("task_scope", available=True, ok=ok, value=value,
                  source=source, detail=detail)
    item.update({
        "mode": mode,
        "applicable": values["applicable"],
        "enforce_block": values["enforce_block"],
        "errors": errors,
        "hint": hints,
        "task_type": values["task_type"],
        "change_type": values["change_type"],
        "has_read_budget": values["has_read_budget"],
    })
    return item


def _ticket_wording_settings(root: Path) -> tuple[str, tuple[str, ...]]:
    """`preflight.ticketWording`（warn|off + keywords）；缺失/非法回落默认。"""
    section = None
    try:
        preflight = crew_config.load_config(root).get("preflight") or {}
        section = preflight.get("ticketWording") if isinstance(preflight, dict) else None
    except (OSError, TypeError, ValueError):
        section = None
    if not isinstance(section, dict):
        return "warn", TICKET_WORDING_DEFAULT_KEYWORDS
    mode = str(section.get("mode") or "warn").strip().lower()
    if mode not in TICKET_WORDING_MODES:
        mode = "warn"
    raw = section.get("keywords")
    keywords = TICKET_WORDING_DEFAULT_KEYWORDS
    if isinstance(raw, list):
        cleaned = tuple(str(item).strip() for item in raw if str(item).strip())
        if cleaned:
            keywords = cleaned
    return mode, keywords


def _ticket_wording_scan(text: str,
                         keywords: tuple[str, ...]) -> tuple[bool, list[str]]:
    """执行类工单的实现式措辞扫描；返回 (是否适用, 命中行)。

    排除验收断言节（避免误伤正常断言）、代码块与禁止/反例语境行。
    """
    section = _task_scope_section(text)
    if _clean_task_type(_field_value(section, "任务类型")) != "执行":
        return False, []
    hits: list[str] = []
    in_fence = False
    in_acceptance = False
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if stripped.startswith("## "):
            in_acceptance = bool(ACCEPTANCE_HEADING_RE.match(stripped))
            continue
        if in_acceptance or not stripped or TICKET_WORDING_EXEMPT_RE.search(stripped):
            continue
        found = [kw for kw in keywords if kw in stripped]
        if found:
            hits.append(f"L{lineno} 命中「{'/'.join(found)}」：{stripped[:80]}")
    return True, hits


def check_ticket_wording(ticket: Path, root: Path) -> dict:
    """⑬ 执行类工单实现式措辞（仅 --ticket；warn 只告警，可配关）。"""
    source = str(ticket)
    mode, keywords = _ticket_wording_settings(root)
    if mode == "off":
        item = _check("ticket_wording", available=True, ok=True,
                      value="关闭（preflight.ticketWording.mode=off）",
                      source=source)
        item.update({"mode": mode, "applicable": True})
        return item
    try:
        text = ticket.read_text(encoding="utf-8")
    except OSError as exc:
        return _unavailable("ticket_wording", f"工单不可读：{exc}", source)
    applicable, hits = _ticket_wording_scan(text, keywords)
    if not applicable:
        item = _check("ticket_wording", available=True, ok=True,
                      value="不适用（非执行类）", source=source)
    elif not hits:
        item = _check("ticket_wording", available=True, ok=True,
                      value="通过（执行类工单无实现式措辞）", source=source)
    else:
        item = _check(
            "ticket_wording", available=True, ok=False,
            value=f"{len(hits)} 处实现式措辞（改为目标+真源指针，D2）",
            source=source, detail="\n".join(hits[:DETAIL_ITEMS_MAX]))
    item.update({"mode": mode, "applicable": applicable})
    return item


def check_layout(root: Path) -> dict:
    """T249：旧 `.git/crew`、旧配置路径、旧 runtime 角色文件残留检查（warn 附项）。"""
    problems: list[str] = []
    patterns = (".qoder/agents/crew/*.md", ".qoder/agents/*.md",
                ".qoder/agents/custom/*.md", ".opencode/agent/crew-*.md",
                ".opencode/agent/*.md", ".claude/agents/crew-*.md",
                ".claude/agents/*.md")
    legacy: list[str] = []
    for pattern in patterns:
        legacy.extend(path.relative_to(root).as_posix()
                      for path in root.glob(pattern) if path.is_file())
    if legacy:
        problems.append(f"旧 runtime 角色文件 {len(legacy)} 个（如 {sorted(legacy)[0]}）")
    if (root / ".planning/orchestration.json").is_file():
        problems.append("配置仍在旧路径 .planning/orchestration.json")
    if (root / ".git/crew").exists():
        problems.append("旧运行状态目录 .git/crew 残留")
    if problems:
        return _check(
            "layout", available=True, ok=False,
            value="；".join(problems[:5]),
            source=str(root),
            detail=("迁移：python3 scripts/init.py --yes；"
                    "说明见 references/role-extension.md"),
        )
    return _check("layout", available=True, ok=True,
                  value=".crew 统一布局（无旧残留）", source=str(root))


def collect_checks(root: Path, wake_ttl: int,
                   full: bool = False,
                   ticket: Path | None = None) -> tuple[list[dict], Path | None, str]:
    try:
        crew = resolve_crew_dir(root)
        crew_error = ""
    except CrewPathsError as exc:
        crew, crew_error = None, str(exc)
    checks = [
        check_wake(crew, wake_ttl, crew_error),
        check_ctxalert(crew, wake_ttl, crew_error),
        check_inbox(crew, crew_error, full=full),
        check_agents(root),
        check_helm_tab(root),
        check_board(root),
        check_guard(crew, crew_error),
    ]
    # 2.2.31 工单 07B：容量附项（同口径计数；展示不阻断——healthy 仍按既有检查项）
    capacity = check_capacity(root)
    capacity_check = {
        "id": "capacity",
        "label": "工位容量（附项）",
        "available": capacity["level"] != "unknown",
        "ok": capacity["level"] in ("ok", "warn"),
        "detail": f"{capacity['capacity']} level={capacity['level']}",
    }
    # T96 Phase A：⑨ 会话读量 + 首报（warn 不阻断，见模块 docstring）
    session_check = check_session(root)
    # T98/O1：占用声明覆盖（warn 附项，与 doctor claim.coverage 同口径）
    claim_check = check_claim(root, crew, crew_error)
    items = [*checks, capacity_check, session_check, claim_check,
             check_close_safety(crew, crew_error)]
    if ticket is not None:  # S3：⑪ 并行依赖分析；T170 B1：⑫ 任务范围；T207：⑬ 措辞
        items.append(check_parallel_analysis(ticket))
        items.append(check_task_scope(ticket, _task_scope_mode(root)))
        items.append(check_ticket_wording(ticket, root))
    # T201：plan 写入边界（warn 附项）
    items.append(check_plan_boundary(root))
    # T102：⑪ helm 名一致性（warn 附项；--ticket 时顺延）
    items.append(check_helm_name(root, crew, crew_error))
    # T236：跨仓工位（warn 附项；不改变退出码语义）
    items.append(check_repo(root))
    # T237：同类单工位/事项类别（warn 附项；只列清单不自动修）
    items.append(check_taskclass(root))
    # T249：.crew 统一布局/旧残留检查（warn 附项）
    items.append(check_layout(root))
    return items, crew, crew_error


_AGENT_CTX_RE = re.compile(
    r"^-\s+(?P<name>\S+)\s+status=\S+\s+ctx=(?P<ctx>[0-9.]+)k/1M\b")


def _detail_first_line(detail: str, limit: int = 200) -> str:
    """detail 首行按字节截断（不切坏 UTF-8）；无 detail 返回空串。"""
    line = detail.splitlines()[0].strip() if detail else ""
    data = line.encode("utf-8")
    if len(data) <= limit:
        return line
    return data[:limit].decode("utf-8", errors="ignore")


def _ctx_warn(root: Path) -> float:
    """helm.ctxWarn（默认 0.55，crew_config 唯一来源）；读配置失败回默认值。"""
    try:
        helm = crew_config.load_config(root).get("helm") or {}
        return float(helm.get("ctxWarn", crew_config.CTX_WARN))
    except (TypeError, ValueError):
        return crew_config.CTX_WARN


def over_threshold_agents(detail: str, warn_ratio: float) -> list[str]:
    """从 ④ detail 提取 ctx ≥ helm.ctxWarn（1M 对应的 k 值）的 agent，
    格式 `name ctx=NNNk`；无法解析 ctx 的行跳过（未知不冒充超阈）。"""
    threshold_k = warn_ratio * 1000  # ctx 以 k/1M 展示
    found: list[str] = []
    for line in detail.splitlines():
        match = _AGENT_CTX_RE.match(line.strip())
        if not match:
            continue
        try:
            ctx_k = float(match.group("ctx"))
        except ValueError:
            continue
        if ctx_k >= threshold_k:
            found.append(f"{match.group('name')} ctx={ctx_k:g}k")
    return found


def render_text(root: Path, crew: Path | None, crew_error: str,
                checks: list[dict]) -> str:
    marks = "①②③④⑤⑥⑦⑧⑨⑩⑪"
    lines = [f"preflight root={root} time={utc_now()}"]
    root_prefix = str(root) + "/"

    def _short(text: str) -> str:
        # 来源路径按仓根相对显示，省字节且足够定位；仓外原样保留。
        return text.replace(root_prefix, "") if root_prefix in text else text

    if crew is not None:
        lines[0] += f" crew={_short(str(crew))}"
    else:
        lines[0] += f" crew=不可用（{crew_error or '未知原因'}）"
    # A1：按实际项数渲染（容量/ctxalert 等附项也要显示），不再 zip 固定项数。
    # 每项一行（关键值 + 来源），不展开 detail 长段；明细走 --json。
    for index, item in enumerate(checks, 1):
        mark = marks[index - 1] if index <= len(marks) else f"{index}."
        title = item.get("title") or item.get("label") or item.get("id", "?")
        value = item.get("value") or item.get("detail") or "-"
        source = _short(item.get("source", "-"))
        available = "可用=是" if item["available"] else "可用=否"
        health = "健康" if item["ok"] else ("未知" if not item["available"] else "需关注")
        check_id = item.get("id")
        wake_exists = (check_id == "wake" and item["available"]
                       and not value.startswith("缺失"))
        if wake_exists and item["ok"]:
            # 未过期但有待办也算待处理（wake 存在即有事要做）。
            health = "待处理"
        lines.append(
            f"{mark} {title}：[{available}；{health}] "
            f"值={value}；来源={source}")
        if wake_exists and item["ok"]:
            body = _detail_first_line(item.get("detail", ""))
            if body and body not in value:
                lines.append(f"   叫醒正文：{body}")
        elif wake_exists:
            # T205：过期 wake 只标注生成时间与过期状态，不再展示旧叫醒正文。
            lines.append("   叫醒正文：已忽略（guard.wake 已过期）")
        elif (check_id == "ctxalert" and item["available"]
              and not value.startswith("缺失")):
            body = _detail_first_line(item.get("detail", ""))
            if body:
                lines.append(f"   告警正文：{body}")
        elif check_id == "agents" and item["available"]:
            over = over_threshold_agents(item.get("detail", ""), _ctx_warn(root))
            lines.append("   超阈 agent：" + "；".join(over) if over
                         else "   无超阈 agent")
        elif check_id == "session" and item["available"] and not item["ok"]:
            for alert in item.get("detail", "").splitlines()[:3]:
                if alert.strip():
                    lines.append(f"   告警：{alert.strip()}")
    lines.append("查询入口：crew-ops.py task running|open|ready|show｜"
                 "crew-ops.py handoff read|write｜crew-ops.py receipt pending")
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="crew-preflight.py",
        description="轮次预检：一次输出 guard.wake/guard.ctxalert/未读回执/agent+ctx/"
                    "总舵 tab 工位/看板新鲜度/guard pid/容量/会话读量/占用声明/"
                    "helm 名一致性（默认十二项）；--ticket 追加并行依赖分析、"
                    "任务范围与工单措辞校验（至十五项）。",
    )
    parser.add_argument(
        "--root", help="目标仓根（默认脚本所在仓，即 scripts/ 的上一级）")
    parser.add_argument("--json", action="store_true", help="输出 JSON（同检查项结构）")
    parser.add_argument(
        "--strict", action="store_true",
        help="任一检查不可用或不健康时退出码 1（默认检查器语义恒为 0）")
    parser.add_argument(
        "--wake-ttl", type=int, default=DEFAULT_WAKE_TTL_SECONDS,
        help=f"guard.wake 过期阈值秒数（默认 {DEFAULT_WAKE_TTL_SECONDS}）")
    parser.add_argument(
        "--full", action="store_true",
        help="展开 inbox 未读全量明细（默认只展示前 3 条并折叠计数）")
    parser.add_argument(
        "--summary", action="store_true",
        help="T204-E：只输出失败项+计数（≤2KB）；2.2.109 起默认即 summary")
    # 注：`--full` 已有（inbox 展开）；2.2.109 起同时表示逐项全量输出。
    parser.add_argument(
        "--ticket", metavar="工单",
        help="派单前置检查：校验 `## 并行依赖分析`、任务类型/固定输入/"
             "停手与执行类工单措辞（并行不合法恒 rc=1；任务范围/措辞"
             "默认 warn，任务范围可切 enforce，措辞可关）")
    return parser


SUMMARY_MAX_BYTES = 2048


def render_summary(checks: list[dict], crew_error: str | None) -> str:
    """T204-E：preflight 摘要，只列失败项+计数，硬封顶 2KB。"""
    failed = [item for item in checks
              if not item.get("available") or not item.get("ok")]
    lines = [f"# preflight 摘要：{len(checks)} 项，失败 {len(failed)}"]
    lines.append(
        "- 查询入口：crew-ops.py task running|open|ready|show｜"
        "crew-ops.py handoff read|write｜crew-ops.py receipt pending"
        "（见 references/orchestration-core.md）")
    if crew_error:
        lines.append(f"- crew-dir：{str(crew_error)[:160]}")
    for item in failed[:8]:
        detail = str(item.get("detail") or "不可用").replace("\n", " ")[:140]
        hint = str(item.get("hint") or "").replace("\n", " ")[:100]
        source = str(item.get("source") or "").replace("\n", " ")[:60]
        text = detail + (f"；修复：{hint}" if hint else "")
        lines.append(f"- {item.get('id')}：{text}" + (
            f"（来源：{source}）" if source else ""))
    if len(failed) > 8:
        lines.append(f"…另有 {len(failed) - 8} 项失败（--json 看全量）")
    healthy = len(checks) - len(failed)
    lines.append(f"- 健康 {healthy} 项（告警 {len(failed)}；--full 看逐项）"
                 if failed else "- 全部通过")
    text = "\n".join(lines) + "\n"
    suffix = "\n〔已截断〕\n"
    budget = SUMMARY_MAX_BYTES - len(suffix.encode("utf-8"))
    if len(text.encode("utf-8")) > SUMMARY_MAX_BYTES:
        # P2-1：截断后缀计入 2KB 预算，先预留后缀再切正文。
        text = text.encode("utf-8")[:budget].decode("utf-8", "ignore") + suffix
    return text


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    started = time.monotonic()
    args = build_parser().parse_args(argv)
    root = Path(args.root).expanduser().resolve() if args.root else SCRIPT_ROOT
    ticket = Path(args.ticket).expanduser().resolve() if args.ticket else None
    checks, crew, crew_error = collect_checks(
        root, args.wake_ttl, full=args.full, ticket=ticket)
    # 附项（capacity/session/claim/helmname）只展示，不改变退出码语义
    # （07B / T96 / T98 / T102 warn 不阻断）
    # task_scope：warn 只告警；enforce 下只有拒派项（enforce_block）才让
    # 顶层 ok=False / --strict / --ticket rc 生效（旧工单缺失类型不拒派）。
    scope_item = next((item for item in checks
                       if item.get("id") == "task_scope"), None)
    scope_blocked = bool(scope_item is not None
                         and scope_item.get("mode") == "enforce"
                         and scope_item.get("enforce_block"))
    healthy = (all(item["available"] and item["ok"] for item in checks
                   if item.get("id") not in ("capacity", "session", "claim",
                                             "helmname", "task_scope",
                                             "ticket_wording", "taskclass",
                                             "closecheck"))
               and not scope_blocked)
    if args.summary or (not args.json and not args.full):
        sys.stdout.write(render_summary(checks, crew_error))
    elif args.json:
        payload = {
            "generated_at": utc_now(),
            "root": str(root),
            "crew_dir": str(crew) if crew is not None else None,
            "crew_error": crew_error,
            "strict": args.strict,
            "ok": healthy,
            "checks": checks,
            "task_scope": ({key: scope_item.get(key) for key in (
                "mode", "ok", "applicable", "enforce_block", "errors",
                "hint", "task_type", "task_kind", "change_type",
                "has_read_budget")}
                if scope_item is not None else None),
            "ticket_wording": ({
                key: next((item for item in checks
                           if item.get("id") == "ticket_wording"), {}).get(key)
                for key in ("mode", "ok", "applicable", "value", "detail")}
                if ticket is not None else None),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(render_text(root, crew, crew_error, checks))
    rc = 0
    if args.strict and not healthy:
        rc = 1
    if ticket is not None:
        parallel = next(item for item in checks if item.get("id") == "parallel")
        if not parallel["ok"]:
            rc = 1
        scope = next(item for item in checks if item.get("id") == "task_scope")
        if scope.get("mode") == "enforce" and scope.get("enforce_block"):
            rc = 1
    crew_config.debug_event(root, "crew-preflight.py", raw_argv, rc=rc,
                            started=started)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
