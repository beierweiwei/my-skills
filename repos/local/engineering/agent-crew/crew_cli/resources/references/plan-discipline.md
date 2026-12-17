# Plan 纪律与看板派生（agent-crew）

> plan-with-files 工作记忆 + portfolio 多流 plan 模式使用纪律；项目规则优先级最高，与技能规则或角色定义冲突以项目规则为准；运行期规则见 `{{crew_rules}}`，本文是字段与配套机制说明（技能源唯一正文，项目不复制）。
> 状态行写法固定 `**Status:** pending|in_progress|complete`；看板与新鲜度由 `crew plan status` 负责（`--write` 生成、`--check-fresh` 校验、`--selftest`/`--lint` 自检）。

## 1. plan-with-files 使用纪律
- **使用范围**：≥3 步或 ≥5 次工具调用的任务；简单问答、单文件小修不建 plan。
- **派单前红线**：重复/无意义/低收益派单=P0 级 bug；命中不派或撤单；禁止无意义等待/安全闸门/审批（红线除外），工作流最简、先达成目标再完善。**成本与轮次上限**：每个任务必须设成本上限（轮次 ≤3 / 时长 / 工位数 / token 可观测时）写进工单，超限即停并回执；同一问题修复超过 3 轮直接放弃、不得第 4 轮，放弃给回退方案与已知限制记录。
- **三文件**：`task_plan.md`（真源）、`findings.md`、`progress.md`——队列、进度、决策、错误的唯一记录（ASCII 命名）；并行任务各自一个命名 plan。
- **建/恢复/校验**：用上游技能 planning-with-files 的脚本 `init-session.sh` 建命名 plan（`.planning/YYYY-MM-DD-<slug>/`），填完跑 `check-complete.sh --validate`；用 `grep -n '<关键词>'` 定位后 Read offset+limit，单次 ≤2KB，无命中记 `未命中` + `git diff --stat`；有 `.planning/` 时不回退根 plan；多 plan 无 `PLAN_ID` 先纠偏；新建可从技能源 `templates/plans/` 骨架起步。
- **写者**：一 plan 一 owner；worker 只写自己的报告/ledger，**作为本流 plan owner 时**写本流 `task_plan.md`，不改 portfolio（多写者静默覆盖）。**写者矩阵**：portfolio=helm/firstmate；本流 plan=owner worker/firstmate；看板=仅 `crew plan status --write`；派生表禁手改。
- **Next Step 写入口（唯一规格）**：`## Next Step` 只走统一命令读写——追加 `crew ops plan next-step --flow <流> --append "<单行动作>"`；移除/勾销一条 `--remove "<整条或唯一子串>"`；整体替换 `--set "<条目>"`（可重复传）；读取走 `crew ops plan show --flow <流> --section "Next Step"` / `crew plan status --brief`。命令只改该节并原子写（保留其余章节与格式）；校验单行、≤10 条、≤200 字、禁 ✅/[x] 完成标记（完成项迁 `## 最近完成`），超限/非法 rc≠0 不写盘；文件/章节缺失报错附可执行下一步。禁止手改原始 plan 文件的 Next Step 行。
- **progress 写入口（唯一规格）**：写入走 `crew ops progress append --flow <流> --entry "<单行文本>" [--section 自动驾驶里程]`（默认/流通用；格式校验单行/非空/≤4096B、自动补 `- `、插到章节顶部保持「最新在顶部」rotation 约定、原子写）；读取走 `crew ops progress tail --flow <流>` / `crew plan status --brief`；**禁止 agent 用 Read/Edit/grep/sed 直接读写 progress.md（portfolio 与流均禁止）**。
- **阶段纪律**：阶段完成改该 Phase 下**唯一**的 `**Status:**` 行（pending → in_progress → complete）并刷新 `## Next Step`（单一动作）；错误**当轮**记录到 `## Errors Encountered`（Error/Resolution），不攒到收口；收口时空表写「无」，**不得留「待记录」**；决策进 `## Decisions Made`（Decision/Rationale，代决标注「代决（可覆盖）」）。
- **Current Phase 自动推导**：`## Current Phase` 由 `crew plan status` 自动推导（首个非 complete 的 Phase），勿手工维护；所有 Phase 都 complete 时可在该节写收口说明作看板兜底。
- **Deviation 解决标记**：Deviation 条目解决后在行内（建议「待决策」列）追加「已解决（YYYY-MM-DD）」标记，看板按「活跃 N 条 / 已解决 M 条（折叠）」计数；未带标记计入活跃条数，明细留在 plan。
- **待验断言登记与勾销**：worker 发现交付把验证推迟到后续批次（措辞含「随下一批/另立单/后续/待 e2e/暂不验」）时，只在回执 `summary` 写 `待验断言：backlog:<ID>[；…]`（声明意图），**不直接改 portfolio plan**；由 helm/firstmate（plan owner）当轮在 portfolio `## Backlog` 登记 T 行：目标以 `[待验]` 开头并注明来源；开单前先拉清单：`grep -n '\[待验\]' <portfolio>/task_plan.md`；验证完成后由 helm 在该行末列写 `已验收（YYYY-MM-DD）`（终态词，看板自动折叠）。无推迟写「待验断言：无」。流程缺陷/反馈走 `crew bug add`，两入口不混用；不改表列、不新增字段。
- **待办**：需用户/客户/IT 做的事记入需求文档待澄清节，或在 Backlog 阻塞列标 `待 Cx`；不另建待办文件。
- **Anti-pattern**：手改派生看板；同一状态多处记录；覆盖已有 plan；多写者改同一 plan；把队列字段塞进 Phases。

