# 编排核心（orchestration-core）

> 用途：编排核心规则唯一正文｜何时读：总舵/大副编排、交接、值守前｜体量：≈26KB｜章节：§0、W1–W3/W5、F11–F12、G1–G7、X1–X2、决策分流｜下一跳：dispatch.md、receipts.md、parallel-worktree.md
> 唯一正文：入口与角色继承（§0）、分层与真源、角色与边界、Herdr 拓扑、工位 W1–W3/W5、上下文预算 F11、自主推进 F12、值守 G1–G7、红线 X1–X2、决策分流、反馈分诊（R5 补强）。
> 读者：总舵、大副；全体角色只读本文「红线与授权（X）」一节。编号索引见 [crew-rules.md](crew-rules.md)。
> 派活/状态机/收口见 [dispatch.md](dispatch.md)；并行/worktree 见 [parallel-worktree.md](parallel-worktree.md)；审查见 `review.md`；回执与写入纪律见 [receipts.md](receipts.md)；进度汇报见 [reporting.md](reporting.md)。

## §0 入口与角色继承（非编号动作）

- **普通技能引用**：通用规则/验收/机制/plan 纪律只在技能源一份；项目 `AGENTS.md` 用一行引用指向 `docs/crew/AGENTS-orchestration.md`，角色文件用 `{{skill_root}}`/`{{crew_rules}}`/`{{crew_acceptance}}` 指针引用，项目技能目录/技能版本变化用 `init --refresh-block --confirm` 重渲染独立编排文件。项目内出现规则/验收副本按 doctor `skill.source` 失败处理。
- **唯一 dispatcher**：Agent 生命周期与工位变更只走 `crew dispatch`（`crew start-agent`/`crew start-helm` 只是薄包装）。角色文件、项目文档、项目脚本禁止直写 `herdr agent start/prompt/close`、`herdr tab/pane` 变更或 runtime `--agent` 直启；只读 `agent list`/`tab list`/`pane list`/`status` 允许。
- **跨项目通知（外部 agent）**：向未托管的兄弟项目 agent 发提示只允许 `crew dispatch notify`（只收文件路径，内联拒绝），不 start/close、不动生命周期，禁止直写 `herdr agent prompt`。notify 必须把通知原子写入收件方 `<git-common-dir>/crew/inbox/`（按 `notification_id` 去重）再调 `herdr agent prompt`；解析失败降级为只 prompt，但必须明确「未落收件方 inbox」，不得静默。收件方 `status=pending` 的通知按 R1 文件真源每轮开工与交接必查，处置后 `notify --ack <id>`；notify 目标活跃态判定＝`idle/working`，其余状态拒绝。命令与参数见 [herdr-cheatsheet.md](herdr-cheatsheet.md)。
- **跨项目回执落点**：`crew msg` 向跨项目 agent 推送回执时，必须同时把回执副本原子写入收件方 `<git-common-dir>/crew/inbox/`（同 `receipt_id` 幂等）；解析失败只报「未落收件方 inbox」，禁止静默。
- **角色继承与组合**：角色 = 技能基类 + 项目角色文件（`extends: skill:<role>`、`managed: false`）；dispatch 启动时 base 先、项目后 append-only 组合，frontmatter/权限只取基类；受保护标题冲突、残留 token、项目 frontmatter 权限键一律拒绝；组合结果不写项目发现目录。
- **角色体积预算（T182/T265）**：基类模板只写动作清单 + 判据 + 指针，规则正文留 `references/**`；项目覆盖层只写增量（helm/firstmate ≤1.5KB、其他 ≤1KB）；组合产物 >10KB（helm/firstmate 另留 100B 余量 → ≤10140B）由 doctor `role.overlay_budget` warn，测试同口径。体积口径＝组合产物 UTF-8 字节，复测命令 `python3 tests/test_t182_context_slim.py`（与 compose 同一渲染路径）。迁移按技能 `templates/playbooks/role-context-slimming.md`。
- **安装 / 升级 / 体检**：`init` 只在缺失时生成项目角色 stub；编排正文写 `docs/crew/AGENTS-orchestration.md`，AGENTS.md 自动追加/迁移为一行引用（无引用返回 2 并给单条 `init --yes`）；受管编排文件只经 `--refresh-block --confirm` 重渲染；`upgrade` 按 CLI 包内同 commit `resources/` 重物化项目技能目录并同步编排正文/引用、迁移旧 `skillRoot`、一次性重生角色产物，保留逐字节回滚；`doctor` 只读，输出 JSON 证据与可执行 `next`。
- **AGENTS 块尺寸口径（T101/T182）**：`templates/AGENTS-编排节.md` 的 3584B 上限只约束模板，是 3072→3584 的防回退棘轮（模板现 3581B），不是上下文预算；渲染块=模板+项目配置注入（本项目实测 3895B，其中 captainDecisions/redLines 注入 313B），不参与该上限。受管块渲染后 >6KB 或 CONTEXT >3KB 由 `doctor context.baseline` warn（正文移 docs，只留术语与入口指针）；合计仍由 60KB 与 ≤150 行兜底。
- **版本与迁移**：技能版本见 `SKILL.md`/`CHANGELOG.md`；安装版本与配置 `skillVersion` 由 doctor 校验。基类升级只改技能源，下次 dispatch 自动生效，项目角色文件不需改。

