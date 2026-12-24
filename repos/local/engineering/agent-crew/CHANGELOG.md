# Changelog

## 2.2.125 — 2026-12-24

本版修复「交接后首轮探索爆上下文」：交接快照从真源现场派生并校验新鲜，首报后明确最小读取与 herdr 口径（T343）。

- **T343 交接快照真源派生与新鲜度校验**：新增 `crew_cli/guard/handoff_truth.py`，`crew handoff write`/guard 交接现场派生最新 Next Step/Phase、活跃工位/任务/占用（复用 `workers.collect`，排除 idle）、近期待处置回执（id/task/status/age）与待处置通知，历史噪声只进聚合计数；快照 `runtime` 载 `checked_at/sources/source_digest` 与计数；`crew handoff read --strict` 发现指纹漂移自动重生成，非 strict 标 `snapshot-stale:source-drift`；`check_snapshots` 报漂移；旧快照向后兼容；单流 ≤5KB / 多流 ≤2KB 分层截断。
- **固定短命令与首报后最小读取 / herdr 口径**：`crew ops handoff status [--flow F] [--json]` 输出活跃工位/近期待处置回执与通知/快照新鲜度（≤2KB）；guard 交接 brief、`start_helm` 消息、`references/orchestration-core.md`、`templates/agents/_shared/helm.body.md`、`templates/playbooks/session-pickup.md` 明确禁全量勘探清单、首轮新增读取 ≤24KB、补查固定命令，以及「日常/交接后不需要读 herdr；herdr 仅排障证据定向只读单 pane，禁全量扫描重建状态」。
- 证据：项目仓 `.planning/evidence/t343/`。

## 2.2.124 — 2026-12-24

本版新增收口发现分诊硬项与结构化回执字段（T340），以及 guard 每小时无进度任务巡检与延期能力（T341）。

- **T340 发现分诊与结构化回执字段**：`references/orchestration-core.md` 收口新增「发现分诊（收口硬项）」、`receipts.md` R2 补字段表（helm/firstmate 提示与 ticket/preflight 暴露同步）；`crew_cli/core/triage.py` 为识别单一真源，`crew msg write --out-of-scope/--needs-triage` 结构化字段（计入 4096B 上限校验）；`crew msg digest/ls/read` 增 `triage_count`/`triage_hint` 与待分诊统计（guard wake digest 加短标记仍 ≤2KB）；`crew msg compliance` 增 `triage` 段（含待分诊回执/发现数与承接证据，warn 不阻断）。
- **T341 guard 无进度巡检与逾期汇报 + 延期**：`crew_cli/guard/progress_patrol.py` 按配置（`progressPatrolMinutes`/`progressPatrolStaleMinutes`/`progressPatrolNearDueHours`）每小时扫描活跃流无进度任务，按 `- 在途:` ETA 逾期优先排序经既有通知通道交付 Captain；`crew guard patrol [--json]` 只读查看；`crew ops plan extend --flow <流> --phase <阶段> --eta MM-DD[ HH:MM] [--reason]` 更新 ETA + Decisions 延期记录并刷新看板；`references/orchestration-core.md`、`SKILL.md`、`templates/project.config.json`、`templates/plans/stream-task_plan.md`、`templates/playbooks/babysit.md` 同步。
- 证据：项目仓 `.planning/evidence/t340/`、`t341/`。

## 2.2.123 — 2026-12-20

本版修复全量门禁超限与 pane 就绪误判（T336 + T337）。

- **T336 门禁超限拆分**：`crew_cli/dispatch/herdr.py` ctx 域拆至 `crew_cli/dispatch/ctx.py`（herdr 重导出 + facade 注册 `ctx` 保持导入/打桩兼容），`check_worker_ctx` 108→35 行（拆 `_ctx_label`/`_firstmate_ctx_gate`/`_worker_ctx_gate`，语义不变）；`dispatch-preflight.md` 裸 `≥40%` 改引 `helm.ctxWarn` 预警线并同步 resources 镜像。
- **T337 pane 就绪判定与交互提示处理**：`wait_pane_ready` 改轮询 `herdr pane read --source visible` 分类识别真 shell 提示符（zsh/bash 常见样式；oh-my-zsh 更新提示自动回 `n`+Enter 后继续等；`Password:`/确认等交互认证提示 fail-loud 拒绝注入）；超时与三栈 `agent start` 失败统一附 pane 可见输出摘要与下一步；文档/help/测试同步（新增 `test_t337_pane_ready`）。
- 证据：项目仓 `.planning/evidence/t336/`、`t337/`。

## 2.2.122 — 2026-12-20

本版修复 ctx 未知放行（T334）。

- **T334 ctx 未知不再无条件放行**：无新鲜 statusline 时按目标 pane/session 精确回退既有真源最后已知水位（`guard.state.json` `ctxRead` → `<crew>/ctx/*.json` 快照 → `guard.ctxalert.json` 告警），复用既有阈值门（>40% 要求 compact、≥60% 关闭重建；firstmate 读 `helm.ctxWarn/ctxHandoff`）；最后已知 <40% 或确无记录才未知放行并审计 `ctx_unknown_allowed=1` + `last_known`，stderr/JSON/human 提醒「可能高水位，建议开工前确认」；fresh 精确匹配优先、同 cwd 其它会话不采用、`herdr agent list` 环境错误仍 rc=3；文档/help/测试同步。
- 证据：项目仓 `.planning/evidence/t334/`。

## 2.2.121 — 2026-12-20

本版汇总回执叫醒闭环与 Monitor 禁用（T331）与 guard 漏叫醒/stall 修复（T332）。

- **T331 禁 Monitor/回执叫醒闭环**：helm/firstmate 在 claude/qoder 工具层禁用 `Monitor`（opencode 对 `crew guard watch*`/`crew worktree-watch*` 置 deny），doctor 校验 `disallowedTools` 含 `Monitor` 防回退；`crew msg write` 未指定 `--to` 默认记 `helm`，guard 按泛化 `helm` 归属分级叫醒（旧无 `to` 回执不回溯）；规则/模板/剧本同步「派完即返回、禁后台等回执」。
- **T332 guard 漏叫醒与 stall 修复**：补轮询间隙短任务完成边沿（未观测到 working 的 seq 增量）；聚合窗口到期无新 reason 也补发 digest；`/compact` 不推进任务起点，防止已完成工位被 stall 误判重投；无归属未读回执日志 30 分钟限频。
- 证据：项目仓 `.planning/evidence/t331/`、`t332/`。

## 2.2.120 — 2026-12-19

本版汇总接续/返工增量派单（T326）、worker 未回执修复（T327）与启动首注入最小化（T329）。

- **T326 接续/返工工位增量派单**：`references/orchestration-core.md` D10 新增「接续/返工派单增量」单一真源（复用同工位只写增量、不复述旧结论/评审正文、不把已写 RCA/上一轮产物列必读、仅 compact/新工位/跨会话补 ≤5 行指针）；`templates/_templates/ticket.md` 新增「接续/返工单」节；`templates/playbooks/dispatch-preflight.md` Phase 2 加自检项；helm 动作 2 加短指针。
- **T327 worker 干完活未回执修复**：worker 派单默认附 ≤60B 回执提醒（`--no-require-receipt` 可关，helm/firstmate 除外）；guard 停滞/无回执补催由仅 `done` 扩展到 `done|idle`（idle 须有成功派单 prompt，限次 2 次 + 升级一次，保留首报/工作回执/排队/审批/blocked/编排/探针豁免），模板改为「先按 R2 写回执（crew msg write）；缺回执视为未完成」；`references/receipts.md` S4.3 明确先写回执再结束回合、未回执视为未完成。
- **T329 启动首注入最小化**：删除 `first_inject_summary()` 启动摘要块（角色动作清单/职责边界/任务速览/roles 清单）与 `CLAUDE_READ_ENTRY` 等孤儿；首注入统一为最小消息（身份 + `crew read role <role>` 取组合角色 + 工单随后续消息投递，约 178B vs 旧 2132B），claude/qoder/opencode 三路径共用 `_build_first_message`；修正 `.crew/agents/<role>.md` 只是项目增量 overlay 的误指与「工单在本次注入消息中」的投递误读；`crew read task` 保留为显式查询（移除 fallback 口径）。
- 证据：项目仓 `.planning/evidence/t326/`、`t327/`、`t329/`。

## 2.2.119 — 2026-12-18

补丁发布（T324）：统一「派完即返回、禁前台等回执」纪律与 `crew ops wait` 暴露面警示。

- 规则单一真源 `references/orchestration-core.md`「派完即返回（禁前台等回执）」：禁止编排会话前台调用 `crew ops wait`、`--wait`、`sleep` 或轮询等待；worker 完成自动回执落 inbox，由 guard 完成边沿/未读回执叫醒核收；`crew ops wait` 仅限脚本/CI/后台/测试。
- `templates/agents/_shared/{helm,firstmate}.body.md` 与 `references/herdr-cheatsheet.md` 补短指针（不复制正文）。
- `crew ops` / `crew ops wait --help` 增加「仅脚本/CI/后台/测试用；编排会话禁止前台调用」警示（含 `ops --help` epilog / L0 map），同步 help golden 与新增结构断言。

## 2.2.118 — 2026-12-18

补丁发布：修复 `crew doctor --only config.schema` 不识别 2.2.117 新增合法顶层配置 `parallel.enabled`/`parallel.max`（`CORE_TOP_KEYS` 缺 `"parallel"`），将其纳入 schema 合法键并补测试。

## 2.2.117 — 2026-12-18

本版汇总文档减法与规则单一真源整理（T314/T315/T307–T312）、并发配置与调试文档补齐、T317 评审阻断项修复（T318）、角色模板去 runtime 目录（T319）以及 F12/guard-ops 运维知识最小保留（T320）。

### 文档减法与规则单一真源（T307–T315）

- **references 精简**：删除 `dispatch.md`、`guard-ops.md`、`plan-discipline.md` 三篇，`references/` 收敛为 10 篇唯一正文文档；派单/进度/收尾规则分别归入 `orchestration-core.md`、`receipts.md`、`review.md`、`herdr-cheatsheet.md`，规则索引 `crew-rules.md` 同步路由。
- **6 组计划/回执写入命令（T314）**：新增 `crew ops plan phase-status|decision|error|chain-status|todo`、`crew ops backlog defer|accept`、`crew ops feedback update`（`crew_cli/ops/plan_write.py`，原子写与枚举校验），`SKILL.md` 命令表与模板暴露面对齐；删除 `plan-discipline.md` 后其规则与引用全部迁移（T315）。
- **配置与文档**：新增 `parallel.enabled`/`parallel.max` 并发配置（`crew ops config` 查询）与 `debug.enabled`/`debug.logPath` 调用日志说明；项目指针与模板同步清理。
- **证据**：项目仓 `.planning/evidence/t314/`、`t315/`、`t317/`、`t318/`。

### T317 评审阻断项修复（T318）

- 恢复规则编号正文：`D3–D6`（worker 交付纪律）、`W4`/`F4`（工位处置与回收窗）与读取预算口径落回 `references/receipts.md`，消除悬空节指针。
- 角色共享正文恢复 `{{skill_root}}/` 前缀；同步 help golden（`crew-guard.py`/`crew-msg.py`/`crew-workers.py`）；修复 ruff 新增 3 项与 SKILL/模板机械文档缺陷。

### 角色模板去 runtime 目录（T319）

- 删除 `templates/agents/{claude,opencode,qoder}/` 三套 runtime 角色模板（21 文件）及 `crew_cli/resources` 镜像；角色正文唯一来源改为 `templates/agents/_shared/<role>.body.md`。
- 新增脚本侧单一真源 `crew_cli/dispatch/role_base.py`：按 runtime 在内存生成 frontmatter（description/disallowedTools/opencode mode 与 permission）、crew-role 描述符与运行时通信补充（qoder/claude/opencode）；保留全部既有工具禁用与权限安全约束。`compose`/`crew-lint`/`doctor`/`crew read roles` 与测试夹具同步改造。
- 证据：项目仓 `.planning/evidence/t319/`。

### F12 与 guard-ops 最小保留（T320）

- `orchestration-core.md` 新增「自主推进（never-block-on-the-human）」最小规则（F12 语义、批次预授权与发布 train），`receipts.md` 去重改指针。
- `herdr-cheatsheet.md` §6 补 guard-ops 三行最小运维知识（日志轮转、状态 TTL、watchdog `KillMode=process`）；未恢复已删长文。
- 证据：项目仓 `.planning/evidence/t320/`。

## 2.2.116 — 2026-12-16

本版汇总 CLI 重构 P3–P5（T285–T299）与 guard/dispatch 稳定性修复。

### CLI 重构 P3–P5（T285–T299）关键变更

- **T285 P3 装配收尾**：`start-agent`/`start-helm` 壳逻辑并入 `crew_cli.admin`（参数/输出/退出码等价，不子进程调旧脚本）；顶层 `crew` 命令接线补齐，无待接线占位。
- **T286 P4a 技能根与分发链**：`core.paths` 统一项目技能目录发现；`tools/sync_resources.py` 同步同 commit 资产入 `crew_cli/resources/`（73 文件）；`crew init`/`upgrade` 从包内资源物化项目技能目录并迁移旧 `skillRoot`，不再同步项目 `scripts/` 副本。
- **T287 P4b-1 命令指针迁移**：现行文档旧入口写法统一为 `crew <域> <命令>`，新增 `docs/architecture/cli-mapping.md` 映射表。
- **T288 P4b-2 verify-crew 迁移**：32 个 feature 改用全局 `crew` CLI 与 `crew init --yes` 新技能根夹具。
- **T289 P4 集成收尾**：134 条旧入口断言按语义等价迁移到 `crew <域> <命令>` 与现行模板文案（28 文件，不删测试、不降强度）。
- **T290 P4 遗留修复（FB-164）**：preflight 与 `crew msg` 懒导入修复；`crew release-check` 适配新布局；旧命令指针清理与资源同步。
- **T292 安全修复（FB-166）**：依 T291 取证修复 reaper/pane-audit 误关现役 helm 与跨 workspace 误关；新增 12 例回归。
- **T293 本仓实切**：项目技能目录物化、去 `skillRoot`、删项目 `scripts/` 副本、guard 切换。
- **T294 P5-A tests 迁移**：技能源 `scripts/tests/` 全量迁到 `tests/`，删除旧 `scripts/` 入口与副本，lint/CI 命令迁移。
- **T295 legacy 桥清理**：删除 `crew_cli/guard/legacy.py` 并改包内 import；`crew upgrade --apply` 支持 JSON 与 `--out`；watchdog 日志走 `.crew/runtime`；旧文案清理。
- **T296/T299 verify-crew 同步**：修复 feature 旧字面量断言与 release-check 注记，32 feature 全 PASS。
- **T297/T298 P5-B/C**：文档旧指针收尾与资源同步，新增 ADR-014（CLI 工具化与项目技能目录）取代 ADR-011，完成文档审计与发布预检。

### T282 无活跃流交接读取误判 degraded/fail-closed（FB-162）

- **根因**：交接快照只按活跃流生成，而 `read_pickup` 在无活跃流时仍 append `snapshot-missing` 且 `degraded = bool(reasons) or not valid_flows` 恒为 true；`record_degraded_for_current_state` 无流时写 `helm` 哨兵行持续累计，最终 strict 下 fail-closed 阻断首报后派活。
- **修复**：无活跃流＝没有待交接状态（`expect_snapshots=false`），不判 `snapshot-missing`、不判 `degraded`/`fail_closed`/`block`，`write_all` 保持 no-op（ok=true）；有活跃流时语义不变——缺快照仍逐流记 `snapshot-missing:<flow>` 并按既有计数 fail-closed。`record_degraded_for_current_state` 无流时不再写哨兵行，并清除历史 `helm` 残留行；读侧仍只观测不写。
- 回归：`scripts/tests/test_s1_handoff_state.py` 新增无活跃流 clean/no-op/清除残留哨兵用例；degraded 计数与事件键用例改用「有活跃流缺快照」夹具保持原语义断言。

### T278 guard 完成边沿误触发四缺陷根因修复（FB-160，依据 T274 根因报告）

- **RC1 完成序号/身份**：完成序号采集从 herdr `working` 名单扩到全部本仓 workers（working 无 `completion_seq`，done/idle 轮才有）；缺失或同工位复用序号时生成单调 epoch（`Guard.completion_epoch`），工位回到 working 后重臂（`completion_rearmed`）确保二次完成生成不同 `event_id`；`_ingest_edges` 跳过 None 序号、遇旧 resolved/superseded 键改递增 epoch 不吞同工位后续完成；消息不再出现 `#None`。T86 抑制（同 seq 已叫且已读/已消费）继续生效并与 RC4 消费判定共用。
- **RC2 冷却跳过→1h 强制补发**：`_apply_inject` 冷却跳过按冷却剩余（`last_wake_at + wakeCooldownMinutes`）排期，不再套 `pendingHeartbeatMinutes`；清空 `first_blocked_at/first_failure_at`（0=无阻塞/失败计时），到期首次投递为普通 `inject`、1h 后不误判 `force-after`；`_edge_from_item`/`_edge_decisions`/`_apply_retry` 读持久化计时与 `_apply_inject` 同口径；`_due_edges` 到期前先判消费/关闭，已消费/已关闭 deferred 边沿直接取消不补发；遗留活跃 `edge:*|None` 项标 `superseded` 不再注入。
- **RC3 单轮状态抖动提前叫醒**：完成边沿需连续 2 轮非 working 确认（`COMPLETION_CONFIRM_ROUNDS=2`）；`working→非working→working` 抖动清除候选不产生边沿；真实完成最多慢一轮采样（约 2 分钟）后正常叫醒；交接轮清空候选不产生误边沿。
- **RC4 消费判定陈旧游标/跨通道不互斥**：`_edge_consumed_state` 在已读游标之外纳入 `agent-log` close(result=ok 且≥任务起点)、回执直接投递（delivery herdr/http/queue）、回执已由其它通道唤醒（wake-state `scope=receipt` 终态交付 / `unconsumed_woken` done）；各来源可复算，日志/状态仓不可读时回退到下一来源、不静默当作已消费；保持「guard 不代标读」契约，游标仍归 helm/crew-msg。
- 回归：新增 `scripts/tests/test_t278_edge_fixes.py`（13 用例覆盖 RC1–RC4 + 潜在漏叫：真实 seq/无 `#None`/兜底 epoch、二次完成不同 event_id、旧 resolved 不吞、遗留 None superseded、冷却按剩余排期与 1h 不误 force、消费取消 deferred、抖动不叫、真实完成两轮叫醒、close/回执送达/跨通道消费、未消费仍叫醒）；既有单轮完成边沿用例补确认轮（T86 同步补二次完成抑制断言），语义不削弱；`references/orchestration-core.md` G2 同步口径。

### T280 qoder 内联参数安全单行化 + pane 就绪等待（FB-161，herdr 0.9.5）

- **一层：herdr AGENT_ARG 编码拒绝**：`dispatch.py start` 的 qoder 内联角色提示经 `_herdr_safe_agent_arg` 将 Unicode Cc 控制字符（换行/CR/制表/C0/C1/DEL）替换为空格折叠单行，保留 `.crew/agents/<role>.md` 真源指针与完整装配正文；折叠后为空或 UTF-8 > 100000B fail-loud（rc=1 + 可执行提示）。`herdr agent start` 返回 `invalid_agent_argument` 或 `timeout` 时产出简明 `DispatchError`（rc≠0，不 dump 10KB argv）并提示核对 `herdr --version ≥0.9.5`、参数编码/长度与 pane 就绪。
- **二层：新 pane shell 未就绪**：qoder/claude/opencode 三类交付在 `herdr agent start` 前调用 `wait_pane_ready`——`herdr pane wait-output --source visible --regex '\S' --timeout <ms> <pane>` 等待新 tab pane 可见输出（shell 提示符）就绪，消除创建 tab 后立即 start 的 herdr 30s timeout。有界/可配：默认 10000ms（`PANE_READY_TIMEOUT_MS`），优先级 `CREW_PANE_READY_TIMEOUT_MS` env > 配置 `dispatch.paneReadyTimeoutMs` > 默认，`0`=跳过等待；超时/pane 不存在 fail-loud 并提示调整配置、检查 pane 或确认 herdr ≥0.9.5。
- 回归：新增 `scripts/tests/test_t280_qoder_inline_arg_fix.py`（16 用例：控制字符单行化/特殊字符/空正文与空参数/长度上限/语义保留、`invalid_agent_argument` 与 start timeout 提示、pane 就绪成功/超时/缺 pane/0 跳过/配置优先级、三 runtime 等待顺序、真实 herdr 0.9.5 probe 无环境则 skip）；既有直接 mock `run_herdr` 的 deliver 测试改为按 `agent start`/`prompt` 过滤（行为不变）；同步 `references/dispatch.md`、`references/herdr-cheatsheet.md`、`references/role-extension.md`、`SKILL.md` 边界表。

### T275 dispatch 三项稳定性修复（FB-157/158/159）

- **FB-157 compact 投递后状态行刷新有界等待**：`dispatch.py prompt --agent <n> --compact` 投递后按 session/pane 匹配轮询 statusline ctx 文件，等待 used_percentage 相对基线变化（默认上限 12s，`CREW_COMPACT_REFRESH_TIMEOUT` 可覆盖，0=跳过）；刷新成功输出前后读数与等待秒数，`--json` 附 `compactRefresh`，agent-log 记 `compactRefresh`/`compactCtxBefore`/`compactCtxAfter`；超时不改投递成功 rc，但 stderr/next 明确提示「compact 已投递、状态行未刷新、勿立即重试」并给重试/重投命令；拒派阈值（>40%/≥60%/未知放行）不变。
- **FB-158 `--runtime` 与配置 backend 不一致不下发跨 backend 模型**：`resolve_model_from_config(config, role, runtime, explicit)`（显式 model 最高优先；同 backend 级联不变）跳过声明 backend 与 runtime 冲突的候选，无适用模型返回空 model 走通道默认；`modelSource` 记 `backend-mismatch(...)` 或回落来源（`default(skip ...)`）；`dispatch.py start` 传入解析后的 runtime，claude 不再收到 qoder 角色配置的模型。
- **FB-159 start 首单幂等 skip fail-loud**：`dispatch.py start --message-file` 首单预查重命中 `dispatch-skip` 时不再静默 rc=0 启动空工位——落审计行后 rc=2 拒绝且不创建工位，提示用同一命令加 `--replay` 重跑（等价 `--force` 并留痕，台账 attempts 计数）或按提示检查台账；正常首单路径不变。
- 回归：新增 `scripts/tests/test_t275_dispatch_stability.py`（13 用例：延迟刷新/超时/等待关闭/60% 豁免边界、backend 冲突/同 backend/默认回落/显式覆盖/start 不传 qoder 模型、skip fail-loud/replay attempts/正常首单）；`test_2228_t69_ctx_gate.py` 保持既有 compact 豁免断言（夹具关闭刷新等待）；`references/dispatch.md` 同步口径。

## 2.2.115 — 2026-12-16

本版汇总 T249/T250/T251/T252/T253/T254 与 T256：`.crew` 角色单源统一布局与单测迁移、crew-ops plan next-step 写命令、dispatch list 容错、ctx 单源 statusline 文件、registry fail-closed、角色文件减法与项目规则优先口径。项目侧同步 `verify-crew` 适配（项目 `44d1fd2`）与 playbooks 同步（`9a9427e`）。

### T256 角色文件减法 + 项目规则优先级措辞统一

- 优先级口径统一：角色模板（`templates/agents/_shared/*.body.md` 与 opencode 独立模板）`## 引用` 首条统一为「项目规则优先级最高；与技能规则或角色定义冲突时以项目规则为准。项目规则与角色定义已由运行时注入，禁止重复整读；细节用 `grep -n` + Read offset+limit 定向取段。」；旧「项目 AGENTS.md 与 doc_context 优先」等误导措辞清零。
- 规则正文同步：`references/plan-discipline.md`、`references/crew-acceptance.md`（保留 A4.1 实质规则）、`templates/skills/firstmate-dispatch/SKILL.md` 统一为项目规则优先口径。
- 角色文件减法：删除 `references/role-details.md` 过时旧模板摘录（117KB→889B，仅留真源指针）；合并 T242 提交/回执、progress/Next Step 写入、F4 工位处置、角色扩展等重复段落；去掉脚本已默认校验/阈值细节（回执证据拒收、默认值复述等）；三栈 21 个角色组合产物体量全部不增（前后对比见 `.planning/evidence/t256/slim-audit.md`）。
- 回归：新增 `scripts/tests/test_t256_role_priority_slim.py`（三栈全角色引用首条、旧措辞生产目录清零、规则正文口径、体量不增、脚本默认校验不复述）；更新 `test_s1_consistency.py` A4.1 断言。

### T264 blocked 重复叫醒第三轮修复（FB-155）

- `crew-guard.py` 新增 blocked episode repeat epoch（按 agent 记录首次观察时间与已送达代数），`crew_wake_content._episode_facts` 将 `blocked:<name>@<epoch>` 纳入 episode 键；blocked 重复叫醒到期后生成新 episode，不再因首轮 episode 已 `resolved` 被 `WakeStore.acquire` 拒绝而静默落成 `wake-file`。其它 wake 事实键与无 epoch 的 legacy 调用口径不变。
- 新增真实 wake 引擎集成回归 `scripts/tests/test_t264_blocked_repeat_engine.py`：blocked 三轮时间线 first=true / second=false / third=true（含 blocked 处置口径与 33 分钟年龄）、store 两个 resolved episode 及 `delivered_at` 断言。
- 项目 verify-crew `guard-wake` feature 更新为期望第三轮 `woke=true`，`guard_probe.py` blocked 场景输出 `promptCalls` 供文案断言。

### T265 修复组合产物体量门禁缺口（FB-156，T261 验收发现）

- 真实项目装配口径下 helm/firstmate 组合产物压缩至 ≤10140B：`_shared/firstmate.body.md` 4897→4800B，`_shared/helm.body.md` 去重轮换措辞并把回执字段（--ref/--completion/--kind）收敛到 helm 引用行（体积持平 4768B），三栈 runtime 模板去重/精简（helm/firstmate 共 6 份）；项目覆盖层 `.crew/agents/helm.md` 677→410B、`.crew/agents/firstmate.md` 1002→557B（去元说明，保留项目增量指针）。
- 统一门禁口径：`doctor role.overlay_budget` 对 helm/firstmate 启用 10140B（10KB 含 100B 余量），其他角色 10240B；`test_t182_context_slim` 使用本项目真实覆盖层断言三栈 ≤10140B，并补经 doctor 的 10140B 通过 / 10141B warn 边界回归（防最小夹具掩盖超线）。
- 证据与回归：真实项目装配三栈 helm 最大 9941B（dev 源路径 9993B）、firstmate 最大 10025B（dev 源路径 10077B）；`doctor role.overlay_budget` pass；证据见 `.planning/evidence/t265/slim-audit.md`。

### T249 角色单一真源与 `.crew` 统一布局 + progress 统一写入

- 项目角色单一真源 `.crew/agents/<role>.md`（技能基类 + 项目增量，`extends: skill:<role>`、`managed:false`、runtime 无关）；配置 `.crew/orchestration.json`；运行状态 `.crew/runtime/`（原 `.git/crew/`，默认 gitignore）。
- statusline ctx 快照迁 `.crew/runtime/ctx`；新增 `crew-ops.py progress append --flow <流> --entry "<单行>"` 统一写 progress；迁移门禁与 `references/role-extension.md` 角色扩展正文。

### T250 迁移旧布局单测并修复 T249 遗留缺陷

- 271 个测试文件迁移到 `.crew/agents` + `.crew/orchestration.json` + `.crew/runtime` 新布局，全量 271/271 通过。
- 修复 8 类 T249 遗留缺陷：preflight `check_layout` 缺 `TITLES["layout"]` 崩溃、`crew-msg._project_root_from_crew` 未识别 `.crew/runtime`、`crew_identity.default_registry_path` 旧路径、`init.guard_absent_hint` 非 git 判定、doctor 嵌套角色过滤与 `runtime.dir` 判定、`upgrade._upgrade_apply_locked` 超长拆分、首注入模板与角色组合正文超预算压缩。

### T252 dispatch list 容错 + doctor overlay any 标签

- `dispatch.py list` 容忍 `.crew/agents` 单源角色 `runtime=None`（文本展示 `-`，保持 8 列宽与 `--json` 结构不变）；`doctor role.overlay_budget` 在 `runtime=None` 时显示 `any`；`test_t249_layout` 补 7 角色 list 文本/JSON 与 overlay 标签回归。

### T251 plan Next Step 专用写命令（crew-ops）+ 暴露面同步

- `crew-ops.py plan next-step --flow <流> (--append "<单行>" | --remove "<整条或唯一子串>" | --set "<单行>" [--set ...])`：只改 `## Next Step` 节并原子写（保留其余章节与文件格式），写后回显条目；复用 `plan show` 的 flow/文件解析（`task_plan.md`/`plan.md`）。校验单行、≤10 条、≤200 字、禁止 ✅/[x]；超限/非法/匹配不到/多条歧义 rc≠0 且不写盘；文件或章节缺失报错附可执行下一步。
- 文档/暴露面同步（脚本能力↔说明）：`references/plan-discipline.md`、`references/role-extension.md`（删「暂无专用 Next Step 命令」缺口，写用法与口径）、`references/receipts.md`（T186 写入口补 `plan next-step`/`progress append`）、`references/role-details.md`、`SKILL.md`、CHANGELOG；`templates/agents/_shared/*.body.md`（helm/firstmate/builder/planner/reviewer/runner/scout）与 `templates/agents/opencode/firstmate.md` 写明何时调用。
- 回归：新增 `scripts/tests/test_t251_plan_next_step.py`（追加/移除/整体设置、flow 路径、非法输入 rc≠0 不写盘、原子写、其余章节保留、`plan show`/`plan-status --brief` 回读一致）；更新 `test_t243_ops.py` L0 地图命令暴露断言。

### T254 registry 损坏/并列 fail-closed（不回落 default qoder）

- `dispatch.py::locate_role`：未显式 `--runtime` 且配置未指定 backend 时，registry 损坏/不可读/顶层非 JSON 对象/最新记录并列歧义 → 直接报错（compose/start rc=1，不回落 default qoder）；错误文案区分「损坏」与「并列/歧义」，附文件路径、异常摘要与修复命令（`doctor.py --only registry.runtime` / 重建注册表 / 显式 `--runtime`）。无现役记录仍按既有默认 qoder 回落；显式 `--runtime` 优先且不读 registry。
- `registry_runtime_resolution` 返回 `errorKind`（`corrupt` / `ambiguous` / `no_records`）；`load_registry` 顶层非 JSON 对象按损坏报错；`compose/start --runtime` help 与 `references/dispatch.md`、`templates/playbooks/release.md` 同步 fail-closed 口径。
- 回归：`test_2218_fb043_compose_runtime.py` / `test_t57_dispatch_claude.py` 并列回落用例迁移为 fail-closed 断言；新增 registry JSON 损坏/不可读/顶层非对象/并列歧义及 start 失败不触 herdr 回归。

### T253 ctx 单一 statusline 文件源（不读屏）

- ctx 读取统一走 statusline 文件（`<crew-dir>/ctx/*.json`，session/pane 精确匹配 + TTL，`used_percentage` 优先、`current_usage` 兜底）：dispatch 门禁、guard、doctor、preflight、crew-ops 共用同一入口 `crew_util.read_ctx_file` / `crew_prompt_adapters.read_ctx`。
- 删除屏幕抓取 ctx 路径：`parse_ctx_k`/`read_ctx_k`/多源重试计划与 guard 失败快照；文件缺失/过期/schema 非法/不匹配一律未知（dispatch 未知放行 + `ctx_unknown_allowed=1` 审计；guard/doctor 只记录/告警、不自动动作）。
- crew-ops `agent show` ctx 保持 statusline 源（移除 agent-log ctx 兜底，满足单源）；preflight agents 巡检与 guard 继任观测改读 statusline 文件。

## 2.2.114 — 2026-12-15

批次一/二收口发布：T242 角色/唤醒/回执瘦身 + T243 crew-ops 命令覆盖补齐 + T244 红线与评审必查（文档逐行对齐/playbooks 路径迁移/残余 lint 留待下一版）：

- **角色模板与启动物理收敛（T242）**：基础角色模板瘦身，既有角色能力细则移 `references/role-details.md`；新增可调用角色清单 `crew-read.py roles`（7 角色名+一行描述），主/副舵启动只注入自己角色与角色清单；会话按工作单元/主题/班次轮换（55%/60% 仅作极端兜底）。
- **唤醒口径统一（T242）**：guard 叫醒/交接文案改为现状/口径/动作/命令四段（不要求翻源码），同轮多条 wake 合并为一条摘要且不丢关键项。
- **回执精简（T242）**：worker 完成即自行 commit；回执只写 `commit` + 可选 `worktree`/`branch`，新回执不再传 `changed_files[]`（旧回执只读兼容，S4.3/首报判据 commit 优先）；单条回执 4096B 上限不变。
- **启动不再生成 compose 快照（T242）**：`dispatch start` 不写 `<crew>/compose/<run-id>/`，最终角色文件仍在项目 runtime 目录；`doctor role.delivery` 兼容新旧日志，旧目录仍可清理。
- **crew-ops 命令覆盖补齐 P0（T243）**：
  - `crew-ops.py agent show <name>`：ctx%（statusline 文件优先、过期回退 agent-log/unknown）、compact 状态与最近记录、未读/在途、最近活动；`--json`/`--full`，摘要 ≤2KB。
  - `crew-ops.py wait --for unread-receipt|agent-idle|agent-done|task-change [--target X] [--timeout N] [--interval S] [--json]`：轮询状态文件/inbox/agent-log/任务事件，命中单行/JSON rc=0，超时 rc=124，超时上限可配。
  - `crew-ops.py receipt pending|show`：`--json`/`--limit`/`--fields`；`show --verify` 校验文件名=receipt_id、JSON 合法、≤4096B、必填字段与 status。
  - `crew-ops.py plan show --flow F [--query KW] [--section H2]` 与 `progress tail --flow F [--lines N]`：按流/关键词/章节取行号摘录 ≤2KB + 完整文件指针，缺文件友好报错。
  - 新 helper `scripts/crew_ops_ext.py` 登记 `SCRIPT_MANIFEST`（随安装分发）。
