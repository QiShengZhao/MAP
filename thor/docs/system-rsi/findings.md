# 文档依据与设计决策

## 2026-09-22：A2A Task 1 实施发现

- PostgreSQL enum 兼容不能只按 `current_schema()+type name` 判断；0214 现在从真实 `runs.status` attribute 追到 enum OID/schema，并对 table/type DDL 全限定，避免 search_path/同名 shadow 对象误改。
- migration 的“兼容预存对象”必须验证完整物理契约：`INTEGER`、`VARCHAR(11)`、`JSON` 精确类型；JSONB、BIGINT/SMALLINT、CHAR、错误大小写/附加约束和尾随 SQL default 全部 fail closed。
- ownership marker 需要支持同一 upgrade 的安全重入：已有 owned marker 保持 owned，只有无 owned 事实的对象才标 preexisting；owned/preexisting 冲突拒绝。
- downgrade 测试不能只看列被删除；SQLite 与 T17 路径都要覆盖所有旧 RunStatus 和代表性字段的数据保留。PostgreSQL 实库 gate 代码已补，但本机服务不可用，尚缺实际 rehearsal 证据。
- 批准计划的 enum 顺序是 `queued, running, awaiting_approval, paused, waiting_children, completed, failed, cancelled`；模型、迁移和 T17 已统一，避免 PostgreSQL enum 比较/排序发生隐式语义漂移。

## 2026-09-22：A2A 规划门禁

