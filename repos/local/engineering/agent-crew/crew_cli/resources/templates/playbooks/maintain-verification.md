# 剧本：maintain-verification（验证技能维护循环）
> 技能层通用剧本；项目同名剧本放 `.planning/playbooks/maintain-verification.md` 覆盖。解析契约见 `README.md`。改编自 pstack `maintain-verification-skill`（MIT），经济档默认串行；不新增规则、不复制红线。
## 适用与退出条件
- 适用：项目已有验证技能（Launch/Doctor/Drive/Evidence/Cleanup/Helpers + feature map），发布后审计或周期兜底，防 feature map 随产品代码漂移；不适用先按 create-verification-skill 生成并跑通一个 feature（未装则 ⏸ 上抛 Captain）。
- 触发：发布执行完成（最终收口回执前）当轮启动，最迟下个工作会话；每周复盘兜底；outcome 写入回执。
- 退出：Outcome 为 clean/changed/blocked 之一；运行记录（covered/unreachable/drift/outcome）已落盘且未提交；changed 已落本地 commit 或说明不交付原因；blocked 写明卡点、已覆盖与未到达 feature。
## 角色分工与硬边界
- firstmate 选板/派工/收尾与写 outcome（不修 map/harness、不 commit）；scout 做 Phase 2 只读；builder 做 Phase 1/3/4/5/6 落盘、驱动与 commit；runner 可替代 Phase 4 驱动。
- **clean**（全覆盖、无修正，不建分支不提交）/ **changed**（一次交付＝一份经证明的修正，落一次本地 commit，不 push）/ **blocked**（覆盖未跑完或修正无法安全交付）。
- Edit scope：只改验证技能自身目录（SKILL.md、features/、自有 harness），绝不改产品代码；product regression 只报不修（D6）交产品流。
- 经济档：source wave 默认串行逐个只读通读，每个 feature 必须有结论；并行由副舵按预算增派只读子代理；live pass 始终由 Phase 4 owner 独占驱动。
- 运行记录落 `.scratch/maintain-verification-<日期>/`（不提交）：covered/unreachable/drift/outcome；留档用 `crew evidence --out <file> -- <命令>`，落盘通道见 `references/receipts.md`「回执与证据落点」。
## Phases
### Phase 1: 定位与索引卫生
- owner: builder
- [ ] 定位项目级验证技能目录（带 Launch/Drive 与 feature map）；用户级安装不是目标；多候选先上报，无则转 create-verification-skill 或 ⏸ 上抛 Captain
- [ ] index hygiene：读 feature map README 并 glob 同级文件，修缺失/多余/重复/死链条目
- **Status:** pending
### Phase 2: source wave（来源通读）
- owner: scout
- [ ] 每 feature 产只读结论：摘要 / 源码入口 / 可能漂移（带引用或写「无」）/ 一条 live 验证配方；只读不驱动、不改文件
- **Status:** pending
### Phase 3: reconcile（对账）
- owner: builder
- [ ] 每个 feature 有结论后才进 Phase 4；保留四 H2：`Sub-features` / `How to get to it (user POV)` / `Driving it with <harness>` / `Gotchas`
- [ ] 合并重叠配方；抽查引用漂移；扫近期改动找 map 漏掉的用户可见面（须有源码路径）
- **Status:** pending
### Phase 4: live pass（真实驱动）
- owner: builder
- [ ] 每个 feature 至少真实驱动一次（长驻实例串行或短命 CLI 每次新会话）；首次驱动前与失败后都跑 Doctor，不通过不驱动
- [ ] 已落盘件清理后仍在；驱动残留必清理（共享实例清残留不清实例）；失败先清理再重试一次，仍失败判 blocked
- [ ] 无法到达记 `verified-unreachable`（前置 + 尝试路径）；map 漏写前置即 drift；harness 修正在交付前重新驱动，teardown 放最后
- **Status:** pending
### Phase 5: triage（归类）
- owner: builder
- [ ] doc drift → 修 map；harness gap → 修 harness 并写进技能正文；product gap → 记给产品流，不夹带
- **Status:** pending
### Phase 6: ship or stop（交付或收口）
- owner: builder
- [ ] changed 落本地 commit（不 push）并交付前重读改动文件；clean/blocked 不建分支不提交
- [ ] 回执写明 outcome、covered/unreachable/drift、运行记录路径与交付 commit
- **Status:** pending
## 跳过规则
- 可跳过：Phase 2 并行子代理增派；不可跳过：Phase 1 定位与索引卫生、Phase 2 source wave、Phase 4 live pass、Phase 6 outcome 与运行记录。
