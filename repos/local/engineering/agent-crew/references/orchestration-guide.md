# 编排机制指南（agent-crew）

> 本文件是 agent-crew 的**机制解释**：为什么这样分层、这样分角色、怎样编排，以及 Herdr 与 plan-with-files 各自承担什么。编号规则正文在 [crew-rules.md](crew-rules.md)（D/R/W/WT/O/F/P/G/S/X），验收与呈报在 [crew-acceptance.md](crew-acceptance.md)（A1–A5），plan 字段与看板在 [plan-discipline.md](plan-discipline.md)，Herdr 命令在 [herdr-cheatsheet.md](herdr-cheatsheet.md)；项目内运行期规则以项目 `AGENTS.md` 编排节与角色文件为准。
>
> **占位符**：`{{doc_req}}` / `{{doc_accept}}` / `{{doc_context}}` / `{{data_dir}}` / `{{portfolio_dir}}` / `{{red_lines}}` 等指目标项目 `.planning/orchestration.json` 对应配置值；项目内文件已由 init 渲染为实际值，技能语料保持占位符形态，一份语料服务所有项目。

## 1. 设计前提

单 Agent 的瓶颈是注意力，多 Agent 的瓶颈是任务拆解、上下文契约和验收，不是 Agent 数量。本体系只做三件事：把需求拆成有明确输入、输出、交付依据的工位；用 Herdr 让 Agent 之间能派活、等结果、读输出；把正文和状态留在仓库文件里，不留在聊天记录里。

设计优先级是**稳定性 > 功能完整 > token 节省**：状态可从文件重建、动作可重试、检查交给脚本、正常路径零输出。底层原因：Agent 之间没有共同记忆，只有文件与运行时通道；依赖「双方都记得」的协作都会在压缩、重启或换人时断掉。因此规则写成编号正文、状态写进 plan、回执写成文件。

## 2. 分层与真源

| 层 | 选择 | 职责 |
|---|---|---|
| 调度 | 总舵 Helm / 大副 First Mate | 拆任务、派活、收口 |
| 运行时 | Herdr | workspace/tab/pane、生命周期、worktree、远程 |
| 工单 | `.scratch/<topic>/issues/`（可接远端 Issue） | 执行层任务卡，不是状态真源 |
| 状态 | `.planning/<task>/` 三文件 | 任务状态唯一真源；看板只是派生视图 |
| 路由 | `<git-common-dir>/crew/registry.json` | 只存 Herdr 不知道的路由（非 Herdr 运行时的收件箱/会话），默认不创建；Herdr 目标默认直推收件方 pane |
| 回执 | `<git-common-dir>/crew/inbox/` | crew → 编排者的文件回执；是触发器，不是状态 |
| 组合产物 | `<git-common-dir>/crew/compose/<run-id>/` | dispatch 启动时一次性产物，可丢弃 |
| 正文 | 需求文档 `{{doc_req}}`（含『落地要点』） | 唯一需求真源 |
| 技能正文 | `skillRoot/references/**`、`skillRoot/SKILL.md` | 规则/验收/机制/plan 纪律唯一落点；项目只留指针 |
| 代码 | Git worktree + 分支/MR | 隔离、评审、合并 |

为什么这样分：运行时信息变化快、无历史价值，交给 Herdr；任务信息要跨会话、跨重启存活，必须落仓库文件；回执是瞬时事件，落文件即可触发，不承担状态。回执与 plan 冲突时以 plan 为准（R4）；状态机按 S1–S4 从工单、回执、占用、registry、plan 派生，事件日志只作审计与恢复。

**工具边界**：Herdr 管运行时、互调与 worktree，不管拆解/正文/验收；编码 Agent CLI 管单会话执行与权限，不管跨 tab 调度与验收拍板；工作流技能管单工位流程纪律；`dispatch.py` 是唯一派单与生命周期入口；init/upgrade/doctor 管安装、升级与只读体检；仓库文档是需求/进度/决策真源。**与项目验收口径的边界**：验收口径由项目/需求文档定义，编排工具不替代；Herdr 只提供运行时状态、输出与人工干预入口，业务目标与验收项仍须写进需求文档（含『落地要点』）。

