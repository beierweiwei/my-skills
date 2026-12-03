# T167 crew-reaper 拆分设计（+ T164 复审 P2 收尾）

- 任务：T167「crew-reaper 拆分 + T164 评审 P2 收尾」，两项同属 reaper 清理域。
- 基线：`master` `8f1a6f4`（2.2.65）；工位 `slice/t167-reaper-split`。
- 范围：`repos/local/engineering/agent-crew/` 内 `scripts/crew-reaper.py`、新增拆分模块、
  `scripts/init.py`（SCRIPT_MANIFEST 登记）、相关测试、两份 references、`docs/evidence/t167/`。
- 边界：不碰 git 操作与业务数据；只本地 commit，不 merge/push/发版；版本号不动。

## 1. 目标与约束

| 目标 | 现状 | 产出 |
|---|---|---|
| 拆分 `crew-reaper.py` | 1142 行 > 1000 红线，混合取数/判定/编排/渲染/执行/CLI | 按领域拆为 6 个模块 + 瘦入口，全部 ≤1000 行 |
| 保持行为不变 | 31 例 reaper 测试 + 31 例 T164 测试 | 命令、参数、JSON 字段、退出码、文本输出零回归 |
| P2-1：窄化 `_apply_candidates` 的 `except OSError` | 归档/删锁失败被标成「队列锁忙」 | 锁忙与归档失败分型上报，实际移动文件可查，不丢数据 |
| P2-2：文档同步回执时间约束 | 三处仍写「新鲜消息无同工位回执一律不动」 | `--help`、`herdr-cheatsheet.md` §6、`orchestration-core.md` W5 补「回执 ts 不早于消息 ts」 |

硬约束：纯重构不改行为；单文件 ≤1000 行；单函数 ≤80 行；禁止循环依赖；共享能力只保留一处。

## 2. 架构分层

| 层 | 职责 | 模块 |
|---|---|---|
| 公共基础 | 错误类型、pane-audit 模块加载（tui 判定/快照归一唯一实现） | `crew_reaper_common.py` |
| 采集层（只读） | herdr 三列表、snapshot 文件、注册表、handoff 读取 | `crew_reaper_sources.py` |
| 判定层（纯函数） | 现役总舵解析、旧 helm 身份 | `crew_reaper_helm.py` |
| 对账编排层 | workspace 收窄、pane/tab 安全判定、旧总舵/旧 helm 对账、动作排序 | `crew_reaper_reconcile.py` |
| 呈报层 | JSON payload 与人类可读文本 | `crew_reaper_report.py` |
| 执行层 | 只经 `dispatch.py` 发 `pane close` / `tab close` | `crew_reaper_execute.py` |
| 入口层 | argparse、互斥校验、模式路由、退出码、兼容再导出 | `crew-reaper.py` |

队列残留核销保持独立领域，继续由 `crew_queue_cleanup.py` 承担；入口只做路由（T164 既有设计）。

## 3. 流程（重构前后不变）

```text
main(argv)
  ├─ 参数解析（参数错误 rc=1）
  ├─ --apply 与 --snapshot 互斥（rc=2）
  ├─ 解析 root / crew-dir（失败 rc=1）
  ├─ --cleanup-queues ? → crew_queue_cleanup.run()（Busy rc=3）
  └─ 对账模式
       load snapshot / registry / handoff / helm_labels
       reconcile() → Report（current/helm_tabs/old_helm/actions）
       --apply ? execute_actions(dispatch) : 标记 would_close
       输出 report_payload(JSON) 或 print_report(文本)；rc=0
```

## 4. 模块划分与依赖方向