- 用户已批准 `plans/2026-09-22-m2-a2a-durable-delegation-design.md`；可以编写 TDD 实施计划，但尚未授权跳过计划直接修改运行时代码。
- 计划范围继续排除 W2A、A2W、动态 AgentInstance、Room/群聊、根预算和前端新页面，避免把独立子项目塞入同一实现批次。
- 当前隔离工作树没有 `graphify-out/graph.json`，也没有 `.codegraph/`；沿用此前未获授权初始化 CodeGraph 的决定，以 `rg` 和定点源码读取完成实现映射。
- 现有主落点已确认：Run/RunState/Invocation/outbox 在 `thor/domain/models.py`，wait 在 `thor/domain/execution_wait_models.py`，Runner/Worker/queue/scheduler 已存在 W2W 代数与 WAITING 语义，可扩展而不另建状态机。
- 既有测试集中已覆盖 0213、ExecutionWait、outbox、Workflow generation/manual resume、Runner invocation identity 和 pause/resume；0214 与 A2A 应在这些测试族旁新增聚焦测试，而不是另起不共享 fixture 的孤立套件。
- `Run` 当前没有 dispatch generation、执行模式和 payload；`RunStatus` 也没有 `waiting_children`。`RunState` 已有 JSON `state` 与单个 `pending_tool_call`，而 checkpoint envelope 仍为 schema 3，因此 schema 4 的 `pending_tool_batch` 可以先落在现有 `state`/checkpoint 数据中，无需再为批次加数据库列。
- `ExecutionWait` 的 kind 约束已允许 `run`，但唯一调用点字段名仍是通用 `parent_node_id`；A2A 计划应明确把原始 `tool_call_id` 写入该字段，并用它作为父批次恢复键。
- Runner 当前在模型调用前保存 checkpoint，随后把 assistant tool-call message 仅追加到内存 history；串行分支直接调用 `_run_sub_agent`。因此改造核心不是只替换子 Agent 调用，而是先持久化整个工具批次，再将 delegation 交给独立服务并返回 WAITING。
- `StateService.checkpoint` 会重建整个 envelope，并把 `_schema` 写成模块常量 3；实施时必须显式增加 `pending_tool_batch` 参数并保留/读取 schema 1–3 的兼容语义，不能只在调用方临时修改 `RunState.state`。
- `Runner.execute` 当前只收 `resume`，允许 queued/running/paused；所有非 PAUSED loop outcome 都会清除 RunState，finally 也会给非终态写 `finished_at`。A2A 必须同时调整入口栅栏、WAITING 的 checkpoint 保留、usage 阶段 flush、沙箱释放和 finished_at 条件，否则父级可恢复状态会被主动抹掉。
- 工具调用串行路径在 `runner.py:601-696`：assistant message 入 history 后，handoff、sub-agent、普通工具依序处理。计划应抽出“创建/恢复 pending batch + 从 cursor 执行”的单一方法，使首次执行与正代数 resume 共用相同游标推进逻辑；并行安全批次继续排除 Agent tool。
- `_run_sub_agent` 当前复用父 UsageMeter、父 Run event 与父 DB session；它将被 durable delegation 路径完全替代，但兼容事件 `agent.tool.start/end` 仍应由父侧 delegation 生命周期发出。
- `_finish` 当前总会写 assistant Message、更新 SessionSummary、捕获 Memory candidate。delegation 必须走独立 `_finish_delegation`；`_fail` 与取消路径也要持久化一次性结构化 output 并结算 run→run wait，不能复用只改状态的现有失败分支。
- `_restore_from_checkpoint` 目前只恢复 agent/turn/history/usage/pending approval/tool result；正代数恢复应返回并校验 schema 4 pending batch，而 generation-0 手工恢复仍走旧 checkpoint 兼容路径。
- `AgentRegistry.get` 对未知名称会静默回退默认 Agent；delegation service 不能调用它完成目标授权，必须先要求 target 精确存在于 `agents` 且位于 `agent_tools`，再取 `ResolvedAgent`。`ResolvedAgent.definition_id` 已可写入 child Invocation，但 target version/digest 仍需复用根创建路径的规范化算法。
- `_build_history` 明确读取会话摘要、40 条消息和记忆检索；delegation 初始化必须完全绕过它，只构造 target system instructions 与 `input_payload.question`，否则会违反隔离契约。
- HTTP `/v1/messages` 已原子创建 root Run、root Invocation 和带 run_id 的用户 Message，但直接投递 Redis；WebSocket `message.create` 既不创建 Invocation，也没有给 Message 绑定 run_id/application_id，并可能以空 workspace 投递。共享 `run_creation.py` 应只收敛数据库事实创建，HTTP/WS 各自保留接入鉴权、风险门禁和提交后排队职责。
- `routes_run._agent_invocation_facts` 同时承担 Agent 解析与 definition digest；应迁入共享创建模块供 HTTP、WebSocket 和 delegation 复用，避免 child Invocation 与 root Invocation 使用漂移的摘要算法。
- 活动执行配额目前只计 queued/running/awaiting_approval；模型加入 `waiting_children` 后，HTTP 风险限流与并发配额查询都必须同步纳入该状态。
- outbox service 目前只有 `enqueue_workflow`；relay claim 不解析 workspace，并调用 `RunQueue.enqueue` 时省略 workspace。Run producer 与 relay 必须在 claim 事务内通过同租户 Run→Session 得到非空 workspace，再把它带出事务投递；失败沿用受控 retry/dead 语义。
- 丢投恢复目前只 join WorkflowRun。应保留现有 W2W 查询，另加 run 专用 live-delivery 查询（generation 0 queued；正代数 waiting_children 且匹配），避免构造跨模型的复杂多态 join。
- wait service 完全按 WorkflowRun/WorkflowNodeRun 编写。A2A 应增加独立的 run→run create/settle/suspend/consume handler，并把 recovery 按 kind 分派；共享的只应是状态常量、PostgreSQL 锁帮助函数与固定锁序，不能用条件分支污染 W2W 输出形状。
- W2W timeout 只持久化 wait `timed_out`，这与 A2A 设计一致；Run handler需额外发 child cancel signal，但不能改 child 状态。parent 已 cancelled 或 wait 已 cancelled 时，settlement 必须不 enqueue resume。
- Worker 已把 WAITING/STALE 视为 handled 并原子 ACK 当前 delivery；但 Agent 分支只透传 `resume`，且 lock-release 后只为 workflow 触发低延迟 relay。计划需透传 `manual_resume`/generation，并对任何 handled kind 调 relay，才能在 parent lock 释放后立即投递 A2A resume。
- Queue 的 `manual_resume` 目前硬编码只允许 workflow。修改应仅把 kind 约束扩为 `{run, workflow}`，同时保留 `resume=true` 与 generation 0 两个条件及所有 Redis Lua 语义。
- `recover_unqueued_runs` 当前扫描所有 queued Run 并以空 workspace/application 直投；必须 anti-join/排除任意 outbox-backed Run，再通过同租户 Session 解析 workspace/application。`_requeue_paused_run` 也要做同样解析并显式 `manual_resume=True`。
- dispatch tick 当前只调用 workflow rearm；计划应把 relay 的公开入口改为覆盖 workflow 与 run 的统一 `rearm_missing_deliveries`，同时为两类查询保留独立测试。
- Agent 状态机必须新增 `running -> waiting_children` 与 `waiting_children -> queued|cancelled|failed`；`transition()` 只在 terminal 写 finished_at，因此 waiting 路径可以继续通过 CAS 状态机而不手改时间字段。
- 0213 的 ownership marker、兼容形状校验和 downgrade 防御是 0214 的模板。0214 需新增 runs 四列、execution_mode check、RunStatus enum 升级/回退；不能改写 0213 或把新列塞进旧 migration。
- 仓库没有可复用的 `runstatus` enum 变更 migration；0214 计划必须自行写 PostgreSQL 分支（升级 `ALTER TYPE ... ADD VALUE`，降级创建临时 enum 后重铸列）和 SQLite batch 分支，并用 migration 测试固定 SQL/实库行为。
- Settings 已集中在 `thor_platform/config.py`，委派最大深度/超时应靠 field validator 拒绝非正数，而不是在调用点兜底。
- Settings 当前没有通用正整数 validator；应为 `AGENT_DELEGATION_MAX_DEPTH` 与 `AGENT_DELEGATION_TIMEOUT_SECONDS` 增加专用 field validator，并在 `backend/tests/test_config.py` 直接构造 Settings 验证 0/负数拒绝和默认值。
- Agent cancel API 目前只写 Redis key，且现有聚焦测试没有 durable parent cancel 覆盖。应把数据库锁定/Run 状态/wait 取消/直接 child signal 封装进执行服务，route 仅做访问校验和调用，测试同时固定迟到 child result 不复活 parent。
- Runner 聚焦测试普遍用 `SimpleNamespace` tool call 和 monkeypatch emit/router，可新增独立 `test_runner_durable_delegation.py` 复用这一轻量模式；HTTP Invocation 测试已有真实 client/workspace fixture，适合扩展 WebSocket/root creation parity。
- checkpoint pause/resume 已在 `test_pause_resume_e2e.py` 固定旧字段往返；schema 4 测试必须同时保留该旧路径，并额外断言 schema 1–3 被接受但不能用于正代数 A2A resume。
- 当前真实 revision scanner 报单一 head 0213、共 205 个迁移；加入 0214 后应为单一 head 0214、206 个迁移。`backend/tests/test_alembic_revision_scan.py` 中的 203 是其 fake Graph 固定输入，不是当前全仓计数；更新 fake 时只增加该模拟值，同时让真实 scanner 命令作为最终证据。
- 0214 的 migration 聚焦测试可沿用 0213 的动态 import + in-memory SQLite `Operations.context` 模式；PostgreSQL enum 行为还需在 T17 隔离数据库路径验证，SQLite 单元测试本身不能证明 enum 重铸正确。
- outbox 测试已有独立 async session factory 与 monkeypatched queue；扩展 Run relay 时必须把 expected enqueue kwargs 加上解析后的 `workspace_id`，并保留 Workflow 既有行为回归。
- 手工 Agent pause/resume 的真实入口位于 `thor/platform/api/routes_risk.py`，不仅是 `routes_run.py`；计划必须修改该入口，让 generation-0 resume 带完整 workspace/application 和 `manual_resume=True`。
- T17 文档化 manifest、scope、startup order、rollback boundary 和 predecessor-normalization 都写死到 0213；0214 计划需逐项更新，且加入 PostgreSQL `runstatus` 值/列形状和“有 waiting_children 行时 downgrade 拒绝”的实库断言。
- 仓库未发现现成 WebSocket `message.create` 测试；共享创建逻辑应先用服务级事务测试固定，再为 `/v1/ws` 补一条真实 websocket parity 用例，覆盖 Invocation、Message.run_id、application/workspace 入队参数，而不是只靠源码断言。
- `routes_risk.resume_run` 和 tenant unpause 都复用 scheduler `_requeue_paused_run`，因此把身份解析和 `manual_resume=True` 收敛到该 helper 可同时修正两条入口，避免 route 重复逻辑。
- 主 `client` fixture 基于 HTTPX ASGITransport，不支持 websocket；WebSocket parity 测试要么使用 FastAPI `TestClient` 配独立文件 SQLite/Redis override，要么把 message-create command 提取为可直接异步测试的 handler，再另加最小 wiring 断言。优先后者可避免跨事件循环复用 async engine。
- W2W `WorkflowEngine.execute` 已提供可直接镜像的 generation/manual stale 判定顺序；Agent Runner 应复用同一代数真值表，但额外要求正代数 checkpoint schema 4/pending batch。
- Model `ToolCall` 是简单 dataclass，assistant message 通过 `ModelResult.as_message()` 得到稳定 OpenAI 形状；pending batch 应保存该 message 原样，并把 calls 另存规范化 `{id,name,args,state,result}`，恢复时可无模型调用地重建处理游标。
- queue/worker 现有测试已覆盖 generation marker、lock-fenced PEL、WAITING ACK 与 workflow manual flag，可在同一文件把 manual run resume 和 Agent Runner 参数透传改为红测，避免新建重复基础设施。
- wait recovery 测试已经固定“parent 后 wait”锁序、终态漏结算、ready 漏唤醒、登记后崩溃和 timeout 不伪造 child 终态；Run handler 应按相同故障矩阵增加平行用例，并额外检查 child Redis cancel signal。
- 当前根 README 与 Thor README 都必须随任何代码/迁移/测试变更同步；最终文档任务不能只更新本组计划/进度，否则违反仓库强制同步规则。
- 已完成的实施计划把批准规格映射为 12 个有序任务；实现关键路径为 schema/state → checkpoint → root creation → outbox → wait → delegation transaction → child isolation → parent batch resume → dispatch fence → cancel/recovery → E2E → release gate。
- 计划路径与类型复核确认 Settings 使用 `thor_platform/config.py`、RunStatus 延续小写 enum member、0214 使用日期前缀迁移名，真实 revision 目标为 206，而动态 Graph 单测的模拟计数只从 203 增至 204。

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