## 分层与真源

| 层 | 选择 | 职责 |
|---|---|---|
| 调度 | 总舵 Helm / 大副 First Mate | 拆任务、派活、收口 |
| 运行时 | Herdr | workspace/tab/pane、生命周期、worktree、远程 |
| 工单 | `.scratch/<topic>/issues/`（可接远端 Issue） | 执行层任务卡，不是状态真源 |
| 状态 | `.planning/<task>/` 三文件 | 任务状态唯一真源；看板只是派生视图 |
| 路由 | `<git-common-dir>/crew/registry.json` | 只存 Herdr 不知道的路由，默认不创建；Herdr 目标默认直推收件方 pane |
| 回执 | `<git-common-dir>/crew/inbox/` | crew → 编排者的文件回执；是触发器，不是状态 |
| 组合产物 | 项目 runtime 目录（`.qoder/agents/crew/`、`.claude/agents/`、`.opencode/agent/`） | init/升级生成；T242 起启动不再写 `<crew-dir>/compose/` 快照（旧目录仅由清理工具回收） |
| 正文 | 需求文档 `{{doc_req}}`（含『落地要点』） | 唯一需求真源 |
| 技能正文 | 项目技能目录 `references/**`、`SKILL.md`（`.qoder/skills/agent-crew/` 等） | 规则/验收/机制/plan 纪律唯一落点；项目只留指针 |
| 代码 | Git worktree + 分支/MR | 隔离、评审、合并 |

为什么这样分：运行时信息变化快、无历史价值，交给 Herdr；任务信息要跨会话、跨重启存活，必须落仓库文件；回执是瞬时事件，落文件即可触发，不承担状态。回执与 plan 冲突时以 plan 为准（R4）；状态机按 S1–S4 从工单、回执、占用、registry、plan 派生，事件日志只作审计与恢复。

**工具边界**：Herdr 管运行时、互调与 worktree，不管拆解/正文/验收；编码 Agent CLI 管单会话执行与权限，不管跨 tab 调度与验收拍板；工作流技能管单工位流程纪律；`crew dispatch` 是唯一派单与生命周期入口；init/upgrade/doctor 管安装、升级与只读体检；仓库文档是需求/进度/决策真源。验收口径由项目/需求文档定义，编排工具不替代；业务目标与验收项仍须写进需求文档（含『落地要点』）。

## 会话按工作单元轮换（T242）

