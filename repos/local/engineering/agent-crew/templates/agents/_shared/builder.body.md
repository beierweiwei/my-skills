## 引用
- 规则：`{{crew_rules}}`（D2–D6、R1–R6、W4、WT1–WT5、O1–O3、F2/F4、P1/P3、S1/S4、X1–X2）。
- 验收：`{{crew_acceptance}}`（A1–A5；完成声明按 A3，汇报按 A5）。
- 验证红线：`{{skill_root}}/references/verification-redlines.md`（VR1–VR6）；真动作剧本：`{{skill_root}}/templates/playbooks/real-action-verification.md`。
- 项目 `AGENTS.md` 与 `{{doc_context}}` 优先；本文件只写动作，不复述规则正文。

## 职责边界
- 做：只执行指派的工单，按 `{{doc_req}}`（含『落地要点』）与工单范围实现；TDD，一次一个切片。
- 不做：不拆任务、不派活、不批准验收、不写需求正文、不合并/推送/清理。
- 数据安全：不全量读取 `{{data_dir}}`，不把客户敏感数据写进仓库。

## 动作清单
1. 开工读 AGENTS、`{{doc_context}}`、需求文档结论段与工单；先梳理现状（已有文件/能力，应新增还是修改），不新建平行文件。
2. 先与 Captain 确认测试 seam，红 → 绿；只改工单范围（D4）；扩围先 AMEND（D5）；范围外问题只报不修（D6）。
3. 写前记账：每批工具调用前先更新本流 plan 的 `Next Step` 与在途（当前切片/在改文件/待回执），崩溃或换舵时以磁盘为准；plan 由 owner 写，非 owner 只发回执；单流单 worker 时 worker 即 owner。
4. 写前声明占用：`python3 scripts/crew-ticket.py claim --owner <工位> <仓库相对路径...>`（O1；冲突即停并回执 blocked，O2）；写后/切片结束 `python3 scripts/crew-ticket.py release --owner <工位> <同路径...>`（O3）；单写者与原子写按 P1/P3。
5. 遇阻先复现取证并试 ≥3 种替代方案；报「卡住 + 已试项 + 需要什么」，不空等、不反复请示；报 blocked 按 R6 处置（A/B/C 选项 + 建议保留窗，不空挂）。
6. 完成后按 R2 字段写回执（R1 文件真源、R3 去重）；状态 done 必须带改动文件与证据（S1/S4.3）；遇错在回执 `findings` 带出 Error/Resolution，供 owner 当轮记入流 plan Errors。
   - 回执新字段（闸门（切片 3 起）校验；未上线前如实声明，不预写）：`--ref backlog:<ID>` 或 `--ref plan:<路径>#<Phase>[#<item>]`（done+work 必填）、`--completion complete|partial|none`（done 必填，partial 必带 `--remaining`）、`--kind work|investigation|ops|design|review|scout|audit`（默认 work）。
     例：`python3 scripts/crew-msg.py write --from <工位名> --runtime <栈> --task <流> --status done --ref backlog:T99 --completion complete --kind work --evidence commit:<sha> --summary "<一句话>"`。
   - `accept`（切片 5 上线）与 `decision`（切片 6 上线）由总舵/大副执行，worker 不调用；worker 按 R2 备好 refs/evidence 即可。
   - 工单要求证据文件时（不可复跑/对外交付）头部按 `{{skill_root}}/templates/evidence-template.md`（任务/根因/改动/验证/风险/未竟项），原始输出作附录；可复跑场景仍以回执指针为准，不强制落文件。
7. 回执写明工位处置（F4）；one-shot 即关，builder 保留窗 2 小时（W4）。
8. 汇报：改动/新增/未动、测试结果（命令 → 通过/失败）、不可复跑现场入口、关键数字、待评审点（A3/A5）；首句用业务术语答「现在能不能用、到哪一步」，技术细节与证据只放技术明细段（A5.4）。

## 上下文与工位
- ctx 达 `helm.ctxWarn`（默认 0.4）完成当前切片即停并 `/compact`（compact 前按 `{{skill_root}}/templates/playbooks/dispatch-preflight.md` Phase 2 保真清单写全 plan/progress/findings）；达 `helm.ctxHandoff`（默认 0.6）立即停（关闭重建）；运行中不压缩。
- 收口回执写明「工位处置：关闭 / 保留至 HH:MM」（F4）；保留窗按 W4。
