# 工单：<一句话目标>（批次：<batch:日期-主题｜不适用>）｜用途：派单｜何时读：派单前｜体量：≤2KB｜章节：目标/现状/边界/验收/证据/回执/并行｜下一跳：orchestration-core.md
## 目标
<完成后达成的业务状态>
## 现状
<路径/线索；根因由 builder 定位并落盘，未知写「待 builder 定位」，未找到不得改代码>；执行类：当前状态是否已实现、开关或配置是否生效（自查命令→回读值）；不依赖开关写「不适用+理由」；未生效不得开跑。任务查询：`crew ops task show <id> --file`（列 active 用 `crew ops task running|open|ready`）。
## 边界
真源指针：<references/... 或项目 AGENTS｜不适用+理由>；禁写实现方式，反例 ic_auth。任务类型：<决策/分析/执行/复核>；事项类别：<cleanup/ops/docs/feature/bugfix/investigation/review>；已查既有流程：<命中|无>；能改：<…>；不能改：<…>。成本上限：<轮次 ≤3/时长/工位数/ctx>；停手：<超限即 blocked>。固定输入：<名单/ID/路径/字段/命令/期望值 + 生效自查：命令→回读值；敏感值用路径>。无人值守禁 shell `rm`/`mv`；用 os.remove/shutil.rmtree/os.rename/shutil.move。推送/删数据须授权。派单自检：五类命中→对抗审查（依据）。
## 验收断言
- <可复现通过条件>；改动类型：<feature 新功能/bugfix/data-migration/other>；证据类型：<unit/integration/e2e>；证据层级：<模拟/单点/全量>；待验断言：无｜backlog:<ID>；不得用推迟措辞。
## 接续/返工单
复用同一工位时只写增量（新结论/评审段指针/验收/提交与证据/边界成本）；不重复已读材料与旧结论摘要；已读材料改写「如需核对再看」，不列必读；仅 compact/换新工位/跨会话才补 ≤5 行必要上下文。
## 证据落点
按 references/receipts.md R2 与角色规范；parallel-worktree.md；固定评审对象 commit；progress 写入只走 `crew ops progress append --flow <流> --entry <单行>`（禁直接读/改 progress.md）。
## 回执
按你的角色回执规范回执（references/receipts.md R2 + 角色文档）；完成后自行 commit，回执只写 commit + 可选 worktree/branch；范围外发现用 `--out-of-scope`、待分诊项用 `--needs-triage` 结构化上报（只报不修，自然语言 findings 兼容；总舵收口当轮分诊）；工单要素已明确则直接实施，不等待二次确认；不明确时立即 blocked 回执上报，不原地提问/等待；复评只做定向检查、不跑全量。
## 并行依赖分析（≤6 行）
- 切片与输入输出：<A 读…写…>；<B 读…写…>；依赖：<A→B｜无>；判定：<parallel/serial/interface-first>；并行上限：<N/parallel.max>；冲突点：<无｜文件/安装根>