## 2. plan 骨架字段（crew plan status 解析依赖）
**骨架来源**：流 plan 骨架＝技能目录 `templates/plans/stream-task_plan.md`，建流 plan 时复制起步（portfolio 骨架由 init 生成）。
### 流 plan（`.planning/<task>/task_plan.md`）
| 字段 | 说明 |
|---|---|
| `## Goal` | 一句话目标 |
| `## Next Step` | 单一动作（含执行者）；每次阶段变化后刷新；写入只走 `crew ops plan next-step`（§1，≤10 条、每条单行） |
| `## Current Phase` | 当前阶段名 |
| `## Phases` | 每 Phase = `### Phase N: <名>` 标题 + `- owner:` 行 + checklist + **恰好一行** `**Status:** pending\|in_progress\|complete`；portfolio 内的流 plan 另有 `- plan: \`.planning/<路径>\`` 引用行（看板解析锚点） |
| `## 业务链`（可选） | 业务主线节点视图；写法见 §4；看板不逐节点渲染，只把 ⏸ 节点汇入待 Captain（明细 grep plan） |
| `## Decisions Made` | 表：Decision / Rationale |
| `## Errors Encountered` | 表：Error / Resolution |
### portfolio plan（多流总览）
- 与流 plan 同骨架，另有两节：
- `## Backlog`：`| # | 目标 | P | 依赖 | 阻塞 |` 五列表。编号 **T\*＝agent 可执行、C\*＝待 Captain**（看板据此前缀分流）；T→C 阻塞映射见配置 `backlog.captainBlocks`（映射存在时流表「阻塞」列改写为「待 C 项」）。`[待验]` 前缀＝deferred 验证项登记行（语义见 §1），不改编号规则。
- `## Deviation`：`| 预期 | 实际 | 原因 | 待决策 |` 四列表（待决策列可引用 C 编号）。
- Phases 是「活跃流」视图（≤4 条）；未派发项只住 Backlog，不另建队列文件。
**硬规则**：每个 Phase 标题下恰好一行 `**Status:**`（check-complete 与 plan-status 都以此为准），不得出现两条；字段标题（`## Goal` 等）勿改名。

