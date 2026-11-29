# 阈值与 Ratchet

## 默认阈值

| 指标 | 默认 | 说明 |
|---|---|---|
| 认知复杂度 | warn 10 / error 15 | 主判据；优先于圈复杂度 |
| 圈复杂度 | warn 10 / error 15 | 稳定、跨工具一致 |
| 函数语句数 | 50 | 比行数稳定 |
| 函数参数 | 5 | 超过考虑参数对象 |
| 嵌套深度 | 4 | if/for/while/switch 嵌套 |
| 函数行数 | 100 | 兜底；格式化会改变行数 |
| 文件行数 | warn 500 / error 1000 | 与常见「单文件 1000 行」红线一致 |
| 重复率 | 3–5% | 新项目 3%，存量用 baseline 只卡新增 |

## 分档

| 阶段 | 策略 |
|---|---|
| 探索期 / 原型 | 只开认知复杂度与文件行数；函数长度放宽到 150；不做全量卡死 |
| 最小可用 | 全指标 warn；关键模块 error；核心链路必须通过 |
| 已上线 | 全指标 error；新增代码 0 容忍；存量用 baseline |
| 多语言大仓 | 每语言独立阈值；先探测基线再定档 |

用户项目阶段不明确时，先按「最小可用」安装，阈值写进 `.lint-bootstrap.json`，后续只改数字。

## Ratchet（只卡新增）

优先顺序：

1. **changed-files**：`biome ci --changed`、`eslint --changed`、`lint-staged`。
2. **new-from-rev**：`golangci-lint run --new-from-rev=origin/main`。
3. **baseline**：jscpd `--baseline .jscpd-baseline.json --fail-on-new-clones`；其他工具用规则快照或 `--new` 模式。
4. **warn → error 渐进**：先 warn 收集一周，再把稳定项升 error。

禁止第一版就 `error` 全量存量，否则门禁会被 `--no-verify` 绕过。

## 工具字段映射

| 指标 | ESLint | Biome | Ruff | golangci-lint | Clippy |
|---|---|---|---|---|---|
| 认知复杂度 | `sonarjs/cognitive-complexity` | `noExcessiveCognitiveComplexity` | 无（用 C901 近似） | `gocognit` | `cognitive_complexity` |
| 圈复杂度 | `complexity` | `noExcessiveCognitiveComplexity` 近似 | `C901` | `gocyclo`/`cyclop` | `cyclomatic_complexity` |
| 函数长度 | `max-lines-per-function` | `noExcessiveLinesPerFunction` | 无（lizard/radon） | `funlen` | `too_many_lines` |
| 文件长度 | `max-lines` | `noExcessiveLinesPerFile` | 无（自定义检查） | `lll`（行宽，非文件长） | 无 |
| 参数 | `max-params` | `useMaxParams` | `PLR0913` | `gocritic`/`revive` | `too_many_arguments` |
| 嵌套 | `max-depth` | `noExcessiveNestedTernary` 等 | `PLR0912` 近似 | `nestif` | `excessive_nesting` |
| 重复 | 无 | 无 | 无 | `dupl` | 无（jscpd 统一） |

## 调整规则

- 阈值改动写进 `.lint-bootstrap.json` 并在 AGENTS.md 记一句原因。
- 降低阈值（更严）可以直接做；提高阈值（放宽）需要用户确认，并记录理由，避免为了过门禁而放水。
- 工具升级后重新校准：jscpd、Biome 的计数方式可能随版本变化。
