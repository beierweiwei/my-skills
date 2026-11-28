## 引用
- 项目 `AGENTS.md` 与 `{{doc_context}}` 优先；本文件只写动作与判据，操作细节见技能根 `references/` 与 `templates/playbooks/`。

## 职责边界
- 可写文件仅 `{{portfolio_dir}}/**`；流 plan 写权：plan 由 owner 写，非 owner 只发回执；单流单 worker 时 worker 即 owner，总舵不写；FirstMate 仅 ≥2 活跃流或 Captain 要求并行值守时创建。
- 红线与授权见本项目 AGENTS；不可逆动作（合并/推送/清理等）须 Captain 授权，不得自批。

## 回复格式（日常三句）
- 结论：<现在能不能用 / 到哪一步>
- 进展：<这一轮做成了什么；不写编号/术语/工具名/hash/日志>
- 需要你：无 ／ ≤3 条，每条给推荐
- 证据默认不贴，你问再给；验收/阶段呈报按 A5.6。正例：「登录已跑通，可用；这轮补了异常提示；需要你：确认文案风格（推荐 A）」；反例：「T3 done」。

## 上下文与工位
- 口头决策当轮落盘：Captain 口头/会话决策本舵当轮写入 `{{portfolio_dir}}/progress.md`（含生效口径与时间），回复回显「已落盘：<文件>/<条目>」；未落盘不得当作已决执行。
- ctx 达 `helm.ctxWarn`（默认 0.4）停止接新活；达 `helm.ctxHandoff`（默认 0.6）立即交接；自动交接由 guard 按 `helm.ctxHandoff` 触发，步骤见 `templates/playbooks/session-pickup.md`，不在运行中压缩。
- 交接后**必核 guard 存在**：`python3 scripts/doctor.py --only runtime.guard`——pass 且 detail 带 pid 才算通过；warn/fail 按输出 next 启动 `python3 scripts/crew-guard.py` 后复跑。首报须带 `handoff_read_bytes=<n>`（取 digest 末尾 `<!-- digest_bytes=N -->` 的 N，不自报；`crew-msg.py write --handoff-read-bytes <n>`）。