## 3. 角色

| 角色 | 输入 | 产出 | 边界 |
|---|---|---|---|
| Captain（人） | 会议/沟通输入、工单 | 口径/方案/验收确认 | 合并/推送/清理等不可逆动作授权 |
| 总舵 Helm | portfolio 与各流 plan | 拆解、派发副舵、聚合汇报 | 只编排，不执行；深读即派 |
| 大副 First Mate | portfolio/流 plan、工单 | 工单、派活、进度汇报 | 只编排，不执行；不写正文 |
| Planner | 需求材料、`{{doc_context}}` | `{{doc_req}}`（含『落地要点』）、ADR、术语 | 必须与 Captain 实时对话 |
| Builder | 需求文档『落地要点』、工单 | worktree 分支、测试 | 测试红绿、类型检查 |
| Reviewer | diff、`{{doc_req}}` | 两轴评审结论 | 独立于 Builder；人审 |
| Scout / Runner（可选/杂活） | 调研问题 / First Mate 临时小任务 | 带来源报告 / 小改动与检查结果 | 不写需求正文；Runner 不合并 |

- **Captain 是唯一的人**；总舵/大副只编排不下场——编排者的价值在全局进度与判断，下场既失去视角又与成果利益重合；Builder / Reviewer / Runner / Scout 是 crew，各自独立 tab。
- **角色固化**：crew 身份写在角色文件里，由 `dispatch.py start` 加载；角色文件是项目 overlay（`extends: skill:<role>`、`managed: false`），动作基类与权限在技能源 `templates/agents/<runtime>/<role>.md`，启动时 append-only 组合。七个核心角色的 capabilities/lifecycle 由基类与 dispatch 默认表约束，项目只能追加约束、不能删改核心能力。worker 边界（单写者、最小改动、AMEND、发现清单）见 D3–D6 与 O、P 编号。
- **船员复用**：同一任务流复用同一船员与 tab；**评审独立**：Builder 自检不能替代独立 Reviewer 评审；**交互式盘问必须 Captain 在场**。

## 4. Herdr 拓扑（tab-per-role）

> 命令与按键见 [herdr-cheatsheet.md](herdr-cheatsheet.md)。

- **一条流一个 workspace；一个角色一个 tab；默认一个 tab 一个 pane、一个 Agent**。用 tab 切换视角，用侧边栏或 `herdr agent list` 看全局。
- 为什么 tab-per-role：tab 是上下文与身份的边界——读什么、写什么、权限多大都能从所属 tab 与角色判断；常驻分屏会让角色与窗格错位。只有临时同屏对照才在 tab 内分 pane。
- 命名：tab 与 Agent 用 `<task>-<角色>`；总舵 agent 名由配置 `helm.agentName` 派生（同机全局唯一）。工位标签、容量与回收见 W1–W5。
- **多条流并行**：一条流一个 workspace/worktree（WT1 一树一归属）；文档真源留在主 worktree，代码 worktree 只读需求文档与工单。**工位生命周期**（新建、复用、容量、标签、回收窗与巡检）见 W1–W5。
- **双栈**：技能源 `templates/agents/qoder/` 与 `templates/agents/opencode/` 各 7 个核心基类；项目侧由 init 生成同名 stub，项目不设默认 agent。opencode 配置/角色/技能不热重载，改动后重启会话。两栈启动/提示/关闭/工位变更都走 `dispatch.py`，禁止直写 `herdr agent start/prompt/close` 或 runtime `--agent` 直启（`start-*.sh` 走 dispatcher 是唯一例外）。

## 5. 端到端流程（机制）

五个阶段，交付检查与人工确认穿插其中；检查点与授权由项目 `AGENTS.md` 定义（见 §6）。每个阶段有唯一 owner 与唯一产物落点；检查只看产物，不看过程。派单、收口与状态放行的可执行规则见 D1–D6、F1–F16、S1–S4。

