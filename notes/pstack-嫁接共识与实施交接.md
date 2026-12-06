# pstack → my-skills 嫁接：拍板共识与实施交接

> 2026-11-10 grill 盘问会话产出，Captain 逐项拍板。本文件是开发交接的权威依据。
> 背景调研：backnotprop/pstack@0.15.36 已 clone 在 `/tmp/pstack-mirror`（MIT，harness-neutral 镜像，upstream=cursor/plugins/pstack）。

## 背景与目标

pstack 是 Cursor 工程师 Lauren Tan 的工程工作流技能集（61 组件：34 技能 + 24 principles + 3 自动化），核心哲学「验证即基础设施」。Captain 多线作战有三大瓶颈：①AI 决策下发 ②产出质量验收（减少中间人工验收）③多线状态可见。本次嫁接覆盖 ①②，③主体归 agent-crew 看板进化（不在本次范围）。

环境事实：Captain 主力 Qoder、副线 Claude Code，**不用 Cursor**（pstack 仅作来源）。my-skills 是跨工具统一配置库，分发机制天然覆盖双栈。

## 拍板决策（逐项，不得偏离）

### 线 A：技能嫁接（3 个，fork 进 `repos/local/engineering/`，保留原名）

| 技能 | 挂载点 | 角色 |
|---|---|---|
| `/create-verification-skill` | project-init 之后接力：应用首个可跑版本出现后调用（project-init 保留不动，仅在确认清单/AGENTS.md 模板加一行挂载点说明） | **心脏**：为 repo 生成 feature map + 六段式验证技能（Launch/Doctor/Drive/Evidence/Cleanup/Helpers），生成后必须自己端到端跑通一个 feature 才算交付 |
| `/maintain-verification-skill` | 同上配套 | 周期审计验证资产 + feature map，防漂移 |
| `/interrogate` | agent-crew 船员交活 → 大副收口环节 | 多 adversary 子代理攻击 diff，发现必须运行证实（失败测试/repro），只报告不修复；同根因合并；「无发现」是合法结果 |