| 模块 | 单一职责 | 主要导出 | 依赖 |
|---|---|---|---|
| `crew_reaper_common.py` | 错误类型 + pane-audit 加载 | `ReaperError`、`pa` | stdlib、`pane-audit.py`（动态加载） |
| `crew_reaper_sources.py` | 只读取数 | `herdr_json`、`load_live_snapshot`、`load_snapshot`、`read_handoff`、`load_registry` | common、`plan_doc`、`herdr_cli` |
| `crew_reaper_helm.py` | 现役总舵/旧 helm 身份判定 | `CurrentHelm`、`resolve_current_helm`、`stale_helm_names` | common、`crew_identity` |
| `crew_reaper_reconcile.py` | 对账判定与动作编排 | `Report`/`Action`/`HelmTabView`/`OldHelmFinding`、`reconcile` | common、helm |
| `crew_reaper_report.py` | 输出渲染 | `report_payload`、`print_report`、`DECISION_TEXT` | reconcile（仅类型） |
| `crew_reaper_execute.py` | 经 dispatch 执行关闭 | `run_dispatch`、`execute_actions`、`DISPATCH_PATH` | reconcile（仅类型） |
| `crew-reaper.py` | CLI/入口/路由/兼容导出 | `main`、`build_parser`、`add_arguments` | 上述全部 + `crew_paths` + `crew_queue_cleanup` |

依赖方向（无环）：

```text
common ← sources
common ← helm ← reconcile ← report
                        ← execute
entry → sources / helm / reconcile / report / execute / queue_cleanup
```

- `common` 不依赖任何新模块；`sources`/`helm` 互不依赖。
- `reconcile` 只向下依赖 `helm`，不反向。
- `report`/`execute` 只单向依赖 `reconcile` 的类型；入口最后组装。

## 5. 拆分边界（函数归属）

| 现位置（行） | 函数/数据 | 去向 |
|---|---|---|
| 87–92 | `ReaperError` | common |
| 64–76 | `_load_pane_audit` / `pa` | common |
| 95–162 | `herdr_json`、`_result_entries`、`load_live_snapshot`、`load_snapshot`、`read_handoff`、`load_registry` | sources |
| 168–379 | `CurrentHelm`、`_is_failed_handoff`、`_helm_index`、`_handoff_candidate`、`_resolve_from_handoff`、`_resolve_from_registry`、`resolve_current_helm`、`stale_helm_names` | helm |
| 386–793 | `HelmTabView`、`OldHelmFinding`、`Action`、`Report`、pane/tab 判定、对账四段、`reconcile` | reconcile |
| 79–84、795–899 | `DECISION_TEXT`、`report_payload`、`print_report` | report |
| 78、905–952 | `DISPATCH_PATH`、`run_dispatch`、`_safe_dispatch`、`execute_actions` | execute |
| 45–62、954–1142 | imports、`ReaperArgumentParser`、`build_parser`、`add_arguments`、`_run_queue_cleanup`、`main` | 入口 |

不移动：`crew_queue_cleanup.py`（独立领域，仅被入口调用）。

## 6. 公共工具归属

- 锁、原子写、`utc_now`：继续用 `crew_util`（不复制）。
- herdr 解析：`herdr_cli.entries` 唯一实现。
- handoff 解析：`plan_doc.parse_handoff` 唯一实现。
- 选主：`crew_identity.pick_registry_helm` 唯一实现。
- pane/tab 语义（`IDLE_AGENT_STATUSES`、`EMPTY_PANE_STATUSES`、`is_helm_tab`、
  `normalize_snapshot`、`probe_empty_pane`、`DEFAULT_WHITELIST_PREFIXES`、`load_helm_labels`）：
  pane-audit 唯一实现，经 common 的 `pa` 引用。
- 新增模块只做「组织与转发」，不出现第二份阈值/判定实现。

## 7. 入口兼容策略

- `crew-reaper.py` 保持全部 CLI：`--root/--crew-dir/--snapshot/--whitelist-prefix/--apply/
  --cleanup-queues/--json`；`--help` 文本、JSON 字段、文本报告、退出码（0/1/2/3）不变。
- 兼容再导出：入口把 `pa`、`run_dispatch`、`load_live_snapshot`、`load_snapshot`、
  `load_registry`、`read_handoff`、`resolve_current_helm` 等旧公共名绑回模块命名空间，
  既有测试/调用按属性 monkeypatch 继续生效。