- **红线与评审必查（T244）**：规则通用化与说明同步红线（角色/项目规则只写通用一份、平台差异由脚本抹平；新增脚本能力必须同步说明/暴露面）、评审 checklist 增项与 `.git/crew` 洁净项。
- **修复**：通过 lint-ratchet 时同步修复 `scripts/crew_config.py`（debug_event 参数收敛 `datetime.UTC`）与 `scripts/crew-guard.py` 两处 E501，发布门禁零新增 Ruff 违规。
- **边界与留待下一版**：文档逐行对齐（manual/docs audit）、`docs/crew/playbooks` 路径迁移、`worktree/snapshot` 等 P1 命令与残余 lint 不在本版；不改 CASE。

## 2.2.113 — 2026-12-15

token 优化采纳面修复（T241）：把 `crew-ops.py` 接入单一真源指令入口，不新增命令、不改命令行为：

- **三栈角色模板/动作清单**：helm/firstmate（qoder/opencode/claude）动作清单暴露 `crew-ops.py task running|open|ready`（`task show <id>`）、`crew-ops.py handoff read|write`、`crew-ops.py receipt pending`；helm 交接/开工补 `plan-status.py --brief` 指针；共享 body 读入口改指 `crew-ops.py`。
- **工单/派单指引**：`templates/_templates/ticket.md`、`references/dispatch.md`、`templates/playbooks/dispatch-preflight.md` 补 `crew-ops.py task show <id> --file` 查询指针。
- **preflight 指针**：`render_summary`/`render_text` 输出 `crew-ops.py` 查询入口指针（摘要仍 ≤2KB）。
- **旧入口收敛**：`references/orchestration-core.md` 增「公共操作单一入口（crew-ops，T241）」；`crew-read.py task` 保留 fallback（`dispatch.py` 回退文案标注 fallback），不宣传为常规入口。
- **体量控制**：保真清单/D7 五类说明收为 references 指针，helm/firstmate 组合产物仍 ≤10KB（含 100B 余量）。
- 回归测试：`test_t241_ops_exposure.py`（三栈暴露面、工单/派单指针、preflight ≤2KB、核心单一入口）。
- **禁翻进度文件（Captain 2026-12-15 硬）**：`progress.md`/派生看板等进度文件给 Captain 看，agent 禁翻；三栈角色模板/共享 body 写明硬规则，状态查询走 `crew-ops.py`/`crew-preflight.py`/`plan-status.py --brief`，交接改 `--handover`，guard 交接与 `firstmate-dispatch`/`babysit` 读引导同步收敛。
- **debug 调用日志开关**：`orchestration.json` `debug.enabled`（默认 false，严格布尔）开启后 `crew-ops.py`/`crew-preflight.py`/`crew-read.py`/`dispatch.py` 追加 JSONL 到 `debug.logPath` 或 `<crew-dir>/debug.jsonl`（ts/script/argv/rc/duration_ms/cwd/pid），不改 stdout/rc、fail-soft；验收实例 crew-orchestrator 已开启。
- 回归测试：`test_t241_ops_exposure.py`、`test_t241_debug_log.py`；verify-crew 增 `crew-ops-entry`/`debug-log` feature，README 适用版本 2.2.113。

## 2.2.112 — 2026-12-15

热修 T240：guard 交接 brief 过 T235 分类门禁 + 自愈同步 helm.agentName（不改 T235/T236 语义）：

- **交接 brief 带 key（T240）**：`crew-guard.py::_handoff_send_brief` 的 dispatch prompt 加稳定唯一 `--dedupe-key handoff:<old>-><successor>` 与 `--replay`，过 T235 分类门禁且重试/自愈重发同文不被幂等 skip 吞掉。
- **start-helm 同修（T240）**：`scripts/start-helm.sh` 接手指令 prompt 补 `--dedupe-key start-helm:<agent>` 与 `--replay`；`--flush`/`--compact` 路径不走 unclassified 门禁（测试固化）。
- **自愈同步 helm.agentName（T240）**：`_recover_failed_handoff_via_registry` / `_recover_failed_handoff` 调 `_sync_helm_agent_name(successor)` 并留痕（口径同 `_handoff_finish`）。
- 回归测试：`test_t240_handoff_brief_dedupe.py`（prompt args / 真实 `_precheck_dispatch` 放行与重发 / 两条自愈路径配置同步 / 内部入口扫描）。
- 边界：不改 T235/T236/T237 语义，不删红线/测试。

## 2.2.111 — 2026-12-14

评审工位复用 + 2.2.110 评审 P2 收口（不改 T235/T236/T237 语义）：

- **reuse --role/--flow（T239）**：`dispatch.py reuse` 的 `--task` 改为可选；给 `--role` 时同 task 候选优先，再列本仓同角色 idle 工位并标「可复用（不同 task）」；`--flow` 过滤 flow；仍只提示、不自动发送。
- **同角色工位护栏（T239）**：`dispatch start` 发现同仓 idle 同角色工位时 stderr 提示（不阻断）；lint/preflight 增「同 flow 同角色多工位」只读清单（warn）。
- **allowParallel 到期**：缺/非法 `expiresAt` 或已过期一律不生效（不再永久放行），附 stderr 告警。
- **2.2.110 评审 P2**：`plan-discipline.md` §1 补 T180/T181 判例指针；D10 补回「时间上限才写新字段」；`herdr-cheatsheet.md` 补 guard 拒绝/重投排障；发布证据注明 skip 43/45 环境差异。
- **opencode 模板对齐**：firstmate「需要你：无」改 A5.6 可选段（无内容省略本行）；核验各角色 one-shot 仅写工位处置建议、close 由 helm/firstmate（无自关旧句）。
- **ADR-013**：废弃段保留并注明「历史见 git」，不删除 formal ADR 历史。
- 边界：不改 T235/T236/T237 语义，不删红线，不删测试凑绿。

## 2.2.110 — 2026-12-14

Token 审计 P1 清理（只清理，不扩功能）：

- **角色 body 去重**：builder/planner/reviewer/runner/scout 的 T154/T164/T207/ops/首报后公共块收拢为一行编号指针，唯一正文落 `receipts.md`（worker 交付纪律 + R5）；每角色减 ~0.4–0.7KB。
- **references 去重**：T134/T149/T180/T181/T192 各保留唯一正文（`orchestration-core.md` / `receipts.md` / `plan-discipline.md`），其余改「见 X」；`crew-rules.md` 增 T 编号路由表。
- **D10 拆节**：`dispatch.md` 长条拆为 D10 主语（≤1KB）+ T175/T192/T201/T196/T237 子条，按 T 编号检索；`rule D10` 输出仍 ≤1KB。
- **guard wake**：删 footer 与 `worker=-`，receipt id 只留 header 一处；仍 ≤2KB。
- **handoff 快照**：body 只留进展/待回执/指针，next_step/证据/验收只放 frontmatter；过滤 `processed` 行。
- **plan-status 默认 brief**：裸命令默认一屏摘要，全量看板用 `--board` / `--write`；`--json` 等逃生口保留。
- 测试：角色模板/guard wake/快照/plan-status 回归同步；ADR-013 废弃段删除与 opencode 旧句未做（记后续）。

## 2.2.109 — 2026-12-14

Token 审计 P0 清理 + 汇报规则同步：

- **preflight 默认 summary**：裸命令默认输出失败项 + 健康计数（≤2KB，失败项带来源/修复提示）；逐项全量用 `--full`，JSON 不变。
- **项目规则注入瘦身**：受管编排块去掉安装升级/进度协同/剧本库/版本反馈细则，改 `references/` 指针；保留唯一入口/红线与授权/数据安全/Captain 决策。
- **角色摘要瘦身**：`crew-read.py role` 只留 4 条动作 + 3 条职责（含首报/blocked/禁交互）+ 指针，去掉章节索引与低价值章节。
- **派单装饰压缩**：`CLAIM_LINE` 压成一句（`receipts.md` O1/O3 指针）；首注入已去 dialog/read 复述。
- **汇报规则（A5.4/A5.6）**：`要你做`/`细节` 可选，无内容省略标题、不写「无」；`结论`/`对你` 必填；细节只放技术明细/证据入口。同步 helm/firstmate 回复格式。

## 2.2.108 — 2026-12-14

CASE P0 收口（幂等队列 / worker 自关 / 首注入瘦身）：

- **P0-1 幂等跳过误拦**：台账状态区分 `queued`（入队未消费）/ `consumed`（已注入，兼容 `delivered`）；只有实际注入才标 delivered/consumed，入队标 queued；queued 超过 `queueGraceSeconds`（默认 60s）允许同文重投，ledger 记 `attempts` 并审计告警；skip 文案给 `--force --reason` 与 `--replay` 恢复命令。
- **P0-2 worker 自关工位**：`dispatch close` 只允许 helm/firstmate/手工 CLI；worker 需 `--by-owner --reason` 才可自关并留痕（agent-log `byOwner`/`senderRole`）。builder/runner/scout/planner/reviewer 角色模板改「工位处置建议：关/留至 HH:MM」，由总舵/大副执行关闭；preflight 增 `closecheck` 附项（近 24h 非 helm close → warn）。
- **P0-3 首注入瘦身**：`CLAUDE_FIRST_INJECT_TEMPLATE` 只留「你是 {name}（{role}）。工单在本次注入消息中，按角色规则执行。」；删除 `{read_entry}`、首报、blocked、`CLAUDE_DIALOG_RULE` 复述，规则由角色文件承担。
- 测试：新增 `test_t238_p0_worker_close_queue.py`；既有首注入/关闭断言同步。

## 2.2.107 — 2026-12-14

T237 同类单工位护栏（工具简单 + lint/规则；全量 enforce，`requireTaskKind=true`）：

- **task_kind**：任务协议/事件/registry/agent-log 增 `task_kind`；`crew-task.py create --task-kind`、`crew-task.py kind <id> <kind>`（存量补录）、`crew-state.py transition --task-kind`、`dispatch start --task-kind`；取值 cleanup/ops/docs/feature/bugfix/investigation/review（可配）。
- **同类硬门**：`cleanup/ops/docs`（simpleKinds）且本仓已有同类 active owner/工位 → `dispatch start` rc=2，给 `reuse --task-kind` 与 `prompt --agent <owner>`；容量计数 ≥ warn 时同类新建一律先复用（复用容量门计数，不二次统计）。
- **逃生口**：`--force --reason <≥10 字>`（helm/firstmate/手工 CLI 或 `taskClassGuard.forceActors`；3 次/小时；agent-log `taskClassGuard=override` / `taskClassOverride`）；`allowParallel` 配置登记长期并行。
- **复用**：`dispatch reuse --task-kind` 只列同 kind，缺失/不符进 excluded 并给原因。
- **巡检/规则**：新增 `crew_taskclass.py`（判定/lint 单一实现）；doctor `runtime.task_class`、preflight `taskclass`、`crew-lint.py --runtime <项目根>` 只读列出「待补录/同 flow 同类多工位/轮次新开/清理独立根/相似重复根」，不自动 close；工单模板增「事项类别」并由 `check_task_scope` enforce 校验；helm/firstmate/reviewer 角色与 dispatch/review 规则补「一个意图一个 work item、轮次建 children、派单前先 reuse、重复 REVISE」。
- **配置**：`taskClassGuard {mode, kinds, simpleKinds, warnKeywords, requireTaskKind, forceActors, forceLimitPerHour, doctor, guardAlert, allowParallel}` 热读；`mode=warn|off` 仅故障回滚。
- 测试：新增 `test_t237_task_class_guard.py`；任务 CLI/工单预检既有用例同步。

## 2.2.106 — 2026-12-14

T236 跨仓工位护栏（直接 enforce，`unknownRepo=warn`）：

- **仓库身份**：`crew_gitops.repo_identity()/same_repo()` 以 `git rev-parse --git-common-dir` 的规范化路径判定同仓（复用 `crew_paths.git_common_dir`，进程内缓存；非 git → unknown）；linked worktree/symlink 同仓放行。
- **硬门**：`start --pane` 目标 cwd 跨仓 rc=2 并给目标仓 `tab create --cwd` 命令；`prompt --agent` 入队/投递/flush 三处校验；`reuse` 只列同仓（缺 cwd/非 git 排除并给原因）；`notify` broadcast 放行、task/dedupe-key 跨仓 rc=2。
- **逃生口**：`--force-cross-repo --reason`（≥10 字；helm/firstmate/手工 CLI，worker 需 `repoGuard.forceActors`）；同发送方/同仓对 3 次/小时，agent-log 记 `repoGuardOverride`。
- **台账/巡检**：agent-log start/prompt/notify 行补 repo 字段；T235 台账补 `sourceRepo/targetRepo/targetCwd/targetWorkspace`；doctor 增 `runtime.repo_guard`；preflight 增 `repo` 附项；guard 每轮跨仓告警（24h 去重，不自动 close）。
- **配置**：`repoGuard {mode, unknownRepo, forceActors, forceLimitPerHour, doctor, guardAlert, allow}` 热读；`mode=warn|off` 即时回滚。
- 测试：新增 `test_t236_repo_guard.py`（11 项：CASE 复现、worktree/symlink、unknown、override 上限、notify broadcast/task、reuse、doctor/preflight）；既有 prompt/flush 断言同步。

## 2.2.105 — 2026-12-14

T235 防重复派单（直接 enforce，不设 warn 观察期）：

- **发送方台账**：新增 `<crew-dir>/dispatch-ledger.jsonl`（append-only，flock 临界区）；查重与 `intent` 预留同锁完成，投递后 `delivered`、失败 `failed`；`superseded/done/blocked/expired` 为终态。
- **源正文归一化**：摘要按角色装饰前的原文计算（去 CLAIM/回执行/读取预算行、统一换行/空白）；精确 SHA-256；3-gram Jaccard 与 SimHash 汉明只做近似告警。
- **判定**：身份（task/--dedupe-key）与精确内容跨 target 默认 block；同 target 同文幂等 skip、同 target 新文续派放行；近似重复只 warn；`broadcast` 一对多放行；执行派单无 key 默认 block；`notify --require-receipt` 无 key 默认 block。
- **CLI**：`--kind task|broadcast`、`--dedupe-key`、`--allow-multi-target --reason`、`--supersedes`、`--files`、`--force` 必须配 `--reason`；prompt/start/notify 全覆盖。
- **owner 唯一性**：`crew-task start`/`crew-state transition` 改 running owner 必须 `--reassign --from <旧owner> --reason`，事件记 `ownerFrom`；dispatch 侧 running owner 不符默认 block。
- **配置**：`.planning/orchestration.json` 增 `dispatchDedupe`（mode/exactBlock/nearDuplicate/阈值/窗口/requireDedupeKey/requireTaskOwner/maxSupersedesPerHour），热读；`mode=off` 仅作故障回滚。
- 测试：新增 `test_dispatch_dedupe.py`（CASE 同源双目标、身份/精确、近似只 warn、广播、改派、并发 flock、跨项目、owner/资源冲突）；T185/dispatch/guard 回归绿。

## 2.2.104 — 2026-12-14

需求9 残留 P2 修复：

- **handoff 流口径**：`crew-ops handoff` 按任务库判定——流内有 `running/ready/blocked` 任务=active、全 `done/cancelled`=history、无任务记录=unknown；列表标题区分 active/history/unknown，不再用 mtime/TTL。
- **`handoff read --file`**：只对已存在的 `handoff.md` 输出 `path:`；缺 handoff 的 active 流列入「缺 handoff」清单（history/unknown 仅 `--full` 列出），不给不存在路径。
- **`task show --file`**：返回任务专属 plan/handoff 文件与回执证据路径；无专属文件时明确输出「无」，不再回 `events.jsonl` 全量。
- **flow 校验**：非法 flow 错误信息补允许字符与示例（如 `release-2240`）。
- **`dispatch.readBudget`**：该配置已失效，改用 `--with-read-budget`；项目配置为 `true` 时启动 stderr 提示一次，默认行为不变。
- 测试：新增/更新多流 handoff、active/history/unknown 分类、`task show --file` 回归。
- 版本 2.2.104；五副本、项目升级、guard 重启。

## 2.2.103 — 2026-12-14

需求9 D1 修复：派单 prompt 去掉默认读取预算与回执行：

- **默认不追加** `READ_BUDGET_LINE`（【读取预算】）与 `RECEIPT_LINE`（请完成处置后回执…）；读取/回执规则以角色文件与 `references/receipts.md` 为准。
- **显式逃生口**：`--with-read-budget`（默认关）、`--require-receipt`（默认关，追加一行 41B「完成后按角色规则回执（R2）。」）；`--no-read-budget` / `--no-require-receipt` 保留兼容。
- **测试**：派单 prompt 默认不含「【读取预算】」「请完成处置后回执」；显式开关仍可追加；首注入仍 ≤300B；回执落 inbox 回归绿。
- 版本 2.2.103；五副本、项目升级、guard 重启。

## 2.2.102 — 2026-12-14

需求9：公共操作工具与交接（O1–O4/H1–H2/D1–D2/A1）：

- **`crew-ops.py`**：四组 `agent/task/receipt/handoff`；L0 无参地图 ≤1KB、L1/L2 ≤2KB、L3 只回 `path`；默认本仓+active+字节帽，超帽落 `.scratch/crew-ops/` 回指针；`--all` 全状态、`--cross-repo` 跨仓、`--full` 解帽三者独立；无 `--section`、无任务/回执写子命令。
- **默认 active 对齐**：`crew-workers.py` 默认只列 active、`--all` 全量；`crew-task.py list` 默认未关闭（running/ready/blocked）、`--all` 含 done/cancelled；`crew-msg.py ls`、`dispatch.py status` 保持。
- **交接 `handoff.md`**：`crew-ops handoff write/read` 整份读写 `.planning/<flow>/handoff.md`（五章，≤2KB）；55% 预警文案补 `crew-ops handoff write` 指引；guard 不解析、不覆盖正文，60% 只强制换舵。
- **派单瘦身**：首注入模板 ≤300B（五要素），派单 prompt 不再复述交接/读取/回执流程；工单模板压缩到 ≤2KB（目标/边界/验收/证据/成本/指针）。
- **文档首屏地图**：规则/剧本/模板首屏补「用途/何时读/下一跳/体量/章节」。
- **ADR**：ADR-002 补默认 enforce 与三条硬字段；ADR-003 修订为 55% 预警 / 60% 强制；任务协议落正式 `docs/adr/ADR-013-任务协议.md`。
- **测试**：首注入/工单模板/工位/任务命令相关回归绿；crew-lint ok。

## 2.2.101 — 2026-12-13

2.2.100 评审 R1 BLOCK 修复：

- **P0-1 预警注入安全门**：55% 交接预警注入前先判 `_helm_has_pending_ask`（审批未闭合）与 `crew_prompt_box` 输入区双采样；不满足只写 `guard.wake`，绝不 `herdr agent prompt`；安全时才注入一次。
- **P1-1 幂等优先**：`receipt_id` 已存在时在 enforce 闸门之前短路返回 `duplicate=true`，legacy 存量重试不被回溯拒收。
- **P1-2 captain 契约**：恢复 `status=captain` + summary 的权威写法（缺省自动派生 `need:decision`）；`_receipt_fix_hint` 按实际 status 输出，不再误导为 `--status blocked`。
- **P2**：清 guard/crew_config 旧口径注释；`evidence_issue` 注明仅供测试/下游；legacy 用例改为真实同 id 重发路径。
- **测试**：新增审批未闭合/输入区草稿只落 wake、安全时注入一次、legacy 重发 duplicate、captain 契约与提示用例；全量测试绿、crew-lint ok。

## 2.2.100 — 2026-12-13

交接阈值 55% 预警 + 回执闸门默认 enforce：

- **55% 带文档交接预警**：`helm.ctxWarn` 默认 0.40→0.55、`helm.ctxHandoff` 保持 0.60；guard 预警经 `_prompt_wake` 叫醒总舵，文案要求「带文档交接：把进行中结论/进度写入任务文档与交接快照，确保下任只读文档即可接手；到 60% 未完成将强制关闭」；注入失败落 `guard.wake` + 通知，按 T114（+5k 或 30min）重试；60% 强制交接语义不变，补「55–60% 窗口未完成」日志。
- **回执闸门默认 enforce（P3）**：`receipt_gate.load_gate_config` 与 `crew-msg.py` 缺省 mode 改为 `enforce`；规则仅保留三条（缺 task_id / done 缺 evidence / blocked·captain 缺 reason），自动派生先跑；`protocolStart` 前 legacy 存量只读不追溯；错误信息带可执行修复。
- **模板与文档**：三栈 helm/agent 模板与 `project.config.json` 默认值同步 0.55；`references/receipts.md` 闸门契约改为默认 enforce。
- **测试**：新增 45/55/60 交接断言、enforce 默认/blocked 缺 reason/legacy 只读/合法派生通过用例；全量测试绿、crew-lint ok。

## 2.2.99 — 2026-12-13

清 2.2.98 两处残留：

- `crew_protocol.shadow_report()`：done 回执的 receipt_state 由 `done_claimed` 改为 `done`，与五状态模型一致，影子一致性报告不再出现已删除状态。
- `backfill()` docstring 同步改为「生成 done」。
- 测试：新增 `ShadowReportTest`，断言 done 回执状态为 done、一致率 100%、报告无 `done_claimed`。

## 2.2.98 — 2026-12-13

统一任务域模型（状态/权限/依赖/验收单一实现）：

- **五状态**：`ready/running/done/blocked/cancelled`；删除 done_claimed/accepted/rejected/stalled；旧状态在 derive 层幂等映射、事件日志 append-only。验收是独立任务（type=verification，done 带 verdict PASS|FAIL），验收 owner ≠ 实现 owner。
- **权限矩阵**：创建/取消由 helm/firstmate；running→done 仅 owner 带 evidence；owner 失联由 helm 代标（须已有回执）；guard 只标 blocked(need:stalled)，永不写 done。
- **依赖 DAG**：创建与变更时检环；依赖满足（done 且 verdict≠FAIL）自动回 ready；依赖 cancelled/FAIL → blocked(need:dependency-failed) 并叫醒 helm。
- **回执规则**：done 必须有 evidence；blocked 必须有 reason（dependency:<id> / need:<missing>）；删除 kind/evidence_type 必填与矩阵；证据 scheme 校验（file/report/commit/cmd/url，未知放行）。
- **ready 排序**：`crew-state.py ready` 按 priority（0 最高）+ created_at 排序；`migrate --json` 提供旧状态迁移 dry-run。
- **ADR-001 任务协议段标 superseded**，crew_protocol.py docstring 同步。
- **薄 CLI `crew-task.py`**：人/agent 共用 create/list/show/ready/start/done/block/unblock/cancel/dep/priority/verify/migrate；写操作复用 crew-state transition（即 crew_protocol 事件），默认表格、`--json` 自动化。
- **测试**：重写 task-protocol/crew-state 用例，覆盖五状态、权限、依赖终态、环路、排序、迁移、证据 scheme；新增 task-cli 七条。

## 2.2.97 — 2026-12-13

回执字段自动派生 + 合规门（默认合规，不靠 agent 记格式）：

- **自动派生（crew-msg write）**：显式参数优先；缺省时自动补 `task_id`（T\d+/flow:/工单路径/归一化）、`kind`（角色推断：reviewer→review、scout→scout、planner→design、runner→ops）、`evidence_type`（unit/、integration、gate:/doctor/audit/crew-lint、real-run:/run:、dry-run:、review-commit:、图片→screenshot）、`phase`（同 task+reviewer 历史 R<n>）、`completion`（done 无 remaining→complete，有→partial；blocked→partial/none）。推不出保持缺失并 warn，不标 legacy。
- **合规报告**：新增 `crew-msg.py compliance [--days N|--last M] [--json] [--gate]`，统计 2.2.96 后新回执（默认最近 20 张）按 kind 的必填字段合规率；`--gate` 合规率 ≥95% 返回 0，否则 1，列出 top 缺失与一行修复示例；附带协议指标（accepted 无 done 回执 / 同周期重复完成 / guard 写 accepted）。
- **P3 硬拒**：`receiptGate.mode=enforce` 时写前按合规判定拒绝，错误信息带可执行修复；**2.2.100 起默认 enforce（本节 2.2.97 发布时为默认 off）**；存量 legacy 豁免，新回执不得标 legacy。
- **测试**：新增派生矩阵/合规阈值/硬拒/协议指标用例；全量 3948 测试 0F/0E；crew-lint ok。

## 2.2.96 — 2026-12-13

文档去重瘦身 + 任务协议默认启用（不搞影子）：

- **文档合并（W3）**：5 份 worker body 的 T192 整段（各 968B）改一行指针到 `orchestration-core.md:81`，合计减 4.1KB；统一「AGENTS/CLAUDE 已注入、禁再整读」口径；plan 交接预算分「首报窗口 8.5/9.5KB」与「交接窗口 ≤32KB」；新增恢复命令表（helm→快照、firstmate→history 仅缺快照时、digest 仅 degraded）；plan-discipline 增写者矩阵与 Backlog 双入口分工；receipts:55 为唯一写入口清单；session-pickup/SKILL/plans/ticket/项目 AGENTS 改指针。
- **协议默认 on（不搞影子）**：`taskProtocol` 默认 `off`→`on`（crew_config/crew_protocol/init 同步），写状态事件、guard 对账生效；**2.2.100 起回执闸门默认 enforce**（2.2.96 发布时为 P3 off、仅 warn）；guard 永不写 accepted/rejected，仅补 running/stalled 与凭 owner 回执重放 done_claimed；非法配置值回落 off。
- **测试**：更新默认模式与 on 下 warn 断言；全量测试 0F/0E。

## 2.2.95 — 2026-12-13

W2 任务协议（ADR-001 r3）：状态机扩展 + guard 对账 + 回执 kind 校验，默认 `taskProtocol=off` 只产 shadow 事件。

- **W2-1 状态机**：新增 `stalled/rejected` 与 `done_claimed`（旧 `review` 只读映射）；事件 schema 加 `actor/source/evidence/owner/level`，`heartbeat/meta` 独立 kind 且 from/to 固定空串；迁移权限矩阵（guard 专属 stalled、owner 专属 done_claimed、accepted/rejected 非 owner）；`validate` 增同周期完成唯一性、返工二次完成、guard 重放审计字段检查；新增 `backfill`（按 task 去重取最新、dry-run/apply 幂等）与 `protocolStart`。
- **W2-2 guard 对账**：任务 lease 自 `ready→dispatched` 起算；heartbeat 五源（agent-log、registry lastSeen、completion_seq、新回执、状态迁移）+ 全无信号 2×TTL fallback；`dispatched→running` 补声明、lease 超时标 `stalled`、凭 owner 回执按原键重放 `done_claimed`（`source=guard`、`evidence=receipt_id`）；**永不写 accepted/rejected**；T+2×lease 叫醒、T+3×lease 升级仅 `on` 模式生效。
- **W2-3 回执校验**：按 kind 分支校验（work 需 changed_files 或可复算证据；review/ops 需 review/real-run/gate/dry-run/screenshot）；P3 前只 warn 不拒写；`legacy` 仅派生、新回执拒绝；review 回执自动推导 `phase=R<n>`；`receipt_id` 幂等沿用现有单入口，不做内容去重。
- **配置与影子**：新增 `taskProtocol=off|shadow|on`、`taskLeaseMinutes`（默认 45，上限 60）；`crew-state.py shadow` 输出事件 vs 回执一致性报告骨架。
- **测试**：新增 `test_task_protocol.py`（状态机、6 类非合规 fixture、回填 dry-run/apply、kind 校验与 phase 推导）；全量测试 0F/0E。

## 2.2.94 — 2026-12-13

草稿退避回归修复 + helm 回执龄期分级：

- **T209 退避回归修复（仅 helm 回执/unconsumed 通道）**：目标输入区有可信草稿时改为下一轮重试，不累计 `attempts`、不升级、不进入「只通知直到 1h」卡死态；`guard-main` 等其它通道仍按失败退避。保留安全门、按 receipt_id 去重与 1h force 兜底。
- **回执龄期按 status 分级**：`done` 默认 2 分钟（原 5，可经 `guard.helmReceiptWakeMinutes` 覆盖，夹取 1–60），`blocked/captain` 固定 1 分钟；端到端上界 done ≤240s、blocked/captain ≤180s（阈值 + 1 轮 120s 轮询）。
- **测试**：新增/更新 content defer 不累计不升级、龄期分级边界断言；版本断言随定版同步。

## 2.2.93 — 2026-12-12

CASE 两项规则文档增量（零 schema、零脚本、零配置键）：跨工单「待验断言」闭环 + 规则/闸门/权限/状态机类评审的语义边界硬门。

- **待验断言登记与勾销**：worker 仅在回执 `summary` 声明 `待验断言：backlog:<ID>`（不写 `task_refs`）；helm/firstmate 当轮在 portfolio Backlog 登记 `[待验]` T 行，开单前 grep 拉取，验证后末列写 `已验收（YYYY-MM-DD）` 由看板自动折叠。
- **收口两类判定**：新登记单查「已登记 + 已声明」，勾销前序单才查「已勾销」，不适用写 `N/A` 留痕；缺适用项按 blocked 打回。
- **规则类评审三小节（F13 扩写）**：判定规则/过滤/闸门/权限/状态机类实现时，报告固定「业务意图（含不该拦的情况）/不变量/边界反例矩阵」，缺项不得 PASS；P2 边界放行须理由 + plan Decisions 留痕。
- **派单与模板**：规则类工单目标须含业务意图 + 不变量 + 不该拦截边界，验收断言须含边界反例矩阵；工单模板新增 `## 待验断言` 节。
- **测试**：无新增脚本；版本断言随定版同步，全量测试全绿。

## 2.2.92 — 2026-12-12

P0 首单（start-message）投递修复：首单就绪即投、未就绪与 flush 失败 fail-loud、损坏队列隔离。

- **首单就绪即投**：启动消息在会话就绪后立即投递，不再等待下一轮；未就绪超过 deadline 直接 fail-loud（记录 `reason=首单待投`），不静默丢弃。
- **flush 失败显式上报**：启动消息 flush 失败不再吞错，输出可执行恢复提示并进入待重试；损坏队列（queue-error）隔离恢复串为 `mv <queue> <queue>.corrupt-<UTC> && dispatch prompt …`。
- **文本 inflight 标记**：`_render_prompt_queue_lines` 纯文本行追加 `inflight=1`，便于值守判断首单是否在途。
- **测试**：新增 `test_p0_start_message.py`，补齐 dispatch claude 投递用例（P0 全绿，评审 PASS，回执 `20261211T222902Z-crew-reviewer-t233b-d47f4d`）。

## 2.2.91 — 2026-12-12

CTX-HANDOFF S1：交接快照成为唯一交接状态源，首报定向读取与字节预算、degraded 白名单与 fail-closed、start-helm 首报门限。

- **交接快照**：新增 `crew_handoff.py`/`crew_handoff_snapshot.py`/`crew-handoff.py`；单流 `.planning/<flow>/handoff-state.md`（≤8KB，渲染 ≤5KB），多流 `.planning/portfolio/handoff-state.md` 索引（>1 活跃流才读）；字段/条目/单项长度校验，快照为交接唯一状态源。
- **首报读取预算**：首报前 ≤2 命令，读快照 + `pending_receipts` 前 ≤3 条；多流 ≤9728B（portfolio 2048 + 快照 2048×2 + 回执 3072 + ctx 512），单流 ≤8704B，输出 ≤1KB；`handoff_read_bytes` 取实际读入字节，不自报；禁止 `--digest --boot`/history/process-index 作为首报必读。
- **degraded 与 fail-closed**：快照缺失/过期（>2h 或早于 `last_business_at`）走固定白名单（≤8KB、命令 ≤3）；`handoff-degraded.json` 以 flock+原子写按 flow 计数去重；连续 2 次或超 10 分钟仍无效 → fail-closed 停止派活并通知 Captain 重生成（S1 只观测）。
- **start-helm 与角色模板**：接手提示改为读交接快照并回 `handoff_read_bytes=<n>`；新增 `helm.ctxGate*`（S2a 30k、S3 前 interim 55k 仅告警、S3 后 40k，`off` 回滚告警）；session-pickup 剧本与三栈 helm 模板同步。
- **事件与聚合修复**：handoff 事件键支持真实 `key=value` 与空事件回退；多流 degraded 聚合 fail-closed、事件幂等。

## 2.2.90 — 2026-12-11

客户视角汇报契约接入（REPORTING-CONTRACT）与 P0 唤醒注入适配器/fail-loud：A5.4 四段映射、A5.6 四段模板、新增 A5.9 方案呈报与 F17 方案成本检查；引用同步。

