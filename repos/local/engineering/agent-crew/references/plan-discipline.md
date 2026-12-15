# Plan 纪律与看板派生（agent-crew）

> plan-with-files 工作记忆 + portfolio 多流 plan 模式的使用纪律；项目规则优先级最高，与技能规则或角色定义冲突时以项目规则为准；运行期规则见 `{{crew_rules}}`，本文是字段说明与配套机制说明（技能源唯一正文，项目不复制）。
> 状态行写法固定 `**Status:** pending|in_progress|complete`；不允许 `in progress` 等变体。看板与新鲜度由 `scripts/plan-status.py` 负责（`--write` 生成、`--check-fresh` 校验、`--selftest`/`--lint` 自检）。

## 1. plan-with-files 使用纪律

- **使用范围**：≥3 步或 ≥5 次工具调用的任务；简单问答、单文件小修不建 plan。
- **派单前红线（T180）**：重复/无意义/低收益派单=P0 级 bug；命中不派或撤单；禁止无意义等待/安全闸门/审批（红线除外），工作流最简、先达成目标再完善。**成本与轮次上限（T181）**：每个任务必须设成本上限（轮次 ≤3 / 时长 / 工位数 / token 可观测时）并写进工单，超限即停并回执，禁止无上限投入；同一问题修复超过 3 轮直接放弃、不得第 4 轮，放弃给回退方案与已知限制记录。**判例指针**：T181 键盘免提 Round 3 为最后一轮（上限 30 分钟/1 builder）；T180 重复派单判例原文见技能源 git 历史（2.2.110 去重前的 `review.md`/`receipts.md`）。
- **三文件**：`task_plan.md`（真源）、`findings.md`、`progress.md`——队列、进度、决策、错误的唯一记录（原生三文件，ASCII 命名）；并行任务各自一个命名 plan。
- **建/恢复/校验**：用上游技能 planning-with-files 的脚本 `init-session.sh`（ASCII 名）建命名 plan（`.planning/YYYY-MM-DD-<slug>/`），填完跑 `check-complete.sh --validate` 校验；用 `grep -n '<关键词>'` 定位相关段后 Read offset+limit，单次 ≤2KB，无命中记 `未命中` + `git diff --stat`；有 `.planning/` 时不回退根 plan；多 plan 无 `PLAN_ID` 先纠偏。新建 plan 可从技能源 `templates/plans/` 骨架起步。
- **写者**：一 plan 一 owner；worker 只写自己的报告/ledger，**作为本流 plan owner 时**写本流 `task_plan.md`，不改 portfolio（多写者会静默覆盖）。**写者矩阵（唯一正文）**：portfolio=helm/firstmate；本流 plan=owner worker/firstmate；看板=仅 `plan-status.py --write`；派生表禁手改。
- **阶段纪律**：阶段完成改该 Phase 下**唯一**的 `**Status:**` 行（pending → in_progress → complete）并刷新 `## Next Step`（单一动作）；错误**当轮**记录到 `## Errors Encountered`（Error/Resolution），不攒到收口；收口时空表写「无」，**不得留「待记录」**；决策进 `## Decisions Made`（Decision/Rationale，代决标注「代决（可覆盖）」）。
- **Next Step 写入口（T251）**：`## Next Step` 只走统一命令读写——追加 `python3 scripts/crew-ops.py plan next-step --flow <流> --append "<单行动作>"`；移除/勾销一条 `--remove "<整条或唯一子串>"`；整体替换 `--set "<条目>"`（可重复传）；读取走 `python3 scripts/crew-ops.py plan show --flow <流> --section "Next Step"` / `python3 scripts/plan-status.py --brief`。命令只改 `## Next Step` 节并原子写（保留其余章节与文件格式）；校验单行、≤10 条、≤200 字、禁止 ✅/[x] 完成标记（完成项迁 `## 最近完成`），超限/非法 rc≠0 不写盘；文件/章节缺失报错附可执行下一步。禁止手改原始 plan 文件的 Next Step 行。
- **Current Phase 自动推导**：`## Current Phase` 由 `plan-status.py` 自动推导（首个非 complete 的 Phase），勿手工维护；所有 Phase 都 complete 时，可在该节写收口说明文字，作为看板兜底显示。
- **Deviation 解决标记**：Deviation 条目解决后在行内（建议「待决策」列）追加「已解决（YYYY-MM-DD）」标记，看板按「活跃 N 条 / 已解决 M 条（折叠）」计数呈现，不再僵尸堆积；未带标记的计入活跃条数，明细留在 plan（看板不导出明细）。
- **待验断言登记与勾销**：worker 发现本次交付把验证推迟到后续批次（措辞含「随下一批/另立单/后续/待 e2e/暂不验」）时，只在回执 `summary` 写 `待验断言：backlog:<ID>[；…]`（声明意图），**不直接改 portfolio plan**；由 helm/firstmate（plan owner）当轮在 portfolio `## Backlog` 登记 T 行：目标以 `[待验]` 开头并注明来源（例：`[待验] S1 watch 三项真机断言（源自 <流> 部署单）`）。开单前先拉清单：`grep -n '\[待验\]' <portfolio>/task_plan.md`；验证完成后由 helm 在该行末列写 `已验收（YYYY-MM-DD）`（终态词，看板自动折叠）。无推迟写「待验断言：无」。流程缺陷/反馈走 `crew-bug.py add`；交付待验断言由 helm/firstmate 在此行登记 `[待验]`，两入口不混用。不改表列、不新增字段。
- **待办**：需用户/客户/IT 做的事记入需求文档待澄清节，或在 Backlog 阻塞列标 `待 Cx`；不另建待办文件。
- **Anti-pattern**：手改派生看板；同一状态多处记录；覆盖已有 plan；多写者改同一 plan；把队列字段塞进 Phases。

