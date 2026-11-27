# OpenSpec 格式参考

> 来源：Fission-AI/OpenSpec v1.3.x（MIT）。用于「行为规格」类文档：spec、change proposal、design、tasks。

## 目录结构

```
openspec/
├── specs/<capability>/spec.md        # 当前真相（按领域分，如 auth/、payments/）
└── changes/<change-id>/              # 一个变更一个文件夹
    ├── proposal.md                   # 为什么、改什么、影响
    ├── design.md                     # 怎么做（技术方案）
    ├── tasks.md                      # 实施清单（复选框）
    └── specs/<capability>/spec.md    # delta（只写变化）
```

`<change-id>` 用 kebab-case（如 `add-dark-mode`）。

## spec.md 格式

```markdown
# Auth Specification

## Purpose
Authentication and session management for the application.

## Requirements

### Requirement: User Authentication
The system SHALL issue a JWT token upon successful login.

#### Scenario: Valid credentials
- GIVEN a user with valid credentials
- WHEN the user submits login form
- THEN a JWT token is returned
- AND the user is redirected to dashboard

#### Scenario: Invalid credentials
- GIVEN invalid credentials
- WHEN the user submits login form
- THEN an error message is displayed
```

规则：

| 元素 | 要求 |
|---|---|
| `## Purpose` | 一段话说明领域职责（非空） |
| `### Requirement:` | 一条可观察行为，用 RFC 2119：MUST/SHALL（必须）、SHOULD（建议）、MAY（可选） |
| `#### Scenario:` | 具体例子，GIVEN/WHEN/THEN，**必须可测试**；覆盖正常与异常 |
| 内容边界 | 只写行为、输入输出、错误条件、外部约束；不写类/函数名、库选型、步骤 |

判据：**实现可以变而外部可见行为不变的内容，不该进 spec。**

## Delta（变更规格）

改既有 spec 时不重抄全文，只写变化：

```markdown
## ADDED Requirements

### Requirement: Two-Factor Authentication
The system MUST support TOTP-based two-factor authentication.

#### Scenario: 2FA enrollment
- GIVEN a user without 2FA enabled
- WHEN the user enables 2FA in settings
- THEN a QR code is displayed

## MODIFIED Requirements

### Requirement: Session Expiration
The system MUST expire sessions after 15 minutes of inactivity.
(Previously: 30 minutes)

## REMOVED Requirements

### Requirement: Legacy login
## RENAMED Requirements
- FROM: `Requirement: Old name`
- TO: `Requirement: New name`
```

应用顺序固定：**RENAMED → REMOVED → MODIFIED → ADDED**；归档时合并进主 spec。

## proposal.md 模板

```markdown
## Why
（为什么做、解决什么问题、为什么是现在）

## What Changes
（具体改什么：新增 / 修改 / 移除的能力与行为）

## Capabilities

### New Capabilities
- `<capability-name>`: 一句话说明

### Modified Capabilities
- `<existing-name>`: 哪个 Requirement 在变

## Impact
（受影响的代码、API、依赖、系统）
```

## design.md 模板

```markdown
## Context
（背景与现状）

## Goals / Non-Goals
**Goals:**
**Non-Goals:**

## Decisions
（关键决策与理由；可写多个 Decision）

## Risks / Trade-offs
（已知风险与取舍）
```

design 与「方案文档」同定位：写做法与取舍，**不写实现细则**。

## tasks.md 模板

```markdown
## 1. 主题基础设施
- [ ] 1.1 任务（说明验证方式：测试 / 命令 / 可观察结果）
- [ ] 1.2 任务

## 2. UI
- [ ] 2.1 任务
```

要求：分组、编号（1.1/1.2）、任务小到一次会话能完成、每组自带测试与文档、完成即勾选。

## 工作流

```
proposal ──► specs（delta）──► design ──► tasks ──► implement
   why            what            how        steps
```

- 顺序是「动作」不是「阶段」：可按需补、可回头改；产物依赖只是指路。
- 默认 **lite**：短行为需求 + 明确范围与非目标 + 几条验收检查。高风险（跨团队、契约变更、迁移、安全隐私）才用 full。
- 流程：`openspec init` → 创建 change 文件夹 → 写 proposal/specs/design/tasks → 实现 → `openspec validate` → `openspec archive`（归档到 `changes/archive/<date>-<id>/` 并合并 delta）。

## 常用命令

```bash
openspec init            # 初始化 openspec/
openspec list            # 列出 changes / specs
openspec show <id>       # 查看变更
openspec validate <id>   # 校验结构（Requirement/Scenario 格式）
openspec archive <id>    # 归档并合并 delta
```

## 与项目文档的配合

- 既有项目用「需求 / 方案 / 验收 / 决策附录」四层时：spec 可作为「行为契约」层，proposal ≈ 需求中「为什么 + 范围」，design ≈ 方案，tasks ≈ 实施切片。
- 不强制迁移目录：小项目可直接用四层；已有 `openspec/` 的项目沿用其结构，不另建平行体系。
