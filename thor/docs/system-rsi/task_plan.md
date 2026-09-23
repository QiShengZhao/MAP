# Thor 系统级 RSI 开发文档编写计划

## 目标与范围

将本次讨论形成 Thor 开发总纲、已有前端原型的开发映射及分阶段交付路线；不重新制作原型，不实现、部署或宣称已完成目标系统。仅修改 Thor 文档与其 README。

## 阶段

- [x] 核对讨论共识、核心源码和现有前端入口。
- [x] 编写产品定位、统一调用、动态团队、执行经验记忆和全体系 RSI 设计。
- [x] 编写已有前端原型的承接规则、逐页源码映射、交互、状态、权限和验收规格。
- [x] 编写依赖有序的交付路线与测试矩阵。
- [x] 验证文件链接、文档一致性和变更范围，交付文档。

## 决策

- 文档位于 `thor/docs/system-rsi/`，不与旧批次实施记录混为一谈。
- 使用“用户明确方向 / 建议设计默认 / 源码现状”三层标记。
- 现有代码提交参考 `21f5a18`；引用源码不代表部署验证。
- 用户已明确“原型已经有啦”，随后指认 `webfront`：原型基线为 `thor/webfront`，不新建演示或重新设计；区分已挂载路由、未挂载页面源码与构建产物。

## 后续：前端第一批标准化规格

用户同意以“任务工作台＋按需协作＋成果验收”为主体验，先标准化主对话页和记忆页。本次继续完成设计规格，不实施后端能力或伪造前端数据。

用户进一步明确不划分产品用户等级；统一 Thor 交互主体，各视图按任务需要切换。已撤回由 SDK/后台命名推导人群分层的假设，保留实际资源/动作鉴权。

- [x] 承接已讨论方案和用户方向确认，不重复选择产品形态。
- [x] 核对当前页面、共享 API、样式基础与测试入口。
- [x] 编写两页的布局保留项、操作/状态契约、接口依赖和可复用组件职责。
- [x] 按用户反馈同步修正所有相关文档，并补齐统一上下文与跨视图验收。
- [x] 自审范围、歧义、链接与验收编号，更新文档入口。
- [x] 交付修订规格供用户审阅。

下一阶段尚未启动：具体代码实施计划与页面实现；详细规格审阅不等同于功能验收。

## 后续：Skill、MCP 与 Harness 接入设计

用户确认将已讨论的 Skill/MCP 接入及 DeepSeek Harness 借鉴方案融入本组文档；仅授权文档更新，不安装外部运行时、不实现接口、不改运行代码。

- [x] 承接前一轮讨论和源码/官方资料依据，确认继续采用统一 Thor 交互主体。
- [x] 编写接入专题，明确能力类型、注册/授权/装配、版本、执行证据及 RSI 边界。
- [x] 同步总纲、已有前端映射、标准化规格边界与 M0–M7 交付路线。
- [x] 检查链接、验收编号、交叉引用和仅文档变更范围，交付文档。

## 问题

- CodeGraph 已核实仍含迁移前路径；不以旧索引支持当前实现声明，复用已打开的 Thor 源码。
- 未发现可复用 Graphify 图谱；不为文档任务建立新的全仓索引。

## 2026-09-21：M0 调用身份账本实施

目标是为本地执行补齐不可变、租户隔离的 Invocation 身份，而不创建第二套执行状态机。

- [x] 增加 0211 迁移、ExecutionInvocation 模型和 Run/WorkflowRun 的可空 invocation_id。
- [x] 实现根/子 Invocation 服务；子记录必须通过父租户和父执行事实校验，并从父记录继承受保护的谱系字段。
- [x] 在新建 Agent Run 与 WorkflowRun 的原事务中写入根记录，解析定义摘要；没有把创建挪到后台 Worker。
- [x] 为迁移、服务、Agent Run、WorkflowRun 和迁移链增加定向测试。
- [x] 执行编译、扩展 Workflow 回归和全量历史迁移验证；旧链在 0203 的 SQLite ALTER COLUMN 兼容性失败，已单独记录，未归因到 0211。既有 Runner 信号套件在 8 个用例点后不返回汇总，未作为通过证据。
- [ ] 实施 M2 的真实子调用 dispatch、outbox、等待、恢复、预算和四向调用；M0 服务 API 本身不等同于运行时链路。

## 2026-09-21：M2 第一条 Workflow→Workflow 谱系边

- [x] 为 WorkflowEngine.start 增加全有或全无的父 Invocation 契约；部分父事实在创建 WorkflowRun 前拒绝。
- [x] Workflow 节点和 on_complete 联动把父 WorkflowRun 的 Invocation、执行事实、调用点和节点实例路径传给子 WorkflowRun。
- [x] 子 Invocation 从父记录继承根、应用、环境和 task_revision；同步、异步、失败传播、完成后联动与深度限制的聚焦回归通过。
- [x] 在独立子 session 创建前提交父节点已开始事实，消除 SQLite 单写者锁等待；这显式留下 parent-commit 到 child-commit 的无 outbox 间隙。
- [x] 增加 0212 WorkflowRun dispatch outbox：运行身份与 intent 同事务提交，relay 支持幂等 marker、失败退避、并发 claim、过期租约回收、dead 上限和 scheduler 补投。
- [ ] 继续实现持久等待/结果恢复、取消/根预算，并依序接通 A2A、W2A 与 A2W；当前仍只是 W2W 的身份与投递切片。