## 2. plan 骨架字段（plan-status.py 解析依赖）

**骨架来源**：流 plan 骨架＝技能目录 `templates/plans/stream-task_plan.md`，建流 plan 时复制该文件起步（portfolio 骨架由 init 直接生成，无需手取）。

### 流 plan（`.planning/<task>/task_plan.md`）

| 字段 | 说明 |
|---|---|
| `## Goal` | 一句话目标 |
| `## Next Step` | 单一动作（含执行者）；每次阶段变化后刷新；写入只走 `crew-ops.py plan next-step`（§1，≤10 条、每条单行） |
| `## Current Phase` | 当前阶段名 |
| `## Phases` | 每 Phase = `### Phase N: <名>` 标题 + `- owner:` 行 + checklist + **恰好一行** `**Status:** pending\|in_progress\|complete`；portfolio 内的流 plan 另有 `- plan: \`.planning/<路径>\`` 引用行（看板解析流引用的锚点） |
| `## 业务链`（可选） | 业务主线节点视图；表列/状态/说明写法见 §4；看板不逐节点渲染，只把 ⏸ 节点汇入待 Captain（明细 grep plan） |
| `## Decisions Made` | 表：Decision / Rationale |
| `## Errors Encountered` | 表：Error / Resolution |

### portfolio plan（多流总览）

- 与流 plan 同骨架，另有两节：
- `## Backlog`：`| # | 目标 | P | 依赖 | 阻塞 |` 五列表。编号 **T\*＝agent 可执行、C\*＝待 Captain**（看板据此前缀分流「Backlog」与「待 Captain」两节）；T→C 阻塞映射见配置 `backlog.captainBlocks`（映射存在时该行「阻塞」列在流表改写为「待 C 项」）。
- `[待验]` 前缀＝deferred 验证项登记行（语义与勾销见 §1「待验断言登记与勾销」）；前缀不改编号规则，T\* 仍归 Backlog 派生。
- `## Deviation`：`| 预期 | 实际 | 原因 | 待决策 |` 四列表（待决策列可引用 C 编号）。
- Phases 是「活跃流」视图（≤4 条）；未派发项只住 Backlog，不另建队列文件。

**硬规则**：每个 Phase 标题下恰好一行 `**Status:**`（check-complete 与 plan-status 都以此为准）；`**Status:**` 行不得出现两条；字段标题（`## Goal` 等）勿改名。

## 3. 看板派生规则