## M2 A2A checkpoint schema 4 实施审计（2026-09-22）

- 只把完成批次归一化为 `None` 会丢失最后一个调用的结果与证据；实现采用互斥的 `completed_tool_batch_receipt` 保存完整已完成批次，同时把精确最终 tool result 写入 history，供 Task 8 原位续跑而不重新推理。
- 数据库 flush 不等同于外部事务提交。`commit=False` 若提前修改调用者 checkpoint version，回滚后的重试会错误触发 stale；因此状态服务返回 detached candidate，由事务所有者提交成功后再应用。
- CAS 只能保护数据库，不能自动保护 Runner 内存。外部提交的 v3 若先发布、v2 后迟到，缺少单调版本栅栏仍会回退游标；Runner 现在拒绝过期及同版本冲突 publication，并允许精确幂等重放。
- turn 一致性不能只放在 `StateService.checkpoint`，因为暂停路径直接调用 save/load。schema-4 envelope 现在在保存与恢复两侧统一比较外层 turn 和 pending/receipt batch turn，避免错误轮次在恢复后重放。
- JSON 往返不能静默把非字符串 mapping key 转成字符串；checkpoint 先递归拒绝非字符串 key，再执行 JSON 安全副本，避免证据身份在持久化时被隐式改写。
- 质量审查先后发现最终结果保留、事务后发布、CAS/S3 竞争、非字符串 key、真实持久化测试、caller checkpoint 回滚、turn 绕过和乱序发布问题；修复后最终规格与质量复审均 PASS。生产 PostgreSQL/S3 仍是后续集成门禁，不由本地 SQLite/模拟对象存储替代。