## 2026-09-21：M2 W2W 持久等待与结果恢复（进行中）

- [x] 冻结实现级设计：ExecutionWait 为等待/结果事实，WorkflowRun 保持状态权威，不建立第二套执行状态机。
- [x] 冻结恢复代数：首次派发为 0，每次持久挂起递增；outbox 和 Redis marker 均按代数去重。
- [x] 以 0213 增加 wait 表、WorkflowRun/outbox 代数字段及迁移发布门禁。
- [x] 以红测驱动 generation-aware queue/outbox/Worker。
- [x] 以红测驱动 W2W 挂起、子结果结算、父恢复和重复/迟到保护。
- [x] 增加漏唤醒/超时恢复扫描，执行定向回归并记录证据。
- [x] 移除 Redis Stream 盲裁剪，以原子完成协议清理 handled delivery，并从数据库事实补偿丢失投递。
- [x] 以显式 `manual_resume` 隔离管理员 generation-0 恢复与系统正代数恢复。

## 2026-09-21：M2 Agent→Agent 独立委派（实施中）

- [x] 核对 `ask_agent_*`、`transfer_to_*`、Run checkpoint、Invocation、wait 与 outbox 的当前边界。
- [x] 确认本切片只持久化 delegation，handoff 保持同一 Run 的产品语义；用户于 2026-09-22 选择方案 A。
- [x] 冻结 Agent child Run 的输入/输出、父 checkpoint、状态/代数和投递恢复契约。
- [x] 编写实现级设计并完成占位符、矛盾、范围和歧义自审。
- [x] 用户于 2026-09-22 明确回复“批准规格”，完成书面规格审阅。
- [x] 按已批准规格编写 12 个任务的 TDD 实施计划，并完成路径、类型、范围、占位符和规格覆盖自审。
- [x] 用户的持续目标为“按文档开发”，采用 subagent-driven-development 与 TDD 开始按 12 个任务连续实施。
- [x] Task 1：完成 0214 Run schema/state/settings/quota、PostgreSQL enum fail-closed 迁移、T17 扩展和 README 同步；规格与质量双审通过。
- [x] Task 2：升级 checkpoint envelope 至 schema 4，实现版本化 `pending_tool_batch`、最终批次回执、提交后发布、CAS 与 schema 1–3 兼容；规格和质量复审通过，主代理最终验收为聚焦 101 passed、邻接 32 passed。
- [x] Task 3：HTTP 与 WebSocket 共用根 Run 创建服务，原子写 Run/Invocation/Message；应用注册、Agent 定义和 Session 身份按租户/环境/应用/用户 fail closed，规格与质量复审通过。
- [x] Task 4：完成 Run outbox、root Run 原子 intent、精确恢复、dead terminal event、lease/ACK 栅栏与提交后事件发布；规格和质量复审通过。
- [x] Task 5：完成独立 run→run wait 创建、终态结算、超时与精确代数恢复原语；持久身份重解析、不可变公共结果、parent→wait 锁序和 exactly-one outbox 已覆盖。
- [x] Task 6：完成精确 Agent 授权、tenant-scoped Invocation 深度校验，以及 child Run/Invocation/wait/outbox/父 checkpoint/等待态的原子创建与幂等回滚契约。
- [x] Task 7：完成 delegation child 输入/history 隔离、exact target 重解析，以及 completed/failed/cancelled 不可变输出与 wait 原子结算；主会话 Message/summary/memory 无副作用。
- [x] Task 8：父 Runner 持久化原 tool batch，`ask_agent_*` 启动 durable child 后真实 WAITING，并按精确 generation/wait 从原 cursor 恢复；普通工具和 handoff 不重复，失败/取消/超时 child 结果作为工具结果继续父执行。
- [x] Task 9：RunQueue 三类模式、outbox claim-time 身份校验与管理员 manual resume 复用既有单一路径；Agent Worker 将 resume/manual-resume/generation 完整传入 Runner，旧代 stale ACK、同代接管和失锁 pending 语义已验证。
- [x] Task 10：完成 waiting parent 持久取消、active waits 同事务取消、提交后 child 信号，以及一个扫描内独立 W2W/A2A 终态/超时/漏唤醒恢复；最终五文件组合回归 159 passed、1 个 PostgreSQL 行锁并发用例跳过，最终独立复审 Ready: Yes。
- [x] Task 11：完成真实 outbox→Redis→Worker→Runner A2A 生命周期、多级委派、丢投/漏唤醒/重投、上下文隔离和 W2W/Agent-Workflow/transfer 兼容验收；计划套件 105 passed、广泛 Agent 回归 169 passed，最终独立复审 Ready: Yes。
- [ ] Task 12：运行静态、迁移和完整聚焦 release gates，记录可审计证据；生产部署仍不在本计划授权范围。
