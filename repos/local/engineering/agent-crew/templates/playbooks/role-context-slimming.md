# 剧本：role-context-slimming（角色覆盖层与启动上下文瘦身）
> 技能层通用剧本；项目同名剧本放 `.planning/playbooks/` 覆盖。规则正文见 `references/orchestration-core.md` §0「角色体积预算」与 F11。
## 适用与退出条件
- 适用：项目启动 ctx 过大（组合产物超预算、CONTEXT/独立编排文件/BOOT 超预算），把规则正文移回技能源/项目 docs，只留动作、判据与指针；不适用技能源模板本体瘦身与单条修正。
- 退出：覆盖层只留项目增量；doctor `role.overlay_budget`/`context.baseline` 不再 warn；交接读量回预算内。
## Phases
### Phase 1: 量化与只读边界
- owner: scout
- [ ] 记录基线：`wc -c` 角色覆层、组合产物、CONTEXT、独立编排文件；`crew plan status --digest --boot | wc -c`；账本对账（基类/覆盖层/配置注入 = 组合产物）
- **Status:** pending
### Phase 2: 分诊 keep / move / delete
- owner: scout
- [ ] 与技能 `references/**` 逐句比对：规则正文标 move（留指针），项目红线/客户口径/技能兜不住的标 keep；过期路径 `test -e`/`grep` 校验
- [ ] 输出逐条清单：原文、去向（技能 references / `role-ext.md` / 项目 docs）、预计节省
- **Status:** pending
### Phase 3: 迁移方案确认
- owner: firstmate
- [ ] 覆盖层只留增量（helm/firstmate ≤1.5KB，其他 ≤1KB）；基类缺的先补技能源或 role-ext；CONTEXT 只留术语与入口指针；AGENTS.md 只留引用行
- [ ] 方案与影响面交确认；未授权不动项目文件
- **Status:** pending
### Phase 4: 实施
- owner: builder
- [ ] 按方案迁移，单写者按 `receipts.md` 占用/释放；只改工单范围；覆盖层/CONTEXT 改动后重跑 `crew init --refresh-block --confirm`
- **Status:** pending
### Phase 5: 验证与证据
- owner: builder
- [ ] `crew doctor --only role.overlay_budget`、`--only context.baseline` 均 pass；复算前后字节表与 `--digest --boot` 首屏字节；证据落盘命令与体积表
- **Status:** pending
### Phase 6: 交付
- owner: firstmate
- [ ] 交付体积表、迁移清单、未决项；结论记流 plan `## Decisions Made`
- **Status:** pending
## 跳过规则
- 可跳过：Phase 4 无项目文件改动时跳过；不可跳过：基线量化、分诊清单、验证复算与证据。