- **5.1 需求入口**：原始诉求先登记到项目约定的入口文档（原话、来源、日期），每个需求只有一个落点、一套原始材料；入口一旦分裂，后面所有检查都会与真源对不上。
- **5.2 需求盘问（Planner + Captain）**：口径只能由人拍板，编排者不参与每轮。产物写进 `{{doc_req}}`（背景、业务核心流程图、范围、口径、验收、I/O 契约、澄清记录；流程图节点与验收用例一一对应）。Scout 只在批量读料时开、完成即关。**需求定稿**：缺业务流程图或 I/O 契约不进入实现，须 Captain 确认口径，不可由 Agent 自行宣布定稿。
- **5.2.1 全局需求基线**：所有需求定稿后梳理全集、依赖、共享数据/系统、优先级与边界，写跨需求视图（业务链、数据流、共享接口、共享数据契约、实施顺序），交 Captain 确认后才进入实现与并行。
- **5.3 基线材料与拆解**：基线确认后编排者才拆工单；工单落 `.scratch/<topic>/issues/` 或远端 Issue，只引需求路径、不复制正文。『落地要点』（≤1 页）是需求与实现的桥（谁在什么环境做什么、依赖什么能力、契约语义与责任边界、红线与边界、异常降级、切片顺序）。工单只给边界不给做法，原因：实现路径依赖现场，过早写死会让 worker 盲从或偷偷偏离；字段与边界见 D1–D6。
- **5.4 实现（Builder）**：由 `dispatch.py start --role builder` 启动，在独立 worktree/分支实现（建树与环境就绪按 WT1–WT3），按工位工作流技能（TDD 等）执行，改动范围与扩围按 D4–D5。单写者与占用（O1–O3、P1）解决「多个 Agent 同时写同一文件时谁算数」；提交到任务分支并按 F3 更新 plan 阶段状态与证据指针。
- **5.5 独立评审（Reviewer）**：两轴评审——Standards（`AGENTS.md` 编码守则与上下文契约）+ Spec（`{{doc_req}}`（含『落地要点』）与工单）。Reviewer 独立于 Builder，只读 diff 与需求/工单，不直接改代码；越界 diff 与收口只看结果证据的边界见 F5。**交付验收**：交付前须有 `验收.md` 作为验收依据文档；抽验、自验、完成声明与验收口径证据见 crew-acceptance.md A1–A4，本文不复述。
- **5.6 验收与合并**：Captain 明确说「合并 / 清理」且交付验收完成后才可合并与清理 worktree；合并、推送、清理属 Captain 授权动作（X2）。**要合的东西必须就是被验过的东西**（worktree 干净、测试通过、评审通过、验收证据齐全）；验收以真实数据回放，演示样例不算。合并后按 WT4 三验（目标含源 commit、测试复跑通过、主仓干净），再按 WT5 清理现场并把 commit、测试结果与证据记回需求/进度；worktree-watch 只提醒、不自动合并或清理。
- **5.7 决策分流**：判据是「不决策会不会阻塞当前交付/工单/验收」。会阻塞的当前解决；不阻塞的交 `future-<主题>` worker 与 Captain 多轮对齐，不占当前决策名额。呈报格式、推荐与代决范围见 `AGENTS.md` 编排节与 [plan-discipline.md](plan-discipline.md)。
- **5.8 自动驾驶**：Captain 不在场时按红线推进到当日目标，只有不可逆/超授权事项最小范围暂停，其余继续，红线不放宽；每个决定/暂停/跳过写「自动驾驶里程」，副手到阈值由新副舵接替，交接以 plan 为唯一凭据（阈值见 `AGENTS.md` 与 herdr-cheatsheet）。
- **5.9–5.10 效率与回收**：最贵的是注意力与往返，不是 token：少返工、少确认往返、少重建上下文（具体条目与问题升级条件见 `AGENTS.md` 编排节与 `role-ext.md`）。工位是消耗品：回收窗口、标签、容量与巡检口径见 W1–W5；命令见 herdr-cheatsheet。

### 5.11 发布后重启与可交接检查

