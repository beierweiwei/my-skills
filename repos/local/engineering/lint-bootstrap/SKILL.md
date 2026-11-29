---
name: lint-bootstrap
description: 探测仓库语言与现有 lint 配置，自动安装并配置复杂度、函数/文件长度、参数、嵌套、重复代码检测（Biome/ESLint、Ruff、golangci-lint、Clippy、PMD 等），并在新增语言、目录、框架或架构变更时增量纠偏。Use when 新项目初始化、仓库新增语言或模块、需要建立或更新代码质量门禁、lint 配置与代码现状漂移、或用户说「加 lint」「装代码检查」「复杂度门禁」「代码质量」时。
---

# Lint 门禁初始化

把仓库现状变成可执行的质量门禁。原则：**已有工具优先原地加固，不换工具；只卡新增代码；配置进版本控制；不覆盖人类手改**。

## 步骤

### 1 探测

```bash
python3 scripts/detect_stack.py --json
```

输出语言、清单文件、包管理器、已有 linter、源码/测试目录、文件计数。只读，不执行安装。

**完成判据**：每种语言、每个清单文件、每个已有 lint 配置都在输出里；忽略目录（node_modules、.venv、dist 等）未计入。

### 2 选型

按 `references/languages.md` 查表：每种语言选一个主工具。项目已有 linter 时沿用并在原配置上加固；没有才新建。

**完成判据**：用户确认「语言 → 工具 → 沿用/新建」清单，每项附一句理由。

### 3 安装

用项目包管理器装到 dev 依赖，不装全局。命令与配置路径见 `references/languages.md`。

**完成判据**：工具 `--version` 可运行；依赖清单或锁文件已更新；没有写入用户级全局配置。

### 4 写配置

从 `templates/` 复制对应配置，按 `references/thresholds.md` 设阈值。已有配置用合并，不整段覆盖。

**完成判据**：配置存在且能被工具解析；`lint --help` 或 dry-run 通过；人类已写的规则仍在。

### 5 接入门禁

按 `references/integration.md` 接三处：pre-commit、CI（只卡新增）、agent 闭环。

**完成判据**：本地提交会触发一次 lint；CI 配置存在；对新增违规，命令以非零退出。

### 6 验证

创建一个故意违规的临时文件（超长函数、重复块或超过文件行数），跑一遍门禁命令；确认违规被捕获后删除临时文件。

**完成判据**：违规被捕获并定位到文件行；删除临时文件后门禁通过。

### 7 记录基线

在项目 `AGENTS.md` 加「代码质量」节（工具、命令、阈值、只卡新增方式），并写 `.lint-bootstrap.json` 记录语言、工具、配置路径、阈值、ratchet 策略。模板见 `templates/lint-bootstrap.json`。

**完成判据**：新会话只读 `AGENTS.md` 就能复现门禁命令；`.lint-bootstrap.json` 可被 `scripts/check_setup.py` 解析。

## 架构变更纠偏

每次运行先做 `detect_stack.py`，再与 `.lint-bootstrap.json` 对比：

- **新增语言/框架/源码目录**：增量添加对应工具与 include/exclude，不重建已有配置。
- **新目录未纳入 lint**：补 include；确认它在源码还是产物目录。
- **阈值与阶段不符**：探索期放宽、已上线收紧；用 ratchet 只卡新增，不一次性卡死存量。
- **配置漂移**：`check_setup.py` 报告缺失的命令或配置文件，逐项修正。

差异先列给用户，确认后改；人类手改的规则保留。

## 反模式

- 未经探测就按语言猜工具，或项目已有 ESLint 却换成 Biome。
- 把工具装到全局，或把配置写到用户目录。
- 第一版就卡死全部存量代码，导致门禁被绕过。
- 只加 lint 命令，不接 pre-commit/CI，违规无人拦截。
- 行数阈值当唯一判据；认知复杂度和结构指标优先。

## 文件

| 文件 | 内容 |
|---|---|
| `references/languages.md` | 语言探测信号、工具矩阵、安装命令、配置路径 |
| `references/thresholds.md` | 复杂度/长度/参数/嵌套/重复阈值与 ratchet |
| `references/integration.md` | pre-commit、CI、agent 闭环、SARIF |
| `scripts/detect_stack.py` | 只读探测仓库现状 |
| `scripts/check_setup.py` | 对比 `.lint-bootstrap.json` 与实际配置 |
| `templates/` | 各语言配置、jscpd、lefthook、CI、基线记录 |
