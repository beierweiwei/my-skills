"""dispatch CLI 参数解析器装配与 main 入口。"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from ..core import config as crew_config
from ..core.paths import CrewPathsError
from .base import RUNTIMES, DispatchError, load_config
from .close import cmd_close
from .deliver import cmd_compose
from .list import cmd_list
from .notify import cmd_notify
from .pane import cmd_pane
from .prompt import cmd_prompt
from .reuse import cmd_reuse
from .start import cmd_start
from .status import cmd_capacity, cmd_status
from .tab import cmd_tab
from .worktree import cmd_worktree


def _add_compose_parser(sub) -> None:
    compose_p = sub.add_parser(
        "compose", help="组合 dry-run（不启动、不写项目）",
        description="组合 dry-run：runtime 按 显式 --runtime > agents 配置 > registry 解析；"
                    "registry 损坏/并列直接报错不回落 default（修复见错误提示）。")
    compose_p.add_argument("--role", required=True)
    compose_p.add_argument(
        "--runtime", choices=list(RUNTIMES),
        help="显式指定 runtime（优先且不读 registry；未指定时按 agents 配置 > registry 解析）")
    compose_p.add_argument("--json", action="store_true")
    compose_p.set_defaults(func=cmd_compose)



def _add_dedupe_parser(parser, *, notify: bool = False) -> None:
    """T235：派单类型/去重键/改派/多目标/资源占位参数。"""
    parser.add_argument(
        "--kind", choices=["task", "broadcast"],
        help="派单类型：task 有执行 owner 且期待回执；broadcast 通报一对多。"
             "缺省按 --task/--dedupe-key 推断，消息首行 `kind: task|broadcast` 次之")
    parser.add_argument(
        "--dedupe-key",
        help="显式去重键（优先于 task 归一化）；执行派单无 task/key 默认 block")
    parser.add_argument(
        "--force-cross-repo", dest="force_cross_repo", action="store_true",
        help="T236：跨仓工位护栏人工逃生口；必须同时给 --reason（≥10 字），"
             "仅 helm/firstmate/手工 CLI 或 repoGuard.forceActors 可用，"
             "3 次/小时/发送方/仓对")
    parser.add_argument(
        "--allow-multi-target", dest="allow_multi_target", action="store_true",
        help="显式允许同一正文发多个目标；必须同时给 --reason，台账留痕")
    parser.add_argument(
        "--reason", default="",
        help="放行/改派/强制重发的原因（--force / --allow-multi-target / --supersedes 必填）")
    parser.add_argument(
        "--replay", action="store_true",
        help="T238：幂等跳过人工重投（等价 --force；自动留痕 reason=replay），"
             "用于 queued 未消费或确认需同文重发")
    parser.add_argument(
        "--supersedes", metavar="DISPATCH_ID",
        help="改派：把旧派单标 superseded 并向旧 owner 发 [stop]（每小时 ≤3 次）")
    parser.add_argument(
        "--files", action="append", default=None,
        help="本派单预计改动的仓库相对路径（可重复）；被其他 owner 占用时默认 block")
    if notify:
        parser.add_argument(
            "--task", default=None,
            help="单 owner 通知的任务标识；带 task/key 的 notify 按 task 类型查重")



def _add_start_parser(sub) -> None:
    start_p = sub.add_parser(
        "start", help="启动角色（组合 + 运行时交付）",
        description="启动角色（组合 + 运行时交付）。worker 必须先用 "
                    "`crew dispatch tab create --workspace <ws> --label <流>·<角色> "
                    "--cwd <项目根>` 建独立 tab，再对该 tab 的 pane start；"
                    "在总舵 agent 所在 tab 启动会被拒绝（rc=2，仅 "
                    "--allow-helm-tab 显式放行并留痕，T118/FB-087）。")
    start_p.add_argument("--role", required=True)
    start_p.add_argument(
        "--runtime", choices=list(RUNTIMES),
        help="显式指定 runtime（优先且不读 registry；未指定时按 agents 配置 > registry 解析，"
             "registry 损坏/并列直接报错不回落 default）")
    start_p.add_argument("--pane", help="Qoder/claude 目标 pane；opencode 为 split 源 pane")
    start_p.add_argument("--name", help="显式 Herdr/dispatch 实例名（默认 helm 用配置 helm.agentName，其余派生）")  # noqa: E501
    start_p.add_argument("--instance", type=int, help="同角色多实例编号（Herdr 名后缀）")
    start_p.add_argument("--permission-mode",
                         help="透传 qoder/claude --permission-mode（claude 侧归一化 "
                              "bypassPermissions 等形态）；缺省取配置 agents.permissionMode；"
                              "opencode 由角色模板承担（传即拒绝 rc=2）")
    start_p.add_argument("--model", help="透传运行时模型（qoder/opencode：-m <model>；claude：--model <model>；空不传）")  # noqa: E501
    start_p.add_argument(
        "--allow-helm-tab", action="store_true",
        help="显式允许目标 pane 与总舵 agent 同 tab 启动；默认 rc=2 拒绝，"
             "agent-log 记 helmTabOverride 与前后 tab（T118/FB-087）")
    start_p.add_argument(
        "--force", action="store_true",
        help="容量超限人工覆盖（07B）：>hard 拒建时显式放行，agent-log 记 "
             "capacityOverride=force 与前后计数；helm 角色天然豁免（换舵净工位不增）")
    start_p.add_argument(
        "--message-file", dest="message_file", default=None,
        help="启动成功后原子排队首条工单（文件路径；首报窗口入队，首报后自动重投）")
    start_p.add_argument("--task", default=None,
                         help="配合 --message-file 的任务标识（查重/日志）")
    start_p.add_argument(
        "--task-kind",
        help="T237：事项类别（cleanup/ops/docs/feature/bugfix/investigation/"
             "review）；新工位/新任务未声明 rc=2（helm 启动豁免）。有 --task "
             "时可从任务协议读取，显式参数优先")
    start_p.add_argument("--require-receipt", action="store_true",
                         help="强制追加 ≤60B 回执提醒（worker 派单默认追加；helm/firstmate 除外）")
    start_p.add_argument("--no-require-receipt", action="store_true",
                         help="关闭回执提醒（worker 派单默认追加；兼容旧参数）")
    start_p.add_argument("--with-read-budget", action="store_true",
                         help="显式追加读取预算块（默认不追加）")
    start_p.add_argument("--no-read-budget", action="store_true",
                         help="兼容旧参数：不追加读取预算块（现为默认）")
    _add_dedupe_parser(start_p)
    start_p.add_argument("--json", action="store_true")
    start_p.set_defaults(func=cmd_start)



def _add_prompt_parser(sub) -> None:
    prompt_p = sub.add_parser(
        "prompt",
        help="向 dispatch 托管的 agent 发提示（目标 pane 聚焦/无法判定时拒绝注入，rc=2）")
    prompt_p.add_argument("--agent", required=True)
    prompt_p.add_argument("--message", default=None,
                          help="消息文件路径（2.2.32/T76/B3：只接受已存在文件；"
                               "内联文本拒绝 rc=1；与 --message-file 等价，二选一）")
    prompt_p.add_argument("--message-file", dest="message_file", default=None,
                          help="消息文件路径（推荐形态；与 --message 等价，二选一）")
    prompt_p.add_argument("--task", help="任务/工单标识（agent-log 归因用）")
    prompt_p.add_argument(
        "--allow-unknown-ctx", action="store_true",
        help="保留兼容：ctx 未知先按最后已知水位过阈值门（T334），未达线放行并审计")
    prompt_p.add_argument(
        "--compact", action="store_true",
        help="投递裸 /compact 压缩命令（T144/FB-092）：worker ctx >40%% 时仍放行"
             "并落 agent-log compact=1；≥60%% 不豁免；与 --message/--message-file 互斥")
    prompt_p.add_argument("--require-receipt", action="store_true",
                          help="强制追加 ≤60B 回执提醒（worker 派单默认追加；helm/firstmate 除外）")
    prompt_p.add_argument("--no-require-receipt", action="store_true",
                          help="关闭回执提醒（worker 派单默认追加；兼容旧参数）")
    prompt_p.add_argument("--with-read-budget", action="store_true",
                          help="显式追加读取预算块（默认不追加）")
    prompt_p.add_argument("--no-read-budget", action="store_true",
                          help="兼容旧参数：不追加读取预算块（现为默认）")
    prompt_p.add_argument(
        "--flush", action="store_true",
        help="首报后重投：注入 prompt-queue 中该 agent 的排队消息并清队列（"
             "T111/FB-082；无排队消息为 no-op）")
    prompt_p.add_argument(
        "--force", action="store_true",
        help="T235：派单查重命中时人工兜底放行，必须同时给 --reason")
    _add_dedupe_parser(prompt_p)
    prompt_p.add_argument("--json", action="store_true")
    prompt_p.set_defaults(func=cmd_prompt)



def _add_notify_parser(sub) -> None:
    notify_p = sub.add_parser(
        "notify",
        help="跨项目通知：先落收件方 inbox，再 herdr agent prompt（输入区不可注入"
             "或硬门命中则只落 inbox + 通知，delivery=inbox_fallback）；"
             "--workspace+--role 解析活跃代际，--agent 直发，--ack 标记已处理")
    notify_p.add_argument("--agent", help="外部 agent 名（旧用法，直发）")
    notify_p.add_argument("--workspace", help="workspace_id（与 --role 同用）")
    notify_p.add_argument("--role",
                          help="角色名（与 --workspace 同用）；helm 按代际解析，"
                               "其他角色要求唯一匹配，多实例用 --agent")
    notify_p.add_argument("--message",
                          help="通知正文文件路径（2.2.32/T76/B3：只接受已存在文件；"
                               "内联文本拒绝；--ack 时不需要）")
    notify_p.add_argument("--message-file", dest="message_file", default=None,
                          help="通知正文文件路径（推荐形态；与 --message 等价，二选一）")
    notify_p.add_argument("--ack", metavar="ID",
                          help="把收件方 inbox 中的通知标记 processed（终结未处理口径）")
    notify_p.add_argument("--require-receipt", action="store_true",
                          help="显式追加 ≤60B 回执提醒（notify 默认不追加）")
    notify_p.add_argument("--no-require-receipt", action="store_true",
                          help="兼容旧参数：不追加回执要求行（notify 默认不追加）")
    notify_p.add_argument(
        "--force", action="store_true",
        help="T235：派单查重命中时人工兜底放行，必须同时给 --reason")
    notify_p.add_argument(
        "--force-inject", dest="force_inject", action="store_true",
        help="T221：输入区 verdict=content/unknown 时仍显式注入并留痕；"
             "不绕过 done/working/blocked/审批硬门")
    _add_dedupe_parser(notify_p, notify=True)
    notify_p.add_argument("--json", action="store_true")
    notify_p.set_defaults(func=cmd_notify)



def _add_close_parser(sub) -> None:
    close_p = sub.add_parser("close", help="关闭 dispatch 托管的 agent")
    close_p.add_argument("--agent", required=True)
    close_p.add_argument("--force", action="store_true",
                         help="目标 working/blocked 时人工确认关闭（必须同时给 --reason）")
    close_p.add_argument("--reason", default="",
                         help="--force 的关闭原因（留痕 agent-log；awaiting_approval 恒拒）")
    close_p.add_argument(
        "--by-owner", dest="by_owner", action="store_true",
        help="T238：worker 自关工位必须显式声明并同时给 --reason（留痕）；"
             "helm/firstmate/手工 CLI 不需要")
    close_p.add_argument("--json", action="store_true")
    close_p.set_defaults(func=cmd_close)



def _add_status_parser(sub) -> None:
    status_p = sub.add_parser("status", help="角色/agent/工位状态")
    status_p.add_argument("--json", action="store_true")
    status_p.add_argument(
        "--all",
        action="store_true",
        help="展开历史/done agent 全量名（默认只列在线并折叠计数）",
    )
    status_p.set_defaults(func=cmd_status)



def _add_capacity_parser(sub) -> None:
    cap_p = sub.add_parser(
        "capacity",
        help="本仓 crew 工位计数（07B）：含 firstmate/worker pane；排除总舵、"
             "Captain·/流程优化· 白名单工位、无 name 个人 TUI；跨 workspace 不误计；"
             "headless crew claude run 不占 pane 不计入；与 preflight/guard/"
             "pane-audit 同口径")
    cap_p.add_argument("--json", action="store_true")
    cap_p.set_defaults(func=cmd_capacity)



def _add_list_parser(sub) -> None:
    list_p = sub.add_parser("list", help="列出角色文件与可发现性")
    list_p.add_argument("--stale", action="store_true",
                        help="只读列出 registry 死记录（agent 不在 herdr 且 pane 不存在；不删除）")
    list_p.add_argument("--queues", action="store_true",
                        help="只读列出 prompt-queue 排队首单（agent/source/age/原因）")
    list_p.add_argument("--json", action="store_true")
    list_p.set_defaults(func=cmd_list)



def _add_tab_parser(sub) -> None:
    tab_p = sub.add_parser("tab", help="建/关 tab")
    tab_sub = tab_p.add_subparsers(dest="tab_command", required=True)
    tab_create = tab_sub.add_parser("create")
    tab_create.add_argument("--workspace")
    tab_create.add_argument("--cwd")
    tab_create.add_argument("--label")
    tab_create.add_argument("--no-focus", action="store_true")
    tab_create.add_argument(
        "--near", metavar="AGENT",
        help="就近建 tab：以目标 agent 所在 tab 为锚，新 tab 建在其后一位"
             "（socket tab.move；锚在末尾时不移动）")
    tab_create.add_argument("--json", action="store_true")
    tab_create.set_defaults(func=cmd_tab)
    tab_close = tab_sub.add_parser("close")
    tab_close.add_argument("--tab", required=True)
    tab_close.add_argument(
        "--caller",
        help="关闭方归因（FB-061）：dispatch|pane-audit|crew-reaper|guard 等，"
             "原样透传进 agent-log；缺省按环境变量 CREW_CALLER，再缺省记 dispatch")
    tab_close.set_defaults(func=cmd_tab)



def _add_pane_parser(sub) -> None:
    pane_p = sub.add_parser("pane", help="split/close pane")
    pane_sub = pane_p.add_subparsers(dest="pane_command", required=True)
    pane_split = pane_sub.add_parser(
        "split",
        description="临时拆 pane。worker 请勿用 split 建工位：先用 "
                    "`crew dispatch tab create --workspace <ws> --label <流>·<角色> "
                    "--cwd <项目根>`；源 pane 在总舵 tab 时仅告警不阻断"
                    "（T118/FB-087）。")
    pane_split.add_argument("--pane", required=True)
    pane_split.add_argument("--direction", choices=["right", "down"])
    pane_split.add_argument("--cwd")
    pane_split.add_argument("--env", action="append")
    pane_split.add_argument("--no-focus", action="store_true")
    pane_split.set_defaults(func=cmd_pane)
    pane_close = pane_sub.add_parser("close")
    pane_close.add_argument("--pane", required=True)
    pane_close.add_argument(
        "--caller",
        help="关闭方归因（FB-061）：dispatch|pane-audit|crew-reaper|guard 等，"
             "原样透传进 agent-log；缺省按环境变量 CREW_CALLER，再缺省记 dispatch")
    pane_close.set_defaults(func=cmd_pane)



def _add_reuse_parser(sub) -> None:
    reuse_p = sub.add_parser(
        "reuse", help="查询可复用的已完成工位（只提示，不自动发送，T202）")
    reuse_p.add_argument(
        "--task", help="任务 ID；省略时须给 --role（查同角色 idle 工位，T239）")
    reuse_p.add_argument("--role")
    reuse_p.add_argument(
        "--flow", help="T239：只列该 flow 的工位（flow:<name>/ 前缀或归一后同名）")
    reuse_p.add_argument(
        "--task-kind",
        help="T237：只列同类事项工位（cleanup/ops/docs/feature/bugfix/"
             "investigation/review；缺声明工位排除并给补录提示）")
    reuse_p.add_argument("--json", action="store_true")
    reuse_p.set_defaults(func=cmd_reuse)



def _add_worktree_parser(sub) -> None:
    wt_p = sub.add_parser(
        "worktree",
        help="worktree 创建唯一入口（herdr worktree create + 登记 sidecar）")
    wt_sub = wt_p.add_subparsers(dest="worktree_command", required=True)
    wt_create = wt_sub.add_parser("create")
    wt_create.add_argument("--stream", required=True, help="所属流（登记字段）")
    wt_create.add_argument("--branch", required=True)
    wt_create.add_argument("--base", help="基线 ref（缺省取配置 worktree.baseBranch > symbolic-ref）")  # noqa: E501
    wt_create.add_argument("--path", help="目标 checkout 路径（缺省按 herdr 规则 <worktrees.directory>/<repo>/<branch-slug>）")  # noqa: E501
    wt_create.add_argument("--label", help="Herdr workspace 标签（透传 herdr）")
    wt_create.add_argument("--owner", help="登记 owner（缺省取当前 agent 名）")
    wt_create.add_argument(
        "--expect-toplevel",
        help="期望主仓根（与配置 worktree.expectedToplevel 同义；不符即拒）")
    wt_create.add_argument(
        "--expect-remote",
        help="期望 remote URL（与配置 worktree.expectedRemote 同义；不符即拒）")
    wt_create.add_argument(
        "--expect-base",
        help="期望主分支（与配置 worktree.expectedBase 同义；解析后的 base 不符即拒）")
    wt_create.add_argument("--json", action="store_true")
    wt_create.set_defaults(func=cmd_worktree)



# 固定顶层 usage 换行，避免 argparse 3.12/3.14 对 `...` 折行差异（输出与基线一致）
_DISPATCH_USAGE = (
    "crew dispatch [-h] [--root ROOT]\n"
    "                   {compose,start,prompt,notify,close,status,capacity,list,"
    "tab,pane,reuse,worktree} ..."
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dispatch.py",
        usage=_DISPATCH_USAGE,
        description="唯一派单入口：compose/start/prompt/close/notify/status/list/tab/pane/reuse/worktree",
    )
    parser.add_argument("--root", default=".", help="项目仓根（默认 cwd）")
    sub = parser.add_subparsers(dest="command", required=True)
    _add_compose_parser(sub)
    _add_start_parser(sub)
    _add_prompt_parser(sub)
    _add_notify_parser(sub)
    _add_close_parser(sub)
    _add_status_parser(sub)
    _add_capacity_parser(sub)
    _add_list_parser(sub)
    _add_tab_parser(sub)
    _add_pane_parser(sub)
    _add_reuse_parser(sub)
    _add_worktree_parser(sub)
    return parser



def _warn_legacy_read_budget(root: Path) -> None:
    """需求9 P2：`dispatch.readBudget` 旧配置已失效，仅 `--with-read-budget` 生效。"""
    try:
        config = load_config(root)
    except DispatchError:
        return
    dispatch_cfg = config.get("dispatch")
    if isinstance(dispatch_cfg, dict) and dispatch_cfg.get("readBudget"):
        print("dispatch: 配置 dispatch.readBudget 已失效（默认关闭）；"
              "改用 --with-read-budget", file=sys.stderr)



def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    started = time.monotonic()
    args = build_parser().parse_args(argv)
    root = Path(args.root).expanduser().resolve()
    if not root.is_dir():
        print(f"dispatch: 项目根不存在：{root}", file=sys.stderr)
        return 1
    _warn_legacy_read_budget(root)
    try:
        rc = args.func(args, root)
    except DispatchError as exc:
        print(f"dispatch: {exc}", file=sys.stderr)
        rc = exc.code
    except CrewPathsError as exc:
        print(f"dispatch: {exc}", file=sys.stderr)
        rc = 3
    except KeyboardInterrupt:
        rc = 130
    crew_config.debug_event(root, "crew dispatch", raw_argv, rc=rc,
                            started=started)
    return rc