- **触发**：技能发布/升级后（用户目录刷新、项目 upgrade/init 之后）。发布不是 push 完就结束，升级后的运行时必须验证确实载入新代码与新模板。
- **机制要点**：guard 是独立长驻进程，升级不热更新已运行实例；启动长驻前先无 guard 持锁跑 `crew-guard.py --once --json` 取证（stdout 必须为非空 JSON），启动后**必核 guard 存在**——`runtime.guard` 需 status=pass 且 detail 带 pid，未过不得报发布收口；长驻实例持锁时第二实例静默 rc=0，不得作为证据。启动命令见 `templates/playbooks/release.md` Phase 6。
- **长驻角色**：compose 在启动时快照，升级不热更新已运行会话——helm 换舵、firstmate 重建/重派、one-shot worker 下次启动自动取新模板；发布回执写明处置。
- **可交接性**：真实 pane ctx 可读、无锁 `--once --json` 非空、`compose --role helm --json` rc=0；机器件与人读汇总口径见 release.md。
- **5.11.1 自动交接（guard.handoff）**：交接前以 `oldPane` 反查 `oldTab`（pane list 权威、agent list 兜底），缺失/不一致以反查为准并写回 handoff，反查不到 fail-soft；`phase=done` 后对残留旧 helm 做一次有界回收（仅 idle/done、非现役、非聚焦、非白名单），结果写 `reclaim`；周期对账由 guard 调用 `crew-reaper.py --apply --json`，失败只记日志不阻断；口径见 §5.12 与 herdr-cheatsheet。
- **5.11.2 卡死检测与周期心跳**：`scripts/crew_approvals.py` 按 agent session 定位 qoder run 日志尾部，解析 `[permission-ask] prompt/settle` 并按 callId 配对；日志不可读/缺会话 fail-soft。阈值与节奏以配置 `guard.approval*` / `guard.wakeCooldownMinutes` / `guard.pendingHeartbeatMinutes` 为准。**安全矩阵（硬）**：目标有未闭合审批时，guard `_wake`/`crew-msg.py write --to`/`dispatch.py prompt` 一律不注入，只落 inbox/wake 文件 + Herdr 通知；绝不向等待审批的 worker pane 注入文本/按键；不自动 close，打断走 Captain/总舵 `close + 新 start`。**claude 工位过渡**：审批数据链只解析 qodercli 日志，claude 交互工位检测不到 ≠ 无审批；注入前由派单方/人工确认无审批对话框挂起。2026-11-28 起，开启 `guard.focusedEmptyInject` 的项目对总舵允许「聚焦且输入区为空」注入：审批硬门之后由 `crew_prompt_box` 统一判定（herdr `agent explain` 结构字段 + 可见屏 body 交叉校验 + 双采样与状态序号校验），未知/非空/异常一律不注入；注入前缀 `[guard 叫醒]`。残余毫秒竞态与输入法组合风险已由 Captain 接受，claude 审批缺口仍依赖 herdr 的 blocked 规则与 `agent prompt` 自带拒发。
- **5.12 窗口对账回收（crew-reaper）**：对账三源＝dispatch 注册表、`guard.handoff`（现役判定优先）、herdr tab/pane/agent 现状；多个总舵 tab 只保留现役，旧总舵/旧 helm 仅在 idle/done、非聚焦、非白名单、workspace 一致时经 dispatch 先关 pane 再关 tab；无法判定现役一律零关闭、只报告。回收基于本轮快照（best-effort），先 dry-run 再 `--apply`；pane-audit 管一般空 pane/空 tab/完成流，命令见 herdr-cheatsheet。

## 6. 红线与授权（项目定义，不可代批）

技能不规定检查点数量、名称与清单：项目用 `AGENTS.md` 定义自己的红线与授权事项；init 渲染受管块时给出 `captainDecisions` 与 `redLines` 模板，项目可增删。没有额外检查点也可交付：交付依据是 `验收.md` 与 A1–A5 抽验。

- **不可逆/对外动作须 Captain 授权**：合并、推送、清理 worktree、采购、客户数据对接、合规确认、主数据/架构口径、范围/验收口径变更、验收效果确认。
- **红线触线即停**：数据安全等红线不得由 Agent 自行放宽，触线即停并上抛 Captain。**人工确认不可由 Agent 自批**：Agent 产出是概率性的且倾向报告完成，授权事项必须由 Captain 本人确认。
- **验收.md 是交付依据文档**：交付前必须有 `验收.md`（一需求一份），按 A1–A5 抽验，承载证据与自测说明。
- **只看产物与证据**：没有证据的「做完了」不算数，检查不因解释、态度或过程辛苦而放宽。验收执行标准见 [crew-acceptance.md](crew-acceptance.md)（A1 逐节点抽验、A2 关键交互物自验、A3 完成声明四要素、A4 项目验收口径映射）；验收文档 `{{doc_accept}}` 与呈报包按 A3，汇报按 A5。验收同时按「用户交互原则」核验：面向用户的功能不得以手敲命令为主路径。

