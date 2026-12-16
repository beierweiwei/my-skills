# 剧本：auth-copy-cleanup（合并/推送/清理口径文案清理）

> 技能层通用剧本；项目同名剧本放 `.planning/playbooks/auth-copy-cleanup.md` 覆盖本文件。解析契约与跳过留痕写法见 `README.md`。

## 适用与退出条件

- 适用：统一「合并/推送」决策授权口径；以及清理动作口径、红线措辞、默认决策清单等跨文件文案；尤其修复「清理只扫正文、pattern 覆盖不全」导致的漏网（FB-095）。
- 退出：扫描面全部清零或逐条说明保留理由；模板、生成物快照、项目侧活文件一致；验收断言（测试 + grep）通过并落证据。

## Phases

### Phase 1: 扫描面盘点（先于替换）
- owner: builder
- [ ] 生产目录全文扫描：`references/`、`templates/`、`scripts/`，排除 `scripts/tests/` 的反向断言与常量
- [ ] **清理动作类单扫**；逐文件检查同句是否出现授权语义；关键词：授权、同意、签认、人类负责人明确口令；对象区分：豁免项为 worktree/分支清理；数据清理仍须授权；覆盖 `templates/agents`、`references`、`templates/playbooks`、`templates/skills`、CONTEXT 骨架与 `docs/crew/AGENTS-orchestration.md`
- [ ] **frontmatter description**：逐角色模板 `templates/agents/<runtime>/*.md` 的 `description:` 行单扫，不与正文共用 pattern
- [ ] **生成物快照**：`.claude/agents/crew-*.md`、`.qoder/agents/**`、`.opencode/agent/**` 逐文件扫，不只看技能源
- [ ] 项目侧活文件与配置默认值：`orchestration.json` 的 `captainDecisions`、项目 skills、预检剧本
- **Status:** pending

### Phase 2: 替换与重生成
- owner: builder
- [ ] 精确替换（逐条唯一匹配、可审计）；同句 push 等真实不可逆项保留授权措辞；worktree 清理改「按流程执行」
- [ ] 模板改后重生成生成物快照（`crew init` 或等价 compose 重生成），并同步 manifest 中对应的 `composedAgents` / `roleStubs` sha256
- [ ] 不会被 init 覆盖的项目角色 stub 手工同步 description，勿删除项目自有正文
- **Status:** pending

### Phase 3: 验收与证据
- owner: builder
- [ ] 验收断言进测试：frontmatter description 同句「合并 + 授权语义」为零、新口径在场，不只人肉 grep
- [ ] **清理类文案两态断言**；豁免项与授权词同句命中为零；数据删除/清理：同句须有授权词；豁免项指 worktree/分支清理
- [ ] grep 断言：改后扫描命中数逐条解释（保留/误报），生成物快照同口径复验
- [ ] 证据落盘：改前/改后扫描、生成物复验、测试输出
- **Status:** pending

## 跳过规则

- 可跳过：无生成物的纯文档环境（写明原因）；不可跳过：frontmatter description 扫描、生成物快照扫描、验收断言。
