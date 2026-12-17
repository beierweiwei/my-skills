# 剧本：investigation（只读调研）
> 技能层通用剧本；项目同名剧本放 `.planning/playbooks/investigation.md` 覆盖。解析契约见 `README.md`。
## 适用与退出条件
- 适用：回答「是什么/为什么/怎么做」、对比方案或定位事实，产出结论而非代码改动。
- 退出：结论卡交付并带来源；需要改代码时另开实施流并重新选剧本。
## Phases
### Phase 1: 圈定问题与边界
- owner: firstmate
- [ ] 写清问题、期望输出（解释/推荐/多方案对比）与只读边界；明确判定标准与不确定项
- **Status:** pending
### Phase 2: 派只读调研
- owner: firstmate
- [ ] 给 Scout 或调研船员开工单：问题、来源要求、输出格式；只读不写代码；一个调研一个工位，量大分片并行、主线程汇总
- **Status:** pending
### Phase 3: 交叉验证结论
- owner: scout
- [ ] 每条关键结论附来源与证据路径，事实与推断分开；对反例与失败路径交叉检查，结论不唯一给条件与取舍
- **Status:** pending
### Phase 4: 输出结论卡
- owner: scout
- [ ] 结构：结论 → 依据（来源/证据）→ 前提与限制 → 风险与未知 → 下一步建议；数字能解释口径来源（F10）
- **Status:** pending
### Phase 5: 路由后续
- owner: firstmate
- [ ] 采纳后需改码的另开实施流并重选剧本；结论与来源记 plan Decisions，报告落文件路径
- **Status:** pending
## 跳过规则
- 可跳过：多源交叉中的重复来源（原因写「单一权威来源已足够」）；不可跳过：来源标注、结论边界。