## M2 A2A 根 Run 创建实施审计（2026-09-22）

- “application_id 非空”不等于已授权应用。根入口必须在 Session 创建前按 application/tenant/environment 查询 AGENT_CONTROL 权威库并要求 active；在平台数据库上查询控制面表会在单库测试中通过、分库部署中失效。
- 应用身份还必须贯穿 Agent 选择。只在入口校验应用、却让 AgentRegistry 按租户加载，会使不同应用的同名 Agent 覆盖并造成 Invocation definition digest 与 Runner 实际执行定义分叉；入口和 Runner 现共用 tenant/application 作用域。
- Workspace 成员资格不等于可以续写其他成员的 Session。`check_session_access` 后仍需比较 session.user_id；入口提前返回不透明 404/错误，避免底层一致性校验升级成 HTTP 500 或 WebSocket 断线。
- 跨 AGENT_CONTROL 与 PLATFORM 的应用校验和运行创建无法组成单数据库事务；当前顺序是先只读验证控制面、立即关闭控制面会话，再进行平台原子写。应用状态在两步间改变的竞态仍需后续版本/策略快照或执行时复核治理，不在 Task 3 伪装为跨库原子性。
- 规格列出的六文件范围因 fail-closed 行为使既有 Invocation 邻接测试前置条件过期而扩展；该测试只补注册 active application，保留原 Invocation 断言。后续质量修复又最小扩展 AgentRegistry 与 Runner，使身份哈希和实际执行一致；未接入 outbox、wait、child Run 或 Task 4 行为。