- **A5 说人话四段（A5.4/A5.6）**：汇报映射为结论/对你/要你做/细节，A5.6 模板同步调整；A5.1–A5.3、A5.5、A5.7、A5.8 编号与语义不变。
- **A5.9 方案/思路呈报**：先结论与代价；必须并列最简替代+为什么不够、新增持有成本+忘了会怎样，并点名复杂度触发项；无触发项按 D4 最小改动，不把内部探索倒给 Captain。
- **F17 方案成本检查（review.md）**：feature/design 评审缺「最简替代+为什么不够+新增持有成本+触发项」记 P1；纯 bugfix/refactor/文案/配置/依赖升级/UI 调整不适用。
- **引用同步**：crew-rules/orchestration-guide/reviewer 模板的评审纪律引用统一到 F13–F17；planner 模板加 A5.9/F17；AGENTS 编排节收口原则与 reporting 边界各加一行。
- **P0 唤醒注入适配器与 fail-loud（评审返工后纳入）**：单一 `PromptAdapter` 接口（Claude/Qoder 各自实现 get_verdict/read_ctx/clear_input/runtime），guard/wake/dispatch/crew-msg 统一依赖；unknown/degraded 清空后单次注入，approval/working/blocked 硬门不变；真实清空/注入失败强提醒 + 连续 3 次升级 Captain + 未消费回执指数退避重投；ctx 解析收敛适配器内，缺行时回退 herdr/doctor。

## 2.2.89 — 2026-12-11

T233 统一唤醒决策引擎 M0–M3 + T234 progress/plan-status 通用轮转；合并点全量 `Ran 3862 tests, OK (skipped=43)`。

- **T233 统一唤醒决策引擎 M0–M3（P1）**：唤醒判定统一收口到单一决策引擎（engine-only 基线），删除各通道旧决策分支与唤醒开关/shadow/legacy 兼容层；主 wake、edge、stall、night-guard、content-fallback、dispatch-notify、crew-msg、unconsumed 等通道统一接入；补齐 lease probe、熔断/限频持久化与 dry-run 审批边界，修复短路越权。
- **T234 progress/plan-status 通用轮转（P2）**：progress 瘦身适配 CASE/通用格式（`a70789d`），新增回归测试 `test_234_progress_rotate_generic.py`。
- **REPORTING-CONTRACT 未纳入**：分支 `reporting-contract-2289` 保持独立，顺延 2.2.90。

## 2.2.88 — 2026-12-11

T230 handoff 命名扁平化与失败自愈 + T230fix 旧契约测试迁移 + T231 收件箱/plan/运行目录定期清理归档；合并点全量 `Ran 3774 tests, OK (skipped=43)`。

- **T230 handoff 命名扁平化与失败自愈（P1）**：继任名改为 `helm-<slug>-r<seq>`（seq 持久化、符合 herdr 32 字符约束、兼容旧代名）；failed 交接按 registry/config 唯一现役自愈，blocked/unknown/审批中不自愈、不关旧舵；旧 tab/pane 关闭失败入 `guard.cleanup.queue` 幂等重试 ≤3 次；首报写 `firstReportAt/firstReportSec` 与 agent-log 事件，brief 路径写 `briefFile`。
- **T230fix 旧契约测试迁移**：t102/t162/t2220 迁移到新命名与「首报完成」口径；failed 交接按 registry 三源权威继续，不可定位时保守 unknown、零关闭。
- **T231 收件箱与 plan/运行目录清理归档（P1）**：inbox 的 done/processed + 已读 + 超期回执归档 `inbox/archive/YYYYMM/`（unread/blocked/captain/pending/损坏永不归档，游标损坏 fail-safe）；`cleanup` 删除 7 天前 compose、agent-log/dispatch-log 超 50MB 保留最新 10MB；plan `--archive-done` 归档完成超期条目与单流，在途/blocked/待 Captain 不动，归档读失败中止不覆盖。

## 2.2.87 — 2026-12-11

T227 guard 日志滑动窗口/状态 TTL/外部 watchdog + T228 未消费回执唤醒聚焦门对齐 + T229 progress 单条瘦身与按月归档；合并点全量 `Ran 3733 tests, OK (skipped=43)`。

- **T227 guard 自清理 + 外部自愈（P1）**：日志 >50MB 时删最早 40MB（保留最新约 10MB，行首对齐、原子替换、不备份）；过期状态文件按 TTL 清理；新增 `--self-check` 与 watchdog 脚本/部署示例（systemd `KillMode=process`），guard 死亡可自动拉起。
- **T228 未消费回执唤醒不再以 focused 为门（P1）**：`_unconsumed_defer_reason` 对齐主通道输入区判定——输入 empty 注入；可信 content 不注入；unknown/degraded 逐方法清空复核后注入，清空失败延后并审计。
- **T229 progress rotate 单条瘦身 + 按月归档（P1）**：大条目截断至 ≤2KB 并全文归档 `progress-<YYYYMM>.md`（无损、同月追加）；受保护条目（待 Captain/未决/⏸/⚠）不截断、不归档；重复 rotate 幂等零写入。

## 2.2.86 — 2026-12-10

T221 notify 输入区判定 + T223 ctx 未知放行/排队通知去重 + T225 回执推送降噪 + T226 raamgate 下 wake 兜底与 1h 强制注入；合并点全量 `Ran 3699 tests, OK (skipped=43)`。

- **T221 notify 以输入区判定替代 focused 单门（P1）**：硬门优先且 `--force-inject` 不可绕过；focused/未知以 prompt-box verdict 为准（empty 注入，content/unknown 默认 inbox）；新增 `--force-inject` 显式注入并在 prompt-box 审计与 agent-log 留痕。
- **T223 ctx 未知放行与排队过期通知（P1）**：ctx 未知一律放行并审计（恰 40% 放行、>40% 拒绝）；排队过期通知按 sender 投递，`notification_id` 改稳定材料哈希（重复 flush 只落一条、只弹一次）；herdr 不可用按环境错误 rc=3。
- **T225 回执推送未注入通知降噪（P2）**：硬门只落 inbox；非硬门 empty 注入、content/unknown 静默落 inbox；预期忙/聚焦/草稿不发 herdr 通知；判定异常按 (target, reason) 10 分钟合并一条。
- **T226 raamgate 下 wake 兜底 + 1h 强制注入（P1）**：注入只看输入区，focused 仅审计；degraded/unknown 逐方法清空复核，失败 300–600s 短退避并升级通知；wake_pending 累计 ≥1h 强制注入（dry-run 只审计不清空/注入）。测试夹具迁移：旧假 herdr 补合法 explain/状态序号。

## 2.2.85 — 2026-12-10

T217 prompt-box 移植 + T219 guard 连续 content 强制清空注入兜底；合并点全量 `Ran 3651 tests, OK (skipped=43)`。

- **T217 qoder 输入框外内容不再误判草稿（P1）**：移植 CASE_ZHIWAN `160891b0`（源 `ef051de`，sha256 一致）。有标题边框时只判框内 body，剔除尾部状态栏行；真实草稿保护不变；skip 审计新增 `screen_sample`（尾截 ≤2KB）。
- **T219 guard 连续 content 强制清空并注入兜底（P1）**：`guard.content_streak.json` 每轮独立采样，连续 N 次 content 后清空输入并注入兜底（仅 `wake_pending` 且聚焦时累积）；先写 `guard.wake` 保底，`ctrl+a/ctrl+k` 后读屏 empty 才注入；`inject_failed` 持久化 `retry_pending` 绕过冷却重试，3 次失败暂停（TTL/episode 恢复）；仅 qodercli 生效，审计只落 preview 长度/哈希，阈值/重试/窗口可配置。终验整改：retry 轮直重试、兜底成功将 helm 回执标 done、handoff/helm-missing 早退清 streak。

## 2.2.84 — 2026-12-09

T215 prompt-box 唤醒误挡修复 + T216 叫醒首行时间；合并点全量 `Ran 3618 tests, OK (skipped=43)`。

- **T215 prompt-box 输入行/占位符识别修复（P1）**：移植 CASE_ZHIWAN `c58cd746`。qoder 输入框下边框滚出可见区、状态栏位于输入行下方时，degraded 交叉校验会取到提示区而误判 content，末行判定在末行是状态栏时死锁；改为尾部窗口定位输入行（`❯`/`*`/`>`）优先判空、边框口径回退，占位符匹配两侧空白归一（含 NBSP/全角空格）。真实草稿或无法判定仍不注入。
- **T216 guard 叫醒首行带本次唤醒时间（P1）**：聚合叫醒首行改为 `guard 叫醒：MM-DD HH:mm · N 分钟聚合 M 条事件`，事件行与缓冲结构不变。

## 2.2.83 — 2026-12-08

T210 prompt-box 判定 + T211 失败必须响；合并点全量 `Ran 3600 tests, OK (skipped=43)`。

- **T210 prompt-box 按 agent 类型判定并支持降级（P1）**：manifest_version 只记 audit，不参与放行/拒绝；explain 缺失或未知 agent 类型改走读屏降级（边框内 body / 末行标记），兼容 qodercli `*` 输入标记、带标题边框与占位文案；失焦 pane 维持直接注入，聚焦不可判定安全延后；降级前补 state/visible 硬门（非 idle/blocker/working 一律 defer），末行兜底仅限无边框 + idle + 无菜单/审批提示。
- **T211 更新/升级失败必须响（P1）**：`update-all` 更新失败默认非零 + FAIL 汇总，回退仅 `--allow-cache-fallback` 并标注缓存版本，安装后逐技能核版本；`init --check` 受管脚本漂移一律 FAIL（path / 期望与实际 hash / 修复命令）；`upgrade` 输出实际与期望 hash，复核失败带 FAIL；`release-check` fail 逐条列出，`--waive` 显式豁免留痕，未知 id rc=2；版本核验零项/缺失版本判失败，仅 dry-run 豁免。
- **复核收尾**：两处过期断言对齐硬 FAIL 新行为（`init --check` 修复命令串、同版本本地漂移 rc≠0）；不回退 T211 硬 FAIL。

## 2.2.82 — 2026-12-08

T207 派单纯度 + T208 去 notify + T209 叫醒投递；合并点全量 `Ran 3569 tests, OK (skipped=43)`。

- **T207 派单只写目标+真源指针（P0）**：D2/工单模板/三栈 helm 禁写实现方式与结论式做法（附 ic_auth 反例）；builder/runner/scout 红线优先 blocked；preflight 新增 `ticket_wording` warn（关键词可配、可关）。
- **T208 叫醒统一 inject（P1）**：`DEFAULT_WAKE_MODE=interrupt`；notify/silent 旧值与非法值迁移为 interrupt；移除 30 分钟兜底与 notify 档。
- **T209 叫醒投递（P1）**：注入附 ≤2KB 回执摘要（`guard.wakeDigest` 可关）；按 receipt_id 去重；安全门延后保留 pending 每轮重试、无冷却；defer 日志 10 分钟节流。
- **复核 P2**：恢复 FB-023「每动作1条，notify即止」；helm 组合 ≤10240B 且余量 ≥100B；`ticket.md` 标题只留标识。

## 2.2.81 — 2026-12-08

T205 guard.wake/未读计数 + T203 复核 P2 收尾；合并点全量 `Ran 3556 tests, OK (skipped=43)`。

- **T205 guard.wake 旧文案与未读计数（P1）**：未读集合变化/清空时重写或删除 helm 回执类 `guard.wake`；preflight/boot 不展示过期 wake 旧正文（保留 generated_at 与过期标注）。未读 done 计数只认 `to=现役 helm`（复用 `resolve_recipient_names`），排除 `from=自己` 与旧代际 helm 名；silent/notify 升级文案标注口径。
- **T203 复核 P2 收尾（P2）**：`plan_checks` 阶段标题（如 `### Phase 8: 规则补强`）不再误报规则正文；`plan-status` 裸 hex 不再当 commit 凭据（需 `commit/receipt` 前缀或提交上下文）；`dispatch.py reuse` ctx 未知保留候选并标注 fail-closed 放行参数、`_reuse_busy` 异常留痕；boot 先 clip 后标注、截断保留指针；补三类边界测试。
- **发布维护**：`premerge_baseline.json` 按 2.2.80 现状刷新（本版未压缩代码；共 13 项，主要文件 cap 见证据）。

## 2.2.80 — 2026-12-07

T204 handoff/registry 权威分层 + helm 交接成本收敛（FB-136）；按文件全量 `Ran 3534 tests, failed=0`（`/tmp/release2280_perfile_summary.txt`）。

- **T204-A 读侧权威分层（P0）**：reaper 在 `phase=done` 且 registry 唯一最新 helm 时以 registry 为权威（`source=registry:<name>`，`handoff_stale` 留痕）；started/warn 冲突仍保守 unknown；新增 `--assume-current-helm`（校验 `role=helm`，非法即 unknown 且不产生关闭动作）。
- **T204-B 冲突仍回收（P0）**：unknown 不再整段跳过，仅回收 `done/closed` 旧 helm；`handoff.new` 纳入旧 helm 候选；working/blocked/idle 不动。
- **T204-C 写侧自愈（P1）**：guard 周期内 done 后连续 ≥2 轮发现 registry 前进才改写 handoff，显式写空 `newTab`/`newPane`，保持单写者。
- **T204-D 门禁（P1）**：doctor 新增 `handoff.registry` 一致性检查（不一致 warn + 排查命令）。
- **T204-E 交接成本收敛（P1）**：preflight/pane-audit `--summary`（≤2KB，截断后缀计入预算）、`crew-read.py handoff --with-boot`、guard.log 嵌 JSON ≤500 字符截断、helm 模板收敛口径并守住 10KB 门禁。

## 2.2.79 — 2026-12-07

T200/T201/T202；合并点全量 `Ran 3520 tests, OK (skipped=43)`。

- **T201 既有流程索引/派单前置/plan 边界**：digest/BOOT 固定「既有流程索引」段（`.planning/portfolio/process-index.md`，≤2KB 超限只给指针）；preflight 对调研/评估类缺「已查既有流程」warn/enforce 拒派；plan 只写状态/决策/待办，preflight `plan_boundary` warn；在途凭据缺失标「待识别」。
- **T200 P2 收尾**：guard 泛化分支排除发送方、多实例按实例去重唤醒；firstmate registry 缺 role 回退名字推导并显式告警；收件人解析缓存消除每条回执 git 子进程；组合产物体积口径统一 `composed_body_bytes`（不含 frontmatter）。
- **T202 工位复用/评审循环**：新增 `dispatch.py reuse --task <id> [--role] [--json]`（只提示不自动发送，≤2KB；r2 后缀归一、角色/在途/占用/ctx/同项目过滤）；reviewer 元数据 `lifecycle: review-loop`，一次评审任务＝同一 artefact 连续 rounds，r2/r3 复用同一工位到 PASS。

## 2.2.78 — 2026-12-07

T199 泛化收件人统一解析 + T198 P2 收尾；合并点全量 `Ran 3495 tests, OK (skipped=43)`。

- **T199 泛化收件人（FB-020/T24）**：`crew_identity.resolve_recipient_names` 为唯一解析——`to=helm` 解析为配置 `helm.agentName` + 注册表 `role=helm`，`to=firstmate` 解析为注册表 `role=firstmate`，具体实例名原样；`crew-msg.py ls --unread` 与 guard 未读/归属同源，mark-read 后 guard 停止，不双计不漏读。
- **T198 P2 收尾**：flush `--force` 命中 `seen` 的行为用例（投递并记 `dedupe-force`）；T197 证据提交对齐实际分支；共享模板恢复「并留证据」；helm/firstmate 组合产物留 ≥100B 余量并加 `test_t182` 门禁；preflight 分析提示改行为测试。

## 2.2.77 — 2026-12-07

T196 总舵调查边界与诊断任务派单（FB-128）+ T197 首报窗口/flush 去重 P0 修复（FB-129）；合并点全量 `Ran 3486 tests, OK (skipped=43)`。

- **T196 调查边界（FB-128）**：helm 模板限制入口确认 ≤2 条；跨 ≥2 系统/多源取证转 worker 诊断任务，工单写目标/验收断言/证据/成本/停手，总舵只聚合上抛；D10、G5、派单前置剧本、preflight 提示同步；项目 helm 覆盖层压缩至三栈组合产物 ≤10240B。
- **T197 队列 P0（FB-129）**：首报判定按 start 时间簇与首报 ok 比较，末行 baseRef 不再误判 pending；flush `seen` 只收实际送达，排除 start-message/enqueue/queued，支持 `--force`；新增 `test_t197_prompt_flush` 4 例。

## 2.2.76 — 2026-12-06

T195 新舵/新会话历史感知（`b7e88d3` + 模板回归修复 `175f062`）；合并点全量 `Ran 3476 tests, OK (skipped=43)`。

- **`crew-read.py history`**：按关键词查历史（commits/工单 plan/回执），默认 ≤2KB，`--all` 展开；git 走 argv 无 shell、30s 超时、跳过 >512KB plan；无命中提示「未命中不等于未开发」。
- **模板/剧本**：helm、firstmate 组合产物加「接手/新会话首报前跑 history，未查不得断言」；`session-pickup` Phase 1 增必读步骤。
- **preflight/doctor**：首报前未见 history → preflight warn（`history.pickupWarn=false` 可关）；doctor `history.pickup` 对 72h 内最新 handoff 首报 warn。
- **回归修复**：T195 压缩模板改措辞致 69 测试红；恢复原措辞，仅删未引用冗余，保组合 ≤10KB（qoder/helm 10235B）。
- **测试**：新增 `test_t195_history` 14 例；全量 3476 OK。

## 2.2.75 — 2026-12-06

T189 AGENTS 自动接入 + 规则批 T190/T194/T188/T193（合并 `c1db345` + 压缩 `57cbaa2`/`03ef7e7`）；合并点全量 `Ran 3462 tests, OK (skipped=43)`。

- **T189 AGENTS 自动接入**：项目 AGENTS 无受管标记时，init 自动追加独立编排引用文件（`docs/crew/AGENTS-orchestration.md`），零手动、重复执行幂等，不覆盖项目自有内容。
- **T190 编排查询入口收口**：helm/firstmate 硬规则「编排查询只用 crew-* 入口」，禁止临时 python/内联脚本遍历 inbox/plan/agent-log；preflight 对内联查询 warn；默认摘要 ≤2KB。
- **T194 派单端到端与原子启动**：工单默认端到端，仅业务变更/新增授权/轮次到顶 blocked；`dispatch.py start --message-file` 一次完成启动+首单入队，首报后 guard 自动重投；start 路径与 prompt 一致补 claim/读取预算。
- **T188 评审范围**：两轴评审不逐条审 test 文件，保留反凑数底线（无断言、只测 mock、复制实现）。
- **T193 评审工位复用**：同一评审对象 ≤3 轮保留 reviewer 工位；容量告警先回收 one-shot builder/runner。
- **合并点修复**：T182 10KB 余量压缩——T190 规则并入读入口行，T193/T194 保留在 `review.md`/`dispatch-preflight.md`；qoder helm/firstmate 组合产物压至 10240B，阈值未改。

## 2.2.74 — 2026-12-06

T191 回执 4096B 硬上限 + T192 派单读取预算与全角色去强制启动读（合并 `fe85818`，含 `523af7f`/`1479777`/`81aa8d0`/`fe85818`）；合并点全量见 `.planning/release-2274/evidence/full-tests-final.log`。

- **T191 回执 4096B 硬上限（FB-123）**：`crew-msg.py write` 对回执正文实施 4096B 硬上限，超限拒收并给出压缩指引；回执模板与写入纪律同步回灌规范源，避免长回执撑爆工位上下文。
- **T192 派单读取预算（FB-124）**：dispatch 给 worker 的 prompt 默认附 ≤300B 读取预算块（文件数/命令数/开工前 ctx 阈值，`--no-read-budget` 或 `dispatch.readBudget=false` 关闭，message 正文不变）；`crew-preflight.py --ticket` 校验执行/复核工单的读取预算，缺项 warn、enforce 拒派。
- **T192 全角色去强制启动读（FB-124）**：全角色模板与运行时模板清理强制启动整读指令，改为以工单为入口按需定向读取；guard 增 `guard.preEditCtxWarn`（默认 0.40），开工前 ctx 达线按 pane 去重通知 helm（含 agent/pane/ctx）；启动摘要与项目 CLAUDE 同步。
- **合并点修复**：恢复 T192 清理误删的必要规则句子（guard 交接、未落盘决策、合并/清理授权、闸门字段、本流交接、pane-audit），旧断言适配新口径；10KB 组合产物以删重复抵消新增。

## 2.2.73 — 2026-12-06

T182 启动上下文瘦身 + T187 读入口脚本化 + T181/T183–T186 规则批（合并 `f97689b`）；合并点全量见 `.planning/release-2273/evidence/12-full-tests-final.log`（初次 Ran 3421 红 30F+2E，修复打包/夹具/模板口径后最终 **Ran 3421 tests, OK (skipped=43)**）。

- **T182 启动上下文瘦身**：角色基类压缩为动作清单+判据+指针，三栈 helm/firstmate 组合产物 ≤10KB；BOOT `--digest --boot` 独立预算 ≤4KB；doctor 增 10KB 组合产物 / CONTEXT 3KB / AGENTS 受管块 6KB 阈值；新增 `role-context-slimming.md` 迁移剧本与体积断言。
- **T187 读入口脚本化**：新增 `crew-read.py`（role/rule/receipt/evidence/agents/task 摘要与 `--section` 原文）；启动摘要、首报免查 inbox、直读告警、长输出按字节封顶；`crew-msg.py ls`/`handoff` 输出裁剪。
- **T181/T183–T186 规则批**：T181 工单必填成本上限（轮次 ≤3/时长/工位数/token）与 preflight 校验，修复超 3 轮放弃；T183 删除「无根因不派活」，改为 builder 未找到根因不得改码；T184 `crew-read.py handoff` ≤2KB 交接包与 `crew-msg.py digest` ≤2KB 批量核收；T185 `crew_taskstate.py` 任务状态表 + dispatch prompt/notify 发送前查重；T186 `crew_evidence.py` 证据指针校验（空/公式化/非法拒收、重复去重）；全员编排问题上报（船员/planner/reviewer/runner/scout 与 helm 汇总）接线。
- **T192 worker 开工读取预算（FB-124）**：dispatch 给 worker 的 prompt 默认附 ≤300B 读取预算块（`--no-read-budget` / `dispatch.readBudget=false` 关闭，message 正文不变）；`crew-preflight.py --ticket` 校验执行/复核工单 `读取预算`（文件数/命令数/开工前 ctx 阈值，缺项 warn、enforce 拒派）；guard 增 `guard.preEditCtxWarn`（默认 0.40），开工前 ctx 达线按 pane 去重通知 helm（含 agent/pane/ctx）；全角色模板与运行时模板清理强制启动整读指令，改为以工单为入口按需定向读取；项目 CLAUDE 与启动摘要同步。
- **合并点修复**：`SCRIPT_MANIFEST` 补登 `crew_evidence.py`/`crew_taskstate.py`（此前安装后 `ModuleNotFoundError`）；模板正文去工单号并恢复 T182/T187 压缩时丢失的既有断言关键词（经济档升档判断权、首报不等待二次确认、跨项目通知 inbox/ack、worktree 清理口径、`--message-file <file>`）；规则文档客户名脱敏；T170 B1 夹具补成本上限。

## 2.2.72 — 2026-12-05

T176 效率机制 + T178 premerge 基线 + T179 审查分级/生效自查 + T180 派单红线（合并 `c1e9cec`）；合并点全量见 `.planning/release-2272/evidence/19-full-tests-final.log`（Ran 3352 tests，OK，skipped=43）。

- **T176 效率机制**：guard 叫醒聚合（`wakeDigestMinutes` 默认 5 分钟、0=关闭；blocked/审批即时并清空缓冲）、dispatch done 即时转换与同 task 投递去重、`crew-msg` ack 自动标读、`plan-status --write` 终态回填、`crew-msg write --ticket`、compose 快照保留策略（dry-run 默认）；规则项：批次授权/brief 精简/工位复用/合并点分工/同批汇总。
- **T178 premerge 长度门基线**：`premerge_baseline.json` 冻结 13 项既有超限（cap=现状），新增长度仍按 1000/80 拦；`premerge_check.py --init-baseline` 一次性生成；基线随技能安装副本分发（T178 残余）。
- **T179 审查分级/生效自查**：review.md 两轴审查按影响面分流（feature/流程规则→两轴+设计；纯小改只核 diff+定向证据，D7 五类仍对抗）；reviewer 三栈 Spec 轴条件化；dispatch D1 当前状态、D10 生效自查；ticket/preflight/runner/builder 同步；`crew-preflight --ticket` 读取 `change_type`（缺失/非法/feature 误标 warn）。
- **T180 派单红线**：重复/无意义/低收益派单=P0 进 R5 分诊；dispatch/helm/firstmate/review/plan-discipline/firstmate-dispatch 增派单前自检；禁止无意义等待与安全闸门（红线除外）。
- **合并点修复**：三处 guard 测试夹具补 `wakeDigestMinutes: 0`（恢复 T176 声明的原行为）；六份角色模板删除正文工单号标注。

## 2.2.71 — 2026-12-05

T175 派单时机与合批策略（合并 `74f3283`）；合并点全量见 `.planning/release-2271/evidence/10-full-tests.log`（Ran 3274 tests，OK）。

- **T175 派单时机与合批**：D10 新增子条——三分流（P0/安全数据红线/不可逆/Captain「现在就做」立即派；关键决策先 D7 后派；其余默认攒批）、合批触发（同源/同文件同模块/同窗口非 P0）、不合批（关键决策/依赖顺序/跨客户仓/P0/改动冲突）、关批口径（空闲直派；有工位在跑时开 10 分钟窗口，中间新增问题自动合批判断，到点即动手）、批次形态（一个 worktree + 一份设计 + 一个工单多 ref + 一次评审 + 一次合并点全量 + 一次发布，plan 记 `batch:<日期>-<主题>`，默认代决可叫停；非安全/非阻断 P1 攒批）；技能层与项目层 `dispatch-preflight.md` Phase 2/4 按新口径同步；`ticket.md` 行内嵌「批次」字段（保持 15/19 行）；新增 `test_t175_batch_dispatch`。

## 2.2.70 — 2026-12-04

T170 B1 + T173 + T174（合并 `3d30223`、`9c92075`）；合并点全量见 `/tmp/2269_2270_final_full.log`（Ran 3270 tests，OK）。

- **T170 B1 任务范围预检**：`crew-preflight.py --ticket` 新增第 12 项 `task_scope`（任务类型/固定输入/停手；执行类缺项、复核类缺评审 commit、非法类型不通过；默认 warn，`preflight.taskScope.mode=enforce` 时 rc=1；旧工单缺类型只告警；默认文本可见修复提示；`--json` 加 `task_scope`）；helm/firstmate 动作清单、dispatch D10、parallel-worktree、两层 dispatch-preflight Phase 2 接线——所有执行类工单派前跑，rc≠0 不派。
- **T173 复评口径**：review.md 阶段口径、D10、ticket 模板、firstmate-dispatch §2、两层 preflight Phase 2 补「复评/复审只做定向检查、不跑全量；验证 gate 本身改标分析类并给 timebox」。
- **T174 premerge 静态门**：新增 `scripts/premerge_check.py` 四门（切片长度、规则索引同步含 ticket.slim、受影响测试、lint 三模式；rc 0/1/2、`--json`）+ 测试 + parallel-worktree 一行。

## 2.2.69 — 2026-12-04

T170 A 档 + T171 + T172（合并 `f68a23c`、`9f2a86d`）；合并点全量见 `.planning/release-2269/`。

- **T170 A 档派单分类**：新增 D10（决策/分析/执行/复核去向、执行类固定输入与停手条件、数据安全脱敏）；D2 统一「可改范围」；preflight Phase 2 勾选；ticket 逐行嵌入任务类型/固定输入/证据字段；runner/helm/firstmate/reviewer 与 firstmate-dispatch/herdr-cheatsheet 同步。
- **T171 按改动类型验证证据**：VR5 子节（场景→证据映射、VR1 三档层级、反凑数锚 F8）；三栈 builder 去无条件 TDD；reviewer 按类型核证据；`crew-msg.py` 新增 `--change-type/--evidence-type/--evidence-level`，`receipt_gate.py` 新增 `receiptGate.workFields.mode`（默认 warn，可 enforce）；`ticket.md`/`receipts.md` 文档化英文 ID + 中文映射。
- **T172 guard 假阳性**：`_worker_receipt_state` 首条回执仅对「review + completion=complete + 评审 commit」走工作回执判据，其余报告类/无 commit 首报维持首报语义。

## 2.2.68 — 2026-12-04

T169 / FB-106 firstmate ctx 覆盖（切片 `587e1f8`，合并 `596a3c1`）；合并点全量见 `.planning/release-2268/`。

- **firstmate ctx 覆盖**：guard `_scan_worker_ctx` 纳入 firstmate（跳过名单只留 helm），阈值读 `helm.ctxWarn/ctxHandoff`（A 案，`>=` 语义、等值先判 handoff）；告警写独立 `kind=firstmate_ctx`，`_record_ctx_success` 增 kinds 参数，降到阈值下清除（P1-B）；`_build_reason` 按角色分句，唤醒正文仍一句话（T86）。
- **dispatch ctx 门**：`check_worker_ctx` 对 firstmate 读 ctx 并按 helm 阈值拒派（role-aware 文案：停止接新切片→收口→交接/换副舵，不含 worker 的 compact/重建语义）；ctx 未知放行 + agent-log 留痕（worker 保持 fail-closed）；阈值经 `crew_config` 合并默认并按 guard 口径校验。
- **文档**：`references/dispatch.md`、`templates/playbooks/dispatch-preflight.md`、`templates/agents/_shared/firstmate.body.md`、`templates/agents/opencode/firstmate.md` 同步；正式交接通道 `crew-msg --via herdr` 与回退语义写清。
- **测试**：`test_2228_t69_ctx_gate` 改写 firstmate 豁免用例为扫描/门/生命周期用例，保留 worker 与 helm 既有断言。

## 2.2.67 — 2026-12-04

T168 T167 评审 P2 收尾（切片 `ee64bcd`，合并 `821de8c`）；合并点全量见 `.planning/release-2267/evidence/10/11`。

- **文档口径对齐**：`--help`、`herdr-cheatsheet` §6、`orchestration-core` W5 三处统一为「同工位、同 task 且回执 ts 不早于消息 ts」的回执，与 `_receipt_matches` 实现一致；模块 docstring、skip 原因与测试头注释同步。
- **mkdir 受控分型**：`_apply_candidates` 的队列目录准备失败改抛 `QueueCleanupError`，入口 rc=1、stderr 可读提示、零动作（不归档/不删登记/不写审计），不再 traceback；`--help` 退出码说明区分受控 I/O 错误与逐候选归档失败（rc=0/actions=failed）。
- **测试**：新增只读 crew-dir 零动作与入口 rc=1 无 traceback 用例，两处 chmod 用例按仓库惯例跳过 root；`test_t164_queue_cleanup` 34 例。
- **评审 P2 追认**：测试 root 跳过、help 退出码精确口径、测试头注释同 task 表述三项随本次发布修复。

## 2.2.66 — 2026-12-04

T167 crew-reaper 拆分 + T164 复审 P2 收尾（切片 `2466df1`，合并 `460d5b8`）；合并点全量见 `.planning/release-2266/evidence/10/11`。

- **T167 reaper 拆分**：`crew-reaper.py` 由 1142 行按领域拆为入口 + `crew_reaper_common/sources/helm/reconcile/report/execute` 六个模块，全部 ≤1000 行、单函数 ≤80 行；CLI/JSON/退出码与拆分前一致，入口保留旧公共名兼容。
- **T164 复审 P2 收尾**：队列清理归档/删锁失败与「队列锁忙」分型上报，失败时保留登记与已移动文件；`--help`、`herdr-cheatsheet` §6、`orchestration-core` W5 补「回执 ts 不早于消息 ts」。
- **打包**：六个新模块登记 `SCRIPT_MANIFEST`；受管清单计数断言 49→55。
- **测试**：新增 `test_t167_reaper_split` 12 例（行数/依赖方向/独立导入/入口再导出/CLI/文档/清单）；`test_t164_queue_cleanup` 增归档失败用例（32 例）。

## 2.2.65 — 2026-12-03

T164 清理批（FB-066 + FB-105；切片 `ca5da84`/`77c0b46`，合并 `53c1586`，发布打包补登 `7e3766d`）；合并点全量见 `.planning/release-2265/evidence/10/11`。

- **FB-066 无人值守 shell 规则**：三栈 6 个非总舵角色（shared/opencode）与派单模板明确「禁止 shell `rm`/`mv`，改用 `os.remove`/`shutil.rmtree` 删除、`os.rename`（同盘）/`shutil.move`（跨盘）移动」，避免无人值守工位停在人工确认。
- **FB-105 队列残留核销**：`crew-reaper.py --cleanup-queues`（默认 dry-run，`--apply` 才动作）——agent 与 registry pane 均不可达、非 helm、inflight 无存活 owner、队列消息全部过期或已有同工位且不早于消息时间的回执时，才归档 `prompt-queue` 残留、删除失效 dispatch 登记并追写 `queue-cleanup.log.jsonl`；新增 `crew_queue_cleanup.py`（已登记 SCRIPT_MANIFEST）。
- **测试**：`test_t164_queue_cleanup` 31 例（判定正反例、apply/幂等、锁忙 rc=3、文本报告、结构非法、打包登记、三栈模板）。
- **文档**：`herdr-cheatsheet` §6 与 `orchestration-core` W5 补核销 SOP；设计/证据在 `docs/evidence/t164/`。

## 2.2.64 — 2026-12-03

T163 旧格式 handoff 失败自愈（切片 `52b4b90`/`283c5a7`，合并 `bf85aa4`）；合并点全量 3131 tests OK / rc=0（unittest 581.261s；pytest 3131 passed + 2072 subtests 610.96s）。

- **T163 旧格式交接自愈**：`_continue_handoff_wait` 重建 base 时补 `startedAt`（优先原值，缺失回退旧 `time`）；升级前无 `startedAt` 的旧格式 handoff 等待失败后仍保留交接起始时刻，继任首报落在起始与失败之间即自愈 `done/ok`，不再需要人工改文件。
- **测试**：新增旧格式正例「started→failed→首报回执自愈」与反向用例「失败后继任无回执仍 failed」；`test_t162_handoff_idle` 18 例。

