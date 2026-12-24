# 回执与写入纪律（全员适用）

> 读者：worker 按 5 步流程执行、按 5 条规则交付；总舵/大副用规则 4–5 核收与处置。唯一正文：回执（R1–R6）、写入（D3–D6、O1–O3、P1–P3）、收口（W4、F4）、证据（F6）、不假完成（S4.3）与落点。编号见 [crew-rules.md](crew-rules.md)；收口/状态机见 [orchestration-core.md](orchestration-core.md)；验收见 [crew-acceptance.md](crew-acceptance.md)。

## 流程（5 步）
1. **认领占用**：写前 `crew ticket claim --owner <工位> <仓库相对路径...>` 声明占用，未声明不得写入（`.planning/**` 与派生看板不计入）；目标已被占用立即停止写入，回执 `blocked` 并列冲突项；切片结束（完成/中止/失败）立即 `release`。
2. **执行**：工单要素已明确则直接实施，不等待二次确认；不明确时立即 blocked 回执上报，不原地提问/等待；首报只回「已收工单/无」；不弹框与 blocked 回执唯一上报通道见 [orchestration-core.md](orchestration-core.md)「自主推进（never-block-on-the-human）」。
3. **提交与落盘**：显式路径 commit（`git add/commit -- <路径>` 或独立 worktree），禁止卷入他人暂存；只写工单指定路径、不写 `.planning/**`；证据落点：计划级/不可复跑证据主仓 `.planning/<task>/evidence/<YYYYMMDD>-<slug>.md`，可复跑证据优先回执指针 `commit:<sha>` + 一行命令结果、不强制落文件；worktree 代码切片放 `docs/evidence/<task>/<YYYYMMDD>-<slug>.md`；证据指针写项目根相对路径、禁绝对路径，跨树只允许主仓 `.planning` 或分支内 `docs/evidence`；命名 `<YYYYMMDD>-<task>-<slug>.md`，同日多份加 `-2`/`-3`。
4. **写回执**：回执走 `crew msg write`，占用走 `crew ticket claim/release`；禁止直写；按规则 2 的 R2 表一次写全，体积 ≤4096 字节（超限拒收 rc=1），只写结论+指针，长文/原始输出落报告文件并用 `report:<path>`/`commit:<sha>` 指针；未指定 `--to` 时收件方默认记为 `helm`（供 guard 未读回执叫醒，不触发推送；显式 `--to` 才推送）；首报口径：首注入后的第一条回执＝首报（只回「已收工单/无」），不算交付，复用工位同按首报，报告类 kind 完工回执除外。
5. **收口上报**：编排/流程问题立即 `crew msg write --kind ops` 报总舵（或 blocked 回执），只报不修；总舵按 P0/P1 汇总，重要项报 Captain。

### 首报口径
- 首注入后的第一条回执＝首报（只回「已收工单/无」），不算交付；复用工位同按首报，报告类 kind 完工回执除外；最近回执 blocked/captain 的工位不收停滞催办。
- 首报之后按收紧判据：`status=done` 且带 `commit`（或旧回执非证据路径 `changed_files`）；报告类 kind（review/audit/scout/investigation/ops）的 evidence 须落项目根/工位 cwd 的 `docs/` 或 `.planning/` 内且文件存在（含 `report:` 前缀），越界/常量串/不存在路径不算交付。
- 任务级首报：dispatch 直投带 `task` 的提示记 `action=task-marker`/`focus=task-inject`/`kind=task-dispatch`；guard 以当前任务最近直投标记与工位首注入的较晚者为窗口起点，有标记时首报候选须归属当前 task。

### worker 启动期读取预算
- **派单字段口径（执行/复核类）**：工单 `## 边界` 写 `读取预算：≤N 个文件；≤N 次工具调用；开工前 ctx≤40%，达 60% 停手`（三项必填：文件数、命令数、开工前 ctx 阈值）；preflight 校验该行，缺项默认 warn、`preflight.taskScope.mode=enforce` 拒派。
- **worker 开工纪律**：以工单为入口（项目规则与角色定义已注入，禁重复整读）；首报只回「已收工单/无」，不查 inbox/工位列表；shell 输出限行，长输出落 `.scratch/` 只回指针；单文件 >20KB 禁整读，先 `grep -n`/`git show`/Read offset+limit 定向取段；开工前工具调用 ≤15；ctx ≥40% 先 compact 并报进度，≥60% 停手回 partial/blocked。
- **派单 prompt 块**：默认不追加；`crew dispatch prompt/start --with-read-budget` 显式追加 ≤300B `【读取预算】` 块；`--no-read-budget` 兼容保留（现为默认）；`dispatch.readBudget` 旧配置已失效。