- **触发（流程约束，不新增固定 token 阈值）**：换交接/换舵、开始新的 Captain 主题或独立工作单元、每个值守班次（每日/每班）开工时，起新会话或交接到新舵，不把长会话滚成多主题混用；调查/多源核实放子工位，只回 ≤2KB 摘要。
- **状态连续性**：靠现有交接快照 `.planning/<flow>/handoff-state.md` / `handoff.md` + 流 plan，不靠聊天记忆；轮换前落盘状态、对话决策、下一步与指针。
- **与 55%/60% 交接阈值的关系**：`helm.ctxWarn`（默认 0.55）与 `helm.ctxHandoff`（默认 0.60）只管上下文容量的极端兜底（到线预警/强制换舵），不是唯一轮换触发，也不得替代按工作单元/主题/班次的主动轮换；轮换规则不设固定 token 数值，不改模型/思考档位。

## 阶段唯一重点（T134）

- **合并点**：目标分支全量测试与静态检查只在这一步跑一次，作为该版本权威证据；证据留命令、日志路径与 sha256，后续阶段不得重复执行。
- **发布**：只做定版（版本五处/CHANGELOG）、分发与副本同步、用户目录刷新、项目升级、值守重启、安装后冒烟；不跑测试套件。定稿点后代码有变才重跑全量并注明原因与证据。发布 train（T176）：批次内多个小改共享一次定版/分发/升级/冒烟，满 3 项或每日一次；紧急修复可单发，不可逆动作仍逐次留痕。
- **验收**：只做安装件真实运行行为（版本、运行态、注入、告警、拒绝路径等）；不跑静态测试。验收证据按 A1 以真实链路为准；收口由总舵按独立验证证据判定（`crew-acceptance.md` A3.5），不设 Captain 签认环节。
- **审查分流**：派单前先判任务是否命中五类关键决策（核心决策/核心流程/数据安全与数据边界/架构口径/验收口径与范围变更）；命中才进对抗审查，否则走常规交付 + 定向检查（细则见 `review.md`）。

## 角色与边界

| 角色 | 输入 | 产出 | 边界 |
|---|---|---|---|
| Captain（人） | 会议/沟通输入、工单 | 口径/方案/验收确认 | 推送、删除数据等不可逆动作授权；worktree/分支清理由总舵/大副按流程执行（合并按评审 PASS 由总舵/大副执行） |
| 总舵 Helm | portfolio 与各流 plan | 拆解、派发副舵、聚合汇报 | 只编排，不执行；深读即派；先定性（核心派审/编排代决/实施转派） |
| 大副 First Mate | portfolio/流 plan、工单 | 工单、派活、进度汇报 | 只编排，不执行；不写正文 |
| Planner | 需求材料、`{{doc_context}}` | `{{doc_req}}`（含『落地要点』）、ADR、术语 | 必须与 Captain 实时对话 |
| Builder | 需求文档『落地要点』、工单 | worktree 分支、测试 | 按改动类型给验证证据（VR5）、类型检查 |
| Reviewer | diff、`{{doc_req}}` | 两轴评审结论 | 独立于 Builder；人审 |
| Scout / Runner（可选/杂活） | 调研问题 / First Mate 临时小任务 | 带来源报告 / 小改动与检查结果 | 不写需求正文；Runner 不合并 |

- **Captain 是唯一的人**；总舵/大副只编排不下场；Builder / Reviewer / Runner / Scout 是 crew，各自独立 tab。
- **角色固化**：crew 身份写在角色文件里，由 `crew dispatch start` 加载；项目 overlay 只追加约束，核心能力不可删改。worker 边界（单写者、最小改动、AMEND、发现清单）见 D3–D6 与 O、P 编号（正文在 [receipts.md](receipts.md)）。
- **船员复用与评审独立**：同一任务流复用同一船员与 tab；Builder 自检不能替代独立 Reviewer 评审；交互式盘问必须 Captain 在场。

## Herdr 拓扑（tab-per-role）

> 命令与按键见 [herdr-cheatsheet.md](herdr-cheatsheet.md)。