## 2.2.63 — 2026-12-03

T162 guard 交接等待接受首报回执、idle 容忍与 failed 恢复（切片 `749cc26`/`6128ee9`/`bd7b8ac`，合并 `73c4c69`）；合并点全量 3129 tests OK / rc=0（unittest 588.683s；pytest 3129 passed + 2072 subtests 625.44s）。

- **T162 交接等待不误判（FB-104）**：就绪判定新增 inbox 首报回执证据（`from=继任` 的 done 回执或带 `handoff_read_bytes`，按 `startedAt` 过滤旧回执）；idle 属可达不累计失败轮次，仅 missing/blocked/unknown 连续 3 轮 failed；blocked 回执/继任不据此关闭旧舵。
- **failed 恢复**：继任已有首报回执 → 自愈 done/ok（`recoveredAt`）并复位 `handoff_attempted`；首报等待失败且失败继任已消失时按 config helm 有界重试（≤2 次）；失败继任仍在册时保留现场不新建；idle 无首报 15 轮提醒人工。
- **测试与去重**：新增 `test_t162_handoff_idle`（16 例，含 r2 反例）；时间解析复用 `crew_util.parse_iso_epoch`，移除本地重复实现。

## 2.2.62 — 2026-12-03

T161 看板「agent 待办」计数 canonical 化 + 排队词表统一（切片 `6636a6c` / `1baf7aa` / `fc026f0`，合并 `88a8c74`）；合并点全量 3113 tests OK / rc=0。

- **T161 agent 待办计数 canonical 化（FB-103）**：`plan_board` 与 `plan-status --selftest` 共用 `_agent_todo_rows`，经 `backlog_doc.classify_status` + 新增 `bucket_of` 只计 pending/queued 桶；done/accepted 优先、描述列 ⏸ 不参与。未知 ⏸（`paused(scheduled)` 且 `is_queued_or_scheduled=False`，如「⏸ 视情况」）归待 Captain 单侧、不双计。真实仓 agent 待办 150→1。
- **排队词表统一（T160 r3 P2-1）**：`SCHEDULED_MARKS` 补口语变体 `等排期/等窗口/等批`；`is_queued_or_scheduled` 与 guard `_pause_subclass` 对齐（外部/Captain 措辞优先），`等批准/等批示/等批复` 归 Captain 侧，不被「等批」前缀吞掉。
- **测试与文档**：新增 `test_t161_agent_todo_count`（10 例）；guard/plan-status 词表注释与 `references/orchestration-core.md` G3 同步。

## 2.2.61 — 2026-12-03

T160 plan-status「待 Captain」汇总误匹配修复（切片 `aa143ac` / `4f1b7c4` / `b9bfee4`，合并 `9176aab`）；合并点全量 3103 tests OK / rc=0。

- **T160 待 Captain 判定收敛**：`plan-status.py` 待 Captain 汇总只看状态列（末列），done/accepted 优先，描述文本里的 ⏸ 不再误报（T44/T63 实况）；C 前缀非终态、状态列含 ⏸ 且非排队/定时入选。`backlog_doc.py` 新增 `classify_status` / `is_queued_or_scheduled`，`等 Captain/等拍板/待定/待审批/待决策/待确认` 归 Captain 侧，排队/定时由 `SCHEDULED_MARKS` 明确命中；guard 桶语义不变（上述 hint 行 scheduled→external，均不计 pending、不触发即时叫醒）。
- **测试与文档**：新增 `test_t160_captain_match`（15 例）；`test_plan_status_chain` / `test_2216_t44_brief_lint` 夹具按状态列口径校正；`test_2235_w1_backlog_doc` 词表用例同步。

## 2.2.60 — 2026-12-03

T159 清理工具 pane-cwd 回退加固（切片 `16a3ed4` / `537501c` / `b9d261f`，合并 `49fd442`）；合并点全量 3088 tests OK / rc=0。

- **T159 pane-cwd 回退加固**：`worktree-watch.py --cleanup` 只有 workspace `worktree.checkout_path` 指向候选树时才认定占用并正常处置；无此绑定时即使 pane cwd 落在树内也按 unknown 跳过，不再关闭工作区，避免共享工作区（如舵区）被整区误关。`skip_reason` 带出 workspace_id / pane_id / cwd / checkout_path 实际值，便于定位冲突来源。
- **测试与文档**：新增 3 例回归（checkout_path 指向候选树正常处置、无绑定 pane-cwd 命中跳过不关区、含舵区 pane 不误关）；`references/parallel-worktree.md` 同步「pane-cwd 回退需工作区专属」口径；证据 `docs/evidence/t159/20261203-t159.md`。

## 2.2.59 — 2026-12-03

T158 worktree-watch 按职责拆分（切片 `217bd72` / `922b141` / `03090c8`，合并 `c15dd55`）；合并点全量 3085 tests OK / rc=0。

- **T158 worktree-watch 按职责拆分**：1471 行单文件按领域拆为 `worktree_common.py`（git/sidecar 原语）、`worktree_herdr.py`（herdr 现场感知）、`worktree_status.py`（只读检查/状态/监控）、`worktree_cleanup.py`（核销与清理执行）；`worktree-watch.py` 退化为 CLI 薄壳并保留 sidecar 兼容再导出。CLI 参数、输出字段、退出码与 sidecar 语义零变化（7 个只读命令真实仓新旧输出逐字一致，`--help` sha256 一致）。4 个新模块同步登记 `SCRIPT_MANIFEST`，新增安装模拟回归（按清单复制到临时目录后 `--help`/`--status`/dispatch 路径加载均可用）与受管脚本本地 import 全量扫描。

## 2.2.58 — 2026-12-03

T157 分支删除缺陷修复（切片 `b8202bb` / 合并 `85faa99`）；合并点全量 3075 tests OK / rc=0。

- **分支删除按基线复核**：`--cleanup --apply` 删除分支前用 `git merge-base --is-ancestor <branch> <base>` 复核，通过后用 `git branch -D`（校验后删除，非盲 force）。修复主 checkout 在 master、base=crew-v2 时已合入分支被 `git branch -d` 误拒（真实运行 rc=1）。
- **同类收口**：worktree 删除、stale prune 与无 worktree 的独立分支删除统一走同一复核+删除路径。
- **文档**：parallel-worktree / herdr-cheatsheet / release 剧本同步「`-D` 仅在 ancestor 校验后使用」。
- **合并点全量**：3075 tests OK / rc=0（586s）；静态检查 lint/purity/links 与函数长度 OK。

## 2.2.57 — 2026-12-03

T157（worktree 清理自动化，herdr 工作区感知；切片 `7c5939a` / 合并 `1475459`）；合并点全量 3071 tests OK / rc=0。

- **T157 worktree 清理自动化**：`worktree-watch.py --cleanup --apply` 先关空闲 herdr 工作区，再删已合入 worktree/分支（非 force）；前置判定分支已合入基线/树干净/无独有提交；工作区内 `working`/`blocked`/`unknown` 与 herdr 状态未知一律保守跳过；保护 `master`/`main`/`backup/*` 与当前树/基线树；`--dry-run` 只报动作与 `would_prune`、不写盘；herdr 未安装默认 fail-closed，显式 `--assume-no-herdr` 才放行。
- **发布流程**：release.md Phase 2 固化「合并后 worktree 清理」；WT5 与 herdr 手册同步清理口径。
- **合并点全量**：3071 tests OK / rc=0（585s）；静态检查 lint/purity/links 与函数长度 OK。

## 2.2.56 — 2026-12-03

T156（worktree 清理不再需授权 + 评审返工，切片 `71afe4b` / 合并 `5189e5c` / 合并点修复 `3b11dfe`）；合并点全量 3050 tests OK / rc=0。

- **T156 worktree 清理不再需授权**：按 Captain 2026-12-03 口令，全仓删除「worktree/分支清理须 Captain 授权/同意」类文案，改为「worktree/分支清理由总舵/大副按流程执行」；数据删除/清理（含客户数据）仍须 Captain 授权，泛化不可逆条款同步为「不可逆/对外动作（推送、删除数据、对外发布等）须 Captain 授权」；`captainDecisions` 默认清单移除「worktree 清理」；`auth-copy-cleanup` 剧本扩扫描面并加两态防回退断言。
- **合并点全量**：3050 tests OK / rc=0（587s）；静态检查 lint/purity/links 与函数长度 OK。

## 2.2.55 — 2026-12-02

T155（发布剧本固化项目验证技能版本行同步，切片 `8241e64` / 合并 `baedc4e`）；合并点全量 3043 tests OK / rc=0。

- **T155 发布剧本固化**：`templates/playbooks/release.md` Phase 5 在「项目侧使用指南版本行」步骤旁新增「项目验证技能版本行随定版同步」——项目验证技能 `features/*.md`（含 README）的「适用版本」随定版更新，以 `doctor.py --only verify.version` 复核；`test_2213_playbooks.py` 补断言，防止同类版本行漂移再次漏更。
- **项目验证技能版本行补齐**：项目验证技能 24 篇版本行由 2.2.50 同步至 2.2.54，本次随发布继续同步至 2.2.55；项目 `doctor verify.version` 由 warn 转 pass。
- **合并点全量**：3043 tests OK / rc=0（608s）。

## 2.2.54 — 2026-12-02

T67（qoder 审批数据链迁移到 segment 事件，切片 `abca09e` / 合并 `d13611f`）+ T154（非总舵角色禁用交互式选择框，遇阻走 blocked 回执，切片 `eb01f80` / 合并 `70b5564`）；合并点全量 3042 tests OK / rc=0。

- **T67 审批检测迁 segment**：`crew_approvals.py` 解析 qoder segment 的 `permission.requested` / `permission.resolved`，按 `tool_call_id` + `seq/ts` 配对；segment 有权限事件即以其为准，无事件/不可读回退旧 `[permission-ask]` 日志；缺 session 时按 pid → run_id → 同名 segment 解析；CLI 支持 `.jsonl` 段文件。新增 10 用例与脱敏夹具；既有审批回归全绿。
- **T154 消灭交互式选择框**：三运行时六角色提示词新增硬规则——禁止交互式选择框/提问工具/「请确认后继续」式等待；需要人工决策/授权/权限时立即停止，按 `blocked` 回执（`--missing` 写清事实/授权/数据/环境）上报总舵。claude 非 helm 角色 `disallowedTools` 增 `AskUserQuestion`，`dispatch.py` 经 `--disallowedTools` 下发到交互工位；helm 保留提问。评审 P2 小修：非 helm 旧「确有不明确」句清零，补齐停滞重投话术断言。
- **合并点全量**：3042 tests OK / rc=0（608s）。

## 2.2.53 — 2026-12-01

T152（发布剧本同步项目侧使用指南版本行）（切片 `4c5bec6`，合并 `c904f97`，合并点全量 3016 passed / 1979 subtests / rc=0）。

- **发布剧本补步骤**：`release.md` Phase 5 新增「项目侧使用指南版本行随定版同步」——`docs/crew/使用指南-新增技能与编排.md` 顶部「适用版本」一行改为本次版本，随项目发布提交；`test_s6_docs_slim` 在下一合并点校验一致（FB-099，2.2.51 漏更教训）。
- **防回退断言**：`test_2213_playbooks` 增真断言，该步骤不得从「项目升级与体检」Phase 移除。
- **合并点全量**：pytest 3016 passed / 1979 subtests / rc=0。

## 2.2.52 — 2026-12-01

T151（发布收口回填 backlog + lint 回填提醒）（切片 `eafcf48`/`4375c4f`，合并 `92e5820`；合并点全量 3014 passed / 1978 subtests / 1 failed，唯一失败为 2.2.51 遗留的项目指南版本漂移，本轮修复后定向复跑转绿）。

- **发布收口回填 backlog**：`release.md` Phase 8 新增「回填 backlog」——本次发布的每个 T-ID 在 `.planning/portfolio/task_plan.md` 逐条核销为 ✅ 并附版本/证据，不得遗留「待批/待排期」（FB-098）。
- **lint 回填提醒**：`plan-status.py --lint --changelog <PATH>` 检查 Backlog 未到终态但 T-ID 已出现在 CHANGELOG 已发布版本段的行，输出卫生提醒；默认不扫、相对路径按 `--root` 解析、非阻断；`plan-discipline.md` 同步口径。新增 `test_t151_backlog_lint.py` 7 用例。
- **合并点全量**：pytest 3014 passed / 1978 subtests / 1 failed（唯一失败为 2.2.51 遗留指南版本行；本轮修复后 `test_s6_docs_slim` 定向复跑转绿）。

## 2.2.51 — 2026-12-01

T35（AGENTS 块模板漂移检查）+ T34（upgrade 安装源新增受管脚本）回归护栏（切片 `0b66743`，合并 `0e51b8b`，合并点全量 3008 passed / 1977 subtests / rc=0）。

- **T35 回归护栏**：功能 2.2.15 已实现（`rendered_agents_block_body`/`agents.drift`）；本版补两例——项目配置变更（模板不变，`redLines` 参与渲染）也报 `AGENTS.md#block(template-drift)` 并给 `--refresh-block --confirm` next；无标记 pending 场景不误报模板漂移，且 `init --check` 对 AGENTS/pending 文件零写入。
- **T34 回归护栏**：补重复 `upgrade --apply --confirm` 幂等一例——第二次 rc=0 输出「已是最新，无需升级」、manifest/config/备份数不变，doctor `install.scripts_source` strict pass。
- **评审 P2 小修**：证据「真实 CLI 复跑」改引用 pytest 命令，不依赖未提交 `/tmp` 脚本；两测试模块 docstring 覆盖清单同步新增场景。
- **生产代码零改动**：仅测试与证据，安装升级后无需重启 guard。

## 2.2.50 — 2026-12-01

T101（AGENTS 编排块尺寸口径 A）+ T150（评审残留小修批）（切片 `7b2528d`/`3c7fa17`，合并 `2d6f804`，合并点全量 3005 passed / 1977 subtests / rc=0）。

- **T101 AGENTS 块尺寸口径（口径 A）**：`templates/AGENTS-编排节.md` 的 3584B 上限只约束模板（3072→3584 的防回退棘轮，模板现 3581B），不是上下文预算；渲染块＝模板+项目配置注入（captainDecisions/redLines 等）不参与该上限，由 ≤150 行与 `doctor context.baseline`（60KB）兜底；`review.md` 明确评审不得以「渲染块 > 3584B」判缺陷；恢复并强化 `test_2234` 渲染块不被模板字节上限闸住的回归断言。
- **T150 评审残留小修**：`crew-preflight.py` docstring/注释编号按实际渲染统一（②ctxalert ⑧capacity ⑨session ⑩claim ⑪helm；`--ticket` 追加项为第 11 个检查项，不改渲染逻辑）；`crew_util.git_status_paths` 改用 `--porcelain -z` 解析，重命名取新路径、含空格路径免引号，消除 claim 覆盖误报（补已占用/未占用两例）；`references/orchestration-core.md` G2 改为「叫醒成功后刷新全局冷却以抑制空闲兜底」；`crew-guard._first_report_fingerprint` 对 evidence 字符串/None 归一化。
- **合并点全量**：pytest 3005 passed / 1977 subtests / rc=0（唯一权威，HEAD `2d6f804`）。

## 2.2.49 — 2026-12-01

T149（切片长度检查入评审/回执）+ T98（开工前 claim 覆盖检查）（切片 `c63e136`/`68dcdb7`，合并 `a9d27db`，去门化措辞修复 `ebd0f3e`，合并点全量 2994 passed / 1977 subtests / rc=0）。

- **T149 切片长度检查**：`review.md` 阶段口径固定「切片长度检查」——切片交付前与评审定向检查在技能根下跑 `scripts/tests/test_s12f_function_lengths.py`（或等价函数长度 lint，单函数 >80 行即失败），只跑功能用例不算定向检查全绿；`receipts.md` F6 要求代码切片回执 `evidence[]` 必列该项「命令 → 结果」；新增文档断言测试防口径漂移。
- **T98 开工前 claim 覆盖检查**：`crew_util.claim_coverage` 按「改动路径 vs 占用键」比对（与 `crew-ticket.overlap_keys` 同口径），不再以「占用表非空」判已声明；`.planning/**` 与派生看板（`board.path`/`archive`）等编排自写路径豁免并写入 O1 口径；`crew-preflight.py` 新增 ⑩ 占用声明 warn 附项（输出「改动 N / 未覆盖 M（样例 ≤5）」并给可直接执行的 claim 命令）；`doctor.py` `claim.coverage` 同口径共用；`dispatch.py prompt` 对切片角色（helm/firstmate/reviewer/scout 除外）在回执行前追加 O1 claim 提示，已启动工位重载同样生效；`git status` 按 `-uall` + `core.quotepath=false` 采集，未跟踪目录展开到文件、中文路径不转义。
- **合并点全量**：pytest 2994 passed / 1977 subtests / rc=0（唯一权威，HEAD `ebd0f3e`）。

## 2.2.48 — 2026-12-01

T145（任务级首报标记）+ T148（helm 未读回执叫醒）+ T147（合并授权文案清理补漏）（切片 `21d326d`/`c666675`/`4a9b7a0`，合并 `cf62591`/`592758a`/`9e26a5b`，函数长度门禁修复 `464b225`，合并点全量 2970 passed / 1977 subtests / rc=0）。

- **T145 任务级首报标记**：dispatch 直投带 `task` 的提示后落 `action=task-marker`（flush 重投不落）；guard 以「工位首注入 + 当前任务最近一次直投标记」为窗口起点，复用工位新任务首条回执按首报排除；有任务级标记时首报候选须归属当前 task；重复首报仅在与窗口首报同 task/summary/evidence 时排除，report-kind 完工回执即使 summary 含「首报」也按交付。
- **T148 helm 未读回执叫醒**：guard 每轮扫 helm 收件箱，未读 done/blocked/captain 且龄期 ≥ `guard.helmReceiptWakeMinutes`（默认 5，夹取 1–60）在总舵 idle/done 时叫醒；同批按 `guard.helmReceiptWakeRepeatMinutes`（默认 10，夹取 10–240）退避重叫，agent-log 记 `wake-receipt`/`wake-receipt-skip`/`wake-receipt-clear`，与空闲兜底共享全局冷却；`_wake_helm_unconsumed` 拆分为辅助函数以满足函数长度门禁。
- **T147 合并授权文案清理补漏**：firstmate（claude/qoder）frontmatter description 改为「合并按评审 PASS 执行；worktree 清理须 Captain 同意」；新增 `auth-copy-cleanup` 剧本（frontmatter description + 生成物快照扫描面）并登记 README；防回退断言覆盖全部角色模板 description 与 firstmate 共享正文。
- **合并点全量**：pytest 2970 passed / 1977 subtests / rc=0。

## 2.2.47 — 2026-12-01

T82（2.2.33 A 路评审遗留 4 条）+ T146（副本清单单一来源）（切片 `3b1f1ae`，合并 `02e5479`，合并点全量 pytest 2947 passed / 1943 subtests / rc=0）。

- **T82 gitops 观测降噪与内存收敛（REC-A1–A3）**：`crew_gitops.observe` 每轮只发现一次候选目录；「无候选 session 目录」日志按错误签名去重（`noCandidateLogged`，候选目录复现后复位，再消失才重记）；删除 `scan_transcripts` 死参数 `source_dir`；`seenEvents` 按 7 天 TTL 修剪，防状态文件无界增长（崩溃窗口去重语义不变）。
- **T82 release-check 快照路径（REC-A4）**：`--snapshot-dir` 相对路径按 `--root` 解析，不再随调用方 CWD 漂移；help/docstring 同步。
- **T146/FB-094 副本清单单一来源**：`COPY_BASENAMES`/`SOURCE_COPY_BASENAMES`/项目 skills 与第三方目录前缀收敛到 `crew_util`，doctor 与 init --check 共用；`init --check` 纳入 `SKILL.md` 副本，并补齐 `.qoder/skills/`、`.opencode/skills/`、第三方目录排除口径，避免项目级 skills 误报；`manifest.schema` 仍只禁规则正文副本（差异已在常量注释说明）。
- **合并点全量**：pytest 2947 passed / 1943 subtests / rc=0。

## 2.2.46 — 2026-12-01

T144 ctx gate 收敛 + T99/T100 文档口径 + 合并授权文案清理（合并 `a75822f`/`6d49648`，返工 `cf66ceb`/`d433e28`，合并点全量 pytest 2941 passed / 1943 subtests / unittest Ran 2941 OK）。

- **T144 dispatch ctx 门禁拒投 /compact（FB-092）**：`dispatch.py prompt` 对切片 worker 的 ctx 硬门（>40% 拒派）此前连内容为 `/compact` 的补救投递也拒，而 dispatch 无 compact 子命令 → 压缩补救无入口（只能绕 `herdr agent prompt` 直发，agent-log 无痕）。新增 `prompt --compact` 显式开关：固定投递裸 `/compact`（不追加回执行、不接受 `--message/--message-file`），worker ctx >40% 时豁免 ctx 门放行并落 agent-log `compact=1`；≥60% 不豁免，仍拒派并要求关闭重建；40% 拒派提示语指明可用 `--compact` 投递。普通切片拒派行为不变。同步 `references/dispatch.md` 与 `templates/playbooks/dispatch-preflight.md` 的 compact 操作口径。
- **T144 评审返工（第 1 轮 P0）**：`--compact` help 文本裸 `%` 在系统 Python 3.13+ 构造 parser 即 `ValueError`（生产 guard 为 `/usr/bin/python3.14`，合并后派单/重投/巡检全部停摆）——help 改 `%%` 转义，并加生产 scripts 全域 AST 守卫（argparse 文本禁裸 `%`）与系统 python `--help`/`--compact` 冒烟。P2-2：compact 语义随队列项落盘、`--flush` 与 `--compact` 互斥，flush 的 ctx 门按队列项逐条判定（入队 compact 重投仍豁免、普通消息仍被拒）；P2-4：compact 不产生 R1 回执，剧本改为按 ctx 读数/agent-log 复核。第 2 轮 P2：flush 逐项判定，被 ctx 拒的项保留排队但不再阻断后续 compact 投递（混合队列不饿死 compact）；聚焦/审批拒绝行复用逐项判定的实际 ctx 读数。
- **T144 合并点返工**（`cf66ceb`）：`dispatch.py` 拆出 `_flush_deliver_queue`，`_prompt_flush` 93→≤80 行（行为不变）；预检剧本 compact 文案改用 `helm.ctxWarn`/`helm.ctxHandoff`（去裸百分比）；T144 docstring 去「门禁」字样，恢复去门化扫描。
- **T99 副本漂移检测**（`ab79228`）：doctor `COPY_BASENAMES` 纳入 `receipts.md`、`skill.source` 复用该集合（+`SKILL.md`），init 副本检测同口径；补「漂移 fail / 移除后 pass」两例。
- **T100 AGENTS/refresh-block 口径**（`ab79228`）：AGENTS 受管块与 `init --help` 明确 `--refresh-block` 只刷 AGENTS 块、不重生角色；组合角色重生走 `init --yes`/`upgrade`；补文案防回退断言。
- **合并授权文案清理（Captain 2026-12-01 口令）**：全仓删除「合并须 Captain 授权」文案，统一为「合并按评审 PASS 由总舵/大副执行」；`push`、worktree 清理、采购、客户数据、合规、主数据/范围等红线原文保留；默认 `captainDecisions` 去合并项（6→5）；同步 `test_2213` D1 快照、`test_s2_degate` 决策数断言与 `test_init_v2` 默认清单断言。
- **合并点全量（最终 HEAD `d433e28`）**：pytest 2941 passed / 1943 subtests / rc=0；unittest Ran 2941 / OK / rc=0。

## 2.2.45 — 2026-12-01

T143 首报不漏催修复（分支 `slice/t143-stall` 合并 `10b6d0c`，3 轮独立评审 PASS：`97b881f` + P2 小修 `c4ff310`）。

- **T143 首报不漏催**（`97b881f`，在 round-1 `a4409ab` / round-2 `668133b` 基础上收敛）：guard 以派单首注入标记（`focus=first-inject`）锁定首报——首注入后第一条回执＝首报，只认 `commit` 或非证据路径 `changed_files`；报告类 evidence 只在首报之后成立，且文件须落在项目根/工位 cwd 的 `docs/`、`.planning/` 内并存在才计交付。真实首报形态（ops/review/audit 带证据路径）停住会重新催办；完工回执早于首投、无投递完工、首报后报告交付、blocked/待决策工位不误催；无首注入标记的 qoder/opencode 旧派单沿用证据优先兼容。
- **P2 小修**（`c4ff310`）：证据文档真实回放按「只喂首报 / 真实 inbox 全量」两口径分栏订正；`test_t141_stall` 工位 cwd 报告用例改夹具自建临时目录，不再依赖仓库既有证据文件；登记首报后边界（任务级首报标记另立 backlog）。
- **合并点全量**：pytest 2924 passed / 1940 subtests / rc=0；unittest Ran 2924 / OK / rc=0。

## 2.2.44 — 2026-11-30

P2 残余两批合并（`ff865e5`）：预检/预算/文档/卫生批（T103/T106/T107/T112/T120）与值守/派单残留批（T124/T125/T126/T127/T128/T110/T116/T90/T91）。

- **T103 预检占位符**（`0d59919`）：preflight 冲突点中的 `TBD/TODO/待填/xxx` 等未填占位符判为非法并报「未填写完整」；补正反例与 CLI 拒绝路径。
- **T106 单切片判定**（`af828ce`）：切片需求改按结构计数（切片条目数/固定节），切片值只按分号拆列表、不按 `/` 拆路径；`- 切片A：改 scripts/a.py` 不再误判「多切片缺依赖节」。
- **T107 预算措辞**（`2916c70`）：`BOOT_BUDGET_ITEMS` 为唯一条目源，guard/start-helm/接续剧本逐字同口径；预算行不再混入读取范围条目，补「累计 >64KB 停手收口」。
- **T112 dispatch 文档**（`85d358b` + `4bdb5b3`）：claude 通道改为交互工位 `dispatch start --runtime claude` 与 headless `crew-claude.py run` 两条通路；wrapper 测试按 headless 入口段校验，不误伤合法模型透传。
- **T120 副本缓存清理**（`5790edd`）：`crew_util.clean_cache_dirs` 只在副本目录内删除缓存、不跟随符号链接；init 写后、upgrade 复制后与 install-skills 安装后调用。
- **T124 crew-lint 拆分**（`9851f6e`）：`crew-lint.py` 1438→199 行，按职责拆为 `crew_lint_core/docs/roles` 三模块（各 <1000 行），行为与测试不变；注明 lint 仅做关键词防漂移、不校验语义。
- **T125 完成询问边界**（`486209b`）：8 面补「Captain 问是否完成 → 三块结论句」，与主动呈报 A5.6 分流；reporting-split 关键词表固定，删句即 fail。
- **T126 门禁名派生**（`eaab278`）：`resolve_helm_tab` 在 `helm.agentName` 为空时复用 `helm_agent_name.resolve_agent_name` 派生兜底，手工 dispatch start 不再空转。
- **T127 总舵 tab 兼容**（`ceec191`）：`is_helm_tab` 去包裹括号与 `crew` 前缀后整段比较，兼容 `【总舵】`/`crew总舵` 且不误判 `非总舵/总舵手`；start 拒绝文案去「[拒绝] 拒绝：」双前缀。
- **T128 ctx 快照 TTL**（`f495ab4`）：statusline 每次写快照后清理超过 600s 保留窗的 `*.json` 与遗留 `*.tmp`，窗内其它会话快照保留。
- **T110 sidecar 清理**（`00ca3cd`）：`prune_sidecar_entries` 只保留仍在 `git worktree list` 且路径存在的条目；cleanup 报告前与 dispatch worktree create 登记前清理，dry-run 不触碰真实 worktree/分支。
- **T116 inflight 租约**（`091c426` + `d74c3dd`）：inflight 文件名内 pid 存活且 300s 租约内视为正在投递、后到 flush 跳过；pid 消失或租约过期才恢复；复用 `crew_util.pid_alive`，超大 pid 不抛。
- **T90/T91 文档口径**（`e43eb17` + `70c4d23`）：F14 索引标签与 review.md 证据门槛分级同步；汇报时间统一取 `date` 实际值（FB-070）并加断言。
- **合并修复 `ff865e5`**：`crew-lint.py` 门面恢复导出 `BUDGETS`（T124 拆分后 test_2212/2213 经门面取表 AttributeError）；T111 租约测试改真实死 pid 模拟并补「存活 owner 不恢复」用例。

## 2.2.43 — 2026-11-30

派单/回执/占用残余批次（四切片合并 `36a0735`，第 2 轮复核 PASS）：T139 派单去重与首报门边缘（含 `release:<ver>` 回执引用）、T122 占用回收安全与释放留痕、T137 已跟踪角色副本同步告警、T141 队列重投不推进任务起点。

- **T139 派单去重与回执闸门**（`3e7e7b0` + round-2 `f3c800a`）：派单去重改按「正文 + 任务」判定，入队/恢复/并回同一口径——同文不同任务全部保留、同任务同文仍去重；新工位启动不再直投排队工单，统一在首报后走安全门投递；回执闸门接受 `release:<ver>` 引用并解析为 `{kind: release, version}`，验收/发布回执不再被判格式非法。
- **T122 占用回收安全**（`cd85f9f`）：占用回收前核验占用者仍在开工位则不回收；`crew-ticket release` 留释放痕迹；`pane-audit` 直接关 tab 时释放占用并留痕，避免静默丢失写入者信息。
- **T137 已跟踪副本告警**（`6ff0990`）：同步外部工位角色副本时，对已被跟踪的文件跳过写入无效 `info/exclude` 并给出明确告警。
- **T141 队列重投不推进任务起点**（`e7a187b`）：队列重投不再刷新任务起点，已交付工位不会被误判停滞触发催办。
- **已知未修**：T105 verify-crew 文档版本、T120 副本缓存、T124 lint 超长、T125 完成询问边界、T126/T127 门禁残余、T128 ctx 快照 TTL、T103/T106/T107 预检口径、T110 sidecar、T116 并发重复、T90/T91/T94/T98/T99/T100/T101 文档类（记录不阻断）。

## 2.2.42 — 2026-11-30

值守催办与告警去噪批次（两切片合并 + 合并点修复）：T141 工位停滞自动催办（含审批/聚焦安全门与首报后停摆识别）、T104 Backlog 状态告警去噪（状态词表/去重/reconcile）；合并修复 `e50576a` 拆分超长函数并调整 S1 决策集合断言口径。

- **T141 工位停滞催办**：`crew-guard` 对「已派单但无工作回执」的工位最多催 2 次，仍无响应则升级人工通知；催办前检查审批/聚焦/无法判定等 defer 场景，命中只留审计不打扰、不消耗催办次数；工作回执按交付证据（变更/提交/证据）判定，摘要含「首报/交接/就位」不再误伤；发过首报后停摆的工位同样纳入催办。
- **T104 Backlog 状态告警去噪**：`backlog_doc` 词表补 🔁（并入→duplicate）/❌/🔴/待排期；告警按当前快照 reconcile 去重，已完成/旧状态不再每轮当作新增刷屏。
- **合并点修复 `e50576a`**：拆出 `_advance_stalled_worker`，使 `_scan_stalled_workers` 回到 lint 行数上限内（行为不变）；`test_s1_consistency` 显式排除 T121 在 AGENTS 受管块追加的「收口判定」非决策条目，保持决策集合 6 项口径。
- **已知未修**：T139 派单去重/首报门边缘与回执闸门 `release:` 引用格式缺口；T137 复评残余（info/exclude 跟踪文件）、T122 心跳无周期续期。

## 2.2.41 — 2026-11-30

协作基础设施与叫醒边沿批次（三切片合并）：T137 外部 worktree 角色文件随工位落地、T122 占用随工位关闭/超时回收、T121 收口判定按独立验证证据、T115 动态行为验收门、T140 叫醒补发消费核对与阻塞并存带出。

- **T137 外部 worktree 角色文件同步**：`dispatch start` 按 pane cwd 预同步三栈组合产物（幂等、本地 exclude 去污）；外部 worktree 工位启动即能读到角色规范，不再需要手工补读，agent-log 记 `cwdMismatch=synced`。
- **T122 占用随工位回收**：占用新增 2 小时心跳与 `crew-ticket release --all`；`dispatch close`、pane/tab 关闭与 `pane-audit` 关 tab 自动释放占用，避免陈旧占用静默卡死后续切片。
- **T121 收口判定按独立验证证据**：各流收口由总舵按独立验证证据判定，去掉 Captain 签认项；技能源、验收规则、三栈 helm/firstmate 动作清单与剧本同步。
- **T115 动态行为验收门**：修复类交付须原故障复现、连续多轮模拟、告警/交接留痕可见并独立复核；`release`/`rework-reset` 等剧本与验收口径同步。
- **T140 叫醒边沿消费核对**：补发前按 worker + agent-log 任务起点查 inbox 已读游标（已消费丢弃留痕、无法判定保守保留）；due 边沿去掉 `last_wake_at` 全局冷却门，blocked 重复叫醒轮可带出；fast_wake 一律先入队，普通叫醒/复盘/空闲兜底任一通道送达后出队。
- **已知未修**：T141 接单后停滞（多次实证）；T139 派单去重/首报门边缘；回执闸门 `release:` 引用格式缺口。

## 2.2.40 — 2026-11-30

协作正确性与值守稳定批次（五切片合并 + 合并点修复）：T134 阶段唯一重点、T136 对抗审查自检、T135 回执闸门/报告/固定对象/去重、T47 叫醒可靠性、T133 在跑口径并入 runs、T123 测试夹具 skillRoot 推导。