## 3. 看板派生规则
- **真源与视图**：`.planning/*/task_plan.md` 是唯一状态真源；派生看板只由 `crew plan status --write` 生成，**勿手改**。
- **落点与标题**：由项目 `.crew/orchestration.json` 的 `board.path` / `board.title` 配置（默认 `docs/进度追踪.md`）；父目录不存在自动创建；portfolio 识别按配置 `portfolioMatch` glob（默认 `*portfolio*`）。
- **看板结构**：现在状态一句 + 健康图例一行 + 今日变化 ≤3 行 + 待 Captain 摘要 ≤5 条 + 流表（流/阶段/阶段完成数+健康/下一步一句话 ≤60 字符/待 Captain 数；排序＝活跃 → 待立项 → 已完成，已完成折叠为一行计数 + 指针）+ 最近完成 ≤5 条一行 + 偏差/Backlog 计数 + 证据/plan 指针；不整段导出总舵 Next Step、业务链逐节点、各流 todo 与偏差/Backlog 明细（真源在 plan，按指针 grep）。
- **体量上限**：看板 ≤120 行且 ≤24KB；超限按行保留前缀并给截断指针，`--check-fresh` 指纹行不受影响。
- **归档**：不内置；需要时 `--archive <path>` 显式执行；`board.archive` 为空时不写归档链接行。
- **自检与一屏摘要**：`crew plan status --selftest` 验证 T/C 分流与流表结构（部署后先跑）；`crew plan status --brief` 输出活跃流表 + 待 Captain 摘要 + 今日变化（≤40 行），只读不落盘。
- **卫生 lint**：`--lint` 结构错误按 `文件:行号` 非零退出；内容卫生（Next Step 超长/含 ✅、🟡 无 owner、样板残留）默认不阻断，`--strict` 才升失败。`--lint --changelog <PATH>` 另查 Backlog 未到终态但 T-ID 已出现在 CHANGELOG 已发布段的行（非阻断提醒）。

## 4. 业务链与看板写法规范
**四规则**：1. 工单编号后必须跟节点/阶段任务描述，禁止裸编号；2. 流与节点进度写**目标完成状态**（做成了什么），禁止过程流水账（步骤/命令/端口号）；3. 任务与决策条目前置 todo 状态（`[x]` 完成 / `[ ]` 未做 / `[⏸]` 待 Captain）；4. 业务主线以业务链节点视图呈现（流程图节点级通断＋人话说明），工单细节置后。
**细化口径**：① todo 条目一律标准 md todo 语法：行首 `- [x]` / `- [ ]`；待 Captain＝行首 `- [ ]` 后文字内带 `⏸` 与「（待 Captain）」，`[⏸]` 不作 todo 标记；② Markdown 表格单元格不换行——**表＝概览、todo＝分节列表**：看板只保留流表概览与计数，todo 细节留在各流 plan 分节列表（每条一行），按指针 grep；③「表内塞多条 todo」是反例，禁止。
**业务链表写法模板**（plan 内可选节 `## 业务链`，看板不渲染）：
| 节点 | 状态 | 说明 |
|---|---|---|
| <流程图节点名> | [x] | <一句做成了什么（目标完成状态，人话）> |
- **节点**取业务核心流程图节点名按流转顺序排列，不写工单裸编号；**状态**单值简写 `[x]` 完成 / `[ ]` 未做 / `⏸` 待 Captain（单值、不换行）；**说明**为目标完成状态人话一句，禁过程流水账；**todo 细节**不进表格，另起分节列表（示例：`- [x] <做成了什么>` / `- [ ] <还没做什么>` / `- [ ] ⏸ <等 Captain 拍板>（待 Captain）`）。
**⏸ 语义优先于前缀**：Backlog/todo 条目含 `⏸` 即待 Captain 语义，优先于编号前缀（任意前缀的 `⏸` 行归待 Captain 汇总）；编号前缀仅作类别惯例——其中 C 前缀条目无论是否含 `⏸` 均归待 Captain 汇总。
**待 Captain 条目定位模板**：每条按「**哪个需求 · 哪条流 · 哪个业务节点 · 哪个环节/动作**」定位，人话说明现状与需要 Captain 做的一个动作——禁内部术语堆叠（编号/「范围扩展」/「口径」类词不得单独出现）。模板：`- [ ] ⏸ <需求> · <流> · <业务节点> · <环节/动作>：<现状一句话>，请 <一个动作>（待 Captain）`。
**正反例**：✅ `| 单据录入 | [x] | 录入自动化上线，来源单据可追溯到原始行 |`；✅ `- [ ] ⏸ 审批触发条件待拍板（待 Captain）`；❌ `| T8 | [x] | 完成 |`（裸编号）；❌ `| 单据录入 | [x] | 跑了 xx 命令改了 xx 文件 |`（过程流水账）；❌ `| 单据录入 | [x] - [ ] 修边界 |`（表内塞多条 todo）。

