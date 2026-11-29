# 门禁接入

## 提交前（选一个）

| 方案 | 适用 | 配置 |
|---|---|---|
| lefthook | 多语言仓库、要快 | `lefthook.yml`，模板见 `templates/lefthook.yml` |
| pre-commit | Python 主仓、hook 生态多 | `.pre-commit-config.yaml` |
| husky + lint-staged | 纯 Node 仓库 | `package.json` + `.husky/pre-commit` |

只跑改动文件，不全量扫描。工具命令与 CI 保持一致。

## CI（只卡新增）

GitHub Actions 模板见 `templates/github-actions-lint.yml`；GitLab 用同样的命令放 `script`。

关键点：

- 工具版本固定（`@biomejs/biome@x.y.z`、`ruff==x.y.z`、`golangci-lint@vX`），避免「latest」让 CI 不可复现。
- 只报本次改动：`biome ci --changed`、`golangci-lint run --new-from-rev=origin/main`、ESLint 用 `lint-staged`/diff 范围。
- 输出 SARIF 上传代码扫描（ESLint `--format @microsoft/eslint-formatter-sarif`、Ruff `--output-format sarif`、golangci-lint `--out-format sarif`、jscpd `--reporters sarif`）。
- 对新增违规非零退出；存量 baseline 放仓库。

## agent 闭环

在项目 `AGENTS.md` 写清三件事：

1. 命令：`pnpm lint` / `uv run ruff check .` / `golangci-lint run` / `npx jscpd .`
2. 输出：JSON/SARIF，agent 解析后逐条修复。
3. 顺序：改代码 → 跑 lint → 修 → 再跑；提交前必须通过。

可选 Claude Code hook：在写文件后自动跑对应语言的 lint，把违规输出回注给 agent；模板见 `templates/claude-hook.json` 示例（按实际 settings 合并，不覆盖已有 hooks）。

## 存量基线

- jscpd：`npx jscpd . --baseline .jscpd-baseline.json --fail-on-new-clones`，基线文件进仓库。
- ESLint/Biome：用 changed-files 或生成规则快照；不要给全量文件加 `eslint-disable`。
- golangci-lint：`--new-from-rev`，不为存量写 `//nolint`。
- 基线只降不升：修复一处就从基线移除一处。

## 验证清单

- [ ] 本地提交触发 lint，违规时提交被拦。
- [ ] CI 对新增违规非零退出，对存量基线通过。
- [ ] SARIF/JSON 能定位到文件:行。
- [ ] agent 按 AGENTS.md 的命令能独立复现。
- [ ] 新增语言或目录时，按 SKILL「架构变更纠偏」增量更新。
