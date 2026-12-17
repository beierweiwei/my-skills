# 回执与写入纪律（全员适用）
> 回执（R1–R6）、写入纪律（D3–D6、O1–O3、P1–P3）、工位收口（W4、F4）、运行证据门槛（F6）、不假完成（S4.3）与「回执与证据落点」的唯一正文；项目与角色文件只留指针。
> 读者：全部角色。编号索引见 [crew-rules.md](crew-rules.md)；收口四件/状态机见 [dispatch.md](dispatch.md)；验收与完成声明见 [crew-acceptance.md](crew-acceptance.md)。

## R1 文件真源
- 回执真源是 `<git-common-dir>/crew/inbox/<receipt_id>.json`；先原子落盘再推送，推送失败不影响回执成立。
- `crew_cli.core.paths` 解析 common-dir：linked worktree 共享主仓 inbox，回执**不需要合并带回**。
- 读取用 `crew msg ls --unread`，标记已读用 `crew msg ls --mark-read <id>`（或 `--mark-read --quiet <id>`）；游标只记读取进度，不改回执状态、不删回执文件。

### 推送注入与通知降噪
`crew msg` 推送回执时按以下顺序判定，`--via herdr` 同样不得绕过硬门：

1. **硬门**：目标 `agent_status` 为 `working`/`blocked`/`awaiting_approval`，或存在未闭合审批 → 不注入，只写收件方 inbox。
2. **非硬门**：以输入区双采样 verdict 为主——`empty` 注入；`content`/`unknown` 落 inbox。herdr `pane.focused` 只写入审计，不再单独决定是否注入；配置 `guard.focusedEmptyInject` 关闭时保留失焦直接注入、聚焦/未知保守落 inbox。
3. **通知降噪**：预期的忙/聚焦/草稿兜底默认**不**发 Herdr 通知，只写输入区审计与投递 note；仅审批拦截、收件方 inbox 写入失败、判定异常发通知，并按 `(target, reason)` 合并，10 分钟内最多一条。

## 读 → 判 → 标读
- `crew msg read <id>` 默认只读不标；核收判定后必须显式标读，防重复叫醒（可一步 `read --mark-read <id>`，已注入回执用 `ls --mark-read --quiet <id>`）。
- **已读 ≠ 已处置**：处置以回执 `status` + plan 为准；只标读不判定视为未核收。

## R2 回执字段（一次性写全）
必填基础字段：

| 类别 | 字段 |
|---|---|
| 身份与时间 | `receipt_id`、`from`、`runtime`、`task`、`ts` |
| 状态 | `status`（`done\|blocked\|captain`） |
| 改动与证据 | `commit`（worker 自行提交的提交号，必填给提交定位）、`evidence[]`；可选 `worktree`（worktree 路径）、`branch`（分支名，可省略或写主线）；`changed_files[]` 已退出新回执（旧回执仍可读，不追溯改写） |
| 工位与内容 | `work_slot`、`findings[]`、`summary` |
| blocked 必填 | `missing[]`（缺的事实/授权/数据/环境） |

闸门/派生可选字段（与 `crew msg`、包内 `crew_cli.receipts.gate` 对齐）：

| 类别 | 字段 |
|---|---|
| 任务引用 | `task_refs`（`backlog:<ID>` / `plan:<path>#<Phase>[#<item>]` / `cross:<项目>:<ID>`） |
| 完成度 | `completion`（`complete\|partial\|none`）、`remaining[]`（partial 必填） |
| 类型 | `kind`（`work\|investigation\|ops\|design\|review\|scout\|audit`，默认 work） |
| 评审对象 | `review_commit`（kind=review 必填，缺省回退 `commit`；闸门跨仓校验只记录） |
| 改动与证据类型 | `change_type`（英文 ID：feature 新功能/bugfix 修 Bug/refactor 重构/removal 删功能/config-ops 配置运维/ui UI/exploration 探索/docs-rules 文档规则/data-migration 数据迁移/security 安全修复/other 其他；CLI 只收英文 ID，中文被拒）、`evidence_type`（unit/integration/e2e/repro/regression/gate/dry-run/screenshot/real-run/review/n/a）、`evidence_level`（模拟/单点/全量用户路径）；仅 kind=work 必填，默认 warn，`receiptGate.workFields.mode=enforce` 打回；enforce 只作用于启用后新写入的回执，存量不追溯，切换前确认发起方工具链已支持三字段（≥2.2.71） |
| 派生 | `decisions_needed[]`、`phase`、`to`、`handoff_read_bytes` |
| 闸门结果 | `gate`（写入时附加，只观测，不改变 rc） |