## 规则（5 条）

### P1 单写者与写入边界（规则 1｜O1–O3、P1–P3）
- 同一文件/资产同一时刻只有一个写者；plan 由 owner 写，非 owner 只发回执；单流单 worker 时 worker 即 owner；**O3 释放与回收**：切片结束立即 `release`，不得静默覆盖他人占用；O1 声明先于写入（见流程 1）；O2 冲突即停；P2 锁/ P3 原子写由脚本保证。

### worker 交付纪律
- **D3 单写者入界**：工单边界写明单写者约束；归属不确定先取占用再开工。
- **D4 最小改动**：只做验收断言要求的事；不顺手重构、不校正范围外问题、不新增未要求功能。
- **D5 扩围先 AMEND**：扩围先提交 AMEND（原因/文件/风险）并获确认，禁止静默扩围。
- **D6 发现清单**：范围外问题只报不修；`findings[]` 必须写，无发现写「无」；范围外发现/待分诊项用结构化 `--out-of-scope` / `--needs-triage` 上报（旧回执自然语言关键词仍兼容识别）。

### R2 回执字段（一次性写全｜规则 2）
| 类别 | 字段 |
|---|---|
| 身份与时间 | `receipt_id`、`from`、`runtime`、`task`、`ts` |
| 状态 | `status`（`done\|blocked\|captain`） |
| 改动与证据 | `commit`（worker 自行提交，必填定位）、`evidence[]`；可选 `worktree`、`branch` |
| 工位与内容 | `work_slot`、`findings[]`、`summary`；blocked 必填 `missing[]` |
| 待分诊 | `out_of_scope[]`、`needs_triage[]`（可选，`crew msg write --out-of-scope <TEXT>` / `--needs-triage <TEXT>` 可重复；仅非空写入，受 4096B 上限；旧回执无字段兼容；总舵收口当轮分诊） |
| 闸门/派生 | `task_refs`（`backlog:<ID>` / `plan:<path>#<Phase>[#<item>]` / `cross:<项目>:<ID>`）、`completion`（`complete\|partial\|none`）、`remaining[]`、`kind`（`work\|investigation\|ops\|design\|review\|scout\|audit`，默认 work）、`review_commit`（kind=review 必填，评审对象 commit）、`decisions_needed[]`、`phase`、`to`、`handoff_read_bytes`、`gate`（只观测） |

- **改动/证据类型**：`change_type`/`evidence_type`/`evidence_level` 取值与中文映射见 `crew msg write --help`；`kind=work` 必填，脚本校验。
- **待验断言（仅交付类回执）**：`kind=work` 且交付含 defer 时 `summary` 固定写 `待验断言：无` 或 `待验断言：backlog:<ID>[；backlog:<ID>]`（不写进 `task_refs`）。
- **证据指针**：`evidence[]` 由 `crew msg write` 校验，非法/空值/公式化拒收。
- **返工闭环**：返工/修复/升级类 `findings[]` 首条写「根因：成立」或「根因：修正为…」形成闭环；一次性写全，已发回执不改写，发现错误另发更正并说明作废。
- **待分诊识别**：结构化 `out_of_scope[]`/`needs_triage[]` 优先，旧回执/自然语言 `findings[]`/`remaining[]` 中的「范围外发现/只报不修/待分诊/需后续切片/后续补」等关键词兼容识别（`crew msg digest`/`ls`/`read --json`/guard 叫醒摘要高亮；`crew msg compliance` 统计并提示未承接）；总舵/大副收口必须在当轮逐条分诊（正文见 `orchestration-core.md`「发现分诊（收口硬项）」），不得静置到 Captain 发现。

### F6 运行证据与复跑入口（规则 3｜S4.3 不假完成）
- 结论只认真实运行证据：测试、复现、真实数据回放、可执行命令输出；diff、接口 200、自述完成只作旁证。
- 回执写一行结果（命令 → 通过/失败），失败附输出摘要；不可复跑场景保留一个入口；规则/模板/提示词文本改动以 grep/lint/schema 测试为主证据；**切片长度检查**：代码切片回执的 `evidence[]` 须含项目约定的函数/文件长度检查结果，缺失视为证据不全；工单要求证据文件时头部按 `templates/evidence-template.md`，原始输出作附录；可复跑场景不强制落文件。
- **S4.3 不假完成**：`status=done` 必须带可复验 `evidence[]`；工作/交付类回执须带自行提交的 `commit`（可选 `worktree`/`branch`）；缺证据不得报完成。**先写回执再结束回合**：完成或遇阻先按 R2 写回执再结束回合，未回执视为未完成；worker 派单默认随附短回执提醒（`--no-require-receipt` 可关），guard 对离开 working 且本任务无工作回执的工位限次补发回执提醒并升级（口径见 `crew guard --help`）。

