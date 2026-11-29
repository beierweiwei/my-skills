# 语言探测与工具矩阵

## 探测信号

| 信号 | 判断 |
|---|---|
| `package.json` + `.ts/.tsx` | TypeScript/JavaScript |
| `package.json` + `.vue/.svelte` | 前端框架，用对应 ESLint/Biome 插件 |
| `pyproject.toml` / `requirements.txt` / `*.py` | Python |
| `go.mod` / `*.go` | Go |
| `Cargo.toml` / `*.rs` | Rust |
| `pom.xml` / `build.gradle(.kts)` / `*.java` / `*.kt` | Java/Kotlin |
| `*.csproj` / `*.sln` | C#/.NET |
| `composer.json` / `*.php` | PHP |
| `Gemfile` / `*.rb` | Ruby |

包管理器：`pnpm-lock.yaml`→pnpm，`yarn.lock`→yarn，`package-lock.json`→npm，`uv.lock`→uv，`poetry.lock`→poetry，`Pipfile.lock`→pipenv，`requirements.txt`→pip，`Cargo.lock`→cargo，`go.sum`→go，`pom.xml`→maven，`gradlew`→gradle，`composer.lock`→composer，`Gemfile.lock`→bundler。

## 工具矩阵

| 语言 | 主工具 | 关键规则 | 安装（dev 依赖） | 配置 |
|---|---|---|---|---|
| TypeScript/JS（新项目/求快） | Biome | `noExcessiveCognitiveComplexity`、`noExcessiveLinesPerFunction`、`noExcessiveLinesPerFile`、`useMaxParams` | `pnpm add -D @biomejs/biome` | `biome.jsonc` |
| TypeScript/JS（重类型/存量） | ESLint + typescript-eslint | `complexity`、`max-depth`、`max-statements`、`max-params`、`max-lines`、`max-lines-per-function`、`sonarjs/cognitive-complexity` | `pnpm add -D eslint typescript-eslint eslint-plugin-sonarjs` | `eslint.config.mjs` |
| Python | Ruff | `C901`、`PLR0912`、`PLR0913`、`PLR0915`；长度用 lizard/radon | `uv add --dev ruff` 或 `pip install -d ruff` | `pyproject.toml [tool.ruff]` |
| Go | golangci-lint | `gocognit`、`funlen`、`nestif`、`gosec` | `go install github.com/golangci/golangci-lint/cmd/golangci-lint@latest` 或 CI action | `.golangci.yml` |
| Rust | Clippy | `too_many_lines`、`cognitive_complexity`、`too_many_arguments`（后两者需显式开启） | 随 rustup；`cargo clippy` | `clippy.toml` + `Cargo.toml [lints.clippy]` |
| Java/Kotlin | PMD + Checkstyle | `CognitiveComplexity`、`CyclomaticComplexity`、`NcssCount`、`MethodLength`、`FileLength` | Maven/Gradle 插件 | `pmd.xml`、`checkstyle.xml` |
| C#/.NET | Roslyn Analyzers / StyleCop | `CA1502`（圈复杂度）、`CA1505`、`CA1506` | `dotnet new tool-manifest` + `dotnet tool install` | `.editorconfig` |
| PHP | PHP_CodeSniffer + PHPStan | `Generic.Metrics.CyclomaticComplexity`、`Generic.Metrics.NestingLevel` | `composer require --dev squizlabs/php_codesniffer phpstan/phpstan` | `phpcs.xml`、`phpstan.neon` |
| Ruby | RuboCop | `Metrics/MethodLength`、`Metrics/ClassLength`、`Metrics/AbcSize`、`Metrics/CyclomaticComplexity` | `bundle add rubocop --group development` | `.rubocop.yml` |
| 多语言重复 | jscpd | 复制粘贴检测，阈值 3–5% | `npx jscpd` 或 `pip install jscpd` | `.jscpd.json` |

## 选型规则

1. **已有工具优先**：仓库已有 ESLint / Ruff / golangci-lint / RuboCop 时，在原配置上加固；不换工具、不并行两套。
2. **单语言单主工具**：复杂度、长度、参数、嵌套由主工具覆盖；jscpd 统一做重复检测。
3. **前端框架**：Vue/Svelte/Next/Nuxt 用对应官方 ESLint 插件或 Biome 框架预设。
4. **避免重复告警**：Go 的 `gocognit`、`funlen`、`cyclop`、`gocyclo`、`maintidx` 只选 1–2 个；ESLint 的 `max-lines-per-function` 与 `sonarjs/max-lines-per-function` 只留一个。
5. **SonarQube 已接入**：复杂度直接用 `S3776`，本地 linter 不重复配认知复杂度。
6. **生成代码/vendor/迁移产物**：加入 ignore，不纳入门禁。

## 多语言仓库

每种语言独立选主工具，共享 jscpd、pre-commit 和 CI 入口；在 `.lint-bootstrap.json` 的 `tools` 数组里按语言记录，不合并成一个全局配置。