fork 要求：底本用 backnotprop 镜像（已去 Cursor 化），fork 时**修正其事实性偏差**——镜像声称「Claude Code 自动加载 ~/.claude/rules/*.md」不成立（CC 只自动加载 CLAUDE.md/AGENTS.md），相关 setup 语义按此修正。

### 线 B：agent-crew 吸收 playbook 路由机制（修订原「不引入路由」决策）

- 机制：大副派活时**按任务类型选剧本模板 → 步骤逐字铺进该流 task_plan 的 Phases → 跳过步骤留痕（含原因）**。不引入 /poteto-mode 独立指挥入口，指挥权只在总舵。
- 种子剧本：从 pstack 翻译 3-5 个自动驾驶系 playbook（autonomous run / babysit / session pickup / investigation），翻译为多线版。
- **解析契约（硬约束）**：剧本模板必须遵循 plan-status.py 的流 plan 解析结构——每 Phase 标题下恰好一行 `**Status:** pending|in_progress|complete`、todo 用标准 `- [ ]` 语法。不照搬 pstack playbook 的自由 markdown。
- 剧本库两层：通用剧本进技能模板层（agent-crew templates，随 my-skills 分发）；项目特有剧本进项目 `.planning/`，同名时**项目层覆盖技能层**（复用 init 已有渲染/冲突处理机制）。
- 定位补强：剧本驱动 vs 现有自动驾驶的边界驱动是互补关系——现有「边界规则」（红线/代决/最小暂停）不动，新增「方法下发」（照剧本走）。

### 线 C：追加技能（2026-11-10 二次拍板）

- **arena**（多候选竞争+嫁接）：同题 N 候选 → rubric 盲评 → 选基底 → 败者最强 1-2 点手工嫁接 → 验证。填补「形状敏感任务的方案择优」空白，挂大副选板（剧本库加 arena 板）。
- **correct**（纠错编进结构）：反复错误按 架构>类型>lint>测试>文档 阶梯固化，「规则必配执行器，无执行器的规则=会再犯的错」，每条检查用真实历史错误回放证明能拦住。与 inone-memory 互补：inone 管跨项目纠错记忆（第一层），experience-kb 管项目经验文档（第二层），correct 补第三层「编进 repo 结构」。
- 排队规则：fork 可先做，**启用等试点收口后**；不进试点链路、不影响硬判据。
- 仍不搬（维持）：orchestrate playbook、reflect、automate-me、recall——与 agent-crew 指挥体系 / inone+MEMORY-CORE / plan 文件交接重叠。

### 成本分档（经济档默认，二次拍板）

Captain 个人预算约束，所有多 agent 机制**经济档默认 + 按需升档**，升档判断权在大副（写进选板规则）：

| 机制 | 经济档（默认） | 升档条件 |
|---|---|---|
| interrogate | 1 攻击者，inherit-parent | diff 触及核心模块 / 对外 API / 数据安全红线 → 升 2 |
| arena | 2 候选（最少成局）+ 跳过评委，主会话自评 | 架构/API 设计且方向分歧大 → 开评委 |
| swarm | 只分片，不开竞速（分片不增总活量） | 救火场景（速度比 token 贵）才竞速 |

fork 内默认值按本表改（不沿用镜像的重度默认）；模型行缺省 = inherit-parent。

### 规则层

7 条 pstack principles 写进 agent-crew 收口规则 / AGENTS.md 编排节：
- 验证 5：prove-it-works、sequence-verifiable-units、test-behavior-not-implementation、build-the-lever、explain-the-number
- 委派 2：guard-the-context-window、never-block-on-the-human

追加（二次拍板，来自 swarm/correct 机制纪律，若 2.2.0「总舵派发/回复加固」已含对应项则查缺补齐）：
- worker 报告契约：PASS / ISSUES / BLOCKED + 证据，不收自由格式汇报
- 无证据结果丢弃并补发一次，仍无证据记 gap，gap ≠ pass
- 竞速/择优的选择规则（first-pass / rank-all / best-of）必须在开工前声明，不许事后挑
- 纠错规则必须配执行器（lint/类型/测试/架构），无执行器的规则视为待固化的重复错误

### 自学习闭环：复盘路由 + feedback 分诊（四次拍板）

**复盘路由**（给总舵新增职责，reflect 思想轻量版）：
- 触发：大收口后必跑 + 每周兜底
- 动作：单 agent 读 feedback.md + 近期收口 gap + 自动驾驶里程记录，四路归类——①编排流程问题→附「该改哪个文件哪条」的具体修改建议，报 Captain 批后落；②repo 反复犯错→转 correct 队列（线 C 启用后）；③跨项目认知→inone 推送；④单次失误/过期→清空归档
- 纪律：修改建议必须指到文件与条目（禁空话）；批过的修改当次清对应 feedback 条目；信箱只进不出视为复盘未完成

**feedback 路径分诊**（改写总舵职责第 8 条「自学习」与各角色上报规则；信箱只收必须人来路由的东西）：
1. 阻断级（流程跑不下去/工具坏）：**不进信箱**——herdr 通知总舵即时处理，20-30 分钟自检兜底
2. repo 犯错类：**不进信箱**——记本流 plan 的 Errors 表；correct 启用后由其主动挖 git 历史归类
3. 跨项目认知：**不进信箱**——会话内直接 inone 推送（即时通道已有）
4. 编排/流程/提示词类（信箱本职）：feedback.md，格式升级加「预判去向」字段（改规则 R* / 改 SOP 步骤 / 改脚本 / 改模板措辞），上报者预分诊、复盘只做确认+执行

**inone-memory 接入角色模板**（四次拍板补丁）：inone 技能经 my-skills 分发在 Qoder 栈已可用，但编排角色 SOP 无引用、agent 不会主动想到用。补两处：总舵（复盘路由第③路的执行者）+ 大副（收口发现跨项目教训时）职责各加一条「跨项目认知当场 inone 推送，agent 归因用角色名」。**船员不加**——判断「跨项目价值」需要全局视角，船员推是噪音源；inone 写后审即时生效，推送质量即审核负担，克制在上层角色。边界：inone 是用户主权外部记忆管道，与编排侧「不建 per-role 自动记忆」规则不冲突（不写任何本地 auto-memory）。

**回执闭环**：复盘处理每条标注去向（已改 R7 / 转_correct / 已_inone / 归档+原因），上报者与 Captain 可见——上报有回音，循环才有燃料。

### Reviewer 强化包（三次拍板，注入 interrogate/arena 的对抗纪律，零新增 agent）

改 reviewer 模板与收口 SOP 规则正文，不动人员编制：
1. **证据门槛分级**：阻断级发现必须附运行复现（失败测试/repro 脚本/错误输出）；只有静态推断的自动降「建议」级。
2. **防凑数**：「无发现是合法结果」；同根因发现合并上报。
3. **意图前置**：评审开工先一句话复述「这个变更想干什么」（从工单/commit 提炼），再攻击「它有没有干成」——钉死范围，不审既有无关问题。
4. **择优场景盲审（默认关）**：两流方案选一时——匿名化（只报 candidate-A/B）+ rubric 逐条打分 + 有异族模型（Qoder/CC 互评）则异族；主会话与评委双评分对照，分歧即信号（必有一方有偏见或 rubric 糊了）。升档判断同经济档规则。

### 通用化定稿：单技能承载（五次拍板，经对抗审查修订）

**新建通用技能 engineering-disciplines（工程纪律集，落 repos/local/engineering/）**，六节，每节 3-5 行：
1. §断言二元：任务/工单/plan 的完成判定必须可判 pass/fail，模糊断言退回重写
2. §先磨后干：接活四步——复述目标、挖一手材料（样本/ADR/上轮产物，指针不转述）、对判据可判性、缺口就问不闷头猜
3. §止损不盲试：两次同前提失败 / 明显无进展 / 依赖不可用 → 停手（换前提/换路/上报），不许第三次盲试
4. §运行证实：阻断级发现必须附运行复现（失败测试/repro/错误输出），纯静态推断自动降建议级
5. §报告契约：PASS/ISSUES/BLOCKED + 证据；无证据丢弃并补发一次，记 gap ≠ pass
6. §无发现合法 + 同根因合并上报

**触发模型**：手动或主舵点名（「按工程纪律审」「§先磨后干」）；不点名的 agent 不受影响；不追求自动全员在场。**正文单一权威只此一份**；agent-crew 角色文件/crew-rules 现状不动（原型阶段，实践说话，出现打架再对齐）；全局 AGENTS.md 不加纪律内容。

**对抗审查否决并禁止回头的三条路**：①角色文件改「按 §节名 执行」的接线式引用（弱指令形态+引用断链无守门人）；②纪律抄多份分层常驻（多副本必漂移必打架）；③2.3.0 剧本正文迁通用层（覆盖链两层变三层，工具链不值）。

**任务规划两条（保留）**：investigation 种子剧本必须含假设循环（假设清单→验证顺序→证伪换路→结论进 plan Decisions）；planner 方案章节——影响架构/对外契约/跨模块的方案列 ≥2 候选+取舍+推荐，平凡任务豁免。

**降级要求（保留）**：舵手不磨工单（多线下上下文稀缺，磨深认知下沉 worker 侧）；工单不写方法、不写数值停止条件（保留 worker 能动性，止损靠通用纪律）。

### 测试接缝（全部现成，不新造）

1. **agent-crew init 渲染行为**（最高接缝）：临时 git 仓跑 init，断言编排节含新收口原则、剧本库骨架与项目层目录渲染到位；重跑零 diff（幂等契约）。
2. **update-skills 技能自动发现**：三技能落 repos/local 后跑更新脚本，断言 junction 正确出现在 engineering 层。
3. 内容语义不设单测，验收交试点。

### 试点（统一验收，Qoder 主力线）

- step 0：先验三技能 + 种子剧本在 Qoder 的可跑性（子代理并行/worktree/技能加载/模板渲染）；多 adversary 跑不了就降级单 adversary。
- **唯一硬判据**：真实项目全链路一次——船员产出 → interrogate 互检 → 收口 → **人工只做终验、中间零人工介入 = pass**。
- 观察项（不设硬判据）：自动驾驶段该流 plan 是否照剧本铺开、跳过是否留痕。
- 已知升级路径：CC 下缺 grok，adversary 同族降级；后续可拉异族模型对撞（Qoder 主力作战时 CC 当 adversary）。

## 明确不做（重启讨论前先查 inone 记忆 #464/#465）

- 不装 58 全套（防 100+ 技能触发词抢活）
- 不引入 /poteto-mode 独立入口
- 不收编 Cursor 为跨工具成员
- 撞车技能不搬：tdd / swarm / poteto-mode / 架构类（architect 等）/ orchestrate playbook / reflect / automate-me / recall
- 押后名单（试点后按需议，届时回看上游变化）：blast-radius、recall/reflect/ketchup 中未含的 ketchup、TLA+ 形式化三件套、benchmark-checklist、how/why/teach、sharpen/unslop/bro、其余 playbook
- 已提前至线 C：arena、correct（2026-11-10 二次拍板）

## 实施材料指针

| 材料 | 位置 |
|---|---|
| pstack 镜像源（fork 底本） | `/tmp/pstack-mirror`（0.15.36；若已清理，从 GitHub 重新 clone，代理 192.168.6.51:7890） |
| 线 A 落点 | `/home/wjj/projects/my-skills/repos/local/engineering/` |
| 线 B 模板源 | `/home/wjj/projects/my-skills/repos/local/engineering/agent-crew/`（SKILL.md + templates/ + references/） |
| 大副 SOP（选板机制写入处） | agent-crew templates 内 firstmate-dispatch skill 模板 |
| 流 plan 解析契约参照 | agent-crew templates/plans/stream-task_plan.md 头部注释 |
| inone 决策记忆 | entry #464（方案本体）、#465（不做清单+押后名单） |

## 给总舵的编排备注

- 若 crew-orchestrator 仓是 agent-crew 开发母仓：线 B 改动由你定在母仓改后同步 my-skills、还是直接改 my-skills 源——保持单一权威源即可。
- 试点项目建议从 Captain 的现役项目里挑小的；挑哪个属 Captain 决策，列入待拍板。
- 交付顺序建议：线 A（独立、可先行）与线 B（模板改造）可并行两条流，会合于试点。