- **真源与视图**：`.planning/*/task_plan.md` 是唯一状态真源；派生看板只由 `python3 scripts/plan-status.py --write` 生成，**勿手改**。
- **落点与标题**：由项目 `.crew/orchestration.json` 的 `board.path` / `board.title` 配置（默认 `docs/进度追踪.md`）；父目录不存在会自动创建。
- **portfolio 识别**：按配置 `portfolioMatch` glob 匹配 plan 目录名（默认 `*portfolio*`）。
- **看板结构**：现在状态一句（活跃流/最差健康/待 Captain/今日变化）+ 健康图例一行（🟢 完成/🟡 进行中/🔴 阻塞或偏差）+ 今日变化 ≤3 行 + 待 Captain 摘要 ≤5 条 + 流表（与 `--brief` 同表头：流/阶段/阶段完成数+健康/下一步一句话 ≤60 字符/待 Captain 数；排序＝活跃 → 待立项 → 已完成，已完成折叠为一行计数 + 指针，活跃/待立项不被挤出）+ 最近完成 ≤5 条一行 + 偏差/Backlog 计数 + 证据/plan 指针；不整段导出总舵 Next Step、业务链逐节点、各流 todo 与偏差/Backlog 明细（真源在 plan，按指针 grep）。
- **体量上限**：看板 ≤120 行且 ≤24KB；超限按行保留前缀并给截断指针，`--check-fresh` 指纹行不受影响。
- **归档**：不内置；需要归档历史看板时以 `--archive <path>` 一次性显式执行。`board.archive` 配置为空时看板不写归档链接行。
- **自检**：`python3 scripts/plan-status.py --selftest` 验证 T/C 分流与流表结构（核心契约），部署后先跑一次。
- **一屏摘要**：`python3 scripts/plan-status.py --brief` 输出活跃流表（流｜阶段｜阶段完成数/健康｜下一步｜待 Captain）+ 待 Captain 摘要 + 今日变化（≤40 行）；用于每轮汇报与交接速读，只读不落盘。
- **卫生 lint**：`--lint` 的结构错误按 `文件:行号` 非零退出；内容卫生（Next Step 超长/含 ✅、🟡 无 owner、样板残留）默认不阻断（只提醒 rc=0），加 `--strict` 才升失败。
- **Backlog 回填提醒**：`--lint --changelog <PATH>` 另查 Backlog 未到终态、但其 T-ID 已出现在 CHANGELOG 已发布版本段的行（提示逐条回填状态）；默认不扫，相对路径按 `--root` 解析，非阻断（计入卫生提醒）。

## 4. 业务链与看板写法规范（Captain 2026-10-30）

> 出处：项目 `AGENTS.md`「编排效率原则」第 11 条增补「看板与 plan 写法四规则」，以下四规则为其口径引用。

**四规则**：
1. 工单编号后必须跟节点/阶段任务描述，禁止裸编号；
2. 流与节点进度说明写**目标完成状态**（做成了什么），禁止过程流水账（步骤/命令/端口号）；
3. 任务与决策条目前置 todo 状态（`[x]` 完成 / `[ ]` 未做 / `[⏸]` 待 Captain）；
4. 业务主线以业务链节点视图呈现（流程图节点级通断＋人话说明），工单细节置后。

**细化口径**（Captain 2026-10-30 知会；模板与正反例按此书写）：
- ① todo 条目一律标准 md todo 语法：行首 `- [x]` / `- [ ]`；待 Captain＝行首 `- [ ]` 后文字内带 `⏸` 与「（待 Captain）」，`[⏸]` 不作 todo 标记；
- ② Markdown 表格单元格不换行——**表＝概览、todo＝分节列表**：看板只保留流表概览与计数（不导出 todo 明细），todo 细节留在各流 plan 分节列表（每条一行），按指针 grep；
- ③ 「表内塞多条 todo」是反例，禁止。

**业务链表写法模板**（plan 内节名 `## 业务链`，可选节；看板不渲染业务链，只把 ⏸ 节点汇入待 Captain）：

| 节点 | 状态 | 说明 |
|---|---|---|
| <流程图节点名> | [x] | <一句做成了什么（目标完成状态，人话）> |

- **节点**：取业务核心流程图的节点名，按流转顺序排列，不写工单裸编号；
- **状态**：单值简写——`[x]` 完成 / `[ ]` 未做 / `⏸` 待 Captain（单元格单值、不换行、不塞多条 todo）；
- **说明**：目标完成状态的人话一句话（做成了什么），禁过程流水账（步骤/命令/端口号）；
- **todo 细节**：不进表格，另起分节列表（按流/节点分节，每条一行，行首标准 todo 语法）。

**todo 分节列表写法**（示例）：

- [x] <做成了什么：目标完成状态，人话>
- [ ] <还没做什么>
- [ ] ⏸ <等 Captain 拍板的事项>（待 Captain）

