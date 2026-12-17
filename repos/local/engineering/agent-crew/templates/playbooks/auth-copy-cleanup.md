# 剧本：auth-copy-cleanup（合并/推送/清理口径文案清理）
> 技能层通用剧本；项目同名剧本放 `.planning/playbooks/auth-copy-cleanup.md` 覆盖。解析契约见 `README.md`。
## 适用与退出条件
- 适用：统一「合并/推送」决策授权口径与清理动作口径、红线措辞、默认决策清单等跨文件文案；扫描面含 frontmatter description 与生成物快照。
- 退出：扫描面清零或逐条说明保留理由；模板、生成物快照、项目侧活文件一致；验收断言（测试 + grep）通过并落证据。
## Phases
### Phase 1: 扫描面盘点（先于替换）
- owner: builder
- [ ] 生产目录全文扫描：`references/`、`templates/`、`crew_cli/`（排除 `tests/` 反向断言）；清理动作类单扫，区分 worktree/分支清理豁免与数据清理仍须授权
- [ ] frontmatter `description:` 逐角色单扫；生成物快照与项目侧活文件、配置默认值同步检查
- **Status:** pending
### Phase 2: 替换与重生成
- owner: builder
- [ ] 精确替换（逐条唯一匹配、可审计）；不可逆项保留授权措辞；worktree 清理改「按流程执行」
- [ ] 模板改后重生成生成物快照并同步 manifest sha256；项目角色 stub 手工同步 description
- **Status:** pending
### Phase 3: 验收与证据
- owner: builder
- [ ] 验收断言进测试：同句「合并 + 授权语义」为零、新口径在场；清理类两态断言；数据删除/清理须有授权词
- [ ] grep 命中逐条解释（保留/误报）；生成物快照同口径复验；证据落盘（改前/改后扫描、测试输出）
- **Status:** pending
## 跳过规则
- 可跳过：无生成物的纯文档环境（写明原因）；不可跳过：frontmatter 扫描、生成物快照扫描、验收断言。
