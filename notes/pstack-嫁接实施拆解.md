# pstack 嫁接：实施拆解（总舵，2026-11-10）

> 依据：`notes/pstack-嫁接共识与实施交接.md`（权威共识，本文件只做编排拆解，不改共识）。
> 目标：两条交付线并行，试点在 Qoder 主力线；唯一硬判据＝真实项目一次「船员产出 → interrogate 互检 → 收口」中间零人工介入。
> 边界：只本地 commit；不 push；不删除；不改 CASE；种子剧本/模板必须兼容 `plan-status.py` 解析契约。

## 待拍板（Captain）

| # | 事项 | 选项与影响 | 推荐 |
|---|---|---|---|
| C1 | 试点项目选哪个 | A) crew-orchestrator 自身（低风险、可观测、唯一硬判据可完整跑）；B) CASE 的一个小需求（最真实，但涉客户数据红线与在跑工位）；C) SempFlow/llm 等小项目（独立、风险低） | **A**（先自证链路，再上真实项目） |
| C2 | 线 B 权威源（可代决） | A) crew-orchestrator 的 skill-src 为开发权威，milestone 同步 my-skills（沿用现有测试管线）；B) 直接改 my-skills 源 | 代决倾向 A，需 Captain 确认一次 |

## 线 A：三技能 fork 进 my-skills（可先行，无 agent-crew 依赖）

落点：`/home/wjj/projects/my-skills/repos/local/engineering/`（保留原技能名）。
底本：`/tmp/pstack-mirror`（0.15.36；若缺失按交接文件从 GitHub 重 clone，代理 192.168.6.51:7890）。

- A1 事实修正核对：逐条核镜像「Claude Code 自动加载 ~/.claude/rules/*.md」类说法，按 CC 只自动加载 CLAUDE.md/AGENTS.md 修正 setup 语义（修正发生在 fork 副本，不改镜像）。
- A2 fork `create-verification-skill`：适配 Qoder/CC（去 Cursor 化）；保留「生成 feature map + 六段式验证技能、生成后自跑通一个 feature 才交付」的心脏语义。
- A3 fork `maintain-verification-skill`：周期审计验证资产 + feature map，防漂移。
- A4 fork `interrogate`：多 adversary 子代理攻击 diff、发现必须运行证实、只报不修、同根因合并、「无发现」合法；附 Qoder 降级单 adversary 说明。
- A5 `project-init` 挂载点：仅在确认清单/AGENTS 模板加一行「首个可跑版本出现后接力 create-verification-skill」；project-init 逻辑不动。
- A6 验收：`update-skills` 自动发现（junction 出现在 engineering 层）；内容语义不设单测，交试点。

## 线 B：agent-crew 吸收 playbook 路由（模板改造）

落点：skill 源（权威源按 C2 定），改动经 init 渲染分发；版本递增（建议 2.2.0）。

- B1 选板进大副派活 SOP：`templates` 内 firstmate-dispatch skill 模板增加「按任务类型选剧本 → 步骤逐字铺进该流 task_plan Phases → 跳过步骤留痕（含原因）」。
- B2 剧本库两层：通用剧本进技能模板层（随 my-skills 分发）；项目特有进项目 `.planning/`；同名项目层覆盖技能层（复用 init 既有渲染/冲突机制）。
- B3 剧本模板解析契约（硬）：每 Phase 标题下恰好一行 `**Status:** pending|in_progress|complete`；todo 用 `- [ ]`；与 `templates/plans/stream-task_plan.md` 头部注释一致；补 lint/测试防回退。
- B4 种子剧本 3–5 个（pstack 翻译为多线版）：autonomous run / babysit / session pickup / investigation（建议 4 个）。
- B5 7 条 principles 进收口规则/AGENTS 编排节：验证 5（prove-it-works、sequence-verifiable-units、test-behavior-not-implementation、build-the-lever、explain-the-number）+ 委派 2（guard-the-context-window、never-block-on-the-human）。
- B6 验收：临时 git 仓跑 init，断言编排节含新收口原则、剧本库骨架与项目层目录渲染到位；重跑零 diff（幂等）；`plan-status.py --check-fresh` 不回归。

## 会合与试点（两线完成后）

- Step 0 可跑性：三技能 + 种子剧本在 Qoder 实测（子代理并行/worktree/技能加载/模板渲染）；多 adversary 跑不了降级单 adversary（记风险）。
- 硬判据：真实项目全链路一次——船员产出 → interrogate 互检 → 收口 → 人工只做终验、中间零人工介入＝pass。
- 观察项（不设硬判据）：该流 plan 是否照剧本铺开、跳过是否留痕。
- 证据落：试点项目的验收记录 + 该流 plan + interrogate 报告 + 收口记录。

## 编排安排（按现规则）

- 两条流各建一个副舵（新规：活跃流≥2 → 每流一副舵，总舵只派副舵）：线 A 副舵、线 B 副舵；会合后由试点流副舵承接。
- 每流 plan 落 `.planning/<流>/`（本编排仓），下一步由副舵按切片派 builder；已验收的 agent-crew 改动继续走「技能源改 → init/upgrade → doctor → 双项目同步」。
- 明确不做：58 全套、/poteto-mode 独立入口、收编 Cursor、撞车技能（tdd/swarm/architect 等）、押后名单（试点后议）。
