"""capacity/status 查询入口。"""

from __future__ import annotations

import argparse
from pathlib import Path

from ..core import capacity as crew_capacity
from ..core.paths import CrewPathsError, crew_dir
from .base import ONLINE_AGENT_STATUSES, DispatchError, load_config, print_json
from .herdr import herdr_agents, herdr_agents_detail
from .prompt_queue import prompt_queue_rows
from .state import load_registry


def _render_status_lines(detail: list[dict], registry: dict,
                         show_all: bool) -> list[str]:
    """S2：默认只列在线（working/idle/blocked/pending），历史/done 折叠计数。"""
    online = [item["name"] for item in detail
              if item["status"] in ONLINE_AGENT_STATUSES]
    retired = [item["name"] for item in detail
               if item["status"] not in ONLINE_AGENT_STATUSES]
    names = online + retired if show_all else online
    lines = [f"Herdr agents：{', '.join(names) or '（无）'}"]
    if not show_all and retired:
        lines.append(f"历史/done {len(retired)} 个（--all 展开）")
    lines.append(f"dispatch 托管：{', '.join(sorted(registry)) or '（无）'}")
    return lines



def cmd_capacity(args: argparse.Namespace, root: Path) -> int:
    """本仓 crew 工位计数（2.2.31 工单 07B）。

    口径（与 crew-preflight/crew-guard 调用同一函数、数字可对账；pane-audit
    复用白名单常量做排除判定、无计数出口——工单 08 建议 7 对齐表述）：
    herdr agent 满足——cwd 在本仓或 linked worktree（跨项目不误计；cwd 缺失
    沿用包含）、name 非空（个人 TUI 自然排除）、非总舵（helm 名/Captain 前缀）、
    非白名单工位（Captain·/流程优化· 按名前缀；tab label 不作为判定——可伪造）。
    headless crew-claude.py run 不占 pane 不计入。
    """
    config = load_config(root)
    helm_name = str((config.get("helm") or {}).get("agentName") or "").strip()
    agents = herdr_agents()
    cap = crew_capacity.count_crew_agents(agents, root, helm_name)
    cfg = crew_capacity.load_capacity_config(root)
    level = ("ok" if cap["total"] <= cfg["warn"]
             else "warn" if cap["total"] < cfg["hard"] else "hard")
    if args.json:
        print_json({"capacity": cap, "config": cfg, "level": level})
    else:
        print(f"crew 工位 {cap['total']}（warn={cfg['warn']} hard={cfg['hard']} "
              f"level={level}）")
        print(f"工位清单：{', '.join(cap['names']) or '（无）'}")
        if cap["excludedHelm"]:
            print(f"排除总舵：{', '.join(cap['excludedHelm'])}")
        if cap["excludedWhitelist"]:
            print(f"排除白名单：{', '.join(cap['excludedWhitelist'])}")
        if cap["excludedExternal"]:
            print(f"排除外部项目 agent：{cap['excludedExternal']} 个")
    return 0



def cmd_status(args: argparse.Namespace, root: Path) -> int:
    try:
        state_dir = crew_dir(root)
    except CrewPathsError as exc:
        raise DispatchError(str(exc), 3) from exc
    detail = herdr_agents_detail()
    registry = load_registry(root)
    queues = prompt_queue_rows(root)
    payload = {
        "crewDir": str(state_dir),
        "agents": [item["name"] for item in detail],
        "managed": registry,
        "agentsDetail": detail,
        "promptQueues": queues,
    }
    if args.json:
        print_json(payload)
    else:
        print(f"crewDir：{state_dir}")
        for line in _render_status_lines(detail, registry, getattr(args, "all", False)):
            print(line)
        for line in _render_prompt_queue_lines(queues):
            print(line)
    return 0



def _render_prompt_queue_lines(rows: list[dict]) -> list[str]:
    """P0/FB-032：status/list 共用的排队首单可读行。"""
    lines = []
    for row in rows:
        age = ("—" if row.get("ageSeconds") is None
               else f"{row['ageSeconds']}s")
        inflight = "  inflight=1" if row.get("inflight") else ""
        lines.append(
            f"排队 {row['agent']}  source={row.get('source') or '?'}  "
            f"task={row.get('task') or '—'}  count={row.get('count')}  "
            f"age={age}  deadline={row.get('deadline') or '—'}  "
            f"reason={row.get('reason')}{inflight}")
    return lines