## M2 A2A Run durable dispatch 实施审计（2026-09-22）

- 仅让 outbox 可重试仍不够：root Run 若先提交、再直接 Redis enqueue，Redis 故障会向客户端返回失败并诱发重复创建。generation-0 intent 必须进入 root 创建事务，提交后的 relay 只能是 best effort。
- legacy scanner 若先 `LIMIT 100` 再逐行排除 outbox，会被较老的 outbox-backed Run 永久占满窗口；anti-join 必须进入 SQL 并位于 limit 之前。
- Redis marker 不是 Run 独占布尔值，而是具体 stream entry 的所有权。旧 entry 完成时只有 marker 仍指向自己才能删除，否则会抹掉新补投 entry 的去重事实。
- 失去 Redis 锁后只“不 ACK”仍不足够：Runner 的 finally 可能继续提交。Run worker 现在把 token-safe extend 放进 SessionDiscipline commit，并在 ACK 前最终验证所有权；这是提交/消息确认栅栏，不承诺外部工具副作用 exactly-once。
- 事件在 commit 前发布会形成不可撤回的幽灵终态。Runner 现先写 RunEvent 并缓冲，fenced commit 成功后才 relay；commit/取消失败清空缓冲。dead dispatch 同样以 Run 状态与 RunEvent 同事务写入，WS/SSE 通过数据库回放补偿 Pub/Sub 丢失。
- dead intent 不能无条件失败 Run：条件更新同时重查 tenant、execution/invocation/application、当前 generation、resume 模式与状态，避免覆盖已运行、已终止或已推进代数的执行。

## M2 A2A run→run wait 实施审计（2026-09-22）

- service 参数里的 ORM 对象不能作为 durable wait 的身份权威：对象可能已删除、伪造或来自错误作用域。创建 A2A wait 前必须按 tenant+ID 重新解析父子 Run 与双方 Invocation，并只用持久事实验证 delegation、Agent target、Session/User/Application 及 Invocation lineage。
- A2A 结果不是 child `output_payload` 的任意透传。父级可见契约只保留 schema/version、status、content 和受限 code/message；stack、trace 与其他内部字段必须剥离，首次结算后不可被迟到或矛盾结果覆盖。
- `ExecutionWait.status` 的既有数据库约束没有 `timed_out`。超时事实应表达为 wait `ready` + `result_status=timed_out`，并保持 child Run 未被伪装为 cancelled；提交后取消属于 Task 10 的独立控制信号。
- resume intent 的充分条件是父 Run 正处于 `waiting_children`、wait 的正 `resume_generation` 与父当前代数精确相等。状态或代数不匹配时仍可保存 child 结果，但绝不能唤醒父执行。
- 与 W2W 相同，PostgreSQL 路径必须遵守 parent Run 后 active waits(id) 的稳定锁序；失败和取消也需要与 completed 相同的 exactly-one durable resume 证据。

## M2 A2A 原子 delegation start 实施审计（2026-09-22）