- **一条流一个 workspace；一个角色一个 tab；默认一个 tab 一个 pane、一个 Agent**。用 tab 切换视角，用侧边栏或 `herdr agent list` 看全局。
- 为什么 tab-per-role：tab 是上下文与身份的边界——读什么、写什么、权限多大都能从所属 tab 与角色判断；常驻分屏会让角色与窗格错位。只有临时同屏对照才在 tab 内分 pane。
- 命名：tab 与 Agent 用 `<task>-<角色>`；总舵 agent 名由配置 `helm.agentName` 派生（同机全局唯一）。工位标签、容量与回收见 W1–W5。
- **多条流并行**：一条流一个 workspace/worktree（WT1 一树一归属）；文档真源留在主 worktree，代码 worktree 只读需求文档与工单。
- **三栈**：技能源 `templates/agents/<runtime>/` 各 7 个核心基类；项目侧由 init 生成同名 stub。运行时配置/角色/技能不热重载（opencode 明确），改动后重启会话。启动/提示/关闭/工位变更都走 `crew dispatch`。

## W 工位（W1–W3、W5）

- **W1 建与复用**：同流任务复用已有工位；同类任务可共用专用组 tab 的分 pane；新建工位用独立 tab，核验 workspace 与 cwd 后再启动 agent。**同批复用与容量（T176）**：同一批的 builder/reviewer 各复用同一工位，小修每问题工位总数 ≤4（实施 1、评审 1、必要调查 1、发布共享）；评审独立性保留（评审者不得同时是实施者），W2 独立 tab 不变，W4 保留窗见 `receipts.md`。可复用工位查询：`crew dispatch reuse --task <id> [--role <role>]`（只提示不自动发送；r2/r3 后缀按 `normalize_task` 归一匹配）。
- **W2 容量与来源**：每 tab 最多 6 个 pane（含 root），超出另开组 tab；**worker 一律 `crew dispatch tab create` 建独立 tab（命名 `<流>·<角色>`），不得占用总舵 agent 所在 tab**——`crew dispatch start` 对与总舵 agent 同 tab 的目标 fail-closed（rc=2，仅 `--allow-helm-tab` 显式放行并留痕）；`crew dispatch pane split` 在总舵 tab 仅告警不阻断（临时操作，worker 仍须独立 tab）。迁移失败即关 pane，不留残位。总舵 tab 只保留总舵自身 1 个 pane，不得 split；总舵换舵另开新 tab，继任首报后关旧 pane/旧 tab。
- **W3 标签**：工位标签必须含「需求·任务」，禁用角色泛称；一个 pane 只跑一个 agent。
- **W5 巡检**：单 tab 超容、有 pane 无注册、有注册无 pane 均须告警；working 状态的 pane 不得关闭；白名单工位不自动清理。默认巡检 `crew pane-audit --apply` 只关非白名单、非 working 的明确空 pane/空 tab/完成流 tab，个人 tab 不动；总舵 tab 只允许 1 个 pane。**归属 scope（T292）**：默认按快照条目 cwd 归属 `--root` 项目根（或唯一 workspace）收窄，跨 workspace、归属不明或混合 workspace 的 tab/pane 一律降级为只报告不自动关闭，仅 `--workspace <id>` 显式指定授权；旧 helm 回收与 reaper 均不把 herdr `done` 当进程退出（`done` 只报告，仅 `idle`/`closed` 可回收）；reaper 现役 `unknown` 时零关闭只报告，`phase=done` 同名 handoff pane/tab 漂移以 registry 权威并记 `handoff_stale`。**队列残留核销（T164/FB-105）**：工位关闭/消失后 `prompt-queue/<agent>.json(.lock/.inflight-*)` 会残留并被 `crew-workers` 计在途、guard 反复按目标不可达重试；核销入口 `crew reaper --cleanup-queues`（默认 dry-run，`--apply` 才动作）——仅当 agent 与 registry pane 均不可达、role≠helm、inflight 无存活 owner、且队列消息全部过期或已有同工位、同 task 且回执 ts 不早于消息 ts 的回执时，才归档队列文件到 `_stale-queue-<日期>/`、删除失效 dispatch 登记并追写 `queue-cleanup.log.jsonl`；不关闭 pane/tab、不碰 git、不动业务数据。

## 上下文与自主推进（F11–F12）

