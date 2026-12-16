# 剧本：session-pickup（接续前任）

> 技能层通用剧本；项目同名剧本放 `.planning/playbooks/session-pickup.md` 覆盖本文件。解析契约与跳过留痕写法见 `README.md`。

## 适用与退出条件

- 适用：换舵、工位重启、代理交接后接续前任工作；或 Captain 说「接着某某的活」。
- 退出：接续点明确并完成首报（含 guard 存在核验），后续工作交回对应剧本或派活 SOP；或确认前任足迹不可用、需要重新定界。

## Phases

### Phase 1: 定位前任足迹（S1 起；S1 前按旧 history/digest 口径）
- owner: firstmate
- [ ] 按交接白名单（`references/plan-discipline.md:114`）读交接快照 `.planning/<flow>/handoff-state.md`（含 `history`/`process_index` 结论与证据指针）；多流先读 `{{portfolio_dir}}/portfolio-state.md`（≤2KB，blocked/captain 指针优先），再读 ≤2 份快照（每份 ≤2KB）
- [ ] 仅当快照缺 `history` 时按恢复命令表跑 1 次 `python3 scripts/crew-read.py history <功能/关键词>`（≤2KB，与回执同批为命令 2，超预算跳过并记 `history-unknown`）；未查不得断言「没有/不知道/未开发」
- [ ] 只读快照 `next_step`/`evidence` 指针；`<crew-dir>/inbox/` 只读指定回执（前 3，不 `ls` 全量）与 guard 状态；不整读 plan 三文件/进度尾部（需细节 `grep -n '<关键词>'` 后 Read offset+limit，单次 ≤2KB），工位/tab 清单放到首报后（Phase 2）
- **Status:** pending

### Phase 2: 重建运行态（首报后增量）
- owner: firstmate
- [ ] 首报前命令 ≤2、只回「已收工单/无」+ `handoff_read_bytes=<n>`，不派新活；首报后按序增量：① 验证快照 `next_step`（一次检查/命令，≤25KB 输出）→ ② `python3 scripts/crew-workers.py --summary` 查在跑 → ③ 按快照 `pending_receipts` 前 3 逐条处理 → ④ 无 blocked/captain 才派新活
- [ ] 读取预算（硬，首报窗口；口径见 `references/orchestration-core.md:80`）：首报读取多流 ≤9.5KB / 单流 ≤8.5KB（portfolio ≤2KB + 快照 ≤2KB×2 或单流 ≤5KB + 回执 ≤3KB + ctx ≤0.5KB）；输出 ≤1KB；字节帽为准，token 按 ~3.77 B/token 近似。停止条件：15 分钟内工具调用 ≤10、派活 ≤3（Next Step 未要求则 0）；单步输出 >25KB 或 ctx 单步增 >5k → 停并 `/compact`/交接
- [ ] degraded 白名单（快照缺失/过期：`snapshot_at` 超 2h 或早于 `last_business_at`）：`guard.handoff` ≤2KB + Next Step grep ≤1KB + `process-index` grep ≤1KB + 指定回执 ≤3KB + ctx ≤0.5KB = 7.5KB ≤8KB，命令 ≤3；`handoff-degraded.json` 按 `{"<flow>":{"count":n,"first_at":"...","last_at":"..."}}` 记账（flock + 原子写，guard/dispatch 并发不丢计数）；`count ≥2` 或 `now-first_at>10min` 且快照仍无效 → fail-closed：禁止派活/新回执，通知 Captain 重生成快照
- [ ] 以快照与回执为真源重建：当前 Phase/Status、Next Step、在跑工单、占用与分支；旧 `plan-status --digest --boot`（≤8KB）与 ≤32KB 交接口径仅作 S1 前旧口径，S1 后旧产物只读；当前预算以 orchestration-core.md:80 两阶段为准
- [ ] **必核 guard 存在**：`python3 scripts/doctor.py --only runtime.guard`——pass 且 detail 带 pid 才算值守在线；warn/fail 按输出 next 启动 `python3 scripts/crew-guard.py` 后再继续
- [ ] 只读必要文件，长材料交子代理归纳，不把前任全文搬进上下文（F11）
- **Status:** pending

### Phase 3: 对齐已完成与待办
- owner: firstmate
- [ ] 列出已完成（含证据指针）与未完成项；已完成的不重做、不重新验证全部
- [ ] 对继承的关键结论做一次抽样复核（F6）；自述完成不算证据
- **Status:** pending

### Phase 4: 路由后续工作
- owner: firstmate
- [ ] 按剩余任务类型选剧本续派；无匹配不硬套，按通用派活 SOP 执行
- [ ] 更新流 plan 的 Next Step 与 Decisions，交接结论落文件不靠聊天
- **Status:** pending

### Phase 5: 首报与旧舵处置
- owner: firstmate
- [ ] 首报只回「已收工单/无」+ `handoff_read_bytes=<n>`；状态、事实（路径/证据）、红线与授权、下一步放到首报后增量（Phase 2），不在一段里堆
- [ ] 旧舵/旧工位按记录处置（关闭或保留至明确时间），不留双写者
- **Status:** pending

## 跳过规则

- 可跳过：前任已完成且证据齐全的对齐步骤；不可跳过：真源重建、关键结论复核、旧舵处置。