- `AgentRegistry.get` 的默认 fallback 适合交互兼容，但不能用于 Agent-as-tool 授权；委派路径必须调用永不 fallback 的 exact lookup，并同时检查 target 是否进入 Registry 的 `agent_tools` 暴露集合。
- 同一 Run handoff 后当前 caller Agent 可以不同于根 Invocation 初始 target。把 caller 强制绑定到根 target 会错误禁止 handoff 后委派；正确边界是 caller 必须是当前 tenant/application Registry 的显式 Agent，而 Invocation 继续标识 Run 的不可变根谱系。
- 仅检查 `root_invocation_id` 字段不够。深度校验必须实际遍历 tenant-scoped parent links，确认最终只到达声明的根，并拒绝缺失父项、跨租户断链、root 漂移、环和无界链。
- 原子边界必须同时覆盖 child Run、child Invocation、wait、initial outbox、父 checkpoint 和父 generation/status。任一服务 flush 失败都由 delegation service 统一 rollback；Redis relay 不参与提交事务。
- 幂等身份是 parent Invocation + `agent-tool:<tool_call_id>`，但复用还要核对 child、wait、outbox、parent generation/status、target、caller/turn 和规范化 question；存在不完整图时不能“补一半”，而应 fail closed 交给恢复/诊断路径。
- assistant message 与结构化 ordered calls 是两份输入，不能只比较 tool call ID；必须解析并逐项比较 ID、名称和参数，否则可把模型实际生成的普通工具伪装成 `ask_agent_*`。
- `asyncio.CancelledError` 不属于 `Exception`。在 child 事实已 flush 后取消时必须显式执行 shielded rollback；commit 结果不确定时，下一次相同 callsite 依靠完整持久图幂等核验收敛。
- PostgreSQL 以 parent Run、Session、parent Invocation 的顺序加行锁；SQLite 在 service 自己尚未持有事务时先取 `BEGIN IMMEDIATE`，使同进程/同数据库并发 start 在读取 callsite 前串行化。已有外层 SQLite 事务仍由事务所有者负责串行调用该 Runner-internal service。

## M2 A2A delegation child 隔离实施审计（2026-09-22）

- child 与父 Run 共用 Session 身份不等于可以读取 Session 上下文。隔离必须发生在 `_build_history` 最前面，早于 Skill、summary、Message、memory 和 ContextStrategy prefetch 查询。
- 不能继续用 `AgentRegistry.get` 执行 child；目标在创建后被禁用或移除时，default fallback 会越过授权。delegation 首次执行和 checkpoint 恢复都必须 exact lookup。
- output 与 Run 终态、wait settlement、父 resume intent 必须在同一 child 事务；只先提交终态会留下父永远等待窗口，只先结算 wait 又会交付不存在的 child 结果。
- terminal output 是否不可变不能只靠 Python 调用约定。每次终态写入先锁 child 并检查既有 output/终态；完全相同重放为空操作，任何不同内容或状态 fail closed。
- child failure 不应持久化原始异常；通用稳定 code/message 足够让父 Agent 决策，原始连接串、秘密、堆栈和完整 child output 不进入 wait error 或事件。

## M2 A2A 父批次恢复实施审计（2026-09-23）