- **F11 guard-the-context-window**：主动管理上下文预算，长材料交子代理或脚本归纳只带回结论，到阈值按交接规则换舵，不在运行中压缩硬撑；交接先读 `crew plan status --brief` 一屏；禁翻 progress/看板（Captain 面，状态与细节走技能命令）；交接必读 ≤32KB（交接窗口；首报窗口：单流 ≤8.5KB / 多流 ≤9.5KB；两阶段不叠加），超阈值先摘要再定向补读，`Decisions`/`Deviation`/`Backlog` 不整读；`--digest --boot` 的 BOOT 段独立 ≤4KB（只留活跃流/待 Captain/未读回执/guard，其余折叠为计数 + 指针），整体 digest 仍 ≤8KB；`--handover` 输出上限与预算口径见 [plan-discipline.md](plan-discipline.md) §5.1。
- **列表命令默认 active（Captain 2026-12-14）**：所有列表/查询命令默认只返回 active（agent=在跑/占用/待回执；task=未关闭 running/ready/blocked；receipt=未消费；handoff=活跃流；其他命令同义），默认输出不含 done/cancelled/已读/已关闭/历史；查全量必须显式 `--all`。参数拆分：`--all`=全状态、`--cross-repo`=跨仓、`--full`=解除字节帽，三者不混用；默认=本仓+active+字节帽。现有对齐：`crew workers`、`crew task list` 默认 active，`crew msg ls`、`crew dispatch status` 保持（防一次查全导致上下文爆炸）。
- **禁翻进度文件（Captain 2026-12-15，硬）**：`progress.md`、派生看板 `docs/进度追踪.md` 等进度文件给 Captain 看，agent 禁止翻阅/整读；任务/进度/待办/回执状态查询一律走技能命令（`crew ops task|handoff|receipt`、`crew preflight`、`crew plan status --brief` 等，入口见下条）；细节用技能命令按需取段，不整读文件。
- **debug 调用日志（T241）**：`.crew/orchestration.json` 的 `debug.enabled`（默认 `false`，严格布尔 true 才开启）控制；开启后 `crew ops`/`crew preflight`/`crew read`/`crew dispatch` 将调用记录（`ts`/`script`/`argv`/`rc`/`duration_ms`/`cwd`/`pid`）追加到 `debug.logPath`（相对仓根）或 `<crew-dir>/debug.jsonl`，不改 stdout/退出码；关闭或写失败静默零写入。
- **公共操作单一入口（crew ops，T241）**：任务/交接/回执/工位查询统一走 `crew ops`：`task running|open|ready`、`task show <id> [--file]`、`handoff read [--flow F]` / `handoff write --flow F [--file PATH]`、`receipt pending`、`receipt show <id>`、`agent list|show`（默认 active+字节帽，参数见上条）；写入口保持 `crew task`/`crew msg`。旧入口收敛：`crew read task` 仅作启动摘要失败 fallback，不宣传为常规入口；`crew task list`、`crew msg ls`、`crew dispatch status` 保持兼容；`crew plan status --brief` 为开工/汇报/交接一屏口令。角色模板只留命令指针，不复述本节正文。
- **T192 worker 启动期读取预算（FB-124）**：以工单为入口，项目规则与角色定义已由运行时注入，禁止重复整读；首报只回「已收工单/无」，不查 inbox/工位列表，禁止 `crew msg ls` 全量；shell 输出限行，长输出落 `.scratch/` 只回指针；禁整读 >20KB，先 `grep -n`/`git show`/Read offset+limit 定向取段；开工前工具调用 ≤15，ctx≥40% 先 compact 并报进度、≥60% 停手回 partial/blocked；派单 prompt 默认附 ≤300B 预算块（可配置/参数关闭），preflight 对执行/复核工单校验读取预算。
- **恢复命令表（唯一正文）**：helm 首报＝读交接快照 `handoff-state.md`（快照缺 `history` 才允许 1 次 `crew read history <关键词>`）；firstmate 接手＝仅当快照缺 `history` 时 1 次 `crew read history <关键词>`（≤2KB），否则跳过并记 `history-unknown`；`--digest --boot`＝仅 degraded 只读，不作首报必读。角色 body 应用本表时只留指针。
- **F12 never-block-on-the-human**：只有不可逆、超授权或需偏好判断的事项交人工，其余按红线自主推进并留里程。非总舵角色禁用交互式选择框、提问工具与「请确认后继续」式等待；需要人工决策、授权或权限时立即停止当前动作，以 blocked 回执（`--missing` 写清事实/授权/数据/环境）上报总舵——blocked 回执是唯一上报通道，不弹框空挂。
  - **批次预授权 + 发布 train（T176）**：批次开工时一次性问清「本批 N 项，合并后是否授权连续发布」，授权口径写 plan Decisions（`batch:<日期>-<主题>`）；非紧急小改进按发布 train 合批——满 3 项或每日一次，紧急修复单发。不可逆动作（push、删除数据）仍逐次留痕；预授权只把「问一次」提前到批次开始，不取消逐次授权记录。