- `handoff_read_bytes`（首报派生字段）：取「实际读取的 portfolio/快照字节 + 指定回执字节」；degraded 模式另加 `guard.handoff` + Next Step grep + process-index grep + digest 的实际字节。只计实际读入，不计被截断/未读指针；R2 字段名不变，历史回执不追溯。
- 字段增删必须同 commit 改本文与测试；`crew_cli.receipts.gate` 是执行真源。返工/修复/升级类任务的 `findings[]` 首条写「根因：成立」或「根因：修正为…」，形成派单—回执闭环。一次性写全；已发回执不改写，发现错误另发更正并说明作废。
- **待验断言一行（deferred 验证登记，仅交付类回执）**：`kind=work` 且交付中含 defer 时，回执 `summary` 固定写 `待验断言：无`，或 `待验断言：backlog:<ID>[；backlog:<ID>]`（自由文本，不新增 JSON 字段，**不写进 `task_refs`**——`task_refs` 只指向本单实际完成对象）。非交付类（review/investigation/design）不要求。helm 核对命令（必须 `-E`）：对回执 `summary` 及 `evidence` 中 `report:` 指向的报告执行 `grep -nE '随下一批|另立单|后续|待 e2e|暂不验' <文件>`，命中且 `待验断言：无` → 打回。存量回执不追溯。
- **写入口脚本化与证据校验**：回执/证据/任务状态/plan 段落等关键写入一律走脚本入口（`crew msg write`、`crew write`、`crew claude`、`crew plan status`、`crew ops plan next-step`、`crew ops progress append`），直写不合规。`crew msg write` 校验 `evidence[]`：必须是文件/命令/`commit:`/`receipt:`/`report:`/`changelog:` 指针；标准写法另含 `cross:<项目>:<ID>`、`review-commit:<sha>`、`fingerprint:<值>`、`<path>`、`<命令 -> 结果>`（如 `test_x 9 OK`），`commit:` 后可附说明；空值、公式化（无/待补/同上等）拒收；重复项自动去重；路径不存在或 commit/receipt 非法拒收。
- **回执体积硬上限**：单条回执落盘 JSON（indent=2）≤4096 字节，`crew msg write` 超限拒收（rc=1，不静默截断，schema 不变）；投递审计字段也不得把回执推过上限。回执只写「结论 + 指针」：summary 写结论/下一步；长文、命令原始输出放 `.planning/<task>/evidence/` 等报告文件，evidence 用 `report:<path>` / `commit:<sha>` 指针；回执不传 `changed_files[]`，只写 `commit` + 可选 `worktree`/`branch`；findings/evidence 每项一行。超限提示列出主要字段（含闸门 gate）字节占用与精简方向；存量历史回执不追溯。

### 首报口径（新工位首注入后的第一条回执）
- 首注入后的第一条回执＝首报：只认 `commit`（worker 自行提交）或旧回执非证据路径 `changed_files`，报告类 evidence 不在首报生效（真实首报会把首报文件写进证据目录）；最近回执 blocked/captain 的工位不收停滞催办。
- 首报之后的回执按收紧判据：`status=done` 且带 `commit`（或旧回执非证据路径 `changed_files`）；报告类 kind（review/audit/scout/investigation/ops）的 evidence 须落在项目根/工位 cwd 的 `docs/` 或 `.planning/` 内且文件存在（含 `report:` 前缀），穿越越出/常量串/不存在路径不算交付。兼容只覆盖无标记旧派单。
- 任务级首报：dispatch 每次**直投**带 `task` 的提示后，agent-log 记 `action=task-marker`/`focus=task-inject`/`kind=task-dispatch`（无 `task` 的提示不记；flush/`queuedFlush` 重投不记）；guard 以「当前任务最近一次直投任务级标记」与工位首注入的较晚者为窗口起点；有标记时首报候选须归属当前 task（边界匹配）；复用工位（同名重派、不重新 start）的新任务首条回执同样按首报排除。
- 同一任务内重复投递的首报不计交付，识别口径是内容关联：仅当与窗口首报同 task、同 summary、同 evidence 且双方都无 commit/非证据路径 changed_files 时才排除；report-kind 完工回执（无 commit、仅带有效 evidence）即使 `summary` 含「首报」也优先按交付。已知边界＝重复投递若 summary/evidence 与首报不一致仍按交付计；同一任务每次直投带 task 刷新窗口；对修复前落盘/外部合成的「与 `queuedFlush` 投递同刻（≤2s、同 task）」标记按重投跳过；无任务级标记的旧派单保持上一条证据优先口径。