- 只在 `ask_agent_*` 位置保存 checkpoint 不够：同一模型响应中更早的普通工具或 handoff 已产生结果。父侧必须先保存完整有序批次，并在每个调用完成时把结果、evidence 和 cursor 一起提交，恢复才能从精确位置继续。
- ready child 结果不能先标记 wait consumed、后推进 checkpoint；两者必须与 resumed/result 事件在同一事务，否则崩溃会造成结果丢失或重复消费。内存中的批次快照只在提交后发布。
- child failed/cancelled/timed_out 是父 Agent 可判断的工具结果，不等同于父 Run 终态。父执行应继续剩余原批次，再由下一次模型推理决定如何处理。
- `WAITING` 是可恢复的非终态：必须保留 RunState、pending batch 和 `finished_at=None`，同时释放本次 Worker 持有的沙箱资源并落 UsageMeter 增量。
- checkpoint 中的事件序号可能早于 delegation created/waiting 等已提交事件。恢复时若直接覆盖 Runner 从数据库读取的最大序号，会复用 `(run_id, seq)`；正确做法是取数据库序号与 checkpoint 序号的最大值。
- handoff 仍只切换当前 Agent 并写原 tool result，不创建 child Run、wait 或 outbox；它在 delegation 前完成时，新的 current Agent 是 child 委派的 caller，但根 Invocation 谱系不变。
- `SessionDiscipline` 是否允许 helper 自行提交应按 `commits_transaction` 能力判断，不能与默认 discipline 实例做对象相等比较；生产 Worker 注入的 lease-guarded discipline 也是合法的真实提交 owner。
- delegation service 在 Runner 内必须支持 deferred commit。child/wait/checkpoint 和父等待态若由 service 裸 `db.commit()`，会绕过 Worker 的分布式锁 token 栅栏；把提交交回 Runner 后还能让 created/waiting 与兼容 start 事件进入同一耐久边界。
- wait 消费后的 parent `running` 不是天然 stale：若同 generation 队列消息在消费提交后因进程崩溃重投，必须用 consumed wait、checkpoint 中原调用已完成以及精确 generation 共同证明这是合法接管；否则父 Run 会永久卡住。没有这些证明的 running resume 仍 fail closed。
- 恢复完成批次后下一次模型循环应从 `batch.turn + 1` 开始；重用原 turn 会多执行一个模型轮次并破坏最大轮次语义。
- durable outbox/Queue 已保存完整 resume mode 与 generation 并在 Worker 锁内重验，但如果 Agent Worker 调 Runner 时只传布尔 `resume`，manual 与 system 两类恢复仍会在最后一跳退化成同一种请求。Worker→Runner 参数边界必须完整携带 `manual_resume` 和 `dispatch_generation`。
- 锁竞争不是 stale：未获得 Run 锁的 initial/manual/system 消息都必须留在 PEL 等待接管；只有获得锁并核对 durable facts 后确认的错身份、错模式或旧代消息才可作为 stale 完成。

## M2 A2A 持久取消与恢复扫描审计（2026-09-23）

- 只写 Redis cancel key 无法终止已经释放 Worker 槽位的 `waiting_children` 父 Run；父状态与 active waits 必须先在数据库同事务变为 cancelled，child 信号只能在提交后发送。
- parent cancellation 不能信任 wait 中的 child ID。发送 child 信号前要重读并核验 child Run、child Invocation、tenant、Session、user、application、delegation mode 和 parent lineage；任何矛盾都应回滚父取消而不是向不相关 Run 发信号。
- late child settlement 的安全边界来自持久 wait status，而不是 Redis 时序。settlement 只选择 pending/ready；父取消把 wait 变为 cancelled 后，迟到完成天然无法创建 resume intent。
- W2W 与 A2A 可以共享一个有界 scheduler scan 和同一 wait 表，但不能共享结果 mapper。Workflow 结果是 node outputs 集合；Agent 结果是净化后的 schema-1 content/error。扫描必须按 execution kind 显式分派，避免跨类型输出污染。
- timeout 的父级结果与 child 控制是两个不同事实：先提交 wait `ready/timed_out` 和 exact-generation resume outbox，再 best-effort 发 child cancel；不能为了信号方便把 child Run 伪装成 cancelled，也不能在事务提交前产生外部可见控制效果。
- PostgreSQL 的 finalize、timeout、cancel 和 repair 都遵循 parent Run→active waits(id) 锁序。SQLite 没有 `FOR UPDATE` 行锁语义，因此并发无死锁用例只在 PostgreSQL 执行；本地 SQLite skip 不能被描述为生产并发验证通过。
- ready wait 已有 resume outbox 不代表 receipt 可信。恢复扫描可以只修漏 intent，但父 Runner 在消费前仍必须重新核验 Session、Invocation lineage、child Run、规范化 output 与原 callsite；否则 poison receipt 会绕过恢复扫描。
- timed-out receipt 除固定 schema-1 载荷外，还必须有 `deadline_at`、`settled_at` 且满足 `deadline_at <= settled_at`。提前或无期限的 timeout 必须 fail closed，不能驱动父执行。
- 有界扫描只选择 actionable 行，并且 poison recovery 一次关闭失败父 Run 的全部 active waits；否则同父 sibling wait 会永久悬挂，或坏行会反复占满批次。已有 resume intent 不计为新的 repair。