### 收口（F4、W4）
- **发现分诊（收口硬项）**：总舵/大副核收回执当轮逐条分诊 `findings[]`/`remaining[]` 中范围外发现/待分诊及结构化 `out_of_scope[]`/`needs_triage[]`，处置口径见 `orchestration-core.md`「发现分诊（收口硬项）」；不得静置到 Captain 发现。
- **F4 工位处置**：每段收口回执必须写「工位处置建议：关 / 留至 HH:MM（由总舵/大副执行，worker 不自行关闭）」；不填视为未收口。
- **W4 回收窗**：one-shot 工位收口只写「工位处置建议：关/留至 HH:MM」，由 helm/firstmate 执行关闭；worker 不自行关闭。builder 仅在「同资产下一件」时保留，窗口 2 小时，标签标「·保留至 HH:MM」；blocked 工位不适用保留窗，按 R6 当轮处置。

### R1 文件真源与核收（规则 4｜R3、R4、R6 blocked 处置）
- 回执真源 `<主仓根>/.crew/runtime/inbox/<receipt_id>.json`；linked worktree 共享主仓 inbox，**不需要合并带回**；推送失败不影响回执成立；读取 `crew msg ls --unread`，核收后 `--mark-read`（可一步 `read --mark-read <id>`；已注入用 `ls --mark-read --quiet <id>`）；游标只记读取进度，不改回执状态、不删回执文件；**已读 ≠ 已处置**：处置以回执 `status` + plan 为准；推送硬门：目标 `working`/`blocked`/`awaiting_approval` 或有未闭合审批只写收件方 inbox，`--via herdr` 同样不得绕过硬门。
- **R3 去重**：同一 `receipt_id` 只处理一次；**R4 触发器不是状态**：回执只触发收口与审计，任务状态只认 plan，冲突时以 plan 为准并触发核对。
- **R6 blocked 回执处置闭环**：blocked 回执由 owner 当轮处置：re-task / close / escalate，回执或原工位留痕；只改 plan 不回写原工位视为未处置；处置动作是语义，不是回执 `status`；回写映射：re-task → `status=done` + summary「已转出：<新工单/工位>」；close → `status=done` + summary「已闭环：<原因>」；escalate → `status=captain` + summary「待 Captain：<决策项>」；等人工权限/确认的标 Captain 项并释放工位，不空挂。

### R5 反馈分诊（规则 5）
- **编排问题上报路径（全员，硬）**：发现流程/编排问题立即 `crew msg write --kind ops` 报总舵（或 blocked 回执），只报不修；总舵按 P0/P1 汇总，重要项报 Captain；四路分诊：阻断级走 `blocked`+即时推送、repo 犯错记 `## Errors Encountered`、跨项目认知 inone 推送、流程问题进 feedback 信箱并预填「预判去向」（表结构见 `templates/project/portfolio-feedback.md`）；流程问题按 bug 闭环，不得「下次注意」，同源合并/异源拆分/重排/关闭先归因，举一反三，**总舵自身判断错误**同按 bug，待复盘未清零且无去向视为复盘未完成；重复/无意义/低收益派单=P0，走 `crew bug add --priority P0`（判据见 `orchestration-core.md` D9–D10）。

## 回执与证据落点
- **回执 inbox**：`<主仓根>/.crew/runtime/inbox/<receipt_id>.json`；`crew_cli.core.paths` 解析 common-dir，linked worktree 共享主仓、不需要合并带回；原子落盘先于推送（R1/P3）。
- **计划级/不可复跑证据**：主仓 `.planning/<task>/evidence/<YYYYMMDD>-<slug>.md`；**可复跑证据**优先回执指针 `commit:<sha>` + 一行命令结果，不强制落文件。
- **worktree 代码切片**：证据随分支放 `docs/evidence/<task>/<YYYYMMDD>-<slug>.md`（worktree 差异见 [parallel-worktree.md](parallel-worktree.md)）。
- **命名与路径**：一文件一主题；同日多份加 `-2`/`-3`，不覆盖；证据指针写项目根相对路径，禁绝对路径，跨树只允许主仓 `.planning` 或分支内 `docs/evidence`。
- **脱敏与数据安全**：证据不得含凭据/会话 cookie/令牌/客户敏感数据；按 VR4 脱敏或哈希；原始数据只读必要列/行；不确定即停并标「待 Captain」。
- **角色与工单**：角色文档只写「按 `receipts.md`『回执与证据落点』节」一句；工单「证据落点」只写一行指针，不各自复述目录/命名/脱敏规则。
