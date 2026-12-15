# 剧本：role-context-slimming（角色覆盖层与启动上下文瘦身）

> 技能层通用剧本；项目同名剧本放 `.planning/playbooks/` 覆盖本文件。规则正文见 `references/orchestration-core.md` §0「角色体积预算（T182）」与 F11。

## 适用与退出条件

- 适用：项目启动 ctx 过大（角色组合产物 >10KB，helm/firstmate 另留 100B 余量即 >10140B；CONTEXT >3KB、独立编排文件 >6KB、BOOT >4KB），需要把规则正文移回技能源/项目 docs，只留动作、判据与指针。
- 不适用：技能源模板本体（`templates/agents/**`）的瘦身（走技能维护流）；单条路径/措辞修正。
- 退出：覆盖层只留项目增量；doctor `role.overlay_budget`/`context.baseline` 不再 warn；交接读量回到预算内。

## Phases

### Phase 1: 量化与只读边界
- owner: scout
- [ ] 记录基线：`wc -c` 角色覆层、组合产物、CONTEXT、独立编排文件 docs/crew/AGENTS-orchestration.md；`python3 scripts/plan-status.py --digest --boot | wc -c`
- [ ] 拆分账本：基类（模板 + `_shared`）/ 项目覆盖层 / 配置注入 各占字节，合计与组合产物对账
- **Status:** pending

### Phase 2: 分诊 keep / move / delete
- owner: scout
- [ ] 覆盖层与技能 `references/**` 逐句比对：规则正文标 move（留指针），项目红线/客户口径/技能兜不住的规则标 keep
- [ ] 过期路径用 `test -e` / `grep` 校验；重复句按 doctor `docs.duplicate`/`role.overlay_budget` 输出复核
- [ ] 输出逐条清单：原文、去向（技能 references / `docs/crew/project-ext/role-ext.md` / 项目 docs）、预计节省
- **Status:** pending

### Phase 3: 迁移方案确认
- owner: firstmate
- [ ] 覆盖层只保留增量（helm/firstmate ≤1.5KB，其他 ≤1KB）；基类缺的规则先补技能源或 role-ext，再从覆盖层删
- [ ] CONTEXT 只留术语与入口指针（≤3KB）；独立编排文件由模板渲染（≤6KB），AGENTS.md 只留引用行
- [ ] 方案与影响面（谁在读、反向引用）交确认；未授权不动项目文件
- **Status:** pending

### Phase 4: 实施
- owner: builder
- [ ] 按方案迁移，单写者按 `receipts.md` 占用/释放纪律执行；只改工单范围
- [ ] 覆盖层/ CONTEXT 改动后重跑 `python3 scripts/init.py --refresh-block --confirm`（仅独立编排文件）
- **Status:** pending

### Phase 5: 验证与证据
- owner: builder
- [ ] `python3 scripts/doctor.py --only role.overlay_budget`、`--only context.baseline` 均 pass（无 warn 触发项）
- [ ] 复算前后字节表与 `--digest --boot` 首屏字节；BOOT ≤4KB、组合 ≤10KB（helm/firstmate ≤10140B）、CONTEXT ≤3KB、独立编排文件 ≤6KB
- [ ] 证据落盘：命令 → 通过/失败 + 前后体积表
- **Status:** pending

### Phase 6: 交付
- owner: firstmate
- [ ] 交付前后体积表、迁移清单、未决项；把结论记入流 plan `## Decisions Made`
- **Status:** pending

## 跳过规则

- 可跳过：Phase 4 无项目文件改动时跳过；不可跳过：基线量化、分诊清单、验证复算与证据。