- **T134 阶段唯一重点（FB-091）**：合并点只跑一次全量并留权威证据；发布只做定版/分发/安装/重启/安装后冒烟，验收只做真实运行行为；规则、release 剧本、验收门与 helm 动作清单同步，新增 `phase-focus` lint 检查；代码有变才重跑全量并注明原因。
- **T136 对抗审查执行口径**：`review.md` 明确只审五类关键决策、只审增量；派单前强制自检「是否命中五类/是否 D7」，复核工单删除「复跑全量」字样；普通切片走常规交付 + 定向检查；T113/T132/T118 三例作为负例回归。
- **T135 回执闸门与评审配套**：`receipt_gate` 跨仓解析 worktree commit；评审报告强制落盘（新增 `crew-report.py`）；评审固定 commit 对象；复核只跑定向；首报窗口/重复投递去重（digest-only、queued/首注入记录、候选仓按 agent 过滤）。
- **T47 叫醒可靠性**：完成边沿遇叫醒冷却期先入队，随后续 blocked 重复叫醒或冷却期满补发；wake 过期升级为可确认通知并带真实正文；夜间兜底重试；补「边沿+冷却、过期、跨夜」回归。
- **T133 在跑单一口径**：`crew-workers --active/--json` 把 `runs/` 注册并入统一在跑判定；运行注册目录不可读时判 unknown（rc=3），不再误报空闲；同一工位前台任务按 pid 去重。
- **T123 测试夹具 skillRoot**：容量等夹具从脚本相对路径推导 skillRoot，不再硬编码开发 worktree 绝对路径。
- **合并点修复（`f213222`，代决可覆盖）**：T135 受管清单计数 43→44；T133 `crew_workers.evaluate` 抽取函数恢复 ≤80 行；三栈 reviewer 模板去掉工单项号。

## 2.2.39 — 2026-11-29

协作正确性与值守稳定性批次（本地 commit，未 push）：T113 汇报分流、T117/T119 上下文告警生命周期与 statusline 结构化源、T118 总舵 tab 工位硬门、T130/T131 在跑工位单一口径与流程问题闭环、T132 聚焦空输入放行通用化。

- **T113 汇报分流（FB-083/FB-086）**：helm/firstmate 8 个模板面补「进度/验收询问 → 三块，对话 → 三句」分流句与 A5.6 反向边界（共享正文 + 运行时块 + 动作清单）；`reporting.md` 补触发词、条目排序与五条反例；`crew-lint` 新增 `reporting-split` 检查与单测。managed 角色文件由发布时 `init` 统一重生。
- **T117 上下文告警生命周期（T114 round-2 P2-4）**：`guard.ctxalert` 改 pane 键控结构化文件 `guard.ctxalert.json`（旧单文件只读兼容并迁移）；成功读只清不可观测类告警，交接预警按自身生命周期刷新/清除；过期与失联 pane 自动归档 `guard.ctxalert.archive`；`crew-preflight` 过期不再失败（ok=True）并展示多 pane，`plan-status --digest` 标过期，doctor 摘要可见。
- **T119 statusline 结构化 ctx 源**：statusline 渲染时原子写 `<git-common-dir>/crew/ctx/<session>.json`（session_id/current_usage/context_window_size/used_percentage/ts/pane/cwd）；guard/doctor 先读文件（pane 优先、cwd 兜底），过期/损坏回退抓屏并记录；写入失败不影响渲染。
- **T118 总舵 tab 工位硬门（FB-087）**：`dispatch start` 对与 helm agent 同 tab 的 worker rc=2 拒绝并给独立 tab 指引，`--allow-helm-tab` 显式放行；helm 解析失败 fail-open 留痕；`agent-log` 新增 `helmTabGuard/helmTabOverride`（blocked/unknown/warn/clean）；pane split 在 helm tab 仅告警不阻断；识别按配置/registry 与 tab 标签整段匹配，不误伤自定义名/非总舵 tab；preflight/doctor 检查与契约测试补齐。
- **T130/T131 在跑口径与流程闭环（FB-088/FB-089）**：新增 `crew_workers.py` 唯一判定与 `crew-workers.py --active/--json` 单一口径；guard 在跑判定纳入 dispatch 托管外部 worktree 工位、后台 shell、未消费回执与在途任务；三栈 helm/firstmate 动作清单同步，`crew-lint` 增加 `worker-status` 编织检查。流程问题改为按 bug 闭环（定向→根因→修复→验证→关闭）并强制举一反三扫描同类；`orchestration-core` 补反馈分诊（R5 强化），`receipts` R5 补硬规则，`crew-lint` 新增 `triage-rule` 检查与负向单测。
- **T132 聚焦空输入放行通用化（不再限 helm）**：`dispatch` prompt/队列与 `notify`、`crew-msg` 投递统一走 `crew_prompt_box.focused_empty_inject` 双采样 + `[guard 叫醒]` 前缀 + `audit(inject/skip)`，保留审批硬门；`guard.focusedEmptyInject` 语义改为全局；文档同步 `herdr-cheatsheet`/`orchestration-core`/`project.config`；测试覆盖 worker 空输入注入、有内容拒绝、unknown 拒绝、审批拒绝与审计行。

## 2.2.38 — 2026-11-29

运维收尾与稳定性批次（本地 commit，未 push）：P1 收尾（T89/T102/T83/T97）、T93 worktree 工具增强、T111 派单队列不丢单、T114 上下文告警修复。

- **P1 收尾批次（T89/T102/T83/T97）**：
  - T89：`orchestration-core.md` 决策分流补「先定性（核心派审/编排代决/实施转派）、时间盒（第 2 轮重审、第 3 轮升级）、批量化、不做」；helm 基类加动作指针。
  - T102：`helm_agent_name` 新增 `write_agent_name/--set`；guard 换舵写继任名、`start-helm` 启动后同步；doctor `runtime.helm_name` 与 preflight helmname 检查（含默认 CHECKS）。
  - T83/T97：新增 `crew-bug.py` 一键 FB→T（feedback+Backlog 原子追加、ID/字段校验、重复拒绝）；`backlog_doc` 增加 feedback 解析与老化判定；guard 对超 7 天待复盘 FB 记 warn；R5/feedback 头/helm 模板补立项指针。
  - 选主统一：registry 最新 helm 抽到 `crew_identity.pick_registry_helm`，doctor/preflight/reaper/release-check 共用；并列/缺 `startedAt` 不再按名字静默选主。
- **T93 worktree 工具增强**：
  - `receipt_gate`：linked worktree 优先取主仓 `.planning`，`gateRoot` 记录实际根。
  - `dispatch worktree create`：`--expect-toplevel/--expect-remote/--expect-base` 硬校验，记录 baseCommit/remote/toplevel。
  - `worktree-watch`：新增 `--check-scope`（linked worktree 改 `.planning` 即 rc=1，base 优先级 sidecar base 分支 → 主仓 HEAD → sidecar base_commit，三点 diff 以 merge-base 为准；`--no-renames` 检出 rename-out）；`--env-diff` 按项目类型给软链/环境建议。
  - 文档：`parallel-worktree.md`、`herdr-cheatsheet.md` 对应句。
- **T111 派单队列不丢单（FB-082）**：
  - 首报窗口内（start 15 分钟内且无成功 prompt）的新工位派单入队 `prompt-queue`，首报后 `prompt --flush` 重投；claude 首注入补「首报后执行已收工单，不等待二次确认」。
  - enqueue/flush/restore 共用 per-agent flock；flush 锁内认领（rename `.inflight`）后释放锁再投递，flush 期间新入队不被删除，失败把未投消息并回队列。
  - flush 认领后每投一条原子重写 inflight 为剩余未投（journal），进程被 kill/中断后按剩余恢复，不静默丢单（at-least-once）；损坏 inflight 保留转人工。
  - 无回执判定改为「任一未读回执 或 ts ≥ 当前任务起点」，复用工位历史已读回执不再掩盖本次无回执；无回执叫醒点名工位，有回执只报计数。
  - 队列超过 1h 视为旧工单（dispatch rc=2 + guard 转人工、签名去重）；队列 JSON 损坏显式 rc=1 且保留文件。
- **T114 上下文告警修复（FB-084，按 T115 验收）**：
  - 读取改多源长窗口 `crew_util.read_ctx_k`（recent×3 → visible → detection → recent，失败路径总延迟 4.0s；正常首读零延迟），guard 与 doctor 共用。
  - 失败计数持久化 `guard.state.json` 的 `ctxRead`（跨重启保留）：连续 3 轮 / 最近 10 轮 ≥3 次 / 任一失败且最后已知 ctx ≥ 阈值 三者任一即告警；同 pane 30 分钟去重，恢复可读后计数复位。成功读取在阈值线以上时也持久化最后已知 ctx，保证重启后首轮失败仍能按临近阈值告警。
  - 告警与交接预警落**独立文件 `guard.ctxalert`**（不再占用 `guard.wake` 单槽，不顶掉未消费叫醒）；`plan-status --digest --boot` 与 `crew-preflight.py` 并列展示（无告警时不加行，旧格式兼容）；恢复可读后自动清理。
  - 失败快照只留状态行邻域（≤2 行 ×160 字符，剥 ANSI、打码长串），0600，落 crew-dir。
  - 40% 预警后每 +5%（50k）或 30 分钟重提醒（带当前值与距 60% 差值）；交接 `phase=done` 后只更新 `warnCtx/warnAtEpoch`，不回写 phase/result/doneAt。
  - **worker ctx 读取失败沿用同一告警语义**（P2-3 代决保留）：连续 3 轮 / 近 10 轮 ≥3 次 / 最后已知 ctx ≥ 40% 任一即告警，30 分钟去重——与 helm 同一套规则，不是误报。
  - 测试：扩展 `test_t92_ctx.py`；新增 `test_t114_ctxalert.py`（4s 瞬态对照、10 轮间歇、快照、digest/preflight 展示）。

## 2.2.37 — 2026-11-29

2.2.37 文档重构 S1–S3 发布 + 流程修复（本地 commit，未 push）：

- **references 按角色重组（S1–S3）**：`crew-rules.md` 改纯索引；新增 `receipts.md`（回执与写入纪律 R1–R6、D3–D6、O1–O3、P1–P3、W4、F4/F6、S4.3）、`reporting.md`（进度汇报）、`review.md`（P0/P1/P2 审查）、`parallel-worktree.md`（并行体）；`orchestration-core.md`/`dispatch.md` 拆分编排核心与派活；`orchestration-guide.md` 改指针页；`crew-lint --strict-links` 全链检查。
- **T88 关闭**：文档重构验证项清零。
- **T92**：ctx 告警重试与可观测（wake 生成时间戳、告警去重/重试记录）。
- **T96**：读取预算行、首报检查、统一交接包（`--digest --boot`）、模板输出约束。
- **换舵路由修正**：复合角色名（如 `crew-builder-release`）路由与识别纠正。

## 2.2.36 — 2026-11-29

2.2.36 解绑方法论 + 回执模板捆绑（本地 commit，未 push）：

> **口径变更**
> - **技能不绑定任何方法论**：删除 AOP 六维配置键 `aopReference` 及其默认值/占位/模板值整链；`references/crew-acceptance.md` 的 A4 保留编号、原地改写为「项目验收口径映射」（验收项 → 项目口径 → 最小证据 → 结果），验收口径以项目 `AGENTS.md`/交付纪律为准，技能不预设维度；`orchestration-guide.md` 工具边界同步。存量验收文档不强制回改（新文档按新口径）。
> - **planner 必含章节纯指针化**：`templates/agents/_shared/planner.body.md` 改为按项目 `AGENTS.md`/交付纪律补写，项目未定义时只兜底业务核心流程图、输入输出契约、验收口径与证据。
> - **旧配置兼容**：旧项目遗留空值未知键（如 `aopReference: ""`）doctor 降 **warn**（不 fail，删行即清零）；非空未知键仍 fail。
> - **回归防线**：新增 `scripts/tests/test_2236_deaop_removal.py` 单一扫描器（生产面/活面必须 0，记录面按枚举排除，managed 按 manifest 实际字段），CLI `--scan` fail-closed。

- **捆绑 W2/W3 回执模板**：本版包含 W2 模板与文档、W3 回执闸门 warn 观察（`receipt_gate.py`）；回执模板代次 `templateVersion=2.2.35` 保留不动，不参与技能版本比较。

## 2.2.34 — 2026-11-28

2.2.34 编排简化与可靠性（经 6 路独立对抗审查后实施；本地 commit，未 push）：

> **口径变更**
> - **门禁项目化**：技能不再内置「三道人工门」清单；门清单由项目 `AGENTS.md` 定义。技能只保留两条原则：人工门不可由 Agent 自批、门禁签认属 Captain。init 渲染 AGENTS 块给出缺省三门模板（项目可改，不得静默无门）；doctor 新增 `agents.gates`（无声明 warn）。
> - **编排默认直派**：Helm 默认直接派 worker；FirstMate 仅 ≥2 活跃流或 Captain 要求并行值守时创建；流 plan 由 owner 写、非 owner 只发回执。
> - **交接阈值**：`ctxWarn/ctxHandoff` 默认 0.4/0.6（原 0.3/0.5 回退值）。
> - **done 回执默认不注入**：`crew-msg` 的 done 只落 inbox + Herdr 通知；blocked/captain 恒注入。新增 `guard.wakeMode = silent|notify|interrupt`（缺省 notify；silent 仍写 wake+未读计数并超时升级）。

- **交接 digest**：`plan-status --digest` 一条命令输出 brief/handover/未读回执/guard.handoff/待 Captain/承诺六段，总 ≤8KB；三栈 helm/firstmate action 1 改为只读 digest + grep，删除「读 portfolio 三文件」。
- **三台账 rotate**：`--rotate-scope progress|task_plan|feedback|all`，保留活跃流/Backlog/Next Step/未落盘决策/未复盘条目，历史归档 `.planning/_archive/`。
- **回执即报告**：回执新增 `decisions_needed[]`/`phase`；`plan-status --reports/--decisions` 从 inbox+plan 派生。
- **承诺视图**：`plan-status --promises` 按证据派生 C 行五态；guard 只报两类漂移；lint 拦「已完成无证据」；digest 加承诺计数。不建台账/状态库。
- **worktree 生命周期**：`worktree-watch.py` 新增 `--status/--pre-merge/--abandon/--squash/--cleanup --dry-run`（git 真源、repo_key 跨仓拒绝、实删拒绝）；`dispatch.py worktree create` 为唯一创建入口（调 herdr、base 三级解析、登记 sidecar）。
- **角色瘦身**：三栈 helm/firstmate 基类 15–16KB → ≤8.3KB；操作细节改 playbook 指针。
- **L2 收敛**：worktree roots/ctx 解析/git-common-dir/原子写/flock 五组重复实现收敛到 `crew_util.py`/`crew_paths.py`/`crew_gitops.py`。
- **L3 去重**：剧本交叉引用（release↔maintain、rework↔preflight 等）+ 角色公共段（遇阻/收口/ctx）改引用规则编号。
- **X 红线重构**：X1–X5 → X1 红线真源 / X2 不可逆与凭据，20+ 引用同步。
- **L1 规则瘦身**：crew-rules 清版本号/补丁号，精简 §0/D8/R1/R5/R6/G2/G3/G4/G7/W5/F11。
- **L2 历史脚本删除**：移除 `herdr-events.py`/`swap-to-v2.sh`/`rollback-v1.sh` 与孤儿模板（受管清单 28→27，后因 crew_util.py 回 28）。

## 2.2.33 — 2026-11-14

2.2.33 小批（FB-063 事故防复发 + FB-064 派单写法文档漂移 + 文本收敛）：

> **不兼容变更（自 2.2.32 起，2.2.33 文档同步补齐口径）**
> - `dispatch.py prompt/notify` 的 `--message/--message-file` 自 2.2.32/T76 起只收**文件路径**：旧 `--message "$(cat <file>)"` 写法经 shell 展开仍是内联文本，被拒 rc=1——派单一律先落临时文件，只用 `--message-file <路径>`。
> - `dispatch.py start` 自 2.2.32/T76/C2 起拒绝手传 `--permission-mode`（rc=2）：权限模式由配置 `agents.permissionMode` 解析自动补传（qoder/claude），opencode 由角色模板 `permission` 块承担；文档不再教手传。

- **A1/FB-063**：`release-check.py --snapshot-dir <dir>`——发布/升级证据固定含编排配置全文快照（`orchestration.json`/`manifest.json` 按字节复制 + `config-snapshot.json` 记 sha256/时间戳；缺配置记 missing 不崩；快照失败 rc=3）；发布剧本前后汇总门引用（`config-snapshot-pre/post`）。
- **A2/FB-063**：`init.py`/`--refresh-block --confirm` 写前备份配置（action=`init-write`/`refresh-block`，落 `<crew-dir>/backups/<UTC>/` 含 sha256 清单；同 action 保留最近 5 份参照 crew-model 口径；无写入零备份；备份失败 rc=1 中止不静默）；回滚=`cp` 备份文件回项目路径（`orchestration.json` 亦可用 `upgrade.py --rollback <id>`，upgrade 不还原 manifest）。
- **A3/FB-063**：`doctor.py` 新检查 `config.git_clean`——编排配置未提交 → warn（只提醒不阻断，fail=0 发布口径不变；`--strict` 下 warn 仍按既有语义计 rc=1）；干净 pass；非 git 仓 skip。
- **A4/FB-063（D7 快审 PASS 条件放行）**：新模块 `crew_gitops.py` + guard 挂载（挂载点独立 try/except、import 静默降级、不 wake/不进 reason_parts）——S3 主信号扫 claude session JSONL 增量（cwd 归属 + Bash tool_use 四类正则：`reset --hard`/`checkout --`/`clean -f`/`stash drop`）+ S1 兜底扫 `.git/logs/HEAD` reflog 增量（仅 reset，告警必含「疑似（git stash push 产生同款行）」）；只观测不阻断；状态独立 `guard.gitops.json`（原子写，首次基线=末尾不回溯/truncate 重置/删除清键）；事件落 `guard.gitops.jsonl`（append-only）；告警签名终身一次、每轮 guard.log ≤5 条；`SCRIPT_MANIFEST` 补 `crew_gitops.py`（28 项）。D7 草案正则缺陷修正：`\b--hard\b` 词边界在空格+横线处永不成立，改 `(?<!\S)--hard\b`（语义不变）。`git restore` 不纳入（四类枚举外，D4 最小改动，留待 AMEND）。
- **B/FB-064**：派单写法文档漂移清零——三栈 firstmate 模板补「派单一律先落临时文件，只用 `--message-file`」动作；qoder/claude firstmate 与 `crew-rules.md` D8、`herdr-cheatsheet.md` 不再教手传 `--permission-mode`（改配置 `agents.permissionMode` 解析口径；pane-audit `yolo-missing` 判据检测运行态 cmdline 不变）。
- **C/T51–T55**：文本收敛五项（VR4↔X4 纯指针化、A5.1/A5.4 合并去重、A3.1/A3.2 断言升级全行快照、A3.4/VR1 适用范围补齐、「读哪里」行号断言去耦合）。

## 2.2.32 — 2026-11-14

2.2.32 总批（反馈清零 + CASE 缺陷 + 观测 + 受管补缺；A/B 分路评审 PASS、C/D 按 D7 快审阻断清零后实施）：

- **A/T77/FB-058**：`plan-status.py --rotate` 归档集改按条目时间戳排序（日期+首行 HH:MM，无时刻按 00:00、同键文件序稳定 tie-break）——源文件保留最新 N 条、其余归档，与行/块顺序无关（progress 倒序置顶时旧实现会把最新条目归档、源文件反留最旧）；保留集不重排；摘要/归档头时间戳化一致可对账；三夹具 8 例。
- **B/T78/FB-060**：`crew-claude.py run` 落盘后校验报告完整性（非空+最小非空行数/字节+关键段二选一），不符 `report_ok=false` 退出 1 可重派（报告保留）；阈值 `--min-report-lines/--min-report-bytes`（0=关闭）> 配置 `reportCheck` > 默认 5 行/200B；meta 增 `report_ok/report_lines/report_problems`；scout/runner 三栈模板报告首行固定「行数: N 字节: M」且 R1 回执同值（不一致=未完成）。
- **C1/T76（CASE 缺陷①）**：crew-msg 同项目（任意 runtime）auto 直连 herdr agent prompt 注入（`runtime=same-project`+`delivery_runtime=herdr-prompt`；聚焦/审批/不可达守卫不放松；跨产品/跨项目仍通知）；`--to` 落回执可选字段；guard 未消费唤醒桶（idle≥300s 工位名下未读回执/被拒派单→固定消费模板；聚焦/审批延后、probe/helm 排除、按 key 只叫一次、队列≤20、重试 3 次升级；`guard.state.json` 持久化跨重启恢复）。
- **C2/T76（CASE 缺陷②）**：生命周期脚本化——dispatch start 拒手传 `--model/--permission-mode`（rc=2+配置指引；模型按 `agents.roles.<role>`>`default` 级联解析，registry/agent-log/JSON 记 `modelSource`）；prompt/notify `--message/--message-file` 只收文件路径（内联 rc=1；三栈 helm 模板 `$(cat)` 口径同批迁移 `--message-file`）；close 关闭前对账（working/blocked 拒关、`--force --reason` 留痕放行、awaiting_approval 恒拒、close 行补 sender/reason/status、末次 prompt 后无回执提示级警告）；guard 交接 prompt 文件化、`handoff_start_args` 去手传 permission-mode；doctor agents.config 增 helm/firstmate 完备性 warn。
- **D/T79**：guard 继任 helm 接手窗口 ctx 观测（只观测不叫醒）——`guard.handoff` 补 `doneAt`，done(ok) 起 15 分钟窗内每轮采样继任 pane ctx 落 `guard.ctxobserve.jsonl`（最小字段 ts/helm/ctx_k/phase）；不设阈值/不告警（n=4 不足标定，样本 ≥10 后随阈值复审）；零 wake/零通知。
- **受管脚本补缺（2.2.30 缺口）**：`SCRIPT_MANIFEST` 补 `crew-model.py`、`plan-archive.py`（27 项），项目 upgrade 后两脚本随源安装。
- **验证档**：新增测试文件 5 个（rotate 三夹具/报告完整性/C1 唤醒链/C2 生命周期/ctx 观测）共 57 例；verify-crew 新 feature 4 项规格（plan-status-rotate-order、crew-claude-report-integrity、crew-model-guardrails、plan-archive、dispatch-claude——verify 工位 2c8b9c1）。

## 2.2.31 — 2026-11-14

guard 空闲兜底改版（guard-noise 流，D7 对抗审查 PASS 后实施）：止历史「报平安」噪音，堵回口敞口。

### 变更

- **guard 空闲兜底改状态变化驱动**：`guard.idleWakeRounds` 默认 30→0——`0`＝新口径：仅兜底盲区两桶（Backlog 暂停 ⏸/⛔ 与排队到期）逐轮集合 diff，指纹与待补发增量落 `<crew-dir>/guard.state.json`（原子写，跨重启可比较，重启同状态不重复叫醒）；安静期变化→下一轮叫醒一次只含增量；无变化零叫醒（guard.log 每 30 轮存活心跳行；存活证明=看板 mtime 300s 心跳+心跳行+doctor pid 判活）；变化只受全局冷却、不受 pending 心跳压制，被吞增量持久化、冷却期满补发一次；⏸ 排队条目「今天 ≥ 文本中 YYYY-MM-DD」视为变化一次性叫醒；pending/在跑/blocked/审批变化打断安静期、由既有通道承载（不进指纹，2.2.30 已验收行为不变）。`>0`＝显式恢复旧口径（安静期报平安+全量清单，行为不变）；首轮建基线不叫醒；审批残留（FB-054 开口）不进指纹。
- **`_parse_backlog` 已完成判定前置**：「已完成」/「✅」/DONE_RE 判定先于 ⏸/外部标记匹配——修复「✅ 已完成（…；待 Captain 签认）」被误归「⏸ 待外部」（本仓 portfolio T40–T49 实证），不再给空闲兜底清单制造假变化；排队桶文本带阻塞列全文（供到期解析）。
- **G2 规则同步**（`references/crew-rules.md`）：最低可见性载体改「看板 mtime 心跳 + guard.log 存活心跳行 + doctor pid 判活」，明确 `idleWakeRounds=0` 合法语义（状态变化驱动接管），消除规则文本与 `0=关闭` 配置语义的自相矛盾；G3 ⏸ 排队可见性括号同步。
- **plan-status 看板结构化字段**（board-align 工单）：Phase 块 lint 白名单允许 `- 依赖:`/`- 在途:`（错误文案同步六形式，非法行仍拒绝）；`--brief`/看板流表（同一渲染函数）加「依赖」「预计结束」两列——依赖取 portfolio 同名 Phase 块行文本，预计结束从 `- 在途:` 解析 `预计结束 MM-DD`（容忍 `MM-DD HH:MM`），缺省/异常显示「—」；格式异常走卫生提醒（默认不阻断，--strict 才失败）。

## 2.2.30 — 2026-11-14

公共功能批（CASE 两项公共实践升技能）：模型切换执行器 + plan 段级归档执行器，均为默认 dry-run、显式 `--apply`，标准库实现。

### 新增

- **A `crew-model.py` 模型切换执行器**：`settings`（qoder 改 `agents.overrides[*].modelConfig.model`；claude 改顶层 `model`，提示 per-role 路由在 orchestration.json）+ `panes`（运行中 pane 批量 `/model` 直切）双子命令；三运行时适配（opencode 明确拒绝）；目标模型无默认值；默认只处理本 workspace（`HERDR_WORKSPACE_ID`/`--workspace`，缺一拒绝防跨项目误伤）；working 跳过、未见提示符不硬切、切换后回读核验（qoder 状态行 `[<model>]` 为强证据，`Model set to` 有 feedback #35 误报实证）；改前备份（5 份滑动窗口 + 同秒递增后缀防覆盖）；`herdr-cheatsheet` §7 指针。
- **B `plan-archive.py` plan 段级归档执行器**：流 `--task <slug>` 处理 `task_plan.md`（Next Step 已完成/最近完成 >10 裁剪归档，其余段不动）与 `progress.md`（≥40KB 或 ≥100 条触发；里程节式裁到 `--keep` 条同 `--rotate` 口径；日期段式整段迁移、保护最近 2 日与交接段）；flock 非阻塞占用即拒绝；读入后二次 sha256 复核防 TOCTOU；先写归档 fsync 再原子重写 live；归档头含来源/操作者/截止边界/before-after/源 sha256；同日追加分段；`--task all --apply` 拒绝；portfolio progress 仍归 `plan-status.py --rotate`（两锁并存）；`plan-discipline` §5.2 指针。CASE 口径 diff 与取舍见脚本头注释（阈值 400 行→40KB/100 条等，依据 §5.2 正文）。

## 2.2.29 — 2026-11-14

上下文瘦身批（CASE 新舵接手 188k 实测驱动）：工具输出默认瘦身 + 交接读取口径，所有默认瘦身均保留显式展开开关（`--verbose`/`--all`/`--full`/`--json` 不变，不删调试能力、不破坏机器解析）。

### 变更

- **S1 `crew-msg.py ls --mark-read` 默认只回计数**：默认输出仅「标记 N 条 + 游标路径」（原 219 条回执全回显 ≈17KB）；`--verbose` 保留旧展开能力；`--json` 结构不变。
- **S2 `dispatch.py status` 默认只列在线 agent**（working/idle/blocked/pending），历史/done 折叠为「历史/done N 个（--all 展开）」计数行；新增 `--all` 展开全量；`--json` 保持全量结构并新增 `agentsDetail`。
- **S3 `crew-preflight.py` 未读展示默认 ≤3 条** + 「…另有 N 条（--full 展开）」；新增 `--full` 展开全量；`--json` 结构不变。
- **S4 `plan-status.py --handover` 人类输出硬上限 32KB→8KB**：超限按既有 SHRINK_STEPS 确定性收缩 + 硬截断并标注「已截断，详情见 plan」；必读预算 32KB 语义不变（封顶/超预算判定与阈值显示仍按 32768，完整信息在 plan）；helm 模板「输出自身硬 ≤8KB」同步。
- **S5 交接 Next Step 只取未完成首条**：`--handover` 活跃流/portfolio Next Step 与 `--brief` 流表同口径——跳过 `- [x]`/`- ✅`/行首 `✅`（容忍缩进空行），已完成项折叠计数「（另有 N 条已完成）」；helm 三 runtime 模板「Next Step **未完成**首条（跳过 `- [x]` 已完成项，折叠计数；grep）」+ firstmate 三 runtime 换舵段同步。
- **S6 首报带 `handoff_read_bytes=<n>`**：`crew-msg.py write` 新增可选 `--handoff-read-bytes <int>`（非负 int 校验，非法拒绝且不落文件；字段可选不阻断旧调用）；helm 三 runtime 模板首报格式 + guard 继任 prompt 同步提醒。

## 2.2.28 — 2026-11-14

批修：FB-051/052/053/054/041+048(a)/042/043/055/057 + T65 + T69（S1–S7 修复批，含两轴评审与 subA/subB 互检共 13 项收敛）+ S9 工位 cwd 修复（AMEND-5）+ AMEND-6 compact 操作口径进两层剧本。

### 新增

- **FB-051 已读游标两键映射**：`crew-msg.py` 新增 `inbox_receipt_index`（stem 表与内容 id 表分表，4b① 键碰撞时内容 id 优先解析并进 warning——CASE 侧时间戳前缀文件名的回执不再永久未读，也不再标错对象）；游标统一写 canonical 内容 id。
- **FB-053 unrouted 显式失败**：`push --to` 目标与已知 agent 名/registry 路由都不匹配 → `delivery=unrouted`、ok=false、rc=3，stderr 告警并提示可用目标；结构化原因码（4b② `UNROUTED_NOT_IN_LIST`/`UNROUTED_NOT_AGENT_NAME`，子串匹配降兜底）；agent list 环境性失败维持 notification 兜底不误伤。
- **FB-055 Phase 0 升技能层**：新增剧本 `templates/playbooks/dispatch-preflight.md`（原设计意图审查 + 行为参数给依据）；crew-rules D 节新增 D9。
- **T65 `dispatch.py tab create --near <agent>`**：herdr socket API（NDJSON unix socket）封装 `tab.move`——新 tab 就近建在目标 agent 所在 tab 之后一位（锚重取防并发漂移；move 失败消息附新 tab id 便于清理）。
- **T69 worker ctx 硬门（Captain 口径 >40% compact、≥60% 关闭重建）**：`dispatch.py prompt` 前置 ctx 门（>40% 拒派 + compact 保真清单、≥60% 拒派要求关闭重建、ctx 解析不出 fail-closed 拒派 + `--allow-unknown-ctx` 逃生门；helm/firstmate 编排角色豁免；拒派落 agent-log `result=refused-ctx`）；`crew-guard.py` `_scan_worker_ctx` 逐 worker 扫描（>40% 入叫醒附保真清单、≥60% 附重建建议、解析失败按 agent 去重记日志不静默、firstmate 按 registry role 排除）；`agent-log` prompt 行补 `sender`/`task`/`ctx`；**compact 保真清单**（Captain 硬要求原文）进拒派输出/guard 告警/两层剧本/模板；三栈 worker ctx 口径统一 30%→>40%/≥60%（herdr-cheatsheet、firstmate-dispatch、autonomous-run 同步），helm/firstmate 自身交接阈值（30% warn/50% 交接）不动。
- **FB-057① guard 快速叫醒差集边沿**：`prev_working` 由总数改名单集合（herdr + claude runs 口径 `claude:{role}:{pid}`，探针排除），任一 worker 完成即叫醒核收（不要求全部转 idle/有待办）；被冷却吞掉的边沿记 guard.log；消息带完成名单与核收指引。

### 修复

- **FB-052**：notify 对 done 目标不再判「目标不可用」——跳过 pane 注入、落收件方 inbox 兜底（`delivery=inbox_fallback`）。
- **FB-054 审批残留**：agent idle/done 的开口视为审批结束，抑制只在 guard 叫醒判定层（crew_approvals 公共返回不动，注入前安全检查不受影响）；callId 畸形只标注不抑制；超龄 >30 分钟记残留日志（4c① 按 agent|callId keyed 去重，时变年龄不再刷屏）；匹配失配 fail-open。
- **FB-041/048(a)+FB-057③ worker 回执纪律**：三栈 runner/scout 模板加「报告+回执成对、无回执不得结束回合」硬门槛（reviewer 同步 needle 短语）；`dispatch.py prompt` 自动追加回执要求行（`--no-require-receipt` 可关）。
- **FB-057②**：见上（prompt 自动回执行）。
- **4b③**：`worker_ctx_ratio` pane read 命令异常归一 (None, reason) 统一进 fail-closed（逃生门对该路径有效）。
- **4c④**：guard pending 心跳豁免扩为 `not (fast_wake or ctx_alerts)`（纯 ctx 告警不被心跳误压 15 分钟）。
- **FB-042/043**：核对为 2.2.18 已闭环，本版不重做（`canonical_rel` 键归一 + release.md 现役 runtime 判读已在）。
- **S9 工位 cwd 落 home**：`dispatch.py tab create`/`pane split` 缺省补 `--cwd <root>`（显式值优先；T65 `--near` 同补且 move 语义不变）；`cmd_start` 启动后校验工位 cwd==项目根（不符 stderr 告警 + agent-log `cwdMismatch`，不阻断）；tab/pane/start 的 agent-log 行补 cwd/cwdExpected 字段。

### 文档

- crew-rules G2 快速叫醒条款 + FB-054 抑制口径 + idleWakeRounds 默认值漂移修正（5≈10→30≈60，T64 遗留）；G2 冷却语句去重。
- verify-crew（项目层）新增 `worker-receipt-pairing.md`、`worker-ctx-gate.md` 两 feature。

### 测试

- 新增 11 个 `test_2228_*.py`（FB-051/052/053/054/055/057a/057b/041-worker/t65/t69/s9-cwd），全量 1669 passed / 1326 subtests；既有契约测试按行为变更同步（unrouted、done 兜底、差集边沿、40/60 口径、claude runs key、tab/pane 缺省 cwd）。