## 状态语义与判定表摘要
- `done`：完成；`blocked`：卡住，必须带 `missing[]`；`captain`：⏸ 待 Captain 决策。
- `done + kind=work` 必须带 ref；`done` 必须带 `completion`；`completion=partial` 必须带 `remaining[]`；`done` 不允许 `completion=none`；`blocked + completion=complete` 矛盾，按错误回执处理；非 work 类型可豁免 ref。
- 完成证据必须可验：`commit:` / `receipt:` / `report:` / `changelog:` 或项目根相对路径。
- 收口核收回执含 defer 交付时，helm 按两类判定，**不适用项写 `N/A` 并在核收记录留痕**：①**新登记单**——查「已登记」（Backlog `[待验]` 行）与「已声明」（本单工单 `## 验收断言` 内待验断言项；旧工单无此项写 `N/A`）；②**勾销前序单**——才查「已勾销」（前序 `[待验]` 行末列终态）。缺适用项按 blocked 打回，不进入 done 核收；无前序项的新单不因「已勾销」缺失被阻断。

## R3 去重
- 同一 `receipt_id` 只处理一次。

## R4 触发器不是状态
- 回执只触发收口与审计；任务状态只认 plan，冲突时以 plan 为准并触发核对。

## F6 运行证据与复跑入口
- 结论只认真实运行证据：测试、复现、真实数据回放、可执行命令输出；diff、接口 200、自述完成只作旁证。
- 回执写一行结果（命令 → 通过/失败），失败附输出摘要；不可复跑场景（真实数据、UI、人工确认、发布快照、blocked 复现）保留一个入口。
- 规则/模板/提示词文本改动以 grep/lint/schema 测试为主证据，安装后 1 个 smoke feature 为辅证。证据层级与顶层验证口径见 [verification-redlines.md](verification-redlines.md)（VR1/VR5），本文不重复层级判定。
- **切片长度检查**：代码切片回执的 `evidence[]` 必须含一条函数长度（单函数 >80 行）检查结果——在技能根（agent-crew）下执行 `python3 tests/test_s12f_function_lengths.py` → 通过/失败（或等价 lint）；缺失视为证据不全，不得报 `done`。
- 工单要求证据文件时，头部按 `templates/evidence-template.md`（任务/根因/改动/验证/风险/未竟项），原始输出作附录；可复跑场景不强制落文件。

## 写入纪律（O1–O3、P1–P3）
- **O1 声明先于写入**：写前用 `crew ticket claim --owner <工位> <仓库相对路径...>` 声明占用；未声明不得写入。覆盖检测按「改动路径 vs 占用键」比对，`.planning/**` 与派生看板等编排自写路径不计入；「占用表非空」不等于已声明。
- **O2 冲突即停**：目标已被占用时立即停止相关写入，回执 `blocked` 并列出冲突项；不抢占、不协商共写。
- **O3 释放与回收**：切片结束（完成/中止/失败）立即 `release`；失联占用由派单方核验后回收，不得静默覆盖。
- **P1 单写者**：同一文件/资产同一时刻只有一个写者。plan 由 owner 写，非 owner 只发回执；单流单 worker 时 worker 即 owner。
- **P2 锁**：占用变更、回执入库、状态迁移等互斥动作串行执行；锁只保护临界区，不跨长任务持有。
- **P3 原子写**：回执、占用、注册表、事件日志等共享状态文件原子替换写入；读者不得看到半份内容。
- **提交显式路径**：worker 自行提交：`git add/commit -- <路径>` 或独立 worktree；禁止把他人暂存的改动卷入提交；回执写 commit（+可选 worktree/branch）。
- **报告落盘统一口径**：禁止正文进 Bash 命令文本（heredoc/echo/printf 均算）；qoder 用 `crew write --from-transcript`，claude 走 `crew claude` stdout，opencode/有 Write 角色用 Write，无 Write 且 transcript 不可用才分段兜底；审批等待不自救，检测归 guard 卡死检测。