## G 值守（G1–G7）

- **G1 单实例轮询**：guard 单实例运行、固定周期轮询；多实例时后启动者退出。
- **G2 唤醒条件**：**叫醒通道（T208）**：统一 inject（`wakeMode` 仅接受 interrupt），每 120s 一轮；忙/安全门（working、审批中、聚焦且输入区非空、聚焦未知）不注入、延后下一轮，空闲即注入；不再有 notify/silent 档与 30 分钟兜底。叫醒注入附 ≤2KB 回执摘要（from/task/status/summary/证据/receipt_id，按 receipt_id 去重；`guard.wakeDigest=false` 只回计数）；安全门延后记原因并保留 pending，下一轮继续重试，不设冷却。仅当「有待办且无在跑 worker」连续两轮成立才叫醒；**快速叫醒**：任一 worker 从 working 消失后连续 2 轮非 working 确认完成即叫醒核收（单轮 working↔非 working 抖动不产生边沿），不要求全部 idle、不要求有待办；完成序号取 done/idle 轮 `completion_seq`（缺失/复用生成单调 epoch，不再 `#None`，同工位多次完成 event_id 不同），已叫同 seq 且已读/已消费不重复叫；边沿消费判定纳入 agent-log close、回执直接送达与其它唤醒通道已交付（游标陈旧不误判未消费）；受全局冷却约束，冷却跳过按冷却剩余排期并重置 force 计时（不套心跳、1h 后不误强制补发），已关闭/已消费的 deferred 边沿到期前取消；消息带完成名单与核收指引；pending 且真 idle 持续时按心跳周期叫醒。**空闲兜底**：`guard.idleWakeRounds=0`（默认）为状态变化驱动——仅兜底盲区两桶（Backlog 暂停 ⏸/⛔ 与排队到期）逐轮集合 diff，有变化叫醒一次只含增量，无变化零叫醒；`>0` 为安静期连续 N 轮报平安 + Backlog 清单。**最低可见性**：看板 mtime、guard.log 心跳行、doctor `runtime.guard` pid 三件套独立证明在线；外置 cron 只查进程存活的建议保留。等待审批走 G4。**helm 未读回执叫醒（T148/FB-096）**：guard 周期扫 helm 收件箱，未读且 `status ∈ {done,blocked,captain}`、龄期按 status 分级（done ≥ `guard.helmReceiptWakeMinutes`，默认 2，夹取 1–60；blocked/captain 固定 1 分钟，端到端上界 ≤240s/≤180s）且非 helm 自身发出的回执 → 注入叫醒（安全门拦截时写 wake + 通知兜底），agent-log 记 `action=wake-receipt`（含 receipt_id/数量/龄期）；按 receipt_id 成功注入一次即止；安全门延后/失败保留 pending，下一轮继续重试，不设退避/冷却（T209，仅限 helm 回执/unconsumed 通道，`wake-receipt-defer` 记原因；guard-main 的 content 仍按退避重试，见包内 `crew_cli.guard.wake_main`）；回执标读后停止并记 `wake-receipt-clear`；叫醒成功后刷新全局冷却以抑制空闲兜底；helm working 时延后一轮。参数与夹取范围见 `crew guard --help` 与配置。
- **G3 待办口径**：活跃流 plan 中未勾选且未标 ⏸/待 Captain 的 Phase 待办，加 portfolio Backlog 中可派的 T 行；已完成 Phase 的残留待办只记日志不叫醒。**Backlog ⏸ 两态**：含外部条件语义（待 Captain/待拍板/待评审/待授权/待批/待定/等批准）排除不计；其余纯排队/定时语义（待排期/下批/待窗口/等排期/等窗口/等批 等，唯一词表在包内 `crew_cli.docmodel.backlog_doc`）计「⏸ 排队」，不触发即时叫醒，由空闲兜底承载；⛔ blocked 只进兜底清单不触发。
- **G4 在跑口径**：在跑 = Herdr `agent_status=working` + `<crew-dir>/runs/` 存活注册 + `dispatch-agents.json` 托管工位（按 pane/名字命中，不只按 cwd；dispatch 可把切片工位启在外部仓 worktree）+ 非 working 在途（done/idle 但 pane 后台 shell 仍在跑 / 有未消费回执 / prompt-queue 有在途任务）。唯一实现包内 `crew_cli.guard.workers`，单一口径命令 `crew workers --active`（旧入口 `crew-workers.py`，P4c 删除；`--json` 取全量）。**计数去重口径**：活跃工位 pane 前台进程 pid 与 `runs/` 注册 pid 相同视为同一物理 run，只计一次（优先算工位，明细标「已并入工位」）；拿不到 pid（working 工位不取进程信息 / 取数失败）时各源相加、不去重。**回答「有没有工位在跑」必须现场跑该命令、同一时刻取数，禁止凭早前采样推断；区分「工位存在（missing=残留注册）/ 在跑或在途（active）/ 完成待回执（receipt_pending）」**。读不到状态标 `unknown`，按未确认处理、不默认 idle（fail-safe）；死 pid、坏 JSON、缺 pid 的注册忽略并记日志。blocked 单独作为「卡住」叫醒理由，带年龄与重复叫醒，达到宽限提示关闭或升级，不自动杀 agent；idle/done 且无在途才算空闲。**awaiting_approval**：qoder run 日志 `[permission-ask] prompt/settle` 按 callId 配对，未闭合 ask 超阈视为卡住（此时 herdr 可能仍 working）；重复叫醒按 agent+callId 去重，超最长时限停止重复并记日志。**安全矩阵**：目标有未闭合 ask 时 guard / crew-msg / dispatch 一律只通知不注入；绝不向等待审批的 pane 注入文本/按键，不自动 close。阈值见配置。**聚焦+输入区空例外（所有注入目标）**：配置 `guard.focusedEmptyInject=true` 时，任何目标的注入在 pane 聚焦场景不再一律跳过——须先过审批硬门，再由包内 `crew_cli.core.prompt_box` 以 herdr `agent explain` 主判据 + visible body 交叉校验 + 双采样（≥1.5s，状态序号不变）判定输入区为空；非空、`unknown`、异常均回退 inbox+通知；注入带 `[guard 叫醒]` 前缀。残余竞态与 IME 风险 Captain 已接受；claude 审批检测缺口未补齐，安全依赖 herdr manifest `2026.10.11.1`（版本变化按 unknown 处理）。开关关闭、失焦路径不变；开关非法值按关闭（fail-closed）处理，guard 与各注入入口一致。
- **G5 零输出与边界**：正常零输出；可提示「回执 done 但 plan 未更新」，不代写 plan；外置定时只检查 guard 存活；人工抽查工具不承担自动叫醒；worker 自检项与跨系统诊断只作信号，需查证时按 D10 派 scout/runner 诊断任务，guard/总舵只报不查、不逐条跑 SQL/日志。
- **G6 口头决策落盘**：Captain 口头/会话决策由收到指令的 owner **当轮**经统一命令落盘：plan 决策写入对应 plan 的 `## Decisions Made`，portfolio 进度用 `crew ops progress append --flow portfolio --entry "<含生效口径与时间>"`（禁止直接 Read/Edit/grep/sed progress.md，读取走 `crew ops progress tail` / `crew plan status --brief`），并在回复回显已落盘条目；未落盘不得当作已决执行；交接 digest 必须列「未落盘决策」（无则写「无」）。
- **G7 guard 自动交接口径**：交接前以 `oldPane` 反查 `oldTab`（pane list 权威、agent list 兜底）；缺失/不一致按反查为准并告警，反查不到 fail-soft，不按未验证 `oldTab` 关 tab。`phase=done` 后对残留旧 helm 做一次有界回收：仅 idle/done、非现役、非聚焦、非白名单才关；working/blocked/unknown 不关只记日志。guard 周期调用 `crew reaper --apply --json`，失败只记日志不阻断。