### 资产与验证注记

- S-6：工单 S2 文字「reviewer/**verifier**/runner/scout」中的 verifier 在三栈 `templates/agents/` 无独立模板（终验语义由 reviewer 承载）——按实际资产 reviewer/runner/scout 实施，非模板缺失。
- 终验注记：S9 路径③「已有 pane 直接 pane split」live 复现缺位（herdr 对测试 pane 执行 split rc=1，属 herdr 侧行为）——同构以代码+夹具佐证（test_2228_s9_cwd_default 覆盖缺省注入/显式优先/--near 三路径），真实动作证据覆盖 tab create 与 start 校验路径（s9-fix-live.txt）。

## 2.2.27 — 2026-11-13

T57：dispatch claude runtime 三栈一等公民（切片 A+B 同批，评估报告方案 A）。修复 R1（claude statusline ctx 假 0 → guard 自动交接静默失效）与 R2（guard 交接按 runtime=qoder 单值假设错启动继任舵）两枚阻断级连锁风险；顺带 T64（idle 兜底默认 10→60 分钟）。

### 新增

- **dispatch claude 交互工位**：`--runtime claude` 全链一等公民——compose/start/prompt/close/托管；`deliver_claude`（herdr `--kind claude` 启动 + 首条消息注入 `.claude/agents/crew-<role>.md` 角色装配，沿 helm-9 过渡验证路径）；模型经 `-- --model` 透传（T56 口径）；`--permission-mode` 归一化 claude 形态（`bypass_permissions`→`bypassPermissions`）；组合产物守卫（`.claude/agents/crew-<role>.md` 缺失/过期拒绝）。
- **runtime 三栈化**：`RUNTIMES=("qoder","opencode","claude")`；`role_file_path`/`locate_role`/`discover_roles`/`registry_runtime_resolution`/`PROJECT_FRONTMATTER_FIELDS` 三元化；R7 backwards——旧过渡记录 `runtime=qoder+actualRuntime=claude` 读作 claude（`effective_runtime` 单点兼容，actualRuntime 不再写入，close 后自然淘汰）；解析到无文件 runtime 时干净拒绝（不 IndexError）。
- **技能模板 claude 栈**：`templates/agents/claude/` 7 个角色基类（对照 qoder 栈语义：通信/审批/报告落盘/模型通道按 claude 交互工位改写）。
- **`.claude/agents` 生成链（评估 N2）**：init `role_stub_path`/`composed_agent_path`/`composed_agent_text`/stub 与 roleStubs 枚举三栈化——claude 组合产物含基类 `disallowedTools`；upgrade 经 regenerate 自动带出（N2 手工快照漂移根治）。
- **doctor 三栈**：`role_entries`/`nested_role_files`/`check_role_composed` 认 `.claude/agents`（crew-* 组合产物跳过、custom-* 识别）；新增 `role.discovery.claude`（落点规范）与 `runtime.legacy-registry`（旧过渡记录一次性 warn 提示清理，不自动改写）。

### 修复

- **R1 statusline ctx 取值（阻断级，my-skills 仓）**：`scripts/statusline.js` contextUsage 对齐 claude code 官方 stdin schema——`total_input_tokens`（ctx 口径 input 含 cache 读写）首选；`current_usage` input-only 三项和（剔除旧链误加的 `output_tokens`）；未上报态（total=0 + cu=null + pct=null）返回 unknown 渲染 `--`（不再产出假 `0/1M` 让 guard ratio 恒 0）；0 假 pct 真时按官方百分比反推。附 `STATUSLINE_PAYLOAD_LOG` 落盘采集开关（每 session 3 条样本）。
- **R2 guard 交接连锁（阻断级）**：`crew-guard.py` 交接 start_args 继承现役舵 runtime（`handoff_start_args`：claude→`bypassPermissions`+`--runtime claude`；opencode 不传 qoder 形态旗标；未知→现状）；`_helm_runtime` 走 R7 backwards 读法。R1+R2 同批交付（单独上线任一=把「不交接」变「错交接」）。
- **T64（顺带）**：guard 空闲兜底 `idleWakeRounds` 默认 5→30（120s×30=60 分钟，对齐 Captain「每小时心跳」口径；本仓 `.planning/orchestration.json` 已配置 30 实证）。
- **R6 过渡口径**：claude 工位审批对话框检测不到（crew_approvals 只解析 qodercli 日志）——过渡规则=注入前人工确认（orchestration-guide §5.11.2 + claude 模板提示词已写入）；transcripts 数据链留 TODO 后置票。

### 文档

- orchestration-guide §5.11 双→三 runtime 判读 + claude 审批过渡口径；herdr-cheatsheet「backend=claude 两条通道」（headless vs 交互工位）；qoder/opencode/claude 模板 `--runtime` 指引更新。

### 测试

- 新增 4 文件 40 用例：`test_t57_dispatch_claude.py`（三栈解析/backwards/并列拒绝/deliver_claude argv/产物守卫/permission 归一化）、`test_t57_guard_handoff_runtime.py`（effective_helm_runtime/handoff_start_args/T64/交接集成 R2 实证）、`test_t57_doctor_claude.py`（discovery/composed/names/legacy-registry warn）、`test_t57_init_claude_products.py`（路径契约/产物 descriptor/regenerate/manifest 登记）。
- 既有回归更新：`test_2218_fb043_compose_runtime.py` 两套→多套文案、`test_crew_guard.py` idleWakeRounds 默认 30。
- 版本 2.2.27：`SKILL.md` frontmatter 与标题、`init.py` fallback、本段、`test_crew_lint.py`、`test_220_final.py`、`test_224_retro.py`、`test_225_patch.py`、`test_2214_guard_presence.py` 版本断言同步。

## 2.2.26 — 2026-11-13

批修四项（T63+T58+T61+T62）。T63 为 P1（Captain 两次质疑「熄火了吗/你也没被叫醒」）：全仓 Backlog 全标 ⏸ 排队时待办=0，三条叫醒通道全哑，安静期零可见性；AMEND 补充根因口径与 ⏸ 两态规则。

### 修复

- **T63 guard 空闲兜底叫醒（P1）**：新增「空闲兜底」——无待办、无在跑、无卡住且总舵 idle/done 连续 `guard.idleWakeRounds` 轮（默认 5≈10 分钟，夹取 0–240，0=关闭）→ 报平安叫醒 + Backlog 清单（不含已完成；可派/⏸/⛔ 全列）；受全局冷却去重、触发后计数清零；总舵 working/blocked/缺失不累计。**Backlog ⏸ 两态（AMEND）**：⏸ 行仅当含外部条件语义（待 Captain/待 C/留 Captain/待拍板/待评审/待授权/待窗口）才排除（「⏸ 待外部」）；其余 ⏸（下批/batch/评估中等排队语义）计「⏸ 排队」——计入待办数据但不触发即时叫醒，由空闲兜底承载；⛔ blocked 行只进兜底清单。`scan_todos` 返回三元组（pending/residual/paused），`--once --json` 增 `backlogPaused/idleQuietRounds/idleWake`；crew-rules G2/G3 同步 ⏸ 口径防漂移。
- **T61 release.md 剧本对齐默认 push（P2）**：Phase 3 push 改默认执行（Captain 2026-11-13 口径：push 不设授权闸门，commit 后默认 push 技能源发布分支与 my-skills `origin/master`）+ 远端 HEAD 核对（`git ls-remote`，记录 push 前后 hash）+ local-only 仓例外注明「local-only 不推」。
- **T62 plan-status 看板可用性三改（P2，CASE 回执 `helm6332-board-hygiene-20261113-1` 建议）**：①流表表头「完成数/健康」→「阶段完成数/健康」（口径为 Phase 完成数，防与勾选数混淆）②plan section 标题尾部括注归一（`## 最近完成（最近 5 条）` 命中「最近完成」）③hygiene 三类新提醒（默认提醒 `--strict` 阻断）：`progress-date`（progress 条目缺日期前缀）/ `plan-unregistered`（有 plan 未登记 portfolio Phases）/ `phase-status-mismatch`（portfolio Phase complete 但引用 plan 内 Phase 未 complete）。

### 文档

- **T58 verify-crew（项目技能，不随技能分发）**：补 `crew-claude-model-flag` feature 配方——claude 通道模型级联解析（playbook 角色>全局角色>default，`meta.model_source` 记来源）、`--model` CLI 传参（不走 env）、空模型通道默认、超时证据、meta 记录；驱动配方 = `test_2223_t56_model_flag.py` + builder-flash-verify 实跑证据。

### 测试

- `test_crew_guard.py` 新增 `BacklogPausedScanTest`（⏸ 三桶解析与两态）与 `IdleBackoffWakeTest`（N 轮兜底/未达不叫/helm working·blocked 不叫/0 关闭/冷却去重/计数清零），既有 scan_todos 用例解包三元组。
- 新增 `test_2226_t62_board_usability.py`：表头断言、括注归一、三类 lint 各一例（正/反）。
- `test_2216_t44_brief_lint.py` BRIEF_HEADER 同步新表头。
- 版本 2.2.26：`SKILL.md` frontmatter 与标题、`init.py` fallback、本段、`test_crew_lint.py`、`test_220_final.py`、`test_224_retro.py`、`test_225_patch.py`、`test_2214_guard_presence.py` 版本断言同步。

## 2.2.25 — 2026-11-13

T60 小修：修复 2.2.24 独立审查（`.planning/patch-2224/evidence/review/review-2223-2224.md`）判定的 B1/B2 阻断，补齐 dispatch 默认权限模式与 opencode 静态度量。

### 修复

- **B1 `--auto` 不存在**：`--auto` 在 dispatch/herdr/opencode CLI 全链路均不存在（argparse rc=2）。D8、herdr 速查表、opencode firstmate 模板、`CONTEXT` 骨架、firstmate-dispatch 技能统一改为「qoder 经 `--permission-mode bypass_permissions`；opencode 的 YOLO 由角色模板 frontmatter `permission:` 块承担，不经 CLI 旗标」。
- **B2 opencode 记录失真**：`dispatch.py start` 对 opencode 分支显式传 `--permission-mode` 直接拒绝（rc=2，提示权限由角色模板承担），不再把从未生效的 CLI 值记进 registry/agent-log；opencode 记录口径改为 `permissionMode=template`（实际生效机制）。
- `crew-claude.py` argparse description 去掉旧口径「env 传参」，与 `--model` 实现一致。

### 新增

- **dispatch 默认权限模式**：配置 `agents.permissionMode`（默认建议 `bypass_permissions`；`init.py` 默认配置已含）。qoder 未显式传 `--permission-mode` 时自动补传，registry/agent-log 记录 `permissionModeSource`（explicit/config-default）；显式传参以显式值为准。`config_preflight_errors` 校验该键类型。
- **pane-audit opencode 静态校验**：按 dispatch registry 的组合产物 frontmatter 校验 `permission:` 块（不做进程级），缺失告警 `opencode-permission-missing`；qoder `yolo-missing` 行为不变。

### 测试

- `test_dispatch.py`：fake herdr argv 断言覆盖显式/配置默认两态；opencode 显式传参 rc=2、记录 `template`；原「无参记空」保持。
- 新增 `test_2225_permission_mode.py`：生产目录 `--auto` 清零、D8/cheatsheet/模板口径、crew-claude help、pane-audit opencode 静态判定。
- `test_2224_yolo_dispatch.py` 纠正 opencode 断言，删除抄实现字面量的静态断言（行为断言移至 `test_dispatch.py`）。
- 版本 2.2.25：`SKILL.md` frontmatter 与标题、`init.py` fallback、本段、`test_crew_lint.py`、`test_220_final.py`、`test_224_retro.py`、`test_225_patch.py`、`test_2214_guard_presence.py` 版本断言同步。

## 2.2.24 — 2026-11-13

T59 小修：YOLO 派单口径补齐（CASE `req2-docalign-scout-1` 启动缺 `--permission-mode bypass_permissions`，Captain 报障实测——副舵派单经正规 dispatch 通道但漏传权限参数，YOLO 要求此前只写在速查表一行，角色模板与规则正文均无；dispatch 日志也不记该字段，事后无法巡检）。

### 新增

- **crew-rules D8 YOLO 派单**：`dispatch.py start` 派 worker 一律带 `--permission-mode bypass_permissions`（qoder）/`--auto`（opencode），所有角色无例外（含 scout/runner/planner）；派单记录与回执写明 permissionMode；门禁不放宽。
- **firstmate 双栈模板派单段**加 YOLO 硬口径（qoder 版 bypass_permissions / opencode 版 `--auto`）与发送前自检要求。
- **pane-audit `yolo-missing` 巡检**：pgrep qoderclicn 读 `/proc/<pid>/cmdline`，工位缺 `--permission-mode bypass_permissions` 告警（仅报告，next 指引按 D8 重启）；`yolo_missing_entries` 纯函数 + `collect_qoder_cmdlines` 采集器，`audit()` 经 `yolo_entries` 注入可测。

### 修复

- `dispatch.py` start：registry 条目与 agent-log 行补记 `permissionMode` 字段（空=未传/通道默认），补可观测缺口。

### 测试

- 新增 `test_2224_yolo_dispatch.py`（规则/双栈模板/dispatch 记录静态断言 + pane-audit 判定/注入/清洁三态）；`test_dispatch.py` 补 permissionMode 记录两例（显式/缺省）。
- 版本 2.2.24：`SKILL.md` frontmatter 与标题、`init.py` fallback、本段、`test_crew_lint.py`、`test_220_final.py`、`test_224_retro.py`、`test_225_patch.py`、`test_2214_guard_presence.py` 版本断言同步。

## 2.2.23 — 2026-11-13

T56 小修：claude 通道模型传参 env → `--model`（实测 `~/.claude/settings.json` env 块覆盖子进程 `ANTHROPIC_MODEL`，按角色指定模型静默失效；网关模型发现开启后 `--model` 纯文本/带工具均正常——T39/FB-036 的 env 方案与旧证据过期，证据 crew-orchestrator `.scratch/model-routing-20261113/{ov,mf,mt}.json`）；`init --refresh-block` 块最新时仍重算 manifest configHash（FB-048，doctor manifest.config warn 的 next 修复路径失效）。Captain 直令（agents 全量 backend=claude，builder=glm-5.3-flash、planner/reviewer=glm-5.3）后实测发现，helm 直跑发布。

### 修复

- `scripts/crew-claude.py`：model 非空追加 `--model <model>`，删除 env 注入与 `env=env` 透传；docstring 传参口径同步。
- `scripts/init.py`：`refresh_block` 块未变分支在 configHash 过期时重算并落 manifest + install-log（`files: []`），一致时保持零写入；不写 skillVersion（T33 口径不破）。
- `references/herdr-cheatsheet.md` backend=claude 行：传参口径 env → `--model`。

### 测试

- `test_2215_t39_claude_wrapper.py` 三处断言翻转（`--model` 在 argv、不注入 env、空模型无 `--model`）；新增 `test_2223_t56_model_flag.py`（静态防回退 + refresh-block configHash 重算/零写入两分支）。
- 版本 2.2.23：`SKILL.md` frontmatter 与标题、`init.py` fallback、本段、`test_crew_lint.py`、`test_220_final.py`、`test_224_retro.py`、`test_225_patch.py`、`test_2214_guard_presence.py` 版本断言同步。

## 2.2.22 — 2026-11-13

CASE 验证红线通用部分吸收：VR 文档（VR1–VR6）/真动作验证剧本/验收口径接线（A3.4、A4.4、A5.4、A5.8）/角色模板指针/防副本/T50 汇报首句业务术语；两轮对抗审查 BLOCK → 清零复评 PASS，互检/两轴评审/独立终验全 PASS，本地发布（push 未执行）。

### 新增

- **`references/verification-redlines.md`（VR1–VR6）**：证据层级、产品路径/执行模式（绕行需 Deviation/Captain 批准，浏览器自动化属产品路径）、口径当天同步、凭据指针、顶层验证、熔断建议；每条给与 A/F/X 编号的映射；纯指针不复述 X4/A4/D7 正文与 A3.1/F6 全文，不含 CASE 特有词。
- **真动作验证剧本 `templates/playbooks/real-action-verification.md`**：83 行六检查点（前置检查/执行/取证时点/顶层验证/停止与熔断/证据清单与收口）；规则只引 VR1–VR6 编号；`templates/playbooks/README.md` 登记适用类型。
- **验收口径接线**：`crew-acceptance.md` 新增 A3.4 三分法（业务功能按 VR5 顶层入口实测；技能/规则/模板/提示词/文档类按 F6 分级；调研/评审/发布维护类按 A2/F1/F14 核验；未列类型按最近似档判定）；A4.4/A5.8 各加一行 VR 指针；A5.4 扩写（首句业务术语/技术明细分离/正反例/自检，T50）。
- **规则接线**：`crew-rules.md` F6 加 VR1/VR5 指针；X4 补禁止位置「仓库、证据与对话」与「平台（含平台数据目录）」消歧；G6/R5 不动。
- **角色模板**：builder/reviewer/firstmate/runner/helm × qoder+opencode 双栈各加 `{{skill_root}}/references/verification-redlines.md` 指针；builder/runner 双栈另加真动作剧本指针；7 角色双栈汇报处并入 T50 首句业务术语要求；`templates/AGENTS-编排节.md` 补 VR 指针。
- **防副本**：`verification-redlines.md` 纳入 doctor `COPY_BASENAMES`/`source_names`、init `COPY_BASENAMES`、crew-lint `EXTRA_DOCS` 三处脚本清单；本仓 `scripts/crew-lint.py` projectScripts 副本同步。

### 修复

- 删除 A3.4 内部审查编号「（S-R6）」，生产 references 不再含 `S-*` 形态编号；新增 grep 防回退断言（生产 references 全量扫描）。
- 对抗审查两轮 BLOCK（首轮 3 阻断 + 11 建议 + S-12 上抛；复评残留 B-R1 + 6 建议）→ 逐条处置并清零复评 PASS；互检 PASS（0 阻断 + 4 建议）、两轴评审 PASS（0 阻断 + 3 建议）、独立终验 PASS（0 阻断 + 1 建议 + 2 观察）。

### 测试

- 新增 `test_2222_verification_redlines.py`、`test_2222_real_action_playbook.py`、`test_2222_templates.py`、`test_2222_t50_report_terms.py`；同名副本 fail 与不同名不误报夹具分落 lint/doctor/init 测试。
- 全量 pytest 0 fail（本版 1482 passed + 1226 subtests）；`crew-lint`（含 `--purity`）、`plan-status --selftest`/`--playbooks` 全绿。
- 版本 2.2.22：`SKILL.md` frontmatter 与标题、`init.py` fallback、本段、`test_crew_lint.py`、`test_220_final.py`、`test_224_retro.py`、`test_225_patch.py`、`test_2214_guard_presence.py` 版本断言同步。

## 2.2.21 — 2026-11-13

FB-046 自动驾驶停摆修复：A 报告写入通道 / B guard 卡死检测 / C 周期心跳 / D 模板预防；独立对抗审查两轮 BLOCK → 清零复评 PASS 闭环，互检/两轴评审/独立终验全 PASS，本地发布（push 未执行）。

### 新增

- **A 报告写入通道 `scripts/crew-write.py`**：核心是「正文不进 Bash 命令文本」——主通道 `--from-transcript` 从当前 agent 会话 JSONL 取最近一次 tool_result 之后最后一个 ```crew-report 围栏原子落盘（命令文本只有参数）；兜底 `--from-file`；路径边界（项目根内、`.git/` 外、防 `..`/symlink 逃逸、单文件 ≤2MB）、空正文/NUL 拒绝；`--check-stdin` 内置 tie 重演自检（≤40）与 `\brm(dir)?\b` 词拒收，禁止拆段/编码规避。qoder/opencode 模板 9 文件 10 处旧「单引号 heredoc 写 /tmp 再 cp」文案替换为按 runtime 分流的通道口径（qoder transcript / claude stdout / opencode 或带 Write 角色 Write / 无 Write 分段兜底）。
- **B guard 卡死检测 `scripts/crew_approvals.py`**：agent→session→segment→run 日志映射（pid 从 herdr 补、manifest 回退）+ `[permission-ask] prompt`/`settle` 按 callId 配对（dialog 不闭合，保守口径）；`guard.approvalWaitMinutes=15`（夹取 1–240）+ repeat/grace/max 阶梯与 agent+callId 去重；安全矩阵——未闭合审批 pane 只通知不注入，`guard._wake`、`crew-msg.py` herdr 推送、`dispatch.py prompt` 三条注入路径共用同一检测器，打断走 Captain close/re-task 决策；真实 run 日志回放命中事故条、现场扫描零误报。
- **C 周期心跳（与事故解耦）**：pending 且真 idle（idle/done，不含 working）才叫醒，复用 G2 单通道并与 B 同轮去重；`guard.wakeCooldownMinutes=10`/`guard.pendingHeartbeatMinutes=15` 可配置（夹取 1–240，`upgrade.py --rollback` 可回滚）。
- **D 模板预防**：删除执行型「单命令 >5 分钟无返回→blocked 回执/结束」设想（挂起会话不运行模型循环，无法执行），改为预防型条款「审批等待不可自救，检测职责归 guard 卡死检测」；grep 测试防回退，模板行数预算未破。
- `crew-rules.md` G2/G4 与 `orchestration-guide` 同步 awaiting_approval / 心跳口径；`manifest` 登记 `crew-write.py`/`crew_approvals.py` 两个新受管脚本（init/upgrade/doctor/release-check 全链路）。

### 修复

- 对抗审查两轮 BLOCK（4 阻断 + 7 建议）→ 按建议改版（A 主通道 transcript、B 安全矩阵、C 并入 B 去重、D 改预防）→ 清零复评 PASS（阻断 0）；互检 PASS（0 阻断 + 7 建议，注入面两小项下批首单）；两轴评审首评 BLOCK（R-1 性能测试缺失）→ 补测 2 条（>1MB 日志尾部解析、20 agent 单轮上限）→ 同一 reviewer 复评 PASS；独立终验 PASS（0 阻断 + 2 建议）。
- 评审 S-7 G2 文字随 R-1 补测同步（working 含 claude run 永不催）。

### 测试

- 新增 `test_2221_write_channel.py`、`test_2221_stuck_detect.py`、`test_2221_heartbeat.py`；适配 `test_crew_guard.py`（隔离真实日志/冷却夹具）、`test_crew_msg.py`（process-info 失败分支 mock）、`test_2215_t32_report_writing.py`（旧 heredoc 文案断言迁移为新条款，防回退结构保留）；先红后绿。
- 全量 pytest 0 fail（本版 1441 passed + 1137 subtests）；`crew-lint`（含 `--purity`）、`plan-status --selftest`/`--playbooks` 绿。
- 版本 2.2.21：`SKILL.md` frontmatter 与标题、`init.py` fallback、本段、`test_crew_lint.py`、`test_220_final.py`、`test_224_retro.py`、`test_225_patch.py`、`test_2214_guard_presence.py` 版本断言同步。

## 2.2.20 — 2026-11-12

关键决策对抗审查硬门（D7）、窗口对账回收（crew-reaper）、交接残留根因（FB-045），含互检/评审补口与本地发布。

### 新增

- **A/D7 关键决策对抗审查硬门**：`crew-rules.md` 新增 D7，`crew-acceptance.md` 新增 A3.3；qoder/opencode 的 helm/firstmate 四份模板在派单/收口/值守处写明「涉主数据/架构口径/验收口径/数据安全/范围变更的关键决策，实施前必须独立 Reviewer 对抗审查；Captain 直令不豁免（取证可并行）；阻断清零才实施；收口/评审门缺证据即阻断」；新增 `templates/playbooks/adversarial-review.md`（Frame/Review/Clear 只读骨架）并在 README 登记；`templates/AGENTS-编排节.md`「决策与门禁」接线（init 升级后自动获得）；F1 收口核对抗审查结论与证据。
- **B 窗口对账回收 `scripts/crew-reaper.py`**：对账 dispatch 注册表 + 现役总舵（`guard.handoff` / registry）+ herdr pane/tab 现状；多个「总舵」tab 只保留现役，其余仅在 pane 全空或 agent idle/done、无 working/blocked/unknown、非聚焦、非白名单时先 pane close 再 tab close；旧 helm 残留同口径；无法判定（缺 handoff / 多候选 / 字段矛盾 / workspace 未知）零关闭只报告；默认 dry-run，`--apply` 才执行，统一走 dispatch；`--snapshot` 夹具与 `--apply` 互斥（rc=2）。登记进 `SCRIPT_MANIFEST`，init/upgrade/doctor/release-check 全链路覆盖；四份角色模板定时自检接入 `crew-reaper.py --apply --json`；guide §5.12 写明用法、对账三源、安全与 best-effort 边界。
- **C 交接残留根因（FB-045）**：`crew-guard.py` 交接以 `oldPane` 反查 `oldTab`（pane list 权威、agent list 兜底），缺失/不一致以反查为准并写回 handoff + 告警，反查不到 fail-soft；`phase=done` 后对残留旧 helm 一次有界回收（仅 idle/done、非现役、非聚焦、非白名单；working/blocked/unknown 不关）；新增手工 handoff 字段校验；`pane-audit.py` 增「多个总舵 tab / 旧 helm 残留」finding（默认只报告，`--apply` 走 dispatch）；guard 每 15 轮调用 `crew-reaper.py --apply --json`（失败只记日志）；`crew-rules.md` G7 与 guide §5.11.1 同步交接口径。

### 修复

- 互检 B-1：pane-audit 在 handoff `done+failed` 时回退 registry 会把失败继任当现役并可关闭真实现役 tab——现统一判为无法判定（unknown），不回退 registry，负向测试锁定零关闭。
- 互检 S-1–S-7：`--snapshot` 与 `--apply` 互斥；reaper 与 pane-audit 现役判定跨实现一致性测试；workspace 无法判定时零动作只报告；G 编号与模板同步（G1–G7）；best-effort 边界写入 help/docstring/guide；C 单先红证据补缺记观察。
- 两轴评审 R-1：`crew-reaper.py` 未进 `SCRIPT_MANIFEST` 导致 init/upgrade/doctor/release-check 四处漏装且假绿——已登记并做删装/复原实测；S-1/S-2（互斥、guide 分工口径）同批修正。

### 测试

- 新增 `test_2220_adversarial_gate.py`、`test_2220_reaper.py`、`test_2220_handoff_rootcause.py`；补 `test_pane_audit.py`、`test_2211_patch.py`、`test_2217_docs_delivery_runs.py` 等断言（先红后绿）。
- 全量 pytest 0 fail（本版 1370 passed + 1012 subtests）；`crew-lint`（含 `--purity`）、`plan-status --selftest`/`--playbooks` 绿。
- 版本 2.2.20：`SKILL.md` frontmatter 与标题、`init.py` fallback、本段、`test_crew_lint.py`、`test_220_final.py`、`test_224_retro.py`、`test_225_patch.py`、`test_2214_guard_presence.py` 版本断言同步。

## 2.2.19 — 2026-11-12

交接必读硬达标（A）与进度看板人类可读 v2（B），含互检/评审补口与本地发布。

### 新增

- **A 交接摘要与硬预算**：`plan-status.py --handover` 摘要重构——Goal ≤2 行；每活跃流一行（plan 路径 + 当前阶段 + Next Step 首条 ≤200 字符 + 待 Captain 计数）；待 Captain ≤3 条标题 + 溢出计数；recent progress 3 条；未处理通知段保留。预算按 D-2 只计实际要求读的段（摘要 / brief / 活跃流整行 / feedback 待复盘命中 / handoff），整看板与整 plan 不计入且不重复计算，输出「只读段」说明；stdout 硬 ≤32,768B，超限按 D-3 确定性截断并标注「已截断，详情见 plan」；只读不写文件。helm（qoder/opencode）交接白名单、`plan-discipline` §5.1.4、`crew-rules` F11 同步新口径。
- **B 看板人类可读 v2**：`--write` 输出改为「现在状态一句 + 健康图例 + 今日变化 ≤3 行 + 待 Captain ≤5 条 + 流表（排序＝活跃 → 待立项 → 已完成折叠，活跃永不截）+ 最近完成 ≤5 条 + 偏差/Backlog 计数 + 证据/plan 指针」；体量 ≤120 行且 ≤24KB，超限按行确定性截断并给指针；`--brief` 与看板同表头/待 Captain 计数/今日变化来源；`plan-discipline` §3/§5.1 同步，`BOARD_VERSION=v2`（旧 v1 看板判过期）。

### 修复

- 互检 B-1：预算封顶时输出封顶前原值（`raw_total` + 缺口归因到实际被截分项）与 handoff 过大可执行提示，不低报真实必读；S-1–S-5（活跃流整行计入且不重复计、溢出指针、现在句拆活跃/待立项、raw 精确边界 32,768/32,769、规则口径对齐）。
- 两轴评审 R-1：看板流表排序改为活跃 → 待立项 → 已完成折叠，活跃/待立项不被已完成挤出（含回归测试）；同批 S1 健康图例、S2 三处旧口径、S3 `BOARD_VERSION=v2`、S4 selftest 解析断言 + negative 测试、S5 删除孤儿常量。S6–S9 记录转后续流，S10 发布阶段刷新 live 看板。

### 测试

- 新增 `test_2219_handover_budget.py`、`test_2219_board_readable.py`；迁移 `test_2213_context_budget.py`、`test_2213_rules.py`、`test_2218_fb044_handover_brief.py`、`test_plan_status_*.py` 相关断言（先红后绿）；60KB+ 看板 / 100KB plan / 50 条待 Captain / 超长 Next Step 夹具覆盖预算口径、硬上限与截断确定性。
- 全量 pytest 0 fail（本版 1271 passed + 986 subtests）；`crew-lint`（含 `--purity`）、`plan-status --selftest`/`--playbooks` 绿。
- 版本 2.2.19：`SKILL.md` frontmatter 与标题、`init.py` fallback、本段、`test_crew_lint.py`、`test_220_final.py`、`test_224_retro.py`、`test_225_patch.py`、`test_2214_guard_presence.py` 版本断言同步。

## 2.2.18 — 2026-11-12

反馈闭环（FB-041–FB-044）：评审/终验报告与回执成对、占用键统一、dispatch 双 runtime 判读、交接一屏摘要，含互检/评审补口与本地发布。

### 新增

- **FB-041 评审/终验「报告 + 回执」成对**：qoder/opencode reviewer 模板硬性要求「报告落盘后立即发回执」（回执含报告路径 + 结论 PASS/BLOCK/阻断+建议数 + 工位处置，缺回执视为未完成，不得以报告文件替代）；firstmate 收口核报告与回执成对；工单模板与 release 剧本同口径；opencode reviewer `permission.bash` 增 `python3 scripts/crew-msg.py write*` allow（S-8），无人值守不弹权限确认。
- **FB-042 占用键 canonical + 旧键兼容**：`scripts/crew-ticket.py` 占用键统一为仓库根相对路径（任意子目录/`./` 前缀解析为同一键，绝对路径/越界拒绝），旧式子目录相对键按后缀匹配兼容读取（claim 同 owner 幂等、异 owner 拒绝，新键一律写 canonical）；release 冲突仅按精确键异 owner 判定，后缀命中只清理同 owner 旧键（S-1/S-2：互为后缀不误锁、精确键缺失 no-op rc=0）。
- **FB-043 dispatch 双 runtime 注册表解析**：`compose`/`start` 无显式 `--runtime` 时按 `<crew-dir>/dispatch-agents.json` 同 role 最新 `startedAt` 记录唯一解析现役 runtime（输出 `runtimeResolvedFrom=registry:<agent>`），显式 flag 优先且不读注册表；无记录/最新并列/注册表损坏或不可读（S-4）统一拒绝并给 `--runtime qoder|opencode` 指引；release 剧本 Phase 6 ③ 与 `orchestration-guide` §5.11 ③ 写明判读。
- **FB-044 交接一屏摘要与预算**：helm（qoder/opencode）交接只读白名单与恢复顺序以 `plan-status.py --brief` 一屏替代整看板（看板仅按关键词 grep、不整读）；`--handover` 预算以 brief 字节替代整看板并输出分项；guard 自动交接 prompt 与 `firstmate-dispatch` 技能模板（第二真源）同步；`plan-discipline` §5.1 第 4 条与 `crew-rules` F11 同口径；超限提示补「写明只读段」。本仓交接必读 42,682B → 11,177B（brief 1,582B）。

### 修复

- 互检 S-1/S-2/S-4/S-8 四条已并入上述四条（release 后缀死锁与契约收紧、注册表损坏文案、opencode reviewer 回执权限）。
- 两轴评审 R-1（firstmate-dispatch 第二真源）/R-2（HINT 只读段措辞）返工闭环；R-3（release-scope 工单 JSON 驱动）/R-4（plan 登记 lint）记 D-11/D-12，本批不修。

### 测试

- 新增 `test_2218_fb041_receipt_pairing.py`、`test_2218_fb042_occupancy_keys.py`、`test_2218_fb043_compose_runtime.py`、`test_2218_fb044_handover_brief.py`；补 `test_224_retro.py`、`test_2213_context_budget.py`、`test_crew_guard.py`、`test_plan_status_handover_rotate.py` 等用例（先红后绿）。
- 全量 pytest 0 fail（本版 1234 passed + 982 subtests）；`crew-lint`（含 `--purity`）、`plan-status --selftest`/`--playbooks` 绿。
- 版本 2.2.18：`SKILL.md` frontmatter 与标题、`init.py` fallback、本段、`test_crew_lint.py`、`test_220_final.py`、`test_224_retro.py`、`test_225_patch.py`、`test_2214_guard_presence.py` 版本断言同步。

## 2.2.17 — 2026-11-12

回执到达直推唤醒（FB-039，T37 延伸）、crew-claude 运行注册与 guard 在跑口径（FB-040）、评审建议 S3–S13、维护 map 补齐与发布。

### 新增

- **FB-039 回执到达直推唤醒**：`scripts/crew-msg.py write` 对同项目 herdr agent 目标默认直推收件方 pane（复用 `deliver_qoder`，`delivery=herdr`），收件方回合已结束也能到达；保持 T37 聚焦守卫——目标聚焦/无法判定时只落 inbox + 通知（`delivery=inbox_fallback`）；跨项目/不可达/显式 `--via herdr` 保持 `notification`（T28 语义不变）；S3 `ls --mark-read` 重写游标改为 `{id: 时间}` 映射 + `setdefault`，不覆写历史标记时间；`--help`/docstring 写明 A-1 情形③界定。
- **FB-040 crew-claude 运行注册 + guard 在跑口径**：`scripts/crew-claude.py run` 期间在 `<crew-dir>/runs/` 原子写存活注册（pid/role/backend/model/started_at/out_dir/root），正常/非零/超时/异常统一清理，注册失败只 stderr 告警不阻断运行；`scripts/crew-guard.py` 每轮把存活注册计入在跑 worker（`--once --json` 增 `claudeRuns`；有待办也不叫醒），死 pid 删除并记日志、坏 JSON 忽略；**pid 复用核验**——argv 不含 `crew-claude` 按死删除、cmdline 不可读 24h 超龄忽略、缺 `started_at` fail-safe；S4 `pid_alive` 捕获 `PermissionError`/`OverflowError`，与 preflight 同口径。
- **评审建议 S5–S9/S12/S13**：S5 `plan-status.py --brief` 改显式行数上限（截断+告警，替代 `assert`）；S6 opencode helm 反向断言（防旧双口径回归）；S7 `crew-preflight.py` `_lock_held` 只读探测不留空锁；S8 preflight agent 口径纳入 linked worktree（与 guard `_in_project` 一致）；S9 `crew-evidence.py` 新增 `--timeout` 并清未使用常量；S12 `pane-audit.py` 固化 pane 内后台 job SIGHUP 语义；S13 `crew-msg.py ls --mark-read --all` 跳过 legacy 文件名（stderr 汇总，rc=0），显式 id 缺失仍整体拒绝；S10/S11 记不适用（Decisions D-3）。
- **维护 map 补齐 5 条**：verify-crew 新增 `crew-evidence` / `crew-preflight` / `release-check` / `crew-msg-cursor` 4 个 feature；`plan-status-freshness` 补 `--brief`/`--lint`、`pane-audit` 补 `--blocked-grace`、`guard-wake` 补 `guard.wake generated_at:`/2h 过期与 FB-040 runs 口径；`features/README.md` 索引与 `guard_probe.py` source wave 同步；修 HEAD 既有红测试（`test_2214` 期待已废弃的 `skill-src` 字面）。
- **文档与模板同步**：`references/crew-rules.md` R1 投递语义 + G4 在跑口径；`references/herdr-cheatsheet.md` 回执三情形与 guard 行；`references/orchestration-guide.md` registry 行与 §7.5 G4 引用；qoder/opencode 的 helm/firstmate/runner 6 个角色模板同步新行为（职责不变）。

### 修复

- **互检建议-1/2/4**：cheatsheet A-1 三情形限定；guard pid 复用永久静默（并入 FB-040 身份核验/超龄/fail-safe）；legacy 回执未读噪音处置行 + feature Gotchas；建议-3（多 workspace 同名 agent 路由取第一条）记 backlog（D-9，本批不修）。
- **评审 R-1–R-5**：R-1 verify-crew guard-wake 配方改用含 `crew-claude` 的标记子进程并重驱证据；R-2 证据重驱/注记；R-3 R1 与 `crew-msg.py` docstring 补 A-1 情形③ + docs 位置断言；R-4 guard/preflight/release-check 三处 `pid_alive` 加固 `OverflowError`（超范围 pid 删注册并记日志）；R-5 第 10 条测试先红日志注记；文字级残留 2 条（`--help` 情形③、证据计数口径）顺手修。

### 测试

- 新增 `test_2217_fb039_wake_on_receipt.py`、`test_2217_fb040_claude_runs.py`、`test_2217_docs_delivery_runs.py`；补 `test_crew_msg.py`、`test_pane_audit.py`、`test_2214_guard_presence.py`、`test_2216_docs_integration.py`、`test_2216_t40_t41_tools.py`、`test_2216_t44_brief_lint.py` 用例（先红后绿）。
- 全量 pytest 0 fail（本版 1195 passed + 975 subtests）；`crew-lint`（含 `--purity`）、`plan-status --selftest`/`--playbooks` 绿。
- 版本 2.2.17：`SKILL.md` frontmatter 与标题、`init.py` fallback、本段、`test_crew_lint.py`、`test_220_final.py`、`test_224_retro.py`、`test_225_patch.py`、`test_2214_guard_presence.py` 版本断言同步。

## 2.2.16 — 2026-11-12

交接/总舵启动 YOLO 补参（T46）、证据采集器（T40）、轮次预检（T41）、回执已读游标（T42）、发布检查汇总（T43）、看板一屏化与 plan lint（T44）、pane-audit 自动收敛（T45）、文档/模板接线，以及互检修复、独立评审与终验。

### 新增

- **T46/FB-037 交接与总舵启动 YOLO 补参**：`scripts/crew-guard.py` 自动交接与 `scripts/start-helm.sh` 的 `dispatch start` 均显式传 `--permission-mode bypass_permissions`；新增双路径参数断言（guard 注入 dispatch 断言 argv、start-helm 脚本结构化断言）；guard 以修复后代码重启并通过 `doctor --only runtime.guard`（pass 带 pid），当前总舵未重启。
- **T40 证据采集器 `crew-evidence.py`**：一条命令执行校验并把「command/rc/stdout/stderr/时间/git status」按固定标记原子落盘，rc 镜像被采命令；缺参 rc=2、写失败 `WRITE_FAILED` rc=1；纳入 `SCRIPT_MANIFEST`。
- **T41 轮次预检 `crew-preflight.py`**：一次输出 wake 新鲜度、未读回执（复用 T42 游标）、agent 状态 + ctx、看板新鲜度、guard pid 五项；单项不可用 fail-safe 标注不崩，人读 + `--json`，仅 `--strict` 非 0；纳入 `SCRIPT_MANIFEST`。
- **T42 回执已读游标**：`crew-msg.py ls --unread` / `ls --mark-read <id>...` / `--mark-read --all`；游标落 `<git-common-dir>/crew/inbox-read-cursor.json`（id 映射 + flock 原子写），inbox 文件仍为唯一真源、不改不删；游标缺失/损坏/不可写偏重复读不误漏。
- **T43 发布检查 `release-check.py`**：版本（源 frontmatter/标题/CHANGELOG/init fallback、项目 `skillVersion`、用户已装副本）、源↔用户副本↔项目安装 diff、upgrade/init/doctor、guard lock 与 `--helm` 现役舵一致性、源/my-skills 工作区干净度汇总为 pass/fail/skip 表；支持 `--json`/`--dry-run`，rc 0/1/2/3；纳入 `SCRIPT_MANIFEST`。
- **T44 看板一屏化 + plan lint**：`plan-status.py --brief` 输出活跃流一屏表（流｜阶段｜完成数/健康｜下一步｜待 Captain）+ 待 Captain 摘要 + 今日变化（≤40 行）；新增内容卫生 lint（Next Step 超长/含 ✅、🟡 无 owner、样板残留）默认只提醒（rc=0），`--strict` 才升 rc=1；既有命令契约未动。
- **T45 pane-audit 自动收敛**：`--apply` 自动关多余空 pane（非白名单、working 永不关；前台进程组组长是 shell + shell_pid 兜底 + argv 无脚本/-c 三重判空）、完成流回收 tab（非聚焦/白名单/总舵 tab）、总舵 tab 单 pane 检查；guard 交接 `tab create` 后断言 pane 数=1 并关闭多余空 pane（FB-038 根因修，失败只告警不中断）。
- **文档与模板接线**：qoder/opencode 的 helm/firstmate/runner 接入每轮预检、inbox 游标、自检默认 `pane-audit --apply`、证据用 `crew-evidence.py` 采集；`crew-rules.md`（R1 游标与「已读≠已处置」、W5 自动收敛）、`plan-discipline.md`（`--brief`/`--lint`）、release/maintain 剧本（release-check 汇总门、证据采集器）、ticket 模板同步，并补 grep 防回退断言。

### 修复

- **互检阻断 X-1/X-2/X-3**：X-1 空 pane 判空改三重判定（进程组组长/argv/shell_pid 兜底），argv 缺失或组长缺席一律只报告不关闭；X-2 新增流 Status 保守解析（`### Phase` 分段、缺省 pending、非法值告警且不回收，与 guard 口径 0 差异）；X-3 release-check 校验 guard `--helm` 与 registry 现役舵一致（不一致 fail，解析不到 skip）。
- **互检建议 S-1..S-9 处置**：guard 交接残余窗口如实声明只报告、跨模块 PHASE 解析口径统一、release-check 新增 `source.git-clean`、证据器写失败标记、hygiene 豁免口径、preflight 游标未初始化口径等按安全/口径分流落地。