## worker 交付纪律（D3–D6、S4.3）
- **D3 单写者入界**：工单边界规则写明单写者约束；归属不确定先取占用再开工。
- **D4 最小改动**：只做验收断言要求的事；不顺手重构、不校正范围外问题、不新增未要求功能。
- **D5 扩围先 AMEND**：扩围先提交 AMEND（原因/文件/风险）并获确认，禁止静默扩围。
- **D6 发现清单**：范围外问题只报不修；`findings[]` 必须写，无发现写「无」。
- **不弹框、走 blocked**：非总舵角色禁用交互式选择框、提问工具与「请确认后继续」式等待；需要人工决策、授权或权限时立即停止当前动作，以 `blocked` 回执（`missing[]` 写清事实/授权/数据/环境）上报总舵——blocked 回执是唯一上报通道。
- **S4.3 不假完成**：`status=done` 必须带可复验 `evidence[]`；工作/交付类回执须带 worker 自行提交的 `commit`（可选 `worktree`/`branch`），不再以 `changed_files[]` 作判据；旧回执无 `commit` 时兼容读 `changed_files[]`；缺证据不得报完成。
- **自行提交**：每个工单完成后由 worker 在对应仓/worktree 内自行 commit（显式路径 `git add/commit -- <路径>`，遵循仓库提交约定/独立 worktree，禁卷他人暂存改动）；回执只传 `commit`（+ 可选 `worktree`/`branch`），不传 `changed_files[]`；总舵/大副核收 commit 与边界，不再代收文件清单。
- **worktree 切片**：开工前跑 `crew worktree-watch --whereami --expect-path <树> --expect-branch <分支>`；只写工单指定路径；不写 `.planning/**`；回执在任意树内执行都落 common-dir。
- **红线优先（硬）**：工单要求与 `references/` 红线或项目数据安全冲突时，**红线优先**：停止执行，按 `blocked` 回执引用条款与冲突事实，不得照单执行。
- **首报后执行已收工单**：首报后必须执行已收工单；工单要素已明确则直接实施，不等待二次确认；不明确时立即 blocked 回执上报，不原地提问/等待（红线/不可逆/范围变更按 D5 AMEND）。
- **无人值守 shell（硬）**：无人值守禁用 shell `rm`/`mv` 删除/覆盖（会卡人工确认）；改走 Python：`os.remove` 删文件、`shutil.rmtree` 删目录、`os.rename` 同盘移动、`shutil.move` 跨盘移动。
- **红线与凭据**：项目红线已在 AGENTS 注入，禁止再读；冲突按红线优先；凭据/会话文件只放 `.scratch/`（0600）或平台 env，涉凭据上抛 Captain。

## 收口（F4、W4）
- **F4 工位处置**：每段收口回执必须写「工位处置建议：关 / 留至 HH:MM（由总舵/大副执行，worker 不自行关闭）」；不填视为未收口。
- **W4 回收窗**：one-shot 工位收口只写「工位处置建议：关/留至 HH:MM」，由 helm/firstmate 执行关闭；worker 不自行关闭。builder 仅在「同资产下一件」时保留，窗口 2 小时，标签标「·保留至 HH:MM」；blocked 工位不适用保留窗，按 R6 当轮处置。