**⏸ 语义优先于前缀**：Backlog/todo 条目含 `⏸` 标记即待 Captain 语义，优先于编号前缀（`C`/`T`/`N` 等任意前缀的 `⏸` 行都归待 Captain 汇总）；编号前缀仅作类别惯例，不作分流依据——其中 C 前缀条目无论是否含 `⏸` 均归待 Captain 汇总（前缀例外，兼容既有 C=Captain 惯例）。

**⑤ 待 Captain 条目定位模板（Captain 2026-10-30 增补；出处：项目 `AGENTS.md` 编排效率原则第 11 条⑤）**：每条按「**哪个需求 · 哪条流 · 哪个业务节点 · 哪个环节/动作**」定位，人话说明现状与需要 Captain 做的一个动作——禁内部术语堆叠（编号/「范围扩展」/「口径」类词不得单独出现）。

- ✅ 正例（待 Captain 条目）：`- [ ] ⏸ <需求> · <流> · <业务节点> · <环节/动作>：<现状一句话>，请 <一个动作>（待 Captain）`——四段定位 + 一个动作；AGENTS 原文示例含业务名，此处用中性模板形式

**正反例**：

- ✅ 正例（表格概览）：`| 单据录入 | [x] | 录入自动化上线，来源单据可追溯到原始行 |`——状态单值 + 一句人话目标态
- ✅ 正例（todo 分节列表）：`- [ ] ⏸ 审批触发条件待拍板（待 Captain）`——行首标准 todo，⏸ 与（待 Captain）在文字内
- ❌ 反例：`| T8 | [x] | 完成 |`——裸编号，编号后无节点/任务描述（违反规则①）
- ❌ 反例：`| 单据录入 | [x] | 跑了 xx 命令改了 xx 文件，重启后端口通了 |`——过程流水账，写了步骤/命令/端口（违反规则②）
- ❌ 反例：`| 单据录入 | [x] - [ ] 修边界 - [ ] ⏸ 等拍板 |`——表内塞多条 todo（违反细化②③，todo 应另起分节列表）

## 5. plan 归档与写法规约（Captain 2026-11-04）

> 出处：某客户仓流程审计 `process-review.md` §5 第三步（4 条硬规则）与归档设计稿 `audit.md` §3/§5；适用于所有 plan owner（portfolio＝总舵，各流＝对应 owner）。

### 5.1 四条硬规则

1. **Next Step 只放未完成**（≤10 条、每条 ≤1 行 ≤100 字）；完成项迁入 `## 最近完成`（≤10 条，含 commit/测试/证据指针）。
2. **待 Captain 项只在 Backlog**（C 行）；Next Step 只引用编号，不复制待办正文。
3. **progress 事件触发写入**：决策/阻塞/派单/收口/异常各写一次，最长 30–60 分钟兜底；一段多里程碑、一条一行。
4. **交接一屏优先**：交接只读白名单＝`python3 scripts/plan-status.py --brief` 一屏 + `python3 scripts/plan-status.py --handover` 摘要 + `plan-status.py --handover` 的活跃流 Next Step 未完成首条（跳过 `- [x]` 已完成项，折叠计数；Status 按需用技能命令核对，不计入交接必读预算）+ feedback 待复盘条目（grep）+ `guard.handoff` + 需求当前章节；禁翻 progress/看板（Captain 面，状态与细节走技能命令）；禁整读 task_plan/feedback/历史流 plan/共识；交接必读 ≤32KB（交接窗口；首报窗口：单流 ≤8.5KB / 多流 ≤9.5KB，见 orchestration-core.md:80；含 `--handover` 输出与必读文件），超阈值先摘要/关键词 grep，写明只读段，再定向补读；`Decisions`/`Deviation`/`Backlog` 不整读（需要时按关键词 grep）；单文件 >20KB 不整读；看板未刷新或源 sha 不一致时，禁止交接。看板与 `--brief` 同口径（同一表头/待 Captain 计数/今日变化来源），只做一屏速读视图，不整段导出计划正文；看板体量 ≤120 行且 ≤24KB。交接预算只计实际要求读的段（摘要/brief/活跃流整行/feedback 待复盘命中/handoff），整看板/整 plan 不计入；`--handover` 输出硬 ≤8KB（必读预算 ≤32KB 语义不变），超限截断并标注「已截断，详情见 plan」。

> 交接 digest 另含 pane 清单与待关项；工位/tab 回收规则见 [orchestration-core.md](orchestration-core.md)（工位回收节，单一真源，此处只留指针）。

