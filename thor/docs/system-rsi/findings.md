# 文档依据与设计决策

## 用户明确方向

1. 仅讨论 Thor；Thor 是数据中台驱动的 Agent 本体。
2. 任意应用通过注册接入其能力边界。
3. Thor 按需创建 Agent 并组织群聊协作。
4. Agent 与 Workflow 支持多级组合调用。
5. 将多级拓扑、执行结果和反馈变成可更新的长期经验，而非仅保存对话上下文。
6. RSI 面向执行、组织与改进过程整个体系。
7. 交付开发文档，必须承接已有前端原型；用户明确不需要重新制作原型，并确认原型就是 `thor/webfront`。
8. 不按用户等级或熟练度划分产品；Thor 是统一交互主体，各视图围绕同一工作上下文，权限只约束实际资源与动作。

## 源码依据

- `control_plane` 已有 Application、Capability、Connector、Binding 契约和 Runner 适配。
- `runtime/agents.py` 已有 handoff 和 agent-as-tool；`execution/runner.py` 子 Agent 为父 Run 内循环。
- `execution/workflow.py` 已有 Agent 节点、子工作流和部分循环复用；不能等同于统一生命周期。
- `memory/service.py` 以文本条目为主；SemanticaContextStrategy 将先例转为上下文文本。
- `intelligence/trajectory_archive.py` 以单 Run 步骤归档为主。
- `engine/rsi/workflow_path.py` 明确禁止 apply；experiment adapter 仅到草稿。
- `webfront/apps/client` 当前入口是 chat、memory、skills、usage。
- `webfront/apps/agent-console` 当前入口是 applications、data-sources、connectors、bindings、policies、health、audit；部分服务可返回 unavailable。
- `webfront/apps/console` 是现有平台管理入口，不因本次设计而搬迁或扩展其他应用业务。
- console 内保留 WorkflowEditorPage、WorkflowRunsPage、RsiPage、EvalPage、WorkflowGovernancePage 源码，但当前 App 未挂载它们；navigation 明确 Agent 工作台与平台管理边界。
- client 对话为单 Run 订阅，历史恢复仅保留 user/assistant；SidePanel 审批仅为提示；拓扑、成员、方法版本与结果证据需要增量接线。
- agent-console 当前仅 Router 壳层与 cookie 请求；旧 console 组件依赖 AuthProvider/Query/admin API，迁用前必须处理权限和 Provider 差异。

## 设计默认（非用户逐项批准）

- 人类协作群和后台工作组共用 Room 模型，由 ACL 区分。
- Agent/Workflow 保留各自执行器，以 Invocation 连接。
- 前端视觉和页面组织以用户确认的 `thor/webfront` 为准；保留 client 已有响应式分支，不另造移动产品，不将构建产物或未挂载源文件宣称为已可用入口。
- Workflow/拓扑修改维持结构级治理；现有禁改边界不放宽。

## 校验边界

本次为设计文档编写，不运行完整后端、前端构建或生产验证。后续校验结果写入 progress.md。

## 前端标准化方向确认与追加依据

- 用户同意任务工作台、按需协作、成果验收的方向，以及优先标准化主对话页和记忆页；具体规格尚需审阅。
- shared userApi 已声明 getRun、cancelRun、listArtifacts、listApprovals，以及文本记忆 list/create/update/delete；SDK 声明不证明真实服务可用。
- decideApproval 当前放在 adminApi；这是 SDK 分组，不是产品用户类别。具体审批操作须核验服务端对当前主体的授权，不以按钮或分组名作权限判断。
- Composer 当前发送后立即清空草稿；标准化规格要求失败可恢复、结果不确定时避免无幂等依据的自动重发。
- 现有语义 tokens、client porcelain preset、console 覆盖与 agent-console 独立 CSS 并存；第一批仅收敛 client 及其使用的共用组件，不统一改造全部应用。
- @thor/client 当前有 typecheck/build，没有独立 test script；实施时需补测试入口，不能预填不存在的测试命令。