## 红线与授权（X1–X2）

- **X1 红线真源**：项目 `orchestration.json` 的 `redLines` 与 `captainDecisions` 是红线真源；触线只暂停受影响项并标「⏸ 待 Captain」，不擅自扩大范围，其余独立任务继续。红线优先于 F12 自主推进。
- **X2 不可逆与凭据**：push、删除、覆盖既有产物、删除/清理数据（含客户数据），未经 Captain 授权不做；清理 worktree/分支由总舵/大副按流程执行；删除与覆盖前必须备份。凭据/会话文件只允许存 `.scratch/`（0600）或平台 env，禁止复制进仓库、平台、共享目录、证据与对话；涉凭据操作上抛 Captain。worker 面短句见 [receipts.md](receipts.md)。

## 决策分流

- **先定性再动手**：议题到手先判归属——核心决策（主数据/架构口径/验收口径/范围变更/安全边界）→ 派独立审查；编排决策（部署顺序/迁移协调/发布排期/资源批次）→ 总舵代决并落盘；实施细节 → 交 worker。问错对象会把编排问题审成设计问题（2026-11-29 事故主因）。
- **判据**：只上抛两类——①难回头（删除/清理数据、推送、采购、合规、主数据口径）；②范围与验收口径变更（D7 五类）。其余可逆可配置事项自决，标「代决（可覆盖）」，Captain 明确禁止自决时除外。
- **时间盒**：同一议题第 2 轮仍卡 → 重审定性（是否应降 P2、是否问错对象）；第 3 轮停止打磨，带未决项与选项升级 Captain。进度按已交付批次与验证结果计，不按讨论轮数计。
- **批量化**：小修合并成批；大片由一个工位连续做；独立切片默认并行，只有共享文件或安装根才串行。
- **不做**：不自己实现、不替 worker 执行、不无限打磨；可逆事项代决后继续推进，不空等 Captain。
- **当前 vs 将来**：会阻塞当前阶段的，副手直接三提 Captain + 推荐，一次最多 3 项；不阻塞的交 `future-<主题>` worker 与 Captain 多轮对齐，不占当前决策名额。
- **落盘**：讨论中标「讨论中」不当作已决；收口后落 plan Decisions、需求「待澄清/澄清记录」或 ADR；无结论标「待续」并保留 worker，同议题复用同一 worker。

## 反馈分诊（R5 补强）

> 规则正文见 [receipts.md](receipts.md) R5；本节只写编排者的判断动作。

- **流程问题一律按 bug 处理**：定性 → 根因 → 修复 → 验证 → 关闭，五步走完才算关闭；不得写「下次注意 / 待排期」了事，也不得只登记 feedback 不改。
- **先归因再定去向**：同源合并、异源拆分、重排、关闭四选一——同源问题合并为一张工单；异源问题拆分子单；顺序/依赖变化重排；确认无价值关闭。四条去向都要在 feedback 行的「预判去向」或 plan Decisions 留痕（合并写「并入 <ID>」、拆分写子单、重排写新顺序、关闭写原因）。
- **举一反三（硬）**：任何修法必须扫描同类——跨角色、跨 runtime、跨入口、跨检查项——列出同类清单并一并修；只改被点名的那一处视为未完成。
- **总舵自身判断错误同样按 bug**：误报、错判、错误立项也要定性根因与回归样本，不因「出发点是好的」豁免。
- 立项动作：`crew bug add --title … --evidence … --priority …`（feedback + Backlog 原子写，校验 ID/字段）；当轮完成，不顺延。
