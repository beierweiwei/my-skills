# 剧本：session-pickup（接续前任）
> 技能层通用剧本；项目同名剧本放 `.planning/playbooks/session-pickup.md` 覆盖。解析契约见 `README.md`。
## 适用与退出条件
- 适用：换舵、工位重启、代理交接后接续前任工作；Captain 说「接着某某的活」。
- 退出：接续点明确并完成首报（含 guard 存在核验），后续交回对应剧本或派活 SOP；或确认前任足迹不可用、需重新定界。
## Phases
### Phase 1: 定位前任足迹
- owner: firstmate
- [ ] 读交接快照 `.planning/<flow>/handoff-state.md`；多流先读 `{{portfolio_dir}}/portfolio-state.md`（≤2KB，blocked/captain 优先）再读 ≤2 份快照
- [ ] 仅快照缺 `history` 时跑 1 次 `crew read history <功能/关键词>`；未查不得断言「没有/未开发」；只读指定回执（前 3）与 guard 状态，不整读 plan/进度
- [ ] 快照含活跃工位/任务、近期待处置回执与通知、来源指纹；`crew handoff read --json --strict` 发现漂移自动重生成；补查只用固定短命令 `crew ops handoff status --json`，不扫 inbox/herdr/git
- **Status:** pending
### Phase 2: 重建运行态（首报后增量）
- owner: firstmate
- [ ] 首报前命令 ≤2、只回「已收工单/无」+ `handoff_read_bytes=<n>`，不派新活；首报后直接按快照行动：`pending_receipts` 前 3 逐条处理 → 无 blocked/captain 才派新活
- [ ] 首报后最小读取（硬）：禁全量勘探——禁读技能源码/references/cheatsheet/脚本实现、禁 `crew --help`/子命令 help、禁全量 grep inbox/dispatch-ledger/plan、禁 `git show`/diff 历史、禁重复 cat 快照/handoff.md、禁 `herdr agent list`/`pane list`/`tab list`/`agent read` 全量；补充只用 `crew ops handoff status --json`/`crew ops receipt pending`/`crew plan status --brief`/`grep -n`+Read ≤2KB；首轮新增读取 ≤24KB，超限先按快照行动
- [ ] herdr 仅排障证据：`crew` 查询无法判定且有明确目标时定向只读单 pane（`herdr agent read <pane> --lines N` 小窗）；日常/交接后不读 herdr，状态用快照 + `crew` 命令（`crew ops`/`crew workers --active`/`crew plan status --brief`/`crew msg`/`crew guard patrol`）
- [ ] 以快照与回执为真源重建 Phase/Status、Next Step、在跑工单、占用与分支
- [ ] **必核 guard 存在**：换舵/重建接手跑 `crew doctor --only runtime.guard`——pass 且 detail 带 pid 才算在线；warn/fail 按输出 next 启动 `crew guard` 后再继续
- [ ] 只读必要文件，长材料交子代理归纳
- **Status:** pending
### Phase 3: 对齐已完成与待办
- owner: firstmate
- [ ] 列已完成（含证据指针）与未完成项，已完成不重做；继承的关键结论抽样复核（F6），自述完成不算证据
- **Status:** pending
### Phase 4: 路由后续工作
- owner: firstmate
- [ ] 按剩余任务选剧本续派，无匹配按通用派活 SOP；更新流 plan Next Step 与 Decisions，交接结论落文件
- **Status:** pending
### Phase 5: 首报与旧舵处置
- owner: firstmate
- [ ] 首报只回「已收工单/无」+ `handoff_read_bytes=<n>`，其余放首报后增量；旧舵/旧工位按记录处置（关闭或保留至明确时间），不留双写者
- **Status:** pending
## 跳过规则
- 可跳过：前任已完成且证据齐全的对齐步骤；不可跳过：真源重建、关键结论复核、旧舵处置。