### 5.2 归档 SOP（交接流程内动作）

顺序：**① 归档 → ② 启动新舵 → ③ 新舵读文件 → ④ 关闭旧舵**。归档属交接流程内动作：guard 自动交接在创建继任 tab/pane **之前**执行 `python3 scripts/plan-status.py --rotate --apply --keep 10`（失败只告警、不阻断交接，不回落 split）；guard 未覆盖的场景（手动交接等）由旧 owner 兜底 dry-run → apply，或 `--handover --rotate-before-handover --keep 10` 一步完成预轮转 + 摘要（T234；rotate 正文不混入摘要）。apply 必须在无写者的静默窗口内，禁止定时自动归档。

| 约束 | 做法 |
|---|---|
| 触发 | 交接前；progress ≥40KB 或条目 ≥100 时由 `plan-status.py --write` stderr 告警「建议交接时 --rotate」 |
| 归属 | 一 plan 一 owner：portfolio 由总舵归档，各流由对应 owner 归档；Runner 只做只读 `--report` |
| 命令 | `python3 scripts/plan-status.py --rotate`（默认 dry-run，预览归档范围与 before/after）→ 确认后 `--rotate --apply --keep 10`；保留最近 10 条（单条 >`--entry-max-bytes`（默认 2KB）截断为摘要，全文入归档；受保护条目不截断）+ 尾部非条目区块，其余写归档。无 `## 自动驾驶里程` 时（T234）按通用条目口径：`## YYYY-MM-DD` 小节到下一个标题/条目，`- YYYY-MM-DD` 条目到下一个条目/空行；受保护的日期标题块保留标记行、其余截断归档 |
| 静默校验 | 仅 owner 执行；apply 前后总量守恒（live 保留段 + 归档、行数与字节）；`flock .planning/.plan-rotate.lock`；活动 worker 检测（herdr 可用则查，否则显式确认）；mtime 仅提示 |
| 落点 | `.planning/_archive/progress-<YYYYMM>.md`（入库，按月分片）；同月多次 rotate 在同一 `<YYYYMM>` 文件内以 `---` 追加分段，不覆盖；归档含被移出条目全文 + 被截断保留条目全文 |
| 备份 | 先写归档文件并 fsync，再「临时文件 + 原子 rename」重写 live；归档失败即中止；**禁止无备份删除** |
| 对账 | 条目数/行数/字节守恒（归档 + live 前后相等）、`plan-status --selftest` 绿、看板 diff 仅归档行减少 |
| 归档头 | 来源路径、归档日期、截止边界、before/after 行数与字节、**源文件归档前 sha256**、操作角色 |
| live 指针 | 尾部留一行：「归档记录：<date> 移出 N 条/M 行 → `.planning/_archive/progress-<YYYYMM>.md`」（另注明保留条目截断条数） |
| 回滚 | 归档文件与 live 改动同一 commit，`git revert` 一步还原；不提供 `--restore` |

**保留粒度**：progress 目标 <40KB 且条目 <100（超阈值交接时 `--rotate --apply --keep 10`）；**live 保留**最近 10 条（单条 >2KB 截断为摘要、受保护条目不截断；日期标题块受保护时只保留标记行）+ 尾部非条目区块，其余归档；`--handover` 一屏只展示最近 3 条（`HANDOVER_RECENT=3`，受 ≤8KB 预算约束），不整读 archive——「最近 10 条摘要」指 live 持仓而非展示条数；Next Step 未完成全留，已完成只留最近 ≤10 条迁入 `## 最近完成`；Decisions/Errors/Backlog/未解决 Deviation/Phase 不动；Deviation 仅归档含「已解决」的行；findings 不归档（上限 50 行）。

**禁止**：无备份删除、归档活跃项、删改 Phase/Status、跨 task 合并归档、写者活跃时 apply、`.scratch` 作唯一备份。

> 段级归档执行器：`python3 scripts/plan-archive.py --task <slug> [--apply --owner <名>]`（默认 dry-run）——流 task_plan/progress 超限段归档（Next Step 已完成/最近完成 >10；progress ≥40KB 或 ≥100 条），flock + sha256 守恒 + 归档头 + 同日追加分段；与本表安全口径等效的替代实现（flock+sha256 TOCTOU 复核替代活动 worker 检测；静默窗口 apply、禁 `--task all --apply`、归档与 live 同一 commit 不变；portfolio progress 仍归 `--rotate`）。用法见脚本头注释。