### 测试

- 新增 `test_2216_t46_helm_yolo.py`、`test_2216_t40_t41_tools.py`、`test_2216_t43_release_check.py`、`test_2216_t44_brief_lint.py`、`test_2216_docs_integration.py`；补 `test_crew_guard.py`、`test_crew_msg.py`、`test_pane_audit.py`、`test_2215_upgrade_new_scripts.py` 用例。
- 全量 pytest 0 fail（本版 1141 passed + 959 subtests）；`crew-lint`（含 `--purity`）、`plan-status --selftest`/`--playbooks` 绿。
- 版本 2.2.16：`SKILL.md` frontmatter 与标题、`init.py` fallback、本段、`test_crew_lint.py`、`test_220_final.py`、`test_224_retro.py`、`test_225_patch.py`、`test_2214_guard_presence.py` 版本断言同步。

## 2.2.15 — 2026-11-12

报告落盘方式（T32）、AGENTS 块模板漂移（T35）、跨项目消息落点（T28）、升级安装源新增脚本（T34）、update-all 代理回退（T36）、回执/通知聚焦守卫（T37）、firstmate 写权口径（T38）、claude 后端包装（T39）、互检修复（A/B）与发布。

### 新增

- **T32/FB-029 报告落盘方式**：`templates/playbooks/release.md`（退出条件 + Phase 8）、`templates/playbooks/maintain-verification.md`、`templates/_templates/ticket.md`、qoder/opencode 的 `firstmate.md` 与 `runner.md` 固化「禁止无引号 heredoc / 命令替换；单引号 heredoc 写 `/tmp` 再 `cp`，或 Write 工具」；评审补充 qoder/opencode `reviewer.md`（含无 Write 退路：分段单引号 heredoc / helper 代写），防回退测试落点纳入 reviewer。新会话非交互实测报告落盘 rc=0、无权限弹窗。
- **T35/FB-030 AGENTS 受管块模板漂移**：`scripts/init.py --check` 识别「技能模板渲染结果与项目块漂移」，rc=1 报 `[过期] AGENTS.md#block(template-drift)` 并提示 `--refresh-block --confirm`；`scripts/doctor.py` 新增 `agents.drift`（stale warn、strict rc=1、一致 pass、模板不可读 skip）；一致场景不误报。
- **T28 跨项目消息落点**：`dispatch.py notify` 解析目标 cwd/git-common-dir，原子落收件方项目 `<git-common-dir>/crew/inbox/`（内容寻址去重，解析失败显式降级为 pane prompt）；`crew-msg.py` 跨项目回执同步落收件方 inbox；`plan-status.py --handover` 新增「未处理通知」段与 `notify --ack`；规则与 qoder/opencode helm/firstmate 同步。
- **T34 upgrade 安装源新增受管脚本**：`scripts/upgrade.py` 受管集合改为「manifest entries ∪ 安装源 `SCRIPT_MANIFEST`」（AST 读源清单，兼容项目内旧 upgrade），源仅新增脚本时安装新脚本并写 entries，消除「doctor warn → 只能 upgrade」死路；rollback 校验新增脚本未改动后移除并去条目，被改动 rc=1。
- **T36 update-all 代理回退**：`scripts/update-all.sh` 在 `--skill` 且本地可解析时代理失败自动回退 scoped install（rc=0，输出「update 失败 → 已回退安装」），`--offline` 直装；无 `--skill`/缺缓存/install 失败保持非 0；release 剧本 Phase 4 写明判定、回退、离线与证据。
- **T37 回执/通知直推聚焦守卫**：`crew-msg.py`、`dispatch.py`（prompt/notify）、`crew-guard.py` 的 herdr 注入前按 agent→pane 查 `focused`；聚焦或无法判定一律不注入（crew-msg 落 inbox + 通知 `delivery=inbox_fallback`；dispatch prompt rc=2 拒绝；notify 落 inbox + 通知；guard 写 guard.wake + 通知），投递通道可审计；6 角色模板与 cheatsheet 同步。
- **T39 claude 后端包装脚本**：新增受管 `scripts/crew-claude.py`（模型级联、`ANTHROPIC_MODEL` 传自定义网关不传 `--model`、只读 + 1500s 超时、报告/stderr/rc/meta 一次落盘、失败非零）；纳入 `SCRIPT_MANIFEST`，6 模板 + cheatsheet 统一入口。

### 修复

- **T38/FB-035 firstmate 写权口径**：qoder/opencode `firstmate.md` 统一为「portfolio 三文件由总舵写；本舵只写本流 `.planning/<task>/progress.md`」，保留 portfolio 总舵写权；组合产物 forbidden_scan 无残留。
- **互检 A 组（A-1 阻断 + A-2/A-3/A-4）**：`crew-msg.py` present 语义恢复——目标不可达 `ok=false` + rc=3（原 rc=0 伪成功），目标在而聚焦/不可判定仍 `inbox_fallback`；`--via herdr` 契约统一并同步文档；三处通知检查 returncode；TOCTOU 限制在 cheatsheet 明示。
- **互检 B 组（B-1/B-2）**：doctor/upgrade 受管覆盖集统一为「源 AST 清单 ∪ entries ∪ 本进程清单」；补 pre-T34 首升 → 二次补装夹具与 stale-init 回归；update-all 回退提示补「本地库/缓存可能落后远端」；release 剧本代理信号改 `via <代理地址>`、Phase 5 补两跑判定。
- **R-1/R-2 文档口径**：`crew-claude.py` docstring 明确「模型空白＝通道默认（rc=0，不设 env）」；剧本 README 改统一入口并并入防回退测试；AMEND 仅改 `test_2213_rules` 旧字面量断言。

### 测试

- 新增 `test_2215_t32_report_writing.py`、`test_2215_agents_drift.py`、`test_2215_t28_cross_project_inbox.py`、`test_2215_upgrade_new_scripts.py`、`test_2215_t37_focused_guard.py`、`test_2215_t38_firstmate_write_scope.py`、`test_2215_t39_claude_wrapper.py`；补 `test_2213_rules.py`、`test_crew_guard.py`、`test_crew_msg.py`、`test_dispatch.py`、`test_upgrade.py` 用例。
- 全量 pytest 0 fail（本版 961 passed + 904 subtests）；`crew-lint`（含 `--purity`）、`plan-status --selftest`/`--playbooks` 绿。
- 版本 2.2.15：`SKILL.md` frontmatter 与标题、`init.py` fallback、本段、`test_crew_lint.py`、`test_220_final.py`、`test_224_retro.py`、`test_225_patch.py`、`test_2214_guard_presence.py` 版本断言同步。

## 2.2.14 — 2026-11-11

值守存在性检查（T31/FB-028）、版本假绿防护（T33/FB-031）与发布。

### 新增

- **T31/FB-028 值守存在性检查**：`scripts/doctor.py` 新增 `runtime.guard`——`guard.lock` 缺失、内容无法解析或 pid 不活 → warn（`--strict` 下 rc=1）；进程存活 → pass 并带 pid；`--only`/`--json`/profile/strict 语义与 `runtime.lock` 一致，不误报运行中的 guard。`scripts/init.py`（`--check` 与实际 init 完成提示）与 `scripts/upgrade.py`（完成提示，含「已是最新」早退）在 guard 未运行时追加一行启动提示，退出码语义不变。
- **清单「必核 guard 存在」**：`templates/playbooks/release.md`、`references/orchestration-guide.md` §5.11、`templates/AGENTS-编排节.md` 安装/升级/体检、qoder/opencode 的 helm/firstmate 换舵与交接、`templates/playbooks/session-pickup.md` 均要求 `doctor --only runtime.guard` pass 带 pid；warn/fail 不得报发布、换舵或收口。项目侧使用指南与 verify-crew feature `doctor-guard-presence` 同步。

### 修复

- **T33/FB-031 版本假绿防护**：`scripts/doctor.py` 新增 `install.scripts_source`——受管脚本与安装源逐项比对（一致 pass、脚本旧 warn/strict fail、源缺失 skip）。`scripts/init.py` 在「旧脚本 + 新技能源 + 旧 manifest」时 rc=1、零写 manifest、保留旧 `skillVersion` 并提示先 `upgrade.py --apply --confirm`；`--refresh-block --confirm` 同根因旁路一并拦截。`scripts/upgrade.py` 源缺失与复制后复核不一致 rc=1。脚本比较按 CRLF 归一化文本哈希（仅换行差异视为一致，真实内容差异仍拦截）。

### 测试

- 新增 `test_2214_guard_presence.py`（清单落点 grep 防回退）、`test_2214_manifest_guard.py`（T33 CASE 场景/源缺失/新增脚本/CRLF/refresh-block）；补 `test_doctor_runtime.py`、`test_doctor_install.py`、`test_init.py`、`test_init_v2.py`、`test_upgrade.py` 用例。
- 全量 pytest 0 fail（本版 875 passed + 374 subtests）；`crew-lint`（含 `--purity`）、`plan-status --selftest`/`--playbooks` 绿。
- 版本 2.2.14：`SKILL.md` frontmatter 与标题、`init.py` fallback、本段、`test_crew_lint.py`、`test_220_final.py`、`test_224_retro.py`、`test_225_patch.py`、`test_2214_guard_presence.py` 版本断言同步。

## 2.2.13 — 2026-11-11

验证技能交付门（A）、verify-crew 转正（B）、维护循环（C）、凭据红线（D）、派单根因（E）、T27 非阻断项（F）、交接上下文预算（H）、角色/模型选择（I）与发布。

### 新增

- **A 验证技能交付门**：`references/crew-rules.md` F6 明确运行态证据＝项目验证技能对应 feature 的真实驱动证据（命令+输出+退出码+证据路径），diff/接口 200/自述只作旁证；技能/模板/升级改动必须跑项目验证技能，无验证技能先 create（外部技能未安装则 ⏸ 上抛 Captain）；release 剧本交付门移到项目升级/安装之后执行；两 runtime helm/firstmate 收口断言同步。
- **B verify-crew 转正（本仓）**：按 pstack 契约补全 feature map（README 索引 + 5 feature 均含四 H2）、证据标准成文（真实 CLI、退出码+输出原文、/tmp 夹具隔离、清理后证据仍在）；5 feature 真实驱动留证。
- **C 维护循环**：新增 `templates/playbooks/maintain-verification.md`（Phase 1–6、source wave + live pass、Outcome clean/changed/blocked、Edit scope 只改验证技能自身）；`templates/playbooks/README.md` 登记触发（发布后必跑 + 每周兜底）；release 剧本新增发布后维护循环步骤；helm 复盘路由接入维护检查。
- **D/FB-023 凭据红线**：`crew-rules.md` X4 补凭据/会话文件落点（仅 `.scratch/` 0600 或平台 env；禁止复制进沙箱/平台/共享目录/线程工作区；涉凭据一律上抛不得代决）；firstmate/runner 模板加凭据自检；凭据复制检查器 + 测试（字面量扫描 + 模板断言兜底）。
- **E/FB-025 派单根因**：D1 工单必填「上一版为什么没生效（根因）」，无根因不派活；D2 澄清根因属上下文不属实现步骤；helm/firstmate 模板与 `templates/_templates/ticket.md` 同步。
- **H 交接上下文预算**：helm 模板交接读取白名单 + 32KB 必读预算；`plan-status.py --handover` 输出必读字节数并对超阈值提示；`doctor.py` 新增 `role.overlay_budget`（覆盖层 8KB / 组合 20KB）与 `context.baseline`（60KB）非阻断 warn；F11 与 `plan-discipline` §5.1 同步。
- **I 角色/模型选择**：`orchestration.json` 顶层 `agents`（default/roles/playbooks）由 init 默认生成、存量缺键深合并回落；`dispatch.py start --model` 对 qoder/opencode 透传 `-m`（空 model 不传）并记录；`doctor.py` 校验 `agents.config`（结构 fail / 通道命令缺失或剧本角色未知 warn）；helm/firstmate 模板与 playbooks README 写明「剧本级角色 > 全局角色 > default」；剧本不硬编码模型（测试防回退）。Claude 通道只读执行一次（网关实际模型 glm-5.3）并切回 qoder。

### 修复

- **S3/A-S5 返工提醒降噪**：`crew-guard.py` 按最长前缀匹配 receipt task → 流 plan 目录，过滤已关闭/不活跃 task；活跃 task ≥3 仍提醒。
- **A-S8 notify 活跃态**：`dispatch.py notify` 对缺失/None `agent_status` 不再视为活跃。
- **A-S9 交接摘要边界**：`plan-status.py` `_read_head` 在文件大小恰等于窗口且末行无换行时保留整行。

### 测试

- 新增 `test_2213_rules.py`、`test_2213_playbooks.py`、`test_2213_agent_model.py`、`test_2213_context_budget.py`；补 `test_crew_guard.py`、`test_dispatch.py`、`test_plan_status_handover_rotate.py` 用例。
- 全量 pytest 0 fail（≥ 2.2.12 基线 714 passed + 225 subtests）；`crew-lint`（含 `--purity`）、`plan-status --selftest`/`--playbooks` 绿。
- 版本 2.2.13：`SKILL.md` frontmatter 与标题、`init.py` fallback、`test_crew_lint.py`、`test_220_final.py`、`test_224_retro.py`、`test_225_patch.py` 版本断言同步。

## 2.2.12 — 2026-11-11

2.2.12 小修（T22/T24/T25 + 流程缺口 FB-017–FB-022）与发布。

### 新增

- **T22/FB-015 跨项目通知代际**：`dispatch.py notify` 新增 `--workspace` + `--role`，按 herdr `agent list` 解析该 workspace 内当前最新代际的活跃 helm；目标不唯一/最新代际不可用/无候选时 rc≠0 并给可执行提示，消息自动要求回执；`--agent` 旧用法兼容。`crew-rules.md` 通信段补充代际解析与回执要求。
- **T22/FB-016 交接摘要取顶部最新 3 条**：`plan-status.py --handover` 的「最近 progress」改取 `## 自动驾驶里程` 节顶部最新 3 条（progress 倒序），条目续行合并，不再取文件尾。
- **T24/FB-020 返工重置**：新增技能层剧本 `templates/playbooks/rework-reset.md`（停手→根因归类→先补验收→重开需求门→对抗审查/arena→切片→验收门，含退出条件）；`templates/playbooks/README.md` 登记；两 runtime firstmate 选板加「同一功能 ≥3 轮返工」触发；`crew-guard.py` 对同一 task/fix 回执 ≥3 做非阻断提醒（日志 + `--once --json` 的 `rework` 字段，不叫醒、不阻断、不改 plan），重置动作仍需人签。
- **T25/FB-021 说人话模板**：qoder/opencode 的 helm/firstmate 四份模板面向 Captain 用业务语言三句（结论/进展/需要你），证据路径改「你问再给」；副舵→总舵回执＝首句人话结论 + 技术明细；加正反例与发送前自检。
- **FB-017 doctor 编排文档重复检查**：`docs.duplicate` 覆盖 docs 下与 AGENTS 同级的编排类文档，扫描清单在代码中明确，无关 docs 不误报。
- **FB-018 project-ext 指针闭环**：`init.py` 生成 `docs/crew/project-ext/` 目录与说明文件；`doctor.py` 以配置 `paths.projectExt` 为真源做指针存在性检查（含受管块与角色文件），缺失 fail 并给可执行 next。
- **FB-019/FB-022 firstmate 写权与完成状态**：两 firstmate 模板明确 portfolio 三文件由总舵写、本舵只写流 plan/progress 与证据；完成状态只在证据落盘后写，预写即假完成，收口必核证据文件存在。

### 修复

- **互检修复**：`notify --role` 仅对 helm 做代际解析（多实例角色歧义走 `--agent`）、最新代际 blocked 时拒绝发送、回执要求幂等；`handover` 顶部条目续行跨窗口正确合并；`crew-guard` 回执提醒按 `receipt_id` 去重并补 `--help` 说明。
- **G1–G12 清理**：默认配置与文档中的客户仓库名、扫码示例、CASE 路径夹具、CASE 平台专属红线清除或泛化；`swap-to-v2.sh` 客户名清零；测试防回退。
- **project-landing-init 平台名泛化**（my-skills 同批）：`SempClaw`/`SempFlow` 示例改为通用表述。

### 测试

- 新增 `test_2212_patch.py`（模板/剧本/规则 grep 防回退断言）；`test_dispatch.py`、`test_plan_status_handover_rotate.py`、`test_crew_guard.py`、`test_doctor_agents.py`、`test_init*.py` 补 notify 代际/handover 顶部/提醒阈值/docs.duplicate/project-ext 用例。
- 全量 pytest 0 fail（≥ 2.2.11 基线 672 passed + 184 subtests；本批 714 passed + 225 subtests）；`crew-lint`（含 `--purity`）、技能源与本仓 `plan-status --lint`/`--playbooks` 绿。
- 版本 2.2.12：`SKILL.md` frontmatter 与标题、`init.py` fallback、`test_crew_lint.py`、`test_220_final.py`、`test_224_retro.py`、`test_225_patch.py` 版本断言同步。

> 注记：历史条目中的 CASE/扫码示例为历史记录保留原文；自 2.2.12 起新文本已按 G2/G6 泛化。

## 2.2.11 — 2026-11-11

T21 复盘批次（FB-009–FB-014）与发布。

### 新增

- **FB-012 跨项目通知**：`dispatch.py notify --agent <外部名> --message` 只调 `herdr agent prompt`，不 start/close、不查不写 dispatch 注册表；动作日志按既有 `append_log` 惯例记 `action=notify`；`crew-rules.md` 通信段说明用途与边界；`test_dispatch.py` 覆盖外部 agent 可用与生命周期隔离。
- **FB-014 升级后重启与可交接检查**：`orchestration-guide.md` §5.11 新增发布后检查清单——guard 必须重启并验证 lock/pid/cmdline/`--once`×2、长驻 helm 换舵、firstmate 重建、one-shot worker 下次启动取新模板（compose 启动时快照）、可交接性实测；新增技能层剧本 `templates/playbooks/release.md`（含证据路径），`templates/playbooks/README.md` 剧本表登记。
- **FB-011 wake 过期 fail-safe**：guard 写 wake 文件首行带 `generated_at:` 时间戳；>2h（7200s）或无法解析按过期消费并记日志；helm 两模板启动先核对时间戳；`test_crew_guard.py` 覆盖写格式/新鲜保留/过期删除/不可解析。

### 修复

- **FB-009 helm 口头决策落盘**：两 helm 模板要求 Captain 口头/会话决策当轮写入 portfolio/progress 并回显，交接摘要新增「未落盘决策」栏；`crew-rules.md` 新增 G6，索引/guide/helm/firstmate 的 G 范围同步为 G1–G6。
- **FB-010 firstmate 回合末回执纪律**：两 firstmate 模板每轮结束前查 inbox；有未处置回执/待续派不结束回合（R6）。
- **FB-013 Errors 落表**：`plan-discipline.md` 与两 firstmate 模板要求 Errors 当轮记录、收口空表写「无」、不得留「待记录」；10 个 worker 模板回执要求带出 Error/Resolution。

### 测试

- 新增 `test_2211_patch.py`（规则/模板/剧本 grep 防回退断言）；`test_crew_guard.py`、`test_dispatch.py` 补 wake 过期与 notify 用例。
- 全量 pytest 0 fail（≥ 2.2.10 基线 629 passed + 143 subtests）；`crew-lint`（含 `--purity`）、本仓 `plan-status --lint`/`--playbooks` 绿、技能源 `plan-status --playbooks templates/playbooks` rc=0。
- 版本 2.2.11：`SKILL.md` frontmatter 与标题、`init.py` fallback、`test_crew_lint.py`、`test_220_final.py`、`test_224_retro.py`、`test_225_patch.py` 版本断言同步。

## 2.2.10 — 2026-11-11

T20 一致性小修（A–E + FB-008）与发布。

### 修复

- **A init↔doctor 对齐**：`init.py` 的 `forbidden_copies` 对 `.gitignore` 忽略路径（`git check-ignore -q`）不再误判为技能源副本，非 gitignored 真实副本仍失败；非 git 仓/无 git 可用时按未忽略处理。`test_init_v2.py` 补正反例。
- **B R6 处置动作映射**：`crew-rules.md` R6 明确 re-task/close/escalate 是处置动作语义、不是回执 `status`，并给出映射：`re-task`/`close` → `status=done`（summary 分别标「已转出/已闭环」）、`escalate` → `status=captain`（标「待 Captain」）、未处置保持 `status=blocked`；`templates/_templates/ticket.md` 回执要求引用 R1–R6 并含映射要点。
- **C doctor guard 配置先后**：`config.schema` 校验 effective `blockedRepeatMinutes <= blockedGraceMinutes`（缺省 15/30 参与比较），矛盾配置 fail 并给可执行提示；`test_doctor_config.py` 补正反例与缺省比较。
- **D upgrade 口径统一**：docstring 与 `--apply` 实际一致（仅同步 config `skillVersion`，不做其他配置迁移）；`diff_report` 以 manifest entries 为准；install-log `next` 不再过期（提示 `init.py --refresh-block --confirm`）；`test_upgrade.py` 补对应断言。
- **E 编号回退**：`ticket.md` 回执引用 R1–R4 → R1–R6；`orchestration-guide.md` 与 qoder/opencode `helm.md` 的 F1–F12 → F1–F16；新增 `test_2210_patch.py` grep 防回退断言。

### 新增

- **FB-008 guard ctx 阈值/交接检测**：`parse_ctx_k` 兼容 `ctx (412k/1M)`、`ctx 75.4k/1M`（小数）、`ctx ( 75.4k / 1M )`、`ctx 62.3%`，统一折算为每 1M 的 k 值，多行取最后一个；解析失败返回 None 不抛异常。总舵 pane 先按 agent name 解析，名字缺失/漂移时回退 `<crew-dir>/dispatch-agents.json`（按名或最近 `role=helm` 条目反查），解析不到 fail-safe 不动作、不误交接。`guard.handoff` `phase=done` 后继续监控继任总舵（不再永久短路），一次交接成功后重置 `handoff_attempted` 允许再次交接；失败只通知并写 `phase=done result=failed`，不循环、不回落 split。交接阈值 `ctxWarn` 默认 0.30 / `ctxHandoff` 默认 **0.50**（Captain 2026-11-11 修正，原 0.60）；交接收尾按 handoff `old` 识别旧舵（重启不误杀 working 旧舵），继任缺失/blocked/idle 无首报或旧舵停滞连续 3 轮转 `failed` 通知人工，失败通知区分孤儿资源与现役继任，registry 反查仅接受可解释关系（B1–B5）。`test_crew_guard.py` 新增解析/阈值 29/30/49/50/51/映射/phase 流转用例。

### 测试

- 新增 `test_2210_patch.py`（B/E 文档断言）；`test_init_v2.py`、`test_doctor_config.py`、`test_upgrade.py`、`test_crew_guard.py` 补对应正反例。
- 全量 pytest 629 passed + 143 subtests（2.2.9 基线 586+117，0 fail）；`crew-lint`（含 `--purity`）、本仓 `plan-status --lint`/`--playbooks` 绿。
- 版本 2.2.10：`SKILL.md` frontmatter 与标题、`init.py` fallback、`test_crew_lint.py`、`test_220_final.py`、`test_224_retro.py`、`test_225_patch.py` 版本断言同步。

## 2.2.9 — 2026-11-10

### 新增

- **大副收口 SOP 接入 interrogate 互检**：`templates/skills/firstmate-dispatch/SKILL.md` §5 收口新增「收口前互检」——代码/配置/脚本类改动收口前执行，纯文档可跳过并留痕；经济档默认 1 攻击者、inherit-parent，核心模块 / 对外 API / 数据安全红线升 2 并记该流 plan Decision；发现必须运行复现（失败测试 / repro / 错误输出），纯静态推断降「建议」；只报不修、同根因合并、「无发现」是合法结果；结果落 `.planning/<流>/evidence/interrogate.md`，结论进该流 plan Decisions；按 `interrogate` 技能执行。
- **firstmate 基类动作一行**：qoder/opencode `firstmate.md` 各加「收口前按 interrogate 技能做互检（经济档/升档规则）」，行数 66/74 仍在 80 行预算内。

### 测试

- 新增 `test_229_pilotc.py`：断言 SOP 关键词（触发/纯文档跳过留痕/1 攻击者/inherit-parent/升 2 条件/运行复现/静态降建议/只报不修/同根因合并/无发现合法/evidence 路径/plan Decisions）与两基类模板含 interrogate 且 ≤80 行。
- 全量 pytest 586 passed + 117 subtests；`crew-lint`（含 `--purity`）、本仓 `plan-status --lint`/`--playbooks` 绿。
- 版本 2.2.9：`SKILL.md` frontmatter 与标题、`init.py` fallback、`test_crew_lint.py`、`test_220_final.py`、`test_224_retro.py`、`test_225_patch.py` 版本断言同步。