## 用户反馈后的设计修正

- 撤回此前按人群拆分简化体验和完整治理体验的假设；相关总纲、页面映射、路线与 V1 规格同步修正。
- 执行细节按需展开不等于按使用者划分版本；同一主体可查看其授权范围内的任意细节。
- 不由统一体验推导必须立即合并三个前端应用，也不取消现有鉴权；以稳定任务/资源引用贯通上下文。
- 新增跨视图关联、记忆跨任务来源、成员直接回应和不抢焦点等规格及验收，尚未实施。

## Skill / MCP / Harness 讨论依据（2026-09-20）

- 用户指定参考项目为 `https://github.com/deepseek-ai/deepseek-harness.git`，并同意将讨论融入现有文档；不代表已授权替换 Thor 运行时。
- Thor `skills/importer.py` 获取单个 Markdown；`api/routes_skill.py` 预览与导入各自重新抓取。当前 Skill 模型未保存完整包/资源依赖和来源摘要。
- `execution/runner.py::_build_history` 将租户全部启用 Skill 的正文加入系统提示；`domain/version_models.py` 的 SkillVersion 保存编辑前快照，不是执行时依赖锁。
- `llm_runtime/mcp_client.py` 已支持 HTTP 工具发现/调用、命名空间和部分服务账户凭据处理；该层发现以租户为范围，调用结果优先文本化。不能由此推断其他执行层完全没有权限检查。
- 现有 SkillsPage 展示目录/已安装项，McpPage 有配置与测试源码；源码存在不等于当前路由已挂载或接口已运行验证。
- 官方资料（只作研究数据）：[架构](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/architecture.md)、[Skill 注册](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/subsystems/skills.md)、[Skill 加载](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/skill/tool-skill/README.md)、[MCP 客户端](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/mcp/mcp-client/README.md)、[安全说明](https://github.com/deepseek-ai/deepseek-harness/blob/master/SAFETY.md)。前一轮已读取这些官方资料，内容随主分支更新。
- 可借鉴 Provider/Registry/Consumer、渐进加载、作用域和连接生命周期；Skill 正文未版本化、MCP 部分扩展未支持，以及开发预览/安全审计限制，不应当作 Thor 已具备生产能力的依据。
- 设计方向：原生增强 Thor 的接入层，外部 Harness 仅作为未来可选的受控执行后端；Skill 不是权限凭证，MCP 不是统一任务状态机，历史证据不得由 RSI 覆盖。

## M2 W2W durable wait 实现审计（2026-09-21）

- 当前 `_run_workflow_node` 每两秒刷新子 WorkflowRun，父 Worker 在整个同步子流程期间不释放并发槽位。
- 0212 outbox 对本地执行只有 `(tenant, kind, execution_id)` 唯一性，不能表达同一父 WorkflowRun 的多次恢复派发；Redis marker 也只含 run_id。
- WorkflowNodeRun/WorkflowRun 状态字段可承载 `waiting`/`waiting_children`，但引擎当前会把等待异常当失败，Worker 也只确认 completed/failed/paused/cancelled。
- 子 WorkflowRun、Invocation 和首次 outbox 已同事务创建；因此 wait 应进入这笔子事务，而不是在父流程轮询侧另补易丢记录。
- 最小改造路径是数据库 wait 事实 + 控制流挂起 + generation-aware 复用现有 outbox/queue；另建编排服务会复制现有 WorkflowRun 状态权威。
- 实施结果采用上述路径：同步 W2W 不再轮询；ExecutionWait 保存单节点等待和不可重复改写的结果，WorkflowRun/queue/outbox 使用恢复代数，scheduler 从数据库事实补偿终态、漏唤醒与超时。
- 恢复测试发现 WorkflowEngine 新实例会从事件序号 1 重新写入，第二次执行撞 `run_events(run_id, seq)`；现改为从持久事件最大序号继续。该缺陷在旧轮询模式下不易显现，但会直接阻断可靠重入。
- Worker 释放父执行锁后再 relay 仍不足以单独消除竞态：scheduler 可能先领取恢复 intent。queue Lua 现把父锁检查、marker 检查和 XADD 合成单个 Redis 原子操作；Lua 先于旧 Worker 加锁的反向竞态则由“恢复消息锁冲突不 ACK + 常驻 PEL 回收”兜底，避免合法恢复代数永久丢失。
- 正代数恢复只允许从 `waiting_children` 进入；父流程已完成后重复投递同一代数会返回 `stale`，不会再次触发完成事件或 `on_complete`。
- generation 0 不能仅凭 `resume=true` 获得重入权限；管理员恢复 API 现在显式写入 `manual_resume`，Worker 透传后引擎只允许处于 `queued` 的 generation-0 运行重入。终态、普通 generation-0 resume 和携带手工标记的正代数消息均返回 `stale`。
- Redis Stream 的近似 MAXLEN 可能裁掉仍在 PEL 的唯一消息，因此运行队列不再盲裁剪。handled delivery 以一个 Lua 脚本原子执行 XACK、XDEL 和 marker 删除；数据库中仍应投递但 marker 已消失的 dispatched workflow intent 会由 scheduler 重新置为 pending。终态和已被更新代数取代的 intent 不会重放。
- 早期 0001 迁移调用当前 ORM `create_all`，全新数据库会提前出现 0213 形态。0212/0213 现只接受完整前驱或完整当前后继形态，T17 在逐版本回退排练前显式还原真实前驱，避免未来对象让 round-trip 虚假通过。
- PostgreSQL 并发路径统一使用 `WorkflowRun` 后 `ExecutionWait(id)` 的稳定锁序；scanner 不再先以 `SKIP LOCKED` 持有任意 wait 子集，避免多 scheduler 分别持有同一父运行的不同 wait 后互等。

## M2 Agent→Agent 设计审计（2026-09-21）

- 用户于 2026-09-22 选择方案 A：`ask_agent_*` 创建独立、可恢复 child Run；`transfer_to_*` 保持同一 Run handoff。正式规格位于 `plans/2026-09-22-m2-a2a-durable-delegation-design.md`，尚待书面审阅，不代表运行时已实现。
- 当前 `ask_agent_*` 并不会创建独立 Run：`Runner._run_sub_agent` 在父 Runner、父数据库 session 和父 UsageMeter 内直接执行另一段模型循环。它只有 `agent.tool.start/end` 事件，没有子 Invocation、独立状态、独立恢复、等待事实或队列投递，因此不满足总纲中“Agent→Agent = 一次委派决定 → 独立 Agent Run”。
- 当前 `transfer_to_*` 是同一 Run 内切换 `current` Agent 的 handoff；它改变对话主导权而不返回独立子结果。总纲明确区分 handoff 与 delegation，因此不能为了补 A2A 谱系把 handoff 强制改造成子 Run。
- Run 目前没有 `waiting_children`、恢复代数、父 Run/调用点、结构化委派输入/输出。`ExecutionWait` 的 kind 约束已经预留 `run`，但 wait service 只实现 W2W；dispatch outbox 模型也允许 `run`，但 producer 只有 workflow 路径。
- 父 Agent 在每轮模型调用前保存 checkpoint；模型产生 `ask_agent_*` 后，assistant tool-call 消息只在内存 history 中。若要挂起并恢复原 tool_call，必须在创建子 Run/wait 的同一边界保存更新后的 history 与待回填调用身份，不能恢复后重新让模型生成一次委派决定。
- 独立子 Run 不能直接沿用父会话的普通历史/完成消息语义：`_build_history` 会读取整个 Session，`_finish` 会写用户可见 assistant Message 并更新会话摘要。A2A 需要显式 delegated execution mode 与结构化 input/output，避免子结果提前污染主会话或长期记忆。
- durable outbox relay 的 Run 投递还缺 workspace：队列需要 `workspace_id`，而当前 outbox 行只有 application_id。可靠 A2A 不能回退为事务提交后直接 Redis enqueue；应从 Run→Session 解析持久 workspace，或把 workspace 快照进入 outbox 契约。
- 推荐边界：本切片只把 agent-as-tool delegation 做成独立、可等待恢复的 Agent Run；保留 handoff 现状，但继续发真实 handoff 事件。后续 W2A/A2W 复用同一 ExecutionWait/dispatch/result 协议。
- 一次模型响应可以包含多个串行 tool call；委派可能出现在批次中间。父 Run 的持久断点不能只保存一个 child wait ID，还必须保存 assistant tool-call 消息、当前调用、已完成结果、剩余调用和游标。恢复时回填原 `tool_call_id` 并继续剩余调用，不能重新请求模型生成委派，也不能要求委派必须是该轮唯一调用。
- 现有暂停恢复是 generation 0 的 `paused → queued → resume=True` 路径；A2A 正代数恢复必须增加独立栅栏，同时保持这条既有人工恢复语义。Worker 当前只把代数传给 WorkflowEngine，Runner 仍只收到 `resume` 布尔值。
- 子 Run 最稳妥的隔离方式不是创建可见的隐藏 Session，而是在同一 Session/Workspace 身份下增加 `delegation` 执行模式：输入和输出走 Run 的结构化 payload，`_build_history` 不读取整段主会话，`_finish` 不写普通可见 Message，也不更新主会话摘要或候选记忆。
- ExecutionWait 与 dispatch outbox 已预留 `run` 类型，可作为统一协议扩展；A2A 不应另建第二套 wait/outbox。Run 仍需补恢复代数、`waiting_children` 状态和持久 delegated input/output，Invocation 继续作为谱系权威而不是状态权威。
- `RunStatus` 是 ORM Enum，PostgreSQL 初始迁移会创建 `runstatus` 类型；加入 `waiting_children` 不能只改 Python 枚举和状态机。0214 必须显式升级 PostgreSQL enum，并给出诚实的 downgrade 边界，因为 PostgreSQL 删除 enum value 不能用简单 `ALTER TYPE` 安全完成。
- 当前 Run 状态机只允许 `running → awaiting_approval|paused|terminal`，暂停恢复为 `paused → queued`；A2A 设计需新增 `running → waiting_children → queued` 或等价的受控恢复边，同时保证 `waiting_children` 不计作普通 running worker 占用、但仍计入并发/租户预算口径。
- 根 Run 创建由 `/v1/messages` 直接事务写 Run、根 Invocation、用户 Message，提交后再直接入 Redis；A2A 子 Run 应复用其中的 Agent 定义摘要算法，但创建时必须把 child Run、child Invocation、wait、父 checkpoint 与首次 outbox 放进同一数据库事务，不能复制根入口的 commit 后直投模式。
- Run outbox relay 当前能把 `execution_kind=run` 映射成队列 kind，但 claim 中没有 workspace；relay 可在领取事务内按 child Run→Session 解析并快照 workspace 到 claim，避免扩大 outbox schema。若 Session 缺失或跨租户，intent 应 fail closed/重试后 dead，而不是投递空 workspace。
- 自审发现三个 A2A 会被旧路径绕过的现存问题：WebSocket `message.send` 创建 Run 时没有根 Invocation；`_requeue_paused_run` 只传 run/tenant/resume，丢失 workspace、application 和显式 manual flag；`recover_unqueued_runs` 会扫描所有 queued Run，可能在 child outbox relay 前用空 workspace 抢先投递。正式规格要求 HTTP/WS 共用 root Run 创建事务、暂停恢复解析持久身份、legacy scanner 排除 outbox-backed Run。
- RunState 当前 checkpoint schema 为 3。A2A 增加 `pending_tool_batch` 后应升为 schema 4；旧 schema 继续兼容普通恢复，但不能被正代数 A2A resume 当成可恢复批次。
