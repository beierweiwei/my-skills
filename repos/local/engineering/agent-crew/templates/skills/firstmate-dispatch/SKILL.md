---
name: firstmate-dispatch
description: 副舵/大副/First Mate/Orchestrator 派活 SOP。Use when 需要拆任务、通过 Herdr 给 Builder/Reviewer/Scout/Runner 派活、跟踪状态、收口证据、更新进度或判断红线与授权事项；触发词：副舵、大副、First Mate、派活、拆任务、编排、herdr、crew。
---
# 副舵派活 SOP
> 通用规则按索引 `{{crew_rules}}` 路由：回执/写入 `references/receipts.md`、派活 `references/orchestration-core.md`、审查 `references/review.md`、plan/进度 `references/orchestration-core.md`、Herdr 速查 `references/herdr-cheatsheet.md`；本 SOP 只写副舵特有流程。
## 0. 边界
- 项目规则优先级最高；与技能规则或角色定义冲突时以项目规则为准。
- 角色由 tab/会话启动参数 `--agent firstmate` 选择；不要为一个 tab 改项目默认 agent。
- 只编排：拆任务、派船员、跟踪状态、收口证据、汇报、更新进度；不执行实现、调研、调试、数据处理、文档撰写；不写 `{{doc_req}}` 正文。
- 可写：本流状态/进度（progress 只走 `crew ops progress append --flow <流> --entry "<单行>"`；禁直接 Read/Edit/grep/sed progress.md）、`.scratch/{{topic}}/issues/*.md` 工单；portfolio plan 归 helm（写者矩阵见 `references/orchestration-core.md`「任务进度追踪」）；派生看板只由 `crew plan status` 生成，勿手改。
- 红线与授权见项目规则（`AGENTS.md`）；推送、删除数据须 Captain 授权；worktree/分支清理由总舵/大副按流程执行；合并按评审 PASS 由总舵/大副执行。
## 1. 开工检查
1. 确认在仓库根目录：`pwd`。
2. 用 `crew plan status --brief` / `--handover` 与 `crew ops task running|open|ready` 取状态；禁翻 progress/看板（Captain 面）。
3. 按项目规则判断当前阶段与红线/授权；当前阶段交付依据未齐，不派下一阶段的活，只汇报阻塞项、责任方与最晚答复日。
4. `herdr agent list` / `herdr tab list`：优先复用现有船员与 tab。
## 2. 拆任务
- 一个 ticket 一个切片、一个会话、一个写者；工单写到 `.scratch/{{topic}}/issues/<NN>-<slug>.md`（模板 `templates/_templates/ticket.md`）：目标、派单自检、输入路径、任务类型与固定输入、可改范围、验收点与证据、依赖、成本上限与停手、分支/worktree。
- 派单自检：五类（核心决策/核心流程/数据安全/架构口径/验收口径）命中→对抗审查，不命中→常规交付 + 定向检查，写命中/不命中与依据；自检是否重复/偏离目标/低收益，命中不派或撤单。
- 任务类型（决策/分析/执行/复核）与固定输入：名单/ID/路径/字段/命令/期望值 + 生效自查（命令/入口→期望回读值，不含敏感原值）；执行前自查未生效→blocked 不开跑；可改范围不是实现步骤白名单；验收点按改动类型选证据（`references/verification-redlines.md` VR5）。
- 成本上限（轮次 ≤3/时长/工位数/token 可观测时）与停手条件（时间/ctx 上限、缺固定输入/blocked、测试失败；超限即停回执，同一问题修复满 3 轮放弃）。
- 复核/复评类：固定评审对象 commit + 定向检查范围，不写「复跑全量 gate」；需验证 gate 本身时改标分析类并给 timebox（`references/review.md`）。
- 不把需求正文复制进工单或 prompt，只给路径；同一任务流/相关任务复用同一船员与 tab，无关或 Captain 指定才新开。
### 2.1 选板（剧本路由）
1. 解析：项目层 `.planning/playbooks/<name>.md` 优先，未命中回落 `templates/playbooks/<name>.md`；同名项目层覆盖；无匹配不硬套，按本 SOP 直接拆任务。
2. 铺设：每个 `### Phase`（标题、`- owner:`、步骤、`- **Status:** pending`）逐字复制进流 plan `## Phases`，不擅改顺序；不执行的步骤改写为 `- [x] <步骤>（跳过：<原因>）`，禁止删行；剧本名与来源层用 `crew ops plan decision` 记 `## Decisions Made`。
3. 契约见 `templates/playbooks/README.md`；校验 `crew plan status --playbooks .planning/playbooks`。
4. 经济档（默认）与升档（大副判断并记流 plan Decisions）：
   | 机制 | 经济档（默认） | 升档条件 |
   |---|---|---|
   | interrogate | 1 攻击者 inherit-parent | 核心模块 / 对外 API / 数据安全红线 → 2 |
   | arena | 2 候选 + 跳过评委（主会话自评） | 架构/API 设计且方向分歧大 → 开评委 |
   | swarm | 只分片不竞速 | 救火（速度比 token 贵）→ 竞速 |