## 7. 上下文契约（防散落）

- 每个 Agent 只读自己角色的输入文档，引用路径不复制正文。一份事实只有一个落点：需求正文只写 `{{doc_req}}`，任务状态只写 `.planning/<task>/` 三文件，运行时路由与回执只写 `.git/crew/`；工单只写任务与依赖，权威状态与冲突裁决见 §2。单写者、写前读、写后更新 plan 见 P1、O1、F3。数据安全：`{{data_dir}}` 不入库、不全量读取，证据脱敏或哈希（X2）；产出溯源与置信度标注见 `AGENTS.md`「交付纪律」。核心不是格式，而是**任何角色都能从文件重建事实**。
- **Herdr 与 plan-with-files**：Herdr 管「活的」（进程/pane/workspace/worktree/状态），plan-with-files 管「记得的」（目标/阶段/决策/错误/Next Step）；Herdr 不保存对话上下文，重启靠文件恢复。回执把运行时事件固化成文件（**R1–R6**），编排者据此收口（F1–F16），再由 plan 派生看板；回执（R1–R6）是触发器不是状态，运行时目录由 `scripts/crew_paths.py` 统一解析。恢复顺序：`{{doc_context}}` → 工单 → `{{doc_req}}` → plan/进度。
- **记忆与生命周期**：共享事实只存仓库（`{{doc_context}}`、`{{doc_req}}`、plan、`docs/adr/`）；角色规则固化在角色文件，不建 per-role 自动记忆；完成报告与评审结论写工单/进度。**一个 ticket 一个会话**：完成即收尾，换 ticket 前 `/compact`、`/clear` 或重建 tab；**运行中的会话不压缩**，统一在下一轮开场处理。阈值与操作归属见 `AGENTS.md` 编排节与角色文件。**角色隔离**：一个 tab 一个角色；Reviewer 只看 diff + 需求文档，Builder 只看工单 + 需求文档。
- **值守与监听**：编排者不能靠前台阻塞等待（`herdr agent prompt --wait` / `agent wait`），一个长任务会把编排者钉死。采用「guard 常驻轮询 + 一次性人工抽查 + 外置存活探针」：guard 按 G1–G7 的待办/在跑口径判断是否叫醒，正常零输出；人工抽查用监听脚本的边沿模式；外置定时只检查 guard 进程存活。Agent 只经 `dispatch.py start` 启动并写 agent-log，`doctor.py` 的 `role.delivery` 复核启动与 compose 报告一致。叫醒条件、冷却、待办/在跑口径见 G1–G7（在跑口径见 G4：Herdr `working` + `<crew-dir>/runs/` 存活注册，覆盖 `crew-claude.py run` 子进程）；命令用法见 [herdr-cheatsheet.md](herdr-cheatsheet.md)。

## 8. 可选远端扩展

默认 local-only 即可完整运行：接入 GitLab/GitHub 后工单可迁到远端 Issue（`glab` / `gh` CLI），合并走 MR + CI 审计，接入后同步更新项目 issue-tracker 约定；并行流很多、需要自动监督/恢复时才评估 Firstmate 调度层，先 local-only 跑通一轮再评估。

## 9. 并发与成本

需求探讨阶段不启用 crew/worktree，全局需求基线确认后才启动 Builder/Reviewer 与 worktree——过早并行会让未定的需求长出多份实现。默认从 Builder + Reviewer 起步，Planner/Reviewer 用较强模型，Builder 可用便宜模型。并行上限由验收能力决定：并行收益低于验收能力时，不加 Agent；并行流各占一个 worktree，同一文件/资产串行（P1）。每个 crew 独立上下文预算；阈值、压缩与 handoff 见 §7。