## 5. plan 归档与写法规约
> 适用于所有 plan owner（portfolio＝总舵，各流＝对应 owner）。
### 5.1 四条硬规则
1. **Next Step 只放未完成**（≤10 条、每条 ≤1 行 ≤100 字）；完成项迁入 `## 最近完成`（≤10 条，含 commit/测试/证据指针）。
2. **待 Captain 项只在 Backlog**（C 行）；Next Step 只引用编号，不复制待办正文。
3. **progress 事件触发写入**：决策/阻塞/派单/收口/异常各写一次，最长 30–60 分钟兜底；一段多里程碑、一条一行（写入走 §1 统一命令）。
4. **交接一屏优先**：交接白名单、读取预算与禁读清单唯一正文见 `orchestration-core.md` F11；看板未刷新或源 sha 不一致时禁止交接；工位/tab 回收规则见 `orchestration-core.md`。
### 5.2 归档 SOP（交接流程内动作）
顺序：**① 归档 → ② 启动新舵 → ③ 新舵读文件 → ④ 关闭旧舵**。guard 自动交接在创建继任 tab/pane **之前**执行 `crew plan status --rotate --apply --keep 10`（失败只告警、不阻断交接，不回落 split）；guard 未覆盖场景（手动交接等）由旧 owner 兜底 dry-run → apply，或 `--handover --rotate-before-handover --keep 10` 一步完成预轮转 + 摘要（rotate 正文不混入摘要）。apply 必须在无写者的静默窗口内，禁止定时自动归档。
| 约束 | 做法 |
|---|---|
| 触发 | 交接前；progress ≥40KB 或条目 ≥100 时 `crew plan status --write` stderr 告警「建议交接时 --rotate」 |
| 归属 | 一 plan 一 owner：portfolio 由总舵归档，各流由对应 owner 归档；Runner 只做只读 `--report` |
| 命令 | `crew plan status --rotate`（默认 dry-run，预览归档范围与 before/after）→ 确认后 `--rotate --apply --keep 10`；保留最近 10 条（单条 >`--entry-max-bytes`（默认 2KB）截断为摘要，全文入归档；受保护条目不截断）+ 尾部非条目区块；无 `## 自动驾驶里程` 时按通用条目口径（`## YYYY-MM-DD` 小节到下一个标题/条目，`- YYYY-MM-DD` 条目到下一个条目/空行；受保护日期标题块保留标记行、其余截断归档） |
| 静默校验 | 仅 owner 执行；apply 前后总量守恒（live 保留段 + 归档、行数与字节）；`flock .planning/.plan-rotate.lock`；活动 worker 检测（herdr 可用则查，否则显式确认）；mtime 仅提示 |
| 落点/备份 | 落 `.planning/_archive/progress-<YYYYMM>.md`（入库按月分片；同月多次以 `---` 追加分段，不覆盖；含被移出条目全文 + 被截断保留条目全文）。先写归档并 fsync，再「临时文件 + 原子 rename」重写 live；归档失败即中止；**禁止无备份删除** |
| 对账/回滚 | 条目数/行数/字节守恒、`plan-status --selftest` 绿、看板 diff 仅归档行减少；归档文件与 live 改动同一 commit，`git revert` 一步还原；不提供 `--restore` |
| 归档头/live 指针 | 归档头：来源路径、归档日期、截止边界、before/after 行数与字节、**源文件归档前 sha256**、操作角色；live 尾部留一行「归档记录：<date> 移出 N 条/M 行 → `.planning/_archive/progress-<YYYYMM>.md`」（注明保留条目截断条数） |
**保留粒度**：progress 目标 <40KB 且条目 <100；**live 保留**最近 10 条（单条 >2KB 截断为摘要、受保护条目不截断；日期标题块受保护时只保留标记行）+ 尾部非条目区块，其余归档；`--handover` 一屏只展示最近 3 条（`HANDOVER_RECENT=3`），不整读 archive；Next Step 未完成全留，已完成只留最近 ≤10 条迁入 `## 最近完成`；Decisions/Errors/Backlog/未解决 Deviation/Phase 不动；Deviation 仅归档含「已解决」的行；findings 不归档（上限 50 行）。
**禁止**：无备份删除、归档活跃项、删改 Phase/Status、跨 task 合并归档、写者活跃时 apply、`.scratch` 作唯一备份。
> 段级归档执行器：`crew plan archive --task <slug> [--apply --owner <名>]`（默认 dry-run）——流 task_plan/progress 超限段归档（Next Step 已完成/最近完成 >10；progress ≥40KB 或 ≥100 条），flock + sha256 守恒 + 归档头 + 同日追加分段；flock+sha256 TOCTOU 复核替代活动 worker 检测；静默窗口 apply、禁 `--task all --apply`、归档与 live 同一 commit；portfolio progress 仍归 `--rotate`。用法见脚本头注释。
### 5.3 feedback 生命周期
- **信箱边界**：只收编排/流程/提示词问题；四路分诊、复盘与去向纪律见 [receipts.md](receipts.md) R5，本节省表结构与归档口径。
- **表结构**（`<portfolio>/feedback.md` → `## 流程反馈（复盘信箱）`）：`| ID | 场景/问题 | 影响 | 建议（文件+条目） | 预判去向 | 上报者 | 日期 | 状态 | 去向 |`
- **状态枚举**：`待复盘` → `已批实施中` → `已闭环`；旁路 `已转出`、`已归档`。`预判去向` 四值：改规则 R* / 改 SOP 步骤 / 改脚本 / 改模板措辞（上报必填，复盘后补 `去向`）；`去向` 五值：已改 <文件:条目>（附 commit）/ 已批 → <工单/流> / 转_correct / 已_inone #<id> / 归档（原因）。
- **Bug 表冻结**：`## Bug 工单（历史，只读）` 只读冻结，不加列、不改历史行；仍 open 的条目一次性归并为 `FB-*`（场景内注明原编号），原行保留；F 段只读，段末补 `去向：…`，不删除、不改写正文。
- **归档与保留**：`待复盘` 永不归档；`已闭环/已转/已处理/并入/关闭` 且表内日期 >N 天（默认 30）→ `.planning/portfolio/_archive/feedback-<YYYYMM>.md`（保留原文）；feedback 先入库。复盘报告 `<portfolio>/retro-YYYYMMDD.md` 保留最近 4 份，其余移 `.planning/_archive/`；progress 只留一行指针。
### 5.4 plan 写入边界
- plan 只写状态、决策、待办与证据指针；流程规则、派单模板、角色规则正文写入技能源 `references/`/`templates/` 或项目 `AGENTS.md`，或走评审/Captain，不写进 plan 正文。
- `preflight.planBoundary`（默认 warn，`mode=off` 关闭，可配 `keywords`）与 `crew preflight` 对 plan 中「规则/规范/SOP/流程模板」类标题告警；告警不阻断，但须把规则迁到上述唯一落点。
### 5.5 定期清理（默认 dry-run）
| 对象 | 命令 | 规则 |
|---|---|---|
| inbox 回执 | `crew msg archive --older-than 30 [--apply]` | 仅 `status=done/processed` 且已读且回执 `ts` 超期 → `inbox/archive/YYYYMM/`；unread/blocked/captain/pending/损坏永不归档；游标损坏按全量未读 fail-safe |
| Backlog T 行 | `crew plan status --archive-done --archive-scope backlog --older-than 30 [--apply]` | 完成（✅/已完成/已验收/已发布/终态）且最后活动超期 → `.planning/portfolio/_archive/backlog-YYYYMM.md`；任一命中 `⏸/待 Captain/在途/working/🔄/blocked/阻塞` 即保留 |
| feedback | 同上 `--archive-scope feedback` | 已闭环/已转/已处理/并入/关闭且表内日期超期；待复盘保留 |
| 单流目录 | 同上 `--archive-scope streams`（或 `crew plan archive --orphan-streams`） | Phase 全 complete 且 Next Step 无未完成项、最近活动超期 → `.planning/_archive/<slug>/`（写 INDEX.md）；只移动 `task_plan.md`/`progress.md`/`findings.md`，其他文件保留原目录 |
| compose/运行日志 | `crew msg cleanup --compose-days 7 [--apply]`；`--log-max-mb 50 --log-keep-mb 10` | 超 TTL 运行目录删除（`_archive-*` 不动）；日志超阈值删最早部分保留最新，不备份 |
- 所有移动写清理记录：inbox/运行目录 → `.crew/runtime/cleanup-log.jsonl`；plan → `.planning/_archive/cleanup-log.jsonl`；dry-run 输出同等清单且零写入；`--apply` 才动，任何写失败即中止该文件，live 不变；同批重试按源 sha256 去重。