### 5.4 plan 写入边界（T201）

- plan 只写状态、决策、待办与证据指针；流程规则、派单模板、角色规则正文写入技能源 `references/`/`templates/` 或项目 `AGENTS.md`，或走评审/Captain，不写进 plan 正文。
- `preflight.planBoundary`（默认 warn，`mode=off` 关闭，可配 `keywords`）与 `crew-preflight.py` 对 plan 中「规则/规范/SOP/流程模板」类标题告警；告警不阻断，但须把规则迁到上述唯一落点。

### 5.3 feedback 生命周期

- **信箱边界**：只收编排/流程/提示词问题；四路分诊、复盘与去向纪律见 [receipts.md](receipts.md) R5，本节省表结构与归档口径。
- **表结构**（`<portfolio>/feedback.md` → `## 流程反馈（复盘信箱）`）：

  | ID | 场景/问题 | 影响 | 建议（文件+条目） | 预判去向 | 上报者 | 日期 | 状态 | 去向 |
  |---|---|---|---|---|---|---|---|---|

- **状态枚举**：`待复盘` → `已批实施中` → `已闭环`；旁路 `已转出`、`已归档`。`预判去向` 四值：改规则 R* / 改 SOP 步骤 / 改脚本 / 改模板措辞；上报时必填，复盘后补 `去向`。
- **去向五值**：已改 <文件:条目>（附 commit）/ 已批 → <工单/流> / 转_correct（待 T12） / 已_inone #<id> / 归档（原因）；复盘后必填，明细按 R5。
- **Bug 表冻结**：`## Bug 工单（历史，只读）` 自 2026-11-10 冻结，不加列、不改历史行；仍 open 的条目一次性归并为 `FB-*`（场景内注明原编号），原行保留。
- **历史叙事**：F 段只读，段末补 `去向：…`；不删除、不改写正文。
- **归档**：`待复盘` 永不归档；`已闭环/已转/已处理/并入/关闭` 且表内日期 >N 天（T231 默认 30）→ `.planning/portfolio/_archive/feedback-<YYYYMM>.md`（保留原文）；feedback 先入库（勿留 untracked）。
- **报告保留**：复盘报告 `<portfolio>/retro-YYYYMMDD.md` 保留最近 4 份，其余移 `.planning/_archive/`；progress 只留一行指针。

### 5.5 定期清理（T231，默认 dry-run）

| 对象 | 命令 | 规则 |
|---|---|---|
| inbox 回执 | `python3 scripts/crew-msg.py archive --older-than 30 [--apply]` | 仅 `status=done/processed` 且已读且回执 `ts` 超期 → `inbox/archive/YYYYMM/`；unread/blocked/captain/pending/损坏永不归档；游标损坏按全量未读 fail-safe |
| Backlog T 行 | `python3 scripts/plan-status.py --archive-done --archive-scope backlog --older-than 30 [--apply]` | 完成（✅/已完成/已验收/已发布/终态）且最后活动超期 → `.planning/portfolio/_archive/backlog-YYYYMM.md`；任一命中 `⏸/待 Captain/在途/working/🔄/blocked/阻塞` 即保留（完成与在途同时命中也不归档） |
| feedback | 同上 `--archive-scope feedback` | 已闭环/已转/已处理/并入/关闭且表内日期超期；待复盘保留 |
| 单流目录 | 同上 `--archive-scope streams`（或 `plan-archive.py --orphan-streams`） | Phase 全 complete 且 Next Step 无未完成项、最近活动超期 → `.planning/_archive/<slug>/`（写 INDEX.md）；保守口径：只移动 `task_plan.md`/`progress.md`/`findings.md`，其他文件保留原目录 |
| compose | `python3 scripts/crew-msg.py cleanup --compose-days 7 [--apply]` | 超过 TTL 的运行目录删除；`_archive-*` 不动 |
| 运行日志 | 同上，`--log-max-mb 50 --log-keep-mb 10` | `agent-log.jsonl`/`dispatch-log.jsonl` 超阈值删最早部分、保留最新，不备份（复用 T227 实现） |

- 所有移动写清理记录：inbox/运行目录 → `.crew/runtime/cleanup-log.jsonl`；plan → `.planning/_archive/cleanup-log.jsonl`；dry-run 输出同等清单且零写入。
- 默认 dry-run；`--apply` 才动。任何写失败即中止该文件，live 不变；同批重试按源 sha256 去重。