## R5 反馈分诊
- **编排问题上报路径（全员，硬）**：工作中发现自身任务之外的流程/编排问题（派单不合理、角色规则不合理、重复派发、多读无意义文档等），立即 `crew msg write --kind ops` 报总舵（或 blocked 回执），只报不修、不沉默；总舵汇总后按 P0/P1 分诊（重复/低效派单=P0），重要项报 Captain。
- 发现先分四路，不混用：①阻断级走回执 `blocked` + 即时推送；②repo 犯错记该流 plan `## Errors Encountered`（回执 findings 带出）；③跨项目认知由总舵/大副当场 inone 推送，船员只报不推、不写 auto-memory；④仅编排/流程/提示词问题进 feedback 信箱并预填「预判去向」。
- **当轮转 T**：④流程问题登记后用 `crew bug add --title … --evidence … --priority P1` 一次写 feedback 表与 portfolio Backlog（校验 ID/字段、原子写），不手改两张表（流程缺陷/反馈走本入口；交付待验断言由 helm 在 Backlog 登记 `[待验]` 行，见 plan-discipline.md §1）；超过 7 天仍「待复盘」且无去向的由 guard 记 warn。
- **重复/无意义/低收益派单=P0 级 bug**：判据见 `plan-discipline.md` §1「派单前红线」；此类流程缺陷按 P0 走 `crew bug add --priority P0` 立项。
- **流程问题按 bug 闭环（硬）**：流程问题一律按 bug 处理：定性 → 根因 → 修复 → 验证 → 关闭，不得写「下次注意 / 待排期」了事，也不得只登记 feedback 不改；只登记不修复视为未处置。**总舵自身判断错误**（误报、错判、错误立项）同样按 bug，需定性根因与回归样本，不因「出发点是好的」豁免。
- **先归因再定去向**：同源合并、异源拆分、重排或关闭四选一；四条去向都要在 feedback 行「预判去向」或 plan Decisions 留痕（合并写「并入 <ID>」、拆分写子单、重排写新顺序、关闭写原因），不机械一条一单。
- **举一反三（硬）**：任何修法必须扫描同类（跨角色 / runtime / 入口 / 检查项），列同类清单并一并修；仅改被点名处按未完成处理。
- 立项动作：`crew bug add --title … --evidence … --priority …`（feedback + Backlog 原子写，校验 ID/字段）；当轮完成，不顺延。格式、复盘与去向纪律按 `plan-discipline.md` §5.3；待复盘未清零且无去向视为复盘未完成。

## R6 blocked 回执处置闭环
- blocked 回执由 owner（总舵/副舵）当轮处置：re-task / close / escalate，并在回执或原工位留痕；超窗未处置即关闭工位或升级 Captain。
- 只改 plan、不回写原工位的视为未处置；处置动作是语义，不是回执 `status`。
- 回写映射：re-task → `status=done` + summary「已转出：<新工单/工位>」；close → `status=done` + summary「已闭环：<原因>」；escalate → `status=captain` + summary「待 Captain：<决策项>」。
- 等人工权限/确认的标 Captain 项并释放工位，不空挂。

## 回执与证据落点（唯一正文）
- **回执 inbox**：`<git-common-dir>/crew/inbox/<receipt_id>.json`；`crew_cli.core.paths` 解析 common-dir，linked worktree 共享主仓，不需要合并带回；原子落盘先于推送（R1/P3）。
- **计划级/不可复跑证据**：主仓 `.planning/<task>/evidence/<YYYYMMDD>-<slug>.md`；**可复跑证据**优先回执指针 `commit:<sha>` + 一行命令结果，不强制落文件。
- **worktree 代码切片**：证据随分支放 `docs/evidence/<task>/<YYYYMMDD>-<slug>.md`（worktree 差异见 [parallel-worktree.md](parallel-worktree.md) §5.6.4）。
- **plan 与证据路径**：plan 固定 `.planning/<task>/task_plan.md`；证据指针写项目根相对路径，禁止绝对路径；跨树只允许主仓 `.planning` 或分支内 `docs/evidence`。命名 `<YYYYMMDD>-<task>-<slug>.md`；一文件一主题；同日多份加 `-2`/`-3`，不覆盖。
- **脱敏与数据安全**：证据不得含凭据/会话 cookie/令牌/客户敏感数据；按 X2/VR4 脱敏或哈希；原始数据只读必要列/行；不确定即停并标「待 Captain」。
- **角色与工单**：角色文档只写「按 `receipts.md`『回执与证据落点』节」一句；工单「证据落点」只写一行指针，不各自复述目录/命名/脱敏规则。

## 与闸门的契约
- 本文字段表是人工契约，`crew_cli.receipts.gate` 是执行真源；一致性由 `crew skill-lint` 字段检查守护。
- 默认 `mode=enforce`：按判定表在写前打回，错误信息带可执行修复；`mode=warn` 只记录不阻断；`protocolStart` 之前的 legacy 存量只读，不追溯拒收。