## 2.2.8 — 2026-11-10

### 新增

- **R6 blocked 回执处置闭环**：`references/crew-rules.md` 新增 R6——blocked 回执由 owner **当轮**处置（re-task / close / escalate）并在回执或原工位留痕；blocked 工位不适用 W4 的 2 小时保留，超过 worker 建议保留窗（含最晚处置时间）未处置即关闭工位或升级 Captain；只改 plan、不回写原工位视为未处置；区分「等 helm 决策」与「等人工权限/扫码」，后者标 Captain 项并释放工位，不空挂。索引改 R1–R6，W4/G4 交叉说明。
- **模板 blocked 处置动作**：qoder/opencode 的 helm、firstmate 模板加「每轮先处理 blocked/⏸ 回执再开新活」；builder/planner/reviewer/runner/scout 模板加 blocked 回执处置动作（14 模板各 +1 动作句）。
- **guard blocked 年龄与重复叫醒**：`crew-guard.py` 按 agent 身份（name，缺省 pane_id）记录首次 blocked 时间；首次叫醒沿用 10 分钟全局冷却，仍 blocked 且距该 agent 上次 blocked 叫醒 ≥ `guard.blockedRepeatMinutes`（默认 15，夹取 1–240）再叫醒，重复叫醒不受全局冷却压制；累计 ≥ `guard.blockedGraceMinutes`（默认 30，夹取 1–240）时叫醒消息提示「按 R6 处置（re-task / close / escalate），应关闭工位或升级 Captain」；不自动关闭/杀 agent，agent 解除或消失即清除年龄；探针/外部 cwd/helm/Captain 排除与 handoff 优先级保持不变。
- **pane-audit blocked 超时巡检**：`pane-audit.py` 读 `<crew-dir>/inbox/*.json` 中该 agent 最新回执（`work_slot == pane_id` 优先、其次 `from == name`，按 `ts` 最大），最新回执仍为 blocked 且年龄 > `--blocked-grace`（默认 30 分钟）报 `blocked-overdue`；仅报告，`--apply` 不关；helm/白名单 tab 跳过，回执损坏或 ts 缺失/非法 fail-soft。
- **doctor 登记 `guard` 配置键**：`CORE_TOP_KEYS` 加 `guard`，轻校验 `guard.blockedRepeatMinutes` / `guard.blockedGraceMinutes` 为 1–240 整数（缺省不写配置即可用，不新增检查项）。

### 修复

- G4 在跑口径更新为「blocked 单独作为卡住叫醒理由，达到 15 分钟未处置再叫醒，达到 blockedGrace（默认 30 分钟）提示应关闭或升级」，与 `guard.blockedRepeatMinutes`/`guard.blockedGraceMinutes` 一致。

### 测试

- `test_crew_guard.py` 新增 blocked 年龄/重复叫醒/grace 边界（14:59/15:00/30:00）/解除重置/多工位合并/handoff 优先；`test_pane_audit.py` 新增回执年龄边界、按 work_slot/agent 名匹配、最新回执口径、无回执不报、`--apply` 不关；`test_doctor_config.py` 新增 guard 配置合法/非法用例；`test_224_retro.py` 同步 R1–R6 断言与模板 token。
- 全量 pytest 582 passed + 117 subtests；`crew-lint`（含 `--purity`）、本仓 `plan-status --lint`/`--playbooks` 绿。
- 版本 2.2.8：`SKILL.md` frontmatter 与标题、`init.py` fallback、`test_crew_lint.py`、`test_220_final.py`、`test_224_retro.py`、`test_225_patch.py` 版本断言同步。

## 2.2.7 — 2026-11-10

### 新增

- **A 交接摘要 `plan-status.py --handover`**：只读输出 ≤40 行交接摘要（Goal/Next Step/活跃流含 plan 引用与当前阶段/待 Captain/最近 3 条 progress 与完成/证据入口/看板新鲜），progress 只读尾 16KB（不足 3 条时扩 64KB→全文），不写任何文件；空 portfolio/缺文件给可读降级。
- **B progress 轮转 `plan-status.py --rotate`**：默认 dry-run 零写入，`--apply --keep N`（默认 10）才落盘；条目=`## 自动驾驶里程` 节内 `- YYYY-MM-DD` 块（含缩进续行），保留最近 N 条 + 尾部非条目区块，其余按原序归档 `.planning/_archive/progress-<YYYYMMDD>.md`（头含来源/日期/截止边界/before-after 行数与字节/源 sha256/操作角色）；live 尾部加归档指针；flock 非阻塞（冲突 rc=2）+ 临时文件 + fsync + `os.replace`；只归档不删除、可 `git revert`。无 `## 自动驾驶里程` 节时按日期前缀兜底并在 dry-run 提示。
- **C guard 交接前置归档**：`crew-guard.py` 的 `_start_handoff` 在创建继任 tab/pane **之前**执行 `plan-status.py --rotate --apply --keep 10`（`ROTATE_KEEP` 常量）；成功记日志，失败/异常只告警，不阻断交接、不回落 split；`handoff_attempted` 保证多轮只执行一次；新增 `run_plan_status_args` 按 argv 列表传多参数。
- **D 交接规则瘦身**：qoder/opencode helm 模板新增「交接读取范围（硬）」（看板 + `--handover` 摘要 + 活跃流 Next Step/Status grep + feedback 待复盘 grep + `guard.handoff`；禁整读 progress/task_plan/feedback/历史流 plan/共识，单文件 >20KB 不整读）；`plan-discipline` §5.1–5.2 改为交接流程内 `--rotate` 归档，阈值 progress ≥40KB 或条目 ≥100，替换未内置的 `plan-archive.py` 口径；`firstmate-dispatch` 恢复/交接顺序同步。
- **`--write` 体量告警**：portfolio progress ≥40960 字节或 ≥100 条时 stderr 提示「建议交接时 --rotate」，stdout/看板不变。

### 修复

- interrogate A/B 复核收口：`--handover` 尾窗兜底遇 `## ` 标题停止计条目（digest 日期行不再冒充 progress，告警计数同口径）；guard 继任 prompt 改为「交接读取范围（硬）」不再要求整读三文件；rotate 空转记「无需轮转（零写入）」、`--write` 的 rotate 建议进 guard.log、`--apply` 缺 `--rotate` rc=1、`_atomic_write` 保留目标权限、apply 先取 flock 再算计划、归档重试按「sha256+截止边界」去重不重复追加；`plan-discipline` §5.2 补同日分段说明。

### 测试

- 新增 `test_plan_status_handover_rotate.py`（29 例）：摘要行数与分块、只读尾部、空仓降级、超量截断、digest 日期行不冒充 progress；rotate dry-run 零写入、归档头、指针、守恒、幂等、锁冲突 rc=2、rename 失败 live 不变且清理 temp、fsync、权限保留、重试去重、digest `- ` 行不计条目、无节兜底、超长尾条目扩窗、`--apply` 缺 `--rotate` 拒绝。
- `test_crew_guard.py` 新增 12 例：rotate 先于 tab create、成功日志、失败/异常继续交接、两轮只 rotate 一次、warn 轮不 rotate、空转记「无需轮转」、生产 argv 分元素传递、继任 prompt 新读取集、`--write` 体量告警入 log。
- 全量 pytest 546 passed + 99 subtests；`crew-lint`/`plan-status --lint`/`--playbooks` 绿。
- 版本 2.2.7：`SKILL.md` frontmatter 与标题、`init.py` fallback、`test_crew_lint.py`、`test_220_final.py`、`test_224_retro.py`、`test_225_patch.py` 版本断言同步。

## 2.2.6 — 2026-11-10

### 修复

- **T15 doctor runtime.lock 空 `occupancy.lock` 误报**：`crew-ticket.py` 用 `open(<crew>/occupancy.lock, "a+")` + `fcntl.flock` 做互斥，锁文件空闲时内容恒为空，删除文件反而引入竞态；`check_runtime_lock()` 之前把所有空锁按「无法识别 pid」计入 stale warn。现在空 `occupancy.lock` 视为空闲 flock 目标跳过，不计 stale；其他空锁（`guard.lock` / `init.lock` / `upgrade.lock` 等）保持原判 warn，不放宽。只有「读成功且内容为空/纯空白」的 `occupancy.lock` 放行；读失败、目录、悬空 symlink 等非普通文件仍按 stale warn，不因「空内容放行」而假绿。无 guard pid 时终态返回语义正确的 pass「无活跃锁（occupancy.lock 为空闲锁文件）」，不再出现 `guard 运行中（pid=None）`；无任何锁仍「无锁文件」，guard 活 pid 仍「guard 运行中（pid=…）」。

### 测试

- `test_doctor_runtime.py` 新增：仅空 `occupancy.lock` → pass 且 detail 不含 `stale`；空 `occupancy.lock` + 空 `init.lock` → warn 且只列 `init.lock`；活 `guard.lock` + 空 `occupancy.lock` → pass「guard 运行中（pid=…）」；`occupancy.lock` 为目录/悬空 symlink（读失败）→ warn 且 detail 含 `occupancy.lock`；既有空 `guard.lock` → warn「无法识别 pid」保持通过。
- 版本 2.2.6：`SKILL.md` frontmatter 与标题、`init.py` fallback、`test_crew_lint.py`、`test_220_final.py`、`test_224_retro.py`、`test_225_patch.py` 版本断言同步。

## 2.2.5 — 2026-11-10

### 修复

- **BUG-025（F1）strict rc 文档口径**：2.2.1 条目末句改为「默认 profile 不升级为失败（rc 不变）；`--strict` 下按既有语义将 warn 计为失败（rc=1）」；strict 语义与代码均未改，补 dev-worktree fixture 下 strict/非 strict rc 断言与本文关键词断言。
- **BUG-026（F2）稳定副本误报开发 worktree**：`doctor.py` / `init.py` 的 `linked_worktree_root` 只把 `.git` 文件解析到 `<common>/worktrees/<name>`（`git worktree add` 形态）时判为开发 worktree；submodule（`modules/`）、`--separate-git-dir` 与其他形态不报，读取/解析失败 fail-soft；补真实 git 正反例测试与两脚本行为一致性断言。
- **BUG-027（F4）不存在 skillRoot 归因**：`init.py --check` 提示块先判 `is_dir()`，不存在时输出「skillRoot 不存在或不可读」+ 可执行 next，不再输出「开发 worktree」归因；rc 语义不变，`~nosuchuser` 不崩溃。
- **T13 pane-audit 自定义总舵标签**：新增 `--root` 读取配置 `helm.tabLabel`（缺失/损坏/字段非法 fail-soft 回落「总舵」），总舵 tab 识别兼容「标签含总舵」；总舵识别优先于 `Captain·`/`流程优化·` 白名单前缀；docstring/`--help` 限定「空 tab（非总舵）--apply 自动关闭」并同步 `--helm-pane` 识别口径。

### 变更

- **NF-001 总舵派单落文件**：qoder/opencode helm 模板改为所有派单一律先落临时文件（不区分长短），统一用 `"$(cat <file>)"` 传递，禁止命令行内联 prompt。
- **NF-002 interrogate 超时覆盖**：`Fan out`/`Verify` 要求派出前声明超时窗口、等待期间不结束回合、超时角度记 coverage gap；`Output` 新增 Coverage gaps；`autonomous-run` Phase 2 追加同口径 checklist。
- **NF-003 herdr-cheatsheet 示例改 dispatch**：§1/§3/§5 的派活与建 tab 示例改走 `dispatch.py`，手工生命周期命令不再作主路径；只读命令与 `send-keys`（仅人工恢复）保留。

### 测试

- 新增 `scripts/tests/test_225_patch.py`（F1 口径、F4 提示、NF-001/002/003 grep 防回退与版本断言）；`test_doctor_config.py` / `test_init_v2.py` 补真实 git submodule 与 `--separate-git-dir` 反例、strict rc 与不存在 skillRoot 用例；`test_pane_audit.py` 补 `helm.tabLabel` 用例。
- 版本 2.2.5：`SKILL.md` frontmatter 与标题、`init.py` fallback、`test_crew_lint.py`、`test_220_final.py` 与 `test_224_retro.py` 版本断言同步。

## 2.2.4 — 2026-11-10

### 新增

- **R5 反馈分诊**：`references/crew-rules.md` 新增 R5（阻断级走回执、repo 犯错记 Errors、跨项目认知走 inone、仅流程问题进 feedback；去向留痕；待复盘未清零=未完成），索引改 R1–R5、领域名「回执与反馈」；14 个角色模板引用区间同步（opencode reviewer 正文回执句不动）。
- **复盘路由**：qoder helm 动作清单第 8 条改为自学习分诊、新增第 9 条复盘（大收口四条定义 + 每周兜底 + 四路归类 + 报告 `portfolio/retro-YYYYMMDD.md` + 批后清条目留去向）；opencode helm 新增第 13 条同等语义；新增报告骨架 `templates/_templates/retro.md`。
- **feedback 分诊表**：`references/plan-discipline.md` §5.3 重写为 9 列表结构、状态/去向枚举、Bug 表冻结与未闭环归并、归档与报告保留；新增骨架 `templates/project/portfolio-feedback.md`。
- **inone 接入**：qoder/opencode firstmate 新增第 11 条（跨项目认知当场 inone，`INONE_AGENT_NAME=firstmate`；船员只报不推）；AGENTS 编排节与 `firstmate-dispatch` §5 补边界。
- **guard 周复盘兜底**：`crew-guard.py` 解析 feedback 复盘信箱与最近 retro 报告，到期且无在跑 worker 时每日最多提醒一次（`retro.wake` 标记），文件/表缺失或行坏只记日志；`init.py` 新增 `retro` 默认配置与 feedback 骨架（缺失才写）；`doctor.py` 登记 `retro` 并轻校验（不新增检查项）。

### 测试

- 新增 `scripts/tests/test_224_retro.py`；`test_crew_guard.py` 追加周复盘到期/每日一次/损坏 fail-safe/文案用例；`test_init_v2.py` 追加 feedback 骨架新建/不覆盖/幂等。
- 版本 2.2.4：`SKILL.md` frontmatter 与标题、`init.py` fallback、`test_crew_lint.py` 与 `test_220_final.py` 期望同步。

## 2.2.3 — 2026-11-10

### 新增

- **engineering-disciplines 通用技能（跨仓，my-skills 分发）**：单技能六节——断言二元、先磨后干、止损不盲试、运行证实、报告契约、无发现合法 + 同根因合并；每节 3–5 行，`disable-model-invocation: true`，手动或主舵点名触发。本仓不复制正文、不加接线引用。
- **reviewer 强化四条（F13–F16）**：`references/crew-rules.md` 新增意图前置、证据门槛分级、防凑数、择优场景盲审（默认关）；索引 F1–F16，收口节名不变。reviewer qoder/opencode 两模板动作清单嵌入同样四条，保留结论枚举 PASS/BLOCK/可延后；firstmate-dispatch §5 收口补评审报告验收口径。
- **经济档选板**：firstmate qoder/opencode 两模板与 firstmate-dispatch §2.1 增加经济档/升档表（interrogate 1 攻击者→2；arena 2 候选跳过评委→开评委；swarm 只分片→救火竞速）；升档判断权在大副并记流 plan Decision。
- **arena 剧本**：`templates/playbooks/arena.md`（Frame/Fan out/Pick/Graft/Verify/Output；2 候选、跳过评委、盲审默认关、败者 1–2 点嫁接、真实验证）；README 剧本表补 `arena.md`。

### 修复

- **BUG-023**：`templates/skills/firstmate-dispatch/SKILL.md` §3 派活示例改走唯一入口——`dispatch.py tab create` / `scripts/start-agent.sh`（或 `dispatch.py start`）/ `dispatch.py prompt`；只读 `herdr agent list/tab list/get/read` 保留，`send-keys` 标注仅人工恢复。
- **BUG-024**：`scripts/crew-state.py` 文档中的回执状态枚举去掉 `ack`，与 `scripts/crew-msg.py` 的 `done|blocked|captain` 一致。

### 变更

- 版本 2.2.3：`SKILL.md` frontmatter 与标题、`init.py` 版本 fallback 同步。

## 2.2.2 — 2026-11-10

### 新增

- **W2 每 tab 容量 3→6**：`references/crew-rules.md` W2 上限改为 6 个 pane（含 root）；`pane-audit.py` 阈值同步（6 pane 合法、7 pane 告警 `tab-overflow`），docstring/`--help` 口径同步。
- **总舵 tab 单 pane**：W2 新增「总舵 tab 只保留总舵自身 1 个 pane，不得 split；总舵换舵另开新 tab，继任首报后关旧 pane/旧 tab」。`pane-audit.py` 新增 `helm-tab-multi-pane` 检查（tab 标签含「总舵」且 pane>1 → 仅报告 action=None，不自动关）；总舵 tab 同时兜底报告空 tab（`empty-tab`）与无 registry 的 pane（`orphan-pane`），均仅报告；`Captain·`/`流程优化·` 前缀仍整体跳过。

### 变更

- **guard 自动交接改新 tab**：`crew-guard.py` 交接流程由同 tab `pane split` 改为 `dispatch.py tab create --workspace <ws> --cwd <root> --label <helm.tabLabel 默认「总舵」> --no-focus` → `start` → `prompt`；`load_config` 读取 `helm.tabLabel`；`guard.handoff` 新增 `oldTab`/`newTab`（旧文件缺字段兼容，只关旧 pane）。首报后先 `pane close`；随后用 `herdr pane list` 确认旧 tab 无剩余 pane 才 `tab close`，有残留 pane 或无法确认时只记 note（phase=done + 通知），不重试；任一步失败 `phase=done result=failed` + 通知，不循环、不杀旧舵、不回落 pane split。
- **dispatch `tab create` 输出 tab+pane**：新增 `tab_id` 解析 helper（递归取 `tab_id`/`tabId`，缺失时用 `herdr pane list` 反查兜底）；stdout 同时输出 `{"tab": ..., "pane": ...}`，保留 `pane` 键兼容 `start-helm.sh`；仍未取得 tab_id 时 agent-log 记 `result=partial` 并在 stderr 告警（rc 仍 0，guard 侧 fail-closed）。
- helm 模板（Qoder/opencode）交接流程同步为「新 tab → start → prompt → 首报后关旧 pane/旧 tab」，去掉同 tab pane split 与「自关旧 pane」措辞；`templates/AGENTS-编排节.md`「进度与协同」补总舵单 pane 与 W2 容量提示。

## 2.2.1 — 2026-11-10

### 修复

- **BUG-022 开发 worktree skillRoot 风险提示**：消费项目 `skillRoot` 解析后位于项目根之外、且落在 linked worktree（祖先含 `.git` 文件而非目录，即开发 worktree）时，`doctor` 的 `skill.source` 与 `init.py --check` 给出 warn/风险提示：message 含「开发 worktree / 漂移」，next 指向改指稳定分发副本；默认 profile 不升级为失败（rc 不变）；`--strict` 下按既有语义将 warn 计为失败（rc=1）。稳定分发副本（主仓工作树，`.git` 为目录）与项目内 skillRoot（`.qoder/skills/`、`.opencode/skills/`）不误报；不新增 doctor 检查项名（维持 42 项）。

## 2.2.0 — 2026-11-10

### 新增

- **剧本库（playbook 路由，B1/B2/B4）**：技能层新增 `templates/playbooks/`（README + 4 个多线版种子剧本 `autonomous-run` / `babysit` / `session-pickup` / `investigation`），随技能分发、不复制进项目；项目层 `.planning/playbooks/` 由 init 渲染 `templates/project/playbooks-README.md` 生成骨架（已存在不重建），同名项目层覆盖技能层。剧本按流 plan 解析契约书写：每 Phase 恰一行 `- **Status:** pending`、条目只用 `- [ ]`/`- [x]`/`- owner:`。
- **大副选板 SOP**：`templates/skills/firstmate-dispatch/SKILL.md` 增「2.1 选板（剧本路由）」——按任务类型选剧本 → 步骤逐字铺进该流 task_plan 的 `## Phases` → 跳过留痕 `- [x] <步骤>（跳过：<原因>）` → 剧本名与来源层记入 Decisions；qoder/opencode firstmate 基类动作清单各补一句运行期指针。
- **收口规则 F6–F12（B5）**：`references/crew-rules.md` 收口节新增 prove-it-works、sequence-verifiable-units、test-behavior-not-implementation、build-the-lever、explain-the-number、guard-the-context-window、never-block-on-the-human 七条原则（含 pstack 原名溯源），索引表改 `F1–F12`；`templates/AGENTS-编排节.md` 新增「剧本库（playbook 路由）」与「收口与验证原则」两节（摘要 + 指针，不复述正文）；orchestration-guide 与角色模板引用区间同步 F1–F12。
- **剧本契约校验（B3/B6）**：`plan-status.py --playbooks <dir>` 校验剧本结构（至少一个 Phase、每 Phase 恰一行 Status、Phase 条目标准 todo）；doctor 增加剧本库体检（发现两层、校验契约、缺失给可执行 next）；init 生成项目层剧本目录与 README。

### 变更

- 版本 2.2.0：`SKILL.md` frontmatter、标题与「读哪里」同步剧本库指针。

## 2.1.9 — 2026-11-10

### 新增

- **禁用 SendMessage（权限层）**：Qoder 7 个角色基类 frontmatter 全部加入 `disallowedTools: [SendMessage]`（reviewer 为 `[Write, Edit, SendMessage]`），dispatch 组合后通过 `--disallowed-tools` 传给 qodercli，避免跨会话消息审批卡住主舵；opencode 7 个基类加 `tools: {SendMessage: false}` 等效禁用（opencode 无 SendMessage 工具，保留前向兼容的显式 deny）。项目角色仍不得覆盖 `disallowedTools`/`tools`/`permission`（只取基类）。
- **回执行为策略**：Qoder/opencode 14 个角色模板补一条——不主动使用 SendMessage；回执走 inbox + herdr；Qoder 弹出跨会话审批一律选 **Decline**（inbox 为真源），除非 Captain 明确要求 Delivered。
- **BUG-017 guard 按项目 cwd 隔离**：只统计 cwd 在本仓或 `git worktree list --porcelain` 列出的 linked worktree 内的 agent；外部项目（如 CASE）不参与 running/blocked/快速叫醒。cwd 缺失或不可解析时沿用旧口径包含（无法确认归属不改变既有行为，已在 CHANGELOG/帮助中说明）。

## 2.1.8 — 2026-11-10

### 新增

- `crew-guard.py` 自动交接：每轮用 `herdr pane read <pane> --lines 80` 读取总舵 `ctx Nk/1M`；按 config `helm.ctxWarn`（默认 0.30）/`helm.ctxHandoff`（默认 0.60）写 `<crew-dir>/guard.handoff`（phase=warn/started/done，含旧名/新名/pane/时间/原因）并通知。≥交接阈值一次性执行 split 新 pane → `dispatch.py start --role helm --name <继任名>`（`-2` 起、冲突递增；有注册表 runtime 时透传 `--runtime`）→ prompt 继任首报 → 首报后旧舵 idle/无响应则 close 旧 pane；任一失败只通知+记录（phase=done, result=failed），不循环、不杀旧舵；ctx 解析失败只记日志，正常叫醒（B/C/D/快速叫醒）不受影响。guard 重启时若 handoff 的 old 与配置 helm 名一致，优先按 new 继任名恢复监控。
- `dispatch.py start` 新增 `--name` 显式 Herdr/dispatch 实例名：沿用 `INSTANCE_NAME_RE` 校验与已存在拒绝；不传时保持原派生行为（helm 用 `helm.agentName`，其余按 projectId/role/instance 派生）。
- helm 模板（Qoder/opencode）补 `guard.handoff` 检查与自动交接步骤（30%/60%、`--name`、首报后关旧 pane），并写明多流建副舵：活跃流/并行切片 ≥2 时为每流建 `<流>-firstmate`（tab「副舵·<流>」），总舵只派副舵、不直接派 worker。

## 2.1.7 — 2026-11-10

### 新增

- `crew-msg.py` 的 qoder→qoder 推送默认改走 `herdr agent prompt <目标名>`（非交互、无 Qoder 跨会话审批）；新增 `--via {auto,herdr,sendmessage}`（默认 auto）。`--via sendmessage` 保留 DELEGATE 输出并告警「需接收方人工确认（Qoder 跨会话审批），inbox 为真源」；`--via herdr` 强制直推，失败时回退 DELEGATE 并返回诊断错误，不静默丢回执。`--via` 只作用于同 runtime=qoder 的推送；Herdr 目标/跨产品仍只写文件+通知。
- helm / firstmate 四个 Qoder/opencode 模板动作清单补两条：每轮开工检查 `<crew-dir>/inbox/` 与 `<crew-dir>/guard.wake` 并消费；Qoder 跨会话审批按「1. Delivered / 2. Decline」人工处置，不依赖 SendMessage 送达（inbox 为真源）。

## 2.1.6 — 2026-11-10

### 新增

- `crew-guard.py` 快速叫醒：run_once 记录上一轮 working 数；当「上一轮 working>0、本轮 working=0、且存在 pending」时立即叫醒，不再等连续 2 轮；连续 idle（上一轮也为 0）仍按原 2 轮去抖，冷却与 blocked 优先级不变。
- helm 模板（`templates/agents/qoder/helm.md`、`templates/agents/opencode/helm.md`）动作清单各补两条：每轮开工检查并消费 `<crew-dir>/guard.wake`；长 prompt/含反引号等特殊字符派单先落临时文件，再用 `"$(cat <file>)"` 传递（BUG-010）。

## 2.1.5 — 2026-11-10

### 修复

- BUG-013：`crew-guard.py` 的 `_parse_backlog` 跳过阻塞列已完成的 T 行——中文按子串「已完成」判定；英文 `complete`/`completed`/`done` 不区分大小写且按 ASCII 字母词边界匹配（`incomplete`/`undone` 不误命中）；已完成项不再计入 pending，避免 guard 对已完成 Backlog 误叫醒。

## 2.1.4 — 2026-11-10

### 新增

- `dispatch.py` 的 qoder 交付在 qodercli 参数中增加 `--name <启动名>`（位于 `--` 之后的 runtime 参数），使 Qoder 会话名与 Herdr/dispatch 名一致，`SendMessage`/peer 可互认；opencode 交付命令行不变。
- helm 模板（`templates/agents/qoder/helm.md`、`templates/agents/opencode/helm.md`）「上下文与工位」补总舵换舵物理步骤：ctx ≥30% 停止接新活 → 同 tab 新建 pane → `dispatch.py start --role helm --pane <新>`（启动名即会话名）→ 新舵读 portfolio 三文件 + progress 尾部并完成首条汇报 → 旧舵关闭自己 pane；不在运行中压缩。

## 2.1.3 — 2026-11-10

### 修复

- `doctor.py` 的 `skill.source`：同名技能源候选先做 git-ignored 判定（`git -C <root> check-ignore -q -- <rel>`，rc=0 跳过）；被 `.gitignore` 忽略的外部技能源（如项目内只读 `skill-src/`）不再误判为项目副本；非 git 仓/未忽略/git 不可用时维持原判定，不硬编码目录名。
- `crew-guard.py` 的 `acquire_lock`：拿到 flock 后把当前 pid 写入 `guard.lock`（seek/truncate 后写 pid+换行并 flush），供 doctor 识别存活 guard。
- `doctor.py` 的 `runtime.lock`：`guard.lock` 解析到存活 pid 时判 PASS（detail=guard 运行中 pid），无 pid/死 pid 仍 WARN stale；其他 `*.lock`（init/upgrade 等）活锁 FAIL / stale WARN 语义不变。

## 2.1.2 — 2026-11-10

### 修复

- BUG-009：`crew-guard.py` 的 blocked 叫醒排除测试探针——agent 名以 `s9-`/`probe-`/`test-` 开头（不区分大小写）或 `cwd` 位于 `/tmp` 下时不参与 blocked 判定；真实 blocked worker 仍叫醒，探针的 `working` 状态仍计入在跑。

## 2.1.1 — 2026-11-10

### 修复

- `doctor.py` 的 `manifest.orphan` 消费 `hooks.projectScripts[].path`：已登记项目脚本不再报孤儿；文件缺失仍由 `hooks.scripts` 报错，orphan 不重复 fail。
- `doctor.py` 的 `role.runtime-direct` 仅扫描 AGENTS、`docs/orchestration/**`、`docs/crew/**`、角色文件与 `scripts/custom/**`；`docs.links` 排除 `.venv`/`site-packages`/`node_modules` 与 `docs/历史/**`，避免第三方依赖和归档文档产生误报。
- `doctor.py` 的 `skill.source` 跳过 `.venv`/`site-packages`/`node_modules` 内的同名文件，避免把第三方依赖误判为技能源/规则副本。

## 2.1.0 — 2026-11-09（v2.1）

### 新增

- **唯一 dispatcher**：`scripts/dispatch.py` 提供 compose/start/prompt/close/status/list/tab/pane；`start-agent.sh`/`start-helm.sh` 改为薄包装。init/upgrade 安装 managed 组合基础代理（Qoder `.qoder/agents/crew/<role>.md`、opencode `.opencode/agent/crew-<role>.md`）；dispatch 用 `--agent crew-<role>`，agent-log 记录 `composedSha256`/`delivery`/`composedPath`/`baseRef`。
- **角色继承与组合**：技能基类（`templates/agents/qoder|opencode/*.md`，各 7 个）+ 项目角色文件 `extends: skill:<role>`；append-only 组合、frontmatter/权限只取基类、受保护标题与残留 token fail-closed；组合产物只落 `<git-common-dir>/crew/compose/`。
- **双栈补全**：opencode 7 个核心基类全部 `mode: primary`（helm/firstmate/builder/planner/reviewer/runner/scout），frontmatter `permission` 由基类提供；qoder 7 个基类补 `crew-role` 基类描述符（`extends:null`）。
- **体检与安装**：`scripts/doctor.py` 只读体检（manifest/AGENTS/指针/角色/发现/运行时，JSON + 退出码 0/1/2/3）；`scripts/init.py` 安装/升级/bsp 行为契约（stub 仅缺失生成、AGENTS pending、`--refresh-block --confirm`）；`scripts/upgrade.py` 受管脚本升级与逐字节回滚；`scripts/crew_paths.py` 状态目录单一解析。
- **普通技能引用**：通用规则/验收/机制/plan 纪律只在技能源 `references/` 一份；项目 AGENTS/角色用 `{{skill_root}}` 指针，项目不复制副本。
- **AGENTS 受管块瘦身**：只放通用动作与指针（dispatch/init/upgrade/doctor/`{{skill_root}}`），不复制规则正文；≤150 行、恰好一对标记。
- **项目模板**：`templates/project/` 提供 topology 骨架、project-ext 说明、AGENTS pending 模板（三步插入指引）。
- **资产自检**：`crew-lint.py` 增加 opencode 7 角色行数预算与 `--purity`（绝对路径 + 维护者本地未跟踪 denylist；项目名/业务词不进入技能发布物）。

### 变更

- 版本升至 `2.1.0`；角色文件只保留发现字段与描述符，权限/工具字段一律由技能基类提供。
- `templates/AGENTS-编排节.md` 标记改为精确的 start/end 一对；块内不再承载规则/验收正文。

### 迁移

- 既有项目：在角色文件补 `extends: skill:<role>` 与 `managed:false`，删除 frontmatter 的 `permission`/`tools`/`disallowedTools`；与基类同名的 H2–H6 标题改为项目独有名称。
- `skillRoot`/版本变化后执行 `init --refresh-block --confirm`；升级前跑 `doctor.py` 留证，升级后复跑 `manifest.*`/`agents.*`/`role.*` 检查。

## 2.0.0 — 2026-11-09

### 新增

- **轻量状态机**：`crew-state.py`（任务/工位状态、事件日志、幂等迁移、`recover`）与稳定性八条验收。
- **八类优化落地**：
  1. 监听值守 → `crew-guard.py`（单实例、两轮去抖、正常零输出）；
  2. 派单与回执通道 → `crew-msg.py`（文件回执为真源，Qoder/opencode 推送）；
  3. 工位管理 → `pane-audit.py`（≤3 pane、孤儿 pane/registry 巡检）；
  4. 收口、提交与并发 → `crew-ticket.py`（占用、暂存、precommit、close）；
  5. 验收与可验收态 → `crew-acceptance.md`（逐节点抽验、关键交互物自验）；
  6. 看板、plan 与汇报 → `plan-status.py` 新鲜度检查与结构 lint；
  7. 单一真源与发布 → `crew-rules.md` 唯一正文、模板/角色编号指针化；
  8. 轻量状态机 → 事件日志 + 可重建派生状态。
- **规则与验收唯一正文**：`references/crew-rules.md`（D/R/W/O/F/P/G/S/X）、`references/crew-acceptance.md`（A1–A5）；安装副本落在项目 `docs/crew-rules.md`、`docs/crew-acceptance.md`。
- **技能资产自检**：`crew-lint.py`（行数预算、规则编号引用、指针写法、跨文档重复句）。
- **版本化**：`SKILL.md` 增 `version`；本 CHANGELOG；init 版本戳与 `--check`、`--only-failed`。

### 破坏性变更

- 模板/角色中的规则引用改为 `{{crew_rules}}` / `{{crew_acceptance}}` token；裸 `references/crew-rules.md` / `references/crew-acceptance.md` 不再作为可渲染指针（由 `crew-lint.py` 拦截）。
- v1 安装产物需重跑 init 重新渲染；工位/任务状态与回执改由 v2 脚本维护。

### 迁移

- 升级前备份 `.qoder/agents/`、`.opencode/`、`AGENTS.md`、`scripts/` 与 `.planning/`；
- 重跑 init（`--force` 仅限本技能产物路径；`--check` 先核对源版与安装版，`--only-failed` 重跑失败项）；
- 异常时用备份回滚脚本恢复，不删除客户既有产物。
