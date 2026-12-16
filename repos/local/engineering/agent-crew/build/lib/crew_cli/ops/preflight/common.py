#!/usr/bin/env python3
"""轮次预检：一次输出默认十二项开工检查；缺失或命令失败一律标注「不可用/未知」，
不崩、不误报（检查器语义）。

编号按默认渲染（附项：⑧ 容量、⑨ 会话、⑩ 占用声明、⑪ plan 边界、⑫ helm 名）：
  ① guard.wake 新鲜度：有无 / 首行 generated_at / 是否超过 TTL（默认 7200s）
  ② guard.ctxalert（T114）：ctx 告警/交接预警独立留痕，与 wake 并列展示
  ③ 未读回执：inbox 文件；T42 已读游标（inbox-read-cursor.json）就绪时按其扣减，
     未就绪或损坏时按全部回执计数并标注
  ④ herdr agent 状态 + ctx：本仓（含 `git worktree list` 的 linked worktree）cwd 的
     agent；ctx 来自 statusline 文件（唯一源，不读屏；缺失/过期/schema 非法标未知）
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
     未填占位符拒绝。单切片工单可省略该节（不适用跳过）；多切片（切片条目 ≥2）
     或声明并行缺失 → rc=1。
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

import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path

from ...core import util as crew_util  # noqa: E402  # ctx 文件源读取 / flock 探测唯一实现

SCRIPT_ROOT = Path(__file__).resolve().parents[3]
PLAN_STATUS = Path(__file__).resolve().parents[3] / "scripts" / "plan-status.py"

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
DISPATCH_COMMAND_RE = re.compile(
    r"(?:dispatch\.py|crew\s+dispatch)\s+(?:prompt|start)\b")
DISPATCH_HELP_RE = re.compile(
    r"(?:dispatch\.py|crew\s+dispatch)\s+(?:prompt|start)\s+(?:--help|-h)\b")
FIRST_REPORT_RE = re.compile(r"--handoff-read-bytes\b")  # 首报回执唯一机械锚点
FIRST_REPORT_ANY_RE = re.compile(
    r"(?:crew-msg\.py|crew\s+msg)\s+write\b")  # T187：任意角色首报锚点（直读统计用）
# T195：接手/新会话首报前必须查历史（crew-read.py history 或 crew-history.py）
HISTORY_CMD_RE = re.compile(
    r"(?:crew-read(?:\.py)?|crew\s+read)\s+history\b")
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
        generated = generated.replace(tzinfo=UTC)
    return generated.astimezone(UTC)


def _check(check_id: str, *, available: bool, ok: bool, value: str,  # noqa: PLR0913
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


def _read_ctxalert_entries(crew: Path) -> tuple[dict[str, dict[str, dict]], list[str]]:  # noqa: C901, PLR0912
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


def check_ctxalert(crew: Path | None, ttl: int = DEFAULT_WAKE_TTL_SECONDS,  # noqa: C901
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


