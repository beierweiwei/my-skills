# 剧本：babysit（收尾监护）
> 技能层通用剧本；项目同名剧本放 `.planning/playbooks/babysit.md` 覆盖。解析契约见 `README.md`。
## 适用与退出条件
- 适用：一条流已派活并在跑，需要持续盯到全部切片收口；Captain 说「盯着这条流」「收尾到能验收」。
- 退出：前沿切片全部收口且看板与 plan 一致；到达只能 Captain 处理的授权事项；或触红线。
## Phases
### Phase 1: 声明模式与基线
- owner: firstmate
- [ ] 声明模式（盯到底 / guard 叫醒巡检 / 只处理回执 / 单次状态检查）；唤醒与检查点按 `autonomous-run.md` Phase 2（不挂 `Monitor`/后台监听）
- [ ] 用 `crew plan status --brief` 与 `crew workers --active` 定当前前沿（禁翻 progress/看板）；剧本与来源层记流 plan Decisions
- **Status:** pending
### Phase 2: 只处理当前前沿
- owner: firstmate
- [ ] 只推进第一个未收口切片，后面只读不回写；上游未定停下汇报，不越序硬推
- **Status:** pending
### Phase 3: 逐个清阻塞
- owner: firstmate
- [ ] 按序处理：工位/权限阻塞 → 回执缺失 → 越界或占用冲突；同类合并成一次派活
- [ ] 修复派回同一船员与工位；每次修复后重核回执与证据，不连发多轮
- **Status:** pending
### Phase 4: 去抖与升级判断
- owner: firstmate
- [ ] 失败先归类：环境/依赖重试一次；相同失败第二次按真问题处理；同一阻塞连续两轮未动按三段式升级
- [ ] 收到 guard 任务进度巡检（每小时，逾期优先）时按编号/流/阶段核现状，转述 Captain 等其决定延期/关闭；延期走 `crew ops plan extend`（新 ETA+原因+延期记录），不要手改 plan
- **Status:** pending
### Phase 5: 停在人工线并收口
- owner: firstmate
- [ ] 到达推送等 Captain 作业点即停（汇报现状与待 Captain 的一个动作）；每段收口核 F1 三件与证据，更新 plan 与看板
- **Status:** pending
## 跳过规则
- 可跳过：单次状态检查模式下的迭代阶段（原因写「仅做状态检查」）；不可跳过：回执核验、红线检查。