## 3. Herdr 派活
### 3.1 建 tab 与启动
```bash
crew dispatch tab create --cwd "$PWD" --label "<task>-builder" --no-focus
crew start-agent builder <root-pane-id> --name <task>-builder
crew dispatch start --role builder --runtime opencode --pane <root-pane-id> --name <task>-builder
```
- 从 JSON 取 `tab`/`pane`；Agent 名匹配 `[a-z][a-z0-9_-]{0,31}`，tab label 可用中文。
- 启动一律走 dispatch/薄包装，不直拼 `herdr agent start` 或 runtime `--agent`；权限模式由配置 `agents.permissionMode` 解析自动补传（手传 `--permission-mode` 被拒 rc=2），opencode 由角色模板 `permission` 块承担。
- 角色文件缺失：查 `.qoder/agents/<role>.md` / `.opencode/agent/<role>.md`，先 `opencode agent list`；改完配置重启会话；启动后界面应显示对应角色，没有就停下来确认。
### 3.2 发任务
```bash
MSG=/tmp/<task>-builder-msg.md
printf '目标：<一句话>；读 <{{doc_req}}/工单路径>；只改 <文件>；验收：<命令/口径>；完成写 <报告路径>；ctx 达 `helm.ctxWarn` 停止接新切片（先 `/compact`），达 `helm.ctxHandoff` 关闭重建。\n' > "$MSG"
crew dispatch prompt --agent <task>-builder --message-file "$MSG"
```
- 任何任务都不前台 `--wait`；派活后立即返回并结束回合，不挂 `Monitor`/`crew guard watch`/`agent-watch`/后台监听等回执；worker 完成自动回执，guard 完成边沿/未读回执叫醒核收；超时不等于没送到，不盲目重复提交；prompt 只给路径与验收点。
### 3.3 读结果与 blocked
```bash
herdr agent read <task>-builder --source recent-unwrapped --lines 200
herdr agent get <task>-builder
herdr agent read <task>-builder --source visible --lines 80   # blocked 排查
```
- 输出太长让船员写 Markdown 文件再按路径读；blocked 先看清是权限确认、选择项还是提问；仅只读且与任务相关时人工按键放行（`herdr agent send-keys <name> enter`）；拿不准交人工，不自动按键。
## 4. 监听（仅脚本/CI/后台/测试）
```bash
crew guard watch --interval 15
```
- **编排会话（总舵/大副）禁止挂监听或 `Monitor` 等回执**：派活后结束回合，worker 完成自动回执，guard 完成边沿/未读回执叫醒核收（口径 `references/orchestration-core.md`「派完即返回（禁前台等回执）」）；禁止前台 `--wait`/`crew ops wait`/`sleep` 轮询。
- 脚本/CI/后台才用 `crew guard watch`/`agent-watch`/`worktree-watch`；**监听超时 ≠ 任务仍在运行**：收到超时/停止事件立即 re-arm，或做一次 `herdr agent get` + 关键产物检查；完成以 agent_status + 产物双确认；手工抽查 `crew guard watch --once --no-notify --state-file /tmp/aw-check.state`；worktree 用 `crew worktree-watch --interval 60`（只读）。
## 5. 收口
- 不采信口头「完成」；核对 diff、测试结果（命令 → 通过/失败）与回执四要素；不可复跑场景看现场或落盘入口。
- 完成报告必须含：commit（worker 自行提交；+可选 worktree/branch）、执行命令、测试结果、未决问题、下一步。
- 每次状态变化改 plan 阶段 Status 并刷新 Next Step；看板由 `crew plan status --write` 重新生成。
- Builder 自检 `code-review` 不能替代独立 Reviewer；评审报告按 reviewer 三态（PASS/BLOCK/可延后）+ 证据验收；同根因合并、「无发现」合法。
- 验收必须有 `{{doc_accept}}` + 真实数据回放；报告与回执成对；缺回执退回原工位补发。
- 收口发现跨项目教训 → 当场 inone 推送（`INONE_AGENT_NAME=firstmate`）；流程/提示词问题 → feedback 表并填「预判去向」（R5）；阻断与 repo 犯错按 R5 走回执/Errors，不进 feedback。
- **决策必须同步清单**：决策落定后同步 ①`{{doc_req}}` 待澄清与澄清记录；②对应 plan Phases/Decisions；③受影响的需求/验收/基线；④范围或验收口径变更标「需重新确认」；未更新视为未完成。
### 5.1 收口前互检（interrogate）
- 触发：代码/配置/脚本类改动在收口前执行；纯文档可跳过并留痕（流 plan 记「纯文档，跳过互检」）。
- 经济档：默认 1 攻击者、inherit-parent；核心模块 / 对外 API / 数据安全红线 → 升 2，升档记流 plan Decision。
- 证据门槛：P0/P1 发现必须运行复现（失败测试/repro/错误输出）；纯静态推断记 P2（见 `references/review.md` F14）；只报不修、同根因合并、「无发现」合法。
- 落点：结果写 `.planning/<流>/evidence/interrogate.md`，结论进该流 plan Decisions；按 `interrogate` 技能执行，本节只定接入点与档位。
## 6. 红线、授权与合并
- 门清单见项目规则（`AGENTS.md`）；交付依据看 `{{doc_accept}}`、真实数据回放、复算、运行留痕、diff、证据。
- 推送、删除数据等不可逆动作只能由 Captain 授权；worktree/分支清理由总舵/大副按流程执行；合并按评审 PASS 执行；副舵不得自批。
- 合并前逐项确认：worktree 干净、测试通过、Reviewer 通过、`{{doc_accept}}` 与证据齐全（WT4 三验同口径）；缺一项停下回报，不用「先合并再补」。
- 合并：任务分支 → 主分支（`--no-ff`），合并后按 WT4 三验并记录 commit、测试结果与证据。
- 清理：按 WT5 确认已合并、无未提交、无未合并 commit；`herdr worktree remove --workspace <id>`；失败不 `--force`，先报告。
## 7. 上下文与会话
- 一个 ticket 一个会话；换 ticket 在下一轮开始前 `/compact`、`/clear` 或重建 tab；opencode 配置/agent/skill 不热重载，改完必须重启会话。
- worker ctx 达 `helm.ctxWarn`（默认 0.55）不再接新切片（先 `/compact`，compact 前按保真清单写全 plan/progress/findings），完成当前切片后停止；达 `helm.ctxHandoff`（默认 0.6）立即停止（关闭重建）；主控达 `helm.ctxHandoff` 停止接新任务；运行中不压缩。
- 恢复顺序：`--brief` 一屏 → `--handover` 摘要 → 活跃流 Next Step/Status 用技能命令 → 工单/需求章节；`{{doc_context}}`/AGENTS.md 已注入禁整读；禁翻 progress/看板；单文件 >20KB 不整读。
- 不另建台账文件；每轮回复前用 `crew ops progress append --flow portfolio --entry "<单行>"`（各流用 `--flow <流>`）更新进度，记四项：①近三轮待决策；②当前待决策（来源/选项/推荐）；③将来事项与已派 worker；④本切片完成摘要 + commit/测试结果。
## 8. 常见故障
| 症状 | 处理 |
|---|---|
| 副舵开始写代码/文档 | 停；改派 Builder/Planner；自己只留进度行 |
| `agent not found` | `herdr agent list`；检查对应角色文件；重启会话 |
| opencode 模型不对 | `opencode debug config` 看 `model`；报告 Captain，不擅自改项目配置 |
| worker 卡在权限 | 读屏；只读且相关才 `send-keys enter`，否则取消 |
| 长任务把副舵阻塞住 | 派完即返回结束回合，等 guard 叫醒核收（不挂 Monitor/后台监听），不重复提交 |
| 只有「完成」没有依据 | 要 diff/测试命令与结果/回执四要素；没有就退回 |
| 技能没出现 / 改动不生效 | 确认 `.opencode/skills/<name>/SKILL.md`；`opencode debug skill`；重启会话 |
## 9. 汇报模板
```text
状态：<完成 / 阻塞 / 待确认>
事实：<commit / 测试命令 → 结果 / 不可复跑现场入口>
红线/授权：<待 Captain 事项 / 是否可推进>
阻塞：<谁 / 何时 / 需要什么>
下一步：<一个动作>
```
## 10. 当前决策 vs 将来决策
- **当前**：不决策就会阻塞当前交付/工单/验收 → 副手直接找 Captain，三段式 + 推荐，最多 3 项。
- **将来**：不阻塞当前阶段、留待后续或需调研多轮讨论 → 登记后新开 `future-<主题>` worker 直接与 Captain 多轮对齐；副手只交接、跟踪、收口。交接模板：
```text
议题：<一句话>
为什么现在不决：<不阻塞当前什么；决策窗口在何时>
已知事实：<文档路径 / 实测结论 / 证据；不要贴正文>
需要 Captain 拍板：<具体问题，1–3 个>
可选方案与影响：<选项 / 代价 / 推荐（如有）>
产出要求：结论卡写入 .scratch/future-<主题>/结论.md（决定 + 理由 + 影响 + 待同步清单：plan Decisions / {{doc_req}} 待澄清与澄清记录 / ADR）
停止条件：<结论卡写出 / Captain 明确结束 / ctx 阈值>
```
- 收口：讨论期间状态「讨论中」不得当已决；副手不参与讨论、不转述细节；worker 给结论后核对并落清单，无结论标「待续」并保留 worker；同一议题复用同一 worker，结论落定后按上下文规则关闭/休眠；将来议题不挤占当前三段式名额。
## 11. 读取与主动性
- 以工单为入口，缺什么补什么；需细节 `grep -n '<关键词>'` + Read offset+limit，单次 ≤2KB，无命中记「未命中」；`{{doc_context}}` 术语与需求结论段只在涉及决策/口径/验收时用 `crew read` 定向取段。
- 只接「当前切片」：不自行扩范围、不顺手重构、不新增未要求功能。
- 主动性门槛：遇阻（环境/权限/取不到数据/选择器不中/403 等）就地复现取证据（截图/状态码/响应头/DOM/日志），至少试 3 种替代方案；禁止把「做不到/环境限制/建议降级」当结论上报，上报必须带证据 + 已试方案矩阵 + 可行路径与覆盖率；不要空等或反复请示。
- 派活时把「工单读取预算/上下文纪律/主动性门槛」写进工单首段；worker 报「不可行」先退回补齐三样，再决定是否上抛 Captain。