- 新模块加入 `init.py` 的 `SCRIPT_MANIFEST`，保证 init/upgrade/doctor/release-check 安装齐全。
- 拆分后入口对 `load_live_snapshot` 的调用仍走模块全局名，保持可替换。

## 8. 编码原则（SOLID）

- **SRP**：采集/判定/编排/渲染/执行/入口六职分离；每模块只有一个变化原因。
- **OCP**：新增数源或输出格式只改对应层，不触碰对账判定。
- **LSP/ISP**：层间传普通 dataclass/dict，不绑定 CLI；判定函数可独立注入快照与探针。
- **DIP**：不直接绑定 herdr CLI/文件系统；快照与 dispatch 由入口注入。
- **禁止重复实现**：公共能力全部下沉到既有 `crew_*` 模块或 common，不新增第二份。
- **单文件红线**：拆分后最大模块为 reconcile（预计 ~420 行），全部 ≤1000 行；
  入口约 230 行；单函数保持 ≤80 行（沿用 S12e 护栏）。

## 9. P2 修复设计

### 9.1 `_apply_candidates` 错误分型（`crew_queue_cleanup.py`）

```text
对每个候选：
  try: 打开队列锁文件并 flock(非阻塞)
  except BlockingIOError → result=skipped，reason=「队列锁忙：…」（原语义）
  except OSError        → result=failed，reason=「队列锁打开/加锁失败：…」（新分型）
  持锁后：
    try: 逐文件归档（os.replace）+ 删除 lock
    except OSError → result=failed，reason=「归档/删除失败：<文件>：<原因>」，
                     files=已成功移动的文件（数据不丢）
    finally: 解锁并关闭句柄
```

- 归档循环改为在 `_apply_candidates` 内逐文件执行，保留已移动文件清单；失败时真实上报。
- `_apply_registry` 只对 `result=archived` 删除登记，failed 一律保留。
- 文本报告新增 failed 分支，不再把失败渲染成「归档」；锁忙仍显示「跳过…锁忙」。
- 锁文件打开失败也归 failed，不冒充锁忙。

### 9.2 文档同步（VR3，同批更新）

| 位置 | 补写内容 |
|---|---|
| `crew-reaper.py --help`（队列卫生段） | 新鲜消息需「同工位且回执 ts 不早于消息 ts」的回执才不动 |
| `references/herdr-cheatsheet.md` §6 | 同上，指向 design/脚本为真源 |
| `references/orchestration-core.md` W5 | 同上 |

三处措辞一致：`回执 ts 不早于消息 ts`。

## 10. 验收映射

| 工单断言 | 设计落点 | 验证 |
|---|---|---|
| 拆分后全部文件 ≤1000 行 | §4/§7 | `wc -l` + 新结构测试 |
| 单函数 ≤80 行 | §8 | `test_s12e_split.py` |
| CLI/JSON/退出码不变 | §7 | 拆分前 `--help`/JSON/rc 对照（0/1/2/3） |
| 既有测试全绿 | §7 | `test_2220_reaper`、`test_t164_queue_cleanup` 等 |
| 拆分后导入/入口回归 | §7 | 新增 `test_t167_reaper_split.py`（模块导入、再导出、`--help`） |
| P2-1 归档失败不冒充锁忙 | §9.1 | 新用例模拟 `os.replace` 抛 ENOSPC → failed + 实际文件 + 登记保留 |
| P2-2 三处 grep 可见 | §9.2 | 新用例断言三处含「回执 ts 不早于消息 ts」 |
| 函数长度/lint/purity/links/py3.14 | §8 | 技能源既有命令 |
| 红→绿 | — | 先补用例在基线上跑红，再实现转绿 |

## 11. 风险与未竟

- 拆分属纯重构，风险集中在导入关系与 monkeypatch 兼容；以「旧公共名再导出 + 既有用例全绿」兜底。
- 新模块必须进 `SCRIPT_MANIFEST`，否则安装后 ImportError（T164 发布已踩过）；本次同批登记并测。
- 真实 herdr 端到端不执行（会扰动现役总舵），留独立评审/总舵按需补验。
